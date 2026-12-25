"""The loaded game files one Research question needs.

Research reads files as text, so it cannot go through all two million of them. Each function
here picks the few that can answer a question out of ``open_archive_files``. With a plain entry
list (no mapped catalogue) the list itself is returned and Research searches all of it.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Iterable, Sequence

from cdmw.core.archive_resident_index import ResidentArchiveIndex, archive_files_with_extensions
from cdmw.core.common import raise_if_cancelled
from cdmw.core.research_archive_analysis import derive_texture_group_key
from cdmw.models import ArchiveEntry

UI_LAYOUT_FOLDER = "ui/"
#: Material files named after the texture they use sit in other folders under the same name.
_MATERIAL_FILE_SUFFIXES = (".pac_xml", ".pami", ".material")
#: More files than this with the same name start are no longer one texture set.
NEARBY_FILE_LIMIT = 2_000


def _name(path: str) -> str:
    return PurePosixPath(str(path or "").replace("\\", "/")).name.lower()


def _add_named_files(files: ResidentArchiveIndex, entries: Iterable[ArchiveEntry], paths: Iterable[str], stop_event):
    """``entries`` and the files ``paths`` mean: the file itself, else every file of that name."""

    chosen = {entry.identity: entry for entry in entries}
    for path in dict.fromkeys(str(path or "").replace("\\", "/").strip("/").lower() for path in paths):
        raise_if_cancelled(stop_event, "Research cancelled.")
        if not path:
            continue
        exact = files.active_entry(path)
        for entry in (exact,) if exact is not None else files.by_basename.get(_name(path), ()):
            chosen.setdefault(entry.identity, entry)
    return tuple(chosen.values())


def ui_layout_files(files: Sequence[ArchiveEntry], *, stop_event=None) -> tuple[ArchiveEntry, ...]:
    """The interface layouts, the files that say which part of a texture a control shows."""

    return tuple(
        entry
        for entry in archive_files_with_extensions(files, (".xml",), contains=UI_LAYOUT_FOLDER, stop_event=stop_event)
        if entry.path.replace("\\", "/").lower().startswith(UI_LAYOUT_FOLDER)
    )


def ui_constraint_files(
    files: Sequence[ArchiveEntry], texture_paths: Iterable[str], *, stop_event=None
) -> Sequence[ArchiveEntry]:
    """The interface layouts and the textures of these names."""

    if not isinstance(files, ResidentArchiveIndex):
        return files
    return _add_named_files(files, ui_layout_files(files, stop_event=stop_event), texture_paths, stop_event)


def ui_constraint_scan_files(
    files: Sequence[ArchiveEntry], read_texture_paths, *, stop_event=None
) -> Sequence[ArchiveEntry]:
    """All interface layouts and every texture they name; ``read_texture_paths`` reads one layout."""

    if not isinstance(files, ResidentArchiveIndex):
        return files
    layouts = ui_layout_files(files, stop_event=stop_event)
    paths: dict[str, None] = {}
    for layout in layouts:
        raise_if_cancelled(stop_event, "Research cancelled.")
        paths.update(dict.fromkeys(read_texture_paths(layout)))
    return _add_named_files(files, layouts, paths, stop_event)


def reference_files(
    files: Sequence[ArchiveEntry],
    target_path: str,
    source_paths: Iterable[str],
    read_texture_paths,
    *,
    stop_event=None,
) -> Sequence[ArchiveEntry]:
    """The target, the files known to name it, and what is needed to tell same-named files apart."""

    if not isinstance(files, ResidentArchiveIndex):
        return files
    entries = [entry for path in (target_path, *source_paths) if (entry := files.active_entry(path)) is not None]
    if entries and not tuple(source_paths):
        return _add_named_files(files, entries, read_texture_paths(entries[0]), stop_event)
    # A short stored path counts only when no other texture shares it.
    return (*entries, *(entry for entry in files.by_basename.get(_name(target_path), ()) if entry not in entries))


def nearby_files(files: Sequence[ArchiveEntry], target_path: str, *, stop_event=None) -> Sequence[ArchiveEntry]:
    """Files whose name starts like the target's texture set, in its folder and as material files elsewhere."""

    if not isinstance(files, ResidentArchiveIndex):
        return files
    group_key = derive_texture_group_key(target_path)
    if not group_key.rsplit("/", 1)[-1]:
        return ()
    nearby = tuple(files.starting_with(group_key, limit=NEARBY_FILE_LIMIT, stop_event=stop_event))
    return _add_named_files(files, nearby, _material_file_names(target_path), stop_event)


def material_files_for_textures(
    files: Sequence[ArchiveEntry], texture_paths: Iterable[str], *, limit: int, stop_event=None
) -> tuple[ArchiveEntry, ...]:
    """The material files named after these textures, which say how the game uses them."""

    if not isinstance(files, ResidentArchiveIndex):
        return ()
    names = dict.fromkeys(name for path in texture_paths for name in _material_file_names(path))
    chosen: dict[object, ArchiveEntry] = {}
    for name in names:
        raise_if_cancelled(stop_event, "Research cancelled.")
        for entry in files.by_basename.get(name, ()):
            chosen.setdefault(entry.identity, entry)
        if len(chosen) >= limit:
            break
    return tuple(chosen.values())[:limit]


def _material_file_names(texture_path: str) -> tuple[str, ...]:
    stem = derive_texture_group_key(texture_path).rsplit("/", 1)[-1].lower()
    return tuple(stem + suffix for suffix in _MATERIAL_FILE_SUFFIXES) if stem else ()


__all__ = [
    "material_files_for_textures",
    "nearby_files",
    "reference_files",
    "ui_constraint_files",
    "ui_constraint_scan_files",
    "ui_layout_files",
]
