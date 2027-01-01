"""Saved Mesh Editor drafts and built mods: save, list, continue."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from cdmw.modding.mesh_parser import parse_pac
from cdmw.models import ArchiveEntry
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.mesh_archive_results import (
    EDITED_RESULT_NOTE,
    prepare_mesh_archive_result,
)
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_saved_work_service import (
    BUILT_MOD_DRAFT_MODE,
    KIND_BUILT_MOD,
    KIND_DRAFT,
    STATUS_GAME_UPDATED,
    STATUS_MATCHES,
    STATUS_MOD_MISSING,
    STATUS_ORIGINAL_UNKNOWN,
    STATUS_SOURCE_MISSING,
    MeshDraftRequest,
    add_built_mod_folder,
    ensure_session_draft_workspace,
    list_saved_work,
    plan_session_draft,
    prepare_saved_work_launch,
    read_draft_manifest,
    register_built_mod,
    saved_work_status,
)
from cdmw.ui.archive_browser.workflow_dependencies import (
    ArchiveWorkflowDependencyContext,
)
from cdmw.ui.mesh_editor.saved_work_bridge import MeshEditorSavedWorkBridgeMixin
from cdmw.ui.mesh_editor.saved_work_launch import (
    next_pass_draft_request,
    overlay_dependency_context,
)
from cdmw.workers.mesh_editor_aux_workers import MeshArchiveSessionLoadWorker
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests.test_mesh_editor_pab_resolution import _pab
from tests.test_mesh_pac_topology_serializer import _pac_fixture
from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette
from tests.test_mesh_rust_authoring_exact_output import _candidate_reference, _request

_BONES = tuple(0xA2000000 + index for index in range(8))
_PAC_PATH = "character/model/saved-work.pac"


@pytest.fixture(autouse=True)
def _owned_history(tmp_path, monkeypatch):
    # Build Mod keeps authoring records in %LOCALAPPDATA%; keep them owned.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))


def _prepared(root: Path, path: str, data: bytes, *, game: Path) -> ArchiveEntry:
    root.mkdir(parents=True, exist_ok=True)
    copy = root / (hashlib.sha256(path.encode()).hexdigest()[:10] + Path(path).name)
    copy.write_bytes(data)
    return ArchiveEntry(path, game / "0.pamt", game / "0.paz", 0, len(data), len(data), 0, 0,
                        prepared_path=copy, prepared_sha256=hashlib.sha256(data).hexdigest(),
                        prepared_size=len(data))


def _context(selected: ArchiveEntry, entries) -> ArchiveWorkflowDependencyContext:
    paths, basenames = {}, {}
    for entry in entries:
        paths.setdefault(entry.path.casefold(), []).append(entry)
        basenames.setdefault(entry.basename.casefold(), []).append(entry)
    return ArchiveWorkflowDependencyContext(selected, tuple(entries), paths, basenames, remote=True)


@pytest.fixture
def game(tmp_path):
    """One owned synthetic PAC with its skeleton, as Archive Browser prepares them."""

    root = tmp_path / "game" / "0009"
    root.mkdir(parents=True)
    (root / "0.pamt").write_bytes(b"owned source index")
    (root / "0.paz").write_bytes(b"owned source payload")
    source = _with_resolvable_bone_palette(_pac_fixture(skinned=True), _BONES)
    sources = tmp_path / "prepared"
    entry = _prepared(sources, _PAC_PATH, source, game=root)
    pab = _prepared(sources, "character/model/saved-work.pab", _pab(_BONES), game=root)
    fingerprints = ((root / "0.pamt").read_bytes(), (root / "0.paz").read_bytes())
    yield SimpleNamespace(source=source, entry=entry, context=_context(entry, (entry, pab)),
                          root=root, drafts=tmp_path / "workspace" / "drafts")
    assert ((root / "0.pamt").read_bytes(), (root / "0.paz").read_bytes()) == fingerprints


def _load(entry: ArchiveEntry, context, drafts: Path, **options):
    worker = MeshArchiveSessionLoadWorker(
        1, entry, draft_root=drafts,
        archive_entries_by_normalized_path=context.entries_by_normalized_path,
        archive_entries_by_basename=context.entries_by_basename,
        **options,
    )
    loaded, errors = [], []
    worker.loaded.connect(lambda _id, result: loaded.append(result))
    worker.error.connect(lambda _id, message: errors.append(message))
    worker.run()
    assert not errors
    assert len(loaded) == 1
    return loaded[0]


def _finish_move(loaded, root: Path, x: float) -> int:
    editor = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=loaded.service, active_session_id=loaded.view.session_id),
        root, process_generation=11,
    )
    request = _request(editor, "transaction_request", 1)
    request["candidate"] = _candidate_reference(editor, request_id=1, first_x=x)
    request["label"] = "Move"
    editor.apply_candidate(request)
    editor.finish(_request(editor, "finish_request", 2))
    return loaded.service.session_view(loaded.view.session_id).revision


def _wait_for_autosave(loaded, timeout: float = 20.0) -> None:
    session = loaded.service._session(loaded.view.session_id)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with session.export_lock:
            saved = session.mesh_layer_autosave_saved_key == (session.revision, session.geometry_layer_revision)
            error = session.mesh_layer_autosave_error
        if error:
            raise AssertionError(error)
        if saved and session.mesh_layer_project_path.is_file():
            return
        time.sleep(0.05)
    raise AssertionError("Mesh Editor autosave did not finish")


def _first_x(loaded) -> float:
    return loaded.service.working_mesh(loaded.view.session_id, clone=False).submeshes[0].vertices[0][0]


def _close(loaded) -> None:
    loaded.service.close_edit_session(loaded.view.session_id)


def test_direct_open_autosaves_a_draft_that_resumes_after_close(game, tmp_path):
    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    manifest = first.draft_manifest_path
    # Opening alone writes nothing; the first accepted edit creates the draft.
    assert manifest is not None and not manifest.parent.exists()
    original_x = _first_x(first)
    _finish_move(first, tmp_path / "rust-first", original_x + 0.25)
    _wait_for_autosave(first)
    _close(first)

    saved = read_draft_manifest(manifest)
    assert saved["workspace_mode"] == "persistent_app_draft"
    assert saved["edit_pass"] == 1
    assert saved["source_archive_path"] == _PAC_PATH
    assert saved["game_source_sha256"] == hashlib.sha256(game.source).hexdigest()
    assert (manifest.parent / saved["baseline"]["mesh"]).read_bytes() == game.source
    rows = list_saved_work(game.drafts)
    assert [(row.kind, row.edit_pass, row.manifest_path) for row in rows] == [(KIND_DRAFT, 1, manifest)]
    assert saved_work_status(rows[0], found=True, current_sha256=hashlib.sha256(game.source).hexdigest()) == STATUS_MATCHES

    fresh = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    try:
        assert [draft.manifest_path for draft in fresh.matching_drafts] == [manifest]
        assert _first_x(fresh) == pytest.approx(original_x, abs=2e-5)
        assert fresh.draft_manifest_path != manifest
    finally:
        fresh.service.close_edit_session(fresh.view.session_id, force_without_saving=True)

    launch = prepare_saved_work_launch(game.drafts, rows[0], game.entry, edited_note=EDITED_RESULT_NOTE)
    assert launch.selected_entry is game.entry and launch.resume_manifest_path == manifest
    resumed = _load(launch.selected_entry, game.context, game.drafts, draft_request=launch.draft_request)
    try:
        assert resumed.resumed_manifest_path == manifest
        assert resumed.draft_manifest_path == manifest
        assert _first_x(resumed) == pytest.approx(original_x + 0.25, abs=2e-5)
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)


def test_next_edit_pass_draft_keeps_its_rebuilt_source_after_the_session_result_is_gone(game, tmp_path):
    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    _finish_move(first, tmp_path / "rust-first", original_x + 0.25)
    _wait_for_autosave(first)
    snapshot = first.service.capture_export_snapshot(first.view.session_id)
    result = prepare_mesh_archive_result(first.service, snapshot, game.entry,
                                         ((game.entry.identity, game.context.entries),), tmp_path / "results")
    request = next_pass_draft_request(dict(first.draft_lineage), result)
    _close(first)
    assert request.edit_pass == 2

    second = _load(result.assets[0], _context(result.assets[0], result.entries), game.drafts, draft_request=request)
    _finish_move(second, tmp_path / "rust-second", original_x + 0.5)
    _wait_for_autosave(second)
    manifest = second.draft_manifest_path
    _close(second)
    # The in-session result does not survive restarting CDMW.
    shutil.rmtree(result.root)

    row = next(row for row in list_saved_work(game.drafts) if row.manifest_path == manifest)
    assert row.edit_pass == 2
    assert row.game_source_sha256 == hashlib.sha256(game.source).hexdigest()
    launch = prepare_saved_work_launch(game.drafts, row, game.entry, edited_note=EDITED_RESULT_NOTE)
    assert launch.selected_entry.identity == game.entry.identity
    assert launch.selected_entry.prepared_note == EDITED_RESULT_NOTE
    assert not launch.game_updated
    context = overlay_dependency_context(game.context, launch.selected_entry, launch.replacements)
    resumed = _load(launch.selected_entry, context, game.drafts, draft_request=launch.draft_request)
    try:
        assert resumed.resumed_manifest_path == manifest
        assert _first_x(resumed) == pytest.approx(original_x + 0.5, abs=2e-5)
        assert resumed.skeleton_source_path == "character/model/saved-work.pab"
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)


def _build_mod(loaded, entry: ArchiveEntry, revision: int, output: Path, drafts: Path):
    worker = MeshDirectOutputWorker(
        5, loaded.service, loaded.view.session_id, entry, kind="loose_mod", output_path=output,
        manager_profile="dmm", expected_mesh_revision=revision, saved_work_root=drafts,
    )
    completed, errors = [], []
    worker.completed.connect(lambda _id, result: completed.append(result))
    worker.error.connect(lambda _id, message: errors.append(message))
    worker.run()
    assert not errors
    return completed[0]


def test_build_mod_freezes_its_draft_and_continuing_starts_a_new_one(game, tmp_path):
    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    revision = _finish_move(first, tmp_path / "rust-first", original_x + 0.25)
    built = _build_mod(first, game.entry, revision, tmp_path / "mods" / "saved-work-mod", game.drafts)
    _close(first)

    assert not built.saved_work_error
    assert parse_pac((built.output_path / _PAC_PATH).read_bytes(), _PAC_PATH).submeshes[0].vertices[0][0] \
        == pytest.approx(original_x + 0.25, abs=2e-5)
    row = next(row for row in list_saved_work(game.drafts) if row.kind == KIND_BUILT_MOD)
    assert row.has_draft and row.mod_root == built.output_path and row.edit_pass == 1
    frozen = read_draft_manifest(row.manifest_path)
    assert frozen["workspace_mode"] == BUILT_MOD_DRAFT_MODE
    frozen_project = (row.manifest_path.parent / "mesh_layers" / "mesh_layer_project.json").read_bytes()

    launch = prepare_saved_work_launch(game.drafts, row, game.entry, edited_note=EDITED_RESULT_NOTE)
    assert launch.resume_manifest_path is None and launch.draft_request.seed_project_path is not None
    context = overlay_dependency_context(game.context, launch.selected_entry, launch.replacements)
    continued = _load(launch.selected_entry, context, game.drafts, draft_request=launch.draft_request)
    try:
        assert _first_x(continued) == pytest.approx(original_x + 0.25, abs=2e-5)
        assert continued.draft_manifest_path.parent != row.manifest_path.parent
        _finish_move(continued, tmp_path / "rust-continued", original_x + 0.75)
        _wait_for_autosave(continued)
    finally:
        _close(continued)
    assert (row.manifest_path.parent / "mesh_layers" / "mesh_layer_project.json").read_bytes() == frozen_project


def test_built_mod_without_a_draft_reopens_its_finished_mesh_as_a_new_pass(game, tmp_path):
    first = _load(game.entry, game.context, game.drafts)
    original_x = _first_x(first)
    revision = _finish_move(first, tmp_path / "rust-first", original_x + 0.25)
    built = _build_mod(first, game.entry, revision, tmp_path / "mods" / "someone-elses", None)
    first.service.close_edit_session(first.view.session_id, force_without_saving=True)
    assert built.saved_work_record is None
    finished = (built.output_path / _PAC_PATH).read_bytes()

    record = add_built_mod_folder(game.drafts, built.output_path)
    assert record["source_archive_path"] == _PAC_PATH
    with pytest.raises(ValueError, match="already in the list"):
        add_built_mod_folder(game.drafts, built.output_path)
    row = next(row for row in list_saved_work(game.drafts) if row.kind == KIND_BUILT_MOD)
    assert not row.has_draft and row.edit_pass == 0
    launch = prepare_saved_work_launch(game.drafts, row, game.entry, edited_note=EDITED_RESULT_NOTE)
    assert launch.draft_request.edit_pass == 2
    assert read_archive_entry_data(launch.selected_entry)[0] == finished
    context = overlay_dependency_context(game.context, launch.selected_entry, launch.replacements)
    reopened = _load(launch.selected_entry, context, game.drafts, draft_request=launch.draft_request)
    try:
        assert reopened.resumed_manifest_path is None
        assert _first_x(reopened) == pytest.approx(original_x + 0.25, abs=2e-5)
        # Materials and the skeleton still come from the game's own files.
        assert reopened.skeleton_source_path == "character/model/saved-work.pab"
    finally:
        reopened.service.close_edit_session(reopened.view.session_id, force_without_saving=True)


def test_resumed_draft_restores_removed_parts_view_ticks_and_the_fitting_setup(tmp_path):
    from tests.test_mesh_refit_live_exclusions import _included_parts_pac
    from tests.test_mesh_rust_authoring_exact_output import _rig_command
    from tests.test_mesh_rust_replacement import command

    root = tmp_path / "game" / "0009"
    root.mkdir(parents=True)
    raw = _included_parts_pac()
    entry = _prepared(tmp_path / "prepared", "character/model/parts.pac", raw, game=root)
    context = _context(entry, (entry,))
    drafts = tmp_path / "drafts"
    loaded = _load(entry, context, drafts, draft_request=MeshDraftRequest())
    host = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=loaded.service, active_session_id=loaded.view.session_id),
        tmp_path / "rust", process_generation=11,
    )
    removed = host.state_payload()["replacement"]["parts"][2]["id"]
    command(host, "replacement_include", {"part_ids": [removed], "included": False,
        "_archive_entry": entry, "_archive_dependencies": context})
    _rig_command(host, 1, "refit_set_driver", {"submesh_indices": [0]})
    _rig_command(host, 2, "refit_bind", {"submesh_indices": [1, 2]})
    _rig_command(host, 3, "refit_fit_to_body", {})
    finish = _request(host, "finish_request", 4)
    # The editor reports the part hidden with View alongside its Include change.
    finish["viewport_hidden_parts"] = [2]
    host.finish(finish)
    _wait_for_autosave(loaded)
    service, sid = loaded.service, loaded.view.session_id
    assert service._session(sid).viewport_hidden_parts == (2,)
    included = {part.part_id: part.included for part in service._session(sid).replacement_state.parts}
    fitted = service.working_mesh(sid, clone=True)
    refit = service.cached_morph_state_from_runtime(sid).refit
    assert included[removed] is False
    assert refit.garment_submesh_indices == (1, 2)
    _close(loaded)

    row = list_saved_work(drafts)[0]
    launch = prepare_saved_work_launch(drafts, row, entry, edited_note=EDITED_RESULT_NOTE)
    resumed = _load(launch.selected_entry, context, drafts, draft_request=launch.draft_request)
    try:
        session = resumed.service._session(resumed.view.session_id)
        assert {part.part_id: part.included for part in session.replacement_state.parts} == included
        restored = resumed.service.cached_morph_state_from_runtime(resumed.view.session_id).refit
        assert restored.driver_submesh_indices == refit.driver_submesh_indices
        assert restored.garment_submesh_indices == refit.garment_submesh_indices
        working = resumed.service.working_mesh(resumed.view.session_id, clone=True)
        assert [part.vertices for part in working.submeshes] == [part.vertices for part in fitted.submeshes]
        assert session.viewport_hidden_parts == (2,)
        # The reopened editor starts with the same View ticks, and a View-only
        # Finish is saved even though the mesh itself did not change.
        reopened = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=resumed.service, active_session_id=resumed.view.session_id),
            tmp_path / "rust-reopened", process_generation=12,
        )
        assert reopened.state_payload(include_document=False)["viewport"] == {"hidden_parts": [2]}
        view_only = _request(reopened, "finish_request", 1)
        view_only["viewport_hidden_parts"] = [0, 2]
        reopened.finish(view_only)
        _wait_for_autosave(resumed)
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)
    again = _load(launch.selected_entry, context, drafts, draft_request=launch.draft_request)
    try:
        assert again.service._session(again.view.session_id).viewport_hidden_parts == (0, 2)
    finally:
        again.service.close_edit_session(again.view.session_id, force_without_saving=True)


@pytest.mark.parametrize("hidden", [[-1], ["1"], [True], "1", [1.5]])
def test_finish_refuses_malformed_hidden_parts(hidden):
    from cdmw.services.mesh_rust_authoring import RustMeshProtocolError, _finish_viewport_hidden_parts

    with pytest.raises(RustMeshProtocolError):
        _finish_viewport_hidden_parts({"viewport_hidden_parts": hidden})
    assert _finish_viewport_hidden_parts({}) is None
    assert _finish_viewport_hidden_parts({"viewport_hidden_parts": [3, 1, 3]}) == (1, 3)


def _row(**changes):
    from cdmw.services.mesh_saved_work_service import SavedWorkRow

    values = dict(kind=KIND_DRAFT, row_id="r", display_name="n", saved_at=1.0, source_archive_path=_PAC_PATH,
                  source_package="", edit_pass=1, folder=Path("."), manifest_path=None, source_sha256="a" * 64,
                  game_source_sha256="a" * 64, has_draft=True)
    values.update(changes)
    return SavedWorkRow(**values)


def test_status_line_compares_the_original_game_file(tmp_path):
    assert saved_work_status(_row(), found=True, current_sha256="a" * 64) == STATUS_MATCHES
    assert saved_work_status(_row(), found=True, current_sha256="b" * 64) == STATUS_GAME_UPDATED
    assert saved_work_status(_row(), found=False) == STATUS_SOURCE_MISSING
    later = _row(edit_pass=3, game_source_sha256="", source_sha256="c" * 64)
    assert saved_work_status(later, found=True, current_sha256="b" * 64) == STATUS_ORIGINAL_UNKNOWN
    mod = _row(kind=KIND_BUILT_MOD, mod_root=tmp_path / "gone", folder=tmp_path / "gone")
    assert saved_work_status(mod, found=True, current_sha256="a" * 64) == STATUS_MOD_MISSING


def test_autosave_keeps_each_finished_step_in_the_history_journal(game, tmp_path):
    from cdmw.services.mesh_history_journal import read_journal

    loaded = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    try:
        x = _first_x(loaded)
        for step in range(3):
            _finish_move(loaded, tmp_path / f"rust-{step}", x + 0.1 * (step + 1))
            _wait_for_autosave(loaded)
        project = loaded.draft_manifest_path.parent / "mesh_layers"
        descriptor = json.loads((project / "mesh_layer_project.json").read_text(encoding="utf-8"))
        generations = sorted(path.name for path in project.iterdir() if path.name.startswith("generation-"))
        records = read_journal(project).records
        # P14: one saved step per Finish, below them the state the new draft opened
        # with (8.7 D3, option a); nothing else stays on disk.
        assert [record.depth for record in records] == [0, 1, 2, 3]
        assert records[-1].generation == descriptor["current_generation"]
        assert generations == sorted(record.generation for record in records)
    finally:
        _close(loaded)


# ---------------------------------------------------------------- the window


def _draft_on_disk(drafts: Path, entry: ArchiveEntry, data: bytes, name: str, *, now: float) -> Path:
    plan = plan_session_draft(drafts, entry, source_sha256=hashlib.sha256(data).hexdigest(),
                              request=MeshDraftRequest(display_name=name), now=now)
    ensure_session_draft_workspace(plan, data)
    plan.project_path.parent.mkdir(parents=True)
    plan.project_path.write_text('{"format":"mesh_layer_project_v1"}', encoding="utf-8")
    manifest = json.loads(plan.manifest_path.read_text(encoding="utf-8"))
    manifest["updated_at"] = now
    plan.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return plan.manifest_path


class _Resolver:
    def __init__(self, sources):
        self.sources = sources
        self.calls = []

    def cancel(self):
        pass

    def resolve(self, paths, callback):
        self.calls.append(tuple(paths))
        callback(self.sources)


def _wait(app, condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def _page_row_texts(page, columns=range(1, 7)):
    table = page.table
    return [[table.item(row, column).text() for column in columns] for row in range(table.rowCount())]


def _select_named(app, page, name):
    table = page.table
    table.clearSelection()
    index = next(row for row in range(table.rowCount()) if table.item(row, 1).text() == name)
    table.selectRow(index)
    app.processEvents()
    return page._selected_row()


def _select_project(app, page, label_prefix):
    for index in range(page.project_list.count()):
        item = page.project_list.item(index)
        if item.text().startswith(label_prefix):
            page.project_list.setCurrentItem(item)
            app.processEvents()
            return
    raise AssertionError(f"no project entry {label_prefix!r}")


def test_drafts_and_mods_page_lists_rows_and_runs_its_actions(game, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import saved_work_page
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage

    app = QApplication.instance() or QApplication([])
    older = _draft_on_disk(game.drafts, game.entry, game.source, "Older fit", now=100.0)
    newer = _draft_on_disk(game.drafts, game.entry, game.source, "Newer fit", now=200.0)
    mod_root = tmp_path / "mods" / "kept-mod"
    mod_root.mkdir(parents=True)
    register_built_mod(game.drafts, mod_root=mod_root, entry=game.entry,
                       source_sha256=hashlib.sha256(game.source).hexdigest(), draft_manifest_path=older)
    opened_urls, continued = [], []
    monkeypatch.setattr(saved_work_page.QDesktopServices, "openUrl", lambda url: opened_urls.append(url))
    monkeypatch.setattr(saved_work_page.QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    warnings = []
    monkeypatch.setattr(saved_work_page.QMessageBox, "warning", lambda *args, **_k: warnings.append(args[2]))
    page = SavedWorkPage(
        draft_root=game.drafts,
        source_resolver=_Resolver({_PAC_PATH.casefold(): game.entry}),
        active_draft_manifest=lambda: newer,
    )
    page.continue_requested.connect(continued.append)
    try:
        page.refresh()
        _wait(app, lambda: len(page.rows()) == 3 and all(page.status_code(row) != "checking" for row in page.rows()))
        table = page.table
        assert [table.horizontalHeaderItem(column).text() for column in range(7)] == [
            "Saved on", "File name", "Game file", "Draft or mod", "Edit pass", "Status", "Folder"]
        texts = _page_row_texts(page)
        assert ["Newer fit", _PAC_PATH, "Saved draft", "1", "Matches the current game files", ""] in texts
        assert ["kept-mod", _PAC_PATH, "Built mod", "1", "Matches the current game files", ""] in texts
        assert [page.project_list.item(index).text() for index in range(page.project_list.count())] == [
            "All work (3)", "No folder (3)"]

        # The draft open in Mesh Editor cannot be deleted from here.
        _select_named(app, page, "Newer fit")
        assert not page.delete_button.isEnabled()
        assert page.status_value.text() == "Matches the current game files"
        page.continue_button.click()
        assert [row.display_name for row in continued] == ["Newer fit"]
        page.open_folder_button.click()
        assert opened_urls[-1].toLocalFile().replace("\\", "/").rstrip("/") == newer.parent.as_posix()

        # Name and notes are edited in the details panel.
        _select_named(app, page, "Older fit")
        page.name_edit.setText("Fitted cuirass")
        page.notes_edit.setPlainText("Female body, belt kept rigid")
        page.save_details_button.click()
        _wait(app, lambda: any(row.display_name == "Fitted cuirass" for row in page.rows()))
        saved = read_draft_manifest(older)
        assert (saved["display_name"], saved["notes"]) == ("Fitted cuirass", "Female body, belt kept rigid")
        page.filter_edit.setText("belt kept")
        assert [row.display_name for row in page.rows()] == ["Fitted cuirass"]
        page.filter_edit.setText("")

        # Projects group drafts and mods; moving several at once is one step.
        monkeypatch.setattr(saved_work_page.QInputDialog, "getText", lambda *_a, **_k: ("Female armour", True))
        page.new_project_button.click()
        _wait(app, lambda: len(page.projects()) == 1)
        project = page.projects()[0]
        _select_project(app, page, "All work")
        table.clearSelection()
        for name in ("Fitted cuirass", "kept-mod"):
            index = next(row for row in range(table.rowCount()) if table.item(row, 1).text() == name)
            table.selectionModel().select(table.model().index(index, 0),
                                          table.selectionModel().SelectionFlag.Select
                                          | table.selectionModel().SelectionFlag.Rows)
        app.processEvents()
        monkeypatch.setattr(saved_work_page.QInputDialog, "getItem", lambda *_a, **_k: ("Female armour", True))
        page.move_button.click()
        _wait(app, lambda: warnings or sum(row.project_id == project.project_id for row in page._rows) == 2)
        assert not warnings
        _select_project(app, page, "Female armour")
        assert sorted(row.display_name for row in page.rows()) == ["Fitted cuirass", "kept-mod"]
        assert all(text[5] == "Female armour" for text in _page_row_texts(page))
        _select_project(app, page, "No folder")
        assert [row.display_name for row in page.rows()] == ["Newer fit"]

        monkeypatch.setattr(saved_work_page.QInputDialog, "getText", lambda *_a, **_k: ("Armour refits", True))
        _select_project(app, page, "Female armour")
        page.rename_project_button.click()
        _wait(app, lambda: page.projects() and page.projects()[0].name == "Armour refits")

        # Duplicate makes an independent draft in the same project.
        monkeypatch.setattr(saved_work_page.QInputDialog, "getText", lambda *_a, **_k: ("Cuirass, longer skirt", True))
        _select_named(app, page, "Fitted cuirass")
        page.duplicate_button.click()
        _wait(app, lambda: any(row.display_name == "Cuirass, longer skirt" for row in page._rows))
        copy = next(row for row in page._rows if row.display_name == "Cuirass, longer skirt")
        assert copy.project_id == project.project_id and copy.manifest_path != older
        assert (copy.folder / "mesh_layers" / "mesh_layer_project.json").is_file()

        # Deleting a project keeps its work.
        _select_project(app, page, "Armour refits")
        page.delete_project_button.click()
        _wait(app, lambda: not page.projects() and len(page._rows) == 4)
        assert all(not row.project_id for row in page._rows)

        _select_project(app, page, "All work")
        _select_named(app, page, "kept-mod")
        assert page.delete_button.text() == "Remove from List..."
        page.delete_button.click()
        _wait(app, lambda: len(page._rows) == 3)
        assert mod_root.is_dir()
        assert not any(path.name.startswith("built-") for path in game.drafts.iterdir())

        _select_named(app, page, "Fitted cuirass")
        assert page.delete_button.text() == "Delete..." and page.delete_button.isEnabled()
        page.delete_button.click()
        _wait(app, lambda: len(page._rows) == 2)
        assert not older.parent.exists() and newer.is_file()
    finally:
        page.deleteLater()
        app.processEvents()


def test_drafts_and_mods_page_says_when_the_game_is_not_loaded(game, tmp_path):
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage

    app = QApplication.instance() or QApplication([])
    _draft_on_disk(game.drafts, game.entry, game.source, "Fit", now=100.0)
    page = SavedWorkPage(draft_root=game.drafts, source_resolver=_Resolver(None))
    try:
        page.refresh()
        _wait(app, lambda: len(page.rows()) == 1 and page.status_code(page.rows()[0]) != "checking")
        assert page.table.item(0, 5).text() == "Load the game in Browse Archives to check"
    finally:
        page.deleteLater()
        app.processEvents()


def test_projects_refuse_duplicate_names_and_unknown_targets(game, tmp_path):
    from cdmw.services.mesh_saved_work_service import (
        assign_project, create_project, list_projects, rename_project,
    )

    manifest = _draft_on_disk(game.drafts, game.entry, game.source, "Fit", now=100.0)
    first = create_project(game.drafts, "Boss outfits")
    second = create_project(game.drafts, "Weapons")
    with pytest.raises(ValueError, match="already exists"):
        create_project(game.drafts, "  boss   OUTFITS ")
    with pytest.raises(ValueError, match="already exists"):
        rename_project(game.drafts, second.project_id, "Boss outfits")
    with pytest.raises(ValueError, match="no longer exists"):
        assign_project(game.drafts, list_saved_work(game.drafts), "missing")
    assign_project(game.drafts, list_saved_work(game.drafts), first.project_id)
    assert read_draft_manifest(manifest)["project_id"] == first.project_id
    assert [project.name for project in list_projects(game.drafts)] == ["Boss outfits", "Weapons"]


def test_naming_the_open_draft_survives_its_first_save_and_reaches_the_next_pass(game, tmp_path):
    from cdmw.services.mesh_saved_work_service import create_project, name_session_draft

    project = create_project(game.drafts, "Female armour")
    loaded = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    plan = loaded.service._session(loaded.view.session_id).mesh_draft_plan
    manifest = loaded.draft_manifest_path
    # Named before anything is saved: the planned draft carries the name.
    name_session_draft(manifest, plan, name="Cuirass for Damiane", project_id=project.project_id)
    x = _first_x(loaded)
    _finish_move(loaded, tmp_path / "rust-first", x + 0.25)
    _wait_for_autosave(loaded)
    saved = read_draft_manifest(manifest)
    assert (saved["display_name"], saved["project_id"]) == ("Cuirass for Damiane", project.project_id)
    # Renamed after the draft exists; a later save keeps the new name.
    name_session_draft(manifest, plan, name="Cuirass v2")
    _finish_move(loaded, tmp_path / "rust-second", x + 0.5)
    _wait_for_autosave(loaded)
    saved = read_draft_manifest(manifest)
    assert (saved["display_name"], saved["project_id"]) == ("Cuirass v2", project.project_id)
    snapshot = loaded.service.capture_export_snapshot(loaded.view.session_id)
    result = prepare_mesh_archive_result(loaded.service, snapshot, game.entry,
                                         ((game.entry.identity, game.context.entries),), tmp_path / "results")
    from cdmw.services.mesh_saved_work_service import draft_lineage
    request = next_pass_draft_request(draft_lineage(saved), result)
    _close(loaded)
    assert (request.display_name, request.project_id, request.edit_pass) == ("Cuirass v2", project.project_id, 2)


def test_name_draft_dialog_names_the_open_draft_from_mesh_editor(game, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QDialog

    from cdmw.services.mesh_saved_work_service import create_project
    from cdmw.ui.mesh_editor import saved_work_naming
    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    project = create_project(tab.mesh_editor_draft_root, "Female armour")
    loaded = _load(game.entry, game.context, tab.mesh_editor_draft_root, draft_request=MeshDraftRequest())
    try:
        tab.standalone_controller = SimpleNamespace(mesh_service=loaded.service, active_session_id=loaded.view.session_id)
        tab.mesh_editor_draft_manifest_path = loaded.draft_manifest_path
        tab.mesh_editor_draft_lineage = dict(loaded.draft_lineage)
        saved_work_naming.refresh_draft_name_controls(tab)
        assert not tab.draft_name_button.isHidden()

        def exec_dialog(dialog):
            assert dialog.project_combo.itemText(1) == "Female armour"
            dialog.name_edit.setText("Belted cuirass")
            dialog.project_combo.setCurrentIndex(1)
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(saved_work_naming.NameDraftDialog, "exec", exec_dialog)
        tab.draft_name_button.click()
        plan = loaded.service._session(loaded.view.session_id).mesh_draft_plan
        assert (plan.manifest["display_name"], plan.manifest["project_id"]) == ("Belted cuirass", project.project_id)
        assert tab.draft_name_label.text() == "Draft: Belted cuirass"
        assert tab.mesh_editor_draft_lineage["project_id"] == project.project_id
    finally:
        tab.standalone_controller = None
        loaded.service.close_edit_session(loaded.view.session_id, force_without_saving=True)
        tab.deleteLater()
        app.processEvents()


def test_tab_plans_a_draft_for_each_open_and_passes_its_lineage_to_the_next_pass(game, tmp_path, monkeypatch):
    from unittest.mock import patch

    from PySide6.QtCore import QSettings

    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    first = None
    try:
        with patch.object(tab, "_start_archive_session_load_worker") as start:
            tab.open_archive_session(game.entry, archive_dependencies=game.context)
        start.assert_called_once()
        assert tab.archive_session_draft_request == MeshDraftRequest(edit_pass=1)
        tab.close_standalone_session()

        first = _load(game.entry, game.context, tab.mesh_editor_draft_root,
                      draft_request=MeshDraftRequest(display_name="Cuirass fit"))
        _finish_move(first, tmp_path / "rust", _first_x(first) + 0.25)
        snapshot = first.service.capture_export_snapshot(first.view.session_id)
        result = prepare_mesh_archive_result(first.service, snapshot, game.entry,
                                             ((game.entry.identity, game.context.entries),), tmp_path / "results")
        tab.standalone_controller = SimpleNamespace(mesh_service=first.service, active_session_id=first.view.session_id)
        tab.standalone_output_request_id = 8
        tab.mesh_editor_draft_lineage = dict(first.draft_lineage)
        opened = []
        monkeypatch.setattr(tab, "open_archive_session", lambda target, **kwargs: opened.append(kwargs))
        tab._continue_from_prepared_archive_result(8, result)
        request = opened[0]["draft_request"]
        assert (request.edit_pass, request.display_name) == (2, "Cuirass fit")
        assert request.game_source_sha256 == hashlib.sha256(game.source).hexdigest()
    finally:
        tab.standalone_controller = None
        if first is not None:
            first.service.close_edit_session(first.view.session_id, force_without_saving=True)
        tab.deleteLater()
        app.processEvents()


def test_opening_a_file_with_drafts_asks_before_loading_and_each_answer_loads_once(game, tmp_path):
    from unittest.mock import patch

    from PySide6.QtCore import QSettings

    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    manifest = _draft_on_disk(tab.mesh_editor_draft_root, game.entry, game.source, "Cuirass fit", now=time.time())
    try:
        # A plain open finds the draft from the file's bytes and asks before it parses anything.
        with patch("cdmw.workers.mesh_editor_aux_workers.MeshService", side_effect=AssertionError("loaded")):
            request_id = tab.open_archive_session(game.entry, archive_dependencies=game.context)
            assert tab.archive_session_offers_drafts is True
            _wait(app, lambda: tab._draft_choice_showing() and tab.archive_session_load_thread is None)
        assert tab.archive_session_load_request_id == request_id
        assert [draft.manifest_path for draft in tab.mesh_editor_matching_drafts] == [manifest]
        assert "Cuirass fit" in tab.draft_choice_label.text()
        assert tab.standalone_controller is None
        offered = tab.mesh_editor_matching_drafts

        with patch.object(tab, "_start_archive_session_load_worker") as start:
            tab.draft_resume_button.click()
            assert start.call_args.kwargs["resume_manifest_path"] == manifest
            assert tab.archive_session_offers_drafts is False
            assert tab.workspace_stack.currentWidget() is tab.standalone_workspace

            tab._handle_archive_session_drafts_found(tab.archive_session_load_request_id, offered)
            start.reset_mock()
            tab.draft_start_fresh_button.click()
            # Start Fresh names a new draft, so its load does not ask again.
            assert start.call_args.kwargs["resume_manifest_path"] is None
            assert tab.archive_session_offers_drafts is False
            assert tab.archive_session_draft_request == MeshDraftRequest(edit_pass=1)

            # A stale answer from an earlier open is ignored.
            tab._handle_archive_session_drafts_found(tab.archive_session_load_request_id - 1, offered)
            assert not tab._draft_choice_showing()

            tab._handle_archive_session_drafts_found(tab.archive_session_load_request_id, offered)
            requested = []
            tab.saved_work_requested.connect(requested.append)
            tab.draft_choose_button.click()
            assert requested == [game.entry.path] and tab._draft_choice_showing()

            # Continue Editing and a next pass name what to open, so they never ask.
            tab.open_archive_session(game.entry, archive_dependencies=game.context, resume_manifest_path=manifest)
            assert tab.archive_session_offers_drafts is False and not tab._draft_choice_showing()
            tab.open_archive_session(game.entry, archive_dependencies=game.context,
                                     draft_request=MeshDraftRequest(edit_pass=2))
            assert tab.archive_session_offers_drafts is False

            tab.open_archive_session(game.entry, archive_dependencies=game.context)
            tab._handle_archive_session_drafts_found(tab.archive_session_load_request_id, offered)
            tab.draft_choice_cancel_button.click()
            assert not tab._draft_choice_showing() and not tab.empty_state.isHidden()
    finally:
        tab.close_standalone_session()
        tab.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("edit_set", [True, False], ids=["set", "member"])
def test_start_fresh_on_a_set_whose_first_file_has_a_draft_still_opens_the_set(game, tmp_path, edit_set):
    from unittest.mock import patch

    from PySide6.QtCore import QSettings

    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    # Drafts are found by the first file's bytes, so a draft of that file alone is offered.
    manifest = _draft_on_disk(tab.mesh_editor_draft_root, game.entry, game.source, "Upper body", now=time.time())
    lower = _prepared(tmp_path / "prepared", "character/model/saved-work-lower.pac", game.source, game=game.root)
    contexts = (game.context, _context(lower, (lower, *game.context.entries[1:])))
    try:
        with patch("cdmw.workers.mesh_editor_aux_workers.MeshService", side_effect=AssertionError("loaded")):
            tab.open_archive_session(game.entry, archive_dependencies=game.context,
                                     item_set_contexts=contexts, edit_item_set=edit_set)
            _wait(app, lambda: tab._draft_choice_showing() and tab.archive_session_load_thread is None)
        assert [draft.manifest_path for draft in tab.mesh_editor_matching_drafts] == [manifest]

        with patch.object(tab, "_start_archive_session_load_worker") as start:
            tab.draft_start_fresh_button.click()
            start.assert_called_once()
            assert start.call_args.kwargs["resume_manifest_path"] is None
        assert tab.archive_session_offers_drafts is False
        # The editor launches from these, so the set opens with every file.
        assert tab.item_set_contexts == contexts
        assert tab.edit_item_set is edit_set
        assert tab.archive_session_retry_request["item_set_contexts"] == contexts
        assert tab.archive_session_retry_request["edit_item_set"] is edit_set
    finally:
        tab.close_standalone_session()
        tab.deleteLater()
        app.processEvents()


def test_explicit_opens_load_with_the_drafts_listed_and_the_top_bar_keeps_its_order(game, tmp_path):
    from PySide6.QtCore import QSettings

    from cdmw.ui.mesh_editor.saved_work_naming import refresh_draft_name_controls
    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    _finish_move(first, tmp_path / "rust", _first_x(first) + 0.25)
    _wait_for_autosave(first)
    _close(first)
    manifest = first.draft_manifest_path
    found = []
    worker = MeshArchiveSessionLoadWorker(
        1, game.entry, draft_root=game.drafts, offer_drafts=True, resume_manifest_path=manifest,
        archive_entries_by_normalized_path=game.context.entries_by_normalized_path,
        archive_entries_by_basename=game.context.entries_by_basename,
    )
    worker.drafts_found.connect(lambda _id, items: found.append(items))
    loaded = []
    worker.loaded.connect(lambda _id, result: loaded.append(result))
    worker.run()
    try:
        # Resuming a named draft never stops to ask, even when asking is allowed.
        assert found == [] and loaded[0].resumed_manifest_path == manifest
    finally:
        loaded[0].service.close_edit_session(loaded[0].view.session_id, force_without_saving=True)

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    try:
        layout = tab.saved_work_button.parentWidget().layout()
        order = [layout.itemAt(index).widget() for index in range(layout.count())]
        assert [order.index(widget) for widget in (
            tab.draft_name_label, tab.draft_name_button, tab.hair_entry_status,
            tab.saved_work_button, tab.hair_entry_button,
        )] == sorted(order.index(widget) for widget in (
            tab.draft_name_label, tab.draft_name_button, tab.hair_entry_status,
            tab.saved_work_button, tab.hair_entry_button,
        ))
        long_name = "cd_m0001_00_de_phm_ub_11002 Mesh Mod-dmm-archive " * 4
        tab.mesh_editor_draft_manifest_path = manifest
        tab.mesh_editor_draft_lineage = {"display_name": long_name.strip()}
        refresh_draft_name_controls(tab)
        # The full name stays available to translation and the tooltip.
        assert tab.draft_name_label.text() == f"Draft: {long_name.strip()}"
        assert tab.draft_name_label.toolTip() == tab.draft_name_label.text()
        label_metrics = tab.draft_name_label.fontMetrics()
        assert tab.draft_name_label.sizeHint().width() <= label_metrics.averageCharWidth() * tab.draft_name_label.MAX_CHARS
    finally:
        tab.mesh_editor_draft_manifest_path = None
        tab.deleteLater()
        app.processEvents()


def test_draft_question_and_page_follow_the_ui_font_size(game, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QFont

    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage
    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    app = QApplication.instance() or QApplication([])
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
    page = SavedWorkPage(draft_root=tmp_path / "drafts")
    try:
        small, large = QFont(tab.font()), QFont(tab.font())
        small.setPointSize(9)
        large.setPointSize(15)
        tab.sync_ui_font(small)
        small_title = tab.draft_choice_title.font().pointSizeF()
        tab.sync_ui_font(large)
        # The question's title stays two points above the UI font after a runtime change.
        assert tab.draft_choice_title.font().pointSizeF() == pytest.approx(17.0)
        assert small_title == pytest.approx(11.0) and tab.draft_choice_title.font().bold()
        assert tab.draft_resume_button.objectName() == "EditorPrimaryButton"

        page.setFont(small)
        app.processEvents()
        small_notes = page.notes_edit.maximumHeight()
        page.setFont(large)
        app.processEvents()
        # Notes keep about five lines, and the details never shrink below their fields.
        assert page.notes_edit.maximumHeight() > small_notes
        assert page.details_scroll.minimumWidth() >= page.details_panel.minimumSizeHint().width()
        assert page.continue_button.objectName() == "EditorPrimaryButton"
    finally:
        page.deleteLater()
        tab.deleteLater()
        app.processEvents()


class _Shell(MeshEditorSavedWorkBridgeMixin, QObject):
    """The shell surface the saved-work routes use, without a main window."""

    def __init__(self, tmp_path, archive):
        super().__init__()
        self.settings = SimpleNamespace(fileName=lambda: str(tmp_path / "settings.ini"))
        self.archive = archive
        self.archive_browser_tab = object()
        self.statuses = []
        self.opened = []

    def set_status_message(self, message, error=False):
        self.statuses.append((message, error))

    def _mesh_editor_open_blocked(self):
        return False

    def _activate_tool_widget(self, _widget):
        pass

    def _run_utility_task_when_idle(self, *, status_message, task, on_complete, on_error):
        try:
            result = task(None)
        except Exception as exc:
            on_error(str(exc))
        else:
            on_complete(result)

    def _open_archive_mesh_editor_with_dependencies(self, entry, dependencies, **options):
        self.opened.append((entry, dependencies, options))


@pytest.mark.parametrize("confirm", [False, True])
def test_continue_editing_asks_before_using_a_copy_of_an_updated_game_file(game, tmp_path, monkeypatch, confirm):
    from cdmw.ui.mesh_editor import saved_work_bridge

    updated = _prepared(tmp_path / "updated", _PAC_PATH, game.source + b"\0", game=game.root)
    context = _context(updated, (updated, *game.context.entries[1:]))
    archive = SimpleNamespace(archive_remote_bridge=None, _current_archive_mesh_entry=lambda: updated,
                              archive_entries=context.entries,
                              archive_entries_by_normalized_path=context.entries_by_normalized_path,
                              archive_entries_by_basename=context.entries_by_basename)
    shell = _Shell(tmp_path, archive)
    drafts = shell._mesh_saved_work_root()
    manifest = _draft_on_disk(drafts, game.entry, game.source, "Fit", now=100.0)
    asked = []
    monkeypatch.setattr(saved_work_bridge.QMessageBox, "question", lambda *args, **_k: asked.append(args) or (
        QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.No))

    shell._continue_mesh_saved_work(list_saved_work(drafts)[0])

    assert len(asked) == 1
    if not confirm:
        assert shell.opened == []
        return
    (entry, dependencies, options), = shell.opened
    assert read_archive_entry_data(entry)[0] == game.source
    assert dependencies.selected_entry is entry
    assert dependencies.entry_for_path(_PAC_PATH) is entry
    assert dependencies.entry_for_path("character/model/saved-work.pab") is not None
    assert options["resume_manifest_path"] == manifest


def test_continue_editing_waits_for_archive_browser_to_prepare_the_source(game, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import saved_work_bridge

    selected = []
    scopes = []
    bridge = SimpleNamespace(displays_v2=True, apply_entry_id_scope=lambda ids, label: scopes.append(ids) or True)
    archive = SimpleNamespace(archive_remote_bridge=bridge,
                              _current_archive_mesh_entry=lambda: selected[0] if selected else None)
    shell = _Shell(tmp_path, archive)
    resolver = SimpleNamespace(entry_ids={_PAC_PATH.casefold(): 42}, cancel=lambda: None,
                               resolve=lambda paths, callback: callback({_PAC_PATH.casefold(): game.entry}))
    shell._mesh_saved_work_source_resolver = resolver
    ready = []
    monkeypatch.setattr(saved_work_bridge, "archive_workflow_dependency_context",
                        lambda _owner, entry: game.context if ready else (_ for _ in ()).throw(
                            saved_work_bridge.ArchiveWorkflowDependenciesUnavailable("preparing")))
    _draft_on_disk(shell._mesh_saved_work_root(), game.entry, game.source, "Fit", now=100.0)
    row = list_saved_work(shell._mesh_saved_work_root())[0]
    app = QApplication.instance() or QApplication([])
    previews = []
    archive._preview_current_archive_entry = lambda: previews.append(True)
    shell._continue_mesh_saved_work(row)
    try:
        assert scopes == [(42,)] and shell.opened == []
        selected.append(game.entry)
        shell._poll_mesh_saved_work_source()
        assert previews == [True] and shell.opened == []
        ready.append(True)
        shell._poll_mesh_saved_work_source()
        (entry, dependencies, options), = shell.opened
        assert entry is game.entry and dependencies is game.context
        assert options["resume_manifest_path"] == row.manifest_path
        assert shell._mesh_saved_work_pending is None
    finally:
        shell._cancel_mesh_saved_work_source_wait()
        app.processEvents()


def _texture_wait_shell(game, tmp_path, monkeypatch, *, selected):
    """A shell whose Archive Browser has the draft's file selected, or not yet, and no
    textured preview of it. Returns the shell, the archive and the draft's row."""

    from cdmw.ui.mesh_editor import saved_work_bridge

    scopes = []
    shown = [game.entry] if selected else []
    bridge = SimpleNamespace(displays_v2=True, apply_entry_id_scope=lambda ids, label: scopes.append(ids) or True)
    archive = SimpleNamespace(archive_remote_bridge=bridge, archive_preview_worker=None,
                              _archive_texture_request_loading=False, texture_requests=[], shown=shown,
                              _current_archive_mesh_entry=lambda: shown[0] if shown else None)
    archive._request_archive_preview_textures = (
        lambda automatic=False: archive.texture_requests.append(automatic) or True)
    shell = _Shell(tmp_path, archive)
    shell.packages = []
    shell.interim = []
    shell._mesh_editor_active_textured_package_for_entry = lambda _entry: shell.packages[0] if shell.packages else None
    shell._archive_preview_interim_for = lambda _entry: bool(shell.interim)
    shell._mesh_saved_work_source_resolver = SimpleNamespace(
        entry_ids={_PAC_PATH.casefold(): 42}, cancel=lambda: None,
        resolve=lambda paths, callback: callback({_PAC_PATH.casefold(): game.entry}))
    monkeypatch.setattr(saved_work_bridge, "archive_workflow_dependency_context", lambda _owner, _entry: game.context)
    _draft_on_disk(shell._mesh_saved_work_root(), game.entry, game.source, "Fit", now=100.0)
    return shell, archive, list_saved_work(shell._mesh_saved_work_root())[0]


