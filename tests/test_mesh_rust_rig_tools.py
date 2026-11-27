"""Rig page host commands: palette tree, diagnostics, live pose and explicit weight rows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdmw.modding.mesh_parser import parse_pac
from cdmw.services.mesh_rust_authoring import RustMeshValidationError
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request, _rig_command

ONE_VERTEX = {"vertices_by_submesh": {"0": [0]}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": []}


def _state(session) -> dict:
    return _rig_command(session, 90, "state", {})["state"]


def test_palette_tree_marks_palette_bones_influence_counts_and_honest_reasons(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    skeleton = _state(session)["skeleton"]
    bones = {bone["index"]: bone for bone in skeleton["bones"]}
    assert skeleton["palette_bone_count"] == 8
    # Every fixture vertex uses slot 3; vertices 0 and 1 also use slot 7.
    assert bones[3]["in_palette"] and bones[3]["palette_slot"] == 3 and bones[3]["influence_count"] == 4
    assert bones[7]["influence_count"] == 2
    assert bones[0]["influence_count"] == 0 and bones[0]["palette_reason"] == ""
    assert skeleton["weighted_bone_count"] == 2


def test_selected_rows_carry_their_record_capacity(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    state = _rig_command(session, 1, "select", {"selection": ONE_VERTEX})["state"]
    rows = state["skeleton"]["selected_vertex_weights"]
    assert rows and all(row["capacity"] in {4, 6} for row in rows)


def test_palette_tree_without_a_resolved_palette_explains_why(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=False)
    skeleton = _state(session)["skeleton"]
    assert all(not bone.get("in_palette", False) for bone in skeleton.get("bones", []))


def test_diagnostics_list_cloth_and_zero_rows_by_part(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    diagnostics = _state(session)["rig_diagnostics"]
    assert diagnostics["available"] is True
    assert set(diagnostics["kinds"]) == {"zero_weight", "unnormalized", "over_cap", "cloth_4slot"}
    assert all(entry["count"] == sum(len(p["vertices"]) for p in entry["parts"])
               for entry in diagnostics["kinds"].values())
    assert diagnostics["kinds"]["zero_weight"]["count"] == 0
    assert diagnostics["kinds"]["over_cap"]["count"] == 0


def test_set_weight_commits_one_undo_step_and_finishes_exactly(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
    reply = _rig_command(session, 2, "rig_set_weight", {"selection": ONE_VERTEX, "weight": 0.5})
    assert reply["result"]["changed_vertex_count"] == 1
    shadow = session.shadow_service._session(session.shadow_session_id)
    assert dict(zip(shadow.working_mesh.submeshes[0].bone_indices[0],
                    shadow.working_mesh.submeshes[0].bone_weights[0])) == pytest.approx({3: 0.5, 7: 0.5})
    assert [op["metadata"]["service_action"] for op in shadow.edit_operations
            if op["operation"] == "replace_skin_weights_same_count"] == ["rig_set_weight"]
    assert reply["state"]["undo_count"] == 1
    session.finish(_request(session, "finish_request", 3))
    rebuilt, report = authoritative.rebuild_result_from_snapshot(
        authoritative.capture_export_snapshot("authoritative-rust-exact"))
    assert report.validation_status == "passed"
    reparsed = parse_pac(rebuilt.data, "owned-rust-exact.pac")
    assert dict(zip(reparsed.submeshes[0].bone_indices[0], reparsed.submeshes[0].bone_weights[0])) == (
        pytest.approx({3: 0.5, 7: 0.5}, abs=1 / 255))
    assert len(rebuilt.data) == len(source)


def test_set_weight_undo_restores_the_rows(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    shadow = session.shadow_service._session(session.shadow_session_id)
    before = tuple(shadow.working_mesh.submeshes[0].bone_weights[0])
    _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
    _rig_command(session, 2, "rig_set_weight", {"selection": ONE_VERTEX, "weight": 0.9})
    assert tuple(shadow.working_mesh.submeshes[0].bone_weights[0]) != before
    _rig_command(session, 3, "undo", {})
    assert tuple(session.shadow_service._session(session.shadow_session_id)
                 .working_mesh.submeshes[0].bone_weights[0]) == before


def test_set_weight_inline_vertex_and_bone_must_be_explicit_and_in_palette(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    with pytest.raises(RustMeshValidationError, match="explicit selection"):
        _rig_command(session, 1, "rig_set_weight",
                     {"selection": ONE_VERTEX, "weight": 0.5, "bone_index": 3, "vertex": [0, 2]})
    reply = _rig_command(session, 2, "rig_set_weight",
                         {"selection": ONE_VERTEX, "weight": 0.25, "bone_index": 3, "vertex": [0, 0]})
    shadow = session.shadow_service._session(session.shadow_session_id)
    assert dict(zip(shadow.working_mesh.submeshes[0].bone_indices[0],
                    shadow.working_mesh.submeshes[0].bone_weights[0]))[3] == pytest.approx(0.25)
    assert reply["result"]["changed_vertex_count"] == 1


def test_set_weight_refuses_a_bone_outside_the_palette(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=False)
    with pytest.raises(RustMeshValidationError):
        _rig_command(session, 1, "rig_set_weight", {"selection": ONE_VERTEX, "weight": 0.5, "bone_index": 3})


def test_pose_preview_writes_display_positions_and_never_the_mesh(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    shadow = session.shadow_service._session(session.shadow_session_id)
    bind = [tuple(v) for v in shadow.working_mesh.submeshes[0].vertices]
    _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
    reply = _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [0.0, 0.0, 90.0]})
    pose = reply["state"]["rig_pose"]
    assert pose["enabled"] is True and pose["available"] is True
    assert pose["selected_rotation"] == [0.0, 0.0, 90.0]
    assert pose["posed_vertex_count"] > 0
    payload = json.loads((session.root / pose["file"]["path"]).read_text(encoding="utf-8"))
    assert payload["parts"][0]["submesh_index"] == 0
    assert [tuple(v) for v in shadow.working_mesh.submeshes[0].vertices] == bind
    assert reply["state"]["undo_count"] == 0  # preview-only: no history entry
    assert not [op for op in shadow.edit_operations if op["operation"] == "replace_skin_weights_same_count"]
    # A built-in test pose (shared with Blender Bridge) and Reset All. The fixture rig is
    # flat with generic names, so a pose has nothing to turn until a bone is a thigh.
    with pytest.raises(RustMeshValidationError, match="no bones the test pose can turn"):
        _rig_command(session, 3, "rig_pose_apply_preset", {"pose": "Crouch"})
    shadow.skeleton.bones[3].name = "Bip01 L Thigh"
    preset = _rig_command(session, 5, "rig_pose_apply_preset", {"pose": "Crouch"})["state"]["rig_pose"]
    assert preset["active_pose"] == "Crouch"
    assert preset["posed_bone_count"] == 1 and preset["posed_vertex_count"] > 0
    reset = _rig_command(session, 6, "rig_pose_reset", {"scope": "all"})["state"]["rig_pose"]
    assert reset["posed_bone_count"] == 0 and "file" not in reset


def test_finish_with_pose_and_clip_state_writes_the_bind_pose(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
    _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [30.0, 45.0, 60.0]})
    shadow = session.shadow_service._session(session.shadow_session_id)
    from cdmw.domain.mesh.skeleton import MeshAnimationClip, MeshAnimationKeyframe, MeshAnimationTrack

    clip = MeshAnimationClip(source="owned.paa", duration_seconds=1.0, frame_rate=30.0, tracks=(
        MeshAnimationTrack(bone_index=3, bone_name="Bone 3", rotation_keyframes=(
            MeshAnimationKeyframe(0.0, (0.0, 0.0, 0.0)), MeshAnimationKeyframe(1.0, (0.0, 90.0, 0.0)))),))
    session.shadow_service.attach_animation_clip(session.shadow_session_id, clip)
    _rig_command(session, 3, "rig_clip_scrub", {"fraction": 0.5})
    assert shadow.pose_preview_enabled
    session.finish(_request(session, "finish_request", 4))
    rebuilt, report = authoritative.rebuild_result_from_snapshot(
        authoritative.capture_export_snapshot("authoritative-rust-exact"))
    assert report.validation_status == "passed"
    assert rebuilt.data == source


def test_pose_commands_refuse_bad_arguments(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_authoring import RustMeshProtocolError

    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    with pytest.raises(RustMeshProtocolError):
        _rig_command(session, 1, "rig_pose_apply_preset", {"pose": "Moonwalk"})
    with pytest.raises(RustMeshValidationError, match="Choose a bone"):
        _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [0, 0, 10]})
    with pytest.raises(RustMeshValidationError, match="Load a .paa"):
        _rig_command(session, 3, "rig_clip_playback", {"playing": True})
    with pytest.raises(RustMeshValidationError, match=".paa"):
        _rig_command(session, 4, "rig_clip_load", {"path": str(tmp_path / "missing.paa")})


def test_pose_reset_all_clears_attached_clip_and_refuses_unresolved_pac_palette(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s1", resolved_rig=True)
    shadow = session.shadow_service._session(session.shadow_session_id)
    from cdmw.domain.mesh.skeleton import MeshAnimationClip, MeshAnimationKeyframe, MeshAnimationTrack

    clip = MeshAnimationClip(source="owned.paa", duration_seconds=1.0, frame_rate=30.0, tracks=(
        MeshAnimationTrack(bone_index=3, bone_name="Bone 3", rotation_keyframes=(
            MeshAnimationKeyframe(0.0, (0.0, 0.0, 0.0)), MeshAnimationKeyframe(1.0, (0.0, 90.0, 0.0)))),))
    session.shadow_service.attach_animation_clip(session.shadow_session_id, clip)
    _rig_command(session, 1, "rig_clip_scrub", {"fraction": 0.5})
    assert _state(session)["rig_pose"].get("file") is not None
    reset = _rig_command(session, 2, "rig_pose_reset", {"scope": "all"})["state"]["rig_pose"]
    assert reset["clip"]["loaded"] is False
    assert "file" not in reset

    _s2, _a2, unresolved = _open_exact_session(tmp_path / "s2", resolved_rig=True)
    shadow2 = unresolved.shadow_service._session(unresolved.shadow_session_id)
    for bone in shadow2.skeleton.bones:
        bone.name_hash = 0xBEEF0000 + int(bone.index)
    unresolved.state_cache.source_palette = None
    pose_state = _state(unresolved)["rig_pose"]
    assert pose_state["available"] is False
    assert "does not match" in pose_state["reason"]
