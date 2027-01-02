"""Host validation and publication for Rust-owned hair authoring."""

from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import struct
from pathlib import PurePosixPath

from cdmw.domain.mesh.hair import HAIR_GUIDES_SOURCE, hair_asset_key, hair_material_path, hair_state_from_payload
from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, REPLACEMENT_POLICY
from cdmw.domain.hair_registration import validate_hair_stem
from cdmw.domain.hair_characters import HAIR_CHARACTERS, hair_character
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.services.mesh_replacement_import import initial_replacement_state, mesh_with_part_ids


def hair_target_supported(session):
    path = str(session.working_mesh.path).replace("\\", "/").casefold()
    return (session.mesh_format == "pac" and session.lod_index == 0
            and any(profile.accepts_hair(path) for profile in HAIR_CHARACTERS))


def validate_hair_donor(mesh, character="Damiane", lod_index=0):
    """Preflight the original PAC; never infer its layout from preview geometry."""
    from cdmw.modding.mesh_skinning import PAC_SKIN_WEIGHT_LAYOUT
    import math
    if lod_index != 0 or not hair_character(character).accepts_hair(mesh.path):
        raise ValueError("Choose a registered hairstyle for this character at LOD0.")
    if not mesh.submeshes or not any(p.vertices for p in mesh.submeshes):
        raise ValueError("The hairstyle has no editable geometry at LOD0.")
    if len(mesh.lod_levels) > 1:
        raise ValueError("This donor has additional PAC LODs requiring a verified hair LOD writer.")
    for part in mesh.submeshes:
        if not part.vertices:
            continue
        if part.source_vertex_stride != 40:
            raise ValueError(f"{part.name}: PAC vertex stride {part.source_vertex_stride} is unsupported; expected proven 40-byte.")
        if (part.source_skin_weight_layout != PAC_SKIN_WEIGHT_LAYOUT
                or len(part.bone_indices) != len(part.vertices) or len(part.bone_weights) != len(part.vertices)
                or any(not 1 <= len(weights) <= 8 or len(indices) != len(weights)
                       or any(type(index) is not int or index < 0 for index in indices)
                       or any(not math.isfinite(weight) or weight < 0 for weight in weights)
                       or sum(weights) <= 0
                       for indices, weights in zip(part.bone_indices, part.bone_weights))):
            raise ValueError(f"{part.name}: complete original PAC skin records are required.")


def _scaled_reference(snapshot, appearance, scale):
    import math
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("The mounted reference has an invalid component scale.")
    mesh = appearance.to_neutral(snapshot.mesh) if appearance is not None else copy.deepcopy(snapshot.mesh)
    for part in mesh.submeshes:
        part.vertices = [tuple(value * scale for value in point) for point in part.vertices]
    return mesh


def _reference_with_pose(appearance, snapshot, skeleton, pose):
    """Share bone transforms, retaining each PAC's own influence-slot palette."""
    if pose is None:
        return appearance
    from cdmw.modding.mesh_parser import resolve_pac_bone_palette
    palette = (appearance.bone_palette if appearance is not None
               else tuple(resolve_pac_bone_palette(snapshot.original_data, skeleton)))
    return replace(pose, bone_palette=palette)


def _shared_reference_pose(args):
    """A character has one pose: body globals with authored head overrides.

    The face PAC and the body's skull share boundary vertices and facial bones.
    Applying their PABCs independently opens that boundary even at equal scale.
    Head records take precedence, including explicitly authored bind transforms;
    bones absent from the head PABC retain the body's neck/shoulder adjustments.
    """
    head, body = args.get("_archive_neutral_appearance"), args.get("_body_neutral_appearance")
    if args.get("_body_snapshot") is None or (head is None and body is None):
        return None
    bones = tuple(getattr(args.get("_archive_skeleton"), "bones", ()))
    body_bones = tuple(getattr(args.get("_body_skeleton"), "bones", ()))
    signature = lambda items: [(b.name, b.parent_index, b.bind_matrix, b.inv_bind_matrix) for b in items]
    if not bones or signature(bones) != signature(body_bones):
        raise ValueError("Hair fitting requires face and body references from the same skeleton.")
    if any(len(pose.skin_matrices) != len(bones) for pose in (head, body) if pose is not None):
        raise ValueError("Hair reference transforms do not match the character skeleton.")
    base = body if body is not None else head
    matrices = list(base.skin_matrices)
    if head is not None:
        for index in head.authored_bone_indices:
            if not 0 <= index < len(bones):
                raise ValueError("Hair reference contains an invalid authored bone.")
            matrices[index] = head.skin_matrices[index]
    return replace(base, skin_matrices=tuple(matrices), authored_bone_indices=tuple(sorted({
        index for pose in (head, body) if pose is not None for index in pose.authored_bone_indices})))


def _head_component_scale(mesh, scale, skeleton, appearance, source_data, *, body=False):
    """HeadScale is local to the head joint, never a translation from the feet.

    CharacterScale is a common parent of head, body and hair. Authoring uses
    the donor PAC's units, so that common parent is cancelled for every part.
    All skinned references blend the scale by their original head-joint lineage.
    Scaling an entire face rigidly while blending the body opens the neck seam.
    """
    import math
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("The mounted reference has an invalid component scale.")
    if scale == 1.0:
        return mesh
    bones = tuple(getattr(skeleton, "bones", ()))
    heads = [bone for bone in bones if bone.name.casefold() in {"head", "bip01 head", "bip01_head"}]
    if len(heads) != 1:
        raise ValueError("The mounted character needs one resolved head joint for its authored scale.")
    head = heads[0]
    pivot = tuple(head.bind_matrix[12:15])
    if appearance is not None:
        pivot = appearance.bone_position(head.index, pivot)
    descendants = {head.index}
    for _ in bones:
        expanded = descendants | {b.index for b in bones if b.parent_index in descendants}
        if expanded == descendants:
            break
        descendants = expanded
    skinned = body or any(part.bone_indices or part.bone_weights for part in mesh.submeshes)
    if skinned:
        from cdmw.modding.mesh_parser import resolve_pac_bone_palette
        palette = appearance.bone_palette if appearance is not None else resolve_pac_bone_palette(source_data, skeleton)
    for part in mesh.submeshes:
        part_skinned = body or bool(part.bone_indices or part.bone_weights)
        if part_skinned and (len(part.bone_indices) != len(part.vertices) or len(part.bone_weights) != len(part.vertices)):
            raise ValueError("Head fitting requires complete reference skin weights.")
        vertices = []
        for i, point in enumerate(part.vertices):
            amount = (sum(weight for slot, weight in zip(part.bone_indices[i], part.bone_weights[i])
                          if 0 <= slot < len(palette) and palette[slot] in descendants) if part_skinned else 1.0)
            factor = 1.0 + (scale - 1.0) * amount
            vertices.append(tuple(pivot[axis] + (point[axis] - pivot[axis]) * factor for axis in range(3)))
        part.vertices = vertices
    return mesh


def _reference_geometry_identity(source, positions, triangles, references):
    """Appearance transforms can change the scalp while its PAC bytes stay equal."""
    digest = hashlib.sha256(source.encode("utf-8"))
    for mesh in [dict(positions=positions, triangles=triangles), *references]:
        digest.update(struct.pack("<QQ", len(mesh["positions"]), len(mesh["triangles"])))
        for point in mesh["positions"]:
            digest.update(struct.pack("<3d", *point))
        for face in mesh["triangles"]:
            digest.update(struct.pack("<3I", *face))
    return "hair-reference:" + digest.hexdigest()


def _connected_card_indices(part):
    if len(part.uvs) != len(part.vertices) or not part.faces:
        return []
    parents = list(range(len(part.vertices)))
    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index
    for a, b, c in part.faces:
        parents[find(b)] = find(a)
        parents[find(c)] = find(a)
    islands = {}
    for index in range(len(part.uvs)):
        islands.setdefault(find(index), []).append(index)
    return sorted(islands.values(), key=len, reverse=True)


