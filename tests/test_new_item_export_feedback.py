"""Persistent export blockers and the existing-package recovery route."""

from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.iteminfo_row import parse_iteminfo_row
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.new_item.spec import NewItemSpec
from cdmw.services.new_item_mod_base import mod_folder_payloads
from tests.support.game_fixtures import drain
from tests.test_new_item_rust_ui import TEMPLATE, _send, studio
from tests.test_new_item_service import BIN, _read, build_package


def _mounted_item(studio, manager):
    fixture, tab, _bridge = studio
    service = tab.controller.service
    first = service.plan(NewItemSpec(template_key=TEMPLATE, internal_name="Existing_Sword",
                                    display_names={"eng": "Existing <Sword>"}), tab.controller.snapshot)
    folder = fixture.root / "existing_mod"
    service.export_loose(first, folder, manager=manager)
    files = {entry.path: _read(entry) for entry in fixture.entries}
    files.update(first.loose_files)
    pamt = build_package(fixture.root / "mounted_game", files)
    tab.controller.snapshot = service.build_snapshot(parse_archive_pamt(pamt), read_entry=_read)
    return first, folder, pamt


def _build_new(studio):
    fixture, tab, bridge = studio
    tab.show_step(1)
    tab.identity_panel.internal_name.setText("Fresh_Sword")
    _send(bridge, tab.identity_panel.display_name, "text", "Fresh sword")
    tab.show_step(6)
    panel = tab.output_panel
    # DMM is the only manager, so its choice stays hidden and is not sent.
    assert panel.manager.isHidden() and panel.manager.currentText() == "DMM"
    _send(bridge, panel.export_root, "text", str(fixture.root / "mods"))
    _send(bridge, panel.open_folder_after_creation, "toggle", False)
    _send(bridge, panel.build_button, "activate")
    assert tab.controller.has_current_plan, panel.summary.toPlainText()
    return panel


def test_add_mode_never_reuses_the_output_parent_or_a_new_drafts_old_base(studio):
    fixture, tab, bridge = studio
    panel = _build_new(studio)
    parent = fixture.root / "mods"
    individual = panel._package_root()
    with patch("cdmw.ui.new_item.panels_output.QMessageBox.information"):
        _send(bridge, panel.export_button, "activate")
        drain(QApplication.instance(), tab.controller)
    assert (individual / "manifest.json").is_file()
    notes = parent / "MyWork" / "notes.txt"
    notes.parent.mkdir()
    notes.write_text("Personal notes")
    before = {path: path.read_bytes() for path in parent.rglob("*") if path.is_file()}

    tab.identity_panel.internal_name.setText("Second_Sword")
    _send(bridge, panel.add_to_mod, "toggle", True)
    assert panel.export_root.text() == "" and tab.controller.mod_base_folder is None
    assert not panel.export_button.isEnabled() and not panel.send_dmm_button.isEnabled()
    assert not panel._build() and not panel._export() and not panel._send_to_dmm()
    _send(bridge, panel.export_root, "text", str(parent))
    _send(bridge, panel.build_button, "activate")
    assert not tab.controller.has_current_plan and not panel.export_button.isEnabled()
    assert "single existing mod" in panel.summary.toPlainText()
    assert before == {path: path.read_bytes() for path in parent.rglob("*") if path.is_file()}
    _send(bridge, panel.export_root, "text", str(individual))
    _send(bridge, panel.add_to_mod, "toggle", False)
    assert panel.export_root.text() == str(parent)
    _send(bridge, panel.add_to_mod, "toggle", True)
    assert tab.controller.mod_base_folder == individual
    panel.show_draft()
    assert panel.export_root.text() == str(parent) and not panel.add_to_mod.isChecked()
    _send(bridge, panel.add_to_mod, "toggle", True)
    assert panel.export_root.text() == ""


def test_inherited_item_is_a_visible_block_before_writing(studio):
    fixture, tab, bridge = studio
    first, _folder, pamt = _mounted_item(studio, "DMM")
    panel = _build_new(studio)
    plan = tab.controller.plan
    assert plan.unselected_source_items == (f"Existing <Sword> (item {first.spec.item_key})",)
    assert panel.plan_state.plain_text() == "Export blocked"
    assert not panel.export_button.isEnabled()
    assert panel.choose_mod_base_button.isVisibleTo(tab)
    problem = bridge.document.widget(panel.export_problem, force=True)["props"]
    assert f"Existing <Sword> (item {first.spec.item_key})" in problem["text"]
    assert str(pamt) in problem["text"]
    assert "combine items" in problem["text"] and "separate mod" in problem["text"]
    assert problem["wrap"]
    tab.resize(1100, 650)
    QApplication.processEvents()
    assert not panel.export_problem.visibleRegion().isEmpty()
    assert not panel.choose_mod_base_button.visibleRegion().isEmpty()
    with patch.object(tab.controller, "start_export") as start:
        panel._export()
        start.assert_not_called()
    panel._busy_changed(False)
    assert panel.plan_state.plain_text() == "Export blocked"
    assert not panel.export_button.isEnabled()
    assert not (fixture.root / "mods").exists()


