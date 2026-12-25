"""What waits to be exported: replaced voice lines and sounds, and the volume changes.

The strip stays at the bottom of every Audio & Voiceover tab. Its list and options open
above it; Export Mod checks the list first and writes everything as one DMM loose mod.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.audio_batch_plan import (
    AUDIO_INPUTS,
    ROUTE_REFUSED,
    TARGET_NAMED_VOICE,
    NormalizationSpec,
    plan_batch,
    split_bank_sound,
)
from cdmw.domain.audio.bus_mixer import INIT_BANK_PATH, BusMixerError
from cdmw.domain.audio.voiceover_matching import (
    classify_wem_path,
    dmm_language_advisory,
)
from cdmw.ui.list_columns import ListColumns
from cdmw.ui.panel_widgets import CollapsibleSection
from cdmw.ui.wrapping_layout import BesideOrBelow, WrappingLayout

LANE_BATCH_CHECK = "batch_check"
NORMALIZE_MODES = ("none", "peak", "loudnorm")
EMPTY_TEXT = "Nothing to export yet. Press Replace... on a voice line or a sound, or change a volume."
_ROUTE_LABELS = {"wem_as_is": ".wem as is", "pcm": "16-bit PCM", "wwise_vorbis": "Wwise Vorbis (WwiseConsole)",
                 ROUTE_REFUSED: "Refused"}
_HOW_IT_WORKS = (
    "Everything here is written as one DMM loose mod; the installed game is not changed. Sounds a bank plays become "
    "16-bit PCM (the banks are updated to match). Named voice lines need Wwise Vorbis, which only your own Wwise "
    "2023.1 WwiseConsole writes, or a .wem you made."
)


def batch_files(plan, lookup, entries, work_root: Path, encoder, volumes=None):
    """`build(log, stop_event, notes)` for the loose-mod writer: the files of a checked plan, with
    the volume changes (a bank plan and what it changes) when there are any."""

    from cdmw.services.voiceover_service import build_batch_replacements

    def build(log, stop_event, notes):
        output = build_batch_replacements(plan, lookup, entries, work_root=work_root, encoder=encoder,
                                          stop_event=stop_event, on_log=log)
        notes.extend(output.notes)
        notes.extend(plan.advisories)
        files = list(output.files)
        if volumes is not None:
            from cdmw.services.archive_workflow_service import apply_sound_bank_edits
            from cdmw.services.audio_studio_service import active_entry

            if any(path.casefold() == INIT_BANK_PATH for path, _data in files):
                raise ValueError("A replaced sound and a volume change both rewrite the same bank. Reset the "
                                 "volume changes and export them on their own.")
            data, changes = apply_sound_bank_edits(active_entry(lookup, INIT_BANK_PATH), volumes[0], entries,
                                                   stop_event=stop_event, on_log=log)
            notes.append(f"{len(changes):,} volume change(s) written.")
            files.append((INIT_BANK_PATH, data))
        return files

    return build


class ReplacementTray(QFrame):
    """The strip under the tabs: a count, the list on request, and one export for everything."""

    changed = Signal()

    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioReplacements")
        self.setProperty("surfaceCard", True)
        self.targets: list[str] = []
        self.sources: dict[str, str] = {}
        self.labels: dict[str, str] = {}
        self.plan = None
        self._export_when_checked = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)
        self.details = self._build_details()
        self.details.hide()
        layout.addWidget(self.details, 1)
        layout.addLayout(self._build_strip())

        self.choose_button.clicked.connect(self._choose_for_selected)
        self.match_button.clicked.connect(self._match_folder)
        self.remove_button.clicked.connect(self._remove_selected)
        self.check_button.clicked.connect(self.check)
        self.write_button.clicked.connect(self.write)
        self.wwise_browse.clicked.connect(self._browse_wwise)
        self.wwise_detect.clicked.connect(self.detect_wwise)
        self.wwise_edit.editingFinished.connect(self._save_wwise)
        self.table.itemSelectionChanged.connect(self._refresh_row_buttons)
        self.normalize_combo.currentIndexChanged.connect(self._normalization_changed)
        for spin in (self.peak_spin, self.loudness_spin):
            spin.valueChanged.connect(lambda _value: self._invalidate())
        self.prefer_vorbis.toggled.connect(lambda _checked: self._invalidate())
        configured = self.studio.host.wwise_console_path() if self.studio.host.wwise_console_path else ""
        self.wwise_edit.setText(configured)
        self._update_wwise_status()
        self._normalization_changed()
        self.refresh()

    # ------------------------------------------------------------------ building

    def _build_strip(self) -> QHBoxLayout:
        from cdmw.ui.saved_work.add_to_project import AddToProjectAction

        row = QHBoxLayout()
        self.list_button = QToolButton()
        self.list_button.setObjectName("audioStudioReplacementList")
        self.list_button.setCheckable(True)
        self.list_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.list_button.setArrowType(Qt.ArrowType.RightArrow)
        self.list_button.setText("Replacements")
        self.list_button.setToolTip(_HOW_IT_WORKS)
        self.list_button.toggled.connect(self._show_details)
        self.status_label = QLabel(EMPTY_TEXT)
        self.status_label.setObjectName("audioStudioBatchStatus")
        self.status_label.setWordWrap(True)
        self.write_button = QPushButton("Export Mod...")
        self.write_button.setObjectName("audioStudioBatchWrite")
        self.write_button.setProperty("primaryAction", True)
        self.write_button.setToolTip("Check everything that waits here and write it as one DMM loose mod")
        self.project_action = AddToProjectAction(self, kind="audio_edit", studio="audio_batch",
                                                 collect=self._project_edits)
        self.project_action.status.connect(lambda text, _error: self.status_label.setText(text))
        row.addWidget(self.list_button)
        row.addWidget(self.status_label, 1)
        row.addWidget(self.project_action.button)
        return row

    def _build_details(self) -> QWidget:
        sounds = QWidget()
        layout = QVBoxLayout(sounds)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("audioStudioBatchTable")
        self.table.setHorizontalHeaderLabels(["Sound", "Replacement file", "Written as", "Notes"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.columns = ListColumns(self.table, "audio_replacements", (0, 1, 3, 2), least={0: 24, 1: 24, 3: 20}, spare=1)
        self.table.setMinimumHeight(110)
        layout.addWidget(self.table, 1)

        rows = WrappingLayout()
        rows.setSpacing(6)
        self.choose_button = QPushButton("Choose File...")
        self.choose_button.setObjectName("audioStudioBatchChoose")
        self.choose_button.setToolTip("Choose the replacement for the selected rows")
        self.match_button = QPushButton("Match Files from Folder...")
        self.match_button.setObjectName("audioStudioBatchMatch")
        self.match_button.setToolTip("Give each row the file in a folder that has the same name")
        self.remove_button = QPushButton("Remove")
        self.remove_button.setObjectName("audioStudioBatchRemove")
        self.check_button = QPushButton("Check")
        self.check_button.setObjectName("audioStudioBatchCheck")
        self.check_button.setToolTip("Compare lengths and sizes with the originals. Export Mod does this too.")
        for widget in (self.choose_button, self.match_button, self.remove_button, self.check_button):
            rows.addWidget(widget)
        layout.addLayout(rows)
        self.advisory_label = QLabel("")
        self.advisory_label.setObjectName("audioStudioBatchAdvisory")
        self.advisory_label.setWordWrap(True)
        self.advisory_label.hide()
        layout.addWidget(self.advisory_label)
        self.options = CollapsibleSection("Options", expanded=False)
        self.options.setObjectName("audioStudioReplacementOptions")
        self.options.body_layout.addLayout(self._build_options())
        self.options.layout().addStretch(1)
        # Beside the sounds, the options leave the height to the page above.
        return BesideOrBelow(sounds, self.options, beside=900, second_width=460)

    def _build_options(self) -> QFormLayout:
        options = QFormLayout()
        self.normalize_combo = QComboBox()
        self.normalize_combo.setObjectName("audioStudioNormalize")
        self.normalize_combo.addItem("Keep the file's own volume", NORMALIZE_MODES[0])
        self.normalize_combo.addItem("Same peak level", NORMALIZE_MODES[1])
        self.normalize_combo.addItem("Same loudness (ffmpeg loudnorm)", NORMALIZE_MODES[2])
        self.peak_spin = QDoubleSpinBox()
        self.peak_spin.setObjectName("audioStudioPeakDb")
        self.peak_spin.setRange(-30.0, 0.0)
        self.peak_spin.setValue(-1.0)
        self.peak_spin.setSuffix(" dBFS")
        self.loudness_spin = QDoubleSpinBox()
        self.loudness_spin.setObjectName("audioStudioLoudness")
        self.loudness_spin.setRange(-40.0, -5.0)
        self.loudness_spin.setValue(-16.0)
        self.loudness_spin.setSuffix(" LUFS")
        self.prefer_vorbis = QCheckBox("Wwise Vorbis for sounds and music too")
        self.prefer_vorbis.setToolTip("Smaller files than PCM. Voice lines always use the voice encoder.")
        self.prefer_vorbis.setObjectName("audioStudioPreferVorbis")
        options.addRow("Volume", self.normalize_combo)
        options.addRow("Peak target", self.peak_spin)
        options.addRow("Loudness target", self.loudness_spin)
        wwise_row = QHBoxLayout()
        self.wwise_edit = QLineEdit()
        self.wwise_edit.setObjectName("audioStudioWwiseConsole")
        self.wwise_edit.setPlaceholderText("WwiseConsole.exe of a Wwise 2023.1 install (optional)")
        self.wwise_browse = QPushButton("Browse...")
        self.wwise_detect = QPushButton("Detect")
        self.wwise_detect.setObjectName("audioStudioWwiseDetect")
        wwise_row.addWidget(self.wwise_edit, 1)
        wwise_row.addWidget(self.wwise_browse)
        wwise_row.addWidget(self.wwise_detect)
        options.addRow("Voice encoder", wwise_row)
        self.wwise_status = QLabel("")
        self.wwise_status.setObjectName("audioStudioWwiseStatus")
        self.wwise_status.setWordWrap(True)
        options.addRow("", self.wwise_status)
        options.addRow("", self.prefer_vorbis)
        self._options_form = options
        return options

    # ------------------------------------------------------------------ what the strip shows

    def _show_details(self, shown: bool) -> None:
        self.list_button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)
        self.details.setVisible(shown)

    def show_list(self) -> None:
        self.list_button.setChecked(True)

    def _volume_changes(self) -> int:
        return self.studio.mixer_page.change_count()

    def refresh(self) -> None:
        """Counts what waits, and shows the export only when there is something to export."""

        volumes, count = self._volume_changes(), len(self.targets)
        waiting = bool(count or volumes)
        for widget in (self.write_button, self.project_action.button):
            widget.setVisible(waiting)
        self.list_button.setVisible(bool(count) or self.details.isVisibleTo(self))
        self.list_button.setText(f"Replacements ({count:,})" if count else "Replacements")
        missing = sum(1 for target in self.targets if not self.sources.get(target))
        refused = self.plan is not None and bool(self.plan.refused)
        self.write_button.setEnabled(waiting and not missing and not refused)
        self.check_button.setEnabled(bool(count) and not missing)
        self.match_button.setEnabled(bool(count))
        self._refresh_row_buttons()
        if self.plan is not None:
            return
        parts = []
        if missing:
            parts.append(f"{missing:,} of {count:,} still need a file.")
        elif needs := self._needs_encoder():
            parts.append(f"{needs:,} voice line(s) need a .wem file, or Wwise as the voice encoder under Options.")
        elif count:
            parts.append(f"{count:,} ready to check and export.")
        if volumes:
            parts.append(f"{volumes:,} volume change(s).")
        self.status_label.setText(" ".join(parts) or EMPTY_TEXT)

    def _needs_encoder(self) -> int:
        from cdmw.services.voiceover_service import target_kind

        if self.wwise_console():
            return 0
        return sum(1 for target in self.targets if target_kind(target) == TARGET_NAMED_VOICE
                   and PureWindowsPath(self.sources.get(target, "")).suffix.casefold() != ".wem")

    def _refresh_row_buttons(self) -> None:
        selected = bool(self._selected_targets())
        self.choose_button.setEnabled(selected)
        self.remove_button.setEnabled(selected)

    def _normalization_changed(self, *_args) -> None:
        mode = self.normalize_combo.currentData()
        self._options_form.setRowVisible(self.peak_spin, mode == NORMALIZE_MODES[1])
        self._options_form.setRowVisible(self.loudness_spin, mode == NORMALIZE_MODES[2])
        self._invalidate()

    # ------------------------------------------------------------------ rows

    def add_targets(self, paths, *, labels: dict[str, str] | None = None) -> None:
        for path in paths:
            normalized = str(path).replace("\\", "/").strip("/").casefold()
            if normalized not in self.targets:
                self.targets.append(normalized)
            if labels and labels.get(path):
                self.labels[normalized] = labels[path]
        self._invalidate()

    def set_source(self, target: str, source: str) -> None:
        self.sources[str(target).casefold()] = str(source)
        self._invalidate()

    def replace(self, targets: dict[str, str], *, one_file: bool = False, title: str = "") -> None:
        """Replace...: one file for a sound (or for all `targets` with `one_file`), or, for several
        lines, the list to match them with a folder.

        `targets` maps each target to the name the list shows for it.
        """

        if not targets:
            return
        if len(targets) > 1 and not one_file:
            self.add_targets(targets, labels=targets)
            self.show_list()
            return
        path = self._ask_for_audio(f"Replace {title or next(iter(targets.values()))}")
        if path:
            self.add_targets(targets, labels=targets)
            for target in targets:
                self.set_source(target, path)

    def label_of(self, target: str) -> str:
        return self.labels.get(target) or target.rsplit("/", 1)[-1].removesuffix(".wem")

    def _fill(self) -> None:
        items = {item.target_path: item for item in self.plan.items} if self.plan is not None else {}
        self.table.setRowCount(len(self.targets))
        for row, target in enumerate(self.targets):
            item = items.get(target)
            route = _ROUTE_LABELS.get(item.route, item.route) if item is not None else ""
            notes = (item.refusal or "; ".join(item.warnings)) if item is not None else ""
            source = self.sources.get(target, "")
            shown = (self.label_of(target), PureWindowsPath(source).name, route, notes)
            for column, (text, tip) in enumerate(zip(shown, (target, source, route, notes))):
                cell = QTableWidgetItem(text)
                cell.setToolTip(tip)
                self.table.setItem(row, column, cell)

    def _selected_targets(self) -> list[str]:
        model = self.table.selectionModel()
        rows = sorted({index.row() for index in model.selectedRows()}) if model is not None else []
        return [self.targets[row] for row in rows if row < len(self.targets)]

    def _ask_for_audio(self, title: str) -> str:
        patterns = " ".join(f"*{suffix}" for suffix in (*AUDIO_INPUTS, ".wem"))
        path, _selected = QFileDialog.getOpenFileName(self, title, "", f"Audio ({patterns})")
        return path

    def _choose_for_selected(self) -> None:
        targets = self._selected_targets()
        path = self._ask_for_audio("Replacement Audio") if targets else ""
        if path:
            for target in targets:
                self.sources[target] = path
            self._invalidate()

    def _match_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Folder With Replacement Audio")
        if folder:
            matched = self.match_folder(Path(folder))
            self.status_label.setText(f"Matched {matched:,} of {len(self.targets):,} by file name.")

    def match_folder(self, folder: Path) -> int:
        """Sets each target's replacement to the file in `folder` with the same name stem."""

        by_stem = {}
        for path in sorted(Path(folder).iterdir()):
            if path.is_file() and path.suffix.casefold() in (*AUDIO_INPUTS, ".wem"):
                by_stem.setdefault(path.stem.casefold(), str(path))
        matched = 0
        for target in self.targets:
            bank_sound = split_bank_sound(target)
            stem = str(bank_sound[1]) if bank_sound else target.rsplit("/", 1)[-1][:-4]
            if stem in by_stem:
                self.sources[target] = by_stem[stem]
                matched += 1
        self._invalidate()
        return matched

    def _remove_selected(self) -> None:
        for target in self._selected_targets():
            self.targets.remove(target)
            self.sources.pop(target, None)
            self.labels.pop(target, None)
        self._invalidate()

    def _invalidate(self) -> None:
        """The list changed, so what was checked no longer counts."""

        self.plan = None
        self._export_when_checked = False
        self.advisory_label.hide()
        self._fill()
        self.refresh()
        self.changed.emit()

    # ------------------------------------------------------------------ WwiseConsole

    def wwise_console(self) -> str:
        from cdmw.services.voiceover_service import find_wwise_console

        configured = self.wwise_edit.text().strip()
        path, _note = find_wwise_console(configured) if configured else ("", "")
        return path if path and Path(path).is_file() else ""

    def detect_wwise(self) -> None:
        from cdmw.services.voiceover_service import find_wwise_console

        path, note = find_wwise_console("")
        if path:
            self.wwise_edit.setText(path)
            self._save_wwise()
        self.wwise_status.setText(note or f"Found {path}.")

    def _browse_wwise(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(self, "WwiseConsole.exe", "", "WwiseConsole (WwiseConsole.exe)")
        if path:
            self.wwise_edit.setText(path)
            self._save_wwise()

    def _save_wwise(self) -> None:
        saver = self.studio.host.save_wwise_console_path
        if saver is not None:
            saver(self.wwise_edit.text().strip())
        self._invalidate()
        self._update_wwise_status()

    def _update_wwise_status(self) -> None:
        from cdmw.domain.audio.audio_batch_plan import detect_wwise_console

        configured = self.wwise_edit.text().strip()
        if not configured:
            self.wwise_status.setText("No WwiseConsole set: named voice lines take only a .wem you made yourself.")
            return
        _path, note = detect_wwise_console([configured], is_file=lambda path: Path(path).is_file())
        self.wwise_status.setText(note if note else "WwiseConsole is set; named voice lines can take WAV, OGG or MP3.")

    # ------------------------------------------------------------------ check

    def normalization(self) -> NormalizationSpec:
        return NormalizationSpec(self.normalize_combo.currentData(), peak_db=self.peak_spin.value(),
                                 loudness_lufs=self.loudness_spin.value())

    def _check_task(self):
        """The check as a worker task: `task(stop)` measures every pair and returns the plan."""

        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import measure_batch

        pairs = [(target, self.sources[target]) for target in self.targets]
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        wwise = bool(self.wwise_console())
        spec, prefer = self.normalization(), self.prefer_vorbis.isChecked()
        advisory = self._advisory()

        def task(stop):
            measured = measure_batch(pairs, lookup, stop_event=stop)
            return plan_batch(measured, wwise_available=wwise, normalization=spec, prefer_vorbis=prefer,
                              advisories=(advisory,))

        return task

    def _missing(self) -> list[str]:
        return [target for target in self.targets if not self.sources.get(target)]

    def check(self) -> None:
        if not self.targets or self._missing():
            return
        self.status_label.setText(f"Checking {len(self.targets):,} replacement(s)...")
        self.write_button.setEnabled(False)
        self.studio.runner.submit(LANE_BATCH_CHECK, self._check_task())

    def _advisory(self) -> str:
        getter = self.studio.host.dmm_selected_language
        languages = [line.language for line in (classify_wem_path(target) for target in self.targets)
                     if line is not None]
        if getter is None or not languages:
            return ""
        try:
            return dmm_language_advisory(languages, getter())
        except Exception:  # noqa: BLE001 - the advisory is informational
            return ""

    def lane_succeeded(self, lane: str, result) -> bool:
        if lane != LANE_BATCH_CHECK:
            return False
        export, self._export_when_checked = self._export_when_checked, False
        self.plan = result
        self._fill()
        self.refresh()
        refused, warned = len(result.refused), sum(1 for item in result.items if item.warnings)
        self.advisory_label.setText("\n".join(result.advisories))
        self.advisory_label.setVisible(bool(result.advisories))
        self.status_label.setText(f"{len(result.writable):,} ready, {warned:,} with warnings, {refused:,} refused."
                                  + (" Remove or fix the refused rows to export." if refused else ""))
        if refused:
            self.show_list()
        elif export and warned:
            self.show_list()
            self.status_label.setText(f"{warned:,} with warnings. Read the notes, then press Export Mod... again.")
        elif export:
            self.write()
        return True

    def lane_failed(self, lane: str, message: str) -> bool:
        if lane != LANE_BATCH_CHECK:
            return False
        self._export_when_checked = False
        self.refresh()
        self.status_label.setText(message)
        return True

    # ------------------------------------------------------------------ export

    def _volume_plan(self):
        """(plan, what it changes) of the Volume tab, or None when nothing was changed there."""

        return self.studio.mixer_page.waiting_plan()

    def _encoder(self, work_root: Path):
        from cdmw.services.voiceover_service import WwiseConsoleEncoder

        console = self.wwise_console()
        return WwiseConsoleEncoder(console, work_root) if console else None

    def write(self) -> None:
        """Export Mod: checks the list when it was not checked yet, then writes everything as one mod."""

        try:
            volumes = self._volume_plan()
        except BusMixerError as error:
            QMessageBox.warning(self, "Export Mod", str(error))
            return
        if not self.targets:
            if volumes is not None:
                self.studio.write_bank_plan(INIT_BANK_PATH, *volumes)
            return
        if self.plan is None:
            self._export_when_checked = True
            self.check()
            return
        if not self.plan.refused:
            self._write_files(volumes)

    def _write_files(self, volumes) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping

        plan, host = self.plan, self.studio.host
        if host.write_loose_files is None:
            self.status_label.setText("Writing needs Browse Archives; open this tool from the main window.")
            return
        work_root = Path(self.studio.cache_dir).parent / "audio_batch"
        build = batch_files(plan, lookup_from_browser_mapping(self.studio._mapping()), self.studio._archive_entries(),
                            work_root, self._encoder(work_root) if plan.needs_wwise else None, volumes)
        first = plan.items[0].target_path
        bank_sound = split_bank_sound(first)
        host.write_loose_files(build, label_path=bank_sound[0] if bank_sound else first)

    def _project_edits(self):
        """Everything that waits, for Add to Active Project: each finished replacement .wem (built on
        the worker exactly as Export Mod builds it) with the shipped file's SHA-256 and the banks
        rewritten for it, and the volume changes with the SHA-256 of the bank they were made against."""

        from cdmw.services.audio_studio_service import active_entry, lookup_from_browser_mapping
        from cdmw.services.studio_project_components import AudioBankPlan, AudioMedia, audio_component
        from cdmw.services.voiceover_service import build_batch_replacements

        try:
            volumes = self._volume_plan()
        except BusMixerError as error:
            raise ValueError(str(error)) from error
        if not self.targets and volumes is None:
            raise ValueError("Nothing has been changed yet.")
        if self._missing():
            raise ValueError("Every replacement needs a file first.")
        if any(split_bank_sound(target) for target in self.targets):
            raise ValueError("A sound stored inside a bank cannot be added to a project yet. Use Export Mod for it.")
        checked = self.plan
        check = self._check_task() if self.targets and checked is None else None
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        entries = self.studio._archive_entries()
        work_root = Path(self.studio.cache_dir).parent / "audio_batch"
        encoder = self._encoder(work_root)
        names = [text for text, used in (("Voice replacements", self.targets), ("Volume changes", volumes)) if used]

        def prepare(stop, title):
            plan = check(stop) if check is not None else checked
            media: dict = {}
            if plan is not None and plan.items:
                if plan.refused:
                    raise ValueError(f"Remove or fix the refused rows first. {plan.refused[0].refusal}")
                build_batch_replacements(plan, lookup, entries, work_root=work_root, encoder=encoder, stop_event=stop,
                                         media_out=media)
            banks = ()
            if volumes is not None:
                import hashlib

                from cdmw.core.archive_extraction import read_archive_entry_data

                entry = active_entry(lookup, INIT_BANK_PATH)
                if entry is None:
                    raise ValueError(f"The archives hold no {INIT_BANK_PATH}; scan the game's archives first.")
                base = hashlib.sha256(read_archive_entry_data(entry)[0]).hexdigest()
                banks = (AudioBankPlan(INIT_BANK_PATH, volumes[0], base),)
            return audio_component(title, banks=banks, media=tuple(
                AudioMedia(target, data, base, rewritten) for target, (data, base, rewritten) in sorted(media.items())))

        return " and ".join(names), prepare


__all__ = ["ReplacementTray", "batch_files"]
