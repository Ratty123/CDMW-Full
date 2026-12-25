"""Archive browser action descriptors."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Optional, Tuple

from PySide6.QtCore import QItemSelectionModel, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QPushButton

from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.services.material_sidecar_service import is_material_sidecar_entry
from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser.workflow_dependencies import (
    ArchiveWorkflowDependenciesUnavailable,
    archive_workflow_dependency_context,
)


@dataclass(frozen=True, slots=True)
class ArchiveBrowserAction:
    key: str
    text: str


class ArchiveBrowserActionMixin:
    """Archive browser button action handlers."""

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

    def _sync_archive_model_action_menu_buttons(self) -> None:
        """The group buttons above the preview work as soon as a file is selected."""

        from cdmw.ui.archive_browser.file_menu import GROUP_TOOLTIPS

        selected = isinstance(self._current_archive_entry(), ArchiveEntry)
        for key in GROUP_TOOLTIPS:
            button = getattr(self, f"archive_{key}_menu_button", None)
            if button is not None:
                button.setEnabled(selected)
                button.setToolTip(GROUP_TOOLTIPS[key] if selected else "Select an archive file first.")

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
        export_folder_action = menu.addAction("Export Folder...")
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
        if hasattr(menu, "setToolTipsVisible"):
            menu.setToolTipsVisible(True)

        from cdmw.ui.archive_browser.file_menu import file_menu_for, fill_context_menu

        keyed = fill_context_menu(menu, file_menu_for(self, entry))
        open_mesh_editor_action = keyed.get("open_mesh_editor")
        continue_work_action = keyed.get("continue_work")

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
        if entry is not None:
            self._copy_archive_entry_filename(entry)

    def _copy_archive_entry_filename(self, entry: ArchiveEntry) -> None:
        QApplication.clipboard().setText(entry.basename)
        self.shell.set_status_message(f"Copied filename to clipboard: {entry.basename}")

    def _open_archive_entry_in_textures(self, entry: ArchiveEntry) -> None:
        """Open one game texture in Textures, at the Edit mode."""

        self.shell.textures._open_archive_entry_in_texture_editor(entry)

    def _open_archive_model_export(self, entry: Optional[ArchiveEntry] = None) -> None:
        """Export Model: one window for the format and for one or every selected model."""

        from cdmw.ui.archive_browser import mesh_batch_export_controller as batch
        from cdmw.ui.archive_browser.model_export_dialog import FORMAT_SETTING, ModelExportDialog

        entry = entry or self._current_archive_mesh_entry()
        if entry is None:
            self.shell.set_status_message("Select a PAC, PAM or PAMLOD model first.", error=True)
            return
        settings = getattr(self.shell, "settings", None)
        nodes = tuple(self.archive_tree.selectedItems())
        dialog = ModelExportDialog(
            entry.basename,
            selected_count=len(batch.selected_batch_models(self, nodes)),
            # Rows the flat list has not loaded yet are read when the export starts.
            selected_more=batch.batch_selection_has_unloaded_rows(self, nodes),
            can_bake_neutral=str(entry.extension or "").lower() == ".pac",
            export_format=str(settings.value(FORMAT_SETTING, "glb") if settings is not None else "glb"),
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        choice = dialog.choice()
        if settings is not None:
            settings.setValue(FORMAT_SETTING, choice.export_format)
        if choice.selected_models:
            self._export_selected_archive_models(choice.export_format)
        elif choice.neutral_appearance:
            self._start_archive_mesh_export(entry, choice.export_format, bake_neutral_appearance=True)
        else:
            self._start_archive_mesh_export(entry, choice.export_format)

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
]
