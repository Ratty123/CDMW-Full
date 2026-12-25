"""Add imported parts to a PAC as parts of their own, with their own material.

A new part starts as a copy of a game part (``pac_part_extension``), and the import then
replaces that copy as it would replace any part. From there on the session's source bytes
and base mesh hold the new parts too, so the writers, the panels and later imports treat
them like the others. They follow the output intent: ``use_replacement_state`` moves both
together, in Undo as well.
"""

from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import re

from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, ReplacementPart
from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.modding.pac_part_extension import (
    PART_LIMIT, AddedPart, add_pac_parts, add_pac_xml_parts, extended_pac, moved_part, pac_part_layout,
    remove_pac_parts,
)

NEW_PARTS_NEED_PAC = "New parts work on .pac models only."
NEW_PARTS_NEED_NO_HAIR = "New parts are not available while Hair Tools is in use."
NEW_PARTS_NEED_MATERIALS = "New parts need this model's material file (.pac_xml)."


def new_parts_refusal(snapshot, state, count) -> str:
    """Why ``count`` imported parts cannot become new parts of this model, or ""."""
    from cdmw.services.mesh_replacement_materials import captured_sidecar

    if str(snapshot.mesh.format or "").lower() != "pac":
        return NEW_PARTS_NEED_PAC
    if getattr(snapshot, "hair_state", None) is not None:
        return NEW_PARTS_NEED_NO_HAIR
    if captured_sidecar(state) is None:
        return NEW_PARTS_NEED_MATERIALS
    try:
        layout = pac_part_layout(snapshot.original_data)
    except ValueError as exc:
        return str(exc)
    if len(layout.names) + count > PART_LIMIT:
        return f"A model can hold up to {PART_LIMIT} parts. This one has {len(layout.names)}."
    return ""


def archive_source(session) -> bytes:
    """The game file's own bytes, also while the session's source holds new parts."""
    data = bytes(session.original_data or b"")
    extension = getattr(session.replacement_state, "part_extension", None)
    return data if extension is None else remove_pac_parts(data, extension)


def _extension(state):
    return None if state is None else state.part_extension


def source_for_state(session, state):
    """The session's (source bytes, base mesh, source-coordinate base) once ``state`` applies."""
    data, base, source_base = session.original_data, session.base_mesh, session.source_coordinate_base_mesh
    old, new = _extension(session.replacement_state), _extension(state)
    if new is None and old is None:
        return data, base, source_base
    digest = hashlib.sha256(data).hexdigest()
    if digest == (new.result_sha256 if new is not None else old.target_sha256):
        # The usual edit, or an editor session over a source that already holds the parts.
        return data, base, source_base
    archive = remove_pac_parts(data, old) if old is not None and digest == old.result_sha256 else data
    data = archive if new is None else extended_pac(archive, new)
    layouts = pac_part_layout(session.original_data), pac_part_layout(data)
    moved = _moved_mesh(base, *layouts, new)
    return data, moved, moved if source_base is base else source_base and _moved_mesh(source_base, *layouts, new)


def _moved_mesh(mesh, before, after, extension):
    count = len(mesh.submeshes)
    if count == len(after.names):
        return mesh
    if count != len(before.names):
        raise ValueError("The model's new parts no longer match its game file.")
    result = copy.copy(mesh)
    result.submeshes = [_moved(part, before, after, index)
                        for index, part in enumerate(mesh.submeshes[:len(after.names)])]
    if count < len(after.names):
        first = len(after.names) - len(extension.parts)
        for index in range(count, len(after.names)):
            added = extension.parts[index - first]
            result.submeshes.append(_moved(mesh.submeshes[added.source_index], before, after,
                                           added.source_index, index, added.name))
    refresh_mesh_totals(result)
    return result


def _moved(part, before, after, index, copied_to=None, name=""):
    result = moved_part(part, before, after, index, copied_to)
    copy_extra_submesh_attrs(part, result)
    if copied_to is not None:
        result.name = result.texture = name
    return result


def use_replacement_state(session, state) -> None:
    """Set the session's output intent, and the new parts its source has with it."""
    source = source_for_state(session, state)
    session.replacement_state = state
    session.original_data, session.base_mesh, session.source_coordinate_base_mesh = source


def layers_with_new_parts(session, count) -> dict[str, object]:
    """The commit options that put parts behind the session's own in its Base mesh layer."""
    known = {index for layer in session.geometry_layers for index in layer.submesh_indices}
    added = tuple(index for index in range(count) if index not in known)
    if not added or not known:
        return {}
    return {"geometry_layers": tuple(
                replace(layer, submesh_indices=(*layer.submesh_indices, *added)) if layer.base else layer
                for layer in session.geometry_layers),
            "active_geometry_layer_id": session.active_geometry_layer_id,
            "geometry_layer_copy_counter": session.geometry_layer_copy_counter}


def _part_name(part, taken):
    """The imported part's name as the game's files write one, unique in the model."""
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", str(part.name or part.material or "")).strip("_")[:120]
    stem = stem if re.search(r"[A-Za-z]", stem) else "New_Part"
    name, number = stem, 1
    while name.casefold() in taken:
        number += 1
        name = f"{stem}_{number:02d}"
    taken.add(name.casefold())
    return name


