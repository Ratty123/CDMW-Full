"""Headless checks for Mod Management's Conflict Inspector page (plan #6 M2).

The page's worker lifecycle (scan, automatic Layer 2, cancel, stale results, teardown),
the report export, and the page's place in Mod Management whatever
`MOD_FOLDER_TOOLS_ENABLED` says.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from tests.test_dmm_conflict_inspector import PAC, PALOC, Loadout, source, strings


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


@pytest.mark.parametrize("folder_tools", [False, True])
def test_mod_management_shows_the_conflict_inspector_whatever_the_folder_tools_flag(app, monkeypatch, folder_tools):
    monkeypatch.setattr("cdmw.constants.MOD_FOLDER_TOOLS_ENABLED", folder_tools)
    from cdmw.ui.tools.mod_management_advanced import ModManagementPages

    conflicts, health = QWidget(), QWidget()
    pages = ModManagementPages(QWidget(), QWidget(), QWidget(), QWidget(), mounted=QWidget(), conflicts=conflicts,
                               health=health)
    try:
        titles = [pages.tabText(index) for index in range(pages.count())]
        assert "Conflicts" in titles and "After a game update" in titles
        assert not pages.tabBar().isHidden()
        pages.open_page(conflicts)
        assert pages.current_page() is conflicts
    finally:
        pages.deleteLater()


def make_page(loadout):
    from cdmw.ui.tools.conflict_inspector_page import ConflictInspectorPage

    return ConflictInspectorPage(get_game_root=lambda: str(loadout.game), get_dmm_folder=lambda: str(loadout.dmm))


def test_a_scan_fills_the_tree_and_runs_layer_two_on_its_own(app, tmp_path):
    loadout = Loadout(tmp_path)
    a = loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.serve(PAC, source(a, PAC))
    loadout.save()
    page = make_page(loadout)
    try:
        page.start_scan()
        assert pump(app, lambda: page.semantics is not None and not page.jobs.busy)
        assert page.tree.topLevelItemCount() == 1
        item = page.tree.topLevelItem(0)
        assert item.text(0) == PAC and item.text(2) == "Knight" and item.childCount() == 1
        page.tree.setCurrentItem(item)
        assert "Loses: Rogue" in page.details.toPlainText()
        assert page.export_button.isEnabled()
    finally:
        page.request_shutdown()
        page.jobs.wait(2.0)
        page.deleteLater()


def test_the_exported_report_is_sanitized(app, tmp_path, monkeypatch):
    from cdmw.ui.tools import conflict_inspector_page as module

    loadout = Loadout(tmp_path)
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.save()
    out = tmp_path / "share" / "report.md"
    out.parent.mkdir()
    monkeypatch.setattr(module.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
    page = make_page(loadout)
    try:
        page.start_scan()
        assert pump(app, lambda: page.semantics is not None and not page.jobs.busy)
        page.export_button.click()
        text = out.read_text(encoding="utf-8")
        assert "Rogue wins" in text and str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    finally:
        page.request_shutdown()
        page.jobs.wait(2.0)
        page.deleteLater()


def test_cancel_stops_the_scan_and_a_newer_scan_replaces_an_older_one(app, tmp_path, monkeypatch):
    import cdmw.services.dmm_inventory_service as inventory_module
    from cdmw.domain.cancellation import RunCancelled

    loadout = Loadout(tmp_path)
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.mod("Rogue", {PAC: b"ROGUE"})
    loadout.save()
    real = inventory_module.read_dmm_inventory
    gate, stopped = threading.Event(), threading.Event()
    calls = []

    def slow(*args, stop_event=None, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            while not gate.is_set():
                if stop_event is not None and stop_event.is_set():
                    stopped.set()
                    raise RunCancelled("The DMM scan was cancelled.")
                time.sleep(0.005)
        return real(*args, stop_event=stop_event, **kwargs)

    monkeypatch.setattr(inventory_module, "read_dmm_inventory", slow)
    page = make_page(loadout)
    try:
        page.start_scan()
        assert pump(app, lambda: calls) and page.cancel_button.isEnabled()
        page.cancel_button.click()
        assert stopped.wait(2.0) and pump(app, lambda: page.status.text() == "Cancelled.")
        assert page.scan is None and page.tree.topLevelItemCount() == 0

        calls.clear()
        stopped.clear()
        page.start_scan()                       # slow (first call), then replaced:
        assert pump(app, lambda: calls)
        page.dry_run_project(tmp_path / "missing-project")
        assert stopped.wait(2.0), "the older scan stopped"
        assert pump(app, lambda: not page.jobs.busy)
        assert page.scan is None, "the dry-run of a missing project failed; the old scan never landed"
        assert "cdmwproj.json" in page.status.text()
        gate.set()
    finally:
        page.request_shutdown()
        page.jobs.wait(2.0)
        page.deleteLater()


def test_closing_mid_scan_drops_the_late_result(app, tmp_path, monkeypatch):
    import cdmw.services.dmm_inventory_service as inventory_module

    loadout = Loadout(tmp_path)
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save()
    real = inventory_module.read_dmm_inventory
    entered, release = threading.Event(), threading.Event()

    def held(*args, **kwargs):
        entered.set()
        release.wait(2.0)
        return real(*args, **kwargs)

    monkeypatch.setattr(inventory_module, "read_dmm_inventory", held)
    page = make_page(loadout)
    page.start_scan()
    assert entered.wait(2.0)
    page.request_shutdown()
    release.set()
    assert page.jobs.wait(2.0)
    pump(app, lambda: False, timeout=0.1)
    assert page.scan is None
    page.deleteLater()


def test_the_mod_management_tab_hosts_the_page_and_hands_a_merge_to_combine(app, tmp_path, monkeypatch):
    monkeypatch.setattr("cdmw.constants.MOD_FOLDER_TOOLS_ENABLED", False)
    from cdmw.domain.conflicts import dmm_conflict_rules as rules
    from cdmw.services.dmm_conflict_service import Handoff
    from cdmw.ui.new_item import mod_merge_dialog
    from cdmw.ui.tools.mod_management import ModManagementTab

    opened = []
    monkeypatch.setattr(mod_merge_dialog.ModMergeDialog, "open", lambda self: opened.append(self._folder_paths()))
    tab = ModManagementTab(get_package_root=lambda: str(tmp_path))
    try:
        tab.open_page("conflicts")
        assert tab._current_page() is tab.conflicts_page
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        second.mkdir()
        tab._conflict_handoff(Handoff(rules.HANDOFF_MOD_MERGE, "Combine", (str(first), str(second))))
        assert len(opened) == 1 and len(opened[0]) == 2, "Combine opens with both mods, as a separate output"
    finally:
        tab.shutdown()
        tab.deleteLater()
        app.processEvents()


def test_conflicts_looks_where_dmm_is_usually_installed(app, tmp_path, monkeypatch):
    from cdmw.services import dmm_send
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.tools.mod_management import ModManagementTab

    usual = tmp_path / "DMM"
    settings = create_settings(settings_file_path=tmp_path / "mods.cfg")
    window = QWidget()
    window.settings = settings
    tab = ModManagementTab(window=window, get_package_root=lambda: str(tmp_path))
    try:
        assert tab.conflicts_page._get_dmm_folder() == ""
        monkeypatch.setattr(dmm_send, "find_dmm", lambda *_a, **_k: usual)
        assert tab.conflicts_page._get_dmm_folder() == str(usual)
        settings.setValue(dmm_send.DMM_FOLDER_SETTING, "E:/Mods/DMM")
        assert tab.conflicts_page._get_dmm_folder() == "E:/Mods/DMM"
    finally:
        tab.shutdown()
        tab.deleteLater()
        window.deleteLater()
        app.processEvents()


def test_layer_two_shows_a_clean_merge_for_the_selected_file(app, tmp_path, monkeypatch):
    from cdmw.ui.tools import conflict_inspector_page as module

    loadout = Loadout(tmp_path)
    loadout.mod("Fruit", {PALOC: strings(a="Pear", b="Bread")})
    loadout.mod("Bakery", {PALOC: strings(a="Apple", b="Rye")})
    loadout.save()
    page = make_page(loadout)
    shipped = {PALOC: strings(a="Apple", b="Bread")}
    monkeypatch.setattr(module.ConflictInspectorPage, "_game_reader", lambda self, game: shipped.get)
    try:
        page.start_scan()
        assert pump(app, lambda: page.semantics is not None and not page.jobs.busy)
        page.tree.setCurrentItem(page.tree.topLevelItem(0))
        assert "merge cleanly" in page.details.toPlainText()
        assert page.handoff_combo.count() == 1 and page.handoff_button.isEnabled()
    finally:
        page.request_shutdown()
        page.jobs.wait(2.0)
        page.deleteLater()


def test_the_dry_run_deep_link_opens_the_conflict_inspector_on_the_project(tmp_path):
    from types import SimpleNamespace

    from cdmw.ui.mesh_editor.saved_work_bridge import MeshEditorSavedWorkBridgeMixin
    from cdmw.ui.shell.workbench import _LAZY_BRIDGE_ATTRS

    assert _LAZY_BRIDGE_ATTRS["_open_conflict_dry_run"][1] == "MeshEditorSavedWorkBridgeMixin"
    opened, dry_runs, activated = [], [], []
    page = SimpleNamespace(dry_run_project=dry_runs.append)
    tab = SimpleNamespace(open_page=opened.append, workflow=SimpleNamespace(conflicts_page=page))
    container = SimpleNamespace(when_created=lambda show: show(tab))
    window = SimpleNamespace(mod_management_tab=container, _activate_tool_widget=activated.append)
    MeshEditorSavedWorkBridgeMixin._open_conflict_dry_run(window, tmp_path / "project")
    assert activated == [container] and opened == ["conflicts"] and dry_runs == [tmp_path / "project"]
