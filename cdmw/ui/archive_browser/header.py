"""Archive browser tree header settings and column menu helpers."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, List

from PySide6.QtWidgets import QMenu

from cdmw.ui.archive_browser.list_sizing import FIRST_COLUMNS
from cdmw.ui.list_columns import FITTING_TEXT

ARCHIVE_TREE_USER_SIZED_KEY = "ui/archive_tree_v5_user_sized_columns"
ARCHIVE_TREE_HIDDEN_KEY = "ui/archive_tree_v5_hidden_columns"
# Set once the short column list has been given to settings saved while every column was shown.
ARCHIVE_TREE_SHORT_LIST_KEY = "ui/archive_tree_v5_short_list_given"


class ArchiveBrowserHeaderMixin:
    """Archive browser tree column persistence and header menu helpers."""

    @contextmanager
    def _archive_tree_header_programmatic(self) -> Iterator[None]:
        """Mark header changes made by the app so they do not read as manual edits."""

        depth = int(getattr(self, "_archive_tree_header_programmatic_depth", 0))
        self._archive_tree_header_programmatic_depth = depth + 1
        try:
            yield
        finally:
            self._archive_tree_header_programmatic_depth = max(
                0, int(getattr(self, "_archive_tree_header_programmatic_depth", 1)) - 1
            )

    def _archive_tree_header_change_is_programmatic(self) -> bool:
        return int(getattr(self, "_archive_tree_header_programmatic_depth", 0)) > 0

    def _archive_tree_user_sized_columns(self) -> set[int]:
        """The columns whose width the user dragged; the others follow the window."""

        return set(self._parse_archive_tree_column_ints(ARCHIVE_TREE_USER_SIZED_KEY))

    def _handle_archive_tree_section_resized(self, column: int, _old_size: int, _new_size: int) -> None:
        if self._archive_tree_header_change_is_programmatic():
            # Restoring or fitting the header must not read as a width the user chose.
            return
        self._set_archive_tree_user_sized_columns(self._archive_tree_user_sized_columns() | {int(column)})
        self.shell.schedule_settings_save()

    def _set_archive_tree_user_sized_columns(self, columns: set[int]) -> None:
        self.shell.settings.setValue(ARCHIVE_TREE_USER_SIZED_KEY, ",".join(str(value) for value in sorted(columns)))

    def _handle_archive_tree_section_moved(self, *_args: object) -> None:
        if not self._archive_tree_header_change_is_programmatic():
            self.shell.schedule_settings_save()

    def _archive_tree_column_labels(self) -> List[str]:
        header_item = self.archive_tree.headerItem()
        return [
            header_item.text(column) or f"Column {column + 1}"
            for column in range(self.archive_tree.columnCount())
        ]

    def _archive_tree_visible_column_count(self) -> int:
        return sum(
            1
            for column in range(self.archive_tree.columnCount())
            if not self.archive_tree.isColumnHidden(column)
        )

    def _parse_archive_tree_column_ints(self, key: str, *, clamp_to_columns: bool = True) -> List[int]:
        raw_value = self.shell.settings.value(key)
        if raw_value in (None, ""):
            return []
        if isinstance(raw_value, str):
            parts = [part.strip() for part in raw_value.split(",") if part.strip()]
        elif isinstance(raw_value, (list, tuple)):
            parts = list(raw_value)
        else:
            return []
        values: List[int] = []
        for part in parts:
            try:
                value = int(part)
            except (TypeError, ValueError):
                continue
            if not clamp_to_columns or 0 <= value < self.archive_tree.columnCount():
                values.append(value)
        return values

    def _apply_archive_tree_header_settings(self) -> None:
        if not hasattr(self, "archive_tree"):
            return
        header = self.archive_tree.header()
        if header is None:
            return
        header.setProperty("cdmwColumnSettingsKey", "ui/archive_tree_v5")
        with self._archive_tree_header_programmatic():
            self._give_archive_tree_short_list_once()
            widths = self._parse_archive_tree_column_ints("ui/archive_tree_v5_column_widths", clamp_to_columns=False)
            for column in self._archive_tree_user_sized_columns():
                if column < len(widths) and widths[column] > 1:  # 1 is what a hidden column was saved as
                    header.resizeSection(column, max(48, widths[column]))
            order = self._parse_archive_tree_column_ints("ui/archive_tree_v5_column_order")
            if len(order) == self.archive_tree.columnCount() and len(set(order)) == self.archive_tree.columnCount():
                for target_visual, logical_index in enumerate(order):
                    current_visual = header.visualIndex(logical_index)
                    if current_visual >= 0 and current_visual != target_visual:
                        header.moveSection(current_visual, target_visual)
            hidden_columns = set(self._parse_archive_tree_column_ints(ARCHIVE_TREE_HIDDEN_KEY))
            if len(hidden_columns) >= self.archive_tree.columnCount():
                hidden_columns = set()
            for column in range(self.archive_tree.columnCount()):
                self.archive_tree.setColumnHidden(column, column in hidden_columns)
            self.archive_tree.compact_hidden_columns()
        self._update_archive_tree_sort_indicator()
        self.shell._schedule_archive_files_pane_fit_to_columns()

    def _archive_tree_columns_hidden_at_first(self) -> List[int]:
        return [column for column in range(self.archive_tree.columnCount()) if column not in FIRST_COLUMNS]

    def _give_archive_tree_short_list_once(self) -> None:
        """Every column was shown before; a list where the user hid none starts with the short set.

        The widths and the pane that held eight columns go with it. Columns the user hid
        themselves, and everything chosen after this, stay as they are.
        """

        settings = self.shell.settings
        if settings.value(ARCHIVE_TREE_SHORT_LIST_KEY) not in (None, ""):
            return
        settings.setValue(ARCHIVE_TREE_SHORT_LIST_KEY, "1")
        if self._parse_archive_tree_column_ints(ARCHIVE_TREE_HIDDEN_KEY):
            return
        hidden = self._archive_tree_columns_hidden_at_first()
        settings.setValue(ARCHIVE_TREE_HIDDEN_KEY, ",".join(str(column) for column in hidden))
        settings.remove(ARCHIVE_TREE_USER_SIZED_KEY)
        from cdmw.ui.layout_persistence import forget_splitter_layout

        forget_splitter_layout(self.archive_splitter)

    def _save_archive_tree_header_settings(self) -> None:
        if not hasattr(self, "archive_tree"):
            return
        header = self.archive_tree.header()
        if header is None:
            return
        order = [
            str(header.logicalIndex(visual_index))
            for visual_index in range(self.archive_tree.columnCount())
        ]
        widths = [
            str(max(1, header.sectionSize(column)))
            for column in range(self.archive_tree.columnCount())
        ]
        hidden = [
            str(column)
            for column in range(self.archive_tree.columnCount())
            if self.archive_tree.isColumnHidden(column)
        ]
        self.shell.settings.setValue("ui/archive_tree_v5_column_order", ",".join(order))
        self.shell.settings.setValue("ui/archive_tree_v5_column_widths", ",".join(widths))
        self.shell.settings.setValue(ARCHIVE_TREE_HIDDEN_KEY, ",".join(hidden))

    def _set_archive_tree_column_visible(self, column: int, visible: bool) -> None:
        if not (0 <= column < self.archive_tree.columnCount()):
            return
        with self._archive_tree_header_programmatic():
            if not visible and self._archive_tree_visible_column_count() <= 1:
                self.archive_tree.setColumnHidden(column, False)
                return
            self.archive_tree.setColumnHidden(column, not visible)
            self.archive_tree.compact_hidden_columns()
        if not visible:
            # Shown again it starts at the width its text needs, not at none.
            self._set_archive_tree_user_sized_columns(self._archive_tree_user_sized_columns() - {column})
        self.shell.schedule_settings_save()
        self.shell._schedule_column_autofit()

    def _reset_archive_tree_columns(self) -> None:
        header = self.archive_tree.header()
        if header is None:
            return
        hidden = self._archive_tree_columns_hidden_at_first()
        with self._archive_tree_header_programmatic():
            for column in range(self.archive_tree.columnCount()):
                self.archive_tree.setColumnHidden(column, column in hidden)
            for logical_index in range(self.archive_tree.columnCount()):
                current_visual = header.visualIndex(logical_index)
                if current_visual >= 0 and current_visual != logical_index:
                    header.moveSection(current_visual, logical_index)
        self.shell.settings.remove(ARCHIVE_TREE_USER_SIZED_KEY)
        self.archive_list_sizer.forget_pane_width()
        self.shell.schedule_settings_save()
        self.shell._schedule_column_autofit()

    def _fill_archive_tree_columns_menu(self, menu: QMenu) -> None:
        """Every column with a tick, for the header's right-click menu and Actions > Columns."""

        menu.clear()
        fitting_action = menu.addAction(FITTING_TEXT)
        fitting_action.triggered.connect(lambda _checked=False: self._reset_archive_tree_columns())
        menu.addSeparator()
        for column, label in enumerate(self._archive_tree_column_labels()):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(not self.archive_tree.isColumnHidden(column))
            action.setEnabled(
                self.archive_tree.isColumnHidden(column)
                or self._archive_tree_visible_column_count() > 1
            )
            action.toggled.connect(
                lambda checked, current_column=column: self._set_archive_tree_column_visible(current_column, checked)
            )
        menu.addSeparator()
        show_all_action = menu.addAction("Show All Columns")
        show_all_action.triggered.connect(lambda _checked=False: self._set_all_archive_tree_columns_visible())

    def _show_archive_tree_header_context_menu(self, position) -> None:
        if not hasattr(self, "archive_tree"):
            return
        menu = QMenu(self)
        self._fill_archive_tree_columns_menu(menu)
        menu.exec(self.archive_tree.header().mapToGlobal(position))

    def _set_all_archive_tree_columns_visible(self) -> None:
        with self._archive_tree_header_programmatic():
            for column in range(self.archive_tree.columnCount()):
                self.archive_tree.setColumnHidden(column, False)
            self.archive_tree.compact_hidden_columns()
        self.shell.schedule_settings_save()
        self.shell._schedule_column_autofit()


__all__ = ["ARCHIVE_TREE_USER_SIZED_KEY", "ArchiveBrowserHeaderMixin"]
