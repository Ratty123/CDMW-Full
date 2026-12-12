from __future__ import annotations

"""History list, undo, and restore coordination for the Texture Editor tab."""
import dataclasses
import time
from typing import Dict, Optional, Sequence, Tuple

import numpy as np
from PySide6.QtWidgets import QListWidgetItem

from cdmw.models import TextureEditorDocument, TextureEditorLayer
from cdmw.ui.texture_workflow.editor_action_state import (
    texture_editor_history_action_state,
    texture_editor_history_shared_with_mesh_editor,
    texture_editor_image_action_state,
)
from cdmw.ui.texture_workflow.editor_history_state import (
    build_texture_editor_checkpoint_record,
    build_texture_editor_delta_history_record,
    texture_editor_history_cleared_state,
    texture_editor_history_list_item_text,
    texture_editor_history_record_application_state,
    texture_editor_history_restore_state,
    texture_editor_history_selected_row_state,
    texture_editor_history_should_checkpoint,
    texture_editor_history_with_appended_record,
)
from cdmw.ui.texture_workflow.editor_history_list import append_texture_editor_history_list_record


class TextureEditorHistoryUiMixin:
    def _build_checkpoint_record(self, label: str) -> Dict[str, object]:
        return build_texture_editor_checkpoint_record(
            self.document,
            self.layer_pixels,
            label,
            timestamp=time.time(),
            floating_pixels=self._floating_pixels,
            floating_mask=self._floating_mask,
        )

    def _record_history_change(
        self,
        label: str,
        *,
        before_document: TextureEditorDocument,
        before_layer_pixels: Dict[str, object],
        kind: str,
        dirty_bounds: Optional[Tuple[int, int, int, int]] = None,
        tracked_layer_ids: Optional[Sequence[str]] = None,
        force_checkpoint: bool = False,
        before_floating_pixels: Optional[np.ndarray] = None,
        before_floating_mask: Optional[np.ndarray] = None,
    ) -> None:
        if self.document is None:
            return
        previous_count = len(self.history_snapshots)
        previous_index = self.history_index
        if texture_editor_history_should_checkpoint(
            history_count=len(self.history_snapshots),
            force_checkpoint=force_checkpoint,
        ):
            record = self._build_checkpoint_record(label)
        else:
            record = build_texture_editor_delta_history_record(
                label=label,
                before_document=before_document,
                after_document=self.document,
                before_layer_pixels=before_layer_pixels,
                after_layer_pixels=self.layer_pixels,
                kind=kind,
                timestamp=time.time(),
                dirty_bounds=dirty_bounds,
                tracked_layer_ids=tracked_layer_ids,
                before_floating_pixels=before_floating_pixels,
                after_floating_pixels=self._floating_pixels,
                before_floating_mask=before_floating_mask,
                after_floating_mask=self._floating_mask,
            )
        self.history_snapshots, self.history_index = texture_editor_history_with_appended_record(
            self.history_snapshots,
            self.history_index,
            record,
        )
        self._append_history_list_record(previous_count, previous_index)
        self._schedule_resident_texture_patch(dirty_bounds)

    def _push_history(self, label: str) -> None:
        if self.document is None:
            return
        self.history_snapshots, self.history_index = texture_editor_history_with_appended_record(
            self.history_snapshots,
            self.history_index,
            self._build_checkpoint_record(label),
        )
        self._refresh_history_list()

    def apply_external_rgba_update(
        self,
        rgba: np.ndarray,
        *,
        label: str = "3D Paint Stroke",
    ) -> bool:
        """Commit an external RGBA update (e.g. 3D viewport brush) into Undo history without echo."""

        if self.document is None:
            return False
        target_id = str(getattr(self.document, "active_layer_id", "") or "")
        if target_id not in self.layer_pixels:
            if self.layer_pixels:
                target_id = next(iter(self.layer_pixels))
            elif self.document.layers:
                target_id = self.document.layers[0].layer_id
            else:
                return False
        arr = np.asarray(rgba, dtype=np.uint8)
        if arr.ndim != 3 or arr.shape[2] != 4:
            return False
        width = int(getattr(self.document, "width", arr.shape[1]) or arr.shape[1])
        height = int(getattr(self.document, "height", arr.shape[0]) or arr.shape[0])
        if (arr.shape[0], arr.shape[1]) != (height, width):
            from PIL import Image

            resized = Image.fromarray(arr, mode="RGBA").resize((width, height), Image.Resampling.LANCZOS)
            arr = np.asarray(resized, dtype=np.uint8)
        existing_layer = next(
            (layer for layer in self.document.layers if layer.layer_id == target_id),
            None,
        )
        if existing_layer is None:
            existing_layer = TextureEditorLayer(
                layer_id=target_id,
                name="Layer 1",
                relative_png_path=f"layers/{target_id}.png",
            )
        updated_layer = dataclasses.replace(
            existing_layer,
            visible=True,
            opacity=100,
            blend_mode="normal",
            offset_x=0,
            offset_y=0,
            mask_layer_id="",
            revision=int(getattr(existing_layer, "revision", 0)) + 1,
        )
        self.document = dataclasses.replace(
            self.document,
            active_layer_id=target_id,
            layers=(updated_layer,),
            floating_selection=None,
            adjustment_layers=(),
        )
        self._floating_pixels = None
        self._floating_mask = None
        self.layer_pixels = {target_id: arr.copy()}
        self._thumbnail_cache = {}
        self._invalidate_composite_cache(None)
        self._push_history(label)
        refresh_views = getattr(self, "_refresh_editor_views", None)
        if callable(refresh_views):
            refresh_views(
                canvas=True,
                layers=True,
                adjustments=True,
                transform=True,
                history=True,
                status=True,
                tool_visibility=False,
            )
        else:
            refresh_ui = getattr(self, "_refresh_ui", None)
            if callable(refresh_ui):
                refresh_ui()
        return True

    def _apply_history_record(self, record: Dict[str, object], *, direction: str) -> None:
        state = texture_editor_history_record_application_state(
            record,
            direction=direction,
            current_layer_pixels=dict(self.layer_pixels),
            copy_patch_pixels=False,
        )
        self.document = state.document
        self.layer_pixels = state.layer_pixels
        self._floating_pixels = state.floating_pixels
        self._floating_mask = state.floating_mask
        command = record.get("command")
        dirty_bounds = command.get("dirty_bounds") if isinstance(command, dict) else None
        resolved_dirty_bounds = (
            tuple(int(value) for value in dirty_bounds)
            if isinstance(dirty_bounds, (list, tuple)) and len(dirty_bounds) == 4
            else None
        )
        layer_blobs = record.get("before_layers" if direction == "before" else "after_layers")
        if isinstance(layer_blobs, dict):
            for layer_id in layer_blobs:
                self._invalidate_layer_thumbnail(str(layer_id))
        elif record.get("checkpoint") is not None:
            self._thumbnail_cache = {}
        self._invalidate_composite_cache(resolved_dirty_bounds)
        self._schedule_resident_texture_patch(resolved_dirty_bounds)

    def _restore_history_index(self, index: int) -> None:
        state = texture_editor_history_restore_state(self.history_snapshots, index)
        if not state.can_restore:
            return
        adjacent_record: Optional[Dict[str, object]] = None
        if (
            index == self.history_index - 1
            and self.history_snapshots[self.history_index].get("checkpoint") is None
        ):
            adjacent_record = self.history_snapshots[self.history_index]
            self._apply_history_record(adjacent_record, direction="before")
        elif index == self.history_index + 1:
            adjacent_record = self.history_snapshots[index]
            self._apply_history_record(adjacent_record, direction="after")
        else:
            for replay_index in state.replay_plan.apply_indices:
                self._apply_history_record(self.history_snapshots[replay_index], direction="after")
        self.history_index = index
        self._layer_property_dirty = False
        self._adjustment_property_dirty = False
        self._pending_adjustment_before_document = None
        command = adjacent_record.get("command") if adjacent_record is not None else None
        kind = str(command.get("kind", "") or "") if isinstance(command, dict) else ""
        if kind.endswith("_stroke"):
            self._refresh_editor_views(canvas=True, history=True, status=True, tool_visibility=False)
        else:
            self._refresh_ui()
        self._set_status(state.status_text, False)

    def undo(self) -> None:
        if self.history_index <= 0:
            return
        self._restore_history_index(self.history_index - 1)

    def redo(self) -> None:
        if self.history_index >= len(self.history_snapshots) - 1:
            return
        self._restore_history_index(self.history_index + 1)

    def _refresh_history_list(self) -> None:
        self.history_list.blockSignals(True)
        self.history_list.clear()
        for index, snapshot in enumerate(self.history_snapshots):
            entry = snapshot["entry"]
            item = QListWidgetItem(entry.label)
            item.setText(texture_editor_history_list_item_text(entry.label, current=index == self.history_index))
            self.history_list.addItem(item)
        if 0 <= self.history_index < self.history_list.count():
            self.history_list.setCurrentRow(self.history_index)
        self.history_list.blockSignals(False)
        self._update_history_action_state()

    def _append_history_list_record(self, previous_count: int, previous_index: int) -> None:
        if not append_texture_editor_history_list_record(
            self.history_list,
            self.history_snapshots,
            self.history_index,
            previous_count,
            previous_index,
        ):
            self._refresh_history_list()
            return
        self._update_history_action_state()

    def _handle_history_row_changed(self, row: int) -> None:
        self._update_history_action_state()
        state = texture_editor_history_selected_row_state(
            self.history_snapshots,
            row,
            history_index=self.history_index,
        )
        if state.selected_index is None:
            return
        self._set_status(state.status_text, False)

    def _update_history_action_state(self) -> None:
        busy = self._busy()
        state = texture_editor_history_action_state(
            self.document,
            busy=busy,
            selected_row=self.history_list.currentRow(),
            history_index=self.history_index,
            history_count=len(self.history_snapshots),
        )
        self.history_restore_button.setEnabled(state.restore_enabled)
        image_actions = texture_editor_image_action_state(
            self.document, busy=busy, history_index=self.history_index,
            history_count=len(self.history_snapshots),
        )
        self.undo_button.setEnabled(image_actions.undo_enabled)
        self.redo_button.setEnabled(image_actions.redo_enabled)

    def restore_selected_history(self) -> None:
        row = self.history_list.currentRow()
        if row < 0 or row == self.history_index:
            return
        self._restore_history_index(row)

    def clear_history(self) -> None:
        if self.document is None or texture_editor_history_shared_with_mesh_editor(self.document):
            return
        current_label = "Current State"
        checkpoint = self._build_checkpoint_record(current_label)
        if 0 <= self.history_index < len(self.history_snapshots):
            source = self.history_snapshots[self.history_index].get("source_dds")
            if source and not self._layer_property_dirty and not self._adjustment_property_dirty:
                checkpoint["source_dds"] = source
        state = texture_editor_history_cleared_state(checkpoint)
        self.history_snapshots = state.history_snapshots
        self.history_index = state.history_index
        self._adjustment_property_dirty = False
        self._pending_adjustment_before_document = None
        self._refresh_history_list()
        self._set_status(state.status_text, False)


__all__ = ["TextureEditorHistoryUiMixin"]
