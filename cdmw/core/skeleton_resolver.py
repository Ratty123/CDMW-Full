from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, replace
from itertools import chain
from pathlib import PurePosixPath
from typing import Callable, Mapping, Optional, Sequence, Tuple

from cdmw.models import ArchiveEntry
from cdmw.domain.archives.filters import archive_entry_load_priority
from cdmw.domain.cancellation import RunCancelled
from cdmw.modding.mesh_parser import pac_bone_palette_candidates
from cdmw.modding.skeleton_parser import Skeleton, iter_pab_candidate_basenames, npc_player_family, parse_pab


@dataclass(frozen=True)
class SkeletonResolveCandidate:
    path: str
    score: int
    reason: str = ""
    bone_count: int = 0
    palette_hits: int = 0
    #: For a rig that does not hold the whole PAC palette: how many of the palette's
    #: ``palette_size`` bones it lacks (its nearest palette when there are several).
    palette_misses: int = 0
    palette_size: int = 0


@dataclass(frozen=True)
class SkeletonResolveReport:
    model_path: str
    selected_path: str = ""
    confidence: str = "unresolved"
    reason: str = ""
    descriptor_path: str = ""
    skeleton_descriptor_path: str = ""
    skeleton_variation_path: str = ""
    morph_descriptor_path: str = ""
    morph_target_path: str = ""
    animation_constraint_path: str = ""
    socket_path: str = ""
    candidates: Tuple[SkeletonResolveCandidate, ...] = ()
    attempted_paths: Tuple[str, ...] = ()
    blocking_errors: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SkeletonDescriptorResolution:
    descriptor_entry: Optional[ArchiveEntry] = None
    skeleton_descriptor_entry: Optional[ArchiveEntry] = None
    skeleton_entry: Optional[ArchiveEntry] = None
    skeleton_variation_entry: Optional[ArchiveEntry] = None
    morph_descriptor_entry: Optional[ArchiveEntry] = None
    morph_target_entry: Optional[ArchiveEntry] = None
    animation_constraint_entry: Optional[ArchiveEntry] = None
    socket_entry: Optional[ArchiveEntry] = None
    score: int = 0
    reason: str = ""
    attempted_paths: Tuple[str, ...] = ()
    blocking_errors: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SkinBindingMap:
    skeleton_bones: Tuple[str, ...] = ()
    pab_to_slot: Tuple[int, ...] = ()
    source_path: str = ""
    blocking_errors: Tuple[str, ...] = ()

    @property
    def is_complete(self) -> bool:
        return bool(self.skeleton_bones) and len(self.pab_to_slot) == len(self.skeleton_bones) and not self.blocking_errors

    def to_dict(self) -> dict:
        return {
            "schema": "cdmw_skin_binding_map_v1",
            "source_path": self.source_path,
            "skeleton_bones": list(self.skeleton_bones),
            "pab_to_slot": list(self.pab_to_slot),
            "blocking_errors": list(self.blocking_errors),
        }


def build_skin_binding_map(
    skeleton: Skeleton,
    pab_to_slot: Sequence[int],
    *,
    source_path: str = "",
    strict: bool = True,
) -> SkinBindingMap:
    bones = tuple(str(getattr(bone, "name", "") or f"bone_{index}") for index, bone in enumerate(getattr(skeleton, "bones", ()) or ()))
    slots = tuple(int(value) for value in pab_to_slot)
    errors: list[str] = []
    if not bones:
        errors.append("No PAB-ordered skeleton bones were available.")
    if len(slots) != len(bones):
        errors.append(
            f"PAB-to-slot mapping length {len(slots):,} does not match skeleton bone count {len(bones):,}."
        )
    if strict and any(value < 0 for value in slots):
        errors.append("PAB-to-slot mapping contains unresolved negative slot indexes.")
    if len(set(slots)) != len(slots):
        errors.append("PAB-to-slot mapping contains duplicate raw vertex-byte slots.")
    return SkinBindingMap(
        skeleton_bones=bones,
        pab_to_slot=slots,
        source_path=str(source_path or getattr(skeleton, "path", "") or ""),
        blocking_errors=tuple(errors),
    )


def _normalize_virtual_path(path: object) -> str:
    return PurePosixPath(str(path or "").replace("\\", "/").strip().strip("/")).as_posix().lower()


def _shared_prefix_len(left: str, right: str) -> int:
    left_parts = PurePosixPath(left).parts
    right_parts = PurePosixPath(right).parts
    count = 0
    for left_part, right_part in zip(left_parts, right_parts):
        if left_part != right_part:
            break
        count += 1
    return count


#: A palette this short names too few bones to pick a rig on its own; see
#: :func:`_short_palette_rig_is_near`.
_SHORT_PALETTE = 8
_STATIC_MODEL_EXTENSIONS = (".pam", ".pamlod")
_PLAYER_MODELS = ("character", "model", "1_pc")
_NPC_MODELS = ("character", "model", "3_npc")


def _short_palette_rig_is_near(candidate_path: str, model_path: str) -> bool:
    """Whether a short palette may count for this rig without a prefab descriptor.

    One or two bone names recur in unrelated rigs: ``B_Weapon_0001`` in a single
    creature's, ``Bone001`` in a carriage's, a horse's spine in every mount's. So
    the rig has to sit in a folder above the model, or be a player rig for a
    player model, where the shared rigs are told apart by name and by the
    family's prefab descriptors. NPC equipment is worn on the player rigs, so it
    counts as a player model here.
    """
    rig_folder = PurePosixPath(candidate_path).parent.parts
    model_parts = PurePosixPath(model_path).parts
    if model_parts[:len(rig_folder)] == rig_folder:
        return True
    return rig_folder[:3] == _PLAYER_MODELS and model_parts[:3] in (_PLAYER_MODELS, _NPC_MODELS)