def test_choose_existing_mod_preserves_draft_and_exports_both_items(studio):
    _fixture, tab, bridge = studio
    clean = tab.controller.snapshot
    first, folder, _pamt = _mounted_item(studio, "DMM")
    panel = _build_new(studio)
    before = {path: payload.read_bytes() for path, payload in mod_folder_payloads(folder).items()}
    with patch("cdmw.ui.new_item.panels_output.QFileDialog.getExistingDirectory", return_value=str(folder)):
        assert _send(bridge, panel.choose_mod_base_button, "activate")["type"] == "ack"
    assert panel.add_to_mod.isChecked()
    assert tab.controller.mod_base_folder == folder
    assert tab.controller.draft.internal_name == "Fresh_Sword"
    assert tab.controller.plan is None
    assert not panel.export_problem.isVisibleTo(tab)
    assert not panel.choose_mod_base_button.isVisibleTo(tab)
    assert not panel.export_button.isEnabled()
    assert {path: payload.read_bytes() for path, payload in mod_folder_payloads(folder).items()} == before

    # DMM serves the chosen mod without changing the game, so the game tables the
    # export reads for its shop operations are the clean ones; a game with items
    # written into it is refused.
    tab.controller.snapshot = clean
    _send(bridge, panel.build_button, "activate")
    plan = tab.controller.plan
    assert plan is not None and not plan.unselected_source_items
    assert panel.export_button.isEnabled()
    with patch("cdmw.ui.new_item.panels_output.QMessageBox.information"):
        _send(bridge, panel.export_button, "activate")
        drain(QApplication.instance(), tab.controller)
    payloads = mod_folder_payloads(folder)
    body = payloads[f"{BIN}/iteminfo.pabgb"].read_bytes()
    head = payloads[f"{BIN}/iteminfo.pabgh"].read_bytes()
    rows = {row.row_id: parse_iteminfo_row(body[start:end]).string_key
            for row, start, end in parse_pabgh_table(head, payload=body).row_spans(len(body))}
    assert rows[first.spec.item_key] == "Existing_Sword"
    assert rows[plan.spec.item_key] == "Fresh_Sword"
    for path in first.new_paths:
        assert payloads[path].read_bytes() == before[path]


