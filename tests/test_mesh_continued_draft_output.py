"""A draft that is continued, or picked up after a crash, builds the file it would have built before."""

from __future__ import annotations

import copy
import shutil
from types import SimpleNamespace

import pytest

from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_service import MeshService
from cdmw.services.mesh_service_native_clone import _copy_draft_validation_metadata
from tests.static_mesh_fixtures import two_part_pam
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring_exact_output import _request

FILES = {"stone.pac": lambda: _pac_fixture(skinned=True, protected_divergence=True), "stone.pam": two_part_pam}
needs_core = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")


class _Draft:
    """One file in the editor, with a draft folder beside it that a later editor can continue."""

    def __init__(self, name, project, root):
        self.source, self.project, self.root = FILES[name](), project, root
        self.service = MeshService()
        mesh = self.service.load_mesh_bytes(self.source, f"object/{name}", run_roundtrip=True)
        mesh._cdmw_mesh_asset_inferred_bone_count = 8
        mesh._cdmw_mesh_layer_project_path = str(project)
        self.key = self.service.open_edit_session(mesh, session_id="draft", mode="edit").session_id
        self.editor = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=self.service, active_session_id=self.key), root, process_generation=7)
        self.requests = 0

    def edit(self, action, part=0, faces=(0,)):
        self.requests += 1
        request = _request(self.editor, "command_request", self.requests)
        whole_part = action == "duplicate"
        request.update(command="topology", arguments={"action": action, "params": {}, "selection": {
            "vertices_by_submesh": {}, "edges_by_submesh": {},
            "faces_by_submesh": {} if whole_part else {str(part): list(faces)},
            "source_indices": [part] if whole_part else []}})
        self.editor.run_command(request)

    def finish(self):
        self.requests += 1
        self.editor.finish(_request(self.editor, "finish_request", self.requests))

    def built(self):
        result, _report = self.service.rebuild_result_from_snapshot(self.service.capture_export_snapshot(self.key))
        return result.data

    def close(self):
        if not self.editor.closed:
            self.editor.cancel()
        self.service.close_edit_session(self.key, force_without_saving=True)


@needs_core
@pytest.mark.parametrize("action", ["delete", "subdivide", "duplicate", "separate"])
@pytest.mark.parametrize("name", sorted(FILES))
def test_a_continued_draft_builds_the_same_file(tmp_path, name, action):
    project = tmp_path / "draft" / "mesh_layers.json"
    first = _Draft(name, project, tmp_path / "first")
    try:
        first.edit(action)
        first.finish()
        expected = first.built()
        assert expected != first.source
        first.service.retry_mesh_layer_autosave(first.key)
    finally:
        first.close()

    continued = _Draft(name, project, tmp_path / "continued")
    try:
        assert continued.built() == expected
        # It is still a draft that takes another edit.
        continued.edit("subdivide")
        continued.finish()
        assert continued.built() not in (expected, continued.source)
    finally:
        continued.close()


@needs_core
def test_unfinished_edits_picked_up_after_a_crash_build_the_same_file(tmp_path):
    project = tmp_path / "draft" / "mesh_layers.json"
    first = _Draft("stone.pac", project, tmp_path / "first")
    try:
        first.edit("subdivide")
        first.finish()
        first.service.retry_mesh_layer_autosave(first.key)
    finally:
        first.close()

    crashed = _Draft("stone.pac", project, tmp_path / "crashed")
    try:
        crashed.edit("subdivide", faces=(1,))
        editor = crashed.editor
        editor.shadow_service.retry_mesh_layer_autosave(editor.shadow_session_id)
        # The crash: the folder keeps what is in it now, whatever the editor does next.
        saved = tmp_path / "saved"
        shutil.copytree(project.parent, saved)
        crashed.finish()
        expected = crashed.built()
    finally:
        crashed.close()

    picked_up = _Draft("stone.pac", saved / project.name, tmp_path / "picked-up")
    try:
        assert picked_up.editor.recovered_edits_at > 0, picked_up.editor.recovery_problem
        picked_up.finish()
        assert picked_up.built() == expected
    finally:
        picked_up.close()


def _part(name, record, **attributes):
    part = SubMesh(name=name, vertices=[(0., 0., 0.)] * 3, faces=[(0, 1, 2)], source_descriptor_offset=record)
    for key, value in attributes.items():
        setattr(part, key, value)
    return part


def test_a_restored_draft_keeps_what_it_saved_about_its_parts():
    opened = ParsedMesh(submeshes=[
        _part("coat", 10, preview_texture_path="coat.dds", source_bone_palette=(1, 2)),
        _part("belt", 20, preview_texture_path="belt.dds", source_bone_palette=(3, 4)),
    ])
    # The coat was deleted; the belt was imported again with colours and other bones.
    colours = [(1., 0., 0., 1.)] * 3
    draft = ParsedMesh(submeshes=[_part("belt", 20, preview_texture_path="old.dds",
                                        vertex_colors=copy.copy(colours), source_bone_palette=(7, 8))])

    _copy_draft_validation_metadata(opened, draft)

    belt = draft.submeshes[0]
    assert belt.vertex_colors == colours and tuple(belt.source_bone_palette) == (7, 8)
    assert belt.preview_texture_path == "belt.dds"


@needs_core
def test_deleting_faces_in_an_editor_opened_again_deletes_the_chosen_ones(tmp_path):
    # The core took the lineage of the first delete for the list the faces were
    # chosen from, and deleted other faces than the ones that were selected.
    draft = _Draft("stone.pam", tmp_path / "draft" / "mesh_layers.json", tmp_path / "first")
    try:
        draft.edit("subdivide", faces=(0, 1))
        draft.edit("delete", faces=(0, 1))
        draft.finish()
        draft.editor = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=draft.service, active_session_id=draft.key), tmp_path / "again",
            process_generation=8)
        shadow = draft.editor.shadow_service, draft.editor.shadow_session_id

        def triangles():
            part = shadow[0].working_mesh(shadow[1], clone=True).submeshes[0]
            return [tuple(part.vertices[corner] for corner in face) for face in part.faces]

        before = triangles()
        draft.edit("delete", faces=(1, len(before) - 1))
        assert triangles() == [row for index, row in enumerate(before) if index not in (1, len(before) - 1)]
    finally:
        draft.close()


def test_the_parts_of_a_set_are_never_taken_for_those_of_its_first_file():
    opened = ParsedMesh(submeshes=[_part("coat", 10, preview_texture_path="coat.dds")])
    draft = ParsedMesh(submeshes=[
        _part("coat", 10, preview_texture_path="old.dds", _cdmw_mesh_asset_id="first"),
        _part("boots", 10, preview_texture_path="boots.dds", _cdmw_mesh_asset_id="second"),
    ])

    _copy_draft_validation_metadata(opened, draft)

    assert [part.preview_texture_path for part in draft.submeshes] == ["coat.dds", "boots.dds"]
