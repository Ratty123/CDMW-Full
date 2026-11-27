"""Voiceover & Script: every voice line by speaker, language and base/DLC, with its subtitle.

The catalog (about 484,000 voice `.wem`), subtitle tables and filtering all run on the studio's
lanes; this page only shows the filtered rows it is handed (the first `SHOWN_ROWS`).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.voiceover_matching import (
    SOURCE_ALL,
    SOURCE_BASE,
    SOURCE_DLC,
    SUBTITLE_FOLDER_BY_VOICE_LANGUAGE,
    VOICE_LANGUAGES,
    VoiceFilter,
    filter_voice_lines,
    speaker_counts,
)
from cdmw.ui.audio_studio.audition import AuditionPanel

LANE_CATALOG = "vo_catalog"
LANE_SUBTITLES = "vo_subtitles"
LANE_FILTER = "vo_filter"
LANE_EXPORT = "vo_export"
SHOWN_ROWS = 2_000
SUBTITLE_LANGUAGES = ("eng", "kor", "jpn", "zho-cn", "zho-tw", "fre", "ger", "spa-es", "spa-mx", "por-br", "ita",
                      "pol", "rus", "tur", "ara")
_LINE_ROLE = Qt.ItemDataRole.UserRole + 1


class VoiceoverPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioVoiceoverPage")
        self.catalog = None
        self.subtitles = None
        self.shown = ()
        self.matching = ()
        self._requested = False
        self._pending_wem = ""

        layout = QVBoxLayout(self)
        self.status_label = QLabel("Voice lines are listed when this page is first shown.")
        self.status_label.setObjectName("audioStudioVoiceStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        from cdmw.ui.wrapping_layout import WrappingLayout

        filters = WrappingLayout()
        filters.setSpacing(6)
        self.speaker_combo = QComboBox()
        self.speaker_combo.setObjectName("audioStudioSpeaker")
        self.speaker_combo.setEditable(True)
        self.speaker_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.speaker_combo.setMinimumContentsLength(12)
        self.language_combo = QComboBox()
        self.language_combo.setObjectName("audioStudioVoiceLanguage")
        self.language_combo.addItem("All voice languages", "")
        for language in VOICE_LANGUAGES:
            self.language_combo.addItem(language, language)
        self.source_combo = QComboBox()
        self.source_combo.setObjectName("audioStudioVoiceSource")
        self.source_combo.addItem("Base and DLC", SOURCE_ALL)
        self.source_combo.addItem("Base game", SOURCE_BASE)
        self.source_combo.addItem("dlc_01", SOURCE_DLC)
        self.named_only = QCheckBox("Named lines only")
        self.named_only.setObjectName("audioStudioNamedOnly")
        self.named_only.setChecked(True)
        self.subtitle_combo = QComboBox()
        self.subtitle_combo.setObjectName("audioStudioSubtitleLanguage")
        for language in SUBTITLE_LANGUAGES:
            self.subtitle_combo.addItem(language, language)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("audioStudioVoiceSearch")
        self.search_edit.setMinimumWidth(180)
        self.search_edit.setPlaceholderText("Search subtitles, string keys or file names")
        for label, widget in (("Speaker", self.speaker_combo), ("Voice", self.language_combo),
                              ("", self.source_combo), ("Subtitles", self.subtitle_combo)):
            if label:
                filters.addWidget(QLabel(label))
            filters.addWidget(widget)
        filters.addWidget(self.named_only)
        filters.addWidget(self.search_edit)
        layout.addLayout(filters)

        self.table = QTableWidget(0, 7)
        self.table.setObjectName("audioStudioVoiceTable")
        self.table.setHorizontalHeaderLabels(
            ["Voice file", "Speaker", "Voice language", "Base or DLC", "String table", "String key", "Subtitle"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setProperty("_cdmwPrimaryColumn", 6)
        self.table.setProperty("_cdmwKeepElide", True)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for col, width in ((0, 185), (1, 115), (2, 92), (3, 82), (4, 110), (5, 145)):
            self.table.setColumnWidth(col, width)
        self.table.setMinimumHeight(140)
        layout.addWidget(self.table, 1)

        self.advisory_label = QLabel("")
        self.advisory_label.setObjectName("audioStudioDmmAdvisory")
        self.advisory_label.setWordWrap(True)
        layout.addWidget(self.advisory_label)

        self.subtitle_preview_card = QFrame()
        self.subtitle_preview_card.setObjectName("audioStudioSubtitleCard")
        self.subtitle_preview_card.setProperty("surfaceCard", True)
        sub_layout = QVBoxLayout(self.subtitle_preview_card)
        sub_layout.setContentsMargins(8, 6, 8, 6)
        sub_layout.setSpacing(2)
        self.subtitle_meta_label = QLabel("Select a voice line to read its matched subtitle here.")
        self.subtitle_meta_label.setObjectName("HintLabel")
        self.subtitle_meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.subtitle_preview_label = QLabel("")
        self.subtitle_preview_label.setObjectName("audioStudioSubtitlePreview")
        self.subtitle_preview_label.setWordWrap(True)
        self.subtitle_preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sub_layout.addWidget(self.subtitle_meta_label)
        sub_layout.addWidget(self.subtitle_preview_label)
        layout.addWidget(self.subtitle_preview_card)

        actions = WrappingLayout()
        actions.setSpacing(6)
        self.play_button = QPushButton("Play")
        self.play_button.setObjectName("audioStudioVoicePlay")
        self.edit_subtitle_button = QPushButton("Edit Subtitle in Edit Translations")
        self.edit_subtitle_button.setObjectName("audioStudioEditSubtitle")
        self.sheet_format = QComboBox()
        self.sheet_format.setObjectName("audioStudioSheetFormat")
        self.sheet_format.addItem("CSV", ",")
        self.sheet_format.addItem("TSV", "\t")
        self.export_button = QPushButton("Export WAV + Script...")
        self.export_button.setObjectName("audioStudioExportVoice")
        self.batch_button = QPushButton("Add to Batch Replace")
        self.batch_button.setObjectName("audioStudioAddToBatch")
        for widget in (self.play_button, self.edit_subtitle_button):
            actions.addWidget(widget)
        self.cancel_export_button = QPushButton("Cancel Export")
        self.cancel_export_button.setObjectName("audioStudioCancelExport")
        self.cancel_export_button.setEnabled(False)
        for widget in (self.sheet_format, self.export_button, self.cancel_export_button, self.batch_button):
            actions.addWidget(widget)
        layout.addLayout(actions)
        self.audition = AuditionPanel(self)
        layout.addWidget(self.audition)

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self.refilter)
        for signal in (self.language_combo.currentIndexChanged, self.source_combo.currentIndexChanged,
                       self.named_only.toggled):
            signal.connect(lambda *_args: self._filter_timer.start())
        self.speaker_combo.currentTextChanged.connect(lambda _text: self._filter_timer.start())
        self.search_edit.textChanged.connect(lambda _text: self._filter_timer.start())
        self.subtitle_combo.currentIndexChanged.connect(self._subtitle_language_changed)
        self.table.itemSelectionChanged.connect(self._update_subtitle_preview)
        self.table.itemDoubleClicked.connect(lambda _item: self.play_selected())
        self.play_button.clicked.connect(self.play_selected)
        self.audition.play_requested.connect(self.play_selected)
        self.edit_subtitle_button.clicked.connect(self.edit_selected_subtitle)
        self.export_button.clicked.connect(self.export_selected)
        self.batch_button.clicked.connect(self.add_selected_to_batch)
        self.cancel_export_button.clicked.connect(self.cancel_export)

    # ------------------------------------------------------------------ loading

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._requested:
            self.load_catalog()

    def names_ready(self, _names) -> None:
        if self.isVisible() and not self._requested:
            self.load_catalog()

    def reset_catalog(self) -> None:
        self._requested = False

    def load_catalog(self) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import build_voice_catalog

        entries = self.studio._archive_entries()
        if not entries:
            self.status_label.setText(
                "Set your Crimson Desert game folder in Browse Archives or Settings to list voice lines."
            )
            return
        self._requested = True
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        language = self.subtitle_combo.currentData()
        self.status_label.setText(f"Listing voice lines among {len(entries):,} archive files and reading "
                                  f"{language} subtitles...")
        self.studio.runner.submit(LANE_CATALOG, lambda stop: build_voice_catalog(entries, lookup, language,
                                                                                  stop_event=stop))
        self._refresh_advisory()

    def _subtitle_language_changed(self, *_args) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import load_subtitles

        if self.catalog is None:
            return
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        language = self.subtitle_combo.currentData()
        self.status_label.setText(f"Reading {language} subtitles...")
        self.studio.runner.submit(LANE_SUBTITLES, lambda stop: load_subtitles(lookup, language, stop_event=stop))

    def lane_succeeded(self, lane: str, result) -> bool:
        if lane == LANE_CATALOG:
            self.catalog, self.subtitles = result, result.subtitles
            self._fill_speakers()
            self.status_label.setText(
                f"{len(result.lines):,} voice lines ({result.named:,} named); {result.matched:,} named lines match a "
                f"subtitle key in {result.subtitles.language}."
            )
            if self._pending_wem:
                path, self._pending_wem = self._pending_wem, ""
                self.open_wem(path)
            else:
                self.refilter()
            return True
        if lane == LANE_SUBTITLES:
            self.subtitles = result
            self.refilter()
            return True
        if lane == LANE_FILTER:
            self.show_rows(result)
            return True
        if lane == LANE_EXPORT:
            self.cancel_export_button.setEnabled(False)
            failures = f" {len(result.failures):,} could not be decoded." if result.failures else ""
            self.status_label.setText(f"Exported {result.wav_count:,} WAV file(s) and {Path(result.sheet_path).name} to "
                                      f"{result.folder}.{failures}")
            return True
        return False

    def lane_failed(self, lane: str, message: str) -> bool:
        if lane in (LANE_CATALOG, LANE_SUBTITLES, LANE_FILTER, LANE_EXPORT):
            if lane == LANE_CATALOG:
                self._requested = False
            self.status_label.setText(message)
            return True
        return False

    def _fill_speakers(self) -> None:
        current = self.speaker_combo.currentText()
        self.speaker_combo.blockSignals(True)
        self.speaker_combo.clear()
        self.speaker_combo.addItem("")
        for speaker, count in speaker_counts(self.catalog.lines)[:3000]:
            self.speaker_combo.addItem(speaker)
            self.speaker_combo.setItemData(self.speaker_combo.count() - 1, f"{count:,} lines", Qt.ItemDataRole.ToolTipRole)
        self.speaker_combo.setEditText(current)
        self.speaker_combo.blockSignals(False)

    # ------------------------------------------------------------------ filtering

    def current_filter(self) -> VoiceFilter:
        return VoiceFilter(self.speaker_combo.currentText(), self.language_combo.currentData() or "",
                           self.source_combo.currentData() or SOURCE_ALL, self.search_edit.text(),
                           self.named_only.isChecked())

    def refilter(self) -> None:
        if self.catalog is None:
            return
        lines, subtitles, wanted = self.catalog.lines, self.subtitles, self.current_filter()
        self.studio.runner.submit(
            LANE_FILTER, lambda stop: (filter_voice_lines(lines, wanted, subtitles, stopped=stop.is_set), subtitles)
        )

    def show_rows(self, result) -> None:
        found, subtitles = result
        self.matching = tuple(found)
        self.shown = self.matching[:SHOWN_ROWS]
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(self.shown))
        for row, line in enumerate(self.shown):
            subtitle = subtitles.get(line.string_key) if subtitles is not None and line.string_key else None
            cells = (line.stem, line.speaker, line.language, line.source, subtitle.table if subtitle else "",
                     line.string_key, subtitle.text if subtitle else "")
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setData(_LINE_ROLE, line)
                    item.setToolTip(line.path)
                self.table.setItem(row, column, item)
        self.table.setUpdatesEnabled(True)
        more = f" (showing the first {SHOWN_ROWS:,})" if len(self.matching) > SHOWN_ROWS else ""
        self.status_label.setText(f"{len(self.matching):,} voice line(s) match{more}.")
        self._refresh_advisory()
        self._update_subtitle_preview()

    def _update_subtitle_preview(self) -> None:
        lines = self.selected_lines()
        if not lines:
            self.subtitle_meta_label.setText("Select a voice line to read its matched subtitle here.")
            self.subtitle_preview_label.setText("")
            return
        line = lines[0]
        subtitle = self.subtitles.get(line.string_key) if self.subtitles is not None and line.string_key else None
        speaker = line.speaker or "Unknown speaker"
        key_part = f" · Key: {line.string_key}" if line.string_key else " · No subtitle string key"
        table_part = f" ({subtitle.table})" if subtitle and subtitle.table else ""
        self.subtitle_meta_label.setText(f"{speaker} · {line.language}{key_part}{table_part}")
        if subtitle and subtitle.text:
            self.subtitle_preview_label.setText(subtitle.text)
        elif line.string_key:
            self.subtitle_preview_label.setText(
                f"No subtitle text found in '{self.subtitle_combo.currentText()}' for {line.string_key}."
            )
        else:
            self.subtitle_preview_label.setText("Numeric or unlinked voice file (no string key in filename).")

    def selected_lines(self) -> list:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()}) if self.table.selectionModel() else []
        return [self.table.item(row, 0).data(_LINE_ROLE) for row in rows if self.table.item(row, 0) is not None]

    # ------------------------------------------------------------------ actions

    def open_wem(self, path: str) -> None:
        """Shows a `.wem` from Browse Archives here and plays it."""

        from cdmw.services.audio_studio_service import AuditionRequest

        normalized = str(path or "").replace("\\", "/").strip("/").casefold()
        if self.catalog is None:
            self._pending_wem = normalized
            if not self._requested:
                self.load_catalog()
        else:
            stem = normalized.rsplit("/", 1)[-1][:-4]
            self.named_only.setChecked(not stem.isdigit())
            self.search_edit.setText(stem)
            self.refilter()
        self.studio.audition_request(self, AuditionRequest(wem_path=normalized), normalized.rsplit("/", 1)[-1])

    def play_selected(self) -> None:
        from cdmw.services.audio_studio_service import AuditionRequest

        lines = self.selected_lines()
        if not lines:
            if self.audition.wav_path:
                self.audition.play()
            return
        self.studio.audition_request(self, AuditionRequest(wem_path=lines[0].path), lines[0].stem)

    def edit_selected_subtitle(self) -> None:
        lines = [line for line in self.selected_lines() if line.string_key]
        if not lines:
            QMessageBox.information(self, "Edit Subtitle", "Select a voice line that has a subtitle key.")
            return
        opener = self.studio.host.open_translation
        if opener is None:
            QMessageBox.information(self, "Edit Subtitle", "Edit Translations is not available here.")
            return
        language = self.subtitle_combo.currentData() or SUBTITLE_FOLDER_BY_VOICE_LANGUAGE.get(lines[0].language, "eng")
        opener(language, lines[0].string_key)

    def export_selected(self) -> None:
        from cdmw.services.audio_studio_service import lookup_from_browser_mapping
        from cdmw.services.voiceover_service import export_voice_lines

        lines = self.selected_lines()
        if not lines:
            lines = list(self.matching)
            if not lines:
                QMessageBox.information(self, "Export WAV + Script", "No voice lines match the filter.")
                return
            answer = QMessageBox.question(
                self, "Export WAV + Script",
                f"No rows are selected. Export all {len(lines):,} voice lines that match the filter?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        folder = QFileDialog.getExistingDirectory(self, "Export WAV + Script To")
        if not folder:
            return
        lookup = lookup_from_browser_mapping(self.studio._mapping())
        subtitles, delimiter = self.subtitles, self.sheet_format.currentData()
        self.status_label.setText(f"Exporting {len(lines):,} voice line(s)...")
        self.cancel_export_button.setEnabled(True)
        self.studio.runner.submit(LANE_EXPORT, lambda stop: export_voice_lines(
            lines, lookup, Path(folder), subtitles=subtitles, delimiter=delimiter, stop_event=stop))

    def cancel_export(self) -> None:
        self.studio.runner.cancel(LANE_EXPORT)
        self.cancel_export_button.setEnabled(False)
        self.status_label.setText("Export cancelled; nothing was written.")

    def add_selected_to_batch(self) -> None:
        lines = self.selected_lines()
        if not lines:
            QMessageBox.information(self, "Batch Replace", "Select the voice lines to replace first.")
            return
        add = getattr(self.studio.batch_page, "add_targets", None)
        if callable(add):
            add([line.path for line in lines])
            self.studio.tabs.setCurrentWidget(self.studio.batch_page)

    def _refresh_advisory(self) -> None:
        from cdmw.domain.audio.voiceover_matching import dmm_language_advisory

        getter = self.studio.host.dmm_selected_language
        language = self.language_combo.currentData()
        if getter is None or not language:
            self.advisory_label.setText("")
            return
        try:
            selected = getter()
        except Exception:  # noqa: BLE001 - the advisory is informational
            selected = ""
        self.advisory_label.setText(dmm_language_advisory([language], selected))

    def shutdown(self) -> None:
        self._filter_timer.stop()


__all__ = ["VoiceoverPage"]
