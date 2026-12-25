"""Scrollable compact navigation rail with fixed application actions."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cdmw.constants import APP_DISCORD_URL
from cdmw.ui.shell.compact.config import compact_category_expanded_setting
from cdmw.ui.shell.compact.icons import compact_line_icon
from cdmw.ui.shell.compact.registry import (
    COMPACT_CATEGORY_ORDER,
    COMPACT_TOOL_SPECS,
    compact_specs_for_category,
)
from cdmw.ui.shell.lazy_tool_tab import as_label
from cdmw.ui.shell.optional_tools import setting_lists_tool


#: An 18 px icon and the clear space before the row's name.
ICON_ROOM = QSize(22, 18)


def _read_bool(settings: object, key: str, default: bool) -> bool:
    value = settings.value(key, default)  # type: ignore[attr-defined]
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class CompactCategoryHeader(QToolButton):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CompactCategoryHeader")
        self.setProperty("compactCategoryHeader", True)
        self.setText(str(title).upper())
        self.setCheckable(True)
        self.setChecked(True)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumHeight(28)
        self.setAccessibleName(f"{title} tools")
        self._refresh_icon()
        self.toggled.connect(lambda _checked: self._refresh_icon())

    def _refresh_icon(self) -> None:
        self.setIcon(
            compact_line_icon(
                "chevron_up" if self.isChecked() else "chevron_down",
                self.palette(),
                size=14,
            )
        )


class CompactWorkspaceRail(QFrame):
    tool_requested = Signal(str)

    def __init__(self, owner: object, settings: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CompactWorkspaceRail")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self._owner = owner
        self._settings = settings
        self._tool_buttons: dict[str, QToolButton] = {}
        self._tool_specs_by_key = {spec.key: spec for spec in COMPACT_TOOL_SPECS}
        self._category_headers: dict[str, CompactCategoryHeader] = {}
        self._category_bodies: dict[str, QWidget] = {}
        self._button_group = QButtonGroup(self)
        self._button_group.setExclusive(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        scroll = QScrollArea()
        scroll.setObjectName("CompactToolScrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content.setObjectName("CompactToolRailContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 4, 0, 2)
        content_layout.setSpacing(0)
        for category in COMPACT_CATEGORY_ORDER:
            self._add_category(content_layout, category)
        content_layout.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, stretch=1)
        self._footer_widget = self._footer(owner)
        root.addWidget(self._footer_widget)
        self.refresh_palette()

    @property
    def tool_buttons(self) -> dict[str, QToolButton]:
        return dict(self._tool_buttons)

    @property
    def category_headers(self) -> dict[str, CompactCategoryHeader]:
        return dict(self._category_headers)

    def _add_category(self, layout: QVBoxLayout, category: str) -> None:
        header = CompactCategoryHeader(category)
        setting_key = compact_category_expanded_setting(category)
        expanded = _read_bool(self._settings, setting_key, True)
        header.setChecked(expanded)
        layout.addWidget(header)
        body = QWidget()
        body.setObjectName(f"CompactCategory{category.title().replace(' ', '')}")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(6, 2, 6, 4)
        body_layout.setSpacing(0)
        for spec in compact_specs_for_category(category):
            button = QToolButton()
            button.setObjectName(f"CompactTool_{spec.key}")
            button.setProperty("compactToolRow", True)
            button.setText(as_label(spec.label))
            button.setToolTip(spec.label)
            button.setAccessibleName(spec.label)
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.StrongFocus)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setMinimumHeight(28)
            button.clicked.connect(
                lambda _checked=False, tool_key=spec.key: self.tool_requested.emit(tool_key)
            )
            if not setting_lists_tool(self._settings, spec.key):
                button.hide()
            self._button_group.addButton(button)
            self._tool_buttons[spec.key] = button
            body_layout.addWidget(button)
        body.setVisible(expanded)
        header.toggled.connect(body.setVisible)
        header.toggled.connect(
            lambda checked, key=setting_key: self._save_category_state(key, checked)
        )
        self._category_headers[category] = header
        self._category_bodies[category] = body
        layout.addWidget(body)

    def _save_category_state(self, setting_key: str, expanded: bool) -> None:
        self._settings.setValue(setting_key, bool(expanded))  # type: ignore[attr-defined]
        sync = getattr(self._settings, "sync", None)
        if callable(sync):
            sync()

    def _footer(self, owner: object) -> QWidget:
        footer = QWidget()
        footer.setObjectName("CompactRailFooter")
        layout = QVBoxLayout(footer)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(0)

        self.settings_button = QToolButton()
        self.settings_button.setObjectName("CompactSettingsButton")
        self.settings_button.setProperty("compactFooterRow", True)
        self.settings_button.setDefaultAction(owner.shell.open_settings_action)
        self.settings_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.settings_button.setFocusPolicy(Qt.StrongFocus)
        self.settings_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.settings_button.setMinimumHeight(28)
        layout.addWidget(self.settings_button)

        self.discord_button = QToolButton()
        self.discord_button.setObjectName("CompactDiscordButton")
        self.discord_button.setProperty("compactFooterRow", True)
        self.discord_button.setText("Discord")
        self.discord_button.setToolTip("Open the Discord community in your browser.")
        self.discord_button.setAccessibleName("Discord")
        self.discord_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.discord_button.setFocusPolicy(Qt.StrongFocus)
        self.discord_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.discord_button.setMinimumHeight(28)
        self.discord_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_DISCORD_URL)))
        layout.addWidget(self.discord_button)

        self.help_button = QToolButton()
        self.help_button.setObjectName("CompactHelpButton")
        self.help_button.setProperty("compactFooterRow", True)
        self.help_button.setText("Help")
        self.help_button.setPopupMode(QToolButton.InstantPopup)
        self.help_button.setMenu(owner.shell.help_menu)
        self.help_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.help_button.setFocusPolicy(Qt.StrongFocus)
        self.help_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.help_button.setMinimumHeight(28)
        layout.addWidget(self.help_button)

        self.support_button = owner.shell.support_corner_button
        self.support_button.setObjectName("CompactSupportButton")
        self.support_button.setProperty("compactFooterRow", True)
        self.support_button.setText("Support Me")
        self.support_button.setFlat(True)
        self.support_button.setMinimumWidth(0)
        self.support_button.setMaximumWidth(16777215)
        self.support_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.support_button.setMinimumHeight(28)
        layout.addWidget(self.support_button)

        self.report_problem_button = QToolButton()
        self.report_problem_button.setObjectName("CompactReportProblemButton")
        self.report_problem_button.setProperty("compactFooterRow", True)
        self.report_problem_button.setDefaultAction(owner.shell.report_problem_action)
        self.report_problem_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.report_problem_button.setFocusPolicy(Qt.StrongFocus)
        self.report_problem_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.report_problem_button.setMinimumHeight(28)
        layout.addWidget(self.report_problem_button)

        self.overflow_button = QToolButton()
        self.overflow_button.setObjectName("CompactOverflowButton")
        self.overflow_button.setProperty("compactFooterRow", True)
        self.overflow_button.setText("More")
        self.overflow_button.setToolTip("Profile, window, diagnostics, and about actions.")
        self.overflow_button.setPopupMode(QToolButton.InstantPopup)
        self.overflow_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.overflow_button.setFocusPolicy(Qt.StrongFocus)
        self.overflow_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.overflow_button.setMinimumHeight(28)
        overflow_menu = QMenu(self.overflow_button)
        overflow_menu.addAction(owner.shell.profile_menu.menuAction())
        overflow_menu.addAction(owner.shell.window_menu.menuAction())
        overflow_menu.addSeparator()
        overflow_menu.addAction(owner.shell.export_diagnostics_action)
        overflow_menu.addSeparator()
        overflow_menu.addAction(owner.shell.open_about_action)
        self.overflow_button.setMenu(overflow_menu)
        self.overflow_menu = overflow_menu
        layout.addWidget(self.overflow_button)
        return footer

    def set_active_tool(self, tool_key: str) -> None:
        button = self._tool_buttons.get(str(tool_key or ""))
        if button is None:
            self._button_group.setExclusive(False)
            for candidate in self._tool_buttons.values():
                candidate.setChecked(False)
            self._button_group.setExclusive(True)
            return
        if not button.isChecked():
            button.setChecked(True)

    def set_tool_listed(self, tool_key: str, listed: bool) -> None:
        button = self._tool_buttons[tool_key]
        if button.isHidden() == listed:
            button.setVisible(listed)
            self.updateGeometry()

    def refresh_palette(self) -> None:
        app = QApplication.instance()
        palette = app.palette() if app is not None else self.palette()
        for spec in COMPACT_TOOL_SPECS:
            self._tool_buttons[spec.key].setIcon(compact_line_icon(spec.icon, palette))
        for button in self._rows():
            button.setIconSize(ICON_ROOM)
        for header in self._category_headers.values():
            header._refresh_icon()
        self._owner.shell.open_settings_action.setIcon(compact_line_icon("settings", palette))
        self.settings_button.setIcon(compact_line_icon("settings", palette))
        self.discord_button.setIcon(compact_line_icon("discord", palette))
        self.help_button.setIcon(compact_line_icon("book", palette))
        self._owner.shell.report_problem_action.setIcon(compact_line_icon("bug", palette))
        self.overflow_button.setIcon(compact_line_icon("more", palette))

    def _rows(self) -> tuple[QToolButton | QPushButton, ...]:
        return (*self._tool_buttons.values(), self.settings_button, self.discord_button, self.help_button,
                self.support_button, self.report_problem_button, self.overflow_button)

    def sizeHint(self):
        hint = super().sizeHint()
        # Follow the actual labels, icons and layout margins instead of reserving
        # a fixed empty column. Keep enough room for the vertical scrollbar when
        # a short window needs one, without squeezing translated tool names.
        widths = [
            body.layout().sizeHint().width()
            for body in getattr(self, "_category_bodies", {}).values()
        ]
        widths.extend(
            header.sizeHint().width()
            for header in getattr(self, "_category_headers", {}).values()
        )
        footer = getattr(self, "_footer_widget", None)
        if footer is not None:
            widths.append(footer.layout().sizeHint().width())
        margins = self.contentsMargins()
        scrollbar = self.style().pixelMetric(QStyle.PM_ScrollBarExtent, None, self)
        hint.setWidth(max(widths, default=0) + margins.left() + margins.right() + scrollbar)
        return hint


__all__ = ["CompactCategoryHeader", "CompactWorkspaceRail"]
