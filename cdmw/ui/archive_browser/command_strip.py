"""Browse Archives' native command bar and secondary menus."""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtWidgets import QAbstractButton, QFrame, QGroupBox, QHBoxLayout, QLayout, QMenu, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget
from shiboken6 import delete as _shiboken_delete, isValid as _shiboken_is_valid


def _detach_from_layout(widget: QWidget) -> None:
    """Take and delete ``widget``'s old layout item before reparenting it.

    Reparenting a widget directly out of a nested Qt layout frees the C++
    ``QWidgetItem`` without notifying Shiboken6 (``QWidgetItem`` is not a
    ``QObject``), leaving a stale address in Shiboken's wrapper table that
    later allocations (such as ``QWidget.windowHandle()``) can collide with.
    """
    parent = widget.parentWidget()
    if parent is None:
        return
    root_layout = parent.layout()
    if root_layout is None:
        return
    for candidate in (root_layout, *root_layout.findChildren(QLayout)):
        index = candidate.indexOf(widget)
        if index < 0:
            continue
        item = candidate.takeAt(index)
        if item is not None and _shiboken_is_valid(item):
            _shiboken_delete(item)
        return


def hide_enclosing_popup(widget: QWidget) -> None:
    """Close the Actions-menu panel ``widget`` sits in, before it opens another tool or a dialog.

    The same group also sits in the controls pane, where its window is the main
    window and nothing is hidden.
    """
    window = widget.window()
    if isinstance(window, _ArchiveFiltersPopup) and window.isVisible():
        window.hide()


