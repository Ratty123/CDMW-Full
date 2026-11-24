"""Morph & Refit Body-Hiding: point an outfit's components at a shrink tag.

The default writes only the outfit's own ``.prefab`` files: every
``SkinnedMeshComponent`` binding an output PAC gets the chosen shipped
``_shrinkTag``. Shipped tags differ in length, so the prefab goes through the
relocating rewriter, and only a prefab whose walk completes and is determined
is accepted; anything else is refused rather than guessed. The edited prefab is
decoded again and every field except those tags must read back unchanged.

A custom rule (Advanced) clones the chosen tag under an output-owned name with
receivers added or removed, and so ships the shared ``partshrinkdesc.xml``.

Game archives are only read. All of this is experimental in game.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
from pathlib import PurePosixPath

from cdmw.core.equipment_visibility import SHRINK_PATH, author_custom_shrink_rule, shrink_rules
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.body_hiding import CONFLICT_WARNING, BodyHidingChoice, ShrinkTagRule, grouped_shrink_tags

PREFAB_ROOT = "character/bin__/prefab/"
_MAX_PREFAB_BYTES = 16 * 1024 * 1024
_MESH_FIELDS = {"_skinnedMeshFile", "_skinnedMeshFileName"}


def _key(path: str) -> str:
    return str(path).replace("\\", "/").strip("/").casefold()


class BodyHidingRefused(ValueError):
    """The prefab cannot be retagged exactly."""


@dataclass
class PrefabShrinkRetag:
    data: bytes
    components: list[dict] = field(default_factory=list)


def component_tag_readout(data: bytes, model_path: str) -> tuple[dict, ...]:
    """Each component binding ``model_path`` with its current shrink tag (read-only)."""
    from cdmw.core.prefab_binary import decode_prefab_binary

    doc = decode_prefab_binary(data)
    target = _key(model_path)
    rows = []
    for obj in doc.objects:
        if obj.component_type != "SkinnedMeshComponent":
            continue
        if target not in {_key(value.text) for name, value in obj.values if name in _MESH_FIELDS}:
            continue
        tags = [value.text for name, value in obj.values if name == "_shrinkTag"]
        rows.append({"component": obj.name, "tags": tags})
    return tuple(rows)


def retag_prefab_shrink(prefab_path: str, data: bytes, model_paths: Sequence[str], new_tag: str) -> PrefabShrinkRetag:
    """Set ``_shrinkTag`` of every component binding ``model_paths``; refuse anything inexact."""
    from cdmw.core.prefab_binary import decode_prefab_binary, walk_is_determined
    from cdmw.core.prefab_binary_edit import PrefabEditError, PrefabPathEdit, rewrite_prefab_paths

    doc = decode_prefab_binary(data)
    if not doc.walk_complete:
        raise BodyHidingRefused(f"{prefab_path}: the prefab does not decode completely ({doc.walk_note or 'unknown'}).")
    if not walk_is_determined(data):
        raise BodyHidingRefused(f"{prefab_path}: the prefab's walk is not determined, so its pointers cannot be moved.")
    if doc.inferred_objects:
        raise BodyHidingRefused(f"{prefab_path}: the prefab has inferred components.")
    wanted = {_key(path) for path in model_paths}
    result = PrefabShrinkRetag(data)
    edits, expected = [], {}
    for index, obj in enumerate(doc.objects):
        if obj.component_type != "SkinnedMeshComponent":
            continue
        paths = {_key(value.text) for name, value in obj.values if name in _MESH_FIELDS}
        if not paths & wanted:
            continue
        if len(paths) != 1:
            raise BodyHidingRefused(f"{prefab_path}: component {obj.name} has ambiguous mesh bindings.")
        tags = [value for name, value in obj.values if name == "_shrinkTag"]
        if len(tags) != 1:
            raise BodyHidingRefused(
                f"{prefab_path}: component {obj.name} has {'no' if not tags else 'several'} _shrinkTag field(s); "
                "adding or merging a field is not supported.")
        old = tags[0].text
        result.components.append({"component": obj.name, "model_path": next(iter(paths)),
                                  "source_tag": old, "tag": new_tag})
        if old != new_tag:
            edits.append(PrefabPathEdit(tags[0].offset, old, new_tag))
            expected[index] = new_tag
    if not result.components:
        raise BodyHidingRefused(f"{prefab_path}: no SkinnedMeshComponent binds the outfit mesh.")
    if not edits:
        return result
    try:
        rewritten = rewrite_prefab_paths(data, tuple(dict.fromkeys(edits))).data
    except PrefabEditError as exc:
        raise BodyHidingRefused(f"{prefab_path}: {exc}") from exc
    after = decode_prefab_binary(rewritten)
    if not after.walk_complete or after.inferred_objects or len(after.objects) != len(doc.objects):
        raise BodyHidingRefused(f"{prefab_path}: the retagged prefab did not decode identically.")
    for index, (before, now) in enumerate(zip(doc.objects, after.objects, strict=True)):
        want = [(name, expected[index] if name == "_shrinkTag" and index in expected else value.text)
                for name, value in before.values]
        if (want != [(name, value.text) for name, value in now.values]
                or (before.component_type, before.name) != (now.component_type, now.name)):
            raise BodyHidingRefused(f"{prefab_path}: the shrink tag string is shared with another field; refusing.")
    result.data = rewritten
    return result


def custom_tag_name(pac_paths: Sequence[str], choice: BodyHidingChoice, known: set[str]) -> str:
    """An output-owned tag name no shipped rule uses."""
    taken = {name.casefold() for name in known}
    seed = "|".join(sorted(_key(path) for path in pac_paths)) + "|" + repr(choice.to_dict())
    for attempt in range(1000):
        digest = hashlib.sha256(f"{seed}|{attempt}".encode()).hexdigest()[:10]
        tag = f"CDMW_{choice.tag[:40]}_{digest}"
        if tag.casefold() not in taken:
            return tag
    raise ValueError("No unused custom shrink tag name is available.")


@dataclass(frozen=True)
class BodyHidingOutput:
    patches: tuple
    notes: tuple[str, ...]
    record: dict


def body_hiding_catalogue(shrink: bytes) -> tuple[tuple[str, tuple[ShrinkTagRule, ...]], ...]:
    """The grouped shipped-tag selector, read from the descriptor bytes."""
    return grouped_shrink_tags(shrink_rules(shrink))


def prepare_body_hiding(
    pac_paths: Sequence[str],
    choice: BodyHidingChoice,
    entries: Mapping[str, object],
    read: Callable[[object], bytes],
    *,
    stop_event=None,
    on_progress: Callable[[int, int], None] | None = None,
) -> BodyHidingOutput:
    """Plan prefab (and, for a custom rule, descriptor) patches for the outfit PACs."""
    if not pac_paths:
        raise ValueError("Body hiding needs at least one outfit PAC.")
    shrink_entry = entries.get(_key(SHRINK_PATH))
    if shrink_entry is None:
        raise ValueError(f"The mounted game has no {SHRINK_PATH}.")
    shrink = read(shrink_entry)
    rules = {rule.name: rule for rule in shrink_rules(shrink)}
    if choice.tag not in rules:
        raise ValueError(f"{choice.tag} is not a shipped shrink tag.")
    tag, patches, notes = choice.tag, [], [
        "Body hiding is experimental and needs in-game testing. The preview does not simulate shrink rules."]
    if choice.custom:
        tag = custom_tag_name(pac_paths, choice, set(rules))
        patches.append((shrink_entry, author_custom_shrink_rule(
            shrink, choice.tag, tag, choice.add_receivers, choice.remove_receivers)))
        notes.append(CONFLICT_WARNING)
    targets = {_key(path) for path in pac_paths}
    names = {PurePosixPath(path).name.encode() for path in targets}
    prefabs = sorted(path for path in entries if path.startswith(PREFAB_ROOT) and path.endswith(".prefab"))
    records, matched = [], set()
    for index, path in enumerate(prefabs):
        if index % 256 == 0:
            raise_if_cancelled(stop_event, "Body hiding lookup cancelled.")
            if on_progress:
                on_progress(index, len(prefabs))
        entry = entries[path]
        if int(getattr(entry, "orig_size", 0) or 0) > _MAX_PREFAB_BYTES:
            continue
        data = read(entry)
        lowered = data.lower()
        if not any(name in lowered for name in names):
            continue
        bound = {row["model_path"] for row in _bindings(data, targets)}
        if not bound:
            continue
        retag = retag_prefab_shrink(entry.path, data, sorted(bound), tag)
        matched |= bound
        if retag.data != data:
            patches.append((entry, retag.data))
        records.append({"prefab": entry.path, "components": retag.components})
    missing = sorted(targets - matched)
    if not records:
        raise ValueError("No prefab uses these meshes, so there is no shrink tag to change.")
    if missing:
        notes.append(f"No prefab binds {', '.join(PurePosixPath(p).name for p in missing)}; its body hiding is unchanged.")
    rule = rules[choice.tag]
    cut = choice.receivers(rule)
    notes.append(f"Hides: {', '.join(cut) or 'nothing'}.")
    record = {"experimental": True, "tag": tag, "choice": choice.to_dict(), "receivers": list(cut),
              "ships_descriptor": choice.custom, "prefabs": records}
    return BodyHidingOutput(tuple(patches), tuple(dict.fromkeys(notes)), record)


def _bindings(data: bytes, targets: set[str]) -> tuple[dict, ...]:
    from cdmw.core.prefab_binary import decode_prefab_binary

    try:
        doc = decode_prefab_binary(data)
    except Exception as exc:  # noqa: BLE001 - a mention we cannot read must refuse, not skip
        raise BodyHidingRefused(f"A prefab mentions this mesh but cannot be read: {exc}") from exc
    rows = []
    for obj in doc.objects:
        if obj.component_type != "SkinnedMeshComponent":
            continue
        for name, value in obj.values:
            if name in _MESH_FIELDS and _key(value.text) in targets:
                rows.append({"model_path": _key(value.text), "component": obj.name})
    return tuple(rows)


__all__ = [
    "BodyHidingOutput", "BodyHidingRefused", "PrefabShrinkRetag", "body_hiding_catalogue",
    "component_tag_readout", "custom_tag_name", "prepare_body_hiding", "retag_prefab_shrink",
]
