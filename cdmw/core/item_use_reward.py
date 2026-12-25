"""The ItemUseInfo DropSet-reference variant and its ItemInfo consumer list.

The common use header and nine-byte condition references are kept unchanged.
Inline reward variants are refused until their complete boundaries are decoded.
"""
from dataclasses import dataclass
import struct
from cdmw.core.new_item_record import Cursor, RecordError, text_bytes


@dataclass(frozen=True, slots=True)
class ItemUseReward:
    key: int
    name: str
    use_header: bytes
    conditions: tuple[bytes, ...]
    reward_key: int
    tail: bytes
    generation: str = 'legacy'
    static_info_index: int = 0


def _read_item_use_tail(reader, count, *, inline_conditions):
    if inline_conditions:
        from cdmw.core.compact_static import consume_optional_condition
        conditions = tuple(consume_optional_condition(reader) + reader.take(5) for _ in range(count))
    else:
        conditions = tuple(reader.take(9) for _ in range(count))
    if reader.take(1) != b"\1":
        raise RecordError("Inline item-use rewards are not decoded")
    reward = reader.unpack("I")
    tail = reader.take(7)
    if tail[:2] != b"\0\x0e" or tail[-1] not in (0, 1):
        raise RecordError("Unsupported item-use reward metadata")
    reader.finish()
    return conditions, reward, tail


def parse_item_use_reward(raw, *, name="", key_layout=None):
    from cdmw.core.new_item_record import named_prefix
    key, resolved_name, blocked, generation, reader = named_prefix(raw, name=name, key_layout=key_layout)
    static_info_index = struct.unpack_from("<I", raw, 4)[0] if generation == 'indexed' else 0
    if blocked:
        raise RecordError("Blocked item use")
    header = reader.take(19)
    if header[0] != 2:
        raise RecordError("This item-use variant does not grant a reward set")
    count = reader.count()
    if generation == 'indexed' and count > 0:
        start = reader.pos
        try:
            probe = Cursor(raw)
            probe.pos = start
            conditions, reward, tail = _read_item_use_tail(probe, count, inline_conditions=True)
        except RecordError as exc_inline:
            try:
                probe = Cursor(raw)
                probe.pos = start
                conditions, reward, tail = _read_item_use_tail(probe, count, inline_conditions=False)
            except RecordError:
                raise exc_inline
    else:
        conditions, reward, tail = _read_item_use_tail(reader, count, inline_conditions=False)
    return ItemUseReward(key, resolved_name, header, conditions, reward, tail, generation, static_info_index)


def encode_item_use_reward(row):
    if row.generation == 'indexed':
        prefix = struct.pack('<II', row.key, row.static_info_index)
        key_layout = 'indexed'
    elif row.generation == 'compact':
        prefix = text_bytes(row.name) + struct.pack('<I', row.key)
        key_layout = 'named'
    else:
        prefix = struct.pack('<I', row.key) + text_bytes(row.name)
        key_layout = 'prefix'
    result = (prefix + b"\0" + row.use_header
              + struct.pack("<I", len(row.conditions)) + b"".join(row.conditions)
              + b"\1" + struct.pack("<I", row.reward_key) + row.tail)
    if parse_item_use_reward(result, name=row.name, key_layout=key_layout) != row:
        raise RecordError("Edited item-use reward did not round-trip")
    return result


def item_use_references(row, known_keys):
    """Return the bounded, nonempty ItemInfo use-list or reject its shape."""
    offset, keys = item_use_list(row)
    if any(key not in known_keys for key in keys):
        raise RecordError("ItemInfo use-list references are not proven")
    return offset, keys


def item_use_list(row):
    """The nonempty use list one ItemInfo row holds, before its keys are checked against the use table."""
    from cdmw.core.item_layout import read_item_layout, counted_integers
    try:
        layout = read_item_layout(row.raw, key_layout=getattr(row, 'key_layout', None))
    except RecordError:
        layout = None
    if layout is not None:
        keys = counted_integers(layout, '_itemUseInfoList')
        if not keys:
            raise RecordError('ItemInfo has no verified nonempty use list.')
        return layout.fields['_itemUseInfoList'].start, keys
    offset = row.prefix_end + 12
    stop = row.stat_block_offset if row.stat_block_offset is not None else len(row.raw)
    if offset + 4 > stop:
        raise RecordError("ItemInfo use-list boundary is not proven")
    count = struct.unpack_from("<I", row.raw, offset)[0]
    if not 1 <= count <= 128 or offset + 4 + count * 4 > stop:
        raise RecordError("ItemInfo has no supported nonempty use list")
    return offset, struct.unpack_from(f"<{count}I", row.raw, offset + 4)


def replace_item_use_reference(row, known_keys, index, old_key, new_key):
    offset, keys = item_use_references(row, known_keys)
    if not 0 <= index < len(keys) or keys[index] != old_key:
        raise RecordError("The selected reward consumer has changed")
    result = bytearray(row.raw)
    if row.layout_generation == 'compact':
        offset += 1  # The nonempty use list has a declared presence flag.
    struct.pack_into("<I", result, offset + 4 + 4 * index, new_key)
    return bytes(result)
