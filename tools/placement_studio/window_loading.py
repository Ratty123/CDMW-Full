"""Bounded background preparation and UI-thread publication for the Studio."""
from __future__ import annotations

from collections import OrderedDict

from .background import LatestTask
from .loading import MeshRequest, prepare_meshes


class StudioLoadingMixin:
    def _init_loading(self, enabled):
        self._background_loading = enabled
        self._model_task = LatestTask(self)
        self._model_task.setObjectName('model_preparation')
        self._model_task.ready.connect(self._model_prepared)
        self._mesh_task = LatestTask(self)
        self._mesh_task.setObjectName('mesh_preparation')
        self._mesh_task.ready.connect(self._meshes_prepared)
        self._clipping_task = LatestTask(self)
        self._clipping_task.setObjectName('clipping_check')
        self._clipping_task.ready.connect(self._clipping_ready)
        self._mesh_requested = None
        self._mesh_ready = None
        self._mesh_body_ready = None
        self._model_loading = False
        self._mesh_part_cache = OrderedDict()
        self._mesh_cache_context = ()
        self._pending_model_result = None
        self._pending_armour_result = None
        self._pending_archive_result = None
        self._pending_mesh_result = None
        self._pending_catalog_result = None
        self._flush_pending_scheduled = False
        self._loading_emitted = False

    def is_loading(self) -> bool:
        for attr in ("_model_task", "_mesh_task", "_armour_task", "_archive_task", "_catalog_task", "_combat_task"):
            task = getattr(self, attr, None)
            if task is not None and getattr(task, "busy", False):
                return True
        return False

    def _sync_loading_state(self) -> None:
        busy = self.is_loading()
        if busy != getattr(self, "_loading_emitted", False):
            self._loading_emitted = busy
            signal = getattr(self, "loading_changed", None)
            if signal is not None:
                signal.emit(busy)

    def _should_defer_ui_work(self) -> bool:
        if getattr(self, "_pending_chart_play", None) is not None:
            return False
        top = self.window() if hasattr(self, "window") else None
        return bool(top is not None and top is not self and top.isVisible() and not self.isVisible())

    def _schedule_pending_ui_flush(self) -> None:
        if self._flush_pending_scheduled or self._should_defer_ui_work():
            return
        if not any(
            getattr(self, slot, None) is not None
            for slot in (
                "_pending_model_result",
                "_pending_armour_result",
                "_pending_archive_result",
                "_pending_mesh_result",
                "_pending_catalog_result",
            )
        ):
            return
        from PySide6.QtCore import QTimer

        self._flush_pending_scheduled = True
        QTimer.singleShot(0, self, self._flush_next_pending_ui_update)

    def _flush_next_pending_ui_update(self) -> None:
        self._flush_pending_scheduled = False
        if self._should_defer_ui_work():
            return
        if self._pending_model_result is not None:
            result, error = self._pending_model_result
            self._pending_model_result = None
            self._model_prepared(result, error)
        elif self._pending_armour_result is not None:
            result, error = self._pending_armour_result
            self._pending_armour_result = None
            self._armour_result(result, error)
        elif self._pending_archive_result is not None:
            value, error = self._pending_archive_result
            self._pending_archive_result = None
            self._archive_prepared(value, error)
        elif self._pending_mesh_result is not None:
            value, error = self._pending_mesh_result
            self._pending_mesh_result = None
            self._meshes_prepared(value, error)
        elif getattr(self, "_pending_catalog_result", None) is not None:
            result, error = self._pending_catalog_result
            self._pending_catalog_result = None
            self._catalog_ready(result, error)
        self._schedule_pending_ui_flush()

    def _request_model(self, model=None):
        from .editing import EditSession, session_from_baseline
        from .session import PlacementSession

        self._pending_model_result = None
        self._pending_archive_result = None
        self._pending_mesh_result = None
        self._stop_archive_content_load()
        self._mesh_task.cancel()
        self._mesh_requested = None
        self._model_loading = True
        baseline, needs_edits = self._baseline, self._edits is None
        snapshot = self._edits.capture() if self._edits is not None else None
        self._model_edit_request = self._edits, snapshot, model
        resident_source = self._resident_source
        self._weapon_box.setEnabled(False)
        self.statusBar().showMessage("Loading...")

        def work(cancelled, progress):
            models = PlacementSession.available_models(baseline) if model is None else ()
            selected = model or next(iter(models), "")
            if cancelled():
                return None
            prepared_baseline = baseline
            if selected and resident_source is not None:
                from .loading import prepare_model_baseline
                prepared_baseline = prepare_model_baseline(baseline, selected, resident_source, cancelled)
            session = PlacementSession.from_baseline(prepared_baseline, selected) if selected else None
            if cancelled():
                return None
            if session is not None and snapshot is not None:
                session = session.with_edited_files(EditSession.from_snapshot(snapshot).current_files())
            if cancelled():
                return None
            edits = session_from_baseline(prepared_baseline) if needs_edits else None
            return models, session, edits, prepared_baseline

        self._model_task.submit(work)
        self._sync_loading_state()

    def _model_prepared(self, result, error):
        from .session import KNOWN_MODELS

        if self._should_defer_ui_work():
            self._pending_model_result = (result, error)
            self._sync_loading_state()
            return
        self._model_loading = False
        self._weapon_box.setEnabled(True)
        if error or result is None:
            self.statusBar().showMessage(error)
            self._sync_loading_state()
            return
        owner, snapshot, requested_model = self._model_edit_request
        if self._edits is not owner or (owner is not None and owner.capture() != snapshot):
            # Keep history (including redo) authoritative. Replay a fresh immutable capture
            # off Qt if an edit landed while the character was being prepared.
            self._request_model(requested_model)
            return
        models, session, edits, baseline = result
        if models:
            self._model_box.blockSignals(True)
            self._model_box.clear()
            for model in models:
                self._model_box.addItem(KNOWN_MODELS.get(model, model), model)
            self._model_box.blockSignals(False)
        if session is None:
            self.statusBar().clearMessage()
            self._sync_loading_state()
            return
        if self._session is not None and self._session.model != session.model:
            self._armour_choice = {}
            stop_carry = getattr(self, "_stop_carry_index", None)
            if callable(stop_carry):
                stop_carry(reset_button=True)
            self._carry_index = None
            self._carry_filter_zone = ""
            stop_swap = getattr(self, "_stop_swap", None)
            if callable(stop_swap):
                stop_swap()
        self._session = session
        self._baseline = baseline
        if edits is not None:
            self._edits = edits
        self._populate_armour()
        self._start_archive_content_load()
        self._populate_weapons(select_first=True)
        pending = getattr(self, "_pending_chart_play", None)
        if pending is not None:
            self._pending_chart_play = None
            clip, rate = pending
            self._skip_combat_follow_once = True
            self._on_speed_move_preview(clip, rate)
        pending_blender = getattr(self, "_pending_blender_hub_animation", None)
        if pending_blender is not None:
            self._pending_blender_hub_animation = None
            apply_blender = getattr(self, "apply_blender_hub_animation", None)
            if callable(apply_blender):
                apply_blender(**pending_blender)
        self._sync_loading_state()

    def _ensure_meshes_prepared(self):
        """Keep the last scene while a captured selection is being read and decoded."""
        if getattr(self, "_foreign_rig", ""):
            return True
        if self._model_loading:
            return False
        session = self._session
        parsed = getattr(session.hierarchy, "parsed", None)
        body_paths = tuple(self._base_body_paths(session.model))
        armour_paths = tuple(sorted(self._armour_choice.values()))
        index = getattr(self, "_armour_index", None)
        body_key = (id(parsed), body_paths, armour_paths, id(index))
        weapon = session.weapon
        from .meshes import weapon_mesh_path
        weapon_path = ((getattr(weapon, "mesh_path", "") or
                        weapon_mesh_path(weapon.weapon_id, session.model)) if weapon else "")
        weapon_entries = getattr(self, "_weapon_mesh_entries", {})
        if weapon_path not in self._baseline and weapon_path not in weapon_entries:
            weapon_path = ""
        key = (id(session), body_key, weapon_path)
        if self._mesh_ready == key:
            return True
        if self._mesh_requested == key:
            return False
        self._pending_mesh_result = None
        self._mesh_requested = key
        reuse = self._mesh_body_ready == body_key
        # Worker keys include source stamps and complete rig content. A character
        # or catalogue object change must not discard reusable decoded geometry.
        context = (str(self._baseline.root),)
        if self._mesh_cache_context != context:
            self._mesh_part_cache.clear()
            self._mesh_cache_context = context

        def entry(path):
            piece = index.piece(path) if index is not None else None
            return piece.source if piece is not None else None

        # Capture archive locations now; the worker never reads a live picker or session.
        request = MeshRequest(
            self._baseline, session.model, session.hierarchy,
            tuple((path, entry(path)) for path in body_paths),
            tuple((path, entry(path)) for path in armour_paths),
            (weapon_path, weapon_entries.get(weapon_path))
                if weapon_path not in self._weapon_mesh_cache else ("", None),
            tuple(self._skinned_meshes) if reuse else None,
            self._skinned_body_count if reuse else 0,
            tuple(self._mesh_part_cache.items()),
        )
        self.statusBar().showMessage("Loading...")
        self._mesh_task.submit(lambda cancelled, progress:
                               (key, prepare_meshes(request, cancelled, progress)))
        self._sync_loading_state()
        return False

    def _meshes_prepared(self, value, error):
        if self._should_defer_ui_work():
            self._pending_mesh_result = (value, error)
            self._sync_loading_state()
            return
        if error or value is None:
            # LatestTask delivers only the current generation, including failures.
            self._mesh_requested = None
            self._playback_paint_pending = False
            self.statusBar().showMessage(error)
            self._sync_loading_state()
            return
        key, result = value
        if key != self._mesh_requested or self._model_loading:
            self._sync_loading_state()
            return
        self._mesh_requested = None
        if result is None:
            self._sync_loading_state()
            return
        self._remember_mesh_parts(result.cached_parts)
        body_changed = self._mesh_body_ready != key[1]
        self._mesh_ready = key
        self._mesh_body_ready = key[1]
        self._skinned_cache_model = self._session.model
        self._skinned_meshes = list(result.skinned)
        self._skinned_body_count = result.body_count
        skinned_faces = getattr(result, "skinned_faces", ())
        self._skinned_faces = skinned_faces if len(skinned_faces) else ()
        self._skinned_groups = getattr(result, "skinned_groups", None)
        self._body_cache_model = self._session.model
        if body_changed:
            self._body_mesh_cached = result.proxy
            self._body_problems = list(result.problems)
            self._body_coverage = result.coverage
        if result.weapon_path:
            self._weapon_mesh_cache[result.weapon_path] = result.weapon
        self._refresh_scene()
        worn = len(result.skinned)
        self._armour_status.setText(f"{len(self._armour_choice)} piece(s) worn, {worn} skinned")
        self._report_status()
        self._sync_loading_state()

    def _remember_mesh_parts(self, parts):
        """Keep a small set of decoded pieces; failed/cancelled work never publishes here."""
        for path, value in parts:
            self._mesh_part_cache[path] = value
            self._mesh_part_cache.move_to_end(path)

        def size(value):
            _, mesh, proxy = value
            arrays = getattr(mesh, 'nbytes', 0) + sum(getattr(getattr(mesh, field, None), 'nbytes', 0)
                         for field in ('rest', 'faces', 'bones', 'weights'))
            # Conservative allowance for the Python objects in an unskinned fallback.
            return arrays + (256 * (len(proxy.vertices) + len(proxy.triangles)) if proxy else 0)

        sizes = {path: size(value) for path, value in self._mesh_part_cache.items()}
        total = sum(sizes.values())
        while self._mesh_part_cache and (len(self._mesh_part_cache) > 32 or total > 64 * 1024 * 1024):
            path, _ = self._mesh_part_cache.popitem(last=False)
            total -= sizes[path]

    def _request_archive_content(self, weapons):
        from .archive_loading import ArchiveRequest, prepare_archive_content
        from .armour import CHART_SLOT, WEAPON_PREFAB_SLOT, chart_models
        from .corpus import game_root
        session, index = self._session, getattr(self, '_armour_index', None)
        if self._model_loading or session is None or index is None:
            return
        self._pending_archive_result = None
        if getattr(self, '_archive_task', None) is None:
            self._archive_task = LatestTask(self)
            self._archive_task.setObjectName('archive_preparation')
            self._archive_task.ready.connect(self._archive_prepared)
        model = session.model
        paths = frozenset(self._baseline.paths())
        request = ArchiveRequest(
            game_root(), model, paths,
            tuple((path, entry) for path, entry in self._weapon_socket_entries.items()
                  if f'/{model}/' in path and path not in paths),
            tuple((piece.path, piece.source) for piece in index.pieces(model, WEAPON_PREFAB_SLOT)),
            tuple((piece.path, piece.source) for piece in index.pieces(model, CHART_SLOT)
                  if piece.path not in paths),
            frozenset(self._weapon_mesh_entries), weapons,
            tuple((owner, tuple((piece.path, piece.source)
                                for piece in index.pieces(owner, CHART_SLOT)
                                if piece.path not in paths))
                  for owner in chart_models(model)[1:]),
        )
        self._archive_task.submit(lambda cancelled, progress:
                                 (session, request, prepare_archive_content(request, cancelled, progress)))
        self._sync_loading_state()

    def _archive_prepared(self, value, error):
        if self._should_defer_ui_work():
            self._pending_archive_result = (value, error)
            self._sync_loading_state()
            return
        if error or value is None:
            self.statusBar().showMessage(error)
            self._sync_loading_state()
            return
        session, request, result = value
        if session is not self._session or result is None or self._model_loading:
            self._sync_loading_state()
            return
        # Only in-memory registration remains on Qt, in bounded slices. Do not give the
        # worker the live resolver or edit history; edits made while loading must survive.
        from PySide6.QtCore import QTimer
        self._archive_load = self._publish_archive_content(session, request, result)
        timer = self._archive_load_timer = QTimer(self)
        timer.timeout.connect(self._step_archive_content_load)
        timer.start(0)
        self._sync_loading_state()

    def _publish_archive_content(self, session, request, result):
        errors = list(result.errors)
        known = set(self._edits.paths) if self._edits is not None else set()
        for number, (path, data) in enumerate(result.sockets):
            try:
                if path not in known:
                    session.add_socket_file(path, data)
            except Exception as exc:
                errors.append(f'{path}: {exc}')
            if number % self._CACHED_LOAD_SLICE == 0:
                yield
        if request.weapons:
            session._equipment_models = result.models
            session._equipment_model_errors = tuple(errors)
        if self._edits is not None:
            self._edits.add_base_files(dict(result.sockets + result.charts))
        yield
        if request.weapons:
            self._populate_weapons()
        self._refresh_animation()
        if errors:
            self._armour_status.setToolTip('\n'.join(errors))

    def _stop_loading(self):
        self._pending_model_result = None
        self._pending_armour_result = None
        self._pending_archive_result = None
        self._pending_mesh_result = None
        self._pending_catalog_result = None
        self._flush_pending_scheduled = False
        for name in ("_model_task", "_mesh_task", "_chart_task", "_archive_task", "_timing_task", "_clipping_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.shutdown()
        viewport = getattr(self, "_viewport", None)
        if viewport is not None and hasattr(viewport, "stop_rendering"):
            viewport.stop_rendering()
        self._mesh_part_cache.clear()
        self._mesh_cache_context = ()
        self._sync_loading_state()
