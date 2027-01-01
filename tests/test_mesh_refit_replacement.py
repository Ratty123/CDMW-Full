"""Load Body after Continue Editing a PAC whose own output uses Replacement."""

from contextlib import ExitStack
from dataclasses import replace
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, REPLACEMENT_POLICY, ReplacementFile
from cdmw.services.mesh_archive_refit import archive_refit_snapshots, load_archive_refit_context, save_archive_refit_context
from cdmw.services.mesh_draft_relocation import rebase_restored_archive_locations
from cdmw.services.mesh_refit_body_sources import REFERENCE_NOTE_PREFIX
from cdmw.services.mesh_replacement_import import (
    archive_location, commit_replacement, compose_import, initial_replacement_state, mesh_with_part_ids,
    prepare_import, set_part_inclusion,
)
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_service import MeshService
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests.test_mesh_archive_refit import _entry
from tests.test_mesh_editor_replacement import editor
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring_exact_output import _request, _rig_command


def _open(stack, entry, data, draft=None):
    service = MeshService()
    mesh = service.load_mesh_bytes(data, entry.path, run_roundtrip=True)
    if draft:
        mesh._cdmw_mesh_layer_project_path = str(draft)
    sid = service.open_edit_session(mesh, mode="edit").session_id
    stack.callback(service.close_edit_session, sid, force_without_saving=True)
    return service, sid


@pytest.mark.parametrize("local_body", [False, True])
def test_load_body_on_resumed_replacement_preserves_output_and_draft(tmp_path, local_body):
    source = _pac_fixture(skinned=True)
    outfit = _entry(tmp_path, "outfit.pac", source)
    body = _entry(tmp_path, "body.pac", source, group="game/body")
    if local_body:
        body = replace(body, prepared_note=REFERENCE_NOTE_PREFIX + "local", reference_only=True)
    draft = tmp_path / "draft" / "mesh_layers.json"
    companion = ReplacementFile("character/modelproperty/outfit.pac_xml", b"<owned/>")
    with ExitStack() as stack:
        author, sid = _open(stack, outfit, source)
        snapshot = author.capture_export_snapshot(sid)
        state = replace(initial_replacement_state(snapshot, outfit), companion_files=(companion,))
        if local_body:
            target = state.parts[0].part_id
            obj = tmp_path / "garment.obj"
            obj.write_text("o shirt\nv 0 0 0.01\nv 1 0 0.01\nv 0 1 0.01\nf 1 2 3\n")
            pending = prepare_import(snapshot, obj, target_part_ids=(target,))
            candidate, imported = compose_import(pending, (target,))
            state = replace(imported, companion_files=(companion,), target_location=archive_location(outfit))
            assert len(candidate.submeshes[0].vertices) != len(snapshot.mesh.submeshes[0].vertices)
        else:
            candidate = mesh_with_part_ids(snapshot, state)
            candidate.submeshes[0].vertices[0] = (0.25, 0.0, 0.0)
        commit_replacement(author, snapshot, candidate, state, label="Replace outfit")
        author._session(sid).mesh_layer_project_path = draft
        author.retry_mesh_layer_autosave(sid)

    with ExitStack() as stack:
        service, sid = _open(stack, outfit, source, draft)
        assert service.session_view(sid).output_policy == REPLACEMENT_POLICY
        session = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "editor", process_generation=1)
        stack.callback(session.cancel)
        incoming, other = _open(stack, body, source)
        args = {"role": "body", "_primary_entry": outfit, "_archive_entry": body,
                "_archive_snapshot": incoming.capture_export_snapshot(other)}
        with pytest.raises(ValueError, match="needs Exact Game Asset"):
            _rig_command(session, 1, "refit_choose_archive", {**args, "role": "armor"})
        with pytest.raises(ValueError, match="target no longer matches"):
            _rig_command(session, 1, "refit_choose_archive", {**args, "_primary_entry": replace(outfit, offset=123)})
        assert session.shadow_service.session_view(session.shadow_session_id).output_policy == REPLACEMENT_POLICY
        loaded = _rig_command(session, 2, "refit_choose_archive", args)
        assert loaded["state"]["morph_refit"]["driver_submesh_indices"] == [1]
        assert _rig_command(session, 3, "undo", {})["state"]["output_policy"] == REPLACEMENT_POLICY
        assert _rig_command(session, 4, "redo", {})["state"]["output_policy"] == "exact_game_asset"
        _rig_command(session, 5, "refit_bind", {"submesh_indices": [0]})
        _rig_command(session, 6, "refit_fit_to_body", {})
        _rig_command(session, 7, "morph_bake", {})
        session.finish(_request(session, "finish_request", 8))
        primary, reference = archive_refit_snapshots(service.capture_export_snapshot(sid))
        assert primary[1].replacement_state == state
        assert reference[1].replacement_state is None
        fitted = service.rebuild_result_from_snapshot(primary[1])[0]
        assert fitted.companion_files == (companion,)
        service.retry_mesh_layer_autosave(sid)

    with ExitStack() as stack:
        reopened, sid = _open(stack, outfit, source, draft)
        saved = archive_refit_snapshots(reopened.capture_export_snapshot(sid))
        assert saved[0][1].replacement_state == state
        errors, done = [], []
        worker = MeshDirectOutputWorker(1, reopened, sid, outfit, kind="loose_mod",
                                        output_path=tmp_path / "mod", manager_profile="dmm")
        worker.error.connect(lambda _id, message: errors.append(message))
        worker.completed.connect(lambda _id, result: done.append(result))
        worker.run()
        assert not errors and done
        assert (tmp_path / "mod" / outfit.path).read_bytes() == fitted.data
        assert (tmp_path / "mod" / companion.path).read_bytes() == companion.data
        assert not (tmp_path / "mod" / body.path).exists()
        assert outfit.paz_file.read_bytes() == source
        moved = replace(outfit, offset=123)
        assert rebase_restored_archive_locations(reopened, sid, moved)
        restored = reopened.capture_export_snapshot(sid)
        assert archive_refit_snapshots(restored)[0][1].replacement_state.target_location == archive_location(moved)
        setattr(restored.mesh.submeshes[0], PART_ID_ATTRIBUTE, "wrong")
        with pytest.raises(ValueError, match="identities changed"):
            archive_refit_snapshots(restored)


