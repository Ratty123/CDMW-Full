"""Bottom status strip that reuses the shell's existing status widgets."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from cdmw.ui.shell.compact.activity import CompactStatusSnapshot
from cdmw.ui.shell.compact.icons import compact_line_icon
from cdmw.ui.shell.compact.registry import compact_tool_label


class _ElidingStatusLabel(QLabel):
    """Retain the full status for translation/copy callers and its tooltip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self._full_text = ""
        super().__init__(parent)

    def text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self.setToolTip(self._full_text)
        self._render_text()

    def _render_text(self) -> None:
        super().setText(self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, self.contentsRect().width()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render_text()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._render_text()


class CompactBottomStatusStrip(QFrame):
    drawer_requested = Signal(bool)
    errors_requested = Signal()

    def __init__(
        self,
        ready_label: QLabel,
        progress_bar: QProgressBar,
        cache_label: QLabel,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CompactBottomStatusStrip")
        self.setFrameShape(QFrame.NoFrame)
        self.setMinimumHeight(30)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._active_tool_key = ""
        self._snapshots: dict[str, CompactStatusSnapshot] = {}
        self._messages: dict[str, tuple[str, str]] = {}
        self._tool_status_hosts: dict[str, QWidget] = {}
        self._loading_tools: set[str] = set()
        self._spinner_frame = 0
        self._spinner_pixmaps: list[QPixmap] = []
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(100)
        self._spinner_timer.timeout.connect(self._advance_spinner)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(8)
        self.ready_label = ready_label
        self.progress_bar = progress_bar
        self.cache_label = cache_label
        ready_label.setMinimumWidth(72)
        ready_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        ready_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        progress_bar.setFixedSize(76, 10)
        # Qt style-sheet heights describe the content box; the themed 1 px border
        # brings this to the intended 10 px outer height.
        progress_bar.setStyleSheet(
            "min-height: 8px; max-height: 8px; "
            "border: 1px solid palette(mid); border-radius: 3px;"
        )
        progress_bar.setTextVisible(False)
        cache_label.setObjectName("CompactCacheStatusLabel")
        cache_label.setMinimumWidth(110)
        cache_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        cache_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        layout.addWidget(ready_label)
        layout.addWidget(progress_bar)
        layout.addWidget(cache_label)

        self.background_loading_widget = QWidget(self)
        self.background_loading_widget.setObjectName("CompactBackgroundLoadingIndicator")
        loading_layout = QHBoxLayout(self.background_loading_widget)
        loading_layout.setContentsMargins(0, 0, 0, 0)
        loading_layout.setSpacing(4)
        self.background_loading_spinner = QLabel(self.background_loading_widget)
        self.background_loading_spinner.setFixedSize(14, 14)
        self.background_loading_spinner.setAlignment(Qt.AlignCenter)
        self.background_loading_label = QLabel(self.background_loading_widget)
        self.background_loading_label.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.background_loading_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        loading_layout.addWidget(self.background_loading_spinner)
        loading_layout.addWidget(self.background_loading_label)
        self.background_loading_widget.hide()
        layout.addWidget(self.background_loading_widget)
        self._rebuild_spinner_pixmaps()

        layout.addStretch(1)

        self.snapshot_label = _ElidingStatusLabel()
        self.snapshot_label.setObjectName("CompactStatusSnapshotLabel")
        self.snapshot_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.snapshot_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.snapshot_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.snapshot_label, stretch=1)
        self.errors_button = QPushButton("Errors (0)")
        self.errors_button.setObjectName("CompactErrorsToggle")
        self.errors_button.setFlat(True)
        self.errors_button.setFixedHeight(24)
        self.errors_button.setIcon(compact_line_icon("alert", self.palette()))
        self.errors_button.setToolTip("View captured error reports, recent steps, and copyable diagnostics.")
        self.errors_button.clicked.connect(self.errors_requested.emit)
        self.errors_button.hide()
        layout.addWidget(self.errors_button)
        self.activity_button = QPushButton("Activity")
        self.activity_button.setObjectName("CompactActivityToggle")
        self.activity_button.setCheckable(True)
        self.activity_button.setFlat(True)
        self.activity_button.setMinimumHeight(24)
        self.activity_button.setIcon(compact_line_icon("activity", self.palette()))
        self.activity_button.setToolTip("Show or hide session Activity and the current tool's log.")
        self.activity_button.toggled.connect(self.drawer_requested.emit)
        layout.addWidget(self.activity_button)

    def add_status_widget(self, widget: QWidget) -> None:
        """A shell chip (Live Link) beside the Activity button; the strip takes it from the menu corner."""

        layout = self.layout()
        layout.insertWidget(layout.indexOf(self.activity_button), widget)

    def set_active_tool(self, tool_key: str) -> None:
        self._active_tool_key = str(tool_key or "")
        self._refresh_tool_status_hosts()
        self._refresh_text()

    def tool_status_host(self, tool_key: str) -> QWidget:
        """Mount a tool's existing progress controls beside the cache status."""
        if tool_key not in self._tool_status_hosts:
            host = QWidget(self)
            host.setMaximumWidth(460)
            host.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            row = QHBoxLayout(host)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(0)
            self._tool_status_hosts[tool_key] = host
            insert_at = self.layout().indexOf(self.background_loading_widget) + 1
            self.layout().insertWidget(insert_at, host, stretch=1)
            host.installEventFilter(self)
            host.hide()
        return self._tool_status_hosts[tool_key]

    def is_background_loading(self) -> bool:
        return bool(self._loading_tools)

    def _rebuild_spinner_pixmaps(self) -> None:
        palette = self.palette()
        self._spinner_pixmaps = [
            compact_line_icon(f"spinner_{frame}", palette).pixmap(14, 14)
            for frame in range(8)
        ]

    def _refresh_loading_indicator(self) -> None:
        if not self._loading_tools:
            self.background_loading_widget.hide()
            self.background_loading_label.setText("")
            self.background_loading_widget.setToolTip("")
            if self._spinner_timer.isActive():
                self._spinner_timer.stop()
            return
        labels = [compact_tool_label(key, key) for key in sorted(self._loading_tools)]
        if len(labels) == 1:
            text = f"Loading {labels[0]}..."
        else:
            text = f"Loading ({len(labels)})..."
        self.background_loading_label.setText(text)
        self.background_loading_widget.setToolTip("\n".join(f"Loading {label}..." for label in labels))
        if self._spinner_pixmaps:
            self.background_loading_spinner.setPixmap(self._spinner_pixmaps[self._spinner_frame])
        self.background_loading_widget.show()
        if not self._spinner_timer.isActive():
            self._spinner_timer.start()

    def set_tool_loading(self, tool_key: str, loading: bool) -> None:
        key = str(tool_key or "").strip()
        if not key:
            return
        if loading:
            self._loading_tools.add(key)
        else:
            self._loading_tools.discard(key)
        self._refresh_loading_indicator()

    def _advance_spinner(self) -> None:
        if not self._loading_tools:
            self._spinner_timer.stop()
            return
        self._spinner_frame = (self._spinner_frame + 1) % 8
        if self._spinner_pixmaps:
            self.background_loading_spinner.setPixmap(self._spinner_pixmaps[self._spinner_frame])

    def _refresh_tool_status_hosts(self) -> None:
        for key, host in self._tool_status_hosts.items():
            row = host.layout()
            has_status = any(not row.itemAt(index).widget().isHidden() for index in range(row.count()))
            host.setVisible(key == self._active_tool_key and has_status)

    def eventFilter(self, watched, event) -> bool:
        hosts = self._tool_status_hosts.values()
        if watched in hosts:
            if event.type() == QEvent.ChildAdded and event.child().isWidgetType():
                event.child().installEventFilter(self)
            elif event.type() == QEvent.LayoutRequest:
                self._refresh_tool_status_hosts()
        elif event.type() in (QEvent.ShowToParent, QEvent.HideToParent) and watched.parent() in hosts:
            # A hidden host does not receive layout requests when its child shows.
            self._refresh_tool_status_hosts()
        return super().eventFilter(watched, event)

    def set_snapshot(self, snapshot: CompactStatusSnapshot) -> None:
        if self._snapshots.get(snapshot.tool_key) == snapshot:
            return
        self._snapshots[snapshot.tool_key] = snapshot
        if snapshot.tool_key == self._active_tool_key:
            self._refresh_text()

    def set_status_message(self, tool_key: str, message: str, severity: str = "info") -> None:
        key = str(tool_key or "")
        self._messages[key] = (str(message or ""), str(severity or "info"))
        if key == self._active_tool_key:
            self._refresh_text()

    def _refresh_text(self) -> None:
        key = self._active_tool_key
        snapshot = self._snapshots.get(key)
        label = snapshot.label if snapshot is not None and snapshot.label else compact_tool_label(key, key)
        detail = snapshot.display_text() if snapshot is not None else ""
        if not detail:
            detail = self._messages.get(key, ("", "info"))[0]
        text = "  |  ".join(part for part in (label, detail) if part)
        self.snapshot_label.setText(text)
        self.snapshot_label.setToolTip(text)

    def set_error_count(self, count: int, latest_summary: str = "") -> None:
        total = max(0, int(count or 0))
        if total == 0:
            self.errors_button.hide()
            return
        self.errors_button.setText(f"Errors ({total})")
        tip = f"Latest error: {latest_summary}" if latest_summary else "View captured error reports."
        self.errors_button.setToolTip(tip)
        self.errors_button.show()

    def refresh_palette(self) -> None:
        self.activity_button.setIcon(compact_line_icon("activity", self.palette()))
        self.errors_button.setIcon(compact_line_icon("alert", self.palette()))
        self._rebuild_spinner_pixmaps()
        if self._loading_tools and self._spinner_pixmaps:
            self.background_loading_spinner.setPixmap(self._spinner_pixmaps[self._spinner_frame])


__all__ = ["CompactBottomStatusStrip"]
