"""Remember user-sized windows and split panes in the application's portable cfg.

Watch late-created widgets too: tools, dialogs and the offscreen New Item workflow
share this policy. Only splitter gestures are saved, so responsive defaults and
temporarily hidden preview panes cannot replace a user's chosen proportions.
"""

from __future__ import annotations

import json
import math
import time
import weakref

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog, QHeaderView, QSplitter, QWidget
from shiboken6 import isValid
from cdmw.ui.app_event_hub import install_app_event_filter, remove_app_event_filter
from cdmw.ui.table_coherence import mark_user_sized_columns

from cdmw.ui.widgets import request_settings_sync
from cdmw.ui.window_interaction import ensure_window_interaction_tracker

PREFIX = "ui/layout/v1"
_WINDOW_GEOMETRY_SAVE_DELAY_MS = 650
_SPLITTER_SAVE_DELAY_MS = 250


def _identity(widget: QWidget) -> str:
    return f"{type(widget).__module__}.{type(widget).__qualname__}"


def _widget_identity(widget: QWidget) -> str:
    owner = widget.parentWidget()
    path = []
    child = widget
    while owner is not None:
        # Attribute names and explicit object names survive navigation changes,
        # translation, detached windows and lazy construction order.
        attribute = next((name for name, value in vars(owner).items() if value is child), "")
        siblings = [w for w in owner.children() if type(w) is type(child)]
        name = attribute or child.objectName() or f"{type(child).__name__}_{siblings.index(child)}"
        path.insert(0, name)
        if type(owner).__module__.startswith(("cdmw.", "tools.")) or (isinstance(owner, QDialog) and owner.objectName()):
            return "/".join((_identity(owner), owner.objectName() or "root", *path))
        child, owner = owner, owner.parentWidget()
    return "/".join((_identity(child), child.objectName() or "root", *path))


def _sizes(value: object, count: int) -> list[int]:
    try:
        sizes = json.loads(str(value or "[]"))
    except (TypeError, ValueError):
        return []
    if (not isinstance(sizes, list) or len(sizes) != count
            or any(type(n) is not int or not 0 <= n <= 65535 for n in sizes)
            or not any(sizes)):
        return []
    return sizes


_FORGET_PROPERTY = "cdmwForgetSavedLayout"


def layout_policy() -> UiLayoutPersistence | None:
    app = QApplication.instance()
    policy = getattr(app, "_cdmw_layout_persistence", None)
    return policy if policy is not None and isValid(policy) else None


def remember_splitter_resize(splitter: QSplitter, sizes=None, orientation=None) -> None:
    """Native presentation gestures use setSizes(), which emits no Qt signal."""
    policy = layout_policy()
    if policy is not None:
        policy.save_splitter(splitter, sizes, orientation)


def saved_splitter_sizes(splitter: QSplitter, orientation=None) -> list[int]:
    policy = layout_policy()
    if policy is None or not policy.splitters_enabled():
        return []
    return policy.splitter_sizes(splitter, orientation)


def forget_splitter_layout(splitter: QSplitter) -> None:
    """Drop the sizes the user gave these panes, so they follow the defaults again."""

    policy = layout_policy()
    if policy is not None:
        policy.forget_splitter(splitter)
    else:  # the window is still being built: the policy drops them before it reads them
        splitter.setProperty(_FORGET_PROPERTY, True)


def pane_sizes_for_room(splitter: QSplitter, sizes: list[int]) -> list[int]:
    """Saved ``sizes`` for the room there is now: a pane that does not stretch keeps its width.

    Sizes saved in a small window would otherwise grow with it, so a list beside a view
    would take half of a large screen.
    """

    along = splitter.orientation() == Qt.Horizontal
    shown = [i for i in range(splitter.count()) if not splitter.widget(i).isHidden() and i < len(sizes)]

    def stretch(i: int) -> int:
        policy = splitter.widget(i).sizePolicy()
        return policy.horizontalStretch() if along else policy.verticalStretch()

    stretching = [i for i in shown if stretch(i) > 0]
    kept = [i for i in shown if i not in stretching]
    room = (splitter.width() if along else splitter.height()) - splitter.handleWidth() * max(0, len(shown) - 1)
    taken = sum(sizes[i] for i in kept)
    given = sum(sizes[i] for i in stretching)
    if not kept or not stretching or room <= taken or given <= 0:
        return sizes
    fitted = list(sizes)
    for i in stretching:
        fitted[i] = max(1, round((room - taken) * sizes[i] / given))
    return fitted


