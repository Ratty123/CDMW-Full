"""Name the bones behind weights that come back in a CDMW companion file.

An OBJ holds no rig. CDMW's companion file keeps each vertex's weights, but only
as slots of the source model's own bone palette. Before those weights can be
kept, or the shape they place can be read, the slots need their bones back.
"""
from __future__ import annotations

import copy
import hashlib
from dataclasses import replace

from cdmw.modding.mesh_glb_assets import skeleton_skin
from cdmw.modding.mesh_neutral_appearance import displayed_skeleton, displayed_skin
from cdmw.modding.mesh_parser import ParsedMesh, resolve_pac_bone_palette
from cdmw.modding.mesh_totals import refresh_mesh_totals


def recorded_appearance(payload):
    """The appearance a CDMW package was written in, and whether it says anything about it."""
    from cdmw.modding.mesh_importer import _load_obj_neutral_appearance

    recorded = payload.get("neutral_appearance")
    if recorded is not None:
        return _load_obj_neutral_appearance(recorded), True
    # Mesh Editor packages written before they recorded their shape hold the one
    # they were edited in.
    return None, "interchange_rig_pose" in payload or not payload.get("export_snapshot")


def _has_rig(part):
    return bool((part.interchange_skin or {}).get("joints"))


def name_companion_rig(mesh, target_data, skeleton, appearance=None):
    """``mesh`` with a rig for every part whose weights came from a CDMW companion file.

    ``target_data``, ``skeleton`` and ``appearance`` are the model being
    replaced, its rig in the bind pose and the PABC shape it is displayed in.
    Returns the mesh, the parts whose weights were dropped because nothing names
    their bones, and what to tell the user. The input is never changed.
    """
    payload = getattr(mesh, "_cdmw_obj_sidecar_payload", None)
    rows = [index for index, part in enumerate(mesh.submeshes)
            if (part.bone_indices or part.bone_weights) and not _has_rig(part)]
    if not isinstance(payload, dict):
        return mesh, (), ()
    recorded, known = recorded_appearance(payload)
    same_file = str(payload.get("source_asset_hash", "")).lower() == hashlib.sha256(target_data).hexdigest()
    # An older Mesh Editor package holds the displayed shape without saying so.
    unmarked = not known and same_file and appearance is not None
    result = copy.copy(mesh)
    result.submeshes = list(mesh.submeshes)
    if unmarked:
        for index, part in enumerate(result.submeshes):
            if _has_rig(part):
                part = result.submeshes[index] = copy.copy(part)
                part.interchange_skin = displayed_skin(part.interchange_skin, appearance)
    if not rows:
        return (result if unmarked else mesh), (), ()

    bones = tuple(getattr(skeleton, "bones", ()) or ())
    palette = ()
    if recorded is not None and len(recorded.skin_matrices) == len(bones):
        palette = tuple(recorded.bone_palette)
    elif same_file:
        palette = resolve_pac_bone_palette(target_data, skeleton)
    if not palette or any(slot >= len(palette) for index in rows for row in mesh.submeshes[index].bone_indices for slot in row):
        for index in rows:
            part = result.submeshes[index] = copy.copy(mesh.submeshes[index])
            part.bone_indices, part.bone_weights = [], []
        refresh_mesh_totals(result)
        return result, tuple(rows), (
            "The companion file has weights but not which bones they belong to, "
            "so the weights come from the original model's nearest surface.",
        )

    shape = recorded if recorded is not None else appearance if unmarked else None
    if recorded is not None and (appearance is None or recorded.skin_matrices != appearance.skin_matrices):
        # Displayed on another character's shape: the bind pose is what both have in common.
        parts = [replace(mesh.submeshes[index]) for index in rows]
        try:
            moved = replace(recorded, bone_palette=palette).to_source(
                ParsedMesh(format="pac", submeshes=parts), ParsedMesh()).submeshes
        except ValueError:
            moved = ()  # The rig stays in the recorded shape; the usual rig check then says it does not match.
        for index, part in zip(rows, moved):
            placed = result.submeshes[index] = copy.copy(mesh.submeshes[index])
            placed.vertices, placed.normals, placed.tangents = part.vertices, part.normals, part.tangents
        if moved:
            shape = None
    skin = skeleton_skin(displayed_skeleton(skeleton, shape))
    for index in rows:
        part = result.submeshes[index]
        if part is mesh.submeshes[index]:
            part = result.submeshes[index] = copy.copy(part)
        part.bone_indices = [tuple(palette[slot] for slot in row) for row in part.bone_indices]
        part.interchange_skin = copy.deepcopy(skin)
    result.has_bones = True
    return result, (), ()
