"""Dye assignments and material wiring use the same preparation for preview/export."""
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from cdmw.core.item_dye_material import material_dye_bindings, has_dye_wiring, copy_dye_materials, undyed_parts
from cdmw.core.partprefab_dye_table import parse_prefab_dye_row, encode_prefab_dye_row
from cdmw.core.structured_binary_editor import (
    append_table_rows,
    next_static_info_index,
    parse_pabgh_table,
    replace_table_row,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.new_item_acquisition_index import optional_pair
from cdmw.services.new_item_provenance import _stamp, StaleNewItemSource

_NO_REVISION = object()


@dataclass(frozen=True)
class DyeIndex:
    pair: object
    rows: object
    sources: object = None
    #: The game's DyeColorGroupInfo palettes (DyePaletteGroup), empty when unread.
    color_groups: tuple = ()


@dataclass(frozen=True)
class DyePaletteGroup:
    """One shipped dye colour group: its swatches as sRGB 0..1 triples."""

    key: int
    name: str
    colors: tuple
    blocked: bool = False


def palette_colours(raw):
    """The swatches of one ``_dyeColorDataList``: a u32 count, then per entry a 4-byte
    ``Color`` and a u32 condition key. ``Color`` is the engine's B, G, R, A order
    (`cdmw.domain.archives.prefab_values`). Malformed lists give (); repeats are dropped."""

    import struct

    from cdmw.domain.archives.prefab_values import color_from_bgra

    data = bytes(raw or b"")
    if len(data) < 4:
        return ()
    count = struct.unpack_from("<I", data)[0]
    if len(data) != 4 + 8 * count:
        return ()
    seen = []
    for index in range(count):
        red, green, blue, _alpha = color_from_bgra(data[4 + 8 * index: 8 + 8 * index])
        colour = (red / 255.0, green / 255.0, blue / 255.0)
        if colour not in seen:
            seen.append(colour)
    return tuple(seen)


def load_dye_palette(snapshot, *, stop_event=None):
    """The shipped dye colour groups (``dyecolorgroupinfo``), a DLC copy's row replacing
    the base row with its key. () when the game generation has no such table; a palette
    is a preview aid, so a table this decoder cannot read never fails the dye index."""

    from cdmw.core.static_table_records import FieldRule, StaticTableError, decode_static_table
    from cdmw.domain.archives.prefab_values import color_from_bgra
    from cdmw.services.new_item_tables import table_pairs

    groups = {}
    member_rules = {("DyeColorData", "_color"): FieldRule("uint", 4, 0, 0xFFFFFFFF, "Dye swatch BGRA color.")}
    try:
        pairs = table_pairs(snapshot, "dyecolorgroupinfo")
    except (AttributeError, KeyError, OSError, ValueError):
        return ()
    for pair in pairs:
        raise_if_cancelled(stop_event, "Dye palette cancelled.")
        try:
            table = decode_static_table("dyecolorgroupinfo", pair.header, pair.payload, member_rules=member_rules)
        except (StaticTableError, ValueError, KeyError):
            continue
        for record in table.records:
            try:
                field = record.field("_dyeColorDataList")
                blocked = bool(record.field("_isBlocked").value)
            except KeyError:
                continue
            key = str(record.name or "")
            colours = palette_colours(pair.payload[field.start:field.end])
            if not colours:
                seen = []
                for member in record.members:
                    if member.owner == "DyeColorData" and member.target[-1] == "_color" and member.end - member.start == 4:
                        red, green, blue, _alpha = color_from_bgra(pair.payload[member.start:member.end])
                        colour = (red / 255.0, green / 255.0, blue / 255.0)
                        if colour not in seen:
                            seen.append(colour)
                colours = tuple(seen)
            if colours:
                name = key.replace("_", " ").strip() or f"Dye group {record.key}"
                groups[record.key] = DyePaletteGroup(record.key, name, colours, blocked)
    return tuple(sorted(groups.values(), key=lambda group: group.name.casefold()))


def dye_mask_revision(path):
    return _stamp(Path(path))


def read_dye_mask(snapshot, path, *, expected_revision=_NO_REVISION):
    """Read one immutable worker input and pin it to the eventual export plan."""
    path = Path(path)
    before = dye_mask_revision(path)
    if expected_revision is not _NO_REVISION and before != expected_revision:
        raise StaleNewItemSource(f"Dye mask changed: {path}. Refresh the preview and build the plan again.")
    if snapshot.provenance:
        snapshot.provenance.pin_file(path)
    data = path.read_bytes()
    if dye_mask_revision(path) != before:
        raise StaleNewItemSource(f"Dye mask changed while reading: {path}.")
    if snapshot.provenance:
        snapshot.provenance.pin_file(path)
    from cdmw.core.dds_native import inspect_dds_native
    info = inspect_dds_native(data)
    if info.reason or not info.mip_levels:
        raise ValueError(info.reason or f"Invalid DDS dye mask: {path}")
    return data


def load_dye_index(snapshot, *, stop_event=None):
    cached = snapshot._authoring_indexes.get("dyes")
    if cached is not None:
        return cached
    pair = optional_pair(snapshot,"partprefabdyeslotinfo")
    raise_if_cancelled(stop_event,"Dye index cancelled.")
    from cdmw.services.new_item_tables import row_metadata
    rows = [parse_prefab_dye_row(raw, name=sk, key_layout=kl)
            for raw, sk, kl in row_metadata(snapshot, 'partprefabdyeslotinfo', stop_event=stop_event).values()]
    raise_if_cancelled(stop_event,"Dye index cancelled.")
    result = DyeIndex(pair,MappingProxyType({row.model_path.casefold():row for row in rows}),
                      MappingProxyType(dict(snapshot.row_sources['partprefabdyeslotinfo'])),
                      load_dye_palette(snapshot, stop_event=stop_event))
    snapshot._authoring_indexes["dyes"] = result
    return result


def prepare_dye_preview_table(index, row, parts):
    """Replace only the selected dye row in the disposable preview table."""
    pair = index.sources[row.key] if index.sources is not None else index.pair
    return replace_table_row(pair.payload, pair.header, row.key,
                             encode_prefab_dye_row(replace(row, submeshes=parts)),
                             string_key=row.string_key)


def _wired(bindings, name):
    wrappers = [wrapper for (_index,part),wrapper in bindings.items() if part == name]
    return bool(wrappers) and all(has_dye_wiring(wrapper) for wrapper in wrappers)


def prepare_dye_assignments(source_row, material, source_material, assignments, *, imported, mask_paths=None,
                            preserve_materials=False, model=""):
    if assignments == ():
        return (),material
    bindings = material_dye_bindings(material)
    targets = {name for _index,name in bindings}
    if assignments is None:
        source_bindings = None
        for part in source_row.submeshes:
            if _wired(bindings, part.name):
                continue
            if imported:
                return (),material
            # A template copy inherits the shipped row as the game ships it. Only
            # wiring an appearance edit removed makes the inherited row invalid.
            if source_bindings is None:
                source_bindings = material_dye_bindings(source_material)
            if _wired(source_bindings, part.name):
                raise ValueError(f"Cannot keep the template dyes for {model}: the edited material for {part.name} no longer has the template's dye wiring. Select this variant under Preview > Variant, then map its dye parts or click Clear dyes.")
        return source_row.submeshes,material
    if len({entry.target_submesh for entry in assignments}) != len(assignments):
        raise ValueError("A target submesh has more than one dye assignment.")
    sources = {part.name:part for part in source_row.submeshes}
    parts = []
    for assignment in assignments:
        if assignment.source_submesh not in sources or assignment.target_submesh not in targets:
            raise ValueError("A dye mapping must use exact source and target submesh names.")
        if len(assignment.slots) != 3 or any(not -1 <= slot <= 11 for slot in assignment.slots):
            raise ValueError("Dye channels require three supported slot indices.")
        if imported and assignment.target_submesh != assignment.source_submesh and not (mask_paths or {}).get(assignment.target_submesh):
            raise ValueError("A renamed imported dye part needs an explicit RGB mask for its UV layout.")
        parts.append(replace(sources[assignment.source_submesh], name=assignment.target_submesh,slots=assignment.slots))
    material = copy_dye_materials(material,source_material,assignments,mask_paths or {},
                                 preserve_materials=preserve_materials)
    return tuple(parts),material


def plan_variant_dye(planner,old_model,new_model,material,choice,imported):
    snapshot = planner.snapshot
    if snapshot.sources is None or "partprefabdyeslotinfo" not in snapshot.sources.tables:
        if choice is not None and choice.dyes != ():
            raise ValueError("The active game generation has no complete dye table.")
        return material
    index = load_dye_index(snapshot,stop_event=planner.stop_event)
    source = index.rows.get(old_model.casefold())
    assignments = choice.dyes if choice else None
    if source is None:
        if assignments:
            raise ValueError("This variant has no shipped dye preset to copy.")
        return material
    from cdmw.services.new_item_variants import xml_path
    source_material = snapshot.payload(xml_path(old_model))
    masks = {}
    dye_template_entry = None
    for ordinal,assignment in enumerate(assignments or ()):
        if not assignment.mask_path:
            continue
        if dye_template_entry is None:
            fallback_tex_path = ""
            try:
                template_mask_path = next(
                    (tex for tex in material_dye_bindings(source_material).values() if tex.textures.get("_colorBlendingMaskTexture")),
                    None,
                )
                if template_mask_path is not None:
                    fallback_tex_path = template_mask_path.textures.get("_colorBlendingMaskTexture", "")
            except ValueError:
                fallback_tex_path = ""
            dye_template_entry = (
                snapshot.entry(fallback_tex_path)
                if fallback_tex_path and snapshot.has_entry(fallback_tex_path)
                else (planner._dds_template_entry(old_model, planner.family.files)
                      if hasattr(planner, "_dds_template_entry") else snapshot.entry(old_model))
            )
        data = read_dye_mask(snapshot, assignment.mask_path)
        target = f"character/texture/{PurePosixPath(new_model).stem}_dye{ordinal}.dds"
        planner.add(dye_template_entry,target,data,f"Dye mask: {target}")
        masks[assignment.target_submesh] = target
    submeshes,material = prepare_dye_assignments(source,material,source_material,assignments,imported=imported,mask_paths=masks,
        preserve_materials=bool(choice and (choice.glow_parts or choice.translucency is not None or choice.shader_controls or choice.surface_settings)),
        model=PurePosixPath(old_model).name)
    undyed = sorted({part.name for part in submeshes} & undyed_parts(source_material)) if assignments else ()
    if undyed:
        planner.warnings.append(f"The template has no dye material for {', '.join(undyed)}, so dyes do not change it.")
    if imported and assignments is None and source.submeshes and not submeshes:
        warning = f"Template dyes were omitted for {old_model}: the imported materials do not support the template dye setup. Add explicit dye mappings to enable dyes."
        planner.warnings.append(warning)
        planner.log(warning)
    row = source.for_model(new_model,submeshes=submeshes)
    pair = index.pair
    body,header = planner.table_data(pair)
    table = parse_pabgh_table(header, payload=body)
    keys = {directory.row_id for directory in table.rows} | {value.key for value in index.rows.values()}
    if row.key in keys:
        raise ValueError("The new model's dye identity collides with an existing record.")
    if table.header_format == "indexed_3840":
        from cdmw.services.new_item_tables import sibling_table_pairs
        extra_pairs = sibling_table_pairs(snapshot, "partprefabdyeslotinfo", pair, planner.table_data)
        row = replace(row, static_info_index=next_static_info_index((body, header), *extra_pairs))
        body, header = append_table_rows(body, header, [encode_prefab_dye_row(row)], string_keys=[row.string_key])
    else:
        body, header = append_table_rows(body, header, [encode_prefab_dye_row(row)])
    planner.patch(pair.payload_entry,body,"DyeInfo: owned model/channel assignments")
    planner.patch(pair.header_entry,header,"DyeInfo directory")
    planner.manifest.setdefault("dyes",[]).append({"source_model":old_model,"model":new_model,"key":row.key,
        "submeshes":[{"name":part.name,"slots":list(part.slots),"tags":list(part.default.tags),
                      "property_overrides":[value.property_index for value in part.overrides]} for part in submeshes],"masks":masks})
    return material
