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


def apply_texture_overrides(
    planner,
    payload: bytes,
    overrides,
    *,
    pre_rename_paths=None,
    fallback_template=None,
) -> Tuple[bytes, set]:
    """Bind the overrides whose material this `.pac_xml` has per variant; returns (payload, applied keys)."""

    from cdmw.core.material_shader_controls import _write_parameter, edit_material_variants
    from cdmw.core.pac_xml_standard_material import find_material_wrappers
    from cdmw.core.pathc_format import PathcError, validate_dds_payload
    from cdmw.core.shader_texture_store import read_texture
    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_resource_copies import allocate_texture_path

    text, source_format = decode_pac_xml_payload(bytes(payload))
    rows = {(_fold(row.material), row.parameter): row for row in material_texture_rows(text)}
    pre_rename = {str(k).replace("\\", "/").casefold(): str(v) for k, v in (pre_rename_paths or {}).items()}
    sibling_dds_entry = None
    for row in rows.values():
        candidate_pre = pre_rename.get(row.path.replace("\\", "/").casefold(), "")
        for cand in (row.path, candidate_pre):
            if cand and cand.lower().endswith(".dds") and planner.snapshot.has_entry(cand):
                sibling_dds_entry = planner.snapshot.entry(cand)
                break
        if sibling_dds_entry is not None:
            break
    applied = set()
    added = getattr(planner, "texture_override_files", None)
    if added is None:
        added = planner.texture_override_files = {}
    targets_by_key = {}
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
            target = allocate_texture_path(planner, f"{planner.new_stem}_t{len(added):02d}", row.path)
            template_path = row.path if planner.snapshot.has_entry(row.path) else pre_rename.get(row.path.replace("\\", "/").casefold(), "")
            if template_path and planner.snapshot.has_entry(template_path):
                template_entry = planner.snapshot.entry(template_path)
            elif sibling_dds_entry is not None:
                template_entry = sibling_dds_entry
            elif fallback_template is not None:
                template_entry = fallback_template
            else:
                raise NewItemPlanError(f"{material}'s source texture {row.path} is not in the archives.")
            planner.add(template_entry, target, data, f"Texture override: {material} {parameter}")
            added[(key, digest)] = target
        targets_by_key[key] = target

    if not targets_by_key:
        return payload, applied

    def edit_variant(fragment: str):
        for wrapper in reversed(find_material_wrappers(fragment)):
            mat_key = _fold(wrapper.submesh_name)
            params_by_name = {
                param.name: param for param in wrapper.parameters if param.kind == "Texture" and param.texture_path
            }
            block = fragment[wrapper.start:wrapper.end]
            edited = False
            for (k_mat, parameter), target in targets_by_key.items():
                if k_mat != mat_key or parameter not in params_by_name:
                    continue
                own_param = params_by_name[parameter]
                block = _write_parameter(block, parameter, "Texture", target, own_param.item_id, static=False)
                applied.add((k_mat, parameter))
                edited = True
            if edited:
                fragment = fragment[:wrapper.start] + block + fragment[wrapper.end:]
        return fragment, None

    text, _ = edit_material_variants(text, edit_variant)
    return encode_pac_xml_text(text, source_format), applied


__all__ = [
    "COLOUR_PARAMETERS",
    "MaterialTextureRow",
    "apply_texture_overrides",
    "material_texture_rows",
    "normalize_overrides",
    "with_override",
    "without_override",
]
