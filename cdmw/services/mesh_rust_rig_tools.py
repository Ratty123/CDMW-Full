"""Rig page host work for the Rust Mesh Editor: palette tree, diagnostics, live pose.

Everything here is inspection or preview except ``run_rig_row_command``, which turns a
named weight operation into explicit rows for ``_run_rig_weight_command``'s existing
guards, history and exact-PAC record proof. A pose or clip never changes the mesh: the
posed positions are a display-only file the editor draws instead of the bind pose, and
every output (Finish, exports, drafts) keeps writing the bind pose.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from cdmw.domain.mesh.rig_weight_ops import (
    CLOTH_SLOT_CAPACITY,
    DIAGNOSTIC_KINDS,
    ORDINARY_SLOT_CAPACITY,
    RigWeightError,
    bone_side,
    classify_rows,
    mirrored_bone_name,
    pack_row,
    row_pairs,
    set_slot_weight,
)
from cdmw.domain.mesh.stress_poses import POSE_NAMES, stress_pose_rotations

#: Commands that change only the preview pose or clip: no history, no mesh revision.
RIG_POSE_COMMANDS = frozenset({
    "rig_pose_preview", "rig_pose_set_rotation", "rig_pose_reset", "rig_pose_apply_preset",
    "rig_clip_load", "rig_clip_clear", "rig_clip_playback", "rig_clip_scrub", "rig_clip_step",
})
#: Weight commands that compute explicit rows and commit them as one Undo step.
RIG_ROW_COMMANDS = frozenset({"rig_set_weight"})
#: Row commands that act on one named bone (the active bone unless ``bone_index`` names one).
RIG_BONE_ROW_COMMANDS = frozenset({"rig_set_weight"})
RIG_ROW_ARGUMENTS: dict[str, frozenset[str]] = {
    "rig_set_weight": frozenset({"selection", "weight", "bone_index", "vertex", "normalize"}),
}
POSE_ARGUMENTS: dict[str, frozenset[str]] = {
    "rig_pose_preview": frozenset({"enabled"}),
    "rig_pose_set_rotation": frozenset({"rotation"}),
    "rig_pose_reset": frozenset({"scope"}),
    "rig_pose_apply_preset": frozenset({"pose"}),
    "rig_clip_load": frozenset({"path"}),
    "rig_clip_clear": frozenset(),
    "rig_clip_playback": frozenset({"playing"}),
    "rig_clip_scrub": frozenset({"fraction"}),
    "rig_clip_step": frozenset({"seconds"}),
}
MAX_DIAGNOSTIC_VERTICES = 131_072
MAX_POSE_VERTICES = 262_144
MAX_CLIP_BYTES = 64 * 1024 * 1024
POSE_FILE = "rig-pose.json"
POSE_DATA_TYPE = "rig_pose_json"


def _errors():
    from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, RustMeshValidationError

    return RustMeshProtocolError, RustMeshValidationError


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
        bone["influence_count"] = 0 if slot is None or per_asset else int(counts.get(slot, 0))
        if slot is not None:
            bone["palette_reason"] = ""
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
    for index, part in enumerate(getattr(session.working_mesh, "submeshes", ()) or ()):
        indices, weights = tuple(part.bone_indices or ()), tuple(part.bone_weights or ())
        if not indices and not weights:
            continue
        found = classify_rows(indices, weights, vertex_capacity_of(session, index, capability))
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

def _slot_to_bone_index(session, capability) -> dict[int, int] | None:
    """Palette slot -> skeleton bone index; None when rows already name bones."""
    palette = tuple(getattr(capability, "palette", ()) or ())
    if not palette:
        return None
    bones = tuple(getattr(getattr(session, "skeleton", None), "bones", ()) or ())
    result: dict[int, int] = {}
    for slot, ordinal in enumerate(palette):
        if 0 <= ordinal < len(bones):
            result[slot] = int(getattr(bones[ordinal], "index", ordinal))
    return result


def posed_positions(session, capability, rotations) -> dict[int, dict[int, tuple[float, float, float]]]:
    """Changed vertex positions for a pose, after mapping PAC palette slots to bones."""
    from types import SimpleNamespace

    from cdmw.domain.mesh.skeleton import mesh_pose_deformed_vertices

    remap = _slot_to_bone_index(session, capability)
    parts = []
    for part in getattr(session.working_mesh, "submeshes", ()) or ():
        indices = tuple(part.bone_indices or ())
        if remap is not None:
            indices = tuple(tuple(remap.get(int(slot), -1) for slot in row) for row in indices)
        parts.append(SimpleNamespace(vertices=tuple(part.vertices or ()), bone_indices=indices,
                                     bone_weights=tuple(part.bone_weights or ())))
    deformed = mesh_pose_deformed_vertices(SimpleNamespace(submeshes=parts), session.skeleton, rotations)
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
    cache = _cache(authoring)
    key = (authoring.state_cache.weight_revision, authoring.state_cache.geometry_revision,
           skeleton_identity(session), tuple(sorted((int(k), tuple(v)) for k, v in rotations.items())),
           tuple(capability.palette))
    cached = cache.get("pose_file")
    if cached is None or cached[0] != key:
        from cdmw.services.mesh_rust_authoring import _atomic_write_payload

        changed = posed_positions(session, capability, rotations)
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
            selected = int(session.selected_bone_index)
            with session.export_lock:
                session.bone_pose_rotations.pop(selected, None)
    elif command == "rig_pose_apply_preset":
        pose = str(args.get("pose", "") or "")
        if pose not in POSE_NAMES:
            raise protocol_error(f"Unknown test pose: {pose or '(empty)'}")
        rotations = stress_pose_rotations(tuple(getattr(session.skeleton, "bones", ()) or ()), pose)
        if pose != "Rest" and not rotations:
            raise validation_error("This rig has no bones the test pose can turn.")
        service.reset_pose(key)
        with session.export_lock:
            session.bone_pose_rotations.update(rotations)
            session.pose_preview_enabled = True
        cache["active_pose"] = pose
    elif command == "rig_clip_load":
        path = Path(str(args.get("path", "") or "")).expanduser()
        if path.suffix.lower() != ".paa" or not path.is_file():
            raise validation_error("Choose an extracted .paa animation file.")
        if path.stat().st_size > MAX_CLIP_BYTES:
            raise validation_error("This .paa file is larger than the 64 MiB clip limit.")
        from cdmw.modding.animation_parser import parse_paa_animation_clip

        try:
            clip, summary = parse_paa_animation_clip(path.read_bytes(), path.name, skeleton=session.skeleton)
        except ValueError as exc:
            raise validation_error(str(exc)) from exc
        if clip is None:
            raise validation_error(
                f"{path.name} has no animation tracks for this rig's bones "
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
    else:  # rig_clip_step
        seconds = _finite_command_float(args.get("seconds"), "clip step")
        if not 0.0 < seconds <= 2.0:
            raise protocol_error("rig_clip_step seconds must be above 0 and at most 2.")
        if session.animation_clip is None:
            raise validation_error("Load a .paa clip first.")
        service.step_animation(key, seconds)
    return {"status": "ok", "command": command}


# -- weight rows ----------------------------------------------------------------------

def _target_vertices(args, selection, session) -> dict[int, tuple[int, ...]]:
    """Explicit target vertices: the selection, its whole Parts, or one named vertex in it."""
    _protocol_error, validation_error = _errors()
    submeshes = session.working_mesh.submeshes
    targets = {int(index): set(rows) for index, rows in selection.vertex_map().items()}
    for index in selection.source_indices:
        if 0 <= int(index) < len(submeshes):
            targets.setdefault(int(index), set()).update(range(len(submeshes[int(index)].vertices)))
    vertex = args.get("vertex")
    if vertex is not None:
        if (not isinstance(vertex, list) or len(vertex) != 2
                or any(isinstance(item, bool) or not isinstance(item, int) for item in vertex)):
            raise _protocol_error("vertex must be [part, vertex].")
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


def plan_row_command(command, args, session, selection, capability) -> dict[int, dict[int, tuple]]:
    """Explicit new rows per part for a row command, or a refusal."""
    from cdmw.services.mesh_rust_authoring import _finite_command_float

    protocol_error, validation_error = _errors()
    targets = _target_vertices(args, selection, session)
    if not targets:
        raise validation_error("Select one or more vertices or whole parts before editing skin weights.")
    planned: dict[int, dict[int, tuple]] = {}
    if command == "rig_set_weight":
        slot = resolve_row_bone_slot(args, session, capability)
        weight = _finite_command_float(args.get("weight"), "bone weight")
        if not 0.0 <= weight <= 1.0:
            raise protocol_error("rig_set_weight weight must be from 0 to 1.")
        normalize = args.get("normalize", True)
        if type(normalize) is not bool:
            raise protocol_error("rig_set_weight normalize must be true or false.")
        for index, vertices in targets.items():
            part = session.working_mesh.submeshes[index]
            capacity = vertex_capacity_of(session, index, capability)
            rows = {}
            for vertex in vertices:
                indices, weights = part.bone_indices[vertex], part.bone_weights[vertex]
                try:
                    if normalize:
                        row = set_slot_weight(indices, weights, slot, weight, capacity(vertex))
                    else:
                        pairs = row_pairs(indices, weights)
                        if slot not in pairs and len(pairs) >= capacity(vertex) and weight > 0.0:
                            raise RigWeightError(
                                f"This vertex already holds {capacity(vertex)} bones, the most its record can store."
                            )
                        pairs[slot] = weight
                        row = pack_row(pairs, capacity(vertex))
                except RigWeightError as exc:
                    raise validation_error(f"Part {index}, vertex {vertex}: {exc}") from exc
                rows[vertex] = row
            planned[index] = rows
    else:
        raise protocol_error(f"Unsupported Rig command: {command}")
    return planned


def run_rig_row_command(authoring, command, args, session, selection, capability) -> dict[str, object]:
    """Commit a planned row command as one Undo step; the caller proves the rows."""
    planned = plan_row_command(command, args, session, selection, capability)
    labels = {"rig_set_weight": ("set_vertex_weights", "Set Bone Weight")}
    action, label = labels[command]
    changed = authoring.shadow_service.replace_vertex_weight_rows(
        authoring.shadow_session_id, planned, action=action, label=label)
    return {"changed_vertex_count": changed}


__all__ = [
    "CLOTH_SLOT_CAPACITY", "POSE_ARGUMENTS", "RIG_BONE_ROW_COMMANDS", "RIG_POSE_COMMANDS", "RIG_ROW_ARGUMENTS",
    "RIG_ROW_COMMANDS", "annotate_bone_palette", "plan_row_command", "posed_positions", "rig_diagnostics_state",
    "rig_pose_state", "run_rig_pose_command", "run_rig_row_command", "vertex_capacity_of",
]