def _skeleton_palette_hits(skeleton: Skeleton, pac_data: bytes, *, palettes=None) -> int:
    if not pac_data:
        return 0
    skeleton_hashes = {
        int(getattr(bone, "name_hash", 0) or 0)
        for bone in tuple(getattr(skeleton, "bones", ()) or ())
        if int(getattr(bone, "name_hash", 0) or 0) > 0
    }
    if not skeleton_hashes:
        return 0
    if pac_data.startswith(b"PAR "):
        # Complete metadata palettes outrank names. A short run of shared bone
        # hashes elsewhere in a PAC is not proof that a skeleton owns the mesh.
        if palettes is None:
            palettes = pac_bone_palette_candidates(pac_data)
        return max((len(palette) for palette in palettes
                    if all(value in skeleton_hashes for value in palette)), default=0)
    best_sequence: set[int] = set()
    data_length = len(pac_data)
    for offset in range(0, max(0, data_length - 3)):
        value = int.from_bytes(pac_data[offset:offset + 4], "little", signed=False)
        if value not in skeleton_hashes:
            continue
        sequence: set[int] = set()
        cursor = offset
        while cursor + 4 <= data_length:
            candidate = int.from_bytes(pac_data[cursor:cursor + 4], "little", signed=False)
            if candidate not in skeleton_hashes:
                break
            sequence.add(candidate)
            cursor += 4
        if len(sequence) > len(best_sequence):
            best_sequence = sequence
    return len(best_sequence)


def _nearest_palette_misses(skeleton: Skeleton, palettes) -> tuple[int, int]:
    """(bones missing, palette length) for the palette this skeleton comes closest to."""
    hashes = {int(getattr(bone, "name_hash", 0) or 0) for bone in tuple(getattr(skeleton, "bones", ()) or ())}
    return min(((sum(1 for value in palette if value not in hashes), len(palette)) for palette in palettes if palette),
               default=(0, 0))


#: Above the package and path-prefix scores together, below one that resolves the palette.
_OWN_FOLDER_RIG_SCORE = 40
_NUMBERED_FAMILY = re.compile(r"[a-z]\d{4}")


def _numbered_family(path: str) -> str:
    """The creature family in a file name: ``r0002`` for ``cd_r0002_00_horse_hel_0008.pac``, or ""."""
    tokens = [token for token in PurePosixPath(path).name.split(".", 1)[0].split("_") if token]
    if tokens[:1] == ["cd"]:
        tokens = tokens[1:]
    return tokens[0] if tokens and _NUMBERED_FAMILY.fullmatch(tokens[0]) else ""


def _own_folder_rig(
    model_path: str,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]],
) -> Optional[ArchiveEntry]:
    """The skeleton of the creature whose folder holds the model.

    ``.../cd_r0002_00_horse/armor/hel/x.pac`` belongs to ``.../r0002_00_horse/r0002_00_horse.pab``;
    the ``cd_`` prefix may be on either side. The nearest folder that names a rig wins.
    """
    if not archive_entries_by_basename:
        return None
    for folder in reversed(PurePosixPath(model_path).parts[:-1]):
        bare = folder.removeprefix("cd_")
        if not _numbered_family(bare):
            continue
        for name in dict.fromkeys((folder, bare, f"cd_{bare}")):
            entries = [
                entry for entry in archive_entries_by_basename.get(f"{name}.pab", ()) or ()
                if PurePosixPath(_normalize_virtual_path(entry.path)).parent.name.removeprefix("cd_") == bare
            ]
            if entries:
                return max(entries, key=archive_entry_load_priority)
    return None


def _candidate_entry_for_path(candidates: Sequence[ArchiveEntry], path: str) -> Optional[ArchiveEntry]:
    normalized_path = _normalize_virtual_path(path)
    for entry in candidates:
        if _normalize_virtual_path(getattr(entry, "path", "")) == normalized_path:
            return entry
    return None


def _candidate_confidence(candidate: SkeletonResolveCandidate) -> str:
    if candidate.palette_hits:
        return "palette"
    if "exact sibling path" in candidate.reason:
        return "exact"
    return "heuristic"


def _prefabdata_xml_refs(text: str) -> Tuple[Tuple[str, str], ...]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return ()
    refs: list[tuple[str, str]] = []
    for element in root.iter():
        tag_lower = str(element.tag).rsplit("}", 1)[-1].lower()
        for key, raw_value in element.attrib.items():
            value = html.unescape(str(raw_value or "")).strip()
            if not value:
                continue
            key_lower = str(key or "").lower()
            ref_key = tag_lower if key_lower == "filename" and tag_lower in {
                "skeletonname",
                "skeletonvariationname",
                "morphtargetset",
                "morphtargetsetname",
                "animationconstraintname",
                "socketfilename",
            } else str(key)
            if (
                key_lower in {"filename", "skeletonname", "skeletonvariationname", "animationconstraintname", "socketfilename"}
                or key_lower.endswith("name")
                or key_lower.endswith("file")
                or key_lower.endswith("path")
            ):
                refs.append((ref_key, value))
    return tuple(dict.fromkeys(refs))


def _model_descriptor_tokens(model_path: str) -> Tuple[str, ...]:
    normalized = _normalize_virtual_path(model_path)
    stem = PurePosixPath(normalized).stem
    tokens: list[str] = []
    for part in PurePosixPath(normalized).parts:
        part_lower = part.lower()
        if part_lower in {"1_pc", "2_mon"}:
            continue
        if part and any(ch.isdigit() for ch in part) and "_" in part:
            tokens.append(part.lower())
    stem_parts = [part for part in stem.split("_") if part]
    if len(stem_parts) >= 2 and stem_parts[0] == "cd":
        tokens.append(stem_parts[1].lower())
    return tuple(dict.fromkeys(token for token in tokens if token))


def _descriptor_model_specificity(model_path: str, descriptor_path: str) -> int:
    model_normalized = _normalize_virtual_path(model_path)
    descriptor_normalized = _normalize_virtual_path(descriptor_path)
    model_stem = PurePosixPath(model_normalized).stem
    descriptor_name = PurePosixPath(descriptor_normalized).name
    descriptor_stem = descriptor_name
    for suffix in (".prefabdata_xml", ".prefabdata.xml"):
        if descriptor_stem.endswith(suffix):
            descriptor_stem = descriptor_stem[: -len(suffix)]
            break
    score = 0
    model_tokens = tuple(token for token in model_stem.split("_") if token)
    descriptor_tokens = tuple(token for token in descriptor_stem.split("_") if token)
    shared_name_tokens = 0
    for model_token, descriptor_token in zip(model_tokens, descriptor_tokens):
        if model_token != descriptor_token:
            break
        shared_name_tokens += 1
    score += min(shared_name_tokens * 60, 240)
    component_tokens = {"body", "face", "hair", "head", "nude"}
    if (
        model_tokens[:3] == descriptor_tokens[:3]
        and len(model_tokens) > 3
        and len(descriptor_tokens) > 3
        and model_tokens[3] in component_tokens
        and descriptor_tokens[3] in component_tokens
    ):
        model_identity = tuple(
            token for token in model_tokens[3:] if token not in component_tokens and token != "00"
        )
        descriptor_identity = tuple(
            token for token in descriptor_tokens[3:] if token not in component_tokens and token != "00"
        )
        if model_identity == descriptor_identity:
            score += 240
    if descriptor_stem == model_stem:
        score += 240
    descriptor_as_model = descriptor_normalized.replace("/prefab/", "/model/")
    for suffix in (".prefabdata_xml", ".prefabdata.xml"):
        if descriptor_as_model.endswith(suffix):
            descriptor_as_model = descriptor_as_model[: -len(suffix)] + ".pac"
            break
    if descriptor_as_model == model_normalized:
        score += 480
    if PurePosixPath(descriptor_as_model).parent == PurePosixPath(model_normalized).parent:
        score += 320
    score += min(_shared_prefix_len(descriptor_as_model, model_normalized) * 6, 72)
    for component in ("head", "nude", "body"):
        marker = f"_{component}_"
        if marker not in descriptor_stem or marker not in model_stem:
            continue
        descriptor_family = descriptor_stem.split(marker, 1)[0]
        model_family = model_stem.split(marker, 1)[0]
        if descriptor_family == model_family:
            score += 120
    return score


