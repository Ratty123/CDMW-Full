"""Active-link registry: `<workspace>/blender_bridge/links.json`.

CDMW lists the links it has open so an installed Blender extension can find
and join one without a socket. Only CDMW writes the file; Blender reads it.

Pure Python 3.11: no `bpy`, no `cdmw`.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .mailbox import atomic_write_json, read_json
from .protocol import PROTOCOL_VERSION, is_valid_link_id, validate_relative_path

REGISTRY_NAME = "links.json"
#: A link whose owner has not refreshed it for this long is shown as stale.
STALE_SECONDS = 120.0
_REGISTRY_LOCK = threading.Lock()


def registry_path(bridge_root: Path | str) -> Path:
    return Path(bridge_root) / REGISTRY_NAME


def read_registry(bridge_root: Path | str) -> list[dict[str, Any]]:
    """Return well-formed rows; anything malformed is ignored, never trusted."""

    try:
        payload = read_json(registry_path(bridge_root))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict) or payload.get("protocol") != PROTOCOL_VERSION:
        return []
    rows = []
    for row in payload.get("links", ()) or ():
        if not isinstance(row, dict) or not is_valid_link_id(row.get("link_id")):
            continue
        try:
            validate_relative_path(row.get("folder"))
        except ValueError:
            continue
        if row["folder"] != row["link_id"]:
            continue
        rows.append(dict(row))
    return rows


def _write(bridge_root: Path, rows: Iterable[dict[str, Any]]) -> None:
    atomic_write_json(registry_path(bridge_root), {
        "protocol": PROTOCOL_VERSION,
        "links": sorted(rows, key=lambda row: row["link_id"]),
    })


def register_link(bridge_root: Path | str, *, link_id: str, asset_label: str, cdmw_pid: int,
                  kind: str = "edit", now: float | None = None, **extra: Any) -> dict[str, Any]:
    if not is_valid_link_id(link_id):
        raise ValueError(f"Invalid link id {link_id!r}")
    root = Path(bridge_root)
    root.mkdir(parents=True, exist_ok=True)
    row = {"link_id": link_id, "folder": link_id, "asset": str(asset_label), "cdmw_pid": int(cdmw_pid),
           "kind": str(kind), "updated_at": float(time.time() if now is None else now)}
    row.update(extra)
    with _REGISTRY_LOCK:
        rows = [existing for existing in read_registry(root) if existing["link_id"] != link_id]
        _write(root, [*rows, row])
    return row


def unregister_link(bridge_root: Path | str, link_id: str) -> None:
    root = Path(bridge_root)
    with _REGISTRY_LOCK:
        rows = read_registry(root)
        kept = [row for row in rows if row["link_id"] != link_id]
        if len(kept) != len(rows):
            _write(root, kept)


def prune_registry(bridge_root: Path | str, pid_alive: Callable[[int], bool]) -> list[str]:
    """Drop rows whose CDMW process has gone; return the removed link ids."""

    root = Path(bridge_root)
    with _REGISTRY_LOCK:
        rows = read_registry(root)
        kept, removed = [], []
        for row in rows:
            (kept if pid_alive(int(row.get("cdmw_pid", 0) or 0)) else removed).append(row)
        if removed:
            _write(root, kept)
    return [row["link_id"] for row in removed]


def live_links(bridge_root: Path | str, pid_alive: Callable[[int], bool], *, now: float | None = None) -> list[dict[str, Any]]:
    """Rows a Blender user may join: owner alive, folder present."""

    root = Path(bridge_root)
    moment = float(time.time() if now is None else now)
    rows = []
    for row in read_registry(root):
        if not pid_alive(int(row.get("cdmw_pid", 0) or 0)):
            continue
        if not (root / row["folder"]).is_dir():
            continue
        row = dict(row)
        row["stale"] = moment - float(row.get("updated_at", 0.0) or 0.0) > STALE_SECONDS
        rows.append(row)
    return rows


__all__ = ["REGISTRY_NAME", "STALE_SECONDS", "live_links", "prune_registry", "read_registry", "register_link",
           "registry_path", "unregister_link"]
