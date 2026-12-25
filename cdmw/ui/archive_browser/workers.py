"""Archive browser worker ownership boundary."""

from __future__ import annotations

import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QThread, QTimer

from cdmw.models import ArchiveEntry, ArchivePreviewResult
from cdmw.ui.archive_browser.remote_preview_dependencies import ArchivePreviewDependencySet
from cdmw.ui.model_preview_native import ARCHIVE_MODEL_RENDERER_D3D11
from cdmw.workers.archive_preview_native import NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS
from cdmw.workers.archive_preview_workers import ArchivePreviewWorker, _ArchivePreviewWorkerPayload


# A cold archive's name index takes a few seconds to build, so the first retry
# waits that long and the backoff covers a slow disk without polling.
ARCHIVE_PREVIEW_SECONDARY_INDEX_RETRY_MS = 2500
ARCHIVE_PREVIEW_SECONDARY_INDEX_RETRY_LIMIT = 3
# How often a retry waits for the preview it would replace before giving up on it.
ARCHIVE_PREVIEW_SECONDARY_INDEX_DEFER_LIMIT = 60
ARCHIVE_PREVIEW_SELECTION_RETRY_MS = 60
ARCHIVE_PREVIEW_SELECTION_RETRY_LIMIT = 4
# Finder thumbnails and Create New Item's table preload pause while a preview
# worker runs (quick, fast and full tiers). They run Python in this process, so
# the worker and the window thread waited behind them for Python's lock: the
# review saw pauses of one to two seconds after selecting a model. A worker
# that never ends releases them after the limit.
ARCHIVE_PREVIEW_WARMUP_HOLD = object()
ARCHIVE_PREVIEW_WARMUP_HOLD_LIMIT_MS = 120_000


def _archive_preview_debounce_ms(entry: Optional[ArchiveEntry]) -> int:
    # The dwell only has to swallow key-repeat while a user arrow-keys through
    # the row list (roughly one row every 30 ms). Model previews used to wait
    # 450 ms because the resident renderer was slow to answer, which charged
    # every deliberate click for a burst that latest-wins cancellation already
    # handles.
    extension = str(getattr(entry, "extension", "") or "").strip().lower()
    if extension == ".dds":
        # A texture is drawn by a helper that is already running, in a few
        # milliseconds, so most of a 90 ms dwell was the whole wait for one.
        return 45
    return 60 if extension in NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS else 90


def _record_archive_worker_lifecycle(target: object, event: str, **fields: object) -> None:
    recorder = getattr(target, "_record_runtime_event", None)
    if callable(recorder):
        try:
            recorder(str(event), **fields)
        except Exception:
            return


def _hold_warmups_for_archive_preview(archive: object) -> None:
    hold = getattr(archive, "hold_background_warmups", None)
    if not callable(hold):
        return
    hold(ARCHIVE_PREVIEW_WARMUP_HOLD)
    token = object()
    archive._archive_preview_warmup_hold_token = token

    def release_after_limit() -> None:
        if getattr(archive, "_archive_preview_warmup_hold_token", None) is token:
            _release_warmups_for_archive_preview(archive)

    if isinstance(archive, QObject):
        # The context drops the call if Browse is deleted first.
        QTimer.singleShot(ARCHIVE_PREVIEW_WARMUP_HOLD_LIMIT_MS, archive, release_after_limit)
    else:
        QTimer.singleShot(ARCHIVE_PREVIEW_WARMUP_HOLD_LIMIT_MS, release_after_limit)


def _release_warmups_for_archive_preview(archive: object) -> None:
    archive._archive_preview_warmup_hold_token = None
    release = getattr(archive, "release_background_warmups", None)
    if callable(release):
        try:
            release(ARCHIVE_PREVIEW_WARMUP_HOLD)
        except RuntimeError:  # the window closed first
            pass


class ArchiveWorkerLifecycleMixin:
    """Small archive-browser worker stop helpers owned outside the shell window."""


    def _stop_archive_sidecar_worker(self) -> None:
        if self.archive_sidecar_worker is not None:
            _record_archive_worker_lifecycle(self, "archive_worker_cancelled", reason="cancelled_by_shutdown", worker="sidecar")
            try:
                self.archive_sidecar_worker.stop()
            except Exception as exc:
                _record_archive_worker_lifecycle(self, "archive_worker_failed", reason="worker_failed", worker="sidecar", error=str(exc))



def _preview_request_origin(depth: int = 6) -> str:
    """Name the call sites that asked for a preview, for the session trail.

    Rebuilding a preview is expensive, there are a dozen places that ask for
    one, and ``archive_preview_request_sources`` records the literal string
    "worker" for every single one of them, so a captured session could show the
    same asset being previewed three times without saying who asked.

    Only the frames' names and line numbers are read, from the caller of the
    preview request outwards. ``traceback.extract_stack`` also looked up the
    source line of every frame of the whole stack; in the built app the
    modules have no source files, so each lookup asked the frozen importer
    again (part of a 537 ms pause on a Browse reselect in the review).
    """

    try:
        # 0: this function, 1: the preview request, 2: who asked for it.
        frame = sys._getframe(2)
    except (AttributeError, ValueError):
        return "unknown"
    interesting: list[str] = []
    while frame is not None and len(interesting) < depth:
        code = frame.f_code
        name = str(code.co_name or "")
        if not name.startswith("_preview_request_origin"):
            module = Path(str(code.co_filename or "")).stem
            interesting.append(f"{module}.{name}:{frame.f_lineno}")
        frame = frame.f_back
    return " <- ".join(interesting) if interesting else "unknown"