def _with_wrappers(state, copies):
    """The state with a material wrapper for every ``(game part's wrapper, new name)``.

    The captured game file holds them too, so Original means the material of the part the
    new one started from. A material file that is already part of the mod gets the same.
    """
    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text
    from cdmw.services.mesh_replacement_materials import captured_sidecar

    sidecar = captured_sidecar(state)
    key = sidecar.path.replace("\\", "/").casefold()
    donor, _form = decode_pac_xml_payload(sidecar.data)

    def extended(file):
        if file.path.replace("\\", "/").casefold() != key:
            return file
        text, form = decode_pac_xml_payload(file.data)
        return replace(file, data=encode_pac_xml_text(add_pac_xml_parts(text, copies, donor=donor), form))

    return replace(state, dependencies=tuple(map(extended, state.dependencies)),
                   companion_files=tuple(map(extended, state.companion_files)))


def with_new_parts(pending, templates):
    """The pending import aimed at one new part per imported part, and the new part ids.

    ``templates`` names the game part each one starts from: its shader, cloth, distance
    levels and, with Original Materials, its material.
    """
    from cdmw.services.mesh_replacement_import import mesh_with_part_ids
    from cdmw.services.mesh_replacement_materials import material_binding_name, material_binding_names

    snapshot, state = pending.snapshot, pending.state
    imported = pending.source.mesh.submeshes
    refusal = new_parts_refusal(snapshot, state, len(imported))
    if refusal:
        raise ValueError(refusal)
    targets = {part.part_id: part.target_index for part in state.parts}
    templates = tuple(str(key) for key in templates)
    if len(templates) != len(imported) or any(key not in targets for key in templates):
        raise ValueError("Choose the game part each new part starts from.")
    data = snapshot.original_data
    before = pac_part_layout(data)
    taken = {name.casefold() for name in before.names}
    added = tuple(AddedPart(_part_name(part, taken), targets[key]) for part, key in zip(imported, templates))
    # One contract covers all new parts, so the game file is its base also on a second import.
    previous = state.part_extension
    archive = data if previous is None else remove_pac_parts(data, previous)
    first = len(before.names) - (len(previous.parts) if previous is not None else 0)
    resolved = tuple(part if part.source_index < first
                     else replace(part, source_index=previous.parts[part.source_index - first].source_index)
                     for part in added)
    extended, contract = add_pac_parts(archive, (*(previous.parts if previous is not None else ()), *resolved))
    after = pac_part_layout(extended)
    parsed = parse_mesh(extended, state.target_path)
    bindings = material_binding_names(state)
    wrappers = [(material_binding_name(parsed.submeshes[part.source_index], bindings), part.name) for part in resolved]
    if state.neutral_coordinates:
        parsed = state.neutral_appearance.to_neutral(parsed)

    mesh = mesh_with_part_ids(snapshot, state)
    held = {getattr(part, PART_ID_ATTRIBUTE): part for part in mesh.submeshes}
    mesh.submeshes = [_moved(part, before, after, targets[getattr(part, PART_ID_ATTRIBUTE)]) for part in mesh.submeshes]
    new_ids, bound = [], []
    for index, template in enumerate(templates, start=len(before.names)):
        part = parsed.submeshes[index]
        copy_extra_submesh_attrs(held[template], part)
        part_id = f"{state.target_sha256[:16]}:{index}"
        setattr(part, PART_ID_ATTRIBUTE, part_id)
        mesh.submeshes.append(part)
        new_ids.append(part_id)
        bound.append(ReplacementPart(part_id, index))
    refresh_mesh_totals(mesh)

    base = _with_wrappers(replace(state, part_extension=contract, parts=(*state.parts, *bound)), wrappers)
    return _aimed_at(pending, replace(snapshot, mesh=mesh, original_data=extended, replacement_state=base), base,
                     tuple(new_ids), templates)


def _aimed_at(pending, snapshot, state, new_ids, templates):
    """``pending`` over the longer model. Added bones are appended to it again."""
    from cdmw.modding.pac_palette_extension import extend_pac_palette
    from cdmw.services.mesh_replacement_output import replacement_target_data

    skeleton = getattr(snapshot.mesh, "interchange_skeleton", None)

    def with_bones(extension):
        return None if extension is None else extend_pac_palette(
            snapshot.original_data, skeleton, extension.appended_names)

    kept = with_bones(state.palette_extension)
    if kept is not None:
        state = replace(state, palette_extension=kept[1])
        snapshot = replace(snapshot, replacement_state=state)
    extend_state, extend_snapshot = pending.extend_state, pending.extend_snapshot
    if extend_state is not None:
        data, contract = with_bones(extend_state.palette_extension)
        extend_state = replace(state, palette_extension=contract)
        extend_snapshot = replace(snapshot, original_data=data)
    moving = {new for new, template in zip(new_ids, templates) if template in pending.cloth_target_ids}
    return replace(
        pending, snapshot=snapshot, state=state, target_part_ids=new_ids, suggested_targets=new_ids,
        skin_snapshot=replace(snapshot, original_data=replacement_target_data(snapshot, state)),
        extend_state=extend_state, extend_snapshot=extend_snapshot,
        cloth_target_ids=pending.cloth_target_ids | moving), new_ids


__all__ = ["archive_source", "layers_with_new_parts", "new_parts_refusal", "source_for_state", "use_replacement_state", "with_new_parts"]
