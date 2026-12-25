"""The shared texture list, mode controls and export for a texture job."""

from __future__ import annotations

from collections import deque
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSplitter, QStackedWidget, QStyle,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from cdmw.models import TextureEditorSourceBinding
from cdmw.ui.page_header import PANEL_GAP, panel
from cdmw.ui.shell.lazy_tool_tab import created_tool_widget
from cdmw.ui.wrapping_layout import WrappingLayout
from cdmw.ui.texture_workflow.job import (
    TEXTURE_MODE_SETTING, TEXTURE_TOOL_ALIASES, TextureJobAsset, _source_key, normalize_texture_mode,
)


#: Qt's QWIDGETSIZE_MAX: no maximum (PySide6 does not export the name).
QWIDGETSIZE_MAX = 16777215
#: The room of the Recolor and Upscale controls beside the preview.
ASSETS_WIDTH = 256
#: Whole texture names are worth this much of a wide window; the picture gets the rest.
ASSETS_SHARE = 0.2
CONTROLS_MIN_WIDTH = 250
CONTROLS_WIDTH = 340
CONTROLS_MAX_WIDTH = 460


class _UpscaleFitWatcher(QObject):
    """Starts the sidebar fit when the controls ask for new geometry or the page is resized."""

    _EVENTS = (QEvent.Type.LayoutRequest, QEvent.Type.Resize)

    def __init__(self, timer: QTimer, parent: QObject) -> None:
        super().__init__(parent)
        self._timer = timer

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if event.type() in self._EVENTS and not self._timer.isActive():
            self._timer.start()
        return False


