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


#: The templates' names, in English; `template_title` shows them in the interface language.
_TITLES = {
    "stack_sizes": "Stack Sizes: 5x consumable stacks, capped at 9,999",
    "loot_scaling": "Loot Scaling: 2x drop chances, at most 100%",
    "inventory_slots": "Inventory Slots: 1.5x maximum slots",
    "skill_cooldowns": "Skill Cooldowns: 25% shorter (raw value)",
}


def template_title(key: str) -> str:
    from cdmw.services.active_ui_translation import translate_active_ui_text

    return translate_active_ui_text(_TITLES[key])


STARTER_TEMPLATES = (
    StarterTemplate("stack_sizes", _TITLES["stack_sizes"], "iteminfo", {
        "selector": {"kind": "query", "where": [{"field": "_maxStackCount", "op": "gt", "value": 1},
                                                {"field": "_maxStackCount", "op": "lt", "value": 9999}]},
        "target": "_maxStackCount",
        "operation": {"op": "multiply", "factor": 5, "max": 9999},
    }),
    StarterTemplate("loot_scaling", _TITLES["loot_scaling"], "dropsetinfo", {
        "selector": {"kind": "query", "where": [{"field": ["DropInfoData", "*", "_percent"], "op": "lt",
                                                 "value": 1000000}]},
        "target": ["DropInfoData", "*", "_percent"],
        "operation": {"op": "multiply", "factor": 2, "max": 1000000},
    }),
    StarterTemplate("inventory_slots", _TITLES["inventory_slots"], "inventory", {
        "selector": {"kind": "query", "where": [{"field": "_maxSlotCount", "op": "lt", "value": 65535}]},
        "target": "_maxSlotCount",
        "operation": {"op": "multiply", "factor": 1.5, "max": 65535},
    }),
    StarterTemplate("skill_cooldowns", _TITLES["skill_cooldowns"], "skill", {
        "selector": {"kind": "query", "where": [{"field": "_cooltime", "op": "gt", "value": 0}]},
        "target": "_cooltime",
        "operation": {"op": "multiply", "factor": 0.75, "round": "nearest", "min": 0},
    }),
)


def template(key: str) -> StarterTemplate:
    return next(item for item in STARTER_TEMPLATES if item.key == key)


__all__ = ["STARTER_TEMPLATES", "StarterTemplate", "template", "template_title"]
