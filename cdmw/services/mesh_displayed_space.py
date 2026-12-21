"""Which shape a Mesh Editor session and a returned mesh are in, and the way between them.

A character PAC is stored on its skeleton's bind pose and displayed through a
PABC appearance. The editor works on the displayed shape, so what it exports is
in that shape too, while a model pulled from the archives is in the bind pose.
"""
from __future__ import annotations

import copy
from dataclasses import replace

from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.services.mesh_asset_context import ASSET_ATTRIBUTE
from cdmw.services.mesh_companion_rig import recorded_appearance


def displayed_appearance(session):
    """The appearance the session's working mesh is displayed with, or None for the bind pose.

    A worn set has one appearance for each of its files. They share a skeleton,
    so its rig rests where the first file puts it, plus the bones that only
    another file moves, such as a head's face bones over a body.
    """
    context = session.archive_refit_context
    if context is None or not context.neutral_coordinates:
        return session.displayed_appearance
    combined = None
    for asset in context.assets:
        own = asset.neutral_appearance
        if own is None or combined is None:
            combined = own if combined is None else combined
        elif len(own.skin_matrices) == len(combined.skin_matrices):
            added = set(own.authored_bone_indices) - set(combined.authored_bone_indices)
            combined = replace(
                combined, authored_bone_indices=(*combined.authored_bone_indices, *sorted(added)),
                skin_matrices=tuple(own.skin_matrices[index] if index in added else matrix
                                    for index, matrix in enumerate(combined.skin_matrices)))
    return combined


def _part_appearance(session, part):
    context = session.archive_refit_context
    if context is None or not context.neutral_coordinates:
        return session.displayed_appearance
    owner = str(getattr(part, ASSET_ATTRIBUTE, ""))
    return next((asset.neutral_appearance for asset in context.assets if asset.asset_id == owner), None)


def _with_weights(part, source):
    """The part's own weights, or its source vertices' where the package left the rig out."""
    count = len(part.vertices)
    if len(part.bone_indices) == count and len(part.bone_weights) == count:
        return part.bone_indices, part.bone_weights
    ids = list(getattr(part, "interchange_vertex_ids", ()) or ())
    if not ids and count == len(source.vertices):
        ids = range(count)
    if len(ids) != count or any(not 0 <= index < len(source.bone_indices) for index in ids):
        raise ValueError(f"{part.name or 'A part'} came back without the weights that place it on this character. "
                         "Send it again with Include Rig on.")
    return [source.bone_indices[index] for index in ids], [source.bone_weights[index] for index in ids]


def to_session_space(session, mesh, working, targets=None):
    """A mesh read from a CDMW package, in the shape ``session`` edits in.

    ``targets`` gives the ``working`` part each returned part belongs to; None
    pairs them in order. The package's own record of its shape is dropped once
    it is used, so building the file later does not apply it a second time.
    """
    payload = getattr(mesh, "_cdmw_obj_sidecar_payload", None)
    shown = displayed_appearance(session)
    if shown is None or not isinstance(payload, dict):
        return mesh
    recorded, known = recorded_appearance(payload)
    result = copy.copy(mesh)
    result.submeshes = list(mesh.submeshes)
    result._cdmw_obj_sidecar_payload = {key: value for key, value in payload.items() if key != "neutral_appearance"}
    if not known or recorded is not None and (
            session.archive_refit_context is not None or recorded.skin_matrices == shown.skin_matrices):
        return result
    for index, target in enumerate(range(len(mesh.submeshes)) if targets is None else targets):
        part, source = mesh.submeshes[index], working.submeshes[target]
        wanted = _part_appearance(session, source)
        if wanted is None:
            continue
        indices, weights = _with_weights(part, source)
        moved = ParsedMesh(format="pac", submeshes=[replace(part, bone_indices=indices, bone_weights=weights)])
        if recorded is not None:
            moved = replace(recorded, bone_palette=wanted.bone_palette).to_source(moved, ParsedMesh())
        moved = wanted.to_neutral(moved).submeshes[0]
        placed = result.submeshes[index] = copy.copy(part)
        placed.vertices, placed.normals, placed.tangents = moved.vertices, moved.normals, moved.tangents
    return result
