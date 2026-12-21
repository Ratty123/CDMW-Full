"""Authored weights through detached import, history and real PAC serialization."""

from dataclasses import replace
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from cdmw.modding.mesh_glb_assets import transpose
from cdmw.modding.mesh_parser import parse_mesh, resolve_pac_bone_palette
from cdmw.modding.scene_importer import import_scene_mesh_with_report
from cdmw.modding.skeleton_parser import Bone, Skeleton
from cdmw.models import ArchiveEntry
from cdmw.services.mesh_replacement_import import prepare_import, compose_import, commit_replacement, mesh_with_part_ids
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_service import MeshService
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette
from tests.test_mesh_neutral_face_editing import _appearance
from tests.test_scene_importer_gltf import _write_glb
from tests.test_static_mesh_replacer_preview import _minimal_two_part_pac_original
from tests.test_mesh_rust_authoring_exact_output import _request
from tests.test_mesh_rust_replacement import command


@pytest.fixture
def editor():
    original, _ = _minimal_two_part_pac_original()
    skeleton = Skeleton(bones=[Bone(index=i, name=f"bone{i}", name_hash=0x12340000 + i,
                                    position=(float(i), 0.0, 0.0)) for i in range(8)])
    order = (7, 5, 2, 0, 1, 3, 4, 6)
    original = _with_resolvable_bone_palette(original, tuple(skeleton.bones[i].name_hash for i in order))
    data = bytearray(original)
    parsed = parse_mesh(original, "character/model/armor/target.pac")
    for level in parsed.lod_levels or [parsed.submeshes]:
        for part in level:
            for offset in part.source_vertex_offsets:
                data[offset + 28] = 255
                data[offset + 39] = 63
    mesh = parse_mesh(bytes(data), parsed.path)
    mesh._cdmw_original_data = bytes(data)
    service = MeshService()
    sid = service.open_edit_session(mesh).session_id
    service._session(sid).skeleton = skeleton
    assert resolve_pac_bone_palette(bytes(data), skeleton) == order
    yield service, sid, order
    service.close_edit_session(sid)


