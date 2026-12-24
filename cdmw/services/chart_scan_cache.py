"""Keep what every action chart plays and includes between starts of CDMW.

Reading all charts of the game takes 10 to 30 seconds and gives the same answer until an archive
changes, so the answer is kept beside Motion & Combat's other caches, under the packages'
signature (`package_signature`) and the place of every chart in them.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Optional

from cdmw.core.atomic_file import atomic_write_text
from cdmw.services.action_chart_edit_service import (
    ACTION_CHART_EXTENSION,
    ChartArchiveIndex,
    ChartScan,
    ClipUse,
    chart_scan,
    remember_chart_scan,
)

_VERSION = 1


def default_chart_scan_cache_path() -> Path:
    from tools.placement_studio.corpus import work_root

    return Path(work_root()) / "chart-scan.json"


def _signature(index: ChartArchiveIndex) -> str:
    """One text for the state of the packages, or "" when the folder holds none."""

    from tools.placement_studio.corpus import package_signature

    root = getattr(index, "root", None)
    packages = package_signature(Path(root)) if root else []
    if not packages:
        return ""
    digest = hashlib.sha256(json.dumps(packages).encode("utf-8"))
    for path in index.paths_by_extension.get(ACTION_CHART_EXTENSION, ()):
        entry = index.entry_for_path(path)
        if entry is not None:
            digest.update(f"{path}|{entry.paz_file}|{entry.offset}|{entry.comp_size}|"
                          f"{getattr(entry, 'local_source_path', None) or ''}\n".encode("utf-8", "replace"))
    return digest.hexdigest()


def _to_data(scan: ChartScan) -> dict[str, object]:
    return {
        "clip_uses": {clip: [[use.chart, use.animations] for use in uses] for clip, uses in scan.clip_uses.items()},
        "includes": {chart: list(names) for chart, names in scan.includes.items()},
        "blend_rows": {path: [list(row) for row in rows] for path, rows in scan.blend_rows.items()},
    }


def _from_data(data: Mapping[str, object]) -> ChartScan:
    return ChartScan(
        {str(clip): tuple(ClipUse(str(chart), int(count)) for chart, count in uses)
         for clip, uses in data["clip_uses"].items()},
        {str(chart): tuple(str(name) for name in names) for chart, names in data["includes"].items()},
        {str(path): tuple((str(chart), int(row)) for chart, row in rows)
         for path, rows in data["blend_rows"].items()},
    )


def cached_chart_scan(
    index: ChartArchiveIndex,
    read: Callable[[object], bytes],
    *,
    stop_event: Optional[threading.Event] = None,
    cache_path: Optional[Path] = None,
) -> ChartScan:
    """`chart_scan`, from the file of an earlier start when the packages have not changed since."""

    try:
        target = Path(cache_path) if cache_path is not None else default_chart_scan_cache_path()
        signature = _signature(index)
    except (OSError, ValueError):
        signature = ""
    if not signature:
        return chart_scan(index, read, stop_event=stop_event)
    try:
        held = json.loads(target.read_text(encoding="utf-8"))
        if held["version"] == _VERSION and held["signature"] == signature:
            scan = _from_data(held)
            remember_chart_scan(index, scan)
            return scan
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no file yet, another game version, or a damaged file: read the charts
    scan = chart_scan(index, read, stop_event=stop_event)
    try:
        # An update that ran during the read would be kept under the signature it had before.
        if _signature(index) == signature:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, json.dumps({"version": _VERSION, "signature": signature, **_to_data(scan)}),
                              durable=False)
    except (OSError, ValueError):
        pass  # the next start reads the charts again
    return scan


__all__ = ["cached_chart_scan", "default_chart_scan_cache_path"]
