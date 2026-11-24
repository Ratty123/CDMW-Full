"""A worn item set opened together takes a body, fits every piece and ports them together."""

from __future__ import annotations

import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.cross_body import CROSS_BODY_KEY, CrossBodySettings
from cdmw.services.mesh_asset_context import PART_ATTRIBUTE, item_set_bindings
from cdmw.services.mesh_refit_body_sources import local_body_candidate, stage_refit_body
from cdmw.services.mesh_service import MeshService
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session, _request, _rig_command

BODY = "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac"
PHM, PHW = "character/model/1_pc/1_phm", "character/model/1_pc/2_phw"


@pytest.fixture
def worn_set(tmp_path):
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext
    from tests.test_mesh_rust_authoring import _prepared_dds_entry

    source, authority, initial = _open_exact_session(tmp_path / "initial", resolved_rig=True)
    initial.cancel()
    key = initial.authoritative_session_id
    first = authority.capture_export_snapshot(key)
    entries = [_prepared_dds_entry(tmp_path, name, source) for name in (first.mesh.path, "lower.pac")]
    contexts = tuple(ArchiveWorkflowDependencyContext(entry, (entry,), {entry.path: entry}, {entry.basename: (entry,)}, True)
                     for entry in entries)
    second = replace(first, mesh=copy.deepcopy(first.mesh), base_mesh=copy.deepcopy(first.base_mesh))
    second.mesh.path = second.base_mesh.path = "lower.pac"
    from cdmw.workers import mesh_archive_refit_worker

    original = mesh_archive_refit_worker.prepare_archive_refit_source
    mesh_archive_refit_worker.prepare_archive_refit_source = lambda args, stop_event: {"_archive_snapshot": second}
    controller = SimpleNamespace(mesh_service=authority, active_session_id=key)
    editor = None
    try:
        editor = RustMeshAuthoringSession.create(controller, tmp_path / "set", process_generation=2,
                                                 item_set_contexts=contexts, edit_item_set=True)
    finally:
        mesh_archive_refit_worker.prepare_archive_refit_source = original
    file = tmp_path / "local" / "body.pac"
    file.parent.mkdir(parents=True)
    file.write_bytes(source)
    staged = stage_refit_body(local_body_candidate(file, BODY), tmp_path / "staging")
    other = MeshService()
    mesh = other.load_mesh_bytes(source, BODY, run_roundtrip=True)
    other_id = other.open_edit_session(mesh, mode="edit").session_id
    try:
        body = other.capture_export_snapshot(other_id)
    finally:
        other.close_edit_session(other_id, force_without_saving=True)
    try:
        yield SimpleNamespace(source=source, authority=authority, editor=editor, entries=entries, staged=staged,
                              body=body, key=key)
    finally:
        editor.cancel()
        authority.close_edit_session(key, force_without_saving=True)


def _load_body(worn_set, request_id=10, **extra):
    return _rig_command(worn_set.editor, request_id, "refit_choose_archive", {
        "role": "body", "_primary_entry": worn_set.entries[0], "_archive_entry": worn_set.staged.entry,
        "_archive_snapshot": worn_set.body, **extra})


def _shadow(worn_set):
    return worn_set.editor.shadow_service._session(worn_set.editor.shadow_session_id)


def test_a_worn_set_takes_a_body_as_a_reference_asset(worn_set):
    from cdmw.services.mesh_archive_refit import archive_refit_body_assets
    from cdmw.services.mesh_item_set_editing import item_set_omitted_assets

    loaded = _load_body(worn_set)
    session = _shadow(worn_set)
    context = session.archive_refit_context
    assert context.workflow == "item_set" and [asset.role for asset in context.assets][-1] == "body"
    bindings = item_set_bindings(session.working_mesh, context)
    body = context.assets[-1]
    assert len(bindings[body.asset_id]) == len(worn_set.body.mesh.submeshes)
    assert archive_refit_body_assets(context, None) == (body,)
    assert loaded["state"]["morph_refit"]["driver_submesh_indices"] == list(bindings[body.asset_id])
    snapshot = worn_set.editor.shadow_service.capture_export_snapshot(worn_set.editor.shadow_session_id)
    assert body.entry.identity in item_set_omitted_assets(snapshot)
    with pytest.raises(Exception, match="already has a body"):
        _load_body(worn_set, 11)


def test_armour_still_needs_one_piece_open(worn_set):
    with pytest.raises(Exception, match="Open one piece separately"):
        _rig_command(worn_set.editor, 12, "refit_choose_archive", {
            "role": "armor", "_primary_entry": worn_set.entries[0], "_archive_entry": worn_set.staged.entry,
            "_archive_snapshot": worn_set.body})


