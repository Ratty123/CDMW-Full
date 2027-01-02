"""One opened .pac, .pam or .pamlod takes every mesh command and saves it in the same file."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from types import SimpleNamespace

import pytest

from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.modding.mesh_pac_builder import _pack_pac_normal
from cdmw.modding.mesh_pac_skin_contract import PAC_SKIN_GATE_OFFSET
from cdmw.modding.mesh_pam_builder import build_pam
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.skeleton_parser import Bone, Skeleton
from cdmw.modding.static_mesh_runtime_builder import _build_removed_runtime_placeholder_submesh
from cdmw.services.mesh_item_set_rebuild import PART_REBUILD_SERIALIZER_ID
from cdmw.services.mesh_lod_output import far_model_note
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession, RustMeshValidationError
from cdmw.services.mesh_rust_contract import RUST_MESH_CANDIDATE
from cdmw.services.mesh_service import MeshService
from cdmw.services.mesh_single_file_rebuild import session_rebuilds_parts
from cdmw.services.mesh_static_part_rebuild import STATIC_REBUILD_SERIALIZER_ID, static_file_rebuilds
from tests.static_mesh_fixtures import shipped_pamlod, two_part_pam
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring_exact_output import _request, _with_resolvable_bone_palette

pytestmark = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")

FILES = {
    "stone.pac": lambda: _pac_fixture(skinned=True, protected_divergence=True),
    "stone.pam": two_part_pam,
    "stone.pamlod": shipped_pamlod,
}


class _Editor:
    """The Rust editor's host session over one file, and the CDMW session it hands back to."""

    def __init__(self, name, root, source=None, skeleton=None):
        self.name, self.source, self.root = name, source or FILES[name](), root
        self.service = MeshService()
        mesh = self.service.load_mesh_bytes(self.source, f"object/{name}", run_roundtrip=True)
        mesh._cdmw_mesh_asset_inferred_bone_count = 8
        self.key = self.service.open_edit_session(
            mesh, session_id="single", mode="edit", load_layer_project=False).session_id
        if skeleton is not None:
            self.service.attach_skeleton(self.key, skeleton, source_path=skeleton.path)
        self.passes = 0
        self.open_pass()

    def open_pass(self):
        """Open the editor on the session as Finish left it, as Edit Mesh does again."""
        root = self.root / str(self.passes) if self.passes else self.root
        self.passes += 1
        self.session = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=self.service, active_session_id=self.key), root, process_generation=7)
        self.requests = 0

    def close(self):
        if not self.session.closed:
            self.session.cancel()
        self.service.close_edit_session(self.key, force_without_saving=True)

    def request(self, event, **fields):
        self.requests += 1
        request = _request(self.session, event, self.requests)
        request.update(fields)
        return request

    def run(self, command, **arguments):
        return self.session.run_command(self.request("command_request", command=command, arguments=arguments))

    def topology(self, action, *, faces=None, parts=(), params=None):
        return self.run("topology", action=action, params=params or {}, selection={
            "vertices_by_submesh": {}, "edges_by_submesh": {},
            "faces_by_submesh": {str(part): rows for part, rows in (faces or {}).items()},
            "source_indices": list(parts)})

    def move(self, part, vertex, distance=0.01):
        """A brush stroke: one moved vertex, sent the way the viewport sends it."""
        rows = [{"positions": [list(row) for row in item.vertices], "normals": [list(row) for row in item.normals],
                 "uvs": [list(row) for row in item.uvs], "indices": [index for face in item.faces for index in face]}
                for item in self.mesh.submeshes]
        rows[part]["positions"][vertex][0] += distance
        encoded = json.dumps({
            "schema": RUST_MESH_CANDIDATE, "session_id": self.session.session_id, "submeshes": rows,
            "selection": _vertices(part, [vertex])}).encode()
        request = self.request("transaction_request", label="Move")
        name = f"candidate-{request['request_id']}-move.json"
        (self.session.root / name).write_bytes(encoded)
        request["candidate"] = {
            "path": name, "data_type": "mesh_candidate_json", "count": len(rows), "byte_length": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest().upper(), "content_type": "application/json"}
        return self.session.apply_candidate(request)

    @property
    def mesh(self):
        return self.session.shadow_service.working_mesh(self.session.shadow_session_id, clone=False)

    def finish(self):
        self.session.finish(self.request("finish_request"))
        report = self.service.validate_export(self.key)
        assert report.ok, [issue.message for issue in report.blockers]
        result, report = self.service.rebuild_result_from_snapshot(self.service.capture_export_snapshot(self.key))
        return result.data, report