def test_body_load_keeps_garment_exclusions_and_rejects_lost_settings(editor, tmp_path):
    service, sid = editor
    before = service.capture_export_snapshot(sid)
    outfit = _entry(tmp_path, "replacement.pac", before.original_data)
    body = _entry(tmp_path, "body.pac", _pac_fixture(skinned=True), group="game/body")
    key = initial_replacement_state(before, outfit).parts[1].part_id
    set_part_inclusion(service, before, [key], False, entry=outfit)
    with ExitStack() as stack:
        session = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "editor", process_generation=1)
        stack.callback(session.cancel)
        incoming, other = _open(stack, body, body.paz_file.read_bytes())
        loaded = _rig_command(session, 1, "refit_choose_archive", {
            "role": "body", "_primary_entry": outfit, "_archive_entry": body,
            "_archive_snapshot": incoming.capture_export_snapshot(other)})
        shadow = session.shadow_service
        target = shadow._session(session.shadow_session_id)
        assert shadow._refit_output_exclusions_locked(target, (0, 1)) == [{"submesh_index": 1, "all": True}]
        assert [p["included"] for p in loaded["state"]["replacement"]["parts"]] == [True, False, True]
        payload = save_archive_refit_context(target.archive_refit_context, tmp_path, None)
        assert payload["format"] == "cdmw_archive_refit_v3"
        del payload["garment_replacement"]
        with pytest.raises(ValueError, match="missing its garment"):
            load_archive_refit_context(payload, tmp_path, restored_mesh=target.working_mesh)