def source_glb(tmp_path, *, names=("bone5", "bone2", "unused_other_rig"), mismatch=False,
               zero_weights=False, extras=0, with_skin=True, extension="glb", seven_influences=False,
               children=None):
    chunks, views, accessors = [], [], []
    def accessor(rows, code, kind, component):
        width = {"VEC3": 3, "VEC2": 2, "VEC4": 4, "SCALAR": 1, "MAT4": 16}[kind]
        values = [v for row in rows for v in row]
        raw = struct.pack("<" + code * len(values), *values)
        views.append({"buffer": 0, "byteOffset": sum(map(len, chunks)), "byteLength": len(raw)})
        chunks.append(raw + b"\0" * (-len(raw) % 4))
        accessors.append({"bufferView": len(views) - 1, "componentType": component, "count": len(rows), "type": kind})
        return len(accessors) - 1
    attrs = {"POSITION": accessor([(0, 0, 0), (1, 0, 0), (0, 1, 0)], "f", "VEC3", 5126),
             "NORMAL": accessor([(0, 0, 1)] * 3, "f", "VEC3", 5126),
             "TEXCOORD_0": accessor([(0, 0), (1, 0), (0, 1)], "f", "VEC2", 5126),
             "JOINTS_0": accessor([(0, 1, 0, 0)] * 3, "H", "VEC4", 5123),
             "WEIGHTS_0": accessor([(0, 0, 0, 0)] * 3 if zero_weights else [(.25, .75, 0, 0), (1, 0, 0, 0), (.6, .4, 0, 0)], "f", "VEC4", 5126)}
    if seven_influences:
        names = tuple(f"bone{i}" for i in range(8))
        attrs.update({"JOINTS_0": accessor([(0, 1, 2, 3)] * 3, "H", "VEC4", 5123),
                      "WEIGHTS_0": accessor([(1 / 7,) * 4] * 3, "f", "VEC4", 5126),
                      "JOINTS_1": accessor([(4, 5, 6, 0)] * 3, "H", "VEC4", 5123),
                      "WEIGHTS_1": accessor([(1 / 7, 1 / 7, 1 / 7, 0)] * 3, "f", "VEC4", 5126)})
    indices = accessor([(0,), (1,), (2,)], "H", "SCALAR", 5123)
    matrices = []
    for i, name in enumerate(names):
        target_index = int(name[4:]) if name.startswith("bone") and name[4:].isdigit() else 7
        matrices.append(transpose((2., 0., 0., 10. - target_index + (1 if mismatch and i == 1 else 0),
                                   0., 2., 0., 0., 0., 0., 2., 0., 0., 0., 0., 1.)))
    inverse = accessor(matrices, "f", "MAT4", 5126)
    document = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": sum(map(len, chunks))}],
                "bufferViews": views, "accessors": accessors, "materials": [{"name": "armour"}],
                "meshes": [{"primitives": [{"attributes": attrs, "indices": indices, "material": 0}]}],
                "nodes": [{"name": "armour", "mesh": 0, "translation": [100, 500, 900]},
                          *[{"name": name, "translation": [700 + i, 800, 900]} for i, name in enumerate(names)]],
                "skins": [{"joints": list(range(1, len(names) + 1)), "inverseBindMatrices": inverse}],
                "scenes": [{"nodes": list(range(len(names) + 1))}], "scene": 0}
    for parent, kids in (children or {}).items():
        # ``children`` maps a joint name to the joint names parented under it.
        document["nodes"][names.index(parent) + 1]["children"] = [names.index(kid) + 1 for kid in kids]
        document["scenes"][0]["nodes"] = [node for node in document["scenes"][0]["nodes"]
                                          if node - 1 not in {names.index(kid) for kid in kids}]
    if with_skin:
        document["nodes"][0]["skin"] = 0
    if extras:
        # A second unskinned node tests that its donor transfer cannot erase
        # the first node's authored rows during a many-to-one merge.
        plain = dict(attrs)
        plain.pop("JOINTS_0")
        plain.pop("WEIGHTS_0")
        document["meshes"].append({"primitives": [{"attributes": plain, "indices": indices, "material": 0}]})
        document["scenes"][0]["nodes"].append(len(document["nodes"]))
        document["nodes"].append({"name": "plain", "mesh": 1} if extras == 1 else
                                 {"name": "second_skinned", "mesh": 0, "skin": 0})
    binary = b"".join(chunks)
    path = tmp_path / f"authored.{extension}"
    if extension == "glb":
        _write_glb(path, document, binary)
    else:
        (tmp_path / "authored.bin").write_bytes(binary)
        document["buffers"][0]["uri"] = "authored.bin"
        path.write_text(json.dumps(document))
    return path


@pytest.mark.parametrize("extension", ["glb", "gltf"])
def test_authored_skin_survives_pac_output_undo_redo_and_repeated_import(editor, tmp_path, extension):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    pending = prepare_import(before, source_glb(tmp_path, extension=extension))
    key = pending.target_part_ids[0]
    assert pending.source.mesh.submeshes[0].vertices == [(10, 0, 0), (12, 0, 0), (10, 2, 0)]
    assert not any("Baked glTF skin" in note for note in pending.source.diagnostics)
    mesh, state = compose_import(pending, (key,))
    assert mesh.submeshes[0].bone_indices == [(1, 2), (1,), (1, 2)]
    assert mesh.submeshes[0].bone_weights[0] == (.25, .75)
    assert mesh.submeshes[1].bone_weights == before.mesh.submeshes[1].bone_weights
    commit_replacement(service, before, mesh, state, label="Import authored rig")
    written = parse_mesh(prepare_replacement_output(service.capture_export_snapshot(sid)).data, state.target_path)
    first = dict(zip(written.submeshes[0].bone_indices[0], written.submeshes[0].bone_weights[0]))
    assert first == pytest.approx({1: .25, 2: .75}, abs=1 / 255)
    assert 0 not in first  # Original donor was rigid on palette slot zero.
    service.undo(sid)
    assert service.working_mesh(sid).submeshes[0].bone_weights == before.mesh.submeshes[0].bone_weights
    service.redo(sid)
    again = service.capture_export_snapshot(sid)
    pending = prepare_import(again, source_glb(tmp_path, extension=extension), target_part_ids=(key,))
    second, _ = compose_import(pending, (key,))
    assert second.submeshes[0].bone_indices == mesh.submeshes[0].bone_indices
    assert second.submeshes[0].bone_weights == mesh.submeshes[0].bone_weights