@pytest.fixture(params=sorted(FILES))
def editor(request, tmp_path):
    opened = _Editor(request.param, tmp_path / "session")
    yield opened
    opened.close()


def _counts(mesh):
    return [(len(part.vertices), len(part.faces)) for part in mesh.submeshes]


@pytest.mark.parametrize("action,params", [
    ("subdivide", {}), ("extrude", {"offset": [0.0, 0.0, 0.01]}), ("inset", {"amount": 0.2}), ("delete", {}),
])
def test_a_command_finishes_and_reads_back(editor, action, params):
    assert editor.session.state_payload(include_document=False)["rebuilt_file_parts"] == len(editor.mesh.submeshes)
    editor.topology(action, faces={0: [0]}, params=params)
    wanted = editor.mesh
    counts = _counts(wanted)
    faces = [[tuple(face) for face in part.faces] for part in wanted.submeshes]
    data, report = editor.finish()
    written = parse_mesh(data, editor.name)
    assert data != editor.source and _counts(written) == counts
    assert [list(part.faces) for part in written.submeshes] == faces
    if action != "delete":
        serializer = PART_REBUILD_SERIALIZER_ID if editor.name.endswith(".pac") else STATIC_REBUILD_SERIALIZER_ID
        assert report.topology_rebuild["serializer"] == serializer
        assert report.topology_rebuild["rebuilt_part_indices"] == (0,)


@pytest.mark.parametrize("action,selection", [("separate", {"faces": {0: [0]}}), ("duplicate", {"parts": (0,)})])
def test_a_part_made_while_editing_is_written_into_the_part_it_came_from(editor, action, selection):
    opened = _counts(editor.mesh)
    editor.topology(action, **selection)
    # One more command on the new part: its vertices no longer match the file's records.
    made = len(opened)
    editor.topology("subdivide", parts=(made,))
    counts = _counts(editor.mesh)
    assert len(counts) == made + 1
    data, _report = editor.finish()
    written = _counts(parse_mesh(data, editor.name))
    assert written[1:] == opened[1:]
    assert written[0] == tuple(a + b for a, b in zip(counts[0], counts[made]))


def test_a_part_split_off_whole_and_edited_is_written_back_into_its_place(editor):
    opened = editor.mesh
    counts, made = _counts(opened), len(opened.submeshes)
    before = list(opened.submeshes[0].uvs)
    editor.topology("separate", parts=(0,))
    assert _counts(editor.mesh) == [(0, 0), *counts[1:], counts[0]]
    editor.run("mesh_action", action="uv_transform", params={"offset": [0.25, 0.0]}, selection={
        "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": [made]})
    data, _report = editor.finish()
    written = parse_mesh(data, editor.name)
    assert _counts(written) == counts
    assert written.submeshes[0].uvs[0][0] == pytest.approx(before[0][0] + 0.25, abs=1e-3)


@pytest.mark.parametrize("action", ["separate", "duplicate"])
def test_a_part_made_while_editing_can_be_emptied_again(editor, action):
    counts, made = _counts(editor.mesh), len(editor.mesh.submeshes)
    editor.topology(action, parts=(0,))
    editor.topology("delete", parts=(made,))
    assert _counts(editor.mesh)[made] == (0, 0)
    if action == "separate" and made == 1:
        with pytest.raises(RustMeshValidationError, match="no geometry left. Undo the deletion"):
            editor.finish()
        return
    data, _report = editor.finish()
    written = _counts(parse_mesh(data, editor.name))
    # Splitting a part off and deleting it deletes that part of the file, which hides it.
    assert written[0][1] == (1 if action == "separate" else counts[0][1])
    assert written[1:] == counts[1:]


