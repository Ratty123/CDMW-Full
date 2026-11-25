"""The studio evolution's new surfaces project into RustNewItemStudioTab's document.

Each new widget is built from standard Qt controls; the projection must list it with
no unsupported control, and a projected edit must reach the widget as a native one.
Nonvisual: the presentation document, not the Rust window.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.ui.new_item.rust_ui_actions import apply_action
from cdmw.ui.new_item.rust_ui_document import PresentationDocument
from tests.test_independent_item_settings import extended_game  # noqa: F401 - pytest fixture
from tests.test_independent_item_stats import stat_game  # noqa: F401 - pytest fixture


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _projected(widget):
    document = PresentationDocument()
    snapshot = document.snapshot(widget)
    return document, snapshot


def _edit(document, root, widget, action, value=None):
    document.snapshot(root)
    identifier = document.registry.identify(widget)
    node = document.registry.current[identifier]
    obj, node = document.registry.resolve(identifier, node["revision"])
    apply_action(document, obj, node, action, value)


class _Host:
    def __init__(self):
        self.calls = []

    def set_effect_stage(self, stage):
        self.calls.append(stage)

    def set_dye_display(self, state):
        self.calls.append(state)


def test_stage_dye_and_appearance_cards_project_without_unsupported_controls(app):
    from cdmw.ui.new_item.appearance_studio import AppearanceStudioCard, DyeTestStudio
    from cdmw.ui.new_item.effect_stage import EffectStageControls
    from cdmw.ui.new_item.item_summary_card import ItemSummaryCard

    host = _Host()
    widgets = (EffectStageControls(lambda: host), DyeTestStudio(lambda: host), AppearanceStudioCard(),
               ItemSummaryCard())
    try:
        for widget in widgets:
            widget.resize(480, 360)
            widget.show()
            _document, snapshot = _projected(widget)
            assert snapshot["unsupported"] == [], (type(widget).__name__, snapshot["unsupported"])
        stage, dyes = widgets[0], widgets[1]
        document = PresentationDocument()
        _edit(document, stage, stage.emitter_light, "toggle", True)
        assert stage.stage.emitter_light and host.calls[-1].emitter_light
        _edit(document, dyes, dyes.enabled, "toggle", True)
        assert host.calls[-1].enabled
    finally:
        for widget in widgets:
            widget.deleteLater()


def test_step4_tabs_and_companions_project(tmp_path, app, stat_game):
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.panels_stats import StatsPanel
    from cdmw.ui.new_item.state import NewItemDraft
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295, internal_name="Projected")
    panel = StatsPanel(controller)
    try:
        panel.resize(1200, 800)
        panel.show()
        panel.rebuild()
        document, projected = _projected(panel)
        assert projected["unsupported"] == []
        text = str(projected["root"])
        for title in ("Combat Stats & Prices", "Perks, Sockets & Bonuses", "Crafting, Repairs & Extraction",
                      "Item Rules & Advanced", "Game Tables / .cdpatch", "Live item summary"):
            assert title in text, title
        panel.views.setCurrentWidget(panel._game_tables_page)
        _document, projected = _projected(panel)
        assert ".cdpatch companion rules" in str(projected["root"])
    finally:
        panel.deleteLater()
