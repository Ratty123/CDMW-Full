"""PAB skeleton parser for Crimson Desert.

Parses .pab files to extract bone hierarchies with names, parent indices,
and transform matrices. Used to add armature data to PAC mesh exports.

PAB format (PAR v5.1):
  Header: 22 bytes (magic + version + hash + uint16 bone_count)
  [0x14] uint16: bone_count
  Per bone:
    [4B] bone_hash
    [1B] bone_name_length
    [Nb] bone_name (length-prefixed ASCII)
    [4B] parent_index (int32, -1 = root)
    [64B] bind_matrix (4x4 float32)
    [64B] inverse_bind_matrix (4x4 float32)
    [64B] local_bind_matrix (relative to the parent)
    [64B] inverse_local_bind_matrix
    [12B] scale (3 float32)
    [16B] rotation_quaternion (4 float32: x, y, z, w)
    [12B] position (3 float32)
"""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Optional

from .logging import get_logger

logger = get_logger("core.skeleton_parser")

PAR_MAGIC = b"PAR "
PAB_HEADER_SIZE = 0x16
PAB_BONE_FIXED_SIZE = 305  # hash + name_len + parent + 4 matrices + scale + rotation + position
_RIG_FAMILY_RE = re.compile(r"^(?:cd_)?([a-z0-9]+)_(\d{2})(?:_|$)")


@dataclass
class Bone:
    """A single bone in the skeleton hierarchy."""
    index: int = 0
    name: str = ""
    name_hash: int = 0
    parent_index: int = -1
    bind_matrix: tuple = ()       # 16 floats (4x4 row-major)
    inv_bind_matrix: tuple = ()   # 16 floats
    scale: tuple = (1.0, 1.0, 1.0)
    rotation: tuple = (0.0, 0.0, 0.0, 1.0)  # quaternion xyzw
    position: tuple = (0.0, 0.0, 0.0)
    file_offset: int = 0
    file_end: int = 0
    local_bind_matrix: tuple = ()      # row-major local * parent_global = global
    inv_local_bind_matrix: tuple = ()  # inverse of local_bind_matrix


@dataclass
class Skeleton:
    """Parsed skeleton with bone hierarchy."""
    path: str = ""
    bones: list[Bone] = field(default_factory=list)
    bone_count: int = 0
    tail_offset: int = 0
    tail_data: bytes = b""
    parser_mode: str = "fixed"
    parse_warning: str = ""
    source_header: bytes = b""  # Retain version/flags for independently decoded tail sections.

    def get_bone_by_name(self, name: str) -> Optional[Bone]:
        for b in self.bones:
            if b.name == name:
                return b
        return None

    def get_children(self, bone_index: int) -> list[Bone]:
        return [b for b in self.bones if b.parent_index == bone_index]

    def get_root_bones(self) -> list[Bone]:
        return [b for b in self.bones if b.parent_index == -1]


def _read_fixed_pab_bone(data: bytes, off: int, index: int) -> tuple[Bone, int]:
    start = off
    if off + PAB_BONE_FIXED_SIZE > len(data):
        raise ValueError(f"Bone {index} fixed record is truncated at 0x{off:X}.")

    bone = Bone(index=index, file_offset=start)
    bone.name_hash = struct.unpack_from("<I", data, off)[0]
    off += 4

    name_len = data[off]
    off += 1
    if off + name_len + 4 > len(data):
        raise ValueError(f"Bone {index} name is truncated at 0x{off:X}.")
    bone.name = data[off:off + name_len].decode("ascii", "replace")
    off += name_len

    bone.parent_index = struct.unpack_from("<i", data, off)[0]
    off += 4
    bone.bind_matrix = struct.unpack_from("<16f", data, off)
    off += 64
    bone.inv_bind_matrix = struct.unpack_from("<16f", data, off)
    off += 64
    bone.local_bind_matrix = struct.unpack_from("<16f", data, off)
    off += 64
    bone.inv_local_bind_matrix = struct.unpack_from("<16f", data, off)
    off += 64
    bone.scale = struct.unpack_from("<fff", data, off)
    off += 12
    bone.rotation = struct.unpack_from("<ffff", data, off)
    off += 16
    bone.position = struct.unpack_from("<fff", data, off)
    off += 12
    bone.file_end = off
    return bone, off


