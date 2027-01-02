"""Free Edit writes the editor's own mesh, whatever mix of edits made it."""

import hashlib
import json
import threading
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.export_validation import validate_mesh_export
from cdmw.modding.mesh_native_core import find_native_mesh_core_binary
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh, parse_pac
from cdmw.modding.scene_importer import import_scene_mesh, import_scene_mesh_with_report
from cdmw.services.mesh_rust_authoring import RUST_MESH_CANDIDATE, RustMeshAuthoringSession, RustMeshValidationError
from cdmw.services.mesh_service import MeshService
from cdmw.ui.new_item.model_import import prepare_model_import_mesh_edit
from cdmw.workers.new_item_mesh_session import prepare_new_item_mesh_session
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring import _request

pytestmark = pytest.mark.skipif(find_native_mesh_core_binary() is None, reason="needs the native mesh core")
FACE = {"faces_by_submesh": {"0": [0]}, "vertices_by_submesh": {}, "edges_by_submesh": {}, "source_indices": []}
PART = {"faces_by_submesh": {}, "vertices_by_submesh": {}, "edges_by_submesh": {}, "source_indices": [0]}


class _Editor:
    def __init__(self, tmp_path, mesh=None, data=None, *, service=None, key=""):
        self.service = service or MeshService()
        if data:
            mesh._cdmw_original_data = data
        self.key = key or self.service.open_edit_session(mesh, session_id="free", mode="edit").session_id
        self.host = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=self.service, active_session_id=self.key), tmp_path / "host",
            process_generation=1)
        self.count = 0
        if not key:
            self.run("configure_output_policy", policy="free_edit_rebuild", destination=str(tmp_path / "package"))

    def request(self, event):
        self.count += 1
        return _request(self.host, event, self.count)

    def run(self, command, **arguments):
        request = self.request("command_request")
        request.update(command=command, arguments=arguments)
        return self.host.run_command(request)

    def stroke(self):
        """Grab moves one vertex of the first part, sent the way the editor sends a gesture."""
        mesh = self.mesh
        rows = [{"vertex_indices": [], "positions": [], "normals": [], "uvs": [], "indices": []}
                for _part in mesh.submeshes]
        x, y, z = mesh.submeshes[0].vertices[0]
        rows[0].update(vertex_indices=[0], positions=[[x + 0.1, y, z]])
        data = json.dumps({"schema": RUST_MESH_CANDIDATE, "session_id": self.host.session_id,
                           "selection": PART, "submeshes": rows}).encode()
        request = self.request("transaction_request")
        name = f"candidate-{request['request_id']}-grab.json"
        (self.host.root / name).write_bytes(data)
        request.update(label="Grab", candidate={
            "path": name, "content_type": "application/json", "byte_length": len(data), "count": len(rows),
            "sha256": hashlib.sha256(data).hexdigest().upper(), "data_type": "mesh_candidate_json"})
        self.host.apply_candidate(request)

    @property
    def mesh(self):
        return self.host.shadow_service.working_mesh(self.host.shadow_session_id, clone=True)

    def finish(self):
        """Finish accepts the mesh on screen, and the package holds it."""
        edited = self.mesh
        self.host.finish(self.request("finish_request"))
        accepted = self.service.working_mesh(self.key, clone=True)
        assert _rows(accepted) == _rows(edited)
        written = import_scene_mesh(self.service.export_free_edit_output(self.key).obj_path)
        assert [len(part.faces) for part in written.submeshes] == [
            len(part.faces) for part in edited.submeshes if part.faces]
        return accepted

    def close(self):
        if not self.host.closed:
            self.host.cancel()
        self.service.close_edit_session(self.key, force_without_saving=True)


PLATE = ("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv 2 0 0\nv 2 1 0\n"
         "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\nvt 0.5 0\nvt 0.5 1\nvn 0 0 1\n")


def _rows(mesh):
    return [([tuple(row) for row in part.vertices], [tuple(row) for row in part.faces],
             [tuple(row) for row in part.uvs], [tuple(row) for row in part.bone_indices or ()])
            for part in mesh.submeshes]


def _edit(editor, steps):
    for step in steps:
        if step == "stroke":
            editor.stroke()
        elif step == "move":
            editor.run("mesh_action", action="transform", params={"translate": [0.0, 0.1, 0.0]}, selection=PART)
        elif step == "flip_uv":
            editor.run("mesh_action", action="uv_transform", params={"flip_u": True}, selection=PART)
        else:
            params = {"inset": {"amount": 0.2}, "extrude": {"offset": [0.0, 0.0, 0.1]}}.get(step, {})
            editor.run("topology", action=step, params=params, selection=FACE)


