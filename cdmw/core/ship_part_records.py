"""The table rows of a cloned or edited ship part.

On the 102 DLC ship parts (2026-11-25) the item and gimmick keys sit in exactly these
places, so a clone changes exactly them and keeps every other byte of the donor rows:

* ItemInfo: `_key`, `_stringKey`, `_itemName`/`_itemDesc` (Create New Item's own
  identity edit, `clone_iteminfo_row`), `_gimmickInfo` and the gimmick key of every
  docking record (`_dockingChildData`, `_changeCharacterDockingChildDataList`);
* GimmickInfo: `_key`, `_stringKey`, `_prefabPath`, `_gimmickName` (the text key
  `gimmick key << 32 | 0x200` and that key as text; all 172 ship gimmicks have that
  shape) and `_convertItemInfo` where it names the donor item (101 of 172; the other
  71 hold 0).

Stat and price edits rewrite existing values in place; adding a stat a part does not
ship needs a row rebuild and is refused. Nothing here reads or writes an archive.
"""

from __future__ import annotations

import struct
from typing import Mapping, Optional, Sequence

from cdmw.core.compact_static import field_bytes, field_payload, read_compact_layout
from cdmw.core.item_layout import replace_layout_fields
from cdmw.core.new_item_record import RecordError, text_bytes
from cdmw.core.ship_gimmick_graph import ShipGraphError, rebind_item_gimmicks

__all__ = [
    "GIMMICK_TEXT_TAG",
    "ShipRecordError",
    "apply_item_values",
    "clone_ship_gimmick",
    "clone_ship_item",
    "gimmick_string_key",
    "gimmick_text_key",
]

GIMMICK_TEXT_TAG = 0x200


class ShipRecordError(ValueError):
    """A donor row is not shaped like a shipped ship part's, or an edit has no target."""


def gimmick_text_key(key: int) -> int:
    return (int(key) << 32) | GIMMICK_TEXT_TAG


def _gimmick_layout(raw: bytes, *, key_layout: Optional[str] = None):
    try:
        return read_compact_layout(bytes(raw), "gimmickinfo", key_layout=key_layout)
    except RecordError as exc:
        raise ShipRecordError(f"The gimmick row cannot be read: {exc}") from exc


def _u32(layout, name: str) -> int:
    payload = field_payload(layout, name)
    if payload is None or len(payload) != 4:
        raise ShipRecordError(f"{name} is not a key in this row.")
    return int.from_bytes(payload, "little")


def gimmick_string_key(raw: bytes, *, key_layout: Optional[str] = None, name: str = "") -> str:
    layout = _gimmick_layout(raw, key_layout=key_layout)
    if "_stringKey" not in layout.fields:
        return str(name or "")
    payload = field_payload(layout, "_stringKey") or b""
    return payload[4:].decode("utf-8", "replace") if len(payload) >= 4 else ""


def clone_ship_gimmick(raw: bytes, *, source_key: int, new_key: int, donor_item: int, new_item: int,
                       prefab_value: str, string_key: str, key_layout: Optional[str] = None,
                       static_info_index: int = 0) -> bytes:
    """The donor gimmick row as the clone's own gimmick."""

    layout = _gimmick_layout(raw, key_layout=key_layout)
    if _u32(layout, "_key") != int(source_key):
        raise ShipRecordError(f"GimmickInfo row {source_key} carries another key.")
    name = layout.data("_gimmickName")
    old_text_key = gimmick_text_key(source_key)
    if len(name) < 13 or struct.unpack_from("<Q", name, 1)[0] != old_text_key or name[9:] != text_bytes(str(old_text_key)):
        raise ShipRecordError(f"GimmickInfo {source_key} has no name of the shipped ship-gimmick shape.")
    old_prefab = field_payload(layout, "_prefabPath") or b""
    if len(old_prefab) < 4 or not str(prefab_value).lower().endswith(".prefab"):
        raise ShipRecordError(f"GimmickInfo {source_key} names no prefab.")
    if old_prefab[4:5] == b"/" and not str(prefab_value).startswith("/"):
        raise ShipRecordError("The new prefab path must keep the donor path's leading slash.")
    new_text_key = gimmick_text_key(new_key)
    edits = {
        "_key": field_bytes(layout, "_key", struct.pack("<I", int(new_key))),
        "_prefabPath": field_bytes(layout, "_prefabPath", text_bytes(str(prefab_value))),
        "_gimmickName": name[:1] + struct.pack("<Q", new_text_key) + text_bytes(str(new_text_key)),
    }
    if "_stringKey" in layout.fields:
        edits["_stringKey"] = field_bytes(layout, "_stringKey", text_bytes(str(string_key)))
    elif "_staticInfoIndex" in layout.fields:
        edits["_staticInfoIndex"] = field_bytes(layout, "_staticInfoIndex", struct.pack("<I", int(static_info_index)))
    convert = field_payload(layout, "_convertItemInfo")
    if convert is not None and len(convert) == 4 and int.from_bytes(convert, "little") == int(donor_item):
        edits["_convertItemInfo"] = field_bytes(layout, "_convertItemInfo", struct.pack("<I", int(new_item)))
    try:
        return replace_layout_fields(layout, edits).raw
    except RecordError as exc:
        raise ShipRecordError(f"The gimmick clone could not be written: {exc}") from exc


def clone_ship_item(raw: bytes, *, donor_key: int, new_key: int, string_key: str, name_key: str,
                    desc_key: Optional[str], gimmick_map: Mapping[int, int],
                    key_layout: Optional[str] = None, donor_string_key: str = "") -> bytes:
    """The donor ItemInfo row as the clone: identity, texts and its own gimmicks."""

    from cdmw.core.iteminfo_row import ItemInfoRowError, clone_iteminfo_row, parse_iteminfo_row

    try:
        row = parse_iteminfo_row(bytes(raw), string_key=str(donor_string_key), key_layout=key_layout)
        if row.key != int(donor_key):
            raise ShipRecordError(f"ItemInfo row {donor_key} carries another key.")
        cloned = clone_iteminfo_row(row, key=int(new_key), string_key=str(string_key), name_key=str(name_key),
                                    desc_key=desc_key)
    except (ItemInfoRowError, RecordError) as exc:
        raise ShipRecordError(f"Item {donor_key} cannot be cloned: {exc}") from exc
    try:
        return rebind_item_gimmicks(cloned, gimmick_map, key_layout=key_layout)
    except ShipGraphError as exc:
        raise ShipRecordError(f"Item {donor_key}: {exc}") from exc


def apply_item_values(raw: bytes, *, stats: Sequence[tuple[int, int, int]] = (),
                      prices: Sequence[tuple[int, int]] = (), key_layout: Optional[str] = None) -> bytes:
    """The row with existing stat values `(level, status, value)` and prices `(currency, price)` set."""

    from cdmw.core.iteminfo_row import ItemInfoRowError, parse_iteminfo_row, set_price, set_stat_value

    out = bytes(raw)
    try:
        for level, status, value in stats:
            out = set_stat_value(parse_iteminfo_row(out, key_layout=key_layout), int(level), int(status), int(value))
        for currency, price in prices:
            out = set_price(parse_iteminfo_row(out, key_layout=key_layout), int(currency), int(price))
    except ItemInfoRowError as exc:
        raise ShipRecordError(str(exc)) from exc
    return out