def _parse_pab_fixed(data: bytes, filename: str = "") -> Skeleton:
    if len(data) < PAB_HEADER_SIZE or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAB file: {data[:4]!r}")

    skeleton = Skeleton(path=filename, parser_mode="fixed", source_header=bytes(data[:PAB_HEADER_SIZE]))
    bone_count = struct.unpack_from("<H", data, 0x14)[0]
    skeleton.bone_count = bone_count
    if bone_count == 0:
        skeleton.tail_offset = PAB_HEADER_SIZE
        skeleton.tail_data = data[PAB_HEADER_SIZE:]
        return skeleton

    off = PAB_HEADER_SIZE
    for i in range(bone_count):
        bone, off = _read_fixed_pab_bone(data, off, i)
        skeleton.bones.append(bone)

    skeleton.tail_offset = off
    skeleton.tail_data = data[off:]
    return skeleton


def _parse_pab_legacy_scan(data: bytes, filename: str = "", warning: str = "") -> Skeleton:
    """Best-effort legacy parser retained for unknown/truncated variants."""
    if len(data) < 0x16 or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAB file: {data[:4]!r}")

    skeleton = Skeleton(path=filename, parser_mode="legacy_scan", parse_warning=warning)

    bone_count = data[0x14]
    skeleton.bone_count = bone_count

    if bone_count == 0:
        skeleton.tail_offset = 0x17
        skeleton.tail_data = data[0x17:]
        return skeleton

    off = 0x15
    off += 2

    for i in range(bone_count):
        if off + 8 >= len(data):
            break

        bone = Bone(index=i, file_offset=off)
        if off + 4 <= len(data):
            bone.name_hash = struct.unpack_from("<I", data, off)[0]

        off += 4
        name_start = off
        name_end = off
        while name_end < min(off + 128, len(data)):
            byte = data[name_end]
            if byte < 0x20 or byte > 0x7E:
                break
            name_end += 1
        bone.name = data[name_start:name_end].decode('ascii', 'replace')
        off = name_end

        # Parent index: find FFFFFFFF (root = -1) or a valid small int
        # The parent field immediately follows the name (possibly after null bytes)
        parent_found = False
        scan_end = min(off + 16, len(data) - 4)
        for scan in range(off, scan_end):
            val = struct.unpack_from('<i', data, scan)[0]
            if val == -1 or (0 <= val < bone_count):
                bone.parent_index = val
                off = scan + 4
                parent_found = True
                break
        if not parent_found:
            off = name_end + 4  # skip 4 bytes and hope

        # Transform data: 4 matrices (4x4 float each = 64 bytes) + scale + rotation + position
        # Total: 256 + 40 = 296 bytes minimum
        if off + 64 <= len(data):
            bone.bind_matrix = struct.unpack_from('<16f', data, off)
            off += 64

        if off + 64 <= len(data):
            bone.inv_bind_matrix = struct.unpack_from('<16f', data, off)
            off += 64

        # Preserve the local pair while retaining the legacy scan's bounds and
        # parser_mode warning; scanned transforms are not fixed-layout proof.
        if off + 128 <= len(data):
            bone.local_bind_matrix = struct.unpack_from('<16f', data, off)
            bone.inv_local_bind_matrix = struct.unpack_from('<16f', data, off + 64)
            off += 128

        # Scale (3 floats)
        if off + 12 <= len(data):
            bone.scale = struct.unpack_from('<fff', data, off)
            off += 12

        # Rotation quaternion (4 floats: x, y, z, w)
        if off + 16 <= len(data):
            bone.rotation = struct.unpack_from('<ffff', data, off)
            off += 16

        # Position (3 floats)
        if off + 12 <= len(data):
            bone.position = struct.unpack_from('<fff', data, off)
            off += 12

        # Skip any remaining padding/data to align with next bone hash
        # Next bone starts with a 4-byte hash before its name
        # Scan forward for next uppercase letter (bone name start)
        if i < bone_count - 1:
            while off < len(data) - 4:
                # Check if next bone name starts here (uppercase letter)
                if off + 5 < len(data) and 65 <= data[off + 4] <= 90:
                    break
                off += 1

        bone.file_end = off
        skeleton.bones.append(bone)

    skeleton.tail_offset = off
    skeleton.tail_data = data[off:]
    return skeleton


