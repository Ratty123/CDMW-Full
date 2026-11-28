"""The armour picker: dress the rig, and see the whole silhouette move.

Judging a weapon against a bare body is judging the easy case. A cloak, a vest and a belt
are exactly what a stowed sword clips through, so the pieces have to be on the character
before the placement means anything.

Armour lives in the archives rather than the pinned baseline, so the list is built on a
worker alongside the clip index and a piece's geometry is read only when it is chosen.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .armour import NONE_LABEL, SLOTS, ArmourIndex, index_wearables, read_entry


class _ArmourWorker(QObject):
    done = Signal(object, object, object, str)

    def __init__(self, game_root) -> None:
        super().__init__()
        self._root = game_root
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        try:
            index, sockets, meshes = index_wearables(self._root, should_stop=lambda: self._stop)
        except Exception as error:  # noqa: BLE001 - report, never take the window down
            self.done.emit(None, None, None, str(error))
            return
        if self._stop:
            self.done.emit(None, None, None, "")
            return
        self.done.emit(index, sockets, meshes, "")


class ArmourPickerMixin:
    """Per-slot armour selection. Mixed into `PlacementStudioWindow`."""

    def _init_armour_state(self) -> None:
        """What the loaders fill before the Armour tab is ever opened: the index, the archive
        read, and the status line they report to."""

        self._armour_index = ArmourIndex()
        self._armour_thread = None
        self._armour_worker = None
        self._archive_load = None
        self._archive_load_timer = None
        #: slot -> its dropdown; empty until the tab is built.
        self._armour_boxes: dict = {}
        self._weapon_socket_entries: dict = {}
        self._weapon_mesh_entries: dict = {}
        self._armour_status = QLabel("Indexing armour…")
        self._armour_status.setObjectName("HintLabel")
        self._armour_status.setWordWrap(True)

    def _build_armour_tab(self) -> QWidget:
        from . import ui_kit as kit
        from .layout_util import let_header_shrink

        page = kit.InspectorPage()
        grid_holder = QWidget()
        grid = QGridLayout(grid_holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        for index, (slot, label) in enumerate(SLOTS):
            box = QComboBox()
            box.addItem(NONE_LABEL, "")
            box.setEnabled(False)
            box.currentIndexChanged.connect(self._on_armour_changed)
            row = index // 2
            col = (index % 2) * 2
            grid.addWidget(kit.caption(label), row, col)
            grid.addWidget(box, row, col + 1)
            self._armour_boxes[slot] = box
        let_header_shrink(combos=tuple(self._armour_boxes.values()))
        page.add(kit.Section("Worn", grid_holder))
        self._fill_armour_boxes()
        clear = QPushButton("Undress")
        clear.setToolTip("Clear every slot back to the bare body")
        clear.clicked.connect(self._clear_armour)
        footer = QWidget()
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._armour_status, 1)
        layout.addWidget(clear)
        page.set_footer(footer)
        # The index starts once the window is built (`PlacementStudioWindow.__init__`). Started
        # here, it ran Python beside the rest of construction, and building the window took
        # about twice as long while the two queued for the GIL.
        return page

    # ── indexing ────────────────────────────────────────────────────

    def _start_armour_index(self) -> None:
        from pathlib import Path

        from .corpus import game_root

        root = game_root()
        if not Path(root).is_dir():
            self._armour_status.setText("No game install — armour unavailable")
            return
        from .background import LatestTask
        self._armour_task = LatestTask(self)
        self._armour_task.ready.connect(self._armour_result)
        source = getattr(self, "_resident_source", None)
        self._armour_task.submit(lambda cancelled, _progress: index_wearables(
            root, should_stop=cancelled, **({"resident_source": source} if source is not None else {})))
        sync = getattr(self, "_sync_loading_state", None)
        if callable(sync):
            sync()

    def _armour_result(self, result, error):
        should_defer = getattr(self, "_should_defer_ui_work", None)
        if callable(should_defer) and should_defer():
            self._pending_armour_result = (result, error)
            sync = getattr(self, "_sync_loading_state", None)
            if callable(sync):
                sync()
            return
        index, sockets, meshes = result if result is not None else (None, None, None)
        self._on_armour_index_ready(index, sockets, meshes, error)
        sync = getattr(self, "_sync_loading_state", None)
        if callable(sync):
            sync()

    def _on_armour_index_ready(self, index, sockets, meshes, error: str) -> None:
        if index is None:
            self._armour_status.setText(error or "Armour indexing cancelled")
            return
        self._armour_index = index
        self._weapon_socket_entries = dict(sockets or {})
        self._weapon_mesh_entries = dict(meshes or {})
        self._weapon_mesh_cache.clear()
        self._populate_armour()
        # The bare body lives in the packages, not in the pinned baseline, so until the index
        # lands the figure is standing there in the fallback coat. Rebuild now that the real
        # anatomy is reachable.
        self._invalidate_skinned()
        self._refresh_meshes()
        self._start_archive_content_load()

    def _populate_armour(self) -> None:
        model = self._session.model if self._session is not None else ""
        total = sum(len(self._armour_index.pieces(model, slot)) for slot, _label in SLOTS)
        self._fill_armour_boxes()
        self._armour_status.setText(
            f"{total} piece(s) for {model or 'this model'} — pick a slot to dress the rig"
        )

    def _fill_armour_boxes(self) -> None:
        """List each slot's pieces; nothing to do while the tab is not built."""

        from .layout_util import fit_popup

        model = self._session.model if self._session is not None else ""
        choice = getattr(self, "_armour_choice", {})
        for slot, box in self._armour_boxes.items():
            pieces = self._armour_index.pieces(model, slot)
            box.blockSignals(True)
            box.clear()
            box.addItem(NONE_LABEL, "")
            for piece in pieces:
                box.addItem(piece.name, piece.path)
            wanted = choice.get(slot, "")
            if wanted:
                restored = box.findData(wanted)
                if restored >= 0:
                    box.setCurrentIndex(restored)
            fit_popup(box)
            box.setEnabled(bool(pieces))
            box.blockSignals(False)

    # ── selection ───────────────────────────────────────────────────

    def _on_armour_changed(self) -> None:
        chosen = {
            slot: (box.currentData() or "")
            for slot, box in self._armour_boxes.items()
        }
        self._armour_choice = {slot: path for slot, path in chosen.items() if path}
        # Loading a piece reads the archives, which is slow enough to be worth saying.
        self._armour_status.setText(
            f"{len(self._armour_choice)} piece(s) worn — loading…"
            if self._armour_choice else "Bare body"
        )
        self.statusBar().showMessage("Loading armour…")
        self._invalidate_skinned()
        if self._armour_choice:
            self._ensure_meshes_visible()
        self._refresh_meshes()
        if getattr(self, '_background_loading', False):
            if not self._armour_choice and getattr(self, "_mesh_requested", None) is None:
                self.statusBar().showMessage("Bare body")
            return  # Completion publishes the bound count without reading on the UI.
        worn = len(self._skinned_body())
        self._armour_status.setText(f"{len(self._armour_choice)} piece(s) worn, {worn} skinned")
        self.statusBar().showMessage(f"Armour: {worn} mesh(es) bound to the rig")

    def _clear_armour(self) -> None:
        for box in self._armour_boxes.values():
            box.blockSignals(True)
            box.setCurrentIndex(0)
            box.blockSignals(False)
        self._on_armour_changed()

    # ── archive content, a few files per event-loop turn ─────────────
    #
    # Weapons and charts are read straight out of the packages, one decompression per file.
    # Called inline — which is where they were, in the index-ready slot — the two loops cost
    # 5.9 and 2.3 seconds on the UI thread, and that eight-second block *was* the studio
    # "freezing on open": nothing painted and nothing answered the mouse until both finished.
    # Stepping them from a zero-interval timer costs the same total time and none of the
    # freeze, exactly as `rig_files.scan_rig_files` does for the rig walk.

    #: Files read between yields. One read is a few milliseconds, so this is a frame's worth.
    _ARCHIVE_LOAD_SLICE = 4

    #: The same, for payloads already in hand: no seek, no inflate, just a parse. Kept well
    #: under the ~39 socket files a character has, so the cached read still yields several
    #: times rather than running to completion inside a single event-loop turn.
    _CACHED_LOAD_SLICE = 12

    def _start_archive_content_load(self, *, weapons: bool = True) -> None:
        from PySide6.QtCore import QTimer

        self._stop_archive_content_load()
        if getattr(self, '_background_loading', False):
            self._request_archive_content(weapons)
            return
        self._archive_load = self._iter_archive_content(weapons=weapons)
        timer = QTimer(self)
        # Zero interval, not zero work: Qt runs the rest of the event loop between timeouts.
        timer.setInterval(0)
        timer.timeout.connect(self._step_archive_content_load)
        self._archive_load_timer = timer
        timer.start()

    def _iter_archive_content(self, *, weapons: bool):
        if weapons:
            yield from self._iter_archive_weapons()
            yield from self._iter_weapon_models()
        yield from self._iter_archive_charts()

    def _iter_weapon_models(self):
        from .armour import WEAPON_PREFAB_SLOT, cached_content, store_content
        from .corpus import game_root, package_signature
        from .equipment_assets import prefab_models
        session = self._session
        if session is None:
            return
        root = game_root()
        signature = package_signature(root)
        cached = cached_content(session.model, 'weapon-prefabs', root)
        payloads, models, errors = {}, [], []
        for i, piece in enumerate(self._armour_index.pieces(session.model, WEAPON_PREFAB_SLOT)):
            try:
                data = cached[piece.path] if cached is not None and piece.path in cached else read_entry(piece.source)
                payloads[piece.path] = data
                models.extend(m for m in prefab_models(data, piece.path) if m.mesh in self._weapon_mesh_entries)
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                errors.append(f'{piece.path}: {error}')
            if i % self._ARCHIVE_LOAD_SLICE == 0:
                yield
        if signature != package_signature(root) or self._session is not session:
            self._armour_status.setText('Equipment relationships changed; refresh required')
            return
        session._equipment_models = tuple(models)
        session._equipment_model_errors = tuple(errors)
        self._populate_weapons()
        if errors:
            self._armour_status.setToolTip('\n'.join(errors))
        if payloads and not errors and cached is None:
            store_content(session.model, 'weapon-prefabs', payloads, root, signature=signature)

    def _step_archive_content_load(self) -> None:
        """Advance the read by one slice. Runs on the UI thread, briefly, many times."""

        loader = self._archive_load
        if loader is None:
            return
        try:
            next(loader)
        except StopIteration:
            self._stop_archive_content_load()
        except Exception as error:  # noqa: BLE001 - a bad package is not a crash
            self._stop_archive_content_load()
            self.statusBar().showMessage(f"Could not read the archives: {error}")

    def _stop_archive_content_load(self) -> None:
        """A running read must not outlive the window or the character it was reading for."""

        task = getattr(self, '_archive_task', None)
        if task is not None:
            task.cancel()
        timer = getattr(self, "_archive_load_timer", None)
        self._archive_load_timer = None
        self._archive_load = None
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def _iter_archive_weapons(self):
        """Feed every weapon socket file into the resolver, so all of them are selectable.

        The pinned baseline holds eight; the packages hold the rest. A weapon needs its
        `.sockets.xml`, not just its `.pac` — without one it can be drawn but not placed,
        which is the opposite of what this tool is for.
        """

        from .armour import cached_content, store_content
        from .corpus import game_root, package_signature

        session = self._session
        if session is None or not self._weapon_socket_entries:
            return
        root = game_root()
        model = session.model
        added = 0
        since_yield = 0

        cached = cached_content(model, "sockets", root)
        if cached is not None:
            for path, data in cached.items():
                try:
                    session.add_socket_file(path, data)
                    edits = getattr(self, '_edits', None)
                    if edits is not None:
                        edits.add_base_files({path:data})
                    added += 1
                except Exception:  # noqa: BLE001 - as below, a bad file is skipped
                    continue
                since_yield += 1
                if since_yield >= self._CACHED_LOAD_SLICE:
                    since_yield = 0
                    yield
            if added:
                self._populate_weapons()
            return

        signature = package_signature(root)
        extracted: dict = {}
        failed = False
        for path, entry in self._weapon_socket_entries.items():
            if f"/{model}/" not in path or path in self._baseline:
                continue
            try:
                data = read_entry(entry)
                session.add_socket_file(path, data)
                edits = getattr(self, '_edits', None)
                if edits is not None:
                    edits.add_base_files({path:data})
                extracted[path] = data
                added += 1
            except Exception:  # noqa: BLE001 - a file that will not parse is simply skipped
                failed = True
                continue
            since_yield += 1
            if since_yield >= self._ARCHIVE_LOAD_SLICE:
                since_yield = 0
                yield
        # A read that lost files is fine to show and wrong to keep: cached, the gap would
        # be served on every later launch with nothing left to retry it.
        if extracted and not failed and package_signature(root) == signature:
            store_content(model, "sockets", extracted, root, signature=signature)
        if added:
            # Repopulating mid-read would reset the weapon box under the user's cursor on
            # every slice, so the list is rebuilt once, when all of them are in.
            self._populate_weapons()
            self.statusBar().showMessage(
                f"{added} more weapon(s) available from the archives"
            )

    def _iter_archive_charts(self):
        """Give the edit session this character's action charts, and those it plays from.

        Damiane's draws and sheathes are played by Kliff's charts (`armour.chart_models`), so
        her session reads his too, each character's set under its own cache.

        The pinned baseline holds Kliff's four. Damian was therefore shown Kliff's — the raw
        chart text belonged to another character, and the socket list built from it filtered
        them out by model and came up empty. His own five are in the packages.

        Only the selected character's are loaded. Kliff has 101; reading every chart of both
        bodies to show one of them would be paid on every launch.
        """

        from .armour import chart_models

        session = self._session
        if session is None:
            return
        for owner in chart_models(session.model):
            yield from self._iter_archive_charts_of(owner)

    def _iter_archive_charts_of(self, owner: str):
        """One character's charts, from its cache or the archives, into the edit session."""

        from .armour import CHART_SLOT, cached_content, read_armour, store_content
        from .corpus import game_root, package_signature

        session = self._session
        index = getattr(self, "_armour_index", None)
        if session is None or self._edits is None or index is None:
            return
        root = game_root()

        # 33 MB inflated out of 101 separate archive entries, or one 3.6 MiB blob.
        #
        # What gets read is decided by the pinned baseline alone, never by what the edit
        # session already holds. Both were skip conditions before, and `_edits.paths` grows
        # as the session runs — so a character switch made after an edit would have read a
        # subset and stored that subset as if it were the character's whole chart set.
        # `add_base_files` ignores paths it already has, so handing it everything is both
        # cheaper to reason about and idempotent.
        cached = cached_content(owner, "charts", root)
        if cached is not None:
            # Three separate turns on purpose. Inflating the blob is ~0.14s and the animation
            # refresh that follows is ~0.5s; run back to back after the socket files they add
            # up to a single ~0.9s block, which is a visible hitch in the viewport however
            # little archive work is left behind it.
            yield
            added = self._edits.add_base_files(cached) if cached else 0
            if added:
                yield
                self._refresh_animation()
            return

        signature = package_signature(root)
        wanted = {}
        failed = False
        since_yield = 0
        for piece in index.pieces(owner, CHART_SLOT):
            if piece.path in self._baseline:
                continue
            try:
                wanted[piece.path] = read_armour(piece, index)
            except Exception:  # noqa: BLE001 - a chart that will not read is simply skipped
                failed = True
                continue
            since_yield += 1
            if since_yield >= self._ARCHIVE_LOAD_SLICE:
                since_yield = 0
                yield
        if wanted and not failed and package_signature(root) == signature:
            store_content(owner, "charts", wanted, root, signature=signature)
        if wanted and self._edits.add_base_files(wanted):
            self._refresh_animation()


    def _stop_armour_index(self) -> None:
        self._stop_archive_content_load()
        self._pending_armour_result = None
        task = getattr(self, '_armour_task', None)
        if task is not None:
            task.shutdown()
        sync = getattr(self, "_sync_loading_state", None)
        if callable(sync):
            sync()
        if self._armour_worker is not None:
            self._armour_worker.stop()
        if self._armour_thread is not None:
            from .background import schedule_release
            thread = self._armour_thread
            thread.setParent(None)
            schedule_release(thread, self._armour_worker)
            thread.requestInterruption()
            thread.quit()
            self._armour_thread = None
            self._armour_worker = None
