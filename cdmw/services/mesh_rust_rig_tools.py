"""Rig page host work for the Rust Mesh Editor: palette tree, diagnostics, live pose.

Everything here is inspection or preview except ``run_rig_row_command``, which turns a
named weight operation into explicit rows for ``_run_rig_weight_command``'s existing
guards, history and exact-PAC record proof. A pose or clip never changes the mesh: the
posed positions are a display-only file the editor draws instead of the bind pose, and
every output (Finish, exports, drafts) keeps writing the bind pose.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cdmw.domain.mesh.rig_weight_ops import (
    CLOTH_SLOT_CAPACITY,
    DIAGNOSTIC_KINDS,
    ORDINARY_SLOT_CAPACITY,
    RigWeightError,
    bone_side,
    classify_rows,
    face_adjacency,
    laplacian_smooth,
    mirror_row,
    mirror_vertex_partners,
    mirrored_bone_name,
    mirrored_slot_map,
    pack_row,
    prune_and_normalize,
    row_pairs,
    set_slot_weight,
    side_axis_sign,
)
from cdmw.domain.mesh.stress_poses import POSE_NAMES, stress_pose_rotations

#: Commands that change only the preview pose or clip: no history, no mesh revision.
RIG_POSE_COMMANDS = frozenset({
    "rig_pose_preview", "rig_pose_set_rotation", "rig_pose_reset", "rig_pose_apply_preset",
    "rig_clip_load", "rig_clip_clear", "rig_clip_playback", "rig_clip_scrub", "rig_clip_step",
})
#: Weight commands that compute explicit rows and commit them as one Undo step.
RIG_ROW_COMMANDS = frozenset({
    "rig_set_weight", "rig_paint_stroke", "rig_smooth_weights", "rig_prune_weights", "rig_mirror_weights",
    "rig_transfer_reference_weights",
})
#: Row commands that can act on one named bone (the active bone unless ``bone_index`` names one).
RIG_BONE_ROW_COMMANDS = frozenset({"rig_set_weight", "rig_paint_stroke"})
#: What the host's game archive picker adds to a command (``cdmw.ui.mesh_editor.rig_archive_flow``).
ARCHIVE_CHOICE_KEYS = ("_archive_entry", "_archive_prepared")
RIG_ROW_ARGUMENTS: dict[str, frozenset[str]] = {
    "rig_set_weight": frozenset({"selection", "weight", "bone_index", "vertex", "normalize"}),
    "rig_paint_stroke": frozenset({"selection", "mode", "strength", "normalize", "symmetry", "bone_index",
                                   "iterations"}),
    "rig_smooth_weights": frozenset({"selection", "strength", "iterations"}),
    "rig_prune_weights": frozenset({"selection", "threshold"}),
    "rig_mirror_weights": frozenset({"selection", "direction"}),
    # The donor is an open Part (``source_part``), a PAC file (``donor_path``) or a game archive
    # PAC the host's picker prepared (``source: "archive"``). ``_reference`` and
    # ``_target_positions`` are in-process objects the host builds from those; JSON cannot carry one.
    "rig_transfer_reference_weights": frozenset({"selection", "source_part", "donor_path", "source",
                                                 *ARCHIVE_CHOICE_KEYS, "_reference", "_target_positions"}),
}
POSE_ARGUMENTS: dict[str, frozenset[str]] = {
    "rig_pose_preview": frozenset({"enabled"}),
    "rig_pose_set_rotation": frozenset({"rotation"}),
    "rig_pose_reset": frozenset({"scope"}),
    "rig_pose_apply_preset": frozenset({"pose"}),
    # An extracted file (``path``) or a game archive clip the host's picker prepared.
    "rig_clip_load": frozenset({"path", "source", *ARCHIVE_CHOICE_KEYS}),
    "rig_clip_clear": frozenset(),
    "rig_clip_playback": frozenset({"playing"}),
    "rig_clip_scrub": frozenset({"fraction"}),
    "rig_clip_step": frozenset({"seconds"}),
}
MAX_DIAGNOSTIC_VERTICES = 131_072
MAX_POSE_VERTICES = 262_144
MAX_CLIP_BYTES = 64 * 1024 * 1024
MAX_DONOR_BYTES = 64 * 1024 * 1024
POSE_FILE = "rig-pose.json"
POSE_DATA_TYPE = "rig_pose_json"


def _errors():
    from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, RustMeshValidationError

    return RustMeshProtocolError, RustMeshValidationError


def chosen_file_bytes(args: Mapping[str, object], path_key: str, *, extension: str, limit: int,
                      what: str) -> tuple[bytes, str]:
    """The bytes of a file named by ``path_key``, or of a game archive file the host's picker
    prepared (``source: "archive"``), with the name to show for it.

    An archive file is the picker's own catalogue entry and prepared copy: both must agree, and
    the copy's size and SHA-256 must match what the archive service prepared.
    """
    import hashlib

    protocol_error, validation_error = _errors()
    if args.get("source") == "archive":
        from cdmw.domain.archives.catalogue import ArchiveEntryDto
        from cdmw.domain.archives.catalogue_operations import PrepareEntryResult

        entry, prepared = args.get("_archive_entry"), args.get("_archive_prepared")
        if (not isinstance(entry, ArchiveEntryDto) or not isinstance(prepared, PrepareEntryResult)
                or prepared.entry.session_id != entry.session_id or prepared.entry.entry_id != entry.entry_id
                or prepared.entry.identity != entry.identity
                or str(entry.extension).lower() != extension):
            raise validation_error(f"Choose the {what} through the game archive picker.")
        if not 0 < int(prepared.size) <= limit:
            raise validation_error(f"This {what} is larger than the {limit // (1024 * 1024)} MiB limit.")
        path = Path(prepared.prepared_path)
        try:
            with path.open("rb") as source:
                data = source.read(limit + 1)
        except OSError as exc:
            raise validation_error(f"The prepared {what} could not be read; choose it from the archives again.") from exc
        if len(data) != int(prepared.size) or hashlib.sha256(data).hexdigest() != str(prepared.sha256).lower():
            raise validation_error(f"The prepared {what} changed; choose it from the archives again.")
        return data, str(entry.path).replace("\\", "/")
    if "source" in args:
        raise protocol_error(f"source must be archive, or name the {what} with {path_key}.")
    if any(key in args for key in ARCHIVE_CHOICE_KEYS):
        raise protocol_error("Archive choices come only from the game archive picker (source: archive).")
    raw = args.get(path_key)
    if not isinstance(raw, str) or not raw:
        raise validation_error(f"Choose a {what} file.")
    path = Path(raw).expanduser()
    if path.suffix.lower() != extension or not path.is_file():
        raise validation_error(f"Choose an extracted {extension} file for the {what}.")
    if path.stat().st_size > limit:
        raise validation_error(f"This {extension} file is larger than the {limit // (1024 * 1024)} MiB limit.")
    return path.read_bytes(), path.name


# -- capacities -----------------------------------------------------------------------

def vertex_capacity_of(session: object, submesh_index: int, capability: object):
    """Callable vertex -> 6 or 4 for one working-mesh part."""
    from cdmw.modding.mesh_pac_skin_contract import pac_skin_row_capacity

    replaced = set(getattr(capability, "replacement_submesh_indices", ()) or ())
    data = bytes(getattr(session, "original_data", b"") or b"")
    parts = getattr(getattr(session, "working_mesh", None), "submeshes", ()) or ()
    if submesh_index in replaced or not data or not 0 <= submesh_index < len(parts):
        return lambda _vertex: ORDINARY_SLOT_CAPACITY
    offsets = tuple(getattr(parts[submesh_index], "source_vertex_offsets", ()) or ())

    def capacity(vertex: int) -> int:
        try:
            offset = int(offsets[vertex])
        except (IndexError, TypeError, ValueError):
            return ORDINARY_SLOT_CAPACITY
        if offset < 0 or offset + 40 > len(data):
            return ORDINARY_SLOT_CAPACITY
        return pac_skin_row_capacity(data, offset)

    return capacity


# -- palette tree ---------------------------------------------------------------------

def _cache(authoring) -> dict:
    return authoring.state_cache.rig_tools


def _slot_influence_counts(session) -> dict[int, int]:
    counts: dict[int, int] = {}
    for part in getattr(session.working_mesh, "submeshes", ()) or ():
        for indices, weights in zip(part.bone_indices or (), part.bone_weights or ()):
            for slot in row_pairs(indices, weights):
                counts[slot] = counts.get(slot, 0) + 1
    return counts


def _item_set_pieces(session):
    """(local session, combined part indices) per PAC of a worn set; empty outside one."""
    from cdmw.services.mesh_asset_context import is_item_set, item_set_bindings

    context = getattr(session, "archive_refit_context", None)
    if not is_item_set(context):
        return []
    from cdmw.services.mesh_item_set_weights import asset_session

    bindings = item_set_bindings(session.working_mesh, context)
    return [(asset_session(session, asset, session.working_mesh, bindings[asset.asset_id]),
             tuple(bindings[asset.asset_id])) for asset in context.assets]


def _item_set_palette_names(authoring, session) -> set[str] | None:
    """Bone names any PAC of a worn set stores weights for; None outside a worn set."""
    pieces = _item_set_pieces(session)
    if not pieces:
        return None
    from cdmw.services.mesh_rust_authoring import _rust_skin_weight_capability

    names: set[str] = set()
    for local, _indices in pieces:
        names.update(slot_names(local, _rust_skin_weight_capability(local)).values())
    return names


def annotate_bone_palette(authoring, session, skeleton_state: dict, capability) -> None:
    """Give each bone row its palette slot, influence count and an honest reason."""
    bones = skeleton_state.get("bones")
    if not isinstance(bones, list):
        return
    from cdmw.services.mesh_rust_state_cache import skeleton_identity

    cache = _cache(authoring)
    key = (authoring.state_cache.weight_revision, skeleton_identity(session), tuple(capability.palette),
           tuple(sorted(capability.skeleton_bone_to_palette_slot.items())))
    cached = cache.get("palette")
    if cached is None or cached[0] != key:
        cache["palette"] = key, _slot_influence_counts(session)
    counts = cache["palette"][1]
    bone_to_slot = dict(capability.skeleton_bone_to_palette_slot)
    per_asset = bool(skeleton_state.get("weight_edit_capability", {}).get("per_asset"))
    names = {int(bone.get("index", -1)): str(bone.get("name", "")) for bone in bones}
    set_names = cache.get("set_palette")
    if set_names is None or set_names[0] != key:
        cache["set_palette"] = key, _item_set_palette_names(authoring, session)
    set_names = cache["set_palette"][1]
    if set_names is not None:
        # A worn set: each PAC has its own palette. A bone is editable when any piece stores it;
        # its slot differs per piece, so none is shown.
        bone_to_slot = {index: -1 for index, name in names.items() if name in set_names}
        name_counts: dict[str, int] = {}
        for local, _indices in _item_set_pieces(session):
            local_counts = _slot_influence_counts(local)
            from cdmw.services.mesh_rust_authoring import _rust_skin_weight_capability

            local_names = slot_names(local, _rust_skin_weight_capability(local))
            for s, bname in local_names.items():
                if bname and local_counts.get(s, 0):
                    name_counts[bname] = name_counts.get(bname, 0) + int(local_counts[s])
    else:
        name_counts = {}
    in_palette_names = {names.get(index, "") for index in bone_to_slot}
    palette_size = len(capability.palette)
    for bone in bones:
        index = int(bone.get("index", -1))
        slot = bone_to_slot.get(index)
        name = str(bone.get("name", ""))
        mirror = mirrored_bone_name(name)
        bone["side"] = bone_side(name)
        bone["mirror_name"] = mirror or ""
        bone["mirror_in_palette"] = bool(mirror) and mirror in in_palette_names
        bone["in_palette"] = slot is not None
        bone["palette_slot"] = -1 if slot is None else int(slot)
        if set_names is not None:
            bone["influence_count"] = int(name_counts.get(name, 0)) if slot is not None else 0
        else:
            bone["influence_count"] = 0 if slot is None or per_asset or slot < 0 else int(counts.get(slot, 0))
        if slot is not None:
            bone["palette_reason"] = ""
        elif set_names is not None:
            bone["palette_reason"] = "No piece of this set stores weights for this bone in its PAC palette."
        elif not palette_size:
            bone["palette_reason"] = "This PAC's bone palette is not resolved, so no bone can be weighted here."
        else:
            bone["palette_reason"] = (
                f"Not in this PAC's {palette_size}-bone palette. The PAC can only store weights for its "
                "palette bones; adding a bone to the palette is not supported."
            )
    from cdmw.services.mesh_asset_context import is_item_set

    if not is_item_set(getattr(session, "archive_refit_context", None)):
        capacities: dict[int, object] = {}
        for row in skeleton_state.get("selected_vertex_weights") or ():
            index = int(row.get("submesh_index", -1))
            if index not in capacities:
                capacities[index] = vertex_capacity_of(session, index, capability)
            row["capacity"] = int(capacities[index](int(row.get("vertex_index", -1))))
    else:
        from types import SimpleNamespace

        no_replacement = SimpleNamespace(replacement_submesh_indices=())
        piece_caps: dict[int, object] = {}
        for local, indices in _item_set_pieces(session):
            for position, combined in enumerate(indices):
                piece_caps[combined] = vertex_capacity_of(local, position, no_replacement)
        for row in skeleton_state.get("selected_vertex_weights") or ():
            index = int(row.get("submesh_index", -1))
            cap_fn = piece_caps.get(index)
            if cap_fn is not None:
                row["capacity"] = int(cap_fn(int(row.get("vertex_index", -1))))
    skeleton_state["palette_bone_count"] = sum(1 for bone in bones if bone.get("in_palette"))
    skeleton_state["weighted_bone_count"] = sum(1 for bone in bones if bone.get("influence_count", 0) > 0)


# -- diagnostics ----------------------------------------------------------------------

def rig_diagnostics_state(authoring, session, capability) -> dict[str, object]:
    """Vertices per diagnostic kind, bounded; the editor selects them locally."""
    from cdmw.services.mesh_rust_state_cache import skeleton_identity

    cache = _cache(authoring)
    key = (authoring.state_cache.weight_revision, skeleton_identity(session),
           tuple(getattr(capability, "replacement_submesh_indices", ()) or ()))
    cached = cache.get("diagnostics")
    if cached is not None and cached[0] == key:
        return cached[1]
    kinds: dict[str, dict[str, object]] = {kind: {"count": 0, "parts": []} for kind in DIAGNOSTIC_KINDS}
    truncated = False
    pieces = _item_set_pieces(session)
    if pieces:
        from types import SimpleNamespace

        # Each PAC's own records say which vertices are cloth-bound.
        no_replacement = SimpleNamespace(replacement_submesh_indices=())
        rows = [(combined, local.working_mesh.submeshes[position], vertex_capacity_of(local, position, no_replacement))
                for local, indices in pieces for position, combined in enumerate(indices)]
    else:
        rows = [(index, part, vertex_capacity_of(session, index, capability))
                for index, part in enumerate(getattr(session.working_mesh, "submeshes", ()) or ())]
    for index, part, capacity in sorted(rows, key=lambda row: row[0]):
        indices, weights = tuple(part.bone_indices or ()), tuple(part.bone_weights or ())
        if not indices and not weights:
            continue
        found = classify_rows(indices, weights, capacity)
        for kind, rows in found.items():
            if not rows:
                continue
            entry = kinds[kind]
            entry["count"] = int(entry["count"]) + len(rows)
            listed = sum(len(row["vertices"]) for row in entry["parts"])
            room = MAX_DIAGNOSTIC_VERTICES - listed
            if room <= 0:
                truncated = True
                continue
            if len(rows) > room:
                truncated = True
            entry["parts"].append({"submesh_index": index, "vertices": list(rows[:room])})
    state = {"available": True, "reason": "", "kinds": kinds, "truncated": truncated,
             "limit": MAX_DIAGNOSTIC_VERTICES}
    cache["diagnostics"] = key, state
    return state


# -- live pose ------------------------------------------------------------------------

def _slot_to_bone_index(session, capability) -> tuple[dict[int, int] | None, str]:
    """Palette slot -> skeleton bone index, or (None, '') when rows already name bones.

    Never returns raw PAC palette slot indices as skeleton bone indices when a PAC has a
    palette that failed full resolution; instead resolves via ``resolve_pac_bone_palette``
    or per-slot hashes from ``decoded_pac_bone_palette`` (mapping unmatched slots to -1).
    """
    palette = tuple(getattr(capability, "palette", ()) or ())
    skeleton = getattr(session, "skeleton", None)
    bones = tuple(getattr(skeleton, "bones", ()) or ())
    if palette:
        return {
            slot: int(getattr(bones[ordinal], "index", ordinal))
            for slot, ordinal in enumerate(palette)
            if 0 <= ordinal < len(bones)
        }, ""

    mesh_format = str(getattr(session, "mesh_format", "") or "").strip().lower()
    original_data = bytes(getattr(session, "original_data", b"") or b"")
    if mesh_format != "pac" or not original_data or not bones:
        return None, ""

    from cdmw.modding.mesh_parser import decoded_pac_bone_palette, resolve_pac_bone_palette

    full = tuple(resolve_pac_bone_palette(original_data, skeleton))
    if full:
        return {
            slot: int(getattr(bones[ordinal], "index", ordinal))
            for slot, ordinal in enumerate(full)
            if 0 <= ordinal < len(bones)
        }, ""

    decoded = decoded_pac_bone_palette(original_data)
    if decoded:
        by_hash: dict[int, int] = {}
        for ordinal, bone in enumerate(bones):
            try:
                name_hash = int(getattr(bone, "name_hash", 0))
            except (TypeError, ValueError):
                continue
            by_hash.setdefault(name_hash, int(getattr(bone, "index", ordinal)))
        partial = {slot: by_hash.get(int(name_hash), -1) for slot, name_hash in enumerate(decoded)}
        if any(index >= 0 for index in partial.values()):
            return partial, ""
    return None, "This mesh's bone palette does not match the attached rig."


def posed_positions(
    session,
    capability,
    rotations,
    *,
    neutral_appearance=None,
) -> dict[int, dict[int, tuple[float, float, float]]]:
    """Changed vertex positions for a pose, after mapping PAC palette slots to bones."""
    from types import SimpleNamespace

    from cdmw.domain.mesh.skeleton import mesh_pose_deformed_vertices

    remap, palette_error = _slot_to_bone_index(session, capability)
    if palette_error:
        return {}
    parts = []
    for part in getattr(session.working_mesh, "submeshes", ()) or ():
        indices = tuple(part.bone_indices or ())
        if remap is not None:
            indices = tuple(tuple(remap.get(int(slot), -1) for slot in row) for row in indices)
        parts.append(SimpleNamespace(vertices=tuple(part.vertices or ()), bone_indices=indices,
                                     bone_weights=tuple(part.bone_weights or ())))
    skin_matrices = getattr(neutral_appearance, "skin_matrices", None)
    deformed = mesh_pose_deformed_vertices(
        SimpleNamespace(submeshes=parts),
        session.skeleton,
        rotations,
        neutral_skin_matrices=skin_matrices,
    )
    changed: dict[int, dict[int, tuple[float, float, float]]] = {}
    for submesh_index, vertices in deformed.items():
        original = parts[submesh_index].vertices
        rows = {vertex: position for vertex, position in enumerate(vertices)
                if any(abs(float(position[axis]) - float(original[vertex][axis])) > 1e-6 for axis in range(3))}
        if rows:
            changed[submesh_index] = rows
    return changed


def rig_pose_state(authoring, session, capability, skeleton_summary) -> dict[str, object]:
    from cdmw.services.mesh_rust_state_cache import skeleton_identity
    from cdmw.services.mesh_service_rigging import _effective_pose_rotations

    playback = getattr(skeleton_summary, "animation_playback", None)
    clip = getattr(session, "animation_clip", None)
    selected = int(getattr(session, "selected_bone_index", -1))
    rotation = tuple(getattr(session, "bone_pose_rotations", {}).get(selected, (0.0, 0.0, 0.0)))
    state: dict[str, object] = {
        "enabled": bool(getattr(session, "pose_preview_enabled", False)),
        "selected_rotation": [float(value) for value in rotation[:3]],
        "posed_bone_count": sum(1 for value in getattr(session, "bone_pose_rotations", {}).values()
                                if any(abs(float(c)) > 1e-6 for c in tuple(value)[:3])),
        "poses": list(POSE_NAMES),
        "active_pose": str(_cache(authoring).get("active_pose", "")),
        "bind_pose_exports": True,
        "clip": {
            "loaded": clip is not None,
            "source": Path(str(getattr(clip, "source", "") or "")).name,
            "ready": bool(getattr(playback, "ready", False)),
            "playing": bool(getattr(session, "animation_playback_enabled", False)),
            "time_seconds": float(getattr(playback, "time_seconds", 0.0) or 0.0),
            "duration_seconds": float(getattr(playback, "duration_seconds", 0.0) or 0.0),
            "frame_rate": float(getattr(playback, "frame_rate", 0.0) or 0.0),
            "status": str(getattr(playback, "status", "") or ""),
            "blockers": [str(item) for item in tuple(getattr(playback, "blockers", ()) or ())[:4]],
        },
        "available": False,
        "reason": "",
    }
    from cdmw.services.mesh_asset_context import is_item_set

    if getattr(session, "skeleton", None) is None:
        state["reason"] = "Attach a rig before posing: no PAB skeleton was found for this mesh."
        return state
    if is_item_set(getattr(session, "archive_refit_context", None)):
        state["reason"] = "Pose preview shows one PAC at a time. Open one piece of the set to pose it."
        return state
    remap, palette_error = _slot_to_bone_index(session, capability)
    if palette_error:
        state["reason"] = palette_error
        return state
    state["available"] = True
    if not state["enabled"]:
        return state
    rotations = _effective_pose_rotations(session)
    if not rotations:
        state["reason"] = "Bind pose. Turn a bone, pick a test pose or play a clip."
        return state
    vertex_total = sum(len(part.vertices or ()) for part in session.working_mesh.submeshes)
    if vertex_total > MAX_POSE_VERTICES:
        state["reason"] = f"Pose preview is limited to {MAX_POSE_VERTICES} vertices; this mesh has {vertex_total}."
        return state
    neutral_appearance = getattr(authoring, "neutral_appearance", None)
    neutral_key = str(getattr(neutral_appearance, "source", "") or "")
    remap_key = tuple(sorted(remap.items())) if remap is not None else ()
    cache = _cache(authoring)
    key = (authoring.state_cache.weight_revision, authoring.state_cache.geometry_revision,
           skeleton_identity(session), tuple(sorted((int(k), tuple(v)) for k, v in rotations.items())),
           tuple(capability.palette), remap_key, neutral_key)
    cached = cache.get("pose_file")
    if cached is None or cached[0] != key:
        from cdmw.services.mesh_rust_authoring import _atomic_write_payload

        changed = posed_positions(session, capability, rotations, neutral_appearance=neutral_appearance)
        payload = {"version": 1, "parts": [
            {"submesh_index": index, "positions": [
                [vertex, round(float(p[0]), 6), round(float(p[1]), 6), round(float(p[2]), 6)]
                for vertex, p in sorted(rows.items())]}
            for index, rows in sorted(changed.items())]}
        count = sum(len(rows) for rows in changed.values())
        reference = _atomic_write_payload(authoring.root, POSE_FILE, payload, data_type=POSE_DATA_TYPE,
                                          element_count=max(1, count), expected_root_identity=authoring.root_identity)
        cache["pose_file"] = key, {"file": reference, "vertex_count": count}
    entry = cache["pose_file"][1]
    state["file"] = dict(entry["file"])
    state["posed_vertex_count"] = int(entry["vertex_count"])
    state["revision"] = str(entry["file"].get("sha256", ""))[:16]
    return state


def pose_preview_active(service, session_id) -> bool:
    """A Rig page pose or clip is shown; outputs (Finish, exports, Live Link) still use the bind pose."""
    try:
        session = service._session(session_id)
    except (KeyError, AttributeError):
        return False
    return bool(getattr(session, "pose_preview_active_cached", False))


def run_rig_pose_command(authoring, command: str, args: Mapping[str, object]) -> dict[str, object]:
    """Pose and clip commands. They change preview state only."""
    from cdmw.services.mesh_rust_authoring import _finite_command_float, _require_argument_keys

    protocol_error, validation_error = _errors()
    _require_argument_keys(args, POSE_ARGUMENTS[command], command)
    service, key = authoring.shadow_service, authoring.shadow_session_id
    session = service._session(key)
    if session.skeleton is None:
        raise validation_error("Attach a rig before posing: no PAB skeleton was found for this mesh.")
    cache = _cache(authoring)
    if command == "rig_pose_preview":
        enabled = args.get("enabled")
        if type(enabled) is not bool:
            raise protocol_error("rig_pose_preview enabled must be true or false.")
        if not enabled and session.animation_clip is not None:
            # A playing clip turns the preview back on with its next frame; off means off.
            service.set_animation_playback(key, False)
        service.set_pose_preview(key, enabled)
    elif command == "rig_pose_set_rotation":
        raw = args.get("rotation")
        if not isinstance(raw, list) or len(raw) != 3:
            raise protocol_error("rig_pose_set_rotation needs rotation as [x, y, z] degrees.")
        target = tuple(_finite_command_float(value, "pose rotation") for value in raw)
        if any(abs(value) > 360.0 for value in target):
            raise validation_error("A pose rotation must be within -360 and 360 degrees.")
        selected = int(session.selected_bone_index)
        if selected < 0:
            raise validation_error("Choose a bone to turn first.")
        with session.export_lock:
            current = tuple(session.bone_pose_rotations.get(selected, (0.0, 0.0, 0.0)))
        service.rotate_selected_bone(key, [t - c for t, c in zip(target, current)])
        cache["active_pose"] = ""
    elif command == "rig_pose_reset":
        scope = str(args.get("scope", "all") or "all")
        if scope not in {"bone", "all"}:
            raise protocol_error("rig_pose_reset scope must be bone or all.")
        if scope == "all":
            service.reset_pose(key)
            cache["active_pose"] = "Rest"
        else:
            from cdmw.services.mesh_service_rigging import _sync_pose_preview_cached

            selected = int(session.selected_bone_index)
            with session.export_lock:
                session.bone_pose_rotations.pop(selected, None)
                _sync_pose_preview_cached(session)
        cache.pop("pose_file", None)
    elif command == "rig_pose_apply_preset":
        from cdmw.services.mesh_service_rigging import _sync_pose_preview_cached

        pose = str(args.get("pose", "") or "")
        if pose not in POSE_NAMES:
            raise protocol_error(f"Unknown test pose: {pose or '(empty)'}")
        rotations = stress_pose_rotations(tuple(getattr(session.skeleton, "bones", ()) or ()), pose)
        if pose != "Rest" and not rotations:
            raise validation_error("This rig has no bones the test pose can turn.")
        if pose == "Rest":
            service.reset_pose(key)
            cache.pop("pose_file", None)
        else:
            service.reset_pose_rotations_only(key)
            cache.pop("pose_file", None)
            with session.export_lock:
                session.bone_pose_rotations.update(rotations)
                session.pose_preview_enabled = True
                _sync_pose_preview_cached(session)
        cache["active_pose"] = pose
    elif command == "rig_clip_load":
        data, name = chosen_file_bytes(args, "path", extension=".paa", limit=MAX_CLIP_BYTES,
                                       what=".paa animation clip")
        from cdmw.modding.animation_parser import parse_paa_animation_clip

        try:
            clip, summary = parse_paa_animation_clip(data, name, skeleton=session.skeleton)
        except ValueError as exc:
            raise validation_error(str(exc)) from exc
        if clip is None:
            raise validation_error(
                f"{name} has no animation tracks for this rig's bones "
                f"({summary.table_count} tables, {summary.exact_bone_hash_track_count} matched)."
            )
        service.attach_animation_clip(key, clip)
        service.set_pose_preview(key, True)
    elif command == "rig_clip_clear":
        service.clear_animation_clip(key)
    elif command == "rig_clip_playback":
        playing = args.get("playing")
        if type(playing) is not bool:
            raise protocol_error("rig_clip_playback playing must be true or false.")
        if session.animation_clip is None:
            raise validation_error("Load a .paa clip first.")
        service.set_animation_playback(key, playing)
    elif command == "rig_clip_scrub":
        fraction = _finite_command_float(args.get("fraction"), "clip position")
        if not 0.0 <= fraction <= 1.0:
            raise protocol_error("rig_clip_scrub fraction must be from 0 to 1.")
        if session.animation_clip is None:
            raise validation_error("Load a .paa clip first.")
        service.scrub_animation_fraction(key, fraction)
    elif command == "rig_clip_step":
        seconds = _finite_command_float(args.get("seconds"), "clip step")
        if not 0.0 < seconds <= 2.0:
            raise protocol_error("rig_clip_step seconds must be above 0 and at most 2.")
        if session.animation_clip is None:
            raise validation_error("Load a .paa clip first.")
        service.step_animation(key, seconds)
    else:
        raise protocol_error(f"Unsupported pose command: {command}")
    return {"status": "ok", "command": command}


# -- weight rows ----------------------------------------------------------------------

@dataclass(frozen=True)
class ReferenceSource:
    """A donor Part's surface and rows, with bones named (never passed as JSON)."""

    vertices: tuple
    faces: tuple
    rows: tuple  # per vertex: ((bone name, weight), ...)
    label: str = ""