def _uv_islands_for_part(part):
    valid, fallback = [], []
    for indices in _connected_card_indices(part):
        island = [part.uvs[i] for i in indices]
        u0, v0 = (min(uv[i] for uv in island) for i in range(2))
        u1, v1 = (max(uv[i] for uv in island) for i in range(2))
        if u1 - u0 <= .0001 or v1 - v0 <= .0001:
            continue
        rect = [float(u0), float(v0), float(u1), float(v1)]
        if -0.01 <= u0 <= 1.01 and -0.01 <= v0 <= 1.01 and -0.01 <= u1 <= 1.01 and -0.01 <= v1 <= 1.01:
            clamped = [max(0., min(1., value)) for value in rect]
            if clamped[2] - clamped[0] > .0001 and clamped[3] - clamped[1] > .0001:
                valid.append((len(island), clamped))
        else:
            fallback.append((len(island), rect))
    return valid, fallback


def _card_alpha(files, material, part):
    """Only sample the base color owned by this donor's exact material wrapper."""
    from io import BytesIO
    import numpy as np
    from PIL import Image
    from cdmw.core.pac_xml_standard_material import find_material_wrappers

    try:
        wrappers = find_material_wrappers(files.get(material, b"").decode("utf-8-sig"))
        paths = {hair_asset_key(row.textures.get("_baseColorTexture", "")) for row in wrappers
                 if row.submesh_name.casefold() == part.name.casefold()}
        if len(paths) != 1 or not (data := files.get(paths.pop())):
            return None
        with Image.open(BytesIO(data), formats=["DDS"]) as image:
            if "A" in image.getbands() and image.width * image.height <= 4096 ** 2:
                return np.asarray(image.getchannel("A")) >= 64
    except (OSError, ValueError, NotImplementedError, struct.error, Image.DecompressionBombError):
        # An unreadable optional preview cannot justify selecting a new strip.
        return None


