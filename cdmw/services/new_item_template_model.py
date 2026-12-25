"""Owned template copies: preserve geometry/material inputs except explicit edits."""

from pathlib import PurePosixPath
from dataclasses import dataclass, field, replace
import re

from cdmw.domain.cancellation import raise_if_cancelled


@dataclass
class TemplateMaterialFacts:
    parts: dict = field(default_factory=dict)
    shader_options: dict = field(default_factory=dict)
    shader_authored: dict = field(default_factory=dict)
    #: authored SkinnedMeshTranslucent (thickness, extinction) by model path and folded part name
    translucency: dict = field(default_factory=dict)
    #: texture rows (new_item_texture_overrides.MaterialTextureRow) by model path
    textures: dict = field(default_factory=dict)
    #: folded names of the parts with no colour texture of their own, and of those that cannot glow, by model path
    no_colour: dict = field(default_factory=dict)
    no_glow: dict = field(default_factory=dict)


def template_material_facts(snapshot, key, *, stop_event=None):
    from cdmw.core.pac_xml_emission import can_glow
    from cdmw.core.pac_xml_standard_material import authored_translucency_values, find_material_wrappers, wrapper_key
    from cdmw.core.material_shader_controls import equipment_authored_values, equipment_shader_options
    from cdmw.services.new_item_template_materials import parts_without_colour
    from cdmw.services.new_item_variants import xml_path

    try:
        family = snapshot.family(key)
    except ValueError:
        return TemplateMaterialFacts()
    facts = TemplateMaterialFacts()
    for item in family.files_for("pac"):
        raise_if_cancelled(stop_event)
        path = xml_path(item.path)
        if item.exists and snapshot.has_entry(path):
            text = snapshot.payload(path).decode("utf-8-sig")
            facts.parts[item.path.casefold()] = tuple((row.submesh_name, row.submesh_name)
                                                     for row in find_material_wrappers(text))
            raise_if_cancelled(stop_event)
            facts.shader_options[item.path.casefold()] = equipment_shader_options(text)
            try:
                facts.shader_authored[item.path.casefold()] = equipment_authored_values(text)
            except ValueError:
                # Ambiguous bindings already disable the experiments; show defaults.
                facts.shader_authored[item.path.casefold()] = {}
            facts.translucency[item.path.casefold()] = authored_translucency_values(text)
            from cdmw.services.new_item_texture_overrides import material_texture_rows
            facts.textures[item.path.casefold()] = material_texture_rows(text)
            bare = facts.no_colour[item.path.casefold()] = parts_without_colour(text, item.path)
            # The build prepares any other material for a glow from its colour texture.
            facts.no_glow[item.path.casefold()] = frozenset(
                name for row in find_material_wrappers(text) if (name := wrapper_key(row.submesh_name)) in bare and not can_glow(row))
    return facts


def transform_template_mesh(mesh, matrix):
    """Use the viewport's row-vector matrix without changing topology, UVs or skin."""
    if not matrix:
        return mesh
    import numpy as np
    from cdmw.domain.new_item.authoring_rules import validate_template_transform
    from cdmw.modding.mesh_deformer import clone_mesh_for_editing
    from cdmw.modding.mesh_totals import refresh_mesh_totals

    validate_template_transform(matrix)
    values = np.asarray(matrix, dtype=float).reshape(4, 4)
    copied = clone_mesh_for_editing(mesh)
    normal_matrix = np.linalg.inv(values[:3, :3]).T
    for part in copied.submeshes:
        positions = np.asarray(part.vertices, dtype=float)
        if not len(positions):
            continue
        transformed = positions @ values[:3, :3] + values[3, :3]
        part.vertices = [tuple(row) for row in transformed]
        for attribute in ("normals", "tangents"):
            original = getattr(part, attribute, ())
            if not original:
                continue
            directions = np.asarray([row[:3] for row in original]) @ (
                normal_matrix if attribute == "normals" else values[:3, :3]
            )
            if attribute == "tangents" and len(part.normals) == len(directions):
                normals = np.asarray(part.normals)
                directions -= normals * np.sum(directions * normals, axis=1)[:, None]
            directions /= np.maximum(np.linalg.norm(directions, axis=1)[:, None], 1e-12)
            setattr(part, attribute, [(*row, *original[index][3:]) for index, row in enumerate(directions)])
        low, high = transformed.min(axis=0), transformed.max(axis=0)
        part.source_bbox_min = tuple(low)
        part.source_bbox_extent = tuple(high - low)
    points = [point for part in copied.submeshes for point in part.vertices]
    if points:
        copied.bbox_min = tuple(min(point[axis] for point in points) for axis in range(3))
        copied.bbox_max = tuple(max(point[axis] for point in points) for axis in range(3))
    refresh_mesh_totals(copied)
    return copied