@dataclass(frozen=True)
class TargetPositions:
    """The receiving Parts' vertices in game coordinates, for a donor read from a PAC file."""

    parts: Mapping[int, tuple]


PAINT_MODES = ("add", "subtract", "set", "smooth")
MIRROR_DIRECTIONS = ("l_to_r", "r_to_l")
MAX_REFERENCE_WORK = 1_500_000_000  # target vertices x donor faces (about a minute)
MAX_REFERENCE_FACES = 250_000
ROW_LABELS = {
    "rig_set_weight": ("set_vertex_weights", "Set Bone Weight"),
    "rig_paint_stroke": ("paint_vertex_weights", "Paint Weights"),
    "rig_smooth_weights": ("smooth_vertex_weights", "Smooth Weights"),
    "rig_prune_weights": ("prune_vertex_weights", "Prune Tiny Weights"),
    "rig_mirror_weights": ("mirror_vertex_weights", "Mirror Weights"),
    "rig_transfer_reference_weights": ("transfer_reference_weights", "Transfer Weights from Reference"),
}


def row_command_needs_bone(command: str, args: Mapping[str, object]) -> bool:
    return command == "rig_set_weight" or (command == "rig_paint_stroke" and args.get("mode") != "smooth")


def _target_vertices(args, selection, session) -> dict[int, tuple[int, ...]]:
    """Explicit target vertices: the selection, its whole Parts, or one named vertex in it."""
    protocol_error, validation_error = _errors()
    submeshes = session.working_mesh.submeshes
    targets = {int(index): set(rows) for index, rows in selection.vertex_map().items()}
    for index in selection.source_indices:
        if 0 <= int(index) < len(submeshes):
            targets.setdefault(int(index), set()).update(range(len(submeshes[int(index)].vertices)))
    vertex = args.get("vertex")
    if vertex is not None:
        if (not isinstance(vertex, list) or len(vertex) != 2
                or any(isinstance(item, bool) or not isinstance(item, int) for item in vertex)):
            raise protocol_error("vertex must be [part, vertex].")
        submesh_index, vertex_index = vertex
        if vertex_index not in targets.get(submesh_index, set()):
            raise validation_error("Edit a vertex that is in the explicit selection.")
        targets = {submesh_index: {vertex_index}}
    return {index: tuple(sorted(rows)) for index, rows in targets.items() if rows}


