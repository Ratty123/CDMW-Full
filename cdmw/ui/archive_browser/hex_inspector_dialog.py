"""Advanced Hex Inspector and fixed-size in-place byte patcher for Browse Archives."""

from __future__ import annotations

from bisect import bisect_right
import math
from pathlib import Path, PurePosixPath
from typing import Callable, Optional, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QThread, Qt
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.core.action_chart_binary import ActionChart
from cdmw.core.hex_inspector import (
    BytePatch,
    HexSpan,
    coalesce_byte_patches,
    encode_typed_value,
    find_bytes,
    interpret_offset,
    parse_hex_bytes,
    parse_offset_text,
    validate_patched_file,
)
from cdmw.ui.layout_metrics import clamp_font_points
from cdmw.ui.page_header import set_tone
from cdmw.workers.thread_lifetime import release_worker_after_thread
from cdmw.workers.utility_workers import UtilityTaskOutcome, UtilityWorker

SEND_TO_DMM = "dmm"
SAVE_FOLDER = "folder"

_BYTES_PER_ROW = 16
_ASCII_COLUMN = 16
_OFFSET_ROLE = Qt.ItemDataRole.UserRole + 1
_PATCH_TYPES = ("Hex bytes", "u8", "i8", "u16", "i16", "u32", "i32", "f32")
_PATCH_TYPE_KEYS = ("hex", "u8", "i8", "u16", "i16", "u32", "i32", "f32")
_SPAN_TINTS: dict[str, QColor] = {
    "animation": QColor(70, 130, 220, 28),
    "node": QColor(80, 175, 110, 28),
    "strings": QColor(165, 105, 200, 28),
    "events": QColor(210, 115, 70, 28),
    "table": QColor(70, 170, 185, 28),
    "header": QColor(145, 145, 165, 28),
}
_MODIFIED_TINT = QColor(217, 140, 30, 80)


def _file_name(path: str) -> str:
    return PurePosixPath(str(path or "").replace("\\", "/")).name


def _format_float(value: Optional[float]) -> str:
    if value is None:
        return "-"
    if not math.isfinite(value):
        return str(value)
    return f"{value:.6g}"


