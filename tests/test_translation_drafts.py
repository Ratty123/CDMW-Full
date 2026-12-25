"""Changed lines of Edit Translations are kept between sessions, and named by table and key."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable, encode_paloc
from tests.test_translation_studio_loading import until
from tools.translation_studio import tab as module
from tools.translation_studio.catalogue import load_catalogue
from tools.translation_studio.drafts import draft_file, latest_draft, restore_draft, save_draft

FOLDER = "gamedata/stringtable/binary__/eng/"


def table(*rows) -> bytes:
    return encode_paloc(LocalizationTable(entries=tuple(
        LocalizationEntry(category=category, key=key, text=text) for category, key, text in rows)))


def game(item="Copper", quest="Press {Key:Key_Jump} to jump.", *, extra=()):
    return {FOLDER + "item.paloc": table(*extra, (7, "100", item), (7, "101", "Silver")),
            FOLDER + "quest.paloc": table((16, "200", quest))}


def index_of(catalogue, key):
    return next(index for index, entry in enumerate(catalogue.table.entries) if entry.key == key)


def test_a_draft_finds_its_lines_after_a_game_update(tmp_path) -> None:
    before = load_catalogue(game(), "eng")
    before.set_text(index_of(before, "100"), "Koppar")
    before.set_text(index_of(before, "101"), "Silfver")
    before.set_text(index_of(before, "200"), "Hoppa med {Key:Key_Jump}.")
    save_draft(tmp_path, before, before.edits)
    assert latest_draft(tmp_path) == ("eng", 3)

    # The update puts a new line first, rewrites one line and removes the quest table's line.
    updated = game(item="Copper coin", extra=((7, "99", "Gold"),))
    updated[FOLDER + "quest.paloc"] = table((16, "201", "Another"))
    after = load_catalogue(updated, "eng")
    restored = restore_draft(tmp_path, after)
    assert (restored.lines, restored.changed_since, restored.missing) == (2, 1, 1)
    assert after.text_at(index_of(after, "100")) == "Koppar"
    assert after.text_at(index_of(after, "99")) == "Gold"


def test_no_changes_leave_no_draft_and_damage_keeps_the_file(tmp_path) -> None:
    catalogue = load_catalogue(game(), "eng")
    save_draft(tmp_path, catalogue, {0: "Koppar"})
    save_draft(tmp_path, catalogue, {})
    assert not list(tmp_path.iterdir()) and latest_draft(tmp_path) is None
    draft_file(tmp_path, "eng").write_text("{broken", encoding="utf-8")
    assert "eng.damaged" in restore_draft(tmp_path, catalogue).error
    assert (tmp_path / "eng.damaged").read_text(encoding="utf-8") == "{broken"


def test_an_opened_file_has_its_own_draft(tmp_path) -> None:
    catalogue = load_catalogue(game(), "eng")
    source = str(tmp_path / "mine" / "item.paloc")
    save_draft(tmp_path, catalogue, {0: "Koppar"}, source)
    assert restore_draft(tmp_path, load_catalogue(game(), "eng")).lines == 0
    assert restore_draft(tmp_path, load_catalogue(game(), "eng"), source).lines == 1


def test_groups_are_named_after_their_table() -> None:
    catalogue = load_catalogue(game(), "eng")
    assert catalogue.categories() == {7: "item", 16: "quest"}
    assert catalogue.group_size(7) == 2
    older = load_catalogue(table((7, "100", "Copper"), (99, "5", "?")), "eng")
    assert older.categories() == {7: "item", 99: "(numeric)"}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(module, "available_languages", lambda *_a, **_k: ("eng", "ger"))
    monkeypatch.setattr(module, "read_language_tables", lambda *_a, **_k: game())
    made = []

    def make():
        edit = QLineEdit(str(tmp_path))
        window = SimpleNamespace(archive=SimpleNamespace(archive_package_root_edit=edit))
        tab = module.TranslationStudioTab(window=window, draft_folder=tmp_path / "drafts")
        made.append(tab)
        until(lambda: tab.language_box.count() == 2 and not tab.iter_shutdown_workers())
        return tab

    yield make
    for tab in made:
        tab.request_shutdown()
        until(lambda: not tab.iter_shutdown_workers())
        tab.deleteLater()


def load(tab):
    tab.load_button.click()
    until(lambda: tab._catalogue is not None and not tab.iter_shutdown_workers())
    return tab._catalogue


def edit(tab, key, text) -> None:
    row = index_of(tab._catalogue, key)
    assert tab.model.setData(tab.model.index(row, module.TEXT), text, Qt.EditRole)


def test_changed_lines_survive_closing_the_app(studio, tmp_path) -> None:
    first = studio()
    load(first)
    edit(first, "100", "Koppar")
    first.request_shutdown()  # what closing CDMW calls, well before the timer would save

    second = studio()
    assert "1 changed line(s)" in second.status_label.text()
    catalogue = load(second)
    assert catalogue.text_at(index_of(catalogue, "100")) == "Koppar"
    assert "from last time are back" in second.status_label.text()


def test_loading_another_table_does_not_drop_changed_lines(studio, monkeypatch) -> None:
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: pytest.fail("nothing is lost, so nothing to ask"))
    tab = studio()
    first = load(tab)
    edit(tab, "101", "Silfver")
    tab.load_button.click()
    until(lambda: tab._catalogue is not first and not tab.iter_shutdown_workers())
    assert tab._catalogue.text_at(index_of(tab._catalogue, "101")) == "Silfver"


def test_an_older_state_never_lands_after_a_newer_one(studio, tmp_path) -> None:
    tab = studio()
    load(tab)
    edit(tab, "100", "Old")
    older = tab._draft_job()
    edit(tab, "100", "New")
    assert tab._save_draft_now()
    assert older() == ""
    assert "New" in draft_file(tmp_path / "drafts", "eng").read_text(encoding="utf-8")


def test_a_lost_game_code_is_said_at_once_and_before_building(studio, tmp_path, monkeypatch) -> None:
    tab = studio()
    load(tab)
    edit(tab, "200", "Hoppa.")
    assert "{Key:Key_Jump}" in tab.hint_label.text()
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (asked.append(args[2]), QMessageBox.No)[1])
    monkeypatch.setattr(module.QFileDialog, "getExistingDirectory", lambda *_a: pytest.fail("No was answered"))
    tab.export_button.click()
    assert "{Key:Key_Jump}" in asked[0] and "200" in asked[0]
    assert tab.search_box.text() == "200"
    edit_row = tab.model.index(0, module.TEXT)
    assert tab.model.setData(edit_row, "Hoppa med {Key:Key_Jump}.", Qt.EditRole)
    assert tab.hint_label.text() == module.HINT_TEXT
    assert tab._catalogue.lines_with_changed_codes() == ()
