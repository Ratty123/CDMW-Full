"""Starter rules the Formula page can clone: each is one `cdmw_cdpatch_v1` rule document."""

from __future__ import annotations

import copy
from dataclasses import dataclass


@dataclass(frozen=True)
class StarterTemplate:
    key: str
    title: str
    table: str
    rule: dict

    def clone(self, rule_id: str) -> dict:
        rule = copy.deepcopy(self.rule)
        rule["id"] = rule_id
        rule["table"] = self.table
        return rule


STARTER_TEMPLATES = (
    StarterTemplate("stack_sizes", "Stack Sizes: 5x consumable stacks, capped at 9,999", "iteminfo", {
        "selector": {"kind": "query", "where": [{"field": "_maxStackCount", "op": "gt", "value": 1},
                                                {"field": "_maxStackCount", "op": "lt", "value": 9999}]},
        "target": "_maxStackCount",
        "operation": {"op": "multiply", "factor": 5, "max": 9999},
    }),
    StarterTemplate("loot_scaling", "Loot Scaling: 2x drop chances, capped at every time", "dropsetinfo", {
        "selector": {"kind": "query", "where": [{"field": ["DropInfoData", "*", "_percent"], "op": "lt",
                                                 "value": 1000000}]},
        "target": ["DropInfoData", "*", "_percent"],
        "operation": {"op": "multiply", "factor": 2, "max": 1000000},
    }),
    StarterTemplate("inventory_slots", "Inventory Slots: 1.5x maximum slots", "inventory", {
        "selector": {"kind": "query", "where": [{"field": "_maxSlotCount", "op": "lt", "value": 65535}]},
        "target": "_maxSlotCount",
        "operation": {"op": "multiply", "factor": 1.5, "max": 65535},
    }),
    StarterTemplate("skill_cooldowns", "Skill Cooldowns: 25% shorter (raw value)", "skill", {
        "selector": {"kind": "query", "where": [{"field": "_cooltime", "op": "gt", "value": 0}]},
        "target": "_cooltime",
        "operation": {"op": "multiply", "factor": 0.75, "round": "nearest", "min": 0},
    }),
)


def template(key: str) -> StarterTemplate:
    return next(item for item in STARTER_TEMPLATES if item.key == key)


__all__ = ["STARTER_TEMPLATES", "StarterTemplate", "template"]