def transform_template_pac(payload, matrix, *, stop_event=None):
    """Transform every stored LOD without rebuilding topology or skin/cloth records."""
    import math
    import struct
    import numpy as np
    from cdmw.domain.new_item.authoring_rules import validate_template_transform
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal, _patch_pac_descriptor_bounds, _quantize_pac_u16

    validate_template_transform(matrix)
    values = np.asarray(matrix, dtype=float).reshape(4, 4)
    linear = values[:3, :3]
    normal_matrix = np.linalg.inv(linear).T
    try:
        levels = pac_cloth_lods(payload)
    except ValueError as exc:
        raise ValueError("Template placement requires complete independent PAC vertex records at every LOD.") from exc
    transformed, bounds = [], {}
    for mesh in levels:
        raise_if_cancelled(stop_event)
        for part in mesh.submeshes:
            if not part.vertices:
                continue
            positions = np.asarray(part.vertices) @ linear + values[3, :3]
            descriptor = part.source_descriptor_offset
            low, high = positions.min(axis=0), positions.max(axis=0)
            if descriptor in bounds:
                low, high = np.minimum(low, bounds[descriptor][0]), np.maximum(high, bounds[descriptor][1])
            bounds[descriptor] = low, high
            transformed.append((part, positions))
    result = bytearray(payload)
    for descriptor, (low, high) in tuple(bounds.items()):
        low = np.nextafter(low.astype(np.float32), np.float32(-np.inf))
        extent = np.nextafter((high - low).astype(np.float32), np.float32(np.inf))
        bounds[descriptor] = tuple(float(v) for v in low), tuple(float(v) for v in extent)
        _patch_pac_descriptor_bounds(result, descriptor, *bounds[descriptor])
    change_directions = not np.allclose(linear, np.eye(3) * linear[0, 0], rtol=0, atol=1e-12)
    for part, positions in transformed:
        low, extent = bounds[part.source_descriptor_offset]
        normals = np.asarray(part.normals) @ normal_matrix if change_directions else None
        if normals is not None:
            normals /= np.maximum(np.linalg.norm(normals, axis=1)[:, None], 1e-12)
        for index, (offset, point) in enumerate(zip(part.source_vertex_offsets, positions, strict=True)):
            if index % 4096 == 0:
                raise_if_cancelled(stop_event)
            struct.pack_into("<3H", result, offset, *(_quantize_pac_u16(point[i], low[i], extent[i]) for i in range(3)))
            if not change_directions:
                continue
            packed = struct.unpack_from("<I", payload, offset + 16)[0]
            lane = struct.unpack_from("<h", payload, offset + 6)[0]
            # Shipped shader decoding: signed magnitude X/Z in bytes 6..7,
            # Y in normal bits 0..9, handedness in bit 31 (positive-scale edits).
            tx, ty = abs(lane / 32767.0) * 2 - 1, (packed & 1023) / 511.5 - 1
            tz = math.sqrt(max(0, 1 - tx * tx - ty * ty)) * (-1 if lane < 0 else 1)
            tangent = np.asarray((tx, ty, tz)) @ linear
            tangent -= normals[index] * np.dot(tangent, normals[index])
            length = np.linalg.norm(tangent)
            if length > 1e-12:
                tangent /= length
                magnitude = max(0, min(32767, round((float(tangent[0]) + 1) * 16383.5)))
                struct.pack_into("<h", result, offset + 6, -magnitude if tangent[2] < 0 else magnitude)
                packed = (packed & ~1023) | max(0, min(1023, round((float(tangent[1]) + 1) * 511.5)))
            struct.pack_into("<I", result, offset + 16, _pack_pac_normal(tuple(normals[index]), packed))
    return bytes(result)


