"""Headless Qt checks for the `.cdmwproj` workspace in Drafts & Mods (plan #6 M1).

Construction and wiring, the off-thread job runner (stale results rejected, cancel
stops the job before it writes), and the project panel inside `SavedWorkPage`.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def pump(app, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return condition()


def test_the_runner_delivers_only_the_newest_result_and_a_cancel_stops_the_job(app):
    from cdmw.workers.project_jobs import ProjectJobRunner

    runner = ProjectJobRunner()
    finished, cancelled = [], []
    runner.finished.connect(lambda generation, name, result: finished.append((name, result)))
    runner.cancelled.connect(lambda generation, name: cancelled.append(name))
    release = threading.Event()
    stopped = threading.Event()

    def slow(stop, _log):
        while not release.is_set():
            if stop.is_set():
                stopped.set()
                from cdmw.domain.cancellation import RunCancelled

                raise RunCancelled("stopped")
            time.sleep(0.005)
        return "old"

    runner.start("slow", slow)
    runner.start("fast", lambda _stop, _log: "new")
    assert pump(app, lambda: finished)
    assert stopped.wait(2.0), "starting a newer job stopped the older one"
    release.set()
    assert runner.wait(2.0)
    pump(app, lambda: False, timeout=0.1)
    assert finished == [("fast", "new")], "the stale result was rejected"

    release.clear()
    stopped.clear()
    runner.start("slow", slow)
    assert runner.busy
    runner.cancel()
    assert stopped.wait(2.0) and not runner.busy and cancelled == ["slow"]
    release.set()
    runner.wait(2.0)
    pump(app, lambda: False, timeout=0.1)
    assert finished == [("fast", "new")]
    runner.request_shutdown()
    assert runner.start("late", lambda _s, _l: "x") == 0


def make_project(tmp_path: Path):
    from cdmw.services import cdmwproj_service as svc

    folder = tmp_path / "projects" / "knight"
    project = svc.create_project(folder, "Knight", draft_root=tmp_path / "drafts")
    source = tmp_path / "loose"
    target = source / "character" / "model" / "armour_a.pac"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"KNIGHT")
    project, component = svc.adopt_folder(folder, project, "loose_files", "Armour", source)
    return folder, project, component


def test_the_project_panel_opens_a_project_and_saves_an_enable_toggle_off_thread(app, tmp_path):
    from cdmw.services import cdmwproj_service as svc
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    folder, _project, component = make_project(tmp_path)
    panel = ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts", dmm_folder=lambda: "")
    try:
        assert not panel.build_button.isEnabled() and not panel.export_button.isEnabled()
        panel.refresh_workspaces()
        assert pump(app, lambda: panel.workspace_combo.count() == 2)
        panel.open_project(folder)
        assert pump(app, lambda: panel.table.rowCount() == 1)
        assert panel.table.item(0, 1).text() == "Armour" and panel.build_button.isEnabled()
        assert panel.preset_combo.count() == 2, "all ticked + Full Mod"
        panel.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        assert pump(app, lambda: not svc.open_project(folder).component(component.id).enabled)
        assert pump(app, lambda: not panel.jobs.busy)
        dry = []
        panel.dry_run_requested.connect(dry.append)
        panel.dry_run_button.click()
        assert dry == [folder]
    finally:
        panel.request_shutdown()
        panel.jobs.wait(2.0)
        panel.deleteLater()


@pytest.mark.parametrize("case", ["custom", "two installs", "missing saved"])
def test_send_to_dmm_uses_mod_managements_saved_installation(app, tmp_path, monkeypatch, case):
    import json

    from PySide6.QtCore import QSettings
    from cdmw.services import dmm_send
    from cdmw.ui.new_item import dmm_send_ui
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    chosen, automatic = tmp_path / "custom", tmp_path / "usual"
    for location in (chosen, automatic):
        (location / "library").mkdir(parents=True)
        (location / "DMM.exe").touch()
        (location / "config.json").write_text(json.dumps({"modsPath": "library"}))
    monkeypatch.setattr(dmm_send, "usual_dmm_places", lambda: [] if case == "custom" else [str(automatic)])
    ini = tmp_path / "settings.ini"
    monkeypatch.setattr(dmm_send_ui, "resolve_settings_file_path", lambda: ini)
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    saved = tmp_path / "moved" if case == "missing saved" else chosen
    settings.setValue(dmm_send.DMM_FOLDER_SETTING, str(saved))
    settings.sync()
    folder, project, _ = make_project(tmp_path)
    panel = ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts")
    try:
        panel._show_project(folder, project)
        panel.send_to_dmm.setChecked(True)
        if case == "missing saved":
            assert not panel._dmm_folder()
            responses = iter(["", str(chosen)])
            monkeypatch.setattr(dmm_send_ui.QFileDialog, "getExistingDirectory", lambda *a: next(responses))
            panel.build_button.click()
            assert not panel.jobs.busy and not any((automatic / "library").iterdir())
        else:
            assert Path(panel._dmm_folder()) == chosen
        panel.build_button.click()
        assert pump(app, lambda: not panel.jobs.busy)
        assert (chosen / "library" / "Knight" / "manifest.json").is_file(), panel.status.text()
        assert str(chosen / "library") in panel.status.text()
        assert Path(settings.value(dmm_send.DMM_FOLDER_SETTING)) == chosen
        assert not any((automatic / "library").iterdir())
    finally:
        panel.request_shutdown()
        panel.jobs.wait(2.0)
        panel.deleteLater()


def test_a_cancelled_build_writes_nothing(app, tmp_path, monkeypatch):
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.services import cdmwproj_build
    from cdmw.ui.saved_work import project_panel

    folder, project, _component = make_project(tmp_path)
    started, stopped = threading.Event(), threading.Event()
    executed = []

    def slow_plan(*_args, stop_event=None, **_kwargs):
        started.set()
        while not stop_event.is_set():
            time.sleep(0.005)
        stopped.set()
        raise RunCancelled("The project build was cancelled.")

    monkeypatch.setattr(cdmwproj_build, "plan_build", slow_plan)
    monkeypatch.setattr(cdmwproj_build, "execute_build", lambda *a, **k: executed.append(1))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(project_panel.QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(out)))
    panel = project_panel.ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts", dmm_folder=lambda: "")
    try:
        panel._show_project(folder, project)
        panel.build_button.click()
        assert started.wait(2.0) and panel.jobs.busy and panel.cancel_button.isEnabled()
        panel.cancel_button.click()
        assert stopped.wait(2.0)
        assert pump(app, lambda: panel.status.text() == "Cancelled.")
        assert panel.jobs.wait(2.0)
        assert executed == [] and list(out.iterdir()) == []
        assert panel.build_button.isEnabled()
    finally:
        panel.request_shutdown()
        panel.deleteLater()


def test_drafts_and_mods_hosts_the_project_workspace(app, tmp_path):
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    page = SavedWorkPage(draft_root=tmp_path / "drafts")
    try:
        panel = page.findChild(ProjectWorkspacePanel, "SavedWorkProjectWorkspace")
        assert panel is page.project_workspace
        assert [page.tabs.tabText(index) for index in range(page.tabs.count())] == [
            "Saved work", "Combine into one mod (experimental)"]
        assert page.saved_page.isAncestorOf(page.table) and page.tabs.widget(1) is panel
        assert page._selected_saved_project_id() == ""
    finally:
        page.project_workspace.request_shutdown()
        page.close()
        page.deleteLater()


def test_a_cancelled_write_reports_its_real_outcome(app):
    from cdmw.workers.project_jobs import ProjectJobRunner

    runner = ProjectJobRunner()
    finished, cancelled = [], []
    runner.finished.connect(lambda generation, name, result: finished.append(result))
    runner.cancelled.connect(lambda generation, name: cancelled.append(name))
    committed, release = threading.Event(), threading.Event()

    def write(stop, _log):
        committed.set()  # past the commit point: the write has landed
        release.wait(2.0)
        return "written"

    runner.start("build", write, commits=True)
    assert committed.wait(2.0)
    runner.cancel()
    assert runner.busy and runner.stopping, "a committing job is asked to stop, not abandoned"
    assert runner.start("other", lambda _s, _l: "x") == 0, "nothing supersedes a write mid-commit"
    release.set()
    assert pump(app, lambda: finished)
    assert finished == ["written"] and cancelled == [] and not runner.busy
    runner.request_shutdown()
    runner.wait(2.0)


def test_closing_drafts_and_mods_stops_a_running_project_job(app, tmp_path):
    from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage

    page = SavedWorkPage(draft_root=tmp_path / "drafts")
    started, stopped = threading.Event(), threading.Event()

    def held(stop, _log):
        started.set()
        while not stop.is_set():
            time.sleep(0.005)
        stopped.set()
        from cdmw.domain.cancellation import RunCancelled

        raise RunCancelled("stopped")

    page.project_workspace.jobs.start("build", held)
    assert started.wait(2.0)
    page.request_shutdown()
    assert stopped.wait(2.0)
    page.shutdown()
    assert page.project_workspace.jobs.wait(0.1)
    page.deleteLater()


def test_priority_winner_ui_chooses_and_clears_winner(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from cdmw.services.cdmwproj_service import adopt_folder, create_project
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    mod_a = tmp_path / "mod_a"
    mod_b = tmp_path / "mod_b"
    (mod_a / "files" / "x").mkdir(parents=True)
    (mod_b / "files" / "x").mkdir(parents=True)
    (mod_a / "files" / "x" / "mesh.pac").write_bytes(b"A")
    (mod_b / "files" / "x" / "mesh.pac").write_bytes(b"B")

    proj = create_project(proj_dir, "TestProj", draft_root=tmp_path / "drafts")
    proj, _ = adopt_folder(proj_dir, proj, "loose_files", "Mod Alpha", mod_a)
    proj, _ = adopt_folder(proj_dir, proj, "loose_files", "Mod Beta", mod_b)
    comp_a, comp_b = proj.components[0], proj.components[1]

    panel = ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts")
    try:
        panel.open_project(proj_dir)
        assert pump(app, lambda: panel.project is not None)
        # Check Build detects the non-mergeable collision on x/mesh.pac
        panel.check_button.click()
        assert pump(app, lambda: panel.priority_table.rowCount() == 1 and "blocked" in panel.priority_table.item(0, 1).text().lower())
        assert panel.priority_table.item(0, 0).text() == "x/mesh.pac"
        assert not panel.clear_winner_button.isEnabled()

        panel.priority_table.selectRow(0)
        app.processEvents()
        assert panel.choose_winner_button.isEnabled()
        assert not panel.clear_winner_button.isEnabled()

        monkeypatch.setattr(
            QInputDialog,
            "getItem",
            lambda _parent, _title, _label, items, *_a: (next(i for i in items if comp_b.id in i), True),
        )
        panel.choose_winner_button.click()
        assert pump(app, lambda: panel.project.priority_winners.get("x/mesh.pac") == comp_b.id)
        assert panel.priority_table.item(0, 2).text() == comp_b.title

        # Re-check build: now unblocked and shows Priority winner status
        panel.check_button.click()
        assert pump(app, lambda: "Ready:" in panel.status.text())

        # Clear winner removes override
        panel.priority_table.selectRow(0)
        app.processEvents()
        assert panel.clear_winner_button.isEnabled()
        panel.clear_winner_button.click()
        assert pump(app, lambda: "x/mesh.pac" not in panel.project.priority_winners)
    finally:
        panel.request_shutdown()
        panel.deleteLater()


def test_adding_several_rows_keeps_those_before_a_refused_one(app, tmp_path, monkeypatch):
    from cdmw.services import cdmwproj_service as svc
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    folder, project, _component = make_project(tmp_path)

    def link(place, current, row):
        if row == "broken":
            raise svc.ProjectServiceError("that draft is damaged")
        source = tmp_path / row
        (source / "character").mkdir(parents=True)
        (source / "character" / f"{row}.pac").write_bytes(b"DATA")
        return svc.adopt_folder(place, current, "loose_files", row, source)

    monkeypatch.setattr(svc, "link_saved_work", link)
    rows = ["good", "broken", "later"]
    panel = ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts", selected_rows=lambda: rows)
    try:
        panel._show_project(folder, project)
        panel._add_rows(adopt=False)
        assert pump(app, lambda: not panel.jobs.busy)
        assert panel.status.text() == "that draft is damaged"
        assert [item.title for item in panel.project.components] == ["Armour", "good"]
        assert panel.project == svc.open_project(folder), "the panel shows what is on disk"
    finally:
        panel.request_shutdown()
        panel.jobs.wait(2.0)
        panel.deleteLater()


def test_the_open_project_keeps_its_place_in_the_list_and_its_selection(app, tmp_path):
    """Opening one project no longer empties the list, two of one name can be told apart, a
    project that cannot be opened is not shown as the open one, and Later works twice."""
    from cdmw.services import cdmwproj_service as svc
    from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

    folder, project, component = make_project(tmp_path)
    for title in ("Second", "Third"):
        project, _new = svc.adopt_folder(folder, project, "loose_files", title, tmp_path / "loose")
    twin = tmp_path / "projects" / "copy"
    svc.create_project(twin, "Knight", draft_root=tmp_path / "drafts")
    panel = ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts", dmm_folder=lambda: "")
    try:
        panel.open_project(folder)
        assert pump(app, lambda: panel.table.rowCount() == 3 and not panel.jobs.busy)
        names = [panel.workspace_combo.itemText(i) for i in range(panel.workspace_combo.count())]
        assert len(names) == 3 and len(set(names)) == 3 and all("Knight" in name for name in names[1:])
        assert Path(panel.workspace_combo.currentData()) == folder
        panel.table.selectRow(0)
        for _step in range(2):
            panel.down_button.click()
            assert pump(app, lambda: not panel.jobs.busy)
            assert panel.down_button.isEnabled(), "the moved part is still selected"
        order = sorted(svc.open_project(folder).components, key=lambda item: (item.order, item.id))
        assert [item.title for item in order] == ["Second", "Third", "Armour"]
        assert panel._selected_component_ids() == [component.id]
        (twin / "cdmwproj.json").unlink()
        panel.workspace_combo.setCurrentIndex(panel.workspace_combo.findData(str(twin)))
        panel.open_project(twin)
        assert pump(app, lambda: not panel.jobs.busy)
        assert Path(panel.workspace_combo.currentData()) == folder and panel.project_dir == folder
    finally:
        panel.request_shutdown()
        panel.jobs.wait(3.0)
        panel.deleteLater()


def test_the_offered_export_name_is_one_windows_accepts(app, tmp_path, monkeypatch):
    from dataclasses import replace

    from cdmw.ui.saved_work import project_panel

    folder, project, _component = make_project(tmp_path)
    offered = []
    monkeypatch.setattr(project_panel.QFileDialog, "getSaveFileName",
                        lambda _parent, _title, name, _filter: (offered.append(name), ("", ""))[1])
    panel = project_panel.ProjectWorkspacePanel(draft_root=lambda: tmp_path / "drafts")
    try:
        panel._show_project(folder, replace(project, name='Ships: "v2"'))
        panel._export()
        assert offered == ["Ships_ _v2_.cdmwproj.zip"]
    finally:
        panel.request_shutdown()
        panel.jobs.wait(2.0)
        panel.deleteLater()