def _descriptor_model_identity_compatible(model_path: str, descriptor_path: str) -> bool:
    model_stem = PurePosixPath(_normalize_virtual_path(model_path)).stem
    descriptor_name = PurePosixPath(_normalize_virtual_path(descriptor_path)).name
    descriptor_stem = descriptor_name.split(".prefabdata", 1)[0]
    model_tokens = tuple(token for token in model_stem.split("_") if token)
    descriptor_tokens = tuple(token for token in descriptor_stem.split("_") if token)
    # The same families occur both with and without the legacy cd_ prefix.
    # Compare them in one namespace before deciding whether named identities
    # differ (for example, a PHW outfit and an unrelated m0001 bear).
    if model_tokens[:1] == ("cd",) and descriptor_tokens[:1] != ("cd",):
        descriptor_tokens = ("cd", *descriptor_tokens)
    elif descriptor_tokens[:1] == ("cd",) and model_tokens[:1] != ("cd",):
        model_tokens = ("cd", *model_tokens)
    component_tokens = {"body", "face", "hair", "head", "nude"}
    if (
        model_tokens[:3] == descriptor_tokens[:3]
        and model_tokens[:1] == ("cd",)
        and len(model_tokens) > 3
        and len(descriptor_tokens) > 3
        and model_tokens[3] not in component_tokens
        and descriptor_tokens[3] not in component_tokens
        and model_tokens[3] != descriptor_tokens[3]
    ):
        return False
    if (
        model_tokens[:2] == descriptor_tokens[:2]
        and model_tokens[:1] != ("cd",)
        and len(model_tokens) > 2
        and len(descriptor_tokens) > 2
        and model_tokens[2] not in component_tokens
        and descriptor_tokens[2] not in component_tokens
        and model_tokens[2] != descriptor_tokens[2]
    ):
        return False
    named_family_count = 0
    if (
        model_tokens[:4] == descriptor_tokens[:4]
        and model_tokens[:1] == ("cd",)
        and len(model_tokens) > 4
        and model_tokens[3] not in component_tokens
    ):
        named_family_count = 4
    elif model_tokens[:3] == descriptor_tokens[:3] and model_tokens[:1] != ("cd",):
        named_family_count = 3
    if named_family_count:
        model_component = model_tokens[named_family_count] if len(model_tokens) > named_family_count else ""
        descriptor_component = (
            descriptor_tokens[named_family_count] if len(descriptor_tokens) > named_family_count else ""
        )
        if model_component and not (
            model_component.isdigit() or model_component in {"body", "nude"}
        ):
            return descriptor_component == model_component
    if not (
        model_tokens[:3] == descriptor_tokens[:3]
        and len(model_tokens) > 3
        and len(descriptor_tokens) > 3
        and model_tokens[3] in component_tokens
        and descriptor_tokens[3] in component_tokens
    ):
        return True
    model_identity = {
        token
        for token in model_tokens[4:]
        if any(character.isalpha() for character in token) and token not in component_tokens
    }
    descriptor_identity = {
        token
        for token in descriptor_tokens[4:]
        if any(character.isalpha() for character in token) and token not in component_tokens
    }
    return descriptor_identity.issubset(model_identity)


def _sibling_morph_descriptor_rank(
    primary: SkeletonDescriptorResolution,
    candidate: SkeletonDescriptorResolution,
) -> tuple[int, int, int, int, str] | None:
    """Rank a split head descriptor inside the same named character family."""

    primary_path = _normalize_virtual_path(getattr(primary.descriptor_entry, "path", ""))
    candidate_path = _normalize_virtual_path(getattr(candidate.descriptor_entry, "path", ""))
    if not primary_path or not candidate_path:
        return None
    if PurePosixPath(primary_path).parts[:4] != PurePosixPath(candidate_path).parts[:4]:
        return None
    primary_stem = PurePosixPath(primary_path).name.split(".prefabdata", 1)[0]
    candidate_stem = PurePosixPath(candidate_path).name.split(".prefabdata", 1)[0]
    primary_tokens = tuple(token for token in primary_stem.split("_") if token)
    candidate_tokens = tuple(token for token in candidate_stem.split("_") if token)
    shared_tokens = 0
    for left, right in zip(primary_tokens, candidate_tokens):
        if left != right:
            break
        shared_tokens += 1
    component_tokens = {"body", "face", "hair", "head", "nude"}
    has_named_family_token = (
        primary_tokens[:1] == ("cd",)
        and len(primary_tokens) > 3
        and primary_tokens[3] not in component_tokens
    )
    family_token_count = 4 if has_named_family_token else 3
    if shared_tokens < family_token_count:
        return None
    if has_named_family_token:
        primary_component = primary_tokens[family_token_count] if len(primary_tokens) > family_token_count else ""
        if primary_component and not (
            primary_component.isdigit() or primary_component in {"body", "nude"}
        ):
            return None
    if not has_named_family_token:
        primary_tail = tuple(
            token for token in primary_tokens[family_token_count:] if token not in component_tokens and token != "00"
        )
        candidate_tail = tuple(
            token for token in candidate_tokens[family_token_count:] if token not in component_tokens and token != "00"
        )
        if primary_tail != candidate_tail:
            return None
    shared_characters = 0
    for left, right in zip(primary_stem, candidate_stem):
        if left != right:
            break
        shared_characters += 1
    same_parent = int(PurePosixPath(primary_path).parent == PurePosixPath(candidate_path).parent)
    return shared_tokens, shared_characters, same_parent, candidate.score, candidate_path


