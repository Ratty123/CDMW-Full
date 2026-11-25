"""Per-part texture overrides for Create New Item (Appearance > texture maps).

A draft keeps each override as plain strings ``(material, parameter, digest)``: the
submesh's material wrapper name, the texture parameter (``_baseColorTexture`` ...) and
the replacement DDS's digest in this computer's shader texture store
(`cdmw.core.shader_texture_store`). Planning binds the replacement on that one
wrapper only, as a new item-owned file that keeps the source texture's kind suffix
(the registry and DMM classify a normal map or mask by it). DMM mod folders only;
nothing is dropped silently: an item package, a missing stored texture or a material
the model no longer has stops the plan with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Tuple

#: Parameters whose replacement may come from an ordinary image (encoded as BC7 colour).
#: Normal, material and mask maps need a DDS: BC7 colour encoding would corrupt them.
COLOUR_PARAMETERS = frozenset({"_baseColorTexture", "_emissiveTexture", "_colorTexture", "_diffuseTexture"})


@dataclass(frozen=True, slots=True)
class MaterialTextureRow:
    material: str
    parameter: str
    path: str
    item_id: str


def _fold(name: str) -> str:
    return str(name or "").strip().casefold()


def material_texture_rows(text: str) -> Tuple[MaterialTextureRow, ...]:
    """Every (material, texture parameter) the `.pac_xml` binds, first variant first."""

    from cdmw.core.pac_xml_standard_material import find_material_wrappers

    seen, rows = set(), []
    for wrapper in find_material_wrappers(text):
        for parameter in wrapper.parameters:
            if parameter.kind != "Texture" or not parameter.texture_path:
                continue
            key = (_fold(wrapper.submesh_name), parameter.name)
            if key in seen:
                continue
            seen.add(key)
            rows.append(MaterialTextureRow(wrapper.submesh_name, parameter.name, parameter.texture_path,
                                           parameter.item_id))
    return tuple(rows)


def normalize_overrides(overrides: Iterable) -> Tuple[Tuple[str, str, str], ...]:
    """Validated ``(material, parameter, digest)`` triples, one per material and parameter."""

    from cdmw.core.shader_texture_store import is_texture_digest

    out = {}
    for entry in overrides or ():
        if not isinstance(entry, (tuple, list)) or len(entry) != 3 or not all(isinstance(v, str) for v in entry):
            raise ValueError("A texture override is (material, parameter, digest).")
        material, parameter, digest = (value.strip() for value in entry)
        if not material or not parameter.startswith("_") or not is_texture_digest(digest):
            raise ValueError(f"Invalid texture override for {material or 'a part'}.")
        out[(_fold(material), parameter)] = (material, parameter, digest)
    return tuple(out.values())


def with_override(overrides, material: str, parameter: str, digest: str):
    """``overrides`` with this part's parameter replaced (or added)."""

    kept = [entry for entry in overrides if (_fold(entry[0]), entry[1]) != (_fold(material), parameter)]
    return normalize_overrides((*kept, (material, parameter, digest)))


def without_override(overrides, material: str, parameter: str):
    """``overrides`` with this part's parameter back on its source texture."""

    return tuple(entry for entry in overrides if (_fold(entry[0]), entry[1]) != (_fold(material), parameter))


def apply_texture_overrides(planner, payload: bytes, overrides) -> Tuple[bytes, set]:
    """Bind the overrides whose material this `.pac_xml` has; returns (payload, applied keys)."""

    from cdmw.core.pac_xml_surface_layer import bind_texture
    from cdmw.core.pathc_format import PathcError, validate_dds_payload
    from cdmw.core.shader_texture_store import read_texture
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_resource_copies import private_texture_path

    text = bytes(payload).decode("utf-8")
    rows = {(_fold(row.material), row.parameter): row for row in material_texture_rows(text)}
    applied = set()
    added = getattr(planner, "texture_override_files", None)
    if added is None:
        added = planner.texture_override_files = {}
    for material, parameter, digest in overrides:
        key = (_fold(material), parameter)
        row = rows.get(key)
        if row is None:
            continue
        try:
            data = read_texture(digest)
        except (OSError, ValueError) as exc:
            raise NewItemPlanError(
                f"The replacement {parameter} for {material} is not in this computer's texture store; "
                "choose the file again under Appearance > Texture maps.") from exc
        try:
            validate_dds_payload(data)
        except PathcError as exc:
            raise NewItemPlanError(f"The replacement {parameter} for {material} is not a usable DDS: {exc}") from exc
        target = added.get((key, digest))
        if target is None:
            target = private_texture_path(f"{planner.new_stem}_t{len(added):02d}", row.path)
            if not planner.snapshot.has_entry(row.path):
                raise NewItemPlanError(f"{material}'s source texture {row.path} is not in the archives.")
            planner.add(planner.snapshot.entry(row.path), target, data, f"Texture override: {material} {parameter}")
            added[(key, digest)] = target
        text, count = bind_texture(text, {row.material}, parameter, target, row.item_id)
        if not count:
            raise NewItemPlanError(f"The replacement {parameter} could not be bound on {material}.")
        applied.add(key)
    return text.encode("utf-8"), applied


__all__ = [
    "COLOUR_PARAMETERS",
    "MaterialTextureRow",
    "apply_texture_overrides",
    "material_texture_rows",
    "normalize_overrides",
    "with_override",
    "without_override",
]
