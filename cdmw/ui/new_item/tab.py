"""Create New Item: the tab that composes the seven panels around one controller.

The tab is thin on purpose. It reads the archive list off the shell window, hands it
to the controller for the one-time snapshot, mounts the panels once that snapshot is
ready, and forwards two requests it cannot fulfil itself: importing a model (the shell
owns Import Mesh) and installing (the shell owns the mutation service and the
confirmation). It never touches the archives.
"""

from __future__ import annotations

from pathlib import Path
from datetime import datetime
import time
from typing import Callable, Iterable, Optional

from PySide6.QtCore import QEvent, Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.models import (
    ArchiveEntry,
    ModelPreviewRenderSettings,
    clamp_archive_performance_settings,
    clamp_model_preview_render_settings,
)
from cdmw.domain.new_item.spec import ModelSource
from cdmw.services.cache_layout import runtime_cache_layout
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.new_item_service import NewItemService
from cdmw.ui.new_item.controller import NewItemStudioController
from cdmw.ui.new_item.panels_identity import IdentityPanel
from cdmw.ui.new_item.panels_model import ModelPanel
from cdmw.ui.new_item.panels_output import OutputPanel
from cdmw.ui.new_item.panels_perks import PerksPanel
from cdmw.ui.new_item.panels_placement import PlacementPanel
from cdmw.ui.new_item.panels_stats import StatsPanel
from cdmw.ui.new_item.panels_template import TemplatePanel
from cdmw.ui.new_item.read_failure import ArchiveReadFailurePanel
from cdmw.ui.new_item.recent_items import RecentItemsKeeper
from cdmw.ui.new_item.state import stats_summary
from cdmw.ui.new_item.ui_kit import BLOCK, EDIT, OK, WARN, NoteLabel, note, step_style, tinted
from cdmw.ui.new_item.workflow_header import WorkflowHeader, WorkflowStepState


#: the left rail: the step list and the item so far, and how many characters one of its lines holds
RAIL_WIDTH = 300
RAIL_CHARS = 40
#: How often, and how many times, an opened page looks whether Browse Archives has loaded.
_OPEN_READ_WAIT_MS = 500
_OPEN_READ_WAITS = 120
_GAME_COMPATIBILITY_FEATURE = "new_item_archive_snapshot"
_PAPPT_LAYOUT_ERROR_PREFIX = "unsupported part-prefab table layout"


def _window_package_root(window: object) -> str:
    """The game folder the shell's Archive Browser points at, if the window has one."""

    edit = getattr(getattr(window, "archive", None), "archive_package_root_edit", None)
    text = getattr(edit, "text", None)
    if callable(text):
        try:
            return str(text() or "")
        except Exception:  # noqa: BLE001 - a half-built window is not a reason to raise
            return ""
    return str(getattr(window, "archive_package_root", "") or "")


def _workflow_step_for_issue(issue: object) -> int:
    """Return the guided step that owns one existing validation issue."""

    code = str(getattr(issue, "code", "") or "").casefold()
    field = str(getattr(issue, "field", "") or "").casefold()
    if code == "template.no_stat_block":
        return 3
    if code == "template.no_owned_stems":
        return 2
    if code == "placement.price_missing":
        return 3
    if code.startswith("template.") or field == "template_key":
        return 0
    if (
        code.startswith(("model", "variant", "body_visibility", "glow", "translucency", "shader", "surface", "icon", "template.placement"))
        or field in {
            "model",
            "variants",
            "dyes",
            "texture_overrides",
            "glow",
            "glow_parts",
            "translucency",
            "shader_controls",
            "surface_settings",
            "body_visibility",
            "icon",
            "icon_source_path",
            "template_transform",
        }
    ):
        return 2
    if (
        code.startswith(("stat.", "buy_price.", "price.", "max_stack.", "enhancement.", "slots.", "socket", "bonus"))
        or field in {
            "stat_edits",
            "buy_price_edits",
            "price_edits",
            "max_stack_count",
            "item_tier",
            "required_level",
            "max_durability",
            "item_settings",
            "stat_settings",
            "inventory_settings",
            "definition_settings",
            "behavior_settings",
            "table_edits",
            "cdpatch_companions",
            "enhancement",
            "socket_items",
            "socket_slots",
            "equipment_bonuses",
        }
    ):
        return 3
    if code.startswith("effect.") or field in {
        "effect",
        "effect_scale",
        "effect_offset",
        "effect_rotation_degrees",
        "effect_look",
    }:
        return 4
    if code.startswith(("placement.", "item_groups.", "rewards.")) or field in {"placement", "item_groups", "reward_acquisitions", "recipes"}:
        return 5
    return 1


