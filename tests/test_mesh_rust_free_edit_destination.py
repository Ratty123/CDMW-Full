"""Imported New Item meshes can reach Free Edit destination selection."""

import json
import threading
from types import SimpleNamespace

import pytest

from cdmw.modding.scene_importer import import_scene_mesh
from cdmw.services.mesh_rust_authoring import (
    RustMeshAuthoringSession,
    RustMeshValidationError,
    read_owned_payload_reference,
)
from cdmw.services.mesh_service import MeshService
from cdmw.workers.new_item_mesh_session import prepare_new_item_mesh_session
from tests.test_mesh_rust_authoring import _candidate_reference, _request
from tests.test_scene_importer_gltf import _triangle_payload, _write_glb


@pytest.mark.parametrize("source_format", ("obj", "glb"))
def test_imported_free_edit_can_open_choose_destination_edit_and_finish(tmp_path, source_format):
    source = tmp_path / f"imported.{source_format}"
    if source_format == "glb":
        data, document = _triangle_payload()
        _write_glb(source, document, data)
    else:
        source.write_text(
            "o imported\nv 0 0 0\nv 1 0 0\nv 0 1 0\n"
            "vt 0 0\nvt 1 0\nvt 0 1\nvn 0 0 1\n"
            "usemtl Imported\nf 1/1/1 2/2/1 3/3/1\n"
        )
    source_bytes = source.read_bytes()
    # A file opened directly in Mesh Editor: Free Edit needs a chosen folder first.
    # (Create New Item names its own folder; see test_new_item_cloth_paint.)
    service = MeshService()
    view = service.open_edit_session(import_scene_mesh(source), session_id="new-item-imported", mode="edit")
    prepared = SimpleNamespace(
        service=service, view=view,
        cleanup=lambda: service.close_edit_session(view.session_id, force_without_saving=True))
    host = None
    destination = tmp_path / "free-edit-output"
    try:
        assert prepared.view.output_policy == "free_edit_rebuild"
        assert not prepared.view.output_destination_ready
        host = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=prepared.service, active_session_id=prepared.view.session_id),
            tmp_path / "host", process_generation=1,
        )
        initial = host.state_payload()
        assert initial["handoff_target"] == ""
        assert initial["output_policy"] == "free_edit_rebuild"
        assert initial["output_destination"] == ""
        assert not initial["output_destination_ready"]
        assert not initial["authoring_enabled"]
        assert "Choose a folder for Free Edit" in initial["output_policy_reason"]
        manifest = json.loads(host.manifest_path.read_text(encoding="utf-8"))
        document = read_owned_payload_reference(host.root, manifest["document"])
        assert document["format"] == "preview"
        assert host.shadow_service.working_mesh(host.shadow_session_id).format == source_format

        for request_id, action in enumerate(("topology", "export_free_edit"), start=1):
            request = _request(host, "command_request", request_id)
            request.update(command=action, arguments={"action": "extrude"} if action == "topology" else {})
            with pytest.raises(RustMeshValidationError, match="Choose a folder for Free Edit"):
                host.run_command(request)
        with pytest.raises(RustMeshValidationError, match="Choose a folder for Free Edit"):
            host.finish(_request(host, "finish_request", 3))
        assert not destination.exists()

        configure = _request(host, "command_request", 4)
        configure.update(command="configure_output_policy", arguments={
            "policy": "free_edit_rebuild", "destination": str(destination),
        })
        configured = host.run_command(configure)["state"]
        assert configured["output_destination_ready"]
        assert configured["authoring_enabled"]
        assert not destination.exists()
        exact = _request(host, "command_request", 5)
        exact.update(command="configure_output_policy", arguments={"policy": "exact_game_asset"})
        with pytest.raises(ValueError):
            host.run_command(exact)

        edit = _request(host, "transaction_request", 6)
        edit["candidate"] = _candidate_reference(host, request_id=6, first_x=0.25)
        edit["label"] = "Move imported vertex"
        host.apply_candidate(edit)
        finished = host.finish(_request(host, "finish_request", 7))
        assert finished["status"] == "accepted"
        result = prepared.service.working_mesh(prepared.view.session_id, clone=True)
        assert result.submeshes[0].vertices[0] == (0.25, 0.0, 0.0)
        assert result.format == source_format
        assert not destination.exists()
        assert source.read_bytes() == source_bytes
    finally:
        if host is not None:
            host.cancel()
        prepared.cleanup()


