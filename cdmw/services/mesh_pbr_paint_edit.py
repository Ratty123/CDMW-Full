"""3D PBR Paint layers kept in a Mesh Editor draft (the ``pbr_paint_edit`` component).

The Mesh Editor helper saves each painted part's layer stack in its session folder:
``pbr_paint_edit/edit-<key>.json`` (what the layers were painted on, and their settings)
and ``pbr_paint_edit/tiles/<sha256>.t16`` (the sparse tiles strokes allocated, named by
the SHA-256 of their pixels). It bakes the mesh maps into ``pbr_paint_cache/``.

This module keeps those files in the document's draft and gives them back to the next
session when the draft is reopened:

* the layers are the draft's ``pbr_paint_edit/`` folder, a declarative component with
  relative POSIX paths and a ``component.json`` index, laid out the way a ``.cdmwproj``
  ``pbr_paint_edit`` component will hold it;
* the baked AO, Curvature, World Normal and Position maps are a regenerable local cache
  in the draft's ``.cdmw-local/pbr_paint_cache/`` (with a ``.gitignore``), never part of
  the component: deleting it costs a bake, not paint. The UV G-buffer is rebuilt from
  the mesh at every session start and is kept nowhere.

Tile pixels are never decoded here; a tile is copied only when its name is a SHA-256 and
its size fits, and the helper checks every tile against its name when it reads it.
Copies go tiles first, part files last, each by an atomic replace, so a copy cut short
leaves the previous part file whole.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, Mapping

from cdmw.core.filesystem import filesystem_path, logical_path

EDIT_DIRNAME = "pbr_paint_edit"
TILES_DIRNAME = "tiles"
CACHE_DIRNAME = "pbr_paint_cache"
APPLY_DIRNAME = "pbr_paint_apply"
LOCAL_DIRNAME = ".cdmw-local"
COMPONENT_FILENAME = "component.json"
COMPONENT_TYPE = "pbr_paint_edit"
COMPONENT_SCHEMA = "cdmw_pbr_paint_edit_v1"
PART_EDIT_SCHEMA = "cdmw_pbr_paint_part_edit_v1"
LAYER_STACK_SCHEMA = "cdmw_pbr_paint_layers_v1"
#: What the local cache holds, each made again from the mesh when it is missing.
REGENERABLE_MAPS = ("ao", "curvature", "world_normal", "position", "uv_gbuffer")

PART_EDIT_RE = re.compile(r"edit-([a-z0-9-]{1,64})\.json\Z")
_PART_EDIT_ANY_RE = re.compile(r"edit-[a-z0-9-]{1,64}\.json(?:\.tmp)?\Z")
TILE_RE = re.compile(r"([0-9a-f]{64})\.t16\Z")
_TILE_ANY_RE = re.compile(r"[0-9a-f]{64}\.t16(?:\.tmp)?\Z")
CACHE_RE = re.compile(r"([a-z0-9-]{1,64})-[0-9a-f]{16}\.bkm\Z")
_CACHE_ANY_RE = re.compile(r"[a-z0-9-]{1,64}-[0-9a-f]{16}\.bkm(?:\.tmp)?\Z")
APPLY_RE = re.compile(r"r[0-9]{1,12}_[a-z0-9_]{1,64}\.png\Z")

MAX_PART_EDIT_BYTES = 16 * 1024 * 1024
MAX_TILE_FILE_BYTES = 64 * 1024 + 64
MAX_CACHE_FILE_BYTES = 640 * 1024 * 1024
MAX_KEPT_TILES = 65_536
MAX_KEPT_PARTS = 256
MAX_APPLY_FILES = 4_096
MAX_APPLY_FILE_BYTES = 1 << 30

_GITIGNORE = "# Machine-local, regenerable CDMW caches: never part of a shared project.\n*\n"


class PbrPaintEditError(ValueError):
    """A kept 3D PBR Paint folder holds something CDMW does not write."""


@dataclass(frozen=True)
class PbrPaintLayerSummary:
    id: str
    name: str
    kind: str
    visible: bool
    opacity: float
    channels: tuple[str, ...]
    mask: str
    tiles: int


@dataclass(frozen=True)
class PbrPaintPartEdit:
    key: str
    file: str
    part_index: int
    part_name: str
    material_name: str
    paint_mode: str
    mask_channel: int | None
    resolution: int
    lod: int
    active_layer_id: str
    layers: tuple[PbrPaintLayerSummary, ...]
    tile_names: frozenset[str]
    needs_baked_maps: bool
    problem: str = ""

    @property
    def tile_count(self) -> int:
        return len(self.tile_names)


@dataclass(frozen=True)
class PbrPaintEditSummary:
    parts: tuple[PbrPaintPartEdit, ...] = ()
    tile_files: int = 0
    tile_bytes: int = 0
    cache_files: int = 0
    cache_bytes: int = 0

    @property
    def has_layers(self) -> bool:
        return any(not part.problem for part in self.parts)


@dataclass(frozen=True)
class PbrPaintKeepResult:
    parts: int = 0
    tiles_copied: int = 0
    tiles_removed: int = 0
    cache_files: int = 0
    problems: tuple[str, ...] = field(default_factory=tuple)


# ----------------------------------------------------------------- validation


def _plain_files(directory: Path, pattern: re.Pattern[str], limit: int, max_bytes: int, what: str) -> int:
    io_directory = filesystem_path(directory)
    if io_directory.is_symlink() or not io_directory.is_dir():
        raise PbrPaintEditError(f"{what} must be a plain folder")
    count = 0
    for item in io_directory.iterdir():
        count += 1
        if (
            count > limit
            or item.is_symlink()
            or not item.is_file()
            or pattern.fullmatch(item.name) is None
            or item.stat().st_size > max_bytes
        ):
            raise PbrPaintEditError(f"Unexpected {what} entry: {item.name}")
    return count


def validate_session_entry(item: Path) -> int | None:
    """The entry count of a 3D PBR Paint folder in a Mesh Editor session, checked to
    hold only the names the helper writes; None when ``item`` is not one of them.
    Their bytes do not count toward the session's limit: they have limits of their own."""

    io_item = filesystem_path(item)
    name = io_item.name
    if io_item.is_symlink() or not io_item.is_dir():
        return None
    if name == APPLY_DIRNAME:
        return _plain_files(item, APPLY_RE, MAX_APPLY_FILES, MAX_APPLY_FILE_BYTES, "3D PBR Paint apply")
    if name == CACHE_DIRNAME:
        return _plain_files(item, _CACHE_ANY_RE, MAX_KEPT_PARTS * 2, MAX_CACHE_FILE_BYTES, "3D PBR Paint cache")
    if name != EDIT_DIRNAME:
        return None
    return _validate_edit_folder(item)


