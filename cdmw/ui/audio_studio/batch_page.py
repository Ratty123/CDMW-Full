"""Batch & Configs: batch voice/sound replacement as one DMM loose mod, and the read-only sound configs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.audio_batch_plan import (
    AUDIO_INPUTS,
    ROUTE_REFUSED,
    NormalizationSpec,
    plan_batch,
)
from cdmw.domain.audio.voiceover_matching import (
    classify_wem_path,
    dmm_language_advisory,
)
from cdmw.ui.audio_studio.config_page import SoundConfigPage

LANE_BATCH_CHECK = "batch_check"
NORMALIZE_MODES = ("none", "peak", "loudnorm")
_ROUTE_LABELS = {"wem_as_is": ".wem as is", "pcm": "16-bit PCM", "wwise_vorbis": "Wwise Vorbis (WwiseConsole)",
                 ROUTE_REFUSED: "Refused"}


class BatchReplacerPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioBatchReplacer")
        self.targets: list[str] = []
        self.sources: dict[str, str] = {}
        self.plan = None
        layout = QVBoxLayout(self)
        hint = QLabel(
            "Replace voice lines and sounds in one DMM loose mod; the installed game is not changed. Sounds a bank "
            "plays become 16-bit PCM (the banks are updated to match). Named voice lines need Wwise Vorbis, which "
            "only your own Wwise 2023.1 WwiseConsole writes, or a .wem you made."
        )
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setObjectName("audioStudioBatchTable")
        self.table.setHorizontalHeaderLabels(["Target file", "Replacement file", "Route", "Warnings"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        rows = QHBoxLayout()
        self.choose_button = QPushButton("Choose Replacement...")
        self.choose_button.setObjectName("audioStudioBatchChoose")
        self.match_button = QPushButton("Match Files from Folder...")
        self.match_button.setObjectName("audioStudioBatchMatch")
        self.remove_button = QPushButton("Remove")
        self.remove_button.setObjectName("audioStudioBatchRemove")
        for widget in (self.choose_button, self.match_button, self.remove_button):
            rows.addWidget(widget)
        rows.addStretch(1)
        layout.addLayout(rows)

        options = QFormLayout()
        self.normalize_combo = QComboBox()
        self.normalize_combo.setObjectName("audioStudioNormalize")
        self.normalize_combo.addItem("No normalization", NORMALIZE_MODES[0])
        self.normalize_combo.addItem("Peak normalize", NORMALIZE_MODES[1])
        self.normalize_combo.addItem("Loudness normalize (ffmpeg loudnorm)", NORMALIZE_MODES[2])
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
        self.prefer_vorbis = QCheckBox("Encode sound effects and music as Wwise Vorbis too (smaller than PCM)")
        self.prefer_vorbis.setObjectName("audioStudioPreferVorbis")
        options.addRow("Normalization", self.normalize_combo)
        options.addRow("Peak target", self.peak_spin)
        options.addRow("Loudness target", self.loudness_spin)
        options.addRow("", self.prefer_vorbis)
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
        options.addRow("WwiseConsole", wwise_row)
        layout.addLayout(options)
        self.wwise_status = QLabel("")
        self.wwise_status.setObjectName("audioStudioWwiseStatus")
        self.wwise_status.setWordWrap(True)
        layout.addWidget(self.wwise_status)
        self.advisory_label = QLabel("")
        self.advisory_label.setObjectName("audioStudioBatchAdvisory")
        self.advisory_label.setWordWrap(True)
        layout.addWidget(self.advisory_label)

        buttons = QHBoxLayout()
        self.status_label = QLabel("Add voice lines from Voiceover & Script, then choose their replacements.")
        self.status_label.setObjectName("audioStudioBatchStatus")
        self.status_label.setWordWrap(True)
        self.check_button = QPushButton("Check Batch")
        self.check_button.setObjectName("audioStudioBatchCheck")
        self.write_button = QPushButton("Write Loose Mod...")
        self.write_button.setObjectName("audioStudioBatchWrite")
        self.write_button.setEnabled(False)
        buttons.addWidget(self.status_label, 1)
        from cdmw.ui.saved_work.add_to_project import AddToProjectAction

        self.project_action = AddToProjectAction(self, kind="audio_edit", studio="audio_batch",
                                                 collect=self._project_edits)
        self.project_action.status.connect(lambda text, _error: self.status_label.setText(text))
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.write_button)
        buttons.addWidget(self.project_action.button)
        layout.addLayout(buttons)

        self.choose_button.clicked.connect(self._choose_for_selected)
        self.match_button.clicked.connect(self._match_folder)
        self.remove_button.clicked.connect(self._remove_selected)
        self.check_button.clicked.connect(self.check)
        self.write_button.clicked.connect(self.write)
        self.wwise_browse.clicked.connect(self._browse_wwise)
        self.wwise_detect.clicked.connect(self.detect_wwise)
        self.wwise_edit.editingFinished.connect(self._save_wwise)
        configured = self.studio.host.wwise_console_path() if self.studio.host.wwise_console_path else ""
        self.wwise_edit.setText(configured)
        self._update_wwise_status()

    # ------------------------------------------------------------------ rows

    def add_targets(self, paths) -> None:
        for path in paths:
            normalized = str(path).replace("\\", "/").strip("/").casefold()
            if normalized not in self.targets:
                self.targets.append(normalized)
        self._invalidate()
        self._fill()

    def set_source(self, target: str, source: str) -> None:
        self.sources[str(target).casefold()] = str(source)
        self._invalidate()
        self._fill()

    def _fill(self) -> None:
        items = {item.target_path: item for item in self.plan.items} if self.plan is not None else {}
        self.table.setRowCount(len(self.targets))
        for row, target in enumerate(self.targets):
            item = items.get(target)
            route = _ROUTE_LABELS.get(item.route, item.route) if item is not None else ""
            notes = (item.refusal or "; ".join(item.warnings)) if item is not None else ""
            for column, text in enumerate((target, self.sources.get(target, ""), route, notes)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                self.table.setItem(row, column, cell)

    def _selected_targets(self) -> list[str]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [self.targets[row] for row in rows if row < len(self.targets)]

    def _choose_for_selected(self) -> None:
        targets = self._selected_targets()
        if not targets:
            QMessageBox.information(self, "Batch Replace", "Select a row first.")
            return
        patterns = " ".join(f"*{suffix}" for suffix in (*AUDIO_INPUTS, ".wem"))
        path, _selected = QFileDialog.getOpenFileName(self, "Replacement Audio", "", f"Audio ({patterns})")
        if path:
            for target in targets:
                self.sources[target] = path
            self._invalidate()
            self._fill()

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
            stem = target.rsplit("/", 1)[-1][:-4]
            if stem in by_stem:
                self.sources[target] = by_stem[stem]
                matched += 1
        self._invalidate()
        self._fill()
        return matched

    def _remove_selected(self) -> None:
        for target in self._selected_targets():
            self.targets.remove(target)
            self.sources.pop(target, None)
        self._invalidate()
        self._fill()

    def _invalidate(self) -> None:
        self.plan = None
        self.write_button.setEnabled(False)

    def _project_edits(self):
        """The checked batch for Add to Active Project: each finished replacement .wem (built on
        the worker exactly as Write Loose Mod builds it), the shipped file's SHA-256 and the banks
        rewritten for it."""

        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.studio_project_components import AudioMedia, audio_component
        from cdmw.services.voiceover_service import WwiseConsoleEncoder, build_batch_replacements

        plan = self.plan
        if plan is None or not plan.items:
            raise ValueError("Check the batch first.")
        if plan.refused:
            raise ValueError("Remove or fix the refused rows first.")
        host = self.studio.host
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        entries = tuple(host.archive_entries()) if host.archive_entries is not None else ()
        work_root = Path(self.studio.cache_dir).parent / "audio_batch"
        console = self.wwise_console()
        encoder = WwiseConsoleEncoder(console, work_root) if plan.needs_wwise and console else None

        def prepare(stop, title):
            media: dict = {}
            build_batch_replacements(plan, lookup, entries, work_root=work_root, encoder=encoder, stop_event=stop,
                                     media_out=media)
            return audio_component(title, media=tuple(AudioMedia(target, data, base, banks)
                                                      for target, (data, base, banks) in sorted(media.items())))

        return "Voice replacements", prepare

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

    # ------------------------------------------------------------------ check and write

    def normalization(self) -> NormalizationSpec:
        return NormalizationSpec(self.normalize_combo.currentData(), peak_db=self.peak_spin.value(),
                                 loudness_lufs=self.loudness_spin.value())

    def check(self) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import measure_batch

        missing = [target for target in self.targets if not self.sources.get(target)]
        if not self.targets or missing:
            QMessageBox.information(self, "Batch Replace", "Every row needs a replacement file." if missing
                                    else "Add voice lines or sounds first.")
            return
        pairs = [(target, self.sources[target]) for target in self.targets]
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        wwise = bool(self.wwise_console())
        spec, prefer = self.normalization(), self.prefer_vorbis.isChecked()
        advisory = self._advisory()
        self.status_label.setText(f"Checking {len(pairs):,} replacement(s)...")
        self.write_button.setEnabled(False)

        def task(stop):
            measured = measure_batch(pairs, lookup, stop_event=stop)
            return plan_batch(measured, wwise_available=wwise, normalization=spec, prefer_vorbis=prefer,
                              advisories=(advisory,))

        self.studio.runner.submit(LANE_BATCH_CHECK, task)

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
        self.plan = result
        self._fill()
        refused, warned = len(result.refused), sum(1 for item in result.items if item.warnings)
        self.advisory_label.setText("\n".join(result.advisories))
        self.status_label.setText(f"{len(result.writable):,} ready, {warned:,} with warnings, {refused:,} refused."
                                  + (" Remove or fix the refused rows to write." if refused else ""))
        self.write_button.setEnabled(bool(result.items) and not refused)
        return True

    def lane_failed(self, lane: str, message: str) -> bool:
        if lane != LANE_BATCH_CHECK:
            return False
        self.status_label.setText(message)
        return True

    def write(self) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import (
            WwiseConsoleEncoder,
            build_batch_replacements,
        )

        plan = self.plan
        host = self.studio.host
        if plan is None or plan.refused or host.write_loose_files is None:
            return
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        entries = tuple(host.archive_entries()) if host.archive_entries is not None else ()
        work_root = Path(self.studio.cache_dir).parent / "audio_batch"
        console = self.wwise_console()
        encoder = WwiseConsoleEncoder(console, work_root) if plan.needs_wwise and console else None

        def build(log, stop_event, notes):
            output = build_batch_replacements(plan, lookup, entries, work_root=work_root, encoder=encoder,
                                              stop_event=stop_event, on_log=log)
            notes.extend(output.notes)
            notes.extend(plan.advisories)
            return list(output.files)

        host.write_loose_files(build, label_path=plan.items[0].target_path)


class BatchAndConfigsPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioBatchPage")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.inner_tabs = QTabWidget(self)
        self.inner_tabs.setObjectName("audioStudioBatchTabs")
        self.replacer = BatchReplacerPage(studio)
        self.config_page = SoundConfigPage(studio)
        self.inner_tabs.addTab(self.replacer, "Batch Replace")
        self.inner_tabs.addTab(self.config_page, "Sound Configs")
        layout.addWidget(self.inner_tabs)
        self.inner_tabs.currentChanged.connect(self._inner_changed)

    def add_targets(self, paths) -> None:
        self.replacer.add_targets(paths)
        self.inner_tabs.setCurrentWidget(self.replacer)

    def lane_succeeded(self, lane: str, result) -> bool:
        return self.replacer.lane_succeeded(lane, result)

    def lane_failed(self, lane: str, message: str) -> bool:
        return self.replacer.lane_failed(lane, message)

    def _inner_changed(self, index: int) -> None:
        if self.inner_tabs.widget(index) is self.config_page:
            self.studio.ensure_configs()


__all__ = ["BatchAndConfigsPage", "BatchReplacerPage"]