@pytest.mark.parametrize("approval", ["none", "declined", "approved"])
def test_extending_a_mod_needs_separate_approval_to_replace_its_zip(studio, approval):
    import zipfile
    from PySide6.QtWidgets import QMessageBox

    _fixture, tab, bridge = studio
    clean = tab.controller.snapshot
    first, folder, _pamt = _mounted_item(studio, "DMM")
    foreign = folder.with_name(folder.name + ".zip")
    with zipfile.ZipFile(foreign, "w") as archive:
        archive.writestr("Notes/only-copy.txt", b"unrelated notes")
    before_zip = foreign.read_bytes()
    before_folder = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    panel = _build_new(studio)
    tab.controller.snapshot = clean
    _send(bridge, panel.add_to_mod, "toggle", True)
    _send(bridge, panel.export_root, "text", str(folder))
    _send(bridge, panel.create_zip, "toggle", True)
    _send(bridge, panel.build_button, "activate")
    assert tab.controller.has_current_plan, panel.summary.toPlainText()
    answer = QMessageBox.StandardButton.Yes if approval == "approved" else QMessageBox.StandardButton.No
    with patch.object(QMessageBox, "question", return_value=answer) as prompt:
        panel._export(notify=lambda *_: None, confirm_zip=approval != "none")
        drain(QApplication.instance(), tab.controller)
    if approval == "none":
        prompt.assert_not_called()
    else:
        assert str(foreign) in prompt.call_args.args[2]
    if approval == "approved":
        with zipfile.ZipFile(foreign) as archive:
            assert archive.read("0036/0.paz") == (folder / "0036/0.paz").read_bytes()
            assert "Notes/only-copy.txt" not in archive.namelist()
        assert first.spec.item_key != tab.controller.plan.spec.item_key
    else:
        assert foreign.read_bytes() == before_zip
        assert before_folder == {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_cancelling_mod_choice_keeps_the_block_and_original_plan(studio):
    _fixture, tab, bridge = studio
    _mounted_item(studio, "DMM")
    panel = _build_new(studio)
    plan, destination = tab.controller.plan, panel.export_root.text()
    with patch("cdmw.ui.new_item.panels_output.QFileDialog.getExistingDirectory", return_value=""):
        _send(bridge, panel.choose_mod_base_button, "activate")
    assert tab.controller.plan is plan
    assert panel.export_root.text() == destination
    assert not panel.add_to_mod.isChecked()
    assert panel.plan_state.plain_text() == "Export blocked"
    assert not panel.export_button.isEnabled()
    _send(bridge, panel.independent_mode_button, "activate")
    assert not panel.export_problem.isVisibleTo(tab)
    assert not panel.choose_mod_base_button.isVisibleTo(tab)


@pytest.mark.parametrize("synchronous", [True, False])
def test_write_error_stays_visible_after_completion_and_clears_on_retry(studio, synchronous):
    fixture, tab, bridge = studio
    panel = _build_new(studio)
    plan = tab.controller.plan
    tab.controller._synchronous = synchronous
    message = "Cannot write the destination: access denied."
    with patch.object(type(tab.controller.service), "export_loose", side_effect=OSError(message)), \
            patch("cdmw.ui.new_item.panels_output.QMessageBox.information") as success:
        _send(bridge, panel.export_button, "activate")
        drain(QApplication.instance(), tab.controller)
        success.assert_not_called()
    assert not tab.controller.busy
    assert not panel.busy_bar.isVisibleTo(tab)
    assert panel.export_problem.isVisibleTo(tab)
    assert bridge.document.widget(panel.export_problem, force=True)["props"]["text"] == message
    assert panel.plan_state.plain_text() == "Export blocked"
    assert message in panel.log.toPlainText()
    assert tab.controller.plan is plan and panel.export_button.isEnabled()
    assert not panel.choose_mod_base_button.isVisibleTo(tab)
    assert not panel._package_root().exists()
    fixture.opened_folders.assert_not_called()

    with patch("cdmw.ui.new_item.panels_output.QMessageBox.information"):
        _send(bridge, panel.export_button, "activate")
        drain(QApplication.instance(), tab.controller)
    assert panel._package_root().is_dir()
    assert not panel.export_problem.isVisibleTo(tab)
    assert panel.plan_state.plain_text().startswith("Ready:")


@pytest.mark.parametrize("answer", ["no", "yes"])
def test_writing_an_item_again_asks_before_it_replaces_the_earlier_folder(studio, answer):
    from PySide6.QtWidgets import QMessageBox

    _fixture, tab, bridge = studio
    panel = _build_new(studio)
    first = tab.controller.plan
    _send(bridge, panel.create_zip, "toggle", True)

    def write(reply):
        with patch.object(QMessageBox, "information"), patch.object(
                QMessageBox, "question", return_value=getattr(QMessageBox.StandardButton, reply)) as asked:
            _send(bridge, panel.export_button, "activate")
            drain(QApplication.instance(), tab.controller)
        return [call.args[2] for call in asked.call_args_list]

    assert write("No") == []
    folder = panel._package_root()
    # Another item was added to that folder, so replacing it would lose one.
    leftover = folder / "leftover.txt"
    leftover.write_text("from the first version")
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    tab.controller.draft.max_stack_count = 3
    _send(bridge, panel.build_button, "activate")
    assert tab.controller.has_current_plan
    asked = write("Yes" if answer == "yes" else "No")
    assert folder.name in asked[0] and len(asked) == (2 if answer == "yes" else 1)  # the ZIP is asked for too
    if answer == "no":
        assert before == {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
        return
    assert not panel.export_problem.isVisibleTo(tab), panel.export_problem.plain_text()
    assert not leftover.exists()
    payloads = mod_folder_payloads(folder)
    body, head = (payloads[f"{BIN}/iteminfo.{suffix}"].read_bytes() for suffix in ("pabgb", "pabgh"))
    rows = {row.row_id: parse_iteminfo_row(body[start:end])
            for row, start, end in parse_pabgh_table(head, payload=body).row_spans(len(body))}
    assert rows[first.spec.item_key].string_key == "Fresh_Sword" and rows[first.spec.item_key].max_stack_count == 3


def test_replacing_a_mod_names_the_other_items_in_it(studio):
    from PySide6.QtWidgets import QMessageBox

    _fixture, tab, _bridge = studio
    panel = _build_new(studio)
    with patch.object(QMessageBox, "information"):
        panel._export()
        drain(QApplication.instance(), tab.controller)
    folder = panel._package_root()
    with patch("cdmw.services.dmm_send.items_in_mod", return_value=(("Fresh_Sword", "Fresh sword"), ("Old", "Old axe"))), \
            patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as asked:
        assert panel._approve_replacement(folder, "Send to DMM") == ""
    lost = asked.call_args.args[2].partition("\n\n")[2]
    assert "Old axe" in lost and "Fresh sword" not in lost


def test_a_folder_cdmw_did_not_write_is_never_replaced(studio):
    from PySide6.QtWidgets import QMessageBox

    _fixture, tab, _bridge = studio
    panel = _build_new(studio)
    folder = panel._package_root()
    folder.mkdir(parents=True)
    (folder / "mine.txt").write_text("keep")
    with patch.object(QMessageBox, "question") as asked:
        panel._export()
        drain(QApplication.instance(), tab.controller)
    asked.assert_not_called()
    assert "already exists" in panel.export_problem.plain_text() and [p.name for p in folder.iterdir()] == ["mine.txt"]