def _validate_edit_folder(folder: Path) -> int:
    count = 0
    for item in filesystem_path(folder).iterdir():
        count += 1
        if item.name == TILES_DIRNAME and item.is_dir() and not item.is_symlink():
            count += _plain_files(folder / TILES_DIRNAME, _TILE_ANY_RE, MAX_KEPT_TILES, MAX_TILE_FILE_BYTES, "3D PBR Paint tile")
            continue
        if item.name == COMPONENT_FILENAME and item.is_file() and not item.is_symlink():
            continue  # the draft's index of the component
        if (
            count > MAX_KEPT_PARTS * 2 + 2
            or item.is_symlink()
            or not item.is_file()
            or _PART_EDIT_ANY_RE.fullmatch(item.name) is None
            or item.stat().st_size > MAX_PART_EDIT_BYTES
        ):
            raise PbrPaintEditError(f"Unexpected 3D PBR Paint layers entry: {item.name}")
    return count


# ------------------------------------------------------------------- reading


def _tile_names(stack: Mapping[str, object]) -> tuple[set[str], list[PbrPaintLayerSummary], bool]:
    names: set[str] = set()
    summaries: list[PbrPaintLayerSummary] = []
    needs_bake = False

    def image_tiles(image: object) -> int:
        tiles = image.get("tiles") if isinstance(image, Mapping) else None
        count = 0
        for tile in tiles if isinstance(tiles, list) else ():
            sha = str(tile.get("sha256", "") if isinstance(tile, Mapping) else "")
            if TILE_RE.fullmatch(f"{sha}.t16") is None:
                raise PbrPaintEditError(f"The kept layers name a tile CDMW does not write: {sha[:80]!r}")
            names.add(sha)
            count += 1
        return count

    layers = stack.get("layers")
    if not isinstance(layers, list):
        raise PbrPaintEditError("The kept layer stack lists no layers.")
    for layer in layers:
        if not isinstance(layer, Mapping):
            raise PbrPaintEditError("A kept layer is not an object.")
        content = layer.get("content") if isinstance(layer.get("content"), Mapping) else {}
        kind = str(content.get("kind", "") or "")
        channels: tuple[str, ...] = ()
        tiles = 0
        if kind == "paint":
            images = content.get("channels") if isinstance(content.get("channels"), Mapping) else {}
            channels = tuple(sorted(str(key) for key in images))
            tiles += sum(image_tiles(image) for image in images.values())
        elif kind == "fill":
            values = content.get("values") if isinstance(content.get("values"), Mapping) else {}
            channels = tuple(sorted(str(key) for key in values))
        else:
            raise PbrPaintEditError(f"A kept layer has the unknown kind {kind!r}.")
        mask = layer.get("mask") if isinstance(layer.get("mask"), Mapping) else None
        mask_kind = str(mask.get("kind", "") or "") if mask is not None else ""
        if mask_kind == "paint_mask":
            tiles += image_tiles(mask.get("image"))
        elif mask_kind:
            needs_bake = True
        summaries.append(PbrPaintLayerSummary(
            id=str(layer.get("id", "") or ""), name=str(layer.get("name", "") or ""), kind=kind,
            visible=bool(layer.get("visible", True)), opacity=float(layer.get("opacity", 1.0) or 0.0),
            channels=channels, mask=mask_kind, tiles=tiles))
    return names, summaries, needs_bake


