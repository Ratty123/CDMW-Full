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
