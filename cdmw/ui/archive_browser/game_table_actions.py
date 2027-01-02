"""Archive Browser: edit whitelisted values in game data tables and write a DMM mod folder.

Opened from a `.staticinfoheader`/`.staticinfobody` entry. Loading a table and writing the
mod run on the shell's utility worker; the dialog only collects edits. The archives are
never written: the edited base tables go into a new DMM mod folder.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from PySide6.QtCore import Qt
from shiboken6 import isValid
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget)

from cdmw.core.dye_material_tags import DYE_TABLE
from cdmw.core.static_table_records import DECODED_TABLES, editable_kinds
from cdmw.domain.game_tables.value_codec import (
    BULK_OPS,
    RAW_MODES_BY_WIDTH,
    RAW_MODE_LABELS,
    bulk_field_choices,
    compute_bulk_edits,
)
from cdmw.models import ArchiveEntry
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.game_table_edits import (
    LoadedTableMod,
    LooseTableExportResult,
    TableEditError,
    TableEditIndex,
    TableModResult,
    archive_table_layers,
    build_cdpatch_manifest_extra,
    compose_table_edits,
    composed_files,
    edits_require_experimental,
    group_edits,
    load_table_display_names,
    load_table_index,
    mod_destination,
    read_table_edit_mod,
    write_loose_table_edits,
    write_table_edit_mod,
)
from cdmw.services.game_table_speed import (
    BULK_MAX_FACTOR,
    BULK_MIN_FACTOR,
    bulk_message,
    scale_speed_rows,
    speed_choices,
    speed_row_count,
)
from cdmw.ui.new_item.game_tables_editor import GameTablesEditor

#: Above this many changes from one multiply, the page asks first: writing them takes a while.
BULK_ASK_ABOVE = 5000
_SUFFIXES = (".staticinfoheader", ".staticinfobody")


def table_kind(path: str) -> str:
    """The table an archive path belongs to (`inventory.dlc_01.staticinfobody` -> `inventory`)."""

    name = PurePosixPath(str(path).replace("\\", "/")).name.lower()
    for suffix in _SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)].split(".", 1)[0]
    return ""


class GameTableEditPanel(QWidget):
    """`GameTablesEditor` with a mod name and a Write button; the owner does the work.

    Prefab Speeds shows one in its Game tables page; `GameTableEditDialog` wraps one for
    tables opened from Browse Archives. With ``bulk`` (the speed tables only) a row under the
    rows list multiplies one speed value on every row the filter matches. With ``general_bulk``,
    any loaded table gets an inline Set / Multiply / Add bar with Min/Max bounds and preview.
    """

    def __init__(self, parent=None, *, side_by_side: bool = False, bulk: bool = False,
                 full_editor: bool = False, general_bulk: bool = False):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.editor = GameTablesEditor(include_speed=True, side_by_side=side_by_side, full_editor=full_editor)
        layout.addWidget(self.editor, 1)
        self.scale_button = None
        self.bulk_field = None
        self.bulk_op = None
        self.bulk_raw_mode = None
        self.bulk_value = None
        self.bulk_min = None
        self.bulk_max = None
        self.bulk_apply_button = None
        self.bulk_preview_label = None
        self.adjust_cloth_shading = None
        self.open_mod_button = None
        self.export_loose_button = None
        #: Answers "add this many changes?"; a test or a tool can put its own answer here.
        self.confirm_bulk = self._ask_bulk
        if bulk and self.editor.rows_layout is not None:
            self._build_bulk_row()
        if general_bulk and self.editor.rows_layout is not None:
            self._build_general_bulk_bar()
        row = QHBoxLayout()
        if full_editor:
            self.adjust_cloth_shading = QCheckBox("Adjust cloth shading")
            self.adjust_cloth_shading.setObjectName("adjustClothShading")
            self.adjust_cloth_shading.setToolTip(
                "Include matching Cloth to Leather or Metal shading changes for all edited models in this DMM mod. "
                "Review the affected channels before writing."
            )
            self.adjust_cloth_shading.toggled.connect(self._update_write)
            (self.editor.pending_layout or layout).addWidget(self.adjust_cloth_shading)
            self.open_mod_button = QPushButton("Open Existing Mod…")
            self.open_mod_button.setObjectName("tableOpenModButton")
            self.open_mod_button.setToolTip("Reload pending table edits from a mod folder CDMW wrote earlier.")
            row.addWidget(self.open_mod_button)
        row.addWidget(QLabel("Mod name:"))
        self.mod_name = QLineEdit("Game table edits")
        row.addWidget(self.mod_name, 1)
        if full_editor:
            self.export_loose_button = QPushButton("Export Loose Files…")
            self.export_loose_button.setObjectName("tableExportLooseButton")
            self.export_loose_button.setToolTip(
                "Write the changed .staticinfobody and .staticinfoheader files into a chosen folder "
                "(keeping gamedata/binarystaticinfo__/bin/). The game archives are not changed."
            )
            row.addWidget(self.export_loose_button)
        self.write = QPushButton("Write DMM Mod…")
        self.write.setProperty("primaryAction", True)
        self.write.setToolTip("Write the changed tables into a new mod folder in DMM's mods folder. "
                              "The game archives are not changed.")
        row.addWidget(self.write)
        if self.editor.pending_layout is not None:
            # Side by side, the mod name and Write button close the "Changes in this mod" frame.
            self.editor.pending_layout.addLayout(row)
        else:
            layout.addLayout(row)
        self.layers: dict[str, list] = {}
        self.loaded_experimental: dict[str, bool] = {}
        #: Tables being read or waiting to be, so a second click starts no second read.
        self.loading: set[str] = set()
        self._loading_target: tuple[str, bool] | None = None
        self._load_generation: int = 0
        self._closed: bool = False
        self.editor.pending_refreshed.connect(self._update_write)
        self.editor.rows_changed.connect(self._update_write)
        self._update_write()

    def _update_write(self, *_args) -> None:
        has_edits = bool(self.editor.edits())
        self.write.setEnabled(has_edits)
        check = self.adjust_cloth_shading
        if check is not None:
            applicable = self.editor.has_cloth_conversions()
            check.setVisible(applicable or self.editor.loaded_table() == DYE_TABLE)
            check.setEnabled(applicable)
            if not applicable and check.isChecked():
                check.setChecked(False)
            # Loose export writes only static tables. Never silently omit the selected material edits.
            self.export_loose_button.setEnabled(has_edits and not check.isChecked())

    # --- one factor on every matching row ---------------------------------------------------

    def _build_bulk_row(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel("Multiply"))
        self.scale_field = QComboBox()
        self.scale_field.setObjectName("tableScaleFieldCombo")
        self.scale_field.setToolTip("The speed value to multiply. Move and minimum speed are the move speed and "
                                    "the minimum move speed of every speed entry of a row; they change together.")
        self.scale_field.currentIndexChanged.connect(lambda _index: self._refresh_bulk())
        row.addWidget(self.scale_field, 1)
        row.addWidget(QLabel("by"))
        self.scale_factor = QDoubleSpinBox()
        self.scale_factor.setObjectName("tableScaleFactorSpin")
        self.scale_factor.setProperty("cleanField", True)
        self.scale_factor.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.scale_factor.setRange(BULK_MIN_FACTOR, BULK_MAX_FACTOR)
        self.scale_factor.setDecimals(2)
        self.scale_factor.setSingleStep(0.1)
        self.scale_factor.setSuffix("x")
        self.scale_factor.setValue(1.0)
        self.scale_factor.setFixedWidth(76)
        self.scale_factor.lineEdit().setTextMargins(4, 0, 6, 0)
        row.addWidget(self.scale_factor)
        self.scale_button = QPushButton("Add matching rows")
        self.scale_button.setObjectName("tableScaleButton")
        self.scale_button.setToolTip(
            "Adds a change for every row the filter matches, not only the 500 listed. The game's value is "
            "multiplied, so pressing twice does not stack; 1.00x takes the changes back. Units are not known "
            "and these edits have not been tested in game.")
        self.scale_button.clicked.connect(self.add_scaled_rows)
        row.addWidget(self.scale_button)
        layout = self.editor.rows_layout
        layout.insertLayout(layout.indexOf(self.editor.message), row)
        self._bulk_table = ""
        self.editor.rows_changed.connect(lambda _count: self._refresh_bulk())
        self._refresh_bulk()

    def _refresh_bulk(self) -> None:
        """The value list follows the loaded table, and the button carries the real number of matches."""

        index = self.editor.index()
        table = index.table if index is not None else ""
        if table != self._bulk_table:
            self._bulk_table = table
            self.scale_field.blockSignals(True)
            self.scale_field.clear()
            for choice, label in speed_choices(table):
                self.scale_field.addItem(label, choice)
            self.scale_field.blockSignals(False)
        choice = str(self.scale_field.currentData() or "")
        count = speed_row_count(index, choice, self.editor.search.text()) if index is not None and choice else 0
        usable = bool(choice)
        self.scale_field.setEnabled(usable)
        self.scale_factor.setEnabled(usable)
        self.scale_button.setEnabled(usable and count > 0)
        self.scale_button.setText(f"Add {count:,} matching rows" if usable else "Add matching rows")

    def add_scaled_rows(self) -> bool:
        """Multiply the chosen value on every matching row into Changes in this mod; False when not done."""

        index = self.editor.index()
        choice = str(self.scale_field.currentData() or "") if self.scale_button is not None else ""
        if index is None or not choice:
            return False
        try:
            result = scale_speed_rows(index, choice=choice, factor=float(self.scale_factor.value()),
                                      query=self.editor.search.text())
        except TableEditError as exc:
            self.editor.message.setText(str(exc))
            return False
        if len(result.edits) > BULK_ASK_ABOVE and not self.confirm_bulk(len(result.edits)):
            return False
        self.editor.merge_edits(result.edits, result.labels, result.owners, remove=result.restore)
        self.editor.message.setText(bulk_message(result))
        return True

    def _ask_bulk(self, count: int) -> bool:
        answer = QMessageBox.question(
            self, "Edit Game Table Values",
            f"Add {count:,} changes? Writing a mod with this many changes can take minutes and cannot be "
            "stopped part-way.")
        return answer == QMessageBox.StandardButton.Yes

    # --- general inline bulk editing (Set / Multiply / Add on matching rows) ----------------

    def _build_general_bulk_bar(self) -> None:
        frame = QFrame()
        self.bulk_frame = frame
        frame.setObjectName("tableGeneralBulkFrame")
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(4)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        row1.addWidget(QLabel("Bulk edit:"))
        self.bulk_field = QComboBox()
        self.bulk_field.setObjectName("tableGeneralBulkFieldCombo")
        self.bulk_field.setToolTip("Choose a field or nested entry group to change across every matching row.")
        self.bulk_field.currentIndexChanged.connect(lambda _idx: self._on_bulk_field_changed())
        row1.addWidget(self.bulk_field, 1)

        self.bulk_op = QComboBox()
        self.bulk_op.setObjectName("tableGeneralBulkOpCombo")
        for op_key, op_label in BULK_OPS:
            self.bulk_op.addItem(op_label, op_key)
        self.bulk_op.currentIndexChanged.connect(lambda _idx: self._refresh_general_bulk_preview())
        row1.addWidget(self.bulk_op)

        self.bulk_raw_mode = QComboBox()
        self.bulk_raw_mode.setObjectName("tableGeneralBulkRawModeCombo")
        self.bulk_raw_mode.setVisible(False)
        self.bulk_raw_mode.currentIndexChanged.connect(lambda _idx: self._refresh_general_bulk_preview())
        row1.addWidget(self.bulk_raw_mode)

        self.bulk_value = QLineEdit()
        self.bulk_value.setObjectName("tableGeneralBulkValueEdit")
        self.bulk_value.setPlaceholderText("Value")
        self.bulk_value.setMinimumWidth(84)
        self.bulk_value.textChanged.connect(lambda _text: self._refresh_general_bulk_preview())
        self.bulk_value.returnPressed.connect(self.apply_general_bulk)
        row1.addWidget(self.bulk_value)
        outer.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(QLabel("Min:"))
        self.bulk_min = QLineEdit()
        self.bulk_min.setObjectName("tableGeneralBulkMinEdit")
        self.bulk_min.setPlaceholderText("Optional")
        self.bulk_min.setMaximumWidth(86)
        self.bulk_min.textChanged.connect(lambda _text: self._refresh_general_bulk_preview())
        row2.addWidget(self.bulk_min)

        row2.addWidget(QLabel("Max:"))
        self.bulk_max = QLineEdit()
        self.bulk_max.setObjectName("tableGeneralBulkMaxEdit")
        self.bulk_max.setPlaceholderText("Optional")
        self.bulk_max.setMaximumWidth(86)
        self.bulk_max.textChanged.connect(lambda _text: self._refresh_general_bulk_preview())
        row2.addWidget(self.bulk_max)

        row2.addStretch(1)
        self.bulk_apply_button = QPushButton("Add to mod")
        self.bulk_apply_button.setObjectName("tableGeneralBulkApplyButton")
        self.bulk_apply_button.clicked.connect(self.apply_general_bulk)
        row2.addWidget(self.bulk_apply_button)
        outer.addLayout(row2)

        self.bulk_preview_label = QLabel("")
        self.bulk_preview_label.setObjectName("HintLabel")
        self.bulk_preview_label.setWordWrap(True)
        outer.addWidget(self.bulk_preview_label)

        layout = self.editor.rows_layout
        layout.insertWidget(layout.indexOf(self.editor.message), frame)
        self._bulk_choices_table = ""
        self._bulk_choices_experimental = None
        self.editor.rows_changed.connect(lambda _count: self._refresh_general_bulk_fields())
        self._refresh_general_bulk_fields()

    def _selected_bulk_choice(self):
        if self.bulk_field is None:
            return None
        return self.bulk_field.currentData()

    def _refresh_general_bulk_fields(self) -> None:
        if self.bulk_field is None:
            return
        index = self.editor.index()
        table = index.table if index is not None else ""
        exp = self.editor.is_experimental()
        if table != self._bulk_choices_table or exp != self._bulk_choices_experimental:
            self._bulk_choices_table = table
            self._bulk_choices_experimental = exp
            self.bulk_field.blockSignals(True)
            self.bulk_field.clear()
            for choice in bulk_field_choices(index):
                self.bulk_field.addItem(choice.label, choice)
            self.bulk_frame.setVisible(table != DYE_TABLE or self.bulk_field.count() > 0)
            self.bulk_field.blockSignals(False)
            self._on_bulk_field_changed()
        else:
            self._refresh_general_bulk_preview()

    def _on_bulk_field_changed(self) -> None:
        choice = self._selected_bulk_choice()
        if self.bulk_raw_mode is not None:
            if choice is not None and choice.rule.kind == "raw" and len(RAW_MODES_BY_WIDTH.get(choice.rule.width, ())) > 1:
                self.bulk_raw_mode.blockSignals(True)
                self.bulk_raw_mode.clear()
                for mode in RAW_MODES_BY_WIDTH[choice.rule.width]:
                    self.bulk_raw_mode.addItem(RAW_MODE_LABELS[mode], mode)
                self.bulk_raw_mode.blockSignals(False)
                self.bulk_raw_mode.setVisible(True)
            else:
                self.bulk_raw_mode.setVisible(False)
        self._refresh_general_bulk_preview()

    def _refresh_general_bulk_preview(self) -> None:
        if self.bulk_field is None or self.bulk_apply_button is None or self.bulk_preview_label is None:
            return
        index = self.editor.index()
        choice = self._selected_bulk_choice()
        usable = index is not None and choice is not None
        for widget in (self.bulk_field, self.bulk_op, self.bulk_value, self.bulk_min, self.bulk_max):
            widget.setEnabled(usable)
        if not usable:
            self.bulk_apply_button.setEnabled(False)
            self.bulk_apply_button.setText("Add to mod")
            self.bulk_preview_label.setText("")
            return
        is_bool = choice.rule.kind == "bool"
        self.bulk_min.setEnabled(not is_bool)
        self.bulk_max.setEnabled(not is_bool)
        matching = self.editor.matching_rows()
        raw_mode = str(self.bulk_raw_mode.currentData() or "uint") if not self.bulk_raw_mode.isHidden() else "uint"
        op = str(self.bulk_op.currentData() or "set")
        text = self.bulk_value.text().strip()
        if not text:
            editable_count = sum(1 for row in matching if row.editable)
            self.bulk_apply_button.setEnabled(False)
            self.bulk_apply_button.setText(f"Add {editable_count:,} matching rows" if editable_count else "Add to mod")
            self.bulk_preview_label.setText(
                f"{len(matching):,} matching row(s) ({editable_count:,} editable). Enter a value to preview."
            )
            return
        try:
            result = compute_bulk_edits(
                index,
                choice=choice,
                op=op,
                value_text=text,
                raw_mode=raw_mode,
                min_text=self.bulk_min.text(),
                max_text=self.bulk_max.text(),
                rows=matching,
            )
        except ValueError as exc:
            self.bulk_apply_button.setEnabled(False)
            self.bulk_apply_button.setText("Add to mod")
            self.bulk_preview_label.setText(f"Enter a valid value ({exc}).")
            return
        total = result.changed_values + result.restored_values
        self.bulk_apply_button.setEnabled(total > 0)
        if result.changed_values:
            self.bulk_apply_button.setText(f"Add {result.changed_values:,} change(s)")
        elif result.restored_values:
            self.bulk_apply_button.setText(f"Restore {result.restored_values:,}")
        else:
            self.bulk_apply_button.setText("Add to mod")
        details = [f"{result.matched_rows:,} row(s) matched -> {result.changed_values:,} change(s)"]
        if result.restored_values:
            details.append(f"{result.restored_values:,} restored")
        if result.skipped_dlc:
            details.append(f"{result.skipped_dlc:,} DLC-only skipped")
        if result.skipped_sentinel:
            details.append(f"{result.skipped_sentinel:,} sentinel skipped")
        if result.clamped:
            details.append(f"{result.clamped:,} clamped")
        summary = ", ".join(details) + "."
        if result.samples:
            sample_text = " | ".join(f"{name}: {before} -> {after}" for name, before, after in result.samples[:3])
            summary += f" Samples: {sample_text}"
        self.bulk_preview_label.setText(summary)

    def apply_general_bulk(self) -> bool:
        """Apply the inline bulk operation across matching rows into Changes in this mod."""

        index = self.editor.index()
        choice = self._selected_bulk_choice()
        if index is None or choice is None:
            return False
        raw_mode = str(self.bulk_raw_mode.currentData() or "uint") if not self.bulk_raw_mode.isHidden() else "uint"
        op = str(self.bulk_op.currentData() or "set")
        try:
            result = compute_bulk_edits(
                index,
                choice=choice,
                op=op,
                value_text=self.bulk_value.text(),
                raw_mode=raw_mode,
                min_text=self.bulk_min.text(),
                max_text=self.bulk_max.text(),
                rows=self.editor.matching_rows(),
            )
        except ValueError as exc:
            self.editor.message.setText(f"Enter a value from {exc}.")
            return False
        if result.changed_values == 0 and result.restored_values == 0:
            self.editor.message.setText("No matching editable values changed.")
            return False
        if len(result.edits) > BULK_ASK_ABOVE and not self.confirm_bulk(len(result.edits)):
            return False
        self.editor.merge_edits(result.edits, result.labels, result.owners, remove=result.restore)
        if result.changed_values:
            self.editor.message.setText(f"{result.changed_values:,} value(s) added to Changes in this mod.")
        else:
            self.editor.message.setText(f"{result.restored_values:,} value(s) are back at the game's value.")
        return True

    def sync_ui_font(self, ui_font=None, data_font=None) -> None:
        self.editor.sync_ui_font(ui_font, data_font)


class GameTableEditDialog(QDialog):
    """A window around one `GameTableEditPanel`, for tables opened from Browse Archives."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("GameTableEditDialog")
        self.setWindowTitle("Edit Game Table Values")
        self._fit_to_screen()
        layout = QVBoxLayout(self)
        self.panel = GameTableEditPanel(self, side_by_side=True, full_editor=True, general_bulk=True)
        layout.addWidget(self.panel, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.editor.rows_changed.connect(lambda _count: self.name_window(self.editor.loaded_table()))

    @property
    def adjust_cloth_shading(self) -> QCheckBox:
        return self.panel.adjust_cloth_shading

    def name_window(self, table: str) -> None:
        """The title says what the window was opened for."""

        self.setWindowTitle("Edit Dye Materials" if table == DYE_TABLE else "Edit Game Table Values")

    def _fit_to_screen(self) -> None:
        screen = self.screen() if hasattr(self, "screen") else None
        available = screen.availableGeometry() if screen is not None else None
        width, height = 1240, 780
        if available is not None:
            width = max(720, min(width, int(available.width() * 0.94)))
            height = max(520, min(height, int(available.height() * 0.90)))
        self.resize(width, height)

    def sync_ui_font(self, ui_font=None, data_font=None) -> None:
        self.panel.sync_ui_font(ui_font, data_font)

    @property
    def editor(self) -> GameTablesEditor:
        return self.panel.editor

    @property
    def mod_name(self) -> QLineEdit:
        return self.panel.mod_name

    @property
    def write(self) -> QPushButton:
        return self.panel.write

    @property
    def open_mod_button(self) -> QPushButton | None:
        return self.panel.open_mod_button

    @property
    def export_loose_button(self) -> QPushButton | None:
        return self.panel.export_loose_button

    @property
    def bulk_field(self) -> QComboBox | None:
        return self.panel.bulk_field

    @property
    def bulk_op(self) -> QComboBox | None:
        return self.panel.bulk_op

    @property
    def bulk_raw_mode(self) -> QComboBox | None:
        return self.panel.bulk_raw_mode

    @property
    def bulk_value(self) -> QLineEdit | None:
        return self.panel.bulk_value

    @property
    def bulk_min(self) -> QLineEdit | None:
        return self.panel.bulk_min

    @property
    def bulk_max(self) -> QLineEdit | None:
        return self.panel.bulk_max

    @property
    def bulk_apply_button(self) -> QPushButton | None:
        return self.panel.bulk_apply_button

    @property
    def bulk_preview_label(self) -> QLabel | None:
        return self.panel.bulk_preview_label

    @property
    def layers(self) -> dict[str, list]:
        return self.panel.layers

    @property
    def loaded_experimental(self) -> dict[str, bool]:
        return self.panel.loaded_experimental

    @property
    def loading(self) -> set[str]:
        return self.panel.loading

    @property
    def _loading_target(self) -> tuple[str, bool] | None:
        return self.panel._loading_target

    @_loading_target.setter
    def _loading_target(self, value: tuple[str, bool] | None) -> None:
        self.panel._loading_target = value

    @property
    def _load_generation(self) -> int:
        return self.panel._load_generation

    @_load_generation.setter
    def _load_generation(self, value: int) -> None:
        self.panel._load_generation = int(value)

    @property
    def _closed(self) -> bool:
        return self.panel._closed

    @_closed.setter
    def _closed(self, value: bool) -> None:
        self.panel._closed = bool(value)

    def _update_write(self, *_args) -> None:
        self.panel._update_write()

    def closeEvent(self, event) -> None:
        self.panel._closed = True
        self.panel._load_generation += 1
        super().closeEvent(event)

    def reject(self) -> None:
        self.panel._closed = True
        self.panel._load_generation += 1
        super().reject()


class ArchiveGameTableActionsMixin:
    def _game_table_root(self) -> str:
        return str(self.archive_package_root_edit.text() or "").strip()

    def _open_current_archive_game_table_editor(self) -> None:
        getter = getattr(self, "_current_archive_entry", None)
        entry = getter() if callable(getter) else None
        if isinstance(entry, ArchiveEntry):
            self._open_game_table_editor(entry)

    def _sync_game_table_dialog_fonts(self, dialog: GameTableEditDialog) -> None:
        app = QApplication.instance()
        if app is None:
            dialog.sync_ui_font()
            return
        from cdmw.ui.shell.theme_controller import _apply_data_fonts_to_widget_tree, _apply_ui_fonts_to_widget_tree

        ui_font = app.font()
        data_font = QApplication.font("QAbstractItemView")
        _apply_ui_fonts_to_widget_tree(dialog, ui_font)
        _apply_data_fonts_to_widget_tree(dialog, data_font)
        dialog.sync_ui_font(ui_font, data_font)

    def _open_game_table_editor(self, entry: ArchiveEntry) -> None:
        model = entry.path.replace("\\", "/") if entry.path.lower().endswith(".pac") else ""
        table = DYE_TABLE if model else table_kind(entry.path)
        if table not in DECODED_TABLES:
            self.shell.set_status_message(f"{entry.basename} has no closed record schema CDMW can edit safely yet.", error=True)
            return
        dialog = getattr(self, "_game_table_dialog", None)
        if dialog is None:
            dialog = GameTableEditDialog(self)
            self._attach_game_table_panel(dialog)
            self._game_table_dialog = dialog
        dialog._closed = False
        self._sync_game_table_dialog_fonts(dialog)
        dialog.name_window(table)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        explicit_exp = True if table not in editable_kinds() else None
        if model or dialog.editor.search.text().lower().endswith(".pac"):
            dialog.editor.filter_rows_now(model)
        if model:
            explicit_exp = False
            dialog.editor.field_search.clear()
        self._show_game_table(dialog, table, experimental=explicit_exp)

    def _attach_game_table_panel(self, panel) -> None:
        """Wire a panel's Load, Experimental, Open, Export, and Write buttons to this browser's workers."""

        panel.editor.load_requested.connect(lambda name, p=panel: self._show_game_table(p, name, force_reload=True))
        if hasattr(panel.editor, "experimental_changed"):
            panel.editor.experimental_changed.connect(
                lambda checked, p=panel: self._on_game_table_experimental_changed(p, checked)
            )
        panel.write.clicked.connect(lambda _checked=False, p=panel: self._write_game_table_mod(p))
        if getattr(panel, "open_mod_button", None) is not None:
            panel.open_mod_button.clicked.connect(lambda _checked=False, p=panel: self._open_existing_game_table_mod(p))
        if getattr(panel, "export_loose_button", None) is not None:
            panel.export_loose_button.clicked.connect(
                lambda _checked=False, p=panel: self._export_loose_game_table_files(p)
            )

    def _sync_experimental_for_table(self, panel, table: str, *, explicit: bool | None = None) -> bool:
        is_curated = table in editable_kinds()
        if not is_curated:
            if hasattr(panel.editor, "set_experimental"):
                panel.editor.set_experimental(True, locked=True)
            return True
        if explicit is not None:
            if hasattr(panel.editor, "set_experimental"):
                panel.editor.set_experimental(bool(explicit), locked=False)
            return bool(explicit)
        want = panel.editor.is_experimental() if hasattr(panel.editor, "is_experimental") else False
        if hasattr(panel.editor, "set_experimental"):
            panel.editor.set_experimental(want, locked=False)
        return want

    def _on_game_table_experimental_changed(self, panel, checked: bool) -> None:
        table = panel.editor.loaded_table() or panel.editor.current_table()
        if not table:
            return
        want = self._sync_experimental_for_table(panel, table, explicit=checked)
        loaded_exp = getattr(panel, "loaded_experimental", {})
        if panel.editor.loaded_table() == table and loaded_exp.get(table) != want:
            self._load_game_table(panel, table, experimental=want)

    def _show_game_table(self, panel, table: str, *, experimental: bool | None = None,
                         force_reload: bool = False) -> None:
        """Select ``table`` in the panel and read it unless it is already loaded with matching mode."""

        position = panel.editor.table.findData(table)
        if position >= 0:
            panel.editor.table.setCurrentIndex(position)
        want_exp = self._sync_experimental_for_table(panel, table, explicit=experimental)
        loaded_exp = getattr(panel, "loaded_experimental", {})
        if force_reload or panel.editor.loaded_table() != table or loaded_exp.get(table) != want_exp:
            panel.editor.set_loading(True)
            self._load_game_table(panel, table, experimental=want_exp)

    def _game_table_task_refused(self, dialog: GameTableEditDialog) -> bool:
        if self.shell._background_task_active():
            dialog.editor.show_error("Another background task is running. Try again when it has finished.")
            return True
        return False

    def _game_table_files(self, root: str):
        """What a worker reads tables from: takes the stop event, returns the files or None to scan ``root``."""

        from cdmw.core.archive_resident_index import open_archive_files
        from cdmw.ui.archive_browser.remote_entry_lookup import archive_files_source

        source = archive_files_source(self, root)
        entries = tuple(getattr(self, "archive_entries", ()) or ())
        return lambda stop_event: open_archive_files(source, entries, stop_event=stop_event) or None

    def _load_game_table(self, dialog: GameTableEditDialog, table: str, *,
                         experimental: bool | None = None) -> None:
        # Reading a table waits its turn behind another task (such as Prefab Speeds reading
        # the action charts or searching prefabs) instead of refusing; writing still refuses, below.
        from cdmw.domain.cancellation import RunCancelled
        from cdmw.ui.archive_browser.shell_idle import run_task_when_shell_idle

        want_exp = self._sync_experimental_for_table(dialog, table, explicit=experimental)
        target = (table, want_exp)
        if table in dialog.loading and getattr(dialog, "_loading_target", None) == target:
            return
        dialog.loading.add(table)
        dialog._loading_target = target
        generation = getattr(dialog, "_load_generation", 0) + 1
        dialog._load_generation = generation
        root = self._game_table_root()
        open_files = self._game_table_files(root)
        full_editor = bool(getattr(dialog.editor, "_full_editor", False))

        def _load(_log, stop_event):
            files = open_files(stop_event)
            scanned: list[tuple] = [files] if files else []

            def scan_once(folder):
                # One scan serves the table and its names.
                if not scanned:
                    from cdmw.core.archive_scan_cache import scan_archive_entries

                    scanned.append(tuple(scan_archive_entries(folder)))
                return scanned[0]

            layers = archive_table_layers(root, table, scan=scan_once, stop_event=stop_event)
            if full_editor:
                decoded: dict[str, object] = {}
                try:
                    names = load_table_display_names(
                        root, table, layers, entries=scanned[0] if scanned else None, stop_event=stop_event,
                        decoded_layers=decoded, experimental=want_exp,
                    )
                except RunCancelled:
                    raise
                except Exception:
                    names = {}
                index = load_table_index(
                    table,
                    layers,
                    stop_event=stop_event,
                    experimental=want_exp,
                    display_names=names,
                    include_readonly=True,
                    decoded_layers=decoded,
                )
            else:
                index = load_table_index(table, layers, stop_event=stop_event, experimental=want_exp)
            return layers, index

        def _loaded(result) -> None:
            if getattr(dialog, "_load_generation", generation) != generation:
                return
            dialog.loading.discard(table)
            dialog._loading_target = None
            if getattr(dialog, "_closed", False):
                return
            layers, index = result if isinstance(result, tuple) and len(result) == 2 else (None, None)
            if not isinstance(index, TableEditIndex):
                dialog.editor.show_error("Reading the table returned unexpected data.")
                return
            dialog.layers[table] = layers
            if hasattr(dialog, "loaded_experimental"):
                dialog.loaded_experimental[table] = want_exp
            editor = dialog.editor
            if editor.current_table() != table and editor.loaded_table() == editor.current_table():
                # The user went back to the table that is still shown while this one was read.
                editor.refresh_loaded()
                return
            editor.set_index(index)

        def _failed(message: str) -> None:
            if getattr(dialog, "_load_generation", generation) != generation:
                return
            dialog.loading.discard(table)
            dialog._loading_target = None
            if getattr(dialog, "_closed", False):
                return
            dialog.editor.show_error(message)

        def _waiting() -> None:
            if getattr(dialog, "_closed", False) or getattr(dialog, "_load_generation", generation) != generation:
                return
            dialog.editor.set_loading(True)
            dialog.editor.message.setText("Waiting for the current background task, then reading the table…")

        run_task_when_shell_idle(self.shell, dialog, status_message=f"Reading the {table} table...", task=_load,
                                 on_complete=_loaded, on_error=_failed, on_waiting=_waiting,
                                 on_start=lambda: dialog.editor.set_loading(True), task_accepts_cancel=True)

    def _compose_mod_tables(self, cached_layers, edits, root: str, scan, log, stop_event):
        layers = dict(cached_layers)
        need_exp = edits_require_experimental(edits)
        files = {}
        for table, table_edits in group_edits(edits).items():
            if table not in layers:
                layers[table] = archive_table_layers(root, table, scan=scan, stop_event=stop_event)
            files.update(composed_files(compose_table_edits(table, layers[table], table_edits, experimental=need_exp)))
        return files, layers, need_exp

    def _write_game_table_mod(self, dialog: GameTableEditDialog) -> None:
        edits = dialog.editor.edits()
        if not edits:
            dialog.editor.show_error("No values have been changed yet.")
            return
        title = dialog.mod_name.text().strip()
        if not title:
            QMessageBox.warning(dialog, "Write DMM Mod", "Name the mod before writing it.")
            return
        from cdmw.ui.new_item.dmm_send_ui import choose_dmm_mods_folder

        parent = choose_dmm_mods_folder(dialog)
        if parent is None:
            return
        try:
            _folder, replaced = mod_destination(parent, title)
        except TableEditError as exc:
            QMessageBox.warning(dialog, "Write DMM Mod", str(exc))
            return
        if replaced and QMessageBox.question(
                dialog, "Write DMM Mod",
                f"Replace the mod named {title} that CDMW wrote earlier?") != QMessageBox.Yes:
            return
        if self._game_table_task_refused(dialog):
            return
        root = self._game_table_root()
        open_files = self._game_table_files(root)
        row_names = dialog.editor.row_names() if hasattr(dialog.editor, "row_names") else {}
        reopened = getattr(dialog, "_loaded_table_mod", None)
        cached_layers = {key: tuple(value) for key, value in dialog.layers.items()}
        checkbox = getattr(dialog, "adjust_cloth_shading", None)
        adjust = checkbox is not None and checkbox.isChecked()
        generation = dialog._load_generation if adjust else None

        def _prepare(log, stop_event):
            game_files = open_files(stop_event)
            if adjust and game_files is None:
                from cdmw.core.archive_scan_cache import scan_archive_entries

                game_files = scan_archive_entries(Path(root), stop_event=stop_event)
            scan = None if game_files is None else (lambda _root: game_files)
            files, layers, need_exp = self._compose_mod_tables(cached_layers, edits, root, scan, log, stop_event)
            if reopened and reopened.retains_recipes(edits):
                # Query recipes may also read tables with no pending edits.
                for table in sorted(set().union(*(recipe.tables() for recipe in reopened.recipes)) - layers.keys()):
                    layers[table] = archive_table_layers(root, table, scan=scan, stop_event=stop_event)
            extra = build_cdpatch_manifest_extra(
                edits,
                layers,
                title=title,
                game_root=Path(root) if root else None,
                experimental=need_exp,
                row_names=row_names,
                reopened=reopened,
                on_log=log,
                stop_event=stop_event,
            )
            if not extra and reopened and any(recipe.dmm_appends for recipe in reopened.recipes):
                raise TableEditError("The item registrations could not be retained. No mod was written.")
            plans = ()
            if adjust:
                from cdmw.services.dye_cloth_mask import prepare_cloth_shading

                plans = prepare_cloth_shading(layers[DYE_TABLE], edits, game_files, stop_event=stop_event)
            return files, extra, plans

        def _publish(prepared, log, stop_event):
            files, extra, plans = prepared
            kwargs = {}
            if extra:
                kwargs["manifest_extra"] = extra
            if plans:
                kwargs["cloth_shading"] = plans
                kwargs["require_new"] = not replaced
            return write_table_edit_mod(
                files,
                parent=parent,
                title=title,
                edits=edits,
                game_root=Path(root) if root else None,
                on_log=log,
                stop_event=stop_event,
                **kwargs,
            )

        def _current():
            return (isValid(dialog) and not dialog._closed and dialog._load_generation == generation
                    and self._game_table_root() == root and dialog.mod_name.text().strip() == title
                    and checkbox.isChecked() and dialog.editor.edits() == edits)

        def _written(result) -> None:
            if adjust and not _current():
                if isinstance(result, TableModResult):
                    self.shell.set_status_message(f"Wrote game table mod {result.folder.name}.")
                return
            if not isinstance(result, TableModResult):
                dialog.editor.show_error("Writing the mod returned unexpected data.")
                return
            if adjust:
                message = str(result.folder) + "\n\n" + translate_active_ui_text(
                    "Dye and shading changes are in one mod. Enable it in DMM and click Mount."
                )
            else:
                message = (f"Wrote the DMM mod into:\n{result.folder}\n\n"
                           "In DMM, enable it and click Mount. Game table edits have not been confirmed in game yet.")
            if result.replaced:
                message += "\n\n" + "It replaced the copy CDMW wrote earlier."
            dialog.editor.show_error("")
            self.shell.set_status_message(f"Wrote game table mod {result.folder.name}.")
            parent_widget = self if getattr(dialog, "_closed", False) else dialog
            QMessageBox.information(parent_widget, "Write DMM Mod", message)

        def _write(log, stop_event):
            return _publish(_prepare(log, stop_event), log, stop_event)

        if not adjust:
            self.shell._run_utility_task(status_message=f"Writing game table mod {title}...", task=_write,
                                         on_complete=_written, on_error=dialog.editor.show_error,
                                         task_accepts_cancel=True)
            return

        from cdmw.ui.archive_browser.dye_cloth_mask import confirm_cloth_shading

        def _failed(message):
            if _current():
                dialog.editor.show_error(message)

        def _review(prepared):
            if not _current():
                return
            plans = prepared[2]
            if not plans:
                _failed(translate_active_ui_text(
                    "No matching cloth mask. Uncheck Adjust cloth shading to write only the table changes."
                ))
                return
            if not confirm_cloth_shading(dialog, plans) or not _current() or self._game_table_task_refused(dialog):
                return
            self.shell._run_utility_task(
                status_message=f"Writing game table mod {title}...",
                task=lambda log, stop_event: _publish(prepared, log, stop_event),
                on_complete=_written, on_error=_failed, task_accepts_cancel=True,
            )

        def _prepared(prepared):
            if _current():
                self.shell._run_when_background_idle(lambda: _review(prepared), label="reviewing cloth shading")

        self.shell._run_utility_task(
            status_message="Reading cloth shading…", task=_prepare, on_complete=_prepared,
            on_error=_failed, task_accepts_cancel=True,
        )

    def _open_existing_game_table_mod(self, dialog: GameTableEditDialog) -> None:
        if self._game_table_task_refused(dialog):
            return
        start_dir = ""
        try:
            from PySide6.QtCore import QSettings

            from cdmw.services.dmm_send import DMM_FOLDER_SETTING, dmm_mods_folder, find_dmm
            from cdmw.services.settings_service import resolve_settings_file_path

            settings = QSettings(str(resolve_settings_file_path()), QSettings.Format.IniFormat)
            install = find_dmm(str(settings.value(DMM_FOLDER_SETTING, "") or ""))
            if install is not None:
                start_dir = str(dmm_mods_folder(install))
        except Exception:
            start_dir = ""
        chosen = QFileDialog.getExistingDirectory(dialog, "Open Existing Game Table Mod", start_dir)
        if not chosen:
            return
        root = self._game_table_root()
        open_files = self._game_table_files(root)

        def _open(_log, stop_event):
            files = open_files(stop_event)
            scan = None if files is None else (lambda _root: files)
            return read_table_edit_mod(
                Path(chosen),
                layers_loader=lambda tables: {
                    tbl: archive_table_layers(root, tbl, scan=scan, stop_event=stop_event)
                    for tbl in tables
                },
                game_root=Path(root) if root else None,
                stop_event=stop_event,
            )

        def _opened(result) -> None:
            if getattr(dialog, "_closed", False):
                return
            if not isinstance(result, LoadedTableMod):
                dialog.editor.show_error("Opening the mod returned unexpected data.")
                return
            dialog.mod_name.setText(result.title)
            dialog._loaded_table_mod = result
            dialog.editor.set_edits(result.edits)
            if getattr(dialog, "adjust_cloth_shading", None) is not None:
                dialog.adjust_cloth_shading.setChecked(result.adjust_cloth_shading)
            dialog._update_write()
            dialog.layers.clear()
            if hasattr(dialog, "loaded_experimental"):
                dialog.loaded_experimental.clear()
            first_table = result.tables[0]
            self._show_game_table(dialog, first_table, experimental=result.experimental, force_reload=True)
            self.shell.set_status_message(f"Loaded {len(result.edits):,} change(s) from {result.title}.")

        self.shell._run_utility_task(
            status_message=f"Opening game table mod {Path(chosen).name}...",
            task=_open,
            on_complete=_opened,
            on_error=dialog.editor.show_error,
            task_accepts_cancel=True,
        )

    def _export_loose_game_table_files(self, dialog: GameTableEditDialog) -> None:
        edits = dialog.editor.edits()
        if not edits:
            dialog.editor.show_error("No values have been changed yet.")
            return
        chosen = QFileDialog.getExistingDirectory(dialog, "Export Loose Game Table Files")
        if not chosen:
            return
        if self._game_table_task_refused(dialog):
            return
        root = self._game_table_root()
        open_files = self._game_table_files(root)
        output_dir = Path(chosen)
        cached_layers = {key: tuple(value) for key, value in dialog.layers.items()}

        def _export(log, stop_event):
            game_files = open_files(stop_event)
            scan = None if game_files is None else (lambda _root: game_files)
            files, _layers, _need_exp = self._compose_mod_tables(cached_layers, edits, root, scan, log, stop_event)
            return write_loose_table_edits(files, output_dir=output_dir, stop_event=stop_event)

        def _exported(result) -> None:
            if not isinstance(result, LooseTableExportResult):
                dialog.editor.show_error("Exporting loose files returned unexpected data.")
                return
            written_names = "\n".join(str(path) for path in result.paths[:10])
            dialog.editor.show_error("")
            self.shell.set_status_message(f"Exported {len(result.paths)} loose table file(s).")
            parent_widget = self if getattr(dialog, "_closed", False) else dialog
            QMessageBox.information(
                parent_widget,
                "Export Loose Files",
                f"Exported {len(result.paths)} loose table file(s) into:\n{result.output_dir}\n\n"
                f"{written_names}\n\n"
                "The game archives were not changed. Test loose files in game before sharing.",
            )

        self.shell._run_utility_task(
            status_message="Exporting loose game table files...",
            task=_export,
            on_complete=_exported,
            on_error=dialog.editor.show_error,
            task_accepts_cancel=True,
        )


__all__ = ["ArchiveGameTableActionsMixin", "GameTableEditDialog", "GameTableEditPanel", "table_kind"]
