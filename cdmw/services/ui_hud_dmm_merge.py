"""DMM HUD Mod Merger: read installed DMM mods' stylesheets and merge them over the game's.

Read-only throughout. `scan_dmm_hud_mods` walks DMM's mods folder and finds every
mod that ships a ``ui/xml/**/*.css`` file, either loose (``<mod>/ui/xml/x.css``, the
layout DMM serves by path) or inside an archive group (``<mod>/0036/0.pamt``). A
folder of options or a pack is split into one entry per option folder, because DMM
enables those separately. Nothing in DMM's folder is written, renamed or locked.

`merge_hud_mods` diffs each chosen mod against the shipped stylesheet and merges the
deltas (`cdmw.core.ui_css_patch.merge_css`). Non-overlapping edits combine; one
property set two ways is a conflict the user resolves. The result is a `HudRecipe`,
so the merged mod exports, reopens and rebases like any studio edit. A mod's other
files (fonts, layouts, textures) are listed but not merged.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Mapping, Optional, Sequence

from cdmw.core.ui_css_patch import CssMergeResult, UiCssError, merge_css
from cdmw.domain.ui_hud.recipe import HudRecipe

__all__ = [
    "DmmHudMod",
    "DmmMergeError",
    "HudMergeOutcome",
    "default_mods_folder",
    "merge_hud_mods",
    "read_mod_css",
    "scan_dmm_hud_mods",
]

MAX_FILES_PER_MOD = 50_000
MAX_CSS_BYTES = 8 * 1024 * 1024
_SKIP_TOP = ("_",)


class DmmMergeError(ValueError):
    """The mods cannot be read or merged as asked."""


@dataclass(frozen=True, slots=True)
class DmmHudMod:
    name: str            # mod-relative label, e.g. "Clean HUD" or "HUD Pack/Option A"
    folder: Path
    css: Mapping[str, object] = field(default_factory=dict)  # game path -> Path or ArchiveEntry
    other_ui_files: tuple[str, ...] = ()

    @property
    def css_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.css))


def default_mods_folder(saved_dmm_folder: str = "") -> Optional[Path]:
    from cdmw.services.dmm_send import dmm_mods_folder, find_dmm

    install = find_dmm(saved_dmm_folder)
    if install is None:
        return None
    folder = dmm_mods_folder(install)
    return folder if folder.is_dir() else None


def _mod_root(rel_parts: tuple[str, ...], game_path: str) -> tuple[str, ...]:
    """The folders above the game path (or above its 4-digit archive group)."""

    depth = len(PurePosixPath(game_path).parts)
    return rel_parts[: len(rel_parts) - depth]


def scan_dmm_hud_mods(
    mods_folder: Path | str,
    *,
    stop_event: Optional[threading.Event] = None,
) -> list[DmmHudMod]:
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.services.dmm_mount_overlaps import infer_game_path

    mods_folder = Path(mods_folder)
    if not mods_folder.is_dir():
        raise DmmMergeError(f"{mods_folder} is not a folder.")
    found: dict[tuple[str, ...], dict] = {}
    for top in sorted(mods_folder.iterdir(), key=lambda item: item.name.casefold()):
        if stop_event is not None and stop_event.is_set():
            raise DmmMergeError("Reading DMM's mods was cancelled.")
        if not top.is_dir() or top.is_symlink() or top.name.startswith(_SKIP_TOP):
            continue
        seen = 0
        for directory, dirnames, filenames in os.walk(top):
            dirnames[:] = [name for name in dirnames if not name.startswith(".")]
            for filename in filenames:
                seen += 1
                if seen > MAX_FILES_PER_MOD:
                    break
                path = Path(directory) / filename
                rel = path.relative_to(mods_folder).parts
                suffix = path.suffix.lower()
                if suffix == ".pamt":
                    try:
                        entries = parse_archive_pamt(path)
                    except Exception:  # noqa: BLE001 - an unreadable archive is skipped, not fatal
                        continue
                    root = rel[:-2] if len(rel) >= 3 else rel[:1]
                    slot = found.setdefault(root, {"css": {}, "other": []})
                    for entry in entries:
                        game_path = str(entry.path).replace("\\", "/").strip("/").lower()
                        if game_path.startswith("ui/xml/") and game_path.endswith(".css"):
                            slot["css"].setdefault(game_path, entry)
                        elif game_path.startswith("ui/"):
                            slot["other"].append(game_path)
                    continue
                game_path = infer_game_path(rel[1:]) if len(rel) > 1 else None
                if not game_path:
                    continue
                game_path = game_path.lower()
                if not game_path.startswith("ui/"):
                    continue
                root = (rel[0],) + _mod_root(rel[1:], game_path)
                slot = found.setdefault(root, {"css": {}, "other": []})
                if game_path.startswith("ui/xml/") and suffix == ".css":
                    slot["css"].setdefault(game_path, path)
                else:
                    slot["other"].append(game_path)
    mods = []
    for root, slot in sorted(found.items(), key=lambda item: "/".join(item[0]).casefold()):
        if not slot["css"]:
            continue
        mods.append(DmmHudMod("/".join(root), mods_folder.joinpath(*root), dict(slot["css"]),
                              tuple(sorted(set(slot["other"])))))
    return mods


def read_mod_css(mod: DmmHudMod) -> dict[str, bytes]:
    from cdmw.services.archive_read_service import read_archive_entry_data

    files: dict[str, bytes] = {}
    for game_path, source in mod.css.items():
        if isinstance(source, Path):
            if source.stat().st_size > MAX_CSS_BYTES:
                raise DmmMergeError(f"{mod.name}: {game_path} is too large to be a stylesheet.")
            files[game_path] = source.read_bytes()
        else:
            files[game_path] = bytes(read_archive_entry_data(source)[0])
    return files


@dataclass(frozen=True, slots=True)
class HudMergeOutcome:
    result: CssMergeResult
    recipe: Optional[HudRecipe]
    skipped: tuple[str, ...] = ()

    @property
    def conflicts(self):
        return self.result.plan.conflicts


def merge_hud_mods(
    index,
    mods: Sequence[DmmHudMod],
    *,
    resolutions: Optional[Mapping[tuple, str]] = None,
    contents: Optional[Mapping[str, Mapping[str, bytes]]] = None,
) -> HudMergeOutcome:
    """Merge the chosen mods' stylesheets; a recipe comes back once no conflict is open."""

    if len(mods) < 2:
        raise DmmMergeError("Choose at least two mods to merge.")
    contents = dict(contents or {})
    vanilla: dict[str, bytes] = {}
    files_by_mod: dict[str, dict[str, bytes]] = {}
    skipped: list[str] = []
    for mod in mods:
        files = dict(contents.get(mod.name) or read_mod_css(mod))
        kept = {}
        for path, data in files.items():
            if not index.has(path):
                skipped.append(f"{mod.name}: {path} is not a game stylesheet; it was left out.")
                continue
            vanilla.setdefault(path, index.read(path))
            kept[path] = data
        files_by_mod[mod.name] = kept
        for other in mod.other_ui_files:
            skipped.append(f"{mod.name}: {other} is not a stylesheet; it was not merged.")
    try:
        result = merge_css(vanilla, files_by_mod, resolutions=resolutions)
    except UiCssError as exc:
        raise DmmMergeError(str(exc)) from exc
    recipe = None
    if result.plan.resolved:
        title = " + ".join(mod.name.split("/")[-1] for mod in mods)[:100]
        recipe = HudRecipe(css=tuple(result.plan.edits), title=f"Merged: {title}")
    return HudMergeOutcome(result, recipe, tuple(skipped))