def _with_sibling_morph_context(
    primary: SkeletonDescriptorResolution,
    morph_candidates: Sequence[SkeletonDescriptorResolution],
) -> SkeletonDescriptorResolution:
    if primary.morph_target_entry is not None:
        return replace(primary, morph_descriptor_entry=primary.descriptor_entry)
    ranked = [
        (rank, candidate)
        for candidate in morph_candidates
        if (rank := _sibling_morph_descriptor_rank(primary, candidate)) is not None
    ]
    if not ranked:
        return primary
    _rank, selected = max(ranked, key=lambda item: item[0])
    return replace(
        primary,
        morph_descriptor_entry=selected.descriptor_entry,
        morph_target_entry=selected.morph_target_entry,
        reason=(
            f"{primary.reason}; morph targets from sibling prefabdata descriptor "
            f"{getattr(selected.descriptor_entry, 'path', '')}"
        ),
        attempted_paths=tuple(dict.fromkeys((*primary.attempted_paths, *selected.attempted_paths))),
    )


def _sibling_skeleton_descriptor_rank(
    primary: SkeletonDescriptorResolution,
    candidate: SkeletonDescriptorResolution,
) -> tuple[int, int, int, int, int, str] | None:
    primary_path = _normalize_virtual_path(getattr(primary.descriptor_entry, "path", ""))
    candidate_path = _normalize_virtual_path(getattr(candidate.descriptor_entry, "path", ""))
    if _shared_prefix_len(primary_path, candidate_path) < 4:
        return None
    primary_stem = PurePosixPath(primary_path).name.split(".prefabdata", 1)[0]
    candidate_stem = PurePosixPath(candidate_path).name.split(".prefabdata", 1)[0]
    primary_tokens = tuple(token for token in primary_stem.split("_") if token)
    candidate_tokens = tuple(token for token in candidate_stem.split("_") if token)
    if primary_tokens[:3] != candidate_tokens[:3]:
        return None
    component_tokens = {"body", "face", "hair", "head", "nude"}
    primary_identity = {
        token
        for token in primary_tokens[3:]
        if any(character.isalpha() for character in token) and token not in component_tokens
    }
    candidate_identity = {
        token
        for token in candidate_tokens[3:]
        if any(character.isalpha() for character in token) and token not in component_tokens
    }
    identity_overlap = primary_identity & candidate_identity
    if not identity_overlap:
        return None
    primary_tail = {token for token in primary_tokens[3:] if token not in component_tokens}
    candidate_tail = {token for token in candidate_tokens[3:] if token not in component_tokens}
    return (
        len(identity_overlap),
        len(primary_tail & candidate_tail),
        -len(candidate_tail - primary_tail),
        _shared_prefix_len(primary_path, candidate_path),
        candidate.score,
        candidate_path,
    )


def _with_sibling_skeleton_context(
    primary: SkeletonDescriptorResolution,
    skeleton_candidates: Sequence[SkeletonDescriptorResolution],
) -> SkeletonDescriptorResolution:
    if primary.skeleton_entry is not None:
        return replace(primary, skeleton_descriptor_entry=primary.descriptor_entry)
    ranked = [
        (rank, candidate)
        for candidate in skeleton_candidates
        if (rank := _sibling_skeleton_descriptor_rank(primary, candidate)) is not None
    ]
    if not ranked:
        return primary
    _rank, selected = max(ranked, key=lambda item: item[0])
    return replace(
        primary,
        skeleton_descriptor_entry=selected.descriptor_entry,
        skeleton_entry=selected.skeleton_entry,
        animation_constraint_entry=primary.animation_constraint_entry or selected.animation_constraint_entry,
        socket_entry=primary.socket_entry or selected.socket_entry,
        reason=(
            f"{primary.reason}; skeleton from sibling prefabdata descriptor "
            f"{getattr(selected.descriptor_entry, 'path', '')}"
        ),
        attempted_paths=tuple(dict.fromkeys((*primary.attempted_paths, *selected.attempted_paths))),
    )


def _matching_indexed_entries(index, *, contains="", suffix=""):
    if index is None:
        return
    select = getattr(index, "candidate_keys", None)
    keys = (select(contains=contains, suffix=suffix) if callable(select) else
            (key for key in index if contains in str(key).lower() and str(key).lower().endswith(suffix)))
    for key in keys:
        yield from index.get(key, ()) or ()


def _descriptor_candidates_for_model(
    model_entry: ArchiveEntry,
    *,
    archive_entries: Sequence[ArchiveEntry],
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]],
) -> Tuple[ArchiveEntry, ...]:
    model_path = _normalize_virtual_path(getattr(model_entry, "path", ""))
    model_pure = PurePosixPath(model_path)
    stem = model_pure.stem
    tokens = set(_model_descriptor_tokens(model_path))
    candidates: dict[str, ArchiveEntry] = {}

    def add(entry: ArchiveEntry) -> None:
        normalized = _normalize_virtual_path(getattr(entry, "path", ""))
        basename = PurePosixPath(normalized).name
        if not normalized or (entry.extension != ".prefabdata_xml" and "prefabdata" not in basename):
            return
        candidates.setdefault(normalized, entry)

    for suffix in (".prefabdata_xml", ".prefabdata.xml"):
        for raw_path in (
            model_pure.with_suffix(suffix).as_posix(),
            model_pure.with_name(f"{stem}{suffix}").as_posix(),
            model_path.replace("/model/", "/prefab/").rsplit(".", 1)[0] + suffix,
        ):
            normalized = _normalize_virtual_path(raw_path)
            for entry in tuple((archive_entries_by_normalized_path or {}).get(normalized, ()) or ()):
                add(entry)
        for entry in tuple((archive_entries_by_basename or {}).get(f"{stem}{suffix}".lower(), ()) or ()):
            add(entry)

    # Descriptors are ``name.prefabdata_xml`` or ``name.prefabdata.xml``.
    for entry in chain(archive_entries, *(
        _matching_indexed_entries(archive_entries_by_basename, contains="prefabdata", suffix=suffix)
        for suffix in (".prefabdata_xml", ".xml")
    )):
        raw_path = str(getattr(entry, "path", "") or "")
        if "prefabdata" not in raw_path.lower():
            continue
        normalized = _normalize_virtual_path(raw_path)
        if not normalized or "prefabdata" not in PurePosixPath(normalized).name:
            continue
        if tokens and not any(token in normalized for token in tokens):
            continue
        add(entry)
    return tuple(candidates.values())