def test_deleting_every_face_of_a_file_hides_it(editor):
    count = len(editor.mesh.submeshes)
    editor.topology("delete", parts=tuple(range(count)))
    data, _report = editor.finish()
    assert [faces for _vertices, faces in _counts(parse_mesh(data, editor.name))] == [1] * count


@pytest.mark.parametrize("action,params", [("merge", {}), ("weld", {"threshold": 10.0}), ("dissolve", {})])
def test_only_delete_leaves_a_part_without_faces(editor, action, params):
    before = _counts(editor.mesh)
    with pytest.raises((RustMeshValidationError, ValueError), match="without faces|but no faces"):
        editor.topology(action, parts=(0,), params=params)
    assert _counts(editor.mesh) == before
    editor.topology("subdivide", parts=(0,))
    data, _report = editor.finish()
    assert len(parse_mesh(data, editor.name).submeshes[0].faces) > before[0][1]


def test_only_a_part_made_while_editing_can_be_deleted_whole(editor):
    opened = _counts(editor.mesh)
    editor.topology("duplicate", parts=(0,))
    with pytest.raises(RustMeshValidationError, match="Deleting whole parts requires Free Edit"):
        editor.topology("delete", parts=(0,), params={"delete_parts": True})
    editor.topology("delete", parts=(len(opened),), params={"delete_parts": True})
    assert _counts(editor.mesh) == opened


def test_a_command_that_would_overfill_a_part_is_refused_before_it_runs(editor, monkeypatch):
    monkeypatch.setattr("cdmw.services.mesh_single_file_rebuild.TOPOLOGY_MAX_PAC_VERTEX_COUNT", 8)
    editor.topology("duplicate", parts=(0,))
    counts = _counts(editor.mesh)
    # The copy goes back into part 0, so both count against the same limit.
    with pytest.raises((ValueError, RuntimeError), match="holds at most 8"):
        editor.topology("subdivide", parts=(len(counts) - 1,))
    assert _counts(editor.mesh) == counts


@pytest.mark.parametrize("layout", [{"sized": True}, {"older": True}])
def test_a_pam_with_more_data_behind_its_geometry_opens_and_keeps_it(layout):
    tail = bytes(range(1, 61))
    source = two_part_pam(tail=tail, **layout)
    plain, mesh = parse_mesh(two_part_pam(), "stone.pam"), parse_mesh(source, "stone.pam")
    assert [(part.vertices, part.faces, part.uvs) for part in mesh.submeshes] == [
        (part.vertices, part.faces, part.uvs) for part in plain.submeshes]
    mesh.submeshes[1].faces.append((0, 3, 1))
    written = build_pam(mesh, source)
    assert written.endswith(tail)
    assert [part.faces for part in parse_mesh(written, "stone.pam").submeshes] == [
        part.faces for part in mesh.submeshes]
    assert struct.unpack_from("<I", written, 0x40)[0] == (2 * (4 * 20 + 6 * 2) + 6 if "sized" in layout else 0)


def test_every_part_of_a_pam_can_be_hidden():
    source = two_part_pam(sized=True, tail=bytes(8))
    mesh = parse_mesh(source, "stone.pam")
    mesh.submeshes = [_build_removed_runtime_placeholder_submesh(part) for part in mesh.submeshes]
    assert _counts(parse_mesh(build_pam(mesh, source), "stone.pam")) == [(3, 1), (3, 1)]


@pytest.mark.parametrize("name", ["stone.pam", "stone.pamlod"])
def test_a_static_part_without_faces_is_hidden_and_the_rest_stays(name, tmp_path):
    editor = _Editor(name, tmp_path / "session")
    try:
        before = parse_mesh(editor.source, name)
        editor.topology("delete", faces={0: list(range(len(before.submeshes[0].faces)))})
        data, _report = editor.finish()
        after = parse_mesh(data, name)
        assert _counts(after) == [(3, 1), *_counts(before)[1:]]
        assert [_counts(SimpleNamespace(submeshes=level)) for level in after.lod_levels[1:]] == [
            _counts(SimpleNamespace(submeshes=level)) for level in before.lod_levels[1:]]
        corners = after.submeshes[0].vertices
        assert max(abs(a[axis] - b[axis]) for a in corners for b in corners for axis in range(3)) < 1e-3
    finally:
        editor.close()