@pytest.mark.parametrize("source_format", ("obj", "glb"))
def test_a_model_file_opens_directly_in_the_editor(tmp_path, source_format):
    # mesh_open_file offers these formats; loading one said "Unsupported mesh file type".
    from cdmw.workers.mesh_editor_aux_workers import MeshFileSessionLoadWorker

    source = tmp_path / f"imported.{source_format}"
    if source_format == "glb":
        data, document = _triangle_payload()
        _write_glb(source, document, data)
    else:
        source.write_text("o imported\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    loaded, errors = [], []
    worker = MeshFileSessionLoadWorker(1, source, run_roundtrip=False)
    worker.loaded.connect(lambda _id, service, view, mesh: loaded.append((service, view, mesh)))
    worker.error.connect(lambda _id, message: errors.append(message))
    worker.run()
    assert not errors
    (service, view, mesh), = loaded
    try:
        assert view.output_policy == "free_edit_rebuild"
        assert mesh.format == source_format and len(mesh.submeshes[0].faces) == 1
    finally:
        service.close_edit_session(view.session_id, force_without_saving=True)


def test_an_exported_package_does_not_stop_editing_finish_or_the_next_opening(tmp_path):
    # The package took the chosen folder, and then every edit, Finish and the next opening
    # were refused with "Choose a folder for Free Edit first" until one was chosen again.
    source = tmp_path / "imported.obj"
    source.write_text("o imported\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nvn 0 0 1\n"
                      "usemtl Imported\nf 1/1/1 2/2/1 3/3/1\n")
    service = MeshService()
    view = service.open_edit_session(import_scene_mesh(source), session_id="free-edit-again", mode="edit")
    controller = SimpleNamespace(mesh_service=service, active_session_id=view.session_id)
    chosen = tmp_path / "cdmw-rust-free-edit"

    def command(host, number, name, **arguments):
        request = _request(host, "command_request", number)
        request.update(command=name, arguments=arguments)
        return host.run_command(request)["state"]

    host = None
    try:
        host = RustMeshAuthoringSession.create(controller, tmp_path / "host", process_generation=1)
        command(host, 1, "configure_output_policy", policy="free_edit_rebuild", destination=str(chosen))
        state = command(host, 2, "export_free_edit")
        assert chosen.is_dir() and state["authoring_enabled"] and state["output_destination_ready"]
        assert state["output_destination"] == str(tmp_path / "cdmw-rust-free-edit_2")
        # Choosing the same parent folder again asks for the same name.
        state = command(host, 3, "configure_output_policy", policy="free_edit_rebuild", destination=str(chosen))
        assert state["output_destination"] == str(tmp_path / "cdmw-rust-free-edit_2")
        edit = _request(host, "transaction_request", 4)
        edit["candidate"] = _candidate_reference(host, request_id=4, first_x=0.25)
        host.apply_candidate(edit)
        assert host.finish(_request(host, "finish_request", 5))["status"] == "accepted"
        host.cancel()
        # The accepted page exports too, and Resume opens the editor after it.
        written = service.export_free_edit_output(view.session_id)
        assert written.output_dir.name == "cdmw-rust-free-edit_2"
        host = RustMeshAuthoringSession.create(controller, tmp_path / "again", process_generation=2)
        assert host.state_payload()["output_destination"] == str(tmp_path / "cdmw-rust-free-edit_3")
        # A package written by an editor that closes without Finish leaves the next one able to open.
        command(host, 1, "export_free_edit")
        host.cancel()
        host = RustMeshAuthoringSession.create(controller, tmp_path / "third", process_generation=3)
        assert host.state_payload()["output_destination"] == str(tmp_path / "cdmw-rust-free-edit_4")
    finally:
        if host is not None:
            host.cancel()
        service.close_edit_session(view.session_id, force_without_saving=True)


def test_create_new_item_session_is_authorable_through_the_editor_host(tmp_path):
    source = tmp_path / "imported.obj"
    source.write_text("o imported\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    prepared = prepare_new_item_mesh_session(import_scene_mesh(source), "new-item-unlocked", threading.Event())
    host = None
    try:
        host = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=prepared.service, active_session_id=prepared.view.session_id),
            tmp_path / "host", process_generation=1,
        )
        state = host.state_payload()
        assert state["output_policy"] == "free_edit_rebuild" and state["authoring_enabled"]
        assert state["cloth_paint"]["supported"]
        # Mesh Editor names Finish after the way back and hides Free Edit's output folder.
        assert state["handoff_target"] == "new_item"
    finally:
        if host is not None:
            host.cancel()
        prepared.cleanup()
