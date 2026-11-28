"""Bounded ItemInfo values for DMM's snake-case V3 intent vocabulary.

Only changed, completely decoded fields are emitted. Unchanged opaque fields stay
on the donor. Names follow the public V3 schema at dmm-parser 2e3b7a59c49f;
this module neither imports that parser nor claims manager/runtime validation.
The 2.05 shop value's raw_h byte follows dmm-parser 9778425d672b.
"""
from cdmw.core.compact_static import field_payload
from cdmw.core.item_layout import read_item_layout
from cdmw.core.new_item_record import Cursor, RecordError


def record(reader, fields):
    return {name: reader.unpack(fmt) for name, fmt in fields}


def array(reader, read):
    return [read(reader) for _ in range(reader.count())]


def local_string(reader):
    return dict(category=reader.unpack('B'), index=reader.unpack('Q'), default=reader.text())


def price(reader):
    return dict(key=reader.unpack('I'), price=record(reader,
        (('price', 'Q'), ('sym_no', 'I'), ('item_info_wrapper', 'I'))))


def enchant(reader, *, generation='current'):
    level = reader.unpack('H')
    stats = {name: array(reader, lambda r: record(r, (('stat', 'I'), ('change_mb', fmt))))
             for name, fmt in (('max_stat_list', 'q'), ('regen_stat_list', 'q'),
                               ('stat_list_static', 'q'), ('stat_list_static_level', 'b'))}
    prices = array(reader, price)
    equip_buffs = array(reader, lambda r: record(r, (('buff', 'I'), ('level', 'I'))))
    if generation == 'compact':
        passive = array(reader, lambda r: record(r, (('buff', 'I'), ('level', 'I'))))
        if passive:
            raise RecordError('DMM V3: equipment passive buffs are unsupported.')
    return dict(level=level, enchant_stat_data=stats, buy_price_list=prices,
                equip_buffs=equip_buffs,
                unk_u32_112=reader.unpack('I'))


def drop_default(reader):
    result = dict(drop_enchant_level=reader.unpack('H'),
                  socket_item_list=array(reader, lambda r: r.unpack('I')),
                  add_socket_material_item_list=array(reader,
                      lambda r: record(r, (('item', 'I'), ('value', 'Q')))))
    kind = reader.unpack('B')
    if kind not in (0, 3, 9, 14, 15, 16, 17, 18, 255):
        raise RecordError('DMM V3: unsupported default sub-item variant.')
    result['default_sub_item'] = dict(type_id=kind, value=reader.unpack('I') if kind in (0, 3, 9) else None)
    result.update(socket_valid_count=reader.unpack('B'), use_socket=reader.unpack('B'))
    return result


# Explicit aliases avoid guessing names from reflection spelling (including its
# historical typos). Widths and signedness must match DMM's JSON writer.
_SCALARS = {
    '_maxStackCount': ('max_stack_count', 'Q'),
    '_equipableLevel': ('equipable_level', 'I'),
    '_itemTier': ('item_tier', 'B'),
    '_maxEndurance': ('max_endurance', 'H'),
    '_isBlockedStoreSell': ('is_blocked_store_sell', 'B'),
    '_discardable': ('discardable', 'B'),
    '_isImportantItem': ('is_important_item', 'B'),
    '_isDestoryWhenBroken': ('is_destroy_when_broken', 'B'),
    '_isPreservedOnExtract': ('is_preserved_on_extract', 'B'),
    '_canDisassemble': ('can_disassemble', 'B'),
    '_isExtractAbleItem': ('is_extract_able_item', 'B'),
    '_extractAdditionalDropSetInfo': ('extract_additional_drop_set_info', 'I'),
    '_minimumExtractEnchantLevel': ('minimum_extract_enchant_level', 'H'),
    '_itemChargeType': ('item_charge_type', 'B'),
    '_sharedCoolTimeGroupNameHash': ('shared_cool_time_group_name_hash', 'I'),
}
_LISTS = {'_multiChangeInfoList': 'multi_change_info_list', '_itemUseInfoList': 'item_use_info_list'}