def test_a_static_layout_the_writer_does_not_know_still_needs_free_edit(tmp_path, monkeypatch):
    assert static_file_rebuilds(two_part_pam(), "pam")
    assert not static_file_rebuilds(b"PAR " + bytes(0x500), "pam")
    monkeypatch.setattr("cdmw.services.mesh_single_file_rebuild.static_file_rebuilds", lambda data, mesh_format: False)
    editor = _Editor("stone.pam", tmp_path / "session")
    try:
        assert not session_rebuilds_parts(editor.service._session(editor.key))
        assert editor.session.state_payload(include_document=False)["rebuilt_file_parts"] is None
        with pytest.raises(RustMeshValidationError, match="Deleted faces cannot be saved in this file"):
            editor.topology("delete", faces={0: [0]})
    finally:
        editor.close()


def test_pasted_copies_are_written_into_every_format(editor):
    opened = _counts(editor.mesh)
    editor.run("layer_copy", target="face", selection={
        "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {"0": [0]}, "source_indices": []})
    editor.run("layer_paste")
    data, _report = editor.finish()
    written = _counts(parse_mesh(data, editor.name))
    assert written == [(opened[0][0] + 3, opened[0][1] + 1), *opened[1:]]


def test_a_written_file_opens_and_takes_the_next_edit(editor, tmp_path):
    editor.topology("subdivide", faces={0: [0]})
    data, _report = editor.finish()
    again = _Editor(editor.name, tmp_path / "again", data)
    try:
        again.topology("extrude", faces={0: [0]}, params={"offset": [0.0, 0.0, 0.01]})
        counts = _counts(again.mesh)
        second, _report = again.finish()
        assert _counts(parse_mesh(second, editor.name)) == counts
    finally:
        again.close()


@pytest.mark.parametrize("action,params", [("delete", {}), ("subdivide", {})])
def test_an_edit_can_be_continued_after_finish(editor, action, params):
    editor.move(0, 0)
    editor.topology(action, faces={0: [0]}, params=params)
    editor.finish()
    editor.open_pass()
    wanted = editor.mesh.submeshes[0].vertices[0][0] + 0.01
    editor.move(0, 0)
    # A command that changes nothing must not bring the first pass's edit records back into play.
    editor.topology("loop_cut", faces={0: [0]}, params={"cuts": 1, "factor": 0.5})
    editor.move(0, 1)
    editor.topology("subdivide", faces={0: [0]})
    editor.move(0, 0, 0.0)
    counts = [sum(row) for row in zip(*_counts(editor.mesh))]
    data, _report = editor.finish()
    written = parse_mesh(data, editor.name)
    assert [sum(row) for row in zip(*_counts(written))] == counts
    assert written.submeshes[0].vertices[0][0] == pytest.approx(wanted, abs=2e-3)


@pytest.mark.parametrize("action,params", [("subdivide", {}), ("edge_split", {}), ("merge", {})])
def test_the_vertex_table_changes_a_part_with_other_vertices(editor, action, params):
    """Its edit belongs to the edited mesh: laid over the opened part, the counts no longer match."""
    from cdmw.services.mesh_vertex_parameters import inspection_token

    faces = len(editor.mesh.submeshes[0].faces)
    editor.topology("subdivide", faces={0: list(range(faces))})
    editor.topology(action, faces={0: [0]}, params=params)
    last = len(editor.mesh.submeshes[0].vertices) - 1
    for _pass in range(2):
        counts, wanted = _counts(editor.mesh), editor.mesh.submeshes[0].vertices[last][0] + 0.01
        editor.run("select", selection=_vertices(0, [0, last]))
        editor.run("vertex_edit", token=inspection_token(editor.session), edits={
            "position": {"mode": "offset", "values": [0.01, 0.0, 0.0]},
            "uv0": {"mode": "offset", "values": [0.05, 0.0]}})
        assert _counts(editor.mesh) == counts
        assert editor.mesh.submeshes[0].vertices[last][0] == pytest.approx(wanted, abs=1e-6)
        data, _report = editor.finish()
        # A static file leaves out a vertex no face uses, so compare what the faces draw.
        drawn, written = ([[part.vertices[vertex] for face in part.faces for vertex in face] for part in mesh.submeshes]
                          for mesh in (editor.service.working_mesh(editor.key, clone=False), parse_mesh(data, editor.name)))
        for shown, saved in zip(drawn, written, strict=True):
            assert [value for row in saved for value in row] == pytest.approx(
                [value for row in shown for value in row], abs=2e-3)
        editor.open_pass()


def test_normals_between_two_vertices_keep_their_length(tmp_path):
    source = bytearray(FILES["stone.pac"]())
    for index, offset in enumerate(parse_mesh(bytes(source), "stone.pac").submeshes[0].source_vertex_offsets):
        normal = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0))[index % 3]
        struct.pack_into("<I", source, offset + 16, _pack_pac_normal(normal))
    editor = _Editor("stone.pac", tmp_path / "session", bytes(source))
    try:
        editor.topology("subdivide", parts=(0,))
        shown = list(editor.mesh.submeshes[0].normals)
        assert [round(math.hypot(*normal), 2) for normal in shown] == [1.0] * len(shown)
        data, _report = editor.finish()
        for before, after in zip(shown, parse_mesh(data, editor.name).submeshes[0].normals, strict=True):
            assert after == pytest.approx(before, abs=0.06)
    finally:
        editor.close()


