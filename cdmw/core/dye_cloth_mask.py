"""Clear only the Cloth_Ver2 mask bits selected by existing equipment dye edits."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from cdmw.core.dye_material_tags import MATERIALS, change_material_tags, material_tags
from cdmw.core.item_dye_material import material_dye_bindings
from cdmw.core.partprefab_dye_table import PrefabDyeRow
from cdmw.domain.pac_xml_editor import parse_pac_xml_payload


@dataclass(frozen=True, slots=True)
class ClothMaskChange:
    part: str
    before: int
    after: int

    @property
    def channels(self) -> str:
        return "".join(channel for i, channel in enumerate("RGB") if (self.before ^ self.after) & (1 << i))


def cloth_mask_targets(row: PrefabDyeRow, edits: Mapping[tuple, int]) -> dict[str, int]:
    """Collect original Cloth channels before opening any companion files."""
    change_material_tags(row, edits)  # Apply the table editor's exact target and value checks.
    names = Counter(part.name for part in row.submeshes)
    masks: dict[str, int] = {}
    for tag in material_tags(row):
        if (tag.target not in edits or MATERIALS[tag.value] != "cloth"
                or MATERIALS[edits[tag.target]] not in ("leather", "metal")):
            continue
        if row.submeshes[tag.part].overrides or names[tag.name] != 1:
            raise ValueError("Cloth shading needs a unique part with no dye overrides.")
        masks[tag.name] = masks.get(tag.name, 0) | (1 << tag.channel)
    return masks


def adjust_cloth_shading(
    payload: bytes, masks: Mapping[str, int],
) -> tuple[bytes, tuple[ClothMaskChange, ...]]:
    """Only clear explicit mask bits on active Cloth channels changed to Leather or Metal.

    In the inspected Cloth_Ver2 pixel shader, bits 1/2/4 select R/G/B of
    _colorBlendingMaskTexture for the cloth branch. These are not dye slot IDs.
    Never infer a property for a multi-look model or create an absent parameter.
    """
    if not masks:
        return payload, ()
    document = parse_pac_xml_payload(payload)
    bindings = material_dye_bindings(document.text)
    # Empty alternate looks do not appear in the material binding index.
    if len(re.findall(r"<ModelProperty\b", document.text)) != 1 or {index for index, _ in bindings} != {0}:
        raise ValueError("Cloth shading requires a single model property at index 0.")

    values = {}
    changes = []
    for name, bits in masks.items():
        wrapper = bindings.get((0, name))
        if wrapper is None:
            raise ValueError(f"No matching material for {name}.")
        if wrapper.shader != "SkinnedMeshCloth_Ver2" or not wrapper.textures.get("_colorBlendingMaskTexture"):
            continue
        fields = [field for field in document.fields
                  if field.group_label == name and field.parameter_name == "_clothMaskBit"]
        if not fields:
            continue
        field = fields[0]
        if (len(fields) != 1 or field.kind != "bitflag32" or field.shader_name != wrapper.shader
                or not field.explicit or not field.value.isdecimal()
                or field.value != wrapper.value("_clothMaskBit") or int(field.value) > 0xFFFFFFFF):
            raise ValueError(f"Cannot safely read _clothMaskBit for {name}.")
        before = int(field.value)
        after = before & ~bits
        if before != after:
            changes.append(ClothMaskChange(name, before, after))
            values[field.row_id] = str(after)
    return document.render(values).payload, tuple(changes)