def test_authored_skin_uses_display_transform_once_and_exports_original_bind_space(editor, tmp_path):
    service, sid, order = editor
    snapshot = service.capture_export_snapshot(sid)
    pending = prepare_import(snapshot, source_glb(tmp_path))
    appearance = replace(_appearance(), bone_palette=order)
    matrices = list(appearance.skin_matrices)
    matrices[5], matrices[2] = matrices[3], matrices[7]
    appearance = replace(appearance, skin_matrices=tuple(matrices))
    neutral_state = replace(pending.state, neutral_appearance=appearance, neutral_coordinates=True)
    expected = appearance.to_neutral(pending.source.mesh)
    shown = appearance.to_neutral(mesh_with_part_ids(snapshot, neutral_state))
    snapshot = replace(snapshot, mesh=shown, replacement_state=neutral_state)
    pending = prepare_import(snapshot, source_glb(tmp_path))
    mesh, state = compose_import(pending, (pending.target_part_ids[0],))
    assert mesh.submeshes[0].vertices == expected.submeshes[0].vertices
    assert mesh.submeshes[0].vertices != [(10, 0, 0), (12, 0, 0), (10, 2, 0)]
    output = prepare_replacement_output(replace(snapshot, mesh=mesh, replacement_state=state))
    written = parse_mesh(output.data, state.target_path)
    for actual, expected in zip(written.submeshes[0].vertices, [(10, 0, 0), (12, 0, 0), (10, 2, 0)]):
        assert actual == pytest.approx(expected, abs=.002)
    assert dict(zip(written.submeshes[0].bone_indices[0], written.submeshes[0].bone_weights[0])) == pytest.approx({1: .25, 2: .75}, abs=1 / 255)


@pytest.mark.parametrize("options,match", [
    ({"zero_weights": True}, "non-zero joint weights"),
    ({"with_skin": False}, "no skin binding"),
])
def test_malformed_authored_rig_refuses_without_mutating_session(editor, tmp_path, options, match):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    with pytest.raises(ValueError, match=match):
        prepare_import(before, source_glb(tmp_path, **options))
    after = service.capture_export_snapshot(sid)
    assert after.mesh_revision == before.mesh_revision
    assert after.mesh.submeshes[0].bone_weights == before.mesh.submeshes[0].bone_weights
    assert after.replacement_state is None


@pytest.mark.parametrize("options,match", [
    ({"names": ("foreign", "bone2", "unused")}, "no unique match"),
    ({"names": ("bone5", "bone5", "unused")}, "no unique match"),
    ({"mismatch": True}, "bind frames disagree"),
    ({"seven_influences": True}, "more than six bones"),
])
def test_unkeepable_rig_reaches_the_mapping_step_and_keep_is_refused(editor, tmp_path, options, match):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    pending = prepare_import(before, source_glb(tmp_path, **options))
    keep = pending.skin.option("preserve")
    assert pending.skin.rigged and not keep.available and match in keep.reason
    assert pending.skin.option("transfer").available
    with pytest.raises(ValueError, match=match):
        compose_import(pending, (pending.target_part_ids[0],), skin_policy="preserve")
    after = service.capture_export_snapshot(sid)
    assert after.mesh_revision == before.mesh_revision
    assert after.replacement_state is None


def test_authored_rig_requires_resolved_target_and_rejects_mixed_merge(editor, tmp_path):
    service, sid, _ = editor
    snapshot = service.capture_export_snapshot(sid)
    snapshot.mesh.interchange_skeleton = None
    pending = prepare_import(snapshot, source_glb(tmp_path))
    assert "matching skeleton" in pending.skin.option("preserve").reason
    with pytest.raises(ValueError, match="matching skeleton"):
        compose_import(pending, (pending.target_part_ids[0],), skin_policy="preserve")
    snapshot = service.capture_export_snapshot(sid)
    pending = prepare_import(snapshot, source_glb(tmp_path, extras=1))
    key = pending.target_part_ids[0]
    with pytest.raises(ValueError, match="separate game parts"):
        compose_import(pending, (key, key))