def item_patches(source, final, *, key_layout=None, source_string_key=None, final_string_key=None):
    """Every changed byte belongs to a typed field, or the export refuses."""
    before, after = read_item_layout(source, key_layout=key_layout), read_item_layout(final, key_layout=key_layout)
    if before.generation != after.generation or set(before.fields) != set(after.fields):
        raise RecordError('DMM V3: incompatible ItemInfo layouts.')
    patches = []
    for field in after.fields:
        if field in ('_key', '_staticInfoIndex') or before.data(field) == after.data(field):
            continue
        payload = field_payload(after, field)
        if payload is None:
            if field in _LISTS:
                path, value = _LISTS[field], []
            elif field in ('_enchantDataList', '_priceList', '_equipPassiveSkillList', '_repairDataList'):
                path = {
                    '_enchantDataList': 'enchant_data_list',
                    '_priceList': 'price_list',
                    '_equipPassiveSkillList': 'equip_passive_skill_list',
                    '_repairDataList': 'repair_data_list',
                }[field]
                value = []
            elif field == '_dropDefaultData':
                path, value = 'drop_default_data', None
            else:
                raise RecordError(f'DMM V3 cannot represent cleared ItemInfo field {field}.')
            patches.append(dict(path=path, new=value))
            continue
        reader = Cursor(payload)
        if field in _SCALARS:
            path, fmt = _SCALARS[field]
            value = reader.unpack(fmt)
        elif field in _LISTS:
            path, value = _LISTS[field], array(reader, lambda r: r.unpack('I'))
        elif field == '_stringKey':
            path, value = 'string_key', reader.text()
        elif field in ('_itemName', '_itemDesc'):
            path, value = {'_itemName': 'item_name', '_itemDesc': 'item_desc'}[field], local_string(reader)
        elif field == '_enchantDataList':
            path, value = 'enchant_data_list', array(reader, lambda r: enchant(r, generation=after.generation))
        elif field == '_priceList':
            path, value = 'price_list', array(reader, price)
        elif field == '_dropDefaultData':
            path, value = 'drop_default_data', drop_default(reader)
        elif field == '_equipPassiveSkillList':
            path = 'equip_passive_skill_list'
            value = array(reader, lambda r: record(r, (('skill', 'I'), ('level', 'I'))))
            if len(value) > 4:
                raise RecordError('DMM V3: at most four equipment passive skills are supported.')
        elif field == '_repairDataList':
            path = 'repair_data_list'
            value = array(reader, lambda r: record(r, (('resource_item_info', 'I'), ('repair_value', 'H'),
                                                       ('repair_style', 'B'), ('resource_item_count', 'Q'))))
        elif field in ('_cooltime', '_maxChargedUseableCount'):
            path, fmt = ('cooltime', 'q') if field == '_cooltime' else ('max_charged_useable_count', 'I')
            value = record(reader, tuple((name, fmt) for name in ('a', 'b', 'c')))
        else:
            raise RecordError(f'DMM V3 cannot represent the changed ItemInfo field {field}. Use the existing export.')
        reader.finish()
        patches.append(dict(path=path, new=value))
    if '_stringKey' not in after.fields and final_string_key:
        if str(final_string_key) != str(source_string_key or ''):
            patches.append(dict(path='string_key', new=str(final_string_key)))
    # Inherited over-cap lists also exceed the manager guide's supported scope.
    passive_bytes = field_payload(after, '_equipPassiveSkillList')
    if passive_bytes is not None:
        passive = Cursor(passive_bytes)
        if passive.count() > 4:
            raise RecordError('DMM V3: at most four equipment passive skills are supported.')
    return patches


def _inline_condition_value(raw: bytes):
    """DMM V3 2.06+ wire encoding for Optional<GameCondition>: None when 0x00, else 'hex:<bytes>'."""
    if raw == b'\x00':
        return None
    if len(raw) > 1 and raw[0] == 1:
        return f'hex:{raw.hex()}'
    raise RecordError('DMM V3: unsupported inline condition payload.')


def _inline_condition_bytes(value) -> bytes:
    if value is None:
        return b'\x00'
    if isinstance(value, str) and value.startswith('hex:'):
        try:
            raw = bytes.fromhex(value[4:])
        except ValueError as exc:
            raise RecordError(f'DMM V3: invalid inline condition hex ({exc}).') from exc
        if len(raw) > 1 and raw[0] == 1:
            return raw
    raise RecordError('DMM V3: unsupported inline condition value.')


