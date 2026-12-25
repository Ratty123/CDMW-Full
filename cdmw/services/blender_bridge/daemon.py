"""Headless background daemon backing Crimson Desert Blender Studio when CDMW's GUI is closed.

Launched automatically via `cdmw --bridge-daemon`, or manually in tests. Keeps all
archive reads strictly read-only, exits immediately if CDMW's GUI Hub is already
active, and stops cleanly after idle timeout with zero Qt dependency.
"""

from __future__ import annotations

import configparser
import threading
import time
from pathlib import Path
from typing import Any, Callable

from cdmw.blender_addon.cdmw_blender_bridge.core import registry

from .bodies import ArchiveBodies
from .catalog import ArchiveMeshCatalog
from .exporter import BlenderDirectExporter
from .hub import BlenderBridgeHub
from .item_names import ItemDisplayNameResolver
from .link import bridge_roots, default_workspace, pid_alive, prune_stale_bridge_links
from .preview import BlenderBridgePreviewRenderer


def _app_root_dir() -> Path:
    try:
        from cdmw.app.bootstrap_reports import bootstrap_root

        return Path(bootstrap_root())
    except Exception:  # noqa: BLE001
        return Path.cwd()


def read_saved_paths(app_root: Path | None = None) -> tuple[Path | None, Path | None]:
    """Read `(game_root, dmm_mods_root)` from `CrimsonDesertModWorkbench.cfg` without Qt."""

    cfg_path = Path(app_root or _app_root_dir()) / "CrimsonDesertModWorkbench.cfg"
    if not cfg_path.is_file():
        return None, None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(cfg_path, encoding="utf-8")
    except Exception:  # noqa: BLE001
        return None, None

    def _lookup(section: str, key: str) -> str:
        if parser.has_option(section, key):
            return str(parser.get(section, key) or "").strip()
        return ""

    raw_game = (
        _lookup("archive", "package_root")
        or _lookup("General", "archive%2Fpackage_root")
        or _lookup("General", "package_root")
    )
    raw_dmm_install = (
        _lookup("dmm", "install_folder")
        or _lookup("General", "dmm%2Finstall_folder")
    )
    game_root = Path(raw_game) if raw_game and Path(raw_game).is_dir() else None
    dmm_mods_root: Path | None = None
    if raw_dmm_install:
        try:
            from cdmw.services.dmm_send import dmm_mods_folder, find_dmm

            found = find_dmm(raw_dmm_install)
            if found is not None:
                mods = dmm_mods_folder(found)
                if mods.is_dir():
                    dmm_mods_root = mods
        except Exception:  # noqa: BLE001
            pass
    return game_root, dmm_mods_root


class SimpleArchiveIndex:
    """Minimal read-only archive index adapter for the headless bridge daemon."""

    def __init__(self, entries) -> None:
        self._entries = list(entries or ())
        self.by_path: dict[str, list[Any]] = {}
        self.by_basename: dict[str, list[Any]] = {}
        for entry in self._entries:
            norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
            if not norm:
                continue
            self.by_path.setdefault(norm, []).append(entry)
            base = norm.rsplit("/", 1)[-1]
            self.by_basename.setdefault(base, []).append(entry)

    def __len__(self) -> int:
        return len(self._entries)

    def active_entry(self, path: str):
        norm = str(path or "").replace("\\", "/").strip("/").lower()
        rows = self.by_path.get(norm)
        return rows[0] if rows else None

    def matching(self, extensions, *, contains: str = ""):
        exts = tuple(str(e).lower() for e in extensions)
        needle = str(contains or "").lower()
        return [
            rows[0]
            for norm, rows in self.by_path.items()
            if norm.endswith(exts) and (not needle or needle in norm) and rows
        ]


def _default_archive_loader(game_root: Path) -> tuple[SimpleArchiveIndex, Callable[[Any], bytes]]:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_scan_cache import scan_archive_entries_cached
    from cdmw.domain.workspace import workspace_paths

    cache_root = workspace_paths(_app_root_dir())["archive_cache_root"] / "archive_scan"
    cache_root.mkdir(parents=True, exist_ok=True)
    entries, _src, _path, _timings = scan_archive_entries_cached(Path(game_root), cache_root)
    index = SimpleArchiveIndex(entries)
    return index, lambda entry: read_archive_entry_data(entry)[0]


class _StaticArchiveSource:
    """In-memory index holder compatible with `ArchiveBodies`."""

    def __init__(self, index_obj, reader: Callable[[Any], bytes]) -> None:
        self._index_obj = index_obj
        self._reader = reader

    def open(self):
        return self._index_obj

    def read(self, entry) -> bytes:
        return self._reader(entry)