def _reference_extension(attr_name: str, raw_value: str) -> str:
    attr = str(attr_name or "").strip().lower()
    suffix = PurePosixPath(str(raw_value or "").replace("\\", "/").strip()).suffix.lower()
    if suffix:
        return suffix
    if attr == "skeletonname":
        return ".pab"
    if attr == "skeletonvariationname":
        return ".pabc"
    if attr in {"morphtargetset", "morphtargetsetname"}:
        return ".pamt"
    if attr == "animationconstraintname":
        return ".papr"
    return ""


def _descriptor_reference_paths(attr_name: str, raw_value: str) -> Tuple[str, ...]:
    value = str(raw_value or "").replace("\\", "/").strip().strip("/")
    if not value:
        return ()
    extension = _reference_extension(attr_name, value)
    if extension and PurePosixPath(value).suffix.lower() != extension:
        value = f"{value}{extension}"
    paths = [value]
    attr = str(attr_name or "").strip().lower()
    if not value.lower().startswith("character/"):
        if attr == "skeletonvariationname" or value.lower().endswith(".pabc"):
            paths.append(f"character/binary/skeletonvariation/{value}")
        elif attr == "skeletonname" or value.lower().endswith(".pab"):
            paths.append(f"character/model/{value}")
        elif attr in {"morphtargetset", "morphtargetsetname"} or value.lower().endswith(".pamt"):
            paths.append(f"character/model/{value}")
        elif attr == "socketfilename" or value.lower().endswith(".sockets.xml"):
            paths.append(f"character/descriptors/socketbonedata/{value}")
    return tuple(dict.fromkeys(paths))


_SHAPE_DESCRIPTOR_ATTRIBUTES = frozenset({"skeletonname", "skeletonvariationname", "morphtargetset", "morphtargetsetname"})


def descriptor_shape_paths(text: str) -> Tuple[str, ...]:
    """Every archive path a prefab descriptor's skeleton, variation and morph set may live at."""
    return tuple(dict.fromkeys(
        path
        for attribute, value in _prefabdata_xml_refs(text)
        if attribute.strip().lower() in _SHAPE_DESCRIPTOR_ATTRIBUTES
        for path in _descriptor_reference_paths(attribute, value)
    ))


def _resolve_descriptor_reference(
    attr_name: str,
    raw_value: str,
    *,
    model_entry: ArchiveEntry,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]],
) -> Tuple[Optional[ArchiveEntry], Tuple[str, ...]]:
    attempted = _descriptor_reference_paths(attr_name, raw_value)
    entries: dict[str, ArchiveEntry] = {}
    expected_extension = _reference_extension(attr_name, raw_value)

    def add(entry: ArchiveEntry) -> None:
        normalized = _normalize_virtual_path(getattr(entry, "path", ""))
        if not normalized:
            return
        if expected_extension and not normalized.endswith(expected_extension):
            return
        entries.setdefault(normalized, entry)

    for path in attempted:
        normalized = _normalize_virtual_path(path)
        for entry in tuple((archive_entries_by_normalized_path or {}).get(normalized, ()) or ()):
            add(entry)
    basename = PurePosixPath(_normalize_virtual_path(attempted[0] if attempted else raw_value)).name
    if basename:
        for entry in tuple((archive_entries_by_basename or {}).get(basename.lower(), ()) or ()):
            add(entry)
    if not entries:
        return None, attempted

    model_path = _normalize_virtual_path(getattr(model_entry, "path", ""))
    target_suffixes = {_normalize_virtual_path(path) for path in attempted}

    def score(entry: ArchiveEntry) -> tuple[int, str]:
        normalized = _normalize_virtual_path(getattr(entry, "path", ""))
        value = 0
        if normalized in target_suffixes:
            value += 100
        if any(normalized.endswith(path) for path in target_suffixes):
            value += 45
        if getattr(entry, "pamt_path", None) == getattr(model_entry, "pamt_path", None):
            value += 12
        value += min(_shared_prefix_len(normalized, model_path) * 3, 24)
        return value, normalized

    return max(entries.values(), key=score), attempted


