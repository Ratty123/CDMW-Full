"""`multichangeinfo.pabgb`: enhancement (and crafting) transition rows, and how to clone them.

An item's `_multiChangeInfoList` is a `u32 count` plus that many u32 keys inside its
ItemInfo row; each key names a row here. Measured on the shipped table (18,540 rows,
2026-08-17): a row is `u32 key, u32 len, name, NUL, ...` and the enhancement rows are
named `<item internal name>_<level>`, one per step, and carry the item's own key 24
bytes after the name's NUL (17,032 of the 17,831 rows named that way; the rest are
crafting recipes whose result differs from the name). Ziane's sword lists fourteen
such rows, `Ziane_OneHandSword_0..13`, and no other sword references them.

A clone that shares the template's rows enhances through rows that name the template
(the form the in-game-verified spike shipped); a clone with rows of its own gets each
row copied under a new key and name with the item key repointed. Everything else in a
row (materials, conditions, the recipe description's localisation key) is carried
opaque. Cloned rows are unproven in game.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional, Sequence, Tuple

from cdmw.core.iteminfo_row import ItemInfoRow
from cdmw.core.structured_binary_editor import (
    append_table_rows,
    next_static_info_index,
    parse_pabgh_table,
    set_row_static_info_index,
)
from cdmw.domain.cancellation import raise_if_cancelled

MULTICHANGEINFO_PAYLOAD_PATH = "gamedata/binary__/client/bin/multichangeinfo.pabgb"
MULTICHANGEINFO_HEADER_PATH = "gamedata/binary__/client/bin/multichangeinfo.pabgh"
DEFAULT_MULTICHANGE_KEY_RANGE = range(1_990_000, 2_000_000)

_ITEM_AFTER_NAME = 24


class MultiChangeError(ValueError):
    """Raised when a row does not read as a transition row, or a clone is refused."""


@dataclass(frozen=True, slots=True)
class MultiChangeRow:
    raw: bytes
    key: int
    name: str
    #: The item key 24 bytes after the name's NUL; None when the bytes are not there.
    item_key: Optional[int]
    layout: str = 'legacy'
    key_layout: Optional[str] = field(default=None, compare=False, repr=False)

    @property
    def name_end(self) -> int:
        return 8 + len(self.name.encode("utf-8")) + 1

    @property
    def level_suffix(self) -> Optional[int]:
        _base, _sep, tail = self.name.rpartition("_")
        return int(tail) if _sep and tail.isdigit() else None


def parse_multichange_row(raw: bytes, *, key: Optional[int] = None, name: str = "", key_layout: Optional[str] = None) -> MultiChangeRow:
    data = bytes(raw)
    from cdmw.core.new_item_record import named_prefix, RecordError
    try:
        own, resolved_name, _blocked, generation, _reader = named_prefix(data, key=key, name=name, key_layout=key_layout)
    except RecordError:
        generation = 'legacy'  # Preserve the legacy codec's specific diagnostics.
    if generation in ('compact', 'indexed') and key is not None and own != key:
        raise MultiChangeError(f'row key {own} does not match the directory key {key}')
    if generation in ('compact', 'indexed'):
        from cdmw.core.compact_static import read_compact_layout
        resolved_kl = key_layout or ('indexed' if generation == 'indexed' else 'named')
        layout = read_compact_layout(data, 'multichangeinfo', key_layout=resolved_kl)
        from cdmw.core.new_item_record import Cursor
        cursor = Cursor(layout.data('_fixedMaterialDataList'))
        item = cursor.unpack('I') if cursor.count() else None
        return MultiChangeRow(data, own, resolved_name, item, 'compact', resolved_kl)
    if len(data) < 9:
        raise MultiChangeError("row is too short for a key and a name")
    row_key, length = struct.unpack_from("<II", data, 0)
    if key is not None and int(key) != row_key:
        raise MultiChangeError(f"row key {row_key} does not match the directory key {int(key)}")
    if 8 + length + 1 > len(data) or data[8 + length] != 0:
        raise MultiChangeError(f"multichange {row_key}: the name is not NUL-terminated where its length says")
    name = data[8:8 + length].decode("utf-8", "replace")
    at = 8 + length + 1 + _ITEM_AFTER_NAME
    item = struct.unpack_from("<I", data, at)[0] if at + 4 <= len(data) else None
    return MultiChangeRow(raw=data, key=row_key, name=name, item_key=item)


def parse_multichange_table(
    payload: bytes, header: bytes, *, stop_event: object | None = None,
    known: Mapping[int, MultiChangeRow] | None = None,
) -> Tuple[MultiChangeRow, ...]:
    """Every row; `stop_event` is asked before each one (a paused read waits there).

    A row in `known` (row key -> row read before) is used as it is when its bytes are the same.
    """

    table = parse_pabgh_table(header, payload=payload)
    rows = []
    for row, s, e in table.row_spans(len(payload)):
        raise_if_cancelled(stop_event)
        prior = (known or {}).get(row.row_id)
        if prior is not None and (prior.raw, prior.key_layout, prior.name) == (payload[s:e], table.key_layout, row.string_key):
            rows.append(prior)
            continue
        rows.append(parse_multichange_row(payload[s:e], key=row.row_id, name=row.string_key, key_layout=table.key_layout))
    return tuple(rows)


def find_multichange_keys(row: ItemInfoRow, known_keys: Iterable[int]) -> Tuple[int, ...]:
    """The keys of the item's `_multiChangeInfoList`: a u32 count followed by that many known keys.

    The list sits after the model stem hashes, before the stat block; it is found by
    its own shape rather than at a fixed offset, so a row with no list yields ().
    """

    known = set(int(k) for k in known_keys)
    from cdmw.core.item_layout import read_item_layout, counted_integers
    from cdmw.core.new_item_record import RecordError
    try:
        layout = read_item_layout(row.raw, key_layout=getattr(row, "key_layout", None))
    except RecordError:
        layout = None
    if layout is not None:
        keys = counted_integers(layout, '_multiChangeInfoList')
        return keys if all(key in known for key in keys) else ()
    raw = row.raw
    stop = row.stat_block_offset if row.stat_block_offset is not None else len(raw)
    best: Tuple[int, ...] = ()
    for offset in range(row.prefix_end, stop - 7):
        count = struct.unpack_from("<I", raw, offset)[0]
        if not 1 <= count <= 64 or offset + 4 + 4 * count > stop:
            continue
        values = struct.unpack_from(f"<{count}I", raw, offset + 4)
        if all(value in known for value in values) and count > len(best):
            best = tuple(values)
    return best


def transition_rows_for(rows: Mapping[int, MultiChangeRow], keys: Sequence[int], item_key: int) -> Tuple[MultiChangeRow, ...]:
    """The listed rows that name `item_key` 24 bytes after their name: the item's own enhancement steps."""

    out = []
    for key in keys:
        row = rows.get(int(key))
        if row is not None and row.item_key == int(item_key):
            out.append(row)
    return tuple(out)