def resolve_row_bone_slot(args, session, capability) -> int:
    from cdmw.services.mesh_rust_authoring import _strict_command_index

    _protocol_error, validation_error = _errors()
    raw = args.get("bone_index")
    bone_index = int(session.selected_bone_index) if raw is None else _strict_command_index(raw, "bone index")
    if bone_index < 0:
        raise validation_error("Choose a bone first.")
    slot = capability.skeleton_bone_to_palette_slot.get(bone_index)
    if slot is None:
        raise validation_error(
            "This bone is not in the PAC's bone palette, so the PAC cannot store a weight for it."
        )
    return int(slot)


def slot_names(session, capability) -> dict[int, str]:
    """Palette slot -> bone name for the session's PAC."""
    bones = tuple(getattr(getattr(session, "skeleton", None), "bones", ()) or ())
    return {slot: str(getattr(bones[ordinal], "name", "")) for slot, ordinal in enumerate(capability.palette)
            if 0 <= ordinal < len(bones)}


def _bool_arg(args, name, default, command) -> bool:
    protocol_error, _validation_error = _errors()
    value = args.get(name, default)
    if type(value) is not bool:
        raise protocol_error(f"{command} {name} must be true or false.")
    return value


def _fraction_arg(args, name, command, *, low_open=True) -> float:
    from cdmw.services.mesh_rust_authoring import _finite_command_float

    protocol_error, _validation_error = _errors()
    value = _finite_command_float(args.get(name), f"{command} {name}")
    if not ((0.0 < value) if low_open else (0.0 <= value)) or value > 1.0:
        raise protocol_error(f"{command} {name} must be {'above' if low_open else 'at least'} 0 and at most 1.")
    return value