class _ArchiveFiltersPopup(QFrame):
    """Keep filter widgets in a popup without QMenu's widget-action handoff."""

    def __init__(self, filters: QGroupBox, button: QToolButton, name: str = "CompactArchiveFiltersMenu") -> None:
        super().__init__(button, Qt.WindowType.Popup)
        self.setObjectName(name)
        # AI connections read and drive the controls of a window marked this way (cdmw.mcp.ui_tree).
        self.setProperty("cdmwPopupPanel", True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        _detach_from_layout(filters)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(filters)
        self._button = button

    def toggle(self) -> None:
        if self.isVisible():
            self.hide()
            return
        self.adjustSize()
        position = self._button.mapToGlobal(QPoint(0, self._button.height()))
        screen = self._button.screen()
        if screen is not None:
            bounds = screen.availableGeometry()
            position.setX(max(bounds.left(), min(position.x(), bounds.right() - self.width() + 1)))
            position.setY(max(bounds.top(), min(position.y(), bounds.bottom() - self.height() + 1)))
        self.move(position)
        self.show()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            self._button.setFocus(Qt.FocusReason.PopupFocusReason)
            event.accept()
        else:
            super().keyPressEvent(event)


def _build_find_menu(archive, strip: QWidget, item_finder: QAbstractButton) -> QToolButton:
    """Find by...: the finders in one menu. Each entry follows its own (hidden) button."""

    button = QToolButton(strip)
    button.setObjectName("CompactArchiveFindButton")
    button.setText("Find by...")
    button.setToolTip("Find game files by item, character, NPC or action chart.")
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setAutoRaise(False)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    menu = QMenu(button)
    menu.setToolTipsVisible(True)
    pairs: list[tuple[QAction, QAbstractButton]] = []
    for text, source in (
        ("Item...", item_finder),
        ("Body && Face...", getattr(archive, "archive_character_finder_button", None)),
        ("NPC...", getattr(archive, "archive_npc_finder_button", None)),
        ("Item in the Running Game...", getattr(archive, "archive_live_link_pick_button", None)),
    ):
        if isinstance(source, QAbstractButton):
            action = menu.addAction(text)
            action.triggered.connect(lambda _checked=False, source=source: source.click())
            pairs.append((action, source))
    charts = getattr(archive, "archive_action_chart_button", None)
    if isinstance(charts, QPushButton) and charts.menu() is not None:
        chart_menu = menu.addMenu("Action Chart")
        chart_menu.setToolTipsVisible(True)
        chart_menu.addActions(charts.menu().actions())
        pairs.append((chart_menu.menuAction(), charts))

    def sync() -> None:
        for action, source in pairs:
            action.setEnabled(source.isEnabled())
            action.setToolTip(source.toolTip())

    menu.aboutToShow.connect(sync)
    sync()
    button.setMenu(menu)
    return button


def build_archive_command_strip(archive, widget: QWidget) -> None:
    existing = getattr(widget, "_cdmw_compact_archive_command_strip", None)
    if isinstance(existing, QWidget):
        return
    root_layout = widget.layout()
    if root_layout is None:
        return

    names = (
        "archive_scan_button",
        "archive_refresh_scan_button",
        "archive_asset_catalog_button",
        "archive_filter_edit",
        "archive_path_search_button",
        "archive_extension_filter_combo",
        "archive_extension_picker_button",
    )
    controls = [getattr(archive, name) for name in names]
    if not all(isinstance(control, QWidget) for control in controls):
        return
    search_group = controls[0].parentWidget()

    strip = QFrame(widget)
    strip.setObjectName("CompactArchiveCommandStrip")
    strip.setFrameShape(QFrame.Shape.NoFrame)
    strip.setProperty("commandBar", True)
    layout = QHBoxLayout(strip)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    scan, refresh, finder, search_edit, search_button, extension, extension_picker = controls
    extension_picker.setObjectName("CompactArchiveSelectButton")
    # Scan is the first step without a loaded game, and hidden once one is loaded (log_controller).
    scan.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    _detach_from_layout(scan)
    layout.addWidget(scan)
    search_edit.setMinimumWidth(180)
    search_edit.setClearButtonEnabled(True)
    search_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    _detach_from_layout(search_edit)
    layout.addWidget(search_edit, stretch=1)
    extension.setMinimumWidth(78)
    extension.setMaximumWidth(160)
    _detach_from_layout(extension)
    layout.addWidget(extension)
    extension_picker.setMinimumWidth(0)
    extension_picker.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    _detach_from_layout(extension_picker)
    layout.addWidget(extension_picker)
    search_button.setProperty("primaryAction", True)
    _detach_from_layout(search_button)
    layout.addWidget(search_button)

    find_button = _build_find_menu(archive, strip, finder)
    layout.addWidget(find_button)
    dmm_mods = getattr(archive, "archive_dmm_mods_button", None)
    if isinstance(dmm_mods, QWidget):
        dmm_mods.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        _detach_from_layout(dmm_mods)
        layout.addWidget(dmm_mods)

    filters_group = archive.archive_filters_group
    actions_group = archive.archive_actions_group

    actions_button = QToolButton(strip)
    actions_button.setObjectName("CompactArchiveActionsButton")
    actions_button.setText("Actions")
    actions_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    actions_menu = QMenu(actions_button)
    actions_menu.setToolTipsVisible(True)
    action_pairs: list[tuple[QAction, QAbstractButton]] = []

    def add_sources(menu: QMenu, *attributes: str) -> None:
        for attribute in attributes:
            source = getattr(archive, attribute, None)
            if not isinstance(source, QAbstractButton):
                continue
            action = menu.addAction(source.text())
            action.setToolTip(source.toolTip())
            action.triggered.connect(lambda _checked=False, source=source: source.click())
            action_pairs.append((action, source))

    add_sources(actions_menu, "archive_extract_selected_button", "archive_extract_filtered_button",
                "archive_export_paths_button", "archive_resolve_in_research_button")

    # Compact Workspace hides the controls pane, so its panels open from here.
    panel_actions: dict[str, QAction] = {}
    edited_group = getattr(archive, "archive_edited_results_group", None)
    if isinstance(edited_group, QGroupBox):
        actions_menu.addSeparator()

    def add_panel(group: QGroupBox, action: QAction, key: str, popup_name: str) -> None:
        group.setMinimumWidth(360)
        popup = _ArchiveFiltersPopup(group, actions_button, popup_name)
        action.setToolTip(group.toolTip() or group.title())
        action.triggered.connect(lambda _checked=False: (group.show(), popup.toggle()))
        panel_actions[key] = action

    if isinstance(edited_group, QGroupBox):
        add_panel(edited_group, actions_menu.addAction("Edited Results..."), "edited_results",
                  "CompactArchiveEditedResultsPanel")

    prefab_speeds = getattr(archive, "_open_prefab_speeds", None)
    if callable(prefab_speeds):
        actions_menu.addSeparator()
        action = actions_menu.addAction("Prefab Speeds (Experimental)...")
        action.setToolTip("Find prefabs with speed values and scale them, or change AI movement and pushed objects.")
        action.triggered.connect(lambda _checked=False: prefab_speeds())
    fill_columns = getattr(archive, "_fill_archive_tree_columns_menu", None)
    if callable(fill_columns):
        columns = actions_menu.addMenu("Columns")
        columns.menuAction().setToolTip("Which columns the file list shows. A right-click on its headings does the same.")
        columns.aboutToShow.connect(lambda: fill_columns(columns))
    actions_menu.addSeparator()
    add_sources(actions_menu, "archive_scan_button", "archive_refresh_scan_button")
    maintenance = actions_menu.addMenu("Maintenance")
    maintenance.setToolTipsVisible(True)
    add_sources(maintenance, "archive_restore_patch_backup_button", "archive_remove_old_install_button",
                "archive_hkx_corpus_button", "archive_sidecar_corpus_button")
    maintenance.menuAction().setVisible(bool(maintenance.actions()))

    def sync_actions() -> None:
        for action, source in action_pairs:
            action.setText(source.text())
            action.setToolTip(source.toolTip())
            action.setEnabled(source.isEnabled())
        edited = getattr(archive, "archive_edited_results_list", None)
        if "edited_results" in panel_actions and edited is not None:
            panel_actions["edited_results"].setEnabled(edited.count() > 0)

    actions_menu.aboutToShow.connect(sync_actions)
    maintenance.aboutToShow.connect(sync_actions)
    sync_actions()
    actions_button.setMenu(actions_menu)
    actions_button.setEnabled(bool(action_pairs or panel_actions))
    layout.addWidget(actions_button)

    more_filters = QToolButton(strip)
    more_filters.setObjectName("CompactArchiveMoreFiltersButton")
    more_filters.setText("More Filters")
    more_filters.setToolTip("Show or hide Browse Archives filters only.")
    if isinstance(filters_group, QGroupBox):
        filters_group.setTitle("")
        filters_group.setProperty("compactStructural", True)
        filter_popup = _ArchiveFiltersPopup(filters_group, more_filters)
        more_filters.clicked.connect(filter_popup.toggle)
    else:
        more_filters.setEnabled(False)
    layout.addWidget(more_filters)
    for command_button in (extension_picker, actions_button, more_filters):
        command_button.setAutoRaise(False)
        command_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        command_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    if isinstance(search_group, QGroupBox):
        search_group.setVisible(False)
    if isinstance(actions_group, QGroupBox):
        actions_group.setVisible(False)
    controls_scroll = getattr(archive, "archive_controls_scroll", None)
    if isinstance(controls_scroll, QWidget):
        controls_scroll.setMinimumWidth(0)
        controls_scroll.setMaximumWidth(0)
        controls_scroll.setVisible(False)
    root_layout.insertWidget(0, strip)
    widget._cdmw_compact_archive_command_strip = strip  # type: ignore[attr-defined]
    widget._cdmw_compact_archive_find_button = find_button  # type: ignore[attr-defined]
    widget._cdmw_compact_archive_actions_button = actions_button  # type: ignore[attr-defined]
    widget._cdmw_compact_archive_panel_actions = panel_actions  # type: ignore[attr-defined]
    widget._cdmw_compact_archive_more_filters_button = more_filters  # type: ignore[attr-defined]