@pytest.mark.parametrize("steps", [
    ("stroke", "inset"), ("inset", "stroke"), ("move", "extrude"), ("stroke", "separate"), ("separate", "stroke"),
    ("stroke", "duplicate", "move"), ("delete", "stroke"), ("flip_uv", "stroke", "subdivide", "stroke"),
], ids="-".join)
def test_a_model_file_finishes_after_moves_and_new_geometry_in_any_order(tmp_path, steps):
    # Finish copied only the recorded edits onto the opened model: refused, or old and new geometry mixed.
    source = tmp_path / "model.obj"
    # No material: its slot takes the part's name.
    source.write_text(PLATE + "o plate\nf 1/1/1 2/2/1 3/3/1\nf 1/1/1 3/3/1 4/4/1\nf 2/2/1 5/5/1 6/6/1\nf 2/2/1 6/6/1 3/3/1\n")
    editor = _Editor(tmp_path, MeshService().load_mesh_file(source))
    try:
        _edit(editor, steps)
        editor.finish()
    finally:
        editor.close()


def test_a_part_left_without_faces_stays_out_of_the_package(tmp_path):
    source = tmp_path / "model.obj"
    source.write_text(PLATE + "o left\nf 1/1/1 2/2/1 3/3/1\no right\nf 2/2/1 5/5/1 6/6/1\n")
    editor = _Editor(tmp_path, MeshService().load_mesh_file(source))
    try:
        _edit(editor, ("delete",))
        assert [len(part.faces) for part in editor.finish().submeshes] == [0, 1]
    finally:
        editor.close()


def test_a_model_without_any_face_left_says_so(tmp_path):
    source = tmp_path / "model.obj"
    source.write_text(PLATE + "o plate\nf 1/1/1 2/2/1 3/3/1\n")
    editor = _Editor(tmp_path, MeshService().load_mesh_file(source))
    try:
        _edit(editor, ("delete",))
        with pytest.raises(RustMeshValidationError, match="has no geometry left. Undo the deletion"):
            editor.finish()
    finally:
        editor.close()


@pytest.mark.parametrize("steps", [("extrude",), ("inset",), ("split",), ("edge_split",), ("stroke", "inset")],
                         ids="-".join)
def test_a_skinned_game_part_finishes_in_free_edit_after_new_geometry(tmp_path, steps):
    # "Bone indices and weights must match the original asset": the package holds no weights.
    data = _pac_fixture(skinned=True)
    editor = _Editor(tmp_path, parse_pac(data, "owned.pac"), data)
    try:
        before = len(editor.mesh.submeshes[0].vertices)
        _edit(editor, steps)
        assert len(editor.finish().submeshes[0].vertices) > before
    finally:
        editor.close()


@pytest.mark.parametrize("steps", [("extrude",), ("inset", "stroke"), ("subdivide",), ("delete",)], ids="-".join)
def test_create_new_item_gets_complete_weights_and_no_empty_part(tmp_path, steps):
    # It edits under Free Edit too, but takes the accepted mesh itself, weights included.
    source = tmp_path / "model.obj"
    source.write_text(PLATE + "o left\nf 1/1/1 2/2/1 3/3/1\no right\nf 2/2/1 5/5/1 6/6/1\n")
    scene = import_scene_mesh_with_report(source)
    for part in scene.mesh.submeshes:
        part.bone_indices = [(index % 3, 3) for index in range(len(part.vertices))]
        part.bone_weights = [(0.25, 0.75)] * len(part.vertices)
    prepared = prepare_new_item_mesh_session(scene.mesh, "new-item", threading.Event())
    editor = _Editor(tmp_path, service=prepared.service, key=prepared.view.session_id)
    try:
        _edit(editor, steps)
        editor.host.finish(editor.request("finish_request"))
        accepted = editor.service.working_mesh(editor.key, clone=True)
        edited, *_rest = prepare_model_import_mesh_edit(accepted, scene=scene, model_path=source)
        assert [part.name for part in edited.mesh.submeshes] == (["right"] if steps == ("delete",) else ["left", "right"])
        for part in edited.mesh.submeshes:
            assert len(part.bone_indices) == len(part.bone_weights) == len(part.vertices) > 0
            assert all(sum(row) == pytest.approx(1.0) for row in part.bone_weights)
    finally:
        editor.close()


def test_free_edit_still_refuses_weights_that_do_not_add_up_on_new_geometry():
    def part(vertices, weight):
        return SubMesh(name="p", material="m", vertices=[(float(i), float(i * i), 0.0) for i in range(vertices)],
                       faces=[(i, i + 1, i + 2) for i in range(vertices - 2)], uvs=[(0.0, 0.0)] * vertices,
                       normals=[(0.0, 0.0, 1.0)] * vertices, bone_indices=[(0, 1)] * vertices,
                       bone_weights=[(0.5, weight)] * vertices, vertex_count=vertices, face_count=vertices - 2)

    def codes(opened, edited):
        report = validate_mesh_export(
            ParsedMesh(path="a.glb", format="glb", submeshes=[part(4, edited)]),
            original_mesh=ParsedMesh(path="a.glb", format="glb", submeshes=[part(3, opened)]),
            exact_output=False, new_file=True)
        return {issue.code for issue in report.issues if issue.severity == "blocker"}

    assert codes(0.5, 0.5) == set()
    assert codes(0.2, 0.2) == set()
    assert codes(0.5, 0.2) == {"unnormalized_bone_weights"}
