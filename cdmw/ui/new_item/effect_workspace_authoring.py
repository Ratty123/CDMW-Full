"""Library preferences and recipe inspector integration for the resident workspace."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
from dataclasses import replace

from PySide6.QtCore import QSize, QTimer
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import QLabel, QToolButton

from cdmw.domain.new_item.effect_authoring import EffectLook
from cdmw.ui.new_item.effect_recipe_panel import EffectRecipePanel, EffectUserLibrary
from cdmw.ui.new_item.state import EffectWorkspaceState


class EffectWorkspaceAuthoringMixin:
    def _build_library_tools(self, layout):
        from cdmw.ui.wrapping_layout import WrappingLayout
        self.user_library = EffectUserLibrary(getattr(self._controller, 'effect_cache_path', None))
        self.recipe_panel = None
        self._thumbnail_request = None
        self._thumbnail_generation = None
        self._thumbnail_icon_cache = OrderedDict()
        self._loaded_thumbnail_keys = {}
        row = WrappingLayout()
        row.setSpacing(4)
        self.library_tools = row
        self.favourite = QToolButton()
        self.favourite.setText('☆')
        self.favourite.setCheckable(True)
        self.favourite.setToolTip('Add or remove the selected effect from favourites')
        self.favourite.clicked.connect(self._toggle_favourite)
        row.addWidget(self.favourite)
        self.favourites_only = QToolButton()
        self.favourites_only.setText('Favourites')
        self.family_only = QToolButton()
        self.family_only.setText('Variants')
        self.family_only.setToolTip('Show effects from the same named family as the selected effect')
        for button in (self.favourites_only, self.family_only):
            button.setCheckable(True)
            button.clicked.connect(self._refresh_library)
            row.addWidget(button)
        self.thumbnail = QToolButton()
        self.thumbnail.setText('Capture thumbnail')
        self.thumbnail.setToolTip('Use the current preview frame as this effect’s library thumbnail')
        self.thumbnail.setEnabled(False)
        self.thumbnail.clicked.connect(self._capture_thumbnail)
        row.addWidget(self.thumbnail)
        self.large_thumbnails = QToolButton()
        self.large_thumbnails.setText('Large thumbnails')
        self.large_thumbnails.setCheckable(True)
        self.large_thumbnails.toggled.connect(self._thumbnail_size_changed)
        row.addWidget(self.large_thumbnails)
        layout.addLayout(row)
        for button in (self.favourite, self.favourites_only, self.family_only,
                       self.thumbnail, self.large_thumbnails):
            button.setProperty('effectChip', True)
        self.thumbnail_status = QLabel()
        self.thumbnail_status.setWordWrap(True)
        self.thumbnail_status.hide()
        layout.addWidget(self.thumbnail_status)
        self._thumbnail_timer = QTimer(self)
        self._thumbnail_timer.setSingleShot(True)
        self._thumbnail_timer.setInterval(80)
        self._thumbnail_timer.timeout.connect(self._load_visible_thumbnails)
        self.library_view.verticalScrollBar().valueChanged.connect(lambda _: self._thumbnail_timer.start())

    def _thumbnail_size_changed(self, large):
        self.library_view.setIconSize(QSize(48,48) if large else QSize(20,20))
        self.library_view.verticalHeader().setDefaultSectionSize(56 if large else 24)
        self._thumbnail_timer.start()

    def _apply_thumbnail_from_path(self, stem, path, *, refresh_cache: bool = False):
        if not stem or not path:
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        thumb_size = 48 if self.large_thumbnails.isChecked() else 20
        cache_key = (str(path), int(stat.st_mtime_ns), int(stat.st_size), thumb_size)
        if (
            not refresh_cache
            and self._loaded_thumbnail_keys.get(stem) == cache_key
            and stem in self.library_model._thumbnails
        ):
            return True
        icon = None if refresh_cache else self._thumbnail_icon_cache.get(cache_key)
        if icon is None:
            image = QImage(str(path))
            if image.isNull():
                return False
            icon = QIcon(QPixmap.fromImage(image))
            self._thumbnail_icon_cache[cache_key] = icon
            self._thumbnail_icon_cache.move_to_end(cache_key)
            while len(self._thumbnail_icon_cache) > 512:
                self._thumbnail_icon_cache.popitem(last=False)
        else:
            self._thumbnail_icon_cache.move_to_end(cache_key)
        self.library_model.set_thumbnail(stem, icon)
        self._loaded_thumbnail_keys[stem] = cache_key
        return True

    def _load_visible_thumbnails(self):
        if self._library_closed or not self.isVisible():
            return
        first = max(0, self.library_view.rowAt(0))
        last = self.library_view.rowAt(self.library_view.viewport().height() - 1)
        last = self.library_model.rowCount() - 1 if last < 0 else last
        for index in range(first, min(last + 1, first + 40)):
            row = self.library_model.row(index)
            self._apply_thumbnail_from_path(row.stem, self._thumbnail_path(row.stem))

    @staticmethod
    def _effect_family(stem):
        # The catalogue's double underscore separates an authored family from
        # its named variants (e.g. smoke, fire and sparks), not just a number.
        family, separator, _variant = stem.casefold().partition('__')
        if family and separator:
            return family
        # Consume variant suffixes once from the right; ambiguous regex repetitions
        # can stall the UI on catalogue names that almost match the suffix grammar.
        text = stem.casefold()
        stop = len(text) - int(text.endswith('\n'))
        end = stop
        while end:
            start = end
            letter = 'a' <= text[start - 1] <= 'z'
            if letter:
                start -= 1
                if start >= 2 and text[start - 2:start] == '__':
                    end = start - 2
                    continue
            digit_end = start
            while start and text[start - 1].isdecimal():
                start -= 1
            if start == digit_end:
                break
            # '__1a' leaves one underscore, but '__12a' can be '__1' + '2a'.
            if (not letter or digit_end - start > 1) and start >= 2 and text[start - 2:start] == '__':
                start -= 2
            elif start and text[start - 1] in '_-':
                start -= 1
            end = start
        return text[:end] + text[stop:]

    def _sync_library_tools(self, stem):
        self.favourite.setText('★' if stem in self.user_library.favourites else '☆')
        self.favourite.setChecked(stem in self.user_library.favourites)
        self.favourite.setEnabled(bool(stem))
        self.family_only.setEnabled(bool(stem))
        # Only read the small selected thumbnail, never thousands of images while indexing.
        self._apply_thumbnail_from_path(stem, self._thumbnail_path(stem))

    def _toggle_favourite(self):
        stem = self._staged.stem
        if not stem:
            return
        if stem in self.user_library.favourites:
            self.user_library.favourites.remove(stem)
        else:
            self.user_library.favourites.add(stem)
        self.user_library.save()
        self._sync_library_tools(stem)
        self._refresh_library()

    def _thumbnail_path(self, stem):
        if not stem or self.user_library.path is None:
            return None
        return self.user_library.path / ('thumb_' + hashlib.sha256(stem.encode()).hexdigest()[:24] + '.png')

    def _capture_thumbnail(self):
        if not self.thumbnail.isEnabled() or self._thumbnail_request is not None:
            return
        placement = self.placement
        path = self._thumbnail_path(self._staged.stem)
        capture = getattr(getattr(placement, 'host', None), 'capture_replacement_icon', None)
        if path is None or not callable(capture):
            return
        self._thumbnail_request = (self._staged.stem, str(path))
        self.thumbnail.setEnabled(False)
        self.thumbnail_status.setText('Capturing thumbnail…')
        self.thumbnail_status.show()
        if not capture(path, width=128, height=128):
            self._thumbnail_request = None
            self.thumbnail_status.setText('Thumbnail capture failed: the viewport rejected the request.')
            self._refresh_thumbnail_action()

    def _thumbnail_ready(self, payload):
        if self._library_closed or not isinstance(payload, dict) or self._thumbnail_request is None:
            return
        stem, path = self._thumbnail_request
        if str(payload.get('requested_output_path') or payload.get('output_path') or '') != path:
            return
        self._thumbnail_request = None
        from pathlib import Path

        # Decode fresh pixels; filename-based QIcon caching can retain the old
        # thumbnail when a new capture replaces the same PNG.
        captured = payload.get('status') == 'captured'
        loaded = self._apply_thumbnail_from_path(stem, Path(path), refresh_cache=True) if captured else False
        if loaded:
            if stem == self._staged.stem:
                self.large_thumbnails.setChecked(True)
                self.thumbnail_status.setText('Thumbnail saved.')
        elif stem == self._staged.stem:
            message = str(payload.get('message') or self.tr('The viewport returned no image.'))
            self.thumbnail_status.setText(self.tr('Thumbnail capture failed: {message}').format(message=message))
        self.thumbnail_status.setVisible(stem == self._staged.stem)
        self._refresh_thumbnail_action()

    def _stage_source(self, stem):
        if stem != self._staged.stem:
            self.thumbnail_status.clear()
            self.thumbnail_status.hide()
        if not stem:
            self._staged = EffectWorkspaceState.defaults()
        elif self._staged.layers is not None and self._staged.resolved_layers():
            layers = list(self._staged.resolved_layers())
            index = self._staged.active_layer
            if layers[index].stem != stem:
                layers[index] = replace(layers[index], stem=stem, look=EffectLook())
            self._staged = EffectWorkspaceState.from_layers(tuple(layers), index)
        else:
            self._staged = self._committed if stem == self._committed.stem else EffectWorkspaceState.defaults(stem)
        if stem and self._placement_position is not None:
            self._staged = replace(self._staged, offset=self._placement_position)
        if self.recipe_panel is not None:
            self.recipe_panel.set_preview(None)

    def _attach_authoring(self):
        placement = self.placement
        inspector = getattr(placement, 'inspector_widget', None)
        if inspector is None:
            return
        self.recipe_panel = EffectRecipePanel(self.user_library, inspector)
        self.recipe_panel.hide()
        tabs = self.recipe_panel.tabs
        while tabs.count():
            page, title = tabs.widget(0), tabs.tabText(0)
            tabs.removeTab(0)
            page.layout().setContentsMargins(10, 8, 10, 8)
            placement._add_inspector_tab(page, title)
        self.recipe_panel.changed.connect(self._recipe_changed)
        self.recipe_panel.preview_controls.connect(self._send_effect_controls)
        placement.effect_preview_ready.connect(self.recipe_panel.set_preview)
        # Step 5's viewport-only stage: backdrop, emitter light, Solo/Mute.
        from cdmw.ui.new_item.effect_stage import EffectStageControls

        self.stage_controls = EffectStageControls(
            lambda: getattr(self.placement, 'host', None),
        )
        placement._add_inspector_tab(self.stage_controls, "Stage")
        placement.effect_preview_ready.connect(self.stage_controls.set_preview)
        self.stage_controls.solo_changed.connect(self.recipe_panel.set_external_solo)
        toggled_signal = getattr(placement, 'spawn_guides_toggled', None)
        if toggled_signal is not None:
            toggled_signal.connect(self.stage_controls.set_spawn_guides)
        set_checked = getattr(placement, 'set_spawn_guides_checked', None)
        if callable(set_checked):
            self.stage_controls.stage_changed.connect(
                lambda stage: set_checked(stage.spawn_guides)
            )
            set_checked(self.stage_controls.stage.spawn_guides)
        placement._sync_stage_to_host = self._sync_stage_and_layer_controls
        self._syncing_backdrop = False
        backdrop_combo = getattr(placement, "backdrop_choice", None)
        if backdrop_combo is not None:
            def _guided_backdrop_selected(_idx: int) -> None:
                if self._syncing_backdrop:
                    return
                self._syncing_backdrop = True
                try:
                    self.stage_controls.reset_backdrop_to_studio()
                    placement._backdrop_changed()
                finally:
                    self._syncing_backdrop = False

            def _stage_backdrop_sync(stage) -> None:
                if self._syncing_backdrop or stage.backdrop != "studio":
                    return
                self._syncing_backdrop = True
                try:
                    placement._backdrop_changed()
                finally:
                    self._syncing_backdrop = False

            backdrop_combo.currentIndexChanged.connect(_guided_backdrop_selected)
            self.stage_controls.stage_changed.connect(_stage_backdrop_sync)
        placement.preview_presented.connect(self._thumbnail_presented)
        placement.preview_presented.connect(self._sync_presented_effect_controls)
        host = placement.host
        signal = getattr(getattr(host, 'controller', None), 'capture_completed', None)
        if signal is not None:
            signal.connect(self._thumbnail_ready)
        self.thumbnail.setEnabled(False)

    def _thumbnail_presented(self, generation):
        if generation == self.placement._package_generation:
            self._thumbnail_generation = generation
        self._refresh_thumbnail_action()

    def _refresh_thumbnail_action(self):
        ready = bool(not self._library_closed and not self._preview_dirty
                     and not self.look_timer.isActive() and self.user_library.path and self._staged.stem
                     and self.placement is not None
                     and self._thumbnail_generation == self.placement._package_generation
                     and callable(getattr(self.placement.host, 'capture_replacement_icon', None)))
        self.thumbnail.setEnabled(ready and self._thumbnail_request is None)

    def _send_effect_controls(self, controls):
        if 'solo_emitter' in controls and getattr(self, 'stage_controls', None) is not None:
            self.stage_controls.set_external_solo(int(controls['solo_emitter']))
        method = getattr(getattr(self.placement, 'host', None), 'set_effect_preview_controls', None)
        if callable(method):
            method(**controls)

    def _effect_layer_controls(self) -> dict:
        controls = {'active_layer': self._staged.active_layer}
        if self.recipe_panel is not None:
            controls['solo_layer'] = self._staged.active_layer if self.recipe_panel.solo_layer.isChecked() else -1
            if self.recipe_panel.solo_emitter.isChecked():
                controls['solo_emitter'] = self.recipe_panel._current_emitter_source_index()
            elif getattr(self, 'stage_controls', None) is not None and self.stage_controls.solo.isChecked():
                item = self.stage_controls.emitters.currentItem()
                from cdmw.ui.new_item.effect_stage import EMITTER_INDEX_ROLE
                controls['solo_emitter'] = int(item.data(EMITTER_INDEX_ROLE)) if item is not None else -1
            else:
                controls['solo_emitter'] = -1
        return controls

    def _sync_presented_effect_controls(self, generation: int) -> None:
        if self._library_closed or self.placement is None:
            return
        if generation == self.placement._package_generation:
            self._send_effect_controls(self._effect_layer_controls())

    def _sync_stage_and_layer_controls(self) -> None:
        if getattr(self, 'stage_controls', None) is not None:
            self.stage_controls.sync_to_host()
        self._send_effect_controls(self._effect_layer_controls())

    def _sync_authoring(self):
        if self.recipe_panel is not None:
            self.recipe_panel.set_state(self._staged)

    def _recipe_changed(self, state):
        if self.recipe_panel is not None and (state.stem != self._staged.stem or state.active_layer != self._staged.active_layer or state.emitter_order != self._staged.emitter_order):
            self.recipe_panel.set_preview(None)
        self._staged = state
        self._placement_position = state.offset if state.stem else self._placement_position
        self._refresh_library()
        self._sync_placement_from_state()
        self._refresh_compatibility()
        self._publish_dirty()
        self._schedule_preview()

    def _has_authored_emitters(self):
        return any(layer.look.emitters or layer.look.emitter_order is not None for layer in self._staged.resolved_layers())
