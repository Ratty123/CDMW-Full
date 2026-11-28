"""Game table edits inside a Create New Item plan.

The spec's `table_edits` change values in existing rows of other game tables (skills,
characters, drop sets and so on). They are applied after the item steps on the table bytes
the plan already holds, so an edit to a table the new item also changes (a drop set that
gains the item as a reward) stacks on that change. Edits reach DMM mod folders only: an
item package records its own item, not changes to unrelated stock rows.
"""

from __future__ import annotations

import threading
from typing import Optional

from cdmw.services.game_table_edits import (
    TableEditError,
    TableEditIndex,
    TableLayer,
    compose_table_edits,
    describe_edit,
    group_edits,
    load_table_index,
)


#: Tables a Create New Item plan may change values in. The wider curated whitelist (items,
#: shops and the rest) is edited from Browse Archives or Game Tables instead: a New Item DMM
#: export turns its own shop and item changes into DMM operations, and an edited copy of a
#: shipped row there is not proven to survive that.
NEW_ITEM_TABLES = frozenset({"characterinfo", "dropsetinfo", "gameplayvariableinfo", "inventory", "mercenaryinfo",
                             "skill", "wantedinfo", "aimovespeedinfo", "gimmickinfo"})


def _stem(pair) -> str:
    name = pair.payload_entry.path.replace("\\", "/").rsplit("/", 1)[-1]
    return name[: -len(".staticinfobody")] if name.lower().endswith(".staticinfobody") else name


def snapshot_layers(snapshot, table: str, data=None) -> list[TableLayer]:
    """The base and DLC copies of `table` the snapshot read; `data` maps a pair to (body, header)."""

    from cdmw.services.new_item_tables import table_pairs

    layers = []
    for pair in table_pairs(snapshot, table):
        body, header = data(pair) if data is not None else (pair.payload, pair.header)
        layers.append(TableLayer(_stem(pair), bytes(header), bytes(body), pair))
    return layers


def load_snapshot_table_index(snapshot, table: str, *,
                              stop_event: Optional[threading.Event] = None) -> TableEditIndex:
    layers = snapshot_layers(snapshot, table)
    if not layers:
        raise TableEditError(f"The game archives have no {table} table.")
    return load_table_index(table, layers, stop_event=stop_event)


def plan_table_edits(planner) -> None:
    from cdmw.services.new_item_planning import NewItemPlanError

    edits = tuple(getattr(planner.spec, "table_edits", ()) or ())
    if not edits:
        return
    if planner.independent:
        raise NewItemPlanError(
            "Game table edits are written to DMM mod folders only. Clear them on the Game tables tab "
            "to write an item package.")
    try:
        grouped = group_edits(edits)
        outside = sorted(set(grouped) - NEW_ITEM_TABLES)
        if outside:
            raise NewItemPlanError(
                f"Create New Item does not change values in {', '.join(outside)}. Edit them in Game Tables or in "
                "Browse Archives (Edit Game Table Values), which write their own DMM mod.")
        for table, table_edits in grouped.items():
            layers = snapshot_layers(planner.snapshot, table, planner.table_data)
            composed = compose_table_edits(table, layers, table_edits)
            planner.patch(composed.source.payload_entry, composed.body,
                          f"Game table edits: {len(table_edits)} value(s) in {table}")
            # The row directory is unchanged, but a mod manager reads the pair together.
            planner.patch(composed.source.header_entry, composed.header, f"Game table directory: {table}")
            for edit in table_edits:
                planner.log(describe_edit(edit))
    except TableEditError as exc:
        raise NewItemPlanError(str(exc)) from exc


def plan_cdpatch_companions(planner) -> None:
    """Compile the draft's `.cdpatch` companion recipes into the plan's table bytes.

    Runs after `plan_table_edits`, against the bytes the plan already holds, so a recipe
    for a table the item (or a table edit) also changes stacks on that change instead of
    overwriting it. Never silently dropped: an item package, a table Create New Item
    cannot carry, a table the game lacks or a refused / conflicting recipe stops the plan.
    """

    from cdmw.services.cdpatch_service import CdpatchServiceError, build_cdpatch, compose_build
    from cdmw.services.new_item_planning import NewItemPlanError

    recipes = tuple(getattr(planner.spec, "cdpatch_companions", ()) or ())
    if not recipes:
        return
    names = ", ".join(recipe.title or recipe.id for recipe in recipes)
    if planner.independent:
        raise NewItemPlanError(
            f".cdpatch companion rules ({names}) are written to DMM mod folders only. Remove them under Step 4 > "
            "Game Tables / .cdpatch to write an item package.")
    with_appends = [recipe.title or recipe.id for recipe in recipes if getattr(recipe, "dmm_appends", ())]
    if with_appends:
        raise NewItemPlanError(
            f".cdpatch companion recipe(s) ({', '.join(with_appends)}) contain DMM append entries, which Create New Item "
            "cannot compile. Export those recipes from a .cdmwproj project instead.")
    tables = set().union(*(recipe.tables() for recipe in recipes))
    outside = sorted(tables - NEW_ITEM_TABLES)
    if outside:
        raise NewItemPlanError(
            f"The companion rules change {', '.join(outside)}, which Create New Item does not write. Export those "
            "recipes from Game Tables (.cdpatch), which writes its own DMM mod.")
    layers_by_table = {}
    for table in sorted(tables):
        layers = snapshot_layers(planner.snapshot, table, planner.table_data)
        if not layers:
            raise NewItemPlanError(f"The companion rules change {table}, but the game archives have no {table} table.")
        layers_by_table[table] = layers
    try:
        build = build_cdpatch(recipes, layers_by_table, stop_event=planner.stop_event)
        if build.blocked:
            raise NewItemPlanError("The .cdpatch companion rules cannot be applied:\n" + "\n".join(build.problems()))
        if not build.edits:
            planner.log(f".cdpatch companions ({names}) change no value of the current game.")
            return
        composed = compose_build(build, layers_by_table)
    except CdpatchServiceError as exc:
        raise NewItemPlanError(f".cdpatch companion rules: {exc}") from exc
    counts: dict[str, int] = {}
    for edit in build.edits:
        counts[edit.table] = counts.get(edit.table, 0) + 1
    for table, layer in composed.items():
        planner.patch(layer.source.payload_entry, layer.body,
                      f".cdpatch companions: {counts.get(table, 0)} value(s) in {table}")
        planner.patch(layer.source.header_entry, layer.header, f"Game table directory: {table}")
    for recipe in recipes:
        planner.log(f".cdpatch companion {recipe.title or recipe.id}: {len(recipe.rules)} rule(s) applied.")


__all__ = ["NEW_ITEM_TABLES", "load_snapshot_table_index", "plan_cdpatch_companions", "plan_table_edits",
           "snapshot_layers"]