def test_continue_editing_waits_for_the_textured_preview_as_open_in_mesh_editor_does(game, tmp_path, monkeypatch):
    """After a restart Browse has no preview of the draft's file yet. The editor takes its
    layered materials from that preview, so opening before it exists gave the draft its
    raw textures in the wrong colours (Fredric, 2026-11-22)."""

    shell, archive, row = _texture_wait_shell(game, tmp_path, monkeypatch, selected=False)
    app = QApplication.instance() or QApplication([])
    shell._continue_mesh_saved_work(row)
    try:
        assert shell.opened == []
        archive.shown.append(game.entry)
        # The file is prepared, but its preview is still being built.
        archive.archive_preview_worker = object()
        shell._poll_mesh_saved_work_source()
        assert shell.opened == [] and archive.texture_requests == []
        assert shell.statuses[-1] == ("Resolving this mesh's textures before Mesh Editor opens...", False)
        # A quick preview is shown first; the full one follows.
        archive.archive_preview_worker = None
        shell.interim.append(True)
        shell._poll_mesh_saved_work_source()
        assert shell.opened == [] and archive.texture_requests == []
        shell.interim.clear()
        shell.packages.append(tmp_path / "textured-package")
        shell._poll_mesh_saved_work_source()
        (entry, dependencies, options), = shell.opened
        assert entry is game.entry and dependencies is game.context
        assert options["resume_manifest_path"] == row.manifest_path
        assert shell._mesh_saved_work_pending is None
    finally:
        shell._cancel_mesh_saved_work_source_wait()
        app.processEvents()