def resolve_skeleton_descriptor_for_model(
    model_entry: ArchiveEntry,
    archive_entries: Sequence[ArchiveEntry] = (),
    *,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
    pac_data: bytes = b"",
    authored_descriptor: ArchiveEntry | None = None,
) -> SkeletonDescriptorResolution:
    if read_entry_data is None:
        return SkeletonDescriptorResolution()
    model_path = _normalize_virtual_path(getattr(model_entry, "path", ""))
    candidate_basenames = set(iter_pab_candidate_basenames(model_path))
    best: SkeletonDescriptorResolution | None = None
    skeleton_candidates: list[SkeletonDescriptorResolution] = []
    morph_candidates: list[SkeletonDescriptorResolution] = []
    attempted_all: list[str] = []
    errors: list[str] = []
    palettes = pac_bone_palette_candidates(pac_data) if pac_data.startswith(b"PAR ") else ()
    skeleton_matches: dict[str, bool] = {}

    def resolves_palette(entry: ArchiveEntry) -> bool:
        path = _normalize_virtual_path(entry.path)
        if path not in skeleton_matches:
            try:
                skeleton_matches[path] = bool(_skeleton_palette_hits(
                    parse_pab(read_entry_data(entry), entry.path), pac_data, palettes=palettes))
            except RunCancelled:
                raise
            except Exception:
                skeleton_matches[path] = False
        return skeleton_matches[path]

    # Another creature's descriptor can resolve a short palette as well (a pig's for a horse
    # helmet), so it does not count for a model whose own folder names a rig that fits.
    own_family = _numbered_family(model_path) if palettes and authored_descriptor is None else ""
    own_rig = _own_folder_rig(model_path, archive_entries_by_basename) if own_family else None
    if own_rig is None or not resolves_palette(own_rig):
        own_family = ""
    candidates = (authored_descriptor,) if authored_descriptor is not None else _descriptor_candidates_for_model(
        model_entry,
        archive_entries=archive_entries,
        archive_entries_by_normalized_path=archive_entries_by_normalized_path,
        archive_entries_by_basename=archive_entries_by_basename,
    )
    for descriptor_entry in candidates:
        # An appearance can deliberately bind a differently named prefab (and
        # its variation) to a shared PAC. Its explicit association outranks name
        # heuristics; the linked skeleton must still resolve this PAC's palette.
        if authored_descriptor is None and not _descriptor_model_identity_compatible(model_path, descriptor_entry.path):
            continue
        if own_family and _numbered_family(_normalize_virtual_path(descriptor_entry.path)) not in ("", own_family):
            continue
        try:
            text = read_entry_data(descriptor_entry).decode("utf-8", "ignore")
            if authored_descriptor is not None:
                # An empty HeadPrefabData is a valid source-shape selection.
                # Validate it separately: the reference reader also returns no
                # references for malformed XML, which must remain an error.
                ET.fromstring(text)
        except RunCancelled:
            raise
        except Exception as exc:
            errors.append(f"{descriptor_entry.path}: {exc}")
            continue
        refs = _prefabdata_xml_refs(text)
        if not refs and authored_descriptor is None:
            continue
        resolved: dict[str, ArchiveEntry] = {}
        attempted: list[str] = []
        score = min(_shared_prefix_len(_normalize_virtual_path(descriptor_entry.path), model_path) * 4, 32)
        score += _descriptor_model_specificity(model_path, descriptor_entry.path)
        for attr_name, raw_value in refs:
            attr = str(attr_name or "").strip().lower()
            value_path = _normalize_virtual_path(raw_value)
            if attr == "filename" and (
                value_path == model_path
                or PurePosixPath(value_path).name == PurePosixPath(model_path).name
            ):
                score += 120
            if attr == "skeletonname" and PurePosixPath(value_path).name.lower() in candidate_basenames:
                score += 80
            if attr in {
                "skeletonname",
                "skeletonvariationname",
                "morphtargetset",
                "morphtargetsetname",
                "animationconstraintname",
                "socketfilename",
            }:
                entry, paths = _resolve_descriptor_reference(
                    attr_name,
                    raw_value,
                    model_entry=model_entry,
                    archive_entries_by_normalized_path=archive_entries_by_normalized_path,
                    archive_entries_by_basename=archive_entries_by_basename,
                )
                attempted.extend(paths)
                if entry is not None:
                    resolved[attr] = entry
                    score += 40
                elif authored_descriptor is not None and attr in {"skeletonname", "skeletonvariationname"}:
                    errors.append(f"{descriptor_entry.path}: unresolved {attr} reference {raw_value}")
        attempted_all.extend(attempted)
        skeleton_entry = resolved.get("skeletonname")
        if palettes and skeleton_entry is not None:
            if not resolves_palette(skeleton_entry):
                errors.append(f"{descriptor_entry.path}: linked skeleton does not resolve the PAC bone palette")
                continue
        if not any(
            key in resolved
            for key in ("skeletonname", "skeletonvariationname", "morphtargetset", "morphtargetsetname")
        ) and (authored_descriptor is None or any(
            attr.strip().lower() in _SHAPE_DESCRIPTOR_ATTRIBUTES for attr, _value in refs
        )):
            continue
        resolution = SkeletonDescriptorResolution(
            descriptor_entry=descriptor_entry,
            skeleton_descriptor_entry=descriptor_entry if resolved.get("skeletonname") is not None else None,
            skeleton_entry=resolved.get("skeletonname"),
            skeleton_variation_entry=resolved.get("skeletonvariationname"),
            morph_descriptor_entry=(
                descriptor_entry
                if resolved.get("morphtargetset") is not None or resolved.get("morphtargetsetname") is not None
                else None
            ),
            morph_target_entry=resolved.get("morphtargetset") or resolved.get("morphtargetsetname"),
            animation_constraint_entry=resolved.get("animationconstraintname"),
            socket_entry=resolved.get("socketfilename"),
            score=score,
            reason=f"prefabdata descriptor {descriptor_entry.path}",
            attempted_paths=tuple(dict.fromkeys(attempted)),
            blocking_errors=tuple(errors) if authored_descriptor is not None else (),
        )
        if resolution.skeleton_entry is not None:
            skeleton_candidates.append(resolution)
        if resolution.morph_target_entry is not None:
            morph_candidates.append(resolution)
        if best is None or (resolution.score, bool(resolution.skeleton_entry)) > (best.score, bool(best.skeleton_entry)):
            best = resolution
    if best is not None:
        with_morphs = _with_sibling_morph_context(best, morph_candidates)
        return _with_sibling_skeleton_context(with_morphs, skeleton_candidates)
    return SkeletonDescriptorResolution(
        attempted_paths=tuple(dict.fromkeys(attempted_all)),
        blocking_errors=tuple(errors),
    )


def _candidate_is_ambiguous(
    best: SkeletonResolveCandidate,
    other: SkeletonResolveCandidate,
    *,
    palette_mode: bool,
) -> bool:
    if palette_mode:
        return best.palette_hits == other.palette_hits and best.score == other.score
    return best.score == other.score and _candidate_confidence(best) == _candidate_confidence(other)


def _all_indexed_pab_candidates(
    *,
    archive_entries: Sequence[ArchiveEntry],
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]],
) -> Tuple[ArchiveEntry, ...]:
    result: list[ArchiveEntry] = []
    seen: set[str] = set()

    def add(entry: ArchiveEntry) -> None:
        if not str(getattr(entry, "path", "") or "").lower().endswith(".pab"):
            return
        normalized = _normalize_virtual_path(getattr(entry, "path", ""))
        if normalized and normalized.endswith(".pab") and normalized not in seen:
            seen.add(normalized)
            result.append(entry)

    for entry in chain(archive_entries, _matching_indexed_entries(
            archive_entries_by_basename, suffix=".pab")):
        add(entry)
    return tuple(result)


_FAMILY_DESCRIPTOR_READ_LIMIT = 64