def restore_splitter_layout(splitter: QSplitter) -> bool:
    policy = layout_policy()
    return policy.restore_splitter(splitter) if policy is not None else False


def ensure_header_layout(header: QHeaderView) -> None:
    policy = layout_policy()
    if policy is not None:
        policy.watch_header(header)


def remember_header_resize(header: QHeaderView, column: int | None = None) -> None:
    """Save the user's column widths: all of them, or only ``column``'s."""
    policy = layout_policy()
    if policy is not None:
        policy.save_header(header, column)


def saved_header_columns(header: QHeaderView) -> frozenset[int]:
    """The columns the user gave a width of their own."""
    policy = layout_policy()
    return policy.saved_header_columns(header) if policy is not None else frozenset()


def restore_header_layout(header: QHeaderView) -> bool:
    policy = layout_policy()
    return policy.restore_header(header) if policy is not None else False


def native_dialog_layout(dialog: QDialog, rect=None) -> list[int]:
    """Rust dialog coordinates are logical client pixels, separate from Qt frames."""
    policy = layout_policy()
    if policy is None:
        return []
    key = f"{PREFIX}/native_dialogs/{_identity(dialog)}/{dialog.objectName() or 'geometry'}"
    if rect is not None:
        policy.settings.setValue(key, json.dumps(rect))
        request_settings_sync(policy.settings)
        return rect
    try:
        value = json.loads(str(policy.settings.value(key, "[]")))
    except (ValueError, TypeError):
        return []
    if (not isinstance(value, list) or len(value) != 4
            or any(type(n) is not int or abs(n) > 32768 for n in value)
            or not 120 <= value[2] <= 16000 or not 80 <= value[3] <= 16000):
        return []
    return value


