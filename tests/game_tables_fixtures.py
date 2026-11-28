"""Shared synthetic game-table fixtures for relation service and MCP tool tests."""

from __future__ import annotations

import struct

from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.services.game_table_edits import TableLayer
from cdmw.services.game_table_relation_service import GameTableRelationService
from tests.compact_item_fixtures import table, text
from tests.test_static_table_records import _key_width, _minimal


def skill_row(key: int, parent: int, cooltime: int) -> bytes:
    out = bytearray()
    _minimal(READERS[TABLE_READERS["skill"]], out, {
        "_stringKey": text(f"Skill_{key}"), "_key": key.to_bytes(_key_width("skill"), "little"),
        "_parentSkill": struct.pack("<I", parent), "_cooltime": struct.pack("<I", cooltime),
        "_maxLevel": struct.pack("<I", 5)})
    return bytes(out)


def skill_layers():
    body, header = table([(1, skill_row(1, 0, 10)), (2, skill_row(2, 1, 20)), (3, skill_row(3, 2, 0))],
                         width=_key_width("skill"))
    return [TableLayer("skill", header, body)]


def dropset_layers():
    from tests.test_cdpatch_compiler import dropset

    body, header = table([(1024, dropset(1024, "DropSet_Boss_Example", [500000, 1000000, 250000])),
                          (2048, dropset(2048, "DropSet_Full", [1000000]))], width=4)
    return [TableLayer("dropsetinfo", header, body)]


def named_inventory_layers():
    """inventory_layers() with a localized-name key in each bag's name field."""
    from tests.test_static_table_records import inventory_row

    def named(key, name, default, maximum):
        raw = bytearray(inventory_row(key, name, default, maximum))
        # The second LocalStringInfo (the bag's name) sits 13 + 4 bytes before the two cooltimes and the list.
        at = len(raw) - 4 - 8 - (1 + 8 + 4)
        raw[at + 1:at + 9] = struct.pack("<Q", 7000 + key)
        return bytes(raw)

    base_body, base_header = table([(1, named(1, "Money", 20, 240)), (2, named(2, "Character", 50, 240)),
                                    (3, named(3, "Quest", 300, 300))], width=2)
    dlc_body, dlc_header = table([(2, named(2, "Character", 60, 240)), (9, named(9, "DlcHouse", 10, 99))], width=2)
    return [TableLayer("inventory", base_header, base_body), TableLayer("inventory.dlc_01", dlc_header, dlc_body)]


class Calls:
    def __init__(self):
        self.layers = []
        self.factory = 0


def service(calls: Calls):
    data = {"inventory": named_inventory_layers(), "skill": skill_layers(), "dropsetinfo": dropset_layers()}

    def layers(name, _stop):
        calls.layers.append(name)
        if name not in data:
            raise ValueError(f"The game archives have no {name} table.")
        return data[name]

    return GameTableRelationService(layers, texts=lambda category, _stop: {"7001": "Coin Purse", "7002": "Backpack"}
                                    if category == "inventory" else {}, identity=lambda _stop: {"exe": "test"})