def _family_rig_from_descriptors(
    model_path: str,
    tied_paths: set[str],
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    read_entry_data: Callable[[ArchiveEntry], bytes],
) -> str:
    """The tied skeleton the player family's prefab descriptors name, or "" without one clear answer.

    Humanoid rigs share bone names, so an orc, dwarf or goblin head's palette
    ties the player and several creature rigs. Every prefab descriptor of a
    ``character/prefab/1_pc/<NN>_<family>`` folder names one rig (orc, dwarf
    and goblin men ``phm_01.pab``, women ``phw_01.pab``). Prefab folders pad the
    family number that model folders do not (``09_pgm`` for ``9_pgm``).
    Creature families mix rigs per character; Refit settles those itself.

    NPC equipment (``character/model/3_npc/1_nhm``) has no skeleton of its own
    and its prefabs name none: it is worn by NPCs built on the player rigs, so
    an ``n<race>`` family is settled by its ``p<race>`` player family
    (``nhm`` by ``phm``, ``ngm`` by ``pgm``, ``ntm`` by ``ptm``).
    """
    parts = PurePosixPath(model_path).parts
    if len(parts) < 5 or parts[:2] != ("character", "model") or "_" not in parts[3]:
        return ""
    family = parts[3].split("_", 1)[1]
    if parts[2] == "3_npc" and npc_player_family(family):
        family = npc_player_family(family)
    elif parts[2] != "1_pc":
        return ""
    group = "1_pc"
    named: Counter[str] = Counter()
    read = 0
    for key, entries in (archive_entries_by_normalized_path or {}).items():
        path = PurePosixPath(_normalize_virtual_path(key))
        if (len(path.parts) < 5 or path.parts[:3] != ("character", "prefab", group)
                or path.parts[3].split("_", 1)[-1] != family or not path.name.endswith(".prefabdata_xml")):
            continue
        entry = next(iter(entries or ()), None)
        if entry is None:
            continue
        try:
            text = read_entry_data(entry).decode("utf-8", "ignore")
        except RunCancelled:
            raise
        except Exception:
            continue
        found = {
            _normalize_virtual_path(reference)
            for attribute, value in _prefabdata_xml_refs(text)
            if attribute.strip().lower() == "skeletonname"
            for reference in _descriptor_reference_paths(attribute, value)
        }
        named.update(found & tied_paths)
        read += 1
        if read >= _FAMILY_DESCRIPTOR_READ_LIMIT:
            break
    ranked = named.most_common(2)
    if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
        return ""
    return ranked[0][0]


def _descriptor_report_context(resolution: SkeletonDescriptorResolution) -> dict[str, str]:
    def entry_path(entry: Optional[ArchiveEntry]) -> str:
        return str(getattr(entry, "path", "") or "").replace("\\", "/")

    return {
        "descriptor_path": entry_path(resolution.descriptor_entry),
        "skeleton_descriptor_path": entry_path(resolution.skeleton_descriptor_entry),
        "skeleton_variation_path": entry_path(resolution.skeleton_variation_entry),
        "morph_descriptor_path": entry_path(resolution.morph_descriptor_entry),
        "morph_target_path": entry_path(resolution.morph_target_entry),
        "animation_constraint_path": entry_path(resolution.animation_constraint_entry),
        "socket_path": entry_path(resolution.socket_entry),
    }


