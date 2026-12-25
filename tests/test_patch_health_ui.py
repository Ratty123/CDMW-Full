"""Headless checks for Mod Management's Patch Health page (plan #6 M3)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tests.test_dmm_conflict_inspector import fingerprint
from tests.test_patch_health import World, context


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def pump(app, condition, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return condition()


def test_audit_preview_and_apply_keep_third_party_mods_unticked_and_untouched(app, tmp_path, monkeypatch):
    from cdmw.services import patch_health_service
    from cdmw.ui.tools.patch_health_page import PatchHealthPage

    world = World(tmp_path)
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    monkeypatch.setattr(patch_health_service, "health_context", lambda game, stop_event=None: context(world.game))
    page = PatchHealthPage(get_game_root=lambda: str(world.game), get_dmm_folder=lambda: str(world.loadout.dmm),
                           get_draft_root=lambda: tmp_path / "drafts")
    third_before = fingerprint(world.third)
    try:
        page.start_audit()
        assert pump(app, lambda: page.audit is not None and not page.jobs.busy)
        rows = {page.tree.topLevelItem(i).text(0): page.tree.topLevelItem(i) for i in range(page.tree.topLevelItemCount())}
        assert rows["Their Strings"].text(1) == "Unknown"
        assert rows["Their Strings"].toolTip(1) == "Unverified Third-Party"
        assert page.audit_button.property("primaryAction") and page.apply_button.isHidden()
        assert not rows["Their Strings"].flags() & Qt.ItemFlag.ItemIsUserCheckable, "a third-party mod cannot be ticked"
        assert not page.preview_button.isEnabled()
        rows["Outfit"].setCheckState(0, Qt.CheckState.Checked)
        assert page.preview_button.isEnabled() and not page.apply_button.isEnabled()
        assert page.preview_button.property("primaryAction") and not page.audit_button.property("primaryAction")
        page.preview_button.click()
        assert pump(app, lambda: page.rebase_plan is not None and not page.jobs.busy)
        assert "Outfit:" in page.details.toPlainText() and page.apply_button.isEnabled()
        rows["Outfit"].setCheckState(0, Qt.CheckState.Unchecked)
        assert page.rebase_plan is None and not page.apply_button.isEnabled(), "changing the ticks voids the preview"
        rows["Outfit"].setCheckState(0, Qt.CheckState.Checked)
        page.preview_button.click()
        assert pump(app, lambda: page.rebase_plan is not None and not page.jobs.busy)
        page.apply_button.click()
        assert pump(app, lambda: "Update finished" in page.status.text())
        assert fingerprint(world.third) == third_before
        assert "navy" in (world.output / "Outfit").joinpath("ui", "xml", "hud.css").read_text()
    finally:
        page.request_shutdown()
        page.jobs.wait(3.0)
        page.deleteLater()


def _finish(page):
    page.request_shutdown()
    page.jobs.wait(3.0)
    page.deleteLater()


def _dmm_wrote(loadout) -> None:
    config = loadout.dmm / "config.json"
    info = config.stat()
    os.utime(config, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


def test_the_audit_runs_again_only_after_the_loadout_changed(app, tmp_path, monkeypatch):
    from cdmw.services import patch_health_service
    from cdmw.ui.tools.patch_health_page import PatchHealthPage

    world = World(tmp_path)
    audits = []

    def read_context(_game, stop_event=None):
        audits.append(1)
        return context(world.game)

    monkeypatch.setattr(patch_health_service, "health_context", read_context)
    root = [""]
    page = PatchHealthPage(get_game_root=lambda: root[0], get_dmm_folder=lambda: str(world.loadout.dmm),
                           get_draft_root=lambda: tmp_path / "drafts")
    try:
        page.refresh_if_needed()
        assert page.status.text() == "Choose the Crimson Desert game folder." and not audits
        root[0] = str(world.game)
        page.refresh_if_needed()
        assert pump(app, lambda: page.audit is not None and not page.jobs.busy)
        page.refresh_if_needed()
        assert not page.jobs.busy and len(audits) == 1
        _dmm_wrote(world.loadout)
        page.refresh_if_needed()
        assert page.jobs.busy
        assert pump(app, lambda: not page.jobs.busy) and len(audits) == 2
    finally:
        _finish(page)


def test_a_failed_rebuild_and_a_report_that_cannot_be_saved_are_named(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QFileDialog

    from cdmw.ui.tools.conflict_inspector_page import ConflictInspectorPage
    from cdmw.ui.tools.patch_health_page import PatchHealthPage

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_k: (str(tmp_path), "")))
    page = PatchHealthPage(get_game_root=lambda: "", get_dmm_folder=lambda: "", get_draft_root=lambda: tmp_path)
    conflicts = ConflictInspectorPage(get_game_root=lambda: "", get_dmm_folder=lambda: "")
    try:
        page._job_finished(1, "apply", ("applied", (
            SimpleNamespace(name="Outfit", message="Rebuilt.", ok=True),
            SimpleNamespace(name="Strings", message="The folder is in use.", ok=False))))
        assert page.status.text() == "Not updated: Strings. The details say why."
        assert "The folder is in use." in page.details.toPlainText()
        for shown in (page, conflicts):
            shown.audit = shown.scan = object()
            monkeypatch.setattr(shown, "report", lambda: {})
            monkeypatch.setattr("cdmw.services.patch_health_service.report_markdown", lambda _document: "")
            monkeypatch.setattr("cdmw.domain.conflicts.dmm_conflict_rules.report_markdown", lambda _document: "")
            shown._export()  # the "file" is a folder
            assert shown.status.text().startswith("Could not save")
    finally:
        _finish(page)
        _finish(conflicts)


def test_the_conflict_page_scans_again_after_dmm_wrote_and_keeps_the_games_file_list(app, tmp_path):
    from tests.test_dmm_conflict_inspector import PAC, Loadout
    from cdmw.ui.tools.conflict_inspector_page import ConflictInspectorPage

    loadout = Loadout(tmp_path)
    loadout.mod("Knight", {PAC: b"KNIGHT"})
    loadout.save()
    page = ConflictInspectorPage(get_game_root=lambda: str(loadout.game), get_dmm_folder=lambda: str(loadout.dmm))
    try:
        page.set_game_root(str(loadout.game))
        page.refresh_if_needed()
        assert pump(app, lambda: page.scan is not None and not page.jobs.busy) and not page.scan.conflicts
        reader = page._game_reader(str(loadout.game))
        page.set_game_root(str(loadout.game))
        page.refresh_if_needed()
        assert not page.jobs.busy and page._game_reader(str(loadout.game)) is reader
        loadout.mod("Rogue", {PAC: b"ROGUE"})
        loadout.save()
        _dmm_wrote(loadout)
        page.refresh_if_needed()
        assert pump(app, lambda: len(page.scan.conflicts) == 1)
        page.set_game_root("")
        assert page._reader is None
    finally:
        _finish(page)