def test_continue_editing_asks_browse_for_textures_once_and_opens_without_them_if_none_come(
        game, tmp_path, monkeypatch):
    """Browse shows the file without textures (Load textures is off, or it has none):
    ask for them once, as Open in Mesh Editor does, and never wait on a model without any."""

    shell, archive, row = _texture_wait_shell(game, tmp_path, monkeypatch, selected=True)
    app = QApplication.instance() or QApplication([])
    shell._continue_mesh_saved_work(row)
    try:
        # Already selected, so nothing is revealed; the wait is for its textures alone.
        assert shell.opened == [] and archive.texture_requests == [True]
        archive._archive_texture_request_loading = True
        shell._poll_mesh_saved_work_source()
        assert shell.opened == [] and archive.texture_requests == [True]
        # The request ended and Browse still has no textured preview: open on what there is.
        archive._archive_texture_request_loading = False
        shell._poll_mesh_saved_work_source()
        assert len(shell.opened) == 1 and archive.texture_requests == [True]
        assert shell._mesh_saved_work_pending is None
    finally:
        shell._cancel_mesh_saved_work_source_wait()
        app.processEvents()


def test_continue_editing_opens_at_once_when_browse_already_shows_the_file_textured(game, tmp_path, monkeypatch):
    shell, archive, row = _texture_wait_shell(game, tmp_path, monkeypatch, selected=True)
    shell.packages.append(tmp_path / "textured-package")
    shell._continue_mesh_saved_work(row)
    assert len(shell.opened) == 1 and archive.texture_requests == []
    assert getattr(shell, "_mesh_saved_work_pending", None) is None


