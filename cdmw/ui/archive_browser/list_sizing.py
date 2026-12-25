"""How wide Browse Archives' file list and its columns are.

The list takes the width its columns need, the preview gets the rest, at every window
size. A width the user dragged stays theirs: the columns and the pane keep it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QSplitter
from shiboken6 import isValid

NAME, ITEM_NAME, ROLE, SIZE, COMPRESSION, PACKAGE, STATE, PATH = range(8)

# What a person needs to find a file. The rest is one click away, and in every row's tooltip.
FIRST_COLUMNS = (NAME, ITEM_NAME, ROLE, SIZE)

# The widest the text of a column is likely to be, and the most it may take by itself.
_SAMPLE_TEXT = {
    NAME: "cd_phw_01_cloth_00_0015_index01.pac",
    ITEM_NAME: "Vow of the Dead King",
    ROLE: "Metadata .prefab",
    SIZE: "9999.9 KB",
    COMPRESSION: "Partial",
    PACKAGE: "0009/20.pamt",
    STATE: "Shadowed original",
    PATH: "character/model/1_pc/1_phm/armor",
}
_MOST = {NAME: 320, ITEM_NAME: 240, ROLE: 170, SIZE: 130, COMPRESSION: 120, PACKAGE: 180, STATE: 180, PATH: 520}
# These give way when the list is narrow; the others are short and stay readable.
_LEAST = {NAME: 150, ITEM_NAME: 90, PATH: 120}
_CELL_PADDING = 24
_LIST_SHARE = 0.42
"""The list never takes more than this share by itself, so the preview stays the larger part."""


def fitted_widths(wanted: Mapping[int, int], room: int, *, fixed: frozenset[int] = frozenset()) -> dict[int, int]:
    """``wanted`` widths that fit ``room``: the long columns give way, never below what is readable."""

    widths = {column: max(1, int(width)) for column, width in wanted.items()}
    excess = sum(widths.values()) - max(0, int(room))
    if excess <= 0:
        if PATH in widths and PATH not in fixed:
            widths[PATH] -= excess
        return widths
    slack = {column: widths[column] - least for column, least in _LEAST.items()
             if column in widths and column not in fixed and widths[column] > least}
    total = sum(slack.values())
    excess = min(excess, total)
    for column, share in slack.items():
        part = round(excess * share / total)
        widths[column] -= part
        excess -= part
        total -= share
    return widths


class ArchiveListSizer(QObject):
    """Size the columns to the list, and the list to its columns."""

    def __init__(self, archive, splitter: QSplitter, tree, *, measure: Callable[[], Mapping[int, int]]) -> None:
        super().__init__(splitter)
        self._archive = archive
        self._splitter = splitter
        self._tree = tree
        self._measure = measure
        self._content: dict[int, int] = {}
        self._pane_width = 0
        self._pane_pending = False
        self._columns_pending = False
        splitter.splitterMoved.connect(self._handle_splitter_moved)
        splitter.installEventFilter(self)
        for viewport in self._viewports():
            viewport.installEventFilter(self)

    def _viewports(self) -> tuple:
        flat = getattr(self._tree, "_flat_table", None)
        return tuple(view.viewport() for view in (self._tree, flat) if view is not None)

    # ----- what the user chose ------------------------------------------------
    def _handle_splitter_moved(self, *_args: object) -> None:
        sizes = self._splitter.sizes()
        if len(sizes) >= 3 and not self._folded():
            self._pane_width = sizes[1]

    def _user_pane_width(self) -> int:
        if self._pane_width > 0:
            return self._pane_width
        from cdmw.ui.layout_persistence import saved_splitter_sizes

        sizes = saved_splitter_sizes(self._splitter)
        return sizes[1] if len(sizes) >= 3 else 0

    def forget_pane_width(self) -> None:
        """Let the list take the width its columns need again."""

        from cdmw.ui.layout_persistence import forget_splitter_layout

        self._pane_width = 0
        forget_splitter_layout(self._splitter)

    def _folded(self) -> bool:
        """An edit in Browse's own view folds the list to a strip."""

        layout = getattr(self._archive, "_edit_in_place_layout", None)
        return bool(getattr(layout, "active", False))

    # ----- columns ------------------------------------------------------------
    def _visible(self) -> list[int]:
        return [column for column in range(self._tree.columnCount()) if not self._tree.isColumnHidden(column)]

    def wanted_columns(self) -> dict[int, int]:
        """The width every visible column needs, a dragged one at the width it was dragged to."""

        header = self._tree.header()
        metrics = self._tree.fontMetrics()
        titles = header.fontMetrics()
        labels = self._archive._archive_tree_column_labels()
        sized = self._archive._archive_tree_user_sized_columns()
        wanted: dict[int, int] = {}
        for column in self._visible():
            if column in sized:
                wanted[column] = header.sectionSize(column)
                continue
            text = max(metrics.horizontalAdvance(_SAMPLE_TEXT.get(column, "")), self._content.get(column, 0))
            least = titles.horizontalAdvance(labels[column]) + 2 * _CELL_PADDING
            wanted[column] = max(least, min(text + _CELL_PADDING, _MOST.get(column, 320)))
        return wanted

    def remeasure(self) -> None:
        """Read the texts of the loaded rows again, then size the list and its columns."""

        self._content = dict(self._measure() or {})
        self.fit_pane()
        self.fit_columns()

    def fit_columns(self) -> None:
        self._columns_pending = False
        if not isValid(self._tree) or self._folded():
            return
        room = self._room()
        if room <= 0:
            return
        header = self._tree.header()
        sized = frozenset(self._archive._archive_tree_user_sized_columns())
        widths = fitted_widths(self.wanted_columns(), room, fixed=sized)
        with self._archive._archive_tree_header_programmatic():
            for column, width in widths.items():
                if header.sectionSize(column) != width:
                    header.resizeSection(column, width)

    def _room(self) -> int:
        flat = getattr(self._tree, "_flat_table", None)
        if flat is not None and getattr(self._tree, "remote_flat_view_active", False):
            return flat.viewport().width()
        return self._tree.viewport().width()

    # ----- the list beside the preview ----------------------------------------
    def wanted_pane_width(self) -> int:
        frame = 0
        pane = getattr(self._archive, "archive_files_group", None)
        if pane is not None:
            margins = pane.body_layout.contentsMargins()
            frame = margins.left() + margins.right()
        bar = self._tree.verticalScrollBar().sizeHint().width()
        return sum(self.wanted_columns().values()) + frame + bar + 2 * self._tree.frameWidth() + 2

    def pane_width(self, total: int) -> int:
        """The width of the list in ``total`` pixels: the user's, or what its columns need."""

        list_least = self._splitter.widget(1).minimumWidth()
        preview_least = self._splitter.widget(2).minimumWidth()
        width = self._user_pane_width() or min(self.wanted_pane_width(), int(total * _LIST_SHARE))
        return max(list_least, min(width, total - preview_least))

    def fit_pane(self) -> None:
        self._pane_pending = False
        splitter = self._splitter
        if not isValid(splitter) or splitter.count() < 3 or self._folded() or not splitter.widget(0).isHidden():
            return
        total = splitter.width() - splitter.handleWidth()
        if total <= 1:
            return
        width = self.pane_width(total)
        if splitter.sizes()[1] != width:
            splitter.setSizes([0, width, max(1, total - width)])

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize:
            if watched is self._splitter:
                if not self._pane_pending:
                    self._pane_pending = True
                    QTimer.singleShot(0, self, self.fit_pane)
            elif not self._columns_pending:
                self._columns_pending = True
                QTimer.singleShot(0, self, self.fit_columns)
        return False


__all__ = ["ArchiveListSizer", "FIRST_COLUMNS", "fitted_widths"]
