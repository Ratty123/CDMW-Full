"""End-to-end Mesh Editor and Browse Archives regressions using owned fixtures."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem

from cdmw.models import ModPackageInfo
from cdmw.services import dmm_runtime_mount as dm
from cdmw.services import mesh_pbr_paint_output as pbr
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.local_mesh_source import prepare_local_mesh_source
from cdmw.services.mesh_archive_results import (
    EDITED_RESULT_NOTE,
    RESULT_NOTES,
    prepare_mesh_archive_result,
)
from cdmw.services.mesh_live_texture_output import plan_live_texture_outputs
from cdmw.services.mesh_saved_work_service import _read_index, folder_model_paths
from cdmw.services.mesh_service import MeshService
from cdmw.ui.archive_browser import prefab_inspector_editing as pe
from cdmw.ui.mesh_editor import tab as uitab
from cdmw.ui.mesh_editor import tab_direct_output as dio
from cdmw.ui.mesh_editor.controller import MeshEditorController
from cdmw.ui.mesh_editor.item_set_preparation import open_prepared_item_piece
from cdmw.ui.mesh_editor.local_mesh_drop import _resolve_folder_model
from cdmw.ui.mesh_editor.tab import MeshEditorTab
from cdmw.ui.mesh_editor.tab_reports import MeshEditorReportsMixin
from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin as Mix
from cdmw.workers import mesh_editor_workers as mw
from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker
from tests import test_archive_remote_finder_dialog as fd
from tests import test_local_mesh_open as lo
from tests import test_mesh_archive_results as results
from tests import test_mesh_documents as docs
from tests import test_mesh_live_texture_keeping as lk
from tests import test_mesh_live_texture_output as lt
from tests.test_archive_remote_preview_dependencies import _settle_stamps
from tests.test_mesh_item_set_editing import (
    PART_ATTRIBUTE,
    MeshEditCommand,
    MeshEditSelection,
    _set,
    set_item_set_inclusion,
)
from tests.test_mesh_item_set_preparation import (
    ArchiveAssociationResult,
    ArchiveCatalogueService,
    ItemSetEditorPreparation,
    PrepareEntriesResult,
    _dto,
    _prepared,
    _Service,
)
from tests.test_mesh_rust_archive_texture_launch import _entry

# Use the same real document, archive and mesh fixtures as the individual workflows.
view = docs.view
archive_shell = docs.archive_shell
edited = results.edited
_APP = QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr("cdmw.core.mod_export_history._history_root", lambda: tmp_path / "history")
    monkeypatch.setattr(
        "cdmw.core.mod_export_history._legacy_history_root", lambda: tmp_path / "older"
    )
    monkeypatch.setattr(dm, "_overlay", dm.DmmMountOverlay(tmp_path / "copies"))


def test_changed_secondary_does_not_activate_stale_set(view, archive_shell, tmp_path):
    a = _entry(tmp_path, "upper.pac")
    b = replace(_entry(tmp_path, "lower.pac", offset=8), prepared_sha256="1" * 64)

    def contexts(b):
        return tuple(SimpleNamespace(selected_entry=en) for en in (a, b))

    open_prepared_item_piece(archive_shell, contexts(b), edit_set=True)
    open_prepared_item_piece(
        archive_shell, contexts(replace(b, prepared_sha256="2" * 64)), edit_set=True
    )
    assert view.active.item_set_contexts[1].selected_entry.prepared_sha256 == "2" * 64


def test_background_result_is_version_specific(view, archive_shell, tmp_path):
    a = replace(
        _entry(tmp_path, "upper.pac"),
        prepared_note=EDITED_RESULT_NOTE,
        prepared_sha256="a" * 64,
        prepared_path=tmp_path / "1.pac",
    )
    b = replace(a, prepared_path=tmp_path / "2.pac")
    view.active.open_archive_session(a, item_set_contexts=())
    view.open_new_document().open_archive_session(
        _entry(tmp_path, "other.pac"), item_set_contexts=()
    )
    launch = archive_shell._prepare_mesh_editor_archive_launch(b)
    assert launch or view.active.entry.prepared_path == b.prepared_path


@pytest.mark.parametrize("which", ["DMM", "missingDDS", "pendingIndex", "changedDDS", "changedPAZ", "warm"])
def test_editor_set_cache_revalidates_inputs(tmp_path, which):
    s = _Service()
    prep = ItemSetEditorPreparation(s)
    ready = []
    prep.ready.connect(ready.append)
    from cdmw.domain.archives.catalogue import ArchiveDurableIdentity
    pamt, paz = tmp_path / "0.pamt", tmp_path / "0.paz"
    pamt.write_bytes(b"fixture")
    paz.write_bytes(b"fixture")
    a, b = (replace(_dto(i, name), source_pamt=str(pamt), paz_file=str(paz),
                    identity=ArchiveDurableIdentity(name, str(pamt).casefold(), 0, i * 100))
            for i, name in [(1, "coat.pac"), (2, "coat.dds")])
    en = ArchiveCatalogueService.compatibility_entry(a)
    prep.start(en, (a,))
    s.result_ready.emit(
        "association-1",
        "find_association_candidates",
        ArchiveAssociationResult(
            "session-a", 1, (b,), 1, False, secondary_index_pending=which == "pendingIndex"
        ),
    )
    records = []
    for d in (a, b):
        f = tmp_path / d.path
        f.write_bytes(b"q" * 40)
        records.append(
            replace(
                _prepared(d),
                prepared_path=str(f),
                sha256=hashlib.sha256(f.read_bytes()).hexdigest(),
            )
        )
    s.result_ready.emit(
        "prepare-2", "prepare_entry", PrepareEntriesResult("session-a", tuple(records), 2, 2, 80)
    )
    _settle_stamps(prep._provider)
    if which == "DMM":
        dm.current_overlay().set_enabled(False)
    if which == "missingDDS":
        (tmp_path / b.path).unlink()
    if which == "changedDDS":
        (tmp_path / b.path).write_bytes(b"changed")
    if which == "changedPAZ":
        paz.write_bytes(b"replacement archive")
    if which != "pendingIndex":
        assert len(ready) == 1
        prep.cache_contexts(ready[0], members=(a,))
    else:
        assert not ready
    before = len(s.requests)
    prep.start(en, (a,))
    _settle_stamps(prep._provider)
    QApplication.processEvents()
    reused = len(ready) > 1 and ready[-1][0] is ready[0][0]
    assert reused == (which == "warm")
    assert len(s.requests) == before + (which != "warm")
    prep.cancel()


def build(service, key, entry, root, inherited=(), include=False):
    errors = []
    completed = []
    worker = MeshDirectOutputWorker(
        2,
        service,
        key,
        entry,
        kind="loose_mod",
        output_path=root,
        manager_profile="dmm",
        include_refit_body=include,
        inherited_archive_outputs=inherited,
    )
    worker.completed.connect(lambda i, r: completed.append(r))
    worker.error.connect(lambda i, m: errors.append(m))
    worker.run()
    assert completed and not errors, errors
    return sorted(p.name for p in root.rglob("*.pac"))


def later(result, root, include=False):
    # Reopen the result's primary as a single PAC with earlier edited dependencies.
    # This fixture has eight bones. No game files or renderer are needed.
    asset = result.assets[0]
    svc = MeshService()
    view = svc.open_edit_session(
        svc.load_mesh_bytes(read_archive_entry_data(asset)[0], asset.path, run_roundtrip=True),
        mode="edit",
        load_layer_project=False,
    )
    try:
        svc._session(view.session_id).mesh_asset_inferred_bone_count = 8
        return build(
            svc,
            view.session_id,
            asset,
            root,
            tuple(i for i in result.entries if i.prepared_note in RESULT_NOTES),
            include,
        )
    finally:
        svc.close_edit_session(view.session_id, force_without_saving=True)


def test_exclusion_survives_reopen_and_rebuild(tmp_path):
    source, service, key, context = _set(tmp_path, qualified=True)
    try:
        assert service.apply_command(
            key,
            MeshEditCommand(
                "subdivide", mode="edit", selection=MeshEditSelection.from_maps(source_indices=(0,))
            ),
        ).ok
        set_item_set_inclusion(
            service, key, (getattr(service.working_mesh(key).submeshes[1], PART_ATTRIBUTE),), False
        )
        primary = context.assets[0].entry
        direct = build(service, key, primary, tmp_path / "direct")
        snap = service.capture_export_snapshot(key)
        result = prepare_mesh_archive_result(
            service,
            snap,
            primary,
            tuple((a.entry.identity, (a.entry,)) for a in context.assets),
            tmp_path / "results",
        )
        published = later(result, tmp_path / "later")
        assert direct == ["upper.pac"]
        assert published == direct
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_fitting_reference_never_ships_after_reopen(tmp_path):
    import copy

    from cdmw.services.mesh_item_set_editing import append_item_set_body
    from cdmw.services.mesh_refit_body_sources import (
        is_reference_body_entry,
        local_body_candidate,
        stage_refit_body,
    )
    from tests.test_mesh_refit_worn_set_port import BODY

    source, service, key, context = _set(tmp_path, qualified=True)
    try:
        assert service.apply_command(
            key,
            MeshEditCommand(
                "subdivide", mode="edit", selection=MeshEditSelection.from_maps(source_indices=(0,))
            ),
        ).ok
        primary = context.assets[0].entry
        snap = service.capture_export_snapshot(key)
        local = tmp_path / "local.pac"
        local.write_bytes(source)
        staged = stage_refit_body(local_body_candidate(local, BODY), tmp_path / "refs")
        orig = context.assets[0].source
        body = replace(orig, mesh=copy.deepcopy(orig.mesh), base_mesh=copy.deepcopy(orig.base_mesh))
        body.mesh.path = body.base_mesh.path = BODY
        from cdmw.services.mesh_archive_refit import load_archive_refit_context, save_archive_refit_context
        from cdmw.services.mesh_saved_work_service import entry_from_record, entry_record

        # Older entries carried their source kind in the note alone.
        legacy = replace(staged.entry, reference_only=False)
        assert entry_from_record(entry_record(legacy)).reference_only
        mesh, newctx, indices = append_item_set_body(snap, body, legacy)
        saved = save_archive_refit_context(newctx, tmp_path, None)
        saved["assets"][-1]["entry"].pop("reference_only")
        restored = load_archive_refit_context(saved, tmp_path)
        assert restored.assets[-1].entry.reference_only
        assert restored.assets[-1].entry.prepared_note == legacy.prepared_note
        result = prepare_mesh_archive_result(
            service,
            replace(snap, mesh=mesh, archive_refit_context=newctx),
            primary,
            tuple((a.entry.identity, (a.entry,)) for a in newctx.assets),
            tmp_path / "results",
        )
        assert is_reference_body_entry(staged.entry)
        reference = next(item for item in result.entries if item.identity == staged.entry.identity)
        assert reference.reference_only and reference.prepared_note == legacy.prepared_note
        later(result, tmp_path / "later", True)
        assert not (tmp_path / "later" / BODY).is_file()
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_failed_final_save_keeps_session_or_reports_error(tmp_path, monkeypatch):
    tab = MeshEditorTab(settings=QSettings(str(tmp_path / "tab.ini"), QSettings.IniFormat))
    source, service, key, ctx = _set(tmp_path, qualified=True)
    controller = MeshEditorController(mesh_service=service)
    controller.attach_session(key)
    tab.standalone_controller = controller
    live = tab._ensure_standalone_live_stroke_dispatcher()
    session = service._session(key)
    signals = []
    attempted = []
    tab.status_message_requested.connect(lambda *a: signals.append(a))

    def fail_save(*a, **kw):
        attempted.append("save")
        raise OSError("test disk full")

    try:
        session.mesh_layer_project_path = tmp_path / "draft.json"
        session.revision += 1
        monkeypatch.setattr(service, "_save_mesh_layer_project_locked", fail_save)
        assert not controller.closing_loses_work()
        tab._close_standalone_session_requested()
        assert live.wait_idle(4)
        QApplication.processEvents()
        assert attempted
        assert tab.standalone_controller is controller and not session.closed
        assert any(err and "test disk full" in text for text, err in signals)

        def successful_save(current):
            current.mesh_layer_autosave_saved_key = (current.revision, current.geometry_layer_revision)

        monkeypatch.setattr(service, "_save_mesh_layer_project_locked", successful_save)
        tab._close_standalone_session_requested()
        assert live.wait_idle(4)
        QApplication.processEvents()
        assert live.wait_idle(4)
        assert session.closed and tab.standalone_controller is None
    finally:
        if not session.closed:
            service.close_edit_session(key, force_without_saving=True)
        live.stop()
        tab.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_one_document_change_per_activation(view):
    view.active.open_file("hat.pac", edited=True)
    view.open_new_document().open_file("other.pac", edited=False)
    calls = []
    view.document_changed.connect(calls.append)
    view.set_active(0)
    assert calls == [0]


def test_scope_cannot_outlive_a_replacement_search(tmp_path):
    w = fd._Window()
    d = fd.RemoteArchiveFinderDialog(w)
    try:
        fd._drain()
        s = w.archive_catalogue_service

        def search(rid, idx):
            s.result_ready.emit(
                rid,
                "search_item_catalog",
                fd.ItemCatalogSearchResult("session-a", 1, 0, 72, (fd._row(idx),), ()),
            )
            fd._drain()

        search("search-1", 7)
        d._tree.topLevelItem(0).setSelected(True)
        d._scope_selected(include_related=True)
        d._search_edit.setText("Item 8")
        d._start_search()
        search("search-2", 8)
        assert list(d._rows) == [8]
        s.result_ready.emit(
            "scope-1",
            "scope_item_catalog",
            fd.ItemCatalogScopeResult("session-a", (3, 8), 1, 1, False),
        )
        fd._drain()
        assert not w.archive_remote_bridge.scopes, "old scope survived a new search"
    finally:
        d.close()
        w.close()
        w.deleteLater()


def test_folder_with_same_filename(tmp_path):
    for code, slot in [("0001", "upper"), ("0002", "lower")]:
        path = tmp_path / "files" / code / "character" / "model" / slot / "shared.pac"
        path.parent.mkdir(parents=True)
        path.write_bytes(slot.encode())
    paths = folder_model_paths(tmp_path)
    assert len(paths) == 2
    for virtual in paths:
        actual = _resolve_folder_model(tmp_path, virtual)
        assert actual is not None
        assert actual.read_text() == Path(virtual).parent.name


def test_export_success_after_publication_wins_over_cancel(edited, tmp_path, monkeypatch):
    service, snap, entry, deps = edited
    target = tmp_path / "export.pac"
    worker = mw.MeshRebuildReportWorker(
        70, service, snap.session_id, output_path=target, pac_only=True
    )
    original = mw.atomic_publish_files

    def publishing(files):
        worker.stop()
        original(files)

    monkeypatch.setattr(mw, "atomic_publish_files", publishing)
    msgs = []
    worker.cancelled.connect(lambda i, m: msgs.append(m))
    worker.completed.connect(lambda i, r: msgs.append("complete"))
    worker.error.connect(lambda i, m: msgs.append(m))
    worker.run()
    assert target.is_file() and msgs == ["complete"], (msgs, target.exists())


def test_original_local_mesh_remains_protected_after_reopen(edited, tmp_path, monkeypatch):
    service, snap, entry, deps = edited
    target = tmp_path / "mod" / "character" / "model" / entry.basename
    target.parent.mkdir(parents=True)
    target.write_bytes(snap.original_data)
    local = prepare_local_mesh_source(target).entry
    result = prepare_mesh_archive_result(
        service, snap, local, ((local.identity, (local,)),), tmp_path / "results"
    )
    next_entry = result.assets[0]

    svc = MeshService()
    v = svc.open_edit_session(
        svc.load_mesh_bytes(
            read_archive_entry_data(next_entry)[0], next_entry.path, run_roundtrip=True
        ),
        mode="edit",
        load_layer_project=False,
    )
    try:
        svc._session(v.session_id).mesh_asset_inferred_bone_count = 8
        events = []

        def start(**kw):
            worker = mw.MeshRebuildReportWorker(71, svc, v.session_id, **kw)
            worker.completed.connect(lambda i, r: events.append("exported"))
            worker.error.connect(lambda i, m: events.append(m))
            worker.run()

        host = SimpleNamespace(
            standalone_controller=SimpleNamespace(mesh_service=svc, active_session_id=v.session_id),
            _standalone_action_worker_active=lambda: False,
            _standalone_validation_worker_active=lambda: False,
            _standalone_rebuild_report_worker_active=lambda: False,
            _mesh_direct_output_busy=lambda: False,
            _standalone_replacement_companions_required=lambda: False,
            _standalone_export_validation_ok=lambda: True,
            standalone_export_validation_revision=0,
            settings=SimpleNamespace(value=lambda k, d: d),
            tr=lambda t: t,
            _current_target_entry=lambda: next_entry,
            _start_standalone_rebuild_report_requested=start,
        )
        monkeypatch.setattr(uitab.QFileDialog, "getSaveFileName", lambda *a: (str(target), ""))
        monkeypatch.setattr(uitab.QMessageBox, "warning", lambda *a: events.append(a[-1]))
        MeshEditorReportsMixin._start_standalone_export_pac_requested(host)
        assert target.read_bytes() == snap.original_data, events
    finally:
        svc.close_edit_session(v.session_id, force_without_saving=True)


class Jobs:
    def __init__(self):
        self.queue = []

    def start(self, j):
        self.queue.append(j)


class Host(Mix):
    def __init__(self, live):
        self._live_texture_updates = live

    def _archive_texture_indexes(self):
        return ({lk.GAME: (lt._entry(lk.GAME),)}, {})

    def _parts_in_build(self, **kw):
        return None


@pytest.mark.parametrize(
    "concurrent_edit", [True, False], ids=["newer-brush-stroke", "missing-source"]
)
def test_live_texture_restore(tmp_path, concurrent_edit):
    a, b, folder, _ = lk._document(tmp_path)
    a.push(lk.KEY, lk._image("#0000ff"), send_to_renderer=False)
    b.edited()
    lk._wait(lambda: b.unkept_count() == 0)
    b._pool.waitForDone()
    b.forget()
    pool = Jobs()
    live = lk.LiveTextureUpdates(lambda: None, lambda _: True, pool=pool)
    keeper = lk.LiveTextureKeeper(live, lambda: folder, pool=pool)
    assert keeper.restore(folder)
    host = Host(live)
    host._live_texture_keeping = keeper
    assert host._live_texture_plan().refusals
    if concurrent_edit:
        live.push(lk.KEY, lk._image("#ff0000"))
        keeper.edited()
    try:
        pool.queue[0].run()
        pixel = live.edited_textures()[lk.KEY].pixelColor(0, 0).getRgb()
        if concurrent_edit:
            assert (pixel, keeper.unkept_count()) == ((255, 0, 0, 255), 1)
        else:
            assert pixel == (0, 0, 255, 255)
            plan = Host(live)._live_texture_plan()
            assert plan is not None and (plan.outputs or plan.refusals), (
                "brought back pixels but silently skipped the edited texture"
            )
    finally:
        keeper.forget()


def ov(c):
    return pbr.BakedPbrMaterialOverride(
        part_index=2,
        part_name="Coat_Part",
        material_name="Mat_Coat",
        resolution=8,
        base_color_rgba=np.full((8, 8, 4), c, dtype=np.uint8),
        material_rgba=np.full((8, 8, 4), c + 1, dtype=np.uint8),
        normal_rgba=None,
        emissive_rgba=None,
        has_cutout_alpha=True,
    )


def test_baked_draft_write_failure_preserves_previous_generation(tmp_path, monkeypatch):
    save = pbr._save_rgba_png
    pbr.save_baked_pbr_overrides(tmp_path, {2: ov(100)})

    def fail(path, data):
        if path.name.endswith("_mat.png"):
            raise OSError("Disk full")
        return save(path, data)

    monkeypatch.setattr(pbr, "_save_rgba_png", fail)
    with pytest.raises(OSError):
        pbr.save_baked_pbr_overrides(tmp_path, {2: ov(200)})
    r = pbr.restore_baked_pbr_overrides(tmp_path)[2]
    assert (int(r.base_color_rgba[0, 0, 0]), int(r.material_rgba[0, 0, 0])) == (100, 101)


def test_ambiguous_texture_name_does_not_override_an_explicit_reference(tmp_path):
    root = tmp_path / "mod"
    pac = root / "character/model/1_phm/hero_custom.pac"
    xml = root / "character/modelproperty/1_phm/hero_custom.pac_xml"
    for f in (pac, xml):
        f.parent.mkdir(parents=True, exist_ok=True)
    pac.write_bytes(lo._synthetic_pac_bytes())
    xml.write_text(
        '<Material><Texture path="character/texture/shared.dds" /></Material>', encoding="utf-8"
    )
    for s in ("decoy1", "decoy2"):
        f = root / "character/texture" / s / "shared.dds"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"DDS " + s.encode() + b"\0" * 32)
    prep = lo.prepare_local_mesh_source(pac)
    assert "character/texture/shared.dds" in prep.missing_vanilla_paths
    assert not any(e.path == "character/texture/shared.dds" for e in prep.local_entries)


def test_prefab_review_when_two_rows_refer_to_same_pac():
    tree = QTreeWidget()
    tree.setColumnCount(3)
    p = QTreeWidgetItem(tree, ["model"])
    for i in range(2):
        c = QTreeWidgetItem(
            p, ["mesh", "data", "character/model/old.pac" if i else "character/model/new.pac"]
        )
        c.setData(2, pe.EDIT_ROLE, "character/model/old.pac")
    host = MagicMock()
    host.tree = tree
    host._warning_for.return_value = ""
    host._companion_notes.return_value = []
    host._value_edits = {}
    host._structural_changes = []
    lines, _ = pe.PrefabEditingMixin._pending_changes(host)
    assert len(lines) == 1 and "old file" in str(lines[0])


def test_saved_work_reports_only_written_meshes(tmp_path):
    source, service, key, ctx = _set(tmp_path, qualified=True)
    try:
        assert service.apply_command(
            key,
            MeshEditCommand(
                "subdivide", mode="edit", selection=MeshEditSelection.from_maps(source_indices=(1,))
            ),
        ).ok
        out = tmp_path / "mod"
        saved = tmp_path / "work"
        errors = []
        completed = []
        worker = MeshDirectOutputWorker(
            2,
            service,
            key,
            ctx.assets[0].entry,
            kind="loose_mod",
            output_path=out,
            manager_profile="dmm",
            saved_work_root=saved,
        )
        worker.completed.connect(lambda i, r: completed.append(r))
        worker.error.connect(lambda i, m: errors.append(m))
        worker.run()
        assert completed and not errors, errors
        assert not completed[0].saved_work_error
        files = sorted(f.relative_to(out).as_posix() for f in out.rglob("*.pac"))
        assert files == ["character/lower.pac"]
        assert _read_index(saved)[0]["target_paths"] == files
        from cdmw.services.mesh_saved_work_service import list_saved_work
        row = next(item for item in list_saved_work(saved) if item.is_built_mod)
        assert row.source_archive_path == "character/upper.pac"
        assert row.game_files == tuple(files)
        from cdmw.ui.mesh_editor.saved_work_page import saved_work_game_file_text
        from cdmw.services.mesh_saved_work_service import local_built_mod_mesh_path, prepare_saved_work_launch
        assert saved_work_game_file_text(row) == files[0]
        assert not list_saved_work(saved, path_filter="character/upper.pac")
        assert list_saved_work(saved, path_filter=files[0]) == (row,)
        loose = replace(row, manifest_path=None, has_draft=False)
        assert local_built_mod_mesh_path(loose) == out / files[0]
        opened = prepare_saved_work_launch(saved, loose, ctx.assets[1].entry, edited_note=EDITED_RESULT_NOTE)
        assert opened.selected_entry.path == files[0]
        assert opened.selected_entry.prepared_path.read_bytes() == (out / files[0]).read_bytes()
        from cdmw.services.mesh_saved_work_service import add_built_mod_folder
        other = tmp_path / "other"
        add_built_mod_folder(other, out)
        assert list_saved_work(other)[0].game_files == tuple(files)
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_unvalidated_geometry_is_not_silently_discarded_by_build_mod(tmp_path, monkeypatch):
    source, service, key, ctx = _set(tmp_path, qualified=True)
    try:
        assert service.apply_command(
            key,
            MeshEditCommand(
                "subdivide", mode="edit", selection=MeshEditSelection.from_maps(source_indices=(1,))
            ),
        ).ok
        plan = plan_live_texture_outputs([lt._edit(tmp_path)], {lt.GAME_PATH: (lt._entry(),)})
        out = tmp_path / "output"
        target = ctx.assets[0].entry
        dialog = MagicMock()
        dialog.DialogCode.Accepted = 1
        dialog.exec.return_value = 1
        dialog.manager.currentData.return_value = ("dmm_loose", "loose_mod", "dmm", "dmm")
        dialog.create_zip.isChecked.return_value = dialog.open_folder.isChecked.return_value = (
            dialog.include_body.isChecked.return_value
        ) = False
        dialog.package_info.return_value = ModPackageInfo(
            title="PaintAndChange", version="1", author="Tester"
        )
        dialog.output_path.return_value = out
        dialog.kept_layers.return_value = ()
        dialog.transfer_pac_shape = None
        dialog.jiggle_panel = None
        monkeypatch.setattr(dio, "_mod_export_dialog_class", lambda: lambda *a, **kw: dialog)
        host = SimpleNamespace(
            standalone_controller=SimpleNamespace(mesh_service=service, active_session_id=key),
            standalone_export_validation_revision=None,
            archive_session_dependencies=SimpleNamespace(entries=()),
            mesh_editor_draft_root=tmp_path / "saved",
            settings=MagicMock(),
            status_message_requested=MagicMock(),
            _mesh_output_target=lambda: target,
            _current_target_entry=lambda: target,
            _standalone_export_validation_ok=lambda: False,
            _mesh_direct_output_busy=lambda: False,
            _standalone_action_worker_active=lambda: False,
            _live_texture_plan=lambda **kw: plan,
            _baked_pbr_plan=lambda *a, **kw: None,
            _edited_textures_blocked=lambda p: False,
            _baked_pbr_blocked=lambda p: False,
            _mesh_mod_body_entries=lambda c, e: ((), target),
            _refit_output_panels=lambda *a: None,
        )
        host._session_has_no_mesh_changes = lambda *a, **kw: (
            dio.MeshEditorDirectOutputMixin._session_has_no_mesh_changes(host, *a, **kw)
        )
        calls = []
        host._start_mesh_direct_output_worker = lambda *a, **kw: calls.append(kw)
        monkeypatch.setattr(uitab.QMessageBox, "warning", lambda *a: None)
        assert not host._session_has_no_mesh_changes(host.standalone_controller, key)
        dio.MeshEditorDirectOutputMixin._start_mesh_mod_build_requested(host)
        assert not any(call["textures_only"] for call in calls), (
            "geometry changed without validation and Build Mod chose only the DDS"
        )
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_old_write_cannot_suppress_reopened_session(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    roots = [a, b]
    pool = Jobs()
    sent = []
    errs = []
    live = lk.LiveTextureUpdates(lambda: roots[0], lambda msg: sent.append(msg) or True, pool=pool)
    live.failed.connect(lambda *a: errs.append(a))
    live.push(lk.KEY, lk._image("#ff0000"))
    live.clear()
    roots.pop(0)
    # Session A has gone away before its write job starts.
    a.rmdir()
    live.push(lk.KEY, lk._image("#00ff00"))
    for job in pool.queue:
        job.run()
    live.flush()
    assert len(list(b.rglob("*.dds"))) == 1
    assert not errs and len(sent) == 1, (errs, sent)


def test_control_changed_companions_are_preserved(tmp_path):
    """Dropping every companion would make the exclusion check pass for the wrong reason."""
    source, service, key, context = _set(tmp_path, qualified=True)
    try:
        for index in (0, 1):
            command = MeshEditCommand(
                "subdivide",
                mode="edit",
                selection=MeshEditSelection.from_maps(source_indices=(index,)),
            )
            assert service.apply_command(key, command).ok
        primary = context.assets[0].entry
        direct = build(service, key, primary, tmp_path / "direct")
        snap = service.capture_export_snapshot(key)
        result = prepare_mesh_archive_result(
            service,
            snap,
            primary,
            tuple((a.entry.identity, (a.entry,)) for a in context.assets),
            tmp_path / "results",
        )
        assert direct == ["lower.pac", "upper.pac"]
        assert later(result, tmp_path / "later") == direct
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_control_unambiguous_live_texture_is_written():
    """A missing source should stop only incomplete plans. Known sources must remain writable."""
    live = lk.LiveTextureUpdates(lambda: None, lambda _: True, pool=Jobs())
    original = SimpleNamespace(dds_format="BC5_UNORM", width=8, height=4)
    live.remember_source(
        lk.KEY, lk.LiveTextureSource(game_path=lk.GAME, original=original, role="normal")
    )
    live.push(lk.KEY, lk._image("#ff0000"), send_to_renderer=False)
    plan = Host(live)._live_texture_plan()
    assert len(plan.outputs) == 1 and not plan.refusals
    assert tuple(plan.outputs[0].rgba[0, 0]) == (255, 0, 0, 255)
    assert not plan.outputs[0].rgba.flags.writeable
    second = Host(live)._live_texture_plan()
    assert np.shares_memory(plan.outputs[0].rgba, second.outputs[0].rgba)
    live.push(lk.KEY, lk._image("#00ff00"), send_to_renderer=False)
    assert tuple(plan.outputs[0].rgba[0, 0]) == (255, 0, 0, 255)


def test_painted_parts_keep_their_own_sidecars_through_draft_and_exclusion(tmp_path, monkeypatch):
    from tests.test_mesh_pbr_paint_output import SAMPLE_PAC_XML

    _, service, key, ctx = _set(tmp_path, qualified=True)
    controller = SimpleNamespace(mesh_service=service, active_session_id=key)
    try:
        by_path, overrides = {}, {}
        for index, asset in enumerate(ctx.assets):
            owner, binding = pbr.baked_part_binding(controller, index)
            assert owner == asset.asset_id and binding == asset.source_part_id(0)
            overrides[index] = replace(ov(index), part_index=index, owner_id=owner, owner_part=binding)
            path = pbr.sidecar_xml_path_for_model(asset.entry.path)
            by_path[path.casefold()] = (replace(asset.entry, path=path),)
        monkeypatch.setattr(pbr, "_read_xml_bytes", lambda *_: SAMPLE_PAC_XML.encode())
        pbr.save_baked_pbr_overrides(tmp_path, overrides)
        restored = pbr.restore_baked_pbr_overrides(tmp_path)
        assert pbr.plan_baked_set(None, restored, by_path, include_body=True).blocked
        ambiguous = replace(restored[0], owner_part="0")
        assert pbr.plan_baked_set(controller, {0: ambiguous}, by_path, include_body=True).blocked
        both = pbr.plan_baked_set(controller, restored, by_path, include_body=True)
        assert not both.blocked and {p.xml_path for p in both.plans} == set(by_path)
        assert len(both.outputs) == 2

        # On a subsequent pass an XML file and its maps can be generated files.
        # Keep them additions, with the new paint and no second patch to the same path.
        from cdmw.services.mesh_archive_results import ADDED_RESULT_NOTE

        first = both.plans[0]
        generated = first.outputs[0].base_path
        old_map = replace(first.xml_entry, path=generated, prepared_note=ADDED_RESULT_NOTE)
        old_xml = replace(first.xml_entry, prepared_note=ADDED_RESULT_NOTE)
        worker = MeshDirectOutputWorker(
            1, service, key, ctx.assets[0].entry, kind="loose_mod", output_path=tmp_path / "out",
            manager_profile="dmm", inherited_archive_outputs=(old_xml, old_map),
            baked_pbr_plan=both, texture_work_root=tmp_path / "work",
        )
        monkeypatch.setattr(pbr, "_encode_single_dds", lambda *_a, **_kw: b"DDS " + bytes(140))
        patches = []
        additions = [mw.ArchiveAddRequest.from_template(old_xml, old_xml.path, SAMPLE_PAC_XML.encode()),
                     mw.ArchiveAddRequest.from_template(old_map, generated, b"stale")]
        assert len(worker._merge_baked_pbr_outputs(patches, additions)) == 2
        worker._record_output_paths(patches, additions)
        assert len(worker._built_target_paths) == len(additions) + len(patches) == 6
        assert {p.entry.path for p in patches} == {both.plans[1].xml_path}
        files = {a.path: a.payload_data for a in additions}
        assert generated.encode() in files[old_xml.path] and files[generated].startswith(b"DDS ")
        import json

        worker._write_loose_mod(tuple(patches), b"{}", None, additions=tuple(additions))
        package = tmp_path / "out"
        manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
        assert set(manifest["new_paths"]) == set(files)
        assert all((package / path).read_bytes() == data for path, data in files.items())
        assert all((package / path).is_file() for path in worker._built_target_paths)
        set_item_set_inclusion(service, key, [restored[0].owner_part], False)
        remaining = pbr.plan_baked_set(controller, restored, by_path, include_body=True)
        assert not remaining.blocked and len(remaining.outputs) == 1
        assert "lower.pac_xml" in remaining.plans[0].xml_path
        assert pbr.plan_baked_set(controller, {2: ov(1)}, by_path, include_body=True).blocked
        wrong = pbr.plan_baked_pbr_material_outputs(
            ctx.assets[0].entry, [ov(3)], by_path, parts_in_build=["Coat_Part (lower.pac)"])
        assert not wrong.outputs
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_result_limit_and_removal_keep_open_documents_alive(edited, tmp_path, monkeypatch):
    import gc
    from cdmw.services import mesh_result_storage as storage
    from cdmw.ui.archive_browser.edited_results import ArchiveEditedResultsMixin

    browser = ArchiveEditedResultsMixin()
    browser.shell = SimpleNamespace(_activate_tool_widget=lambda _: None)
    group = browser._build_archive_edited_results()
    root = tmp_path / "results"
    legacy = root / "mesh-result-unmarked"
    legacy.mkdir(parents=True)
    (legacy / "keep").write_text("unowned")
    try:
        result = results._prepare(edited, root)
        browser.add_mesh_editor_result(result)
        path = result.assets[0].prepared_path
        document = replace(result.assets[0])
        del result
        browser._remove_archive_edited_result()
        assert not browser._archive_edited_draft_requests and not browser._archive_edited_contexts
        assert path.is_file()
        monkeypatch.setattr(storage, "MAX_LIVE_BYTES", document.result_lease.size)
        with pytest.raises(ValueError, match="storage limit"):
            results._prepare(edited, root)
        assert path.is_file()
        del document
        gc.collect()
        storage._cleanup.submit(lambda: None).result(timeout=5)
        assert not path.exists()
        assert (legacy / "keep").read_text() == "unowned"
        assert results._prepare(edited, root).assets[0].prepared_path.is_file()
    finally:
        group.deleteLater()


def test_folder_drop_rejects_late_scan_and_opens_exact_file(tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import local_mesh_drop as drop
    import threading
    from PySide6.QtTest import QTest

    shell, tab = SimpleNamespace(), SimpleNamespace()
    folders = [tmp_path / label for label in ("first", "second")]
    for folder in folders:
        file = folder / "files/0001/character/model/shared.pac"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"fixture")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    real = drop.folder_model_files
    opened = []

    def slow(folder, **kwargs):
        if folder == folders[0]:
            started.set()
            try:
                assert release.wait(5)
                return real(folder)
            finally:
                finished.set()
        return real(folder, **kwargs)

    monkeypatch.setattr(drop, "folder_model_files", slow)
    monkeypatch.setattr(drop, "open_local_mesh_file", lambda _, path, **kw: opened.append(path))
    try:
        assert drop.handle_mesh_editor_dropped_paths(shell, tab, folders[:1])
        assert started.wait(3)
        assert drop.handle_mesh_editor_dropped_paths(shell, tab, folders[1:])
    finally:
        release.set()
    assert finished.wait(3)
    for _ in range(100):
        QTest.qWait(10)
        if opened:
            break
    assert opened == [file]
    assert shell._mesh_folder_scan is None


def test_combine_streams_large_loose_files_with_bounded_memory(tmp_path):
    import tracemalloc
    from tests import test_mesh_build_combine as mb
    from cdmw.services import mesh_build_combine_service as combine

    roots = [mb._build(tmp_path, f"build{i}", {path: (b"file", "0001")},
                       companions={f"character/texture/d{i}.dds": bytes([i]) * (8 * 1024**2)})
             for i, path in enumerate([mb.UPPER, mb.SHOULDER])]
    prepared = combine.prepare_mesh_build_combine(roots)
    assert prepared.can_combine
    staged = tmp_path / "staging"
    tracemalloc.start()
    try:
        combine._verify_unchanged(prepared, None, staged)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024**2, peak
    assert sum(file.stat().st_size for file in staged.rglob("*.dds")) == 16 * 1024**2


def test_bridge_reloads_latest_valid_root_and_allows_retry(tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor import blender_bridge_flow as flow
    from cdmw.services.blender_bridge import daemon
    from cdmw.services.blender_bridge.bodies import ArchiveBodies

    roots = [tmp_path / name for name in "abc"]
    for folder in roots:
        folder.mkdir()
    state = flow._Hub()
    state.hub = MagicMock(game_root=str(roots[0]))
    state.bodies = ArchiveBodies(index=["old"])
    state.name_resolver = MagicMock()
    monkeypatch.setattr(flow, "_HUB", state)
    monkeypatch.setattr("cdmw.core.protected_roots.add_game_root", lambda _: None)
    pending = []
    monkeypatch.setattr(flow, "threading", SimpleNamespace(
        Thread=lambda target, **kw: SimpleNamespace(start=lambda: pending.append(target))))
    monkeypatch.setattr(daemon, "_default_archive_loader", lambda path: ([path], lambda _: path))
    for folder in roots[1:]:
        flow._on_hub_config_update({"game_root": str(folder)})
    assert state.bodies.index() == ["old"]
    pending.pop()()
    pending.pop()()
    assert state.bodies.index() == [roots[2]] and state.bodies.read(None) == roots[2]
    assert state.hub.game_root == state.hub.preview_renderer.game_root == str(roots[2])
    with monkeypatch.context() as patch:
        patch.setattr(daemon, "_default_archive_loader", MagicMock(side_effect=OSError("bad root")))
        flow._on_hub_config_update({"game_root": str(roots[1])})
        pending.pop()()
        assert state.hub.game_root == str(roots[2]) and state.bodies.index() == [roots[2]]
    flow._on_hub_config_update({"game_root": str(roots[1])})
    pending.pop()()
    assert state.hub.game_root == state.name_resolver.game_root == str(roots[1])
    assert state.bodies.index() == [roots[1]]


def test_linked_model_passes_the_package_cache_to_the_viewer(tmp_path, monkeypatch):
    from cdmw.ui.archive_browser import reference_preview as ref

    host = MagicMock()
    host._current_archive_preview_result_for_reference_entry.return_value = None
    host.archive_remote_bridge = None
    host._native_preview_package_cache_budget.return_value = (10000, 5000)
    host._native_preview_package_cache_root.return_value = tmp_path / "models"
    host.archive_package_root_edit.text.return_value = ""
    host._archive_model_renderer_backend.return_value = ref.ARCHIVE_MODEL_RENDERER_D3D11
    host.shell._run_utility_task.side_effect = lambda **kw: kw["on_complete"](kw["task"](lambda msg: None))
    result = ref.ArchivePreviewResult(status="ready", preferred_view="model", preview_model=object())
    monkeypatch.setattr(ref, "build_archive_preview_result", lambda *a, **kw: result)
    package = MagicMock(return_value=SimpleNamespace(package_dir=tmp_path / "package"))
    monkeypatch.setattr(ref, "build_or_lookup_dotnet_preview_package_from_model", package)
    entry = SimpleNamespace(path="physics/coat.hkx", basename="coat.hkx", extension=".hkx")
    ref.ArchiveReferencePreviewMixin._open_archive_reference_preview_entry(host, entry)
    assert package.call_args.kwargs["cache_root"] == tmp_path / "models"
    target, shown = host._show_archive_reference_preview_dialog.call_args.args
    assert target is entry and shown.dotnet_preview_package_path == str(tmp_path / "package")


@pytest.mark.parametrize("attribute", ["x", "__text__"])
def test_collision_overlay_receives_edited_root(attribute):
    from xml.etree import ElementTree as ET
    from cdmw.ui.archive_browser import hkx_editor_dialog_collision_part_01 as collision

    state, frame = MagicMock(), MagicMock()
    frame.attr_name = attribute
    frame.root = ET.fromstring("<shape><point x='1'>2 3</point></shape>")
    frame.target = frame.root[0]
    frame.integer_kinds = ()
    frame.raw_value = "7"
    state._format_xml_from_root.side_effect = lambda root: ET.tostring(root, encoding="unicode")
    collision._handle_collision_item_changed_part_032(state, frame)
    state._sync_hkx_edited_overlay_targets.assert_called_once_with(frame.root)
    state._record_dirty_value.assert_called_once()
    state.editor.setPlainText.assert_called_once_with(ET.tostring(frame.root, encoding="unicode"))
    if attribute == "x":
        assert frame.target.get("x") == "7"
    else:
        assert frame.target.text == "2 3" and "__text__" not in frame.target.attrib


def test_preview_sidecar_edit_and_export_agree():
    from cdmw.core.material_sidecar_editor import discover_material_sidecar_values, apply_material_sidecar_edits
    from cdmw.ui.archive_browser import material_sidecar_editor_dialog as dialog

    xml = """<SkinnedMeshMaterialWrapper _subMeshName="cloak">
        <MaterialParameterFloat _name="_brightness" Value="1.2" />
        <MaterialParameterTexture _name="_overlayColorTexture">
            <ResourceReferencePath_ITexture _path="old.dds" />
        </MaterialParameterTexture>
        </SkinnedMeshMaterialWrapper>"""
    rows = {r.parameter_name: r for r in discover_material_sidecar_values(xml)}
    edits = {rows["_brightness"].row_id: "0.75", rows["_overlayColorTexture"].row_id: "new/path.dds"}
    result = dialog.apply_material_sidecar_edits(xml, edits)
    assert result.text == apply_material_sidecar_edits(xml, edits).text
    assert "0.75" in result.text and "new/path.dds" in result.text


def test_invalid_baked_generation_does_not_replace_committed_manifest(tmp_path, monkeypatch):
    original = pbr.save_baked_pbr_overrides(tmp_path, {2: ov(100)})
    before = original.read_bytes()
    monkeypatch.setattr(pbr, "atomic_write_text", MagicMock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        pbr.save_baked_pbr_overrides(tmp_path, {2: ov(220)})
    assert original.read_bytes() == before
    assert pbr.restore_baked_pbr_overrides(tmp_path)[2].base_color_rgba[0, 0, 0] == 100
    assert len(list(original.parent.iterdir())) == 2