class UiLayoutPersistence(QObject):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self._splitters = weakref.WeakKeyDictionary()
        self._splitter_ids: set[int] = set()
        self._windows = weakref.WeakKeyDictionary()
        self._window_ids: set[int] = set()
        self._headers = weakref.WeakKeyDictionary()
        self._pending = weakref.WeakSet()
        self._restoring = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._restore_pending)
        self._splitter_save_pending: weakref.WeakSet[QSplitter] = weakref.WeakSet()
        self._header_save_pending: weakref.WeakSet[QHeaderView] = weakref.WeakSet()
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.setInterval(_SPLITTER_SAVE_DELAY_MS)
        self._splitter_save_timer.timeout.connect(self._flush_pending_splitters_and_headers)
        self._geometry_pending = weakref.WeakKeyDictionary()
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.timeout.connect(self._save_settled_geometry)
        self._interaction = ensure_window_interaction_tracker()
        self._interaction.started.connect(self._interaction_started)
        self._interaction.finished.connect(self._interaction_finished)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.flush)

    def splitters_enabled(self) -> bool:
        value = self.settings.value("preferences/remember_splitter_sizes", True)
        return str(value).strip().lower() not in {"false", "0", "no", "off"}

    def _schedule_splitter_save(self, splitter: QSplitter) -> None:
        if self._restoring or not self.splitters_enabled():
            return
        self._splitter_save_pending.add(splitter)
        self._splitter_save_timer.start(_SPLITTER_SAVE_DELAY_MS)

    def _schedule_header_save(self, header: QHeaderView) -> None:
        if self._restoring:
            return
        self._header_save_pending.add(header)
        self._splitter_save_timer.start(_SPLITTER_SAVE_DELAY_MS)

    def _flush_pending_splitters_and_headers(self) -> None:
        self._splitter_save_timer.stop()
        splitters = tuple(self._splitter_save_pending)
        self._splitter_save_pending.clear()
        for splitter in splitters:
            if isValid(splitter):
                self.save_splitter(splitter)
        headers = tuple(self._header_save_pending)
        self._header_save_pending.clear()
        for header in headers:
            if isValid(header):
                self.save_header(header)

    def _splitter_key(self, splitter: QSplitter, orientation=None) -> str:
        if splitter not in self._splitters:
            self._splitters[splitter] = (_widget_identity(splitter), splitter.orientation())
            sid = id(splitter)
            self._splitter_ids.add(sid)
            splitter.destroyed.connect(lambda _obj=None, ident=sid: self._splitter_ids.discard(ident))
            reference = weakref.ref(splitter)

            def moved(*_args):
                widget = reference()
                if widget is not None and isValid(widget) and isValid(self):
                    self._schedule_splitter_save(widget)

            splitter.splitterMoved.connect(moved)
        identity, _orientation = self._splitters[splitter]
        direction = "horizontal" if (orientation or splitter.orientation()) == Qt.Horizontal else "vertical"
        return f"{PREFIX}/splitters/{identity}/{direction}"

    def watch_header(self, header: QHeaderView) -> None:
        if header.orientation() != Qt.Horizontal or header.property("cdmwColumnSettingsKey"):
            return  # Preserve existing table-specific settings and column order.
        if header not in self._headers:
            key = f"{PREFIX}/columns/{_widget_identity(header.parentWidget())}"
            self._headers[header] = (key, -1)
            reference = weakref.ref(header)

            def resized(*_args):
                current = reference()
                if current is not None and isValid(current) and isValid(self) and QApplication.mouseButtons() & Qt.LeftButton:
                    self._schedule_header_save(current)

            header.sectionResized.connect(resized)
        key, count = self._headers[header]
        if count == header.count():
            return
        self._headers[header] = (key, header.count())
        self.restore_header(header)

    def restore_header(self, header: QHeaderView) -> bool:
        if header not in self._headers:
            self.watch_header(header)
        entry = self._headers.get(header)
        if entry is None:
            return False
        key, _count = entry
        widths = _sizes(self.settings.value(key), header.count())
        previous = self._restoring
        self._restoring = True
        restored: list[int] = []
        try:
            for i, width in enumerate(widths):
                if width > 0 and header.sectionResizeMode(i) == QHeaderView.Interactive:
                    header.resizeSection(i, width)
                    restored.append(i)
        finally:
            self._restoring = previous
        if restored:
            # The saved widths are the user's: table coherence must keep them
            # rather than refit the columns when the view is shown.
            mark_user_sized_columns(header, restored)
        return bool(widths)

    def saved_header_columns(self, header: QHeaderView) -> frozenset[int]:
        entry = self._headers.get(header)
        if entry is None:
            return frozenset()
        widths = _sizes(self.settings.value(entry[0]), header.count())
        return frozenset(column for column, width in enumerate(widths) if width > 0)

    def save_header(self, header: QHeaderView, column: int | None = None) -> None:
        if self._restoring:
            return
        self.watch_header(header)
        if header not in self._headers:
            return
        columns = range(header.count()) if column is None else {column, *self.saved_header_columns(header)}
        widths = [header.sectionSize(i)
                  if i in columns and header.sectionResizeMode(i) == QHeaderView.Interactive else 0
                  for i in range(header.count())]
        if any(widths):
            self.settings.setValue(self._headers[header][0], json.dumps(widths))
            request_settings_sync(self.settings)

    def save_splitter(self, splitter: QSplitter, sizes=None, orientation=None) -> None:
        if self._restoring or not self.splitters_enabled():
            return
        key = self._splitter_key(splitter, orientation)
        sizes = list(sizes) if sizes is not None else splitter.sizes()
        previous = _sizes(self.settings.value(key), splitter.count())
        hidden = [splitter.widget(i).isHidden() for i in range(splitter.count())]
        # Hiding the comparison/library pane is not a resize to zero.
        for i in range(len(sizes)):
            if splitter.widget(i).isHidden() and previous:
                sizes[i] = previous[i]
        if any(sizes):
            self.settings.setValue(key, json.dumps(sizes))
            self.settings.setValue(f"{key}/hidden", json.dumps(hidden))
            request_settings_sync(self.settings)

    def splitter_sizes(self, splitter: QSplitter, orientation=None) -> list[int]:
        if splitter.property(_FORGET_PROPERTY):
            splitter.setProperty(_FORGET_PROPERTY, None)
            self.forget_splitter(splitter)
        key = self._splitter_key(splitter, orientation)
        sizes = _sizes(self.settings.value(key), splitter.count())
        if not sizes:
            return []
        try:
            hidden = json.loads(str(self.settings.value(f"{key}/hidden", "[]")))
        except (ValueError, TypeError):
            hidden = []
        if isinstance(hidden, list) and len(hidden) == len(sizes):
            current = splitter.sizes()
            for i, was_hidden in enumerate(hidden):
                if was_hidden is True and sizes[i] == 0 and not splitter.widget(i).isHidden():
                    # A never-opened context/comparison pane had no user size.
                    # Keep its opening default; zero was not a collapse gesture.
                    sizes[i] = current[i] or 100
        return sizes

    def forget_splitter(self, splitter: QSplitter) -> None:
        self._splitter_save_pending.discard(splitter)
        key = self._splitter_key(splitter)
        self.settings.remove(key)
        self.settings.remove(f"{key}/hidden")
        request_settings_sync(self.settings)

    def restore_splitter(self, splitter: QSplitter) -> bool:
        self._splitter_key(splitter)
        identity, _orientation = self._splitters[splitter]
        self._splitters[splitter] = (identity, splitter.orientation())
        sizes = self.splitter_sizes(splitter) if self.splitters_enabled() else []
        if not sizes:
            return False
        previous = self._restoring
        self._restoring = True
        try:
            splitter.setSizes(pane_sizes_for_room(splitter, sizes))
        finally:
            self._restoring = previous
        return True

    def restore_visible_splitters(self) -> None:
        for splitter in list(self._splitters):
            if isValid(splitter) and splitter.isVisible():
                self.restore_splitter(splitter)

    def watch_window(self, window: QWidget, key: str, *, restore: bool = True) -> None:
        if window in self._windows:
            return
        self._windows[window] = (key, not restore)
        wid = id(window)
        self._window_ids.add(wid)
        reference = weakref.ref(window)

        def destroyed(*_args, ident=wid):
            self._window_ids.discard(ident)
            current = reference()
            if current is not None and isValid(self):
                # The QWidget's native state may already be gone. The last
                # valid in-memory snapshot is still safe to persist.
                self._save_window_geometry(current, capture_current=False)
                self._schedule_geometry_timer()

        window.destroyed.connect(destroyed)
        if restore:
            self._schedule(window)

    def _window_key(self, window: QWidget) -> str:
        if not window.isWindow() or window.testAttribute(Qt.WA_DontShowOnScreen):
            return ""
        if window.property("cdmwSkipGeometryPersistence"):
            return ""
        if window.windowType() not in (Qt.Window, Qt.Dialog, Qt.Tool):
            return ""
        if hasattr(window, "tool_key") and hasattr(window, "owner"):
            return f"window/detached/{window.tool_key}/geometry"
        if (not type(window).__module__.startswith(("cdmw.", "tools."))
                and not (isinstance(window, QDialog) and window.objectName())):
            return ""
        if window.minimumSize() == window.maximumSize():
            return ""
        return f"{PREFIX}/windows/{_identity(window)}/{window.objectName() or 'geometry'}"

    def _schedule(self, widget: QWidget) -> None:
        self._pending.add(widget)
        if not self._timer.isActive():
            self._timer.start(0)

    def _restore_pending(self) -> None:
        pending = tuple(self._pending)
        self._pending.clear()
        # Restore windows first so child splitter proportions use final bounds.
        for widget in pending:
            if not isValid(widget) or widget not in self._windows:
                continue
            key, ready = self._windows[widget]
            if not ready:
                geometry = self.settings.value(key)
                if geometry:
                    self._restoring = True
                    try:
                        widget.restoreGeometry(geometry)
                    except (TypeError, ValueError):
                        pass  # A malformed setting must not prevent opening a tool.
                    finally:
                        self._restoring = False
                self._windows[widget] = (key, True)
        for widget in pending:
            if isValid(widget) and isinstance(widget, QSplitter):
                self.restore_splitter(widget)
            elif isValid(widget) and isinstance(widget, QHeaderView):
                self.watch_header(widget)

    def _queue_window_geometry(self, window: QWidget) -> None:
        entry = self._windows.get(window)
        if entry is None or not entry[1] or window.isMinimized():
            return
        # QSettings can sync itself from the event loop as soon as setValue()
        # runs. Keep the actual mutation out of Move/Resize, not just sync().
        # A snapshot also preserves the final normal position if the next
        # event minimizes or destroys the window before this timer expires.
        deadline = time.monotonic() + _WINDOW_GEOMETRY_SAVE_DELAY_MS / 1000
        self._geometry_pending[window] = (deadline, window.saveGeometry())
        self._schedule_geometry_timer()

    def _schedule_geometry_timer(self) -> None:
        self._geometry_timer.stop()
        deadlines = [
            deadline for window, (deadline, _geometry) in self._geometry_pending.items()
            if not self._interaction.is_active(window)
        ]
        if deadlines:
            remaining = math.ceil((min(deadlines) - time.monotonic()) * 1000)
            self._geometry_timer.start(max(1, remaining))

    def _interaction_started(self, window: QWidget) -> None:
        if window in self._geometry_pending:
            self._schedule_geometry_timer()

    def _interaction_finished(self, window: QWidget) -> None:
        if window not in self._geometry_pending or not isValid(window):
            return
        _deadline, geometry = self._geometry_pending[window]
        if not window.isMinimized():
            geometry = window.saveGeometry()
        self._geometry_pending[window] = (
            time.monotonic() + _WINDOW_GEOMETRY_SAVE_DELAY_MS / 1000, geometry,
        )
        self._schedule_geometry_timer()

    def _save_window_geometry(self, window: QWidget, *, capture_current: bool = True) -> None:
        pending = self._geometry_pending.pop(window, None)
        entry = self._windows.get(window)
        if pending is None or entry is None or not entry[1]:
            return
        geometry = pending[1]
        if capture_current and isValid(window) and not window.isMinimized():
            geometry = window.saveGeometry()
        if geometry != self.settings.value(entry[0]):
            self.settings.setValue(entry[0], geometry)
            request_settings_sync(self.settings)

    def _save_settled_geometry(self) -> None:
        now = time.monotonic()
        for window, (deadline, _geometry) in tuple(self._geometry_pending.items()):
            if deadline <= now and not self._interaction.is_active(window):
                self._save_window_geometry(window)
        self._schedule_geometry_timer()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if self._restoring:
            return False
        kind = event.type()
        wid = id(watched)
        if kind in (QEvent.Move, QEvent.WindowStateChange):
            if wid in self._window_ids and isValid(watched):
                self._queue_window_geometry(watched)
            return False
        if kind in (QEvent.Resize, QEvent.LayoutRequest):
            if wid in self._splitter_ids and isValid(watched):
                if self._splitters[watched][1] != watched.orientation():
                    self._schedule(watched)
            elif kind == QEvent.Resize and wid in self._window_ids and isValid(watched):
                self._queue_window_geometry(watched)
            return False
        if kind in (QEvent.Hide, QEvent.Close, QEvent.DeferredDelete):
            if wid in self._window_ids and isValid(watched):
                self._queue_window_geometry(watched)
                self._save_window_geometry(watched)
                self._schedule_geometry_timer()
            return False
        if kind == QEvent.Show:
            if not isinstance(watched, QWidget) or not isValid(watched):
                return False
            if isinstance(watched, QSplitter):
                self._splitter_key(watched)
                self._schedule(watched)
            elif isinstance(watched, QHeaderView):
                self._schedule(watched)
            elif wid not in self._window_ids:
                key = self._window_key(watched)
                if key:
                    self.watch_window(watched, key)
        return False

    def flush(self) -> None:
        """Persist pending geometry and splitter/header sizes before orderly shutdown."""
        self._flush_pending_splitters_and_headers()
        self._geometry_timer.stop()
        for window in tuple(self._geometry_pending):
            self._save_window_geometry(window)
        self.settings.sync()


#: Every event type UiLayoutPersistence.eventFilter acts on.
LAYOUT_PERSISTENCE_EVENT_TYPES = (
    QEvent.Show, QEvent.Resize, QEvent.LayoutRequest, QEvent.Move, QEvent.WindowStateChange,
    QEvent.Hide, QEvent.Close, QEvent.DeferredDelete,
)


def install_layout_persistence(window, settings) -> UiLayoutPersistence:
    app = QApplication.instance()
    previous = layout_policy()
    if previous is not None:
        previous.flush()
        remove_app_event_filter(app, previous)
        previous.deleteLater()
    policy = UiLayoutPersistence(settings, window)
    app._cdmw_layout_persistence = policy
    install_app_event_filter(app, policy, LAYOUT_PERSISTENCE_EVENT_TYPES)
    # The shell already restores this legacy key before its first show.
    policy.watch_window(window, "window/geometry", restore=False)
    return policy