def _rows_of(part):
    return {vertex: (tuple(part.bone_indices[vertex]), tuple(part.bone_weights[vertex]))
            for vertex in range(len(part.vertices))}


def _guard(index, vertex, call):
    _protocol_error, validation_error = _errors()
    try:
        return call()
    except RigWeightError as exc:
        raise validation_error(f"Part {index}, vertex {vertex}: {exc}") from exc


def _part_tolerance(part) -> float:
    points = [tuple(float(c) for c in tuple(v)[:3]) for v in part.vertices]
    if not points:
        return 1e-4
    low = [min(p[a] for p in points) for a in range(3)]
    high = [max(p[a] for p in points) for a in range(3)]
    diagonal = math.sqrt(sum((h - lo) ** 2 for h, lo in zip(high, low)))
    return max(1e-4, diagonal * 0.005)


def _mirror_slots(session, capability):
    names = slot_names(session, capability)
    return names, mirrored_slot_map(names)


def _row_op(mode, slot, strength, normalize):
    def apply(indices, weights, capacity):
        if mode == "set":
            target = strength
        else:
            current = row_pairs(indices, weights).get(slot, 0.0)
            target = min(1.0, max(0.0, current + (strength if mode == "add" else -strength)))
        if normalize:
            return set_slot_weight(indices, weights, slot, target, capacity)
        pairs = row_pairs(indices, weights)
        if slot not in pairs and len(pairs) >= capacity and target > 0.0:
            raise RigWeightError(f"This vertex already holds {capacity} bones, the most its record can store.")
        if target <= 0.0:
            pairs.pop(slot, None)
        else:
            pairs[slot] = target
        return pack_row(pairs, capacity)
    return apply


