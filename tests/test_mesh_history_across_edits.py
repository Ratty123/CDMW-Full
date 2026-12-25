"""Undo and Redo walk through every kind of edit, in whatever order they were made."""

from __future__ import annotations

import hashlib
import json

import pytest

from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.services.mesh_rust_authoring import RUST_MESH_CANDIDATE
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request

pytestmark = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")


class _Edits:
    """Each letter is one edit: the core keeps some of them, the host keeps the others."""

    def __init__(self, root):
        _source, self.service, self.session = _open_exact_session(root, resolved_rig=True)
        self.requests = 0
        self.run("rig_select_bone", bone_index=7)

    def request(self, event):
        self.requests += 1
        return _request(self.session, event, self.requests)

    def run(self, command, **arguments):
        request = self.request("command_request")
        request.update(command=command, arguments=arguments)
        return self.session.run_command(request)

    @property
    def mesh(self):
        return self.session.shadow_service.working_mesh(self.session.shadow_session_id, clone=False)

    def state(self):
        return [(list(part.vertices), list(part.uvs), list(part.faces), list(part.bone_weights),
                 [index for index, pin in enumerate(getattr(part, "cloth_pin", ()) or ()) if pin])
                for part in self.mesh.submeshes]

    def make(self, letter, step):
        selection = {"vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": []}
        vertices = {**selection, "vertices_by_submesh": {"0": [0]}}
        if letter == "u":
            self.run("mesh_action", action="uv_transform", params={"offset": [0.05, 0.0]}, selection=vertices)
        elif letter == "s":
            self.run("topology", action="subdivide", params={}, selection={**selection, "faces_by_submesh": {"0": [0]}})
        elif letter == "d":
            self.run("topology", action="duplicate", params={}, selection={**selection, "source_indices": [0]})
        elif letter == "e":
            last = len(self.mesh.submeshes) - 1
            self.run("topology", action="delete", params={}, selection={**selection, "source_indices": [last]})
        elif letter == "w":
            self.run("rig_set_weight", weight=0.1 * (step + 1), selection=vertices)
        elif letter == "p":
            self.run("cloth_pin_set", value=True, selection={**selection, "vertices_by_submesh": {"0": [step]}})
        elif letter == "g":
            self.drag(0.01 * (step + 1))
        elif letter == "o":
            self.session.shadow_service.set_object_transform(
                self.session.shadow_session_id, location=(0.1 * (step + 1), 0.0, 0.0))
        else:
            raise AssertionError(letter)

    def drag(self, distance):
        """Move the first vertex of the last part with faces, the way a gizmo or brush drag arrives."""
        rows = [{"positions": [list(row) for row in part.vertices], "normals": [list(row) for row in part.normals],
                 "uvs": [list(row) for row in part.uvs], "indices": [corner for face in part.faces for corner in face]}
                for part in self.mesh.submeshes]
        part = max(index for index, row in enumerate(rows) if row["indices"])
        rows[part]["positions"][0][0] += distance
        selection = {"vertices_by_submesh": {str(part): [0]}, "edges_by_submesh": {}, "faces_by_submesh": {},
                     "source_indices": []}
        data = json.dumps({"schema": RUST_MESH_CANDIDATE, "session_id": self.session.session_id, "submeshes": rows,
                           "selection": selection}, separators=(",", ":"), sort_keys=True).encode()
        request = self.request("transaction_request")
        name = f"candidate-{request['request_id']}-test.json"
        (self.session.root / name).write_bytes(data)
        request["candidate"] = {
            "path": name, "data_type": "mesh_candidate_json", "count": len(rows), "byte_length": len(data),
            "sha256": hashlib.sha256(data).hexdigest().upper(), "content_type": "application/json"}
        request["label"] = "Move"
        self.session.apply_candidate(request)


@pytest.fixture
def edits(tmp_path):
    opened = _Edits(tmp_path / "session")
    yield opened
    if not opened.session.closed:
        opened.session.cancel()


@pytest.mark.parametrize("order", [
    "uwu", "wu", "uw", "uuwwuu", "uwuwu",  # weights between commands the core keeps
    "ugu", "sg", "sugu", "gug", "dg",  # a drag after commands
    "upu", "sps", "wgwspg",
    "uou", "souo",  # the whole model moved
    "dep", "depdu", "deg",  # a part made and emptied again keeps its place
])
def test_every_step_can_be_undone_and_redone(edits, order):
    states = [edits.state()]
    for step, letter in enumerate(order):
        edits.make(letter, step)
        states.append(edits.state())
        assert states[-1] != states[-2]
    for expected in reversed(states[:-1]):
        edits.run("undo")
        assert edits.state() == expected
    for expected in states[1:]:
        edits.run("redo")
        assert edits.state() == expected


def test_a_new_edit_after_undoing_past_a_weight_edit_replaces_the_undone_steps(edits):
    states = [edits.state()]
    for step, letter in enumerate("uwu"):
        edits.make(letter, step)
        states.append(edits.state())
    edits.run("undo")
    edits.run("undo")
    assert edits.state() == states[1]
    edits.make("s", 5)
    subdivided = edits.state()
    edits.run("undo")
    assert edits.state() == states[1]
    edits.run("redo")
    assert edits.state() == subdivided
    edits.run("undo")
    edits.run("undo")
    assert edits.state() == states[0]


@pytest.mark.parametrize("action", ["compact_orphans", "delete_loose_vertices", "remove_doubles"])
def test_a_command_that_found_nothing_to_do_leaves_no_undo_step(edits, action):
    edits.make("u", 0)
    before = edits.state()
    steps = len(edits.session.shadow_service._session(edits.session.shadow_session_id).undo_stack)
    edits.run("mesh_action", action=action, params={},
              selection={"vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": [0]})
    assert edits.state() == before
    assert len(edits.session.shadow_service._session(edits.session.shadow_session_id).undo_stack) == steps


def test_finish_reads_the_model_after_a_command_that_found_nothing_to_do(edits):
    """The core counts its edits from the last time it opened the mesh, not from the first edit."""
    edits.make("w", 0)
    edits.run("mesh_action", action="compact_orphans", params={},
              selection={"vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}, "source_indices": [0]})
    snapshot = edits.session.shadow_service.capture_export_snapshot(edits.session.shadow_session_id)
    assert snapshot.mesh.submeshes[0].vertices == edits.mesh.submeshes[0].vertices