def test_continue_editing_stops_waiting_for_textures_after_its_limit(game, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import saved_work_bridge

    shell, archive, row = _texture_wait_shell(game, tmp_path, monkeypatch, selected=True)
    archive.archive_preview_worker = object()  # a preview that never finishes
    app = QApplication.instance() or QApplication([])
    clock = [1000.0]
    monkeypatch.setattr(saved_work_bridge.time, "monotonic", lambda: clock[0])
    shell._continue_mesh_saved_work(row)
    try:
        assert shell.opened == []
        clock[0] += saved_work_bridge.TEXTURE_WAIT_SECONDS - 1.0
        shell._poll_mesh_saved_work_source()
        assert shell.opened == []
        clock[0] += 2.0
        shell._poll_mesh_saved_work_source()
        assert len(shell.opened) == 1
    finally:
        shell._cancel_mesh_saved_work_source_wait()
        app.processEvents()


def test_archive_context_menu_opens_saved_work_for_the_selected_file(tmp_path, monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    from cdmw.ui.archive_browser import actions
    from tests.test_archive_mesh_export_modes import _ExportWindow

    app = QApplication.instance() or QApplication([])
    entry = ArchiveEntry(_PAC_PATH, tmp_path / "0.pamt", tmp_path / "0.paz", 0, 64, 64, 0, 0)
    window = _ExportWindow(entry, tmp_path)
    requested = []
    window._open_mesh_editor_saved_work = requested.append

    class ChooseMenu(QMenu):
        def exec(self, _position):
            choices = {action.text(): action for action in self.actions()}
            return choices["Continue Earlier Work..."]

    monkeypatch.setattr(actions, "QMenu", ChooseMenu)
    try:
        window._show_archive_tree_context_menu(QPoint())
        _wait(app, lambda: bool(requested))
        assert requested == [_PAC_PATH]
    finally:
        window.close()


def test_mesh_editor_button_opens_drafts_and_mods_in_the_real_shell(tmp_path):
    from cdmw.app.events import AppEventBus
    from cdmw.services.service_container import ServiceContainer
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage
    from cdmw.ui.shell.app_context import AppContext

    app = QApplication.instance() or QApplication([])
    settings = create_settings(settings_file_path=tmp_path / "saved-work-shell.cfg")
    context = AppContext(settings=settings, services=ServiceContainer.create_default(settings=settings),
                         event_bus=AppEventBus())
    window = MainWindow(app_context=context)
    # No game folder is configured; keep the startup prompts from blocking.
    window.show_first_run_guide_on_launch = False
    window._prompt_for_archive_package_root_if_missing = lambda **_kwargs: True
    # Lazy tool pages are built once they are visible.
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.show()
    try:
        assert window.tab_registry.titles["saved_work"] == "Drafts & Mods"
        tab = window.mesh_editor_tab.ensure_widget()
        tab.saved_work_button.click()
        _wait(app, lambda: window.saved_work_tab.widget_if_created() is not None)
        page = window.saved_work_tab.widget_if_created()
        assert isinstance(page, SavedWorkPage)
        assert window._current_navigation_widget() is window.saved_work_tab
        assert page.draft_root == tab.mesh_editor_draft_root
        # The empty list says what to do next in the table's place (P11 step 6).
        _wait(app, lambda: page.table_switch.is_empty()
              and "Nothing is saved yet" in page.empty_state.sentence_label.text())
        window._open_mesh_editor_saved_work(_PAC_PATH)
        assert page.filter_edit.text() == _PAC_PATH
        tab.draft_choose_button.click()
        assert page.filter_edit.text() == ""
    finally:
        window._finalize_close()
        window.deleteLater()
        app.processEvents()


def test_source_resolver_picks_the_active_catalogue_entry_and_reports_missing_files(tmp_path):
    from PySide6.QtCore import Signal

    from cdmw.domain.archives.catalogue import (
        ArchiveDurableIdentity,
        ArchiveEntryDto,
        ArchiveEntryRole,
        ArchiveLookupKind,
        ArchiveLookupResult,
    )
    from cdmw.ui.mesh_editor.saved_work_sources import SavedWorkSourceResolver

    class Catalogue(QObject):
        batch_ready = Signal(str, str, object)
        result_ready = Signal(str, str, object)
        request_failed = Signal(str, object)
        request_cancelled = Signal(str)

        def __init__(self):
            super().__init__()
            self.requests = []

        def resolve_entries(self, request, *, ui_generation):
            self.requests.append((request, ui_generation))
            return f"lookup-{len(self.requests)}"

        def cancel(self, _request):
            return True

    def dto(entry_id, offset, state):
        return ArchiveEntryDto(
            session_id="session", entry_id=entry_id,
            identity=ArchiveDurableIdentity(_PAC_PATH, "0009/0.pamt", 0, offset), path=_PAC_PATH,
            source_pamt="0009/0.pamt", paz_file="0009/0.paz", paz_index=0, offset=offset, stored_size=8,
            original_size=8, flags=0, extension=".pac", package="0009", role=ArchiveEntryRole.MODEL,
            category="model", is_previewable=True, override_state=state, is_active_override=state == "active",
        )

    catalogue = Catalogue()
    bridge = SimpleNamespace(displays_v2=True, current_session=SimpleNamespace(session_id="session"),
                             controller=SimpleNamespace(generation=7))
    resolver = SavedWorkSourceResolver(SimpleNamespace(archive_remote_bridge=bridge, archive_catalogue_service=catalogue))
    results = []
    resolver.resolve([_PAC_PATH, "character/model/gone.pac"], results.append)
    (request, generation), = catalogue.requests
    assert request.kind is ArchiveLookupKind.EXACT_PATHS and generation == 7
    catalogue.result_ready.emit("lookup-1", "resolve_entries", ArchiveLookupResult(
        "session", (dto(1, 0, "shadowed"), dto(2, 64, "active")), total_matches=2, truncated=False))
    (resolved,), = [results]
    assert resolved[_PAC_PATH.casefold()].offset == 64
    assert resolved["character/model/gone.pac"] is None
    assert resolver.entry_ids == {_PAC_PATH.casefold(): 2}

    resolver.resolve([_PAC_PATH], results.append)
    catalogue.request_failed.emit("lookup-2", RuntimeError("worker stopped"))
    assert results[-1] is None


def test_game_update_continues_from_the_saved_copy(game, tmp_path):
    manifest = _draft_on_disk(game.drafts, game.entry, game.source, "Fit", now=100.0)
    row = list_saved_work(game.drafts)[0]
    updated = _prepared(tmp_path / "updated", _PAC_PATH, game.source + b"\0", game=game.root)
    launch = prepare_saved_work_launch(game.drafts, row, updated, edited_note=EDITED_RESULT_NOTE)
    assert launch.game_updated
    assert launch.resume_manifest_path == manifest
    assert read_archive_entry_data(launch.selected_entry)[0] == game.source
    assert launch.selected_entry.identity == updated.identity
    assert launch.selected_entry.prepared_note == ""


def _replacement_source() -> bytes:
    from cdmw.modding.mesh_parser import parse_mesh
    from tests.test_static_mesh_replacer_preview import _minimal_two_part_pac_original

    data, _ = _minimal_two_part_pac_original()
    raw = bytearray(data)
    # Rigid donor weights, as tests/test_mesh_editor_replacement.py gives this fixture.
    for part in parse_mesh(data, "replacement.pac").submeshes:
        for offset in part.source_vertex_offsets:
            raw[offset + 28] = 255
    return bytes(raw)


def test_replacement_draft_builds_after_a_game_update_moves_its_target(tmp_path):
    from dataclasses import replace
    from cdmw.services.mesh_replacement_import import (
        archive_location, commit_replacement, compose_import, initial_replacement_state, prepare_import,
    )

    path = "character/model/replacement.pac"
    source = _replacement_source()
    root = tmp_path / "game" / "0009"
    root.mkdir(parents=True)
    (root / "0.pamt").write_bytes(b"owned source index")
    (root / "0.paz").write_bytes(b"owned source payload")
    entry = _prepared(tmp_path / "prepared", path, source, game=root)
    drafts = tmp_path / "workspace" / "drafts"
    first = _load(entry, _context(entry, (entry,)), drafts, draft_request=MeshDraftRequest())
    snapshot = first.service.capture_export_snapshot(first.view.session_id)
    key = initial_replacement_state(snapshot, entry).parts[0].part_id
    obj = tmp_path / "asymmetric.obj"
    obj.write_text("o asymmetric\nv 12 3 7\nv 16 3 7\nv 12 5 8\nf 1 2 3\n")
    mesh, state = compose_import(prepare_import(snapshot, obj, target_part_ids=(key,)), (key,))
    commit_replacement(first.service, snapshot, mesh, replace(state, target_location=archive_location(entry)),
                       label="Import replacement")
    _wait_for_autosave(first)
    _close(first)

    # The game update moves the file inside its package and changes its bytes.
    updated = replace(_prepared(tmp_path / "updated", path, source + b"\0", game=root), offset=4096)
    row = list_saved_work(drafts)[0]
    launch = prepare_saved_work_launch(drafts, row, updated, edited_note=EDITED_RESULT_NOTE)
    assert launch.game_updated
    resumed = _load(launch.selected_entry, _context(launch.selected_entry, launch.replacements), drafts,
                    draft_request=launch.draft_request)
    try:
        restored = resumed.service._session(resumed.view.session_id).replacement_state
        assert restored is not None and restored.target_location == archive_location(updated)
        revision = resumed.service.session_view(resumed.view.session_id).revision
        built = _build_mod(resumed, launch.selected_entry, revision, tmp_path / "mod", drafts)
        assert (built.output_path / path).is_file()
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)


def test_resumed_refit_primary_follows_the_moved_game_file_only_for_its_own_bytes(game, tmp_path):
    from dataclasses import replace
    from cdmw.services.mesh_archive_refit import ArchiveRefitAsset, ArchiveRefitContext
    from cdmw.services.mesh_draft_relocation import rebase_restored_archive_locations

    loaded = _load(game.entry, game.context, game.drafts)
    try:
        service, session_id = loaded.service, loaded.view.session_id
        source = service.capture_export_snapshot(session_id)
        saved = replace(game.entry, prepared_path=None, prepared_sha256="", prepared_size=None)
        armor = replace(saved, path="character/model/armor.pac", offset=128)
        session = service._session(session_id)
        session.archive_refit_context = ArchiveRefitContext((
            ArchiveRefitAsset(saved, source, (0,), "primary"),
            ArchiveRefitAsset(armor, source, (1,), "armor"),
        ))
        moved = replace(game.entry, offset=4096, comp_size=len(game.source) + 1)
        other = replace(moved, path="character/model/other.pac")
        assert not rebase_restored_archive_locations(service, session_id, other)
        assert rebase_restored_archive_locations(service, session_id, moved)
        assets = session.archive_refit_context.assets
        assert assets[0].entry.identity == moved.identity
        assert assets[0].entry.prepared_path is None
        assert assets[1].entry == armor
        session.archive_refit_context = ArchiveRefitContext((
            ArchiveRefitAsset(saved, replace(source, original_data=game.source + b"\0"), (0,), "primary"),))
        # Different source bytes are a different file, not a moved one.
        assert not rebase_restored_archive_locations(service, session_id, moved)
    finally:
        loaded.service.close_edit_session(loaded.view.session_id, force_without_saving=True)


# ------------------------------------------------- P14: unfinished editor edits


def _editor(loaded, root: Path) -> RustMeshAuthoringSession:
    return RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=loaded.service, active_session_id=loaded.view.session_id),
        root, process_generation=11,
    )


