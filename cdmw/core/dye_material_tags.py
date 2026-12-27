"""Change an existing PartPrefabDyeSlotInfo binding without rewiring its RGB slots."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from typing import Iterator, Mapping

from cdmw.core.partprefab_dye_table import (
    DyeTableError, PrefabDyeRow, encode_prefab_dye_row, parse_prefab_dye_row,
)
from cdmw.core.structured_binary_editor import parse_pabgh_table, replace_table_row

DYE_TABLE = "partprefabdyeslotinfo"
# Stable .cdpatch choice IDs. The game stores length-prefixed strings, never these IDs.
MATERIALS = ("cloth", "leather", "metal")
_CHANNELS = ("_tag[0]", "_tag[1]", "_tag[2]")


@dataclass(frozen=True, slots=True)
class DyeTag:
    part: int
    name: str
    property_index: int
    channel: int
    slot: int
    value: int

    @property
    def target(self) -> tuple:
        # Pin both the part and its slot. A reordered model or a changed slot after a
        # patch must not silently redirect a saved edit. Recipe names are bounded ASCII.
        part_id = ("_part_" + self.name if re.fullmatch(r"[a-zA-Z0-9_]{1,120}", self.name)
                   else "_id_" + hashlib.sha256(self.name.encode()).hexdigest())
        binding = "_default" if self.property_index == -1 else f"_property{self.property_index}"
        return ("_subMeshList", self.part, part_id, binding, "_slot", self.slot, _CHANNELS[self.channel])


def is_tag_target(target) -> bool:
    return (isinstance(target, tuple) and len(target) == 7 and target[0] == "_subMeshList"
            and type(target[1]) is int and target[1] >= 0
            and isinstance(target[2], str) and bool(re.fullmatch(r"_part_[a-zA-Z0-9_]{1,120}|_id_[0-9a-f]{64}", target[2]))
            and isinstance(target[3], str) and bool(re.fullmatch(r"_default|_property[0-9]+", target[3]))
            and target[4] == "_slot" and type(target[5]) is int and 0 <= target[5] <= 11
            and target[6] in _CHANNELS)


def tag_scope(target: tuple) -> tuple[str, int]:
    """The property and slot shared by channels within one model."""
    return target[3], target[5]


def tag_label(target, part_name="", *, slot="Slot", default="Default", prop="Property") -> str:
    name = part_name or (target[2].removeprefix("_part_") if target[2].startswith("_part_") else f"#{target[1] + 1}")
    look = default if target[3] == "_default" else f"{prop} {target[3].removeprefix('_property')}"
    channel = "RGB"[_CHANNELS.index(target[6])]
    return f"{channel} · {slot} {target[5]} · {look} · {name}"


def material_tags(row: PrefabDyeRow) -> Iterator[DyeTag]:
    """Only existing, active tags. Empty channels and other tag vocabularies stay intact."""
    for index, part in enumerate(row.submeshes):
        for binding in (part.default, *part.overrides):
            for channel, (slot, tag) in enumerate(zip(part.slots, binding.tags)):
                if slot >= 0 and tag in MATERIALS:
                    yield DyeTag(index, part.name, binding.property_index, channel, slot, MATERIALS.index(tag))


def change_material_tags(row: PrefabDyeRow, edits: Mapping[tuple, int]) -> PrefabDyeRow:
    """Match only targets this particular model exposes. An override has its own identity."""
    available = {tag.target: tag for tag in material_tags(row)}
    changes = {}
    for target, choice in edits.items():
        if not is_tag_target(target) or target not in available:
            raise DyeTableError(f"{row.string_key}: the selected dye material no longer matches an active channel.")
        if type(choice) is not int or not 0 <= choice < len(MATERIALS):
            raise DyeTableError("Choose cloth, leather or metal for an existing dye material.")
        tag = available[target]
        changes[tag.part, tag.property_index, tag.channel] = MATERIALS[choice]

    def update(index, binding):
        tags = tuple(changes.get((index, binding.property_index, channel), tag)
                     for channel, tag in enumerate(binding.tags))
        return replace(binding, tags=tags) if tags != binding.tags else binding

    parts = tuple(replace(part, default=update(index, part.default),
                          overrides=tuple(update(index, entry) for entry in part.overrides))
                  for index, part in enumerate(row.submeshes))
    return replace(row, submeshes=parts)


def apply_material_tags(header: bytes, body: bytes, edits: Mapping[tuple[int, tuple], int]) -> tuple[bytes, bytes]:
    """Rebuild each touched row once, including its directory offsets when a tag changes length."""
    by_key = {}
    for (key, target), value in edits.items():
        by_key.setdefault(key, {})[target] = value
    table = parse_pabgh_table(header, payload=body)
    original = body
    for entry, start, end in table.row_spans(len(original)):
        if entry.row_id not in by_key:
            continue
        raw = original[start:end]
        row = parse_prefab_dye_row(raw, name=entry.string_key, key_layout=table.key_layout)
        if row.key != entry.row_id or encode_prefab_dye_row(row) != raw:
            raise DyeTableError("The original dye row does not round-trip.")
        changed = change_material_tags(row, by_key.pop(row.key))
        body, header = replace_table_row(body, header, row.key, encode_prefab_dye_row(changed))
    if by_key:
        raise DyeTableError(f"Missing dye row {next(iter(by_key))}.")
    return header, body
