"""Item display-name & search-alias resolution for Blender Bridge from CDMW's item catalogue.

Reads CDMW's already-built ``item-catalog-v*.json`` (off the UI thread) and
optionally merges live in-memory item-name maps from the UI session. Never
touches game archives directly and has no Qt dependency.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .outfits import WornItem, parse_worn_items

MAX_CATALOG_BYTES = 128 * 1024 * 1024
_MAX_ALIAS_CHARS = 2048
_NEGATIVE_CACHE_TTL_SECONDS = 2.0

_SLOT_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("_ub_acc_", "_ubacc_"), "Upper Acc"),
    (("_ub_",), "Upper"),
    (("_lb_",), "Lower"),
    (("_cloak_",), "Cloak"),
    (("_hel_", "_helmet_", "_head_"), "Head"),
    (("_hand_", "_gloves_", "_glove_"), "Hands"),
    (("_shoes_", "_boots_", "_boot_", "_foot_"), "Feet"),
    (("_sho_", "_shoulder_"), "Shoulders"),
    (("_hair_",), "Hair"),
    (("_shield_",), "Shield"),
    (("_l_",), "L"),
    (("_r_",), "R"),
)


def _truncate_text(text: str, max_len: int) -> str:
    value = str(text or "").strip()
    if max_len <= 0 or len(value) <= max_len:
        return value
    if max_len <= 3:
        return value[:max_len]
    return value[: max_len - 3].rstrip() + "..."


def format_concise_item_name(raw: object, *, max_len: int = 72) -> str:
    """Format a raw or slash-joined item display name concisely for UI/Outliner/mailbox use."""

    text = str(raw or "").strip()
    if not text:
        return ""
    unique: list[str] = []
    seen: set[str] = set()
    for part in text.split(" / "):
        cleaned = " ".join(part.split()).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(cleaned)
    if not unique:
        return ""
    if len(unique) == 1:
        return _truncate_text(unique[0], max_len)
    if len(unique) == 2:
        joined = f"{unique[0]} / {unique[1]}"
        if len(joined) <= min(64, max_len):
            return joined
        suffix = " (+1)"
        head = _truncate_text(unique[0], max(8, max_len - len(suffix)))
        return f"{head}{suffix}"
    suffix = f" (+{len(unique) - 1})"
    head = _truncate_text(unique[0], max(8, max_len - len(suffix)))
    return f"{head}{suffix}"


def piece_slot_hint(stem: str) -> str:
    """Extract a concise human slot tag from a Crimson Desert asset stem."""

    clean = PurePosixPath(str(stem or "").replace("\\", "/")).stem.strip()
    if not clean:
        return ""
    padded = f"_{clean.casefold()}_"
    for tokens, label in _SLOT_HINTS:
        if any(tok in padded for tok in tokens):
            return label
    return clean


def disambiguate_piece_labels(stems: Sequence[str], display_names: Sequence[str]) -> list[str]:
    """Return readable piece labels, disambiguating pieces that share one item name."""

    raw_stems = [str(s or "").strip() for s in stems]
    raw_names = [format_concise_item_name(n) for n in display_names]
    counts: dict[str, int] = {}
    for disp in raw_names:
        if disp:
            key = disp.casefold()
            counts[key] = counts.get(key, 0) + 1

    prelim: list[str] = []
    for idx, stem in enumerate(raw_stems):
        disp = raw_names[idx] if idx < len(raw_names) else ""
        if not disp:
            prelim.append(stem or f"piece{idx}")
        elif counts.get(disp.casefold(), 0) <= 1:
            prelim.append(disp)
        else:
            hint = piece_slot_hint(stem)
            prelim.append(f"{disp} · {hint}" if hint else f"{disp} · {stem or idx}")

    prelim_counts: dict[str, int] = {}
    for label in prelim:
        key = label.casefold()
        prelim_counts[key] = prelim_counts.get(key, 0) + 1

    out: list[str] = []
    for idx, label in enumerate(prelim):
        disp = raw_names[idx] if idx < len(raw_names) else ""
        stem = raw_stems[idx]
        if disp and prelim_counts.get(label.casefold(), 0) > 1 and stem and stem not in label:
            out.append(f"{disp} · {stem}")
        else:
            out.append(label)
    return out


def _key_variants(path_or_stem: str) -> tuple[str, ...]:
    raw = str(path_or_stem or "").replace("\\", "/").strip("/").lower()
    if not raw:
        return ()
    slash = raw.rfind("/")
    name = raw[slash + 1:] if slash >= 0 else raw
    dot = name.rfind(".")
    stem = name[:dot] if dot > 0 else name
    if not name or name == raw:
        if stem and stem != raw:
            return (raw, stem)
        return (raw,)
    if stem and stem != name and stem != raw:
        return (raw, name, stem)
    return (raw, name)


def _join_aliases(parts: Sequence[str]) -> str:
    out: list[str] = []
    seen: set[str] = set()
    total = 0
    for raw in parts:
        text = " ".join(str(raw or "").split()).strip()
        if not text:
            continue
        for token in (text.split(" / ") if " / " in text else (text,)):
            cleaned = token.strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key in seen:
                continue
            seen.add(key)
            add_len = len(cleaned) + (1 if out else 0)
            if total + add_len > _MAX_ALIAS_CHARS:
                return " ".join(out)
            out.append(cleaned)
            total += add_len
    return " ".join(out)


_CATALOG_VERSION_RE = re.compile(r"^item-catalog-v(\d+)-", re.IGNORECASE)


def _catalog_sort_key(path: Path) -> tuple[int, float, str]:
    match = _CATALOG_VERSION_RE.match(path.name)
    version = int(match.group(1)) if match else 0
    try:
        mtime = float(path.stat().st_mtime)
    except OSError:
        mtime = 0.0
    return (version, mtime, path.name)


def _find_catalog_json(workspace: Path, *, game_root: str = "") -> tuple[Path | None, Path | None]:
    from cdmw.services.cache_layout import runtime_cache_layout

    cache_root = workspace / "cache"
    if not cache_root.is_dir():
        return None, None
    layout = runtime_cache_layout(cache_root)
    roots: list[Path] = []
    for candidate in (layout.catalogue_root, layout.index_root / "c2", layout.index_root / "catalogue_v2"):
        if candidate.is_dir() and candidate not in roots:
            roots.append(candidate)

    norm_game = os.path.normcase(os.path.abspath(game_root)) if game_root else ""
    found: list[tuple[int, float, Path, Path]] = []
    for root_dir in roots:
        try:
            subdirs = [p for p in root_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
        except OSError:
            continue
        for sub in subdirs:
            current_json = sub / "current.json"
            if not current_json.is_file():
                continue
            try:
                stat = current_json.stat()
                if stat.st_size > 1024 * 1024:
                    continue
                cur = json.loads(current_json.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            gen_id = str(cur.get("generation_id") or "").strip()
            if not gen_id:
                continue
            gen_dir = sub / "g" / gen_id
            if not gen_dir.is_dir():
                continue
            catalogs = sorted(gen_dir.glob("item-catalog-v*.json"), key=_catalog_sort_key)
            if not catalogs:
                continue
            catalog_path = catalogs[-1]
            game_match = 0
            if norm_game:
                manifest_path = gen_dir / "manifest.json"
                if manifest_path.is_file() and manifest_path.stat().st_size <= 2 * 1024 * 1024:
                    try:
                        manifest_text = manifest_path.read_text(encoding="utf-8", errors="replace")
                        if norm_game in os.path.normcase(manifest_text):
                            game_match = 1
                    except OSError:
                        pass
            found.append((game_match, float(stat.st_mtime), catalog_path, current_json))

    if not found:
        return None, None
    found.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return found[0][2], found[0][3]


def _read_item_catalog(catalog_path: Path) -> Mapping[str, Any]:
    try:
        stat = catalog_path.stat()
        if stat.st_size <= 0 or stat.st_size > MAX_CATALOG_BYTES:
            return {}
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, Mapping) else {}


def _catalog_names(payload: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    display_names: dict[str, str] = {}
    alias_buckets: dict[str, list[str]] = {}

    def _register(key_raw: object, value: str, *, overwrite_display: bool) -> None:
        key = str(key_raw or "").replace("\\", "/").strip("/").lower()
        if not key or not value:
            return
        variants = _key_variants(key)
        concise = format_concise_item_name(value)
        for v in variants:
            if overwrite_display or v not in display_names:
                if concise:
                    display_names[v] = concise
            alias_buckets.setdefault(v, []).append(value)

    exact_names = payload.get("exact_names")
    if isinstance(exact_names, Mapping):
        for k, v in exact_names.items():
            if isinstance(v, str) and v.strip():
                _register(k, v.strip(), overwrite_display=True)

    related_names = payload.get("related_names")
    if isinstance(related_names, Mapping):
        for k, v in related_names.items():
            if isinstance(v, str) and v.strip():
                _register(k, v.strip(), overwrite_display=False)

    items = payload.get("items")
    if isinstance(items, list):
        for row in items:
            if not isinstance(row, Mapping):
                continue
            disp = str(row.get("display_name") or "").strip()
            localized = [str(n).strip() for n in (row.get("localized_names") or ()) if str(n or "").strip()]
            all_names = [disp, *localized] if disp else localized
            if not all_names:
                continue
            keys: list[str] = []
            for stem in row.get("model_stems") or ():
                if str(stem or "").strip():
                    keys.append(str(stem).strip())
            for pac in row.get("pac_files") or ():
                if str(pac or "").strip():
                    keys.append(str(pac).strip())
            for k in keys:
                for variant in _key_variants(k):
                    if disp and variant not in display_names:
                        display_names[variant] = format_concise_item_name(disp)
                    alias_buckets.setdefault(variant, []).extend(all_names)

    search_aliases = {k: _join_aliases(vals) for k, vals in alias_buckets.items()}
    return display_names, {k: v for k, v in search_aliases.items() if v}


class ItemDisplayNameResolver:
    """Thread-safe, cache-backed lookup of CDMW item names for Blender Bridge."""

    def __init__(
        self,
        workspace: Path | str | None = None,
        *,
        extra_names: Callable[[], Mapping[str, str]] | None = None,
        game_root: str = "",
    ) -> None:
        self._workspace = Path(workspace) if workspace is not None else None
        self._extra_names = extra_names
        self.game_root = str(game_root or "")
        self._lock = threading.Lock()
        self._cached_sig: tuple[str, int, int, str, int, int] | None = None
        self._last_miss_at: float = 0.0
        self._display_names: dict[str, str] = {}
        self._search_aliases: dict[str, str] = {}
        self._worn_items: tuple[WornItem, ...] = ()
        self._cached_merged_sig: tuple[str, int, int, str, int, int] | None = None
        self._cached_extra_raw: dict[str, str] | None = None
        self._cached_merged_display: dict[str, str] = {}
        self._cached_merged_aliases: dict[str, str] = {}

    def _resolved_workspace(self) -> Path:
        if self._workspace is not None:
            return self._workspace
        from cdmw.services.blender_bridge.link import default_workspace

        return default_workspace()

    def invalidate(self) -> None:
        with self._lock:
            self._cached_sig = None
            self._last_miss_at = 0.0
            self._cached_merged_sig = None
            self._cached_extra_raw = None
            self._cached_merged_display = {}
            self._cached_merged_aliases = {}

    def _ensure_loaded(self) -> tuple[dict[str, str], dict[str, str]]:
        ws = self._resolved_workspace()
        with self._lock:
            cached_sig = self._cached_sig
            last_miss = self._last_miss_at
        if cached_sig is not None:
            cached_path = Path(cached_sig[0])
            current_path = Path(cached_sig[3])
            try:
                st = cached_path.stat()
                cur_st = current_path.stat()
                sig_now = (
                    str(cached_path),
                    int(st.st_mtime_ns),
                    int(st.st_size),
                    str(current_path),
                    int(cur_st.st_mtime_ns),
                    int(cur_st.st_size),
                )
                if sig_now == cached_sig:
                    with self._lock:
                        return self._display_names, self._search_aliases
            except OSError:
                pass
        elif last_miss and (time.monotonic() - last_miss) < _NEGATIVE_CACHE_TTL_SECONDS:
            with self._lock:
                return self._display_names, self._search_aliases

        catalog_path, current_json = _find_catalog_json(ws, game_root=self.game_root)
        if catalog_path is None or current_json is None:
            with self._lock:
                self._cached_sig = None
                self._last_miss_at = time.monotonic()
                self._display_names = {}
                self._search_aliases = {}
                self._worn_items = ()
                return self._display_names, self._search_aliases

        try:
            st = catalog_path.stat()
            cur_st = current_json.stat()
            sig = (
                str(catalog_path),
                int(st.st_mtime_ns),
                int(st.st_size),
                str(current_json),
                int(cur_st.st_mtime_ns),
                int(cur_st.st_size),
            )
        except OSError:
            return {}, {}

        payload = _read_item_catalog(catalog_path)
        display_names, search_aliases = _catalog_names(payload)
        worn_items = parse_worn_items(payload.get("items") or ())
        with self._lock:
            self._cached_sig = sig
            self._last_miss_at = 0.0
            self._display_names = display_names
            self._search_aliases = search_aliases
            self._worn_items = worn_items
            return self._display_names, self._search_aliases

    def worn_items(self) -> tuple[WornItem, ...]:
        """Everything a character wears, for `outfits.group_outfits`."""

        self._ensure_loaded()
        with self._lock:
            return self._worn_items

    def _extra_map(self) -> Mapping[str, str]:
        if self._extra_names is None:
            return {}
        try:
            raw = self._extra_names()
            return raw if isinstance(raw, Mapping) else {}
        except Exception:  # noqa: BLE001 - optional UI enrichment
            return {}

    def display_name_for(self, path_or_stem: str) -> str:
        variants = _key_variants(path_or_stem)
        if not variants:
            return ""
        extra = self._extra_map()
        if extra:
            for key in variants:
                val = extra.get(key)
                if val and str(val).strip():
                    return format_concise_item_name(str(val))
        names, _aliases = self._ensure_loaded()
        for key in variants:
            val = names.get(key)
            if val:
                return val
        return ""

    def search_alias_for(self, path_or_stem: str) -> str:
        variants = _key_variants(path_or_stem)
        if not variants:
            return ""
        _names, aliases = self._ensure_loaded()
        extra = self._extra_map()
        parts: list[str] = []
        for key in variants:
            val = aliases.get(key)
            if val:
                parts.append(val)
                break
        if extra:
            for key in variants:
                val = extra.get(key)
                if val and str(val).strip():
                    parts.append(str(val).strip())
                    break
        return _join_aliases(parts)

    def search_maps(self) -> tuple[Mapping[str, str], Mapping[str, str]]:
        """Return ``(display_map, alias_map)`` merging catalog data and live extra names once."""

        names, aliases = self._ensure_loaded()
        extra = self._extra_map()
        if not extra:
            return names, aliases
        extra_raw = extra if isinstance(extra, dict) else dict(extra)
        with self._lock:
            current_sig = self._cached_sig
            if (
                self._cached_extra_raw is not None
                and self._cached_merged_sig == current_sig
                and extra_raw == self._cached_extra_raw
            ):
                return self._cached_merged_display, self._cached_merged_aliases
        merged_display = dict(names)
        merged_aliases = dict(aliases)
        for k, v in extra_raw.items():
            raw_val = str(v or "").strip()
            if not raw_val:
                continue
            concise = format_concise_item_name(raw_val)
            for variant in _key_variants(str(k)):
                if concise:
                    merged_display[variant] = concise
                existing_alias = merged_aliases.get(variant)
                merged_aliases[variant] = (
                    _join_aliases((existing_alias, raw_val)) if existing_alias else raw_val[:_MAX_ALIAS_CHARS]
                )
        with self._lock:
            if self._cached_sig == current_sig:
                self._cached_merged_sig = current_sig
                self._cached_extra_raw = dict(extra_raw)
                self._cached_merged_display = merged_display
                self._cached_merged_aliases = merged_aliases
        return merged_display, merged_aliases

    def display_name_map(self) -> dict[str, str]:
        display_map, _alias_map = self.search_maps()
        return dict(display_map)

    def search_alias_map(self) -> dict[str, str]:
        _display_map, alias_map = self.search_maps()
        return dict(alias_map)


_RESOLVERS_LOCK = threading.Lock()
_RESOLVERS: dict[tuple[str, str], ItemDisplayNameResolver] = {}


def resolver_for_workspace(workspace: Path | str | None = None, *, game_root: str = "") -> ItemDisplayNameResolver:
    """Return a shared, thread-safe ``ItemDisplayNameResolver`` for ``workspace``."""

    if workspace is None:
        from cdmw.services.blender_bridge.link import default_workspace

        ws_path = default_workspace()
    else:
        ws_path = Path(workspace)
    ws_key = os.path.normcase(os.path.abspath(str(ws_path)))
    game_key = os.path.normcase(os.path.abspath(str(game_root))) if game_root else ""
    key = (ws_key, game_key)
    with _RESOLVERS_LOCK:
        resolver = _RESOLVERS.get(key)
        if resolver is None:
            resolver = ItemDisplayNameResolver(ws_path, game_root=game_root)
            _RESOLVERS[key] = resolver
        return resolver


def invalidate_workspace_resolvers(workspace: Path | str | None = None) -> None:
    with _RESOLVERS_LOCK:
        if workspace is None:
            targets = list(_RESOLVERS.values())
        else:
            ws_key = os.path.normcase(os.path.abspath(str(workspace)))
            targets = [res for (k_ws, _), res in _RESOLVERS.items() if k_ws == ws_key]
    for res in targets:
        res.invalidate()


__all__ = [
    "ItemDisplayNameResolver",
    "disambiguate_piece_labels",
    "format_concise_item_name",
    "invalidate_workspace_resolvers",
    "piece_slot_hint",
    "resolver_for_workspace",
]
