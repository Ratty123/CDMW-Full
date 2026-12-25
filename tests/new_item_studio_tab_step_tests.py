"""Choices in the item steps: what a click changes, what it keeps and what it asks first."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

from test_new_item_service import OTHER, TEMPLATE

from cdmw.domain.new_item.spec import ItemGroupsChoice, PlacementKind
from cdmw.ui.new_item.state import copied_draft, has_item_work, has_template_work

CAMP = "Store_Camp_Equipment"
MARKET = "Store_Pai_BlackMarket"


class _TabStepsMixin:
    def _answer(self, choice):
        from PySide6.QtWidgets import QMessageBox

        asked = []

        def question(_parent, title, text, *_args, **_kwargs):
            asked.append((title, text))
            return getattr(QMessageBox.StandardButton, choice)

        context = patch("PySide6.QtWidgets.QMessageBox.question", side_effect=question)
        context.start()
        self.addCleanup(context.stop)
        return asked

    # ------------------------------------------------------------------ groups

    def test_choosing_groups_by_hand_starts_from_the_groups_the_item_joins(self) -> None:
        from PySide6.QtCore import Qt

        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        placement, draft = tab.placement_panel, tab.controller.draft
        joined = tuple(sorted(group.key for group in tab.controller.applied_item_groups()))
        self.assertTrue(joined)
        placement.explicit.setChecked(True)
        self.assertEqual(draft.item_groups, ItemGroupsChoice.EXPLICIT)
        self.assertEqual(draft.explicit_item_groups, joined)
        first = placement.group_list.item(0)
        self.assertEqual(first.checkState(), Qt.CheckState.Checked, "the chosen groups are listed first")

    def test_ticking_a_group_updates_the_draft_and_the_summary(self) -> None:
        from PySide6.QtCore import Qt

        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        placement, draft = tab.placement_panel, tab.controller.draft
        placement.explicit.setChecked(True)
        while draft.explicit_item_groups:
            row = next(row for row in range(placement.group_list.count())
                       if placement.group_list.item(row).checkState() == Qt.CheckState.Checked)
            invalidated = []
            tab.controller.plan_invalidated.connect(lambda: invalidated.append(True))
            placement.group_list.item(row).setCheckState(Qt.CheckState.Unchecked)
            self.assertTrue(invalidated)
        self.assertIn("joins no item groups", placement.template_groups.text())
        placement.choose_groups([tab.controller.snapshot.item_groups[0].key])
        self.assertIn(tab.controller.snapshot.item_groups[0].name, placement.template_groups.text())

    def test_another_template_drops_hand_picked_groups(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        tab.placement_panel.explicit.setChecked(True)
        self._answer("Yes")
        tab.prefill_template(OTHER)
        self.assertEqual(tab.controller.draft.explicit_item_groups, ())
        self.assertIsNot(tab.controller.draft.item_groups, ItemGroupsChoice.EXPLICIT)

    # ------------------------------------------------------------------ shops

    def test_not_sold_says_so_while_saved_routes_still_sell_the_item(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        placement = tab.placement_panel
        placement.insert.setChecked(True)
        placement.apply_shop_selection([CAMP, MARKET])
        placement.no_store.setChecked(True)
        self.assertIn("saved shop routes still sell", placement.requirement_note.plain_text())
        routes = placement.shop_routes
        while routes.routes.count():
            routes.routes.setCurrentRow(0)
            routes.remove.click()
        self.assertIsNone(tab.controller.draft.shop_placements, "the shop controls decide again")
        self.assertIn("No current shop placement", placement.requirement_note.plain_text())

    def test_replacing_a_shop_entry_says_that_dmm_cannot_take_it(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        placement = tab.placement_panel
        placement.swap.setChecked(True)
        placement.choose_store(CAMP)
        self.assertIn("DMM cannot replace shop entries", placement.requirement_note.plain_text())
        placement.insert.setChecked(True)
        self.assertNotIn("DMM", placement.requirement_note.plain_text())

    def test_a_store_that_sells_nothing_is_not_offered_and_is_refused(self) -> None:
        from dataclasses import replace

        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        controller = tab.controller
        store = controller.snapshot.store(MARKET)
        self.assertIn(MARKET, {shop.key for shop in controller.shop_choices()})
        object.__setattr__(controller.snapshot, "stores", tuple(
            replace(row, entries=(), buyable_count=0, sellable_count=0) if row is store else row
            for row in controller.snapshot.stores))
        controller.snapshot._contexts.clear()
        self.assertNotIn(MARKET, {shop.key for shop in controller.shop_choices()})
        controller.draft.internal_name, controller.draft.display_names = "Clone_Sword", {"eng": "Clone"}
        tab.placement_panel.insert.setChecked(True)
        tab.placement_panel.choose_store(MARKET)
        codes = {issue.code for issue in controller.validate() if issue.is_error}
        self.assertIn("placement.store_without_lines", codes)

    # ------------------------------------------------------------------ template

    def test_another_template_asks_before_it_clears_work(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        asked = self._answer("No")
        self.assertFalse(tab.controller.has_template_work)
        tab.prefill_template(OTHER)
        self.assertEqual((asked, tab.controller.draft.template_key), ([], OTHER), "nothing to lose, nothing asked")
        tab.controller.draft.max_stack_count = 7
        tab.prefill_template(TEMPLATE)
        self.assertEqual(len(asked), 1)
        self.assertEqual((tab.controller.draft.template_key, tab.controller.draft.max_stack_count), (OTHER, 7))
        self._answer("Yes")
        tab.prefill_template(TEMPLATE)
        self.assertEqual((tab.controller.draft.template_key, tab.controller.draft.max_stack_count), (TEMPLATE, None))

    def test_names_and_shops_are_kept_by_a_template_change_but_count_as_item_work(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        draft = tab.controller.draft
        start = copied_draft(draft)
        self.assertFalse(has_item_work(draft, start))
        draft.display_names["eng"] = "Kept"
        self.assertFalse(has_template_work(draft, start))
        self.assertTrue(has_item_work(draft, start))
        self.assertNotIn("Kept", start.display_names.values())

    def test_a_right_click_does_not_choose_the_template_under_it(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        panel = tab.template_panel
        from PySide6.QtCore import Qt

        panel.filter_edit.clear()
        deadline = time.monotonic() + 5
        while panel.matches.topLevelItemCount() < 2 and time.monotonic() < deadline:
            self.app.processEvents()
        rows = {panel.matches.topLevelItem(row).data(0, Qt.ItemDataRole.UserRole): panel.matches.topLevelItem(row)
                for row in range(panel.matches.topLevelItemCount())}
        other = next(row for key, row in rows.items() if key != TEMPLATE)
        with patch("cdmw.ui.new_item.panels_template.QMenu") as menu:
            panel._show_match_context_menu(panel.matches.visualItemRect(other).center())
        menu.return_value.exec.assert_called_once()
        self.assertEqual(tab.controller.draft.template_key, TEMPLATE)
        self.assertEqual(panel.matches.currentItem().data(0, Qt.ItemDataRole.UserRole), TEMPLATE)

    # ------------------------------------------------------------------ placement

    def test_one_typed_number_places_the_template_model_without_shrinking_it(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        panel, controller = tab.model_panel, tab.controller
        self.assertEqual([spin.value() for spin in panel.scale_spins], [1.0] * 3)
        panel.offset_spins[0].setValue(0.1)
        self.assertEqual(controller.model_placement.scale, (1.0, 1.0, 1.0))
        self.assertAlmostEqual(controller.model_placement.offset[0], 0.1)
        # The fields round what they show; the other values keep what the gizmo gave them.
        exact = controller.model_placement.with_values(scale=(0.123456, 1.0, 1.0))
        controller.set_model_placement(exact)
        panel.offset_spins[1].setValue(0.2)
        self.assertEqual(controller.model_placement.scale, exact.scale)

    def test_another_template_starts_without_the_placement_of_the_last_one(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        panel = tab.model_panel
        panel.scale_spins[0].setValue(2.0)
        self._answer("Yes")
        tab.prefill_template(OTHER)
        self.assertEqual([spin.value() for spin in panel.scale_spins], [1.0] * 3)
        panel.offset_spins[0].setValue(0.1)
        self.assertEqual(tab.controller.model_placement.scale, (1.0, 1.0, 1.0))

    def test_a_template_without_a_model_offers_nothing_to_place_or_import(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        panel = tab.model_panel
        self.assertTrue(panel._placement_available)
        with patch.object(type(tab.controller), "template_entries", lambda _self: ()):
            tab.controller.template_changed.emit(TEMPLATE)
            self.assertFalse(panel._placement_available)
            self.assertFalse(panel.import_button.isEnabled() or panel.export_rig_button.isEnabled())
            self.assertIn("no model that can be changed", panel.model_status.plain_text())
        tab.controller.template_changed.emit(TEMPLATE)
        self.assertTrue(panel._placement_available and panel.import_button.isEnabled())

    # ------------------------------------------------------------------ stats

    def test_clearing_a_stat_gives_the_template_value_back(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        tab.show_step(3)
        table = tab.stats_panel.table
        before = table.item(0, 1).text() if table.item(0, 1) is not None else ""
        self.assertTrue(before)
        table.item(0, 1).setText("5")
        self.assertTrue(tab.controller.draft.grid_values)
        table.item(0, 1).setText("")
        self.assertEqual(table.item(0, 1).text(), before)

    # ------------------------------------------------------------------ continue

    def test_continue_editing_says_on_every_page_why_it_did_not_open(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        messages = []
        tab.status_message_requested.connect(lambda message, error: messages.append((message, error)))
        with patch.object(type(tab.controller), "busy", True):
            tab.continue_item_package(SimpleNamespace(title="Sword"))
        self.assertTrue(messages and messages[-1][1])
        self.assertIn("busy", messages[-1][0])

    def test_opening_another_item_asks_while_one_is_being_worked_on(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        tab.controller.draft.display_names["eng"] = "Unsaved"
        asked = self._answer("No")
        tab.continue_item_package(SimpleNamespace(title="Sword"))
        self.assertEqual(len(asked), 1)
        self.assertIn("Sword", asked[0][1])
        self.assertEqual(tab.controller.draft.display_names["eng"], "Unsaved")

    def test_a_restored_shop_line_is_shown_for_every_placement(self) -> None:
        tab = self._tab()
        tab.prefill_template(TEMPLATE)
        placement, draft = tab.placement_panel, tab.controller.draft
        draft.placement_kind, draft.store_name = PlacementKind.INSERT, CAMP
        draft.unlimited_stock, draft.stock_count = False, 4
        placement.show_draft()
        self.assertTrue(placement.insert.isChecked())
        self.assertEqual((placement.stock_count.value(), draft.stock_count), (4, 4))
        self.assertFalse(placement.unlimited_stock.isChecked())


__all__ = ["_TabStepsMixin"]