@pytest.mark.parametrize("action,params", [
    ("refine_smooth", {"smooth_strength": 0.0, "smooth_iterations": 1}), ("extrude", {"offset": [0.0, 0.0, 0.01]}),
])
def test_a_second_pass_keeps_each_vertex_on_its_own_record(tmp_path, action, params):
    """A copied face names vertices 1, 3 and 2; the next pass must not call them 0, 1 and 2."""
    editor = _Editor("stone.pac", tmp_path / "session")
    try:
        records = [editor.source[offset + 20:offset + 40] for offset in
                   parse_mesh(editor.source, editor.name).submeshes[0].source_vertex_offsets]
        assert len(set(records)) == len(records)
        editor.topology("duplicate", faces={0: [1]})
        copied = list(editor.mesh.submeshes[1].source_vertex_map)
        assert sorted(copied) == [1, 2, 3]
        editor.finish()
        editor.open_pass()
        # Shared UVs only move: the record of every copied vertex stays what it was.
        editor.topology(action, faces={0: [0]}, params=params)
        editor.run("mesh_action", action="transform", params={"translate": [0.0, 0.0, 0.01]}, selection={
            "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": [1]})
        assert list(editor.mesh.submeshes[1].source_vertex_map) == copied
        first = len(editor.mesh.submeshes[0].vertices)
        data, _report = editor.finish()
        offsets = parse_mesh(data, editor.name).submeshes[0].source_vertex_offsets[first:]
        assert [data[offset + 20:offset + 40] for offset in offsets] == [records[index] for index in copied]
    finally:
        editor.close()


def _rigged(root, change=lambda source: source):
    bones = [Bone(index=index, name=f"Bone {index}", name_hash=0xA2000000 + index) for index in range(8)]
    source = _with_resolvable_bone_palette(change(FILES["stone.pac"]()), tuple(bone.name_hash for bone in bones))
    return _Editor("stone.pac", root, source, Skeleton(path="character/stone.pab", bones=bones, bone_count=8))


def _vertices(part, vertices):
    return {"vertices_by_submesh": {str(part): vertices}, "edges_by_submesh": {}, "faces_by_submesh": {},
            "source_indices": []}


def _weights(part):
    return [{bone: round(weight, 2) for bone, weight in zip(*row) if weight > 0.004}
            for row in zip(part.bone_indices, part.bone_weights)]


def test_weights_can_be_changed_after_vertices_were_added(tmp_path):
    editor = _rigged(tmp_path / "session")
    try:
        editor.topology("subdivide", faces={0: [0]})
        added = len(editor.mesh.submeshes[0].vertices) - 1
        editor.run("rig_select_bone", bone_index=5)
        editor.run("rig_set_weight", selection=_vertices(0, [0, added]), weight=0.4)
        painted = _weights(editor.mesh.submeshes[0])
        assert painted[0][5] == painted[added][5] == 0.4
        for command in ("undo", "undo", "redo", "redo"):
            editor.run(command)
        assert _weights(editor.mesh.submeshes[0]) == painted
        data, _report = editor.finish()
        written = _weights(parse_mesh(data, editor.name).submeshes[0])
        assert len(written) == len(painted)
        for before, after in zip(painted, written):
            assert before.keys() == after.keys() and all(abs(before[bone] - after[bone]) < 0.02 for bone in before)
    finally:
        editor.close()