def test_authored_skin_requires_encodable_target_and_preserves_many_to_one(editor, tmp_path):
    service, sid, _ = editor
    snapshot = service.capture_export_snapshot(sid)
    pending = prepare_import(snapshot, source_glb(tmp_path, extras=2))
    key = pending.target_part_ids[0]
    mesh, state = compose_import(pending, (key, key))
    assert mesh.submeshes[0].bone_indices == [(1, 2), (1,), (1, 2)] * 2
    written = parse_mesh(prepare_replacement_output(replace(snapshot, mesh=mesh, replacement_state=state)).data, state.target_path)
    assert len(written.submeshes[0].vertices) == 6
    for vertex in (0, 3):
        assert dict(zip(written.submeshes[0].bone_indices[vertex], written.submeshes[0].bone_weights[vertex])) == pytest.approx({1: .25, 2: .75}, abs=1 / 255)
    snapshot.mesh.submeshes[0].source_skin_weight_layout = "unknown"
    with pytest.raises(ValueError, match="proven PAC layout"):
        compose_import(pending, (key, key))


def test_default_scene_import_keeps_static_bake_behavior(tmp_path):
    path = source_glb(tmp_path)
    result = import_scene_mesh_with_report(path)
    assert not result.mesh.has_bones
    assert not result.mesh.submeshes[0].bone_weights
    assert any("Baked glTF skin" in note for note in result.diagnostics)


def test_neutral_rust_replacement_handoff_retains_authored_weights_through_finish(editor, tmp_path):
    service, sid, order = editor
    appearance = replace(_appearance(), bone_palette=order)
    matrices = list(appearance.skin_matrices)
    matrices[5], matrices[2] = matrices[3], matrices[7]
    service._session(sid).neutral_appearance = replace(appearance, skin_matrices=tuple(matrices))
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "host", process_generation=1)
    try:
        path = source_glb(tmp_path)
        entry = ArchiveEntry(service.working_mesh(sid).path, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(path),
                         "_archive_entry": entry, "_archive_dependencies": context})
        key = result["state"]["replacement"]["pending"]["targets"][0]["id"]
        command(host, "replacement_apply", {"targets": [key], "materials": "original"})
        host.finish(_request(host, "finish_request", 2))
        snapshot = service.capture_export_snapshot(sid)
        written = parse_mesh(prepare_replacement_output(snapshot).data, snapshot.mesh.path)
        assert dict(zip(written.submeshes[0].bone_indices[0], written.submeshes[0].bone_weights[0])) == pytest.approx({1: .25, 2: .75}, abs=1 / 255)
        assert written.submeshes[0].vertices[0] == pytest.approx((10, 0, 0), abs=.002)
    finally:
        if not host.closed:
            host.cancel()


def _written_row(snapshot, part, vertex):
    written = parse_mesh(prepare_replacement_output(snapshot).data, snapshot.mesh.path)
    return dict(zip(written.submeshes[part].bone_indices[vertex], written.submeshes[part].bone_weights[vertex]))


def test_transfer_replaces_a_foreign_rig_with_the_original_weights(editor, tmp_path):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    pending = prepare_import(before, source_glb(tmp_path, names=("foreign", "bone2", "unused")))
    assert pending.skin.default_policy == ""
    notes = []
    mesh, state = compose_import(pending, (pending.target_part_ids[0],), skin_policy="transfer", skin_notes=notes)
    # The rows are in the editor at once, from the original part's rigid slot 0.
    assert mesh.submeshes[0].bone_indices == [(0,)] * 3
    assert mesh.submeshes[0].bone_weights == [(1.0,)] * 3
    assert not mesh.submeshes[0].interchange_skin
    # bone2 alone proves the bind frame, so the geometry still moves into it.
    assert mesh.submeshes[0].vertices == [(10, 0, 0), (12, 0, 0), (10, 2, 0)]
    assert not any("used as authored" in note for note in notes)
    assert any("transferred 3 vertices" in note for note in notes)
    commit_replacement(service, before, mesh, state, label="Import with transferred weights")
    assert _written_row(service.capture_export_snapshot(sid), 0, 0) == pytest.approx({0: 1.0}, abs=1 / 255)


