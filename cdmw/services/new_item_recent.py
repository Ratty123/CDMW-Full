"""The items Create New Item was used for last, kept so closing CDMW does not lose them.

Each item is one JSON file in ``new_item_recent`` beside the Mesh Editor drafts: the
draft's settings, and where its models were imported from. The models themselves are
not copied; they are imported again when the item is opened. No Qt here.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cdmw.services.atomic_file_service import atomic_write_text

RECENT_DIR_NAME = "new_item_recent"
RECENT_FORMAT = "cdmw_new_item_recent_v1"
MAX_RECENT_ITEMS = 20
_ITEM_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class RecentItem:
    item_id: str
    title: str
    template_key: int
    template_name: str
    saved_at: float
    draft_bytes: bytes
    #: A file and its placement, or an exact saved replacement and its LOD choice, per binding.
    models: tuple[Mapping[str, object], ...] = ()


def _path(root: Path | str, item_id: str) -> Path:
    if not _ITEM_ID.fullmatch(str(item_id)):
        raise ValueError("This is not a recent item.")
    return Path(root).expanduser().resolve() / RECENT_DIR_NAME / f"{item_id}.json"


def write_recent_item(root: Path | str, item: RecentItem) -> None:
    """Keep `item` and forget the oldest ones past the limit."""

    path = _path(root, item.item_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({
        "format": RECENT_FORMAT, "title": item.title, "template_key": item.template_key,
        "template_name": item.template_name, "saved_at": item.saved_at, "models": list(item.models),
        "draft": json.loads(item.draft_bytes),
    }, sort_keys=True, separators=(",", ":")))
    for old in recent_items(root)[MAX_RECENT_ITEMS:]:
        _path(root, old.item_id).unlink(missing_ok=True)


def _read(path: Path) -> RecentItem | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["format"] != RECENT_FORMAT:
            return None
        models = tuple(dict(model) for model in payload["models"])
        seen = set()
        for model in models:
            binding = model["binding"]
            if (not isinstance(model["path"], str) or not isinstance(binding, list) or len(binding) not in (0, 2)
                    or not all(isinstance(part, str) for part in binding) or tuple(binding) in seen):
                return None
            seen.add(tuple(binding))
            if model.get("replacement") is not None:
                from cdmw.services.new_item_replacement import ReplacementDraft

                choice = ReplacementDraft(**model["replacement"])
                if (not binding or choice.path != model["path"] or type(model.get("shape_lods", False)) is not bool
                        or not isinstance(choice.row_id, str) or not isinstance(choice.generation, str)):
                    return None
        return RecentItem(path.stem, str(payload["title"]), int(payload["template_key"]), str(payload["template_name"]),
                          float(payload["saved_at"]), json.dumps(payload["draft"]).encode("utf-8"),
                          models)
    except (OSError, KeyError, TypeError, ValueError):
        return None


def recent_items(root: Path | str) -> tuple[RecentItem, ...]:
    """The kept items, newest first. A damaged file is left out."""

    folder = Path(root).expanduser().resolve() / RECENT_DIR_NAME
    found = [_read(path) for path in folder.glob("*.json") if _ITEM_ID.fullmatch(path.stem)] if folder.is_dir() else []
    return tuple(sorted((item for item in found if item is not None), key=lambda item: item.saved_at, reverse=True))


def forget_recent_item(root: Path | str, item_id: str) -> None:
    _path(root, item_id).unlink(missing_ok=True)


def saved_text(saved_at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(saved_at))


__all__ = ["MAX_RECENT_ITEMS", "RECENT_DIR_NAME", "RecentItem", "forget_recent_item", "recent_items",
           "saved_text", "write_recent_item"]