def test_a_part_made_while_editing_takes_weights_and_gives_them_back(tmp_path):
    editor = _rigged(tmp_path / "session")
    try:
        editor.topology("duplicate", parts=[0])
        opened = _weights(editor.mesh.submeshes[1])
        editor.run("rig_select_bone", bone_index=5)
        editor.run("rig_set_weight", selection=_vertices(1, [2]), weight=0.4)
        painted = _weights(editor.mesh.submeshes[1])
        assert painted[2][5] == 0.4 and _weights(editor.mesh.submeshes[0]) == opened
        editor.run("rig_transfer_weights", selection=_vertices(1, [2]))
        assert _weights(editor.mesh.submeshes[1]) == opened
        editor.run("undo")
        data, _report = editor.finish()
        written = _weights(parse_mesh(data, editor.name).submeshes[0])
        assert len(written) == 2 * len(opened) and abs(written[len(opened) + 2][5] - 0.4) < 0.02
    finally:
        editor.close()


def test_a_cloth_part_with_added_vertices_keeps_its_weights(tmp_path):
    def with_cloth(source):
        offset = parse_mesh(source, "stone.pac").submeshes[0].source_vertex_offsets[0] + PAC_SKIN_GATE_OFFSET
        return source[:offset] + bytes([source[offset] & 0xC0]) + source[offset + 1:]

    editor = _rigged(tmp_path / "session", with_cloth)
    try:
        editor.run("rig_select_bone", bone_index=3)
        editor.run("rig_set_weight", selection=_vertices(0, [0]), weight=0.4)
        editor.topology("subdivide", faces={0: [0]})
        with pytest.raises(RustMeshValidationError, match="vertices of a cloth part were added or removed"):
            editor.run("rig_set_weight", selection=_vertices(0, [0]), weight=0.5)
    finally:
        editor.close()


def test_the_build_says_what_the_game_shows_from_far_away(editor):
    editor.topology("subdivide", faces={0: [0]})
    _data, report = editor.finish()
    note = far_model_note((report,), [f"object/{editor.name}"])
    if editor.name.endswith(".pac"):
        assert note.startswith("The game now uses the full model of target at every distance")
    elif editor.name.endswith(".pam"):
        assert ".pamlod file" in note
        assert not far_model_note((report,), ["object/stone.pam", "object/stone.pamlod"])
    else:
        assert not note


def test_long_part_names_still_match_after_blender_shortens_them():
    """Map models name parts by their path. Blender keeps 63 bytes of a name, so their returns
    could not be applied."""
    from cdmw.services.blender_bridge.topology import _part_indices

    names = [f"mesh_0{i}_/leveldata/rootlevel/sectorlevel/proxylod/sector_-33_-18_sub_3_30_{i}.dds" for i in range(3)]
    rows = [{"mesh": name, "name": name} for name in names]
    assert _part_indices([name[:63] for name in reversed(names)], rows) == [2, 1, 0]
    assert _part_indices(names, rows) == [0, 1, 2]
    same_start = [{"mesh": f"{'p' * 63}{i}"} for i in range(2)]
    assert _part_indices(["p" * 63, "p" * 63 + ".001"], same_start) is None


def test_a_part_made_while_editing_returns_from_blender_into_the_part_it_came_from(editor):
    from cdmw.services.blender_bridge.topology import source_targets

    count = len(editor.mesh.submeshes)
    editor.topology("duplicate", parts=(0,))
    keys = source_targets(editor.session, [{"part_index": index} for index in range(count + 1)])
    assert len(keys) == count + 1 and len(set(keys)) == count and keys[count] == keys[0] != ""
    # The copy may be sent without the part it was made from.
    assert source_targets(editor.session, [{"part_index": count}]) == [keys[0]]