def test_reduce_keeps_the_six_strongest_influences(editor, tmp_path):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    pending = prepare_import(before, source_glb(tmp_path, seven_influences=True))
    assert pending.skin.over_capacity == 3
    assert pending.skin.option("reduce").available and not pending.skin.option("preserve").available
    notes = []
    mesh, state = compose_import(pending, (pending.target_part_ids[0],), skin_policy="reduce", skin_notes=notes)
    assert all(len(row) == 6 for row in mesh.submeshes[0].bone_indices)
    assert all(sum(row) == pytest.approx(1.0) for row in mesh.submeshes[0].bone_weights)
    assert any("reduced 3 vertices to six bones" in note for note in notes)
    commit_replacement(service, before, mesh, state, label="Import with reduced weights")
    row = _written_row(service.capture_export_snapshot(sid), 0, 0)
    assert len(row) == 6 and sum(row.values()) == pytest.approx(1.0, abs=6 / 255)


def test_unrigged_parts_hold_transferred_weights_after_apply(editor, tmp_path):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    pending = prepare_import(before, source_glb(tmp_path, extras=1))
    first, second = pending.target_part_ids
    assert pending.skin.default_policy == "preserve"
    notes = []
    mesh, _state = compose_import(pending, (first, second), skin_notes=notes)
    # Kept weights are untouched; the plain part has weights before any write.
    assert mesh.submeshes[0].bone_indices == [(1, 2), (1,), (1, 2)]
    assert mesh.submeshes[1].bone_weights and len(mesh.submeshes[1].bone_weights) == 3
    assert [note for note in notes if "transferred" in note] and not [note for note in notes if "preserved" in note]


def test_static_original_drops_imported_weights_by_default(editor, tmp_path):
    service, sid, _ = editor
    snapshot = service.capture_export_snapshot(sid)
    for part in snapshot.mesh.submeshes:
        part.bone_indices, part.bone_weights = [], []
    pending = prepare_import(snapshot, source_glb(tmp_path))
    assert pending.skin.static_target and pending.skin.default_policy == "transfer"
    assert "dropped" in pending.skin.summary


def test_rust_mapping_step_reports_weights_and_applies_the_choice(editor, tmp_path):
    service, sid, _ = editor
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "host", process_generation=1)
    try:
        path = source_glb(tmp_path, mismatch=True)
        entry = ArchiveEntry(service.working_mesh(sid).path, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(path),
                         "_archive_entry": entry, "_archive_dependencies": context})
        pending = result["state"]["replacement"]["pending"]
        weights = pending["weights"]
        assert weights["rigged"] and weights["default"] == ""
        options = {option["policy"]: option for option in weights["options"]}
        assert not options["preserve"]["enabled"] and "bind frames disagree" in options["preserve"]["reason"]
        assert options["transfer"]["enabled"]
        key = pending["targets"][0]["id"]
        result = command(host, "replacement_apply", {"targets": [key], "materials": "original", "weights": "transfer"})
        notes = result["state"]["replacement"]["weight_notes"]
        assert any("transferred 3 vertices" in note for note in notes)
        assert any("used as authored" in note for note in notes)
        assert service.working_mesh(sid).submeshes[0].bone_indices == [(0,)] * 3
    finally:
        if not host.closed:
            host.cancel()


def test_rust_apply_gives_the_weights_choice_to_the_imported_materials_pass(editor, tmp_path, monkeypatch):
    """A rig that cannot be kept has no default: the materials pass composed without the
    choice and Apply stopped with "Choose how to handle the imported weights"."""
    import cdmw.services.mesh_replacement_materials as materials
    service, sid, _ = editor
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "host", process_generation=1)
    seen = []

    def prepare(pending, targets, _root, _stop_event=None, *, surface=None, skin_policy=None, plain_pbr=None):
        # The real pass composes the import first; do the same with what it was given.
        compose_import(pending, targets, material_choice="imported", companion_files=(), skin_policy=skin_policy)
        seen.append((skin_policy, plain_pbr))
        return ()

    monkeypatch.setattr(materials, "prepare_imported_materials", prepare)
    try:
        path = source_glb(tmp_path, mismatch=True)
        entry = ArchiveEntry(service.working_mesh(sid).path, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(path),
                         "_archive_entry": entry, "_archive_dependencies": context})
        pending = result["state"]["replacement"]["pending"]
        assert pending["weights"]["default"] == ""
        key = pending["targets"][0]["id"]
        # The stand-in bundle is empty, so Apply stops at the next step, past the weights.
        with pytest.raises(ValueError, match="no prepared texture binding"):
            command(host, "replacement_apply", {"targets": [key], "materials": "imported", "weights": "transfer"})
        assert seen == [("transfer", True)]
    finally:
        if not host.closed:
            host.cancel()


