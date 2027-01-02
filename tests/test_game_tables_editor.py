"""The game table editor: loading a table, choosing values, and the draft Create New Item plans from."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core.static_table_records import TableFieldEdit
from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.ui.new_item.game_tables_editor import parse_value
from cdmw.ui.new_item.panels_stats import StatsPanel
from cdmw.ui.new_item.rust_ui_document import PresentationDocument
from cdmw.ui.new_item.state import NewItemDraft
from tests.test_game_table_edits import accelerator, layers  # noqa: F401
from tests.test_independent_items import setup_game


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def panel(tmp_path, app, monkeypatch):
    import cdmw.services.new_item_table_edits as table_edits

    monkeypatch.setattr(table_edits, 'snapshot_layers', lambda _snapshot, table, data=None: layers())
    service, snapshot, _ = setup_game(tmp_path)
    controller = NewItemStudioController(service=service, synchronous=True)
    controller.snapshot = snapshot
    controller.draft = NewItemDraft(template_key=1001295, internal_name='Tables', display_names={'eng': 'Tables'})
    stats = StatsPanel(controller)
    stats.rebuild()
    yield controller, stats
    stats.deleteLater()


def select(table, text):
    for position in range(table.rowCount()):
        if table.item(position, 1 if table.columnCount() == 3 else 0).text() == text:
            table.selectRow(position)
            return
    raise AssertionError(f'{text!r} is not listed')


def test_values_chosen_on_the_game_tables_page_reach_the_spec(panel):
    controller, stats = panel
    editor = stats.game_tables
    assert stats.game_tables_row.isHidden(), "nothing is changed yet, so the row says nothing"
    stats.views.setCurrentWidget(stats._game_tables_page)
    assert stats.views.currentWidget() is stats._game_tables_page

    editor.table.setCurrentIndex(editor.table.findData('inventory'))
    editor.load.click()
    assert editor.rows.rowCount() == 4 and 'exist only in the DLC copy' in editor.message.text()

    select(editor.rows, 'Character')
    select(editor.values, 'Maximum slots')
    assert editor.value.text() == '240' and editor.set.isEnabled()
    editor.value.setText('480')
    editor.set.click()
    assert controller.draft.table_edits == (TableFieldEdit('inventory', 2, '_maxSlotCount', 480),)
    assert controller.current_spec().table_edits == controller.draft.table_edits
    assert stats.game_tables_summary.text().startswith('1 other game table value')
    assert not stats.game_tables_row.isHidden()
    assert editor.values.item(1, 2).text() == '480'

    editor.value.setText('70000')
    editor.set.click()
    assert 'Enter a value from' in editor.message.text()
    assert controller.draft.table_edits[0].value == 480

    select(editor.rows, 'DlcHouse')
    select(editor.values, 'Maximum slots')
    assert not editor.set.isEnabled()

    editor.pending.selectRow(0)
    editor.remove.click()
    assert controller.draft.table_edits == ()
    stats.views.set_advanced_shown(False)
    assert stats.views.currentWidget() is stats._stats_page


def test_the_draft_refills_the_editor_and_the_page_projects(panel):
    controller, stats = panel
    controller.draft.table_edits = (TableFieldEdit('inventory', 1, '_maxSlotCount', 300),)
    stats.rebuild()
    assert stats.game_tables.pending.rowCount() == 1
    assert stats.views.advanced_shown(), "a draft that changes game tables shows its page"

    stats.open_game_tables.click()
    stats.game_tables.load.click()
    document = PresentationDocument()
    snapshot = document.snapshot(stats)
    assert document.unsupported == []

    def tables(node):
        if node.get("kind") == "table":
            yield node
        for child in node.get("children", ()):
            yield from tables(child)

    # The Rust view sizes a table only as a stretched child of a column; tables placed
    # side by side in a row were drawn as one line each.
    stretch = {tuple(column.get("text") for column in node["props"].get("columns", ()))[:1]: node.get("stretch", 0)
               for node in tables(snapshot["root"])}
    assert stretch[("Key",)] > 0 and stretch[("Value",)] > 0


def test_typed_values_follow_the_field_rule():
    from cdmw.core.static_table_records import EDITABLE_FIELDS

    rule = EDITABLE_FIELDS['inventory']['_maxSlotCount']
    assert parse_value(rule, ' 1,200 ') == 1200
    with pytest.raises(ValueError):
        parse_value(rule, '1.5')
    with pytest.raises(ValueError):
        parse_value(rule, str(int(rule.maximum) + 1))


class _Shell:
    def __init__(self):
        self.status = []

    def _background_task_active(self):
        return False

    def set_status_message(self, message, error=False):
        self.status.append((message, error))

    def _run_utility_task(self, *, status_message, task, on_complete=None, on_error=None, task_accepts_cancel=False):
        import threading

        try:
            result = task(lambda _line: None, threading.Event())
        except Exception as exc:  # the shell reports worker errors as text
            on_error(str(exc))
        else:
            on_complete(result)


def test_archive_browser_dialog_writes_the_changed_tables_as_a_dmm_mod(tmp_path, app, monkeypatch):
    from PySide6.QtWidgets import QLineEdit, QMessageBox, QWidget

    import cdmw.ui.archive_browser.game_table_actions as actions
    import cdmw.ui.new_item.dmm_send_ui as dmm_send_ui
    from cdmw.services.game_table_edits import TableModResult

    written = {}

    def write(files, **kwargs):
        written.update(files=files, **kwargs)
        return TableModResult(kwargs['parent'] / kwargs['title'], False, kwargs['title'], tuple(files))

    monkeypatch.setattr(actions, 'archive_table_layers', lambda root, table, **_kw: layers())
    monkeypatch.setattr(actions, 'write_table_edit_mod', write)
    monkeypatch.setattr(actions, 'composed_files', lambda layer: {'inventory.staticinfobody': (None, layer.body)})
    monkeypatch.setattr(dmm_send_ui, 'choose_dmm_mods_folder', lambda _parent: tmp_path / 'mods')
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: None)

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.archive_package_root_edit = QLineEdit(str(tmp_path))

    browser = Browser()
    try:
        assert actions.table_kind('gamedata/binarystaticinfo__/bin/inventory.dlc_01.staticinfoheader') == 'inventory'
        browser._open_game_table_editor(SimpleEntry('gamedata/binarystaticinfo__/bin/inventory.staticinfobody'))
        dialog = browser._game_table_dialog
        editor = dialog.editor
        assert editor.loaded_table() == 'inventory' and not dialog.write.isEnabled()
        select(editor.rows, 'Money')
        select(editor.values, 'Maximum slots')
        editor.value.setText('500')
        editor.set.click()
        assert dialog.write.isEnabled()
        dialog.mod_name.setText('Bigger bags')
        dialog.write.click()
        assert written['title'] == 'Bigger bags' and written['parent'] == tmp_path / 'mods'
        assert written['edits'] == (TableFieldEdit('inventory', 1, '_maxSlotCount', 500),)
        assert browser.shell.status[-1] == ('Wrote game table mod Bigger bags.', False)
    finally:
        browser.deleteLater()


class SimpleEntry:
    def __init__(self, path):
        self.path = path
        self.basename = path.rsplit('/', 1)[-1]


def test_pac_shortcut_edits_one_tag_or_its_exact_shared_slot_and_restores(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLineEdit, QWidget

    import cdmw.ui.archive_browser.game_table_actions as actions
    from cdmw.core.dye_material_tags import DYE_TABLE
    from cdmw.ui.archive_browser.file_menu import file_menu_for
    from tests.test_dye_material_tags import armor, dye_layer, edit

    row = armor()
    layer = dye_layer(row, armor("test_armor_02", index=63))
    monkeypatch.setattr(actions, "archive_table_layers", lambda *args, **kwargs: [layer])

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.archive_package_root_edit = QLineEdit(str(tmp_path))

        def _archive_entry_supports_family_context_actions(self, entry):
            return False

    browser = Browser()
    try:
        entry = SimpleEntry(row.model_path)
        entry.extension = ".pac"
        action = next(item for item in file_menu_for(browser, entry).open if item.text == "Edit Dye Materials...")
        assert "highlighted dye preview can differ" in action.tooltip
        action.run()
        dialog = browser._game_table_dialog
        editor = dialog.editor
        assert dialog.windowTitle() == "Edit Dye Materials"
        # The model's first channel is ready to change.
        assert editor._selected_value()[1] is editor._selected_row().values[0]
        assert editor.loaded_table() == DYE_TABLE and not editor.is_experimental()
        assert editor.rows.rowCount() == 1 and editor._selected_row().key == row.key
        assert editor.values.rowCount() == 4 and dialog.panel.bulk_frame.isHidden()
        editor.values.selectRow(0)
        assert editor.value.isHidden() and not editor.dye_choice.isHidden()
        assert editor.dye_choice.currentText() == "Cloth"
        assert not editor.shared_slot.isHidden() and not editor.shared_slot.isChecked()
        assert "Slot 7" in editor.values.item(0, 0).text()
        assert "Shared slot" in editor.values.item(0, 3).text()
        editor.dye_choice.setCurrentText("Leather")
        editor.set.click()
        assert editor.edits() == (edit(row, 0, "leather"),)
        assert editor.pending.item(0, 3).text() == "Leather" and dialog.write.isEnabled()
        assert editor.values.item(0, 2).text() == "Leather"
        assert "Mixed materials" in editor.values.item(0, 3).text()
        assert "Mixed materials" in editor.values.item(3, 3).text()
        editor.restore.click()
        assert not editor.edits() and editor.dye_choice.currentText() == "Cloth"
        editor.shared_slot.setChecked(True)
        editor.dye_choice.setCurrentText("Metal")
        editor.set.click()
        assert set(editor.edits()) == {edit(row, 0, "metal"), edit(row, 3, "metal")}
        assert editor.values.item(0, 3).text() == "Shared slot"
        assert not editor.shared_slot.isChecked()
        editor.values.selectRow(2)
        # Nothing moves in the row of controls when a channel shares its slot with no other.
        assert not editor.shared_slot.isHidden() and not editor.shared_slot.isEnabled()
        assert "Property 19" in editor.values.item(2, 0).text()
        editor.dye_choice.setCurrentText("Cloth")
        editor.set.click()
        editor.values.selectRow(0)
        editor.shared_slot.setChecked(True)
        editor.restore.click()
        assert editor.edits() == (edit(row, 2, "cloth"),)
        browser._open_game_table_editor(SimpleEntry("character/other/test_armor.pac"))
        assert editor.rows.rowCount() == 0 and not editor.set.isEnabled()
        assert "No matching dye record" in editor.message.text()
        assert editor.edits() == (edit(row, 2, "cloth"),)
        # The empty list says so itself, once, and its button leads on.
        assert not editor.no_rows.panel.isHidden() and editor.message.isHidden()
        assert not editor.dye_choice.isHidden() and not editor.dye_choice.isEnabled()
        editor.no_rows.panel.button.click()
        assert editor.rows.rowCount() == 2
        assert editor.no_rows.panel.isHidden() and not editor.message.isHidden()
        editor.search.setText("inner strap")
        assert editor.rows.rowCount() == 2
        editor.set_index(actions.load_table_index("inventory", layers()))
        assert editor.dye_choice.isHidden() and not editor.value.isHidden()
        assert dialog.windowTitle() == "Edit Game Table Values"
    finally:
        browser.close()
        browser.deleteLater()


def test_adjust_cloth_shading_is_optional_and_reviews_one_dmm_export(app, tmp_path, monkeypatch, accelerator):
    from PySide6.QtWidgets import QLineEdit, QMessageBox, QWidget

    from cdmw.services import dmm_send, settings_service
    from cdmw.ui.archive_browser import game_table_actions as actions
    from cdmw.ui.new_item import dmm_send_ui
    from tests.test_dye_cloth_mask import contents, sample, xml

    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))
    row, layer, sidecar, edits = sample(tmp_path)
    parent = tmp_path / "mods"
    folder = parent / "Carmine"
    monkeypatch.setattr(actions, "archive_table_layers", lambda *args, **kwargs: [layer])
    monkeypatch.setattr(dmm_send_ui, "choose_dmm_mods_folder", lambda dialog: parent)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(settings_service, "resolve_settings_file_path", lambda: tmp_path / "settings.ini")
    monkeypatch.setattr(dmm_send, "find_dmm", lambda *args: None)
    monkeypatch.setattr(actions.QFileDialog, "getExistingDirectory", lambda *args: str(folder))
    confirmations, waiting = [], []

    def confirm(box):
        confirmations.append(box.informativeText())
        return QMessageBox.Cancel if len(confirmations) == 1 else QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.shell._run_when_background_idle = lambda callback, **kwargs: waiting.append(callback)
            self.archive_package_root_edit = QLineEdit(str(tmp_path / "game"))
            self.archive_entries = (sidecar,)

    browser = Browser()
    try:
        browser._open_game_table_editor(SimpleEntry(row.model_path))
        dialog = browser._game_table_dialog
        editor, check = dialog.editor, dialog.adjust_cloth_shading
        assert not check.isHidden() and not check.isEnabled() and not check.isChecked()
        editor.field_search.setText("top")
        editor.values.selectRow(0)
        editor.shared_slot.setChecked(True)
        editor.dye_choice.setCurrentText("Metal")
        editor.set.click()
        assert set(editor.edits()) == set(edits) and check.isEnabled() and not check.isChecked()
        dialog.mod_name.setText("Carmine")
        check.click()
        assert not dialog.export_loose_button.isEnabled()
        # A checked export must never quietly fall back to a table-only mod.
        with monkeypatch.context() as no_match:
            errors = []
            no_match.setattr(editor, "show_error", errors.append)
            no_match.setattr("cdmw.services.dye_cloth_mask.prepare_cloth_shading", lambda *a, **k: ())
            dialog.write.click()
            waiting.pop()()
            assert len(errors) == 1 and "No matching cloth mask" in errors[0]
            assert not confirmations and not folder.exists()
        dialog.write.click()
        waiting.pop()()
        assert "top · R · 1 → 0" in confirmations[0] and "trim · R · 3 → 2" in confirmations[0]
        assert not folder.exists()
        dialog.write.click()
        check.click()
        waiting.pop()()
        assert len(confirmations) == 1 and dialog.export_loose_button.isEnabled()
        check.click()
        dialog.write.click()
        dialog.reject()
        waiting.pop()()
        assert len(confirmations) == 1 and not folder.exists()
        browser._open_game_table_editor(SimpleEntry(row.model_path))
        dialog.write.click()
        waiting.pop()()
        assert list(parent.iterdir()) == [folder]
        manifest, data = contents(folder)
        assert len(data) == 3 and data[sidecar.path] == xml(0, 2)
        assert manifest["adjust_cloth_shading"] and manifest["cdpatch_recipes"]
        editor.set_edits(())
        assert not check.isEnabled() and not check.isChecked()
        dialog.open_mod_button.click()
        assert check.isChecked() and set(editor.edits()) == set(edits)
        # Replacing the combined mod with the option off needs no material lookup.
        browser.archive_entries = ()
        check.click()
        dialog.write.click()
        assert len(contents(folder)[1]) == 2 and len(confirmations) == 2
        dialog.open_mod_button.click()
        assert not check.isChecked()
        editor.set_edits(())
        editor.set_index(actions.load_table_index("inventory", layers()))
        assert check.isHidden()
    finally:
        browser.close()
        browser.deleteLater()


# -- many changes at once (Speed & Prefabs' Game tables page) --------------------------------


def test_many_changes_merge_once_keep_their_labels_and_go_together(app):
    from cdmw.services.game_table_speed import scale_speed_rows
    from cdmw.ui.archive_browser.game_table_actions import GameTableEditPanel
    from cdmw.ui.new_item.game_tables_editor import GameTablesEditor
    from tests.test_game_table_edits import _ai_index

    assert GameTableEditPanel().scale_button is None  # Edit Game Table Values has no multiply row
    assert GameTableEditPanel(side_by_side=True).scale_button is None
    plain = GameTablesEditor(include_speed=True)
    assert plain.rows_layout is None and plain.pending_box is None

    panel = GameTableEditPanel(side_by_side=True, bulk=True)
    editor = panel.editor
    assert not panel.scale_button.isEnabled() and panel.scale_field.count() == 0  # no table loaded yet
    index = _ai_index([(key, f"AIMove_{name}", True, [(5.0, 3.5, 180.0), (8.0, 6.0, 90.0)])
                       for key, name in enumerate(("Bear", "Boar", "Deer"), start=1)])
    editor.set_index(index)
    assert [panel.scale_field.itemText(n) for n in range(panel.scale_field.count())] == [
        "Move and minimum speed", "Turn speed"]
    assert panel.scale_button.text() == "Add 3 matching rows" and not panel.write.isEnabled()
    editor.search.setText("b")
    assert panel.scale_button.text() == "Add 2 matching rows"
    editor.search.setText("wolf")
    assert panel.scale_button.text() == "Add 0 matching rows" and not panel.scale_button.isEnabled()
    editor.search.setText("")

    emitted = []
    editor.edits_changed.connect(emitted.append)
    panel.scale_factor.setValue(1.5)
    panel.scale_button.click()
    assert len(emitted) == 1 and len(editor.edits()) == 12 and panel.write.isEnabled()
    assert editor.message.text() == "12 values in 3 rows added to Changes in this mod."
    assert editor.pending_box.title() == "Changes in this mod (12)"
    assert editor.pending.item(0, 1).text() == "AIMove_Bear (1)"
    assert editor.pending.item(0, 2).text() == "Speed entry 1: minimum move speed"
    panel.scale_button.click()  # the game's value is multiplied: pressing twice does not stack
    assert len(editor.edits()) == 12 and {edit.value for edit in editor.edits()} == {7.5, 5.25, 12.0, 9.0}

    editor.clear_index()  # another table loads: the changes keep their row and value texts
    assert editor.pending.item(0, 2).text() == "Speed entry 1: minimum move speed"
    assert not panel.scale_button.isEnabled()
    editor.set_index(index)

    editor.pending.selectRow(0)
    editor.pending.selectionModel().select(
        editor.pending.model().index(1, 0),
        editor.pending.selectionModel().SelectionFlag.Select | editor.pending.selectionModel().SelectionFlag.Rows)
    editor.remove.click()
    assert len(editor.edits()) == 10

    panel.scale_field.setCurrentIndex(1)
    panel.scale_factor.setValue(2.0)
    asked = []
    panel.confirm_bulk = lambda count: asked.append(count) or False
    import cdmw.ui.archive_browser.game_table_actions as actions

    limit, actions.BULK_ASK_ABOVE = actions.BULK_ASK_ABOVE, 5
    try:
        assert not panel.add_scaled_rows() and asked == [6] and len(editor.edits()) == 10  # the answer was no
    finally:
        actions.BULK_ASK_ABOVE = limit
    assert panel.add_scaled_rows() and len(editor.edits()) == 16

    panel.scale_field.setCurrentIndex(0)
    panel.scale_factor.setValue(1.0)  # back at the game's values: the move changes are taken back
    panel.scale_button.click()
    assert len(editor.edits()) == 6 and editor.message.text() == "12 values are back at the game's value."
    assert scale_speed_rows(index, choice="turn", factor=2.0).edits == editor.edits()
    panel.deleteLater()


def test_dialog_opens_non_curated_tables_supports_raw_float_display_names_readonly_and_bulk(tmp_path, app, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QLineEdit, QMessageBox, QWidget

    import cdmw.ui.archive_browser.game_table_actions as actions
    from cdmw.domain.game_tables.value_codec import encode_raw
    from cdmw.services.game_table_edits import TableLayer, load_table_index
    from tests.compact_item_fixtures import table
    from tests.test_static_table_records import minimal_record

    raw_a, width = minimal_record("aidialogtypeinfo", 5, "AIDialog_Walk")
    raw_b, _ = minimal_record("aidialogtypeinfo", 6, "AIDialog_Run")
    ab, ah = table([(5, raw_a), (6, raw_b)], width=width)
    ai_layers = [TableLayer("aidialogtypeinfo", ah, ab)]
    inv_layers = layers()

    monkeypatch.setattr(actions, "archive_table_layers", lambda root, tbl, **_kw: ai_layers if tbl == "aidialogtypeinfo" else inv_layers)
    monkeypatch.setattr(actions, "load_table_display_names", lambda root, tbl, _layers, **_kw: {5: "Casual Walk"} if tbl == "aidialogtypeinfo" else {1: "Coin Purse"})
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.archive_package_root_edit = QLineEdit(str(tmp_path))

    browser = Browser()
    try:
        # 1. Opening a non-curated decoded table auto-enables and locks All safe values (Experimental)
        browser._open_game_table_editor(SimpleEntry("gamedata/binarystaticinfo__/bin/aidialogtypeinfo.staticinfobody"))
        dialog = browser._game_table_dialog
        editor = dialog.editor
        assert dialog.panel.scale_button is None
        assert editor.loaded_table() == "aidialogtypeinfo"
        assert editor.is_experimental() is True
        assert editor.experimental_toggle is not None and not editor.experimental_toggle.isEnabled()

        # Localized display name appears and filters via search
        row_texts = [editor.rows.item(i, 1).text() for i in range(editor.rows.rowCount())]
        assert any("Casual Walk (AIDialog_Walk)" == t for t in row_texts)
        editor.search.setText("Casual")
        assert editor.rows.rowCount() == 1
        editor.rows.selectRow(0)

        # Field filter & raw Float (32-bit) switcher
        editor.field_search.setText("limitDistance")
        assert editor.values.rowCount() == 1
        editor.values.selectRow(0)
        assert editor.raw_mode_combo.isVisible()
        float_idx = editor.raw_mode_combo.findData("float32")
        editor.raw_mode_combo.setCurrentIndex(float_idx)
        editor.value.setText("1.5")
        assert "Raw u32: 1069547520" in editor.raw_preview_label.text()
        editor.set.click()
        assert editor.edits() == (TableFieldEdit("aidialogtypeinfo", 5, "_limitDistance", encode_raw("1.5", 4, "float32")),)
        assert editor.values.item(0, 2).text() == "1.5 (raw: 1069547520)"

        # Unshown GameTablesEditor(full_editor=True) still supports raw mode switching & encoding
        unshown = actions.GameTablesEditor(include_speed=True, side_by_side=True, full_editor=True)
        try:
            unshown.set_index(load_table_index("aidialogtypeinfo", ai_layers, experimental=True))
            unshown.rows.selectRow(0)
            unshown.field_search.setText("limitDistance")
            unshown.values.selectRow(0)
            assert not unshown.raw_mode_combo.isHidden()
            unshown.raw_mode_combo.setCurrentIndex(unshown.raw_mode_combo.findData("float32"))
            unshown.value.setText("1.5")
            unshown.set.click()
            # Row 0 sorts alphabetically: AIDialog_Run (key=6) before AIDialog_Walk (key=5)
            assert unshown.edits() == (
                TableFieldEdit("aidialogtypeinfo", 6, "_limitDistance", encode_raw("1.5", 4, "float32")),
            )
        finally:
            unshown.deleteLater()

        # Toggle Show read-only fields on inventory (where _name / _coolTime etc. are read-only)
        editor.field_search.clear()
        editor.search.clear()
        browser._show_game_table(dialog, "inventory")
        assert editor.experimental_toggle.isEnabled()
        editor.rows.selectRow(0)
        curated_count = editor.values.rowCount()
        editor.show_readonly_toggle.setChecked(True)
        assert editor.values.rowCount() > curated_count
        # Selecting a read-only row keeps Set disabled
        editor.values.selectRow(editor.values.rowCount() - 1)
        assert not editor.set.isEnabled()

        # Inline general bulk bar applies edits across matching rows
        bulk_idx = next(
            i for i in range(dialog.bulk_field.count())
            if dialog.bulk_field.itemData(i).field_name == "_maxSlotCount"
        )
        dialog.bulk_field.setCurrentIndex(bulk_idx)
        dialog.bulk_op.setCurrentIndex(dialog.bulk_op.findData("multiply"))
        dialog.bulk_value.setText("2")
        dialog.bulk_max.setText("500")
        assert dialog.bulk_apply_button.isEnabled()
        assert "Samples:" in dialog.bulk_preview_label.text()
        dialog.bulk_apply_button.click()
        assert any(e.table == "inventory" and e.target == "_maxSlotCount" and e.value == 480 for e in editor.edits())

        # Export Loose Files writes game-relative paths
        loose_dir = tmp_path / "loose_export"
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(loose_dir))
        monkeypatch.setattr(actions, "composed_files", lambda layer: {f"gamedata/binarystaticinfo__/bin/{layer.stem}.staticinfobody": (None, layer.body)})
        dialog.export_loose_button.click()
        assert (loose_dir / "gamedata" / "binarystaticinfo__" / "bin" / "inventory.staticinfobody").is_file()
        assert (loose_dir / "gamedata" / "binarystaticinfo__" / "bin" / "aidialogtypeinfo.staticinfobody").is_file()

        # Write DMM Mod embeds cdpatch_recipes in manifest_extra
        import cdmw.services.dmm_send as dmm_send
        import cdmw.ui.new_item.dmm_send_ui as dmm_send_ui
        from cdmw.services.game_table_edits import TableModResult

        dmm_dir = tmp_path / "DMM"
        (dmm_dir / "mods").mkdir(parents=True)
        (dmm_dir / "DMM.exe").write_bytes(b"")
        written = {}

        def fake_write(files, **kwargs):
            written.update(files=files, **kwargs)
            return TableModResult(kwargs["parent"] / kwargs["title"], False, kwargs["title"], tuple(files))

        monkeypatch.setattr(dmm_send_ui, "choose_dmm_mods_folder", lambda _p: dmm_dir / "mods")
        monkeypatch.setattr(actions, "write_table_edit_mod", fake_write)
        dialog.mod_name.setText("Mixed Table Mod")
        dialog.write.click()
        assert "manifest_extra" in written
        assert "cdpatch_recipes" in written["manifest_extra"]
        assert written["manifest_extra"]["cdpatch_recipes"][0]["experimental_scalars"] is True

        # Open Existing Mod reloads saved edits, title, and experimental mode
        mod_dir = tmp_path / "Saved Mod"
        mod_dir.mkdir()
        (mod_dir / "manifest.json").write_text(
            '{"title": "Saved Mod", "table_edits": [{"table": "aidialogtypeinfo", "key": 5, "target": "_limitDistance", "value": 1069547520}]}',
            encoding="utf-8",
        )
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(mod_dir))
        dialog.open_mod_button.click()
        assert dialog.mod_name.text() == "Saved Mod"
        assert editor.edits() == (TableFieldEdit("aidialogtypeinfo", 5, "_limitDistance", 1069547520),)
        assert editor.loaded_table() == "aidialogtypeinfo"

        # Stale-generation & dialog-close safety: late worker completion must be dropped
        stale_calls = []

        class _DeferredShell(_Shell):
            def _run_utility_task(self, *, status_message, task, on_complete=None, on_error=None, task_accepts_cancel=False):
                stale_calls.append((task, on_complete, on_error))

        browser.shell = _DeferredShell()
        browser._load_game_table(dialog, "inventory", experimental=False)
        browser._load_game_table(dialog, "inventory", experimental=True)
        assert len(stale_calls) == 2
        import threading

        # Finishing the superseded load must leave inventory marked loading and not overwrite state
        stale_task_fn, stale_complete, _stale_error = stale_calls[0]
        stale_res = stale_task_fn(lambda _l: None, threading.Event())
        stale_complete(stale_res)
        assert "inventory" in dialog.loading
        assert editor.loaded_table() == "aidialogtypeinfo"

        dialog.reject()
        task_fn, on_complete, _on_error = stale_calls[1]
        res = task_fn(lambda _l: None, threading.Event())
        on_complete(res)
        # Closed dialog ignored the late inventory index and kept aidialogtypeinfo
        assert editor.loaded_table() == "aidialogtypeinfo"
    finally:
        if getattr(browser, "_game_table_dialog", None) is not None:
            browser._game_table_dialog.close()
            browser._game_table_dialog.deleteLater()
        browser.deleteLater()


def test_game_table_dialog_follows_configured_ui_and_data_font_sizes(tmp_path, app, monkeypatch, preserve_app_appearance):
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QLineEdit, QWidget

    import cdmw.ui.archive_browser.game_table_actions as actions
    from cdmw.ui.shell.theme_controller import (
        _apply_data_fonts_to_widget_tree,
        _apply_ui_fonts_to_widget_tree,
        _install_app_fonts,
    )
    from cdmw.ui.themes import build_app_stylesheet

    inv_layers = layers()
    monkeypatch.setattr(actions, "archive_table_layers", lambda _root, _tbl, **_kw: inv_layers)
    monkeypatch.setattr(actions, "load_table_display_names", lambda *_a, **_kw: {})

    class Browser(actions.ArchiveGameTableActionsMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = _Shell()
            self.archive_package_root_edit = QLineEdit(str(tmp_path))

    browser = Browser()
    try:
        ui_7 = QFont(app.font())
        ui_7.setPointSize(7)
        data_7 = QFont(ui_7)
        data_7.setPointSize(7)
        _install_app_fonts(app, ui_7, data_7)
        app.setStyleSheet(build_app_stylesheet("graphite", base_font_size=7, density_key="compact"))

        browser._open_game_table_editor(SimpleEntry("gamedata/binarystaticinfo__/bin/inventory.staticinfobody"))
        dialog = browser._game_table_dialog
        dialog.ensurePolished()
        app.processEvents()
        editor = dialog.editor

        assert dialog.objectName() == "GameTableEditDialog"
        assert dialog.font().pointSize() == 7
        for view in (editor.rows, editor.values, editor.pending):
            assert view.font().pointSize() == 7
            assert view.viewport().font().pointSize() == 7
            assert view.horizontalHeader().font().pointSize() == 7
        assert editor.rows.verticalHeader().defaultSectionSize() <= 22

        ui_14 = QFont(app.font())
        ui_14.setPointSize(14)
        data_14 = QFont(ui_14)
        data_14.setPointSize(14)
        _install_app_fonts(app, ui_14, data_14)
        app.setStyleSheet(build_app_stylesheet("graphite", base_font_size=14, density_key="compact"))
        _apply_ui_fonts_to_widget_tree(dialog, ui_14)
        _apply_data_fonts_to_widget_tree(dialog, data_14)
        dialog.sync_ui_font(ui_14, data_14)
        app.processEvents()

        assert editor.rows.verticalHeader().defaultSectionSize() > 24
    finally:
        if getattr(browser, "_game_table_dialog", None) is not None:
            browser._game_table_dialog.close()
            browser._game_table_dialog.deleteLater()
        browser.deleteLater()
