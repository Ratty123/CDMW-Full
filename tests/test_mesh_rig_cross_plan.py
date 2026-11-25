"""Rig page cross-plan hooks: Paint Weights in Blender, shared test poses, drafts and
.cdmwproj reopen, and Live Link staging the bind pose while a pose is previewed."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.services.blender_bridge.controller import BlenderBridgeController, BlenderBridgeError, weight_paint_start
from cdmw.services.mesh_service import MeshService
from tests.test_blender_bridge_link import fake_blender_exe, run
from tests.test_mesh_rust_authoring_exact_output import _exact_seed, _open_exact_session, _request, _rig_command

ONE_VERTEX = {"vertices_by_submesh": {"0": [0]}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": []}


def test_paint_weights_in_blender_starts_in_weight_paint_on_the_active_bone(tmp_path: Path) -> None:
    _source, service, session = _open_exact_session(tmp_path / "session", resolved_rig=True)
    try:
        controller = BlenderBridgeController(tmp_path / "ws", launch=lambda c: 1, alive=lambda pid: True)
        session.blender_bridge = controller
        # A pose test running in Rig never reaches Blender: the package is the bind pose.
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
        _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [0.0, 0.0, 45.0]})
        run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "start_in": "weight_paint",
                                             "bone": "Bone 3"})
        assert controller.link.package["start"] == {"mode": "weight_paint", "bone": "Bone 3"}
    finally:
        session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_glb_exports_keep_the_bind_pose_while_a_pose_and_clip_are_shown(tmp_path: Path) -> None:
    # Edit in Blender, Paint Weights in Blender and Export Mesh all write through this export.
    from cdmw.domain.mesh.skeleton import MeshAnimationClip, MeshAnimationKeyframe, MeshAnimationTrack
    from cdmw.services.mesh_interchange_export import export_editable_mesh

    _source, service, session = _open_exact_session(tmp_path / "session", resolved_rig=True)
    try:
        shadow_service, key = session.shadow_service, session.shadow_session_id
        bind = export_editable_mesh(shadow_service, key, tmp_path / "bind", name="mesh", formats=("glb",))
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
        _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [30.0, 0.0, 80.0]})
        clip = MeshAnimationClip(source="owned.paa", duration_seconds=1.0, frame_rate=30.0, tracks=(
            MeshAnimationTrack(bone_index=3, bone_name="Bone 3", rotation_keyframes=(
                MeshAnimationKeyframe(0.0, (0.0, 0.0, 0.0)), MeshAnimationKeyframe(1.0, (90.0, 0.0, 0.0)))),))
        shadow_service.attach_animation_clip(key, clip)
        _rig_command(session, 3, "rig_clip_scrub", {"fraction": 0.5})
        posed = export_editable_mesh(shadow_service, key, tmp_path / "posed", name="mesh", formats=("glb",))
        assert Path(posed["mesh_path"]).read_bytes() == Path(bind["mesh_path"]).read_bytes()
    finally:
        session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_weight_paint_start_refuses_unknown_modes_and_bones() -> None:
    session = SimpleNamespace(skeleton=SimpleNamespace(bones=[SimpleNamespace(name="Bip01 Spine")]))
    assert weight_paint_start({}, session) is None
    assert weight_paint_start({"start_in": "weight_paint"}, session) == {"mode": "weight_paint", "bone": ""}
    with pytest.raises(BlenderBridgeError):
        weight_paint_start({"start_in": "sculpt"}, session)
    with pytest.raises(BlenderBridgeError, match="not a bone"):
        weight_paint_start({"start_in": "weight_paint", "bone": "Bip01 Tail"}, session)


def test_rig_and_blender_bridge_share_one_test_pose_table() -> None:
    from cdmw.domain.mesh import stress_poses
    from cdmw.services.blender_bridge import poses

    assert poses.POSE_NAMES is stress_poses.POSE_NAMES
    assert poses.PROCEDURAL_RULES is stress_poses.PROCEDURAL_RULES
    bones = [SimpleNamespace(index=0, name="Pelvis", parent_index=-1),
             SimpleNamespace(index=1, name="Bip01 L Thigh", parent_index=0)]
    skeleton = SimpleNamespace(bones=bones)
    # Blender's quaternion turns and the Rig page's Euler turns come from the same rule.
    assert set(poses.procedural_turns(skeleton, "Crouch")) == {1}
    assert stress_poses.stress_pose_rotations(bones, "Crouch") == {1: (60.0, 0.0, 0.0)}


def test_rig_edits_survive_a_draft_and_a_cdmwproj_reopen(tmp_path: Path) -> None:
    from cdmw.services import cdmwproj_service as projects

    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    reopened = MeshService()
    resumed = None
    try:
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
        _rig_command(session, 2, "rig_set_weight", {"selection": ONE_VERTEX, "weight": 0.5})
        _rig_command(session, 3, "rig_prune_weights", {"selection": ONE_VERTEX, "threshold": 0.01})
        session.finish(_request(session, "finish_request", 4))
        expected, _report = authoritative.rebuild_result_from_snapshot(
            authoritative.capture_export_snapshot("authoritative-rust-exact"))
        assert expected.data != source
        draft = tmp_path / "draft" / "mesh_layers.json"
        # A pose shown at save time is not saved: the draft holds the bind pose and the rows.
        authoritative.select_bone("authoritative-rust-exact", 3)
        authoritative.rotate_selected_bone("authoritative-rust-exact", (45.0, 0.0, 90.0))
        assert authoritative._session("authoritative-rust-exact").pose_preview_enabled
        authoritative._session("authoritative-rust-exact").mesh_layer_project_path = draft
        authoritative.retry_mesh_layer_autosave("authoritative-rust-exact")
        assert draft.is_file()
        # Adopt the draft folder into a .cdmwproj and reopen it from the project's copy.
        folder = tmp_path / "projects" / "knight"
        project = projects.create_project(folder, "Knight", draft_root=tmp_path / "drafts")
        project, component = projects.adopt_folder(folder, project, "mesh_draft", "Rig fix", draft.parent)
        adopted = folder / "components" / component.id / draft.name
        assert adopted.is_file()
        resumed = reopened.open_edit_session(_exact_seed(source, adopted), mode="edit").session_id
        actual, report = reopened.rebuild_result_from_snapshot(reopened.capture_export_snapshot(resumed))
        assert report.validation_status == "passed"
        assert actual.data == expected.data
    finally:
        if resumed is not None:
            reopened.close_edit_session(resumed, force_without_saving=True)
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_live_link_stages_the_bind_pose_while_a_pose_is_previewed(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_rig_tools import pose_preview_active

    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        service, key = session.shadow_service, session.shadow_session_id
        bind, _ = service.rebuild_result_from_snapshot(session._source_coordinate_snapshot(
            service.capture_export_snapshot(key)))
        assert not pose_preview_active(service, key)
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
        _rig_command(session, 2, "rig_pose_apply_preset", {"pose": "Rest"})
        assert not pose_preview_active(service, key)  # Rest is the bind pose
        _rig_command(session, 3, "rig_pose_set_rotation", {"rotation": [20.0, 0.0, 70.0]})
        assert pose_preview_active(service, key)
        # What Live Link's Mesh Editor preview stages: the shadow snapshot, rebuilt.
        staged, _ = service.rebuild_result_from_snapshot(session._source_coordinate_snapshot(
            service.capture_export_snapshot(key)))
        assert staged.data == bind.data == source
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)


def test_live_link_geometry_label_names_the_bind_pose(tmp_path: Path, monkeypatch) -> None:
    from cdmw.ui.live_link import studio_previews as SP

    _source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    try:
        monkeypatch.setattr(SP, "_focused_fence", lambda: ("0123456789abcdef", ""))
        tab = SimpleNamespace(standalone_rust_authoring_session=session,
                              _current_target_entry=lambda: SimpleNamespace(path="owned-rust-exact.pac"))
        assert SP.mesh_geometry_spec(tab).label == "geometry owned-rust-exact.pac"
        _rig_command(session, 1, "rig_select_bone", {"bone_index": 3})
        _rig_command(session, 2, "rig_pose_set_rotation", {"rotation": [0.0, 0.0, 30.0]})
        assert SP.mesh_geometry_spec(tab).label == "geometry owned-rust-exact.pac (bind pose)"
    finally:
        session.cancel()
        authoritative.close_edit_session("authoritative-rust-exact", force_without_saving=True)