def test_fbx_replacement_is_converted_and_tracked_by_its_own_file(editor, tmp_path, monkeypatch):
    import shutil

    from cdmw.services import fbx_blender_conversion
    from cdmw.services.mesh_replacement_import import verify_import_sources

    service, sid, _ = editor
    glb = source_glb(tmp_path)
    fbx = tmp_path / "dragon.fbx"
    fbx.write_bytes(b"Kaydara FBX Binary  \x00stand-in")
    calls = []

    def convert(source, output_dir, blender, *, on_log=None, stop_event=None):
        calls.append((source, blender))
        output_dir.mkdir(parents=True, exist_ok=True)
        return shutil.copyfile(glb, output_dir / "dragon.glb")

    monkeypatch.setattr(fbx_blender_conversion, "convert_fbx_for_import", convert)
    pending = prepare_import(service.capture_export_snapshot(sid), fbx, blender="blender.exe", work_dir=tmp_path / "work")
    assert calls == [(fbx.resolve(), "blender.exe")]
    assert pending.label == "dragon.fbx" and Path(pending.source_path).name == "dragon.glb"
    assert pending.skin.default_policy == "preserve"
    assert str(fbx.resolve()) in dict(pending.source_files)
    fbx.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed during preparation"):
        verify_import_sources(pending)
    with pytest.raises(ValueError, match="working folder"):
        prepare_import(service.capture_export_snapshot(sid), fbx)


def test_export_rig_glb_writes_the_pac_on_its_skeleton(editor, tmp_path):
    service, sid, _ = editor
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "host", process_generation=1)
    try:
        state = command(host, "replacement_compare", {"mode": "edit"})["state"]["replacement"]
        assert state["rig_export"] == {"available": True, "reason": ""}
        folder = tmp_path / "rig"
        folder.mkdir()
        result = command(host, "replacement_export_rig", {"folder": str(folder)})
        glb = Path(result["result"]["glb"] if "result" in result else result["glb"])
        assert glb.name == "target_rig.glb" and glb.is_file()
        assert not list(folder.glob("*.meta.json"))
        from cdmw.modding.scene_gltf_import import _read_glb
        document, _ = _read_glb(glb)
        joints = {document["nodes"][joint]["name"] for joint in document["skins"][0]["joints"]}
        assert {"bone5", "bone2", "bone0"} <= joints
        host.shadow_service._session(host.shadow_session_id).skeleton = None
        state = command(host, "replacement_compare", {"mode": "edit"})["state"]["replacement"]
        assert not state["rig_export"]["available"] and "skeleton" in state["rig_export"]["reason"]
    finally:
        if not host.closed:
            host.cancel()


