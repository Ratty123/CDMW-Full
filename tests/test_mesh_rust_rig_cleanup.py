"""Rig touch-up brush, cleanup operations and reference transfer through the real host.

Exact PAC parts keep their 6/4-slot records and record proof; imported replacement
parts are edited as new six-lane records; worn sets route each PAC through its own palette.
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.modding.mesh_parser import parse_pac
from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, RustMeshValidationError
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request, _rig_command


def _selection(vertices: dict[int, list[int]], parts: list[int] | None = None) -> dict:
    return {"vertices_by_submesh": {str(k): v for k, v in vertices.items()}, "edges_by_submesh": {},
            "faces_by_submesh": {}, "source_indices": list(parts or [])}


def _row(session, part: int, vertex: int) -> dict[int, float]:
    shadow = session.shadow_service._session(session.shadow_session_id)
    sub = shadow.working_mesh.submeshes[part]
    return dict(zip(sub.bone_indices[vertex], sub.bone_weights[vertex]))


def _skin_records(session) -> list[str]:
    shadow = session.shadow_service._session(session.shadow_session_id)
    return [op["metadata"]["service_action"] for op in shadow.edit_operations
            if op["operation"] == "replace_skin_weights_same_count"]


def _finish_exactly(session, authoritative, source) -> object:
    session.finish(_request(session, "finish_request", 99))
    rebuilt, report = authoritative.rebuild_result_from_snapshot(
        authoritative.capture_export_snapshot("authoritative-rust-exact"))
    assert report.validation_status == "passed"
    assert len(rebuilt.data) == len(source)
    return parse_pac(rebuilt.data, "owned-rust-exact.pac")


def test_paint_stroke_add_subtract_set_each_commit_one_undo_step(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    _rig_command(session, 1, "rig_select_bone", {"bone_index": 7})
    stroke = _selection({0: [2]})
    reply = _rig_command(session, 2, "rig_paint_stroke", {"selection": stroke, "mode": "add", "strength": 0.25})
    assert _row(session, 0, 2) == pytest.approx({3: 0.75, 7: 0.25})
    assert reply["state"]["undo_count"] == 1
    _rig_command(session, 3, "rig_paint_stroke", {"selection": stroke, "mode": "subtract", "strength": 0.1})
    assert _row(session, 0, 2) == pytest.approx({3: 0.85, 7: 0.15})
    reply = _rig_command(session, 4, "rig_paint_stroke", {"selection": stroke, "mode": "set", "strength": 0.4})
    assert _row(session, 0, 2) == pytest.approx({3: 0.6, 7: 0.4})
    assert reply["state"]["undo_count"] == 3
    assert _skin_records(session) == ["rig_paint_stroke"] * 3
    _rig_command(session, 5, "undo", {})
    assert _row(session, 0, 2) == pytest.approx({3: 0.85, 7: 0.15})
    reparsed = _finish_exactly(session, authoritative, source)
    written = dict(zip(reparsed.submeshes[0].bone_indices[2], reparsed.submeshes[0].bone_weights[2]))
    assert written == pytest.approx({3: 0.85, 7: 0.15}, abs=1 / 255)


def test_smooth_blends_toward_neighbours_and_finishes_exactly(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    assert 7 not in _row(session, 0, 2)
    _rig_command(session, 1, "rig_smooth_weights", {"selection": _selection({0: [2]}), "strength": 1.0})
    smoothed = _row(session, 0, 2)
    assert smoothed[7] > 0.0 and math.fsum(smoothed.values()) == pytest.approx(1.0)
    assert _skin_records(session) == ["rig_smooth_weights"]
    # The brush's Smooth mode needs no active bone.
    _rig_command(session, 2, "rig_paint_stroke", {"selection": _selection({0: [3]}), "mode": "smooth",
                                                  "strength": 0.5})
    assert 7 in _row(session, 0, 3)
    _finish_exactly(session, authoritative, source)


def test_prune_tiny_drops_small_influences_and_keeps_one(tmp_path: Path) -> None:
    source, authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    _rig_command(session, 1, "rig_prune_weights", {"selection": _selection({0: [0, 1]}), "threshold": 0.3})
    assert _row(session, 0, 0) == {3: 1.0}
    with pytest.raises(RustMeshProtocolError):
        _rig_command(session, 2, "rig_prune_weights", {"selection": _selection({0: [0]}), "threshold": 0.9})
    reparsed = _finish_exactly(session, authoritative, source)
    assert reparsed.submeshes[0].bone_indices[0] == (3,)


def test_mirror_and_symmetry_refuse_cleanly_without_a_mirrored_palette_bone(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    with pytest.raises(RustMeshValidationError, match="left and right bones cannot be told apart"):
        _rig_command(session, 1, "rig_mirror_weights", {"selection": _selection({0: [0]}), "direction": "l_to_r"})
    shadow = session.shadow_service._session(session.shadow_session_id)
    bones = shadow.skeleton.bones
    bones[3].name, bones[3].position = "Bip01 L Thigh", (0.5, 0.0, 0.0)
    bones[5].name, bones[5].position = "Bip01 R Calf", (-0.5, 0.0, 0.0)
    # Vertex 0 moves to -X so it mirrors vertex 1 (x = +1).
    vertex = list(shadow.working_mesh.submeshes[0].vertices[0])
    vertex[0] = -float(shadow.working_mesh.submeshes[0].vertices[1][0])
    shadow.working_mesh.submeshes[0].vertices[0] = tuple(vertex)
    _rig_command(session, 2, "rig_select_bone", {"bone_index": 3})
    with pytest.raises(RustMeshValidationError, match="Bip01 R Thigh"):
        _rig_command(session, 3, "rig_paint_stroke", {"selection": _selection({0: [1]}), "mode": "add",
                                                      "strength": 0.1, "symmetry": True})
    with pytest.raises(RustMeshValidationError, match="Bip01 L Thigh"):
        _rig_command(session, 4, "rig_mirror_weights", {"selection": _selection({0: [0]}), "direction": "l_to_r"})
    assert _skin_records(session) == []


def test_mirror_left_to_right_swaps_mirrored_palette_bones(tmp_path: Path) -> None:
    _source, _authoritative, session = _open_exact_session(tmp_path / "s", resolved_rig=True)
    shadow = session.shadow_service._session(session.shadow_session_id)
    bones = shadow.skeleton.bones
    bones[3].name, bones[3].position = "Bip01 L Thigh", (0.5, 0.0, 0.0)
    bones[7].name, bones[7].position = "Bip01 R Thigh", (-0.5, 0.0, 0.0)
    vertex = list(shadow.working_mesh.submeshes[0].vertices[0])
    vertex[0] = -float(shadow.working_mesh.submeshes[0].vertices[1][0])
    shadow.working_mesh.submeshes[0].vertices[0] = tuple(vertex)
    left = _row(session, 0, 1)
    with pytest.raises(RustMeshValidationError, match="right side"):
        _rig_command(session, 1, "rig_mirror_weights", {"selection": _selection({0: [1]}), "direction": "l_to_r"})
    reply = _rig_command(session, 2, "rig_mirror_weights", {"selection": _selection({0: [0]}), "direction": "l_to_r"})
    assert reply["result"]["changed_vertex_count"] == 1
    assert _row(session, 0, 0) == pytest.approx({7: left[3], 3: left[7]})
    assert reply["state"]["undo_count"] == 1


def test_reference_transfer_refuses_its_own_parts_and_out_of_palette_bones() -> None:
    from cdmw.services.mesh_rust_rig_tools import ReferenceSource, plan_row_command

    names = ["Bip01 Spine", "Bip01 L Thigh", "Bip01 Extra"]
    skeleton = SimpleNamespace(bones=[SimpleNamespace(index=i, name=n) for i, n in enumerate(names)])
    target = SimpleNamespace(vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], faces=[(0, 1, 2)],
                             bone_indices=[(0,), (0,), (0,)], bone_weights=[(1.0,), (1.0,), (1.0,)])
    donor = SimpleNamespace(vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], faces=[(0, 1, 2)],
                            bone_indices=[(1,), (1, 2), (2,)], bone_weights=[(1.0,), (0.5, 0.5), (1.0,)])
    session = SimpleNamespace(working_mesh=SimpleNamespace(submeshes=[target, donor]), skeleton=skeleton,
                              selected_bone_index=-1, original_data=b"")
    # The target PAC's palette holds Spine and L Thigh only: Extra is dropped, never added.
    capability = SimpleNamespace(palette=(0, 1), skeleton_bone_to_palette_slot={0: 0, 1: 1},
                                 replacement_submesh_indices=())
    selection = SimpleNamespace(vertex_map=lambda: {0: (0, 1)}, source_indices=())
    planned, detail = plan_row_command("rig_transfer_reference_weights", {"source_part": 1}, session, selection,
                                       capability)
    assert planned[0][0] == ((1,), (1.0,))
    assert planned[0][1] == ((1,), (1.0,))
    # A worn set's donor PAC names its bones itself; a bone the target palette lacks is dropped.
    donor_set = ReferenceSource(tuple(donor.vertices), tuple(donor.faces),
                                ((("Bip01 L Thigh", 1.0),), (("Bip01 L Thigh", 0.5), ("Bip01 Extra", 0.5)),
                                 (("Bip01 Extra", 1.0),)), "lower.pac Part 1")
    planned, detail = plan_row_command("rig_transfer_reference_weights", {"_reference": donor_set}, session,
                                       selection, capability)
    assert planned[0][1] == ((1,), (1.0,))
    assert detail["dropped_bones"] == ["Bip01 Extra"]
    with pytest.raises(RustMeshValidationError, match="other than"):
        plan_row_command("rig_transfer_reference_weights", {"source_part": 0}, session, selection, capability)
    only_extra = SimpleNamespace(vertex_map=lambda: {0: (2,)}, source_indices=())
    with pytest.raises(RustMeshValidationError, match="does not hold"):
        plan_row_command("rig_transfer_reference_weights", {"_reference": donor_set}, session, only_extra, capability)
    with pytest.raises(RustMeshProtocolError):
        plan_row_command("rig_transfer_reference_weights", {"source_part": 1, "_reference": {"rows": []}},
                         session, selection, capability)


def test_cloth_record_keeps_four_slots_under_the_brush(tmp_path: Path) -> None:
    from cdmw.services.mesh_rust_rig_tools import plan_row_command

    target = SimpleNamespace(vertices=[(0.0, 0.0, 0.0)], faces=[], bone_indices=[(0, 1, 2, 3)],
                             bone_weights=[(0.25, 0.25, 0.25, 0.25)], source_vertex_offsets=[0])
    record = bytearray(40)
    record[39] = 0  # a cloth gate: four influences
    session = SimpleNamespace(working_mesh=SimpleNamespace(submeshes=[target]), skeleton=None, selected_bone_index=9,
                              original_data=bytes(record))
    capability = SimpleNamespace(palette=tuple(range(10)), skeleton_bone_to_palette_slot={9: 9},
                                 replacement_submesh_indices=())
    selection = SimpleNamespace(vertex_map=lambda: {0: (0,)}, source_indices=())
    with pytest.raises(RustMeshValidationError, match="4 bones"):
        plan_row_command("rig_paint_stroke", {"mode": "add", "strength": 0.2}, session, selection, capability)


# -- imported replacement parts --------------------------------------------------------

from tests.test_mesh_replacement_imported_skinning import editor, source_glb  # noqa: E402,F401


def test_cleanup_edits_an_imported_replacement_part_without_exact_records(editor, tmp_path):  # noqa: F811
    from cdmw.models import ArchiveEntry
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from cdmw.services.mesh_replacement_output import prepare_replacement_output
    from cdmw.modding.mesh_parser import parse_mesh
    from tests.test_mesh_rust_replacement import command

    service, sid, order = editor
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                           tmp_path / "host", process_generation=1)
    try:
        entry = ArchiveEntry(service.working_mesh(sid).path, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(source_glb(tmp_path, mismatch=True)),
                         "_archive_entry": entry, "_archive_dependencies": context})
        key = result["state"]["replacement"]["pending"]["targets"][0]["id"]
        command(host, "replacement_apply", {"targets": [key], "materials": "original", "weights": "transfer"})
        shadow = host.shadow_service._session(host.shadow_session_id)
        command(host, "rig_select_bone", {"bone_index": order[1]})
        selection = _selection({0: [0]})
        command(host, "rig_paint_stroke", {"selection": selection, "mode": "set", "strength": 0.3})
        edited = dict(zip(shadow.working_mesh.submeshes[0].bone_indices[0], shadow.working_mesh.submeshes[0].bone_weights[0]))
        assert edited[1] == pytest.approx(0.3)
        command(host, "rig_prune_weights", {"selection": selection, "threshold": 0.35})
        pruned = dict(zip(shadow.working_mesh.submeshes[0].bone_indices[0], shadow.working_mesh.submeshes[0].bone_weights[0]))
        assert 1 not in pruned and math.fsum(pruned.values()) == pytest.approx(1.0)
        # Replacement parts have no original records to prove.
        assert not [op for op in shadow.edit_operations if op["operation"] == "replace_skin_weights_same_count"]
        snapshot = host.shadow_service.capture_export_snapshot(host.shadow_session_id)
        written = parse_mesh(prepare_replacement_output(snapshot).data, snapshot.mesh.path)
        assert dict(zip(written.submeshes[0].bone_indices[0], written.submeshes[0].bone_weights[0])) == pytest.approx(
            pruned, abs=1 / 255)
    finally:
        if not host.closed:
            host.cancel()


# -- worn sets -------------------------------------------------------------------------

def _worn_set(tmp_path):
    from cdmw.services.mesh_item_set_editing import compose_item_set
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _prepared_dds_entry, _with_resolvable_bone_palette

    source, authority, initial = _open_exact_session(tmp_path / "initial", resolved_rig=True)
    initial.cancel()
    first = authority.capture_export_snapshot(initial.authoritative_session_id)
    skeleton = first.mesh.interchange_skeleton
    second_data = _with_resolvable_bone_palette(_pac_fixture(skinned=True),
                                                tuple(bone.name_hash for bone in reversed(skeleton.bones)))
    mesh = authority.load_mesh_bytes(second_data, "lower.pac", run_roundtrip=True)
    second_id = authority.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    authority.attach_skeleton(second_id, skeleton)
    second = authority.capture_export_snapshot(second_id)
    authority.close_edit_session(second_id, force_without_saving=True)
    entries = [_prepared_dds_entry(tmp_path, name, data) for name, data in ((first.mesh.path, source), ("lower.pac", second_data))]
    combined, context = compose_item_set([(entries[0], first, None, None), (entries[1], second, None, None)])
    key = authority.open_edit_session(combined, mode="edit", load_layer_project=False).session_id
    authority._session(key).archive_refit_context = context
    authority.attach_skeleton(key, skeleton)
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=authority, active_session_id=key),
                                             tmp_path / "weights", process_generation=2)
    return authority, key, initial, host


def test_worn_set_brush_uses_each_files_palette_and_one_undo(tmp_path):
    authority, key, initial, host = _worn_set(tmp_path)
    try:
        service, sid = host.shadow_service, host.shadow_session_id
        service._session(sid).selected_bone_index = 3
        before = copy.deepcopy(service.working_mesh(sid))
        result = _rig_command(host, 1, "rig_paint_stroke", {"mode": "set", "strength": 0.5,
                                                               "selection": _selection({0: [0], 1: [0]})})
        edited = service.working_mesh(sid)
        assert dict(zip(edited.submeshes[0].bone_indices[0], edited.submeshes[0].bone_weights[0]))[3] == pytest.approx(0.5)
        lower = dict(zip(edited.submeshes[1].bone_indices[0], edited.submeshes[1].bone_weights[0]))
        assert lower[4] == pytest.approx(0.5)  # Bone 3 is slot 4 in the second PAC.
        assert result["state"]["undo_count"] == 1
        # Part 1 donates its weights to part 0, through bone names across the two palettes.
        _rig_command(host, 2, "rig_transfer_reference_weights", {"source_part": 1,
                                                                    "selection": _selection({0: [0]})})
        transferred = service.working_mesh(sid)
        # The second PAC's slots 3, 7 and 4 are Bones 4, 0 and 3; part 0 stores them in slots 4, 0, 3.
        assert dict(zip(transferred.submeshes[0].bone_indices[0], transferred.submeshes[0].bone_weights[0])) == (
            pytest.approx({4: lower[3], 0: lower[7], 3: lower[4]}))
        service.undo(sid)
        service.undo(sid)
        for original, restored in zip(before.submeshes, service.working_mesh(sid).submeshes):
            assert restored.bone_weights == original.bone_weights
    finally:
        host.cancel()
        authority.close_edit_session(key, force_without_saving=True)
        authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)


def test_worn_set_palette_and_diagnostics_follow_each_pieces_own_pac(tmp_path, monkeypatch):
    from cdmw.services import mesh_rust_rig_tools as tools
    from cdmw.services.mesh_rust_rig_tools import rig_diagnostics_state

    authority, key, initial, host = _worn_set(tmp_path)
    try:
        state = _rig_command(host, 1, "state", {})["state"]
        diagnostics = state["rig_diagnostics"]
        assert diagnostics["available"]
        # Each piece is classified against its own records: the set's counts are the pieces' sums.
        shadow = host.shadow_service._session(host.shadow_session_id)
        single = sum(len(part["vertices"]) for part in diagnostics["kinds"]["cloth_4slot"]["parts"])
        assert single == diagnostics["kinds"]["cloth_4slot"]["count"]
        listed = {part["submesh_index"] for kind in diagnostics["kinds"].values() for part in kind["parts"]}
        assert listed <= set(range(len(shadow.working_mesh.submeshes)))
        bones = {bone["name"]: bone for bone in state["skeleton"]["bones"]}
        assert all(bone["in_palette"] and bone["palette_slot"] == -1 for bone in bones.values())
        # A bone only the second piece stores is still editable in the set.
        monkeypatch.setattr(tools, "_item_set_palette_names", lambda _authoring, _session: {"Bone 2"})
        host.state_cache.rig_tools.clear()
        bones = {bone["name"]: bone for bone in _rig_command(host, 2, "state", {})["state"]["skeleton"]["bones"]}
        assert bones["Bone 2"]["in_palette"] and not bones["Bone 1"]["in_palette"]
        assert "No piece of this set" in bones["Bone 1"]["palette_reason"]
        assert rig_diagnostics_state(host, shadow, None)["available"]
    finally:
        host.cancel()
        authority.close_edit_session(key, force_without_saving=True)
        authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)
