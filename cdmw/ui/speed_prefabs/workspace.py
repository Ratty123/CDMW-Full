"""The pages behind Motion & Combat's Set Speed and the Prefab Speeds window (experimental).

Animation speed works on action charts: pick a character and a set (one chart), set a
factor for the whole set, per kind of move or per move, review what changes and export.
Prefabs lists prefabs that carry speed values (scene cameras, spinning and wind-driven
objects, clouds), shows the chosen one in the Prefab Inspector beside the list, and scales
every listed prefab into one item package. Game tables holds Edit Game Table Values for
the two speed tables.

The tab does no archive work itself: the Archive Browser passes the calls in, so it can
be tested with fakes.

Since Motion & Combat (2026-11) the three pages live in three tabs: Animation
speed in Motion & Combat > Moves & Speed, Prefabs in Prefabs & World, Game tables in Game
Tables. One workspace still owns all three (the AI tools and Live Link address it as
`speed_prefabs`); `detach_page` hands a page to its host, and `show_page` asks the
`page_router` to show that host. Built on its own, it is still one tab with three pages.
"""

from __future__ import annotations

import time
from math import log10
from typing import TYPE_CHECKING, Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.animation_speed_service import (
    KIND_LABELS,
    MAX_FACTOR,
    MIN_FACTOR,
    NAMED_LABEL,
    SPEED_PRESETS,
    SpeedChart,
    SpeedCharacter,
    SpeedFactors,
    SpeedPlan,
    named_match,
    named_texts,
    speed_preset,
)
from cdmw.services.prefab_speed_service import MAX_SCALE, MIN_SCALE
from cdmw.ui.page_header import set_tone
from cdmw.ui.table_coherence import fit_resizable_columns
from cdmw.ui.wrapping_layout import WrappingLayout

if TYPE_CHECKING:
    from cdmw.services.motion_mod_draft import SpeedDraftEntry

TOOL_TITLE = "Prefab Speeds"
_PATH_ROLE = Qt.ItemDataRole.UserRole + 1
_SCALABLE_ROLE = Qt.ItemDataRole.UserRole + 2
_EDGE = 4
_BOX_MARGINS = (_EDGE, 4, _EDGE, 4)
_MOVE_COLUMNS = ("Move", "Kind", "Seconds", "Windows", "Factor")