def read_part_edit(path: Path) -> PbrPaintPartEdit:
    """One part's kept edit, summarised (tile names checked, pixels never read)."""

    io_path = filesystem_path(path)
    match = PART_EDIT_RE.fullmatch(path.name)
    if match is None:
        raise PbrPaintEditError(f"Not a kept 3D PBR Paint part: {path.name}")
    if io_path.stat().st_size > MAX_PART_EDIT_BYTES:
        raise PbrPaintEditError(f"The kept layers of {path.name} are too large.")
    try:
        data = json.loads(io_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PbrPaintEditError(f"The kept layers of {path.name} could not be read: {exc}") from None
    if not isinstance(data, Mapping) or data.get("schema") != PART_EDIT_SCHEMA or data.get("key") != match.group(1):
        raise PbrPaintEditError(f"{path.name} is not a kept 3D PBR Paint part this CDMW reads.")
    identity = data.get("identity") if isinstance(data.get("identity"), Mapping) else {}
    stack = data.get("layers") if isinstance(data.get("layers"), Mapping) else {}
    if stack.get("schema") != LAYER_STACK_SCHEMA:
        raise PbrPaintEditError(f"The layer stack of {path.name} is a {stack.get('schema')!r}, not {LAYER_STACK_SCHEMA}.")
    names, layers, needs_bake = _tile_names(stack)
    channel = identity.get("mask_channel")
    return PbrPaintPartEdit(
        key=match.group(1), file=f"{EDIT_DIRNAME}/{path.name}",
        part_index=int(identity.get("part_index", 0) or 0),
        part_name=str(identity.get("part_name", "") or ""),
        material_name=str(identity.get("material_name", "") or ""),
        paint_mode=str(identity.get("paint_mode", "") or ""),
        mask_channel=int(channel) if isinstance(channel, int) else None,
        resolution=int(identity.get("resolution", 0) or 0),
        lod=int(identity.get("lod", 0) or 0),
        active_layer_id=str(data.get("active_layer_id", "") or ""),
        layers=tuple(layers), tile_names=frozenset(names), needs_baked_maps=needs_bake)


def _part_files(folder: Path) -> list[Path]:
    io_folder = filesystem_path(folder)
    if not io_folder.is_dir():
        return []
    return sorted(logical_path(item) for item in io_folder.iterdir()
                  if item.is_file() and not item.is_symlink() and PART_EDIT_RE.fullmatch(item.name))


def read_kept_parts(root: Path) -> tuple[PbrPaintPartEdit, ...]:
    """Every part kept under ``root`` (a draft or session folder). A part that cannot be
    read is listed with its problem, so it is reported rather than silently dropped."""

    parts = []
    for path in _part_files(Path(root) / EDIT_DIRNAME):
        try:
            parts.append(read_part_edit(path))
        except (OSError, PbrPaintEditError) as exc:
            key = PART_EDIT_RE.fullmatch(path.name)
            parts.append(PbrPaintPartEdit(
                key=key.group(1) if key else path.stem, file=f"{EDIT_DIRNAME}/{path.name}", part_index=-1,
                part_name="", material_name="", paint_mode="", mask_channel=None, resolution=0, lod=0,
                active_layer_id="", layers=(), tile_names=frozenset(), needs_baked_maps=False, problem=str(exc)))
    return tuple(parts)


def summarize_pbr_paint_edit(root: Path | None) -> PbrPaintEditSummary:
    """What ``root`` keeps: its parts and how much the tiles and the local cache hold."""

    if root is None:
        return PbrPaintEditSummary()
    root = Path(root)
    parts = read_kept_parts(root)
    tiles_dir = filesystem_path(root / EDIT_DIRNAME / TILES_DIRNAME)
    tile_files = tile_bytes = 0
    if tiles_dir.is_dir():
        for item in tiles_dir.iterdir():
            if item.is_file() and TILE_RE.fullmatch(item.name):
                tile_files += 1
                tile_bytes += item.stat().st_size
    cache_files = cache_bytes = 0
    for cache_dir in (filesystem_path(_draft_cache_dir(root)), filesystem_path(root / CACHE_DIRNAME)):
        if cache_dir.is_dir():
            for item in cache_dir.iterdir():
                if item.is_file() and CACHE_RE.fullmatch(item.name):
                    cache_files += 1
                    cache_bytes += item.stat().st_size
    return PbrPaintEditSummary(parts=parts, tile_files=tile_files, tile_bytes=tile_bytes,
                               cache_files=cache_files, cache_bytes=cache_bytes)


# ------------------------------------------------------------------- copying


def _draft_cache_dir(draft_root: Path) -> Path:
    return Path(draft_root) / LOCAL_DIRNAME / CACHE_DIRNAME


def _copy_atomically(source: Path, target: Path) -> None:
    io_target = filesystem_path(target)
    io_target.parent.mkdir(parents=True, exist_ok=True)
    io_temporary = io_target.with_name(io_target.name + ".tmp")
    shutil.copyfile(filesystem_path(source), io_temporary)
    os.replace(io_temporary, io_target)


def _copy_tiles(source: Path, target: Path, wanted: Iterable[str]) -> int:
    copied = 0
    for name in sorted(set(wanted)):
        src = source / f"{name}.t16"
        dst = target / f"{name}.t16"
        io_src = filesystem_path(src)
        io_dst = filesystem_path(dst)
        if io_dst.is_file():
            continue
        if not io_src.is_file() or io_src.is_symlink() or io_src.stat().st_size > MAX_TILE_FILE_BYTES:
            raise PbrPaintEditError(f"Tile {name[:12]}... of the kept layers is missing.")
        _copy_atomically(src, dst)
        copied += 1
    return copied


def _remove_unnamed_tiles(folder: Path) -> int:
    tiles_dir = filesystem_path(folder / TILES_DIRNAME)
    if not tiles_dir.is_dir():
        return 0
    named: set[str] = set()
    for path in _part_files(folder):
        try:
            named |= set(read_part_edit(path).tile_names)
        except (OSError, PbrPaintEditError):
            return 0  # cannot tell what a part names: remove nothing
    removed = 0
    for item in tiles_dir.iterdir():
        match = TILE_RE.fullmatch(item.name)
        stale = item.name.endswith(".tmp") and _TILE_ANY_RE.fullmatch(item.name) is not None
        if (match is not None and match.group(1) not in named) or stale:
            item.unlink(missing_ok=True)
            removed += 1
    return removed


def _copy_parts(source_root: Path, target_root: Path, *, replace: bool) -> tuple[int, int, list[str]]:
    """Copy the part files (and their tiles first) from one folder to another."""

    source = source_root / EDIT_DIRNAME
    target = target_root / EDIT_DIRNAME
    parts = copied = 0
    problems: list[str] = []
    for path in _part_files(source):
        destination = target / path.name
        if filesystem_path(destination).is_file() and not replace:
            continue  # a part already painted here is newer than the one being copied
        try:
            part = read_part_edit(path)
            copied += _copy_tiles(source / TILES_DIRNAME, target / TILES_DIRNAME, part.tile_names)
            _copy_atomically(path, destination)
            parts += 1
        except (OSError, PbrPaintEditError) as exc:
            problems.append(f"{path.name}: {exc}")
    return parts, copied, problems


def _copy_cache(source_dir: Path, target_dir: Path, *, gitignore: bool) -> int:
    io_source_dir = filesystem_path(source_dir)
    io_target_dir = filesystem_path(target_dir)
    if not io_source_dir.is_dir():
        return 0
    copied = 0
    for item in sorted(io_source_dir.iterdir()):
        match = CACHE_RE.fullmatch(item.name)
        if match is None or item.is_symlink() or not item.is_file() or item.stat().st_size > MAX_CACHE_FILE_BYTES:
            continue
        target = target_dir / item.name
        io_target = filesystem_path(target)
        if io_target.is_file() and io_target.stat().st_size == item.stat().st_size:
            continue
        _copy_atomically(item, target)
        copied += 1
        # The part's older bakes (another mesh or setting) are no longer wanted.
        for other in io_target_dir.iterdir():
            other_match = CACHE_RE.fullmatch(other.name)
            if other.name != item.name and other_match is not None and other_match.group(1) == match.group(1):
                other.unlink(missing_ok=True)
    if gitignore and io_target_dir.is_dir():
        ignore = io_target_dir.parent / ".gitignore"
        if not ignore.is_file():
            ignore.write_text(_GITIGNORE, encoding="utf-8")
    return copied


def write_component_index(draft_root: Path) -> Path | None:
    """The component's index (``pbr_paint_edit/component.json``): the parts, files and
    hooks other tools read without opening the tiles. Deterministic and relative."""

    folder = Path(draft_root) / EDIT_DIRNAME
    parts = [part for part in read_kept_parts(draft_root) if not part.problem]
    if not parts:
        return None
    payload = {
        "schema": COMPONENT_SCHEMA,
        "component": COMPONENT_TYPE,
        "parts": [{
            "key": part.key, "file": part.file, "lod": part.lod, "part_index": part.part_index,
            "part_name": part.part_name, "material_name": part.material_name,
            "paint_mode": part.paint_mode, "mask_channel": part.mask_channel,
            "resolution": part.resolution, "layers": len(part.layers), "tiles": part.tile_count,
            "needs_baked_maps": part.needs_baked_maps,
        } for part in parts],
        "tiles": f"{EDIT_DIRNAME}/{TILES_DIRNAME}",
        "local_cache": {"path": f"{LOCAL_DIRNAME}/{CACHE_DIRNAME}", "portable": False,
                        "regenerable": list(REGENERABLE_MAPS)},
    }
    target = folder / COMPONENT_FILENAME
    io_target = filesystem_path(target)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if not io_target.is_file() or io_target.read_text(encoding="utf-8") != text:
        io_temporary = io_target.with_name(io_target.name + ".tmp")
        io_temporary.write_text(text, encoding="utf-8")
        os.replace(io_temporary, io_target)
    return target


def keep_session_edit(session_root: Path, draft_root: Path) -> PbrPaintKeepResult:
    """Copy the layers the helper saved in its session folder into the draft, and the
    baked maps into the draft's local cache. The draft's manifest is touched so crash
    recovery offers a draft whose only change since is paint."""

    session_root, draft_root = Path(session_root), Path(draft_root)
    parts, copied, problems = _copy_parts(session_root, draft_root, replace=True)
    removed = _remove_unnamed_tiles(draft_root / EDIT_DIRNAME) if parts else 0
    cached = _copy_cache(session_root / CACHE_DIRNAME, _draft_cache_dir(draft_root), gitignore=True)
    if parts:
        write_component_index(draft_root)
    if parts or cached:
        touch_draft_saved(draft_root)
    return PbrPaintKeepResult(parts=parts, tiles_copied=copied, tiles_removed=removed,
                              cache_files=cached, problems=tuple(problems))


def remove_kept_parts(draft_root: Path, keys: Iterable[str]) -> int:
    """Forget parts the editor discarded (Reset Paint): their files, the tiles no part
    names any more, and their rows in the component index."""

    folder = Path(draft_root) / EDIT_DIRNAME
    removed = 0
    for key in sorted(set(keys)):
        path = folder / f"edit-{key}.json"
        io_path = filesystem_path(path)
        if PART_EDIT_RE.fullmatch(path.name) is None or not io_path.is_file():
            continue
        io_path.unlink()
        removed += 1
    if removed:
        _remove_unnamed_tiles(folder)
        if write_component_index(draft_root) is None:
            filesystem_path(folder / COMPONENT_FILENAME).unlink(missing_ok=True)
        touch_draft_saved(draft_root)
    return removed


def seed_session_edit(draft_root: Path, session_root: Path) -> PbrPaintKeepResult:
    """Give a reopened draft's kept layers and cache to its new editor session. A part the
    session already saved is newer and is left alone."""

    draft_root, session_root = Path(draft_root), Path(session_root)
    parts, copied, problems = _copy_parts(draft_root, session_root, replace=False)
    cached = _copy_cache(_draft_cache_dir(draft_root), session_root / CACHE_DIRNAME, gitignore=False)
    return PbrPaintKeepResult(parts=parts, tiles_copied=copied, cache_files=cached, problems=tuple(problems))


def session_has_unkept_edit(session_root: Path | None, draft_root: Path | None) -> bool:
    """Whether the session folder holds a part the draft does not keep yet (or keeps
    an older copy of)."""

    if session_root is None:
        return False
    for path in _part_files(Path(session_root) / EDIT_DIRNAME):
        if draft_root is None:
            return True
        io_kept = filesystem_path(Path(draft_root) / EDIT_DIRNAME / path.name)
        try:
            if not io_kept.is_file() or io_kept.read_bytes() != filesystem_path(path).read_bytes():
                return True
        except OSError:
            return True
    return False


def clear_pbr_paint_edit(draft_root: Path | None) -> None:
    """Remove the kept layers and the local cache from a draft."""

    if draft_root is None:
        return
    for folder in (Path(draft_root) / EDIT_DIRNAME, _draft_cache_dir(draft_root)):
        io_folder = filesystem_path(folder)
        if io_folder.is_dir() and not io_folder.is_symlink():
            shutil.rmtree(io_folder, ignore_errors=True)


def touch_draft_saved(draft_root: Path) -> None:
    from cdmw.services.mesh_saved_work_service import (
        SAVED_WORK_LOCK, WORKSPACE_MANIFEST_FORMAT, WORKSPACE_MANIFEST_NAME,
    )
    from cdmw.core.atomic_file import atomic_write_text

    manifest = Path(draft_root) / WORKSPACE_MANIFEST_NAME
    with SAVED_WORK_LOCK:
        try:
            payload = json.loads(filesystem_path(manifest).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict) or payload.get("format") != WORKSPACE_MANIFEST_FORMAT:
            return
        payload["updated_at"] = time.time()
        atomic_write_text(manifest, json.dumps(payload, indent=2, sort_keys=True))


# ---------------------------------------------------------------- integration


def portable_component_files(draft_root: Path) -> tuple[str, ...]:
    """The component's files a portable copy carries, as relative POSIX paths: the index,
    the part files and the tiles they name. Never the local cache."""

    root = Path(draft_root)
    files: list[str] = []
    names: set[str] = set()
    for part in read_kept_parts(root):
        if part.problem:
            continue
        files.append(part.file)
        names |= set(part.tile_names)
    if not files:
        return ()
    index = root / EDIT_DIRNAME / COMPONENT_FILENAME
    if filesystem_path(index).is_file():
        files.append(f"{EDIT_DIRNAME}/{COMPONENT_FILENAME}")
    files.extend(f"{EDIT_DIRNAME}/{TILES_DIRNAME}/{name}.t16" for name in sorted(names))
    for item in files:
        relative = PurePosixPath(item)
        if relative.is_absolute() or ".." in relative.parts or relative.parts[0] == LOCAL_DIRNAME:
            raise PbrPaintEditError(f"Not a portable component path: {item}")
    return tuple(sorted(files))


@dataclass(frozen=True)
class PbrPaintEditHooks:
    """What other workflows attach to: the component (``.cdmwproj`` #6), and the baked
    texture files a preview (Live Link #3) or the Blender Bridge texture sync would send,
    by CDMW role. Read-only metadata; nothing here sends or converts anything."""

    component: Mapping[str, object]
    baked_textures: tuple[Mapping[str, object], ...]


def pbr_paint_edit_hooks(draft_root: Path | None) -> PbrPaintEditHooks:
    from cdmw.services.mesh_pbr_paint_output import PBR_OVERRIDES_DIRNAME, _MANIFEST_FILENAME

    if draft_root is None:
        return PbrPaintEditHooks(component={}, baked_textures=())
    root = Path(draft_root)
    files = portable_component_files(root)
    component: dict[str, object] = {}
    if files:
        component = {"type": COMPONENT_TYPE, "schema": COMPONENT_SCHEMA, "root": EDIT_DIRNAME,
                     "files": list(files), "local_cache": f"{LOCAL_DIRNAME}/{CACHE_DIRNAME}",
                     "regenerable": list(REGENERABLE_MAPS)}
    baked: list[Mapping[str, object]] = []
    manifest = root / PBR_OVERRIDES_DIRNAME / _MANIFEST_FILENAME
    io_manifest = filesystem_path(manifest)
    try:
        data = json.loads(io_manifest.read_text(encoding="utf-8")) if io_manifest.is_file() else {}
    except (OSError, ValueError):
        data = {}
    for row in data.get("overrides", ()) if isinstance(data, Mapping) else ():
        if not isinstance(row, Mapping):
            continue
        roles = {role: f"{PBR_OVERRIDES_DIRNAME}/{row[key]}" for role, key in (
            ("base_color", "base_file"), ("material", "material_file"), ("normal", "normal_file"),
            ("emissive", "emissive_file")) if row.get(key)}
        baked.append({"part_index": int(row.get("part_index", 0) or 0),
                      "part_name": str(row.get("part_name", "") or ""),
                      "normal_y_inverted": bool(row.get("normal_y_inverted", False)),
                      "has_cutout_alpha": bool(row.get("has_cutout_alpha", False)),
                      "textures": roles})
    return PbrPaintEditHooks(component=component, baked_textures=tuple(baked))


__all__ = [
    "APPLY_DIRNAME", "CACHE_DIRNAME", "COMPONENT_FILENAME", "COMPONENT_SCHEMA", "COMPONENT_TYPE", "EDIT_DIRNAME",
    "LAYER_STACK_SCHEMA", "LOCAL_DIRNAME", "PART_EDIT_SCHEMA", "REGENERABLE_MAPS", "TILES_DIRNAME",
    "PbrPaintEditError", "PbrPaintEditHooks", "PbrPaintEditSummary", "PbrPaintKeepResult", "PbrPaintLayerSummary",
    "PbrPaintPartEdit", "clear_pbr_paint_edit", "keep_session_edit", "pbr_paint_edit_hooks", "remove_kept_parts",
    "portable_component_files", "read_kept_parts", "read_part_edit", "seed_session_edit",
    "session_has_unkept_edit", "summarize_pbr_paint_edit", "touch_draft_saved", "validate_session_entry",
    "write_component_index",
]
