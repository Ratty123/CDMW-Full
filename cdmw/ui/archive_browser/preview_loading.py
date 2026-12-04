"""Archive preview loading indicator and timeout watchdog helpers."""

from __future__ import annotations

import time
from pathlib import PurePosixPath
from typing import List, Optional

from cdmw.services.archive_query_service import build_archive_asset_family_graph
from cdmw.services.archive_read_service import (
    build_archive_entry_detail_text,
    build_archive_entry_metadata_summary,
)
from cdmw.core.filesystem import describe_storage_location
from cdmw.core.helper_progress import (
    HELPER_INACTIVITY_TIMEOUT_SECONDS,
    HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
    SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS,
    format_helper_progress_message,
    format_helper_stall_message,
)
from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.models import ArchiveEntry, ArchiveModelTextureReference, ArchivePreviewResult, RelationConfidence, RelationKind
from cdmw.services.material_sidecar_service import material_sidecar_candidate_basenames_for_model
from cdmw.services.preview_rendering_service import shutdown_native_preview_core_service
from cdmw.ui.model_preview_native import ARCHIVE_MODEL_RENDERER_D3D11


class ArchivePreviewLoadingMixin:
    """Archive preview loading status updates and stalled-preview recovery."""

    def _set_archive_texture_upgrade_status(self, state: str, *, detail: str = "") -> None:
        """Keep progressive texture quality visible beside the preview itself."""

        normalized = str(state or "").strip().lower()
        self.archive_preview_texture_upgrade_pending = normalized == "loading"
        if normalized != "loading":
            self.archive_preview_texture_upgrade_package_path = ""
        if normalized == "loading":
            self._set_archive_preview_health_message(
                "Fast textures are visible; loading full textures…",
                visible=True,
                working=True,
            )
        elif normalized == "ready":
            self._set_archive_preview_health_message(
                "Full textures loaded.",
                visible=True,
            )
        elif normalized == "failed":
            self._set_archive_preview_health_message(
                f"Fast textures remain visible; full textures failed to load: {detail}",
                visible=True,
                attention=True,
            )
        elif normalized == "timed_out":
            self._set_archive_preview_health_message(
                "Fast textures remain visible; full textures timed out and were stopped.",
                visible=True,
                attention=True,
            )
        else:
            self._set_archive_preview_health_message("", visible=False)

    def _quick_archive_model_preview_result(self, entry: Optional[ArchiveEntry]) -> Optional[ArchivePreviewResult]:
        if entry is None or entry.extension not in ARCHIVE_MESH_EXTENSIONS:
            return None
        sidecar_refs: List[ArchiveModelTextureReference] = []
        candidate_basenames = material_sidecar_candidate_basenames_for_model(entry.path)
        seen_paths: set[str] = set()
        for basename in candidate_basenames:
            for related_entry in self.archive_entries_by_basename.get(basename.lower(), ()):
                normalized_related = related_entry.path.replace("\\", "/")
                if normalized_related in seen_paths:
                    continue
                seen_paths.add(normalized_related)
                sidecar_refs.append(
                    ArchiveModelTextureReference(
                        reference_name=PurePosixPath(normalized_related).name,
                        semantic_label="Material Sidecar",
                        resolution_status="resolved",
                        resolved_archive_path=related_entry.path,
                        resolved_package_label=related_entry.package_label,
                        resolved_entry=related_entry,
                        usage_count=1,
                        reference_kind=RelationKind.MATERIAL_SIDECAR.value,
                        relation_group="Material Sidecars",
                        relation_reason="Same-stem material sidecar",
                        relation_confidence=RelationConfidence.DERIVED_SAME_STEM.value,
                    )
                )
        detail_parts = [
            build_archive_entry_detail_text(
                entry,
                "Quick preview is showing metadata and same-stem material sidecars while the full 3D model preview builds in the background.",
            ),
            "Full preview loading...",
        ]
        if sidecar_refs:
            detail_parts.append(f"Found {len(sidecar_refs):,} likely material sidecar(s).")
        return ArchivePreviewResult(
            status="ok",
            title=entry.basename,
            metadata_summary=f"{build_archive_entry_metadata_summary(entry)} | Full preview loading...",
            detail_text="\n\n".join(part for part in detail_parts if part),
            model_texture_references=tuple(sidecar_refs),
            asset_family_graph=build_archive_asset_family_graph(entry, tuple(sidecar_refs)),
            preferred_view="info",
            sidecar_generation=self.archive_sidecar_generation,
        )

    def _archive_preview_surface_identity(self, entry: Optional[ArchiveEntry]) -> str:
        """Name what the preview surface is currently showing.

        The loose and packed views of one path are different pictures, so the
        flag belongs in the identity alongside the entry itself.
        """

        if entry is None:
            return ""
        return "|".join(
            (
                str(getattr(entry, "path", "") or ""),
                str(getattr(entry, "package_label", "") or ""),
                "loose" if bool(getattr(self, "archive_preview_requested_loose", False)) else "packed",
            )
        )

    def _show_archive_preview_loading_state(self, entry: Optional[ArchiveEntry]) -> None:
        # Re-requesting the asset already on screen used to blank it. The
        # metadata, the warning badges, the texture reference views and the
        # Asset Family pane all went, the Details tab jumped back to Preview,
        # and the whole panel repopulated milliseconds later when the cache
        # answered -- a dozen call sites ask for a preview and several fire for
        # one user action, so this ran two or three times per asset. Nothing on
        # the surface is wrong while the asset is unchanged, so it stays up and
        # the result replaces it in one repaint. Hiding the Asset Family pane
        # also collapsed the splitter, which resized the embedded viewport, so
        # a repeat request used to move the 3D view as well.
        identity = self._archive_preview_surface_identity(entry)
        reuses_surface = bool(
            identity
            and identity == str(getattr(self, "archive_preview_surface_identity_shown", "") or "")
            and self.current_archive_preview_result is not None
        )
        self.archive_preview_surface_identity_shown = identity
        self.archive_preview_loading_reuses_surface = reuses_surface
        self._set_archive_texture_upgrade_status("")
        self.archive_preview_title_label.setText(entry.basename if entry is not None else "Select an archive file")
        role_label = self._archive_entry_role_label(entry)
        self.archive_preview_role_badge.setText(role_label)
        self.archive_preview_role_badge.setVisible(bool(entry))
        self._set_archive_preview_health_message(
            f"Loading {role_label.lower()} preview...",
            visible=bool(entry),
            working=bool(entry),
        )
        if reuses_surface:
            self._start_archive_preview_loading_indicator(entry)
            return
        host = getattr(self, "archive_d3d11_preview_host", None)
        controller = getattr(host, "controller", None)
        keep_d3d11_visible = bool(
            self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11
            and controller is not None
            and getattr(controller, "applied_package_path", "")
        )
        # A texture that follows a texture is drawn by the helper already on
        # screen, so the previous one stays up until the next is ready, as a
        # model does, without a text page flashing between them.
        texture_preview = getattr(self, "archive_texture_preview", None)
        keep_texture_visible = bool(
            entry is not None
            and str(getattr(entry, "extension", "") or "").strip().lower() == ".dds"
            and texture_preview is not None
            and self.archive_preview_stack.currentWidget() is texture_preview
            and texture_preview.has_ready_helper()
        )
        self.archive_preview_meta_label.setText("Loading preview...")
        self._clear_archive_texture_reference_views()
        self.archive_preview_warning_badge.clear()
        self.archive_preview_warning_badge.setVisible(False)
        self.archive_preview_warning_label.clear()
        self.archive_preview_warning_label.setVisible(False)
        self.archive_preview_loose_toggle_button.setVisible(False)
        self.archive_preview_loose_toggle_button.setEnabled(False)
        self._set_archive_preview_base_detail_text(
            "Preparing archive preview...",
            include_current_model_debug=False,
        )
        self.archive_preview_info_edit.setPlainText("Preparing archive preview...")
        self.archive_preview_text_edit.clear()
        if not keep_d3d11_visible:
            self.archive_preview_label.clear_preview("Preparing archive preview...")
            self.archive_media_preview.clear_media("Preparing archive preview...")
        self._update_archive_model_action_controls(None)
        if not keep_d3d11_visible and not keep_texture_visible:
            self.archive_preview_stack.setCurrentWidget(self.archive_preview_info_edit)
        self.archive_preview_tabs.setCurrentIndex(0)
        self._set_archive_preview_image_controls_enabled(False)
        if self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11 and not keep_d3d11_visible:
            self._clear_archive_isolated_renderer_surface_for_request()
        self._start_archive_preview_loading_indicator(entry)

    def _set_archive_preview_recovery_buttons(self, *, show_cancel: bool = False, show_retry: bool = False) -> None:
        cancel_btn = getattr(self, "archive_preview_cancel_button", None)
        if cancel_btn is not None:
            cancel_btn.setVisible(bool(show_cancel))
        retry_btn = getattr(self, "archive_preview_retry_button", None)
        if retry_btn is not None:
            retry_btn.setVisible(bool(show_retry))

    def _archive_preview_storage_context(self, entry: Optional[ArchiveEntry]) -> object:
        package_path = getattr(entry, "package_path", None)
        if not package_path:
            root_edit = getattr(self, "archive_package_root_edit", None)
            text_fn = getattr(root_edit, "text", None)
            package_path = text_fn().strip() if callable(text_fn) else None
        return describe_storage_location(package_path)

    def _start_archive_preview_loading_indicator(self, entry: Optional[ArchiveEntry]) -> None:
        now = time.perf_counter()
        self.archive_preview_loading_started_at = now
        self.archive_preview_loading_request_id = int(getattr(self, "archive_preview_request_id", 0) or 0)
        self.archive_preview_loading_stall_reported = False
        self.archive_preview_loading_entry = entry
        self.archive_preview_loading_entry_name = entry.basename if entry is not None else "selected file"
        self.archive_preview_loading_loose = bool(self.archive_preview_requested_loose)
        self.archive_preview_last_progress_at = now
        self.archive_preview_last_progress_event = None
        self.archive_preview_storage_info = self._archive_preview_storage_context(entry)
        self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=False)
        self.shell.set_status_message(
            f"Loading {'loose-file ' if self.archive_preview_loading_loose else ''}preview for {self.archive_preview_loading_entry_name}..."
        )
        self._update_archive_preview_loading_indicator()
        self.archive_preview_loading_timer.start()

    def _handle_archive_preview_progress(self, request_id: int, event: object) -> None:
        if getattr(self.shell, "_shutting_down", False):
            return
        if int(request_id) != int(getattr(self, "archive_preview_request_id", 0) or 0):
            return
        if self.archive_preview_loading_started_at <= 0.0:
            return
        self.archive_preview_last_progress_at = time.perf_counter()
        self.archive_preview_last_progress_event = event
        self._update_archive_preview_loading_indicator()

    def _cancel_archive_preview_request(self) -> None:
        if self.archive_preview_loading_started_at <= 0.0 and self.archive_preview_worker is None:
            return
        if self.archive_preview_worker is not None:
            try:
                self.archive_preview_worker.stop()
            except Exception:
                pass
        if self.archive_preview_thread is not None:
            try:
                self.archive_preview_thread.requestInterruption()
            except Exception:
                pass
            try:
                self.archive_preview_thread.quit()
            except Exception:
                pass
        self.archive_preview_request_id += 1
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = None
        debounce = getattr(self, "archive_preview_debounce_timer", None)
        if debounce is not None:
            debounce.stop()
        self._stop_archive_preview_loading_indicator(success=None)
        self._set_archive_preview_health_message(
            "Preview cancelled.",
            visible=True,
            attention=True,
        )
        self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=True)
        self.shell.set_status_message("Archive preview cancelled.")

    def _retry_archive_preview_request(self) -> None:
        self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=False)
        current_fn = getattr(self, "_current_archive_entry", None)
        entry = current_fn() if callable(current_fn) else None
        if entry is None:
            entry = getattr(self, "archive_preview_loading_entry", None) or getattr(
                self, "archive_preview_request_entry", None
            )
        if entry is None:
            return
        cache = getattr(self, "archive_preview_cache", None)
        if isinstance(cache, dict):
            cache.clear()
        render_fn = getattr(self, "_render_archive_preview", None)
        if callable(render_fn):
            render_fn(entry, force=True)

    def _update_archive_preview_loading_indicator(self) -> None:
        if self.archive_preview_loading_started_at <= 0.0:
            return
        if int(getattr(self, "archive_preview_loading_request_id", 0) or 0) != int(
            getattr(self, "archive_preview_request_id", 0) or 0
        ):
            self._stop_archive_preview_loading_indicator(success=None)
            return
        now = time.perf_counter()
        elapsed = max(0.0, now - self.archive_preview_loading_started_at)
        last_progress_at = float(getattr(self, "archive_preview_last_progress_at", 0.0) or 0.0)
        inactivity = max(0.0, now - (last_progress_at or self.archive_preview_loading_started_at))
        if inactivity >= (HELPER_INACTIVITY_TIMEOUT_SECONDS + 15.0) or elapsed >= (
            HELPER_MAX_TOTAL_TIMEOUT_SECONDS + 15.0
        ):
            self._handle_archive_preview_loading_stall(elapsed)
            return
        last_event = getattr(self, "archive_preview_last_progress_event", None)
        storage_info = getattr(self, "archive_preview_storage_info", None)
        prefix = "Loading loose-file preview" if self.archive_preview_loading_loose else "Loading preview"
        detail = f"{prefix} for {self.archive_preview_loading_entry_name}... {elapsed:.1f}s"
        self.archive_preview_meta_label.setToolTip(detail)
        if elapsed >= SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS:
            slow_message = format_helper_progress_message(
                last_event,
                storage_info=storage_info,
                elapsed_seconds=elapsed,
            )
            self._set_archive_preview_health_message(
                slow_message,
                visible=True,
                working=True,
            )
            self._set_archive_preview_recovery_buttons(show_cancel=True, show_retry=False)
        elif last_event is not None:
            progress_message = format_helper_progress_message(
                last_event,
                storage_info=storage_info,
                elapsed_seconds=elapsed,
            )
            self._set_archive_preview_health_message(
                progress_message,
                visible=True,
                working=True,
            )
        # A quick result and a retained surface are both real content the user
        # is reading. Progress text belongs in the tooltip and the status bar
        # until there is nothing better to show.
        keeps_visible_result = bool(
            self.archive_preview_quick_result_active
            or getattr(self, "archive_preview_loading_reuses_surface", False)
        )
        if not keeps_visible_result:
            self.archive_preview_meta_label.setText(f"{prefix}... {elapsed:.1f}s")
        loading_text = (
            f"{detail}\n\n"
            "Large .pam/.pamlod files and textured model previews can take a few seconds. "
            "The preview worker is still running."
        )
        if self.archive_preview_stack.currentWidget() is self.archive_preview_info_edit and not keeps_visible_result:
            self.archive_preview_info_edit.setPlainText(loading_text)
        if not keeps_visible_result:
            self._set_archive_preview_base_detail_text(loading_text, include_current_model_debug=False)

    def _handle_archive_preview_loading_stall(self, elapsed: float) -> None:
        if bool(getattr(self, "archive_preview_loading_stall_reported", False)):
            return
        self.archive_preview_loading_stall_reported = True
        request_id = int(getattr(self, "archive_preview_loading_request_id", 0) or 0)
        last_event = getattr(self, "archive_preview_last_progress_event", None)
        storage_info = getattr(self, "archive_preview_storage_info", None)
        stalled_stage = str(getattr(last_event, "stage", "") or "")
        stall_kind = (
            "max_total"
            if float(elapsed) >= HELPER_MAX_TOTAL_TIMEOUT_SECONDS
            else "inactivity"
        )
        has_fast_result = str(getattr(getattr(self, "current_archive_preview_result", None), "quality_tier", "") or "").strip().lower() == "fast"
        preview_phase = "full_after_fast" if has_fast_result or self.archive_preview_quick_result_active else "initial"
        recorder = getattr(self.shell, "_record_runtime_event", None)
        if self.archive_preview_worker is not None:
            try:
                self.archive_preview_worker.stop()
            except Exception as exc:
                if callable(recorder):
                    recorder("archive_preview_worker_failed", reason="worker_failed", request_id=request_id, error=str(exc))
        if self.archive_preview_thread is not None:
            try:
                self.archive_preview_thread.requestInterruption()
            except Exception as exc:
                if callable(recorder):
                    recorder("archive_preview_worker_failed", reason="worker_failed", request_id=request_id, error=str(exc))
            try:
                self.archive_preview_thread.quit()
            except Exception as exc:
                if callable(recorder):
                    recorder("archive_preview_worker_failed", reason="worker_failed", request_id=request_id, error=str(exc))
        try:
            shutdown_native_preview_core_service()
        except Exception as exc:
            if callable(recorder):
                recorder("archive_preview_core_shutdown_failed", reason="worker_failed", request_id=request_id, error=str(exc))
        if callable(recorder):
            recorder(
                "archive_preview_stalled",
                preview_stalled=True,
                preview_phase=preview_phase,
                request_id=request_id,
                elapsed_seconds=round(float(elapsed), 3),
                stalled_stage=stalled_stage,
                stall_kind=stall_kind,
                path=str(getattr(self._current_archive_entry(), "path", "") or ""),
            )
        self.archive_preview_request_id += 1
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = None
        self.archive_preview_debounce_timer.stop()
        self.archive_preview_loading_timer.stop()
        self.archive_preview_loading_started_at = 0.0
        self.archive_preview_loading_last_progress_at = 0.0
        self.archive_preview_last_progress_at = 0.0
        self.archive_preview_last_progress_event = None
        self.archive_preview_loading_entry_name = ""
        self.archive_preview_loading_loose = False
        self.archive_preview_quick_result_active = False
        self.archive_preview_loading_reuses_surface = False
        stall_message = format_helper_stall_message(
            stage=stalled_stage,
            stall_kind=stall_kind,
            elapsed_seconds=elapsed,
            storage_info=storage_info,
        )
        if has_fast_result:
            message = "Fast preview remains visible; full preview timed out and was stopped." + "\n" + stall_message
            self._set_archive_texture_upgrade_status("timed_out")
            self._set_archive_preview_health_message(message, visible=True, attention=True)
            self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=True)
            self.shell.set_status_message(message, error=True)
            return
        self._clear_archive_preview(stall_message)
        self._set_archive_preview_health_message(stall_message, visible=True, attention=True)
        self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=True)
        self.shell.set_status_message(stall_message, error=True)

    def _stop_archive_preview_loading_indicator(self, *, success: Optional[bool]) -> None:
        elapsed = (
            max(0.0, time.perf_counter() - self.archive_preview_loading_started_at)
            if self.archive_preview_loading_started_at > 0.0
            else 0.0
        )
        entry_name = self.archive_preview_loading_entry_name
        self.archive_preview_loading_timer.stop()
        self.archive_preview_loading_started_at = 0.0
        self.archive_preview_loading_request_id = 0
        self.archive_preview_loading_stall_reported = False
        self.archive_preview_last_progress_at = 0.0
        self.archive_preview_last_progress_event = None
        self.archive_preview_loading_entry_name = ""
        self.archive_preview_loading_loose = False
        self.archive_preview_quick_result_active = False
        self.archive_preview_loading_reuses_surface = False
        if success is None:
            self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=False)
            return
        if success:
            self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=False)
            label = f"Preview ready for {entry_name}."
            if elapsed >= 1.0:
                label = f"{label} ({elapsed:.1f}s)"
            self.archive_preview_meta_label.setToolTip(label)
        else:
            label = f"Preview failed for {entry_name}."
            if elapsed >= 1.0:
                label = f"{label} ({elapsed:.1f}s)"
            self._set_archive_preview_health_message(label, visible=True)
            self._set_archive_preview_recovery_buttons(show_cancel=False, show_retry=True)