def test_rig_and_weights_edit_an_imported_part_and_the_edit_is_written(editor, tmp_path):
    service, sid, order = editor
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "host", process_generation=1)
    try:
        entry = ArchiveEntry(service.working_mesh(sid).path, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(source_glb(tmp_path, mismatch=True)),
                         "_archive_entry": entry, "_archive_dependencies": context})
        key = result["state"]["replacement"]["pending"]["targets"][0]["id"]
        command(host, "replacement_apply", {"targets": [key], "materials": "original", "weights": "transfer"})
        shadow = host.shadow_service._session(host.shadow_session_id)
        from cdmw.services.mesh_rust_authoring import _rust_skin_weight_capability
        capability = _rust_skin_weight_capability(shadow)
        assert capability.enabled and 0 in capability.eligible_submesh_indices
        assert capability.replacement_submesh_indices == (0,)
        assert shadow.working_mesh.submeshes[0].bone_indices[0] == (0,)
        # Pin vertex 0 a quarter to skeleton bone 5, which is palette slot 1.
        command(host, "rig_select_bone", {"bone_index": order[1]})
        command(host, "rig_adjust_weight", {"selection": {"vertices_by_submesh": {"0": [0]}, "edges_by_submesh": {},
                                                          "faces_by_submesh": {}, "source_indices": []}, "delta": 0.25})
        edited = dict(zip(shadow.working_mesh.submeshes[0].bone_indices[0], shadow.working_mesh.submeshes[0].bone_weights[0]))
        assert edited.get(1, 0) > 0
        written = _written_row(host.shadow_service.capture_export_snapshot(host.shadow_session_id), 0, 0)
        assert written == pytest.approx(edited, abs=1 / 255)
        # Transfer from Original on the selection puts the original surface's row back.
        command(host, "rig_transfer_weights", {"selection": {"vertices_by_submesh": {"0": [0]}, "edges_by_submesh": {},
                                                             "faces_by_submesh": {}, "source_indices": []}})
        assert shadow.working_mesh.submeshes[0].bone_indices[0] == (0,)
        # Vertex Parameters keeps exact records only and points to Rig & Weights.
        from cdmw.services.mesh_vertex_parameters import _capabilities
        view = SimpleNamespace(mesh_format="pac", output_policy="replacement_game_asset", lod_index=0)
        weights = _capabilities(shadow, shadow.working_mesh, {0: [0]}, view, "",
                                _rust_skin_weight_capability(shadow), None)["weights"]
        assert not weights["editable"] and "Rig & Weights" in weights["reason"]
    finally:
        if not host.closed:
            host.cancel()


def test_a_rig_export_that_keeps_files_checks_the_name_it_writes(tmp_path):
    """The edited rig is <stem>_edited_rig.glb: a plain <stem>_rig.glb neither blocks it nor is the one kept."""
    from cdmw.services.mesh_skinning_preflight import export_rig_glb, export_template_rig_glb

    no_rig = SimpleNamespace(bones=())
    (tmp_path / "sword_rig.glb").write_bytes(b"mine")
    with pytest.raises(ValueError, match="No game skeleton"):  # past the name check, on to the rig
        export_rig_glb(b"", "weapon/sword.pac", no_rig, tmp_path, suffix="_edited_rig", replace=False)
    (tmp_path / "sword_edited_rig.glb").write_bytes(b"mine too")
    with pytest.raises(FileExistsError, match="does not replace"):
        export_rig_glb(b"", "weapon/sword.pac", no_rig, tmp_path, suffix="_edited_rig", replace=False)
    with pytest.raises(FileExistsError, match="sword_rig.glb"):  # no edit: refused before the rig is read
        export_template_rig_glb(SimpleNamespace(), "weapon/sword.pac", tmp_path, replace=False)
    assert (tmp_path / "sword_edited_rig.glb").read_bytes() == b"mine too"