class NewItemStudioTab(QWidget):
    """Clone an equipment item into a brand-new one: identity, model, icon, stats, perks, shop, output."""

    status_message_requested = Signal(str, bool)
    open_archive_entry_requested = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        window: object = None,
        service: Optional[NewItemService] = None,
        controller: Optional[NewItemStudioController] = None,
        get_archive_entries: Optional[Callable[[], Iterable[ArchiveEntry]]] = None,
        get_package_root: Optional[Callable[[], str]] = None,
        effect_dirty_prompt: Optional[Callable[[], str]] = None,
    ) -> None:
        super().__init__(parent)
        self._applying_step_style = False
        self._window = window
        self._opened_at = time.monotonic()
        self._last_preview_message = ""
        self._get_entries = get_archive_entries or (lambda: getattr(getattr(window, "archive", None), "archive_entries", None) or ())
        self._get_package_root = get_package_root or (lambda: _window_package_root(window))
        self._effect_dirty_prompt = effect_dirty_prompt or self._prompt_for_staged_effect
        self.controller = controller or NewItemStudioController(service=service, parent=self)
        catalogue_service = getattr(getattr(window, "archive", None), "archive_catalogue_service", None)
        if catalogue_service is not None:
            from cdmw.ui.new_item.template_preview_dependencies import TemplatePreviewDependencies

            self.controller._template_preview_dependencies = TemplatePreviewDependencies(catalogue_service, self.controller)
        cache_root = getattr(getattr(window, "archive", None), "archive_cache_root", None)
        if cache_root is not None and self.controller.effect_cache_path is None:
            self.controller.effect_cache_path = Path(cache_root) / "index" / "effect_catalogue_v1.json"
        self._pending_template: Optional[int] = None
        self._pending_model_import: Optional[Path] = None
        #: an item package from Drafts & Mods, opened once its template is committed
        self.recent_items: Optional[RecentItemsKeeper] = None
        self._pending_package = None
        #: whether that package's own template request was issued (not just queued)
        self._pending_package_requested = False
        self._panels_built = False
        self._pending_part_editor_tool: str = ""
        self._panel_mount_steps = None
        self._panel_mount_timer = QTimer(self)
        self._panel_mount_timer.setSingleShot(True)
        self._panel_mount_timer.setInterval(10)
        self._panel_mount_timer.timeout.connect(self._advance_panel_mount)
        self._model_status_host = None
        self._stats_panel = None
        self._perks_panel = None
        self._placement_panel = None
        preview_settings_provider = getattr(getattr(window, "archive", None), "_current_model_preview_render_settings", None)
        self._preview_render_settings: ModelPreviewRenderSettings = clamp_model_preview_render_settings(
            preview_settings_provider() if callable(preview_settings_provider) else None
        )
        archive_settings_provider = getattr(getattr(window, "shell", None), "_current_archive_performance_settings", None)
        self._preview_cache_mode = clamp_archive_performance_settings(
            archive_settings_provider() if callable(archive_settings_provider) else None
        ).native_preview_cache_mode
        self._refreshing_checks = False
        self._effect_staged_dirty = False
        self._model_part_editor_source: object | None = None
        #: the Mesh Editor document holding the import, not the tab strip above it
        self._model_part_editor_widget: object | None = None
        #: the Mesh Editor's document tabs, to show that document again
        self._model_part_editor_documents: object | None = None
        self._model_part_editor_controller: object | None = None
        self._model_part_editor_session_id = ""
        #: the binding whose import is open in Mesh Editor, so a return can select it again
        self._model_part_editor_variant: object | None = None
        #: another component's row is selected while that import is still open there
        self._model_part_editor_parked = False
        self._reapply_after_model_part_edit = False
        #: the import whose placement is applied again once the controller is idle
        self._model_apply_after_part_edit: object | None = None
        self._current_step = 0
        self._syncing_step = False
        #: the page opened while Browse Archives was still loading its list
        self._reading_waits = False

        self._status = QLabel("Create New Item reads the item, string, store, group and language tables once, then plans a new item against them.")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.setAlignment(Qt.AlignCenter)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setVisible(False)
        self._read_button = QPushButton("Read the archives")
        self._read_button.setProperty("newItemPrimary", True)
        self._read_button.clicked.connect(self.start_snapshot)
        self._update_button = QPushButton("Check mods for game updates...")
        self._update_button.clicked.connect(self._update_mods)
        self.controller.busy_changed.connect(self._update_button.setDisabled)
        self._bootstrap = QWidget()
        boot = QVBoxLayout(self._bootstrap)
        boot.setContentsMargins(24, 24, 24, 24)
        boot.addStretch(1)
        boot.addWidget(self._status)
        boot.addWidget(self._progress)
        boot.addWidget(self._read_button, alignment=Qt.AlignHCenter)
        boot.addWidget(self._update_button, alignment=Qt.AlignHCenter)
        from cdmw import constants
        self._update_button.setVisible(constants.MOD_FOLDER_TOOLS_ENABLED)  # Updating mod folders belongs to DMM.
        boot.addStretch(1)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.addWidget(self._bootstrap, 1)
        self._read_failure = ArchiveReadFailurePanel(self)
        self._layout.insertWidget(0, self._read_failure)
        self.controller.log_message.connect(self._read_failure.capture_progress)
        # The activity drawer needs a document before Output exists. Keep one
        # bounded document for bootstrap, preview, indexing, and output messages.
        self.log = QPlainTextEdit(self)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.log.hide()
        self.controller.log_message.connect(self._append_log)
        self.controller.template_changed.connect(self._log_template_selected)
        self.controller.template_changed.connect(self._resume_pending_model_import)
        self.controller.template_changed.connect(self._resume_pending_package)
        self.controller.template_failed.connect(self._drop_failed_pending_package)
        self.controller.effect_catalogue_failed.connect(self._log_effect_failure)
        self._append_log("Create New Item opened. Read the archives to begin.")

        self.controller.snapshot_ready.connect(self._snapshot_ready)
        self.controller.snapshot_failed.connect(self._snapshot_failed)
        self.controller.status_message.connect(self.status_message_requested.emit)
        self.controller.busy_changed.connect(self._bootstrap_busy_changed)
        self.controller.busy_changed.connect(self._apply_placement_after_model_part_edit)
        self.controller.log_message.connect(self._status.setText)
        # Settings may not be built yet (it loads on first visit): connect once it is,
        # instead of building it here.
        settings_tab = getattr(getattr(window, "shell", None), "settings_tab", None)
        when_created = getattr(type(settings_tab), "when_created", None)
        if callable(when_created):
            settings_tab.when_created(self._follow_settings_tab)
        elif settings_tab is not None:
            self._follow_settings_tab(settings_tab)
        # Data-only startup preloading may have finished before this tool exists.
        # Resume on the next GUI turn, after the presentation owns the workflow.
        QTimer.singleShot(0, self, self._resume_preloaded_snapshot)

    # ------------------------------------------------------------------ bootstrap

    def _follow_settings_tab(self, settings_tab) -> None:
        for name, slot in (
            ("model_preview_settings_changed", self.set_preview_render_settings),
            ("archive_performance_settings_changed", self.set_archive_performance_settings),
        ):
            signal = getattr(settings_tab, name, None)
            if signal is not None:
                signal.connect(slot)

    def _resume_preloaded_snapshot(self) -> None:
        if self.controller._shutdown_requested or self._panels_built or self._panel_mount_steps is not None:
            return
        if self.controller.snapshot is not None:
            self._snapshot_ready()
        elif self.controller._snapshot_error and not self.controller.busy:
            self._snapshot_failed(self.controller._snapshot_error)
        elif self.controller.busy and self._read_button.isEnabled():
            self._read_button.setEnabled(False)
            self._bootstrap_busy_changed(True)

    def _append_log(self, message: str) -> None:
        message = str(message)
        self.log.appendPlainText(f"[{datetime.now():%H:%M:%S}] {message}")
        recorder = getattr(self._window, "_set_last_active_operation", None)
        if callable(recorder):
            recorder(
                "new_item", message=message,
                elapsed_seconds=round(time.monotonic() - self._opened_at, 3),
                template_key=self.controller.draft.template_key,
            )

    def _log_template_selected(self, key) -> None:
        self._append_log(f"Selected template {key}.")

    def _log_effect_failure(self, message: str) -> None:
        self._append_log(f"Effect indexing failed: {message}")

    def _log_preview_status(self, message: str) -> None:
        if message and message != self._last_preview_message:
            self._append_log(f"Preview: {message}")
        self._last_preview_message = message

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - QWidget API
        super().changeEvent(event)
        if event.type() in {
            QEvent.Type.ApplicationPaletteChange,
            QEvent.Type.PaletteChange,
        }:
            self._apply_step_style()

    def _apply_step_style(self) -> None:
        if getattr(self, "_applying_step_style", False):
            return
        stylesheet = step_style(self.palette())
        if self.styleSheet() == stylesheet:
            return
        self._applying_step_style = True
        try:
            self.setStyleSheet(stylesheet)
        finally:
            self._applying_step_style = False

    def set_preview_render_settings(self, settings: object | None) -> None:
        self._preview_render_settings = clamp_model_preview_render_settings(settings)
        model_panel = getattr(self, "model_panel", None)
        if model_panel is not None:
            model_panel.preview.set_render_settings(self._preview_render_settings)
        context = getattr(self.controller, "_template_preview_context", None)
        if context is not None:
            context["render_settings"] = self._preview_render_settings
        perks = getattr(self, "_perks_panel", None)
        if perks is not None and perks.effects_workspace.placement is not None:
            perks.effects_workspace.placement.set_render_settings(self._preview_render_settings)

    def set_archive_performance_settings(self, settings: object | None) -> None:
        self._preview_cache_mode = clamp_archive_performance_settings(settings).native_preview_cache_mode
        model_panel = getattr(self, "model_panel", None)
        if model_panel is not None:
            model_panel.preview.set_cache_mode(self._preview_cache_mode)
        context = getattr(self.controller, "_template_preview_context", None)
        if context is not None:
            context["cache_mode"] = self._preview_cache_mode

    def _game_package_root(self) -> Optional[Path]:
        root_text = str(self._get_package_root() or "").strip()
        return Path(root_text) if root_text else None

    def _record_snapshot_game_compatibility(self) -> None:
        recorder = getattr(self._window, "_record_game_feature_compatibility", None)
        package_root = self._game_package_root()
        if callable(recorder) and package_root is not None:
            recorder(package_root, _GAME_COMPATIBILITY_FEATURE)

    def _snapshot_game_update_note(self, message: str) -> str:
        if not str(message or "").casefold().startswith(_PAPPT_LAYOUT_ERROR_PREFIX):
            return ""
        evidence_provider = getattr(self._window, "_game_update_feature_error_evidence", None)
        package_root = self._game_package_root()
        if not callable(evidence_provider) or package_root is None:
            return ""
        if not evidence_provider(package_root, _GAME_COMPATIBILITY_FEATURE):
            return ""
        return self.tr("Game update detected via CrimsonDesert.exe hash.")

    def _bootstrap_busy_changed(self, busy: object) -> None:
        """The bootstrap's own progress bar, while the archives are being read.

        Only until the panels replace the bootstrap, which is deleted then -- and this
        signal goes on firing for every operation after it: an import, a plan, an install.
        A lambda used to do this, and a lambda has no receiver for Qt to disconnect when
        the widget dies, so `setVisible` was still called on a deleted C++ object. It was
        called whatever the flag said, too, because the flag was inside the argument.
        """

        if self._panels_built:
            return
        progress = getattr(self, "_progress", None)
        if progress is None:
            return
        try:
            progress.setVisible(bool(busy) or self._panel_mount_steps is not None)
        except RuntimeError:
            # deleted between the check and the call; there is nothing left to show
            self._progress = None

    def read_on_open(self, *, waited: int = 0) -> None:
        """Read the archives by itself when the page opens; Try again stays for a failed read."""

        if (self.controller.ready or self.controller.busy or self.controller._snapshot_error
                or self._panels_built or self._panel_mount_steps is not None
                or self.controller._shutdown_requested or self._reading_waits and not waited):
            self._reading_waits = False
            return
        if not tuple(self._get_entries() or ()):
            root_text = str(self._get_package_root() or "").strip()
            if not root_text or not Path(root_text).is_dir():
                self._reading_waits = False
                return  # The button says what is missing once it is clicked.
            catalogue = getattr(getattr(self._window, "archive", None), "archive_catalogue_service", None)
            if catalogue is not None and waited < _OPEN_READ_WAITS:
                from cdmw.core.archive_resident_index import ResidentArchiveSource

                if ResidentArchiveSource.capture(catalogue, Path(root_text)) is None:
                    # Browse Archives is still loading: use its list instead of reading
                    # every archive a second time beside it.
                    self._reading_waits = True
                    self._status.setText("Waiting for Browse Archives to finish loading the game archives...")
                    self._progress.setVisible(True)
                    QTimer.singleShot(_OPEN_READ_WAIT_MS, self, lambda: self.read_on_open(waited=waited + 1))
                    return
        self._reading_waits = False
        self.start_snapshot()

    def start_snapshot(self) -> None:
        if self.controller.busy or self._panel_mount_steps is not None or self.controller._shutdown_requested:
            return
        self._read_failure.begin()
        self.controller.log_message.emit("Reading archives for New Item...")
        entries = tuple(self._get_entries() or ())
        package_root: Optional[Path] = None
        if not entries:
            # the shell's catalogue backend shows the browser without filling the legacy
            # entry list; the studio then lists the archives itself from the package root
            root_text = str(self._get_package_root() or "").strip()
            if not root_text or not Path(root_text).is_dir():
                self._snapshot_failed("The archive list is empty and no game folder is set. Set the game folder in Browse Archives first, then come back.")
                return
            package_root = Path(root_text)
        if not self._panels_built:
            self._read_button.setEnabled(False)
            self._progress.setVisible(True)
            if entries:
                self._status.setText(f"Reading the tables from {len(entries):,} archive entries...")
            else:
                self._status.setText(f"Listing the archives under {package_root}, then reading the tables...")
        entries_by_normalized_path = getattr(self._window, "archive_entries_by_normalized_path", None)
        entries_by_basename = getattr(self._window, "archive_entries_by_basename", None)
        entries_by_extension = getattr(self._window, "archive_entries_by_extension", None)
        from cdmw.core.archive_resident_index import ResidentArchiveSource
        from cdmw.services.settings_service import read_ignored_archive_folders
        catalogue_service = getattr(getattr(self._window, "archive", None), "archive_catalogue_service", None)
        resident_source = (ResidentArchiveSource.capture(catalogue_service, package_root)
                           if package_root is not None else None)
        settings = getattr(getattr(self._window, "shell", None), "settings", None) or getattr(self._window, "settings", None)
        extra_ignored = (
            {"ignored_folders": read_ignored_archive_folders(settings), "use_default_ignored_folders": False}
            if settings is not None else {}
        )
        if not self.controller.start_snapshot(
            entries,
            package_root=package_root,
            entries_by_normalized_path=entries_by_normalized_path,
            entries_by_basename=entries_by_basename,
            entries_by_extension=entries_by_extension,
            native_preview_core_cache_root=(
                self._native_preview_core_cache_root() if self._preview_cache_mode != "off" else None
            ),
            preview_render_settings=self._preview_render_settings,
            resident_source=resident_source,
            **extra_ignored,
        ):
            if not self._panels_built:
                self._read_button.setEnabled(True)
                self._progress.setVisible(False)

    def _snapshot_failed(self, message: str) -> None:
        self._append_log(f"Archive read failed: {message}")
        update_note = self._snapshot_game_update_note(message)
        if update_note:
            message = f"{message}\n\n{update_note}"
        self._read_failure.show_failure(message, game_root=str(self._get_package_root() or ""))
        if self._panels_built:
            self.output_panel.append_log(f"The archives could not be read for a new item.\n\n{message}")
            self.status_message_requested.emit(message, True)
            return
        self._progress.setVisible(False)
        self._read_button.setEnabled(True)
        self._read_button.setText("Try again")
        self._status.setText(f"The archives could not be read for a new item.\n\n{message}")

    def _snapshot_ready(self) -> None:
        if self.controller._shutdown_requested:
            return
        self._read_failure.clear()
        self._append_log("Preparing the New Item workspace...")
        self._record_snapshot_game_compatibility()
        if self._panels_built:
            self.template_panel._refresh_matches()
            if self._stats_panel is not None:
                self._stats_panel.rebuild()
            if self._perks_panel is not None:
                self._perks_panel._refresh_all()
            if self._placement_panel is not None:
                self._placement_panel._refresh_stores()
            # The install changes group membership, not the catalogue; keep its Qt item wrappers.
            self.identity_panel.reseed_suggested_name()
            self.identity_panel.refresh_issues()
            self._refresh_summary()
            self.controller.start_effect_index()
            return
        try:
            self.controller.log_message.disconnect(self._status.setText)
        except (RuntimeError, TypeError):
            pass
        self._mount_panels()

    def _panels_ready(self) -> None:
        self._append_log("New Item workspace ready.")
        # The shell preloads only archive tables. Once this workspace is opened,
        # prepare effect metadata on its own lane before the user reaches Effects.
        self.controller.start_effect_index()
        if self._pending_template is not None:
            key, self._pending_template = self._pending_template, None
            self.template_panel.prefill(key)
        if self._pending_model_import is not None:
            model_path, self._pending_model_import = self._pending_model_import, None
            self.open_model_source(model_path)
        if self._pending_package is not None:
            launch, self._pending_package = self._pending_package, None
            self.continue_item_package(launch)

    def _native_preview_core_cache_root(self) -> Path | None:
        archive_root = getattr(getattr(self._window, "archive", None), "archive_cache_root", None)
        return runtime_cache_layout(archive_root).native_preview_root if archive_root is not None else None

    def set_model_status_host(self, host: QWidget) -> None:
        self._model_status_host = host
        if self._panels_built:
            self.model_panel.set_operation_status_host(host)

    def _mount_panels(self) -> None:
        if self._panels_built or self._panel_mount_steps is not None or self.controller._shutdown_requested:
            return
        self._panel_mount_steps = self._build_panels()
        self._bootstrap_busy_changed(True)
        if self.controller._synchronous:
            # Preserve the explicit synchronous mode used by headless callers.
            while self._panel_mount_steps is not None:
                self._advance_panel_mount()
        else:
            self._panel_mount_timer.start()

    def _advance_panel_mount(self) -> None:
        if self.controller._shutdown_requested or self._panel_mount_steps is None:
            return
        try:
            next(self._panel_mount_steps)
        except StopIteration:
            self._panel_mount_steps = None
            self._panels_ready()
        else:
            if not self.controller._synchronous:
                self._panel_mount_timer.start()

    def _build_step_shell(self) -> None:
        """The step header, an empty page per step, the summary and the footer, hidden."""

        # One guided workspace: the clickable header owns navigation, the current page
        # owns the whole width, and the footer keeps Back / progress / Continue stable.
        self.steps = WorkflowHeader()
        self.steps.setObjectName("new_item_steps")
        self.pages = QStackedWidget()
        # Each page owns its scrolling/responsive splitters. A hidden page's
        # narrow initial layout must not pin the whole window to that height.
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        for _index in range(7):
            self.pages.addWidget(QWidget())

        # The old rail summary remains computed authority. It is hidden and projected
        # onto each header step's tooltip and accessible text instead of taking a column.
        self.summary_box = QGroupBox("Workflow state")
        summary_layout = QVBoxLayout(self.summary_box)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        self.summary = NoteLabel("", parent=self.summary_box)
        self.summary.setObjectName("new_item_summary")
        summary_layout.addWidget(self.summary)
        settled, review, blocked, edited = "OK", tinted("amber"), "Blocked", "Edited"
        self.summary_box.setToolTip(
            f"{settled} settled, {review} wants a decision or an in-game check, "
            f"{blocked} blocks the plan, {edited} differs from the template."
        )
        self.summary_box.setVisible(False)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(8, 0, 8, 0)
        body_layout.setSpacing(0)
        body_layout.addWidget(self.steps)
        body_layout.addWidget(self.pages, 1)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(lambda: self._step_by(-1))
        self.continue_button = QPushButton("Continue")
        self.continue_button.setProperty("newItemPrimary", True)
        self.continue_button.clicked.connect(lambda: self._step_by(+1))
        self.next_button = self.continue_button  # compatibility alias
        footer.addWidget(self.back_button)
        self.step_hint = QLabel("")
        self.step_hint.setObjectName("new_item_step_counter")
        self.step_hint.setAlignment(Qt.AlignCenter)
        footer.addWidget(self.step_hint, 1)
        footer.addWidget(self.continue_button)
        body_layout.addLayout(footer)

        # Attached while still small, and hidden until every panel is in place.
        body.hide()
        self._layout.addWidget(body, 1)
        self._step_body = body

    def _mount_step_page(self, index, panel) -> None:
        old = self.pages.widget(index)
        self.pages.removeWidget(old)
        self.pages.insertWidget(index, self._page_for_panel(index, panel))
        old.deleteLater()

    def _build_panels(self):
        # Keep partially built panels owned and hidden. Each yield gives the
        # shell an event-loop turn before the next constructor or final layout.
        # The step header, the page stack and the footer come first, attached
        # to this tab but hidden: each panel then moves into its page in its own
        # step. Building the stack at the end moved every finished panel three
        # times (into the stack, the stack into the body, the body into the
        # tab), and each move restyled the whole subtree: 1.8 s on the UI
        # thread in one step in the review.
        controller = self.controller
        self._build_step_shell()
        yield
        self.template_panel = TemplatePanel(controller, self)
        self.template_panel.hide()
        self.template_panel.open_archive_entry_requested.connect(self.open_archive_entry_requested.emit)
        self._mount_step_page(0, self.template_panel)
        self.recent_items = RecentItemsKeeper(controller, self)
        self.recent_items.changed.connect(self.template_panel.show_recent)
        self.recent_items.failed.connect(self._recent_items_failed)
        self.template_panel.recent_open_requested.connect(self.open_recent_item)
        self.template_panel.recent_remove_requested.connect(self.recent_items.forget)
        self.recent_items.refresh()
        yield
        self.identity_panel = IdentityPanel(controller, self)
        self.identity_panel.hide()
        self._mount_step_page(1, self.identity_panel)
        yield
        # The Model panel is the largest: it is built a section per step too.
        model_panel = ModelPanel(
            controller, self,
            native_preview_core_cache_root=self._native_preview_core_cache_root(),
            build_in_steps=True,
        )
        model_panel.hide()
        # Until it is complete, a shutdown reaches its preview through this.
        self._model_panel_in_build = model_panel
        for _section in model_panel.remaining_build_steps:
            yield
        self._model_panel_in_build = None
        self.model_panel = model_panel
        if self._model_status_host is not None:
            self.model_panel.set_operation_status_host(self._model_status_host)
        self.model_panel.preview.set_render_settings(self._preview_render_settings)
        self.model_panel.preview.set_cache_mode(self._preview_cache_mode)
        controller._template_preview_context = dict(
            output_root=self.model_panel.preview._output_root,
            native_preview_core_cache_root=self._native_preview_core_cache_root(),
            render_settings=self._preview_render_settings, cache_mode=self._preview_cache_mode,
        )
        self.model_panel.preview.status_changed.connect(self._log_preview_status)
        self.model_panel.set_preview_editable(False)
        self.template_panel.mount_preview(self.model_panel.preview)
        yield
        self._mount_step_page(2, self.model_panel)
        yield
        self.output_panel = OutputPanel(controller, self, settings=getattr(getattr(self._window, "shell", None), "settings", None))
        self.output_panel.hide()
        controller.log_message.disconnect(self.output_panel.append_log)
        self.output_panel._log_binding.set_document(self.log.document())
        self._mount_step_page(6, self.output_panel)
        yield
        self._apply_step_style()
        yield
        controller.model_import_changed.connect(lambda _source: self.identity_panel.refresh_issues())
        controller.model_import_changed.connect(self._refresh_summary)
        controller.model_import_changed.connect(self._model_part_editor_source_changed)
        controller.template_changed.connect(lambda _key: setattr(self, "_pending_part_editor_tool", ""))
        controller.model_placement_changed.connect(self._refresh_summary)
        controller.model_part_edit_finished.connect(self._model_part_edit_finished)
        controller.model_part_edit_failed.connect(self._model_part_edit_failed)
        self.model_panel.keep_physics.toggled.connect(self._refresh_model_part_edit_note)
        self.model_panel.part_editor_open_requested.connect(self._open_model_part_editor)
        self.model_panel.part_editor_tool_requested.connect(self._start_model_part_editor_tool)
        self.model_panel.part_editor_apply_requested.connect(self._use_model_part_editor_changes)
        controller.model_changed.connect(lambda _result: self.identity_panel.refresh_issues())
        self._panels = [self.template_panel, self.identity_panel, self.model_panel,
                        None, None, None, self.output_panel]
        self.steps.currentRowChanged.connect(self._show_step)
        self._step_body.show()
        self._layout.removeWidget(self._bootstrap)
        self._bootstrap.hide()
        self._bootstrap.deleteLater()
        controller.template_changed.connect(self._refresh_summary)
        controller.model_changed.connect(self._refresh_summary)
        controller.plan_ready.connect(self._refresh_summary)
        controller.plan_failed.connect(self._refresh_summary)
        controller.plan_invalidated.connect(self._refresh_summary)
        # The stats tables are deliberately not wired here: every edit on that step
        # invalidates the plan, which refreshes the rail once, after the draft changed.
        # A table's itemChanged fires once per cell it is given, so listening to it ran
        # the summary, and two full validations, once per cell of every rebuild.
        self._panels_built = True
        self._show_step(0)
        self.template_panel._refresh_matches()

    # ------------------------------------------------------------------ steps

    def _page_for_panel(self, index, panel):
        item = self.steps.item(index)
        if item is not None:
            item.setToolTip(panel.toolTip())
        panel.setObjectName("new_item_step")
        panel.setTitle("")
        panel.setProperty("guidedPage", True)
        if index in {1, 2, 4, 5, 6}:
            panel.setProperty("guidedFullHeight", True)
            return panel
        if index == 3:
            # Step 4's tabs hold stretchable perk lists and tables: fill the window
            # and grow with it instead of sitting at the page's preferred height.
            from cdmw.ui.new_item.fill_scroll import FillScrollArea
            page = FillScrollArea()
        else:
            page = QScrollArea()
            page.setWidgetResizable(True)
        page.setFrameShape(QScrollArea.NoFrame)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page.setWidget(panel)
        return page

    @property
    def stats_panel(self):
        return self._ensure_step_panel(3)

    @property
    def perks_panel(self):
        return self._ensure_step_panel(4)

    @property
    def placement_panel(self):
        return self._ensure_step_panel(5)

    def _ensure_step_panel(self, index):
        panel = self._panels[index]
        if panel is not None:
            return panel
        controller = self.controller
        if index == 3:
            panel = self._stats_panel = StatsPanel(controller)
            panel.views.removeTab(panel.views.indexOf(panel.recipes))
            panel.recipes.setParent(panel)
            panel.recipes.hide()
            # Step 4 shows its five tabs; perks, sockets and bonuses mount on first view.
            panel.gameplay_requested.connect(self._mount_step4_gameplay)
            panel.rebuild()
        elif index == 4:
            panel = self._perks_panel = PerksPanel(controller)
            panel.use_effect.toggled.connect(self._refresh_summary)
            panel.effect.currentIndexChanged.connect(self._refresh_summary)
            panel.own_perks.toggled.connect(self._refresh_summary)
            panel.effects_workspace.staged_changed.connect(self._effect_staged_changed)
            # Step 5 is Visual Effects only: perks, sockets and bonuses live in Step 4.
            panel.own_perks.toggled.connect(self._show_step4_perks_when_customizing)
        elif index == 5:
            stats = self.stats_panel
            panel = self._placement_panel = PlacementPanel(controller)
            panel.set_copper_price_requested.connect(stats.set_copper_price)
            panel.mount_recipes(stats.recipes)
            panel.recipes_requested.connect(self._show_recipes)
            stats.price_state_changed.connect(panel.refresh_price_state)
            # Shop, stock-line and placement changes each invalidate the plan once,
            # and plan_invalidated already refreshes the rail; wiring the controls
            # here too ran the full validation two or three times per click.
            panel._refresh_stores()
        else:
            raise ValueError(f"No deferred page {index}")
        self._panels[index] = panel
        if index == 4:
            self._mount_step4_gameplay()
        old = self.pages.widget(index)
        self.pages.removeWidget(old)
        self.pages.insertWidget(index, self._page_for_panel(index, panel))
        old.deleteLater()
        return panel

    def _has_staged_effect_changes(self):
        return self._perks_panel is not None and self._perks_panel.has_staged_effect_changes()

    def _size_to_current_page(self, row: int) -> None:
        """Let only the open step set the workspace's minimum width.

        A stacked widget takes the widest minimum of every page, so the Output step's
        destination column made every other step wider than the window. Hidden pages
        ignore their width hint; the open page keeps its own policy.
        """
        for index in range(self.pages.count()):
            page = self.pages.widget(index)
            own = page.property("cdmw_step_width_policy")
            if own is None:
                own = page.sizePolicy().horizontalPolicy().value
                page.setProperty("cdmw_step_width_policy", own)
            policy = page.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy(own) if index == row else QSizePolicy.Policy.Ignored)
            page.setSizePolicy(policy)

    def _show_step(self, row: int) -> None:
        if self._syncing_step or not 0 <= int(row) < self.pages.count():
            return
        row = int(row)
        previous = int(self._current_step)
        if self._panels_built and previous == 4 and row != 4 and self._has_staged_effect_changes():
            action = str(self._effect_dirty_prompt() or "stay").casefold()
            if action == "apply":
                if not self.perks_panel.apply_staged_effect():
                    action = "stay"
            elif action == "discard":
                self.perks_panel.discard_staged_effect()
            if action not in {"apply", "discard"}:
                self._syncing_step = True
                try:
                    if hasattr(self.steps, "revertCurrentRow"):
                        self.steps.revertCurrentRow(previous)
                    else:
                        self.steps.setCurrentRow(previous)
                finally:
                    self._syncing_step = False
                self._refresh_summary()
                return
        # A list popup left open on the page being hidden keeps delivering events to
        # a widget that is no longer shown; close it before the page changes.
        placement = self._panels[5] if self._panels_built and len(self._panels) > 5 else None
        if placement is not None:
            placement.close_popups()
        popup = QApplication.activePopupWidget()
        if popup is not None:
            popup.close()
        # the template list takes a row once the reader settles on it; leaving the step
        # is settling on it, and the steps after read the template
        if self._panels_built:
            self.template_panel.apply_pending_pick()
        self._ensure_step_panel(row)
        self._current_step = row
        if row == 0:
            self.model_panel.set_preview_editable(False)
            self.template_panel.mount_preview(self.model_panel.preview)
        elif row == 1:
            self.model_panel.set_preview_editable(False)
            self.identity_panel.mount_preview(self.model_panel.preview)
        elif row == 2:
            self.model_panel.mount_preview()
        self.pages.setCurrentIndex(row)
        self._size_to_current_page(row)
        self.back_button.setEnabled(row > 0)
        self.continue_button.setVisible(row != 6)
        self.continue_button.setEnabled(
            row < self.pages.count() - 1
            and not (row == 4 and self._has_staged_effect_changes())
        )
        self.step_hint.setText(f"Step {row + 1} of {self.pages.count()}")
        self._refresh_summary()
        if row != previous:
            self._append_log(f"Opened New Item step {row + 1} of {self.pages.count()}.")

    def _prompt_for_staged_effect(self) -> str:
        prompt = QMessageBox(self)
        prompt.setObjectName("new_item_staged_effect")
        prompt.setIcon(QMessageBox.Icon.Warning)
        prompt.setWindowTitle("Apply placement changes?")
        prompt.setText("The Effects workspace has placement or look changes that have not been applied.")
        apply_button = prompt.addButton("Apply", QMessageBox.ButtonRole.AcceptRole)
        discard_button = prompt.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        stay_button = prompt.addButton("Stay", QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(apply_button)
        prompt.exec()
        clicked = prompt.clickedButton()
        if clicked is apply_button:
            return "apply"
        if clicked is discard_button:
            return "discard"
        if clicked is stay_button:
            return "stay"
        return "stay"

    def _effect_staged_changed(self, dirty: object) -> None:
        staged_dirty = bool(dirty)
        if staged_dirty == self._effect_staged_dirty:
            return
        self._effect_staged_dirty = staged_dirty
        if self._current_step == 4:
            self.continue_button.setEnabled(not staged_dirty)
        self._refresh_summary()

    def _step_by(self, delta: int) -> None:
        row = self.steps.currentRow() + int(delta)
        if 0 <= row < self.pages.count():
            self.steps.setCurrentRow(row)

    def show_step(self, index: int) -> None:
        """Bring step `index` (0-based) to the front; the shell and the panels use it to
        jump the reader to where a message points."""

        if 0 <= int(index) < self.pages.count():
            self.steps.setCurrentRow(int(index))

    def _show_step4_perks_when_customizing(self, checked: bool) -> None:
        stats = self._stats_panel
        if checked and stats is not None and stats.isVisible():
            stats.views.setCurrentWidget(stats.gameplay_page)

    def _mount_step4_gameplay(self) -> None:
        """Move the Visual Effects panel's perks, sockets and bonuses page into Step 4."""

        stats, perks = self.stats_panel, self.perks_panel
        index = perks.tabs.indexOf(perks.perks_page)
        if index >= 0:
            perks.tabs.removeTab(index)
        stats.mount_gameplay(perks.perks_page)

    def _show_recipes(self) -> None:
        self.show_step(5)
        self.placement_panel.routes_view.setCurrentWidget(self.stats_panel.recipes)

    def _refresh_summary(self, *_args) -> None:
        """The rail's "item so far": one line per step, tinted by what it still needs; the
        Checks on step 2 read the same draft, so they follow every change too."""

        controller = self.controller
        issues = None
        if self._panels_built and not self._refreshing_checks:
            self._refreshing_checks = True
            try:
                issues = self.identity_panel.refresh_issues()
            finally:
                self._refreshing_checks = False
        if issues is None:
            issues = controller.validate() if controller.ready else ()
        draft = controller.draft
        lines = []
        template = controller.template_name()
        lines.append(note(f"Template: {template}", OK) if template else note("Template: choose one", WARN))
        english = (draft.display_names or {}).get("eng", "")
        if draft.internal_name:
            lines.append(note(f"Name: {draft.internal_name} ({english})", OK) if english else note(f"Name: {draft.internal_name}, no English display name yet", WARN))
        else:
            lines.append(note("Name: not set", WARN))
        blocked = [issue for issue in issues if issue.is_error]
        if blocked:
            lines.append(note(f"{len(blocked)} thing(s) block the plan (see the marked steps)", BLOCK))
        imported = controller.model_import if draft.model_source is ModelSource.IMPORTED else None
        model_result = controller.model_result if draft.model_source is ModelSource.IMPORTED else None
        if imported is not None and model_result is None:
            lines.append(note(f"Model: {imported.label}, placement not applied", WARN))
        elif imported is not None or model_result is not None:
            lines.append(note(f"Model: {imported.label if imported is not None else 'imported'}, placed", EDIT))
        else:
            lines.append(note("Model: the template's", OK))
        stats_text, stats_changed = (self._stats_panel.summary_text() if self._stats_panel is not None
                                     else stats_summary(draft, controller.stat_grid(), translate=translate_active_ui_text))
        lines.append(note(stats_text, EDIT if stats_changed else OK))
        selected = draft.socket_items
        template_perks = tuple(controller.template_socket_items())
        perks_changed = selected is not None and tuple(selected) != template_perks
        perks_text = (f"Perks: {len(selected)} custom" if perks_changed
                      else f"Perks: template list ({len(template_perks)})")
        lines.append(note(perks_text, EDIT if perks_changed else OK))
        stem = str(draft.effect_stem or "")
        effect_text, effect_changed = ((f"Visual effect: {stem} (visual only)", True)
                                       if stem else ("Visual effect: none", False))
        effect_tone = WARN if self._has_staged_effect_changes() else EDIT if effect_changed else OK
        lines.append(note(effect_text, effect_tone))
        shop_active = (
            bool(draft.shop_placements)
            if draft.shop_placements is not None
            else (draft.placement_kind.value != "none" and bool(draft.store_name))
        )
        shop_desc = (
            f"{len(draft.shop_placements)} shop route(s)"
            if draft.shop_placements is not None and draft.shop_placements
            else str(draft.store_name or "")
        )
        dist_parts = []
        if shop_active and shop_desc:
            dist_parts.append(shop_desc)
        if draft.recipes:
            dist_parts.append(f"{len(draft.recipes)} recipe(s)")
        if draft.reward_acquisitions:
            dist_parts.append(f"{len(draft.reward_acquisitions)} reward source(s)")
        if shop_active:
            extra_dist = [p for p in dist_parts[1:]]
            shop_line = f"Shop: {shop_desc}" + (f" (+ {', '.join(extra_dist)})" if extra_dist else "")
            lines.append(note(shop_line, OK))
        elif dist_parts:
            lines.append(note(f"Distribution: {', '.join(dist_parts)}", OK))
        else:
            lines.append(note("Shop: not sold anywhere (nothing hands the item out)", WARN))
        if controller.plan is not None:
            lines.append(note(f"Plan: ready, item {controller.plan.spec.item_key}", OK))
        else:
            lines.append(note("Plan: not built yet", WARN))
        self.summary.set_lines(lines, line_chars=RAIL_CHARS)

        identity_blocked = [
            issue for issue in blocked if _workflow_step_for_issue(issue) == 1
        ]
        name_context = f"Name: {draft.internal_name or 'not set'}"
        if identity_blocked:
            name_context += f"; {len(identity_blocked)} issue(s) block the plan"
        if imported is not None and model_result is None:
            model_context = f"Model: {imported.label}; placement not applied"
        elif imported is not None or model_result is not None:
            model_context = f"Model: {imported.label if imported is not None else 'imported'}; placed"
        else:
            model_context = "Model: template"
        distribution_context = (
            f"Distribution: {', '.join(dist_parts)}"
            if dist_parts
            else "Distribution: not sold anywhere"
        )
        output_context = (
            f"Output: plan ready for item {controller.plan.spec.item_key}"
            if controller.plan is not None
            else "Output: plan not built"
        )
        step_contexts = (
            f"Template: {template or 'choose one'}",
            name_context,
            model_context,
            f"{stats_text}; {perks_text}",
            effect_text
            + ("; staged placement must be applied or discarded" if self._has_staged_effect_changes() else ""),
            distribution_context,
            output_context,
        )
        step_attention: list[Optional[WorkflowStepState]] = [None] * len(step_contexts)
        step_reasons: list[list[str]] = [[] for _ in step_contexts]

        def mark_attention(index: int, state: WorkflowStepState) -> None:
            if state == WorkflowStepState.BLOCKED or step_attention[index] is None:
                step_attention[index] = state

        for issue in issues:
            index = _workflow_step_for_issue(issue)
            step_reasons[index].append(issue.message)
            if str(getattr(issue, "severity", "error") or "error").casefold() == "info":
                continue
            # These preview caveats remain in Effects and the plan review, but
            # applying again cannot resolve them inside the wizard.
            if not issue.is_error and issue.code in {"effect.unproven", "effect.look.unproven"}:
                continue
            mark_attention(
                index,
                WorkflowStepState.BLOCKED if issue.is_error else WorkflowStepState.WARNING,
            )
        if not template:
            mark_attention(0, WorkflowStepState.BLOCKED)
        if not draft.internal_name or not english:
            mark_attention(1, WorkflowStepState.BLOCKED)
        if imported is not None and model_result is None:
            mark_attention(2, WorkflowStepState.BLOCKED)
        if self._has_staged_effect_changes():
            mark_attention(4, WorkflowStepState.WARNING)
        if controller.plan is None:
            mark_attention(6, WorkflowStepState.WARNING)

        current_step = self.steps.currentRow()
        step_states = []
        for index, attention in enumerate(step_attention):
            if index == current_step:
                step_states.append(attention or WorkflowStepState.ACTIVE)
            elif not self.steps.wasVisited(index):
                step_states.append(WorkflowStepState.PENDING)
            elif attention is not None:
                step_states.append(attention)
            else:
                step_states.append(WorkflowStepState.COMPLETED)
        for index, context in enumerate(step_contexts):
            item = self.steps.item(index)
            if item is None:
                continue
            if step_reasons[index]:
                context += "\n" + "\n".join(dict.fromkeys(step_reasons[index]))
            item.setState(step_states[index])
            item.setToolTip(context)
            item.setAccessibleText(f"Step {index + 1}, {item.text()}. {context}")

    # ------------------------------------------------------------------ entry points

    def prefill_template(self, template_key: int) -> None:
        """Point the studio at a template (from the Item Finder or the Builder)."""

        if not self.controller.ready or not self._panels_built:
            self._pending_template = int(template_key)
            if not self.controller.ready:
                self.start_snapshot()
            return
        if int(template_key) == self.controller.draft.template_key or self.template_panel.confirm_new_template():
            self.template_panel.prefill(int(template_key))

    def open_model_source(self, path: Path | str) -> None:
        """Open the model step and begin its normal cancellable import."""

        model_path = Path(path).expanduser().resolve()
        if not self.controller.ready or not self._panels_built:
            self._pending_model_import = model_path
            if not self.controller.ready:
                self.start_snapshot()
            return
        self.steps.setCurrentRow(2)
        if self.controller._template_request is not None or self.controller.draft.template_key is None:
            self._pending_model_import = model_path
            return
        self.controller.start_model_import(model_path)

    def continue_item_package(self, launch) -> None:
        """Open an item package from Drafts & Mods with the settings it was written from.

        The draft's template is committed first; its settings, the package's finished
        models and the output that writes back to the package follow once it is.
        """

        if not self.controller.ready or not self._panels_built:
            self._pending_package, self._pending_package_requested = launch, False
            if not self.controller.ready:
                self.start_snapshot()
            return
        if self.controller.busy:
            self._refuse_continue("Create New Item is busy. Choose Continue Editing again when it finishes.")
            return
        if self.controller.has_item_work and QMessageBox.question(
                self, self.tr("Open another item?"),
                self.tr("Opening {value_0} replaces the item you are working on.").format(value_0=launch.title),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._pending_package, self._pending_package_requested = launch, True
        if launch.package_path is not None:
            self.output_panel.show_continued_package()
        if launch.draft.template_key is None:
            self.controller.set_template(None)
            QTimer.singleShot(0, self, self._restore_pending_package)
        else:
            self.template_panel.prefill(int(launch.draft.template_key))

    def open_recent_item(self, item) -> None:
        """Open an item from Recent items: its settings, then its models from their files."""

        try:
            launch = self.recent_items.launch(item)
        except ValueError as exc:
            self._refuse_continue(f"{item.title} could not be continued: {exc}")
            return
        if self.controller.ready and item.template_key not in self.controller.snapshot.rows:
            self._refuse_continue(f"{item.title} could not be continued: its template {item.template_name} is not in this game version.")
            return
        self.continue_item_package(launch)

    def _recent_items_failed(self, message: str) -> None:
        self._append_log(f"This item could not be kept in Recent items: {message}")

    def _resume_pending_package(self, key) -> None:
        launch = self._pending_package
        if launch is None or key is None:
            return
        if launch.draft.template_key is not None and int(key) == int(launch.draft.template_key):
            QTimer.singleShot(0, self, self._restore_pending_package)
        elif self._pending_package_requested:
            # Another template replaced the package's own request: the user moved on.
            self._pending_package = None

    def _drop_failed_pending_package(self, message: str) -> None:
        """A failed template commit ends the Continue that asked for it.

        Kept, the launch would restore itself the next time anyone commits that
        template, over an unrelated item, and write back into the package.
        """
        launch = self._pending_package
        if launch is None or not self._pending_package_requested:
            return
        self._pending_package = None
        self._refuse_continue(f"{launch.title} could not be continued: {message}")

    def _refuse_continue(self, message: str) -> None:
        """Continue Editing was chosen on another page, so say why nothing opened there too."""

        self._append_log(message)
        self.status_message_requested.emit(message, True)

    def _restore_pending_package(self) -> None:
        launch = self._pending_package
        if launch is None or self.controller._shutdown_requested or self.controller._template_request is not None:
            return
        self._pending_package = None
        _ = (self.stats_panel, self.perks_panel, self.placement_panel)
        try:
            self.controller.restore_continued_item(launch)
        except ValueError as exc:
            self._refuse_continue(f"{launch.title} could not be continued: {exc}")
            return
        for panel in (self.identity_panel, self.model_panel, self.perks_panel, self.placement_panel):
            panel.show_draft()
        self.stats_panel.rebuild()
        if launch.package_path is not None:
            self.output_panel.show_continued_package()
        else:
            self.output_panel.show_draft()
        self._refresh_summary()
        self.recent_items.opened(launch)
        if launch.package_path is None:
            return
        name = Path(launch.package_path).name
        if launch.from_saved_draft:
            self._append_log(f"Continuing {name} with the settings it was written from. Build the plan, then "
                             "choose Update the continued package on the Output step.")
        else:
            self._append_log(f"Continuing {name} with settings rebuilt from the package. Build the plan, then "
                             "choose Update the continued package on the Output step.")

    def _resume_pending_model_import(self, key) -> None:
        if key is not None and self._pending_model_import is not None:
            QTimer.singleShot(0, self, self._import_after_template_ready)

    def _import_after_template_ready(self) -> None:
        if self.controller._shutdown_requested or self.controller._template_request is not None:
            return
        path, self._pending_model_import = self._pending_model_import, None
        if path is not None:
            self.open_model_source(path)

    def receive_imported_model(self, entry: Optional[ArchiveEntry], result: object, scene: object | None = None) -> None:
        """Take a Builder result for the current template's mesh, with the scene import
        it was built from when the hand-off carried it (the plain-PBR material route
        reads the source's own textures through it)."""

        self.controller.set_imported_model(entry, result, scene)
        if self._panels_built:
            self.identity_panel.refresh_issues()

    # ------------------------------------------------------------------ imported-model part editing

    def _start_model_part_editor_tool(self, kind: str) -> bool:
        """Edit in Blender starts at once when this model is already open in Mesh Editor and the
        helper takes CDMW's output commands (``blender_bridge_edit``). 3D PBR Paint has no such
        command, and a model still opening is not ready for one: those keep the status hint."""

        if kind != "blender":
            self._pending_part_editor_tool = ""
            return False
        editor = getattr(self, "_model_part_editor_widget", None)
        if editor is None or not self._model_part_editor_is_open():
            self._pending_part_editor_tool = kind
            return False
        if getattr(self.controller, "model_import", None) is not getattr(self, "_model_part_editor_source", None):
            self._pending_part_editor_tool = ""
            return False
        if not getattr(editor, "standalone_rust_ready", False) or getattr(editor, "standalone_rust_parked", False):
            self._pending_part_editor_tool = kind
            return False
        if not getattr(editor, "standalone_rust_host_output_commands_supported", False):
            self._pending_part_editor_tool = ""
            return False
        from cdmw.automation.authoring_commands import _send

        if not _send(editor, "blender_bridge_edit", {}):
            return False
        self._pending_part_editor_tool = ""
        self.controller.status_message.emit("Sent the model to Blender from Mesh Editor (Edit in Blender).", False)
        return True

    def _dispatch_pending_part_editor_tool(self, attempts_left: int = 40) -> None:
        kind = getattr(self, "_pending_part_editor_tool", "")
        if not kind or self.controller._shutdown_requested:
            return
        if self._start_model_part_editor_tool(kind):
            return
        if attempts_left > 0 and self._model_part_editor_is_open():
            QTimer.singleShot(50, self, lambda: self._dispatch_pending_part_editor_tool(attempts_left - 1))

    def _activate_model_part_editor(self) -> bool:
        window = self._window
        container = getattr(getattr(window, "shell", None), "mesh_editor_tab", None)
        activate = getattr(getattr(window, "shell", None), "_activate_tool_widget", None)
        if container is None or not callable(activate):
            self.model_panel.set_part_editor_state(False, "Mesh Editor is not available.")
            return False
        # Another document tab may be shown now: show the one holding the import first.
        view = getattr(self, "_model_part_editor_documents", None)
        document = getattr(self, "_model_part_editor_widget", None)
        index_of = getattr(view, "index_of", None)
        index = index_of(document) if callable(index_of) and document is not None else -1
        if index >= 0:
            view.set_active(index)
        activate(container)
        return True

    def _open_model_part_editor(self) -> None:
        source = self.controller.model_import
        if source is None:
            self.model_panel.set_part_editor_state(False, "Import a model before opening Mesh Editor.")
            return
        if self.controller.busy:
            self.model_panel.set_part_editor_state(
                bool(self._model_part_editor_session_id),
                "Another background task is still running. Wait for it to finish before starting this action.",
            )
            return
        if (
            source is self._model_part_editor_source
            and self._model_part_editor_controller is not None
            and str(getattr(self._model_part_editor_controller, "active_session_id", "") or "")
            == self._model_part_editor_session_id
        ):
            self._activate_model_part_editor()
            if getattr(self, "_pending_part_editor_tool", ""):
                QTimer.singleShot(0, self, self._dispatch_pending_part_editor_tool)
            return
        window = self._window
        container = getattr(getattr(window, "shell", None), "mesh_editor_tab", None)
        ensure = getattr(container, "ensure_widget", None)
        try:
            editor = ensure() if callable(ensure) else container
        except (RuntimeError, TypeError) as exc:
            self.model_panel.set_part_editor_state(False, f"Mesh Editor could not open this imported model: {exc}")
            return
        if editor is None:
            self.model_panel.set_part_editor_state(False, "Mesh Editor is not available.")
            return
        # With document tabs, the container answers for whichever document is shown at
        # the time. Hold the document itself, so the link stays on it when another is shown.
        documents = editor if callable(getattr(editor, "open_new_document", None)) else None
        if documents is not None:
            editor = documents.active
        active_controller = getattr(editor, "standalone_controller", None)
        if active_controller is not None and bool(getattr(active_controller, "active_session_id", "")):
            self.model_panel.set_part_editor_state(
                False,
                "Mesh Editor already has an active mesh. Finish or close it before opening this imported model.",
            )
            return
        self.model_panel.set_part_editor_state(False, "Preparing Mesh Editor…")
        def failed(message):
            self._pending_part_editor_tool = ""
            self.model_panel.set_part_editor_state(False, f"Mesh Editor could not open this imported model: {message}")
        def ready(prepared):
            if documents is not None and documents.index_of(editor) < 0:
                # Its document tab was closed while the model was being prepared.
                self.model_panel.set_part_editor_state(False, "Mesh Editor is not available.")
                return
            active = getattr(editor, "standalone_controller", None)
            if active is not None and getattr(active, "active_session_id", ""):
                failed("Another mesh was opened while this model was being prepared.")
                return
            try:
                view = editor.open_mesh_session(
                    prepared.mesh, session_id=prepared.view.session_id, mode="edit",
                    initial_element_type="face", prepared_service=prepared.service)
            except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
                failed(str(exc))
                return
            prepared.adopted = True
            self._model_part_editor_source = source
            self._model_part_editor_variant = getattr(self.controller, "_active_variant", None)
            self._model_part_editor_widget = editor
            self._model_part_editor_documents = documents
            self._model_part_editor_controller = editor.standalone_controller
            self._model_part_editor_session_id = view.session_id
            self.model_panel.set_part_editor_state(
                True, "Split parts or paint cloth in Mesh Editor, then choose Finish and return to Create New Item.")
            frame = getattr(editor, "standalone_native_host_frame", None)
            if callable(getattr(frame, "set_return_action", None)):
                frame.set_return_action(self._return_from_model_part_editor, self._model_part_editor_is_open)
            self._activate_model_part_editor()
            if getattr(self, "_pending_part_editor_tool", ""):
                QTimer.singleShot(0, self, self._dispatch_pending_part_editor_tool)
        self.controller.start_model_editor_session(ready, failed)

    def _use_model_part_editor_changes(self) -> None:
        source = self.controller.model_import
        editor = self._model_part_editor_widget
        mesh_controller = self._model_part_editor_controller
        session_id = self._model_part_editor_session_id
        if source is None or source is not self._model_part_editor_source or mesh_controller is None or not session_id:
            self.model_panel.set_part_editor_state(False, "Open this imported model in Mesh Editor first.")
            return
        if str(getattr(mesh_controller, "active_session_id", "") or "") != session_id:
            self._clear_model_part_editor_link()
            self.model_panel.set_part_editor_state(False, "Open this imported model in Mesh Editor first.")
            return
        if (getattr(editor, "standalone_rust_authoring_session", None) is not None
                and not getattr(editor, "standalone_rust_finish_accepted", False)):
            self.model_panel.set_part_editor_state(
                True, "Choose Finish and return to Create New Item in Mesh Editor first.")
            return
        active_worker = getattr(editor, "_standalone_action_worker_active", None)
        if (
            (callable(active_worker) and active_worker())
            or getattr(editor, "standalone_pending_dotnet_topology_request", None) is not None
        ):
            self.model_panel.set_part_editor_state(True, "Wait for the current Mesh Editor task to finish.")
            return
        # The edit replaces the built result; build it again if there was one.
        self._reapply_after_model_part_edit = self.controller.model_result is not None
        started = self.controller.start_model_part_edit_apply(
            source,
            mesh_controller,
            expected_session_id=session_id,
            wait_for_updates=getattr(editor, "_wait_for_dotnet_export_updates", None),
        )
        if started and self.controller.busy:
            self.model_panel.set_part_editor_state(True, "Preparing the Mesh Editor changes...")

    def _refresh_model_part_edit_note(self, *_args) -> None:
        """Say the Mesh Editor return note again after Template cloth / physics changed.

        The note asks for the checkbox while it is off. Once it is ticked the request
        must go, or the panel shows an instruction that was already followed.
        """

        base = getattr(self, "_model_part_edit_note", "")
        shown = getattr(self, "_model_part_edit_note_shown", "")
        source = self._model_part_editor_source
        if not base or source is None or source is not self.controller.model_import:
            return
        if getattr(self.model_panel, "part_editor_message", None) != shown:
            return  # another state replaced the note since
        from cdmw.services.new_item_cloth_paint import mesh_has_cloth_paint
        mesh = getattr(getattr(source, "scene", None), "mesh", None)
        message = base
        if mesh is not None and mesh_has_cloth_paint(mesh) and not self.model_panel.keep_physics.isChecked():
            message += " The model has cloth paint: turn on Template cloth / physics to use it."
        if message != shown:
            self.model_panel.set_part_editor_state(True, message)
            self._model_part_edit_note_shown = message

    def _model_part_edit_finished(self, source: object) -> None:
        if source is not self._model_part_editor_source:
            return
        mesh = getattr(getattr(source, "scene", None), "mesh", None)
        part_count = len(tuple(getattr(mesh, "submeshes", ()) or ()))
        reapply = bool(getattr(self, "_reapply_after_model_part_edit", False))
        self._reapply_after_model_part_edit = False
        message = (f"Using the Mesh Editor edit with {part_count} part(s). Applying the placement again…" if reapply
                   else f"Using the Mesh Editor edit with {part_count} part(s). Apply placement to build it.")
        # The cloth hint depends on a checkbox the reader may tick next; keep the two
        # halves so the note can be said again without it (`_refresh_model_part_edit_note`).
        self._model_part_edit_note = message
        from cdmw.services.new_item_cloth_paint import mesh_has_cloth_paint
        if mesh is not None and mesh_has_cloth_paint(mesh) and not self.model_panel.keep_physics.isChecked():
            message += " The model has cloth paint: turn on Template cloth / physics to use it."
        self.model_panel.set_part_editor_state(True, message)
        self._model_part_edit_note_shown = message
        if not reapply:
            return
        if self.controller.busy:
            # This runs inside the task that captured the edit, which still counts as
            # busy until its worker thread has ended: build once the controller is idle.
            self._model_apply_after_part_edit = source
        else:
            self.controller.start_model_apply()

    def _apply_placement_after_model_part_edit(self, busy: object) -> None:
        source = getattr(self, "_model_apply_after_part_edit", None)
        if busy or source is None:
            return
        self._model_apply_after_part_edit = None
        # Only for the edit it was promised for: not after a discard, another row or a manual Apply.
        if source is self.controller.model_import and self.controller.model_result is None:
            self.controller.start_model_apply()

    def _model_part_edit_failed(self, message: str) -> None:
        self._model_apply_after_part_edit = None
        if self._model_part_editor_session_id:
            self.model_panel.set_part_editor_state(True, str(message))

    def _model_part_editor_source_changed(self, source: object) -> None:
        linked = self._model_part_editor_source
        if linked is None:
            return
        if source is linked:
            if not getattr(self, "_model_part_editor_parked", False):
                return
            # Back on the edited component after another row was selected.
            self._model_part_editor_parked = False
            if self._model_part_editor_is_open():
                self.model_panel.set_part_editor_state(
                    True, "Mesh Editor is still open for this model. Choose Finish and return to Create New Item there.")
            else:
                self._clear_model_part_editor_link()
                self.model_panel.set_part_editor_state(False)
            return
        holds = getattr(self.controller, "holds_model_source", None)
        other_row = getattr(self.controller, "_active_variant", None) != self._model_part_editor_variant
        if other_row and self._model_part_editor_is_open() and callable(holds) and holds(linked):
            # Another component is selected. The open session still belongs to its own
            # component, so its edits can come back once that component is selected again.
            self._model_part_editor_parked = True
            self.model_panel.set_part_editor_state(
                False, "Mesh Editor is open for another component. Select that component to use its changes.")
            return
        self._clear_model_part_editor_link()
        self.model_panel.set_part_editor_state(False)

    def _model_part_editor_is_open(self) -> bool:
        controller = self._model_part_editor_controller
        return bool(self._model_part_editor_session_id) and controller is not None and (
            str(getattr(controller, "active_session_id", "") or "") == self._model_part_editor_session_id)

    def _return_from_model_part_editor(self) -> None:
        """Back from Mesh Editor's accepted page: show this tab and use the accepted edit."""
        shell = getattr(self._window, "shell", None)
        activate = getattr(shell, "_activate_tool_widget", None)
        container = getattr(shell, "new_item_studio_tab", None)
        if callable(activate) and container is not None:
            activate(container)
        linked = getattr(self, "_model_part_editor_source", None)
        variant = getattr(self, "_model_part_editor_variant", None)
        if linked is not None and variant is not None and self.controller.model_import is not linked:
            # Another component was selected while Mesh Editor was open: go back to the edited one.
            try:
                self.controller.select_variant(variant)
            except ValueError:
                pass
        self._use_model_part_editor_changes()

    def _clear_model_part_editor_link(self) -> None:
        self._pending_part_editor_tool = ""
        frame = getattr(self._model_part_editor_widget, "standalone_native_host_frame", None)
        if callable(getattr(frame, "set_return_action", None)):
            frame.set_return_action(None)
        self._model_part_editor_source = None
        self._model_part_editor_variant = None
        self._model_part_editor_parked = False
        self._model_part_editor_widget = None
        self._model_part_editor_documents = None
        self._model_part_editor_controller = None
        self._model_part_editor_session_id = ""

    def _update_mods(self) -> None:
        from cdmw.ui.new_item.mod_update_dialog import ModUpdateDialog

        dialog = ModUpdateDialog(self.controller, self._get_package_root(), self)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.show()

    # ------------------------------------------------------------------ lifecycle

    def _preview_of_model_panel_in_build(self):
        """The preview of a Model panel still being built a section at a time, if any."""

        building = getattr(self, "_model_panel_in_build", None)
        return getattr(building, "preview", None) if building is not None else None

    def iter_shutdown_workers(self):
        workers = list(self.controller.iter_shutdown_workers())
        if getattr(self, "model_panel", None) is not None:
            workers.extend(self.model_panel.iter_shutdown_workers())
        building_preview = self._preview_of_model_panel_in_build()
        if building_preview is not None:
            try:
                workers.extend(building_preview.iter_shutdown_workers())
            except Exception:  # noqa: BLE001 - as ModelPanel.iter_shutdown_workers
                pass
        if self._perks_panel is not None:
            workers.extend(self._perks_panel.iter_shutdown_workers())
        template_panel = getattr(self, "template_panel", None)
        if template_panel is not None:
            workers.extend(template_panel.iter_shutdown_workers())
        return tuple(workers)

    def request_shutdown(self) -> None:
        if self.recent_items is not None:
            self.recent_items.flush()
        self._panel_mount_timer.stop()
        if self._panel_mount_steps is not None:
            self._panel_mount_steps.close()
            self._panel_mount_steps = None
        self.controller.request_shutdown()
        if getattr(self, "model_panel", None) is not None:
            self.model_panel.request_shutdown_preview()
        building_preview = self._preview_of_model_panel_in_build()
        if building_preview is not None:
            try:
                building_preview.request_shutdown()
            except Exception:  # noqa: BLE001 - as ModelPanel.request_shutdown_preview
                pass
        if self._perks_panel is not None:
            self._perks_panel.request_shutdown()
        template_panel = getattr(self, "template_panel", None)
        if template_panel is not None:
            template_panel.request_shutdown()

    def shutdown(self) -> None:
        self.request_shutdown()
        if getattr(self, "model_panel", None) is not None:
            self.model_panel.shutdown_preview()
        building_preview = self._preview_of_model_panel_in_build()
        if building_preview is not None:
            try:
                building_preview.shutdown()
            except Exception:  # noqa: BLE001 - as ModelPanel.shutdown_preview
                pass
        self.controller.shutdown()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        self.shutdown()
        super().closeEvent(event)


__all__ = ["NewItemStudioTab"]