class ArchivePreviewWorkerMixin:
    """Archive preview worker start, result, error, and queued-request handling."""

    def _render_archive_preview(
        self,
        entry: Optional[ArchiveEntry],
        *,
        include_loose_preview_assets: bool = False,
        prefer_loose_preview: bool = False,
        force: bool = False,
    ) -> None:
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        preview_entry = getattr(remote_bridge, "preview_entry_for", None)
        if callable(preview_entry):
            entry = preview_entry(entry)
            if remote_bridge.item_set_contains(entry) and not remote_bridge.item_set_preview_requested:
                force = True
        self.shell._ensure_archive_preview_startup_state()
        # The chosen sound belongs to the entry it was chosen in. Without this, the
        # fifth sound of one bank would be asked for in the next file opened, which
        # a bank with fewer sounds silently answers with its first.
        entry_path = str(getattr(entry, "path", "") or "")
        if entry_path != str(getattr(self, "_archive_preview_track_entry_path", "") or ""):
            self._archive_preview_track_entry_path = entry_path
            self.archive_preview_track_index = 0
        if not force and self._mesh_replacement_builder_active():
            self._defer_archive_preview_refresh_for_builder(entry)
            return
        if self._coalesce_into_scheduled_archive_preview_request(
            entry,
            include_loose_preview_assets=include_loose_preview_assets,
            prefer_loose_preview=prefer_loose_preview,
            force=force,
        ):
            return
        self._archive_preview_selection_retry_request_id = 0
        self._archive_preview_selection_retry_attempts = 0
        request_id = self.archive_preview_request_id + 1
        texture_request_id = int(getattr(self, "_archive_texture_request_id", 0) or 0)
        # Keep the prepared geometry dependencies for a texture upgrade. The
        # provider checks their source files and appearance scope before reuse.
        texture_followup = bool(
            getattr(self, "_archive_texture_request_loading", False)
            and texture_request_id == request_id
            and not include_loose_preview_assets
            and not prefer_loose_preview
        )
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2 and not texture_followup:
            remote_bridge.cancel_preview_dependencies(clear_snapshot=True)
        if texture_request_id and texture_request_id != request_id:
            self._archive_texture_request_loading = False
            self._archive_texture_request_id = 0
            self._archive_texture_request_automatic = False
            self._archive_texture_package_generation = 0
            self._archive_texture_package_path = ""
            self._archive_texture_render_settings = None
            self._archive_pending_texture_result = None
            # Superseding a texture request is silent -- no failure is reported
            # -- so without this the checkbox stays stuck on the disabled
            # "Loading textures..." caption until some later apply syncs it.
            sync_texture_action = getattr(self, "_sync_archive_texture_action_state", None)
            if callable(sync_texture_action):
                sync_texture_action()
        self.archive_preview_request_id = request_id
        # The entry this request previews; its results are tagged with it, not with
        # whatever the selection is when they arrive.
        self.archive_preview_request_entry = entry
        if callable(preview_entry) and remote_bridge.item_set_contains(entry):
            remote_bridge.item_set_preview_requested = True
        self.shell.append_archive_log(
            f"Archive Browser activation timing | cause=preview_start | path={getattr(entry, 'path', '')}",
            verbose=True,
        )
        self.shell._set_last_active_operation(
            "archive_preview_request",
            request_id=request_id,
            path=getattr(entry, "path", ""),
            backend=self._archive_model_renderer_backend(),
            include_loose_preview_assets=include_loose_preview_assets,
            prefer_loose_preview=prefer_loose_preview,
            # Who asked, and whether they overrode the builder guard. A preview
            # rebuild is seconds of work; a session that does it three times for
            # one asset has to be able to name the callers.
            force=bool(force),
            builder_active=bool(self._mesh_replacement_builder_active()),
            origin=_preview_request_origin(),
        )
        self.archive_preview_cache_keys = {
            existing_request_id: cache_key
            for existing_request_id, cache_key in self.archive_preview_cache_keys.items()
            if existing_request_id >= request_id
        }
        self.archive_preview_request_started_at = {
            existing_request_id: started_at
            for existing_request_id, started_at in self.archive_preview_request_started_at.items()
            if existing_request_id >= request_id
        }
        self.archive_preview_request_phase_timings = {
            existing_request_id: timing_map
            for existing_request_id, timing_map in self.archive_preview_request_phase_timings.items()
            if existing_request_id >= request_id
        }
        self.archive_preview_request_sources = {
            existing_request_id: source
            for existing_request_id, source in self.archive_preview_request_sources.items()
            if existing_request_id >= request_id
        }
        self.archive_preview_request_started_at[request_id] = time.perf_counter()
        self.archive_preview_request_phase_timings[request_id] = {}
        self.archive_preview_request_sources[request_id] = "worker"
        if (
            self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11
            and entry is not None
            and str(getattr(entry, "extension", "") or "").strip().lower() in NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS
        ):
            self._note_native_preview_core_activity()
        self.archive_preview_quick_result_active = False
        self.archive_preview_requested_loose = bool(entry is not None and prefer_loose_preview)
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = (request_id, entry, include_loose_preview_assets, bool(force))
        self._show_archive_preview_loading_state(entry)
        self.archive_preview_debounce_timer.start(_archive_preview_debounce_ms(entry))

    def _coalesce_into_scheduled_archive_preview_request(
        self,
        entry: Optional[ArchiveEntry],
        *,
        include_loose_preview_assets: bool,
        prefer_loose_preview: bool,
        force: bool,
    ) -> bool:
        """Fold a repeat request into the one already waiting to run.

        Twelve call sites ask for a preview and several of them fire for a
        single user action, so one asset was routinely requested two or three
        times before the first request had left the debounce. Each repeat took a
        new generation and reset the visible preview state, which is what the
        panel blanking was. Folding an identical repeat drops nothing: the
        request it folds into has not run yet, and it reads the sidecar
        generation, track index, cache and dependency set when it does, so a
        caller that dropped a cache entry or advanced a generation first still
        gets the rebuild it asked for.
        """

        scheduled = self.scheduled_archive_preview_request
        if scheduled is None or entry is None:
            return False
        scheduled_request_id, scheduled_entry, scheduled_loose, scheduled_force = scheduled
        if scheduled_entry is None:
            return False
        if int(scheduled_request_id) != int(self.archive_preview_request_id):
            return False
        if bool(scheduled_loose) != bool(include_loose_preview_assets):
            return False
        if bool(prefer_loose_preview) != bool(self.archive_preview_requested_loose):
            return False
        if getattr(scheduled_entry, "identity", None) != getattr(entry, "identity", None):
            return False
        # A texture request arms _archive_texture_request_id for the generation
        # this call is expected to create. Fold that one and the generation
        # never arrives, so _archive_texture_request_loading stays true and the
        # texture action is stuck reading "Loading textures..." for good.
        if int(getattr(self, "_archive_texture_request_id", 0) or 0) == int(self.archive_preview_request_id) + 1:
            return False
        # A request past its debounce is waiting for its dependency lookup. A scope
        # change (Add to scene, an Item Finder set, a filter) cancels that lookup, so
        # the request would wait until the 60 s watchdog stops it: the set's own
        # preview of the same file must start afresh instead of folding into it.
        timer_active = getattr(self.archive_preview_debounce_timer, "isActive", None)
        lookup_pending = getattr(getattr(self, "archive_remote_bridge", None), "preview_dependencies_pending_for", None)
        if (callable(timer_active) and not timer_active() and callable(lookup_pending)
                and not lookup_pending(int(scheduled_request_id))):
            return False
        if force and not scheduled_force:
            self.scheduled_archive_preview_request = (
                scheduled_request_id,
                scheduled_entry,
                scheduled_loose,
                True,
            )
        self.shell._record_runtime_event(
            "archive_preview_request_coalesced",
            request_id=int(scheduled_request_id),
            path=str(getattr(entry, "path", "") or ""),
            force=bool(force),
            scheduled_force=bool(scheduled_force),
            origin=_preview_request_origin(),
        )
        return True

    def _handle_archive_preview_track_selected(self, track_index: int) -> None:
        """Re-previews the selected entry with a different embedded sound.

        Only the decode changes, but it happens on the preview worker like every
        other decode: reading a sound out of a bank is not work for the UI thread.
        """

        selected = max(0, int(track_index))
        if selected == int(getattr(self, "archive_preview_track_index", 0) or 0):
            return
        entry = self._current_archive_entry()
        if entry is None:
            return
        self.archive_preview_track_index = selected
        self._render_archive_preview(entry, force=True)

    def _resolve_scheduled_remote_preview_dependencies(
        self,
        request_id: int,
        entry: ArchiveEntry | None,
    ) -> tuple[ArchivePreviewDependencySet | None, bool]:
        remote_bridge = getattr(self, "archive_remote_bridge", None)
        if remote_bridge is None or not remote_bridge.displays_v2 or entry is None:
            return None, False

        current_provider = getattr(remote_bridge, "current_preview_entry", None) or getattr(remote_bridge, "current_compatibility_entry", None)
        if callable(current_provider):
            current_entry = current_provider()
            if current_entry is None:
                self._schedule_archive_preview_selection_retry(request_id, entry)
                return None, True
            if getattr(current_entry, "identity", None) != getattr(entry, "identity", None):
                self._archive_preview_selection_retry_request_id = 0
                self._archive_preview_selection_retry_attempts = 0
                self.scheduled_archive_preview_request = None
                _record_archive_worker_lifecycle(
                    self,
                    "archive_preview_dependency_selection_superseded",
                    request_id=int(request_id),
                    scheduled_path=str(getattr(entry, "path", "") or ""),
                    current_path=str(getattr(current_entry, "path", "") or ""),
                )
                self._render_archive_preview(current_entry)
                return None, True

        self._archive_preview_selection_retry_request_id = 0
        self._archive_preview_selection_retry_attempts = 0
        remote_dependencies = remote_bridge.preview_dependencies_for(request_id, entry)
        if remote_dependencies is not None:
            return remote_dependencies, False
        if remote_bridge.preview_dependencies_pending_for(request_id):
            return None, True
        if not remote_bridge.request_preview_dependencies(request_id, entry):
            self._schedule_archive_preview_selection_retry(request_id, entry)
            return None, True
        detail = "Resolving bounded archive preview dependencies..."
        self._set_archive_preview_base_detail_text(
            detail,
            include_current_model_debug=False,
        )
        self.shell.set_status_message(detail)
        return None, True

    def _schedule_archive_preview_selection_retry(
        self,
        request_id: int,
        entry: ArchiveEntry,
    ) -> None:
        previous_request_id = int(
            getattr(self, "_archive_preview_selection_retry_request_id", 0) or 0
        )
        attempt = (
            int(getattr(self, "_archive_preview_selection_retry_attempts", 0) or 0) + 1
            if previous_request_id == int(request_id)
            else 1
        )
        if attempt > ARCHIVE_PREVIEW_SELECTION_RETRY_LIMIT:
            self._archive_preview_selection_retry_request_id = 0
            self._archive_preview_selection_retry_attempts = 0
            self.scheduled_archive_preview_request = None
            _record_archive_worker_lifecycle(
                self,
                "archive_preview_dependency_selection_unavailable",
                request_id=int(request_id),
                path=str(getattr(entry, "path", "") or ""),
                attempts=attempt - 1,
            )
            self._clear_archive_preview("Select an archive file to preview it here.")
            return
        self._archive_preview_selection_retry_request_id = int(request_id)
        self._archive_preview_selection_retry_attempts = attempt
        _record_archive_worker_lifecycle(
            self,
            "archive_preview_dependency_selection_retry",
            request_id=int(request_id),
            path=str(getattr(entry, "path", "") or ""),
            attempt=attempt,
        )
        QTimer.singleShot(
            ARCHIVE_PREVIEW_SELECTION_RETRY_MS * attempt,
            lambda current_request_id=int(request_id): self._retry_scheduled_archive_preview_selection(
                current_request_id
            ),
        )

    def _retry_scheduled_archive_preview_selection(self, request_id: int) -> None:
        if self.shell._shutting_down or int(request_id) != int(self.archive_preview_request_id):
            return
        scheduled = self.scheduled_archive_preview_request
        if scheduled is None or int(scheduled[0]) != int(request_id):
            return
        self._flush_scheduled_archive_preview_request()

    def _flush_scheduled_archive_preview_request(self) -> None:
        if self.scheduled_archive_preview_request is None:
            return
        # The preview-core service runs one job at a time, so a warm-up still in
        # flight would put its remaining seconds in front of this request -- worse
        # than never warming at all. Drop it and let this preview have the service.
        cancel_prewarm = getattr(self, "_cancel_archive_preview_core_prewarm", None)
        if callable(cancel_prewarm):
            cancel_prewarm()
        request_id, entry, include_loose_preview_assets, force = self.scheduled_archive_preview_request
        remote_dependencies, waiting_for_remote_dependencies = (
            self._resolve_scheduled_remote_preview_dependencies(request_id, entry)
        )
        if waiting_for_remote_dependencies:
            return
        if remote_dependencies is not None:
            entry = remote_dependencies.selected_entry
        self.scheduled_archive_preview_request = None
        if not force and self._mesh_replacement_builder_active():
            self._defer_archive_preview_refresh_for_builder(entry)
            return

        loose_search_roots = self._collect_archive_preview_loose_roots()
        dependency_entries = remote_dependencies.entries if remote_dependencies is not None else ()
        remote_session = getattr(getattr(self, "archive_remote_bridge", None), "current_session", None)
        index_path = str(getattr(remote_session, "index_path", "") or "")
        native_archive_index_path = (
            Path(index_path)
            if remote_dependencies is not None
            and getattr(remote_session, "session_id", "") == remote_dependencies.session_id
            and index_path
            else None
        )
        cache_key = self._archive_preview_cache_key(
            entry,
            loose_search_roots,
            include_loose_preview_assets=include_loose_preview_assets,
            sidecar_generation=self.archive_sidecar_generation,
            quality_tier="full",
            dependency_entries=dependency_entries,
        )
        self.archive_preview_cache_keys[request_id] = cache_key

        texture_entries_by_normalized_path = (
            remote_dependencies.entries_by_normalized_path
            if remote_dependencies is not None
            else self.archive_entries_by_normalized_path
        )
        texture_entries_by_basename = (
            remote_dependencies.entries_by_basename
            if remote_dependencies is not None
            else self.archive_entries_by_basename
        )
        companion_entry = self._find_archive_preview_companion_entry(
            entry,
            entries_by_normalized_path=(
                texture_entries_by_normalized_path if remote_dependencies is not None else None
            ),
        )
        fast_cache_key = self._archive_preview_cache_key(
            entry,
            loose_search_roots,
            include_loose_preview_assets=include_loose_preview_assets,
            sidecar_generation=self.archive_sidecar_generation,
            quality_tier="fast",
            dependency_entries=dependency_entries,
        )
        performance_settings = self.shell._current_archive_performance_settings()
        progressive_material_preview = bool(
            performance_settings.quick_then_full_preview and not include_loose_preview_assets
        )
        preview_cache_snapshot = {
            key: self.archive_preview_cache[key]
            for key in (cache_key, fast_cache_key)
            if key and key in self.archive_preview_cache
        }
        cache_miss_reason = ""
        cache_miss_detail = ""
        for preview_cache_key, cached_result in tuple(preview_cache_snapshot.items()):
            dotnet_package_path = str(getattr(cached_result, "dotnet_preview_package_path", "") or "").strip()
            if not dotnet_package_path:
                continue
            valid_package, missing_paths = self._validate_d3d11_preview_package_paths(Path(dotnet_package_path))
            if valid_package:
                continue
            preview_cache_snapshot.pop(preview_cache_key, None)
            self.archive_preview_cache.pop(preview_cache_key, None)
            cache_miss_reason = "dotnet_package_expired"
            cache_miss_detail = "; ".join(missing_paths[:4])
            self.shell._record_runtime_event(
                "archive_preview_cache_dotnet_package_expired",
                request_id=request_id,
                selected_path=str(getattr(entry, "path", "") or ""),
                cache_key=preview_cache_key,
                package_path=dotnet_package_path,
                missing=list(missing_paths[:12]),
            )

        if self.archive_preview_thread is not None:
            self.pending_archive_preview_request = (request_id, entry, include_loose_preview_assets)
            _record_archive_worker_lifecycle(
                self,
                "archive_preview_worker_cancelled",
                reason="cancelled_by_new_request",
                request_id=request_id,
                previous_request_id=self.archive_preview_request_id,
                path=getattr(entry, "path", ""),
            )
            if self.archive_preview_worker is not None:
                self.archive_preview_worker.stop()
            return

        # The dispatcher already showed this for this generation, before the
        # debounce. Running it again here reset the panel a second time for one
        # request, which is the second half of the flicker.
        if int(getattr(self, "archive_preview_loading_request_id", 0) or 0) != int(request_id):
            self._show_archive_preview_loading_state(entry)
        if cache_miss_reason == "native_package_expired":
            rebuild_text = "Cached preview package expired; rebuilding preview package..."
            self.archive_preview_meta_label.setText("Rebuilding preview package...")
            self._set_archive_preview_health_message(
                "Rebuilding Preview package...",
                visible=bool(entry),
            )
            self._set_archive_preview_base_detail_text(
                f"{rebuild_text}\n{cache_miss_detail}".strip(),
                include_current_model_debug=False,
            )
            self.archive_preview_info_edit.setPlainText(f"{rebuild_text}\n{cache_miss_detail}".strip())
            self.shell.set_status_message("Cached preview package expired; rebuilding preview package.")

        self._start_archive_preview_worker(
            request_id,
            entry,
            loose_search_roots,
            include_loose_preview_assets=include_loose_preview_assets,
            companion_entry=companion_entry,
            full_cache_key=cache_key,
            fast_cache_key=fast_cache_key,
            preview_cache_snapshot=preview_cache_snapshot,
            emit_quick_preview=progressive_material_preview and fast_cache_key not in preview_cache_snapshot,
            progressive_material_preview=progressive_material_preview,
            texture_entries_by_normalized_path=texture_entries_by_normalized_path,
            texture_entries_by_basename=texture_entries_by_basename,
            sidecar_entries_by_texture_path=(
                {} if remote_dependencies is not None else self.archive_sidecar_entries_by_texture_path
            ),
            sidecar_entries_by_texture_basename=(
                {} if remote_dependencies is not None else self.archive_sidecar_entries_by_texture_basename
            ),
            native_preview_dependency_entries=dependency_entries,
            native_preview_dependency_entries_complete=remote_dependencies is not None,
            native_preview_archive_index_path=native_archive_index_path,
        )

    def _handle_archive_remote_preview_dependencies_ready(
        self,
        request_id: int,
        payload: object,
    ) -> None:
        if self.shell._shutting_down or int(request_id) != int(self.archive_preview_request_id):
            return
        if not isinstance(payload, ArchivePreviewDependencySet):
            self._handle_archive_remote_preview_dependencies_failed(
                request_id,
                "The archive worker returned an invalid preview dependency set.",
            )
            return
        if payload.truncated:
            self._handle_archive_remote_preview_dependencies_failed(
                request_id,
                "This choice has incomplete or ambiguous dependencies.",
            )
            return
        scheduled = self.scheduled_archive_preview_request
        if scheduled is None or int(scheduled[0]) != int(request_id):
            return
        self.shell._record_runtime_event(
            "archive_preview_dependencies_ready",
            request_id=request_id,
            entry_id=payload.entry_id,
            candidate_count=max(0, len(payload.entries) - 1),
            total_candidates=payload.total_candidates,
            secondary_index_pending=bool(payload.secondary_index_pending),
        )
        for unreadable in payload.unreadable:
            self.shell.append_archive_log(
                f"The preview is shown without {unreadable.path}, which could not be read: {unreadable.message}"
            )
        update_controls = getattr(self, "_update_archive_model_action_controls", None)
        controls_target = getattr(self, "_archive_model_preview_controls_target", None)
        if callable(update_controls) and callable(controls_target):
            update_controls(controls_target())
        # An armed swap target may have been armed before its own dependencies landed;
        # this is where the banner stops saying it is still being prepared.
        refresh_swap_banner = getattr(self, "_refresh_archive_in_game_swap_banner", None)
        if callable(refresh_swap_banner):
            refresh_swap_banner()
        self._flush_scheduled_archive_preview_request()
        self._schedule_archive_preview_secondary_index_retry(payload)

    def _schedule_archive_preview_secondary_index_retry(
        self,
        payload: ArchivePreviewDependencySet,
    ) -> None:
        """Re-resolve once a cold archive's name index has landed.

        The worker answers a preview lookup without waiting for that build, which
        is what keeps the first .pac of a freshly cached archive off a multi-second
        stall. The candidates it returns are already complete; only their display
        names are missing, so this fills the metadata in afterwards.
        """

        if not bool(payload.secondary_index_pending) or self.shell._shutting_down:
            self._archive_preview_secondary_index_retries = 0
            return
        attempt = int(getattr(self, "_archive_preview_secondary_index_retries", 0) or 0) + 1
        if attempt > ARCHIVE_PREVIEW_SECONDARY_INDEX_RETRY_LIMIT:
            return
        self._archive_preview_secondary_index_retries = attempt
        entry = payload.selected_entry
        QTimer.singleShot(
            ARCHIVE_PREVIEW_SECONDARY_INDEX_RETRY_MS * attempt,
            lambda: self._retry_archive_preview_for_secondary_index(entry),
        )

    def _archive_preview_still_building(self) -> bool:
        """Whether the current entry's preview is still on its way to the screen."""

        bridge = getattr(self, "archive_remote_bridge", None)
        pending = getattr(bridge, "preview_dependencies_pending_for", None)
        request_id = int(getattr(self, "archive_preview_request_id", 0) or 0)
        return bool(
            getattr(self, "archive_preview_worker", None) is not None
            or getattr(self, "scheduled_archive_preview_request", None) is not None
            or (callable(pending) and pending(request_id))
            or getattr(self, "_archive_texture_request_loading", False)
            or getattr(self, "archive_preview_texture_upgrade_pending", False)
        )

    def _retry_archive_preview_for_secondary_index(self, entry: ArchiveEntry, *, deferred: int = 0) -> None:
        if self.shell._shutting_down:
            return
        current = getattr(self, "_current_archive_entry", lambda: None)()
        if current is None or getattr(current, "identity", None) != getattr(entry, "identity", None):
            self._archive_preview_secondary_index_retries = 0
            return
        if self._archive_preview_still_building():
            # The preview this would replace is not on screen yet. Asking again now
            # cancels it, and a model that takes longer than the retry delay was
            # started over at every retry: 17 seconds for one that needs 5. The
            # names can wait until it is shown.
            if deferred < ARCHIVE_PREVIEW_SECONDARY_INDEX_DEFER_LIMIT:
                QTimer.singleShot(
                    ARCHIVE_PREVIEW_SECONDARY_INDEX_RETRY_MS,
                    lambda: self._retry_archive_preview_for_secondary_index(entry, deferred=deferred + 1),
                )
            return
        # The cached result carries the incomplete dependency set, so drop it
        # before asking for the same preview again.
        for cache_key in tuple(self.archive_preview_cache_keys.values()):
            self.archive_preview_cache.pop(cache_key, None)
        self._render_archive_preview(current, force=True)

    def _handle_archive_remote_preview_dependencies_failed(
        self,
        request_id: int,
        message: str,
    ) -> None:
        if self.shell._shutting_down or int(request_id) != int(self.archive_preview_request_id):
            return
        self.shell._record_runtime_event(
            "archive_preview_dependencies_failed",
            request_id=request_id,
            message=str(message),
        )
        self.scheduled_archive_preview_request = None
        self.pending_archive_preview_request = None
        self._stop_archive_preview_loading_indicator(success=False)
        self._clear_archive_preview(f"Preview dependencies could not be resolved: {message}")
        self.shell.set_status_message(f"Archive preview failed: {message}", error=True)

    def _start_archive_preview_worker(
        self,
        request_id: int,
        entry: Optional[ArchiveEntry],
        loose_search_roots: Sequence[Path],
        *,
        include_loose_preview_assets: bool = False,
        companion_entry: Optional[ArchiveEntry] = None,
        full_cache_key: str = "",
        fast_cache_key: str = "",
        preview_cache_snapshot: Optional[Mapping[str, ArchivePreviewResult]] = None,
        emit_quick_preview: bool = False,
        progressive_material_preview: bool = False,
        texture_entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        texture_entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        sidecar_entries_by_texture_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        sidecar_entries_by_texture_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        native_preview_dependency_entries: Sequence[ArchiveEntry] = (),
        native_preview_dependency_entries_complete: bool = False,
        native_preview_archive_index_path: Optional[Path] = None,
    ) -> None:
        if companion_entry is None:
            companion_entry = self._find_archive_preview_companion_entry(
                entry,
                entries_by_normalized_path=texture_entries_by_normalized_path,
            )
        effective_settings = getattr(self, "_archive_preview_effective_render_settings", None)
        preview_settings = (
            effective_settings(request_id)
            if callable(effective_settings)
            else self._current_model_preview_render_settings()
        )
        enabled_prefab_component_paths = self._archive_d3d11_enabled_prefab_component_paths(entry)
        # Character Context is intentionally dormant in the shipped application.
        preview_context_components: tuple[object, ...] = ()
        native_cache_mode = self._native_preview_package_cache_mode()
        native_cache_max_bytes, native_cache_target_bytes = self._native_preview_package_cache_budget()
        native_package_cache_key = ""
        if (
            native_cache_mode != "off"
            and self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11
            and entry is not None
            and str(getattr(entry, "extension", "") or "").strip().lower() in NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS
            and not include_loose_preview_assets
        ):
            native_package_cache_key = self._archive_native_preview_package_cache_key(
                entry,
                companion_entry,
                loose_search_roots,
                include_loose_preview_assets=include_loose_preview_assets,
                dependency_entries=native_preview_dependency_entries,
                preview_context_components=preview_context_components,
            )
        self.shell._record_runtime_event(
            "archive_preview_worker_start",
            request_id=request_id,
            path=getattr(entry, "path", ""),
            companion_path=getattr(companion_entry, "path", ""),
            backend=self._archive_model_renderer_backend(),
            native_preview_core_enabled=(self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11),
            native_preview_cache_mode=native_cache_mode,
            native_preview_package_cache_key=native_package_cache_key,
            enabled_prefab_component_count=len(enabled_prefab_component_paths),
            preview_context_component_count=len(preview_context_components),
        )
        worker = ArchivePreviewWorker(
            request_id,
            entry,
            companion_entry,
            self.archive_entries_by_normalized_path
            if texture_entries_by_normalized_path is None
            else texture_entries_by_normalized_path,
            self.archive_entries_by_basename
            if texture_entries_by_basename is None
            else texture_entries_by_basename,
            self.archive_sidecar_entries_by_texture_path
            if sidecar_entries_by_texture_path is None
            else sidecar_entries_by_texture_path,
            self.archive_sidecar_entries_by_texture_basename
            if sidecar_entries_by_texture_basename is None
            else sidecar_entries_by_texture_basename,
            loose_search_roots,
            visible_texture_mode=preview_settings.visible_texture_mode,
            support_texture_slots=self._archive_preview_support_texture_slots(preview_settings),
            render_settings=preview_settings,
            prefer_gpu_texture=True,
            include_loose_preview_assets=include_loose_preview_assets,
            sidecar_generation=self.archive_sidecar_generation,
            native_preview_core_enabled=(self._archive_model_renderer_backend() == ARCHIVE_MODEL_RENDERER_D3D11),
            native_preview_core_cache_root=self._native_preview_core_cache_root(),
            native_preview_package_cache_root=self._native_preview_package_cache_root(),
            native_preview_core_package_root=(
                Path(self.archive_package_root_edit.text().strip()).expanduser()
                if self.archive_package_root_edit.text().strip()
                else None
            ),
            native_preview_dependency_entries=native_preview_dependency_entries,
            native_preview_dependency_entries_complete=native_preview_dependency_entries_complete,
            native_preview_archive_index_path=native_preview_archive_index_path,
            native_preview_item_context=getattr(self, "_archive_preview_item_context", lambda: None)(),
            enabled_prefab_component_paths=enabled_prefab_component_paths,
            preview_context_components=preview_context_components,
            native_preview_package_cache_key=native_package_cache_key,
            native_preview_package_cache_mode=native_cache_mode,
            native_preview_package_cache_max_bytes=native_cache_max_bytes,
            native_preview_package_cache_target_bytes=native_cache_target_bytes,
            full_preview_cache_key=full_cache_key,
            fast_preview_cache_key=fast_cache_key,
            preview_cache_snapshot=preview_cache_snapshot,
            emit_quick_preview=emit_quick_preview,
            progressive_material_preview=progressive_material_preview,
            emit_private_payloads=True,
            preview_track_index=int(getattr(self, "archive_preview_track_index", 0) or 0),
        )
        thread = QThread(self)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_archive_preview_ready)
        progress_handler = getattr(self, "_handle_archive_preview_progress", None)
        if callable(progress_handler) and hasattr(worker, "progress"):
            worker.progress.connect(progress_handler)
        worker.error.connect(self._handle_archive_preview_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._cleanup_archive_preview_refs)

        self.archive_preview_worker = worker
        self.archive_preview_thread = thread
        _hold_warmups_for_archive_preview(self)
        thread.start()

    def _handle_archive_preview_ready(self, request_id: int, payload: object) -> None:
        from cdmw.ui.archive_browser.preview_package_retirement import track_archive_preview_package

        full_cache_key = self.archive_preview_cache_keys.get(request_id, "")
        payload_cache_key = ""
        payload_cacheable = True
        if isinstance(payload, _ArchivePreviewWorkerPayload):
            payload_cache_key = str(payload.cache_key or "").strip()
            payload_cacheable = bool(payload.cacheable)
            source = str(payload.source or "worker").strip() or "worker"
            payload = payload.result
        else:
            source = self.archive_preview_request_sources.get(request_id, "worker")
        track_archive_preview_package(self, payload)
        quality_tier = (
            str(getattr(payload, "quality_tier", "") or "").strip().lower()
            if isinstance(payload, ArchivePreviewResult)
            else "full"
        )
        is_fast_result = quality_tier == "fast"
        is_interim_result = is_fast_result or quality_tier == "quick" or source == "quick_preview"
        full_after_fast = bool(
            not is_interim_result
            and str(getattr(self.current_archive_preview_result, "quality_tier", "") or "").strip().lower() == "fast"
        )
        if payload_cache_key:
            cache_key = payload_cache_key
        elif is_fast_result and full_cache_key:
            cache_key = full_cache_key.replace("quality:full", "quality:fast")
        else:
            cache_key = full_cache_key
        request_started_at = self.archive_preview_request_started_at.get(request_id)
        request_phase_timings = self.archive_preview_request_phase_timings.get(request_id, {})
        if not is_interim_result:
            self.archive_preview_cache_keys.pop(request_id, None)
            self.archive_preview_request_started_at.pop(request_id, None)
            self.archive_preview_request_phase_timings.pop(request_id, None)
            self.archive_preview_request_sources.pop(request_id, None)
        native_preview_diagnostics = (
            dict(getattr(payload, "native_preview_diagnostics", {}) or {})
            if isinstance(payload, ArchivePreviewResult)
            else {}
        )
        if native_preview_diagnostics.get("native_preview_core_process_pid") or native_preview_diagnostics.get("preview_core_process_pid"):
            self._schedule_native_preview_core_idle_shutdown()
        # The worker's stage times (Preview Core, the Rust package, ...) for the
        # runtime record, in milliseconds (P4 V6's hand-off measurement).
        stage_ms = {
            f"stage_{key.removesuffix('_s')}_ms": round(float(value) * 1000.0, 1)
            for key, value in dict(getattr(payload, "timings", {}) or {}).items()
            if isinstance(value, (int, float))
        } if isinstance(payload, ArchivePreviewResult) else {}
        self.shell._record_runtime_event(
            "archive_preview_ready",
            **stage_ms,
            request_id=request_id,
            source=source,
            current_request_id=self.archive_preview_request_id,
            stale=bool(request_id != self.archive_preview_request_id),
            preview_core_process_working_set_bytes=native_preview_diagnostics.get("process_working_set_bytes", 0),
            preview_core_process_private_bytes=native_preview_diagnostics.get("process_private_bytes", 0),
            native_preview_core_process_pid=native_preview_diagnostics.get("native_preview_core_process_pid", 0),
            preview_core_decoded_cache_bytes=native_preview_diagnostics.get("decoded_cache_bytes", 0),
            preview_core_service_job_count=native_preview_diagnostics.get("service_job_count", 0),
            preview_core_service_recycle_reason=native_preview_diagnostics.get("service_recycle_reason", ""),
        )
        if self.shell._shutting_down or request_id != self.archive_preview_request_id:
            _record_archive_worker_lifecycle(
                self,
                "archive_preview_result_ignored",
                reason="cancelled_by_shutdown" if self.shell._shutting_down else "stale_result_ignored",
                request_id=request_id,
                current_request_id=self.archive_preview_request_id,
                source=source,
            )
            return
        if full_after_fast:
            self.archive_preview_texture_upgrade_package_path = str(
                getattr(payload, "dotnet_preview_package_path", "") or ""
            )
        try:
            if isinstance(payload, ArchivePreviewResult):
                result = payload
                if (
                    source != "preview_cache"
                    and int(getattr(result, "sidecar_generation", 0) or 0) < int(self.archive_sidecar_generation)
                ):
                    current_entry = self._current_archive_entry()
                    if current_entry is not None and not self.archive_preview_showing_loose:
                        QTimer.singleShot(0, lambda entry=current_entry: self._render_archive_preview(entry))
                    return
                if payload_cacheable:
                    self._store_cached_archive_preview_result(cache_key, result)
                if source == "quick_preview":
                    self.archive_preview_quick_result_active = True
                self._apply_archive_preview_result(
                    result,
                    request_id=request_id,
                    source=source,
                    base_timings=request_phase_timings,
                    request_started_at=request_started_at,
                )
                if source == "quick_preview":
                    self.shell.set_status_message("Quick preview loaded; building full 3D preview...")
                elif is_fast_result:
                    self._set_archive_texture_upgrade_status("loading")
                    self.shell.set_status_message("Fast preview loaded; refining full-quality preview...")
                else:
                    diagnostics = getattr(result, "native_preview_diagnostics", None)
                    recoverable_stall = isinstance(diagnostics, Mapping) and bool(
                        diagnostics.get("recoverable_stall")
                    )
                    if recoverable_stall:
                        self._stop_archive_preview_loading_indicator(success=None)
                        stall_message = str(diagnostics.get("stall_message") or "").strip() or (
                            "No progress while running native helper. Click Retry to continue."
                        )
                        self._set_archive_preview_health_message(
                            stall_message,
                            visible=True,
                            attention=True,
                        )
                        set_buttons = getattr(self, "_set_archive_preview_recovery_buttons", None)
                        if callable(set_buttons):
                            set_buttons(show_cancel=False, show_retry=True)
                        self.shell.set_status_message(stall_message, error=True)
                    else:
                        self._stop_archive_preview_loading_indicator(success=True)
                        self._record_archive_memory_audit("archive_preview_ready", log_if_high=True)
        except Exception as exc:
            self.shell._write_crash_report(
                "archive_preview_ready_error",
                "Archive preview apply error",
                str(exc),
                context=self.shell._collect_crash_context(),
            )
            preserve_resident = getattr(self, "_preserve_archive_resident_scene_error", None)
            if callable(preserve_resident) and preserve_resident(str(exc)):
                return
            self._clear_archive_preview(f"Preview failed: {exc}")
            self.shell.set_status_message(f"Archive preview failed: {exc}", error=True)

    def _handle_archive_preview_error(self, request_id: int, message: str) -> None:
        self.archive_preview_cache_keys.pop(request_id, None)
        self.archive_preview_request_started_at.pop(request_id, None)
        self.archive_preview_request_phase_timings.pop(request_id, None)
        self.archive_preview_request_sources.pop(request_id, None)
        self.shell._record_runtime_event(
            "archive_preview_error",
            request_id=request_id,
            current_request_id=self.archive_preview_request_id,
            message=message,
        )
        if self.shell._shutting_down or request_id != self.archive_preview_request_id:
            _record_archive_worker_lifecycle(
                self,
                "archive_preview_worker_failed",
                reason="cancelled_by_shutdown" if self.shell._shutting_down else "stale_result_ignored",
                request_id=request_id,
                current_request_id=self.archive_preview_request_id,
                message=str(message),
            )
            return
        finish_texture_request = getattr(self, "_finish_archive_texture_request", None)
        if callable(finish_texture_request) and finish_texture_request(
            request_id,
            success=False,
            message=message,
        ):
            self._stop_archive_preview_loading_indicator(success=False)
            return
        self._stop_archive_preview_loading_indicator(success=False)
        lowered = str(message or "").lower()
        is_recoverable_stall = (
            "no progress after" in lowered
            or "exceeded its time limit" in lowered
            or "timed out" in lowered
        )
        if not is_recoverable_stall:
            self.shell._write_crash_report(
                "archive_preview_error",
                "Archive preview error",
                str(message),
                context=self.shell._collect_crash_context(),
            )
        else:
            self._set_archive_preview_health_message(
                str(message),
                visible=True,
                attention=True,
            )
            set_buttons = getattr(self, "_set_archive_preview_recovery_buttons", None)
            if callable(set_buttons):
                set_buttons(show_cancel=False, show_retry=True)
        current_quality = str(getattr(self.current_archive_preview_result, "quality_tier", "") or "").strip().lower()
        if current_quality in {"fast", "quick"}:
            label = "fast" if current_quality == "fast" else "quick"
            failure_message = f"Full preview failed after {label} preview: {message}"
            if current_quality == "fast":
                self._set_archive_texture_upgrade_status("failed", detail=str(message))
            self.shell.set_status_message(failure_message, error=True)
            return
        preserve_resident = getattr(self, "_preserve_archive_resident_scene_error", None)
        if callable(preserve_resident) and preserve_resident(message):
            return
        self._clear_archive_preview(f"Preview failed: {message}")

    def _cleanup_archive_preview_refs(
        self,
        thread: Optional[QThread] = None,
        worker: Optional[ArchivePreviewWorker] = None,
    ) -> None:
        if thread is None:
            sender = self.sender()
            thread = sender if isinstance(sender, QThread) else self.archive_preview_thread
        worker = self.archive_preview_worker if worker is None else worker
        if thread is not None:
            try:
                if not thread.wait(0):
                    QTimer.singleShot(
                        1,
                        lambda target_thread=thread, target_worker=worker: self._cleanup_archive_preview_refs(
                            target_thread,
                            target_worker,
                        ),
                    )
                    return
            except RuntimeError:
                pass
        if self.archive_preview_thread is not thread or self.archive_preview_worker is not worker:
            if thread is not None:
                try:
                    thread.deleteLater()
                except RuntimeError:
                    pass
            return
        self.archive_preview_thread = None
        self.archive_preview_worker = None
        if thread is not None:
            try:
                thread.deleteLater()
            except RuntimeError:
                pass
        try:
            self._start_pending_archive_preview_request()
        finally:
            if self.archive_preview_thread is None:
                _release_warmups_for_archive_preview(self)

    def _start_pending_archive_preview_request(self) -> None:
        if self.shell._shutting_down:
            _record_archive_worker_lifecycle(
                self,
                "archive_preview_worker_cancelled",
                reason="cancelled_by_shutdown",
                pending=bool(self.pending_archive_preview_request),
                scheduled=bool(self.scheduled_archive_preview_request),
            )
            self.pending_archive_preview_request = None
            self.scheduled_archive_preview_request = None
            return
        if self.pending_archive_preview_request is None:
            return
        request_id, entry, include_loose_preview_assets = self.pending_archive_preview_request
        self.pending_archive_preview_request = None
        self.scheduled_archive_preview_request = (
            request_id,
            entry,
            include_loose_preview_assets,
            False,
        )
        self._flush_scheduled_archive_preview_request()


__all__ = ["ArchivePreviewWorkerMixin", "ArchiveWorkerLifecycleMixin"]