def _move_in_editor(editor: RustMeshAuthoringSession, x: float, request_id: int = 1) -> None:
    request = _request(editor, "transaction_request", request_id)
    request["candidate"] = _candidate_reference(editor, request_id=request_id, first_x=x)
    request["label"] = "Move"
    editor.apply_candidate(request)


def _wait_for_recovery(project: Path, timeout: float = 20.0) -> dict:
    from cdmw.services.mesh_history_journal import read_editor_recovery

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        recovery = read_editor_recovery(project)
        if recovery is not None:
            return recovery
        time.sleep(0.05)
    raise AssertionError("the Mesh Editor kept no recovery point")


def _shadow_x(editor: RustMeshAuthoringSession) -> float:
    return editor.shadow_service.working_mesh(editor.shadow_session_id, clone=False).submeshes[0].vertices[0][0]


def test_unfinished_editor_edits_come_back_after_a_crash(game, tmp_path):
    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    manifest = first.draft_manifest_path
    original_x = _first_x(first)
    editor = _editor(first, tmp_path / "rust-first")
    assert editor.recovered_edits_at == 0.0
    _move_in_editor(editor, original_x + 0.25)
    project = manifest.parent / "mesh_layers"
    recovery = _wait_for_recovery(project)
    assert recovery["base_generation"] == ""  # the draft had no finished state yet
    # The draft itself still holds what was last finished: nothing.
    assert not (project / "mesh_layer_project.json").exists()
    # A crash: neither Finish nor Discard runs.
    editor.shadow_service.close_edit_session(editor.shadow_session_id, force_without_saving=True)
    first.service.close_edit_session(first.view.session_id, force_without_saving=True)

    rows = list_saved_work(game.drafts)
    launch = prepare_saved_work_launch(game.drafts, rows[0], game.entry, edited_note=EDITED_RESULT_NOTE)
    resumed = _load(launch.selected_entry, game.context, game.drafts, draft_request=launch.draft_request)
    try:
        assert _first_x(resumed) == pytest.approx(original_x, abs=2e-5)
        again = _editor(resumed, tmp_path / "rust-again")
        assert again.recovered_edits_at > 0.0
        assert _shadow_x(again) == pytest.approx(original_x + 0.25, abs=2e-5)
        view = again.shadow_service.session_view(again.shadow_session_id)
        assert [entry.label for entry in view.history_entries] == ["Recovered edits"]
        again.shadow_service.undo(again.shadow_session_id)
        assert _shadow_x(again) == pytest.approx(original_x, abs=2e-5)
        again.shadow_service.redo(again.shadow_session_id)
        again.finish(_request(again, "finish_request", 2))
        _wait_for_autosave(resumed)
        assert _first_x(resumed) == pytest.approx(original_x + 0.25, abs=2e-5)
        from cdmw.services.mesh_history_journal import read_editor_recovery
        assert read_editor_recovery(project) is None  # finished: the draft holds the edits now
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)


