"""Read-only archive mesh search and tagged GLB preparation for Blender Bridge.

Runs on the Hub's background poll worker thread. Never writes to game archives
and never touches Qt widgets.
"""

from __future__ import annotations

import hashlib
import re
import threading
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, Callable, Mapping

from .item_names import ItemDisplayNameResolver, format_concise_item_name
from .outfits import OutfitCatalog, WornItem
from .package import normal_space_for_submesh, pac_part_facts, prepare_asset_glb, sync_normal_space_from_sidecar

MESH_EXTENSIONS = (".pac", ".pam", ".pamlod")
CHARACTER_EXTENSIONS = (".app_xml",)
ANIMATION_EXTENSIONS = (".paa",)
_TOKEN_SPLIT = re.compile(r"[\W_]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_RIG_SEGMENT_RE = re.compile(r"/(\d+_p[a-z0-9_]+)/")


def _pull_texture_limit(options: Mapping[str, Any]) -> int:
    """The background daemon can read the saved CDMW default without Qt."""
    import configparser

    from cdmw.blender_addon.cdmw_blender_bridge.core.textures import texture_limit
    from cdmw.services.settings_service import MESH_EXPORT_TEXTURE_LIMIT, resolve_settings_file_path

    if not options.get("load_textures"):
        return 0
    override = texture_limit(options.get("texture_max_dimension"))
    if override:
        return override
    settings = configparser.ConfigParser(interpolation=None)
    try:
        settings.read(resolve_settings_file_path(), encoding="utf-8-sig")
        section, key = MESH_EXPORT_TEXTURE_LIMIT.split("/")
        return texture_limit(settings.get(section, key, fallback="0"))
    except (OSError, UnicodeError, configparser.Error):
        return 0


def tokenize(text: object) -> tuple[str, ...]:
    """Split paths, snake_case, and CamelCase into lowercase search tokens."""

    raw = str(text or "").strip()
    if not raw:
        return ()
    spaced = _CAMEL_BOUNDARY.sub(" ", raw).casefold()
    return tuple(tok for tok in _TOKEN_SPLIT.split(spaced) if tok)


def make_asset_id(archive_path: str) -> str:
    """Stable short identifier for a pulled archive mesh (`stem-hex6`)."""

    normalized = str(archive_path or "").replace("\\", "/").strip().lower()
    stem = PurePosixPath(normalized).stem or "mesh"
    clean_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._-") or "mesh"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:6]
    return f"{clean_stem[:32]}-{digest}"


#: Outfits shown above the files when a search covers everything.
_OUTFITS_IN_FRONT = 6


def _item_name(options: Mapping[str, Any]) -> str:
    """The item Blender asked for this model as, when it came with an outfit."""

    name = options.get("item_name")
    return format_concise_item_name(name) if isinstance(name, str) else ""


def copy_number(options: Mapping[str, Any] | None) -> int:
    """Which copy of an archive mesh Blender asked for: 2 for a second one, 0 for the only one."""

    try:
        number = int((options or {}).get("copy") or 0)
    except (TypeError, ValueError):
        return 0
    return number if 2 <= number <= 99 else 0


def _mesh_category(path: str) -> str:
    low = f"/{path.lower().strip('/')}/"
    if "_lod_" in low or low.rstrip("/").endswith(".pamlod"):
        return "LOD"
    if "/hair/" in low or "_hair" in low:
        return "Hair"
    if "/weapon/" in low or "weapon" in low:
        return "Weapons"
    if "/2_npc/" in low or "/npc" in low or "/monster" in low or "/creature" in low or "_npc/" in low:
        return "NPCs"
    if "/world/" in low or "/prop/" in low or "/env/" in low or "/object/" in low or low.rstrip("/").endswith((".pam", ".pamlod")):
        return "Props"
    if "/1_pc/" in low or "/character/" in low or "/armor/" in low or "/costume/" in low or "/nude/" in low:
        return "Outfits"
    return "Outfits" if low.rstrip("/").endswith(".pac") else "Props"


def _animation_category(path: str) -> str:
    for segment in _RIG_SEGMENT_RE.findall(f"/{path.lower().strip('/')}/"):
        if segment != "1_pc":
            return segment
    return "Animation"


class _AdaptedEntryMapping(Mapping[str, list[Any]]):
    """Lazily adapt archive entry rows per lookup without scanning all entries."""

    def __init__(self, source: Mapping[str, Any] | None) -> None:
        self._source = source or {}
        self._cache: dict[str, list[Any]] = {}

    @staticmethod
    def _adapt_rows(key: str, rows: Any) -> list[Any]:
        adapted: list[Any] = []
        for row in rows or ():
            if hasattr(row, "extension"):
                adapted.append(row)
            else:
                row_path = str(getattr(row, "path", key) or key)
                dot = row_path.rfind(".")
                slash = row_path.rfind("/")
                ext = row_path[dot:].lower() if dot > slash else ""
                adapted.append(
                    SimpleNamespace(
                        path=row_path,
                        extension=ext,
                        size=int(getattr(row, "size", 0) or 0),
                    )
                )
        return adapted

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._cache:
            return self._cache[key]
        raw_rows = self._source.get(key)
        if raw_rows is None:
            return default
        adapted = self._adapt_rows(key, raw_rows)
        self._cache[key] = adapted
        return adapted

    def __getitem__(self, key: str) -> list[Any]:
        if key in self._cache:
            return self._cache[key]
        adapted = self._adapt_rows(key, self._source[key])
        self._cache[key] = adapted
        return adapted

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and (key in self._cache or key in self._source)

    def __iter__(self):
        return iter(self._source)

    def __len__(self) -> int:
        return len(self._source)


def _read_skeleton(path: Path):
    """The skeleton in a loose `.pab`, or None when it has no bones."""

    from cdmw.modding.skeleton_parser import parse_pab

    skeleton = parse_pab(path.read_bytes(), str(path))
    if not getattr(skeleton, "bones", ()):
        return None
    skeleton.path = str(path)
    return skeleton


def _skeleton_with_tracks(clip, skeletons):
    """The skeleton most of ``clip``'s tracks belong to, or None when it moves something else."""

    tracks = {track.name_hash for track in getattr(clip, "tracks", ()) or ()}
    best, most = None, len(tracks) // 2 if tracks else -1
    for skeleton in skeletons:
        shared = len(tracks & {bone.name_hash for bone in skeleton.bones}) if skeleton is not None else -1
        if shared > most:
            best, most = skeleton, shared
    return best


def _bone_slots_in_use(mesh) -> int:
    return len({slot for part in mesh.submeshes for slots, weights in zip(part.bone_indices or (), part.bone_weights or ())
                for slot, weight in zip(slots, weights) if weight > 0})


def _leave_out_weights(mesh) -> None:
    mesh.interchange_skeleton = None
    mesh.interchange_bone_palette = ()
    for submesh in getattr(mesh, "submeshes", ()) or ():
        submesh.interchange_skin = None
        submesh.bone_indices = []
        submesh.bone_weights = []


class ArchiveMeshCatalog:
    """Search archive meshes, complete characters, and animations for Blender."""

    def __init__(
        self,
        bodies,
        *,
        display_names: Mapping[str, str] | Callable[[], Mapping[str, str]] | None = None,
        search_aliases: Mapping[str, str] | Callable[[], Mapping[str, str]] | None = None,
        name_resolver: ItemDisplayNameResolver | None = None,
    ) -> None:
        self.bodies = bodies
        self._display_names = display_names
        self._search_aliases = search_aliases
        self._name_resolver = name_resolver
        self.outfits = OutfitCatalog(bodies, self._worn_items)
        self._lock = threading.Lock()
        self._cached_index_id: int | None = None
        self._cached_rows: tuple[tuple[str, str, str, str, str, str, int], ...] = ()
        self._cached_character_rows: tuple[tuple[str, str, str, str, str, str, int], ...] = ()
        self._cached_animation_rows: tuple[tuple[str, str, str, str, str, str, int], ...] = ()

    def _worn_items(self) -> tuple[WornItem, ...]:
        return self._name_resolver.worn_items() if self._name_resolver is not None else ()

    def set_display_names(
        self,
        display_names: Mapping[str, str] | Callable[[], Mapping[str, str]] | None,
        *,
        search_aliases: Mapping[str, str] | Callable[[], Mapping[str, str]] | None = None,
        name_resolver: ItemDisplayNameResolver | None = None,
    ) -> None:
        with self._lock:
            self._display_names = display_names
            if search_aliases is not None:
                self._search_aliases = search_aliases
            if name_resolver is not None:
                self._name_resolver = name_resolver

    def _display_name_map(self) -> Mapping[str, str]:
        source = self._display_names
        if callable(source):
            try:
                value = source()
                return value if isinstance(value, Mapping) else {}
            except Exception:  # noqa: BLE001 - display names are optional enrichment
                return {}
        return source if isinstance(source, Mapping) else {}

    def _search_alias_map(self) -> Mapping[str, str]:
        source = self._search_aliases
        if callable(source):
            try:
                value = source()
                return value if isinstance(value, Mapping) else {}
            except Exception:  # noqa: BLE001 - aliases are optional enrichment
                return {}
        return source if isinstance(source, Mapping) else {}

    def _resolve_display_name(self, source_path: str, stem: str = "") -> str:
        norm = str(source_path or "").replace("\\", "/").strip("/").lower()
        stem_low = (stem or PurePosixPath(norm).stem).strip().lower()
        display_map = self._display_name_map()
        if display_map:
            raw = str(display_map.get(norm) or (stem_low and display_map.get(stem_low)) or "").strip()
            if raw:
                return format_concise_item_name(raw)
        if self._name_resolver is not None:
            resolved = self._name_resolver.display_name_for(norm or stem_low)
            if resolved:
                return resolved
        return ""

    def status(self) -> dict[str, Any]:
        summary = getattr(self.bodies, "status_summary", None)
        if callable(summary):
            loaded, count = summary()
            return {"archives_loaded": bool(loaded), "archive_entries": int(count)}
        index = self.bodies.index()
        count = 0
        if index is not None:
            try:
                count = len(index)
            except TypeError:
                count = len(getattr(index, "by_path", ()) or ())
        return {"archives_loaded": index is not None, "archive_entries": int(count)}

    def _collect_rows(
        self,
        extensions: tuple[str, ...],
        cache_attr: str,
        category_fn: Callable[[str], str],
        sort_key: Callable[[tuple[str, str, str, str, str, str, int]], Any],
    ) -> tuple[tuple[str, str, str, str, str, str, int], ...] | None:
        index = self.bodies.index()
        if index is None:
            return None
        index_id = id(index)
        with self._lock:
            if self._cached_index_id == index_id:
                cached = getattr(self, cache_attr)
                if cached:
                    return cached
            else:
                self._cached_index_id = index_id
                self._cached_rows = ()
                self._cached_character_rows = ()
                self._cached_animation_rows = ()
        seen: set[str] = set()
        rows: list[tuple[str, str, str, str, str, str, int]] = []
        matching = getattr(index, "matching", None)
        if callable(matching):
            candidates = matching(extensions)
        else:
            candidates = [
                rows_list[0]
                for path, rows_list in getattr(index, "by_path", {}).items()
                if str(path).lower().endswith(extensions) and rows_list
            ]
        for entry in candidates:
            raw_path = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/")
            norm = raw_path.lower()
            if not norm or norm in seen:
                continue
            seen.add(norm)
            slash = norm.rfind("/")
            name = norm[slash + 1:] if slash >= 0 else norm
            dot = name.rfind(".")
            stem = name[:dot] if dot > 0 else name
            ext = name[dot:] if dot > 0 else ""
            category = category_fn(norm)
            hay_base = f"{norm} {category.casefold()}"
            size = int(getattr(entry, "size", 0) or 0)
            rows.append((norm, name, stem, ext, category, hay_base, size))
        rows.sort(key=sort_key)
        packed = tuple(rows)
        with self._lock:
            if self._cached_index_id == index_id:
                setattr(self, cache_attr, packed)
        return packed

    def _mesh_rows(self):
        return self._collect_rows(
            MESH_EXTENSIONS,
            "_cached_rows",
            _mesh_category,
            lambda r: (
                0 if r[3] == ".pac" and "_lod_" not in r[2] else 1 if r[3] == ".pam" else 2,
                0 if "/1_pc/" in r[0] or "/weapon/" in r[0] else 1,
                r[0],
            ),
        )

    def _character_rows(self):
        return self._collect_rows(
            CHARACTER_EXTENSIONS,
            "_cached_character_rows",
            lambda _path: "Character",
            lambda r: (0 if "/1_pc/" in r[0] or "/character/" in r[0] else 1, r[0]),
        )

    def _animation_rows(self):
        return self._collect_rows(
            ANIMATION_EXTENSIONS,
            "_cached_animation_rows",
            _animation_category,
            lambda r: (0 if "/1_pc/" in r[0] else 1, 0 if "_lod" not in r[2] else 1, r[0]),
        )

    def _search_rows(
        self,
        *,
        kind: str,
        rows,
        query: str = "",
        category: str = "all",
        ext: str = "all",
        hide_lods: bool = False,
        limit: int = 80,
    ) -> dict[str, Any]:
        if rows is None:
            return {
                "kind": kind,
                "category": str(category or "all"),
                "query": str(query or ""),
                "ext": str(ext or "all"),
                "total": 0,
                "results": [],
                "error": "Load the game archives in CDMW first.",
            }
        wanted_ext = str(ext or "all").strip().lower()
        if wanted_ext not in {"", "all", "*"} and not wanted_ext.startswith("."):
            wanted_ext = f".{wanted_ext}"
        has_ext = wanted_ext not in {"", "all", "*"}
        wanted_cat = str(category or "all").strip().lower()
        has_cat = wanted_cat not in {"", "all", "*"}
        wanted_cat_singular = wanted_cat.rstrip("s") if has_cat else ""
        skip_lods = bool(hide_lods) and wanted_ext != ".pamlod"
        tokens = tokenize(query)
        explicit_display = self._display_name_map()
        explicit_alias = self._search_alias_map()
        resolver = self._name_resolver
        if resolver is not None:
            res_display, res_alias = resolver.search_maps()
        else:
            res_display, res_alias = {}, {}
        cap = max(1, min(int(limit or 80), 200))

        def display_for(norm_path: str, stem: str) -> str:
            if explicit_display:
                raw = str(explicit_display.get(norm_path) or explicit_display.get(stem) or "").strip()
                if raw:
                    return format_concise_item_name(raw)
            if res_display:
                raw = res_display.get(norm_path) or res_display.get(stem)
                if raw:
                    return raw
            return ""

        def alias_for(norm_path: str, stem: str) -> str:
            if explicit_alias:
                raw = str(explicit_alias.get(norm_path) or explicit_alias.get(stem) or "").strip()
                if raw:
                    return raw
            if res_alias:
                raw = res_alias.get(norm_path) or res_alias.get(stem)
                if raw:
                    return raw
            return ""

        def row_matches_filters(stem: str, row_ext: str, row_cat: str) -> bool:
            if has_ext and row_ext != wanted_ext:
                return False
            if skip_lods and (row_ext == ".pamlod" or "_lod_" in stem or ("_lod" in stem and row_ext == ".pac")):
                return False
            if has_cat:
                cat_low = row_cat.lower()
                if cat_low != wanted_cat and cat_low.rstrip("s") != wanted_cat_singular:
                    return False
            return True

        def pack_row(norm: str, name: str, stem: str, row_ext: str, category: str, disp: str, size: int) -> dict[str, Any]:
            return {
                "path": norm,
                "name": name,
                "stem": stem,
                "display_name": disp,
                "ext": row_ext,
                "category": category,
                "size": size,
            }

        if not tokens:
            total = 0
            results: list[dict[str, Any]] = []
            for r in rows:
                if not row_matches_filters(r[2], r[3], r[4]):
                    continue
                total += 1
                if len(results) < cap:
                    results.append(pack_row(r[0], r[1], r[2], r[3], r[4], display_for(r[0], r[2]), r[6]))
            return {
                "kind": kind,
                "category": str(category or "all"),
                "query": str(query or ""),
                "ext": str(ext or "all"),
                "total": total,
                "results": results,
                "error": "",
            }

        scored: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
        for norm, name, stem, row_ext, row_cat, hay_base, size in rows:
            if not row_matches_filters(stem, row_ext, row_cat):
                continue
            disp: str | None = None
            alias: str | None = None
            disp_cf = ""
            alias_cf = ""
            matched = True
            for qt in tokens:
                if qt in hay_base:
                    continue
                if disp is None:
                    disp = display_for(norm, stem)
                    disp_cf = disp.casefold() if disp else ""
                if disp_cf and qt in disp_cf:
                    continue
                if alias is None:
                    alias = alias_for(norm, stem)
                    alias_cf = alias.casefold() if alias else ""
                if alias_cf and qt in alias_cf:
                    continue
                matched = False
                break
            if not matched:
                continue
            if disp is None:
                disp = display_for(norm, stem)
            if alias is None:
                alias = alias_for(norm, stem)
            disp_tokens = tokenize(disp) if disp else ()
            alias_tokens = tokenize(alias) if alias else ()
            exact_disp = (
                0
                if (
                    (disp and all(any(dt.startswith(qt) for dt in disp_tokens) for qt in tokens))
                    or (alias and all(any(at.startswith(qt) for at in alias_tokens) for qt in tokens))
                )
                else 1
            )
            exact_stem = 0 if all(qt in stem for qt in tokens) else 1
            non_lod = 0 if "_lod" not in stem and row_ext != ".pamlod" else 1
            scored.append((
                (exact_disp, exact_stem + non_lod, norm),
                pack_row(norm, name, stem, row_ext, row_cat, disp, size),
            ))
        scored.sort(key=lambda item: item[0])
        return {
            "kind": kind,
            "category": str(category or "all"),
            "query": str(query or ""),
            "ext": str(ext or "all"),
            "total": len(scored),
            "results": [item[1] for item in scored[:cap]],
            "error": "",
        }

    def search_meshes(
        self,
        query: str = "",
        *,
        ext: str = "all",
        category: str = "all",
        hide_lods: bool = False,
        limit: int = 80,
    ) -> dict[str, Any]:
        return self._search_rows(
            kind="mesh",
            rows=self._mesh_rows(),
            query=query,
            category=category,
            ext=ext,
            hide_lods=hide_lods,
            limit=limit,
        )

    def search_outfits(self, query: str = "", *, limit: int = 80) -> dict[str, Any]:
        """Whole outfits and single worn items by their in-game name."""

        if self.bodies.index() is None:
            return {"kind": "outfit", "category": "sets", "query": str(query or ""), "ext": "all", "total": 0,
                    "results": [], "error": "Load the game archives in CDMW first."}
        return self.outfits.search(query, limit=limit)

    def outfit_pieces(self, path: str, *, body: str = "") -> tuple[str, list[dict[str, str]]]:
        """The outfit's name and the archive models Blender should pull for it."""

        outfit, models = self.outfits.models(path, body=body)
        return outfit.name, [{"kind": "mesh", "path": model, "name": PurePosixPath(model).name, "item_name": item.name}
                             for model, item in models]

    def _outfits_first(self, found: dict[str, Any], query: str) -> dict[str, Any]:
        """Put the outfits a search names in front of the files it finds."""

        if found.get("error") or not str(query or "").strip():
            return found
        outfits = [row for row in self.outfits.search(query)["results"] if len(row["slots"]) > 1][:_OUTFITS_IN_FRONT]
        return {**found, "results": [*outfits, *found["results"]], "total": found["total"] + len(outfits)}

    def search_characters(self, query: str = "", *, limit: int = 80) -> dict[str, Any]:
        return self._search_rows(kind="character", rows=self._character_rows(), query=query, ext=".app_xml", limit=limit)

    def search_animations(self, query: str = "", *, hide_lods: bool = False, limit: int = 80) -> dict[str, Any]:
        return self._search_rows(
            kind="animation",
            rows=self._animation_rows(),
            query=query,
            ext=".paa",
            hide_lods=hide_lods,
            limit=limit,
        )

    def search_assets(
        self,
        query: str = "",
        *,
        kind: str = "mesh",
        category: str = "all",
        ext: str = "all",
        hide_lods: bool = True,
        limit: int = 80,
    ) -> dict[str, Any]:
        cat = str(category or "all").strip().lower()
        if kind == "outfit" or cat == "sets":
            return self.search_outfits(query, limit=limit)
        if kind == "character" or cat == "characters":
            return self.search_characters(query, limit=limit)
        if kind == "animation" or cat == "animations":
            return self.search_animations(query, hide_lods=hide_lods, limit=limit)
        found = self.search_meshes(query, ext=ext, category=cat, hide_lods=hide_lods, limit=limit)
        return self._outfits_first(found, query) if cat == "all" and str(ext or "all") == "all" else found

    def _resolve_skeleton(self, entry, index, raw_bytes: bytes):
        from cdmw.core.skeleton_resolver import resolve_skeleton_for_model
        from cdmw.modding.mesh_parser import resolve_pac_bone_palette
        from cdmw.modding.skeleton_parser import parse_pab

        by_path = getattr(index, "by_path", None) or {}
        by_basename = getattr(index, "by_basename", None)
        if by_basename is None:
            by_basename = {}
            for p, rows in by_path.items():
                base = str(p).rsplit("/", 1)[-1].lower()
                by_basename.setdefault(base, []).extend(rows)

        skel_entry, _report = resolve_skeleton_for_model(
            entry,
            archive_entries_by_normalized_path=by_path,
            archive_entries_by_basename=by_basename,
            pac_data=raw_bytes,
            read_entry_data=self.bodies.read,
        )
        if skel_entry is None:
            return None, ()
        parse_cached = getattr(self.bodies, "parse_cached_skeleton", None)
        if callable(parse_cached):
            skeleton = parse_cached(skel_entry)
        else:
            skel_bytes = self.bodies.read(skel_entry)
            skeleton = parse_pab(skel_bytes, str(skel_entry.path or ""))
            if not getattr(skeleton, "bones", ()):
                skeleton = None
            else:
                skeleton.path = str(skel_entry.path or "")
        if skeleton is None:
            return None, ()
        palette = tuple(resolve_pac_bone_palette(raw_bytes, skeleton))
        return skeleton, palette

    def _same_named_entries(self, name: str) -> list[Any]:
        """The game files a loose file called ``name`` can come from."""

        index = self.bodies.index()
        if index is None:
            return []
        name = name.lower()
        by_basename = getattr(index, "by_basename", None)
        if by_basename is not None:
            return list(by_basename.get(name) or ())
        return [rows[0] for path, rows in (getattr(index, "by_path", None) or {}).items()
                if rows and str(path).lower().rsplit("/", 1)[-1] == name]

    def _player_rigs(self, path: str) -> list[Any]:
        """The player skeletons, the one ``path`` names (``cd_phw_...`` or ``.../2_phw/...``) first."""

        from .bodies import SKELETON_FOLDERS

        words = set(re.split(r"[^a-z]+", str(path).lower()))
        named = {skeleton for body, skeleton in SKELETON_FOLDERS.items() if body.split("_", 1)[-1] in words}
        rigs = sorted(self.bodies.player_rigs(), key=lambda rig: rig not in named and rig.split("_", 1)[-1] not in words)
        found = [self.bodies.rig_skeleton(rig)[0] for rig in rigs]
        return [skeleton for skeleton in found if skeleton is not None]

    def _fitting_skeleton(self, raw_bytes: bytes, source_path: str, *, local_dir: Path | None = None):
        """A skeleton that has every bone this `.pac` is bound to, with the file's slots on it.

        A file outside the archives says nothing about its skeleton. One that lacks
        a bone gives every vertex group a wrong name, so it is better to have none.
        """

        from cdmw.modding.mesh_parser import resolve_pac_bone_palette

        def neighbours():
            for folder in (local_dir, local_dir.parent) if local_dir is not None else ():
                for path in sorted(folder.glob("*.pab")):
                    yield _read_skeleton(path)

        def candidates():
            yield from neighbours()
            index = self.bodies.index()
            for entry in self._same_named_entries(Path(source_path).name)[:8]:
                yield self._resolve_skeleton(entry, index, raw_bytes)[0]
            yield from self._player_rigs(source_path)

        for skeleton in candidates():
            palette = tuple(resolve_pac_bone_palette(raw_bytes, skeleton)) if skeleton is not None else ()
            if palette:
                return skeleton, palette
        return None, ()

    def _attach_preview_core_textures(self, entry, mesh, work_dir: Path) -> bool:
        """Bind Preview Core layered material graphs onto submeshes when native core is available."""

        from cdmw.services.mesh_export_materials import attach_preview_core_materials

        return attach_preview_core_materials(entry, mesh, work_dir, bodies=self.bodies)

    def _attach_pac_xml_textures(self, entry, mesh, index, tex_dir: Path) -> None:
        """Best-effort texture extraction from `.pac_xml` so Blender shows PBR materials."""

        from cdmw.services.mesh_export_materials import attach_pac_xml_fallback_textures

        attach_pac_xml_fallback_textures(entry, mesh, tex_dir, bodies=self.bodies)

    def _attach_mesh_textures(self, entry, mesh, index, work_dir: Path, tex_dir: Path) -> None:
        """Bind Preview Core textures when possible, falling back to `.pac_xml` for unbound parts."""

        from cdmw.services.mesh_export_materials import attach_layered_archive_materials

        attach_layered_archive_materials(entry, mesh, work_dir=work_dir, tex_dir=tex_dir, bodies=self.bodies)

    def resolve_mesh_for_bridge(
        self,
        path: str,
        *,
        work_dir: Path,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | str:
        """Read-only parse + tagged GLB build for one archive mesh path."""

        opts = dict(options or {})
        load_textures = bool(opts.get("load_textures", False))
        load_skeleton = bool(opts.get("load_skeleton", True))
        load_poses = bool(opts.get("load_poses", True)) and load_skeleton
        index = self.bodies.index()
        if index is None:
            return "Load the game archives in CDMW first."
        norm = str(path or "").replace("\\", "/").strip("/").lower()
        entry = self.bodies.entry(norm)
        if entry is None:
            return f"{path} was not found in the loaded archives."
        raw_bytes = self.bodies.read(entry)
        if not raw_bytes:
            return f"{entry.path} is empty or could not be read."

        return self._build_mesh_bridge_payload(
            raw_bytes,
            source_path=str(entry.path),
            entry=entry,
            index=index,
            work_dir=work_dir,
            load_textures=load_textures,
            texture_max_dimension=_pull_texture_limit(opts),
            load_skeleton=load_skeleton,
            load_poses=load_poses,
            copy=copy_number(opts),
            item_name=_item_name(opts),
        )

    def _build_mesh_bridge_payload(
        self,
        raw_bytes: bytes,
        *,
        source_path: str,
        entry=None,
        index=None,
        work_dir: Path,
        load_textures: bool = False,
        texture_max_dimension: int = 0,
        load_skeleton: bool = True,
        load_poses: bool = True,
        local_dir: Path | None = None,
        copy: int = 0,
        item_name: str = "",
    ) -> dict[str, Any]:
        from cdmw.blender_addon.cdmw_blender_bridge.core.names import friendly_name
        from cdmw.modding.mesh_glb_interchange import export_glb
        from cdmw.services.mesh_interchange_export import _strip_submesh_textures
        from cdmw.services.mesh_service import MeshService

        norm = str(source_path or "").replace("\\", "/").strip().lower()
        mesh = MeshService().load_mesh_bytes(raw_bytes, source_path, run_roundtrip=False)
        skeleton = None
        palette: tuple[int, ...] = ()
        poses: dict[str, Any] | None = None
        rig_missing = weights_omitted = False
        if norm.endswith(".pac") and load_skeleton:
            if entry is not None and index is not None:
                skeleton, palette = self._resolve_skeleton(entry, index, raw_bytes)
            if skeleton is None:
                skeleton, palette = self._fitting_skeleton(raw_bytes, source_path, local_dir=local_dir)
            if skeleton is None:
                # Its weights stay in CDMW and are kept when the piece comes back.
                rig_missing = _bone_slots_in_use(mesh) > 1
                _leave_out_weights(mesh)
                weights_omitted = True
            else:
                mesh.interchange_skeleton = skeleton
                if palette:
                    mesh.interchange_bone_palette = palette
                if load_poses:
                    try:
                        poses = self.bodies.pose_source()(skeleton).payload()
                    except Exception:  # noqa: BLE001 - poses are preview-only
                        poses = None
        elif not load_skeleton:
            _leave_out_weights(mesh)
            weights_omitted = norm.endswith(".pac")
        if load_textures and entry is not None and index is not None and norm.endswith(MESH_EXTENSIONS):
            self._attach_mesh_textures(entry, mesh, index, Path(work_dir), Path(work_dir) / "tex_cache")
        elif not load_textures:
            for submesh in getattr(mesh, "submeshes", ()) or ():
                _strip_submesh_textures(submesh)
        if norm.endswith(MESH_EXTENSIONS):
            from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

            attach_archive_game_material_provenance(
                entry,
                mesh,
                bodies=self.bodies,
                local_dir=local_dir,
                source_path=source_path,
            )

        asset_id = make_asset_id(source_path)
        stem = PurePosixPath(norm).stem or "mesh"
        display_name = item_name or self._resolve_display_name(source_path, stem)
        if copy:
            # Its own id keeps the copy apart from the first one in Blender and when it comes back.
            asset_id = f"{asset_id}-c{copy}"
            display_name = f"{display_name or friendly_name(stem)} ({copy})"
        export_dir = Path(work_dir) / "pulled" / asset_id
        exported = export_glb(
            mesh,
            export_dir,
            name=asset_id,
            skeleton=skeleton,
            bone_palette=palette or None,
            texture_max_dimension=texture_max_dimension,
        )
        glb_path = Path(exported[0])
        sidecar_path = Path(exported[1])
        part_facts = (
            pac_part_facts(mesh, raw_bytes)
            if norm.endswith(".pac")
            else [{"normal_space": normal_space_for_submesh(part)} for part in mesh.submeshes]
        )
        sync_normal_space_from_sidecar(sidecar_path, part_facts)
        for fact in part_facts:
            fact["piece"] = asset_id
            fact["piece_stem"] = stem
            if display_name:
                fact["piece_display_name"] = display_name
            if weights_omitted:
                fact["weights_omitted"] = True
                fact["skinned"] = False
                fact["palette"] = []
        prepared = prepare_asset_glb(
            glb_path.read_bytes(),
            asset_id=asset_id,
            stem=stem,
            part_facts=part_facts,
            display_name=display_name,
        )
        return {
            "asset_id": asset_id,
            "stem": stem,
            "display_name": display_name,
            "source_path": source_path,
            "prepared": prepared,
            "sidecar": sidecar_path,
            "poses": poses,
            "rig_missing": rig_missing,
        }

    def resolve_local_file_for_bridge(
        self,
        file_path: str,
        *,
        work_dir: Path,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | str:
        """Read-only load of a local `.pac`/`.pam`/`.pamlod`/`.paa`/`.cdmw` file for Blender."""

        import zipfile

        opts = dict(options or {})
        load_textures = bool(opts.get("load_textures", False))
        load_skeleton = bool(opts.get("load_skeleton", True))
        load_poses = bool(opts.get("load_poses", True)) and load_skeleton
        target = Path(str(file_path or "").strip())
        if not target.is_file():
            return f"File does not exist: {target}"
        ext = target.suffix.lower()
        models = 1

        if ext == ".cdmw":
            models = 0
            extract_dir = Path(work_dir) / "local_cdmw" / make_asset_id(str(target))
            extract_dir.mkdir(parents=True, exist_ok=True)
            chosen: Path | None = None
            try:
                max_member_bytes = 256 * 1024 * 1024
                max_total_bytes = 512 * 1024 * 1024
                total_bytes = 0
                with zipfile.ZipFile(target, "r") as zf:
                    extract_root = extract_dir.resolve()
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        member = info.filename
                        normalized = member.replace("\\", "/")
                        m_low = normalized.lower()
                        if m_low.endswith((".pac", ".pam", ".pamlod", ".paa")):
                            if normalized.startswith(("/", "\\")):
                                raise ValueError(f"Unsafe zip member path: {member}")
                            rel_parts = [p for p in PurePosixPath(normalized).parts if p not in ("", ".")]
                            if (
                                not rel_parts
                                or ".." in rel_parts
                                or any(part.startswith("/") or ":" in part for part in rel_parts)
                            ):
                                raise ValueError(f"Unsafe zip member path: {member}")
                            if info.file_size > max_member_bytes:
                                raise ValueError(f"Zip member exceeds size limit: {member}")
                            out_file = (extract_root / Path(*rel_parts)).resolve()
                            if not out_file.is_relative_to(extract_root):
                                raise ValueError(f"Zip member escapes extract folder: {member}")
                            out_file.parent.mkdir(parents=True, exist_ok=True)
                            member_bytes = 0
                            with zf.open(info, "r") as src_stream, out_file.open("wb") as dst_stream:
                                while True:
                                    chunk = src_stream.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    member_bytes += len(chunk)
                                    total_bytes += len(chunk)
                                    if member_bytes > max_member_bytes or total_bytes > max_total_bytes:
                                        raise ValueError(f"Zip member exceeds size limit: {member}")
                                    dst_stream.write(chunk)
                            models += not m_low.endswith(".paa")
                            if chosen is None or (chosen.suffix.lower() != ".pac" and m_low.endswith(".pac")):
                                chosen = out_file
            except Exception as exc:  # noqa: BLE001
                return f"Could not read {target.name}: {exc}"
            if chosen is None:
                return f"No .pac, .pam, or .paa asset was found inside {target.name}."
            target = chosen
            ext = target.suffix.lower()

        raw_bytes = target.read_bytes()
        if ext == ".paa":
            from tools.paa_motion import parse_paa
            from tools.paa_motion.gltf import write_glb
            from tools.paa_motion.timing import last_timeline_frame

            clip = parse_paa(raw_bytes, name=target.stem)
            skeleton = _skeleton_with_tracks(
                clip, (_read_skeleton(path) for folder in (target.parent, target.parent.parent)
                       for path in sorted(folder.glob("*.pab"))))
            for entry in self._same_named_entries(target.name)[:8] if skeleton is None else ():
                skeleton = self._find_skeleton_for_animation(str(entry.path).replace("\\", "/").strip("/").lower(), clip)
                if skeleton is not None:
                    break
            if skeleton is None:
                skeleton = _skeleton_with_tracks(clip, self._player_rigs(target.name))
            if skeleton is None:
                return (f"CDMW found no skeleton that {target.name} moves. "
                        "Put its .pab file in the same folder, or load the game archives.")
            asset_id = make_asset_id(str(target))
            out_dir = Path(work_dir) / "pulled_anim" / asset_id
            out_dir.mkdir(parents=True, exist_ok=True)
            glb_path = out_dir / "animation.glb"
            write_glb(glb_path, skeleton, clip, name=target.stem, armature=True)
            return {
                "kind": "pulled_animation",
                "asset_id": asset_id,
                "stem": target.stem,
                "clip_name": target.stem,
                "source_path": str(target),
                "skeleton_path": str(getattr(skeleton, "path", "") or ""),
                "glb_path": glb_path,
                "frame_start": 0,
                "frame_end": last_timeline_frame(clip),
            }

        if ext in MESH_EXTENSIONS:
            index = self.bodies.index()
            payload = self._build_mesh_bridge_payload(
                raw_bytes,
                source_path=str(target),
                entry=None,
                index=index,
                work_dir=work_dir,
                load_textures=load_textures,
                texture_max_dimension=_pull_texture_limit(opts),
                load_skeleton=load_skeleton,
                load_poses=load_poses,
                local_dir=target.parent,
            )
            payload["kind"] = "pulled_mesh"
            payload["models_in_file"] = models
            return payload

        return f"Unsupported local file format: {ext or target.name}."

    def _resolve_character_pac_entries(self, entry, index, xml_text: str) -> list[Any]:
        import xml.etree.ElementTree as ET
        from cdmw.core.appearance_composite import _parse_appearance_prefabs, _resolve_component

        by_path = getattr(index, "by_path", None) or {}
        by_basename = getattr(index, "by_basename", None)
        if by_basename is not None:
            adapted_by_path: Mapping[str, list[Any]] = _AdaptedEntryMapping(by_path)
            adapted_by_base: Mapping[str, list[Any]] = _AdaptedEntryMapping(by_basename)
        else:
            adapted_by_path_dict: dict[str, list[Any]] = {}
            adapted_by_base_dict: dict[str, list[Any]] = {}
            for norm_path, rows in by_path.items():
                adapted_rows = _AdaptedEntryMapping._adapt_rows(str(norm_path), rows)
                if adapted_rows:
                    key = str(norm_path).replace("\\", "/").strip("/").lower()
                    adapted_by_path_dict[key] = adapted_rows
                    base = key.rsplit("/", 1)[-1]
                    adapted_by_base_dict.setdefault(base, []).extend(adapted_rows)
            adapted_by_path = adapted_by_path_dict
            adapted_by_base = adapted_by_base_dict

        appearance_adapter = entry
        if not hasattr(appearance_adapter, "extension"):
            appearance_adapter = SimpleNamespace(
                path=str(getattr(entry, "path", "") or ""),
                extension=".app_xml",
                size=int(getattr(entry, "size", 0) or 0),
            )

        collected: list[Any] = []
        seen_paths: set[str] = set()

        def _add_candidate(candidate) -> None:
            raw_p = str(getattr(candidate, "path", "") or "").replace("\\", "/").strip("/")
            low_p = raw_p.lower()
            if not low_p.endswith(".pac") or low_p in seen_paths:
                return
            seen_paths.add(low_p)
            resolved_entry = self.bodies.entry(low_p) or candidate
            collected.append(resolved_entry)

        for prefab in _parse_appearance_prefabs(xml_text):
            comp = _resolve_component(
                appearance_adapter,
                section=str(prefab.section or ""),
                prefab_name=str(prefab.name or ""),
                attributes=dict(prefab.attributes or {}),
                path_index=adapted_by_path,
                basename_index=adapted_by_base,
            )
            models = list(comp.resolved_model_entries)
            non_lod = [m for m in models if "_lod_" not in PurePosixPath(str(m.path)).stem.lower()]
            for m in non_lod or models:
                _add_candidate(m)

        # Fallback: direct `.pac` or prefab references anywhere in XML attributes/text.
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            try:
                root = ET.fromstring(f"<Root>{xml_text}</Root>")
            except ET.ParseError:
                root = None
        if root is not None:
            app_dir = str(PurePosixPath(str(entry.path).replace("\\", "/").strip("/").lower()).parent)
            for elem in root.iter():
                values = list(elem.attrib.values())
                if elem.text and elem.text.strip():
                    values.append(elem.text.strip())
                for raw_val in values:
                    val = str(raw_val or "").replace("\\", "/").strip().strip("/")
                    if not val:
                        continue
                    low_val = val.lower()
                    candidates_to_try = [low_val]
                    if not low_val.endswith(".pac") and "/" not in low_val:
                        candidates_to_try.append(f"{low_val}.pac")
                    if app_dir and app_dir != ".":
                        candidates_to_try.append(f"{app_dir}/{low_val}")
                        if not low_val.endswith(".pac"):
                            candidates_to_try.append(f"{app_dir}/{low_val}.pac")
                    for cand in candidates_to_try:
                        found = self.bodies.entry(cand)
                        if found is not None:
                            _add_candidate(found)
                        else:
                            for row in adapted_by_base.get(PurePosixPath(cand).name.lower(), ()):
                                if "_lod_" not in PurePosixPath(str(row.path)).stem.lower():
                                    _add_candidate(row)
        non_lod_all = [c for c in collected if "_lod_" not in PurePosixPath(str(c.path)).stem.lower()]
        return non_lod_all or collected

    def resolve_character_for_bridge(
        self,
        path: str,
        *,
        work_dir: Path,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | str:
        """Read-only parse + fused multi-part GLB build for an `.app_xml` character preset."""

        opts = dict(options or {})
        load_textures = bool(opts.get("load_textures", False))
        load_skeleton = bool(opts.get("load_skeleton", True))
        load_poses = bool(opts.get("load_poses", True)) and load_skeleton
        index = self.bodies.index()
        if index is None:
            return "Load the game archives in CDMW first."
        norm = str(path or "").replace("\\", "/").strip("/").lower()
        entry = self.bodies.entry(norm)
        if entry is None:
            return f"{path} was not found in the loaded archives."
        xml_bytes = self.bodies.read(entry)
        if not xml_bytes:
            return f"{entry.path} is empty or could not be read."
        xml_text = xml_bytes.decode("utf-8", errors="replace")
        comp_entries = self._resolve_character_pac_entries(entry, index, xml_text)
        if not comp_entries:
            return f"No character mesh components (.pac) were resolved in {entry.path}."

        from cdmw.modding.mesh_glb_interchange import export_glb
        from cdmw.modding.mesh_parser import resolve_pac_bone_palette
        from cdmw.services.mesh_interchange_export import _strip_submesh_textures
        from cdmw.services.mesh_service import MeshService

        service = MeshService()
        char_stem = PurePosixPath(norm).stem or "character"
        char_id = make_asset_id(str(entry.path))

        loaded_parts: list[tuple[Any, bytes, Any]] = []
        shared_skeleton = None
        for comp_entry in comp_entries:
            comp_bytes = self.bodies.read(comp_entry)
            if not comp_bytes:
                continue
            comp_path = str(comp_entry.path)
            mesh = service.load_mesh_bytes(comp_bytes, comp_path, run_roundtrip=False)
            if load_skeleton and shared_skeleton is None:
                skel, _pal = self._resolve_skeleton(comp_entry, index, comp_bytes)
                if skel is not None:
                    shared_skeleton = skel
            loaded_parts.append((comp_entry, comp_bytes, mesh))

        if not loaded_parts:
            return f"Could not read any character components from {entry.path}."
        for comp_entry, comp_bytes, _mesh in loaded_parts if load_skeleton and shared_skeleton is None else ():
            shared_skeleton, _pal = self._fitting_skeleton(comp_bytes, str(comp_entry.path))
            if shared_skeleton is not None:
                break

        rig_missing = False
        tex_dir = Path(work_dir) / "tex_cache"
        prepared_list = []
        sidecars: dict[str, Path] = {}
        asset_sources: dict[str, str] = {}
        asset_stems: dict[str, str] = {}
        texture_max_dimension = _pull_texture_limit(opts)
        for comp_entry, comp_bytes, mesh in loaded_parts:
            comp_path = str(comp_entry.path)
            asset_id = make_asset_id(comp_path)
            comp_stem = PurePosixPath(comp_path.replace("\\", "/")).stem or "piece"
            comp_display_name = self._resolve_display_name(comp_path, comp_stem)
            palette: tuple[int, ...] = ()
            if load_skeleton and shared_skeleton is not None:
                mesh.interchange_skeleton = shared_skeleton
                palette = tuple(resolve_pac_bone_palette(comp_bytes, shared_skeleton))
                if palette:
                    mesh.interchange_bone_palette = palette
            else:
                rig_missing |= load_skeleton
                _leave_out_weights(mesh)
            if load_textures:
                self._attach_mesh_textures(comp_entry, mesh, index, Path(work_dir), tex_dir)
            else:
                for submesh in getattr(mesh, "submeshes", ()) or ():
                    _strip_submesh_textures(submesh)
            from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

            attach_archive_game_material_provenance(
                comp_entry,
                mesh,
                bodies=self.bodies,
                source_path=comp_path,
            )
            export_dir = Path(work_dir) / "pulled" / char_id / asset_id
            exported = export_glb(
                mesh,
                export_dir,
                name=asset_id,
                skeleton=mesh.interchange_skeleton,
                bone_palette=palette or None,
                texture_max_dimension=texture_max_dimension,
            )
            glb_path = Path(exported[0])
            sidecar_path = Path(exported[1])
            facts = pac_part_facts(mesh, comp_bytes)
            sync_normal_space_from_sidecar(sidecar_path, facts)
            for fact in facts:
                fact["piece"] = asset_id
                fact["piece_stem"] = comp_stem
                fact["character_stem"] = char_stem
                if comp_display_name:
                    fact["piece_display_name"] = comp_display_name
                if mesh.interchange_skeleton is None:
                    fact["weights_omitted"] = True
                    fact["skinned"] = False
                    fact["palette"] = []
            prepared = prepare_asset_glb(
                glb_path.read_bytes(),
                asset_id=asset_id,
                stem=comp_stem,
                part_facts=facts,
                display_name=comp_display_name,
            )
            prepared_list.append(prepared)
            sidecars[asset_id] = sidecar_path
            asset_sources[asset_id] = comp_path
            asset_stems[asset_id] = comp_stem

        poses: dict[str, Any] | None = None
        if load_skeleton and load_poses and shared_skeleton is not None:
            try:
                poses = self.bodies.pose_source()(shared_skeleton).payload()
            except Exception:  # noqa: BLE001 - poses are preview-only
                poses = None

        char_display_name = self._resolve_display_name(str(entry.path), char_stem)
        return {
            "character_stem": char_stem,
            "display_name": char_display_name,
            "source_path": str(entry.path),
            "prepared": prepared_list,
            "sidecars": sidecars,
            "asset_sources": asset_sources,
            "asset_stems": asset_stems,
            "poses": poses,
            "rig_missing": rig_missing,
        }

    def _find_skeleton_for_animation(self, norm_path: str, clip=None):
        from cdmw.modding.skeleton_parser import parse_pab
        from .bodies import CHARACTER_RIGS

        markers: list[str] = []
        padded = f"/{norm_path}/"
        for rig in CHARACTER_RIGS.values():
            if f"/{rig}/" in padded or rig in norm_path:
                if rig not in markers:
                    markers.append(rig)
        for seg in _RIG_SEGMENT_RE.findall(padded):
            if seg != "1_pc" and seg not in markers:
                markers.append(seg)

        parse_cached = getattr(self.bodies, "parse_cached_skeleton", None)
        for rig in markers:
            skel, _err = self.bodies.rig_skeleton(rig)
            if skel is not None:
                return skel
            pab_candidates = sorted(
                p for p in self.bodies.paths_under("character/model/", ".pab")
                if f"/{rig}/" in f"/{p}/"
            )
            for cand in pab_candidates:
                entry = self.bodies.entry(cand)
                if entry is not None:
                    if callable(parse_cached):
                        skel = parse_cached(entry)
                    else:
                        parsed = parse_pab(self.bodies.read(entry), str(entry.path))
                        if getattr(parsed, "bones", ()):
                            parsed.path = str(entry.path)
                            skel = parsed
                        else:
                            skel = None
                    if skel is not None:
                        return skel

        # Walk up folders near the animation for any `.pab`, then try the player skeletons.
        parent = PurePosixPath(norm_path).parent
        while str(parent) not in {"", "."}:
            pabs = sorted(self.bodies.paths_under(f"{parent}/", ".pab"))
            for cand in pabs:
                entry = self.bodies.entry(cand)
                if entry is not None:
                    if callable(parse_cached):
                        skel = parse_cached(entry)
                    else:
                        parsed = parse_pab(self.bodies.read(entry), str(entry.path))
                        if getattr(parsed, "bones", ()):
                            parsed.path = str(entry.path)
                            skel = parsed
                        else:
                            skel = None
                    if skel is not None:
                        return skel
            parent = parent.parent
        return _skeleton_with_tracks(clip, self._player_rigs(norm_path))

    def resolve_animation_for_bridge(self, path: str, *, work_dir: Path) -> dict[str, Any] | str:
        """Read-only `.paa` parse + `.glb` bake against the matching `.pab` skeleton."""

        from tools.paa_motion import parse_paa
        from tools.paa_motion.gltf import write_glb
        from tools.paa_motion.timing import last_timeline_frame

        index = self.bodies.index()
        if index is None:
            return "Load the game archives in CDMW first."
        norm = str(path or "").replace("\\", "/").strip("/").lower()
        entry = self.bodies.entry(norm)
        if entry is None:
            return f"{path} was not found in the loaded archives."
        raw_bytes = self.bodies.read(entry)
        if not raw_bytes:
            return f"{entry.path} is empty or could not be read."
        stem = PurePosixPath(norm).stem or "animation"
        clip = parse_paa(raw_bytes, name=stem)
        skeleton = self._find_skeleton_for_animation(norm, clip)
        if skeleton is None:
            return f"CDMW found no skeleton that {PurePosixPath(norm).name} moves."

        asset_id = make_asset_id(str(entry.path))
        out_dir = Path(work_dir) / "pulled_anim" / asset_id
        out_dir.mkdir(parents=True, exist_ok=True)
        glb_path = out_dir / "animation.glb"
        write_glb(glb_path, skeleton, clip, name=stem, armature=True)
        return {
            "asset_id": asset_id,
            "stem": stem,
            "clip_name": stem,
            "source_path": str(entry.path),
            "skeleton_path": str(getattr(skeleton, "path", "") or ""),
            "glb_path": glb_path,
            "frame_start": 0,
            "frame_end": last_timeline_frame(clip),
        }


__all__ = [
    "ANIMATION_EXTENSIONS",
    "ArchiveMeshCatalog",
    "CHARACTER_EXTENSIONS",
    "MESH_EXTENSIONS",
    "make_asset_id",
    "tokenize",
]