def _fit_and_finish(worn_set):
    _load_body(worn_set)
    session = _shadow(worn_set)
    bindings = item_set_bindings(session.working_mesh, session.archive_refit_context)
    pieces = [index for asset in session.archive_refit_context.assets if asset.role != "body"
              for index in bindings[asset.asset_id]]
    _rig_command(worn_set.editor, 20, "refit_bind", {"submesh_indices": pieces})
    _rig_command(worn_set.editor, 21, "refit_fit_to_body", {"reference_body": False})
    _rig_command(worn_set.editor, 22, "morph_bake", {})
    worn_set.editor.finish(_request(worn_set.editor, "finish_request", 23))
    return pieces


def _build(worn_set, tmp_path, monkeypatch, **options):
    requests, errors, completed = [], [], []
    worker = MeshDirectOutputWorker(1, worn_set.authority, worn_set.key, worn_set.entries[0], kind="loose_mod",
                                    output_path=tmp_path / "mod", include_refit_body=True, **options)

    def publish(rows, metadata, report, **_kwargs):
        from cdmw.workers.mesh_editor_workers import MeshDirectOutputResult

        requests.extend(rows)
        return MeshDirectOutputResult(kind="loose_mod", output_path=tmp_path / "mod", rebuild_report=report)

    monkeypatch.setattr(worker, "_write_loose_mod", publish)
    worker.error.connect(lambda _id, message: errors.append(message))
    worker.completed.connect(lambda _id, result: completed.append(result))
    worker.run()
    return requests, errors, completed


def test_every_piece_is_fitted_and_built_but_never_the_body(worn_set, tmp_path, monkeypatch):
    pieces = _fit_and_finish(worn_set)
    assert len(pieces) == 2
    requests, errors, completed = _build(worn_set, tmp_path, monkeypatch)
    assert not errors and completed, errors
    paths = {request.entry.path for request in requests}
    assert BODY not in paths and paths <= {worn_set.entries[0].path, "lower.pac"} and paths


def test_a_ported_set_retargets_every_piece_together(worn_set, tmp_path, monkeypatch):
    import cdmw.services.mesh_refit_cross_body as port

    _fit_and_finish(worn_set)
    session = worn_set.authority._session(worn_set.key)
    session.archive_refit_context = session.archive_refit_context.with_refit_extension(
        CROSS_BODY_KEY, CrossBodySettings(PHM, PHW).to_dict())
    seen = []

    def retarget(snapshot, morph, settings, requests, *, stop_event=None):
        seen.extend(request.entry.path for request in requests)
        return list(requests), port.CrossBodyBuildReport(notes=["ported"])

    monkeypatch.setattr(port, "retarget_outfit_for_build", retarget)
    requests, errors, completed = _build(worn_set, tmp_path, monkeypatch)
    assert not errors and completed, errors
    assert BODY not in seen and set(seen) == {request.entry.path for request in requests}
    assert "ported" in completed[0].notes


def test_the_port_step_skips_the_set_body_and_checks_each_piece(worn_set, monkeypatch):
    """The real Build Mod step over a set: both pieces are checked against the target skeleton."""
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    import cdmw.services.mesh_refit_cross_body as port
    import cdmw.services.mesh_refit_reference_lookup as lookup
    import cdmw.services.mesh_service_morph_jiggle as jiggle

    _load_body(worn_set)
    context = _shadow(worn_set).archive_refit_context
    bones = SimpleNamespace(bones=[SimpleNamespace(name="Root", parent_index=-1, name_hash=-1),
                                   SimpleNamespace(name="Bip01 Head", parent_index=0, name_hash=-1)])
    monkeypatch.setattr(lookup, "_dependencies", lambda context: object())
    monkeypatch.setattr(lookup, "_skeleton", lambda asset, deps, read: SimpleNamespace(skeleton=bones, path="x"))
    monkeypatch.setattr(jiggle, "palette_names", lambda data, sk: ("", "", "", "Bip01 Head", "", "", "", "Root"))
    requests = [ArchivePatchRequest(asset.entry, worn_set.source) for asset in context.assets]
    result, report = port.retarget_outfit_for_build(SimpleNamespace(archive_refit_context=context), None,
                                                     CrossBodySettings(PHM, PHW), requests)
    assert set(report.record()["outfits"]) == {worn_set.entries[0].path, "lower.pac"}
    assert [r.payload_data for r in result] == [worn_set.source] * 3  # valid palettes stay byte for byte


def test_a_set_draft_keeps_its_body_and_port(worn_set, tmp_path):
    from cdmw.services.mesh_archive_refit import load_archive_refit_context, save_archive_refit_context
    from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

    _load_body(worn_set, _cross_body=CrossBodySettings(PHM, PHW).to_dict())
    context = _shadow(worn_set).archive_refit_context
    payload = save_archive_refit_context(context, tmp_path / "draft", None)
    reopened = load_archive_refit_context(payload, tmp_path / "draft")
    assert reopened.workflow == "item_set" and [a.role for a in reopened.assets] == [a.role for a in context.assets]
    assert is_reference_body_entry(reopened.assets[-1].entry)
    assert reopened.refit_extension(CROSS_BODY_KEY) == CrossBodySettings(PHM, PHW).to_dict()
