"""Step 4 (Stats, Perks & Prices): curves, summary card, lazy loading, tabs and companions.

Nonvisual: pure rules, a fake-controller lifecycle for the auto-loader and headless
widget construction with owned synthetic game fixtures.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QPushButton

from cdmw.domain.new_item.stat_curves import apply_curve, bonus_curve, curve_weight, ladder_curve, scale_values
from cdmw.domain.new_item.step4_rules import (
    CANCELLED,
    FAILED,
    LOADING,
    PENDING,
    READY,
    AuthoringIndexQueue,
    ItemSummary,
    filter_perks,
    perk_kind,
    stat_ranges,
    summary_lines,
)
from cdmw.ui.new_item.workflow_header import DEFAULT_STEP_LABELS
from tests.test_independent_item_settings import extended_game  # noqa: F401 - pytest fixture
from tests.test_independent_item_stats import stat_game  # noqa: F401 - pytest fixture


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------- pure rules


def test_step_four_label_names_stats_perks_and_prices():
    assert DEFAULT_STEP_LABELS[3:5] == ("Stats, Perks & Prices", "Visual Effects")


def test_ladder_curves_run_from_first_to_last_and_stay_bounded():
    assert ladder_curve(100, 200, 5, "linear") == (100, 125, 150, 175, 200)
    smooth = ladder_curve(0, 100, 5, "smooth")
    exponential = ladder_curve(0, 100, 5, "exponential")
    assert smooth[0] == exponential[0] == 0 and smooth[-1] == exponential[-1] == 100
    assert smooth[1] < 25 < smooth[3] - 50 + 25 and exponential[2] < 50, "ease-in curves start slower than linear"
    assert all(a <= b for a, b in zip(exponential, exponential[1:]))
    assert ladder_curve(0, 10**12, 3, "linear", maximum=1000) == (0, 1000, 1000)
    assert curve_weight("smooth", 0.5) == 0.5
    with pytest.raises(ValueError):
        ladder_curve(0, 1, 3, "scale")


def test_apply_curve_scale_keeps_absent_levels_and_rejects_bad_input():
    assert scale_values((10, None, 21), 1.5) == (15, None, 32)
    assert apply_curve((10, None, 30), "linear") == (10, 20, 30)
    assert apply_curve((10, 20), "scale", 2.0) == (20, 40)
    with pytest.raises(ValueError):
        apply_curve((10, None, None), "linear")
    with pytest.raises(ValueError):
        scale_values((1,), float("inf"))


def test_bonus_curve_stays_inside_the_shipped_parameter_range():
    assert bonus_curve(1, 9, 5, "linear", 1, 5) == (1, 3, 5, 5, 5)
    assert bonus_curve(3, 3, 1, "smooth", 0, 10) == (3,)
    with pytest.raises(ValueError):
        bonus_curve(1, 2, 3, "linear", 5, 1)


def test_perk_kinds_split_stat_gems_from_abyss_skills():
    entries = ((1, "Swift I", "Stat perk. Faster. Internal ID: Item_Stat_Swift (1)."),
               (2, "Frost Hail", "Ability. Calls hail. Internal ID: Item_Skill_FrostHail (2)."),
               (3, "Odd", "Perk. Unknown."))
    assert [perk_kind(detail) for _key, _label, detail in entries] == ["stat", "skill", "other"]
    assert [key for key, *_ in filter_perks(entries, "stat")] == [1]
    assert [key for key, *_ in filter_perks(entries, "skill")] == [2]
    assert filter_perks(entries, "all") == entries


def test_summary_lines_and_stat_ranges():
    ranges = stat_ranges(["DDD", "Price"], {(0, 0): 10, (1, 0): 40, (0, 1): 5}, 2, [0])
    assert ranges == (("DDD", 10, 40),)
    rows = dict(summary_lines(ItemSummary(name="Blade", levels=2, stat_ranges=ranges, sockets=3, sockets_custom=True,
                                          perks=("Swift I",), bonuses=2, bonus_levels=1, price=250,
                                          price_currency="Copper", companions=1)))
    assert rows["DDD"] == "10 → 40"
    assert rows["Sockets"] == "3 (custom)"
    assert rows["Inherent bonuses"] == "2 across 1 level(s)"
    assert rows["Base price"] == "250 Copper"
    assert rows["Companion rules"] == "1 .cdpatch recipe(s)"
    assert dict(summary_lines(ItemSummary()))["Preinstalled perks"] == "None"


def test_queue_loads_one_at_a_time_withdraws_and_requeues():
    queue = AuthoringIndexQueue()
    queue.want(("item-settings", "bonuses"))
    assert queue.next() == "item-settings"
    queue.started("item-settings")
    assert queue.next() is None, "one load at a time"
    queue.finished("item-settings")
    assert queue.state("item-settings") == READY and queue.next() == "bonuses"
    queue.started("bonuses")
    assert queue.withdraw(keep=()) == "bonuses", "an in-flight load nobody wants is cancelled"
    assert queue.lane_idle() == "bonuses" and queue.state("bonuses") == CANCELLED
    queue.want(("bonuses",))
    assert queue.state("bonuses") == PENDING
    queue.started("bonuses")
    assert queue.lane_idle() == "bonuses" and queue.state("bonuses") == PENDING, "a wanted cancelled load requeues"
    queue.started("bonuses")
    queue.failed("bonuses", "broken")
    assert queue.state("bonuses") == FAILED and queue.next() is None
    queue.retry("bonuses")
    assert queue.next() == "bonuses"
    queue.finished("bonuses")
    queue.reset()
    assert queue.state("bonuses") == PENDING, "a new snapshot reloads every wanted index"
    assert queue.state("item-settings") == "idle", "withdrawn indexes stay unloaded"


# ---------------------------------------------------------------------- auto-loader lifecycle


class _Controller(QObject):
    authoring_index_ready = Signal(str, object)
    authoring_index_failed = Signal(str, str)
    busy_changed = Signal(bool)
    snapshot_ready = Signal()

    def __init__(self):
        super().__init__()
        self.snapshot = object()
        self.busy = False
        self.started = []
        self.cancelled = []

    def start_authoring_index(self, kind):
        if self.busy:
            return False
        self.started.append(kind)
        self.busy = True
        self.busy_changed.emit(True)
        return True

    def cancel_operation(self, lane=""):
        self.cancelled.append(lane)
        return True

    def finish(self, kind, *, error=""):
        self.busy = False
        if error:
            self.authoring_index_failed.emit(kind, error)
        else:
            self.authoring_index_ready.emit(kind, object())
        self.busy_changed.emit(False)


def test_autoloader_starts_off_thread_work_on_demand_and_cancels_when_left(app):
    from cdmw.ui.new_item.authoring_autoload import authoring_autoloader

    controller = _Controller()
    loader = authoring_autoloader(controller)
    assert authoring_autoloader(controller) is loader
    retry = QPushButton("Load inherent bonuses")
    loader.bind_retry_button("bonuses", retry)
    assert retry.isHidden(), "no manual Load button while nothing failed"
    loader.want("step4", ("item-settings", "bonuses"))
    assert controller.started == []
    app.processEvents()
    assert controller.started == ["item-settings"]
    assert loader.queue.state("item-settings") == LOADING
    controller.finish("item-settings")
    app.processEvents()
    assert controller.started == ["item-settings", "bonuses"]
    loader.release("step4")
    assert controller.cancelled == ["authoring-index"], "leaving the step cancels its in-flight load"
    controller.busy = False
    controller.busy_changed.emit(False)
    app.processEvents()
    assert loader.queue.state("bonuses") == CANCELLED
    assert not retry.isHidden() and retry.text() == "Retry loading"
    loader.want("step4", ("bonuses",))
    app.processEvents()
    controller.finish("bonuses", error="The archives changed.")
    assert loader.queue.messages["bonuses"] == "The archives changed."
    assert not retry.isHidden()
    loader.retry("bonuses")
    app.processEvents()
    controller.finish("bonuses")
    assert retry.isHidden() and retry.text() == "Load inherent bonuses"
    controller.snapshot_ready.emit()
    app.processEvents()
    assert controller.started[-1] == "bonuses", "a new snapshot reloads what the visible step wants"
    controller.finish("bonuses")
    loader.stop()
    loader.want("step4", ("item-settings",))
    app.processEvents()
    assert controller.started.count("item-settings") == 1, "a stopped loader starts nothing"


# ---------------------------------------------------------------------- Step 4 widgets


def _stats_panel(tmp_path):
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.panels_stats import StatsPanel
    from cdmw.ui.new_item.state import NewItemDraft
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295, internal_name="Step4", display_names={"eng": "Step Four"})
    panel = StatsPanel(controller)
    panel.rebuild()
    return controller, panel


def test_five_visible_tabs_and_settings_pages_follow_their_group(tmp_path, app, stat_game):
    controller, panel = _stats_panel(tmp_path)
    try:
        views = panel.views
        assert [views.tabText(i).replace("&&", "&") for i in range(views.count())] == [
            "Stats & Prices", "Perks, Sockets & Bonuses", "Repairs & Extraction", "Item Rules",
            "Game Tables / .cdpatch"]
        assert not views.tabBar().isHidden()
        assert [views.isTabVisible(i) for i in range(5)] == [True, True, False, False, False]
        views.advanced_button.click()
        assert all(views.isTabVisible(i) for i in range(5))
        views.advanced_button.click()
        assert not views.isTabVisible(4) and views.currentWidget() is panel._stats_page
        settings = panel.item_settings
        views.setCurrentWidget(settings)
        assert views.advanced_shown(), "opening an advanced page shows the advanced tabs"
        assert views.currentWidget() is panel.rules_page and settings.parent() is panel.rules_page
        pages = settings.pages
        visible = [pages.tabText(i) for i in range(pages.count()) if pages.isTabVisible(i)]
        assert "Repairs" not in visible and "Item rules" in visible
        repairs = next(pages.widget(i) for i in range(pages.count()) if pages.tabText(i) == "Repairs")
        pages.setCurrentWidget(repairs)
        assert views.currentWidget() is panel.crafting_page
        assert settings.parent() is panel.crafting_page and pages.currentWidget() is repairs
        assert [pages.tabText(i) for i in range(pages.count()) if pages.isTabVisible(i)] == ["Repairs", "Extraction"]
        assert pages.count() == 9, "every settings page still exists for compatibility"
        views.setCurrentWidget(panel._game_tables_page)
        assert views.currentWidget() is panel._game_tables_page
    finally:
        panel.deleteLater()


def test_ladder_curve_tool_and_summary_card(tmp_path, app, stat_game):
    controller, panel = _stats_panel(tmp_path)
    try:
        if panel._selected_stat_column_index() < 0:
            panel.new_stat.setCurrentIndex(0)
            panel._add_stat_column()
        column = panel._selected_stat_column_index()
        assert column >= 0, "a stat column to shape"
        draft = controller.draft
        draft.extra_levels = 4
        panel.rebuild()
        levels = len(panel._column_values(column))
        assert levels >= 4, "the curve needs a ladder to shape"
        draft.grid_values[(0, column)] = 100
        draft.grid_values[(levels - 1, column)] = 100 + 10 * (levels - 1)
        panel.curve_mode.setCurrentIndex(panel.curve_mode.findData("linear"))
        panel.curve_button.click()
        assert panel._column_values(column) == [100 + 10 * level for level in range(levels)]
        panel.curve_mode.setCurrentIndex(panel.curve_mode.findData("scale"))
        panel.curve_factor.setValue(2.0)
        panel.curve_button.click()
        assert panel._column_values(column)[0] == 200
        panel.refresh_summary()
        text = panel.summary_card.text()
        assert "Item: Step Four" in text and f"Enhancement levels: {levels}" in text
    finally:
        panel.deleteLater()


def test_adding_a_listed_raw_stat_shows_its_row_instead_of_doing_nothing(tmp_path, app, stat_game):
    controller, panel = _stats_panel(tmp_path)
    try:
        editor = panel.item_settings.stats
        assert editor.statistics.rowCount(), "the fixture lists raw statistics"
        listed = editor._display[-1]
        for combo, value in ((editor.stat_kind, listed.kind), (editor.stat_level, listed.level), (editor.stat_key, listed.key)):
            combo.setCurrentIndex(combo.findData(value))
        editor.statistics.clearSelection()
        editor._add_stat()
        assert controller.draft.stat_settings is None
        assert {index.row() for index in editor.statistics.selectionModel().selectedRows()} == {len(editor._display) - 1}
    finally:
        panel.deleteLater()


def test_the_stats_equipment_carries_are_read_again_for_new_game_data(tmp_path, app):
    controller, panel = _stats_panel(tmp_path)
    try:
        first = controller._equipment_status_keys()
        assert first and controller._equipment_status_keys() is first
        controller.snapshot = None
        assert controller._equipment_status_keys() == frozenset()
    finally:
        panel.deleteLater()


def test_cdpatch_companions_attach_validate_and_round_trip_in_drafts(tmp_path, app, stat_game):
    from cdmw.services import cdpatch_service
    from cdmw.ui.new_item.draft_file import decode_draft, encode_draft
    from tests.test_cdpatch_integration import bags

    controller, panel = _stats_panel(tmp_path)
    try:
        path = tmp_path / "bags.cdpatch"
        cdpatch_service.write_recipe(path, bags())
        assert panel.attach_companion(path)
        assert panel.attach_companion(path), "attaching the same recipe again replaces it"
        assert len(controller.draft.cdpatch_companions) == 1
        assert "1 rule(s)" in panel.companions.item(0).text()
        broken = tmp_path / "broken.cdpatch"
        broken.write_text("{not json", encoding="utf-8")
        assert not panel.attach_companion(broken)
        assert panel.companion_state.text().startswith("Not attached:")
        restored = decode_draft(encode_draft(controller.draft))
        assert restored.cdpatch_companions == controller.draft.cdpatch_companions
        legacy = decode_draft(encode_draft(type(controller.draft)(template_key=1001295)))
        assert legacy.cdpatch_companions == ()
        panel.companions.setCurrentRow(0)
        panel.remove_companion.click()
        assert controller.draft.cdpatch_companions == ()
    finally:
        panel.deleteLater()


def test_socket_unlock_costs_get_named_pickers_and_a_vanilla_cap(tmp_path, app):
    from cdmw.domain.new_item.authoring import SocketSlot
    from cdmw.services.new_item_socket_choices import socket_material_choices
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.socket_editor import SocketEditor
    from cdmw.ui.new_item.state import NewItemDraft
    from tests.test_independent_items import setup_game

    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295)
    choices = socket_material_choices(snapshot)
    assert socket_material_choices(snapshot) is choices, "the choices are cached per snapshot"
    editor = SocketEditor(controller)
    try:
        editor._request_choices()
        app.processEvents()
        editor.customize.setChecked(True)
        editor.count.setValue(1)
        picker = editor.costs.cellWidget(0, 3)
        assert picker is not None and picker.currentData() == controller.draft.socket_slots[0].material_key
        assert choices.materials and choices.vanilla_max_slots >= 1, "the fixture ships a socket unlock"
        if True:
            key, label, _uses = choices.materials[0]
            assert "Money_Copper" in label
            picker.setCurrentIndex(picker.findData(key))
            picker.activated.emit(picker.currentIndex())
            assert controller.draft.socket_slots[0].material_key == key
        key_edit = editor.costs.cellWidget(0, 1)
        rows = picker.count()
        for typed in ("9", "98", "987654"):  # the Material column follows a key typed beside it
            key_edit.setText(typed)
            assert picker.currentData() == controller.draft.socket_slots[0].material_key == int(typed)
        assert picker.count() == rows + 1
        key_edit.setText(str(key))
        assert picker.currentText() == label and picker.count() == rows
        editor.experimental.setChecked(True)
        for count in range(2, 8):  # five or fewer slots on the way up do not end experimental mode
            editor.count.setValue(count)
            assert editor.experimental.isChecked() and len(controller.draft.socket_slots) == count
        controller.draft.socket_slots = tuple(SocketSlot(1, 100) for _ in range(max(choices.vanilla_max_slots, 0) + 1))
        editor.refresh()
        assert "Shipped items use at most 1 slot(s)" in editor.state.text()
    finally:
        editor.deleteLater()
