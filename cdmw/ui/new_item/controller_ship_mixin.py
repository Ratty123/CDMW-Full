"""Create New Item's ship-part lanes: the DLC ship catalogue, the assembled preview and the build.

A ship template never goes through the equipment steps' model family (its prefab is the
dummy `cd_t9999_empty`); New ship part... builds it through `new_item_ship_parts`. The
catalogue read and the build run on the controller's worker lane (`ship_parts`); the 3D
view's mesh is built on the viewport frame's own worker. Export is a DMM mod folder only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional


class NewItemShipControllerMixin:
    """Mixed into `NewItemStudioController`; uses its snapshot, `_run` and issued keys."""

    _ship_parts: Optional[tuple] = None
    _ship_parts_snapshot: object = None

    def ship_template_key(self) -> Optional[int]:
        """The current template's key when it is a DLC ship part, else None."""

        from cdmw.services.new_item_ship_parts import is_ship_template

        key = getattr(getattr(self, "draft", None), "template_key", None)
        if self.snapshot is None or key is None:
            return None
        return int(key) if is_ship_template(self.snapshot, int(key)) else None

    def ship_parts(self) -> Optional[tuple]:
        """(`ShipPartsSource`, `ShipCatalog`) once read for the current snapshot."""

        if self._ship_parts is not None and self._ship_parts_snapshot is self.snapshot:
            return self._ship_parts
        return None

    def start_ship_catalog(
        self,
        on_done: Callable[[object], None],
        on_error: Callable[[str], None],
        *,
        force: bool = False,
        on_cancel: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Read every DLC ship part and its gimmick graph (once per snapshot)."""

        snapshot = self.snapshot
        if snapshot is None:
            on_error("Read the archives first.")
            return False
        if not force:
            ready = self.ship_parts()
            if ready is not None:
                on_done(ready)
                return True

        def task(log, stop):
            from cdmw.services.ship_parts_service import ShipPartsSource, load_ship_catalog

            source = ShipPartsSource.from_snapshot(snapshot)
            return source, load_ship_catalog(source, stop_event=stop, on_progress=log)

        def done(result):
            if snapshot is self.snapshot:
                self._ship_parts, self._ship_parts_snapshot = result, snapshot
            on_done(result)

        cancel_cb = on_cancel if on_cancel is not None else (lambda: on_error("Cancelled."))
        return self._run("ship_parts", task, done, on_error, on_cancel=cancel_cb)

    def ship_preview_source(self, part, gimmick: int = 0):
        """`(stop_event) -> ParsedMesh` of the assembled part, for the viewport's own worker."""

        ready = self.ship_parts()
        if ready is None:
            return None
        from cdmw.services.new_item_ship_parts import ship_preview_source

        return ship_preview_source(part, ready[0].read_or_none, gimmick=gimmick, has=ready[0].has)

    def ship_preview_scene(self, part, gimmick: int = 0):
        """The assembled part's sub-parts and notes (no archive reads; safe on the UI thread)."""

        ready = self.ship_parts()
        if ready is None:
            return None
        from cdmw.services.new_item_ship_parts import assembled_preview_scene

        return assembled_preview_scene(part, ready[0].has, gimmick=gimmick)

    def start_ship_mesh_for_editing(self, part, mesh: str, folder: Path, on_done: Callable[[object], None],
                                    on_error: Callable[[str], None]) -> bool:
        """Write one of the part's meshes (and its material file) to `folder` on the worker lane."""

        ready = self.ship_parts()
        if ready is None:
            on_error("Read the ship parts first.")
            return False
        read = ready[0].read_or_none

        def task(_log, _stop):
            from cdmw.services.new_item_ship_parts import write_mesh_for_editing

            return write_mesh_for_editing(part, mesh, read, Path(folder))

        return self._run("ship_parts", task, on_done, on_error)

    def start_ship_build(self, request, parent, title: str, on_done: Callable[[object], None],
                         on_error: Callable[[str], None], *, on_cancel: Optional[Callable[[], None]] = None) -> bool:
        """Plan the new ship part and write it as the DMM mod `title` under `parent`."""

        ready = self.ship_parts()
        if ready is None:
            on_error("Read the ship parts first.")
            return False
        source, catalog = ready
        reserved = tuple(self.issued_keys)
        pkg_root = getattr(self.snapshot, "package_root", None)
        game_root = Path(pkg_root) if pkg_root else None

        def task(log, stop):
            from cdmw.services.new_item_ship_parts import build_ship_clone
            from cdmw.services.ship_parts_service import export_ship_mod

            plan = build_ship_clone(source, catalog, request, reserved_keys=reserved, title=title, stop_event=stop)
            for line in plan.summary:
                log(line)
            return plan, export_ship_mod(plan, source, parent=Path(parent), title=title, game_root=game_root,
                                         on_log=log, stop_event=stop)

        def done(result):
            plan = result[0]
            for record in plan.clones.values():
                self.remember_issued_identity(int(record["item_key"]))
                for key in dict(record.get("gimmicks") or {}).values():
                    self.remember_issued_identity(int(key))
            on_done(result)

        return self._run("ship_parts", task, done, on_error, on_cancel=on_cancel, publishes_result=True)

    def start_ship_override_export(self, recipe, parent: Path, title: str, on_done: Callable[[object], None],
                                   on_error: Callable[[str], None], *,
                                   earlier_clones: Optional[dict] = None,
                                   author: str = "", version: str = "1.0",
                                   description: str = "",
                                   on_cancel: Optional[Callable[[], None]] = None) -> bool:
        """Plan and write ship-part overrides (`ShipRecipe`) as a DMM mod on the worker lane."""

        ready = self.ship_parts()
        if ready is None:
            on_error("Read the ship parts first.")
            return False
        source, catalog = ready
        clones = dict(earlier_clones or {})
        reserved = tuple(self.issued_keys)
        pkg_root = getattr(self.snapshot, "package_root", None)
        game_root = Path(pkg_root) if pkg_root else None

        def task(log, stop):
            from cdmw.services.ship_parts_service import export_ship_mod, plan_ship_mod

            log(f"Ship Parts (experimental): writing {title}")
            built = plan_ship_mod(source, catalog, recipe, reserved_keys=reserved,
                                  earlier_clones=clones, stop_event=stop)
            for line in built.summary:
                log(line)
            return built, export_ship_mod(built, source, parent=Path(parent), title=title,
                                           author=author, version=version, description=description,
                                           game_root=game_root, on_log=log, stop_event=stop)

        def done(result):
            built = result[0]
            for record in dict(getattr(built, "clones", None) or {}).values():
                if record.get("item_key") is not None:
                    self.remember_issued_identity(int(record["item_key"]))
                for key in dict(record.get("gimmicks") or {}).values():
                    self.remember_issued_identity(int(key))
            on_done(result)

        return self._run("ship_parts", task, done, on_error, on_cancel=on_cancel, publishes_result=True)

    def refuse_ship_package(self) -> bool:
        """True (and says why) when the current template is a ship part, which never becomes a `.cdmw`."""

        if self.ship_template_key() is None:
            return False
        from cdmw.domain.ship_parts.delivery import CDMW_PACKAGE_REFUSAL

        self.status_message.emit(CDMW_PACKAGE_REFUSAL, True)
        return True