def test_discarded_editor_edits_leave_no_recovery_point(game, tmp_path):
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    try:
        original_x = _first_x(first)
        _finish_move(first, tmp_path / "rust-first", original_x + 0.1)
        _wait_for_autosave(first)
        project = first.draft_manifest_path.parent / "mesh_layers"
        editor = _editor(first, tmp_path / "rust-second")
        _move_in_editor(editor, original_x + 0.5)
        recovery = _wait_for_recovery(project)
        descriptor = json.loads((project / "mesh_layer_project.json").read_text(encoding="utf-8"))
        assert recovery["base_generation"] == descriptor["current_generation"]
        assert (project / recovery["generation"]).is_dir()
        editor.cancel()
        assert read_editor_recovery(project) is None
        assert not (project / recovery["generation"]).exists()
        assert _first_x(first) == pytest.approx(original_x + 0.1, abs=2e-5)
    finally:
        _close(first)


def test_finish_keeps_the_recovery_point_until_the_draft_holds_the_edits(game, tmp_path):
    """Section 8.7 A1: a crash between Finish and the draft's autosave must lose nothing."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    try:
        original_x = _first_x(first)
        editor = _editor(first, tmp_path / "rust-first")
        _move_in_editor(editor, original_x + 0.25)
        project = first.draft_manifest_path.parent / "mesh_layers"
        _wait_for_recovery(project)
        host = first.service._session(first.view.session_id)
        editor.finish(_request(editor, "finish_request", 2))
        # Right after Finish the draft's own save has not run yet (it waits 0.75 s).
        saved = host.mesh_layer_autosave_saved_key == (host.revision, host.geometry_layer_revision)
        assert saved or read_editor_recovery(project) is not None, (
            "Finish removed the unfinished edits before the draft was written")
        _wait_for_autosave(first)
        assert read_editor_recovery(project) is None  # now the draft holds them
    finally:
        _close(first)


@pytest.mark.parametrize("save_fails", (False, True), ids=("the draft saves", "the draft cannot save"))
def test_resuming_right_after_finish_opens_what_was_finished(game, tmp_path, monkeypatch, save_fails):
    """Finish keeps the recovery point until the draft's save, 0.75 s later. Resume current
    edit before that took the point for unfinished edits and put its older state back."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    try:
        original_x = _first_x(first)
        editor = _editor(first, tmp_path / "rust-first")
        _move_in_editor(editor, original_x + 0.25)
        project = first.draft_manifest_path.parent / "mesh_layers"
        _wait_for_recovery(project)
        _move_in_editor(editor, original_x + 0.5, request_id=2)  # newer than the recovery point
        editor.finish(_request(editor, "finish_request", 3))
        host = first.service._session(first.view.session_id)
        if save_fails:
            def refuse(*_args, **_kwargs):
                raise OSError("the disk is full")

            monkeypatch.setattr(first.service, "_save_mesh_layer_project_locked", refuse)
        again = _editor(first, tmp_path / "rust-again")
        assert again.recovered_edits_at == 0.0 and again.recovery_problem == ""
        assert _shadow_x(again) == pytest.approx(original_x + 0.5, abs=2e-5)
        if save_fails:
            # Nothing but the recovery point holds the edits on disk: it stays.
            assert read_editor_recovery(project) is not None
            again.cancel()
            return
        assert read_editor_recovery(project) is None
        # The new editor's own recovery point is made from the state it opened on.
        _move_in_editor(again, original_x + 0.75, request_id=4)
        assert _wait_for_recovery(project)["base_generation"] == host.mesh_layer_loaded_generation
        again.cancel()
    finally:
        monkeypatch.undo()
        _close(first)


