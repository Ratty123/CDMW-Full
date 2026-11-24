"""Hand a Blender return to Import Replacement or Create New Item.

CDMW stays the only game-format writer: these hand the staged, verified GLB
to the existing flows with Keep Imported Weights chosen where it works.
"""

from __future__ import annotations

from typing import Any


def preferred_weight_policy(pending: Any) -> str:
    """`preserve` (Keep Imported Weights) when the assessment allows it, else "" for the user to choose."""

    skin = getattr(pending, "skin", None)
    if skin is None or not getattr(skin, "rigged", False):
        return ""
    try:
        return "preserve" if skin.option("preserve").available else ""
    except ValueError:
        return ""


def replacement_choose_arguments(staged, *, scope: str = "entire", part_ids=()) -> dict[str, Any]:
    """Arguments for the Mesh Editor's `replacement_choose` command from a staged return."""

    if staged.route != "replacement" or not staged.assets:
        raise ValueError("Only a replacement return goes to Import Replacement.")
    return {"scope": scope, "part_ids": list(part_ids), "source_path": str(staged.assets[0].glb),
            "_blender_bridge_token": staged.token}


#: Cloth influence 0: every row becomes plain skeletal (`PAC_SKIN_GATE_DISABLED`), guide lanes cleared.
DROP_CLOTH_RULE = {"amount": 0.0, "fixed_above": None, "fade": 0.0}


def cloth_drop_commands(state_payload: Any) -> list[tuple[str, dict[str, Any]]]:
    """`replacement_cloth` commands that drop the old cloth binding from replaced Parts.

    A replacement's new vertices would otherwise copy the nearest source
    record's guide lanes, so old guide shapes pull geometry they were never
    made for. The bridge drops them until the user binds cloth again in CDMW.
    """

    cloth = (state_payload or {}).get("cloth") if isinstance(state_payload, dict) else None
    parts = (cloth or {}).get("parts") or []
    ids = [str(row["id"]) for row in parts if isinstance(row, dict) and row.get("id")]
    if not ids:
        return []
    return [("replacement_cloth", {"part_ids": ids, "reset": False, "rule": dict(DROP_CLOTH_RULE)})]


__all__ = ["DROP_CLOTH_RULE", "cloth_drop_commands", "preferred_weight_policy", "replacement_choose_arguments"]