def stock_value(raw, *, key_layout=None):
    """Decode all bytes of one current StockData entry; only item variants."""
    from cdmw.core.compact_static import read_compact_layout
    layout = read_compact_layout(raw, 'stockdata', key_layout=key_layout)
    members = {(m.owner, m.name): m.span for m in layout.members}
    cond_spans = tuple(members[('DropInfoData', name)] for name in (
        '_ownerConditionInfo', '_playerConditionInfo', '_gimmickCachedTargetConditionInfo'))
    indexed = key_layout == 'indexed' or any(span.size != 4 for span in cond_spans)
    reader = Cursor(raw)
    result = record(reader, _STOCK_HEAD)
    if reader.unpack('B') != 1:
        raise RecordError('DMM V3: shop stock requires a present item value.')
    value = record(reader, _STOCK_ITEM_HEAD)
    if indexed:
        for alias, field_name in (('lookup_a', '_ownerConditionInfo'),
                                  ('lookup_b', '_playerConditionInfo'),
                                  ('lookup_c', '_gimmickCachedTargetConditionInfo')):
            span = members[('DropInfoData', field_name)]
            value[alias] = _inline_condition_value(reader.take(span.size))
    else:
        value.update(record(reader, _STOCK_ITEM_CONDS))
    value.update(record(reader, _STOCK_ITEM_TAIL))
    if value['disc'] != 0:
        raise RecordError('DMM V3: only item shop stock is supported.')
    enchant = members[('DropInfoData', '_enchantLevel')]
    if enchant.size == 3:
        value['raw_h'] = reader.unpack('B')
    value['payload'] = dict(type='Disc0', body=reader.unpack('I'))
    result.update(value=value, lookup_b=reader.unpack('I'), lookup_c=reader.unpack('I'))
    present = reader.unpack('B')
    if present not in (0, 1):
        raise RecordError('DMM V3: unknown shop stock condition.')
    if not present:
        result['sub_data'] = None
    elif indexed:
        cond_span = members[('ConditionOptionData', '_condition')]
        sub_data = dict(lookup_a=_inline_condition_value(reader.take(cond_span.size)))
        sub_data.update(record(reader, _STOCK_SUB[1:]))
        result['sub_data'] = sub_data
    else:
        result['sub_data'] = record(reader, _STOCK_SUB)
    result['max_refill_condition_201'] = reader.unpack('Q')
    result['effect_list'] = array(reader, lambda r: record(r, (('lookup', 'I'), ('raw', 'Q'))))
    reader.finish()
    return result


_STOCK_HEAD = (('lookup_a', 'H'), ('raw_a', 'Q'), ('raw_b', 'Q'), ('raw_c', 'I'),
    ('low_price_threshold_count_116', 'I'), ('raw_d', 'I'), ('raw_e', 'I'), ('order_index_113', 'I'),
    ('flag_a', 'B'), ('flag_b', 'B'), ('flag_c', 'B'), ('is_restore_item', 'B'))
_STOCK_ITEM_HEAD = (('raw_q', 'Q'), ('disc', 'B'))
_STOCK_ITEM_CONDS = (('lookup_a', 'I'), ('lookup_b', 'I'), ('lookup_c', 'I'))
_STOCK_ITEM_TAIL = (('raw_a', 'I'), ('raw_b', 'Q'), ('raw_d', 'Q'), ('raw_e', 'Q'),
    ('raw_f', 'Q'), ('raw_g', 'H'))
_STOCK_VALUE = _STOCK_ITEM_HEAD + _STOCK_ITEM_CONDS + _STOCK_ITEM_TAIL
_STOCK_SUB = (('lookup_a', 'I'), ('flag', 'B'), ('lookup_b', 'I'), ('lookup_c', 'I'))


def stock_bytes(value):
    """The StockData bytes of a shop line `stock_value` produced; exactly its inverse.

    Used to read CDMW's own DMM operations back into a mod base. Anything that does not
    decode back to the same value is refused.
    """
    import struct

    def pack(source, fields):
        return b''.join(struct.pack('<' + fmt, source[name]) for name, fmt in fields)
    try:
        item = value['value']
        cond_keys = ('lookup_a', 'lookup_b', 'lookup_c')
        indexed = any(isinstance(item[k], (type(None), str)) for k in cond_keys)
        if indexed:
            item_conds = b''.join(_inline_condition_bytes(item[k]) for k in cond_keys)
            sub_bytes = (b'\0' if value['sub_data'] is None
                         else b'\1' + _inline_condition_bytes(value['sub_data']['lookup_a']) + pack(value['sub_data'], _STOCK_SUB[1:]))
        else:
            item_conds = pack(item, _STOCK_ITEM_CONDS)
            sub_bytes = b'\0' if value['sub_data'] is None else b'\1' + pack(value['sub_data'], _STOCK_SUB)
        out = pack(value, _STOCK_HEAD) + b'\1' + pack(item, _STOCK_ITEM_HEAD) + item_conds + pack(item, _STOCK_ITEM_TAIL)
        if 'raw_h' in item:
            out += struct.pack('<B', item['raw_h'])
        if item['payload'] != dict(type='Disc0', body=item['payload']['body']):
            raise RecordError('DMM V3: only item shop stock is supported.')
        out += struct.pack('<III', item['payload']['body'], value['lookup_b'], value['lookup_c'])
        out += sub_bytes
        out += struct.pack('<QI', value['max_refill_condition_201'], len(value['effect_list']))
        out += b''.join(struct.pack('<IQ', effect['lookup'], effect['raw']) for effect in value['effect_list'])
    except (KeyError, TypeError, struct.error) as exc:
        raise RecordError(f'DMM V3: unsupported shop stock value ({exc}).') from exc
    if stock_value(out, key_layout='indexed' if indexed else None) != value:
        raise RecordError('DMM V3: the shop stock value does not round-trip.')
    return out