def run_bridge_daemon(
    *,
    workspace: Path | str | None = None,
    game_root: Path | str | None = None,
    dmm_mods_root: Path | str | None = None,
    idle_seconds: float = 15.0,
    parent_pid: int = 0,
    poll_interval: float = 0.15,
    max_polls: int | None = None,
    archive_loader: Callable[[Path], tuple[Any, Callable[[Any], bytes]]] | None = None,
    clock: Callable[[], float] = time.time,
    alive: Callable[[int], bool] = pid_alive,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    """Run the headless CDMW bridge Hub until idle timeout after the last Blender leaves."""

    ws = Path(workspace) if workspace else default_workspace()
    bridge_root, _private = bridge_roots(ws)
    for row in registry.live_links(bridge_root, alive):
        if row.get("kind") == "hub":
            # A CDMW GUI Hub is already live in this workspace; never compete with it.
            return 0
    try:
        prune_stale_bridge_links(ws, alive=alive, now=clock())
    except OSError:
        pass

    from cdmw.core import protected_roots

    cfg_game, cfg_dmm = read_saved_paths()
    active_game: Path | None = Path(game_root) if game_root else cfg_game
    if active_game is not None and active_game.is_dir():
        protected_roots.add_game_root(active_game)
    active_dmm: Path | None = Path(dmm_mods_root) if dmm_mods_root else cfg_dmm
    loader = archive_loader or _default_archive_loader

    bodies = ArchiveBodies()
    name_resolver = ItemDisplayNameResolver(ws, game_root=str(active_game) if active_game is not None else "")
    catalog = ArchiveMeshCatalog(bodies, name_resolver=name_resolver)
    exporter = BlenderDirectExporter()
    preview_renderer = BlenderBridgePreviewRenderer(
        bodies,
        catalog,
        _private / "preview_cache",
        game_root=str(active_game) if active_game is not None else "",
    )
    load_lock = threading.Lock()
    state = {"game_root": active_game, "dmm_mods_root": active_dmm, "loading": False}

    def _begin_load(root: Path | None, hub_ref: BlenderBridgeHub | None) -> None:
        if root is None or not Path(root).is_dir():
            return
        with load_lock:
            state["loading"] = True

        def _worker() -> None:
            try:
                idx, reader = loader(Path(root))
                src = _StaticArchiveSource(idx, reader)
                bodies.set_source(src, read_entry=reader)
                if hub_ref is not None:
                    hub_ref.game_root = str(root)
                    preview_renderer.game_root = str(root)
                    hub_ref.notify_archives_changed()
            except Exception:  # noqa: BLE001
                pass
            finally:
                with load_lock:
                    state["loading"] = False

        threading.Thread(target=_worker, name="cdmw-daemon-archive-load", daemon=True).start()

    def _on_config_update(body: dict[str, Any]) -> None:
        new_game = str(body.get("game_root") or "").strip()
        new_dmm = str(body.get("dmm_mods_root") or "").strip()
        changed = False
        if new_dmm:
            hub.dmm_mods_root = new_dmm
            state["dmm_mods_root"] = Path(new_dmm)
            changed = True
        if new_game and Path(new_game).is_dir():
            protected_roots.add_game_root(Path(new_game))
            state["game_root"] = Path(new_game)
            hub.game_root = new_game
            preview_renderer.game_root = new_game
            name_resolver.game_root = new_game
            name_resolver.invalidate()
            _begin_load(Path(new_game), hub)
            changed = True
        if changed:
            hub.notify_archives_changed()

    hub = BlenderBridgeHub(
        ws,
        resolve_body=bodies.resolve,
        list_targets=bodies.targets,
        catalog=catalog,
        exporter=exporter,
        preview_renderer=preview_renderer,
        game_root=str(active_game) if active_game is not None else "",
        dmm_mods_root=str(active_dmm) if active_dmm is not None else "",
        on_config_update=_on_config_update,
        gui_running=False,
        clock=clock,
        alive=alive,
    )
    if active_game is not None:
        _begin_load(active_game, hub)

    last_active = clock()
    parent_dead_since: float | None = None
    watched_parent = int(parent_pid or 0)
    polls = 0
    try:
        while max_polls is None or polls < int(max_polls):
            polls += 1
            if polls % 3 == 0:
                if any(
                    row.get("kind") == "hub" and row.get("link_id") != hub.link.link_id
                    for row in registry.live_links(bridge_root, alive)
                ):
                    break
            try:
                events = hub.poll()
            except OSError:  # a file held up for a moment; the next round reads it
                events = []
            for ev in events:
                kind = ev.get("kind")
                msg = "Headless bridge daemon cannot apply Blender edits; open CDMW Desktop to accept returned changes."
                if kind == "hub_mesh_return_ready":
                    hub.complete_mesh_return(int(ev["seq"]), outcome="refused", reasons=[msg])
                elif kind == "new_item_ready":
                    hub.complete_new_item(accepted=False, reason=msg)
                elif kind == "hub_animation_return_ready":
                    hub.complete_animation_return(int(ev["seq"]), outcome="refused", reasons=[msg])
            active_events = [
                ev for ev in events if ev.get("kind") not in {"blender_closed", "blender_missing"}
            ]
            connected = hub.link.status.state == "connected"
            if active_events or connected:
                last_active = clock()
            if connected:
                parent_dead_since = None
            elif watched_parent > 0 and not alive(watched_parent):
                if any(ev.get("kind") == "blender_closed" for ev in events):
                    break
                if parent_dead_since is None:
                    parent_dead_since = clock()
                elif clock() - parent_dead_since >= 2.0:
                    break
            if clock() - last_active >= float(idle_seconds):
                break
            sleeper(poll_interval)
    finally:
        hub.close()
    return 0


__all__ = ["SimpleArchiveIndex", "read_saved_paths", "run_bridge_daemon"]
