"""Morph & Refit **Load body...**: choose the game archives, a DMM body mod or a local PAC.

The DMM scan and the staging copy run on a worker thread. Each request carries
a generation number; closing the dialog or starting another request makes a
late result stale, and it is dropped. Nothing here writes to DMM or the game.
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import shutil
import tempfile

from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from cdmw.ui.mesh_editor.refit_background import RefitBackgroundRunner

PLAYER_RIGS = (
    ("character/model/1_pc/1_phm", "Kliff (1_phm)"),
    ("character/model/1_pc/2_phw", "Damiane (2_phw)"),
    ("character/model/1_pc/5_pom", "Oongka (5_pom)"),
)
#: Oongka's folder holds no skeleton: his body and armour hang on Kliff's.
_SKELETON_FOLDERS = {"character/model/1_pc/5_pom": "character/model/1_pc/1_phm"}
_STAGING: list[Path] = []


def refit_body_staging_root() -> Path:
    """One staging folder per process, removed at exit; never inside DMM or the game."""
    if not _STAGING:
        root = Path(tempfile.mkdtemp(prefix="cdmw-refit-body-"))
        _STAGING.append(root)
        atexit.register(shutil.rmtree, root, True)
    return _STAGING[0]


@dataclass(frozen=True)
class RefitBodyChoice:
    kind: str                 # "archive" or "staged"
    staged: object | None = None
    readout: str = ""


def rig_skeletons(dependencies, read) -> dict[str, object]:
    """Player rig skeletons the dependency set can read, keyed by rig folder."""
    from cdmw.modding.skeleton_parser import parse_pab

    result = {}
    by_path = dict(getattr(dependencies, "entries_by_normalized_path", {}) or {})
    for folder, _label in PLAYER_RIGS:
        names = [key for key in by_path if key.startswith(folder + "/") and key.endswith(".pab")
                 and key.count("/") == folder.count("/") + 1 and not key.endswith("_bs.pab")]
        for key in sorted(names)[:1]:
            try:
                skeleton = parse_pab(read(by_path[key][0]), key)
            except (OSError, ValueError):
                continue
            if skeleton.bones:
                result[folder] = skeleton
    return result


def stage_body_task(candidate, rig: str, dependencies, read, staging_root, stop_event):
    """Worker task: settle the rig, check compatibility, then stage the body."""
    from dataclasses import replace

    from cdmw.services.mesh_refit_body_sources import (
        _read_witnessed, check_body_compatibility, infer_body_rig, stage_refit_body,
    )

    data = _read_witnessed(candidate.file, candidate.stamp)
    skeletons = rig_skeletons(dependencies, read) if dependencies is not None else {}
    game_path = candidate.game_path
    if not game_path:
        folder = rig
        if not folder:
            folder, tied = infer_body_rig(data, skeletons)
            if not folder:
                raise ValueError("Choose the character rig for this body: "
                                 + ("its bone palette matches " + ", ".join(tied) if tied else
                                    "no loaded player skeleton matches its bone palette") + ".")
        game_path = f"{folder}/nude/{candidate.file.name.casefold()}"
        candidate = replace(candidate, game_path=game_path)
    folder = str(PurePosixPath(game_path).parent.parent)
    report = check_body_compatibility(data, game_path, skeletons.get(_SKELETON_FOLDERS.get(folder, folder)))
    staged = stage_refit_body(candidate, staging_root, stop_event=stop_event)
    readout = (f"{report.parts} Parts, {report.vertices:,} vertices"
               + (f", {report.palette_slots} palette bones on {PurePosixPath(folder).name}" if report.palette_slots
                  else "; skeleton checked when the body loads"))
    return RefitBodyChoice("staged", staged, readout)


class RefitBodySourceDialog(QDialog):
    """Modal chooser; ``choice`` is set when accepted."""

    def __init__(self, parent: QWidget | None = None, *, dependencies=None, read=None, dmm_folder: str = "",
                 initial_source: str = "archive", allow_archive: bool = True):
        super().__init__(parent)
        self.setObjectName("refit_body_source_dialog")
        self.setWindowTitle(self.tr("Load body"))
        self.choice: RefitBodyChoice | None = None
        self._dependencies = dependencies
        self._read = read
        self._dmm_folder = dmm_folder
        self._runner = RefitBackgroundRunner(self._refresh_if_alive)
        # The DMM list is scanned once when first shown; Refresh scans again on request.
        self._scan_started = False
        self._closed = False
        self._candidates = ()
        layout = QVBoxLayout(self)
        intro = QLabel(self.tr("Bodies from DMM mods and local files are read only. They drive the fit "
                               "and are never written into the mod."), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.archive_option = QRadioButton(self.tr("Game archives"), self)
        self.archive_option.setObjectName("refit_body_source_archive")
        self.dmm_option = QRadioButton(self.tr("Installed DMM body mod"), self)
        self.dmm_option.setObjectName("refit_body_source_dmm")
        self.local_option = QRadioButton(self.tr("Local .pac file"), self)
        self.local_option.setObjectName("refit_body_source_local")
        self.options = QButtonGroup(self)
        for button in (self.archive_option, self.dmm_option, self.local_option):
            self.options.addButton(button)
            layout.addWidget(button)
        # Opened from the archive picker's dropdown, the archive source is already behind the user.
        self.archive_option.setVisible(allow_archive)
        {"dmm": self.dmm_option, "local": self.local_option}.get(
            initial_source, self.archive_option if allow_archive else self.dmm_option).setChecked(True)
        self.dmm_list = QListWidget(self)
        self.dmm_list.setObjectName("refit_body_dmm_list")
        self.dmm_list.setMinimumHeight(140)
        layout.addWidget(self.dmm_list)
        self.refresh_button = QPushButton(self.tr("Refresh DMM list"), self)
        self.refresh_button.setObjectName("refit_body_dmm_refresh")
        layout.addWidget(self.refresh_button)
        local_row = QHBoxLayout()
        self.local_path = QLineEdit(self)
        self.local_path.setObjectName("refit_body_local_path")
        self.local_path.setPlaceholderText(self.tr("Choose a body .pac file"))
        self.browse_button = QPushButton(self.tr("Browse..."), self)
        local_row.addWidget(self.local_path, 1)
        local_row.addWidget(self.browse_button)
        layout.addLayout(local_row)
        self.rig = QComboBox(self)
        self.rig.setObjectName("refit_body_local_rig")
        self.rig.addItem(self.tr("Rig: from the file's path or its bone palette"), "")
        for folder, label in PLAYER_RIGS:
            self.rig.addItem(self.tr("Rig: {name}").format(name=label), folder)
        layout.addWidget(self.rig)
        self.status = QLabel(self)
        self.status.setObjectName("refit_body_source_status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.load_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.load_button.setText(self.tr("Load body"))
        self.load_button.setObjectName("refit_body_source_load")
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(self._load)
        self.buttons.rejected.connect(self.reject)
        self.options.buttonToggled.connect(self._refresh)
        self.refresh_button.clicked.connect(self._scan)
        self.browse_button.clicked.connect(self._browse)
        self.local_path.textChanged.connect(self._refresh)
        self.dmm_list.currentRowChanged.connect(self._refresh)
        self._refresh()

    # -- state --------------------------------------------------------------------------------

    def source(self) -> str:
        return "dmm" if self.dmm_option.isChecked() else "local" if self.local_option.isChecked() else "archive"

    def _busy(self) -> bool:
        return self._runner.busy

    def _refresh(self, *_args) -> None:
        source = self.source()
        self.dmm_list.setVisible(source == "dmm")
        self.refresh_button.setVisible(source == "dmm")
        for widget in (self.local_path, self.browse_button, self.rig):
            widget.setVisible(source == "local")
        if source == "dmm" and not self._scan_started and not self._closed:
            self._scan()
        ready = (source == "archive" or (source == "dmm" and self.dmm_list.currentRow() >= 0)
                 or (source == "local" and bool(self.local_path.text().strip())))
        self.load_button.setEnabled(ready and not self._busy())

    def selected_candidate(self):
        from cdmw.services.mesh_refit_body_sources import local_body_candidate

        if self.source() == "dmm":
            row = self.dmm_list.currentRow()
            return self._candidates[row] if 0 <= row < len(self._candidates) else None
        if self.source() == "local":
            return local_body_candidate(self.local_path.text().strip())
        return None

    # -- work ---------------------------------------------------------------------------------

    def _start(self, task, done) -> None:
        self._runner.start(task, done, self.status.setText)

    def _refresh_if_alive(self) -> None:
        try:
            self._refresh()
        except RuntimeError:
            pass  # the dialog was deleted first

    def _scan(self) -> None:
        from cdmw.services.mesh_refit_body_sources import scan_dmm_body_mods

        folder = self._dmm_folder
        self._scan_started = True
        self.status.setText(self.tr("Looking for body mods in DMM's library..."))
        self._start(lambda _log, stop: scan_dmm_body_mods(folder, stop_event=stop), self._show_candidates)

    def _show_candidates(self, scan) -> None:
        self._candidates = tuple(scan)
        skipped = tuple(getattr(scan, "skipped", ()) or ())
        self.dmm_list.clear()
        for candidate in self._candidates:
            item = QListWidgetItem(candidate.display)
            item.setToolTip(f"{candidate.game_path}\n{candidate.file}")
            self.dmm_list.addItem(item)
        self.status.setText(self.tr("{count} body PAC(s) found in DMM's library.").format(count=len(self._candidates))
                            if self._candidates else self.tr("No DMM mod in the library ships a body PAC."))
        if skipped:
            self.status.setText(self.status.text() + " " + self.tr("Skipped: {mods}.").format(
                mods=", ".join(f"{name} ({reason})" for name, reason in skipped)))
        self._refresh()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self.tr("Choose Body PAC"), self.local_path.text(),
                                              self.tr("PAC meshes (*.pac)"))
        if path:
            self.local_path.setText(path)

    def _load(self) -> None:
        if self.source() == "archive":
            self.choice = RefitBodyChoice("archive")
            self.accept()
            return
        try:
            candidate = self.selected_candidate()
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if candidate is None:
            return
        rig = str(self.rig.currentData() or "") if self.source() == "local" else ""
        dependencies, read, root = self._dependencies, self._read, refit_body_staging_root()
        self.status.setText(self.tr("Checking and copying the body..."))
        self._start(lambda _log, stop: stage_body_task(candidate, rig, dependencies, read, root, stop),
                    self._staged)

    def _staged(self, choice) -> None:
        self.choice = choice
        self.status.setText(choice.readout)
        self.accept()

    def done(self, result: int) -> None:
        # Close invalidates every late result and asks running work to stop.
        self._closed = True
        self._runner.invalidate()
        super().done(result)


def choose_refit_body_source(parent, *, dependencies=None, read=None, dmm_folder: str = "",
                             initial_source: str = "archive", allow_archive: bool = True,
                             browse_now: bool = False) -> RefitBodyChoice:
    dialog = RefitBodySourceDialog(parent, dependencies=dependencies, read=read, dmm_folder=dmm_folder,
                                   initial_source=initial_source, allow_archive=allow_archive)
    if browse_now and initial_source == "local":
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, dialog, dialog._browse)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.choice is None:
            raise ValueError("Body selection cancelled; loaded meshes are unchanged")
        return dialog.choice
    finally:
        dialog.deleteLater()


__all__ = ["PLAYER_RIGS", "RefitBodyChoice", "RefitBodySourceDialog", "choose_refit_body_source",
           "refit_body_staging_root", "rig_skeletons", "stage_body_task"]