def _set_key(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").casefold()


def unlisted_set_message(path: str) -> str:
    return translate_active_ui_text("No set is listed.") + " " + path


def _spin(name: str, value: float = 1.0) -> QDoubleSpinBox:
    """A factor field: type a value, or use the wheel or arrow keys; no fiddly arrow buttons."""

    box = QDoubleSpinBox()
    box.setObjectName(name)
    # The theme gives "cleanField" boxes zero-width arrow buttons. NoButtons is not used:
    # with a style sheet it leaves the text field one pixel wide.
    box.setProperty("cleanField", True)
    box.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    box.setRange(MIN_FACTOR, MAX_FACTOR)
    box.setSingleStep(0.1)
    box.setDecimals(2)
    box.setSuffix("x")
    box.setValue(value)
    box.setKeyboardTracking(False)
    box.setFixedWidth(76)
    # The style sheet's padding does not reach the inner text field, so keep the text off the edge here.
    box.lineEdit().setTextMargins(4, 0, 6, 0)
    return box


class _WheelOnlyWhenFocused(QObject):
    """Scrolling the moves list must not change the factor under the pointer."""

    def eventFilter(self, watched, event):  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Wheel and not watched.hasFocus():
            parent = watched.parentWidget()
            if parent is not None:
                # The cell's parent is the table's viewport: scroll the list instead.
                QCoreApplication.sendEvent(parent, event)
            return True
        return False


_SLIDER_STEPS = 200
_LOG_MIN, _LOG_MAX = log10(MIN_FACTOR), log10(MAX_FACTOR)


def _slider_position(factor: float) -> int:
    factor = min(max(float(factor), MIN_FACTOR), MAX_FACTOR)
    return round((log10(factor) - _LOG_MIN) / (_LOG_MAX - _LOG_MIN) * _SLIDER_STEPS)


def _slider_factor(position: int) -> float:
    """The factor a slider position stands for, in steps of 0.05 so 0.5x, 1.5x and 2x can be hit."""

    factor = 10 ** (_LOG_MIN + (_LOG_MAX - _LOG_MIN) * position / _SLIDER_STEPS)
    return min(max(round(round(factor / 0.05) * 0.05, 2), MIN_FACTOR), MAX_FACTOR)


def _factor_slider(spin: QDoubleSpinBox) -> QSlider:
    """A slider tied to a factor field, on a log scale so 0.5x and 2x sit equally far from 1x."""

    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setObjectName(spin.objectName() + "Slider")
    slider.setProperty("cleanSlider", True)
    slider.setRange(0, _SLIDER_STEPS)
    slider.setMinimumWidth(56)
    slider.setValue(_slider_position(spin.value()))

    def _from_slider(position: int) -> None:
        if _slider_position(spin.value()) != position:
            spin.setValue(_slider_factor(position))

    def _from_spin(value: float) -> None:
        # A dragged handle stays under the pointer: it only moves when the field holds
        # another value than the handle's place stands for (typed, reset or loaded).
        if abs(_slider_factor(slider.value()) - float(value)) < 1e-6:
            return
        slider.blockSignals(True)
        slider.setValue(_slider_position(value))
        slider.blockSignals(False)

    slider.valueChanged.connect(_from_slider)
    spin.valueChanged.connect(_from_spin)
    return slider


def _hint(text: str, tooltip: str = "") -> QLabel:
    """A one-line muted note; the longer explanation lives in its tooltip."""

    label = QLabel(text)
    label.setObjectName("HintLabel")
    label.setWordWrap(True)
    if tooltip:
        label.setToolTip(tooltip)
    return label


def plan_summary(plans: Sequence[SpeedPlan]) -> str:
    """The review text: a count of changed values and a before and after line per kind."""

    if not plans or all(plan.empty for plan in plans):
        return "No speed values change. Set a factor other than 1x to make a mod."
    lines = []
    for number, plan in enumerate(plans):
        if plan.empty:
            continue
        head = plan.path if number == 0 else f"{plan.path} (plays the same clips)"
        lines.append(f"{head}: {plan.changed_values} value(s) change.")
        if abs(plan.rate_after - plan.rate_before) > 1e-6:
            lines.append(f"  Whole set rate: {plan.rate_before:g} -> {plan.rate_after:g}")
        for kind in plan.kinds:
            before = f"{kind.before[0]:g}" if kind.before[0] == kind.before[1] else f"{kind.before[0]:g} to {kind.before[1]:g}"
            after = f"{kind.after[0]:g}" if kind.after[0] == kind.after[1] else f"{kind.after[0]:g} to {kind.after[1]:g}"
            lines.append(f"  {kind.label}: {kind.values} speed window(s), rate {before} -> {after}")
    return "\n".join(lines)


class _MoveTable(QTableWidget):
    """The moves of a set. In a narrow side panel the side columns give way to the moves' names."""

    #: The first to go first.
    SIDE_COLUMNS = (3, 2, 1)
    NAME_WIDTH = 170

    def __init__(self) -> None:
        super().__init__(0, len(_MOVE_COLUMNS))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self.fit_columns()

    def fit_columns(self) -> None:
        header = self.horizontalHeader()
        widths = {column: max(self.sizeHintForColumn(column), header.sectionSizeHint(column))
                  for column in self.SIDE_COLUMNS}
        room = self.viewport().width() - header.sectionSize(len(_MOVE_COLUMNS) - 1) - self.NAME_WIDTH
        for column in self.SIDE_COLUMNS:
            self.setColumnHidden(column, sum(widths.values()) > room)
            if self.isColumnHidden(column):
                widths.pop(column)


class SpeedPrefabsWorkspace(QWidget):
    """Speed factors for one set at a time, prefab speed values and speed tables, in one tab."""

    PAGES = ("animation", "prefabs", "tables")
    #: (clip archive path, playback factor): the move chosen in the move list, at the factor it
    #: would play at, so Motion & Combat can play it in the 3D view. "" when no move is chosen.
    move_preview_requested = Signal(str, float)

    def __init__(
        self,
        characters: Sequence[SpeedCharacter] = (),
        *,
        load_set: Callable[[str], SpeedChart],
        plan: Callable[[str, SpeedFactors, Sequence[str]], Sequence[SpeedPlan]],
        linked_of: Optional[Callable[[str], Sequence[tuple[str, bool]]]] = None,
        export: Optional[Callable[[str, SpeedFactors, Sequence[str]], None]] = None,
        export_sets: Optional[Callable[[Sequence[str], SpeedFactors], None]] = None,
        open_mod: Optional[Callable[[Optional[object]], None]] = None,
        close_mod: Optional[Callable[[], None]] = None,
        open_chart: Optional[Callable[[str], None]] = None,
        prefab_search: Optional[Callable[[str], None]] = None,
        open_prefab: Optional[Callable[[str], None]] = None,
        scale_prefabs: Optional[Callable[[Sequence[str], float, str], None]] = None,
        prefab_categories: Sequence[tuple[str, str]] = (),
        open_game_table: Optional[Callable[[str], None]] = None,
        game_table_panel: Optional[QWidget] = None,
        retry_load: Optional[Callable[[], None]] = None,
        on_show: Optional[Callable[[], None]] = None,
        confirm_discard: Optional[Callable[[str], bool]] = None,
        export_text: str = "",
        is_queued: Optional[Callable[[str], bool]] = None,
        queued_set: Optional[Callable[[str], Optional[SpeedDraftEntry]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("speedPrefabsWorkspace")
        #: Pages handed to other tabs (`detach_page`) and who shows them (`set_page_router`).
        self._detached: set[str] = set()
        self._page_router: Optional[Callable[[str], None]] = None
        #: The page shown last; "" until one is (hosted, nothing is shown at first).
        self._page = ""
        self._last_preview: tuple[str, str, float] = ("", "", 1.0)
        self._is_queued = is_queued
        self._queued_set = queued_set
        self._characters = tuple(characters)
        self._load_set = load_set
        self._plan = plan
        self._linked_of = linked_of
        self._export = export
        self._export_sets = export_sets
        self._open_mod = open_mod
        self._close_mod = close_mod
        self._mod_title = ""
        self._mod_folder = ""
        self._mod_charts: dict[str, str] = {}
        self._batch = False
        self._open_chart = open_chart
        self._prefab_search = prefab_search
        self._open_prefab = open_prefab
        self._scale_prefabs = scale_prefabs
        self._prefab_listed_category = ""
        self._prefab_scalable: tuple[str, ...] = ()
        self._prefab_scaling = False
        self._prefab_note = ""
        self._last_prefab_select_ts = 0.0
        self._prefab_filter_timer = QTimer(self)
        self._prefab_filter_timer.setSingleShot(True)
        self._prefab_filter_timer.setInterval(150)
        self._prefab_filter_timer.timeout.connect(self._apply_prefab_filter)
        self._prefab_select_timer = QTimer(self)
        self._prefab_select_timer.setSingleShot(True)
        self._prefab_select_timer.setInterval(120)
        self._prefab_select_timer.timeout.connect(self._dispatch_prefab_selection)
        self._open_game_table = open_game_table
        self._retry_load = retry_load
        self._on_show = on_show
        self._confirm_discard = confirm_discard or self._ask_discard
        self._load_failed = False
        self._pending_set = ""
        self._offered_set = ""
        self._chart: Optional[SpeedChart] = None
        self._linked: tuple[tuple[str, bool], ...] = ()
        self._move_factors: dict[str, float] = {}
        #: Set key -> factors typed there and not added to the mod yet, so another set can be looked at.
        self._typed_factors: dict[str, tuple[SpeedFactors, bool]] = {}
        self._typed_for_list = False  # the shown values were typed for every listed set, not for the open one
        self._filling = False
        self._prefab_path = ""
        self._prefab_searching = False
        self.prefab_inspector: Optional[QWidget] = None
        self.game_table_panel = game_table_panel
        self.last_plans: tuple[SpeedPlan, ...] = ()
        self._review_error = ""
        self._wheel_guard = _WheelOnlyWhenFocused(self)
        self._review_timer = QTimer(self)
        self._review_timer.setSingleShot(True)
        self._review_timer.setInterval(250)
        self._review_timer.timeout.connect(self.refresh_review)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("speedPrefabsTabs")
        self.tabs.setDocumentMode(True)
        corner = QWidget()
        corner_row = QHBoxLayout(corner)
        corner_row.setContentsMargins(0, 0, 0, 4)
        corner_row.setSpacing(6)
        badge = QLabel("Experimental")
        badge.setObjectName("WarningBadge")
        badge.setToolTip("Chart speed edits were seen working in game through Crimson Live Edit. Prefab and game "
                         "table speed edits have not been tested in game. Check the result in game before sharing.")
        corner_row.addWidget(badge)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs, 1)

        # Only the animation page waits for the chart index: prefabs wait for it to search,
        # and the game tables need nothing from it.
        self.stack = QStackedWidget()
        self.stack.setObjectName("speedAnimationStack")
        self.stack.addWidget(self._build_loading_page())
        self.stack.addWidget(self._build_animation_page())
        self.stack.setCurrentIndex(1)
        prefab_page = self._build_prefab_page(prefab_categories)
        table_page = self._build_table_page()
        self._page_widgets = {"animation": self.stack, "prefabs": prefab_page, "tables": table_page}
        self.tabs.addTab(self.stack, "Animation speed")
        self.tabs.addTab(prefab_page, "Prefabs")
        self.tabs.addTab(table_page, "Game tables")
        self.tabs.currentChanged.connect(self._page_changed)
        if export_text:
            self.export_button.setText(export_text)
        self.move_table.currentCellChanged.connect(lambda *_args: self._emit_move_preview())
        self._fill_characters()
        self._sync_buttons()

    # --- pages --------------------------------------------------------------------------

    def current_page(self) -> str:
        if self._page_router is not None or self.tabs.count() == 0:
            return self._page or "animation"
        widget = self.tabs.currentWidget()
        return next((page for page, held in self._page_widgets.items() if held is widget), self._page or "animation")

    @property
    def shown_page(self) -> str:
        """The page a host showed last, or "" when none has been shown yet."""

        return self._page

    def show_page(self, page: str) -> None:
        if page not in self.PAGES:
            return
        self._page = page
        if page in self._detached:
            if self._page_router is not None:
                self._page_router(page)
            self.page_shown(page)
            return
        self.tabs.setCurrentIndex(self.tabs.indexOf(self._page_widgets[page]))

    def page_widget(self, page: str) -> QWidget:
        return self._page_widgets[page]

    def detach_page(self, page: str) -> QWidget:
        """Take ``page`` out of this tab for another tab to show; it stays this workspace's page."""

        widget = self._page_widgets[page]
        index = self.tabs.indexOf(widget)
        if index >= 0:
            blocked = self.tabs.blockSignals(True)
            try:
                self.tabs.removeTab(index)
            finally:
                self.tabs.blockSignals(blocked)
        self._detached.add(page)
        return widget

    def set_page_router(self, router: Optional[Callable[[str], None]]) -> None:
        """``router(page)`` shows the tab that hosts a detached page."""

        self._page_router = router

    def page_shown(self, page: str) -> None:
        """A host showed ``page``: remember it, and do what the page needs on its first visit."""

        if page not in self.PAGES:
            return
        self._page = page
        if page == "animation" and page in self._detached and self._on_show is not None:
            # Hosted, the workspace itself is never shown: its showEvent cannot start the read.
            self._on_show()
        self._first_visit(page)

    def _page_changed(self, index: int) -> None:
        widget = self.tabs.widget(index)
        page = next((key for key, held in self._page_widgets.items() if held is widget), "")
        if page:
            self._page = page
            self._first_visit(page)

    def _first_visit(self, page: str) -> None:
        # The first visit to Game tables reads the AI movement table, so the page is never empty.
        if page == "tables" and self.game_table_panel is not None:
            editor = getattr(self.game_table_panel, "editor", None)
            if editor is not None and not editor.loaded_table() and editor.load.isEnabled():
                self.open_table(next(iter(self.table_buttons)))

    # --- the move shown in 3D -----------------------------------------------------------

    def current_move_clip(self) -> str:
        row = self.move_table.currentRow()
        item = self.move_table.item(row, 0) if row >= 0 else None
        return str(item.data(_PATH_ROLE) or "") if item is not None else ""

    def preview_factor(self, clip: str) -> float:
        """How fast ``clip`` would play: its window factor times the whole-set factor.

        An approximation for the 3D view: the game applies a move's factor inside its speed
        windows only, and the set factor everywhere.
        """

        chart = self._chart
        kind = next((move.kind for move in chart.moves if move.clip == clip), "other") if chart else "other"
        factor = self._shown_factor(clip, kind) if kind in self.kind_spins else 1.0
        return float(factor) * float(self.set_factor_spin.value())

    def _emit_move_preview(self) -> None:
        if not hasattr(self, "move_table") or not hasattr(self, "set_factor_spin"):
            return  # still being built
        clip = self.current_move_clip()
        factor = round(self.preview_factor(clip), 4) if clip else 1.0
        chart_path = self._chart.path if self._chart is not None else ""
        key = (chart_path, clip, factor)
        if key != self._last_preview:
            self._last_preview = key
            self.move_preview_requested.emit(clip, factor)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        # The owner checks here whether the game folder changed since the sets were read.
        if self._on_show is not None:
            self._on_show()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt override
        if watched is getattr(self, "_anim_right_panel", None) and event.type() == QEvent.Type.Resize:
            cols = 1 if watched.width() < 640 else 2
            if cols != getattr(self, "_kinds_columns", 2):
                self._kinds_columns = cols
                self._apply_scope()
        elif watched is getattr(self, "_anim_page", None) and event.type() == QEvent.Type.Resize:
            # Beside each other the sets and the sliders need this much; in a narrow side panel
            # the sets go above, so no slider lies over its label.
            needed = 160 + int(getattr(self, "_wide_factor_label_width", 148)) + 300
            wanted = Qt.Orientation.Vertical if watched.width() < needed else Qt.Orientation.Horizontal
            splitter = self._anim_splitter
            if splitter.orientation() != wanted:
                splitter.setOrientation(wanted)
                splitter.setSizes([200, 680])
        return super().eventFilter(watched, event)

    # --- loading ------------------------------------------------------------------------

    def _build_loading_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("speedLoadingPage")
        column = QVBoxLayout(page)
        column.setSpacing(12)
        column.addStretch(1)
        self.loading_title = QLabel("Reading the game's action charts…")
        self.loading_title.setObjectName("EmptyStateTitle")
        self.loading_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_title.setWordWrap(True)
        column.addWidget(self.loading_title)
        self.loading_bar = QProgressBar()
        self.loading_bar.setObjectName("speedLoadingBar")
        self.loading_bar.setRange(0, 0)
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedWidth(320)
        self.loading_bar.setMaximumHeight(10)
        column.addWidget(self.loading_bar, 0, Qt.AlignmentFlag.AlignHCenter)
        self.loading_detail = QLabel("The first time takes a few seconds.")
        self.loading_detail.setObjectName("EmptyStateDetail")
        self.loading_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_detail.setWordWrap(True)
        column.addWidget(self.loading_detail)
        self.retry_button = QPushButton("Try Again")
        self.retry_button.setObjectName("speedRetryButton")
        self.retry_button.setVisible(False)
        self.retry_button.clicked.connect(self._retry)
        column.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(2)
        return page

    @property
    def load_failed(self) -> bool:
        return self._load_failed

    @property
    def loading(self) -> bool:
        return self.stack.currentIndex() == 0

    def show_loading(self, detail: str = "") -> None:
        """Show the loading page while the caller reads the charts on a worker."""

        self._load_failed = False
        self.loading_title.setText("Reading the game's action charts…")
        self.loading_bar.setVisible(True)
        self.retry_button.setVisible(False)
        self.loading_detail.setText(detail or "The first time takes a few seconds.")
        self.stack.setCurrentIndex(0)
        self._sync_buttons()

    def show_load_error(self, message: str) -> None:
        self._load_failed = True
        self.loading_title.setText("The action charts could not be read.")
        self.loading_bar.setVisible(False)
        self.loading_detail.setText(str(message))
        self.retry_button.setVisible(self._retry_load is not None)
        self.stack.setCurrentIndex(0)
        self._sync_buttons()

    def _retry(self) -> None:
        if self._retry_load is not None:
            self.show_loading("The first time takes a few seconds.")
            self._retry_load()

    def set_characters(self, characters: Sequence[SpeedCharacter]) -> None:
        """Fill the sets once they are read, and leave the loading page."""

        self._load_failed = False
        self._characters = tuple(characters)
        self._fill_characters()
        self.stack.setCurrentIndex(1)
        self._sync_buttons()
        pending, self._pending_set = self._pending_set, ""
        offered, self._offered_set = self._offered_set, ""
        if pending:
            if not self.select_set(pending):
                self._show_unlisted_set(pending)
            return
        if offered and self.has_set(offered) and self.select_set(offered):
            return
        if self.set_list.currentItem() is None:
            visible = [row for row in range(self.set_list.count()) if not self.set_list.item(row).isHidden()]
            weapon_tokens = (
                "twohandsword", "two-handed sword", "longsword", "dualsword", "dual swords",
                "battleaxe", "battle axe", "dagger", "bow", "spear", "fist", "sword",
            )
            utility_prefixes = ("actionpoint", "ai ", "ai_", "common ", "common_", "debug")

            def _label_path(r: int) -> tuple[str, str]:
                item = self.set_list.item(r)
                return item.text().strip().lower(), str(item.data(_PATH_ROLE) or "").lower()

            preferred = next(
                (
                    row
                    for row in visible
                    if any(tok in lbl or tok in pth for lbl, pth in (_label_path(row),) for tok in weapon_tokens)
                ),
                next(
                    (
                        row
                        for row in visible
                        if not any(lbl.startswith(pfx) for lbl, _pth in (_label_path(row),) for pfx in utility_prefixes)
                        and not any(
                            part in pth for _lbl, pth in (_label_path(row),) for part in ("/actionpoint", "/ai_", "/common")
                        )
                    ),
                    visible[0] if visible else -1,
                ),
            )
            if preferred >= 0:
                self.set_list.setCurrentRow(preferred)

    def open_set(self, path: str, *, single: bool = False) -> bool:
        """Show the animation page on ``path``; while loading, select it once the sets are read.

        False when the sets are read and none of them is ``path``.
        """

        self.show_page("animation")
        if self.loading:
            if single and path:
                self.set_scope("set")
            self._pending_set = path
            return True
        self._set_notice.hide()
        if not path:
            return True
        if not self.has_set(path):
            self._show_unlisted_set(path)
            return False
        if single:
            self.move_filter_edit.clear()
        if single and self.scope() == "listed":
            # Opening one archive chart must not queue edits to every listed set.
            self.set_scope("set")
            self.set_list.setCurrentRow(-1)
        return self.select_set(path)

    def offer_set(self, path: str) -> None:
        """Open ``path`` when the page lists it and works on one set; otherwise leave the page as it is."""

        if self.loading:
            self._offered_set = path
        elif self.scope() == "set" and self.has_set(path):
            self.select_set(path)

    def _show_unlisted_set(self, path: str) -> None:
        self._set_notice.setText(unlisted_set_message(path))
        self._set_notice.show()

    def clear_sets(self) -> None:
        """Forget the sets, the open set and the prefab results; the owner reads another game folder."""

        self._batch = False
        self._chart = None
        self._typed_factors.clear()
        self.scope_combo.setCurrentIndex(0)
        self.set_mod("", {}, reload=False)
        self.set_filter_edit.clear()
        self.move_filter_edit.clear()
        self.set_characters(())
        self.prefab_table.setRowCount(0)
        self._prefab_scalable = ()
        self._prefab_scaling = False
        self.prefab_progress.setVisible(False)
        self.prefab_status_label.setText("Choose a category and search.")
        self.show_prefab_inspector("", None)
        self._sync_buttons()

    # --- building -----------------------------------------------------------------------

    def _build_animation_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("speedAnimationPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(2, 4, 2, 2)
        outer.setSpacing(4)

        # Top command bar: Presets, Scope, Action Chart Editor, Reset
        cmd_bar = QFrame()
        cmd_bar.setObjectName("speedCommandBar")
        cmd_bar.setProperty("commandBar", True)
        cmd_layout = WrappingLayout(cmd_bar)
        cmd_layout.setSpacing(4)
        cmd_layout.setContentsMargins(6, 4, 6, 4)
        self.start_combo = QComboBox()
        self.start_combo.setObjectName("speedStartCombo")
        self.start_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.start_combo.setMinimumContentsLength(12)
        self.start_combo.setToolTip("Starting points put factors into the sliders and leave the others as they are; "
                                    "the numbers are not tested in game. A speed mod you made shows that mod's "
                                    "factors, so you can change them and export again.")
        self.start_combo.activated.connect(self._start_chosen)
        self._fill_start_combo()
        self.scope_label = QLabel("Apply to:")
        self.scope_combo = QComboBox()
        self.scope_combo.setObjectName("speedScopeCombo")
        self.scope_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.scope_combo.setMinimumContentsLength(10)
        self.scope_combo.setToolTip("All listed sets: every set shown in the list on the left gets these factors "
                                    "in one mod. Narrow the list with Search sets first.")
        self.scope_combo.addItem("This set", "set")
        self.scope_combo.addItem("All listed sets", "listed")
        self.scope_combo.setEnabled(self._export_sets is not None)
        self.scope_combo.currentIndexChanged.connect(lambda _index: self._scope_changed())
        self.open_chart_button = QPushButton("Open in Action Chart Editor")
        self.open_chart_button.setObjectName("speedOpenChartButton")
        self.open_chart_button.setToolTip("Edit this set's clips, timing and events by hand.")
        self.open_chart_button.clicked.connect(self._open_in_editor)
        self.reset_button = QPushButton("Reset to 1x")
        self.reset_button.setObjectName("speedResetButton")
        self.reset_button.clicked.connect(self.reset_factors)

        cmd_layout.addWidget(self.start_combo)
        cmd_layout.addWidget(self.scope_label)
        cmd_layout.addWidget(self.scope_combo)
        cmd_layout.addWidget(self.open_chart_button)
        cmd_layout.addWidget(self.reset_button)
        outer.addWidget(cmd_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter, 1)

        left = QFrame()
        left.setObjectName("speedSetCard")
        left.setProperty("surfaceCard", True)
        left.setToolTip("A set is one action chart: the moves of one weapon or stance.")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 8, 8)
        left_layout.setSpacing(6)
        self.character_combo = QComboBox()
        self.character_combo.setObjectName("speedCharacterCombo")
        self.character_combo.setToolTip("Character")
        self.character_combo.currentIndexChanged.connect(lambda _index: self._fill_sets())
        left_layout.addWidget(self.character_combo)
        self.set_filter_edit = QLineEdit()
        self.set_filter_edit.setObjectName("speedSetFilterEdit")
        self.set_filter_edit.setPlaceholderText("Search sets...")
        self.set_filter_edit.setClearButtonEnabled(True)
        self._set_filter_timer = self._connect_debounced_line_edit(
            self.set_filter_edit, self._filter_sets
        )
        left_layout.addWidget(self.set_filter_edit)
        self.set_list = QListWidget()
        self.set_list.setObjectName("speedSetList")
        self.set_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.set_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.set_list.currentItemChanged.connect(lambda _current, _previous: self._open_selected_set())
        left_layout.addWidget(self.set_list, 1)
        self._empty_set_list = _hint("No set is listed.")
        left_layout.addWidget(self._empty_set_list)
        self.mod_label = _hint("")
        self.mod_label.setObjectName("speedModLabel")
        self.mod_label.setVisible(False)
        left_layout.addWidget(self.mod_label)
        left.setMinimumWidth(160)
        splitter.addWidget(left)

        right = QWidget()
        right.setMinimumWidth(260)
        self._anim_right_panel = right
        self._kinds_columns = 2
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(6)

        heading_box = QWidget()
        heading = QVBoxLayout(heading_box)
        heading.setContentsMargins(2, 0, 2, 0)
        heading.setSpacing(2)
        self._set_notice = _hint("")
        self._set_notice.setTextFormat(Qt.TextFormat.PlainText)
        self._set_notice.hide()
        heading.addWidget(self._set_notice)
        self.set_title_label = QLabel("Choose a set.")
        self.set_title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.set_title_label.setObjectName("speedSetTitleLabel")
        self.set_title_label.setProperty("pageTitle", True)
        self.set_title_label.setWordWrap(True)
        self.set_title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        heading.addWidget(self.set_title_label)
        self.set_path_label = _hint("")
        self.set_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        heading.addWidget(self.set_path_label)
        right_layout.addWidget(heading_box)

        self.served_label = QLabel()
        self.served_label.setObjectName("speedServedByLabel")
        set_tone(self.served_label, "warning")
        self.served_label.setWordWrap(True)
        self.served_label.setContentsMargins(2, 0, 2, 0)
        self.served_label.setVisible(False)
        right_layout.addWidget(self.served_label)

        factors = QFrame()
        factors.setObjectName("speedFactorsCard")
        factors.setProperty("surfaceCard", True)
        factors.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        factors.setToolTip("A kind's factor applies to every move of that kind; a move's own factor wins over it.")
        self._factors_card = factors
        factors_layout = QVBoxLayout(factors)
        factors_layout.setContentsMargins(6, 4, 6, 4)
        factors_layout.setSpacing(4)

        # Highlighted Whole set multiplier row
        whole_row_frame = QFrame()
        whole_row_frame.setObjectName("speedWholeSetRow")
        whole_row_frame.setProperty("highlightRow", True)
        whole_row_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        whole_col = QVBoxLayout(whole_row_frame)
        whole_col.setContentsMargins(6, 4, 6, 4)
        whole_col.setSpacing(2)
        whole_row = QHBoxLayout()
        whole_row.setContentsMargins(0, 0, 0, 0)
        whole_row.setSpacing(6)
        whole = QLabel("Whole set:")
        whole.setToolTip("ActionSpeedRate: scales every move in this set.")
        whole.setProperty("pageTitle", True)
        whole_row.addWidget(whole)
        self.set_factor_spin = _spin("speedSetFactorSpin")
        self.set_factor_spin.setToolTip("ActionSpeedRate: scales every move in this set.")
        self.set_factor_spin.valueChanged.connect(lambda _value: self._changed())
        self.set_factor_slider = _factor_slider(self.set_factor_spin)
        whole_row.addWidget(self.set_factor_slider, 1)
        whole_row.addWidget(self.set_factor_spin)
        whole_col.addLayout(whole_row)
        self.whole_note_label = _hint("Speeds up or slows down every move of this set.")
        self.whole_note_label.setWordWrap(True)
        whole_col.addWidget(self.whole_note_label)
        factors_layout.addWidget(whole_row_frame)

        # Category subheader + Show unused toggle
        kind_bar = QHBoxLayout()
        kind_bar.setContentsMargins(2, 0, 2, 0)
        kind_header = _hint("Each kind of move")
        kind_header.setWordWrap(False)
        kind_bar.addWidget(kind_header)
        kind_bar.addStretch(1)
        self.show_unused_kinds_checkbox = QCheckBox("Show unused")
        self.show_unused_kinds_checkbox.setObjectName("speedShowUnusedKindsCheck")
        self.show_unused_kinds_checkbox.setChecked(False)
        self.show_unused_kinds_checkbox.toggled.connect(lambda _checked: self._apply_scope())
        kind_bar.addWidget(self.show_unused_kinds_checkbox)
        factors_layout.addLayout(kind_bar)

        # Two-column grid of per-kind widgets inside its own container so dynamic
        # row count changes (1..8 visible categories) recalculate height cleanly.
        self._kinds_container = QWidget(factors)
        self._kinds_container.setObjectName("speedKindsContainer")
        self._kinds_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        kinds_grid = QGridLayout(self._kinds_container)
        kinds_grid.setContentsMargins(0, 0, 0, 0)
        kinds_grid.setHorizontalSpacing(18)
        kinds_grid.setVerticalSpacing(6)
        self._kinds_grid = kinds_grid
        self.kind_spins: dict[str, QDoubleSpinBox] = {}
        self.kind_labels: dict[str, QLabel] = {}
        self.kind_sliders: dict[str, QSlider] = {}
        self.kind_net_labels: dict[str, QLabel] = {}
        self.kind_rows: dict[str, QWidget] = {}
        for number, (kind, label) in enumerate(KIND_LABELS.items()):
            row_widget = QWidget(self._kinds_container)
            row_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            text = QLabel(label + ":", row_widget)
            text.setMinimumWidth(148)
            spin = _spin(f"speedKindFactor_{kind}")
            spin.valueChanged.connect(lambda _value: self._on_kind_slider_or_spin_changed())
            slider = _factor_slider(spin)
            slider.sliderReleased.connect(self._flush_kind_changed)
            net_label = _hint("")
            net_label.setObjectName(f"speedKindNet_{kind}")
            net_label.setWordWrap(False)
            net_label.setFixedWidth(68)
            net_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(text)
            row_layout.addWidget(slider, 1)
            row_layout.addWidget(spin)
            row_layout.addWidget(net_label)
            self.kind_spins[kind] = spin
            self.kind_sliders[kind] = slider
            self.kind_labels[kind] = text
            self.kind_net_labels[kind] = net_label
            self.kind_rows[kind] = row_widget
            kinds_grid.addWidget(row_widget, number // 2, number % 2)
        kinds_grid.setColumnStretch(0, 1)
        kinds_grid.setColumnStretch(1, 1)
        factors_layout.addWidget(self._kinds_container)

        # Moves named row in its own fixed-height two-column grid matching
        # _kinds_grid so it never collides with categories above and its slider
        # aligns with Column 1.
        named_row_widget = QWidget(factors)
        named_row_widget.setObjectName("speedNamedRow")
        named_row_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        named_grid = QGridLayout(named_row_widget)
        self._named_grid = named_grid
        named_grid.setContentsMargins(0, 4, 0, 0)
        named_grid.setHorizontalSpacing(18)
        named_grid.setVerticalSpacing(6)
        named_grid.setColumnStretch(0, 1)
        named_grid.setColumnStretch(1, 1)
        named_tip = ("Type parts of move names, separated by commas. Every move whose name contains one of them "
                     "gets this factor. A move's own factor wins, then this, then its kind. Moves without speed "
                     "windows do not change.")
        named_left = QWidget(named_row_widget)
        self._named_left = named_left
        named_left_layout = QHBoxLayout(named_left)
        named_left_layout.setContentsMargins(0, 0, 0, 0)
        named_left_layout.setSpacing(6)
        self.named_label = QLabel(NAMED_LABEL + ":", named_left)
        self.named_label.setObjectName("speedNamedLabel")
        self.named_label.setToolTip(named_tip)
        self.named_label.setMinimumWidth(148)
        named_left_layout.addWidget(self.named_label)
        self.named_edit = QLineEdit(named_left)
        self.named_edit.setObjectName("speedNamedEdit")
        self.named_edit.setPlaceholderText("part of a move name, such as finish, takedown")
        self.named_edit.setClearButtonEnabled(True)
        self.named_edit.setToolTip(named_tip)
        self._named_edit_timer = self._connect_debounced_line_edit(
            self.named_edit, self._kind_changed
        )
        named_left_layout.addWidget(self.named_edit, 1)
        named_grid.addWidget(named_left, 0, 0)

        # The factor gets a label of its own, so it does not read as a slider without a name;
        # it stays greyed until a name is typed, since only then does it change anything.
        named_right = QWidget(named_row_widget)
        self._named_right = named_right
        named_right_layout = QHBoxLayout(named_right)
        named_right_layout.setContentsMargins(0, 0, 0, 0)
        named_right_layout.setSpacing(6)
        self.named_factor_label = QLabel("Factor for these moves:", named_right)
        self.named_factor_label.setObjectName("speedNamedFactorLabel")
        self.named_factor_label.setMinimumWidth(148)
        self.named_factor_label.setToolTip(named_tip)
        named_right_layout.addWidget(self.named_factor_label)
        self.named_spin = _spin("speedNamedFactorSpin")
        self.named_spin.setToolTip(named_tip)
        self.named_spin.valueChanged.connect(lambda _value: self._on_kind_slider_or_spin_changed())
        self.named_slider = _factor_slider(self.named_spin)
        self.named_slider.sliderReleased.connect(self._flush_kind_changed)
        self.named_slider.setToolTip(named_tip)
        named_right_layout.addWidget(self.named_slider, 1)
        named_right_layout.addWidget(self.named_spin)
        self.named_net_label = _hint("")
        self.named_net_label.setObjectName("speedNamedNet")
        self.named_net_label.setWordWrap(False)
        self.named_net_label.setFixedWidth(68)
        self.named_net_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        named_right_layout.addWidget(self.named_net_label)
        named_grid.addWidget(named_right, 0, 1)
        self._enable_named_factor(False)
        factor_labels = (*self.kind_labels.values(), self.named_label, self.named_factor_label)
        factor_label_width = max(148, *(label.sizeHint().width() for label in factor_labels))
        self._wide_factor_label_width = factor_label_width
        for label in factor_labels:
            label.setMinimumWidth(factor_label_width)
        for net in self.kind_net_labels.values():
            net.setFixedWidth(68)
        factors_layout.addWidget(named_row_widget)
        right_layout.addWidget(factors)

        moves = QFrame()
        moves.setObjectName("speedMovesCard")
        moves.setProperty("surfaceCard", True)
        moves_layout = QVBoxLayout(moves)
        moves_layout.setContentsMargins(8, 8, 8, 8)
        moves_layout.setSpacing(6)
        self.move_filter_edit = QLineEdit()
        self.move_filter_edit.setObjectName("speedMoveFilterEdit")
        self.move_filter_edit.setPlaceholderText("Filter moves...")
        self.move_filter_edit.setClearButtonEnabled(True)
        self._move_filter_timer = self._connect_debounced_line_edit(
            self.move_filter_edit, self._filter_moves
        )
        moves_layout.addWidget(self.move_filter_edit)
        self.move_table = _MoveTable()
        self.move_table.setObjectName("speedMoveTable")
        self.move_table.setProperty("_cdmwKeepFixedColumns", True)
        self.move_table.setHorizontalHeaderLabels(list(_MOVE_COLUMNS))
        header = self.move_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(_MOVE_COLUMNS) - 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        # Keep the factor box at one fixed usable width on the right edge.
        header.setSectionResizeMode(len(_MOVE_COLUMNS) - 1, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(len(_MOVE_COLUMNS) - 1, 96)
        header.setStretchLastSection(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.move_table.verticalHeader().setVisible(False)
        self.move_table.verticalHeader().setDefaultSectionSize(32)
        self.move_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.move_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.move_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.move_table.setWordWrap(False)
        moves_layout.addWidget(self.move_table, 1)
        right_layout.addWidget(moves, 1)

        # Docked Bottom Impact & Export Bar
        footer = QFrame()
        footer.setObjectName("speedExportFooter")
        footer.setProperty("footerBar", True)
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(8, 8, 8, 8)
        footer_layout.setSpacing(6)

        footer_link_row = QHBoxLayout()
        footer_link_row.setSpacing(6)
        self.linked_checkbox = QCheckBox("Also change linked charts")
        self.linked_checkbox.setObjectName("speedLinkedCheckbox")
        self.linked_checkbox.setToolTip("Also change these moves in the charts that include this set's clips.")
        self.linked_checkbox.toggled.connect(lambda _checked: self._changed())
        footer_link_row.addWidget(self.linked_checkbox)
        self.linked_label = _hint("")
        self.linked_label.setObjectName("speedLinkedLabel")
        self.linked_label.setWordWrap(True)
        footer_link_row.addWidget(self.linked_label, 1)
        footer_layout.addLayout(footer_link_row)

        footer_row = QHBoxLayout()
        footer_row.setSpacing(6)
        self.impact_summary_label = _hint("No speed values changed")
        self.impact_summary_label.setObjectName("speedImpactSummaryLabel")
        self.impact_summary_label.setWordWrap(True)
        footer_row.addWidget(self.impact_summary_label, 1)

        self.review_toggle_button = QToolButton()
        self.review_toggle_button.setObjectName("speedReviewToggleButton")
        self.review_toggle_button.setText("Details ▾")
        self.review_toggle_button.setCheckable(True)
        self.review_toggle_button.setChecked(False)
        footer_row.addWidget(self.review_toggle_button)

        self.export_button = QPushButton("Export DMM Mod...")
        self.export_button.setObjectName("speedExportButton")
        self.export_button.setProperty("primaryAction", True)
        self.export_button.clicked.connect(self._export_clicked)
        footer_row.addWidget(self.export_button)
        footer_layout.addLayout(footer_row)

        self.review_text = QPlainTextEdit()
        self.review_text.setObjectName("speedReviewText")
        self.review_text.setReadOnly(True)
        self.review_text.setMaximumHeight(90)
        self.review_text.setVisible(False)
        self.review_toggle_button.toggled.connect(self.review_text.setVisible)
        footer_layout.addWidget(self.review_text)

        right_layout.addWidget(footer)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([200, 680])
        self._anim_splitter = splitter
        self._anim_page = page
        right.installEventFilter(self)
        page.installEventFilter(self)
        return page

    def _build_prefab_page(self, categories: Sequence[tuple[str, str]]) -> QWidget:
        page = QWidget()
        page.setObjectName("speedPrefabPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.setSpacing(6)

        # Top Command Bar
        cmd = QFrame()
        cmd.setObjectName("speedPrefabCommandBar")
        cmd.setProperty("commandBar", True)
        cmd_row = QHBoxLayout(cmd)
        cmd_row.setContentsMargins(8, 6, 8, 6)
        cmd_row.setSpacing(6)
        self.prefab_category_combo = QComboBox()
        self.prefab_category_combo.setObjectName("speedPrefabCategoryCombo")
        self.prefab_category_combo.setToolTip("Category")
        self.prefab_category_combo.addItem("All categories", "")
        for key, label in categories:
            self.prefab_category_combo.addItem(label, key)
        cmd_row.addWidget(self.prefab_category_combo)

        self.prefab_search_button = QPushButton("Search")
        self.prefab_search_button.setObjectName("speedPrefabSearchButton")
        self.prefab_search_button.setToolTip("The first search reads every prefab and takes a few minutes; "
                                             "later searches are quick.")
        self.prefab_search_button.clicked.connect(self._search_prefabs)
        cmd_row.addWidget(self.prefab_search_button)

        self.prefab_editable_only_checkbox = QCheckBox("Editable only")
        self.prefab_editable_only_checkbox.setObjectName("speedPrefabEditableOnlyCheck")
        self.prefab_editable_only_checkbox.setChecked(True)
        self.prefab_editable_only_checkbox.toggled.connect(lambda _checked: self._apply_prefab_filter())
        cmd_row.addWidget(self.prefab_editable_only_checkbox)

        cmd_row.addStretch(1)
        cmd_row.addWidget(QLabel("Scale listed by"))
        self.prefab_batch_spin = _spin("speedPrefabBatchFactorSpin")
        self.prefab_batch_spin.setRange(MIN_SCALE, MAX_SCALE)
        self.prefab_batch_spin.setFixedWidth(84)
        self.prefab_batch_spin.setToolTip("2x doubles every speed value, 0.5x halves it.")
        self.prefab_batch_spin.valueChanged.connect(lambda _value: self._sync_buttons())
        cmd_row.addWidget(self.prefab_batch_spin)
        self.prefab_batch_button = QPushButton("Scale Listed Prefabs…")
        self.prefab_batch_button.setObjectName("speedPrefabBatchButton")
        self.prefab_batch_button.clicked.connect(self._scale_prefabs_clicked)
        cmd_row.addWidget(self.prefab_batch_button)
        outer.addWidget(cmd)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(2, 0, 2, 0)
        status_row.setSpacing(6)
        self.prefab_status_label = _hint("Choose a category and search.")
        self.prefab_status_label.setObjectName("speedPrefabStatusLabel")
        status_row.addWidget(self.prefab_status_label, 1)
        self.prefab_progress = QProgressBar()
        self.prefab_progress.setObjectName("speedPrefabProgress")
        self.prefab_progress.setTextVisible(False)
        self.prefab_progress.setMaximumHeight(8)
        self.prefab_progress.setFixedWidth(220)
        self.prefab_progress.setVisible(False)
        status_row.addWidget(self.prefab_progress)
        outer.addLayout(status_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter, 1)

        left = QFrame()
        left.setObjectName("speedPrefabsCard")
        left.setProperty("surfaceCard", True)
        left.setToolTip("Speeds of scene cameras, spinning and wind-driven objects and clouds. Not the player's "
                        "moves, and not effects. Prefab speed edits have not been tested in game.")
        layout = QVBoxLayout(left)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.prefab_search_edit = QLineEdit()
        self.prefab_search_edit.setObjectName("speedPrefabTextFilter")
        self.prefab_search_edit.setClearButtonEnabled(True)
        self.prefab_search_edit.setPlaceholderText("Filter listed prefabs by path or category...")
        self.prefab_search_edit.textChanged.connect(lambda _text: self._prefab_filter_timer.start())
        self.prefab_search_edit.returnPressed.connect(self._apply_prefab_filter)
        layout.addWidget(self.prefab_search_edit)
        self.prefab_table = QTableWidget(0, 3)
        self.prefab_table.setObjectName("speedPrefabTable")
        self.prefab_table.setHorizontalHeaderLabels(["Prefab", "Category", "Speed values"])
        header = self.prefab_table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.prefab_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.prefab_table.verticalHeader().setVisible(False)
        self.prefab_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.prefab_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.prefab_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.prefab_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.prefab_table.setWordWrap(False)
        self.prefab_table.itemSelectionChanged.connect(self._prefab_selected)
        layout.addWidget(self.prefab_table, 1)
        left.setMinimumWidth(320)
        splitter.addWidget(left)

        self.prefab_host = QStackedWidget()
        self.prefab_host.setObjectName("speedPrefabInspectorHost")
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch(1)
        title = QLabel("No prefab selected")
        title.setObjectName("EmptyStateTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(title)
        self.prefab_empty_detail = QLabel("Search, then pick a prefab to see and scale its speed values here.")
        self.prefab_empty_detail.setObjectName("EmptyStateDetail")
        self.prefab_empty_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.prefab_empty_detail.setWordWrap(True)
        empty_layout.addWidget(self.prefab_empty_detail)
        empty_layout.addStretch(2)
        self.prefab_host.addWidget(empty)
        inspector_box = QFrame()
        inspector_box.setObjectName("speedPrefabInspectorBox")
        inspector_box.setProperty("surfaceCard", True)
        inspector_layout = QVBoxLayout(inspector_box)
        inspector_layout.setContentsMargins(8, 8, 8, 8)
        inspector_layout.addWidget(self.prefab_host)
        splitter.addWidget(inspector_box)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([460, 700])
        return page

    def _build_table_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("speedTablePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)

        choose_bar = QFrame()
        choose_bar.setObjectName("speedTableCommandBar")
        choose_bar.setProperty("commandBar", True)
        choose = QHBoxLayout(choose_bar)
        choose.setContentsMargins(8, 6, 8, 6)
        choose.setSpacing(6)
        self.table_buttons: dict[str, QPushButton] = {}
        for table, label, detail in (
                ("aimovespeedinfo", "AI movement speeds", "Move, minimum and turn speed of each AI speed row."),
                ("gimmickinfo", "Pushed objects", "How fast objects move when pushed.")):
            button = QPushButton(label)
            button.setObjectName(f"speedTableButton_{table}")
            button.setCheckable(True)
            button.setToolTip(detail + " Units are not known, and these edits have not been tested in game.")
            button.setEnabled(self._open_game_table is not None)
            button.clicked.connect(lambda _checked=False, name=table: self.open_table(name))
            choose.addWidget(button)
            self.table_buttons[table] = button
        choose.addStretch(1)
        layout.addWidget(choose_bar)
        editor = getattr(self.game_table_panel, "editor", None)
        if editor is not None and hasattr(editor, "intro"):
            editor.intro.setVisible(False)
        if self.game_table_panel is not None:
            layout.addWidget(self.game_table_panel, 1)
        else:
            layout.addWidget(_hint("Game tables open in Edit Game Table Values, which writes a DMM mod."))
            layout.addStretch(1)
        return page

    def open_table(self, table: str) -> None:
        """Choose ``table`` on the Game tables page and read it in place."""

        for name, button in self.table_buttons.items():
            button.setChecked(name == table)
        if self._open_game_table is not None:
            self._open_game_table(table)

    # --- sets ---------------------------------------------------------------------------

    def _fill_characters(self) -> None:
        self.character_combo.blockSignals(True)
        self.character_combo.clear()
        for character in self._characters:
            self.character_combo.addItem(character.name, character.name)
        self.character_combo.blockSignals(False)
        self._fill_sets()

    def _current_character(self) -> Optional[SpeedCharacter]:
        index = self.character_combo.currentIndex()
        return self._characters[index] if 0 <= index < len(self._characters) else None

    def _fill_sets(self) -> None:
        self._clear_chart()
        self.set_list.blockSignals(True)
        self.set_list.clear()
        character = self._current_character()
        for item in (character.sets if character else ()):
            row = QListWidgetItem(item.label)
            row.setData(_PATH_ROLE, item.path)
            self.set_list.addItem(row)
        self.set_list.blockSignals(False)
        self._mark_mod_sets()
        self._filter_sets()

    def _mark_mod_sets(self) -> None:
        """The sets the open mod holds are bold, with what the mod does to them in the tooltip."""

        for number in range(self.set_list.count()):
            item = self.set_list.item(number)
            path = str(item.data(_PATH_ROLE))
            line = self._mod_charts.get(path.lower())
            font = QFont(self.set_list.font())
            font.setBold(line is not None)
            item.setFont(font)
            item.setToolTip(path if line is None else f"{path}\nIn the mod {self._mod_title}: {line}")

    def _filter_sets(self) -> None:
        text = self.set_filter_edit.text().strip().lower()
        for number in range(self.set_list.count()):
            item = self.set_list.item(number)
            shown = not text or text in item.text().lower() or text in str(item.data(_PATH_ROLE)).lower()
            item.setHidden(not shown)
        self._refresh_scope_text()

    def listed_sets(self) -> tuple[str, ...]:
        """The paths of the sets the list shows now: what "All listed sets" stands for."""

        timer = getattr(self, "_set_filter_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            self._filter_sets()
        return tuple(str(self.set_list.item(number).data(_PATH_ROLE)) for number in range(self.set_list.count())
                     if not self.set_list.item(number).isHidden())

    def scope(self) -> str:
        """"listed" while the factors go to every listed set, else "set"."""

        return "listed" if self._export_sets is not None and self.scope_combo.currentData() == "listed" else "set"

    def set_scope(self, scope: str) -> bool:
        position = self.scope_combo.findData(scope)
        if position < 0 or (scope == "listed" and self._export_sets is None):
            return False
        self.scope_combo.setCurrentIndex(position)
        return True

    def _refresh_scope_text(self) -> None:
        if not hasattr(self, "scope_combo"):
            return
        character = self._current_character()
        count = len(self.listed_sets())
        self._empty_set_list.setVisible(count == 0)
        self.scope_combo.setItemText(1, f"All {count} listed sets of {character.name}" if character
                                     else "All listed sets")
        if self.scope() == "listed":
            self._changed()

    def _scope_changed(self) -> None:
        listed = self.scope() == "listed"
        self._typed_for_list = True
        self._filling = True
        try:
            if listed:
                self.set_factor_spin.setValue(1.0)
                self.linked_checkbox.setChecked(False)
                # Per-move factors belong to the set they were typed on; carried into many sets they would
                # change every listed set that plays one of those clips, out of sight.
                self._move_factors = {}
                self._fill_moves()
            else:
                self.linked_checkbox.setChecked(any(inside for _path, inside in self._linked))
        finally:
            self._filling = False
        self._apply_scope()
        self._changed()

    def _apply_scope(self) -> None:
        """Which controls the scope leaves usable: no whole-set factor on many sets, every kind for them."""

        listed = self.scope() == "listed"
        show_unused = self.show_unused_kinds_checkbox.isChecked()
        self.set_factor_spin.setEnabled(not listed)
        self.set_factor_slider.setEnabled(not listed)
        self.whole_note_label.setText("Works on one set at a time." if listed
                                      else "Speeds up or slows down every move of this set.")
        kinds = {kind for kind, _label, _count in self._chart.kinds()} if self._chart is not None else set()
        cols = 1 if getattr(self, "_kinds_columns", 2) == 1 else 2
        label_w = int(getattr(self, "_wide_factor_label_width", 148))
        for label in (*self.kind_labels.values(), self.named_label, self.named_factor_label):
            label.setMinimumWidth(label_w)
        while self._kinds_grid.count():
            self._kinds_grid.takeAt(0)
        self._kinds_grid.setColumnStretch(0, 1)
        self._kinds_grid.setColumnStretch(1, 1 if cols == 2 else 0)
        visible_slot = 0
        for kind, spin in self.kind_spins.items():
            usable = listed or kind in kinds
            for widget in (spin, self.kind_sliders[kind], self.kind_labels[kind]):
                widget.setEnabled(usable)
            visible = listed or show_unused or self._chart is None or kind in kinds
            row_widget = self.kind_rows[kind]
            row_widget.setVisible(visible)
            if visible:
                self._kinds_grid.addWidget(row_widget, visible_slot // cols, visible_slot % cols)
                visible_slot += 1
        named_grid = getattr(self, "_named_grid", None)
        named_left = getattr(self, "_named_left", None)
        named_right = getattr(self, "_named_right", None)
        if named_grid is not None and named_left is not None and named_right is not None:
            while named_grid.count():
                named_grid.takeAt(0)
            named_grid.setColumnStretch(0, 1)
            named_grid.setColumnStretch(1, 1 if cols == 2 else 0)
            named_grid.addWidget(named_left, 0, 0)
            named_grid.addWidget(named_right, 1 if cols == 1 else 0, 0 if cols == 1 else 1)
        self._kinds_container.setVisible(visible_slot > 0)
        self._kinds_grid.invalidate()
        self._kinds_container.updateGeometry()
        if self._factors_card.layout() is not None:
            self._factors_card.layout().invalidate()
        self._factors_card.updateGeometry()
        self.linked_checkbox.setEnabled(not listed and any(inside for _, inside in self._linked))
        self._refresh_net_labels()

    def _refresh_net_labels(self) -> None:
        whole = 1.0 if self.scope() == "listed" else float(self.set_factor_spin.value())
        for kind, label in self.kind_net_labels.items():
            net = whole * float(self.kind_spins[kind].value())
            label.setText(f"Net {net:g}x" if abs(net - 1.0) > 1e-4 else "")
        if self._named():
            named_net = whole * float(self.named_spin.value())
            self.named_net_label.setText(f"Net {named_net:g}x" if abs(named_net - 1.0) > 1e-4 else "")
        else:
            self.named_net_label.setText("")

    @property
    def pending_set(self) -> str:
        """The set to open once the sets are read (see open_set)."""

        return self._pending_set

    def has_set(self, path: str) -> bool:
        wanted = _set_key(path)
        return any(_set_key(item.path) == wanted for character in self._characters for item in character.sets)

    def select_set(self, path: str) -> bool:
        """Select a set by chart path in any character; False when none has it."""

        wanted = _set_key(path)
        # A shared chart can belong to several characters. Keep the current one when possible.
        current = self.character_combo.currentIndex()
        for number in sorted(range(len(self._characters)), key=lambda index: index != current):
            if any(_set_key(item.path) == wanted for item in self._characters[number].sets):
                self.character_combo.setCurrentIndex(number)
                if self.set_filter_edit.text():
                    self.set_filter_edit.clear()
                timer = getattr(self, "_set_filter_timer", None)
                if timer is not None and timer.isActive():
                    timer.stop()
                self._filter_sets()
                for row in range(self.set_list.count()):
                    if _set_key(self.set_list.item(row).data(_PATH_ROLE)) == wanted:
                        self._set_notice.hide()
                        if self.set_list.currentRow() == row and self._chart is None:
                            self._open_selected_set()  # retry a previously unreadable chart
                        else:
                            self.set_list.setCurrentRow(row)
                        return True
        return False

    def _clear_chart(self, message: str = "Choose a set.") -> None:
        """A previous set's moves, factors and review never belong to an empty or failed selection."""

        self._set_notice.hide()
        self._chart = None
        self._linked = ()
        self._move_factors.clear()
        self.set_title_label.setText(message)
        self.set_path_label.clear()
        self.served_label.hide()
        self.linked_label.clear()
        self.linked_label.setToolTip("")
        self.linked_checkbox.setChecked(False)
        for kind, label in self.kind_labels.items():
            label.setText(KIND_LABELS[kind] + ":")
        if self.scope() == "set":
            self.reset_factors()
        else:
            self._fill_moves()
            self._refresh_named_label()
        self._apply_scope()
        self.refresh_review()
        self._sync_buttons()

    def _keep_typed_factors(self) -> None:
        """Remember what was typed for the open set and not added yet, before another set replaces it."""

        chart = self._chart
        if chart is None or self._typed_for_list:
            return
        queued = self._queued_set(chart.path) if self._queued_set and not chart.mod else None
        factors = self.factors()
        if factors != (queued.factors if queued else chart.factors):
            self._typed_factors[_set_key(chart.path)] = (factors, self.linked_checkbox.isChecked())

    def _open_selected_set(self, *, keep_typed: bool = True) -> None:
        if keep_typed:
            self._keep_typed_factors()
        item = self.set_list.currentItem()
        if item is None:
            self._clear_chart()
            return
        path = str(item.data(_PATH_ROLE))
        try:
            chart = self._load_set(path)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._clear_chart(f"Could not read {path}: {exc}")
            return
        linked: tuple[tuple[str, bool], ...] = ()
        if self._linked_of is not None:
            try:
                linked = tuple(self._linked_of(chart.path))
            except Exception:  # noqa: BLE001 - linked charts are a hint, never a blocker
                linked = ()
        self.show_chart(chart, linked)
        typed = self._typed_factors.pop(_set_key(chart.path), None) if self.scope() == "set" else None
        if typed is not None:
            self.apply_factors(*typed)

    def show_chart(self, chart: SpeedChart, linked: Sequence[tuple[str, bool]] = ()) -> None:
        self._set_notice.hide()
        self._chart = chart
        self._linked = tuple(linked)
        self._filling = True
        try:
            listed = self.scope() == "listed"
            self._typed_for_list = listed
            queued = self._queued_set(chart.path) if self._queued_set and not listed and not chart.mod else None
            factors = queued.factors if queued else chart.factors
            self.set_title_label.setText(chart.label)
            if chart.mod:
                self.set_path_label.setText(f"{chart.path} · whole set rate {chart.rate:g} · factors from the mod {chart.mod}")
            else:
                self.set_path_label.setText(f"{chart.path} · whole set rate {chart.rate:g}")
            self.served_label.setText(
                f"The mounted DMM mod {chart.served_by} already serves this chart. A mod exported here competes "
                "with it in DMM's load order." if chart.served_by else "")
            self.served_label.setVisible(bool(chart.served_by))
            counts = {kind: count for kind, _label, count in chart.kinds()}
            for kind in self.kind_spins:
                self.kind_labels[kind].setText(f"{KIND_LABELS[kind]} ({counts.get(kind, 0)}):")
            if not listed:
                self.set_factor_spin.setValue(float(factors.set))
                for kind, spin in self.kind_spins.items():
                    spin.setValue(float(factors.kinds.get(kind, 1.0)))
                self.named_edit.setText(", ".join(factors.named))
                self.named_spin.setValue(float(factors.named_factor))
                self._move_factors = {clip.lower(): float(value) for clip, value in factors.moves.items()}
            else:
                # A move factor typed on the set shown before stays only for the moves this set shows too;
                # the rest would go to every listed set with no row left to show or reset it.
                shown = {move.clip.lower() for move in chart.moves}
                self._move_factors = {clip: value for clip, value in self._move_factors.items() if clip in shown}
            self._fill_moves()
            self._refresh_named_label()
            included = [path for path, inside in self._linked if inside]
            others = [path for path, inside in self._linked if not inside]
            self.linked_checkbox.setChecked(bool(included) and not listed and (not queued or bool(queued.linked)))
            self._apply_scope()
            if self._linked:
                if included:
                    self.linked_label.setText(f"{len(self._linked)} other chart(s) play some of these clips, "
                                              f"{len(included)} included by this set.")
                else:
                    self.linked_label.setText(f"{len(self._linked)} other chart(s) play some of these clips.")
                self.linked_label.setToolTip(
                    "A move can play from another chart, so a change here alone can show nothing in game.\n\n"
                    + "\n".join([f"{path} (included by this set)" for path in included] + others[:20]
                                 + ([f"and {len(others) - 20} more"] if len(others) > 20 else [])))
            else:
                self.linked_label.setText("")
                self.linked_label.setToolTip("")
        finally:
            self._filling = False
        self._changed()

    def _fill_moves(self) -> None:
        chart = self._chart
        self.move_table.setUpdatesEnabled(False)
        try:
            self.move_table.setRowCount(0)
            if chart is None:
                return
            self.move_table.setRowCount(len(chart.moves))
            for row, move in enumerate(chart.moves):
                name = QTableWidgetItem(move.label)
                name.setToolTip(move.clip)
                name.setData(_PATH_ROLE, move.clip)
                name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.move_table.setItem(row, 0, name)
                for column, text in ((1, KIND_LABELS[move.kind]), (2, f"{move.seconds:g}"), (3, str(move.windows))):
                    cell = QTableWidgetItem(text)
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.move_table.setItem(row, column, cell)
                spin = _spin(f"speedMoveFactor_{row}", self._shown_factor(move.clip, move.kind))
                spin.setProperty("inCell", True)
                spin.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                spin.lineEdit().setTextMargins(2, 0, 0, 2)
                spin.setMinimumWidth(0)
                spin.setMaximumWidth(16777215)
                spin.setToolTip("Type a factor for this move.")
                spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                spin.installEventFilter(self._wheel_guard)
                spin.setEnabled(move.windows > 0)
                spin.valueChanged.connect(lambda value, clip=move.clip: self._move_changed(clip, value))
                self.move_table.setCellWidget(row, 4, spin)
            self._filter_moves()
        finally:
            self.move_table.setUpdatesEnabled(True)
            self.move_table.fit_columns()

    def _named(self) -> tuple[str, ...]:
        return named_texts(self.named_edit.text().split(","))

    def _base_factor(self, clip: str, kind: str) -> float:
        """What a move gets without a factor of its own: Moves named when its name matches, else its kind's."""

        texts = self._named()
        if texts and named_match(clip, texts):
            return float(self.named_spin.value())
        return float(self.kind_spins[kind].value())

    def _shown_factor(self, clip: str, kind: str) -> float:
        return self._move_factors.get(clip.lower(), self._base_factor(clip, kind))

    def _enable_named_factor(self, enabled: bool) -> None:
        for widget in (self.named_factor_label, self.named_slider, self.named_spin):
            widget.setEnabled(enabled)

    def _refresh_named_label(self) -> None:
        texts = self._named()
        self._enable_named_factor(bool(texts))
        if texts and self._chart is not None:
            count = sum(1 for move in self._chart.moves if named_match(move.clip, texts))
            self.named_label.setText(f"{NAMED_LABEL} ({count}):")
        else:
            self.named_label.setText(NAMED_LABEL + ":")

    def _filter_moves(self) -> None:
        text = self.move_filter_edit.text().strip().lower()
        for row in range(self.move_table.rowCount()):
            item = self.move_table.item(row, 0)
            kind = self.move_table.item(row, 1)
            shown = not text or text in str(item.data(_PATH_ROLE)).lower() or text in kind.text().lower()
            self.move_table.setRowHidden(row, not shown)

    # --- factors ------------------------------------------------------------------------

    def _move_changed(self, clip: str, value: float) -> None:
        if self._filling or self._chart is None:
            return
        kind = next((move.kind for move in self._chart.moves if move.clip == clip), "other")
        if abs(float(value) - self._base_factor(clip, kind)) < 1e-6:
            self._move_factors.pop(clip.lower(), None)
        else:
            self._move_factors[clip.lower()] = float(value)
        self._changed()

    def _connect_debounced_line_edit(
        self,
        edit: QLineEdit,
        callback: Callable[[], None],
        *,
        interval_ms: int = 150,
    ) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(interval_ms)
        timer.timeout.connect(callback)
        interactive = [False]

        def on_edited(_text: str) -> None:
            interactive[0] = True
            timer.start()

        def on_changed(_text: str) -> None:
            if interactive[0]:
                interactive[0] = False
                return
            timer.stop()
            callback()

        def flush() -> None:
            if timer.isActive():
                timer.stop()
                callback()

        edit.textEdited.connect(on_edited)
        edit.textChanged.connect(on_changed)
        edit.returnPressed.connect(flush)
        return timer

    def _on_kind_slider_or_spin_changed(self) -> None:
        if self._filling:
            return
        timer = getattr(self, "_kind_change_timer", None)
        if timer is None:
            timer = self._kind_change_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(33)
            timer.timeout.connect(self._kind_changed)
        dragging = any(slider.isSliderDown() for slider in self.kind_sliders.values()) or (
            getattr(self, "named_slider", None) is not None and self.named_slider.isSliderDown()
        )
        if dragging:
            if not timer.isActive():
                timer.start()
            return
        timer.stop()
        self._kind_changed()

    def _flush_kind_changed(self) -> None:
        timer = getattr(self, "_kind_change_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            self._kind_changed()

    def _kind_changed(self) -> None:
        """A kind's or the Moves named factor (or its texts) changed: the moves show what they now get."""

        if self._filling:
            return
        timer = getattr(self, "_kind_change_timer", None)
        if timer is not None:
            timer.stop()
        self._refresh_named_label()
        self._refresh_net_labels()
        if self._chart is None:
            self._changed()
            return
        self._filling = True
        try:
            for row, move in enumerate(self._chart.moves):
                spin = self.move_table.cellWidget(row, 4)
                if spin is not None:
                    spin.setValue(self._shown_factor(move.clip, move.kind))
        finally:
            self._filling = False
        self._changed()

    def factors(self) -> SpeedFactors:
        """What the page asks for: move factors only where they differ from their kind's."""

        self._flush_kind_changed()
        named_timer = getattr(self, "_named_edit_timer", None)
        if named_timer is not None and named_timer.isActive():
            named_timer.stop()
            self._kind_changed()
        clips = {move.clip.lower(): move.clip for move in (self._chart.moves if self._chart else ())}
        kinds = {kind: round(float(spin.value()), 2) for kind, spin in self.kind_spins.items()
                 if abs(spin.value() - 1.0) > 1e-6}
        moves = {clips.get(key, key): round(value, 2) for key, value in self._move_factors.items()}
        return SpeedFactors(round(float(self.set_factor_spin.value()), 2), kinds, moves,
                            self._named(), round(float(self.named_spin.value()), 2))

    def linked_paths(self) -> tuple[str, ...]:
        if not self.linked_checkbox.isChecked():
            return ()
        return tuple(path for path, inside in self._linked if inside)

    def reset_factors(self) -> None:
        self.apply_factors(SpeedFactors())

    def apply_factors(self, factors: SpeedFactors, linked: Optional[bool] = None) -> None:
        """Put ``factors`` into the controls as if they were typed; ``linked`` sets the linked charts box."""

        self._filling = True
        try:
            self.set_factor_spin.setValue(1.0 if self.scope() == "listed" else float(factors.set))
            for kind, spin in self.kind_spins.items():
                spin.setValue(float(factors.kinds.get(kind, 1.0)))
            self.named_edit.setText(", ".join(factors.named))
            self.named_spin.setValue(float(factors.named_factor))
            self._move_factors = {clip.lower(): float(value) for clip, value in factors.moves.items()}
            self._fill_moves()
            self._refresh_named_label()
            self._refresh_net_labels()
            if linked is not None and self.linked_checkbox.isEnabled():
                self.linked_checkbox.setChecked(bool(linked))
        finally:
            self._filling = False
        self._changed()

    def apply_preset(self, key: str) -> None:
        """Put a starting point's factors into the controls; the factors it does not name stay."""

        preset = speed_preset(key)
        now = self.factors()
        named = (preset.named, preset.named_factor) if preset.named else (now.named, now.named_factor)
        self.apply_factors(SpeedFactors(now.set, {**now.kinds, **preset.kinds}, now.moves, *named))

    # --- starting points and the open mod -------------------------------------------------

    def _fill_start_combo(self) -> None:
        combo = self.start_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Start from…", "")
        for preset in SPEED_PRESETS:
            combo.addItem(preset.label, f"preset:{preset.key}")
        if self._open_mod is not None:
            combo.insertSeparator(combo.count())
            combo.addItem("A speed mod you made…", "open_mod")
            if self._mod_title and self._close_mod is not None:
                combo.addItem(f"Close the mod {self._mod_title}", "close_mod")
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _start_chosen(self, index: int) -> None:
        choice = str(self.start_combo.itemData(index) or "")
        self.start_combo.setCurrentIndex(0)
        self.choose_start(choice)

    def choose_start(self, choice: str) -> bool:
        """Act as the Start from list does: "preset:<key>", "open_mod" or "close_mod"."""

        if choice.startswith("preset:"):
            self.apply_preset(choice.partition(":")[2])
        elif choice == "open_mod" and self._open_mod is not None:
            self._open_mod(None)
        elif choice == "close_mod" and self._close_mod is not None and self._mod_title:
            self._close_mod()
        else:
            return False
        return True

    def open_mod(self, summary: object) -> bool:
        """Show a speed mod the caller already read (a SpeedModSummary); False without an owner for it."""

        if self._open_mod is None:
            return False
        self._open_mod(summary)
        return True

    def set_mod(self, title: str, charts: Mapping[str, str], *, folder: str = "", derived: bool = False,
                reload: bool = True) -> None:
        """Show which speed mod is open (an empty title closes it) and mark the sets it holds."""

        self._mod_title = str(title or "")
        self._mod_folder = str(folder or "") if self._mod_title else ""
        self._mod_charts = {str(path).lower(): str(line) for path, line in charts.items()} if self._mod_title else {}
        if self._mod_title:
            text = f"Mod: {self._mod_title}, {len(self._mod_charts)} chart(s)"
            if derived:
                text += ". Some factors are worked out from the chart values and may be rounded."
            self.mod_label.setText(text)
        self.mod_label.setVisible(bool(self._mod_title))
        self._fill_start_combo()
        self._mark_mod_sets()
        # Whether all listed sets can go back to 1x depends on the sets this mod holds.
        self._sync_buttons()
        if reload and self.set_list.currentItem() is not None:
            # The mod's own factors are what the page shows now.
            self._typed_factors.clear()
            self._open_selected_set(keep_typed=False)

    def move_clips(self) -> tuple[str, ...]:
        return tuple(move.clip for move in (self._chart.moves if self._chart else ()))

    def _changed(self) -> None:
        if self._filling:
            return
        self._review_error = ""
        self._refresh_net_labels()
        self._sync_buttons()
        self._review_timer.start()
        self._emit_move_preview()

    def refresh_review(self) -> None:
        self._review_timer.stop()
        self._flush_kind_changed()
        for attr, flush in (("_named_edit_timer", self._kind_changed), ("_set_filter_timer", self._filter_sets)):
            timer = getattr(self, attr, None)
            if timer is not None and timer.isActive():
                timer.stop()
                flush()
        if self._batch:
            return
        self._review_error = ""
        if self._chart is None:
            self.review_text.setPlainText("")
            self.impact_summary_label.setText("No speed values changed")
            self.last_plans = ()
            return
        listed = self.scope() == "listed"
        head = ""
        if listed:
            character = self._current_character()
            head = (f"These factors go to all {len(self.listed_sets())} listed sets of "
                    f"{character.name if character else ''}. The other sets are checked when you export.\n")
        try:
            self.last_plans = tuple(self._plan(self._chart.path, self.factors(), self.linked_paths()))
            self.review_text.setPlainText(head + plan_summary(self.last_plans))
            total_changed = sum(plan.changed_values for plan in self.last_plans if not plan.empty)
            if total_changed > 0:
                self.impact_summary_label.setText(f"{total_changed:,} value(s) change")
            else:
                self.impact_summary_label.setText("No speed values changed")
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.last_plans = ()
            self._review_error = f"These factors cannot be applied: {exc}"
            self.review_text.setPlainText(self._review_error)
            self.impact_summary_label.setText("Factors cannot be applied")
        self._sync_buttons()

    def show_batch_progress(self, done: int, total: int, path: str = "") -> None:
        """How far the owner's check of the listed sets got; the Review shows it until end_batch."""

        self._batch = True
        msg = (f"Checking set {min(int(done) + 1, int(total))} of {int(total)}…"
               if total > 0 else "Checking the listed sets…")
        self.review_text.setPlainText(msg)
        self.impact_summary_label.setText(msg)
        self._sync_buttons()

    def end_batch(self) -> None:
        """The check or the export of the listed sets ended: the Review shows the open set again."""

        self._batch = False
        self.refresh_review()

    @property
    def has_changes(self) -> bool:
        return self._chart is not None and not self.factors().is_identity

    def refresh_queue_state(self) -> None:
        """Re-evaluate button states after draft changes outside this workspace."""

        self._sync_buttons()

    def _sync_buttons(self) -> None:
        chart_open = self._chart is not None
        self._factors_card.setEnabled(chart_open)
        if self.scope() == "listed":
            listed_sets = self.listed_sets()
            listed = bool(listed_sets)
            # All at 1x still exports while the open mod or draft holds a listed set: that takes them out of it.
            in_queued = self._is_queued is not None and any(self._is_queued(path) for path in listed_sets)
            in_mod = in_queued or (
                bool(self._mod_title) and any(path.lower() in self._mod_charts for path in listed_sets)
            )
            self.export_button.setEnabled(listed and chart_open and (self.has_changes or in_mod) and not self._batch)
            self.export_button.setToolTip("" if self.export_button.isEnabled()
                                          else "The listed sets are being checked." if self._batch
                                          else "No set is listed." if not listed
                                          else "Set a factor other than 1x first.")
        else:
            in_queued = self._is_queued is not None and bool(self._chart and self._is_queued(self._chart.path))
            self.export_button.setEnabled(
                chart_open and self._export is not None and not self._batch
                and (self.has_changes or bool(self._chart and self._chart.mod) or in_queued)
            )
            self.export_button.setToolTip("" if self.export_button.isEnabled()
                                          else "Set a factor other than 1x first.")
        if self._review_error:
            self.export_button.setEnabled(False)
            self.export_button.setToolTip(self._review_error)
        self.reset_button.setEnabled(chart_open)
        self.open_chart_button.setEnabled(chart_open and self._open_chart is not None)
        if hasattr(self, "prefab_search_button"):
            ready = (self._prefab_search is not None and not self.loading and not self._prefab_searching
                     and not self._prefab_scaling)
            self.prefab_search_button.setEnabled(ready)
            self.prefab_search_button.setToolTip(
                self.loading_detail.text() if self.load_failed
                else "Waiting for the game's file index." if self.loading
                else "The first search reads every prefab and takes a few minutes; later searches are quick.")
            idle = not self._prefab_searching and not self._prefab_scaling
            changes = abs(self.prefab_batch_spin.value() - 1.0) > 1e-9
            self.prefab_batch_button.setEnabled(self._scale_prefabs is not None and idle and changes
                                                and bool(self._prefab_scalable))
            self.prefab_batch_button.setToolTip(
                "The listed prefabs are being read." if self._prefab_scaling
                else "No listed prefab holds a speed value that can be scaled." if not self._prefab_scalable
                else "Set a factor other than 1x first." if not changes
                else "Scales every speed value of the listed prefabs that is fully read and saves them as one "
                     "item package. Prefab speed edits have not been tested in game.")

    def _export_clicked(self) -> None:
        # A click can beat the review timer, especially after editing a named filter.
        self.refresh_review()
        if self._review_error:
            self.review_toggle_button.setChecked(True)
        if not self.export_button.isEnabled():
            return
        if self.scope() == "listed":
            paths = self.listed_sets()
            if paths and self._export_sets is not None:
                self._export_sets(paths, self.factors())
        elif self._chart is not None and self._export is not None:
            self._export(self._chart.path, self.factors(), self.linked_paths())

    def _open_in_editor(self) -> None:
        if self._chart is not None and self._open_chart is not None:
            self._open_chart(self._chart.path)

    # --- prefabs ------------------------------------------------------------------------

    def prefab_category(self) -> str:
        return str(self.prefab_category_combo.currentData() or "")

    def search_prefabs(self, category: Optional[str] = None) -> bool:
        """Press Search, on ``category`` when one is given; False when Search cannot be pressed now."""

        if category is not None:
            position = self.prefab_category_combo.findData(category)
            if position < 0:
                return False
            self.prefab_category_combo.setCurrentIndex(position)
        if not self.prefab_search_button.isEnabled():
            return False
        self.prefab_search_button.click()
        return True

    def _search_prefabs(self) -> None:
        if self._prefab_search is None:
            return
        self._prefab_searching = True
        self._prefab_listed_category = self.prefab_category()
        self.prefab_status_label.setText("Searching the game's prefabs…")
        self.prefab_progress.setRange(0, 0)
        self.prefab_progress.setVisible(True)
        self._sync_buttons()
        self._prefab_search(self.prefab_category())

    def show_prefab_progress(self, done: int, total: int, detail: str = "") -> None:
        """How far the caller's search worker got; ``total`` 0 keeps the bar moving without a count."""

        if total > 0:
            self.prefab_progress.setRange(0, int(total))
            self.prefab_progress.setValue(min(int(done), int(total)))
            self.prefab_status_label.setText(detail or f"{done:,} of {total:,} prefabs read…")
        elif detail:
            self.prefab_status_label.setText(detail)
        self.prefab_progress.setVisible(True)

    def _apply_prefab_filter(self) -> None:
        self._prefab_filter_timer.stop()
        editable_only = self.prefab_editable_only_checkbox.isChecked()
        needle = self.prefab_search_edit.text().strip().casefold()
        self.prefab_table.setUpdatesEnabled(False)
        try:
            for row in range(self.prefab_table.rowCount()):
                item = self.prefab_table.item(row, 0)
                scalable = item.data(_SCALABLE_ROLE)
                hide = editable_only and scalable is False
                if not hide and needle:
                    full = str(item.data(_PATH_ROLE) or "").casefold()
                    cat_item = self.prefab_table.item(row, 1)
                    val_item = self.prefab_table.item(row, 2)
                    hay = (
                        item.text().casefold(),
                        full,
                        cat_item.text().casefold() if cat_item is not None else "",
                        val_item.text().casefold() if val_item is not None else "",
                    )
                    hide = not any(needle in part for part in hay)
                self.prefab_table.setRowHidden(row, hide)
        finally:
            self.prefab_table.setUpdatesEnabled(True)

    def show_prefab_results(self, rows: Sequence[Mapping[str, object]], *, note: str = "") -> None:
        """Rows with path, category label and what was reached; called by the caller's search worker."""

        self._prefab_searching = False
        self._prefab_scaling = False
        self.prefab_progress.setVisible(False)
        self.prefab_table.setUpdatesEnabled(False)
        try:
            self.prefab_table.setRowCount(len(rows))
            scalable: list[str] = []
            counted = 0
            for number, row in enumerate(rows):
                full = str(row.get("path", ""))
                path = QTableWidgetItem(full.rsplit("/", 1)[-1])
                path.setData(_PATH_ROLE, full)
                path.setToolTip(full)
                self.prefab_table.setItem(number, 0, path)
                category = QTableWidgetItem(str(row.get("category_label", row.get("category", ""))))
                self.prefab_table.setItem(number, 1, category)
                if "values" not in row:
                    path.setData(_SCALABLE_ROLE, None)
                    members = [str(m) for m in row.get("members", ())]
                    cell = QTableWidgetItem(", ".join(_short_member(m) for m in members))
                    cell.setToolTip("\n".join(members))
                    self.prefab_table.setItem(number, 2, cell)
                    continue
                counted += 1
                count, state = int(row.get("values") or 0), str(row.get("state") or "")
                labels = [str(label) for label in row.get("labels", ())]
                is_scalable = bool(count and not state)
                path.setData(_SCALABLE_ROLE, is_scalable)
                if is_scalable:
                    scalable.append(full)
                    cell = QTableWidgetItem(f"{count}: {', '.join(labels)}")
                    cell.setToolTip("\n".join(labels))
                else:
                    cell = QTableWidgetItem(state or "none reached")
                    cell.setToolTip(f"Cannot be scaled: {state}." if state
                                    else "The prefab names a speed type and holds no value of it.")
                    for item in (path, category, cell):
                        item.setForeground(Qt.GlobalColor.gray)
                self.prefab_table.setItem(number, 2, cell)
        finally:
            self.prefab_table.setUpdatesEnabled(True)
        self._prefab_scalable = tuple(scalable)
        if note:
            self.prefab_status_label.setText(note)
        elif not counted:
            self.prefab_status_label.setText(f"{len(rows):,} prefab(s) found.")
        elif counted == len(scalable):
            self.prefab_status_label.setText(f"{len(scalable):,} prefab(s) hold speed values.")
        else:
            self.prefab_status_label.setText(f"{len(scalable):,} prefab(s) hold speed values; "
                                             f"{counted - len(scalable):,} hold none that can be scaled.")
        self._apply_prefab_filter()
        self._fit_prefab_columns()
        self._select_prefab_row(self._prefab_path)
        self._sync_buttons()

    def scalable_prefabs(self) -> tuple[str, ...]:
        """The listed prefabs that hold a speed value that can be scaled."""

        return self._prefab_scalable

    def scale_listed_prefabs(self, factor: Optional[float] = None) -> bool:
        """Press Scale Listed Prefabs, with ``factor`` when one is given; False when it cannot be pressed."""

        if factor is not None:
            if not MIN_SCALE <= float(factor) <= MAX_SCALE:
                return False
            self.prefab_batch_spin.setValue(float(factor))
        if not self.prefab_batch_button.isEnabled():
            return False
        self.prefab_batch_button.click()
        return True

    def _scale_prefabs_clicked(self) -> None:
        if self._scale_prefabs is None or not self._prefab_scalable:
            return
        self._scale_prefabs(self._prefab_scalable, float(self.prefab_batch_spin.value()), self._prefab_listed_category)

    def begin_prefab_scaling(self) -> None:
        """The caller's worker reads the listed prefabs: the bar moves and the buttons wait."""

        if not self._prefab_scaling:
            self._prefab_note = self.prefab_status_label.text()
        self._prefab_scaling = True
        self.prefab_progress.setRange(0, 0)
        self.prefab_progress.setVisible(True)
        self.prefab_status_label.setText("Reading the listed prefabs…")
        self._sync_buttons()

    def end_prefab_scaling(self) -> None:
        if self._prefab_scaling:
            self._prefab_scaling = False
            self.prefab_progress.setVisible(False)
            self.prefab_status_label.setText(self._prefab_note)
        self._sync_buttons()

    def _fit_prefab_columns(self) -> None:
        """Keep prefab columns user-resizable while showing full content."""

        fit_resizable_columns(self.prefab_table)

    def _select_prefab_row(self, path: str) -> None:
        """Mark ``path``'s row without opening it again; no row when it is not listed."""

        table = self.prefab_table
        table.blockSignals(True)
        try:
            table.clearSelection()
            for row in range(table.rowCount()):
                if path and str(table.item(row, 0).data(_PATH_ROLE)) == path:
                    table.selectRow(row)
                    table.scrollToItem(table.item(row, 0), QAbstractItemView.ScrollHint.EnsureVisible)
                    break
        finally:
            table.blockSignals(False)

    def selected_prefab(self) -> str:
        rows = self.prefab_table.selectionModel().selectedRows() if self.prefab_table.selectionModel() else []
        if not rows:
            return ""
        item = self.prefab_table.item(rows[0].row(), 0)
        return str(item.data(_PATH_ROLE)) if item is not None else ""

    def _prefab_selected(self) -> None:
        self._dispatch_prefab_selection()

    def _dispatch_prefab_selection(self) -> None:
        self._prefab_select_timer.stop()
        path = self.selected_prefab()
        if path and path != self._prefab_path and self._open_prefab is not None:
            self.open_prefab(path)

    def open_prefab(self, path: str, *, discard: Optional[bool] = None) -> bool:
        """Open ``path`` beside the list; False when the open prefab's unsaved changes are kept."""

        if self._open_prefab is None:
            return False
        leave = self._may_leave_prefab() if discard is None else (discard or not self.prefab_has_unsaved_changes())
        if not leave:
            self._select_prefab_row(self._prefab_path)
            return False
        self._open_prefab(path)
        self._select_prefab_row(self._prefab_path)
        return True

    def prefab_has_unsaved_changes(self) -> bool:
        check = getattr(self.prefab_inspector, "has_unsaved_changes", None)
        return bool(check()) if callable(check) else False

    def _may_leave_prefab(self) -> bool:
        if not self.prefab_has_unsaved_changes():
            return True
        return bool(self._confirm_discard(self._prefab_path.rsplit("/", 1)[-1]))

    def _ask_discard(self, name: str) -> bool:
        answer = QMessageBox.question(self, TOOL_TITLE, f"Discard the unsaved changes to {name}?")
        return answer == QMessageBox.StandardButton.Yes

    def show_prefab_inspector(self, path: str, inspector: Optional[QWidget], *, note: str = "") -> None:
        """Show ``inspector`` beside the list for ``path``; None shows ``note`` instead."""

        old = self.prefab_inspector
        self.prefab_inspector = inspector
        self._prefab_path = path if inspector is not None else ""
        if inspector is not None:
            self.prefab_host.addWidget(inspector)
            self.prefab_host.setCurrentWidget(inspector)
        else:
            self.prefab_empty_detail.setText(note or "Search, then pick a prefab to see and scale its speed values here.")
            self.prefab_host.setCurrentIndex(0)
        if old is not None and old is not inspector:
            self.prefab_host.removeWidget(old)
            old.deleteLater()

    def state(self) -> dict[str, object]:
        """What the tab shows, for the speed.workspace tool."""

        chart = self._chart
        editor = getattr(self.game_table_panel, "editor", None)
        return {
            "page": self.current_page(),
            "loading": self.loading and not self.load_failed,
            "load_error": self.loading_detail.text() if self.load_failed else "",
            "waiting_for_set": self._pending_set,
            "characters": [character.name for character in self._characters],
            "set": chart.path if chart is not None else "",
            "set_label": chart.label if chart is not None else "",
            "factors": self.factors().to_data() if chart is not None else None,
            "show_unused_kinds": self.show_unused_kinds_checkbox.isChecked(),
            "kinds_shown": [kind for kind, row in self.kind_rows.items() if not row.isHidden()],
            "linked": list(self.linked_paths()),
            "scope": self.scope(),
            "scope_sets": list(self.listed_sets()) if self.scope() == "listed" else [],
            "set_filter": self.set_filter_edit.text(),
            "presets": [{"key": preset.key, "label": preset.label} for preset in SPEED_PRESETS],
            "mod_title": self._mod_title,
            "mod_folder": self._mod_folder,
            "mod_charts": sorted(self._mod_charts),
            "checking_sets": self._batch,
            "can_export": self.export_button.isEnabled(),
            "review": self.review_text.toPlainText(),
            "prefab_category": self.prefab_category(),
            "prefab_searching": self._prefab_searching,
            "prefab_values": len(self._prefab_scalable),
            "prefab_scaling": self._prefab_scaling,
            "prefab_factor": float(self.prefab_batch_spin.value()),
            "prefab_status": self.prefab_status_label.text(),
            "prefabs": [str(self.prefab_table.item(row, 0).data(_PATH_ROLE))
                        for row in range(self.prefab_table.rowCount())],
            "prefab_categories": [str(self.prefab_category_combo.itemData(position) or "")
                                  for position in range(self.prefab_category_combo.count())],
            "prefab_open": self._prefab_path,
            "prefab_unsaved_changes": self.prefab_has_unsaved_changes(),
            "table": editor.current_table() if editor is not None else "",
            "table_loaded": editor.loaded_table() if editor is not None else "",
            "table_loading": bool(editor is not None and not editor.load.isEnabled()),
            "table_message": editor.message.text() if editor is not None else "",
            "table_changes": len(editor.edits()) if editor is not None else 0,
        }


def _short_member(member: str) -> str:
    """`CloudDensityVolumeComponent._cloudDriftSpeed` reads as `CloudDensityVolume.cloudDriftSpeed`."""

    owner, _, field = member.partition(".")
    owner = owner.removesuffix("Component")
    return f"{owner}.{field.lstrip('_')}" if field else owner


__all__ = ["SpeedPrefabsWorkspace", "TOOL_TITLE", "plan_summary", "unlisted_set_message"]
