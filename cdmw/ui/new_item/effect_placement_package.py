"""Latest-wins package preparation for the resident effect placement viewport."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional, Tuple

from PySide6.QtCore import QThread, Qt, QTimer

from cdmw.domain.cancellation import RunCancelled
from cdmw.services.effect_placement_preview import (
    EffectPlacementPreview,
    mesh_names_textures,
)
from cdmw.services.effect_preview_model import EffectPreview, replay_seconds
from cdmw.ui.new_item.effect_placement_constants import REACH_HIDDEN_ABOVE
from cdmw.ui.new_item.effect_placement_dialog_support import (
    PlacementFrame,
    describe_effect_preview,
    placed_item_origin,
)
from cdmw.workers.utility_workers import UtilityWorker

if TYPE_CHECKING:
    from cdmw.services.mesh_workflow_service import ParsedMesh

Vec3 = Tuple[float, float, float]


class EffectPlacementPackageMixin:
    """Keep one host alive while cancellable placement packages are rebuilt."""

    def set_content(
        self,
        *,
        item_mesh: Optional[ParsedMesh],
        box_min: Vec3,
        box_max: Vec3,
        effect_label: str,
        effect_preview: Optional[EffectPreview | Callable[[Callable[[], bool]], Optional[EffectPreview]]],
        texture_reader: Optional[Callable[[str], Optional[bytes]]],
        character_builder: Optional[Callable[..., object]] = None,
        model_source_usage: Optional[Callable[[], object]] = None,
        item_mesh_builder: Optional[Callable[..., object]] = None,
        reset_view: bool = False,
    ) -> None:
        if item_mesh is not None:
            self._item_mesh = item_mesh
            self._item_origin = placed_item_origin(item_mesh)
        self._item_mesh_builder = item_mesh_builder
        self._box = (tuple(float(v) for v in box_min), tuple(float(v) for v in box_max))
        self._box_size = tuple(high - low for low, high in zip(*self._box))
        low, high = self._item_bounds()
        item_length = max(high[axis] - low[axis] for axis in range(3))
        reach_length = max(self._box_size) * self.scale
        self._reach_dwarfs_the_item = bool(
            item_length > 0 and reach_length > item_length * REACH_HIDDEN_ABOVE
        )
        if self._reach_dwarfs_the_item and self.show_reach.isChecked():
            self.show_reach.setChecked(False)
        self._effect_preview = effect_preview
        presented_preview = None if callable(effect_preview) else effect_preview
        self.emitters_label.setText(describe_effect_preview(presented_preview))
        self.emitters_toggle.setVisible(presented_preview is not None)
        if presented_preview is None:
            self.caveat.setVisible(False)
        self._texture_reader = texture_reader
        self._character_builder = character_builder
        self._model_source_usage = model_source_usage
        self.effect_name_label.setText(str(effect_label or "-"))
        self._refresh_size_label()
        if presented_preview is None or self.host is None:
            self._refresh_surface_spawn_banner()
        if self.host is not None:
            self._start_package(reset_view=reset_view)

    def cancel_pending_content(self) -> None:
        """Retire obsolete work immediately while retaining the displayed scene."""
        if self._closed:
            return
        self._package_generation += 1
        self._initial_package_timer.stop()
        self._release_request_model_source_usage(self._pending_package)
        self._pending_package = None
        if self._worker is not None:
            self._worker.stop()
        if self._thread is not None:
            self._thread.requestInterruption()

    def _start_package(self, *, reset_view: bool = True) -> None:
        if self._closed:
            return
        self._reset_view_pending = self._reset_view_pending or bool(reset_view)
        self._package_generation += 1
        acquire_usage = self._model_source_usage
        source_usage = acquire_usage() if callable(acquire_usage) else None
        if callable(acquire_usage) and source_usage is None:
            return
        request = (
            self._package_generation,
            bool(reset_view),
            self._item_mesh,
            self._box,
            self._output_root,
            self._effect_preview,
            self._texture_reader,
            self._character_builder,
            source_usage,
            self._item_mesh_builder,
        )
        if self._thread is not None:
            self._release_request_model_source_usage(self._pending_package)
            self._pending_package = request
            if self._worker is not None:
                self._worker.stop()
            self._thread.requestInterruption()
            self._show_preparation(self._preparation_message())
            return
        self._launch_package(request)

    def _preparation_message(self) -> str:
        if self._preview is None:
            return "Preparing the item, the character and the effect for the viewport…"
        return "Updating the placement preview…"

    def _show_preparation(self, message: str, *, busy: bool = True) -> None:
        """Say in the viewport itself what the package lane is doing.

        Until a package is loaded the resident host otherwise shows its own idle text,
        "Select a model to open Preview.", which reads as if nothing were coming. A
        failure keeps the line under the viewport as well, where notes are read.
        """
        preparing = getattr(self.host, "show_preparation_status", None)
        if callable(preparing):
            preparing(message, hold=True, busy=busy)
        self.status.setText("" if callable(preparing) and busy else message)

    def _launch_package(self, request: tuple) -> None:
        if self._closed or int(request[0]) != self._package_generation:
            self._release_request_model_source_usage(request)
            return
        generation, reset_view, mesh, box, root, effect_preview, texture_reader, builder, source_usage, item_builder = request
        self._active_package_generation = int(generation)
        self._pending_package = None
        self._active_model_source_usage = source_usage

        def task(_log, stop_event: threading.Event) -> tuple:
            # Resolve through the compatibility facade so existing factories and tests
            # that patch its long-standing symbol keep controlling package creation.
            from cdmw.ui.new_item import effect_placement_dialog as facade

            def build_resolved(item):
                resolved_mesh, item_label = item
                if stop_event.is_set():
                    raise RunCancelled("Effect placement preview cancelled")
                if resolved_mesh is None:
                    return generation, None, (), reset_view, None, None, ""
                textured = mesh_names_textures(resolved_mesh)
                character, rotation, effect_sockets = None, None, ()
                resolved_effect_preview = effect_preview(stop_event.is_set) if callable(effect_preview) else effect_preview
                resolved_box = box
                if isinstance(resolved_effect_preview, EffectPreview):
                    resolved_box = (resolved_effect_preview.box_min, resolved_effect_preview.box_max)
                if builder is not None and not stop_event.is_set():
                    try:
                        reference = builder(stop_event=stop_event)
                    except RunCancelled:
                        raise
                    except Exception:  # noqa: BLE001 - a missing character must not remove numeric placement
                        reference = None
                    if reference is not None:
                        character = getattr(reference, "mesh", None)
                        rotation = getattr(reference, "item_rotation", None)
                        effect_sockets = tuple(getattr(reference, "effect_sockets", ()) or ())
                preview = facade.build_effect_placement_package(
                    resolved_mesh,
                    resolved_box[0],
                    resolved_box[1],
                    output_root=root,
                    cancelled=stop_event.is_set,
                    include_item_textures=textured,
                    character_mesh=character,
                    item_rotation=rotation if character is not None else None,
                    effect_preview=resolved_effect_preview,
                    texture_reader=texture_reader,
                )
                return generation, preview, effect_sockets, reset_view, resolved_effect_preview, resolved_mesh, item_label

            consume = getattr(item_builder, "consume", None)
            if callable(consume):
                return consume(stop_event, build_resolved)
            return build_resolved(item_builder(stop_event) if callable(item_builder) else (mesh, ""))

        worker = UtilityWorker(task, task_accepts_cancel=True)
        # QThread(parent) emits ChildAdded before PySide finishes its wrapper.
        # Attach only after construction so observers see valid native metadata.
        thread = QThread()
        thread.setParent(self)
        worker.moveToThread(thread)
        self._thread, self._worker = thread, worker
        worker.completed.connect(self._package_ready)
        worker.error.connect(self._package_failed)
        # Teardown stays on the worker's native thread. Moving a just-finished
        # QObject back through the application filters leaves PySide's wrapper
        # lifetime dependent on GUI event timing during rapid preview changes.
        worker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._build_finished, Qt.ConnectionType.QueuedConnection)
        thread.started.connect(worker.run)
        self._show_preparation(self._preparation_message())
        thread.start()

    def _package_ready(self, result: object) -> None:
        generation, sockets, reset_view = self._active_package_generation, (), True
        presented_preview = self._effect_preview
        resolved_mesh, item_label = None, ""
        if isinstance(result, tuple) and len(result) == 7:
            generation, result, sockets, reset_view, presented_preview, resolved_mesh, item_label = result
        elif isinstance(result, tuple) and len(result) == 5:
            generation, result, sockets, reset_view, presented_preview = result
        elif isinstance(result, tuple) and len(result) == 4:
            generation, result, sockets, reset_view = result
        elif isinstance(result, tuple) and len(result) == 2:
            result, sockets = result
        if result is None and not self._closed and int(generation) == self._package_generation:
            self._content_failed = True
            self._show_preparation("The item's model could not be read for the placement preview.", busy=False)
            self.item_mesh_ready.emit(None, "")
            return
        if not isinstance(result, EffectPlacementPreview):
            return
        if self._closed or int(generation) != self._package_generation or self.host is None:
            self._remove_owned_package(result)
            return
        self._content_failed = False
        if result.default_offset is not None:
            self.default_offset = result.default_offset
            if self._default_offset_pending:
                self._set_numbers(self.default_offset, self.scale)
        if resolved_mesh is not None:
            self._item_mesh = resolved_mesh
            self._item_origin = placed_item_origin(resolved_mesh)
            if item_label:
                self._set_item_label(str(item_label))
            self.item_mesh_ready.emit(resolved_mesh, str(item_label))
            if self._closed or int(generation) != self._package_generation:
                self._remove_owned_package(result)
                return
        self._effect_preview = presented_preview
        self.effect_preview_ready.emit(presented_preview)
        if self._closed or int(generation) != self._package_generation:
            self._remove_owned_package(result)
            return
        playback = getattr(self, "playback_controls", None)
        if playback is not None:
            playback.set_replay_seconds(replay_seconds(presented_preview if isinstance(presented_preview, EffectPreview) else None))
        self._box = (tuple(float(value) for value in result.box_min), tuple(float(value) for value in result.box_max))
        self._box_size = tuple(high - low for low, high in zip(*self._box))
        low, high = self._item_bounds()
        item_length = max(high[axis] - low[axis] for axis in range(3))
        reach_length = max(self._box_size) * self.scale
        self._reach_dwarfs_the_item = bool(
            item_length > 0 and reach_length > item_length * REACH_HIDDEN_ABOVE
        )
        if self._reach_dwarfs_the_item and self.show_reach.isChecked():
            self.show_reach.setChecked(False)
        self._refresh_size_label()
        self.emitters_label.setText(describe_effect_preview(presented_preview))
        self.emitters_toggle.setVisible(presented_preview is not None)
        if self._loading_preview is not None:
            self._retired_previews.append(self._loading_preview)
        self._loading_preview = result
        self._loading_content_generation = int(generation)
        self._loading_sockets = tuple(sockets or ())
        reset_view = bool(reset_view or self._reset_view_pending)
        if self.host.load_package(result.package_dir, reset_view=bool(reset_view)):
            self.host.set_display_mode("overlay")
            self.status.setText("Loading the viewport...")
            if not self._package_ack_connected:
                self._package_load_applied(str(result.package_dir), 0)
        else:
            self._content_failed = True
            # The host's Retry action retains this path until a successful
            # replacement or shutdown. The renderer owns the live camera.
            self.status.setText("The resident viewport rejected the placement package.")

    def _package_load_applied(self, package_path: object, _generation: object = 0) -> None:
        loading = self._loading_preview
        if loading is None:
            return
        if Path(str(package_path)).resolve(strict=False) != Path(loading.package_dir).resolve(strict=False):
            return
        self._content_failed = False
        previous = self._preview
        if previous is not None and previous is not loading:
            self._retired_previews.append(previous)
        self._preview = loading
        if self._loading_content_generation == self._package_generation:
            self._reset_view_pending = False
        self._loading_preview = None
        self._effect_sockets = self._loading_sockets
        self._loading_sockets = ()
        self._frame = PlacementFrame(loading.item_rotation)
        if loading.item_rotation is not None:
            self._say_the_character_is_the_game_s()
        self._offer_the_trail_socket()
        for retired in self._retired_previews:
            if retired.package_dir != loading.package_dir:
                self._remove_owned_package(retired)
        self._retired_previews = []
        self.status.setText("")
        self._show_caveats()
        self._sync_host()
        self._apply_scene_visibility()
        self.preview_presented.emit(getattr(self, '_loading_content_generation', self._package_generation))

    def _package_failed(self, message: object) -> None:
        if not self._closed and self._active_package_generation == self._package_generation:
            self._content_failed = True
            self._show_preparation(f"The placement preview could not be built: {message}", busy=False)

    def _build_finished(self) -> None:
        thread, worker = self._thread, self._worker
        if thread is not None and not thread.wait(0):
            QTimer.singleShot(0, self._build_finished)
            return
        self._thread = None
        self._worker = None
        source_usage, self._active_model_source_usage = self._active_model_source_usage, None
        self._release_model_source_usage(source_usage)
        if thread is not None:
            thread.deleteLater()
        pending, self._pending_package = self._pending_package, None
        if pending is not None and not self._closed:
            QTimer.singleShot(0, lambda request=pending: self._launch_package(request))
        else:
            self._release_request_model_source_usage(pending)

    @staticmethod
    def _release_model_source_usage(usage: object | None) -> None:
        release = getattr(usage, "release", None)
        if callable(release):
            release()

    def _release_request_model_source_usage(self, request: Optional[tuple]) -> None:
        if request is not None and len(request) >= 9:
            self._release_model_source_usage(request[8])

    def _host_state(self, state: str, message: str) -> None:
        if self._closed or self.host is None:
            return
        if str(state) == "ready" and self._preview is not None:
            self._renderer_failed = False
            if not self._compatibility_ui:
                self._set_viewport_controls_available(True)
            self.host.set_display_mode("overlay")
            self.host.set_viewport_display_mode("textured")
            self._gizmo_visibility_changed(self.gizmo_visible.isChecked())
            self._backdrop_changed()
            self._apply_orbit_preferences()
            self._sync_host()
            self._apply_scene_visibility()
            playback = getattr(self, "playback_controls", None)
            if playback is not None:
                playback.sync_to_host()
            stage_sync = getattr(self, "_sync_stage_to_host", None)
            if callable(stage_sync):
                stage_sync()
            sentences = []
            if self._preview.preview_file is not None and not self._host_draws_particles():
                sentences.append("This viewport build draws no particles yet; the anchor shows where the effect sits.")
            if self._preview.missing_textures:
                sentences.append(
                    f"{len(self._preview.missing_textures)} sprite texture(s) could not be read from the archives. "
                    "Soft procedural sprites are shown for those emitters."
                )
            self.status.setText(" ".join(sentences))
            self._show_caveats()
        elif str(state) == "error":
            self._renderer_failed = True
            if not self._compatibility_ui:
                self._set_viewport_controls_available(False)
            self.status.setText(str(message or "The viewport reported an error."))