def parse_pab(data: bytes, filename: str = "") -> Skeleton:
    """Parse a .pab skeleton file.

    Returns a Skeleton with bone names, parent indices, and transforms.
    """
    if len(data) < PAB_HEADER_SIZE or data[:4] != PAR_MAGIC:
        raise ValueError(f"Not a valid PAB file: {data[:4]!r}")
    try:
        skeleton = _parse_pab_fixed(data, filename)
        if skeleton.bone_count > 0 and not skeleton.bones:
            raise ValueError("Fixed PAB parser recovered no bones.")
        logger.info(
            "Parsed PAB %s with fixed layout: %d/%d bones",
            filename,
            len(skeleton.bones),
            skeleton.bone_count,
        )
        return skeleton
    except Exception as exc:
        warning = f"Fixed PAB parser failed; used legacy scan fallback: {exc}"
        logger.warning("PAB %s: %s", filename, warning)
        skeleton = _parse_pab_legacy_scan(data, filename, warning=warning)
        logger.info(
            "Parsed PAB %s with legacy scan fallback: %d/%d bones",
            filename,
            len(skeleton.bones),
            skeleton.bone_count,
        )
        return skeleton


def find_matching_pab(pac_path: str, pamt_entries) -> Optional[str]:
    """Find a .pab file matching a .pac file path."""
    normalized_pac_path = str(pac_path or "").replace("\\", "/").strip().lower()
    exact_match_path = f"{PurePosixPath(normalized_pac_path).with_suffix('.pab').as_posix()}"
    candidate_basenames = iter_pab_candidate_basenames(normalized_pac_path)

    best_path: Optional[str] = None
    best_score = -1
    for entry in pamt_entries:
        entry_path = str(getattr(entry, "path", "") or "").replace("\\", "/").strip().lower()
        if not entry_path.endswith(".pab"):
            continue
        score = 0
        if entry_path == exact_match_path:
            score += 100
        entry_basename = PurePosixPath(entry_path).name
        if entry_basename in candidate_basenames:
            score += 25
        if score > best_score:
            best_score = score
            best_path = getattr(entry, "path", None)
    if best_score >= 0:
        return best_path
    return None


def is_skeleton_file(path: str) -> bool:
    """Check if a file is a skeleton file."""
    return os.path.splitext(path.lower())[1] == ".pab"


#: NPC families without a player family of the same name, and the player body
#: they wear: demon men the human male's (``phm_00_nude_*``), tall women the
#: human female's. Keep in step with ``NpcPlayerFamilyAliases`` in the archive
#: worker's ``ArchiveLookupService.cs``.
_NPC_PLAYER_FAMILY_ALIASES = {"ndem": "phm", "ntw": "phw"}

#: Further player rigs an NPC family's equipment can be skinned to. Some demon
#: gear carries the PDEM calf bones that only ``ppdm_01.pab`` holds.
_NPC_EXTRA_PLAYER_RIGS = {"ndem": ("ppdm",)}


def npc_player_family(npc_family: str) -> str:
    """The player family whose rig an NPC family wears (``nhm`` -> ``phm``), or ""."""
    family = str(npc_family or "").lower()
    if family in _NPC_PLAYER_FAMILY_ALIASES:
        return _NPC_PLAYER_FAMILY_ALIASES[family]
    return f"p{family[1:]}" if len(family) > 1 and family.startswith("n") else ""