def test_discard_removes_unfinished_edits_even_after_the_draft_closed(game, tmp_path):
    """Section 8.7 A11: Discard's removal must not depend on the order sessions close in."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    project = first.draft_manifest_path.parent / "mesh_layers"
    _wait_for_recovery(project)
    first.service.close_edit_session(first.view.session_id, force_without_saving=True)  # the tab closed first
    editor.cancel()
    assert read_editor_recovery(project) is None, "discarded edits would come back when the draft reopens"


def test_a_recovery_point_that_cannot_be_restored_is_reported(game, tmp_path):
    """Section 8.7 A11: a damaged recovery point opens the editor without it, and says so."""
    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    project = first.draft_manifest_path.parent / "mesh_layers"
    recovery = _wait_for_recovery(project)
    editor.shadow_service.close_edit_session(editor.shadow_session_id, force_without_saving=True)
    first.service.close_edit_session(first.view.session_id, force_without_saving=True)
    manifest = project / recovery["generation"] / "generation.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + " ", encoding="utf-8")
    rows = list_saved_work(game.drafts)
    launch = prepare_saved_work_launch(game.drafts, rows[0], game.entry, edited_note=EDITED_RESULT_NOTE)
    resumed = _load(launch.selected_entry, game.context, game.drafts, draft_request=launch.draft_request)
    try:
        again = _editor(resumed, tmp_path / "rust-again")
        assert again.recovered_edits_at == 0.0
        assert again.recovery_problem, "the editor opened without its unfinished edits and said nothing"
    finally:
        resumed.service.close_edit_session(resumed.view.session_id, force_without_saving=True)


def _continue_editing(game):
    """Drafts & Mods > Continue Editing on the one saved draft."""

    rows = list_saved_work(game.drafts)
    launch = prepare_saved_work_launch(game.drafts, rows[0], game.entry, edited_note=EDITED_RESULT_NOTE)
    return _load(launch.selected_entry, game.context, game.drafts, draft_request=launch.draft_request)


def _replace_first_x(loaded, x: float) -> None:
    """A change the draft itself receives and saves, with no Mesh Editor open."""

    service, session_id = loaded.service, loaded.view.session_id
    mesh = service.working_mesh(session_id, clone=True)
    vertices = list(mesh.submeshes[0].vertices)
    vertices[0] = (x, *vertices[0][1:])
    mesh.submeshes[0].vertices = vertices
    service.replace_working_mesh(session_id, mesh)
    service.retry_mesh_layer_autosave(session_id)


def test_unfinished_editor_edits_come_back_every_time_the_draft_reopens(game, tmp_path):
    """A draft that only restored its unfinished edits lost them on the next reopen:
    closing that session published the draft's untouched state, and the recovery
    point was then refused as made from an earlier state."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    project = first.draft_manifest_path.parent / "mesh_layers"
    descriptor = project / "mesh_layer_project.json"
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    saved = _wait_for_recovery(project)
    # The tab closes without Finish Edit Mesh, as the app closes it.
    editor.close()
    _close(first)
    assert not descriptor.exists()

    for attempt in ("second", "third"):
        resumed = _continue_editing(game)
        again = _editor(resumed, tmp_path / f"rust-{attempt}")
        try:
            assert again.recovery_problem == ""
            assert again.recovered_edits_at > 0.0, f"the {attempt} open lost the unfinished edits"
            assert _shadow_x(again) == pytest.approx(original_x + 0.25, abs=2e-5)
            assert not descriptor.exists(), "opening the draft published a state nobody finished"
            # Nor is a save of the draft waiting on its timer: close is the only publisher.
            host = resumed.service._session(resumed.view.session_id)
            assert host.mesh_layer_autosave_requested_key == (-1, -1)
        finally:
            again.close()
            _close(resumed)
    assert not descriptor.exists(), "closing a draft that only restored its edits published its untouched state"
    kept = read_editor_recovery(project)
    assert kept is not None and kept["base_generation"] == ""
    assert kept["generation"] == saved["generation"] and (project / kept["generation"]).is_dir()

    resumed = _continue_editing(game)
    try:
        last = _editor(resumed, tmp_path / "rust-last")
        assert last.recovered_edits_at > 0.0
        last.finish(_request(last, "finish_request", 2))
        _wait_for_autosave(resumed)
        assert _first_x(resumed) == pytest.approx(original_x + 0.25, abs=2e-5)
        assert read_editor_recovery(project) is None  # finished: the draft holds the edits now
    finally:
        _close(resumed)