def _generated_card_defaults(part, cap, files, material):
    """Infer direction from the end nearest the cap, even for an upswept style."""
    from collections import Counter
    import numpy as np

    positions = np.asarray(part.vertices)
    uvs = np.asarray(part.uvs)
    samples, strips = [], Counter()
    for ids in _connected_card_indices(part):
        if len(ids) < 4:
            continue
        uv = uvs[ids]
        u0, v0 = uv.min(axis=0)
        u1, v1 = uv.max(axis=0)
        span = v1 - v0
        if not (0 <= u0 < u1 <= 1 and 0 <= v0 < v1 <= 1 and span >= .35
                and .15 * span <= u1 - u0 <= .35 * span):
            continue
        points = positions[ids]
        # Average the end rows rather than a single corner of a wide card.
        samples.append((points[uv[:, 1] <= v0 + .1 * span].mean(axis=0),
                        points[uv[:, 1] >= v1 - .1 * span].mean(axis=0)))
        strips[tuple(map(float, (u0, v0, u1, v1)))] += 1
        if len(samples) >= 2048:
            break
    if len(samples) < 16:
        return {}
    scalp = np.asarray(cap.vertices)
    scalp = scalp[::max(1, (len(scalp) + 1023) // 1024)]
    high = low = 0
    for start in range(0, len(samples), 64):
        ends = np.asarray(samples[start:start + 64])
        distance = np.linalg.norm(ends[:, :, None, :] - scalp, axis=-1).min(axis=2)
        difference = distance[:, 0] - distance[:, 1]
        margin = .1 * np.linalg.norm(ends[:, 0] - ends[:, 1], axis=1)
        high += int(np.count_nonzero(difference > margin))
        low += int(np.count_nonzero(difference < -margin))
    if high < max(16, len(samples) * .25) or high < 9 * low:
        return {}

    defaults = {"tip_at_v_min": True}
    alpha = _card_alpha(files, material, part)
    if alpha is None:
        return defaults
    height, width = alpha.shape
    selected = []
    for rect, count in strips.most_common(64):
        if count < 2:
            break
        u0, v0, u1, v1 = rect
        mask = alpha[int(v0 * height):int(v1 * height), int(u0 * width):int(u1 * width)]
        if (min(mask.shape) < 12 or not .18 <= mask.mean() <= .80
                or max(mask[:, :3].mean(), mask[:, -3:].mean()) > .02):
            continue
        if any(all(abs(a - b) <= .02 for a, b in zip(rect, old)) for old in selected):
            continue
        selected.append(list(rect))
        if len(selected) == 12:
            break
    if len(selected) >= 2:
        defaults["starter_strips"] = selected
        if len(samples) >= 64:
            defaults["cards_per_guide"] = 3
    return defaults


def template_card_uv_rect(part):
    """Reuse an actual connected donor card's atlas region, not the whole atlas."""
    valid, fallback = _uv_islands_for_part(part)
    if valid:
        return list(valid[0][1])
    if fallback:
        return list(fallback[0][1])
    return [0., 0., 1., 1.]


def extract_donor_card_uv_presets(part, *, max_presets=12):
    """Cluster distinct valid connected strand UV strips from a donor submesh."""
    valid, fallback = _uv_islands_for_part(part)
    candidates = valid or fallback
    if not candidates:
        return []
    clustered = []
    for count, rect in candidates:
        if any(all(abs(a - b) <= 0.02 for a, b in zip(rect, existing)) for _, existing in clustered):
            continue
        clustered.append((count, rect))
    clustered.sort(key=lambda item: (round(item[1][1], 2), round(item[1][0], 2), -item[0]))
    clustered = clustered[:max_presets]
    total = len(clustered)
    rows = []
    for index, (_count, rect) in enumerate(clustered, 1):
        v_mid = (rect[1] + rect[3]) * 0.5
        pos = "Top" if v_mid < 0.33 else ("Middle" if v_mid < 0.67 else "Lower")
        label = f"Strip {index} ({pos})" if total > 1 else "Donor strip"
        rows.append({"label": label, "uv_rect": [round(value, 6) for value in rect]})
    return rows


def _is_scalp_cap_submesh(part):
    text = f"{getattr(part, 'name', '')} {getattr(part, 'material', '')}".casefold()
    return "hair_base" in text or "scalp" in text


def hair_ui_state(authoring):
    from cdmw.services.mesh_rust_authoring import _atomic_write_payload
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    state = session.hair_state
    available = hair_target_supported(session) and session.archive_refit_context is None
    result = {"available": available, "active": state is not None, "game_verified": False,
              "start_mode": authoring.hair_start_mode if available and state is None else "",
              "reason": "" if available else "Use Hair Tools to choose a playable character and a registered hairstyle at LOD0."}
    if state is not None:
        from cdmw.services.mesh_hair_output import material_texture_paths
        material_path = hair_material_path(state.payload["template"]["path"])
        output = session.replacement_state
        files = {hair_asset_key(f.path): f.data for f in (*output.dependencies, *output.companion_files)} if output else {}
        result["textures"] = list(material_texture_paths(files[material_path])[1]) if material_path in files else []
        result["texture_slots"] = hair_texture_slots(files[material_path], files) if material_path in files else []
        result["materials_ready"] = bool(result["textures"]) and all(path in files for path in result["textures"])
        source_mesh = (
            getattr(session, "source_coordinate_base_mesh", None)
            or getattr(session, "base_mesh", None)
            or getattr(session, "working_mesh", None)
        )
        uv_presets = {}
        if source_mesh is not None:
            for part_index, part in enumerate(getattr(source_mesh, "submeshes", ()) or ()):
                presets = extract_donor_card_uv_presets(part)
                if presets:
                    uv_presets[str(part_index)] = presets
        result["uv_presets"] = uv_presets
        result["revision"] = state.revision
        result["additive_problem"] = authoring.hair_additive_problem or ""
        cached = authoring.hair_file_cache
        if cached is None or cached[0] != state.canonical:
            reference = _atomic_write_payload(
                authoring.root, "hair-state.json", state.payload, data_type="hair_authoring_json",
                expected_root_identity=authoring.root_identity,
            )
            authoring.hair_file_cache = (state.canonical, reference)
        result["file"] = dict(authoring.hair_file_cache[1])
    return result


def hair_texture_slots(data, files):
    """Describe authored material parameters, never guess a role from a DDS suffix."""
    from types import SimpleNamespace
    from cdmw.services.mesh_hair_output import material_texture_paths
    from cdmw.services.mesh_rust_authoring import _material_input_texture_role
    root, paths = material_texture_paths(data)
    declared = set(paths)
    rows = []
    def visit(node, parameter="", material=""):
        if node.tag == "MaterialParameterTexture":
            parameter = node.get("_name", "")
        if node.tag in {"Material", "MaterialResource"}:
            material = node.get("_name", node.get("Name", material))
        path = hair_asset_key(node.get("_path", ""))
        if path in declared:
            role = _material_input_texture_role(SimpleNamespace(parameter_name=parameter))
            rows.append(dict(path=path, parameter=parameter, material=material,
                             role=role, available=path in files))
        for child in node:
            visit(child, parameter, material)
    visit(root)
    return rows


def _rewrite_hair_texture_bindings(mesh, logical, local, declared, files):
    from pathlib import Path
    from cdmw.services.mesh_rust_authoring import (
        _TEXTURE_RESOURCE_SPECS, _RUST_TEXTURE_PATH_NAME_COMPANIONS, _material_input_texture_role,
    )

    def normalized(value):
        return str(value or "").replace("\\", "/").casefold()

    digests, path_identities = {}, {}

    def identity(hints, source):
        hints = [normalized(value) for value in hints if value]
        exact = {hair_asset_key(value) for value in hints if not Path(value).is_absolute()
                 and "/" in value and value.endswith(".dds")}
        if exact:
            return next(iter(exact)) if len(exact) == 1 else None
        names = {PurePosixPath(value).name for value in (*hints, normalized(source))}
        matches = {path for path in declared if PurePosixPath(path).name in names}
        if matches:
            return next(iter(matches)) if len(matches) == 1 else None
        # Older drafts may retain only an opaque cache filename. Content can
        # identify that binding only when exactly one declared DDS owns it.
        key = normalized(source)
        if key not in path_identities:
            path = Path(source)
            match = None
            if path.is_absolute() and path.is_file() and path.stat().st_size <= 128 * 1024 * 1024:
                digest = hashlib.sha256(path.read_bytes()).digest()
                if not digests:
                    for name in declared:
                        if name in files:
                            digests.setdefault(hashlib.sha256(files[name].data).digest(), set()).add(name)
                owners = digests.get(digest, set())
                if len(owners) == 1:
                    match = next(iter(owners))
            path_identities[key] = match
        return path_identities[key]

    replacements = 0
    for part in mesh.submeshes:
        inputs = tuple(getattr(part, "preview_material_texture_inputs", ()) or ())
        parameters = tuple(getattr(part, "preview_material_parameters", ()) or ())
        aliases, scoped_aliases, updated = {}, {}, []
        for item in inputs:
            declared_parameters = [p.texture_path for p in (*item.material_parameters, *parameters)
                                   if item.parameter_name and p.parameter_name == item.parameter_name]
            owner = identity((item.source_texture_path, *declared_parameters, item.texture_name), item.source_dds_path)
            role = _material_input_texture_role(item)
            for value in (item.source_dds_path, item.preview_texture_path, item.source_texture_path):
                if value and Path(value).is_absolute():
                    key = normalized(value)
                    aliases.setdefault(key, set()).add(owner)
                    scoped_aliases.setdefault((role, key), set()).add(owner)
            if owner == logical:
                item = replace(item, source_texture_path=logical, source_dds_path=str(local), preview_texture_path=str(local))
                replacements += 1
            updated.append(item)
        for role, attributes in _TEXTURE_RESOURCE_SPECS:
            for attribute in attributes:
                value = str(getattr(part, attribute, "") or "")
                if not Path(value).is_absolute() or not value.casefold().endswith(".dds"):
                    continue
                owners = scoped_aliases.get((role, normalized(value)), aliases.get(normalized(value)))
                if owners is not None:
                    owner = next(iter(owners)) if len(owners) == 1 else None
                else:
                    name = _RUST_TEXTURE_PATH_NAME_COMPANIONS.get(attribute, "texture")
                    owner = identity((getattr(part, name, ""),), value)
                if owner == logical:
                    setattr(part, attribute, str(local))
                    paired = attribute.replace("_dds_path", "_path")
                    if paired != attribute and hasattr(part, paired):
                        setattr(part, paired, str(local))
                    replacements += 1
        if inputs:
            part.preview_material_texture_inputs = tuple(updated)
    return replacements


def hair_texture_command(authoring, args, stop_event, *, export=False):
    """DDS edits use captured logical material paths and one reversible transaction."""
    from pathlib import Path
    from cdmw.services.mesh_hair_output import encode_dds_like, validate_hair_dds
    from cdmw.core.pathc_format import dds_shape
    from cdmw.core.temp_cache import app_temp_cache_path, app_temp_cache_build
    from cdmw.services.atomic_file_service import atomic_write_bytes

    service, sid = authoring.shadow_service, authoring.shadow_session_id
    snapshot = service.capture_export_snapshot(sid, stop_event=stop_event)
    if snapshot.hair_state is None or snapshot.replacement_state is None:
        raise ValueError("Start Hair authoring before editing its textures.")
    logical = hair_asset_key(str(args.get("texture_path", "")))
    state = hair_ui_state(authoring)
    declared = set(state.get("textures", ()))
    if logical not in declared:
        raise ValueError("Choose a texture declared by this hairstyle's material.")
    output = snapshot.replacement_state
    files = {hair_asset_key(f.path): f for f in (*output.dependencies, *output.companion_files)}
    before = files.get(logical)
    if before is None:
        raise ValueError("The required hair DDS was not captured from the archive.")
    if export:
        data = before.data
    else:
        source = Path(str(args.get("_dds_path", "")))
        if not source.is_file() or not 1 <= source.stat().st_size <= 128 * 1024 * 1024:
            raise ValueError("Choose an existing image or DDS file smaller than 128 MiB.")
        data = source.read_bytes()
        if source.suffix.lower() != ".dds" or data[:4] != b"DDS " or dds_shape(data) != dds_shape(before.data):
            # An image, or a DDS of another size or format, is re-encoded to the
            # template's layout, as the barber icon is.
            data = encode_dds_like(source, before.data, stop_event=stop_event)
    validate_hair_dds(data, logical)
    if dds_shape(data) != dds_shape(before.data):
        raise ValueError("Keep the template DDS dimensions, format and mip count when editing hair textures.")
    authoring._raise_if_cancelled(stop_event)
    if export:
        key = hashlib.sha256(logical.encode() + data).hexdigest()
        local = app_temp_cache_path("mesh_hair_textures", key, PurePosixPath(logical).name)
        with app_temp_cache_build(local):
            local.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(local, data)
        authoring._raise_if_cancelled(stop_event)
        return {"hair_texture_source": str(local), "texture_path": logical}
    base_map = any(slot["path"] == logical and slot["role"] == "base_color" for slot in state["texture_slots"])
    _commit_hair_textures(authoring, snapshot, {logical: data}, declared, stop_event, "Apply hair DDS",
                          update_tint_source=base_map)
    return {"texture_path": logical}


def _commit_hair_textures(authoring, snapshot, updates, declared, stop_event, label, *, update_tint_source=False):
    from cdmw.core.temp_cache import app_temp_cache_path, app_temp_cache_build
    from cdmw.services.atomic_file_service import atomic_write_bytes
    from cdmw.domain.mesh.replacement import ReplacementFile
    service, sid = authoring.shadow_service, authoring.shadow_session_id
    output = snapshot.replacement_state
    files = {hair_asset_key(f.path): f for f in (*output.dependencies, *output.companion_files)}
    candidate = mesh_with_part_ids(snapshot, output)
    companions = {hair_asset_key(file.path): file for file in output.companion_files}
    for logical, data in updates.items():
        authoring._raise_if_cancelled(stop_event)
        key = hashlib.sha256(logical.encode() + data).hexdigest()
        local = app_temp_cache_path("mesh_hair_textures", key, PurePosixPath(logical).name)
        with app_temp_cache_build(local):
            local.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(local, data)
        if not _rewrite_hair_texture_bindings(candidate, logical, local, declared, files):
            raise ValueError("The DDS has no resolved preview binding. Reload the hair with its complete material dependencies.")
        companions[logical] = ReplacementFile(logical, data)
    if update_tint_source:
        # Explicit imports become the untinted source for subsequent picker
        # changes. The same immutable transaction retains it in drafts and undo.
        sources = {hair_asset_key(file.path): file for file in output.dependencies}
        for path, data in updates.items():
            sources[path] = replace(sources[path], data=data) if path in sources else companions[path]
        output = replace(output, dependencies=tuple(sources.values()))
    state = snapshot.hair_state.payload
    state["revision"] += 1
    prepared = service.prepare_working_mesh_replacement(sid, candidate,
        replacement_state=replace(output, companion_files=tuple(companions.values()), revision=output.revision + 1),
        hair_state=hair_state_from_payload(state), replace_hair_state=True, validation_output_policy=REPLACEMENT_POLICY)
    authoring._raise_if_cancelled(stop_event)
    service.commit_prepared_working_mesh_replacement(prepared, history_action="hair_texture", history_label=label,
        output_policy=REPLACEMENT_POLICY, require_reversible_history=True)


def hair_color_command(authoring, args, stop_event):
    """Recolour every declared base map together, retaining support maps and slots."""
    import math
    from cdmw.services.mesh_hair_color import recolor_hair_dds
    rgb = args.get("color")
    if (not isinstance(rgb, list) or len(rgb) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in rgb)):
        raise ValueError("Choose a finite RGB hair color between 0 and 1.")
    snapshot = authoring.shadow_service.capture_export_snapshot(authoring.shadow_session_id, stop_event=stop_event)
    if snapshot.hair_state is None or snapshot.replacement_state is None:
        raise ValueError("Start Hair authoring before changing its color.")
    state = hair_ui_state(authoring)
    slots = state["texture_slots"]
    paths = {row["path"] for row in slots if row["role"] == "base_color"}
    if not paths:
        raise ValueError("This hairstyle has no declared base-color slot. Edit its DDS explicitly in Texture Editor.")
    if any(row["path"] in paths and row["role"] != "base_color" for row in slots):
        raise ValueError("A color DDS also supplies another material role; edit that texture explicitly.")
    if not state["materials_ready"]:
        raise ValueError("Reload the hairstyle with all its required material textures before recoloring.")
    output = snapshot.replacement_state
    # A color picker sets a color; repeatedly applying it must not multiply the
    # previous tint, lose strand detail, or make black impossible to recolor.
    files = {hair_asset_key(f.path): f for f in output.dependencies}
    if not paths.issubset(files):
        raise ValueError("Reload the hairstyle to recover its original color textures.")
    updates = {path: recolor_hair_dds(files[path].data, rgb, stop_event) for path in sorted(paths)}
    _commit_hair_textures(authoring, snapshot, updates, set(state["textures"]), stop_event, "Change hair color")
    return {"textures_changed": len(updates)}


def setup_hair(authoring, args, stop_event):
    """The archive loader has prepared the explicit reference on this worker."""
    result = prepare_hair_setup(authoring.shadow_service, authoring.shadow_session_id, args, stop_event,
                                neutral_appearance=authoring.neutral_appearance)
    # Check the donor once, as Add New Barber Hairstyle will, before any grooming.
    entry = args.get("_target_entry")
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    if entry is not None and session.hair_state is not None and authoring.hair_additive_problem is None:
        from cdmw.services.mesh_hair_output import additive_donor_problem
        template = session.hair_state.payload["template"]
        authoring.hair_additive_problem = additive_donor_problem(entry, template["path"], template["character"],
                                                                 stop_event)
    return result


def prepare_hair_setup(service, session_id, args, stop_event, *, neutral_appearance=None, neutral_coordinates=True):
    """Validate and commit setup to an isolated session before replacing a scene."""
    from cdmw.domain.cancellation import raise_if_cancelled
    raise_if_cancelled(stop_event, "Hair setup cancelled")
    session = service._session(session_id)
    character = args.get("character") or (session.hair_state.payload["template"]["character"] if session.hair_state else "Damiane")
    profile = hair_character(character)
    if not hair_target_supported(session) or session.archive_refit_context is not None:
        raise ValueError("Hair creation needs a registered player hair PAC without active Morph & Refit.")
    if not profile.accepts_hair(session.working_mesh.path):
        raise ValueError("The selected hairstyle does not belong to this character's hair family.")
    incoming = args.get("_archive_snapshot")
    if incoming is None:
        raise ValueError("Choose the reference head through the archive picker.")
    head = args["_archive_entry"]
    path = head.path.replace("\\", "/").casefold()
    if not profile.accepts_reference(path, "head"):
        raise ValueError("Choose a head from the selected character's mounted appearance.")
    shared_pose = _shared_reference_pose(args)
    appearance = _reference_with_pose(args.get("_archive_neutral_appearance"), incoming,
                                     args.get("_archive_skeleton"), shared_pose)
    head_scale = float(args.get("_head_scale", 1.0))
    reference = _head_component_scale(_scaled_reference(incoming, appearance, 1.0), head_scale,
        args.get("_archive_skeleton"), appearance, incoming.original_data)
    positions, triangles = [], []
    detail_positions, detail_triangles = [], []
    for part in reference.submeshes:
        name = (part.name + " " + part.material).casefold()
        if any(word in name for word in ("eyecover", "eye_cover")):
            # These fitted caps follow the eyelid opening. The game's separate
            # eyeballs contain raised iris/lens geometry for its eye shaders.
            first = len(detail_positions)
            detail_positions.extend([list(p) for p in part.vertices])
            detail_triangles.extend([[first + i for i in face] for face in part.faces])
            continue
        if any(word in name for word in ("eyelash", "eyebrow")):
            continue
        first = len(positions)
        positions.extend([list(p) for p in part.vertices])
        triangles.extend([[first + i for i in face] for face in part.faces])
    identity = path + ":" + hashlib.sha256(incoming.original_data).hexdigest()
    face_count = len(triangles)
    if not positions or not triangles:
        raise ValueError("The head reference has no usable scalp surface.")
    bounds_min = [min(p[i] for p in positions) for i in range(3)]
    bounds_max = [max(p[i] for p in positions) for i in range(3)]
    center = [(a + b) * .5 for a, b in zip(bounds_min, bounds_max)]
    height = max(bounds_max[1] - bounds_min[1], .01)
    radius = max(.001, max(bounds_max[0] - bounds_min[0], bounds_max[2] - bounds_min[2]) * .5)
    collisions = [dict(a=[center[0], bounds_min[1] + radius, center[2]],
                       b=[center[0], bounds_max[1] - radius, center[2]], radius=radius, follows_head=True)]
    references = session.hair_state.payload.get("references", []) if session.hair_state is not None else []
    body = args.get("_body_snapshot")
    if body is not None:
        body_path = str(args["_body_archive_entry"].path).replace("\\", "/").casefold()
        if not profile.accepts_reference(body_path, "body"):
            raise ValueError("Choose the selected character's base body for the neck and shoulder reference.")
        appearance = _reference_with_pose(args.get("_body_neutral_appearance"), body,
                                         args.get("_body_skeleton"), shared_pose)
        mesh = _head_component_scale(_scaled_reference(body, appearance, 1.0), head_scale,
            args.get("_body_skeleton"), appearance, body.original_data, body=True)
        vertices, faces = [], []
        collision_vertices, collision_faces = [], []
        cutoff = bounds_min[1] - height * .9
        neck_top = bounds_min[1]
        for part in mesh.submeshes:
            # The separate head PAC can be only a face mask. The base body's
            # crown/back completes the scalp; keep its neck/shoulders separate.
            # Keep the complete upper body surface. A front/back bounding-box
            # cut drops temples and sides of the skull, leaving the seam joiner
            # to stretch broad artificial triangles across the missing anatomy.
            scalp_faces = [face for face in part.faces
                if sum(part.vertices[i][1] for i in face) / 3 >= neck_top]
            scalp_indices = sorted({i for face in scalp_faces for i in face})
            scalp_map = {index: i + len(positions) for i, index in enumerate(scalp_indices)}
            positions.extend([list(part.vertices[i]) for i in scalp_indices])
            triangles.extend([[scalp_map[i] for i in face] for face in scalp_faces])
            # Keep the lower body once; the face perimeter is joined below.
            scalp_face_set = set(tuple(face) for face in scalp_faces)
            body_faces = [face for face in part.faces if tuple(face) not in scalp_face_set
                          and sum(part.vertices[i][1] for i in face) / 3 <= neck_top]
            body_indices = sorted({i for face in body_faces for i in face})
            body_map = {index: i + len(collision_vertices) for i, index in enumerate(body_indices)}
            collision_vertices.extend([list(part.vertices[i]) for i in body_indices])
            collision_faces.extend([[body_map[i] for i in face] for face in body_faces])
            selected = [face for face in body_faces if all(part.vertices[i][1] >= cutoff for i in face)]
            indices = sorted({i for face in selected for i in face})
            mapping = {index: i + len(vertices) for i, index in enumerate(indices)}
            vertices.extend([list(part.vertices[i]) for i in indices])
            faces.extend([[mapping[i] for i in face] for face in selected])
        if not faces:
            raise ValueError("The selected body does not overlap the head's neck and shoulder area.")
        references = [dict(identity=body_path + ":" + hashlib.sha256(body.original_data).hexdigest(),
                           positions=vertices, triangles=faces),
                      dict(identity="collision:body:" + body_path + ":" + hashlib.sha256(body.original_data).hexdigest(),
                           positions=collision_vertices, triangles=collision_faces)]
        from cdmw.domain.mesh.hair_reference import join_face_reference
        positions, triangles = join_face_reference(positions, triangles, face_count, vertices, faces)
        identity = path + ":" + hashlib.sha256(incoming.original_data + body.original_data).hexdigest()
        bounds_min = [min(p[i] for p in positions) for i in range(3)]
        bounds_max = [max(p[i] for p in positions) for i in range(3)]
        center = [(a + b) * .5 for a, b in zip(bounds_min, bounds_max)]
        height = max(bounds_max[1] - bounds_min[1], .01)
        radius = max(.001, max(bounds_max[0] - bounds_min[0], bounds_max[2] - bounds_min[2]) * .5)
        collisions = [dict(a=[center[0], bounds_min[1] + radius, center[2]],
                           b=[center[0], bounds_max[1] - radius, center[2]], radius=radius, follows_head=True)]
    shoulder_y = bounds_min[1] - height * .42
    collisions.append(dict(a=[center[0], shoulder_y, center[2]], b=[center[0], bounds_min[1], center[2]],
                           radius=max(radius * .55, .001), follows_head=False))
    if references:
        body_min = min(p[0] for p in references[0]["positions"])
        body_max = max(p[0] for p in references[0]["positions"])
        half = min((body_max - body_min) * .4, (bounds_max[0] - bounds_min[0]) * 1.3)
        collisions.append(dict(a=[center[0] - half, shoulder_y, center[2]], b=[center[0] + half, shoulder_y, center[2]],
                               radius=max(height * .20, .001), follows_head=False))
    detail_sources = hashlib.sha256()
    if detail_triangles:
        detail_sources.update(incoming.original_data)
    for detail in (() if detail_triangles else args.get("_prepared_head_details", ())):
        source = detail["_archive_snapshot"]
        appearance = _reference_with_pose(detail["_archive_neutral_appearance"], source,
                                         args.get("_archive_skeleton"), shared_pose)
        mesh = _head_component_scale(_scaled_reference(source, appearance, 1.0), detail["_scale"],
            args.get("_archive_skeleton"), appearance, source.original_data)
        detail_sources.update(source.original_data)
        for part in mesh.submeshes:
            first = len(detail_positions)
            detail_positions.extend([list(p) for p in part.vertices])
            detail_triangles.extend([[first + i for i in face] for face in part.faces])
    # Eyes are head-rigid fitting references, not planting/collision
    # surfaces. Keep them in one existing reference slot (old drafts need no migration).
    references = [r for r in references if not r["identity"].startswith("head:")]
    if detail_triangles:
        references.append(dict(identity="head:" + path + ":" + detail_sources.hexdigest(),
                               positions=detail_positions, triangles=detail_triangles))
    identity = _reference_geometry_identity(identity, positions, triangles, references)
    if session.hair_state is not None:
        payload = session.hair_state.payload
        payload["scalp"] = {"identity": identity, "positions": positions, "triangles": triangles}
        payload["revision"] += 1
        # Roots remain authored on their old reference until explicit Rebind.
    else:
        digest = hashlib.sha256(session.original_data).hexdigest()
        mode = str(args.get("mode", "existing"))
        if mode not in {"generated", "existing"}:
            raise ValueError("Choose Create Hair or Edit Hair.")
        from secrets import randbelow
        prefix = "phw" if profile.hair_family == "2_phw" else "phm"
        target_stem = str(args.get("target_stem") or f"cd_{prefix}_00_hair_00_{1000 + randbelow(8000):04d}_01_player")
        validate_hair_stem(target_stem)
        span = max(bounds_max[i] - bounds_min[i] for i in range(3))
        default_width = max(span * .08, .001)
        keep_scalp_cap = bool(args.get("keep_scalp_cap", False)) if mode == "generated" else False
        submeshes = session.working_mesh.submeshes
        scalp_indices = (
            [i for i, part in enumerate(submeshes) if _is_scalp_cap_submesh(part)]
            if keep_scalp_cap and len(submeshes) > 1 else []
        )
        card_indices = [i for i in range(len(submeshes)) if i not in scalp_indices]
        if mode == "generated" and scalp_indices and card_indices:
            groups = []
            locks = []
            prepared_parts = []
            vertex_sources = {}
            next_lock_id = 1
            for i, part in enumerate(submeshes):
                if i in scalp_indices:
                    groups.append({
                        "id": len(groups), "name": part.name or f"Part {i}", "part": i, "mode": "existing",
                        "width": default_width, "cards_per_guide": 6, "uv_rect": template_card_uv_rect(part),
                    })
                    locks.append({
                        "id": next_lock_id, "part": i, "guide": None,
                        "vertices": list(range(len(part.vertices))), "kind": "rigid",
                        "mirrored": None, "width_scale": 1.0, "cards": 0,
                    })
                    next_lock_id += 1
                    prepared_parts.append(i)
                    vertex_sources[str(i)] = list(range(len(part.vertices)))
                else:
                    groups.append({
                        "id": len(groups), "name": part.name or f"Part {i}", "part": i, "mode": "generated",
                        "width": default_width, "cards_per_guide": 6, "uv_rect": template_card_uv_rect(part),
                    })
            payload = {
                "version": 2, "revision": 0, "converted": False,
                "locks": locks, "next_lock_id": next_lock_id, "style_name": "My hairstyle",
                "scalp": {"identity": identity, "positions": positions, "triangles": triangles},
                "bound_reference": identity, "reference_parts": [],
                "template": {"path": str(session.working_mesh.path), "sha256": digest,
                             "target_stem": target_stem, "character": profile.name, "physics_profile": "Hair"},
                "groups": groups,
                "guides": [], "bindings": [], "collisions": [],
                "prepared_parts": prepared_parts, "vertex_sources": vertex_sources,
            }
        else:
            part_index = max(range(len(submeshes)), key=lambda i: len(submeshes[i].vertices))
            payload = {
                "version": 2, "revision": 0, "converted": False,
                "locks": [], "next_lock_id": 1, "style_name": "My hairstyle",
                "scalp": {"identity": identity, "positions": positions, "triangles": triangles},
                "bound_reference": identity, "reference_parts": [],
                "template": {"path": str(session.working_mesh.path), "sha256": digest,
                             "target_stem": target_stem, "character": profile.name, "physics_profile": "Hair"},
                "groups": [{"id": 0, "name": submeshes[part_index].name, "part": part_index, "mode": mode, "width": default_width,
                            "cards_per_guide": 6, "uv_rect": template_card_uv_rect(submeshes[part_index])}],
                "guides": [], "bindings": [], "collisions": [],
            }
            if mode == "existing":
                payload["groups"] = [dict(id=i, name=part.name, part=i, mode=mode,
                    width=default_width, cards_per_guide=6, uv_rect=template_card_uv_rect(part))
                    for i, part in enumerate(submeshes)]
    payload["references"] = references
    payload["collisions"] = collisions
    snapshot = service.capture_export_snapshot(session_id, stop_event=stop_event)
    output = snapshot.replacement_state
    if output is None:
        from cdmw.services.mesh_replacement_materials import capture_replacement_dependencies
        dependencies = capture_replacement_dependencies(args.get("_target_entry"), args.get("_target_dependencies"), stop_event)
        output = initial_replacement_state(snapshot, args.get("_target_entry"), dependencies)
        if neutral_appearance is not None:
            output = replace(output, neutral_appearance=neutral_appearance, neutral_coordinates=neutral_coordinates)
    if session.hair_state is None and mode == "generated":
        caps = [part for part in submeshes if _is_scalp_cap_submesh(part) and part.vertices]
        if len(caps) == 1:
            files = {hair_asset_key(f.path): f.data for f in (*output.dependencies, *output.companion_files)}
            material = hair_material_path(payload["template"]["path"])
            for group in payload["groups"]:
                part = submeshes[group["part"]]
                if group["mode"] == "generated" and part is not caps[0]:
                    group.update(_generated_card_defaults(part, caps[0], files, material))
    hair = hair_state_from_payload(payload)
    candidate = mesh_with_part_ids(snapshot, output)
    prepared = service.prepare_working_mesh_replacement(
        session_id, candidate, replacement_state=output, hair_state=hair, replace_hair_state=True,
        validation_output_policy=REPLACEMENT_POLICY,
    )
    raise_if_cancelled(stop_event, "Hair setup cancelled")
    service.commit_prepared_working_mesh_replacement(
        prepared, history_action="hair_setup", history_label="Set hair reference",
        output_policy=REPLACEMENT_POLICY, require_reversible_history=True,
    )
    return {"status": "ready", "reference": path}


def _original_hair_skin_donor(authoring, snapshot, part_id):
    """Keep source records in authoring coordinates across generated edits."""
    donor = authoring.hair_skin_donor_mesh
    if donor is None:
        from cdmw.modding.mesh_parser import parse_mesh
        donor = parse_mesh(snapshot.original_data, snapshot.replacement_state.target_path)
        if authoring.neutral_appearance is not None:
            donor = authoring.neutral_appearance.to_neutral(donor)
        for binding in snapshot.replacement_state.parts:
            if not 0 <= binding.target_index < len(donor.submeshes):
                raise ValueError("Hair part has no original skin donor.")
            setattr(donor.submeshes[binding.target_index], PART_ID_ATTRIBUTE, binding.part_id)
        authoring.hair_skin_donor_mesh = donor
    matches = [part for part in donor.submeshes if getattr(part, PART_ID_ATTRIBUTE, None) == part_id]
    if len(matches) != 1:
        raise ValueError("Hair part has no unambiguous original skin donor.")
    return matches[0]


def apply_hair_candidate(authoring, payload, label, stop_event=None):
    from cdmw.services.mesh_rust_authoring import _finite_rows, _integer_values, _preserve_unchanged_rust_channel
    from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
    from cdmw.modding.static_mesh_replacer import StaticSubmeshMapping, build_static_replacement_preview_mesh
    from cdmw.services.mesh_replacement_output import manual_replacement_options

    service, session_id = authoring.shadow_service, authoring.shadow_session_id
    update = payload.get("hair_update")
    vertices_only = isinstance(update, dict) and update.get("parts") == [] and payload.get("submeshes") == []
    if vertices_only:
        from types import SimpleNamespace
        live = service._session(session_id)
        with live.export_lock:
            if live.closed or live.native_editor_mesh_dirty:
                raise ValueError("Hair edit requires a current Rust authoring session.")
            snapshot = SimpleNamespace(mesh=live.working_mesh, mesh_revision=live.revision,
                hair_state=live.hair_state, replacement_state=live.replacement_state,
                original_data=live.original_data)
    else:
        snapshot = service.capture_export_snapshot(session_id, stop_event=stop_event)
    if snapshot.hair_state is None or snapshot.replacement_state is None:
        raise ValueError("Start hair authoring before submitting guides.")
    old = snapshot.hair_state.payload
    incoming = payload.get("hair")
    if update is not None:
        if (not isinstance(update, dict) or update.get("version") != 2 or update.get("reference") != old["scalp"]["identity"]
                or not isinstance(incoming, dict) or any(key in incoming for key in ("scalp", "references", "collisions"))):
            raise ValueError("Incremental hair update has a stale reference or unsupported version.")
        incoming = {**incoming, **{field: old.get(field, []) for field in ("scalp", "references", "collisions")}}
        reuse = update.get("reuse", [])
        if (not isinstance(reuse, list) or any(not isinstance(field, str) or field not in {"bindings", "locks", "guides", "groups", "vertex_sources", "prepared_parts"} for field in reuse)
                or len(reuse) != len(set(reuse)) or any(field in incoming for field in reuse)
                or (reuse and update.get("base_hair_revision") != old["revision"])):
            raise ValueError("Incremental hair state has a stale or conflicting base revision.")
        incoming.update({field: old[field] for field in reuse})
    from cdmw.domain.mesh.hair import _validated_hair_state
    state, new = _validated_hair_state(incoming, allow_unbound=False)
    if state is None:
        raise ValueError("Hair transaction omitted its rest state.")
    if new["revision"] <= old["revision"] or new["revision"] > old["revision"] + 100_000:
        raise ValueError("Hair transaction has a stale or invalid revision.")
    def wire(value):
        # Rust stores geometry as f32 and JSON prints its shortest decimal. Match
        # that exact f32 value, then retain the host's original reference bytes.
        if isinstance(value, float):
            return struct.pack("<f", value)
        if isinstance(value, (list, tuple)):
            return [wire(item) for item in value]
        if isinstance(value, dict):
            return {key: wire(item) for key, item in value.items()}
        return value
    if (update is None and wire(new["scalp"]) != wire(old["scalp"])) or new["template"]["sha256"] != old["template"]["sha256"]:
        raise ValueError("Hair transaction changed its reference or donor provenance.")
    if update is None and (wire(new.get("references", [])) != wire(old.get("references", [])) or wire(new["collisions"]) != wire(old["collisions"])):
        raise ValueError("Change fitting references through the host-owned reference picker.")
    if update is None:
        for field in ("scalp", "references", "collisions"):
            new[field] = old.get(field, [])
        state = hair_state_from_payload(new, allow_unbound=False)
    for field in ("path", "character", "physics_profile"):
        if new["template"].get(field) != old["template"].get(field):
            raise ValueError("Hair transaction changed its export template.")
    validate_hair_stem(new["template"]["target_stem"])
    if old["converted"] and not new["converted"]:
        raise ValueError("Restore editable guides through Undo.")
    raw_parts = payload.get("submeshes")
    vertex_updates = {}
    if update is not None:
        indices = update.get("parts")
        if (not isinstance(indices, list) or not isinstance(raw_parts, list) or len(indices) != len(raw_parts)
                or any(type(i) is not int or not 0 <= i < len(snapshot.mesh.submeshes) for i in indices) or len(set(indices)) != len(indices)):
            raise ValueError("Invalid incremental hair part list.")
        sparse = dict(zip(indices, raw_parts, strict=True))
        raw_parts = [sparse.get(i) for i in range(len(snapshot.mesh.submeshes))]
        rows = update.get("vertex_updates", [])
        if not isinstance(rows, list) or len(rows) > len(raw_parts):
            raise ValueError("Invalid incremental hair vertex updates.")
        for row in rows:
            if not isinstance(row, dict) or type(row.get("part")) is not int:
                raise ValueError("Invalid incremental hair material part.")
            part = row["part"]
            if not 0 <= part < len(raw_parts) or part in vertex_updates or part in sparse:
                raise ValueError("Conflicting incremental hair geometry updates.")
            vertices = _integer_values(row.get("indices"), "hair vertex updates")
            positions = _finite_rows(row.get("positions"), 3, "hair vertex positions")
            normals = _finite_rows(row.get("normals"), 3, "hair vertex normals")
            if (len(vertices) != len(set(vertices)) or len(vertices) != len(positions) or len(vertices) != len(normals)
                    or any(v < 0 or v >= min(len(snapshot.mesh.submeshes[part].vertices), len(snapshot.mesh.submeshes[part].normals)) for v in vertices)):
                raise ValueError("Invalid incremental hair vertex range.")
            vertex_updates[part] = (vertices, positions, normals)
    if not isinstance(raw_parts, list) or len(raw_parts) != len(snapshot.mesh.submeshes):
        raise ValueError("Hair transaction changed the template's material part layout.")
    owned = {group["part"] for group in new["groups"]}
    if any(i >= len(raw_parts) for i in owned):
        raise ValueError("Hair group refers to a missing material part.")
    if vertices_only:
        from cdmw.services.mesh_service_hair_transaction import commit_hair_vertices
        commit_hair_vertices(authoring, snapshot, state, new, old, vertex_updates, label, stop_event)
        return
    candidate = mesh_with_part_ids(snapshot, snapshot.replacement_state)
    generated_source = ParsedMesh(format="obj", submeshes=[])
    changed_topology = []
    hybrid_sources = {}
    retained_topology_changed = False
    empty_parts = set()
    donor_mesh = None
    for index, (raw, original) in enumerate(zip(raw_parts, candidate.submeshes, strict=True)):
        if raw is None and update is not None:
            if index in vertex_updates:
                if index not in owned:
                    raise ValueError("Hair transaction changed an unassigned part.")
                vertices, positions, normals = vertex_updates[index]
                original.vertices = list(original.vertices)
                original.normals = list(original.normals)
                for vertex, position, normal in zip(vertices, positions, normals, strict=True):
                    original.vertices[vertex] = tuple(position)
                    original.normals[vertex] = tuple(normal)
            generated_source.submeshes.append(original)
            continue
        if not isinstance(raw, dict):
            raise ValueError("Invalid hair geometry record.")
        vertices = _finite_rows(raw.get("positions"), 3, "hair positions")
        normals = _finite_rows(raw.get("normals"), 3, "hair normals")
        uvs = _finite_rows(raw.get("uvs"), 2, "hair UVs")
        indices = _integer_values(raw.get("indices"), "hair indices")
        if not vertices and not indices and index in owned:
            if any(lock["part"] == index and lock["vertices"] for lock in new["locks"]):
                raise ValueError("Deleted hair still has visible lock ownership.")
            empty_parts.add(index)
            generated_source.submeshes.append(original)
            continue
        if (not vertices or len(vertices) > 500_000 or len(normals) != len(vertices)
                or len(uvs) != len(vertices) or not indices or len(indices) % 3
                or any(i < 0 or i >= len(vertices) for i in indices)):
            raise ValueError("Hair geometry is incomplete or has invalid indices.")
        faces = [tuple(indices[i:i+3]) for i in range(0, len(indices), 3)]
        vertices = _preserve_unchanged_rust_channel(list(original.vertices), vertices)
        normals = _preserve_unchanged_rust_channel(list(original.normals), normals)
        uvs = _preserve_unchanged_rust_channel(list(original.uvs), uvs)
        if index not in owned and (vertices != list(original.vertices) or faces != list(original.faces)
                                   or normals != list(original.normals) or uvs != list(original.uvs)):
            raise ValueError("Hair transaction changed an unassigned part.")
        existing = any(g["part"] == index and g["mode"] == "existing" for g in new["groups"])
        if existing and (uvs != list(original.uvs) or faces != list(original.faces)):
            from cdmw.modding.mesh_parser import parse_mesh
            from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TARGET_DONOR
            if donor_mesh is None:
                donor_mesh = parse_mesh(snapshot.original_data, snapshot.mesh.path)
            donor = donor_mesh.submeshes[index]
            source = raw.get("source_vertices")
            if new["vertex_sources"].get(str(index)) != source:
                raise ValueError("Hair geometry and original vertex provenance were not published together.")
            gen_lock_verts = {
                v for lock in new["locks"]
                if lock["part"] == index and lock["kind"] == "generated"
                for v in lock["vertices"]
            }
            has_generated_vertices = (
                isinstance(source, list) and len(source) == len(vertices) and any(i == -1 for i in source)
            )
            if has_generated_vertices:
                donor_refs = [i for i in source if i != -1]
                if (any(type(i) is not int or (i != -1 and not 0 <= i < len(donor.vertices)) for i in source)
                        or len(set(donor_refs)) != len(donor_refs)
                        or not {v for v, i in enumerate(source) if i == -1}.issubset(gen_lock_verts)):
                    raise ValueError("Hybrid existing hair requires valid original vertex provenance for non-generated vertices.")
                original_faces = set(tuple(face) for face in donor.faces)
                for face in faces:
                    mapped = tuple(source[i] for i in face)
                    if all(m == -1 for m in mapped):
                        continue
                    if any(m < 0 for m in mapped) or mapped not in original_faces:
                        raise ValueError("Existing hair cuts may only retain original card triangles.")
                surviving_uvs = [uvs[v] for v, s in enumerate(source) if s >= 0]
                expected_uvs = [donor.uvs[s] for s in source if s >= 0]
                if wire(surviving_uvs) != wire(expected_uvs):
                    raise ValueError("Cut hair changed its original UV layout.")
                generated_source.submeshes.append(SubMesh(vertices=vertices, normals=normals, uvs=uvs, faces=faces))
                changed_topology.append(index)
                hybrid_sources[index] = (donor, list(source))
                continue
            if (not isinstance(source, list) or len(source) != len(vertices) or len(set(source)) != len(source)
                    or any(type(i) is not int or not 0 <= i < len(donor.vertices) for i in source)):
                raise ValueError("Cut and deleted existing hair require exact original vertex provenance.")
            original_faces = set(tuple(face) for face in donor.faces)
            if any(tuple(source[i] for i in face) not in original_faces for face in faces):
                raise ValueError("Existing hair cuts may only retain original card triangles.")
            expected_uvs = [donor.uvs[i] for i in source]
            if wire(uvs) != wire(expected_uvs):
                raise ValueError("Cut hair changed its original UV layout.")
            retained = copy.deepcopy(original)
            retained.vertices, retained.normals, retained.uvs, retained.faces = vertices, normals, expected_uvs, faces
            for channel in ("bone_indices", "bone_weights", "source_vertex_offsets", "tangents"):
                rows = getattr(donor, channel)
                setattr(retained, channel, [rows[i] for i in source] if len(rows) == len(donor.vertices) else [])
            retained.source_vertex_map = list(source)
            retained.source_vertex_map_authority = SOURCE_VERTEX_MAP_TARGET_DONOR
            retained.vertex_count, retained.face_count = len(vertices), len(faces)
            retained_topology_changed = True
            candidate.submeshes[index] = retained
            generated_source.submeshes.append(retained)
            continue
        generated_source.submeshes.append(SubMesh(vertices=vertices, normals=normals, uvs=uvs, faces=faces))
        if index not in owned:
            continue
        if len(vertices) != len(original.vertices) or faces != list(original.faces):
            changed_topology.append(index)
        else:
            original.vertices, original.normals, original.uvs = vertices, normals, uvs
    if changed_topology:
        mappings = [StaticSubmeshMapping(i, candidate.submeshes[i].name, [i], i) for i in changed_topology]
        rebuilt = build_static_replacement_preview_mesh(candidate, generated_source, manual_replacement_options(mappings))
        for i in changed_topology:
            donor, target = candidate.submeshes[i], rebuilt.submeshes[i]
            target.name, target.material, target.texture = donor.name, donor.material, donor.texture
            copy_extra_submesh_attrs(donor, target)
            from cdmw.modding.mesh_skinning import ensure_final_target_skin_weights, SOURCE_VERTEX_MAP_TOPOLOGY
            target.source_vertex_map_authority = SOURCE_VERTEX_MAP_TOPOLOGY
            skin_donor = _original_hair_skin_donor(authoring, snapshot, getattr(donor, PART_ID_ATTRIBUTE))
            ensure_final_target_skin_weights(target, skin_donor, target_index=i, summary=None)
            if i in hybrid_sources:
                hybrid_donor, src_map = hybrid_sources[i]
                if len(hybrid_donor.bone_indices) == len(hybrid_donor.vertices) and len(target.bone_indices) == len(target.vertices):
                    target.bone_indices = [
                        hybrid_donor.bone_indices[src] if src >= 0 else target.bone_indices[v]
                        for v, src in enumerate(src_map)
                    ]
                    target.bone_weights = [
                        hybrid_donor.bone_weights[src] if src >= 0 else target.bone_weights[v]
                        for v, src in enumerate(src_map)
                    ]
                if len(hybrid_donor.source_vertex_offsets) == len(hybrid_donor.vertices):
                    target.source_vertex_offsets = [
                        hybrid_donor.source_vertex_offsets[src] if src >= 0 else -1
                        for src in src_map
                    ]
                if len(hybrid_donor.uvs) == len(hybrid_donor.vertices) and len(target.uvs) == len(target.vertices):
                    target.uvs = [
                        hybrid_donor.uvs[src] if src >= 0 else target.uvs[v]
                        for v, src in enumerate(src_map)
                    ]
                target.source_vertex_map = list(src_map)
                retained_topology_changed = True
            setattr(target, PART_ID_ATTRIBUTE, getattr(donor, PART_ID_ATTRIBUTE))
            candidate.submeshes[i] = target
    for binding in new["bindings"]:
        if binding["vertex"] >= len(candidate.submeshes[binding["part"]].vertices):
            raise ValueError("Hair binding refers to a removed vertex.")
    for lock in new["locks"]:
        if any(v >= len(candidate.submeshes[lock["part"]].vertices) for v in lock["vertices"]):
            raise ValueError("Hair lock refers to removed geometry.")
    from cdmw.services.mesh_service_kernel import _invalidate_tangents_after_edit
    _invalidate_tangents_after_edit(candidate, "transform", owned, {}, topology_changed=bool(changed_topology) or retained_topology_changed)
    refresh_mesh_totals(candidate)
    generated_parts = {group["part"] for group in new["groups"] if group["mode"] == "generated"}
    existing_parts = {group["part"] for group in new["groups"] if group["mode"] == "existing"}
    has_generated_groups = bool(generated_parts)
    active_parts = {group["part"] for group in new["groups"]
                    if any(guide["group"] == group["id"] for guide in new["guides"])}
    previous_active_parts = {group["part"] for group in old["groups"]
                             if any(guide["group"] == group["id"] for guide in old["guides"])}
    def _part_included(part):
        idx = part.target_index
        if idx in empty_parts:
            return False
        if idx in generated_parts:
            return idx in active_parts and (part.included or idx not in previous_active_parts)
        if idx in existing_parts:
            return part.included
        return False if has_generated_groups else part.included

    # Newly populated generated sections start included; editing existing or kept
    # scalp sections retains the user's output choice when not emptied.
    parts = tuple(replace(part, import_positions=tuple(candidate.submeshes[part.target_index].vertices),
                          import_normals=tuple(candidate.submeshes[part.target_index].normals),
                          vertex_sources=(), vertices_renumbered=False, included=_part_included(part),
                          source_label=HAIR_GUIDES_SOURCE)
                  if part.target_index in owned else replace(part, included=False) if has_generated_groups else part
                  for part in snapshot.replacement_state.parts)
    replacement = replace(snapshot.replacement_state, parts=parts, revision=snapshot.replacement_state.revision + 1)
    prepared = service.prepare_working_mesh_replacement(
        session_id, candidate, replacement_state=replacement, hair_state=state,
        replace_hair_state=True, validation_output_policy=REPLACEMENT_POLICY,
    )
    if not prepared.validation_report.ok:
        from cdmw.domain.mesh.export_validation import describe_mesh_export_issue
        raise ValueError(describe_mesh_export_issue(prepared.validation_report.blockers[0]))
    authoring._preflight_mesh_document_capacity(prepared.working_mesh)
    authoring._raise_if_cancelled(stop_event)
    service.commit_prepared_working_mesh_replacement(
        prepared, history_action="hair_groom", history_label=label,
        output_policy=REPLACEMENT_POLICY, require_reversible_history=True,
    )


def converted_hair_state(payload):
    """The hair state after Import custom hair mesh: no guides, kept template and references."""
    return hair_state_from_payload({
        **payload,
        "revision": payload["revision"] + 1,
        "converted": True,
        "guides": [],
        "bindings": [],
        "locks": [],
        "prepared_parts": [],
        "vertex_sources": {},
    }, allow_unbound=True)


def hair_import_custom_command(authoring, args, stop_event):
    """Read a custom hair mesh and open the replacement mapping for it.

    Nothing is committed here. Applying the mapping converts the hair in the
    same history step (see ``run_replacement_command``), so cancelling the file
    picker or the mapping dialog leaves Hair Tools exactly as it was.
    """
    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.mesh_rust_replacement import run_replacement_command
    raise_if_cancelled(stop_event, "Hair import cancelled")
    service, session_id = authoring.shadow_service, authoring.shadow_session_id
    snapshot = service.capture_export_snapshot(session_id, stop_event=stop_event)
    if snapshot.hair_state is None or snapshot.replacement_state is None:
        raise ValueError("Start Hair Tools before importing a custom hair mesh.")
    authoring.pending_hair_import_token = ""
    if args.get("cancelled"):
        return {"status": "cancelled"}
    source_path = str(args.get("source_path") or "").strip()
    if not source_path:
        raise ValueError("Choose a custom hair mesh file to import.")
    result = run_replacement_command(authoring, "replacement_choose", {**args, "scope": "all"}, stop_event)
    pending = authoring.pending_replacement
    if pending is not None:
        authoring.pending_hair_import_token = pending.token
    return result