def iter_pab_candidate_basenames(pac_path: str) -> tuple[str, ...]:
    normalized_path = str(pac_path or "").replace("\\", "/").strip().lower()
    stem = PurePosixPath(normalized_path).stem
    if not stem:
        return ()

    ordered: list[str] = []
    seen: set[str] = set()

    def _append(raw_value: str) -> None:
        candidate = str(raw_value or "").strip().lower()
        if not candidate:
            return
        if not candidate.endswith(".pab"):
            candidate = f"{candidate}.pab"
        if candidate in seen:
            return
        seen.add(candidate)
        ordered.append(candidate)

    _append(stem)

    tokens = [token for token in stem.split("_") if token]
    if len(tokens) >= 3 and tokens[0] == "cd":
        _append("_".join(tokens[:3]))
        _append("_".join(tokens[1:3]))

    rig_match = _RIG_FAMILY_RE.match(stem)
    if rig_match is not None:
        family_name = f"{rig_match.group(1)}_{rig_match.group(2)}"
        _append(family_name)
        _append(f"cd_{family_name}")

    path_parts = [part for part in PurePosixPath(normalized_path).parts if part]
    for part in path_parts:
        # NPC equipment embeds its player rig family inside a longer name,
        # for example cd_m0001_00_so_phw_ub_22002. These are candidates only;
        # the resolver must verify their PAC palette before attaching a rig.
        for token in part.split("_"):
            if 3 <= len(token) <= 5 and token.startswith("p") and token.isalpha():
                _append(f"{token}_01")
        class_match = re.match(r"^\d+_([a-z]{2,5})$", part)
        if class_match is not None:
            _append(f"{class_match.group(1)}_01")
            # NPC families (1_nhm, 2_nhw, 14_ntm) wear the player rig of the
            # same race (phm_01, phw_01, ptm_01) and ship no .pab of their own.
            if "3_npc" in path_parts and npc_player_family(class_match.group(1)):
                _append(f"{npc_player_family(class_match.group(1))}_01")
                for rig in _NPC_EXTRA_PLAYER_RIGS.get(class_match.group(1), ()):
                    _append(f"{rig}_01")
        if re.match(r"^cd_m\d{4}_", part):
            _append(part)
    if "character/model/1_pc/" in normalized_path:
        _append("identityskeleton")

    return tuple(ordered)


FALLBACK_PLAYER_PAB_BASENAMES: tuple[str, ...] = (
    "phm_01.pab",
    "phw_01.pab",
    "ptm_01.pab",
    "ppdm_01.pab",
    "identityskeleton.pab",
)

_DESCRIPTOR_FAMILY_ALIASES: dict[str, tuple[str, str]] = {
    "ndem": ("phm", "01_phm"),
    "ntw": ("phw", "02_phw"),
}


def iter_pab_lookup_basenames(pac_path: str) -> tuple[str, ...]:
    """Candidate ``.pab`` basenames for ``pac_path``, followed by player-rig fallbacks."""
    return tuple(dict.fromkeys((*iter_pab_candidate_basenames(pac_path), *FALLBACK_PLAYER_PAB_BASENAMES)))


def iter_pab_descriptor_paths(pac_path: str) -> tuple[str, ...]:
    """Candidate ``.prefabdata_xml`` skeleton descriptor paths for a ``character/model/`` PAC."""
    normalized = str(pac_path or "").replace("\\", "/").strip().strip("/").lower()
    if not normalized.endswith(".pac") or not normalized.startswith("character/model/"):
        return ()

    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        candidate = str(raw_path or "").replace("\\", "/").strip().strip("/").lower()
        if candidate and candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)

    _add(normalized.replace("/model/", "/prefab/", 1).removesuffix(".pac") + ".prefabdata_xml")

    parts = [part for part in PurePosixPath(normalized).parts if part]
    if len(parts) >= 4:
        folder = "/".join(parts[:-1])
        stem = PurePosixPath(normalized).stem
        separator = stem.rfind("_")
        if separator > 0 and stem[separator + 1 :].isdigit() and stem[:separator] == parts[-2]:
            _add(
                folder.replace("character/model/", "character/prefab/", 1)
                + f"/{stem[:separator]}_nude{stem[separator:]}.prefabdata_xml"
            )

    if len(parts) >= 5 and parts[2] in {"1_pc", "3_npc"}:
        family_parts = parts[3].split("_", 1)
        if len(family_parts) == 2 and family_parts[0].isdigit() and 2 <= len(family_parts[1]) <= 5 and family_parts[1].isalpha():
            number = int(family_parts[0])
            family = family_parts[1]
            player_family = ""
            folders: tuple[str, ...] = ()
            if parts[2] == "1_pc":
                player_family = family
                folders = tuple(dict.fromkeys((parts[3], f"{number:02d}_{family}")))
            elif family in _DESCRIPTOR_FAMILY_ALIASES:
                player_family, alias_folder = _DESCRIPTOR_FAMILY_ALIASES[family]
                folders = (alias_folder,)
            elif family.startswith("n"):
                player_family = "p" + family[1:]
                folders = tuple(dict.fromkeys((f"{number}_{player_family}", f"{number:02d}_{player_family}")))
            for folder_name in folders:
                for prefix in ("", "cd_"):
                    _add(f"character/prefab/1_pc/{folder_name}/nude/{prefix}{player_family}_00_nude_00_0001.prefabdata_xml")

    return tuple(ordered)
