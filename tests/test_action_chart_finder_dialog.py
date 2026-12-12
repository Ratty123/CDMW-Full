"""Search and selection in the character chart finder using synthetic package rows."""

import pytest

from cdmw.services.action_chart_edit_service import CharacterChartRow

pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from cdmw.ui.archive_browser.action_chart_finder_dialog import ActionChartFinderDialog


MAIN = CharacterChartRow("Player_A", "Main", "pc/main", True)
SLOT = CharacterChartRow("Player_A", "Secondary", "pc/upper", False)
INCLUDED = "actionchart/bin__/pc/secondary_idle.paac"


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


def test_hidden_or_deselected_chart_cannot_open_from_the_default_button(qt_app):
    dialog = ActionChartFinderDialog([MAIN, SLOT])
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    package = dialog.tree.topLevelItem(0)
    package.setExpanded(True)
    dialog.tree.setCurrentItem(package.child(0))
    assert dialog.edit_button.isEnabled()
    dialog.tree.clearSelection()
    assert not dialog.edit_button.isEnabled()
    dialog.tree.setCurrentItem(package.child(1))
    package.setExpanded(False)
    assert not dialog.edit_button.isEnabled()
    package.setExpanded(True)
    assert dialog.edit_button.isEnabled()

    dialog.filter_edit.setText("absent")
    assert package.isHidden() and not dialog.edit_button.isEnabled()
    assert dialog.message_label.text() == "No results match the current filters."
    QTest.keyClick(dialog.filter_edit, Qt.Key.Key_Return)
    assert dialog.isVisible() and not dialog.selected_path
    dialog.filter_edit.clear()
    assert not dialog.message_label.text() and not dialog.edit_button.isEnabled()
    assert package.isExpanded() and not package.isHidden()
    dialog.close()


def test_search_matches_terms_across_one_branch_and_keeps_a_slots_includes(qt_app):
    other = CharacterChartRow("Player_B", "Secondary", "pc/upper", False)
    dialog = ActionChartFinderDialog([MAIN, SLOT, other], includes={SLOT.archive_path: (INCLUDED,)})
    package = dialog.tree.topLevelItem(0)
    main, slot = package.child(0), package.child(1)
    included = slot.child(0)
    dialog.filter_edit.setText("player_A Upper")
    assert dialog.tree.topLevelItem(1).isHidden() and main.isHidden()
    assert package.isExpanded() and slot.isExpanded() and not included.isHidden()
    dialog.filter_edit.setText("player_a main idle")
    assert package.isHidden(), "terms from separate slots must not combine"
    dialog.filter_edit.setText("player_A  UPPER idle")
    assert dialog.tree.currentItem() == included and dialog.edit_button.isEnabled()
    dialog.filter_edit.clear()
    assert not package.isExpanded() and not slot.isExpanded()
    assert not dialog.edit_button.isEnabled()


def test_pasted_archive_path_finds_one_editable_chart_and_enter_opens_it(qt_app):
    pasted = INCLUDED.replace("/", "\\").upper()
    dialog = ActionChartFinderDialog(
        [SLOT], available={SLOT.archive_path.upper(), pasted},
        includes={SLOT.archive_path.upper(): (INCLUDED, pasted), INCLUDED: (SLOT.archive_path,)},
    )
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    slot = dialog.tree.topLevelItem(0).child(0)
    assert slot.childCount() == 1 and not slot.child(0).childCount()
    assert slot.toolTip(1) == SLOT.archive_path and slot.child(0).toolTip(1) == INCLUDED
    dialog.filter_edit.setText(pasted)
    assert dialog.tree.currentItem() == slot.child(0) and dialog.edit_button.isEnabled()
    QTest.keyClick(dialog.filter_edit, Qt.Key.Key_Return)
    assert dialog.selected_path == INCLUDED and dialog.result()


def test_pasted_path_selects_the_shared_chart_even_with_several_slots_and_includes(qt_app):
    other = CharacterChartRow("Player_B", "Secondary", SLOT.chart, False)
    dialog = ActionChartFinderDialog([SLOT, other], includes={SLOT.archive_path: (INCLUDED,)})
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    dialog.filter_edit.setText(SLOT.archive_path.replace("/", "\\").upper())
    assert dialog.edit_button.isEnabled() and dialog.tree.currentItem() == dialog.tree.topLevelItem(0).child(0)
    QTest.keyClick(dialog.filter_edit, Qt.Key.Key_Return)
    assert dialog.selected_path == SLOT.archive_path and dialog.result()


def test_missing_includes_and_shared_tables_show_why_they_cannot_be_edited(qt_app):
    shared = CharacterChartRow("Player_A", "Shared", "commonactioninfo", False)
    dialog = ActionChartFinderDialog(
        [SLOT, shared], available={SLOT.archive_path, shared.archive_path},
        includes={SLOT.archive_path: (INCLUDED, shared.archive_path)},
    )
    package = dialog.tree.topLevelItem(0)
    slot = package.child(0)
    assert not dialog.tree.isColumnHidden(2)
    assert slot.child(0).text(2) == "Missing"
    assert slot.child(1).text(2) == package.child(1).text(2) == "Not editable"
    dialog.filter_edit.setText("Player_A")
    for item in (slot.child(0), slot.child(1), package.child(1)):
        assert item.isDisabled()
        dialog.tree.setCurrentItem(item)
        assert not dialog.edit_button.isEnabled()
        dialog.edit_button.click()
        assert not dialog.selected_path


def test_empty_package_list_explains_the_empty_tree(qt_app):
    dialog = ActionChartFinderDialog([])
    assert dialog.message_label.text() == "No action charts found in the current archives."
    assert not dialog.filter_edit.isEnabled() and not dialog.edit_button.isEnabled()