def test_transfer_from_original_uses_combined_compatible_surface_across_parts(tmp_path):
    original, _ = _minimal_two_part_pac_original()
    skeleton = Skeleton(bones=[Bone(index=i, name=f"bone{i}", name_hash=0x12340000 + i,
                                    position=(float(i), 0.0, 0.0)) for i in range(8)])
    order = (7, 5, 2, 0, 1, 3, 4, 6)
    original = _with_resolvable_bone_palette(original, tuple(skeleton.bones[i].name_hash for i in order))
    data = bytearray(original)
    parsed = parse_mesh(original, "character/model/armor/target.pac")
    # Place target1 around x = 10..11 (target0 remains at x = 0..1) and give them distinct slot weights.
    struct.pack_into("<f", data, parsed.submeshes[1].source_descriptor_offset + 11, 10.0)
    for level in parse_mesh(bytes(data), parsed.path).lod_levels or [parsed.submeshes]:
        for part_index, part in enumerate(level):
            for offset in part.source_vertex_offsets:
                slot = part_index  # target0 -> slot 0, target1 -> slot 1
                struct.pack_into("<I", data, offset + 20, slot)
                data[offset + 28] = 255
                data[offset + 29:offset + 36] = bytes(7)
                data[offset + 39] = 63
    raw = bytes(data)
    mesh = parse_mesh(raw, parsed.path)
    mesh._cdmw_original_data = raw
    service = MeshService()
    sid = service.open_edit_session(mesh).session_id
    service._session(sid).skeleton = skeleton
    try:
        # 1. Single unrigged replacement spanning both target0 (x=0) and target1 (x=10) mapped onto target0.
        spanning_obj = tmp_path / "spanning.obj"
        spanning_obj.write_text(
            "o combined\n"
            "v 0 0 0\nv 10 0 0\nv 10 1 0\n"
            "f 1 2 3\n"
        )
        before = service.capture_export_snapshot(sid)
        pending = prepare_import(before, spanning_obj)
        first_id, second_id = pending.target_part_ids
        notes = []
        composed, _state = compose_import(pending, (first_id,), skin_notes=notes)
        assert composed.submeshes[0].bone_indices == [(0,), (1,), (1,)]
        assert composed.submeshes[0].bone_weights == [(1.0,), (1.0,), (1.0,)]
        assert any("target0" in note for note in notes)

        # 2. Multi-part replacement sharing a coincident seam vertex at x=6.0 receives identical
        #    weights across both parts, and each target part keeps its own name in skin_notes.
        seam_obj = tmp_path / "seam.obj"
        seam_obj.write_text(
            "o part_a\n"
            "v 0 0 0\nv 6 0 0\nv 0 1 0\n"
            "f 1 2 3\n"
            "o part_b\n"
            "v 10 0 0\nv 6 0 0\nv 10 1 0\n"
            "f 4 5 6\n"
        )
        pending_seam = prepare_import(before, seam_obj)
        seam_notes = []
        seam_mesh, _ = compose_import(pending_seam, (first_id, second_id), skin_notes=seam_notes)
        assert seam_mesh.submeshes[0].bone_indices[1] == seam_mesh.submeshes[1].bone_indices[1] == (1,)
        assert seam_mesh.submeshes[0].bone_weights[1] == seam_mesh.submeshes[1].bone_weights[1] == (1.0,)
        assert any("target0" in note for note in seam_notes)
        assert any("target1" in note for note in seam_notes)
    finally:
        service.close_edit_session(sid)


@pytest.mark.parametrize("children", [None, {"bone5": ("neutral_bone",)}])
def test_neutral_bone_reports_unweighted_vertices_and_allows_transfer(editor, tmp_path, children):
    service, sid, _ = editor
    before = service.capture_export_snapshot(sid)
    glb = source_glb(tmp_path, names=("bone5", "neutral_bone", "bone2"), children=children)
    pending = prepare_import(before, glb)
    skin = pending.skin
    assert skin.rigged and skin.default_policy == ""
    assert not skin.option("preserve").available
    assert "neutral_bone" in skin.option("preserve").reason
    assert "armour has vertices with zero bone weight (2 unweighted)" in skin.option("preserve").reason
    assert not skin.option("reduce").available
    assert not skin.option("fold").available
    assert "zero bone weight" in skin.option("fold").reason
    assert not skin.option("extend").available
    assert "zero bone weight" in skin.option("extend").reason
    assert "neutral_bone" in skin.summary and "zero bone weight" in skin.summary
    assert skin.option("transfer").available
    with pytest.raises(ValueError, match="armour has vertices with zero bone weight \\(2 unweighted\\)"):
        compose_import(pending, (pending.target_part_ids[0],), skin_policy="preserve")

    notes = []
    mesh, state = compose_import(pending, (pending.target_part_ids[0],), skin_policy="transfer", skin_notes=notes)
    assert mesh.submeshes[0].bone_indices == [(0,)] * 3
    assert mesh.submeshes[0].bone_weights == [(1.0,)] * 3
    assert any("transferred 3 vertices" in note for note in notes)
    commit_replacement(service, before, mesh, state, label="Import with transferred weights")
    assert _written_row(service.capture_export_snapshot(sid), 0, 0) == pytest.approx({0: 1.0}, abs=1 / 255)