def is_placed_template(original, payload):
    """Whether a PAC is the template's own file with only its placement changed.

    :func:`transform_template_pac` rewrites each vertex's position and shading
    directions and the bounds they are measured in. Every other byte, the skin
    weights and cloth guides among them, must still be the game's.
    """
    from cdmw.modding.mesh_pac_builder import _patch_pac_descriptor_bounds
    from cdmw.modding.pac_cloth import pac_cloth_lods

    if len(payload) != len(original):
        return False
    try:
        levels = pac_cloth_lods(original)
    except ValueError:
        return False
    restored = bytearray(payload)
    for level in levels:
        for part in level.submeshes:
            if not part.vertices:
                continue
            _patch_pac_descriptor_bounds(restored, part.source_descriptor_offset,
                                         part.source_bbox_min, part.source_bbox_extent)
            for offset in part.source_vertex_offsets:
                restored[offset:offset + 8] = original[offset:offset + 8]
                restored[offset + 16:offset + 20] = original[offset + 16:offset + 20]
    return restored == original


def prepare_template_model(snapshot, paths, *, glow=None, translucency=None, shader_controls=(), transform=(), surface_settings=(), on_log=None, on_progress=None, stop_event=None):
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, rewrite_emission
    from cdmw.services.new_item_planning import ModelFiles, NewItemPlanError
    from cdmw.services.new_item_materials import encode_emissive_solid
    from cdmw.services.new_item_template_materials import restore_blank_variants, set_aside_blank_variants
    from cdmw.services.new_item_variants import xml_path

    if not paths:
        raise NewItemPlanError("The template has no editable model.")
    selected_glow = {name.casefold() for name in (glow.parts if glow else ())}
    selected_glass = {name.casefold() for name in (translucency.parts if translucency else ())}
    surface_names = {name.casefold() for name, _choice in surface_settings}
    selected_surface = {name.casefold() for name, choice in surface_settings if choice.wanted}
    found_glow, found_glass, found_controls = set(), set(), set()
    from cdmw.domain.mesh.shader_controls import EYE_COVER, validate_choices
    validate_choices(shader_controls, glow_parts=tuple(selected_glow), translucent_parts=tuple(selected_glass), equipment=True)
    side, geometry = {}, {}
    notes = ["Template geometry and authored materials retained with explicit appearance/placement edits."]
    if any(controls.shader == EYE_COVER.shader for _, controls in shader_controls):
        notes.append(EYE_COVER.note)
    solid = None
    for path in paths:
        raise_if_cancelled(stop_event)
        if on_log is not None:
            on_log(f"Preparing template model: {PurePosixPath(path).name}...")
        payload = snapshot.payload(path)
        if transform:
            payload = transform_template_pac(payload, transform, stop_event=stop_event)
        geometry[path] = payload
        xml = xml_path(path)
        if not snapshot.has_entry(xml):
            continue
        original = snapshot.payload(xml)
        text = original.decode("utf-8-sig")
        if selected_glass or selected_surface or selected_glow:
            text, blank_notes = set_aside_blank_variants(text, path, selected_glass | selected_surface, selected_glow)
            notes.extend(blank_notes)
        glass = {}
        surface_in_xml = set()
        wanted_surface_in_xml = set()
        has_emission = False
        for row in find_material_wrappers(text):
            name = row.submesh_name.casefold()
            if name in selected_glow:
                found_glow.add(name)
                if glow.rgb is not None and not row.textures.get("_emissiveIntensityTexture") and not row.textures.get("_emissiveProgressTexture"):
                    raise NewItemPlanError(f"{row.submesh_name}: RGB glow needs a source glow texture.")
            if name in selected_glass:
                found_glass.add(name)
                glass[name] = translucency.values_for(name)
            if name in surface_names:
                surface_in_xml.add(name)
            if name in selected_surface:
                wanted_surface_in_xml.add(name)
        if glass:
            from cdmw.services.new_item_template_materials import bake_template_translucency

            text, textures, baked_notes = bake_template_translucency(snapshot, text, path, glass, skip_absent=True,
                on_log=on_log, on_progress=on_progress, stop_event=stop_event)
            side.update(textures)
            notes.extend(baked_notes)
        surface_bake_parts = wanted_surface_in_xml - set(glass)
        if surface_bake_parts:
            from cdmw.services.new_item_template_materials import bake_template_surface

            text, textures, baked_notes = bake_template_surface(snapshot, text, path, surface_bake_parts,
                on_log=on_log, on_progress=on_progress, stop_event=stop_event)
            side.update(textures)
            notes.extend(baked_notes)
        if selected_glow and (selected_glow & {row.submesh_name.casefold() for row in find_material_wrappers(text)}):
            from cdmw.core.material_shader_controls import edit_material_variants
            from cdmw.core.pac_xml_emission import rewrite_emission_animation, rewrite_rgb_emission
            from cdmw.services.new_item_template_materials import bake_template_glow

            variant_glow = {}
            for row in find_material_wrappers(text):
                name = row.submesh_name.casefold()
                if name in selected_glow:
                    variant_glow[name] = (name, glow.hex_color(), glow.intensity)
            has_emission = bool(variant_glow)
            text, textures, baked_notes = bake_template_glow(snapshot, text, path, variant_glow,
                on_log=on_log, on_progress=on_progress, stop_event=stop_event)
            side.update(textures)
            notes.extend(baked_notes)
            # Validate against the source shader before switching it.
            text = rewrite_emission_animation(text, {name: glow.animation for name in variant_glow})

            def edit_variant_emission(fragment):
                nonlocal solid
                emission = {}
                for row in find_material_wrappers(fragment):
                    name = row.submesh_name.casefold()
                    if name not in selected_glow:
                        continue
                    texture = row.textures.get("_emissiveIntensityTexture", "")
                    if not texture and glow.rgb is not None:
                        texture = row.textures.get("_emissiveProgressTexture", "")
                        if not texture:
                            raise NewItemPlanError(f"{row.submesh_name}: RGB glow needs a source glow texture.")
                    if not texture:
                        if solid is None:
                            solid = encode_emissive_solid()
                        normalized_target = re.sub(r"character/model/", "character/texture/", path.replace("\\", "/"), count=1, flags=re.IGNORECASE)
                        texture = str(PurePosixPath(normalized_target).with_suffix("")) + "_cdmw_glow.dds"
                        side[texture] = solid
                    emission[name] = (texture, glow.hex_color(), glow.intensity)
                return (rewrite_emission(fragment, emission) if emission else fragment), None

            text, _ = edit_material_variants(text, edit_variant_emission)
            text = rewrite_rgb_emission(text, {name: (glow.rgb, glow.hex_color()) for name in variant_glow})
        if glass:
            from cdmw.services.translucency_surface import apply_translucency_surface

            sources = {key.casefold(): data for key, data in side.items()}
            def read_surface(path):
                return sources.get(path.casefold()) if path.casefold() in sources else (
                    snapshot.payload(path) if snapshot.has_entry(path) else None)
            try:
                text, textures = apply_translucency_surface(text, glass,
                    {name: translucency.surface_for(name) for name in glass}, path, read_surface, stop_event=stop_event)
                from cdmw.services.transparency_masks import apply_translucency_masks
                text, masked_files = apply_translucency_masks(text,
                    {name: translucency.mask_for(name) for name in glass}, path, read_surface,
                    stop_event=stop_event, on_log=on_log)
                textures.update(masked_files)
            except ValueError as exc:
                raise NewItemPlanError(str(exc)) from exc
            side.update(textures)
        if shader_controls:
            from cdmw.services.new_item_shader_controls import rewrite_new_item_shader_controls
            sources = {key.casefold(): data for key, data in side.items()}
            def read_shader_texture(texture):
                return sources.get(texture.casefold()) if texture.casefold() in sources else (
                    snapshot.payload(texture) if snapshot.has_entry(texture) else None)
            text, textures, matched = rewrite_new_item_shader_controls(text, shader_controls, path,
                read_shader_texture, stop_event=stop_event, allow_missing=True, on_log=on_log)
            side.update(textures)
            found_controls.update(matched)
        if has_emission or glass or shader_controls or surface_in_xml:
            side[xml] = (b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b"") + text.encode("utf-8")
    missing = (selected_glow - found_glow) | (selected_glass - found_glass) | ({name.casefold() for name, _ in shader_controls} - found_controls)
    if missing:
        raise NewItemPlanError("Template material bindings were not found: " + ", ".join(sorted(missing)))
    side.update({path: data for path, data in geometry.items() if path != paths[0]})
    model_files = ModelFiles(pac_data=geometry[paths[0]], side_files=side, material_route="template",
                             notes=tuple(notes))
    if surface_settings:
        from cdmw.services.new_item_surface import apply_surface_settings

        model_files = apply_surface_settings(
            model_files,
            surface_settings,
            read_fallback=lambda entry_path: snapshot.payload(entry_path) if snapshot.has_entry(entry_path) else None,
            stop_event=stop_event,
        )
    return replace(model_files, side_files={
        path: restore_blank_variants(data.decode("utf-8")).encode("utf-8") if path.casefold().endswith(".pac_xml") else data
        for path, data in model_files.side_files.items()})
