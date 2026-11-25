"""Named socket-unlock materials for Step 4's socket editor. Runs on a lookup lane.

Every shipped item's ``add_socket_materials`` names the item or currency an unlock
costs; this collects those keys with their English (.paloc) names and how many shipped
items use each, plus the largest shipped slot count for the vanilla cap warning.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

from cdmw.domain.cancellation import raise_if_cancelled


@dataclass(frozen=True)
class SocketChoices:
    #: (item key, label, shipped uses), most used first
    materials: Tuple[Tuple[int, str, int], ...] = ()
    vanilla_max_slots: int = 0


def item_label(snapshot, key: int, english=None) -> str:
    row = snapshot.rows.get(int(key)) if snapshot is not None else None
    if row is None:
        return f"Unknown item ({key})"
    english = english if english is not None else snapshot.english.index()
    name = english.get(row.name_key) if english is not None else None
    text = str(getattr(name, "text", "") or "").strip()
    internal = str(row.string_key or key)
    return f"{text} ({internal})" if text else internal


def socket_material_choices(snapshot, stop_event=None) -> SocketChoices:
    if snapshot is None:
        return SocketChoices()
    cached = snapshot._authoring_indexes.get("socket-materials") if hasattr(snapshot, "_authoring_indexes") else None
    if cached is not None:
        return cached
    uses: Dict[int, int] = {}
    longest = 0
    for index, row in enumerate(snapshot.rows.values()):
        if index % 256 == 0:
            raise_if_cancelled(stop_event)
        slots = tuple(getattr(row, "add_socket_materials", ()) or ())
        longest = max(longest, len(slots))
        for slot in slots:
            key = int(slot[0])
            uses[key] = uses.get(key, 0) + 1
    english = snapshot.english.index()
    materials = tuple(sorted(((key, item_label(snapshot, key, english), count) for key, count in uses.items()),
                             key=lambda item: (-item[2], item[1].casefold())))
    raise_if_cancelled(stop_event)
    result = SocketChoices(materials, longest)
    if hasattr(snapshot, "_authoring_indexes"):
        snapshot._authoring_indexes["socket-materials"] = result
    return result


__all__ = ["SocketChoices", "item_label", "socket_material_choices"]