class TextureJobUiMixin:
    def _handle_scanned_assets(self, paths) -> None:
        root = Path(self.original_dds_edit.text()).expanduser().resolve()
        for source in paths:
            path = Path(source).resolve()
            if path.is_relative_to(root):
                self.job.add_source(path, TextureEditorSourceBinding(
                    source_path=str(path), original_dds_path=str(path),
                    relative_path=path.relative_to(root).as_posix(),
                ))
        self._refresh_texture_assets()

    def current_compare_path_for_research(self) -> str:
        asset = self.job.assets.get(self.job.active_asset_key)
        return (asset.source_binding.archive_relative_path or asset.source_binding.relative_path) if asset else ""

    def refresh_compare_list(self, *, select_current: bool = False) -> None:
        """Compatibility entry for root changes; populate the shared asset list."""
        del select_current
        if not hasattr(self, "asset_list") or self.shell._background_task_active():
            return
        root_text = self.original_dds_edit.text().strip()
        if not root_text:
            return
        root = Path(root_text).expanduser()
        def collect(_on_log):
            from cdmw.services.texture_workflow_service import collect_dds_files
            return collect_dds_files(root, ()) if root.is_dir() else []
        def receive(paths):
            if self.original_dds_edit.text().strip() != root_text:
                return
            for path in paths:
                path = Path(path)
                binding = TextureEditorSourceBinding(
                    source_path=str(path), original_dds_path=str(path),
                    relative_path=path.relative_to(root).as_posix(),
                )
                self.job.add_source(path, binding)
            self._refresh_texture_assets()
        self.shell._run_utility_task(status_message="Finding textures...", task=collect, on_complete=receive)

    def build_job_ui(self, editor, recolor, matcher) -> None:
        self.editor_container = editor
        self.recolor_container = recolor
        self.matcher_container = matcher
        self._pending_texture_sources = deque()
        self._waiting_texture_key = ""
        self._syncing_texture_assets = False
        self._review_dialog = None
        self._editor_controls = None
        self._recolor_controls = None
        self.job.mode = normalize_texture_mode(self.shell.settings.value(TEXTURE_MODE_SETTING, "edit"))
        self.setObjectName("TexturesWorkspace")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(PANEL_GAP)
        cmd_bar = QFrame(self)
        cmd_bar.setObjectName("TexturesCommandBar")
        cmd_bar.setProperty("commandBar", True)
        bar_row = QHBoxLayout(cmd_bar)
        bar_row.setContentsMargins(0, 0, 0, 0)
        toolbar = WrappingLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(4)
        self.mode_buttons = {}
        self.mode_button_group = QButtonGroup(self)
        self.mode_button_group.setExclusive(True)
        for key, label in (
            ("edit", "Edit"),
            ("replace", "Replace"),
            ("recolor", "Recolor"),
            ("upscale", "Upscale"),
            ("pbr_studio", "PBR Studio"),
        ):
            button = QPushButton()
            button.setText(label)
            button.setCheckable(True)
            button.setProperty("modeButton", True)
            button.clicked.connect(lambda _checked=False, mode=key: self.set_texture_mode(mode))
            self.mode_button_group.addButton(button)
            self.mode_buttons[key] = button
            toolbar.addWidget(button)
        bar_row.addLayout(toolbar, stretch=1)
        # Export has one place, in every mode; the menu lists the shown mode's own output first.
        self.export_menu_button = QPushButton("Export")
        self.export_menu_button.setObjectName("TexturesExportButton")
        self.export_menu_button.setProperty("primaryAction", True)
        self.export_menu = QMenu(self.export_menu_button)
        self.export_actions = {}
        for key, label, tip, run in (
            ("edit", "Edited Texture...", "Save the texture as PNG or DDS.",
             lambda: self.show_texture_review(operation="edit")),
            ("replace", "Replacement Mod...", "Match your textures to the game's own and build a mod package.",
             self._export_replacement_mod),
            ("recolor", "Recolored Mod...", "Write the recolored mod.",
             lambda: self.show_texture_review(operation="recolor")),
            ("upscale", "Upscaled Textures...", "Run the upscale and follow its progress.",
             lambda: self.show_texture_review(operation="upscale")),
            ("pbr_studio", "PBR Texture Set...", "Save the painted set as packed base color, normal and material maps.",
             self._export_pbr_set),
            ("package", "Texture Package (.cdmw)...",
             "Create or update a portable replacement for one existing game texture.",
             self._open_independent_texture_package),
        ):
            action = QAction(label, self)  # not the menu's own: rearranging it would delete them
            action.setToolTip(tip)
            action.triggered.connect(lambda _checked=False, start=run: start())
            self.export_actions[key] = action
        self.export_menu.setToolTipsVisible(True)
        self.export_menu.aboutToShow.connect(self._arrange_export_menu)
        self.export_menu_button.setMenu(self.export_menu)
        self._arrange_export_menu()
        bar_row.addWidget(self.export_menu_button, alignment=Qt.AlignVCenter)
        layout.addWidget(cmd_bar)

        # The textures of this job: one list, left of every mode. Replace shows the same
        # textures with their matches, in its own list at the same place.
        self.textures_splitter = QSplitter(Qt.Horizontal)
        self.textures_splitter.setChildrenCollapsible(False)
        self.assets_panel = QWidget()
        self.assets_panel.setMaximumWidth(420)
        side_layout = QVBoxLayout(self.assets_panel)
        side_layout.setSpacing(6)
        panel(self.assets_panel)
        add_row = QHBoxLayout()
        self.add_texture_button = QPushButton("Add Textures...")
        self.add_texture_button.clicked.connect(self._choose_texture_sources)
        self.add_mod_button = QPushButton("Add Mod...")
        self.add_mod_button.setToolTip("Open a finished mod to recolor its textures.")
        self.add_mod_button.clicked.connect(self._choose_texture_mod)
        add_row.addWidget(self.add_texture_button)
        add_row.addWidget(self.add_mod_button)
        side_layout.addLayout(add_row)
        # P11 step 6: with no textures in the job, the filter, the list and Remove give
        # their place to an empty state that adds them.
        from cdmw.ui.empty_states import ActionEmptyState, EmptyStateSwitch

        assets_area = QWidget()
        assets_layout = QVBoxLayout(assets_area)
        assets_layout.setContentsMargins(0, 0, 0, 0)
        assets_layout.setSpacing(6)
        self.assets_empty_state = ActionEmptyState(TEXTURES_EMPTY_TEXT, "Add Textures", icon="image",
                                                    run=self._choose_texture_sources)
        self.assets_switch = EmptyStateSwitch(assets_area, self.assets_empty_state)
        side_layout.addWidget(self.assets_switch, stretch=1)
        self.asset_search = QLineEdit()
        self.asset_search.setPlaceholderText("Filter textures and material targets")
        self.asset_search.textChanged.connect(self._filter_texture_assets)
        assets_layout.addWidget(self.asset_search)
        self.asset_list = QTreeWidget()
        self.asset_list.setObjectName("TextureJobAssets")
        self.asset_list.setHeaderLabels(["Texture", "Game file"])
        self.asset_list.setRootIsDecorated(False)
        self.asset_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.asset_list.setMinimumHeight(110)
        from cdmw.ui.list_columns import ListBesideView, ListColumns, list_pane_width

        # The name gets the room; both ends of a name tell textures apart when it is cut.
        self.asset_columns = ListColumns(self.asset_list, "textures_job", (0, 1), least={0: 18, 1: 11}, spare=0)
        self.asset_list.setTextElideMode(Qt.ElideMiddle)
        self.asset_list.currentItemChanged.connect(self._select_texture_asset)
        self.asset_list.itemChanged.connect(self._change_texture_selection)
        assets_layout.addWidget(self.asset_list, stretch=1)
        self.remove_texture_button = QPushButton("Remove")
        self.remove_texture_button.setToolTip("Remove the active asset from this texture job.")
        self.remove_texture_button.clicked.connect(self._remove_texture_asset)
        assets_layout.addWidget(self.remove_texture_button)
        self._show_assets_empty_state()
        self.textures_splitter.addWidget(self.assets_panel)

        self.job_splitter = QSplitter(Qt.Horizontal)
        self.job_splitter.setChildrenCollapsible(False)
        self.mode_controls = panel(QStackedWidget())
        self.mode_controls.addWidget(QLabel("Opening texture controls..."))
        self.mode_controls.addWidget(self.upscale_controls)
        # Keep lazy content in its page: publication shows the child even if
        # another mode became active while it was loading.
        self.mode_controls.addWidget(recolor)
        self.mode_controls.setMinimumWidth(CONTROLS_MIN_WIDTH)
        self.mode_controls.setMaximumWidth(CONTROLS_MAX_WIDTH)
        self.job_splitter.addWidget(self.mode_controls)
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(editor)
        self.material_target_label = QLabel()
        self.material_target_label.setWordWrap(True)
        self.material_target_label.setAlignment(Qt.AlignCenter)
        self.preview_stack.addWidget(self.material_target_label)
        self.job_splitter.addWidget(self.preview_stack)
        self.job_splitter.setStretchFactor(0, 0)
        self.job_splitter.setStretchFactor(1, 1)
        self.job_splitter.setSizes([300, 1180])
        # Only the shown page sizes the workspace: a hidden Replace page must not make
        # the Upscale or Edit page wider than the window (the shell's tool stack does the same).
        from cdmw.ui.display_scaling import CurrentToolStack

        self.pbr_studio_container = QWidget()
        pbr_layout = QVBoxLayout(self.pbr_studio_container)
        pbr_layout.setContentsMargins(0, 0, 0, 0)
        self._pbr_studio_widget = None

        self.texture_pages = CurrentToolStack()
        self.texture_pages.addWidget(self.job_splitter)
        self.texture_pages.addWidget(matcher)
        self.texture_pages.addWidget(self.pbr_studio_container)
        self.textures_splitter.addWidget(self.texture_pages)
        self.textures_splitter.setStretchFactor(0, 0)
        self.textures_splitter.setStretchFactor(1, 1)
        self.textures_splitter.setSizes([ASSETS_WIDTH, 1164])
        self._assets_beside_work = ListBesideView(
            self.textures_splitter, 0,
            lambda: max(ASSETS_WIDTH, min(list_pane_width(self.asset_list, self.assets_panel),
                                          int(self.textures_splitter.width() * ASSETS_SHARE))),
        )
        self.asset_columns.when_needed_changes(self._assets_beside_work.schedule)
        layout.addWidget(self.textures_splitter, stretch=1)
        editor.when_created(self._install_texture_editor)
        recolor.when_created(self._install_recolor_controls)
        # The upscale controls' minimum width grows when a section opens or the text
        # size changes; fit the sidebar again then, and when the page is resized, so
        # the controls never need a sideways scroll.
        self._upscale_fit_timer = QTimer(self)
        self._upscale_fit_timer.setSingleShot(True)
        self._upscale_fit_timer.setInterval(0)
        self._upscale_fit_timer.timeout.connect(self._fit_upscale_sidebar)
        self._upscale_fit_watcher = _UpscaleFitWatcher(self._upscale_fit_timer, self)
        for watched in (getattr(self, "left_panel", None), self.job_splitter):
            if watched is not None:
                watched.installEventFilter(self._upscale_fit_watcher)
        self.set_texture_mode(self.job.mode, activate=False)

    def _with_texture_editor(self, callback) -> None:
        self.editor_container.when_created(callback)
        self.editor_container.request_widget()

    def _install_texture_editor(self, editor) -> None:
        if not hasattr(editor, "job"):
            return
        self._editor_controls = editor.left_scroll
        self.mode_controls.addWidget(self._editor_controls)
        editor.workspace_changed.connect(self._synchronize_texture_job)
        editor.workspace_mode_requested.connect(self._handle_editor_mode_request)
        editor._task_finished_on_ui.connect(self._queue_next_texture_source)
        self._synchronize_texture_job()
        self.set_texture_mode(self.job.mode)
        self._queue_next_texture_source()

    def _handle_editor_mode_request(self, mode: str) -> None:
        if mode == "review":
            self.show_texture_review(operation="replacement")
        else:
            self.set_texture_mode(mode)

    def _install_recolor_controls(self, recolor) -> None:
        self._recolor_controls = recolor
        body = getattr(recolor, "controls_body", None)
        if body is not None:
            body.installEventFilter(self._upscale_fit_watcher)
        self.set_texture_mode(self.job.mode)

    def ensure_pbr_studio_widget(self):
        if self._pbr_studio_widget is None:
            from cdmw.ui.texture_workflow.pbr_studio import PbrStudioWidget

            widget = PbrStudioWidget(shell=self.shell, parent=self.pbr_studio_container)
            self.pbr_studio_container.layout().addWidget(widget)
            self._pbr_studio_widget = widget
        return self._pbr_studio_widget

    def set_texture_mode(self, mode: str, *, activate: bool = True) -> None:
        mode = normalize_texture_mode(mode)
        self._synchronize_texture_job()
        self.job.mode = mode
        editor = created_tool_widget(self.editor_container)
        if editor is not None and hasattr(editor, "set_workspace_mode"):
            editor.set_workspace_mode(mode)
        self.shell.settings.setValue(TEXTURE_MODE_SETTING, mode)
        for key, button in self.mode_buttons.items():
            button.setChecked(key == mode)
        self._arrange_export_menu()
        # Replace lists the same textures with their matches, so one list is enough there.
        self.assets_panel.setVisible(mode != "replace")
        page = (
            self.matcher_container
            if mode == "replace"
            else (self.pbr_studio_container if mode == "pbr_studio" else self.job_splitter)
        )
        self.texture_pages.setCurrentWidget(page)
        if mode == "replace":
            if activate:
                self.matcher_container.when_created(lambda _matcher: self.prepare_replacement_review())
                self.matcher_container.request_widget()
            return
        if mode == "pbr_studio":
            if activate:
                self.ensure_pbr_studio_widget()
                self._show_asset_in_pbr_studio()
            return
        if mode != "upscale":
            self._fit_upscale_sidebar()  # back beside the preview if Upscale had stacked it
        self._size_mode_controls(mode)
        if mode == "upscale":
            if activate:
                self._open_upscale_controls()
            self.mode_controls.setCurrentWidget(self.upscale_controls)
            QTimer.singleShot(0, self, self._fit_upscale_sidebar)
        elif mode == "recolor":
            if activate:
                self.recolor_container.request_widget()
            self.mode_controls.setCurrentWidget(self.recolor_container)
        elif self._editor_controls is not None:
            self.mode_controls.setCurrentWidget(self._editor_controls)
        else:
            self.mode_controls.setCurrentIndex(0)
        self.preview_stack.setCurrentWidget(self.editor_container)
        if activate and not self.job.busy:
            asset = self.job.assets.get(self.job.active_asset_key)
            if mode == "edit" and asset is not None and asset.session is None and asset.source_path is not None:
                if not any(_source_key(path) == _source_key(asset.source_path) for path, _ in self._pending_texture_sources):
                    self._pending_texture_sources.append((asset.source_path, asset.source_binding))
            self.editor_container.request_widget()
            self._queue_next_texture_source()

    def _size_mode_controls(self, mode: str) -> None:
        """Edit's tools are one narrow column; Recolor and Upscale need room for controls."""

        slim = mode == "edit" and self._editor_controls is not None
        if slim:
            tools = self._editor_controls
            width = (tools.widget().sizeHint().width() + 2 * tools.frameWidth()
                     + tools.style().pixelMetric(QStyle.PM_ScrollBarExtent))
            self.mode_controls.setMinimumWidth(width)
            self.mode_controls.setMaximumWidth(width)
            total = sum(self.job_splitter.sizes())
            self.job_splitter.setSizes([width, max(1, total - width)])
        else:
            was_slim = self.mode_controls.maximumWidth() < CONTROLS_MIN_WIDTH
            self.mode_controls.setMinimumWidth(CONTROLS_MIN_WIDTH)
            if mode != "upscale":
                self.mode_controls.setMaximumWidth(CONTROLS_MAX_WIDTH)
            if was_slim and mode != "upscale":
                total = sum(self.job_splitter.sizes())
                self.job_splitter.setSizes([320, max(1, total - 320)])
            self._fit_recolor_controls()

    def _arrange_export_menu(self) -> None:
        """The shown mode's own output first, then every other one."""

        order = [key for key in self.export_actions if key != "package"]
        if self.job.mode in order:
            order.remove(self.job.mode)
            order.insert(0, self.job.mode)
        self.export_menu.clear()
        self.export_menu.addAction(self.export_actions[order[0]])
        self.export_menu.addSeparator()
        for key in order[1:]:
            self.export_menu.addAction(self.export_actions[key])
        self.export_menu.addSeparator()
        self.export_menu.addAction(self.export_actions["package"])
        matcher = created_tool_widget(self.matcher_container) if hasattr(self, "matcher_container") else None
        building = self.job.mode == "replace"
        self.export_actions["replace"].setText("Build Replacement Mod" if building else "Replacement Mod...")
        self.export_actions["replace"].setEnabled(
            not building or (matcher is not None and matcher.build_package_button.isEnabled()))

    def _export_replacement_mod(self) -> None:
        """In Replace this builds the package; from another mode it opens the matches first."""

        matcher = created_tool_widget(self.matcher_container)
        if self.job.mode == "replace" and matcher is not None:
            matcher.build_package_button.click()
        else:
            self.show_texture_review(operation="replacement")

    def _export_pbr_set(self) -> None:
        self.set_texture_mode("pbr_studio")
        self.ensure_pbr_studio_widget()._export_dialog()

    def _show_asset_in_pbr_studio(self, *, chosen: bool = False) -> None:
        """PBR Studio opens on the texture picked in the list; a set already painted on stays."""

        asset = self.job.assets.get(self.job.active_asset_key)
        if asset is not None and asset.source_path is not None:
            entry = asset.original_entry
            self.ensure_pbr_studio_widget().show_texture(
                asset.source_path, chosen=chosen, archives=self._loaded_archives(),
                game_path=getattr(entry, "path", "") or asset.source_binding.archive_relative_path,
            )

    def _loaded_archives(self):
        """The loaded archive catalogue, for a worker to open; None when none is loaded."""

        from cdmw.core.archive_resident_index import ResidentArchiveSource

        service = getattr(getattr(self.shell, "archive", None), "archive_catalogue_service", None)
        root = getattr(getattr(service, "current_session", None), "package_root", "")
        return ResidentArchiveSource.capture(service, root) if root else None

    def _open_upscale_controls(self) -> None:
        """The short path is what Upscale opens on, so its section is open the first time."""

        if not getattr(self, "_upscale_controls_opened", False):
            self._upscale_controls_opened = True
            self.chainner_section.set_expanded(True)

    def upscale_sidebar_stacked(self) -> bool:
        """True when the Upscale controls sit above the preview instead of beside it."""

        return self.job_splitter.orientation() == Qt.Vertical

    def _fit_recolor_controls(self) -> None:
        """Recolor's controls are never narrower than their texts, at any text size."""

        body = getattr(self._recolor_controls, "controls_body", None)
        if self.job.mode != "recolor" or body is None:
            return
        width = body.minimumSizeHint().width() + body.style().pixelMetric(QStyle.PM_ScrollBarExtent)
        self.mode_controls.setMinimumWidth(max(CONTROLS_MIN_WIDTH, width))
        self.mode_controls.setMaximumWidth(max(CONTROLS_MAX_WIDTH, width))

    def _fit_upscale_sidebar(self) -> None:
        if not hasattr(self, "job_splitter"):
            return
        splitter = self.job_splitter
        sidebar = splitter.widget(0)
        if self.job.mode != "upscale":
            # The other modes keep their side-by-side layout.
            if splitter.orientation() != Qt.Horizontal:
                splitter.setOrientation(Qt.Horizontal)
            self._fit_recolor_controls()
            return
        if splitter.width() <= 0 or not sum(splitter.sizes()):
            return
        scroll = self.upscale_controls
        required_width = (
            self.left_panel.minimumSizeHint().width()
            + scroll.style().pixelMetric(QStyle.PM_ScrollBarExtent)
            + 2 * scroll.frameWidth()
        )
        preview_minimum = self.preview_stack.minimumSizeHint()
        # The page's width is the same in both orientations, so the choice depends only on
        # the controls and the page, and cannot flip back and forth.
        side_by_side = required_width + splitter.handleWidth() + preview_minimum.width() <= splitter.width()
        orientation = Qt.Horizontal if side_by_side else Qt.Vertical
        if splitter.orientation() != orientation:
            splitter.setOrientation(orientation)
        sizes = splitter.sizes()
        available = sum(sizes)
        if side_by_side:
            sidebar.setMaximumWidth(max(CONTROLS_MAX_WIDTH, required_width))
            # As wide as the controls need; the picture gets the rest.
            width = min(max(CONTROLS_WIDTH, required_width),
                        max(sidebar.minimumWidth(), available - preview_minimum.width()))
            if sizes[0] != width:
                splitter.setSizes([width, available - width])
            return
        # Stacked: the controls take the page's full width above the preview, which keeps
        # at least its minimum height; the controls scroll down, never sideways.
        sidebar.setMaximumWidth(QWIDGETSIZE_MAX)
        height = max(available // 2, available - preview_minimum.height())
        if sizes[0] != height:
            splitter.setSizes([height, available - height])

    def activate_texture_alias(self, key: str) -> None:
        mode = TEXTURE_TOOL_ALIASES.get(key, self.job.mode)
        if mode == "review":
            self.show_texture_review(operation="replacement")
        else:
            self.set_texture_mode(mode)

    def _choose_texture_sources(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add Textures", "", "Textures (*.dds *.png *.tga *.tif *.tiff *.bmp *.jpg *.jpeg)",
        )
        self.open_texture_sources([Path(path) for path in paths])

    def open_texture_sources(self, paths, *, binding=None) -> None:
        pending = {_source_key(path) for path, _ in self._pending_texture_sources}
        for path in paths:
            source = Path(path).expanduser().resolve()
            source_binding = binding or TextureEditorSourceBinding(source_path=str(source))
            if not source_binding.source_identity_path:
                # The opened document keeps this, so it joins its own row however its path is written.
                source_binding = replace(source_binding, source_identity_path=str(source))
            self.job.add_source(source, source_binding)
            if _source_key(source) not in pending:
                self._pending_texture_sources.append((source, source_binding))
                pending.add(_source_key(source))
        self._refresh_texture_assets()
        self._with_texture_editor(lambda _editor: self._queue_next_texture_source())

    def _queue_next_texture_source(self) -> None:
        QTimer.singleShot(0, self, self._open_next_texture_source)

    def _open_next_texture_source(self) -> None:
        if self.job.busy or self.job.mode == "replace":
            return
        editor = created_tool_widget(self.editor_container)
        if editor is None or not hasattr(editor, "job") or editor._busy() or not self._pending_texture_sources:
            return
        path, binding = self._pending_texture_sources.popleft()
        editor.open_source_path(path, binding=binding)
        if editor._task_thread is None:
            self._queue_next_texture_source()

    def _synchronize_texture_job(self) -> None:
        if self._syncing_texture_assets:
            return
        editor = created_tool_widget(self.editor_container)
        if editor is not None and hasattr(editor, "job"):
            self._syncing_texture_assets = True
            try:
                editor._store_active_session()
                self.job.synchronize_sessions(editor._active_session_index)
            finally:
                self._syncing_texture_assets = False
        self._refresh_texture_assets()

    def _refresh_texture_assets(self) -> None:
        self._syncing_texture_assets = True
        self.asset_list.blockSignals(True)
        try:
            self.asset_list.clear()
            for asset in self.job.assets.values():
                binding = asset.source_binding
                target = binding.archive_relative_path or binding.relative_path
                item = QTreeWidgetItem([asset.label, target.replace("\\", "/").rsplit("/", 1)[-1] or "Not set"])
                item.setData(0, Qt.UserRole, asset.key)
                item.setCheckState(0, Qt.Checked if asset.key in self.job.selected else Qt.Unchecked)
                item.setToolTip(0, "\n".join(dict.fromkeys(text for text in (target, str(asset.source_path or "")) if text)))
                item.setData(1, Qt.UserRole, target)
                item.setToolTip(1, target or "The game file this texture replaces. Choose it under Replace.")
                self.asset_list.addTopLevelItem(item)
                if asset.key == self.job.active_asset_key:
                    self.asset_list.setCurrentItem(item)
        finally:
            self.asset_list.blockSignals(False)
            self._syncing_texture_assets = False
        # A second column of the same names only cuts both; it is there when it tells more.
        same = all(self._target_is_the_texture(asset) for asset in self.job.assets.values())
        self.asset_columns.leave_out({1} if same else ())
        self._show_assets_empty_state()
        self._filter_texture_assets()

    @staticmethod
    def _target_is_the_texture(asset) -> bool:
        """True when the game file has the name the texture is listed under."""

        binding = asset.source_binding
        target = (binding.archive_relative_path or binding.relative_path).replace("\\", "/").rsplit("/", 1)[-1]
        name = str(asset.label).replace("\\", "/").rsplit("/", 1)[-1]
        return bool(target) and name.casefold() in (target.casefold(), target.rsplit(".", 1)[0].casefold())

    def _show_assets_empty_state(self) -> None:
        empty = not self.job.assets
        self.assets_switch.set_empty(empty)
        self.add_texture_button.setVisible(not empty)  # the empty state has the same button

    def _filter_texture_assets(self, *_args) -> None:
        needle = self.asset_search.text().strip().casefold()
        for index in range(self.asset_list.topLevelItemCount()):
            item = self.asset_list.topLevelItem(index)
            named = f"{item.text(0)} {item.data(1, Qt.UserRole)}".casefold()
            item.setHidden(bool(needle and needle not in named))

    def _change_texture_selection(self, item, _column) -> None:
        if self._syncing_texture_assets:
            return
        key = item.data(0, Qt.UserRole)
        if key not in self.job.assets:
            return
        if item.checkState(0) == Qt.Checked:
            self.job.selected.add(key)
        else:
            self.job.selected.discard(key)

    def _remove_texture_asset(self) -> None:
        self.remove_texture_assets((self.job.active_asset_key,))

    def _show_texture_when_free(self, key: str) -> None:
        """Open the chosen texture once a running save or export has finished with the current one."""
        editor = created_tool_widget(self.editor_container)
        if key != self._waiting_texture_key:
            return
        if editor is not None and editor._busy():
            QTimer.singleShot(50, self, lambda: self._show_texture_when_free(key))
            return
        self._waiting_texture_key = ""
        for index in range(self.asset_list.topLevelItemCount()):
            item = self.asset_list.topLevelItem(index)
            if item.data(0, Qt.UserRole) == key:
                if self.asset_list.currentItem() is not item:
                    self.asset_list.setCurrentItem(item)
                else:
                    self._select_texture_asset(item)
                return

    def _select_texture_asset(self, item, _previous=None) -> None:
        if self._syncing_texture_assets or item is None:
            return
        asset = self.job.assets.get(item.data(0, Qt.UserRole))
        if asset is None:
            return
        if self.job.mode == "replace":
            self.job.active_asset_key = asset.key
            return
        if self.job.mode == "pbr_studio":
            self.job.active_asset_key = asset.key
            self._show_asset_in_pbr_studio(chosen=True)
            return
        editor = created_tool_widget(self.editor_container)
        self._waiting_texture_key = ""
        if editor is not None and hasattr(editor, "job") and editor._busy():
            self._waiting_texture_key = asset.key
            self._show_texture_when_free(asset.key)
            return
        if editor is not None and hasattr(editor, "set_workspace_mode"):
            editor.set_workspace_mode(self.job.mode)
        self.job.active_asset_key = asset.key
        target = asset.package_target
        if target is not None and target.target_kind == "material_color":
            self.material_target_label.setText(f"{target.game_path}\n{target.parameter_name}: {target.current_value}")
            self.preview_stack.setCurrentWidget(self.material_target_label)
        else:
            self.preview_stack.setCurrentWidget(self.editor_container)
            if asset.session is not None:
                def select(editor):
                    editor._store_active_session()
                    editor._load_session_index(self.job.sessions.index(asset.session))
                self._with_texture_editor(select)
            elif asset.source_path is not None:
                self.open_texture_sources([asset.source_path], binding=asset.binding)
            elif target is not None:
                self._with_texture_editor(lambda editor: self.open_texture_package_asset(asset, editor))
        recolor = created_tool_widget(self.recolor_container)
        if recolor is not None:
            recolor._handle_target_selection_changed()

    def _choose_texture_mod(self, _checked=False, *, source=None) -> None:
        self.set_texture_mode("recolor")
        if source is None:
            self.recolor_container.when_created(lambda recolor: recolor._browse_source())
        else:
            self.recolor_container.when_created(lambda recolor: recolor.source_path_edit.setText(str(source)))

    def set_recolor_analysis(self, analysis) -> None:
        self.job.recolor_analysis = analysis
        if analysis is None:
            return
        # Rows of the mod before this one go, except textures with changes that are not saved.
        self._drop_recolor_rows([
            key for key, asset in self.job.assets.items()
            if asset.package_target is not None and asset.package_path != Path(analysis.package_path)
            and asset.replacement_item is None
        ])
        for target in analysis.targets:
            identity = f"{analysis.package_path}:{target.game_path}"
            asset = next((item for item in self.job.assets.values()
                          if item.binding.source_identity_path == identity), None)
            if asset is None:
                binding = TextureEditorSourceBinding(
                    launch_origin="recolor_variants", display_name=target.label,
                    source_identity_path=identity, relative_path=target.game_path,
                    archive_relative_path=target.game_path, original_dds_format=target.dds_format,
                    texture_type=target.texture_type, semantic_subtype=target.semantic_subtype,
                )
                asset = TextureJobAsset(None, binding, package_target=target)
                self.job.assets[asset.key] = asset
                if target.editable:
                    self.job.selected.add(asset.key)
            else:
                asset.package_target = target
            asset.package_path = Path(analysis.package_path)
        self._refresh_texture_assets()
        self._select_recolorable_asset(Path(analysis.package_path))

    def _drop_recolor_rows(self, keys) -> None:
        """Take rows off the list together with their open textures; unsaved changes keep theirs."""

        editor = created_tool_widget(self.editor_container)
        opened = {id(self.job.assets[key].session) for key in keys if self.job.assets[key].session is not None}
        closing: set[int] = set()
        if opened and editor is not None and hasattr(editor, "unsaved_sessions") and not editor._busy():
            closing = opened - {id(session) for session in editor.unsaved_sessions()}
        self._syncing_texture_assets = True
        try:
            if closing:
                editor._close_document_tabs(
                    [index for index, session in enumerate(self.job.sessions) if id(session) in closing]
                )
        finally:
            self._syncing_texture_assets = False
        for key in keys:
            session = self.job.assets[key].session
            if session is not None and id(session) not in closing:
                continue
            del self.job.assets[key]
            self.job.selected.discard(key)
            if self.job.active_asset_key == key:
                self.job.active_asset_key = ""

    def _select_recolorable_asset(self, package_path: Path) -> None:
        """Show a texture of the mod that was just analyzed, so its recolor can be previewed at once."""

        active = self.job.assets.get(self.job.active_asset_key)
        if active is not None and active.package_path == package_path:
            return
        for index in range(self.asset_list.topLevelItemCount()):
            item = self.asset_list.topLevelItem(index)
            asset = self.job.assets.get(item.data(0, Qt.UserRole))
            if asset is not None and asset.package_path == package_path and asset.package_target.editable:
                self.asset_list.setCurrentItem(item)
                return

    def show_texture_result_preview(self, source_image, result_image) -> None:
        if self.job.mode != "recolor":
            return
        self.preview_stack.setCurrentWidget(self.editor_container)
        self._with_texture_editor(lambda editor: editor.show_workspace_preview(source_image, result_image))

    def _open_independent_texture_package(self) -> None:
        dialog = getattr(self, "_texture_package_dialog", None)
        if dialog is None or dialog._closed:
            from cdmw.ui.texture_workflow.independent_package_dialog import IndependentTexturePackageDialog
            dialog = IndependentTexturePackageDialog(
                self.shell._shared_new_item_controller(),
                self.archive.archive_package_root_edit.text(), self,
            )
            self._texture_package_dialog = dialog
            asset = self.job.assets.get(self.job.active_asset_key)
            if asset is not None:
                if asset.source_binding.archive_relative_path:
                    dialog.texture_filter.setText(asset.source_binding.archive_relative_path)
                if asset.source_path is not None and Path(asset.source_path).suffix.lower() == ".dds":
                    dialog.replacement.setText(str(asset.source_path))
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def show_texture_review(self, _checked=False, *, operation: str | None = None) -> None:
        if (operation or self.job.mode) in {"replace", "replacement"}:
            if self._review_dialog is not None:
                self._review_dialog.hide()
            self.set_texture_mode("replace")
            return
        self._synchronize_texture_job()
        if self._review_dialog is None:
            self._build_texture_review()
        key = operation or self.job.mode
        index = self.export_operation.findData(key)
        if index >= 0:
            self.export_operation.setCurrentIndex(index)
        self._review_dialog.show()
        self._review_dialog.raise_()
        self._review_dialog.activateWindow()

    def _build_texture_review(self) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("layout_cdmw_ui_texture_workflow_workspace_ui__build_texture_review_dialog")
        dialog.setWindowTitle("Export Textures")
        dialog.resize(1050, 730)
        layout = QVBoxLayout(dialog)
        self.export_operation = QComboBox()
        for label, key in (("Edited texture", "edit"), ("Replacement matches", "replacement"),
                           ("Recolor package", "recolor"), ("Upscale package", "upscale")):
            self.export_operation.addItem(label, key)
        layout.addWidget(self.export_operation)
        self.export_pages = QStackedWidget()
        self.editor_export_page = QWidget()
        edit_layout = QVBoxLayout(self.editor_export_page)
        def add_editor_export_controls(editor):
            if hasattr(editor, "native_export_controls"):
                edit_layout.insertWidget(0, editor.native_export_controls)
                editor.native_export_controls.show()
        self.editor_container.when_created(add_editor_export_controls)
        build_mod = QPushButton("Build a Mod with These Textures")
        build_mod.setToolTip("Replace matches each texture to its game file and writes the mod package.")
        build_mod.clicked.connect(lambda: self.show_texture_review(operation="replacement"))
        edit_layout.addWidget(build_mod)
        for label, method in (("Export PNG", "save_flattened_png_dialog"),
                              ("Save Project", "save_project_dialog")):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, name=method: self._with_texture_editor(lambda editor: getattr(editor, name)()))
            edit_layout.addWidget(button)
        edit_layout.addStretch(1)
        self.export_pages.addWidget(self.editor_export_page)
        self.export_pages.addWidget(QLabel("Open Replace to match textures and build a mod package."))
        self.recolor_export_page = QWidget()
        self.recolor_export_layout = QVBoxLayout(self.recolor_export_page)
        self.export_pages.addWidget(self.recolor_export_page)
        def add_recolor_export_controls(recolor):
            self.recolor_export_layout.addWidget(recolor.export_controls)
            recolor.export_controls.show()
        self.recolor_container.when_created(add_recolor_export_controls)
        self.export_pages.addWidget(self.upscale_export_controls)
        layout.addWidget(self.export_pages, stretch=1)
        self.export_operation.currentIndexChanged.connect(self._select_texture_export)
        self._review_dialog = dialog
        self._select_texture_export(0)

    def _select_texture_export(self, index: int) -> None:
        self.export_pages.setCurrentIndex(index)
        key = self.export_operation.itemData(index)
        if key == "replacement":
            self.show_texture_review(operation="replacement")
        elif key == "recolor":
            self.recolor_container.request_widget()


#: The asset list's empty state (P11 step 6).
TEXTURES_EMPTY_TEXT = "Add the textures you want to edit, recolor or upscale, from files or from a mod."
