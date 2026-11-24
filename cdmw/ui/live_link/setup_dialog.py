"""Live Link Setup: detect Crimson Live Edit and, after the user confirms, turn Live Link on.

The only write is ``bin64\\CrimsonLiveEdit.ini``, two keys: ``LiveLink`` and, for a source copy
of CDMW whose Python Live Edit's helpers can run, ``CdmwDirectory``. The dialog shows the
exact changes and asks before writing; the original file is copied to CDMW's workspace first.
Reading, planning and writing run on the thread pool; closing the dialog drops late results.
"""

from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QMessageBox, QVBoxLayout, QWidget,
)

from cdmw.services import live_link_service as service
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.workers.runnable_signals import application_owned, release


class _TaskSignals(QObject):
    completed = Signal(int, object)
    failed = Signal(int, str)


class _SetupTask(QRunnable):
    def __init__(self, generation: int, work: Callable[[], object]) -> None:
        super().__init__()
        self.generation, self.work = generation, work
        self.signals = application_owned(_TaskSignals)

    def run(self) -> None:
        try:
            try:
                result = self.work()
            except Exception as exc:
                self.signals.failed.emit(self.generation, str(exc))
            else:
                self.signals.completed.emit(self.generation, result)
        finally:
            release(self.signals)


class LiveLinkSetupDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, *, on_changed=None, pool: QThreadPool | None = None,
                 confirm: Callable[[str], bool] | None = None, backup_folder=None) -> None:
        super().__init__(parent)
        self.setObjectName("LiveLinkSetupDialog")
        self.setWindowTitle("Live Link Setup")
        self.setModal(False)
        self._pool = pool or QThreadPool.globalInstance()
        self._on_changed = on_changed
        self._confirm = confirm or self._ask
        self._backup_folder = backup_folder
        self._generation = 0
        self._closed = False
        self._install: service.LiveEditInstall | None = None
        self._helper = service.helper_cdmw_directory()
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Live Link connects CDMW with Crimson Live Edit, an in-game companion mod you install "
            "separately. It is off until you turn it on here. CDMW then reads what Live Edit reports and "
            "Live Edit can hand items to CDMW. Nothing is injected into the game, and no game archive or "
            "save is changed.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        facts = QFormLayout()
        self.asi_value = QLabel()
        self.ini_value = QLabel()
        self.live_link_value = QLabel()
        self.cdmw_value = QLabel()
        self.cdmw_value.setWordWrap(True)
        facts.addRow("CrimsonLiveEdit.asi", self.asi_value)
        facts.addRow("CrimsonLiveEdit.ini", self.ini_value)
        facts.addRow("LiveLink", self.live_link_value)
        facts.addRow("CdmwDirectory", self.cdmw_value)
        layout.addLayout(facts)
        self.enable_check = QCheckBox("Turn Live Link on (LiveLink=1)")
        self.enable_check.setObjectName("LiveLinkSetupEnable")
        self.cdmw_check = QCheckBox("Let Live Edit's helpers use this CDMW (CdmwDirectory)")
        self.cdmw_check.setObjectName("LiveLinkSetupCdmwDirectory")
        layout.addWidget(self.enable_check)
        layout.addWidget(self.cdmw_check)
        self.message_label = QLabel()
        self.message_label.setObjectName("HintLabel")
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        buttons = QDialogButtonBox()
        self.download_button = buttons.addButton("Get Crimson Live Edit", QDialogButtonBox.ActionRole)
        self.detect_button = buttons.addButton("Detect", QDialogButtonBox.ActionRole)
        self.write_button = buttons.addButton("Write Settings...", QDialogButtonBox.AcceptRole)
        buttons.addButton(QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        self.download_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(service.RELEASES_URL)))
        self.detect_button.clicked.connect(self.detect)
        self.write_button.clicked.connect(self.write_settings)
        self.enable_check.toggled.connect(self._update_buttons)
        self.cdmw_check.toggled.connect(self._update_buttons)
        layout.addWidget(buttons)
        self._show_install(None)
        self.detect()

    # ----------------------------------------------------------------- lifecycle

    def closeEvent(self, event) -> None:
        self._closed = True
        self._generation += 1
        super().closeEvent(event)

    def _start(self, work: Callable[[], object], done: Callable[[object], None]) -> int:
        self._generation += 1
        generation = self._generation
        task = _SetupTask(generation, work)

        def completed(task_generation: int, result: object) -> None:
            if not self._closed and task_generation == self._generation:
                done(result)

        def failed(task_generation: int, message: str) -> None:
            if not self._closed and task_generation == self._generation:
                self._set_message(message, error=True)
                self._busy(False)

        task.signals.completed.connect(completed)
        task.signals.failed.connect(failed)
        self._busy(True)
        self._pool.start(task)
        return generation

    def _busy(self, busy: bool) -> None:
        self.detect_button.setEnabled(not busy)
        self.write_button.setEnabled(not busy and self._wanted_changes())

    # ----------------------------------------------------------------- detect

    def detect(self) -> None:
        root = live_link_hub().snapshot.game_root or self._game_root()
        self._set_message("Looking for Crimson Live Edit...")
        self._start(lambda: service.detect_install(root), self._detected)

    def _game_root(self) -> str:
        controller = live_link_hub().controller
        return controller.game_root() if controller is not None else ""

    def _detected(self, install) -> None:
        self._busy(False)
        self._show_install(install)
        if install is None:
            self._set_message("Choose the game folder in Browse Archives first.")
        elif not install.asi_present:
            self._set_message("Crimson Live Edit is not installed in this game folder. Get it, install it with the "
                              "game closed, then choose Detect.")
        elif install.ini_problem:
            self._set_message(install.ini_problem, error=True)
        elif install.live_link:
            self._set_message("Live Link is on. Start the game to connect.")
        else:
            self._set_message("Live Link is off. Turn it on below; it takes effect the next time the game starts.")

    def _show_install(self, install) -> None:
        self._install = install
        yes, no = translate_active_ui_text("Found"), translate_active_ui_text("Not found")
        self.asi_value.setText(yes if install and install.asi_present else no)
        self.ini_value.setText(str(install.ini_path) if install and install.ini_present else no)
        self.live_link_value.setText(("1 (on)" if install.live_link else "0 (off)") if install and install.ini_present else "-")
        self.cdmw_value.setText((install.cdmw_directory or translate_active_ui_text("(empty)")) if install else "-")
        usable = bool(install and install.asi_present and install.ini_present and not install.ini_problem)
        self.enable_check.setEnabled(usable)
        self.enable_check.setText("Turn Live Link off (LiveLink=0)" if install and install.live_link
                                  else "Turn Live Link on (LiveLink=1)")
        self.enable_check.setChecked(bool(usable and not install.live_link))
        helper_differs = bool(self._helper and install and str(self._helper) != install.cdmw_directory)
        self.cdmw_check.setEnabled(usable and helper_differs)
        self.cdmw_check.setChecked(False)
        if self._helper is None:
            self.cdmw_check.setToolTip("This CDMW has no .venv Python for Live Edit's helpers (a packaged CDMW); "
                                       "CdmwDirectory stays as it is.")
        else:
            self.cdmw_check.setToolTip(f"CdmwDirectory={self._helper}")
        self._update_buttons()

    def _wanted_changes(self) -> bool:
        return bool(self._install) and ((self.enable_check.isEnabled() and self.enable_check.isChecked()) or
                                        (self.cdmw_check.isEnabled() and self.cdmw_check.isChecked()))

    def _update_buttons(self, *_args) -> None:
        self.write_button.setEnabled(self._wanted_changes())

    # ----------------------------------------------------------------- write

    def write_settings(self) -> None:
        install = self._install
        if install is None or not self._wanted_changes():
            return
        live_link = (not install.live_link) if self.enable_check.isChecked() else install.live_link
        directory = self._helper if self.cdmw_check.isEnabled() and self.cdmw_check.isChecked() else None
        self._set_message("Reading CrimsonLiveEdit.ini...")
        self._start(lambda: service.plan_ini_update(install, live_link=live_link, cdmw_directory=directory), self._planned)

    def _planned(self, update) -> None:
        self._busy(False)
        if not update.changed:
            self._set_message("CrimsonLiveEdit.ini already has these settings.")
            return
        backup = self._backup_folder or service.ini_backup_folder()
        text = ("CDMW will change these settings in\n" f"{update.path}\n\n" + "\n".join(f"  {change}" for change in update.changes)
                + "\n\nThe current file is copied to\n" f"{backup}\nfirst. The change takes effect the next time the game starts.")
        if not self._confirm(text):
            self._set_message("Nothing was changed.")
            return
        self._set_message("Writing CrimsonLiveEdit.ini...")
        self._start(lambda: service.apply_ini_update(update, backup_folder=backup), self._written)

    def _written(self, backup) -> None:
        self._busy(False)
        self._set_message("CrimsonLiveEdit.ini is updated. Restart the game for Live Edit to read it." +
                          (f" The previous file is in {backup}." if backup else ""))
        if self._on_changed is not None:
            self._on_changed()
        self.detect()

    def _ask(self, text: str) -> bool:
        answer = QMessageBox.question(self, translate_active_ui_text("Live Link Setup"), translate_active_ui_text(text),
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _set_message(self, text: str, *, error: bool = False) -> None:
        self.message_label.setText(translate_active_ui_text(text))
        self.message_label.setProperty("error", error)


__all__ = ["LiveLinkSetupDialog"]