def _orphan_the_recovery_point(game, tmp_path, monkeypatch, project: Path) -> str:
    """Continue Editing and close without Finish as 0.12.0-alpha.6 did: the close
    published the untouched draft, so its recovery point was refused afterwards."""
    from cdmw.services import mesh_service

    with monkeypatch.context() as patched:
        patched.setattr(mesh_service, "_draft_holds_only_unfinished_edits", lambda _project: False)
        resumed = _continue_editing(game)
        again = _editor(resumed, tmp_path / "rust-alpha6")
        assert again.recovered_edits_at > 0.0
        again.close()
        _close(resumed)
    descriptor = json.loads((project / "mesh_layer_project.json").read_text(encoding="utf-8"))
    return str(descriptor["current_generation"])


def test_unfinished_edits_a_draft_lost_on_its_second_reopen_come_back(game, tmp_path, monkeypatch):
    """A draft already hit by the bug: its only saved state is the game's file, which a
    close that changed nothing wrote. Its unfinished edits are restored over it."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    project = first.draft_manifest_path.parent / "mesh_layers"
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    saved = _wait_for_recovery(project)
    editor.close()
    _close(first)
    untouched = _orphan_the_recovery_point(game, tmp_path, monkeypatch, project)
    assert read_editor_recovery(project)["base_generation"] == ""

    for attempt in ("second", "third"):
        resumed = _continue_editing(game)
        try:
            assert _first_x(resumed) == pytest.approx(original_x, abs=2e-5)
            again = _editor(resumed, tmp_path / f"rust-{attempt}")
            try:
                assert again.recovery_problem == "", again.recovery_problem
                assert again.recovered_edits_at > 0.0, f"the {attempt} open did not rescue the unfinished edits"
                assert _shadow_x(again) == pytest.approx(original_x + 0.25, abs=2e-5)
            finally:
                again.close()
        finally:
            _close(resumed)
    descriptor = json.loads((project / "mesh_layer_project.json").read_text(encoding="utf-8"))
    assert descriptor["current_generation"] == untouched
    assert read_editor_recovery(project)["generation"] == saved["generation"]

    resumed = _continue_editing(game)
    try:
        last = _editor(resumed, tmp_path / "rust-last")
        assert last.recovered_edits_at > 0.0
        last.finish(_request(last, "finish_request", 2))
        _wait_for_autosave(resumed)
        assert _first_x(resumed) == pytest.approx(original_x + 0.25, abs=2e-5)
        assert read_editor_recovery(project) is None
    finally:
        _close(resumed)


def test_a_draft_that_changed_after_losing_its_edits_still_refuses_them(game, tmp_path, monkeypatch):
    """The rescue is only for a state nobody made: once the draft itself holds a change,
    unfinished edits from before it are refused as before."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    project = first.draft_manifest_path.parent / "mesh_layers"
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    _wait_for_recovery(project)
    editor.close()
    _close(first)
    _orphan_the_recovery_point(game, tmp_path, monkeypatch, project)
    changed = _continue_editing(game)
    _replace_first_x(changed, original_x + 0.5)
    _close(changed)

    resumed = _continue_editing(game)
    try:
        again = _editor(resumed, tmp_path / "rust-again")
        try:
            assert again.recovered_edits_at == 0.0
            assert "made from an earlier state of this draft" in again.recovery_problem
            assert _shadow_x(again) == pytest.approx(original_x + 0.5, abs=2e-5)
        finally:
            again.close()
        assert read_editor_recovery(project) is not None
    finally:
        _close(resumed)

def test_discarding_restored_edits_drops_them_for_good(game, tmp_path):
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    project = first.draft_manifest_path.parent / "mesh_layers"
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    saved = _wait_for_recovery(project)
    editor.close()
    _close(first)

    resumed = _continue_editing(game)
    try:
        again = _editor(resumed, tmp_path / "rust-again")
        assert again.recovered_edits_at > 0.0
        again.cancel()  # Discard
        assert read_editor_recovery(project) is None
        assert not (project / saved["generation"]).exists()
        fresh = _editor(resumed, tmp_path / "rust-fresh")
        try:
            assert fresh.recovered_edits_at == 0.0 and fresh.recovery_problem == ""
            assert _shadow_x(fresh) == pytest.approx(original_x, abs=2e-5)
        finally:
            fresh.cancel()
    finally:
        _close(resumed)


@pytest.mark.parametrize("finished_first", [False, True])
def test_unfinished_edits_made_from_an_earlier_draft_state_are_refused(game, tmp_path, finished_first):
    """The draft moved on after the recovery point was written: restoring it would put
    edits made from another state over the newer one. With and without a state the
    draft had already finished when the editor opened."""
    from cdmw.services.mesh_history_journal import read_editor_recovery

    first = _load(game.entry, game.context, game.drafts, draft_request=MeshDraftRequest())
    original_x = _first_x(first)
    project = first.draft_manifest_path.parent / "mesh_layers"
    if finished_first:
        _finish_move(first, tmp_path / "rust-finished", original_x + 0.1)
        _wait_for_autosave(first)
    editor = _editor(first, tmp_path / "rust-first")
    _move_in_editor(editor, original_x + 0.25)
    recovery = _wait_for_recovery(project)
    assert bool(recovery["base_generation"]) == finished_first
    editor.close()
    _replace_first_x(first, original_x + 0.5)  # the draft itself changes and saves
    _close(first)
    descriptor = json.loads((project / "mesh_layer_project.json").read_text(encoding="utf-8"))
    assert descriptor["current_generation"] != recovery["base_generation"]

    resumed = _continue_editing(game)
    try:
        assert _first_x(resumed) == pytest.approx(original_x + 0.5, abs=2e-5)
        again = _editor(resumed, tmp_path / "rust-again")
        try:
            assert again.recovered_edits_at == 0.0
            assert "made from an earlier state of this draft" in again.recovery_problem
            assert _shadow_x(again) == pytest.approx(original_x + 0.5, abs=2e-5)
        finally:
            again.close()
        assert read_editor_recovery(project) is not None  # refused, never deleted unasked
    finally:
        _close(resumed)