def resolve_skeleton_for_model(
    model_entry: ArchiveEntry,
    archive_entries: Sequence[ArchiveEntry] = (),
    *,
    archive_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    archive_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    pac_data: bytes = b"",
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
) -> Tuple[Optional[ArchiveEntry], SkeletonResolveReport]:
    model_path = _normalize_virtual_path(getattr(model_entry, "path", ""))
    if model_path.endswith(_STATIC_MODEL_EXTENSIONS):
        # Static meshes store no bones. Searching a .pamlod for every rig's bone hashes
        # took up to 30 seconds and never found one.
        pac_data = b""
    descriptor_resolution = resolve_skeleton_descriptor_for_model(
        model_entry,
        archive_entries,
        archive_entries_by_normalized_path=archive_entries_by_normalized_path,
        archive_entries_by_basename=archive_entries_by_basename,
        read_entry_data=read_entry_data,
        pac_data=pac_data,
    )
    if descriptor_resolution.skeleton_entry is not None:
        selected = descriptor_resolution.skeleton_entry
        return selected, SkeletonResolveReport(
            model_path=model_entry.path.replace("\\", "/"),
            selected_path=selected.path.replace("\\", "/"),
            confidence="descriptor",
            reason=descriptor_resolution.reason,
            **_descriptor_report_context(descriptor_resolution),
            candidates=(
                SkeletonResolveCandidate(
                    path=selected.path.replace("\\", "/"),
                    score=descriptor_resolution.score,
                    reason=descriptor_resolution.reason,
                ),
            ),
            attempted_paths=descriptor_resolution.attempted_paths,
        )
    descriptor_attempted = tuple(descriptor_resolution.attempted_paths)
    expected_path = PurePosixPath(model_path).with_suffix(".pab").as_posix()
    expected_normalized = _normalize_virtual_path(expected_path)
    candidate_basenames = iter_pab_candidate_basenames(model_path)
    attempted: list[str] = []
    seen_attempted: set[str] = set()
    candidates: list[ArchiveEntry] = []
    seen_candidates: dict[str, int] = {}

    def remember(raw_path: object) -> None:
        normalized = _normalize_virtual_path(raw_path)
        if normalized and normalized not in seen_attempted:
            seen_attempted.add(normalized)
            attempted.append(str(raw_path or "").replace("\\", "/"))

    def add_candidate(entry: ArchiveEntry) -> None:
        normalized = _normalize_virtual_path(getattr(entry, "path", ""))
        if not normalized or not normalized.endswith(".pab"):
            return
        index = seen_candidates.get(normalized)
        if index is None:
            seen_candidates[normalized] = len(candidates)
            candidates.append(entry)
        elif archive_entry_load_priority(entry) > archive_entry_load_priority(candidates[index]):
            # A DLC or mod copy shares the base file's path and replaces it in game;
            # a basename group can list the base copy first.
            candidates[index] = entry

    remember(expected_path)
    if archive_entries_by_normalized_path is not None:
        for entry in tuple(archive_entries_by_normalized_path.get(expected_normalized, ()) or ()):
            add_candidate(entry)
    if archive_entries_by_basename is not None:
        for basename in candidate_basenames:
            remember(basename)
            for entry in tuple(archive_entries_by_basename.get(str(basename).lower(), ()) or ()):
                add_candidate(entry)
    if not candidates and archive_entries:
        wanted_basenames = {str(value).lower() for value in candidate_basenames}
        for entry in archive_entries:
            normalized = _normalize_virtual_path(getattr(entry, "path", ""))
            if normalized.endswith(".pab") and PurePosixPath(normalized).name in wanted_basenames:
                add_candidate(entry)
    if pac_data and read_entry_data is not None:
        for entry in _all_indexed_pab_candidates(
            archive_entries=archive_entries,
            archive_entries_by_basename=archive_entries_by_basename,
        ):
            add_candidate(entry)

    scored: list[SkeletonResolveCandidate] = []
    parse_errors: list[str] = []
    palettes = pac_bone_palette_candidates(pac_data) if pac_data.startswith(b"PAR ") else None
    own_rig = _own_folder_rig(model_path, archive_entries_by_basename)
    own_rig_path = _normalize_virtual_path(own_rig.path) if own_rig is not None else ""
    for entry in candidates:
        candidate_path = _normalize_virtual_path(entry.path)
        score = 0
        reasons: list[str] = []
        if candidate_path == expected_normalized:
            score += 100
            reasons.append("exact sibling path")
        if PurePosixPath(candidate_path).name in {str(value).lower() for value in candidate_basenames}:
            score += 32
            reasons.append("candidate basename")
        if getattr(entry, "pamt_path", None) == getattr(model_entry, "pamt_path", None):
            score += 10
            reasons.append("same package")
        shared_prefix = _shared_prefix_len(candidate_path, model_path)
        if shared_prefix:
            score += min(shared_prefix * 3, 24)
            reasons.append("shared path prefix")
        if candidate_path == own_rig_path:
            score += _OWN_FOLDER_RIG_SCORE
            reasons.append("the skeleton the model's folder is named after")
        if "skeleton" in PurePosixPath(candidate_path).parts:
            score += 8
            reasons.append("skeleton folder")

        bone_count = 0
        palette_hits = 0
        palette_misses = palette_size = 0
        if read_entry_data is not None:
            try:
                skeleton = parse_pab(read_entry_data(entry), entry.path)
                bone_count = len(getattr(skeleton, "bones", ()) or ())
                if not bone_count:
                    raise ValueError(f"PAB contains no parsed bones: {entry.path}")
                palette_hits = _skeleton_palette_hits(skeleton, pac_data, palettes=palettes)
                if palettes and not palette_hits:
                    palette_misses, palette_size = _nearest_palette_misses(skeleton, palettes)
                if (0 < palette_hits < _SHORT_PALETTE and candidate_path != own_rig_path
                        and not _short_palette_rig_is_near(candidate_path, model_path)):
                    reasons.append(f"{palette_hits} palette bone hash(es) in an unrelated rig")
                    palette_hits = 0
                if palette_hits:
                    score += 200 + min(120, palette_hits * 6)
                    reasons.append(f"{palette_hits} matching palette bone hash(es)")
            except RunCancelled:
                raise
            except Exception as exc:
                score -= 20
                reasons.append(f"parse failed: {exc}")
                parse_errors.append(f"{entry.path}: {exc}")
        scored.append(
            SkeletonResolveCandidate(
                path=entry.path.replace("\\", "/"),
                score=score,
                reason=", ".join(reasons) or "candidate",
                bone_count=bone_count,
                palette_hits=palette_hits,
                palette_misses=palette_misses,
                palette_size=palette_size,
            )
        )

    if not scored:
        return None, SkeletonResolveReport(
            model_path=model_entry.path.replace("\\", "/"),
            **_descriptor_report_context(descriptor_resolution),
            attempted_paths=tuple(dict.fromkeys((*descriptor_attempted, *attempted))),
            blocking_errors=(f"No PAB skeleton candidate could be resolved for {model_entry.path}.",),
        )

    palette_scored = [candidate for candidate in scored if candidate.palette_hits > 0]
    if palettes and not palette_scored:
        reason = (
            "; ".join(parse_errors[:3]) if len(parse_errors) == len(scored)
            else "None of the skeletons found has the bones this model uses."
        )
        return None, SkeletonResolveReport(
            model_path=model_entry.path.replace("\\", "/"),
            reason=reason,
            candidates=tuple(scored),
            **_descriptor_report_context(descriptor_resolution),
            attempted_paths=tuple(dict.fromkeys((*descriptor_attempted, *attempted))),
            blocking_errors=("None of the skeletons found has the bones this model uses.",),
        )
    ranked = palette_scored or scored
    ranked.sort(key=lambda candidate: (candidate.palette_hits, candidate.score, candidate.bone_count, -len(candidate.path)), reverse=True)
    scored.sort(key=lambda candidate: (candidate.score, candidate.palette_hits, candidate.bone_count, -len(candidate.path)), reverse=True)
    if len(ranked) > 1 and _candidate_is_ambiguous(ranked[0], ranked[1], palette_mode=bool(palette_scored)):
        family_rig = ""
        if palette_scored and read_entry_data is not None:
            top = ranked[0].palette_hits
            family_rig = _family_rig_from_descriptors(
                model_path,
                {_normalize_virtual_path(candidate.path) for candidate in palette_scored if candidate.palette_hits == top},
                archive_entries_by_normalized_path,
                read_entry_data,
            )
        if family_rig:
            selected = next(candidate for candidate in ranked if _normalize_virtual_path(candidate.path) == family_rig)
            return _candidate_entry_for_path(candidates, selected.path), SkeletonResolveReport(
                model_path=model_entry.path.replace("\\", "/"),
                selected_path=selected.path,
                confidence="family_descriptor",
                reason=f"{selected.reason}; the palette tie is settled by the skeleton its family's prefab descriptors name",
                **_descriptor_report_context(descriptor_resolution),
                candidates=tuple(scored),
                attempted_paths=tuple(dict.fromkeys((*descriptor_attempted, *attempted))),
            )
        confidence = "ambiguous_palette" if palette_scored else "ambiguous"
        return None, SkeletonResolveReport(
            model_path=model_entry.path.replace("\\", "/"),
            selected_path="",
            confidence=confidence,
            reason="Several skeletons fit this model equally well, so none was chosen.",
            candidates=tuple(scored),
            **_descriptor_report_context(descriptor_resolution),
            attempted_paths=tuple(dict.fromkeys((*descriptor_attempted, *attempted))),
            blocking_errors=("Several skeletons fit this model equally well.",),
        )
    selected_path = ranked[0].path
    selected_entry = _candidate_entry_for_path(candidates, selected_path)
    confidence = _candidate_confidence(ranked[0])
    return selected_entry, SkeletonResolveReport(
        model_path=model_entry.path.replace("\\", "/"),
        selected_path=selected_path,
        confidence=confidence,
        reason=ranked[0].reason,
        **_descriptor_report_context(descriptor_resolution),
        candidates=tuple(scored),
        attempted_paths=tuple(dict.fromkeys((*descriptor_attempted, *attempted))),
    )