def clone_multichange_row(row: MultiChangeRow, *, key: int, name: str, item_key: int) -> bytes:
    """The row under a new key and name, pointing at `item_key`; every other byte kept."""

    if not 0 < int(key) <= 0xFFFFFFFF:
        raise MultiChangeError("the new key must be a positive u32")
    if row.layout == 'compact':
        from cdmw.core.compact_static import read_compact_layout
        from cdmw.core.item_layout import replace_layout_fields
        from cdmw.core.new_item_record import text_bytes
        layout = read_compact_layout(row.raw, 'multichangeinfo', key_layout=row.key_layout)
        materials = bytearray(layout.data('_fixedMaterialDataList'))
        if len(materials)<8 or row.item_key is None:
            raise MultiChangeError('Compact enhancement has no source item ingredient.')
        struct.pack_into('<I',materials,4,item_key)
        changes = {'_key': struct.pack('<I', key), '_fixedMaterialDataList': bytes(materials)}
        if '_stringKey' in layout.fields:
            changes['_stringKey'] = text_bytes(name)
        return replace_layout_fields(layout, changes).raw
    if row.item_key is None:
        raise MultiChangeError(f"multichange {row.key} ({row.name}) has no item key to repoint")
    encoded = str(name or "").encode("utf-8")
    if not encoded or len(encoded) > 255:
        raise MultiChangeError("the new name must be 1..255 bytes")
    rest = bytearray(row.raw[row.name_end:])
    struct.pack_into("<I", rest, _ITEM_AFTER_NAME, int(item_key))
    return struct.pack("<II", int(key), len(encoded)) + encoded + b"\x00" + bytes(rest)


def allocate_multichange_keys(used: Iterable[int], count: int, *, key_range: range = DEFAULT_MULTICHANGE_KEY_RANGE) -> Tuple[int, ...]:
    taken = set(int(k) for k in used)
    out = []
    if int(count) <= 0:
        return ()
    for candidate in key_range:
        if candidate not in taken:
            out.append(candidate)
            if len(out) == int(count):
                return tuple(out)
    raise MultiChangeError(f"no {count} free multichange keys in {key_range.start}..{key_range.stop - 1}")


def clone_transition_rows(
    payload: bytes,
    header: bytes,
    rows: Sequence[MultiChangeRow],
    *,
    new_item_key: int,
    new_item_name: str,
    new_keys: Sequence[int],
    extra_pairs: Sequence[Tuple[bytes, bytes]] = (),
) -> Tuple[bytes, bytes, Mapping[int, int]]:
    """Append clones of `rows` for a new item; return (payload, header, old key -> new key)."""

    if len(new_keys) != len(rows):
        raise MultiChangeError("one new key per transition row")
    mapping = {}
    encoded = []
    names = []
    for row, key in zip(rows, new_keys):
        suffix = row.level_suffix
        name = f"{new_item_name}_{suffix}" if suffix is not None else f"{new_item_name}_{row.name.rsplit('_', 1)[-1]}"
        encoded.append(clone_multichange_row(row, key=int(key), name=name, item_key=int(new_item_key)))
        names.append(name)
        mapping[row.key] = int(key)
    table = parse_pabgh_table(header, payload=payload)
    if table.header_format == "indexed_3840":
        next_index = next_static_info_index((payload, header), *extra_pairs)
        encoded = [set_row_static_info_index(row, table.key_width, next_index + i) for i, row in enumerate(encoded)]
        payload, header = append_table_rows(payload, header, encoded, string_keys=names)
    else:
        payload, header = append_table_rows(payload, header, encoded)
    return payload, header, mapping


__all__ = [
    "DEFAULT_MULTICHANGE_KEY_RANGE",
    "MULTICHANGEINFO_HEADER_PATH",
    "MULTICHANGEINFO_PAYLOAD_PATH",
    "MultiChangeError",
    "MultiChangeRow",
    "allocate_multichange_keys",
    "clone_multichange_row",
    "clone_transition_rows",
    "find_multichange_keys",
    "parse_multichange_row",
    "parse_multichange_table",
    "transition_rows_for",
]
