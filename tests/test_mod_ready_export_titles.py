"""The export prompt asks before a new mod takes the place of an earlier one with the same title."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLineEdit, QMessageBox, QPushButton, QWidget

from cdmw.core.archive_loose_export import export_archive_payloads_to_mod_ready_loose
from cdmw.domain.packages.export_policy import mod_package_export_options_for_profiles
from cdmw.models import ArchiveEntry, ModPackageInfo
from cdmw.services.archive_mutation_service import ArchivePatchRequest
from cdmw.ui.archive_browser.mod_ready_export import ArchiveModReadyExportMixin, existing_mod_folders


@pytest.fixture
def browser(tmp_path):
    QApplication.instance() or QApplication([])

    class Browser(ArchiveModReadyExportMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.shell = SimpleNamespace(schedule_settings_save=lambda: None)
            fields = ("export_root", "package_title", "package_version", "package_author", "package_description")
            self.textures = SimpleNamespace(
                collect_config=lambda: SimpleNamespace(mod_ready_export_root=str(tmp_path), mod_ready_package_title="Mine"),
                mod_ready_create_no_encrypt_checkbox=QCheckBox(), mod_ready_profile_checkboxes={},
                **{f"mod_ready_{field}_edit": QLineEdit() for field in fields})

    widget = Browser()
    yield widget
    widget.deleteLater()


def _collect(browser, monkeypatch, **options):
    def press_continue(dialog):
        next(button for button in dialog.findChildren(QPushButton) if button.text() == "Continue").click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", press_continue)
    return browser._collect_archive_mod_ready_export_target(browse_title="Folder", prompt_for_metadata=True, **options)


@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
def test_a_title_that_is_taken_is_asked_about(browser, tmp_path, monkeypatch, answer) -> None:
    (tmp_path / "Mine").mkdir()
    (tmp_path / "Mine" / "modinfo.json").write_text("{}")
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **_kw: (asked.append(args[2]), answer)[1])
    chosen = _collect(browser, monkeypatch)
    assert str(tmp_path / "Mine") in asked[0]
    assert (chosen is not None) == (answer == QMessageBox.StandardButton.Yes)


def test_a_free_title_is_not_asked_about(browser, tmp_path, monkeypatch) -> None:
    (tmp_path / "Mine").mkdir()  # empty: there is nothing to lose
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: pytest.fail("asked"))
    assert _collect(browser, monkeypatch)[1].title == "Mine"


def test_a_suggested_title_does_not_become_the_next_mods_title(browser, monkeypatch) -> None:
    assert _collect(browser, monkeypatch, initial_package_title="7000 sound")[1].title == "7000 sound"
    assert browser.textures.mod_ready_package_title_edit.text() == ""
    _collect(browser, monkeypatch)
    assert browser.textures.mod_ready_package_title_edit.text() == "Mine"


def test_every_manager_folder_counts(tmp_path) -> None:
    from cdmw.domain.packages.export_policy import MOD_PACKAGE_EXPORT_PROFILES

    profiles = tuple(MOD_PACKAGE_EXPORT_PROFILES)
    options = mod_package_export_options_for_profiles(profiles)
    if len(profiles) < 2:
        pytest.skip("Only one mod manager is offered.")
    folder = tmp_path / f"Mine_{profiles[1]}"
    folder.mkdir()
    (folder / "mod.json").write_text("{}")
    assert existing_mod_folders(tmp_path, ModPackageInfo(title="Mine"), options) == (folder,)


def _export(parent: Path, path: str, tmp_path: Path):
    entry = ArchiveEntry(path, tmp_path / "game/0000/0.pamt", tmp_path / "game/0000/0.paz", 0, 4, 4, 0, 0)
    return export_archive_payloads_to_mod_ready_loose(
        [ArchivePatchRequest(entry=entry, payload_data=b"data")], parent_root=parent,
        package_info=ModPackageInfo(title="Mine"), export_options=mod_package_export_options_for_profiles(("dmm",)))


def test_replacing_a_mod_leaves_none_of_its_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("cdmw.core.mod_compatibility.capture_patch_compatibility", lambda *_a, **_k: None)
    monkeypatch.setattr("cdmw.core.mod_compatibility.write_compatibility", lambda *_a, **_k: ())
    mods = tmp_path / "mods"
    _export(mods, "sound/windows/one.bnk", tmp_path)
    second = _export(mods, "sound/windows/two.bnk", tmp_path)
    assert [path.name for path in second.package_root.rglob("*.bnk")] == ["two.bnk"]


def test_files_of_the_users_own_folder_stay(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("cdmw.core.mod_compatibility.capture_patch_compatibility", lambda *_a, **_k: None)
    monkeypatch.setattr("cdmw.core.mod_compatibility.write_compatibility", lambda *_a, **_k: ())
    mine = tmp_path / "mods" / "Mine" / "notes.txt"
    mine.parent.mkdir(parents=True)
    mine.write_text("keep")
    _export(tmp_path / "mods", "sound/windows/one.bnk", tmp_path)
    assert mine.read_text() == "keep"