class HexTableModel(QAbstractTableModel):
    """Virtualized 16-byte-per-row hex + ASCII table backed directly by byte buffers."""

    def __init__(
        self,
        original: bytes,
        spans: Sequence[HexSpan] = (),
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._original = bytes(original)
        self._edited = bytearray(self._original)
        ordered = sorted((span for span in spans if span.size > 0), key=lambda item: (item.offset, -item.size))
        self._spans = tuple(ordered)
        self._span_starts = tuple(span.offset for span in ordered)
        self._bold_font = QFont()
        self._bold_font.setBold(True)

    @property
    def original_bytes(self) -> bytes:
        return self._original

    @property
    def edited_bytes(self) -> bytes:
        return bytes(self._edited)

    def has_changes(self) -> bool:
        return self._edited != self._original

    def byte_at(self, offset: int) -> int:
        return self._edited[offset]

    def slice_at(self, offset: int, length: int) -> bytes:
        return bytes(self._edited[offset:offset + length])

    def set_bytes(self, offset: int, payload: bytes) -> None:
        end = offset + len(payload)
        self._edited[offset:end] = payload
        self.update_range(offset, len(payload))

    def reset_bytes(self) -> None:
        self._edited[:] = self._original
        if self.rowCount() > 0:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, _ASCII_COLUMN),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.FontRole],
            )

    def update_range(self, start_offset: int, length: int) -> None:
        if length <= 0 or not self._edited:
            return
        first_row = max(0, start_offset // _BYTES_PER_ROW)
        last_row = min(self.rowCount() - 1, (start_offset + length - 1) // _BYTES_PER_ROW)
        self.dataChanged.emit(
            self.index(first_row, 0),
            self.index(last_row, _ASCII_COLUMN),
            [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.FontRole],
        )

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802 - Qt override
        if parent.isValid() or not self._edited:
            return 0
        return (len(self._edited) + _BYTES_PER_ROW - 1) // _BYTES_PER_ROW

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802 - Qt override
        return 0 if parent.isValid() else _BYTES_PER_ROW + 1

    def headerData(  # noqa: N802 - Qt override
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return "ASCII" if section == _ASCII_COLUMN else f"{section:02X}"
        return f"0x{section * _BYTES_PER_ROW:08X}"

    def _span_at(self, offset: int) -> Optional[HexSpan]:
        if not self._span_starts:
            return None
        pos = bisect_right(self._span_starts, offset) - 1
        while pos >= 0:
            span = self._spans[pos]
            if span.offset <= offset < span.end:
                return span
            if span.end <= offset:
                break
            pos -= 1
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:  # noqa: N802 - Qt override
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        base = row * _BYTES_PER_ROW
        if col == _ASCII_COLUMN:
            end = min(len(self._edited), base + _BYTES_PER_ROW)
            if role == Qt.ItemDataRole.DisplayRole:
                return "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in self._edited[base:end])
            if role == Qt.ItemDataRole.BackgroundRole:
                if any(self._edited[pos] != self._original[pos] for pos in range(base, end)):
                    return QBrush(_MODIFIED_TINT)
            return None

        offset = base + col
        if offset >= len(self._edited):
            return "" if role == Qt.ItemDataRole.DisplayRole else None
        value = self._edited[offset]
        modified = value != self._original[offset]
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{value:02X}"
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter
        if role == Qt.ItemDataRole.FontRole and modified:
            return self._bold_font
        if role == Qt.ItemDataRole.BackgroundRole:
            if modified:
                return QBrush(_MODIFIED_TINT)
            span = self._span_at(offset)
            if span is not None:
                tint = _SPAN_TINTS.get(span.category)
                if tint is not None:
                    return QBrush(tint)
        if role == Qt.ItemDataRole.ToolTipRole:
            span = self._span_at(offset)
            tip = f"0x{offset:08X} ({offset})"
            if span is not None:
                tip += f"\n{span.name}"
            if modified:
                tip += f"\nOriginal: 0x{self._original[offset]:02X}"
            return tip
        return None


class HexPatchExportDialog(QDialog):
    """Name a hex-patched DMM mod and pick whether to send it to DMM or save to a folder."""

    def __init__(
        self,
        *,
        title: str,
        description: str,
        author: str = "",
        version: str = "1.0",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.choice = ""
        self.setWindowTitle("Export Hex Patch Mod")
        self.resize(580, 340)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Writes the patched file as a DMM archive-group mod folder with manifest.json and modinfo.json. "
            "Your game files are never modified."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.title_edit = QLineEdit(title)
        self.author_edit = QLineEdit(author)
        self.version_edit = QLineEdit(version or "1.0")
        self.description_edit = QPlainTextEdit(description)
        form.addRow(QLabel("Mod name:"), self.title_edit)
        form.addRow(QLabel("Author:"), self.author_edit)
        form.addRow(QLabel("Version:"), self.version_edit)
        form.addRow(QLabel("Description:"), self.description_edit)
        layout.addLayout(form, 1)
        self.error_label = QLabel()
        set_tone(self.error_label, "error")
        layout.addWidget(self.error_label)
        buttons = QHBoxLayout()
        self.send_button = QPushButton("Send to DMM")
        self.send_button.setDefault(True)
        self.send_button.clicked.connect(lambda: self._choose(SEND_TO_DMM))
        self.folder_button = QPushButton("Save Mod Folder...")
        self.folder_button.clicked.connect(lambda: self._choose(SAVE_FOLDER))
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addStretch(1)
        buttons.addWidget(self.send_button)
        buttons.addWidget(self.folder_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    @property
    def mod_title(self) -> str:
        return self.title_edit.text().strip()

    @property
    def mod_author(self) -> str:
        return self.author_edit.text().strip()

    @property
    def mod_version(self) -> str:
        return self.version_edit.text().strip() or "1.0"

    @property
    def mod_description(self) -> str:
        return self.description_edit.toPlainText().strip()

    def _choose(self, choice: str) -> None:
        if not self.mod_title:
            self.error_label.setText("Name the mod first.")
            return
        self.choice = choice
        self.accept()


class HexInspectorDialog(QDialog):
    """Inspect archive bytes with structure highlights and optional fixed-size in-place patching."""

    def __init__(
        self,
        data: bytes,
        *,
        virtual_path: str,
        spans: Sequence[HexSpan] = (),
        chart: Optional[ActionChart] = None,
        export_details: Optional[Callable[[bytes, tuple[BytePatch, ...]], object]] = None,
        export_writer: Optional[Callable[[bytes, object, Callable[[str], None]], object]] = None,
        export_done: Optional[Callable[[object, object], None]] = None,
        loose_destination: Optional[Callable[[], Optional[Path]]] = None,
        save_loose: Optional[Callable[[bytes, Path], Path]] = None,
        initial_offset: int = 0,
        title: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._path = virtual_path
        self._original = bytes(data)
        self._spans = tuple(spans)
        self._chart = chart
        self._export_details = export_details
        self._export_writer = export_writer
        self._export_done = export_done
        self._loose_destination = loose_destination
        self._save_loose = save_loose
        self._undo_stack: list[BytePatch] = []
        self._redo_stack: list[BytePatch] = []
        self._selected_offset = 0
        self._valid_structure = True
        self._validation_message = ""
        self._thread: Optional[QThread] = None
        self._worker: Optional[UtilityWorker] = None
        self._on_task_done: Optional[Callable[[UtilityTaskOutcome], None]] = None
        self._pending_accept = False
        self.result_bytes: Optional[bytes] = None

        self.setWindowTitle(title or f"Hex Inspector - {_file_name(virtual_path)}")
        self._fit_to_screen()

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(6)

        # Header
        top = QHBoxLayout()
        header_box = QWidget()
        header_layout = QVBoxLayout(header_box)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(2)
        self.title_label = QLabel(_file_name(virtual_path))
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        header_layout.addWidget(self.title_label)
        self.header_label = QLabel(f"{virtual_path}\n{len(self._original):,} bytes")
        self.header_label.setObjectName("HintLabel")
        self.header_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.header_label.setWordWrap(True)
        header_layout.addWidget(self.header_label)
        top.addWidget(header_box, 1)

        right_top = QVBoxLayout()
        right_top.setSpacing(4)
        self.advanced_edit_checkbox = QCheckBox("Enable in-place byte editing (Advanced)")
        self.advanced_edit_checkbox.setToolTip(
            "Unlock fixed-size in-place byte patching. Raw byte edits are experimental and tied to the current game build."
        )
        self.advanced_edit_checkbox.toggled.connect(self._on_advanced_toggled)
        right_top.addWidget(self.advanced_edit_checkbox)
        self.mode_hint_label = QLabel(
            "Read-only mode. Tick Advanced to apply fixed-size in-place byte patches."
        )
        self.mode_hint_label.setObjectName("HintLabel")
        self.mode_hint_label.setWordWrap(True)
        right_top.addWidget(self.mode_hint_label)
        top.addLayout(right_top)
        root.addLayout(top)

        # Navigation bar
        nav = QHBoxLayout()
        nav.setSpacing(6)
        nav.addWidget(QLabel("Go to offset:"))
        self.goto_edit = QLineEdit()
        self.goto_edit.setPlaceholderText("Hex (1DF, 0x1DF) or d:479")
        self.goto_edit.setMaximumWidth(170)
        self.goto_edit.returnPressed.connect(self._go_to_entered_offset)
        nav.addWidget(self.goto_edit)
        self.goto_button = QPushButton("Go")
        self.goto_button.clicked.connect(self._go_to_entered_offset)
        nav.addWidget(self.goto_button)

        self.section_label = QLabel("Section:")
        self.section_combo = QComboBox()
        self.section_combo.setMinimumWidth(180)
        for span in self._spans:
            self.section_combo.addItem(f"{span.name} (0x{span.offset:X})", span.offset)
        self.section_combo.activated.connect(self._jump_to_selected_section)
        has_spans = bool(self._spans)
        self.section_label.setVisible(has_spans)
        self.section_combo.setVisible(has_spans)
        nav.addWidget(self.section_label)
        nav.addWidget(self.section_combo)

        nav.addWidget(QLabel("Find:"))
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("FF FF or ASCII text")
        self.find_edit.returnPressed.connect(lambda: self._find(backwards=False))
        nav.addWidget(self.find_edit, 1)
        self.find_mode_combo = QComboBox()
        self.find_mode_combo.addItems(["Hex bytes", "Text (ASCII)"])
        nav.addWidget(self.find_mode_combo)
        self.find_prev_button = QPushButton("Prev")
        self.find_prev_button.clicked.connect(lambda: self._find(backwards=True))
        self.find_next_button = QPushButton("Next")
        self.find_next_button.clicked.connect(lambda: self._find(backwards=False))
        nav.addWidget(self.find_prev_button)
        nav.addWidget(self.find_next_button)
        root.addLayout(nav)

        # Main splitter: Hex grid + Inspector/Patch side panel
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.model = HexTableModel(self._original, self._spans, self)
        self.hex_view = QTableView()
        self.hex_view.setProperty("_cdmwKeepFixedColumns", True)
        self.hex_view.setModel(self.model)
        mono = QFont("Consolas")
        if not mono.exactMatch():
            mono = QFont("Courier New")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(clamp_font_points(self.font().pointSize()))
        self.hex_view.setFont(mono)
        self.hex_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.hex_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.hex_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hex_view.setWordWrap(False)
        h_header = self.hex_view.horizontalHeader()
        h_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for col in range(_BYTES_PER_ROW):
            self.hex_view.setColumnWidth(col, 28)
        self.hex_view.setColumnWidth(_ASCII_COLUMN, 150)
        v_header = self.hex_view.verticalHeader()
        v_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        v_header.setDefaultSectionSize(22)
        v_header.setFont(mono)
        if self.hex_view.selectionModel() is not None:
            self.hex_view.selectionModel().currentChanged.connect(self._current_cell_changed)
        splitter.addWidget(self.hex_view)

        # Side inspector column
        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(4, 0, 4, 0)
        side_layout.setSpacing(6)

        inspect_group = QGroupBox("Selected offset")
        inspect_layout = QVBoxLayout(inspect_group)
        self.offset_info_label = QLabel("Offset: -")
        self.offset_info_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.offset_info_label.setWordWrap(True)
        inspect_layout.addWidget(self.offset_info_label)
        self.span_info_label = QLabel("Section: -")
        self.span_info_label.setObjectName("HintLabel")
        self.span_info_label.setWordWrap(True)
        inspect_layout.addWidget(self.span_info_label)
        self.field_note_label = QLabel()
        self.field_note_label.setWordWrap(True)
        inspect_layout.addWidget(self.field_note_label)

        self.typed_table = QTableWidget(8, 2)
        self.typed_table.setProperty("_cdmwKeepFixedColumns", True)
        self.typed_table.setHorizontalHeaderLabels(["Type", "Value"])
        self.typed_table.verticalHeader().setVisible(False)
        self.typed_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.typed_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.typed_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.typed_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for row_idx, label in enumerate(("u8", "i8", "u16", "i16", "u32", "i32", "f32", "ASCII")):
            self.typed_table.setItem(row_idx, 0, QTableWidgetItem(label))
            self.typed_table.setItem(row_idx, 1, QTableWidgetItem("-"))
        self.typed_table.setMinimumHeight(195)
        inspect_layout.addWidget(self.typed_table)
        side_layout.addWidget(inspect_group)

        self.patch_group = QGroupBox("In-place byte patch (Advanced)")
        self.patch_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        patch_form = QVBoxLayout(self.patch_group)
        entry_row = QHBoxLayout()
        self.patch_type_combo = QComboBox()
        self.patch_type_combo.addItems(_PATCH_TYPES)
        self.patch_type_combo.currentIndexChanged.connect(self._update_patch_preview)
        entry_row.addWidget(self.patch_type_combo)
        self.patch_value_edit = QLineEdit()
        self.patch_value_edit.setPlaceholderText("14 00")
        self.patch_value_edit.textChanged.connect(self._update_patch_preview)
        self.patch_value_edit.returnPressed.connect(self._apply_patch)
        entry_row.addWidget(self.patch_value_edit, 1)
        patch_form.addLayout(entry_row)
        self.patch_preview_label = QLabel()
        self.patch_preview_label.setObjectName("HintLabel")
        self.patch_preview_label.setWordWrap(True)
        patch_form.addWidget(self.patch_preview_label)

        patch_buttons = QHBoxLayout()
        self.apply_patch_button = QPushButton("Apply Patch")
        self.apply_patch_button.clicked.connect(self._apply_patch)
        self.undo_button = QPushButton("Undo")
        self.undo_button.clicked.connect(self._undo)
        self.redo_button = QPushButton("Redo")
        self.redo_button.clicked.connect(self._redo)
        patch_buttons.addWidget(self.apply_patch_button)
        patch_buttons.addWidget(self.undo_button)
        patch_buttons.addWidget(self.redo_button)
        patch_form.addLayout(patch_buttons)

        revert_row = QHBoxLayout()
        self.revert_patch_button = QPushButton("Revert Selected Patch")
        self.revert_patch_button.clicked.connect(self._revert_selected_patch)
        self.reset_all_button = QPushButton("Reset All")
        self.reset_all_button.clicked.connect(self._reset_all)
        revert_row.addWidget(self.revert_patch_button)
        revert_row.addWidget(self.reset_all_button)
        patch_form.addLayout(revert_row)
        side_layout.addWidget(self.patch_group)

        diff_group = QGroupBox("Modified bytes (Diff)")
        diff_layout = QVBoxLayout(diff_group)
        self.diff_list = QListWidget()
        self.diff_list.itemClicked.connect(self._diff_item_clicked)
        self.diff_list.setMinimumHeight(110)
        diff_layout.addWidget(self.diff_list)
        side_layout.addWidget(diff_group, 1)

        self.validation_label = QLabel()
        self.validation_label.setWordWrap(True)
        side_layout.addWidget(self.validation_label)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(side)
        splitter.addWidget(scroll)
        splitter.setSizes([760, 440])
        root.addWidget(splitter, 1)

        # Bottom bar
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        bottom = QHBoxLayout()
        self.save_loose_button = QPushButton("Save Patched File...")
        self.save_loose_button.clicked.connect(self._save_loose_file)
        self.save_loose_button.setVisible(self._save_loose is not None)
        self.export_dmm_button = QPushButton("Export DMM Mod...")
        self.export_dmm_button.setProperty("primaryAction", True)
        self.export_dmm_button.clicked.connect(self._export_dmm_mod)
        self.export_dmm_button.setVisible(self._export_writer is not None)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        bottom.addWidget(self.save_loose_button)
        bottom.addWidget(self.export_dmm_button)
        bottom.addStretch(1)
        bottom.addWidget(self.close_button)
        root.addLayout(bottom)

        # Keyboard shortcuts
        QShortcut(QKeySequence("Ctrl+G"), self, activated=self._focus_goto)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_find)
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self._undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, activated=self._redo)

        self._refresh_validation()
        self._refresh_diff()
        self._sync_controls()
        if self._original:
            target = initial_offset if 0 <= initial_offset < len(self._original) else 0
            self.jump_to_offset(target)

    # --- layout and selection -----------------------------------------------------------

    def _fit_to_screen(self) -> None:
        screen = self.screen() if hasattr(self, "screen") else None
        available = screen.availableGeometry() if screen is not None else None
        width, height = 1240, 820
        if available is not None:
            width = min(width, int(available.width() * 0.92))
            height = min(height, int(available.height() * 0.88))
        self.resize(max(width, 720), max(height, 520))

    def _focus_goto(self) -> None:
        self.goto_edit.setFocus()
        self.goto_edit.selectAll()

    def _focus_find(self) -> None:
        self.find_edit.setFocus()
        self.find_edit.selectAll()

    def jump_to_offset(self, offset: int) -> None:
        if not self._original:
            return
        clamped = max(0, min(int(offset), len(self._original) - 1))
        row, col = divmod(clamped, _BYTES_PER_ROW)
        idx = self.model.index(row, col)
        self.hex_view.setCurrentIndex(idx)
        self.hex_view.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._selected_offset = clamped
        self._update_inspector()

    def _current_cell_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if not current.isValid() or not self._original:
            return
        col = _BYTES_PER_ROW - 1 if current.column() >= _ASCII_COLUMN else current.column()
        offset = min(current.row() * _BYTES_PER_ROW + col, len(self._original) - 1)
        if offset != self._selected_offset:
            self._selected_offset = offset
            self._update_inspector()

    def _go_to_entered_offset(self) -> None:
        try:
            offset = parse_offset_text(self.goto_edit.text(), len(self._original))
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return
        self.jump_to_offset(offset)
        self._set_status(f"Jumped to 0x{offset:08X}.")

    def _jump_to_selected_section(self, index: int) -> None:
        offset = self.section_combo.itemData(index)
        if isinstance(offset, int):
            self.jump_to_offset(offset)

    def _find(self, *, backwards: bool) -> None:
        query = self.find_edit.text()
        if not query or not self._original:
            return
        data = self.model.edited_bytes
        if self.find_mode_combo.currentIndex() == 0:
            try:
                needle = parse_hex_bytes(query)
            except ValueError as exc:
                self._set_status(str(exc), error=True)
                return
        else:
            needle = query.encode("utf-8")
        start = self._selected_offset if backwards else self._selected_offset + 1
        hit = find_bytes(data, needle, start=start, backwards=backwards)
        if hit < 0:
            wrap_start = len(data) if backwards else 0
            hit = find_bytes(data, needle, start=wrap_start, backwards=backwards)
        if hit < 0:
            self._set_status(f"Not found: {query}", error=True)
            return
        self.jump_to_offset(hit)
        self._set_status(f"Found at 0x{hit:08X}.")

    # --- inspector & editing ------------------------------------------------------------

    def _update_inspector(self) -> None:
        if not self._original:
            self.offset_info_label.setText("File is empty.")
            return
        data = self.model.edited_bytes
        info = interpret_offset(data, self._selected_offset, self._spans, virtual_path=self._path, chart=self._chart)
        self.offset_info_label.setText(
            f"Offset: 0x{info.offset:08X} ({info.offset:,})  |  Remaining: {info.remaining:,} B"
        )
        if info.spans:
            self.span_info_label.setText("Section: " + " > ".join(span.name for span in info.spans))
        else:
            self.span_info_label.setText("Section: Raw bytes")
        self.field_note_label.setText(
            f"{info.field_note.label}: {info.field_note.value_text}" if info.field_note is not None else ""
        )
        self.field_note_label.setVisible(info.field_note is not None)
        values = (
            f"{info.u8} (0x{info.u8:02X})",
            str(info.i8),
            "-" if info.u16 is None else f"{info.u16} (0x{info.u16:04X})",
            "-" if info.i16 is None else str(info.i16),
            "-" if info.u32 is None else f"{info.u32} (0x{info.u32:08X})",
            "-" if info.i32 is None else str(info.i32),
            _format_float(info.f32),
            info.ascii_preview,
        )
        for row_idx, text in enumerate(values):
            self.typed_table.item(row_idx, 1).setText(text)
        self._update_patch_preview()

    def _on_advanced_toggled(self, checked: bool) -> None:
        if checked:
            self.mode_hint_label.setText(
                "In-place edits keep file size fixed, are experimental, and may break after a game update."
            )
        else:
            self.mode_hint_label.setText(
                "Read-only mode. Tick Advanced to apply fixed-size in-place byte patches."
            )
        self._sync_controls()

    def _encoded_patch_bytes(self) -> Optional[bytes]:
        text = self.patch_value_edit.text()
        if not text.strip():
            return None
        kind = _PATCH_TYPE_KEYS[self.patch_type_combo.currentIndex()]
        return encode_typed_value(kind, text)

    def _update_patch_preview(self) -> None:
        if not self._original:
            self.patch_preview_label.setText("")
            return
        try:
            replacement = self._encoded_patch_bytes()
        except ValueError as exc:
            self.patch_preview_label.setText(str(exc))
            return
        if replacement is None:
            self.patch_preview_label.setText(f"Target offset: 0x{self._selected_offset:08X}")
            return
        end = self._selected_offset + len(replacement)
        if end > len(self._original):
            self.patch_preview_label.setText(
                f"{len(replacement)} byte(s) at 0x{self._selected_offset:08X} exceeds file length."
            )
            return
        old_hex = self.model.slice_at(self._selected_offset, len(replacement)).hex(" ").upper()
        new_hex = replacement.hex(" ").upper()
        self.patch_preview_label.setText(
            f"0x{self._selected_offset:08X} ({len(replacement)} B): {old_hex} -> {new_hex}"
        )

    def _apply_patch(self) -> None:
        if not self.advanced_edit_checkbox.isChecked() or self.busy() or not self._original:
            return
        try:
            replacement = self._encoded_patch_bytes()
        except ValueError as exc:
            self._set_status(str(exc), error=True)
            return
        if replacement is None:
            self._set_status("Enter replacement bytes or a typed value first.", error=True)
            return
        offset = self._selected_offset
        if offset + len(replacement) > len(self._original):
            self._set_status(
                f"{len(replacement)} byte(s) at 0x{offset:08X} would pass the end of the file.",
                error=True,
            )
            return
        old_bytes = self.model.slice_at(offset, len(replacement))
        if old_bytes == replacement:
            self._set_status("Those bytes already match the replacement value.")
            return
        self.model.set_bytes(offset, replacement)
        self._undo_stack.append(BytePatch(offset, old_bytes, replacement))
        self._redo_stack.clear()
        self._after_bytes_changed()
        self._set_status(f"Patched {len(replacement)} byte(s) at 0x{offset:08X}.")

    def _undo(self) -> None:
        if not self.advanced_edit_checkbox.isChecked() or self.busy() or not self._undo_stack:
            return
        patch = self._undo_stack.pop()
        self.model.set_bytes(patch.offset, patch.old_bytes)
        self._redo_stack.append(patch)
        self._after_bytes_changed()
        self.jump_to_offset(patch.offset)
        self._set_status(f"Undid patch at 0x{patch.offset:08X}.")

    def _redo(self) -> None:
        if not self.advanced_edit_checkbox.isChecked() or self.busy() or not self._redo_stack:
            return
        patch = self._redo_stack.pop()
        self.model.set_bytes(patch.offset, patch.new_bytes)
        self._undo_stack.append(patch)
        self._after_bytes_changed()
        self.jump_to_offset(patch.offset)
        self._set_status(f"Redid patch at 0x{patch.offset:08X}.")

    def _revert_selected_patch(self) -> None:
        if not self.advanced_edit_checkbox.isChecked() or self.busy():
            return
        item = self.diff_list.currentItem()
        if item is None:
            return
        patch = item.data(_OFFSET_ROLE)
        if not isinstance(patch, BytePatch):
            return
        self.model.set_bytes(patch.offset, patch.old_bytes)
        self._undo_stack.append(BytePatch(patch.offset, patch.new_bytes, patch.old_bytes))
        self._redo_stack.clear()
        self._after_bytes_changed()
        self.jump_to_offset(patch.offset)
        self._set_status(f"Reverted {len(patch.old_bytes)} byte(s) at 0x{patch.offset:08X}.")

    def _reset_all(self) -> None:
        if not self.advanced_edit_checkbox.isChecked() or self.busy() or not self.has_changes():
            return
        self.model.reset_bytes()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._after_bytes_changed()
        self._set_status("Reset all bytes to the original file.")

    def _diff_item_clicked(self, item: QListWidgetItem) -> None:
        patch = item.data(_OFFSET_ROLE)
        if isinstance(patch, BytePatch):
            self.jump_to_offset(patch.offset)

    def _after_bytes_changed(self) -> None:
        self._update_inspector()
        self._refresh_diff()
        self._refresh_validation()
        self._sync_controls()

    def _refresh_diff(self) -> None:
        self.diff_list.clear()
        patches = coalesce_byte_patches(self._original, self.model.edited_bytes)
        for patch in patches[:512]:
            old_hex = patch.old_bytes[:8].hex(" ").upper() + ("..." if len(patch.old_bytes) > 8 else "")
            new_hex = patch.new_bytes[:8].hex(" ").upper() + ("..." if len(patch.new_bytes) > 8 else "")
            item = QListWidgetItem(
                f"0x{patch.offset:08X}: {old_hex} -> {new_hex} ({len(patch.new_bytes)} B)"
            )
            item.setData(_OFFSET_ROLE, patch)
            self.diff_list.addItem(item)
        if len(patches) > 512:
            self.diff_list.addItem(f"... and {len(patches) - 512} more modified run(s)")
        if self.diff_list.count() > 0 and self.diff_list.currentRow() < 0:
            self.diff_list.setCurrentRow(0)

    def _refresh_validation(self) -> None:
        ok, message = validate_patched_file(self.model.edited_bytes, self._path)
        self._valid_structure = ok
        self._validation_message = message
        self.validation_label.setText(message)
        set_tone(self.validation_label, "" if ok else "error")

    def has_changes(self) -> bool:
        return self.model.has_changes()

    def busy(self) -> bool:
        return self._thread is not None

    def _sync_controls(self) -> None:
        busy = self.busy()
        advanced = self.advanced_edit_checkbox.isChecked()
        dirty = self.has_changes()
        self.advanced_edit_checkbox.setEnabled(not busy)
        self.patch_group.setEnabled(not busy and advanced and bool(self._original))
        self.undo_button.setEnabled(not busy and advanced and bool(self._undo_stack))
        self.redo_button.setEnabled(not busy and advanced and bool(self._redo_stack))
        self.revert_patch_button.setEnabled(not busy and advanced and dirty)
        self.reset_all_button.setEnabled(not busy and advanced and dirty)
        self.save_loose_button.setEnabled(not busy and advanced and dirty)
        self.export_dmm_button.setEnabled(not busy and advanced and dirty)
        self.close_button.setEnabled(not busy)
        self.hex_view.setEnabled(not busy)
        self.goto_edit.setEnabled(not busy)
        self.goto_button.setEnabled(not busy)
        self.find_edit.setEnabled(not busy)
        self.find_prev_button.setEnabled(not busy)
        self.find_next_button.setEnabled(not busy)
        self.section_combo.setEnabled(not busy)

    def _set_status(self, text: str, *, error: bool = False) -> None:
        set_tone(self.status_label, "error" if error else "")
        self.status_label.setText(text)

    # --- export & close -----------------------------------------------------------------

    def _confirm_structural_export(self) -> bool:
        if self._valid_structure:
            return True
        answer = QMessageBox.question(
            self,
            "Structural Warning",
            f"{self._validation_message}\n\nExport the patched bytes anyway?",
        )
        return answer == QMessageBox.StandardButton.Yes

    def _save_loose_file(self) -> None:
        if self._save_loose is None or not self.has_changes() or self.busy():
            return
        if not self._confirm_structural_export():
            return
        destination = self._loose_destination() if self._loose_destination is not None else None
        if destination is None:
            return
        edited = self.model.edited_bytes
        saver = self._save_loose
        self._set_status("Saving patched file...")

        def _saved(outcome: UtilityTaskOutcome) -> None:
            if outcome.kind != "completed":
                self._set_status(f"Save failed: {outcome.message}", error=True)
                return
            self.result_bytes = edited
            self._set_status(f"Saved patched file to {outcome.value}")

        self._start_task(lambda _log: saver(edited, destination), _saved)

    def _export_dmm_mod(self) -> None:
        if self._export_writer is None or not self.has_changes() or self.busy():
            return
        if not self._confirm_structural_export():
            return
        edited = self.model.edited_bytes
        patches = coalesce_byte_patches(self._original, edited)
        plan: object = None
        if self._export_details is not None:
            plan = self._export_details(edited, patches)
            if plan is None:
                return
        writer = self._export_writer
        self._set_status("Writing the DMM mod...")

        def _exported(outcome: UtilityTaskOutcome) -> None:
            if outcome.kind != "completed":
                self._set_status(f"Export failed, and your patches are kept: {outcome.message}", error=True)
                return
            self.result_bytes = edited
            if self._export_done is not None:
                self._export_done(plan, outcome.value)
            if self._thread is None:
                self.accept()
            else:
                self._pending_accept = True

        self._start_task(lambda log: writer(edited, plan, log), _exported)

    def _start_task(self, task: Callable[[Callable[[str], None]], object], on_done: Callable[[UtilityTaskOutcome], None]) -> None:
        self._on_task_done = on_done

        def guarded(log: Callable[[str], None]) -> object:
            try:
                return task(log)
            except (OSError, ValueError) as exc:
                return _RefusedError(str(exc))

        worker = UtilityWorker(guarded)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.outcome.connect(self._task_outcome)
        worker.finished.connect(thread.quit)
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._task_finished)
        self._worker, self._thread = worker, thread
        self._sync_controls()
        thread.start()

    def _task_outcome(self, outcome: UtilityTaskOutcome) -> None:
        handler, self._on_task_done = self._on_task_done, None
        if isinstance(outcome.value, _RefusedError):
            outcome = UtilityTaskOutcome("failed", message=outcome.value.message)
        if handler is not None:
            handler(outcome)

    def _task_finished(self) -> None:
        self._worker = None
        self._thread = None
        self._sync_controls()
        if self._pending_accept:
            self._pending_accept = False
            self.accept()

    def reject(self) -> None:
        if self.busy():
            self._set_status("Wait for the export to finish.")
            return
        if self.has_changes():
            answer = QMessageBox.question(
                self, "Close Hex Inspector", "Close the Hex Inspector and discard your byte patches?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        if self.busy():
            event.ignore()
            self._set_status("Wait for the export to finish.")
            return
        super().closeEvent(event)


class _RefusedError:
    def __init__(self, message: str) -> None:
        self.message = message


__all__ = ["HexInspectorDialog", "HexPatchExportDialog", "HexTableModel", "SAVE_FOLDER", "SEND_TO_DMM"]
