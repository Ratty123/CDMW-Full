"""A strictly read-only inventory of a DMM 5 loadout (plan `#6` D4).

Sources, each optional, each read and never written:

- `<game>/bin64/dmm/manifest.tsv` (`dmm_runtime_mount.read_runtime_mount`): what DMM's
  runtime plugin serves now, the ground truth when the loadout is mounted;
- `<DMM>/config.json`: `modsPath`, `activeBrowserMods`, `activeMods`, `activeAsiMods`,
  `definitiveLoadOrder` and `selectedLanguage`;
- `<DMM>/backups/mounted.json`: `active_browser_mods`, `skipped_mods`, `mounted_at`,
  `fingerprint`;
- the folders of enabled (and, when asked, disabled) mods under `mods/`, with their
  extracted archives under `archive_cache/`.

DMM is third-party software and its files change between versions. Every field is checked
before it is used; a missing or changed one adds a banner and the reader falls back to the
manifest and a scan of the mods folder rather than guessing. Nothing in DMM's folder, the
game folder or any mod is changed.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Mapping, Optional

from cdmw.domain.cancellation import raise_if_cancelled

MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_FILES = 400_000
_SKIP_TOP = frozenset({"_asi", "_lang", "_language", "_textures", "_backup", "backups"})


@dataclass(frozen=True, slots=True)
class ModFile:
    game_path: str
    #: The loose file, or the package table a packed file is listed in.
    source: Path
    size: int
    mtime_ns: int
    #: A packed file (`new_item_mod_base.ModFolderPayload` over an archive entry); read it with `read_bytes`.
    payload: object = None

    def read_bytes(self) -> bytes:
        return self.payload.read_bytes() if self.payload is not None else Path(self.source).read_bytes()


@dataclass(frozen=True)
class InventoryMod:
    """One mod entry of the loadout."""

    #: As DMM names it in `activeBrowserMods` (`<package>/<variant>` or `<folder>`).
    key: str
    name: str
    folder: Optional[Path]
    #: True/False from DMM's lists; None when DMM's enabled list could not be read.
    enabled: Optional[bool]
    #: Position in `definitiveLoadOrder` (later wins); -1 when DMM does not order it.
    order: int
    files: Mapping[str, ModFile] = field(default_factory=dict)
    written_by_cdmw: bool = False
    skipped: bool = False
    #: The mod's root `manifest.json`, when it has one (read-only, small).
    manifest: Mapping[str, object] = field(default_factory=dict)

    @property
    def package(self) -> str:
        return self.key.split("/", 1)[0]


@dataclass(frozen=True)
class DmmInventory:
    game_root: Optional[Path]
    dmm_install: Optional[Path]
    mods_folder: Optional[Path]
    mount: object = None
    #: Why the manifest serves nothing or could not be read; "" when it serves.
    mount_problem: str = ""
    mods: tuple[InventoryMod, ...] = ()
    load_order: tuple[str, ...] = ()
    active_browser_mods: tuple[str, ...] = ()
    skipped_mods: tuple[str, ...] = ()
    mounted_at: str = ""
    fingerprint: str = ""
    selected_language: Optional[str] = None
    config_ok: bool = False
    mounted_ok: bool = False
    #: Inline notices about missing or changed DMM fields and what was used instead.
    banners: tuple[str, ...] = ()
    truncated: bool = False

    @property
    def schema_fallback(self) -> bool:
        return not self.config_ok

    def mod(self, key: str) -> Optional[InventoryMod]:
        return next((item for item in self.mods if item.key.casefold() == key.casefold()), None)

    @property
    def enabled_mods(self) -> tuple[InventoryMod, ...]:
        return tuple(item for item in self.mods if item.enabled is not False)


def _read_small_json(path: Path) -> object:
    if path.is_symlink():
        raise ValueError(f"{path.name} is a link.")
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError(f"{path.name} is unexpectedly large.")
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def _strings(value: object) -> Optional[tuple[str, ...]]:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return None


def _clean_entry(text: str) -> str:
    return str(text or "").replace("\\", "/").strip().strip("/")


def _order_key(entry: str) -> str:
    """`definitiveLoadOrder` names a browser mod `browser:<entry>`; compare without it."""

    text = _clean_entry(entry)
    return (text.split(":", 1)[1] if text.casefold().startswith("browser:") else text).casefold()


def _safe_child(base: Path, entry: str) -> Optional[Path]:
    parts = PurePosixPath(_clean_entry(entry)).parts
    if not parts or ".." in parts or any(":" in part for part in parts):
        return None
    candidate = base.joinpath(*parts)
    try:
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(base.resolve()):
            return None
    except OSError:
        return None
    return candidate


def loadout_stamp(game_root: Path | str | None, dmm_folder: str = "") -> tuple:
    """What a scan of the loadout depends on: the two folders, and when DMM last wrote its
    manifest and settings. A page compares it to tell whether its results are out of date."""

    game, dmm = str(game_root or "").strip(), str(dmm_folder or "").strip()
    stamps = []
    for path in ((Path(game) / "bin64" / "dmm" / "manifest.tsv") if game else None,
                 (Path(dmm) / "config.json") if dmm else None):
        try:
            stamps.append(path.stat().st_mtime_ns if path is not None else 0)
        except OSError:
            stamps.append(0)
    return (game, dmm, *stamps)


def scan_mod_files(folder: Path, *, stop_event: Optional[threading.Event] = None, budget: list[int] | None = None
                   ) -> tuple[dict[str, ModFile], bool]:
    """{game path: file} for a mod folder's loose files (links skipped, never followed),
    and whether the file budget ran out."""

    from cdmw.services.dmm_mount_overlaps import infer_game_path
    from cdmw.services.dmm_runtime_mount import normalized_game_path

    found: dict[str, ModFile] = {}
    budget = budget if budget is not None else [MAX_FILES]
    try:
        base = folder.resolve()
    except OSError:
        return found, False
    for root, dirs, files in os.walk(folder, followlinks=False):
        raise_if_cancelled(stop_event, "The DMM scan was cancelled.")
        root_path = Path(root)
        dirs[:] = sorted((name for name in dirs if not name.startswith(".")
                          and not (root_path / name).is_symlink()), key=str.casefold)
        for name in sorted(files, key=str.casefold):
            budget[0] -= 1
            if budget[0] < 0:
                return found, True
            path = root_path / name
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(base):
                    continue
                parts = path.relative_to(folder).parts
                stat = path.stat()
            except (OSError, ValueError):
                continue
            game_path = infer_game_path(parts)
            if game_path:
                found.setdefault(normalized_game_path(game_path), ModFile(normalized_game_path(game_path), path,
                                                                          stat.st_size, stat.st_mtime_ns))
    return found, False


def packed_mod_files(folder: Path, *, stop_event: Optional[threading.Event] = None) -> dict[str, ModFile]:
    """{game path: file} for a mod's own archive groups (`NNNN/0.pamt` + `0.paz`) when DMM has
    no extracted copy of them. Only the package tables are read here."""

    from cdmw.services.dmm_mount_overlaps import _dir_has_container_archives
    from cdmw.services.dmm_runtime_mount import normalized_game_path
    from cdmw.services.new_item_mod_base import mod_folder_payloads

    if not _dir_has_container_archives(folder):
        return {}
    found: dict[str, ModFile] = {}
    try:
        payloads = mod_folder_payloads(folder, stop_event=stop_event)
    except (OSError, ValueError):
        return found
    for path, payload in payloads.items():
        entry = getattr(payload, "entry", None)
        if entry is None:
            continue
        table = Path(getattr(entry, "pamt_path", folder))
        try:
            stamp = table.stat().st_mtime_ns
        except OSError:
            stamp = 0
        key = normalized_game_path(path)
        found[key] = ModFile(key, table, int(getattr(entry, "orig_size", -1) or -1), stamp, payload)
    return found


def _mod_manifest(folder: Optional[Path]) -> tuple[dict, bool]:
    from cdmw.services.dmm_send import _written_by_cdmw

    if folder is None:
        return {}, False
    root = folder
    for candidate in (folder, folder.parent):
        if (candidate / "manifest.json").is_file():
            root = candidate
            break
    try:
        manifest = _read_small_json(root / "manifest.json") if (root / "manifest.json").is_file() else {}
    except (OSError, ValueError):
        manifest = {}
    return (manifest if isinstance(manifest, dict) else {}), _written_by_cdmw(root)


def read_dmm_inventory(game_root: Path | str | None, *, dmm_folder: str = "", include_disabled: bool = False,
                       stop_event: Optional[threading.Event] = None) -> DmmInventory:
    """The loadout as DMM's own files describe it, with a banner for every gap."""

    from cdmw.services.dmm_mount_overlaps import _archive_cache_matches, infer_dmm_install
    from cdmw.services.dmm_runtime_mount import DMM_MERGED_LABEL, DmmManifestError, read_runtime_mount

    banners: list[str] = []
    game = Path(game_root) if game_root else None
    mount, mount_problem = None, ""
    if game is None:
        mount_problem = "The game folder is not set, so DMM's runtime manifest was not read."
    else:
        try:
            mount = read_runtime_mount(game)
        except (DmmManifestError, OSError, UnicodeDecodeError) as exc:
            mount_problem = f"DMM's runtime manifest could not be read ({exc}); showing the mods folder only."
        else:
            if mount is None:
                mount_problem = "DMM has not mounted anything for this game (no bin64/dmm/manifest.tsv)."
            elif mount.problem:
                mount_problem = mount.problem
    if mount_problem:
        banners.append(mount_problem)
    install = infer_dmm_install(dmm_folder, mount) if (dmm_folder or mount is not None) else None
    if install is None and dmm_folder:
        candidate = Path(dmm_folder)
        install = candidate if (candidate / "config.json").is_file() else None
    if install is None:
        banners.append("DMM's folder was not found; only the runtime manifest is shown.")
        return DmmInventory(game, None, None, mount, mount_problem, banners=tuple(banners))
    config: Mapping = {}
    config_ok = False
    try:
        loaded = _read_small_json(install / "config.json")
        if isinstance(loaded, dict):
            config, config_ok = loaded, True
        else:
            banners.append("DMM's config.json has a layout CDMW does not know; its enabled list and load order "
                           "were not used.")
    except FileNotFoundError:
        banners.append("DMM's config.json was not found; every mod folder is listed as not known to be enabled.")
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        banners.append(f"DMM's config.json could not be read ({exc}); its enabled list and load order were not used.")
    mods_folder = install / "mods"
    configured = config.get("modsPath") if config_ok else None
    if isinstance(configured, str) and configured.strip():
        mods_folder = Path(configured) if Path(configured).is_absolute() else install / configured
    elif config_ok:
        banners.append("DMM's config.json names no modsPath; using DMM's mods folder.")
    active = _strings(config.get("activeBrowserMods")) if config_ok else None
    if config_ok and active is None:
        banners.append("DMM's config.json has no activeBrowserMods list CDMW can read; enabled mods are inferred "
                       "from the runtime manifest.")
        config_ok = False
    order = _strings(config.get("definitiveLoadOrder")) if config_ok else None
    if config_ok and order is None:
        banners.append("DMM's config.json has no definitiveLoadOrder list; winners are taken from the runtime "
                       "manifest only.")
    language = config.get("selectedLanguage") if isinstance(config.get("selectedLanguage"), str) else None
    mounted_ok = False
    mounted_at = fingerprint = ""
    skipped: tuple[str, ...] = ()
    try:
        mounted = _read_small_json(install / "backups" / "mounted.json")
        if isinstance(mounted, dict):
            mounted_ok = True
            skipped = _strings(mounted.get("skipped_mods")) or ()
            mounted_at = str(mounted.get("mounted_at") or "")
            fingerprint = str(mounted.get("fingerprint") or "")
            if _strings(mounted.get("active_browser_mods")) is None:
                banners.append("DMM's backups/mounted.json lists no active_browser_mods; the mount record is partial.")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        banners.append(f"DMM's backups/mounted.json could not be read ({exc}).")
    if active is None and mount is not None:
        served = sorted({item.mod for item in mount.files.values() if item.mod != DMM_MERGED_LABEL})
        active = tuple(served)
    active = tuple(_clean_entry(item) for item in (active or ()))
    rank = {_order_key(item): index for index, item in enumerate(order or ())}
    entries: list[tuple[str, Optional[bool]]] = [(item, True if config_ok else None) for item in active]
    if include_disabled or not config_ok:
        known = {item.casefold() for item in active}
        if mods_folder.is_dir():
            for child in sorted(mods_folder.iterdir(), key=lambda item: item.name.casefold()):
                raise_if_cancelled(stop_event, "The DMM scan was cancelled.")
                if (not child.is_dir() or child.is_symlink() or child.name.startswith(".")
                        or child.name.casefold() in _SKIP_TOP):
                    continue
                subs = [sub for sub in sorted(child.iterdir(), key=lambda item: item.name.casefold())
                        if sub.is_dir() and not sub.is_symlink() and not sub.name.startswith(".")
                        and any(f"{child.name}/{sub.name}".casefold() == key for key in known)]
                if child.name.casefold() in known or subs:
                    continue
                entries.append((child.name, False if config_ok else None))
    mods: list[InventoryMod] = []
    unlisted: list[str] = []
    budget = [MAX_FILES]
    truncated = False
    for key, enabled in entries:
        raise_if_cancelled(stop_event, "The DMM scan was cancelled.")
        folder = _safe_child(mods_folder, key) if mods_folder.is_dir() else None
        files: dict[str, ModFile] = {}
        if folder is not None and folder.is_dir():
            files, cut = scan_mod_files(folder, stop_event=stop_event, budget=budget)
            truncated |= cut
            cache_dirs = _archive_cache_matches(install, key.split("/", 1)[0], mount) if mount is not None else []
            exact = _safe_child(install / "archive_cache", key) if (install / "archive_cache").is_dir() else None
            caches = ([exact] if exact is not None and exact.is_dir() else []) + list(cache_dirs)
            for cache in caches:
                extra, cut = scan_mod_files(cache, stop_event=stop_event, budget=budget)
                truncated |= cut
                for path, item in extra.items():
                    files.setdefault(path, item)
            if not caches:
                # A packed mod DMM has not extracted: list its archive groups' own tables.
                for path, item in packed_mod_files(folder, stop_event=stop_event).items():
                    files.setdefault(path, item)
            if not files:
                unlisted.append(key)
        else:
            folder = None
        manifest, written = _mod_manifest(folder)
        name = str(manifest.get("title") or manifest.get("name") or key) if manifest else key
        mods.append(InventoryMod(key, name, folder, enabled, rank.get(_order_key(key), -1), files, written,
                                 any(_clean_entry(item).casefold() == key.casefold() for item in skipped), manifest))
    if truncated:
        banners.append("The mods folder holds more files than one scan reads; the list stops early.")
    if unlisted:
        banners.append("CDMW could not list any game file of " + ", ".join(unlisted[:8])
                       + (" and more" if len(unlisted) > 8 else "") + "; their conflicts are not shown.")
    return DmmInventory(game, install, mods_folder, mount, mount_problem, tuple(mods), tuple(order or ()), active,
                        skipped, mounted_at, fingerprint, language, config_ok, mounted_ok, tuple(banners), truncated)


__all__ = ["DmmInventory", "InventoryMod", "ModFile", "loadout_stamp", "packed_mod_files", "read_dmm_inventory",
           "scan_mod_files"]