def _plan_set(args, session, targets, capability, command):
    from cdmw.services.mesh_rust_authoring import _finite_command_float

    protocol_error, _validation_error = _errors()
    slot = resolve_row_bone_slot(args, session, capability)
    weight = _finite_command_float(args.get("weight"), "bone weight")
    if not 0.0 <= weight <= 1.0:
        raise protocol_error("rig_set_weight weight must be from 0 to 1.")
    operation = _row_op("set", slot, weight, _bool_arg(args, "normalize", True, command))
    planned = {}
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        capacity = vertex_capacity_of(session, index, capability)
        planned[index] = {vertex: _guard(index, vertex, lambda v=vertex: operation(
            part.bone_indices[v], part.bone_weights[v], capacity(v))) for vertex in vertices}
    return planned


def _plan_smooth(session, targets, capability, strength, iterations):
    planned = {}
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        adjacency = face_adjacency(part.faces, len(part.vertices))
        rows = _rows_of(part)
        capacity = vertex_capacity_of(session, index, capability)
        try:
            changed = laplacian_smooth(rows, adjacency, vertices, capacity, strength=strength, iterations=iterations)
        except RigWeightError as exc:
            _protocol_error, validation_error = _errors()
            raise validation_error(f"Part {index}: {exc}") from exc
        if changed:
            planned[index] = changed
    return planned


