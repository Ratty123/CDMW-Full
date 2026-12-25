"""Keep the item being made in Recent items, and open one of them again."""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal

from cdmw.domain.new_item.spec import ModelSource
from cdmw.services.new_item_recent import RecentItem, forget_recent_item, recent_items, write_recent_item
from cdmw.ui.new_item.continue_launch import ItemPackageLaunch
from cdmw.ui.new_item.draft_file import DraftFileError, decode_draft, encode_draft
from cdmw.ui.new_item.model_import import ModelPlacement

#: How long after the last change the item is written.
SAVE_DELAY_MS = 2000
#: What importing a model clears, and an item opened again wants back.
_LOOK_FIELDS = ("glow_parts", "glow_color", "glow_intensity", "glow_animation", "glow_rgb", "translucency",
                "shader_controls", "surface_settings", "texture_overrides", "material_route", "keep_template_physics",
                "body_visibility")


def _numbers(placement: ModelPlacement) -> list[list[float]]:
    return [list(placement.offset), list(placement.rotation), list(placement.scale)]


def _placement(values: object) -> ModelPlacement:
    offset, rotation, scale = ((float(x), float(y), float(z)) for x, y, z in values)
    return ModelPlacement(offset, rotation, scale)


class RecentItemsKeeper(QObject):
    """Writes the draft shortly after each change, and hands kept items back.

    An item is kept from its first setting of the user's own until twenty newer ones
    replace it. Choosing another template starts another item, so an item left by a
    wrong click can be opened again as well.
    """

    changed = Signal(object)
    failed = Signal(str)

    def __init__(self, controller, parent=None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._item_id = ""
        self._models: tuple[Mapping[str, object], ...] = ()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SAVE_DELAY_MS)
        self._timer.timeout.connect(self._save)
        self._writer = controller.create_lookup_lane()
        self._reader = controller.create_lookup_lane()
        self._writer.completed.connect(lambda _key, items: self.changed.emit(items))
        self._writer.failed.connect(lambda _key, message: self.failed.emit(message))
        self._reader.completed.connect(lambda _key, items: self.changed.emit(items))
        self._reader.failed.connect(lambda _key, message: self.failed.emit(message))
        controller.plan_invalidated.connect(self._timer.start)
        controller.template_changed.connect(self._template_changed)

    def refresh(self) -> None:
        root = self._controller.saved_work_root
        if root is not None:
            self._reader.request("read", lambda _stop: recent_items(root))

    def forget(self, item_id: str) -> None:
        root = self._controller.saved_work_root
        if root is None:
            return
        if item_id == self._item_id:
            self._item_id = ""

        def remove(_stop):
            forget_recent_item(root, item_id)
            return recent_items(root)
        self._reader.request("remove", remove)

    def _template_changed(self, _key: object) -> None:
        self._item_id, self._models = "", ()

    def _current(self) -> RecentItem | None:
        controller = self._controller
        draft = controller.draft
        if controller.saved_work_root is None or draft.template_key is None or not controller.has_item_work:
            return None
        self._item_id = self._item_id or uuid4().hex
        template = controller.snapshot.item_display_names().get(int(draft.template_key)) or controller.template_name()
        title = str(draft.display_names.get("eng") or draft.internal_name or template)
        return RecentItem(self._item_id, title, int(draft.template_key), template, time.time(),
                          encode_draft(draft), self._model_records())

    def _model_records(self) -> tuple[Mapping[str, object], ...]:
        controller = self._controller
        active = controller.current_variant_identity()
        found = {active: (controller.model_import, controller.model_placement)}
        for identity, state in controller._variant_states.items():
            if identity != active:
                found[identity] = (state.source, state.placement)
        records = tuple({
            "binding": list(identity) if identity else [], "path": str(source.chosen_path),
            "bake": _numbers(source.bake), "placement": _numbers(placement),
            "applied": source.applied == (source.bake, placement),
        } for identity, (source, placement) in found.items() if source is not None)
        # Opened again and not imported yet: the files are still the ones to import.
        return records or self._models

    def _save(self) -> None:
        try:
            item = self._current()
        except DraftFileError as exc:
            self.failed.emit(str(exc))
            return
        if item is not None:
            root = self._controller.saved_work_root

            def write(_stop):
                write_recent_item(root, item)
                return recent_items(root)
            self._writer.request("write", write)

    def flush(self) -> None:
        """Write a change the timer still holds; CDMW is closing."""

        if not self._timer.isActive():
            return
        self._timer.stop()
        try:
            item = self._current()
            if item is not None:
                write_recent_item(self._controller.saved_work_root, item)
        except (DraftFileError, OSError) as exc:
            self.failed.emit(str(exc))

    # ------------------------------------------------------------------ opening one again

    def launch(self, item: RecentItem) -> ItemPackageLaunch:
        draft = decode_draft(item.draft_bytes)
        return ItemPackageLaunch(None, draft.independent_identity, item.title, draft, from_saved_draft=True, recent=item)

    def opened(self, launch: ItemPackageLaunch) -> None:
        """The draft of `launch` is the current one; import its models again."""

        item = launch.recent
        if item is None:
            return
        self._timer.stop()
        self._item_id, self._models = item.item_id, item.models
        controller = self._controller
        active = controller.current_variant_identity()
        waiting = [model for model in item.models if active is None or tuple(model["binding"]) in ((), tuple(active))]
        for model in item.models:
            if model not in waiting:
                controller.log_message.emit(f"Import {Path(model['path']).name} again for "
                                            f"{str(model['binding'][1]).rsplit('/', 1)[-1]}: select that component on step 3.")
        if waiting:
            self._import_again(waiting[0], replace(launch.draft))
        elif controller.draft.model_source is ModelSource.IMPORTED:
            self._without_model("This item used a model that is not kept with it. Import a model again on step 3.")

    def _import_again(self, model: Mapping[str, object], saved) -> None:
        controller, path = self._controller, Path(str(model["path"]))
        if not path.is_file():
            self._without_model(f"The model file of this item is gone: {path}. Import a model again on step 3.")
            return

        def imported(source) -> None:
            if source is None or Path(source.chosen_path) != path:
                return
            controller.model_import_changed.disconnect(imported)
            QTimer.singleShot(0, self, lambda: self._place_again(source, model, saved))
        controller.model_import_changed.connect(imported)
        if not controller.start_model_import(path):
            controller.model_import_changed.disconnect(imported)

    def _without_model(self, message: str) -> None:
        """Back to the template's model: the look settings name parts of the model that is missing."""

        models = self._models
        self._controller.discard_model()
        self._timer.stop()
        self._models = models
        self._controller.status_message.emit(message, True)

    def _place_again(self, source, model: Mapping[str, object], saved) -> None:
        controller = self._controller
        if controller.model_import is not source:
            return
        for name in _LOOK_FIELDS:
            setattr(controller.draft, name, getattr(saved, name))
        source.set_bake(_placement(model["bake"]))
        controller.model_import_changed.emit(source)
        controller.set_model_placement(_placement(model["placement"]))
        if model["applied"]:
            controller.start_model_apply()


__all__ = ["RecentItemsKeeper", "SAVE_DELAY_MS"]
