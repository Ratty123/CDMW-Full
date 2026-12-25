from __future__ import annotations
"""File, project, export, and handoff UI coordination for Textures."""

import dataclasses
import os
import threading
from pathlib import Path
from typing import Callable, Optional
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox
from cdmw.constants import APP_TITLE
from cdmw.core.filesystem import logical_path, resolve_logical_path
from cdmw.domain.textures.editor_presets import (
    MATCH_ORIGINAL_DDS_FORMAT,
    texture_editor_dds_format_label,
    texture_editor_dds_preset,
)
from cdmw.models import TextureEditorSourceBinding
from cdmw.services.texture_editor_service import (
    TextureEditorNativeDdsOptions,
    TextureEditorNativeDdsResult,
    native_texture_editor_backend_status_text,
)
from cdmw.ui.texture_workflow.editor_action_state import texture_editor_atlas_action_state
from cdmw.ui.texture_workflow.editor_export_state import (
    texture_editor_compressed_preview_dds_path,
    texture_editor_compressed_preview_status_text,
    texture_editor_compressed_preview_task_label,
    texture_editor_dds_default_path,
    texture_editor_document_with_last_flattened_output,
    texture_editor_existing_project_status_text,
    texture_editor_flattened_png_default_path,
    texture_editor_flattened_png_status_text,
    texture_editor_flattened_png_task_label,
    texture_editor_grid_slices_status_text,
    texture_editor_grid_slices_task_label,
    texture_editor_handoff_delivery_state,
    texture_editor_handoff_export_suffix,
    texture_editor_handoff_source_binding,
    texture_editor_native_dds_status_text,
    texture_editor_native_dds_task_label,
    texture_editor_open_project_history_label,
    texture_editor_open_project_status_text,
    texture_editor_open_project_task_label,
    texture_editor_project_default_path,
    texture_editor_save_project_status_text,
    texture_editor_save_project_task_label,
    texture_editor_selection_region_default_path,
    texture_editor_selection_region_missing_status_text,
    texture_editor_selection_region_status_text,
    texture_editor_selection_region_task_label,
    texture_editor_workspace_export_task_label,
)
from cdmw.ui.texture_workflow.editor_export_tasks import (
    copy_texture_editor_layer_pixels,
    create_texture_editor_source_document_task,
    export_texture_editor_flattened_png_task,
    export_texture_editor_grid_slices_task,
    export_texture_editor_native_dds_task,
    export_texture_editor_region_png_task,
    export_texture_editor_workspace_png_task,
    load_texture_editor_project_task,
    preview_texture_editor_native_dds_task,
    save_texture_editor_project_task,
)
from cdmw.ui.texture_workflow.editor_floating_state import (
    texture_editor_snapshot_floating_pixels,
    with_composited_floating_selection,
)
from cdmw.ui.texture_workflow.editor_selection_state import current_texture_editor_selection_bounds
from cdmw.ui.texture_workflow.editor_session import (
    create_texture_editor_session,
    texture_editor_active_session_label_update_state,
    texture_editor_existing_project_session_index,
    texture_editor_existing_source_session_index,
)
from cdmw.ui.texture_workflow.editor_source_binding import (
    texture_editor_browse_archive_request_path,
    texture_editor_compare_request_state,
    texture_editor_existing_source_status_text,
    texture_editor_open_source_history_label,
    texture_editor_open_source_status_text,
    texture_editor_open_source_task_label,
)