def _symmetric_targets(session, targets):
    """Each part's mirror partners of the targets that are not targets themselves."""
    partners: dict[int, dict[int, int]] = {}
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        found = mirror_vertex_partners(part.vertices, vertices, tolerance=_part_tolerance(part))
        chosen = set(vertices)
        extra = {partner: vertex for vertex, partner in found.items() if partner not in chosen}
        if extra:
            partners[index] = extra
    return partners


def _plan_paint(args, session, targets, capability, command):
    from cdmw.services.mesh_rust_authoring import _strict_command_index

    protocol_error, validation_error = _errors()
    mode = str(args.get("mode", "") or "")
    if mode not in PAINT_MODES:
        raise protocol_error(f"rig_paint_stroke mode must be one of {', '.join(PAINT_MODES)}.")
    strength = _fraction_arg(args, "strength", command)
    normalize = _bool_arg(args, "normalize", True, command)
    symmetry = _bool_arg(args, "symmetry", False, command)
    mirrored = _symmetric_targets(session, targets) if symmetry else {}
    if mode == "smooth":
        iterations = _strict_command_index(args.get("iterations", 1), "smoothing passes")
        planned = _plan_smooth(session, targets, capability, strength, iterations)
        if mirrored:
            extra = _plan_smooth(session, {i: tuple(sorted(rows)) for i, rows in mirrored.items()},
                                 capability, strength, iterations)
            for index, rows in extra.items():
                planned.setdefault(index, {}).update(rows)
        return planned
    slot = resolve_row_bone_slot(args, session, capability)
    planned = {}
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        capacity = vertex_capacity_of(session, index, capability)
        operation = _row_op(mode, slot, strength, normalize)
        planned[index] = {vertex: _guard(index, vertex, lambda v=vertex: operation(
            part.bone_indices[v], part.bone_weights[v], capacity(v))) for vertex in vertices}
    if mirrored:
        names, mapping = _mirror_slots(session, capability)
        mirror_slot = mapping.get(slot, slot)
        if mirror_slot is None:
            raise validation_error(
                f"Symmetry needs {mirrored_bone_name(names.get(slot, '')) or 'the mirrored bone'}, "
                "which this PAC's palette does not hold. Turn symmetry off to paint one side."
            )
        operation = _row_op(mode, mirror_slot, strength, normalize)
        for index, partners in mirrored.items():
            part = session.working_mesh.submeshes[index]
            capacity = vertex_capacity_of(session, index, capability)
            rows = planned.setdefault(index, {})
            for vertex in partners:
                rows[vertex] = _guard(index, vertex, lambda v=vertex: operation(
                    part.bone_indices[v], part.bone_weights[v], capacity(v)))
    return planned


