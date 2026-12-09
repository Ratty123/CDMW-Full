"""Archive browser action descriptors."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence, Tuple

from PySide6.QtCore import QItemSelectionModel, QTimer, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QPushButton

from cdmw.domain.archives.constants import (
    ARCHIVE_AUDIO_EXPORT_EXTENSIONS,
    ARCHIVE_AUDIO_PATCH_EXTENSIONS,
    ARCHIVE_MESH_EXTENSIONS,
)
from cdmw.services.action_chart_edit_service import is_editable_action_chart_path
from cdmw.services.material_sidecar_service import is_material_sidecar_entry
from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser.workflow_dependencies import (
    ArchiveWorkflowDependenciesUnavailable,
    archive_workflow_dependency_context,
)


ARCHIVE_CONTEXT_MENU_ICON_COLORS = {
    "view": "#6AA9FF",
    "file": "#7BD88F",
    "workflow": "#F6C85F",
    "family": "#B58CFF",
    "mesh": "#FF8A65",
    "texture": "#45D4C8",
    "physics": "#D1D5DB",
    "data": "#9CA3AF",
    "audio": "#F472B6",
    "maintenance": "#94A3B8",
}


def archive_context_menu_icon(color: str) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(1, 1, 10, 10, 2, 2)
    finally:
        painter.end()
    return QIcon(pixmap)


def archive_context_menu_icons() -> dict[str, QIcon]:
    return {
        key: archive_context_menu_icon(color)
        for key, color in ARCHIVE_CONTEXT_MENU_ICON_COLORS.items()
    }


@dataclass(frozen=True, slots=True)
class ArchiveBrowserAction:
    key: str
    text: str


class ArchiveBrowserActionMixin:
    """Archive browser button action handlers."""

    @staticmethod
    def _archive_action_menu_text(source_button: QPushButton, label: Optional[str], enabled: bool) -> str:
        base_text = str(label or source_button.text()).replace("...", "").strip() or "Action"
        return base_text if enabled else f"{base_text} (unavailable)"

    @staticmethod
    def _set_action_button_state(
        button: QPushButton,
        enabled: bool,
        active_tooltip: str,
        disabled_reason: str,
    ) -> None:
        button.setEnabled(bool(enabled))
        active_text = str(active_tooltip or "").strip()
        reason_text = str(disabled_reason or "").strip()
        # The button's command (P12) shows this same state and reason in the palette.
        from cdmw.ui.archive_browser.browse_commands import remember_button_reason

        remember_button_reason(button, bool(enabled), reason_text)
        if enabled or not reason_text:
            button.setToolTip(active_text)
        elif active_text:
            button.setToolTip(f"Unavailable: {reason_text}\n\n{active_text}")
        else:
            button.setToolTip(f"Unavailable: {reason_text}")

    @staticmethod
    def _first_unavailable_tooltip(tooltips: Sequence[str]) -> str:
        for tooltip in tooltips:
            text = str(tooltip or "").strip()
            if text.startswith("Unavailable:"):
                return text
        for tooltip in tooltips:
            text = str(tooltip or "").strip()
            if text:
                return text
        return "No action is available for the current selection."

    def _sync_archive_model_action_menu_buttons(self) -> None:
        for menu_group in getattr(self, "archive_model_action_menu_groups", ()):
            if len(menu_group) == 3:
                menu_button, title, action_pairs = menu_group
            else:
                menu_button, action_pairs = menu_group
                title = str(getattr(menu_button, "text", lambda: "Action")())
            any_enabled = False
            enabled_labels: List[str] = []
            disabled_tooltips: List[str] = []
            for action, source_button, label in action_pairs:
                enabled = source_button.isEnabled()
                action.setText(self._archive_action_menu_text(source_button, label, enabled))
                tooltip = source_button.toolTip()
                action.setToolTip(tooltip)
                action.setStatusTip(tooltip)
                action.setWhatsThis(tooltip)
                action.setEnabled(enabled)
                any_enabled = any_enabled or enabled
                if enabled:
                    enabled_labels.append(action.text())
                else:
                    disabled_tooltips.append(tooltip)
            menu_button.setEnabled(any_enabled)
            if any_enabled:
                enabled_text = ", ".join(enabled_labels[:4])
                suffix = f" Available now: {enabled_text}." if enabled_text else ""
                menu_button.setToolTip(
                    f"{title} actions for the current Archive Preview selection.{suffix} "
                    "Unavailable rows are greyed out; hover a menu row for the reason."
                )
            else:
                menu_button.setToolTip(
                    f"No {title} actions are available for the current Archive Preview selection.\n\n"
                    f"{self._first_unavailable_tooltip(disabled_tooltips)}"
                )

    @staticmethod
    def _archive_family_context_extensions() -> set[str]:
        return {
            ".pac",
            ".pam",
            ".pamlod",
            ".pac_xml",
            ".pam_xml",
            ".pamlod_xml",
            ".pami",
            ".app_xml",
            ".prefabdata_xml",
            ".prefab",
            ".hkx",
            ".hkt",
            ".meshinfo",
            ".paa",
            ".paa_metabin",
            ".pae",
            ".paem",
            ".motionblending",
            ".seqmt",
            ".pab",
            ".pabc",
            ".pabv",
            ".pabgb",
            ".pabgh",
        }

    def _archive_entry_supports_family_context_actions(self, entry: Optional[ArchiveEntry]) -> bool:
        return bool(
            isinstance(entry, ArchiveEntry)
            and (
                str(entry.extension or "").strip().lower() in self._archive_family_context_extensions()
                or is_material_sidecar_entry(entry)
            )
        )

    @staticmethod
    def _archive_entry_supports_attachment_placement_workflow(entry: Optional[ArchiveEntry]) -> bool:
        if not isinstance(entry, ArchiveEntry):
            return False
        extension = str(entry.extension or "").lower()
        basename = PurePosixPath(str(entry.path or "").replace("\\", "/")).name.casefold()
        if extension in set(ARCHIVE_MESH_EXTENSIONS) | {".prefab", ".hkx", ".hkt"}:
            return True
        return extension == ".xml" and basename.endswith(".sockets.xml")

    def _prepared_archive_workflow_entry(
        self,
        entry: Optional[ArchiveEntry],
    ) -> Optional[ArchiveEntry]:
        if not isinstance(entry, ArchiveEntry):
            return None
        try:
            return archive_workflow_dependency_context(self, entry).selected_entry
        except ArchiveWorkflowDependenciesUnavailable:
            return None

    def _current_archive_mesh_entry(self) -> Optional[ArchiveEntry]:
        if self.archive_preview_showing_loose:
            return None
        current_entry = self._current_archive_entry()
        if current_entry is None or current_entry.extension not in ARCHIVE_MESH_EXTENSIONS:
            return None
        return self._prepared_archive_workflow_entry(current_entry)

    def _current_archive_hkx_entry(self) -> Optional[ArchiveEntry]:
        if self.archive_preview_showing_loose:
            return None
        current_entry = self._current_archive_entry()
        if current_entry is None or str(current_entry.extension or "").lower() not in {".hkx", ".hkt"}:
            return None
        return self._prepared_archive_workflow_entry(current_entry)

    @staticmethod
    def _archive_entry_is_hkx(entry: Optional[ArchiveEntry]) -> bool:
        return isinstance(entry, ArchiveEntry) and str(entry.extension or "").lower() in {".hkx", ".hkt"}

    def _archive_hkx_placement_candidates_for_entry(self, entry: Optional[ArchiveEntry]) -> Tuple[ArchiveEntry, ...]:
        if not isinstance(entry, ArchiveEntry):
            return ()
        if self._archive_entry_is_hkx(entry):
            return (entry,)

        candidates: List[ArchiveEntry] = []
        seen: set[Tuple[str, str, int]] = set()

        def add(candidate: Optional[ArchiveEntry]) -> None:
            if not self._archive_entry_is_hkx(candidate):
                return
            assert isinstance(candidate, ArchiveEntry)
            key = self._attachment_package_entry_key(candidate)
            if key in seen:
                return
            seen.add(key)
            candidates.append(candidate)

        for reference in self._current_archive_related_references_for_entry(entry):
            add(getattr(reference, "resolved_entry", None))

        return tuple(candidates)

    def _current_archive_hkx_placement_candidates(self) -> Tuple[ArchiveEntry, ...]:
        return self._archive_hkx_placement_candidates_for_entry(self._current_archive_entry())

    def _current_archive_binary_sidecar_entry(self) -> Optional[ArchiveEntry]:
        if self.archive_preview_showing_loose:
            return None
        current_entry = self._current_archive_entry()
        if current_entry is None:
            return None
        if str(current_entry.extension or "").lower() not in {
            ".meshinfo",
            ".motionblending",
            ".paa",
            ".paa_metabin",
            ".pae",
            ".paem",
            ".papr",
            ".paseq",
            ".paseqc",
            ".paschedule",
            ".paschedulepath",
            ".pastage",
            ".prefab",
            ".pappt",
            ".pamhc",
            ".seqmt",
        }:
            return None
        return self._prepared_archive_workflow_entry(current_entry)

    def _selected_archive_bulk_placement_targets(self) -> List[ArchiveEntry]:
        targets: List[ArchiveEntry] = []
        seen: set[Tuple[str, str, int]] = set()
        for entry in self._selected_archive_entries():
            if not self._archive_entry_supports_attachment_placement_workflow(entry):
                continue
            key = self._attachment_package_entry_key(entry)
            if key in seen:
                continue
            seen.add(key)
            targets.append(entry)
        return targets

    def _archive_entry_at_tree_position(self, position) -> Optional[ArchiveEntry]:
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2:
            return remote_bridge.compatibility_entry_for_index(self.archive_tree.indexAt(position))
        item = self.archive_tree.itemAt(position)
        if item is None:
            return None
        kind = self._archive_tree_item_kind(item)
        value = self._archive_tree_item_value(item)
        if kind != "file" or not isinstance(value, int):
            return None
        if 0 <= value < len(self.archive_filtered_entries):
            return self.archive_filtered_entries[value]
        return None

    def _archive_tree_folder_path(self, item) -> str:
        """Return a folder node's virtual path, from either browser model.

        The legacy model stores the path as a tuple of segments; the remote one
        stores the joined path. Both are entry paths, not package-root paths.
        """

        value = self._archive_tree_item_value(item)
        if isinstance(value, tuple):
            return "/".join(str(part) for part in value if str(part))
        return str(value or "").replace("\\", "/").strip("/")

    def _select_archive_tree_item_for_context_menu(self, item) -> None:
        self.archive_context_menu_selection_suppressed = True
        if not item.isSelected():
            self.archive_tree.clearSelection()
        try:
            self.archive_tree.setCurrentItem(item)
        finally:
            self.archive_context_menu_selection_suppressed = False
        self._schedule_archive_selection_state_update()

    def _build_archive_folder_context_menu(self, item) -> Optional[QMenu]:
        if self._archive_tree_item_kind(item) != "folder":
            return None
        folder_path = self._archive_tree_folder_path(item)
        if not folder_path:
            return None
        self._select_archive_tree_item_for_context_menu(item)

        menu = QMenu(self)
        if hasattr(menu, "setToolTipsVisible"):
            menu.setToolTipsVisible(True)
        menu_icons = archive_context_menu_icons()

        menu.addSection(menu_icons["file"], "Folder")
        export_folder_action = menu.addAction(menu_icons["file"], "Export Folder...")
        export_folder_action.setToolTip(
            "Extract every file in this folder and the folders under it, keeping their structure."
        )
        export_folder_action.triggered.connect(
            lambda _checked=False: self.extract_selected_archive_entries()
        )
        from cdmw.ui.archive_browser.path_export_dialog import open_archive_path_export
        paths_action = menu.addAction("Export File Paths...")
        paths_action.triggered.connect(lambda _checked=False: open_archive_path_export(self, "folder"))
        return menu

    def _show_archive_folder_context_menu(self, position, item) -> None:
        menu = self._build_archive_folder_context_menu(item)
        if menu is None:
            return
        menu.exec(self.archive_tree.viewport().mapToGlobal(position))

    def _queue_archive_mesh_editor_context_launch(self, entry: ArchiveEntry) -> None:
        """Open Mesh Editor after the native context-menu loop has unwound."""

        if not isinstance(entry, ArchiveEntry):
            return
        entry_snapshot = copy.deepcopy(entry)

        def launch() -> None:
            if bool(getattr(self.shell, "_shutting_down", False)):
                return
            self.shell._launch_archive_mesh_editor_for_entry(entry_snapshot)

        QTimer.singleShot(0, launch)

    def _show_archive_tree_context_menu(self, position) -> None:
        context_started_at = time.perf_counter()
        item = self.archive_tree.itemAt(position)
        if item is None:
            return
        kind = self._archive_tree_item_kind(item)
        value = self._archive_tree_item_value(item)
        if kind == "folder":
            self._show_archive_folder_context_menu(position, item)
            return
        if kind != "file" or not isinstance(value, int):
            return
        entry = self._archive_entry_at_tree_position(position)
        if entry is None:
            return
        self.archive_context_menu_selection_suppressed = True
        selection_model = self.archive_tree.selectionModel()
        index = self.archive_tree.indexAt(position) if selection_model is not None else None
        is_selected = (selection_model.isRowSelected(index.row(), index.parent())
                       if index is not None else item.isSelected())
        preserved_selection = selection_model.selection() if is_selected and selection_model is not None else None
        if not is_selected:
            self.archive_tree.clearSelection()
        try:
            self.archive_tree.setCurrentItem(item)
            if preserved_selection is not None:
                selection_model.select(preserved_selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        finally:
            self.archive_context_menu_selection_suppressed = False
        self._schedule_archive_selection_state_update()

        menu = QMenu(self)
        open_mesh_editor_action = None
        continue_work_action = None
        if hasattr(menu, "setToolTipsVisible"):
            menu.setToolTipsVisible(True)

        menu_icons = archive_context_menu_icons()

        def _add_menu_section(kind: str, label: str) -> None:
            menu.addSection(menu_icons[kind], label)

        def _copy_archive_filename(current_entry: ArchiveEntry) -> None:
            QApplication.clipboard().setText(current_entry.basename)
            self.shell.set_status_message(f"Copied filename to clipboard: {current_entry.basename}")

        _add_menu_section("view", "View + Inspect")
        preview_action = menu.addAction(menu_icons["view"], "Preview")
        preview_action.triggered.connect(lambda _checked=False, current_entry=entry: self._render_archive_preview(current_entry))
        preview_window_action = menu.addAction(menu_icons["view"], "Open Preview Window...")
        preview_window_action.triggered.connect(
            lambda _checked=False, current_entry=entry: self._open_archive_reference_preview_entry(current_entry)
        )

        _add_menu_section("file", "File")
        copy_filename_action = menu.addAction(menu_icons["file"], "Copy Filename")
        copy_filename_action.setToolTip("Copy only the archive file name, without folders.")
        copy_filename_action.triggered.connect(
            lambda _checked=False, current_entry=entry: _copy_archive_filename(current_entry)
        )
        export_file_action = menu.addAction(menu_icons["file"], "Export File...")
        export_file_action.triggered.connect(
            lambda _checked=False, current_entry=entry: self._export_archive_reference_entry(current_entry, title="Export Archive File")
        )
        extract_file_action = menu.addAction(menu_icons["file"], "Extract File...")
        extract_file_action.triggered.connect(
            lambda _checked=False: self._extract_current_archive_file()
        )
        extract_selected_action = menu.addAction(menu_icons["file"], "Extract Selected")
        extract_selected_action.triggered.connect(lambda _checked=False: self.extract_selected_archive_entries())
        extract_filtered_action = menu.addAction(menu_icons["file"], "Extract Filtered")
        extract_filtered_action.triggered.connect(lambda _checked=False: self.extract_filtered_archive_entries())
        scope_file_action = menu.addAction(menu_icons["file"], "Show Only This File")
        scope_file_action.triggered.connect(lambda _checked=False: self._scope_current_archive_entry_only())

        _add_menu_section("workflow", "Workflow")
        import_loose_mod_action = menu.addAction(menu_icons["workflow"], "Import Loose Mod Folder...")
        import_loose_mod_action.triggered.connect(lambda _checked=False: self._open_archive_loose_mod_overlay_dialog())

        if self._archive_entry_supports_family_context_actions(entry):
            _add_menu_section("family", "Asset Family")
            family_action = menu.addAction(menu_icons["family"], "Asset Family...")
            family_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._open_archive_asset_family_workspace_dialog(current_entry)
            )
            scope_family_action = menu.addAction(menu_icons["family"], "Filter to Family")
            scope_family_action.setToolTip("Filter Archive Files to the required/recommended files in this Asset Family.")
            scope_family_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._scope_archive_asset_family_for_entry(current_entry, include_hints=False)
            )
            export_family_action = menu.addAction(menu_icons["family"], "Export Family...")
            export_family_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._export_archive_asset_family_for_entry(current_entry, include_hints=False)
            )

        if entry.extension in ARCHIVE_MESH_EXTENSIONS:
            _add_menu_section("mesh", "Mesh Export")
            export_glb_action = menu.addAction(menu_icons["mesh"], "Export This Model as GLB...")
            export_glb_action.triggered.connect(lambda _checked=False, current_entry=entry: self._start_archive_mesh_export(current_entry, "glb"))
            export_fbx_action = menu.addAction(menu_icons["mesh"], "Export This Model as FBX...")
            export_fbx_action.triggered.connect(lambda _checked=False, current_entry=entry: self._start_archive_mesh_export(current_entry, "fbx"))
            export_obj_action = menu.addAction(menu_icons["mesh"], "Export This Model as OBJ...")
            export_obj_action.setToolTip("Keep the mesh's original vertex positions.")
            export_obj_action.triggered.connect(lambda _checked=False, current_entry=entry: self._start_archive_mesh_export(current_entry, "obj"))
            if entry.extension == ".pac":
                export_neutral_obj_action = menu.addAction(menu_icons["mesh"], "Export This Model as OBJ (Neutral Appearance)...")
                export_neutral_obj_action.setToolTip("Bake the character's neutral appearance into the OBJ.")
                export_neutral_obj_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._start_archive_mesh_export(
                        current_entry, "obj", bake_neutral_appearance=True,
                    )
                )
            menu.addSeparator()
            batch_glb_action = menu.addAction(menu_icons["mesh"], "Batch Export Selected Models as GLB...")
            batch_glb_action.triggered.connect(lambda: self._export_selected_archive_models("glb"))
            batch_fbx_action = menu.addAction(menu_icons["mesh"], "Batch Export Selected Models as FBX...")
            batch_fbx_action.triggered.connect(lambda: self._export_selected_archive_models("fbx"))
            batch_obj_action = menu.addAction(menu_icons["mesh"], "Batch Export Selected Models as OBJ...")
            batch_obj_action.triggered.connect(lambda: self._export_selected_archive_models("obj"))
            menu.addSeparator()
            export_character_dependencies_action = menu.addAction(menu_icons["mesh"], "Export Character and Related Game Files...")
            export_character_dependencies_action.setToolTip(
                "Collect the selected body/model with its strict appearance, prefab, material, texture, skeleton, physics, and motion dependencies."
            )
            export_character_dependencies_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._export_character_dependency_package_for_entry(current_entry)
            )
            _add_menu_section("mesh", "Mesh Edit")
            open_mesh_editor_action = menu.addAction(menu_icons["mesh"], "Open in Mesh Editor")
            set_bridge = getattr(self, "archive_remote_bridge", None)
            if callable(getattr(set_bridge, "item_set_contains", None)) and set_bridge.item_set_contains(entry):
                open_set_action = menu.addAction(menu_icons["mesh"], "Open set in Mesh Editor")
                from cdmw.ui.mesh_editor.item_set_preparation import prepare_item_set_for_editor
                def open_set(target=entry) -> None:
                    # This open takes the Scene panel's unticked parts, and no later one (8.9).
                    take = getattr(self.shell, "_take_pending_hidden_parts_for_open", None)
                    if callable(take):
                        take()
                    prepare_item_set_for_editor(self.shell, target, edit_set=True)

                open_set_action.triggered.connect(lambda _checked=False, run=open_set: QTimer.singleShot(0, run))
                preview_file_action = menu.addAction("Preview only this file")
                preview_file_action.triggered.connect(set_bridge.preview_only_current_file)
            from cdmw.ui.archive_browser.context_commands import scene_add_reason

            add_scene_action = menu.addAction(menu_icons["mesh"], "Add to scene")
            add_scene_why = scene_add_reason(self, entry)
            add_scene_action.setEnabled(not add_scene_why)
            if add_scene_why:
                add_scene_action.setToolTip(add_scene_why)
            else:
                count = set_bridge.scene_file_count()
                if count:
                    add_scene_action.setToolTip(
                        f"Show this model in the preview with the scene's other models. Models in the scene now: {count}. "
                        "Open ticked parts in Mesh Editor then edits them together."
                    )
                else:
                    add_scene_action.setToolTip("Start a scene with this model, then add more models to show them together.")
                add_scene_action.triggered.connect(lambda _checked=False, bridge=set_bridge: bridge.add_to_scene())
            continue_work_action = menu.addAction(menu_icons["mesh"], "Continue Earlier Work...")
            continue_work_action.setToolTip("Show your saved drafts and built mods made from this file.")

        if str(entry.extension or "").lower() == ".hkx":
            _add_menu_section("physics", "Physics / HKX")
            physics_editor_action = menu.addAction(menu_icons["physics"], "Edit HKX Physics...")
            physics_editor_action.setToolTip("Change ragdoll joint limits and stiffness, rename physics names, or swap an item's collision, and save a DMM mod. "
                                              "Experimental: edited physics has not been tested in game.")
            physics_editor_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._open_hkx_physics_editor_for_entry(current_entry)
            )

        if entry.extension in {".meshinfo", ".motionblending", ".paa", ".paa_metabin", ".pae", ".paem", ".papr", ".paseq", ".paseqc", ".paschedule", ".paschedulepath", ".pastage", ".prefab", ".pappt", ".pamhc", ".seqmt"}:
            _add_menu_section("data", "Structured Data")
            inspect_sidecar_action = menu.addAction(menu_icons["data"], "Inspect Structured Data...")
            inspect_sidecar_action.triggered.connect(lambda _checked=False: self._inspect_current_archive_binary_sidecar())
            export_sidecar_json_action = menu.addAction(menu_icons["data"], "Export Decode JSON...")
            export_sidecar_json_action.triggered.connect(lambda _checked=False: self._export_current_archive_binary_sidecar_json())
            if entry.extension == ".prefab":
                inspect_prefab_action = menu.addAction(menu_icons["data"], "Open Prefab Inspector (Quick Dialog)...")
                inspect_prefab_action.setToolTip(
                    "Browse the prefab's objects and declared fields, and retarget its asset paths."
                )
                inspect_prefab_action.triggered.connect(lambda _checked=False: self._open_current_archive_prefab_inspector())
                export_prefab_edit_json_action = menu.addAction(menu_icons["data"], "Export Prefab Edit JSON...")
                export_prefab_edit_json_action.triggered.connect(lambda _checked=False: self._export_current_archive_prefab_edit_json())
                import_prefab_edit_json_action = menu.addAction(menu_icons["data"], "Import Prefab Edit JSON...")
                import_prefab_edit_json_action.triggered.connect(lambda _checked=False: self._import_current_archive_prefab_edit_json())

        if entry.extension == ".pab":
            _add_menu_section("data", "Structured Data")
            add_bones_action = menu.addAction(menu_icons["data"], "Add Bones...")
            add_bones_action.setToolTip(
                "Add child bones for capes, long hair or tails, then save the skeleton as a mod-ready loose package. "
                "Experimental: a skeleton with added bones has not been tested in game."
            )
            add_bones_action.triggered.connect(lambda _checked=False: self._open_current_archive_pab_bone_editor())
            export_pab_edit_json_action = menu.addAction(menu_icons["data"], "Export Skeleton Edit JSON...")
            export_pab_edit_json_action.setToolTip(
                "Write the skeleton's bones as JSON with an empty list for adding child bones."
            )
            export_pab_edit_json_action.triggered.connect(lambda _checked=False: self._export_current_archive_pab_edit_json())
            import_pab_edit_json_action = menu.addAction(menu_icons["data"], "Import Skeleton Edit JSON...")
            import_pab_edit_json_action.setToolTip(
                "Add the child bones listed in Skeleton Edit JSON and write the skeleton as a mod-ready loose package."
            )
            import_pab_edit_json_action.triggered.connect(lambda _checked=False: self._import_current_archive_pab_edit_json())

        if entry.extension in {".paac", ".paacdesc"}:
            _add_menu_section("data", "Action Chart")
            if is_editable_action_chart_path(entry.path):
                edit_chart_action = menu.addAction(menu_icons["data"], "Edit Action Chart (Experimental)...")
                edit_chart_action.setToolTip(
                    "Change the chart's clips, blend spaces, sockets, effects and timing, then export a DMM mod."
                )
                edit_chart_action.triggered.connect(lambda _checked=False: self._open_current_archive_action_chart_editor())
                speed_action = menu.addAction(menu_icons["data"], "Animation Speed in Motion & Combat (Experimental)...")
                speed_action.setToolTip("Change how fast this chart's moves play by factor and export a DMM mod.")
                speed_action.triggered.connect(lambda _checked=False: self._open_current_archive_speed_tuning())
                motion_action = menu.addAction(menu_icons["data"], "Open in Motion & Combat")
                motion_action.setToolTip("See this chart's combat events and play its moves on its own skeleton "
                                         "(Moves & Speed > All charts).")
                motion_action.triggered.connect(
                    lambda _checked=False: self._open_current_archive_chart_in_motion_combat())
            find_chart_action = menu.addAction(menu_icons["data"], "Find Action Chart by Character...")
            find_chart_action.setToolTip("Pick a character and weapon slot to open the chart it uses.")
            find_chart_action.triggered.connect(lambda _checked=False: self._open_action_chart_finder())

        if entry.extension == ".paseq":
            edit_decal_action = menu.addAction(menu_icons["data"], "Edit Skinned Decal...")
            edit_decal_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._edit_archive_skinned_decal(current_entry)
            )

        if entry.extension in {".paseq", ".paseqc", ".pastage", ".pabgh"}:
            edit_structured_action = menu.addAction(menu_icons["data"], "Edit Structured Data Safely...")
            edit_structured_action.setToolTip(
                "Create an edited sidecar copy using only fixed-size string edits or validated PABGH table rows."
            )
            edit_structured_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._edit_archive_structured_binary_sidecar(current_entry)
            )

        if is_material_sidecar_entry(entry):
            _add_menu_section("texture", "Material")
            edit_material_action = menu.addAction(menu_icons["texture"], "Edit Material Values...")
            edit_material_action.setToolTip(
                "Inspect and edit values in this material sidecar and export a DMM loose mod."
            )
            edit_material_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._open_material_sidecar_editor(current_entry)
            )

        if entry.extension in {".staticinfoheader", ".staticinfobody"}:
            from cdmw.core.static_table_records import DECODED_TABLES
            from cdmw.ui.archive_browser.game_table_actions import table_kind

            _add_menu_section("data", "Game Data Table")
            edit_table_action = menu.addAction(menu_icons["data"], "Edit Game Table Values...")
            if table_kind(entry.path) in DECODED_TABLES:
                edit_table_action.setToolTip(
                    "Change values in this table's rows and export a DMM mod or loose files."
                )
                edit_table_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._open_game_table_editor(current_entry)
                )
            else:
                edit_table_action.setEnabled(False)
                edit_table_action.setToolTip(
                    f"CDMW has no closed record schema to edit {entry.basename} safely yet."
                )

        if entry.extension == ".pasound":
            _add_menu_section("audio", "Audio")
            open_names_action = menu.addAction(menu_icons["audio"], "Open in Audio Studio")
            open_names_action.setToolTip("Show the Wwise names this file holds in Audio & Voiceover.")
            open_names_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._open_audio_studio(current_entry.path)
            )

        if entry.extension in ARCHIVE_AUDIO_EXPORT_EXTENSIONS or entry.extension in ARCHIVE_AUDIO_PATCH_EXTENSIONS:
            _add_menu_section("audio", "Audio")
            export_audio_action = menu.addAction(menu_icons["audio"], "Export WAV...")
            export_audio_action.triggered.connect(
                lambda _checked=False, current_entry=entry: self._start_archive_audio_export(current_entry)
            )
            if entry.extension in ARCHIVE_AUDIO_PATCH_EXTENSIONS:
                import_audio_action = menu.addAction(menu_icons["audio"], "Import WAV as Loose Mod...")
                import_audio_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._start_archive_audio_patch(current_entry)
                )
            if entry.extension in {".bnk", ".wem"}:
                open_audio_studio_action = menu.addAction(menu_icons["audio"], "Open in Audio Studio")
                open_audio_studio_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._open_audio_studio(current_entry.path)
                )
            if entry.extension == ".bnk":
                replace_bank_sound_action = menu.addAction(menu_icons["audio"], "Replace Embedded Sound as Loose Mod...")
                replace_bank_sound_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._start_archive_bank_media_replace(current_entry)
                )
                edit_bank_action = menu.addAction(menu_icons["audio"], "Edit Sound Bank as Loose Mod...")
                edit_bank_action.triggered.connect(
                    lambda _checked=False, current_entry=entry: self._start_archive_sound_bank_edit(current_entry)
                )

        _add_menu_section("data", "Advanced")
        hex_inspector_action = menu.addAction(menu_icons["data"], "Inspect / Patch Hex (Advanced)...")
        hex_inspector_action.setToolTip(
            "Inspect raw bytes with decoded structure highlights and optionally export fixed-size in-place byte patches as a DMM mod. "
            "Experimental; raw patches are tied to the current game build."
        )
        hex_inspector_action.triggered.connect(
            lambda _checked=False, current_entry=entry: self._open_hex_inspector_for_entry(current_entry)
        )

        elapsed_ms = max(0.0, (time.perf_counter() - context_started_at) * 1000.0)
        self.shell.append_archive_log(
            f"Archive context menu timing | build={elapsed_ms:.0f}ms | path={entry.path}",
            verbose=True,
        )
        chosen_action = menu.exec(self.archive_tree.viewport().mapToGlobal(position))
        if open_mesh_editor_action is not None and chosen_action is open_mesh_editor_action:
            self._queue_archive_mesh_editor_context_launch(entry)
        elif continue_work_action is not None and chosen_action is continue_work_action:
            # Open the list after the native context-menu loop has unwound.
            QTimer.singleShot(0, lambda path=entry.path: self.shell._open_mesh_editor_saved_work(path))

    def _preview_current_archive_entry(self) -> None:
        entry = self._current_archive_action_entry("Preview")
        if entry is None:
            return
        self._render_archive_preview(entry)

    def _open_current_archive_preview_window(self) -> None:
        entry = self._current_archive_action_entry("Open Preview Window")
        if entry is None:
            return
        self._open_archive_reference_preview_entry(entry)

    def _copy_current_archive_filename(self) -> None:
        entry = self._current_archive_action_entry("Copy Filename")
        if entry is None:
            return
        QApplication.clipboard().setText(entry.basename)
        self.shell.set_status_message(f"Copied filename to clipboard: {entry.basename}")

    def _export_current_archive_file(self) -> None:
        entry = self._current_archive_action_entry("Export File")
        if entry is None:
            return
        self._export_archive_reference_entry(entry, title="Export Archive File")

    def _extract_current_archive_file(self, *, output_root_override: Optional[Path] = None) -> None:
        entry = self._current_archive_action_entry("Extract File")
        if entry is None:
            return
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2:
            selection = remote_bridge.current_entry_export_selection()
            if selection is None:
                self.shell.set_status_message("Select an archive file before using Extract File.", error=True)
                return
            self._run_remote_archive_export(
                selection,
                allow_original_dds_root=output_root_override is None,
                description=f"Extracting {entry.basename}...",
                output_root_override=output_root_override,
            )
            return
        self._run_archive_extract(
            [entry],
            allow_original_dds_root=output_root_override is None,
            description=f"Extracting {entry.basename}...",
            output_root_override=output_root_override,
        )

    def _scope_current_archive_asset_family(self) -> None:
        entry = self._current_archive_action_entry("Filter to Family")
        if entry is None:
            return
        self._scope_archive_asset_family_for_entry(entry, include_hints=False)

    def _export_current_archive_asset_family(self) -> None:
        entry = self._current_archive_action_entry("Export Family")
        if entry is None:
            return
        self._export_archive_asset_family_for_entry(entry, include_hints=False)

    def _open_current_archive_source_mix_package(self) -> None:
        entry = self._current_archive_action_entry("Build Loose Package From Sources")
        if entry is None:
            return
        self._open_archive_source_mix_package_dialog(entry)

    def _export_current_archive_character_dependency_package(self) -> None:
        entry = self._current_archive_action_entry("Export Character and Related Game Files")
        if entry is None:
            return
        self._export_character_dependency_package_for_entry(entry)


__all__ = [
    "ArchiveBrowserAction",
    "ArchiveBrowserActionMixin",
    "archive_context_menu_icon",
    "archive_context_menu_icons",
]
