"""Where a preview package's parts are listed (Scene panel, Parts menu)."""

from __future__ import annotations

import json
from collections import OrderedDict
from pathlib import Path
from typing import Mapping, Optional

from cdmw.services.preview_part_list import preview_part_list


_READ_LISTS: OrderedDict[str, dict] = OrderedDict()
_READ_LISTS_LIMIT = 32


def _remember(source: str, canonical: Mapping[str, object]) -> None:
    parts = preview_part_list(canonical)
    if parts is None:
        return
    _READ_LISTS[source] = parts
    _READ_LISTS.move_to_end(source)
    while len(_READ_LISTS) > _READ_LISTS_LIMIT:
        _READ_LISTS.popitem(last=False)


def _read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_part_manifest(package_dir: Path) -> Optional[dict]:
    """The manifest whose ``batches`` name each part's file, for the Scene panel and Parts menu.

    The resident preview's cached package keeps its geometry under
    ``preview_core_geometry`` with no per-part file names; its ``cache_entry.json``
    names the canonical package it was made from, which has them, in the same order.
    Without this a set's Scene panel listed no parts, and "Open ticked parts in Mesh
    Editor" refused every set ("Tick at least one part").
    """

    manifest = _read_json(package_dir / "manifest.json")
    if manifest is None or isinstance(manifest.get("batches"), list):
        return manifest
    geometry = manifest.get("preview_core_geometry")
    resident = geometry.get("batches") if isinstance(geometry, Mapping) else None
    entry = _read_json(package_dir.parent / "cache_entry.json") or {}
    source = str(entry.get("source_package") or "").strip()
    if not source or not isinstance(resident, list):
        return manifest
    canonical = _read_json(Path(source) / "manifest.json")
    if canonical is None:
        # Its own cache let go of it: the entry holds the same list, and for an entry
        # written before it did, the list read earlier in this run.
        kept = entry.get("part_list")
        canonical = kept if isinstance(kept, dict) else _READ_LISTS.get(source)
    else:
        _remember(source, canonical)
    batches = canonical.get("batches") if canonical is not None else None
    if not isinstance(batches, list) or len(batches) != len(resident):
        return manifest
    return {**manifest, "batches": batches,
            **({"asset_family": canonical["asset_family"]} if "asset_family" in canonical else {})}