def _plan_prune(args, session, targets, capability, command):
    from cdmw.services.mesh_rust_authoring import _finite_command_float

    protocol_error, _validation_error = _errors()
    threshold = _finite_command_float(args.get("threshold", 0.01), "prune threshold")
    if not 0.0 <= threshold <= 0.5:
        raise protocol_error("rig_prune_weights threshold must be from 0 to 0.5.")
    planned = {}
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        capacity = vertex_capacity_of(session, index, capability)
        planned[index] = {vertex: _guard(index, vertex, lambda v=vertex: prune_and_normalize(
            part.bone_indices[v], part.bone_weights[v], capacity(v), threshold=threshold)) for vertex in vertices}
    return planned


def _plan_mirror(args, session, targets, capability, command):
    from cdmw.domain.mesh.skeleton import summarize_skeleton_bones

    protocol_error, validation_error = _errors()
    direction = str(args.get("direction", "") or "")
    if direction not in MIRROR_DIRECTIONS:
        raise protocol_error("rig_mirror_weights direction must be l_to_r or r_to_l.")
    sign = side_axis_sign(summarize_skeleton_bones(session.skeleton))
    if sign == 0.0:
        raise validation_error("This rig's left and right bones cannot be told apart, so weights cannot be mirrored.")
    names, mapping = _mirror_slots(session, capability)
    # Targets are on the receiving side: the right side for Left to Right.
    receiving = -sign if direction == "l_to_r" else sign
    planned, unmatched, considered = {}, 0, 0
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        tolerance = _part_tolerance(part)
        receivers = [v for v in vertices if float(part.vertices[v][0]) * receiving > tolerance]
        considered += len(receivers)
        partners = mirror_vertex_partners(part.vertices, receivers, tolerance=tolerance)
        unmatched += len(receivers) - len(partners)
        capacity = vertex_capacity_of(session, index, capability)
        rows = {}
        for vertex, partner in partners.items():
            rows[vertex] = _guard(index, vertex, lambda p=partner, v=vertex: mirror_row(
                part.bone_indices[p], part.bone_weights[p], mapping, capacity(v), slot_names=names))
        if rows:
            planned[index] = rows
    if not considered:
        side = "right" if direction == "l_to_r" else "left"
        raise validation_error(f"Select vertices on the {side} side: they receive the mirrored weights.")
    if not planned:
        raise validation_error("No selected vertex has a mirrored partner on the other side of this part.")
    return planned, unmatched


def reference_source_for_part(session, part_index: int, names: Mapping[int, str], label: str = "") -> ReferenceSource:
    _protocol_error, validation_error = _errors()
    parts = session.working_mesh.submeshes
    if not 0 <= part_index < len(parts):
        raise validation_error(f"Part {part_index} does not exist.")
    part = parts[part_index]
    if len(part.bone_indices) != len(part.vertices) or not part.faces:
        raise validation_error(f"Part {part_index} has no weighted surface to transfer from.")
    rows = []
    for indices, weights in zip(part.bone_indices, part.bone_weights):
        rows.append(tuple((names[slot], weight) for slot, weight in row_pairs(indices, weights).items()
                          if slot in names))
    if not any(rows):
        raise validation_error(f"Part {part_index} has no named skin weights to transfer.")
    return ReferenceSource(tuple(tuple(v) for v in part.vertices), tuple(tuple(f) for f in part.faces),
                           tuple(rows), label or f"Part {part_index}")


def reference_source_from_pac(data: bytes, name: str, skeleton) -> ReferenceSource:
    """A donor PAC's LOD 0 surface and rows, with bones named through this mesh's rig.

    The donor's palette must resolve against the same skeleton, so its slots name the bones
    this mesh's palette is matched to by name. It is read as the game stores it (game
    coordinates); the receiving vertices are matched in those coordinates too.
    """
    from cdmw.modding.mesh_parser import parse_pac, resolve_pac_bone_palette

    _protocol_error, validation_error = _errors()
    label = Path(str(name).replace("\\", "/")).name or "the donor PAC"
    try:
        mesh = parse_pac(data, str(name))
    except Exception as exc:  # noqa: BLE001 - any parser refusal is the answer
        raise validation_error(f"{label} is not a PAC CDMW can read: {exc}") from exc
    bones = tuple(getattr(skeleton, "bones", ()) or ())
    palette = tuple(resolve_pac_bone_palette(data, skeleton)) if bones else ()
    if not palette:
        raise validation_error(
            f"The bones of {label} do not match this mesh's rig, so its weights cannot be named. "
            "Choose a donor made for the same skeleton."
        )
    names = {slot: str(getattr(bones[ordinal], "name", "")) for slot, ordinal in enumerate(palette)
             if 0 <= ordinal < len(bones)}
    vertices: list[tuple] = []
    faces: list[tuple] = []
    rows: list[tuple] = []
    for part in getattr(mesh, "submeshes", ()) or ():
        if len(part.bone_indices) != len(part.vertices) or not part.faces:
            continue
        offset = len(vertices)
        vertices.extend(tuple(vertex) for vertex in part.vertices)
        faces.extend(tuple(int(index) + offset for index in face[:3]) for face in part.faces)
        for indices, weights in zip(part.bone_indices, part.bone_weights):
            rows.append(tuple((names[slot], weight) for slot, weight in row_pairs(indices, weights).items()
                              if slot in names))
    if not faces or not any(rows):
        raise validation_error(f"{label} has no weighted surface to transfer from.")
    if len(faces) > MAX_REFERENCE_FACES:
        raise validation_error(f"{label} has more than {MAX_REFERENCE_FACES:,} faces; choose a smaller donor.")
    return ReferenceSource(tuple(vertices), tuple(faces), tuple(rows), label)


def outside_donor_arguments(authoring, args: Mapping[str, object]) -> dict[str, object]:
    """``rig_transfer_reference_weights`` with a PAC file or archive donor, made ready to plan.

    Reads and names the donor, and gives the receiving vertices in game coordinates when the
    editor shows them in another body's (a character appearance or an archive Refit).
    """
    _protocol_error, validation_error = _errors()
    if "source_part" in args:
        raise validation_error("Choose one reference: an open Part, a PAC file or a game archive PAC.")
    data, name = chosen_file_bytes(args, "donor_path", extension=".pac", limit=MAX_DONOR_BYTES,
                                   what="donor PAC")
    service, key = authoring.shadow_service, authoring.shadow_session_id
    session = service._session(key)
    if session.skeleton is None:
        raise validation_error("Attach a rig before transferring weights: no PAB skeleton was found for this mesh.")
    reference = reference_source_from_pac(data, name, session.skeleton)
    working = service.working_mesh(key, clone=True)
    shown = authoring._source_coordinate_mesh(working) if hasattr(authoring, "_source_coordinate_mesh") else working
    parts, game = tuple(working.submeshes), tuple(getattr(shown, "submeshes", ()) or ())
    if len(game) != len(parts) or any(len(a.vertices) != len(b.vertices) for a, b in zip(parts, game)):
        raise validation_error(
            "This mesh's Parts cannot be matched to the game's coordinates for an outside donor. "
            "Transfer from an open Part instead."
        )
    rest = {name_: value for name_, value in args.items()
            if name_ not in {"donor_path", "source", *ARCHIVE_CHOICE_KEYS}}
    return {**rest, "_reference": reference,
            "_target_positions": TargetPositions({index: tuple(tuple(v) for v in part.vertices)
                                                  for index, part in enumerate(game)})}


