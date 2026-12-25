"""Which columns a list shows, and how wide a list beside a view is.

A list shows the columns there is room for, the most important first. A right-click on its
headings shows or hides any column, and what the user picked stays. Beside a view, the list
takes the width its columns need and the view gets the rest.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QListView, QMenu, QSplitter, QTableView
from shiboken6 import isValid

FITTING_TEXT = "Columns That Fit"
SETTINGS_PREFIX = "ui/list_columns/v1"
_NARROWEST = 48


def columns_that_fit(needed: Sequence[int], importance: Sequence[int], room: int, *,
                     least: Mapping[int, int] | None = None, empty: Collection[int] = ()) -> frozenset[int]:
    """The columns to show in ``room``: in order of importance, until one does not fit.

    The first is always shown. A column without any text is left out.
    """

    least = least or {}
    shown: list[int] = []
    left = room
    for column in importance:
        if not 0 <= column < len(needed) or (column in empty and shown):
            continue
        width = min(needed[column], least.get(column, needed[column]))
        if shown and width > left:
            break
        shown.append(column)
        left -= width
    return frozenset(shown)


def widths_in_room(needed: Mapping[int, int], room: int, *, least: Mapping[int, int] | None = None,
                   fixed: Collection[int] = (), spare: Collection[int] = ()) -> dict[int, int]:
    """``needed`` widths in ``room``: the columns in ``least`` give way.

    Room that is left over goes to the ``spare`` columns, or to the last one.
    """

    widths = dict(needed)
    if not widths:
        return widths
    left = room - sum(widths.values())
    if left > 0:
        free = [column for column in widths if column not in fixed]
        takers = [column for column in spare if column in free] or (free or list(widths))[-1:]
        for place, column in enumerate(takers):
            widths[column] += left // len(takers) + (place < left % len(takers))
        return widths
    slack = {column: widths[column] - low for column, low in (least or {}).items()
             if column in widths and column not in fixed and widths[column] > low}
    total = sum(slack.values())
    excess = min(-left, total)
    for column, share in slack.items():
        part = round(excess * share / total)
        widths[column] -= part
        excess -= part
        total -= share
    return widths


def header_of(view: QAbstractItemView) -> QHeaderView:
    return view.horizontalHeader() if isinstance(view, QTableView) else view.header()


class ListColumns(QObject):
    """The columns of one list: those that fit, or those the user picked."""

    def __init__(self, view: QAbstractItemView, name: str, importance: Sequence[int], *,
                 least: Mapping[int, int] | None = None, fixed: Mapping[int, int] | None = None,
                 spare: int | Collection[int] = (), also_empty: Collection[int] = ()) -> None:
        """``importance``: the columns shown at first; any other one is on the headings' menu.

        ``least``: how many characters of a long column stay before another column is left out.
        ``fixed``: columns that are always shown, at this width (a tick box, a button).
        ``spare``: the column or columns that take room to spare, instead of the last one.
        ``also_empty``: columns to show without any text in them, because the user types there.
        """

        super().__init__(view)
        self._view = view
        self._key = f"{SETTINGS_PREFIX}/{name}"
        self._importance = tuple(importance)
        self._least = dict(least or {})
        self._fixed = dict(fixed or {})
        self._always = frozenset(self._fixed)
        self._spare = (spare,) if isinstance(spare, int) else tuple(spare)
        self._also_empty = frozenset(also_empty)
        self._left_out: frozenset[int] = frozenset()
        self._needed: tuple[int, ...] = ()
        self._empty: frozenset[int] = frozenset()
        self._changed: list[Callable[[], None]] = []
        view._cdmw_list_columns = self
        view.setProperty("_cdmwKeepElide", True)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        header = header_of(view)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_menu)

    # ----- what the user picked -----------------------------------------------
    def _settings(self):
        from cdmw.ui.layout_persistence import layout_policy

        policy = layout_policy()
        return policy.settings if policy is not None else None

    def picked(self) -> frozenset[int] | None:
        """The columns the user picked, or None while the list shows the ones that fit."""

        settings = self._settings()
        saved = str(settings.value(self._key, "") or "") if settings is not None else getattr(self, "_picked", "")
        count = header_of(self._view).count()
        columns = {int(part) for part in saved.split(",") if part.strip().isdigit()}
        return frozenset(column for column in columns if column < count) - self._left_out or None

    def pick(self, columns: Collection[int] | None) -> None:
        """Show exactly these columns from now on; None shows the ones that fit again."""

        text = ",".join(str(column) for column in sorted(columns or ()))
        settings = self._settings()
        if settings is None:
            self._picked = text
        elif text:
            settings.setValue(self._key, text)
        else:
            settings.remove(self._key)
        if settings is not None:
            from cdmw.ui.widgets import request_settings_sync

            request_settings_sync(settings)
        self.apply()

    def leave_out(self, columns: Collection[int]) -> None:
        """Columns that have no meaning now, whatever the user picked."""

        self._left_out = frozenset(columns)
        self.apply()

    # ----- which and how wide -------------------------------------------------
    def shown(self) -> frozenset[int]:
        header = header_of(self._view)
        return frozenset(column for column in range(header.count()) if not header.isSectionHidden(column))

    def _least_widths(self) -> dict[int, int]:
        char = max(1, self._view.fontMetrics().averageCharWidth())
        return {column: chars * char for column, chars in self._least.items()}

    def set_needed(self, needed: Sequence[int], empty: Collection[int] = ()) -> None:
        """The width at which nothing in each column is cut, and the columns without any text."""

        self._needed = tuple(self._fixed.get(column, width) for column, width in enumerate(needed))
        self._empty = frozenset(empty) - self._also_empty
        self.apply()
        for changed in self._changed:
            changed()

    def when_needed_changes(self, changed: Callable[[], None]) -> None:
        self._changed.append(changed)

    def wanted_width(self) -> int:
        """The width at which every column this list would show is uncut."""

        picked = self.picked()
        columns = picked if picked is not None else frozenset(self._importance) - self._empty - self._left_out
        return sum(self._needed[column] for column in columns | self._always if column < len(self._needed))

    def apply(self) -> None:
        view = self._view
        if not isValid(view) or not self._needed:
            return
        header = header_of(view)
        if header.count() != len(self._needed):
            return
        room = view.viewport().width()
        least = self._least_widths()
        shown = self.picked()
        if shown is None:
            kept = sum(self._needed[column] for column in self._always)
            order = [column for column in self._importance if column not in self._always]
            shown = columns_that_fit(self._needed, order, room - kept, least=least, empty=self._empty | self._left_out)
        shown = shown | self._always
        sized = getattr(header, "_cdmw_user_resized", None) or set()
        order = sorted(shown, key=header.visualIndex)
        # A dragged column is as wide as it was dragged, which may be after the texts were measured.
        needed = {column: header.sectionSize(column) if column in sized and header.sectionSize(column) > 0
                  else self._needed[column] for column in order}
        widths = widths_in_room(needed, room, least=least,
                                fixed=set(sized) | self._always, spare=self._spare)
        if self.picked() is None:
            self._never_sideways(widths, room, set(sized) | self._always)
        with self._programmatic(header):
            for column in self._fixed:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            for column in range(header.count()):
                if header.isSectionHidden(column) != (column not in shown):
                    header.setSectionHidden(column, column not in shown)
            for column, width in widths.items():
                if header.sectionSize(column) != width:
                    header.resizeSection(column, width)

    def _never_sideways(self, widths: dict[int, int], room: int, fixed: Collection[int]) -> None:
        """In a very narrow list the most important column gives way too, so no part of it is off the view."""

        over = sum(widths.values()) - room
        for column in self._importance:
            if over <= 0:
                return
            if column in widths and column not in fixed:
                part = min(over, max(0, widths[column] - _NARROWEST))
                widths[column] -= part
                over -= part

    @contextmanager
    def _programmatic(self, header: QHeaderView):
        before = getattr(header, "_cdmw_programmatic_resize", False)
        header._cdmw_programmatic_resize = True
        try:
            yield
        finally:
            header._cdmw_programmatic_resize = before

    # ----- the menu on the headings -------------------------------------------
    def fill_menu(self, menu: QMenu) -> None:
        header = header_of(self._view)
        model = self._view.model()
        shown = self.shown()
        fitting = menu.addAction(self.tr(FITTING_TEXT))
        fitting.setCheckable(True)
        fitting.setChecked(self.picked() is None)
        fitting.triggered.connect(lambda _checked=False: self.pick(None))
        menu.addSeparator()
        for column in range(header.count()):
            label = str(model.headerData(column, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) or "")
            if column in self._always or column in self._left_out or not label.strip():
                continue
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(column in shown)
            action.setEnabled(column not in shown or len(shown - self._always) > 1)
            action.triggered.connect(
                lambda checked, column=column: self.pick(self.shown() | {column} if checked else self.shown() - {column})
            )

    def _show_menu(self, position) -> None:
        menu = QMenu(self._view)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.fill_menu(menu)
        menu.exec(header_of(self._view).mapToGlobal(position))


class ListBesideView(QObject):
    """A list pane is as wide as its list needs; the view beside it gets the rest.

    A width the user dragged stays theirs. An empty or very short list keeps
    room for its buttons and for the message that stands in its place.
    """

    LEAST_WIDTH = 240

    def __init__(self, splitter: QSplitter, pane: int, wanted: Callable[[], int], *,
                 view: int | None = None, share: float = 0.5) -> None:
        super().__init__(splitter)
        self._splitter = splitter
        self._pane = pane
        self._view = splitter.count() - 1 if view is None else view
        self._wanted = wanted
        self._share = share
        self._dragged = 0
        self._pending = False
        splitter.splitterMoved.connect(self._remember)
        splitter.installEventFilter(self)

    def _remember(self, *_args: object) -> None:
        self._dragged = self._splitter.sizes()[self._pane]

    def _user_width(self) -> int:
        if self._dragged > 0:
            return self._dragged
        from cdmw.ui.layout_persistence import saved_splitter_sizes

        sizes = saved_splitter_sizes(self._splitter)
        return sizes[self._pane] if len(sizes) == self._splitter.count() else 0

    def schedule(self) -> None:
        if not self._pending:
            self._pending = True
            QTimer.singleShot(0, self, self.fit)

    def fit(self) -> None:
        self._pending = False
        splitter = self._splitter
        if not isValid(splitter):
            return
        pane, view = splitter.widget(self._pane), splitter.widget(self._view)
        if pane.isHidden() or view.isHidden():
            return
        sizes = splitter.sizes()
        total = sizes[self._pane] + sizes[self._view]
        if total <= 1:
            return
        wanted = self._user_width() or min(max(self._wanted(), self.LEAST_WIDTH), int(total * self._share))
        width = max(pane.minimumSizeHint().width(), pane.minimumWidth(), min(wanted, total - view.minimumWidth()))
        if width != sizes[self._pane]:
            sizes[self._pane], sizes[self._view] = width, max(1, total - width)
            splitter.setSizes(sizes)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize and watched is self._splitter:
            self.schedule()
        return False


def list_pane_width(view: QAbstractItemView, pane) -> int:
    """How wide ``pane`` must be for the list in it to show its columns uncut."""

    columns = getattr(view, "_cdmw_list_columns", None)
    if columns is not None:
        wanted = columns.wanted_width()
    elif isinstance(view, QListView):
        wanted = view.sizeHintForColumn(0)
    else:
        return 0
    margins = pane.layout().contentsMargins() if pane.layout() is not None else None
    around = margins.left() + margins.right() if margins is not None else 0
    return wanted + around + view.verticalScrollBar().sizeHint().width() + 2 * view.frameWidth() + 2


__all__ = ["ListBesideView", "ListColumns", "columns_that_fit", "list_pane_width", "widths_in_room"]
