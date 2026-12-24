"""Compact navigation and activity controls around the shared tool stack."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from cdmw.constants import DEFAULT_UI_THEME
from cdmw.ui.display_scaling import scrollable_content
from cdmw.ui.shell.compact.activity import ActivityHistory, CompactStatusSnapshot, tool_log_adapter_for
from cdmw.ui.shell.compact.config import active_shell_theme_setting, theme_change_field
from cdmw.ui.shell.compact.drawer import CompactActivityDrawer
from cdmw.ui.shell.compact.rail import CompactWorkspaceRail
from cdmw.ui.shell.compact.registry import compact_tool_label
from cdmw.ui.shell.compact.snapshots import compact_status_snapshot_for
from cdmw.ui.shell.compact.status_strip import CompactBottomStatusStrip
from cdmw.ui.shell.navigation_visibility import NavigationVisibilityButton
from cdmw.ui.table_coherence import install_table_coherence_filter
from cdmw.ui.themes import UI_THEME_SCHEMES

#: How often the status line reads the visible tool's facts again.
STATUS_REFRESH_MS = 700


class CompactWorkspace(QWidget):
    def __init__(self, owner: object, main_tabs: QStackedWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CompactWorkspace")
        self.owner = owner
        self.main_tabs = main_tabs
        self._active_tool_key = ""
        self._explicit_snapshot_keys: set[str] = set()
        self.activity_history = ActivityHistory(parent=self)
        install_table_coherence_filter()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.rail = CompactWorkspaceRail(owner, owner.shell.settings, self)
        navigation_column = QFrame(self)
        navigation_column.setObjectName("CompactNavigationColumn")
        navigation_column.setFrameShape(QFrame.NoFrame)
        navigation_layout = QVBoxLayout(navigation_column)
        navigation_layout.setContentsMargins(0, 0, 0, 0)
        navigation_layout.setSpacing(0)
        self.navigation_toggle_button = NavigationVisibilityButton(
            self.rail, vertical=False, parent=navigation_column,
        )
        navigation_layout.addWidget(self.navigation_toggle_button, alignment=Qt.AlignRight)
        navigation_layout.addWidget(self.rail, stretch=1)
        layout.addWidget(navigation_column)
        right = QWidget()
        right.setObjectName("CompactWorkspaceContent")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(scrollable_content(main_tabs), stretch=1)
        self.drawer = CompactActivityDrawer(self.activity_history, right)
        self.drawer.setVisible(False)
        right_layout.addWidget(self.drawer)
        self.status_strip = CompactBottomStatusStrip(
            owner.archive.archive_scan_progress_label,
            owner.archive.archive_scan_progress_bar,
            owner.archive.archive_cache_status_chip,
            right,
        )
        right_layout.addWidget(self.status_strip)
        layout.addWidget(right, stretch=1)

        # Tools change their step, counts and mode without telling the shell, so the
        # facts of the visible tool are read again while the window is shown.
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(STATUS_REFRESH_MS)
        self._status_timer.timeout.connect(self._refresh_visible_status)
        self._status_timer.start()

        self.rail.tool_requested.connect(self._run_tool_command)
        self.status_strip.drawer_requested.connect(self.drawer.setVisible)
        show_errors = getattr(owner.shell, "show_error_report_dialog", None)
        if callable(show_errors):
            self.status_strip.errors_requested.connect(lambda: show_errors())
            self.drawer.error_report_requested.connect(lambda: show_errors())

    def set_active_tool(self, tool_key: str) -> None:
        key = str(tool_key or "")
        self._active_tool_key = key
        self.rail.set_active_tool(key)
        self.status_strip.set_active_tool(key)
        self.drawer.set_tool_log(tool_log_adapter_for(self.owner, key))
        self._refresh_status_snapshot(key)

    def set_tool_loading(self, tool_key: str, loading: bool) -> None:
        self.status_strip.set_tool_loading(tool_key, loading)

    def notify_tool_widget_ready(self, tool_key: str) -> None:
        key = str(tool_key or "")
        if self.rail.tool_buttons.get(key, None) is not None:
            checked = self.rail.tool_buttons[key].isChecked()
            if checked:
                self.drawer.set_tool_log(tool_log_adapter_for(self.owner, key))
                self._refresh_status_snapshot(key)
        self.refresh_tool_enabled_states()

    def _run_tool_command(self, tool_key: str) -> None:
        """A rail entry is its registry command (P15 step 1): refused for the same reason.

        The command opens the tool through this window's shell, as the palette's
        run does, so an entry that is not available never opens.
        """

        from cdmw.ui.shell.shell_commands import tool_command_id

        registry = getattr(self.owner.shell, "command_registry", None)
        command_id = tool_command_id(tool_key)
        if registry is not None and command_id in registry and registry.reason(command_id):
            self.refresh_tool_enabled_states()
            return
        self.owner.shell._activate_tool_key(tool_key)

    def refresh_tool_enabled_states(self) -> None:
        from cdmw.ui.shell.shell_commands import tool_command_id

        containers = getattr(self.owner.shell, "_tool_widgets_by_key", {})
        registry = getattr(self.owner.shell, "command_registry", None)
        for key, button in self.rail.tool_buttons.items():
            command_id = tool_command_id(key)
            if registry is not None and command_id in registry:
                # The palette shows the same reason for the same command.
                reason = registry.reason(command_id)
                button.setEnabled(not reason)
                button.setToolTip(reason or compact_tool_label(key))
                continue
            widget = containers.get(key) if isinstance(containers, dict) else None
            if widget is not None:
                button.setEnabled(widget.isEnabled())
                if widget.toolTip():
                    button.setToolTip(widget.toolTip())

    def append_activity(
        self,
        message: str,
        *,
        tool_key: str = "",
        source: str = "status",
        severity: str = "info",
    ) -> None:
        key = str(tool_key or self._active_tool_key)
        self.activity_history.append(
            message,
            tool_key=key,
            source=source,
            severity=severity,
        )
        self.status_strip.set_status_message(key, message, severity)
        if key == self._active_tool_key:
            self._refresh_status_snapshot(key)

    def set_status_snapshot(self, snapshot: CompactStatusSnapshot) -> None:
        self._explicit_snapshot_keys.add(snapshot.tool_key)
        self.status_strip.set_snapshot(snapshot)

    def _refresh_visible_status(self) -> None:
        if self.isVisible():
            self._refresh_status_snapshot(self._active_tool_key)

    def _refresh_status_snapshot(self, tool_key: str) -> None:
        key = str(tool_key or "")
        if not key or key in self._explicit_snapshot_keys:
            return
        self.status_strip.set_snapshot(compact_status_snapshot_for(self.owner, key))

    def refresh_palette(self) -> None:
        self.rail.refresh_palette()
        self.status_strip.refresh_palette()


def sync_compact_workspace_selection(owner: object, tool_key: str | None = None) -> str:
    workspace = getattr(owner.shell, "compact_workspace", None)
    if not isinstance(workspace, CompactWorkspace):
        return ""
    key = str(tool_key or "")
    if not key:
        current_widget = owner.shell._current_navigation_widget()  # type: ignore[attr-defined]
        key = owner.shell._tool_key_for_widget(current_widget)  # type: ignore[attr-defined]
    workspace.set_active_tool(key)
    return key


def append_compact_activity(
    owner: object,
    message: str,
    *,
    tool_key: str = "",
    source: str = "status",
    severity: str = "info",
) -> None:
    import re

    from cdmw.ui.texture_workflow.job import TEXTURE_TOOL_ALIASES
    if tool_key in TEXTURE_TOOL_ALIASES:
        tool_key = "textures"
    # Some tools prefix errors in their log without setting severity.
    marker = re.match(r"^\s*(?:\[[^\]]+\]\s*)?(ERROR|FAIL(?:ED)?|WARN(?:ING)?)\b", str(message), re.I)
    level = str(severity or "info")
    if marker and level == "info":
        level = "warning" if marker[1].lower().startswith("warn") else "error"
    recorder = getattr(owner.shell, "_record_runtime_event", None)
    if callable(recorder):
        try:
            recorder("tool_activity", tool_key=tool_key, source=source, severity=level, message=message)
        except Exception:
            pass
    workspace = getattr(owner.shell, "compact_workspace", None)
    if isinstance(workspace, CompactWorkspace):
        workspace.append_activity(
            message,
            tool_key=tool_key,
            source=source,
            severity=severity,
        )
    if level.lower() == "error":
        try:
            from cdmw.domain.error_reporting import is_error_like_message
            from cdmw.services.diagnostics_service import is_expected_cancellation_message
            from cdmw.services.error_capture_service import active_error_capture

            text = str(message or "").strip()
            if text and not is_expected_cancellation_message(text) and is_error_like_message("", text):
                active_error_capture().capture_error(
                    kind="activity_error",
                    title="Tool error",
                    message=text,
                    tool_key=tool_key,
                    auto_popup=False,
                )
        except Exception:
            pass


def appearance_theme_target(owner: object) -> str:
    return active_shell_theme_setting(getattr(owner.shell, "shell_variant", "legacy"))


def theme_change_payload(owner: object, theme_key: str) -> dict[str, object]:
    label = UI_THEME_SCHEMES.get(theme_key, UI_THEME_SCHEMES[DEFAULT_UI_THEME]).get(
        "label", "Theme"
    )
    changed_field = theme_change_field(appearance_theme_target(owner))
    return {
        "theme_key": theme_key,
        "theme_target": appearance_theme_target(owner),
        "changed": (changed_field,),
        "requires_theme_apply": True,
        "requires_ui_fonts": True,
        "requires_data_fonts": False,
        "requires_text_colors": False,
        "title": f"Applying {label} theme",
        "detail": "Updating app colors and preview panes...",
    }


def normalize_appearance_payload(
    owner: object,
    data: dict[str, object],
    theme_key: str,
    changed: tuple[str, ...],
) -> tuple[str, tuple[str, ...]]:
    _ = owner
    data["requires_theme_apply"] = bool(
        data.get("requires_theme_apply", False)
        and any(item in {"theme", "ui_density", "ui_font_size"} for item in changed)
    )
    return theme_key, changed


def settings_controls_theme_key(owner: object) -> str:
    return str(owner.shell.current_theme_key)  # type: ignore[attr-defined]


def sync_settings_appearance_controls(owner: object) -> None:
    from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

    settings_tab = created_tool_widget(getattr(owner.shell, "settings_tab", None))  # type: ignore[attr-defined]
    if settings_tab is not None:
        settings_tab.sync_appearance_controls(  # type: ignore[attr-defined]
            settings_controls_theme_key(owner)
        )


def theme_applied(owner: object) -> None:
    owner.shell.compact_shell_theme_key = owner.shell.current_theme_key  # type: ignore[attr-defined]
    owner.shell.classic_theme_key = owner.shell.current_theme_key  # type: ignore[attr-defined]
    workspace = getattr(owner.shell, "compact_workspace", None)
    if isinstance(workspace, CompactWorkspace):
        workspace.refresh_palette()


def save_theme_setting(owner: object) -> None:
    owner.shell.settings.setValue(  # type: ignore[attr-defined]
        appearance_theme_target(owner),
        owner.shell.current_theme_key,  # type: ignore[attr-defined]
    )


__all__ = [
    "CompactWorkspace",
    "append_compact_activity",
    "appearance_theme_target",
    "normalize_appearance_payload",
    "save_theme_setting",
    "settings_controls_theme_key",
    "sync_settings_appearance_controls",
    "sync_compact_workspace_selection",
    "theme_applied",
    "theme_change_payload",
]