class TextureEditorFileIoUiMixin:
    def _selected_native_dds_preset_key(self) -> str:
        return str(self.native_dds_preset_combo.currentData() or "base_color")

    def _refresh_native_dds_format_options(self) -> None:
        current = str(self.native_dds_format_combo.currentData() or "")
        current_mip = str(self.native_dds_mip_combo.currentData() or "")
        preset = texture_editor_dds_preset(self._selected_native_dds_preset_key())
        self.native_dds_format_combo.blockSignals(True)
        self.native_dds_format_combo.clear()
        original = self._original_dds_output()
        if original is not None:
            self.native_dds_format_combo.addItem(f"Same as original ({original.dds_format})", MATCH_ORIGINAL_DDS_FORMAT)
        for dds_format in preset.allowed_formats:
            self.native_dds_format_combo.addItem(texture_editor_dds_format_label(dds_format), dds_format)
        index = self.native_dds_format_combo.findData(current)
        if index < 0:
            index = self.native_dds_format_combo.findData(preset.default_format)
        self.native_dds_format_combo.setCurrentIndex(max(0, index))
        self.native_dds_format_combo.blockSignals(False)

        self.native_dds_mip_combo.blockSignals(True)
        self.native_dds_mip_combo.clear()
        self.native_dds_mip_combo.addItem("Preset Mips", "")
        mip_labels = {"full": "Full Mips", "single": "Single Mip"}
        for mode in preset.allowed_mip_modes:
            self.native_dds_mip_combo.addItem(mip_labels.get(mode, mode.title()), mode)
        mip_index = self.native_dds_mip_combo.findData(current_mip)
        self.native_dds_mip_combo.setCurrentIndex(max(0, mip_index))
        self.native_dds_mip_combo.blockSignals(False)
        self.native_dds_status_label.setText(native_texture_editor_backend_status_text())

    def _original_dds_path(self) -> Path | None:
        """The DDS this document was opened from or matched to."""

        binding = getattr(getattr(self, "document", None), "source_binding", None)
        for text in (getattr(binding, "original_dds_path", ""), getattr(binding, "source_path", "")):
            if str(text or "").lower().endswith(".dds") and Path(text).is_file():
                return Path(text)
        return None

    def _original_dds_output(self):
        """How that DDS is stored, or None when there is none or CDMW cannot write its format."""

        from cdmw.domain.textures.original_output import TextureOutputRefused, check_texture_editable

        path = self._original_dds_path()
        try:
            return check_texture_editable(path) if path is not None else None
        except TextureOutputRefused:
            return None

    def _sync_native_dds_preset_for_document(self) -> None:
        document = getattr(self, "document", None)
        if document is None:
            return
        binding = document.source_binding
        tex_type = str(getattr(binding, "texture_type", "") or "").strip().lower()
        original = self._original_dds_output()
        orig_fmt = str(getattr(binding, "original_dds_format", "") or "").strip().upper()
        if original is not None:
            orig_fmt = original.dds_format
        if tex_type == "normal" or orig_fmt.startswith("BC5"):
            preset_key = "normal"
        elif tex_type == "emissive":
            preset_key = "emissive"
        elif tex_type in {"ui", "icon"}:
            preset_key = "ui_icon"
        elif tex_type in {"height", "displacement"} or orig_fmt.startswith(("R8_", "R16_")):
            preset_key = "height_scalar"
        elif tex_type in {"mask", "roughness", "metalness", "ao", "vector", "material"} or (
            orig_fmt and not orig_fmt.endswith("_SRGB") and orig_fmt.startswith("BC7")
        ):
            preset_key = "mask_packed"
        else:
            preset_key = "base_color"
        preset_idx = self.native_dds_preset_combo.findData(preset_key)
        if preset_idx >= 0:
            self.native_dds_preset_combo.blockSignals(True)
            self.native_dds_preset_combo.setCurrentIndex(preset_idx)
            self.native_dds_preset_combo.blockSignals(False)
        self._refresh_native_dds_format_options()
        if orig_fmt:
            fmt_idx = self.native_dds_format_combo.findData(
                MATCH_ORIGINAL_DDS_FORMAT if original is not None else orig_fmt)
            if fmt_idx >= 0:
                self.native_dds_format_combo.setCurrentIndex(fmt_idx)

    def _handle_native_dds_preset_changed(self, *_args: object) -> None:
        """A chosen preset brings its own format, in place of the original's."""

        self._refresh_native_dds_format_options()
        if self.native_dds_format_combo.currentData() == MATCH_ORIGINAL_DDS_FORMAT:
            preset = texture_editor_dds_preset(self._selected_native_dds_preset_key())
            self.native_dds_format_combo.setCurrentIndex(self.native_dds_format_combo.findData(preset.default_format))

    def _refresh_native_dds_mip_state(self, *_args: object) -> None:
        # The original's own mips are repeated together with its format.
        self.native_dds_mip_combo.setEnabled(
            self.native_dds_format_combo.isEnabled()
            and self.native_dds_format_combo.currentData() != MATCH_ORIGINAL_DDS_FORMAT
        )

    def _native_dds_options(self, output_path: Path, *, overwrite: bool = True) -> TextureEditorNativeDdsOptions:
        return TextureEditorNativeDdsOptions(
            output_path=output_path,
            preset_key=self._selected_native_dds_preset_key(),
            dds_format=str(self.native_dds_format_combo.currentData() or ""),
            mip_mode=str(self.native_dds_mip_combo.currentData() or ""),
            overwrite=overwrite,
            preview_max_dimension=1024,
            temp_root=Path(self.workspace_root) / "native_temp",
            original_dds_path=self._original_dds_path(),
        )

    def _emit_native_dds_ready(self, path: Path, *, commit_mode: str) -> None:
        if self.document is not None:
            self.native_dds_ready.emit(str(path), texture_editor_handoff_source_binding(self.document, mesh_commit_mode=commit_mode))
    def _refresh_atlas_action_state(self, *, has_doc: bool, busy: bool) -> None:
        atlas_actions = texture_editor_atlas_action_state(
            self.document,
            busy=busy,
            has_selection_bounds=current_texture_editor_selection_bounds(self.document) is not None,
        )
        self.atlas_section.setVisible(has_doc)
        self.atlas_padding_spin.setEnabled(atlas_actions.controls_enabled)
        self.atlas_trim_checkbox.setEnabled(atlas_actions.controls_enabled)
        self.atlas_skip_empty_checkbox.setEnabled(atlas_actions.controls_enabled)
        self.atlas_export_selection_button.setEnabled(atlas_actions.export_selection_enabled)
        self.atlas_export_grid_button.setEnabled(atlas_actions.export_grid_enabled)
        self.history_list.setEnabled(atlas_actions.history_list_enabled)
    def export_selection_region(self, *, report_result=None) -> None:
        if self.document is None:
            return
        bounds = current_texture_editor_selection_bounds(self.document)
        if bounds is None:
            self._set_status(texture_editor_selection_region_missing_status_text(), True)
            return
        output_path_text, _selected = QFileDialog.getSaveFileName(
            self,
            "Export selection region",
            str(texture_editor_selection_region_default_path(self.document, self._last_save_dir)),
            "PNG files (*.png)",
        )
        if not output_path_text:
            return
        output_path = Path(output_path_text).expanduser().resolve()
        self._last_save_dir = str(output_path.parent)
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )
        document = dataclasses.replace(document)
        padding = int(self.atlas_padding_spin.value())
        trim_transparent = bool(self.atlas_trim_checkbox.isChecked())
        def _task() -> object:
            return export_texture_editor_region_png_task(
                document,
                layer_pixels,
                output_path,
                bounds,
                padding=padding,
                trim_transparent=trim_transparent,
            )
        def _on_success(result: object) -> None:
            self._set_status(texture_editor_selection_region_status_text(Path(str(result))), False)
        self._run_async_task(
            report_result=report_result,
            label=texture_editor_selection_region_task_label(),
            task=_task,
            on_success=_on_success,
        )

    def export_grid_slices(self) -> None:
        if self.document is None:
            return
        output_dir_text = QFileDialog.getExistingDirectory(
            self,
            "Export grid slices",
            self._last_save_dir,
        )
        if not output_dir_text:
            return
        self.export_grid_slices_to(Path(output_dir_text))

    def export_grid_slices_to(self, output_dir: Path, *, report_result=None, new_folder=False) -> None:
        output_dir = output_dir.expanduser().resolve()
        self._last_save_dir = str(output_dir)
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )
        document = dataclasses.replace(document)
        cell_size = int(self.grid_size_spin.value())
        padding = int(self.atlas_padding_spin.value())
        trim_transparent = bool(self.atlas_trim_checkbox.isChecked())
        skip_empty = bool(self.atlas_skip_empty_checkbox.isChecked())

        def export(folder):
            return export_texture_editor_grid_slices_task(
                document,
                layer_pixels,
                folder,
                cell_size=cell_size,
                padding=padding,
                trim_transparent=trim_transparent,
                skip_empty=skip_empty,
            )

        def _task():
            if not new_folder:
                return export(output_dir)
            from tempfile import TemporaryDirectory
            # Publish the complete new atlas folder in one rename on the same volume.
            with TemporaryDirectory(dir=output_dir.parent) as staging:
                folder = Path(staging) / "slices"
                files = export(folder)
                folder.rename(output_dir)
                return [output_dir / file.name for file in files]

        def _on_success(result: object) -> None:
            exported = result if isinstance(result, list) else []
            self._set_status(texture_editor_grid_slices_status_text(output_dir, len(exported)), False)

        self._run_async_task(
            report_result=report_result,
            label=texture_editor_grid_slices_task_label(),
            task=_task,
            on_success=_on_success,
        )

    def request_browse_archive(self) -> None:
        self.browse_archive_requested.emit(texture_editor_browse_archive_request_path(self.document))

    def request_open_compare(self) -> None:
        state = texture_editor_compare_request_state(self.document)
        if not state.can_request or state.binding is None:
            self._set_status(state.status_text, state.error)
            return
        self.open_in_compare_requested.emit(state.relative_path, state.binding)

    def open_file_dialog(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open image or DDS for Textures",
            self._last_open_dir,
            "Supported files (*.png *.dds *.jpg *.jpeg *.bmp *.tga *.webp *.tif *.tiff);;All files (*.*)",
        )
        if not file_path:
            return
        self._last_open_dir = str(Path(file_path).expanduser().resolve().parent)
        self.open_source_path(Path(file_path), binding=TextureEditorSourceBinding(launch_origin="file"))

    def open_project_dialog(self) -> None:
        project_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Textures project",
            self._last_open_dir,
            "Textures projects (*.ctfedit.json);;JSON files (*.json);;All files (*.*)",
        )
        if not project_path:
            return
        self._last_open_dir = str(Path(project_path).expanduser().resolve().parent)
        self.load_project(Path(project_path))

    @staticmethod
    def _normalized_source_key(source_path: object) -> str:
        raw = str(source_path or "").strip()
        if not raw:
            return ""
        try:
            # The preview cache hands out extended-length Windows paths, an open document
            # keeps the plain one: both are the same file.
            return os.path.normcase(os.path.abspath(os.path.expanduser(str(logical_path(raw)))))
        except Exception:
            return ""

    def _find_existing_source_session_fast(self, source_path: Path) -> int:
        target_key = self._normalized_source_key(source_path)
        if not target_key:
            return -1
        for index, session in enumerate(self._sessions):
            document = session.document
            if document is None or not document.source_binding.source_path:
                continue
            if self._normalized_source_key(document.source_binding.source_path) == target_key:
                return int(index)
        return -1

    def _activate_existing_source_session(
        self,
        existing_index: int,
        source_path: Path,
        texture_binding: Optional[TextureEditorSourceBinding],
    ) -> None:
        self._store_active_session()
        session = self._sessions[existing_index]
        document = session.document
        if document is not None and texture_binding is not None:
            # A mode/handoff may add missing context, but cannot replace the
            # original DDS or an already matched game target.
            merged_binding = dataclasses.replace(
                texture_binding,
                **{
                    field.name: getattr(document.source_binding, field.name)
                    for field in dataclasses.fields(document.source_binding)
                    if getattr(document.source_binding, field.name)
                },
            )
            session.document = dataclasses.replace(
                document,
                source_binding=merged_binding,
                technical_warning=merged_binding.technical_warning,
            )
        self._load_session_index(existing_index)
        self._refresh_metadata()
        self._refresh_canvas_status_strip()
        self._set_status(texture_editor_existing_source_status_text(source_path), False)

    def open_source_path(
        self,
        source_path: Path,
        *,
        binding: Optional[TextureEditorSourceBinding] = None,
        report_result=None,
        _reuse_request_id: Optional[int] = None,
    ) -> None:
        from cdmw.ui.texture_workflow.editor_session_ui import TextureEditorSessionUiMixin

        raw_source = Path(source_path)
        if _reuse_request_id is None:
            request_id = int(getattr(self, "_source_open_request_id", 0)) + 1
            self._source_open_request_id = request_id
            previous_pending = getattr(self, "_pending_open_source_request", None)
            self._pending_open_source_request = None
            if previous_pending is not None and previous_pending[3] is not None:
                previous_pending[3](False, "")
        else:
            request_id = int(_reuse_request_id)
            if request_id != int(getattr(self, "_source_open_request_id", 0)):
                return

        existing_index = self._find_existing_source_session_fast(raw_source)
        if existing_index >= 0:
            active_stop = getattr(self, "_active_open_source_stop_event", None)
            if active_stop is not None:
                active_stop.set()
                worker = getattr(self, "_task_worker", None)
                if worker is not None:
                    worker.stop()
            binding_snapshot = dataclasses.replace(binding) if binding is not None else None
            self._activate_existing_source_session(existing_index, raw_source, binding_snapshot)
            if report_result is not None:
                report_result(True, "")
            return

        binding_snapshot = dataclasses.replace(binding) if binding is not None else None
        if self._busy():
            active_stop = getattr(self, "_active_open_source_stop_event", None)
            if active_stop is not None:
                # Supersede an obsolete in-flight open cleanly before expensive decode/flatten work.
                active_stop.set()
                worker = getattr(self, "_task_worker", None)
                if worker is not None:
                    worker.stop()
                self._pending_open_source_request = (request_id, raw_source, binding_snapshot, report_result)
                self._set_status(texture_editor_open_source_task_label(raw_source), False)
                return

        launch_origin = binding_snapshot.launch_origin if binding_snapshot is not None else "file"
        workspace_root = Path(self.workspace_root)
        png_root_raw = self._read_configured_root_text(self.get_png_root)
        original_root_raw = self._read_configured_root_text(self.get_original_dds_root)
        existing_session_paths = tuple(
            str(session.document.source_binding.source_path)
            for session in self._sessions
            if session.document is not None and session.document.source_binding.source_path
        )
        stop_event = threading.Event()
        build_binding_fn = self._build_binding_for_source
        uses_default_builder = (
            getattr(build_binding_fn, "__func__", None)
            is TextureEditorSessionUiMixin._build_binding_for_source
        )

        def _task() -> object:
            if stop_event.is_set():
                return None
            resolved_source = raw_source.expanduser().resolve()
            if uses_default_builder:
                texture_binding = build_binding_fn(
                    resolved_source,
                    launch_origin=launch_origin,
                    binding=binding_snapshot,
                    png_root_raw=png_root_raw,
                    original_root_raw=original_root_raw,
                )
            else:
                texture_binding = build_binding_fn(
                    resolved_source,
                    launch_origin=launch_origin,
                    binding=binding_snapshot,
                )
            if stop_event.is_set():
                return None
            for existing_path in existing_session_paths:
                try:
                    if resolve_logical_path(existing_path) == resolve_logical_path(resolved_source):
                        return ("existing", request_id, resolved_source, texture_binding)
                except Exception:
                    continue
            if stop_event.is_set():
                return None
            document, layer_pixels = create_texture_editor_source_document_task(
                resolved_source,
                workspace_root=workspace_root,
                binding=texture_binding,
            )
            if stop_event.is_set():
                return None
            # The session's flatten (a full composite of the texture) runs here, on the
            # worker, not in _handle_open on the window thread.
            return (
                "opened",
                request_id,
                resolved_source,
                document,
                layer_pixels,
                create_texture_editor_session(document, layer_pixels, label=document.title),
            )

        def _handle_open(result: object) -> None:
            if result is None:
                return
            kind = result[0]  # type: ignore[index]
            completed_request_id = int(result[1])  # type: ignore[index]
            if completed_request_id != int(getattr(self, "_source_open_request_id", 0)):
                return
            if kind == "existing":
                _kind, _req_id, resolved_source, texture_binding = result  # type: ignore[misc]
                existing_idx = self._find_existing_source_session_fast(resolved_source)
                if existing_idx < 0:
                    existing_idx = texture_editor_existing_source_session_index(self._sessions, resolved_source)
                if existing_idx >= 0:
                    self._activate_existing_source_session(existing_idx, resolved_source, texture_binding)
                return
            _kind, _req_id, resolved_source, document, layer_pixels, session = result  # type: ignore[misc]
            self._create_session(document, layer_pixels, label=document.title, session=session)
            self._sync_native_dds_preset_for_document()
            self._push_history(texture_editor_open_source_history_label())
            # Only a checkpoint decoded from this DDS can reuse the original bytes.
            # Opening a layered project can also start at index zero.
            if resolved_source.suffix.lower() == ".dds":
                self.history_snapshots[self.history_index]["source_dds"] = resolved_source
            self._set_status(texture_editor_open_source_status_text(resolved_source), False)

        self._active_open_source_stop_event = stop_event
        self._active_open_source_request_id = request_id
        started = self._run_async_task(
            report_result=report_result,
            label=texture_editor_open_source_task_label(raw_source),
            task=_task,
            on_success=_handle_open,
        )
        if not started:
            self._active_open_source_stop_event = None
            self._active_open_source_request_id = 0

    def load_project(self, project_path: Path, *, report_result=None) -> None:
        resolved_project = project_path.expanduser().resolve()
        self._store_active_session()
        existing_index = texture_editor_existing_project_session_index(self._sessions, resolved_project)
        if existing_index >= 0:
            self._load_session_index(existing_index)
            self._set_status(texture_editor_existing_project_status_text(resolved_project), False)
            return

        def _task() -> object:
            return load_texture_editor_project_task(resolved_project)

        def _handle_open_project(result: object) -> None:
            document, layer_pixels, floating_pixels = result  # type: ignore[misc]
            self._create_session(document, layer_pixels, label=document.title)
            self._sync_native_dds_preset_for_document()
            self._floating_pixels = None if floating_pixels is None else floating_pixels.copy()
            self._floating_mask = None if self._floating_pixels is None else self._floating_pixels[..., 3].copy()
            self._push_history(texture_editor_open_project_history_label())
            self._refresh_ui()
            self._set_status(texture_editor_open_project_status_text(resolved_project), False)

        self._run_async_task(report_result=report_result, label=texture_editor_open_project_task_label(resolved_project), task=_task, on_success=_handle_open_project)

    def save_project_dialog(self) -> None:
        if self.document is None:
            return
        initial = texture_editor_project_default_path(self.document, self._last_save_dir)
        project_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Textures project",
            str(initial),
            "Textures projects (*.ctfedit.json)",
        )
        if not project_path:
            return
        self.save_project_to(Path(project_path))

    def save_project_to(self, project_path: Path, *, report_result=None) -> None:
        self._last_save_dir = str(Path(project_path).expanduser().resolve().parent)
        document = dataclasses.replace(self.document)
        layer_pixels = copy_texture_editor_layer_pixels(self.layer_pixels)
        floating_pixels = texture_editor_snapshot_floating_pixels(self._floating_pixels)

        def _task() -> object:
            return save_texture_editor_project_task(
                document,
                layer_pixels,
                Path(project_path),
                floating_pixels=floating_pixels,
            )

        def _handle_save(result: object) -> None:
            self.document = result  # type: ignore[assignment]
            self._mark_active_session_saved()
            label_state = texture_editor_active_session_label_update_state(
                self._sessions,
                self._active_session_index,
                self.document.title,
            )
            if label_state.can_update:
                self._sessions[label_state.index].label = label_state.label
                self._sync_document_tab_label(label_state.index)
            self._set_status(texture_editor_save_project_status_text(Path(project_path)), False)
            self._refresh_ui()

        self._run_async_task(report_result=report_result, label=texture_editor_save_project_task_label(Path(project_path)), task=_task, on_success=_handle_save)

    def _export_workspace_png(self, suffix: str, *, on_ready: Optional[Callable[[Path], None]] = None) -> None:
        if self.document is None:
            return
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )

        def _task() -> object:
            return export_texture_editor_workspace_png_task(document, layer_pixels, self.workspace_root, suffix)

        def _handle_export(result: object) -> None:
            output_path = Path(str(result))
            if self.document is not None:
                self.document = texture_editor_document_with_last_flattened_output(self.document, output_path)
                self._refresh_metadata()
            if on_ready is not None:
                on_ready(output_path)

        self._run_async_task(label=texture_editor_workspace_export_task_label(suffix), task=_task, on_success=_handle_export)

    def save_flattened_png_dialog(self) -> None:
        if self.document is None:
            return
        initial = texture_editor_flattened_png_default_path(self.document, self._last_save_dir)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save flattened PNG",
            str(initial),
            "PNG files (*.png)",
        )
        if not file_path:
            return
        self.export_png_to(Path(file_path))

    def export_png_to(self, file_path: Path, *, report_result=None) -> None:
        self._last_save_dir = str(Path(file_path).expanduser().resolve().parent)
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )

        def _task() -> object:
            return export_texture_editor_flattened_png_task(document, layer_pixels, Path(file_path))

        def _handle_save_png(result: object) -> None:
            output_path = Path(str(result))
            if self.document is not None:
                self.document = texture_editor_document_with_last_flattened_output(self.document, output_path)
                self._refresh_metadata()
            self._mark_active_session_saved()
            self._set_status(texture_editor_flattened_png_status_text(output_path), False)
            self._refresh_ui()

        self._run_async_task(report_result=report_result, label=texture_editor_flattened_png_task_label(Path(file_path)), task=_task, on_success=_handle_save_png)

    def export_dds_dialog(self) -> None:
        if self.document is None:
            return
        initial = texture_editor_dds_default_path(self.document, self._last_save_dir)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export DDS",
            str(initial),
            "DDS files (*.dds)",
        )
        if not file_path:
            return
        self.export_dds_to(Path(file_path))

    def export_dds_to(self, file_path: Path, *, report_result=None) -> None:
        output_path = Path(file_path).expanduser().resolve()
        self._last_save_dir = str(output_path.parent)
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )
        options = self._native_dds_options(output_path)

        def _task() -> object:
            return export_texture_editor_native_dds_task(document, layer_pixels, options)

        def _handle_export(result: object) -> None:
            native_result = result if isinstance(result, TextureEditorNativeDdsResult) else None
            if native_result is None:
                return
            self._mark_active_session_saved()
            self.native_dds_status_label.setText(native_texture_editor_backend_status_text())
            self._set_status(texture_editor_native_dds_status_text(native_result.dds_path, native_result.report), False)
            self._emit_native_dds_ready(native_result.dds_path, commit_mode="assign")
            self._refresh_ui()

        self._run_async_task(
            report_result=report_result,
            label=texture_editor_native_dds_task_label(output_path),
            task=_task,
            on_success=_handle_export,
        )

    def preview_compressed_dds(self) -> None:
        if self.document is None:
            return
        preset_key = self._selected_native_dds_preset_key()
        output_path = texture_editor_compressed_preview_dds_path(self.document, self.workspace_root, preset_key)
        document, layer_pixels = with_composited_floating_selection(
            dataclasses.replace(self.document),
            copy_texture_editor_layer_pixels(self.layer_pixels),
            texture_editor_snapshot_floating_pixels(self._floating_pixels),
        )
        options = self._native_dds_options(output_path)

        def _task() -> object:
            return preview_texture_editor_native_dds_task(document, layer_pixels, options)

        def _handle_preview(result: object) -> None:
            native_result = result if isinstance(result, TextureEditorNativeDdsResult) else None
            if native_result is None:
                return
            if 0 <= int(self._active_session_index) < len(self._sessions) and native_result.preview_rgba is not None:
                self._sessions[int(self._active_session_index)].compressed_preview_flattened = native_result.preview_rgba.copy()
                split_index = self.view_mode_combo.findData("split")
                if split_index >= 0:
                    self.view_mode_combo.setCurrentIndex(split_index)
            self.native_dds_status_label.setText(native_texture_editor_backend_status_text())
            self._set_status(
                texture_editor_compressed_preview_status_text(native_result.preview_path or native_result.dds_path, native_result.report),
                False,
            )
            self._emit_native_dds_ready(native_result.dds_path, commit_mode="preview")
            self._refresh_ui()

        self._run_async_task(
            label=texture_editor_compressed_preview_task_label(),
            task=_task,
            on_success=_handle_preview,
        )

    def _complete_handoff_target(
        self,
        target: str,
        output_path: Path,
        source_binding: TextureEditorSourceBinding,
    ) -> None:
        delivery_state = texture_editor_handoff_delivery_state(target, output_path, source_binding)
        if delivery_state.emit_replace_assistant:
            self.send_to_replace_assistant_requested.emit(str(delivery_state.output_path), delivery_state.source_binding)
        elif delivery_state.emit_texture_workflow:
            QTimer.singleShot(
                0,
                self,
                lambda path_text=str(delivery_state.output_path), binding=delivery_state.source_binding: self.send_to_texture_workflow_requested.emit(
                    path_text,
                    binding,
                ),
            )
        elif delivery_state.emit_item_icons:
            self.send_to_item_icons_requested.emit(str(delivery_state.output_path), delivery_state.source_binding)
        self._set_status(delivery_state.status_text, False)
        self._refresh_ui()

    def _send_to_handoff_target(self, target: str) -> None:
        if self.document is None:
            return
        source_binding = texture_editor_handoff_source_binding(self.document)

        def _handle_ready(output_path: Path) -> None:
            self._complete_handoff_target(target, output_path, source_binding)

        self._export_workspace_png(texture_editor_handoff_export_suffix(target), on_ready=_handle_ready)

    def send_to_replace_assistant(self) -> None:
        if self.workspace_embedded:
            self.workspace_mode_requested.emit("review")
            return
        self._send_to_handoff_target("replace_assistant")

    def send_to_texture_workflow(self) -> None:
        if self.workspace_embedded:
            self.workspace_mode_requested.emit("upscale")
            return
        self._send_to_handoff_target("texture_workflow")

    def send_to_item_icons(self) -> None:
        self._send_to_handoff_target("item_icons")