def _plan_reference(args, session, targets, capability, command):
    from cdmw.domain.mesh.weight_transfer import (
        nearest_surface_samples,
        percentile_95,
        spatial_transfer_distance_limit,
    )
    from cdmw.services.mesh_rust_authoring import _strict_command_index

    protocol_error, validation_error = _errors()
    reference = args.get("_reference")
    names = slot_names(session, capability)
    if reference is None:
        if args.get("source_part") is None:
            raise validation_error("Choose a reference: an open Part, a donor PAC file or a game archive PAC.")
        source_part = _strict_command_index(args.get("source_part"), "reference part")
        if source_part in targets:
            raise validation_error("Choose a reference Part other than the Parts receiving the weights.")
        reference = reference_source_for_part(session, source_part, names)
    elif not isinstance(reference, ReferenceSource):
        raise protocol_error("rig_transfer_reference_weights received an invalid reference.")
    positions = args.get("_target_positions")
    if positions is not None and not isinstance(positions, TargetPositions):
        raise protocol_error("rig_transfer_reference_weights received invalid target positions.")
    work = sum(len(v) for v in targets.values()) * max(1, len(reference.faces))
    if work > MAX_REFERENCE_WORK:
        raise validation_error("Too many vertices for one reference transfer; select a smaller area.")
    bone_ids = sorted({name for row in reference.rows for name, _weight in row})
    id_of = {name: number for number, name in enumerate(bone_ids)}
    source_indices = [tuple(id_of[name] for name, _w in row) for row in reference.rows]
    source_weights = [tuple(w for _name, w in row) for row in reference.rows]
    slot_by_name = {name: slot for slot, name in names.items()}
    limit = spatial_transfer_distance_limit(reference.vertices)
    planned, distances, dropped = {}, [], set()
    for index, vertices in targets.items():
        part = session.working_mesh.submeshes[index]
        points = positions.parts[index] if positions is not None else part.vertices
        capacity = vertex_capacity_of(session, index, capability)
        rows = {}
        try:
            samples = nearest_surface_samples([points[vertex] for vertex in vertices], reference.vertices,
                                              reference.faces, source_indices, source_weights)
        except ValueError as exc:
            raise validation_error(f"Part {index}: {exc}") from exc
        for vertex, sample in zip(vertices, samples):
            distances.append(sample.distance)
            pairs: dict[int, float] = {}
            for bone_id, weight in zip(sample.bone_indices, sample.bone_weights):
                name = bone_ids[bone_id]
                slot = slot_by_name.get(name)
                if slot is None:
                    dropped.add(name)
                    continue
                pairs[slot] = pairs.get(slot, 0.0) + float(weight)
            if not pairs:
                raise validation_error(
                    f"Part {index}, vertex {vertex}: the reference weights use only bones this PAC's palette "
                    f"does not hold ({', '.join(sorted(dropped)[:4])})."
                )
            rows[vertex] = _guard(index, vertex, lambda p=pairs, v=vertex: pack_row(p, capacity(v)))
        planned[index] = rows
    p95 = percentile_95(distances)
    if distances and p95 > limit:
        raise validation_error(
            f"The selection is too far from {reference.label}: p95 {p95:.4g} exceeds the 5% limit {limit:.4g}."
        )
    return planned, sorted(dropped)


def plan_row_command(command, args, session, selection, capability):
    """Explicit new rows per part for a row command, or a refusal. Returns (rows, detail)."""
    from cdmw.services.mesh_rust_authoring import _strict_command_index

    protocol_error, validation_error = _errors()
    targets = _target_vertices(args, selection, session)
    if not targets:
        raise validation_error("Select one or more vertices or whole parts before editing skin weights.")
    detail: dict[str, object] = {}
    if command == "rig_set_weight":
        planned = _plan_set(args, session, targets, capability, command)
    elif command == "rig_paint_stroke":
        planned = _plan_paint(args, session, targets, capability, command)
    elif command == "rig_smooth_weights":
        strength = _fraction_arg(args, "strength", command)
        iterations = _strict_command_index(args.get("iterations", 1), "smoothing passes")
        planned = _plan_smooth(session, targets, capability, strength, iterations)
    elif command == "rig_prune_weights":
        planned = _plan_prune(args, session, targets, capability, command)
    elif command == "rig_mirror_weights":
        planned, detail["unmatched_vertex_count"] = _plan_mirror(args, session, targets, capability, command)
    elif command == "rig_transfer_reference_weights":
        planned, detail["dropped_bones"] = _plan_reference(args, session, targets, capability, command)
    else:
        raise protocol_error(f"Unsupported Rig command: {command}")
    return planned, detail


def run_rig_row_command(authoring, command, args, session, selection, capability) -> dict[str, object]:
    """Commit a planned row command as one Undo step; the caller proves the rows."""
    planned, detail = plan_row_command(command, args, session, selection, capability)
    action, label = ROW_LABELS[command]
    changed = authoring.shadow_service.replace_vertex_weight_rows(
        authoring.shadow_session_id, planned, action=action, label=label)
    return {"changed_vertex_count": changed, **detail}


__all__ = [
    "CLOTH_SLOT_CAPACITY", "MIRROR_DIRECTIONS", "PAINT_MODES", "POSE_ARGUMENTS", "RIG_BONE_ROW_COMMANDS",
    "RIG_POSE_COMMANDS", "RIG_ROW_ARGUMENTS", "RIG_ROW_COMMANDS", "ReferenceSource", "TargetPositions",
    "annotate_bone_palette", "chosen_file_bytes", "outside_donor_arguments", "reference_source_from_pac",
    "plan_row_command", "pose_preview_active", "posed_positions", "reference_source_for_part", "rig_diagnostics_state",
    "rig_pose_state", "row_command_needs_bone", "run_rig_pose_command", "run_rig_row_command", "slot_names",
    "vertex_capacity_of",
]
