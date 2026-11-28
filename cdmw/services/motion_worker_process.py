"""Run heavy Motion & Combat indexing and baseline preparation in a child process."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping, Optional

from cdmw.core.common import raise_if_cancelled, run_process_with_cancellation
from cdmw.domain.cancellation import RunCancelled
from cdmw.services.chart_rig_service import ChartCatalogEntry

_CHART_CATALOG_CACHE_VERSION = 1
_SUBPROCESS_DISABLE_ENV = "CDMW_DISABLE_MOTION_SUBPROCESS"


def _worker_command(input_path: Path, output_path: Path) -> list[str]:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve().parents[2] / "cdmw_app.py"))
    return [*command, "--motion-worker", "--input", str(input_path), "--output", str(output_path)]


def motion_subprocess_enabled() -> bool:
    return os.environ.get(_SUBPROCESS_DISABLE_ENV, "").strip() != "1"


def default_chart_catalog_cache_path() -> Path:
    from tools.placement_studio.corpus import work_root

    return Path(work_root()) / "chart-catalog.json"


def _serialize_resident_source(resident_source: Any) -> Optional[dict[str, Any]]:
    if resident_source is None:
        return None
    index_path = getattr(resident_source, "index_path", "")
    package_root = getattr(resident_source, "package_root", "")
    fingerprint = getattr(resident_source, "fingerprint", "")
    if not index_path or not package_root or not fingerprint:
        return None
    return {
        "package_root": str(package_root),
        "fingerprint": str(fingerprint),
        "index_path": str(index_path),
        "entry_count": int(getattr(resident_source, "entry_count", 0) or 0),
        "ignored_folders": list(getattr(resident_source, "ignored_folders", ()) or ()),
        "use_default_ignored_folders": bool(getattr(resident_source, "use_default_ignored_folders", True)),
    }


def _deserialize_resident_source(payload: Any):
    if not isinstance(payload, Mapping) or not payload.get("index_path"):
        return None
    from cdmw.core.archive_resident_index import ResidentArchiveSource

    return ResidentArchiveSource(
        package_root=str(payload["package_root"]),
        fingerprint=str(payload["fingerprint"]),
        index_path=str(payload["index_path"]),
        entry_count=int(payload.get("entry_count", 0) or 0),
        ignored_folders=tuple(str(item) for item in (payload.get("ignored_folders") or ())),
        use_default_ignored_folders=bool(payload.get("use_default_ignored_folders", True)),
    )


def _entry_to_dict(entry: ChartCatalogEntry) -> dict[str, Any]:
    return {
        "path": entry.path,
        "label": entry.label,
        "group": entry.group,
        "skeleton": entry.skeleton,
        "rule": entry.rule,
        "playable": entry.playable,
        "characters": list(entry.characters),
    }


def _entry_from_dict(raw: Mapping[str, Any]) -> ChartCatalogEntry:
    return ChartCatalogEntry(
        path=str(raw["path"]),
        label=str(raw["label"]),
        group=str(raw["group"]),
        skeleton=str(raw["skeleton"]),
        rule=str(raw["rule"]),
        playable=str(raw["playable"]),
        characters=tuple(str(item) for item in (raw.get("characters") or ())),
    )


def load_chart_catalog_cache(
    cache_path: Path,
    signature: list[list[Any]],
) -> Optional[tuple[ChartCatalogEntry, ...]]:
    try:
        raw = json.loads(Path(cache_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, Mapping) or raw.get("version") != _CHART_CATALOG_CACHE_VERSION:
        return None
    if raw.get("signature") != signature:
        return None
    items = raw.get("entries")
    if not isinstance(items, list):
        return None
    try:
        return tuple(_entry_from_dict(item) for item in items)
    except (KeyError, TypeError):
        return None


def save_chart_catalog_cache(
    cache_path: Path,
    signature: list[list[Any]],
    entries: tuple[ChartCatalogEntry, ...],
) -> None:
    target = Path(cache_path)
    payload = {
        "version": _CHART_CATALOG_CACHE_VERSION,
        "signature": signature,
        "entries": [_entry_to_dict(entry) for entry in entries],
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".json.tmp")
        temp.write_text(json.dumps(payload), encoding="utf-8")
        temp.replace(target)
    except OSError:
        pass


def _run_motion_subprocess(
    request: Mapping[str, Any],
    *,
    stop_event: Optional[threading.Event] = None,
    timeout_seconds: float = 300.0,
) -> dict[str, Any]:
    raise_if_cancelled(stop_event)
    with TemporaryDirectory(prefix="cdmw_motion_worker_") as folder:
        root = Path(folder)
        input_path = root / "request.json"
        output_path = root / "result.json"
        input_path.write_text(json.dumps(dict(request), ensure_ascii=False), encoding="utf-8")
        returncode, stdout, stderr = run_process_with_cancellation(
            _worker_command(input_path, output_path),
            stop_event=stop_event,
            timeout_seconds=timeout_seconds,
            background=True,
        )
        raise_if_cancelled(stop_event)
        if returncode:
            detail = (stderr or stdout).strip()[-1200:] or f"Motion worker failed ({returncode})."
            raise RuntimeError(detail)
        try:
            payload = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Motion worker did not produce a readable result: {exc}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Motion worker returned an invalid result payload.")
        return payload


def read_chart_catalog_cached_or_subprocess(
    root: Path | str,
    *,
    resident_source=None,
    stop_event: Optional[threading.Event] = None,
    cache_path: Optional[Path | str] = None,
) -> tuple[ChartCatalogEntry, ...]:
    """Return all action-chart catalog entries using disk cache or a background subprocess."""

    from tools.placement_studio.corpus import package_signature

    text = str(root or "").strip()
    if not text or not Path(text).is_dir():
        return ()
    game_root = Path(text)
    raise_if_cancelled(stop_event)
    signature = package_signature(game_root)
    target_cache = Path(cache_path) if cache_path is not None else default_chart_catalog_cache_path()
    cached = load_chart_catalog_cache(target_cache, signature)
    if cached is not None:
        return cached
    raise_if_cancelled(stop_event)
    if not motion_subprocess_enabled():
        from cdmw.services.action_chart_edit_service import chart_archive_index
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.services.chart_rig_service import read_chart_catalog

        index = chart_archive_index(game_root, stop_event=stop_event, resident_source=resident_source)
        entries = read_chart_catalog(index, lambda entry: read_archive_entry_data(entry)[0])
        if package_signature(game_root) == signature:
            save_chart_catalog_cache(target_cache, signature, entries)
        return entries

    result = _run_motion_subprocess(
        {
            "task": "chart_catalog",
            "game_root": str(game_root),
            "resident_source": _serialize_resident_source(resident_source),
            "cache_path": str(target_cache),
        },
        stop_event=stop_event,
    )
    return tuple(_entry_from_dict(item) for item in (result.get("entries") or ()))


def prepare_baseline_in_subprocess(
    root: Path | str,
    *,
    resident_source=None,
    work_dir: Optional[Path | str] = None,
    stop_event: Optional[threading.Event] = None,
) -> None:
    """Extract or refresh the Placement Studio vanilla baseline in an isolated subprocess."""

    from tools.placement_studio.corpus import work_root

    resolved_work = Path(work_dir) if work_dir is not None else work_root()
    _run_motion_subprocess(
        {
            "task": "baseline_prepare",
            "game_root": str(root or ""),
            "work_root": str(resolved_work),
            "resident_source": _serialize_resident_source(resident_source),
        },
        stop_event=stop_event,
    )


def build_wearables_index_in_subprocess(
    root: Path | str,
    *,
    resident_source=None,
    work_dir: Optional[Path | str] = None,
    stop_event: Optional[threading.Event] = None,
) -> None:
    """Build and cache ``wearables-index.json`` in an isolated subprocess."""

    from tools.placement_studio.corpus import work_root

    resolved_work = Path(work_dir) if work_dir is not None else work_root()
    _run_motion_subprocess(
        {
            "task": "wearables_index",
            "game_root": str(root or ""),
            "work_root": str(resolved_work),
            "resident_source": _serialize_resident_source(resident_source),
        },
        stop_event=stop_event,
    )


def _execute_motion_task(request: Mapping[str, Any]) -> dict[str, Any]:
    task = str(request.get("task") or "").strip()
    game_root = Path(str(request.get("game_root") or ""))
    work_dir = str(request.get("work_root") or "").strip()
    if work_dir:
        os.environ["CDMW_PS_WORK_ROOT"] = work_dir
    if str(game_root):
        os.environ["CDMW_PS_GAME_ROOT"] = str(game_root)
    resident_source = _deserialize_resident_source(request.get("resident_source"))

    if task == "chart_catalog":
        from cdmw.services.action_chart_edit_service import chart_archive_index
        from cdmw.services.archive_read_service import read_archive_entry_data
        from cdmw.services.chart_rig_service import read_chart_catalog
        from tools.placement_studio.corpus import package_signature

        sig_before = package_signature(game_root)
        index = chart_archive_index(game_root, resident_source=resident_source)
        entries = read_chart_catalog(index, lambda entry: read_archive_entry_data(entry)[0])
        cache_path_raw = str(request.get("cache_path") or "").strip()
        if cache_path_raw and package_signature(game_root) == sig_before:
            save_chart_catalog_cache(Path(cache_path_raw), sig_before, entries)
        return {"ok": True, "entries": [_entry_to_dict(entry) for entry in entries]}

    if task == "baseline_prepare":
        from tools.placement_studio.corpus import Baseline, refresh_baseline
        from tools.placement_studio.tab import BaselineWorker

        try:
            baseline = Baseline.load()
        except FileNotFoundError:
            baseline = None
        if baseline is None or not len(baseline):
            worker = BaselineWorker(
                str(game_root),
                cancelled=lambda: False,
                **({"resident_source": resident_source} if resident_source is not None else {}),
            )
            collected: list[tuple[Any, str]] = []
            worker.done.connect(lambda value, error: collected.append((value, error)))
            worker.run()
            result, error = collected[0]
            if result is None:
                raise RuntimeError(error or "Baseline preparation failed.")
        elif str(game_root) and game_root.is_dir():
            catalogue = (
                resident_source.open(package_root=game_root)
                if resident_source is not None
                else None
            )
            refresh_baseline(baseline, resident_catalogue=catalogue)
        return {"ok": True}

    if task == "wearables_index":
        from tools.placement_studio.armour import index_wearables

        index_wearables(
            game_root,
            cache=True,
            **({"resident_source": resident_source} if resident_source is not None else {}),
            use_subprocess=False,
        )
        return {"ok": True}

    raise ValueError(f"Unknown motion worker task: {task!r}")


def run_motion_worker(input_path: Path, output_path: Path) -> int:
    try:
        request = json.loads(Path(input_path).read_text(encoding="utf-8"))
        result = _execute_motion_task(request)
        temp = Path(output_path).with_suffix(".json.tmp")
        temp.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        temp.replace(Path(output_path))
        return 0
    except RunCancelled:
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"Motion worker error: {exc}", file=sys.stderr)
        return 1


__all__ = [
    "build_wearables_index_in_subprocess",
    "default_chart_catalog_cache_path",
    "load_chart_catalog_cache",
    "motion_subprocess_enabled",
    "prepare_baseline_in_subprocess",
    "read_chart_catalog_cached_or_subprocess",
    "run_motion_worker",
    "save_chart_catalog_cache",
]
