"""Three-way composition of owned overlay changes, with conflicts at record level.

The game replaces whole files. Independent installs instead own rows, shop entries,
group memberships and registry records. Rebuild their containers after merging;
never splice arbitrary byte offsets into a table that another install has grown.
"""
from collections import defaultdict
from dataclasses import replace
import struct

from cdmw.core.item_icon_registry import IconRegistryError, parse_icon_registry
from cdmw.core.structured_binary_editor import parse_pabgh_table


class OverlayConflict(ValueError):
    pass


def _value(before, after, current, where):
    if before == after or current == after:
        return current
    if current == before:
        return after
    raise OverlayConflict(f"Overlay conflict in {where}; both installs change the same record.")


def _indexed(records, key):
    # Some shipped collections repeat a key. Keep each occurrence independently.
    counts, result = defaultdict(int), {}
    for record in records:
        identity = key(record)
        result[(identity, counts[identity])] = record
        counts[identity] += 1
    return result


def _records(before, after, current, key, where, merge=_value):
    b, a, c = (_indexed(rows, key) for rows in (before, after, current))
    result = {}
    for identity in dict.fromkeys((*c, *a, *b)):
        value = merge(b.get(identity), a.get(identity), c.get(identity), f"{where} [{identity[0]}]")
        if value is not None:
            result[identity] = value
    return tuple(result.values())


def _shaped(rows, shape, where):
    """The row whose non-list fields the merge keeps; their changes must not collide."""
    b, a, c = rows
    shapes = tuple(map(shape, rows))
    kept = _value(*shapes, where)
    return a if kept == shapes[1] and kept != shapes[2] else c


def _compact_store(b, a, c, where, key_layout=None):
    from cdmw.core.storeinfo_compact import encode_compact_stock
    from cdmw.core.storeinfo_table import encode_store_row
    # Every compact stock line has order index 0xFFFFFFFF ("no order"), so a line is
    # identified by the item it stocks, then its occurrence. Stock positions and the
    # counts are rederived below, so they take no part in the comparison.
    stock_key_layout = key_layout if key_layout in ('named', 'indexed') else None
    def normalized(row):
        return tuple(replace(e, stock_index=0, offset=-1, end=-1,
                             compact_raw=encode_compact_stock(replace(e, stock_index=0), key_layout=stock_key_layout)) for e in row.entries)
    template = _shaped((b, a, c), lambda row: encode_store_row(replace(row, entries=(), buyable_count=0, sellable_count=0)), where)
    entries = _records(*map(normalized, (b, a, c)), lambda e: e.item_key, where)
    entries = tuple(e for e in entries if e.is_buyable) + tuple(e for e in entries if not e.is_buyable)
    entries = tuple(replace(e, stock_index=i) for i, e in enumerate(entries))
    return encode_store_row(replace(template, entries=entries, buyable_count=sum(e.is_buyable for e in entries),
                                    sellable_count=sum(e.is_sellable for e in entries)))


def _store(before, after, current, where, layout, key_layout=None):
    from cdmw.core.storeinfo_table import parse_store_row, encode_store_row
    b, a, c = (parse_store_row(raw, layout=layout, key_layout=key_layout) for raw in (before, after, current))
    if layout == 'compact':
        return _compact_store(b, a, c, where, key_layout=key_layout)
    def normalized(row):
        return tuple(replace(e, stock_index=0, offset=-1, end=-1) for e in row.entries)
    original, incoming, current = map(normalized, (b, a, c))
    base_orders = {entry.order_index for entry in original}
    occupied = {entry.order_index for entry in (*incoming, *current)}
    current_new = [entry for entry in current if entry.order_index not in base_orders]
    adjusted = []
    for entry in incoming:
        if entry.order_index not in base_orders:
            # Independently exported mods both append at the same next order.
            # The item identity distinguishes those additions; existing stock
            # edits still conflict at their original order index.
            matches = [candidate for candidate in current_new if candidate.item_key == entry.item_key]
            if len(matches) > 1:
                raise OverlayConflict(f"Ambiguous added shop entries in {where} for item {entry.item_key}.")
            if matches:
                entry = replace(entry, order_index=matches[0].order_index)
            elif any(candidate.order_index == entry.order_index for candidate in current_new):
                order = max(occupied, default=-1) + 1
                occupied.add(order)
                entry = replace(entry, order_index=order)
        adjusted.append(entry)
    entries = _records(original, adjusted, current, lambda e: e.order_index, where)
    # Buyable entries precede the sell-only entries in the shipped grammar.
    entries = tuple(e for e in entries if e.is_buyable) + tuple(e for e in entries if not e.is_buyable)
    entries = tuple(replace(e, stock_index=i) for i, e in enumerate(entries))
    return encode_store_row(replace(c, prefix=_value(b.prefix, a.prefix, c.prefix, where),
        tail=_value(b.tail, a.tail, c.tail, where), store_type=_value(b.store_type, a.store_type, c.store_type, where),
        entries=entries, buyable_count=sum(e.is_buyable for e in entries), sellable_count=sum(e.is_sellable for e in entries)))


def _group(before, after, current, where, key_layout=None):
    from cdmw.core.itemgroupinfo_table import parse_item_group_row, encode_item_group_row
    b, a, c = (parse_item_group_row(raw, key_layout=key_layout) for raw in (before, after, current))
    members = _records(b.members, a.members, c.members, lambda key: key, where)
    if c.layout == 'compact':
        # Compact rows keep every other field in their raw layout, not in prefix/tail.
        template = _shaped((b, a, c), lambda row: encode_item_group_row(replace(row, members=(), subgroups=())), where)
        return encode_item_group_row(replace(template, members=members,
            subgroups=_records(b.subgroups, a.subgroups, c.subgroups, lambda key: key, where)))
    return encode_item_group_row(replace(c, members=members,
        prefix=_value(b.prefix, a.prefix, c.prefix, where), tail=_value(b.tail, a.tail, c.tail, where),
        subgroups=_value(b.subgroups, a.subgroups, c.subgroups, where)))


def _housing_group(b, a, c, where, key_layout=None):
    from cdmw.core.compact_static import field_bytes, read_compact_layout
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.core.painting_records import housing_group_members

    b_members = housing_group_members(b, key_layout=key_layout)
    a_members = housing_group_members(a, key_layout=key_layout)
    c_members = housing_group_members(c, key_layout=key_layout)
    merged_members = _records(b_members, a_members, c_members, lambda key: key, where)

    def _strip_members(raw_row: bytes) -> bytes:
        layout = read_compact_layout(raw_row, "housingobjectgroupinfo", key_layout=key_layout)
        empty = struct.pack("<I", 0)
        return replace_layout_fields(
            layout, {"_housingObjectInfoList": field_bytes(layout, "_housingObjectInfoList", empty)}
        ).raw

    # Preserve non-list fields and raise OverlayConflict when both layers changed them differently.
    base_raw = _shaped((b, a, c), _strip_members, where)
    if merged_members or base_raw != c:
        layout = read_compact_layout(base_raw, "housingobjectgroupinfo", key_layout=key_layout)
        data = struct.pack("<I", len(merged_members)) + b"".join(struct.pack("<H", v) for v in merged_members)
        return replace_layout_fields(
            layout, {"_housingObjectInfoList": field_bytes(layout, "_housingObjectInfoList", data)}
        ).raw
    return base_raw


def _row(before, after, current, where, path, compact=False, key_layout=None):
    try:
        return _value(before, after, current, where)
    except OverlayConflict:
        if before is None or after is None or current is None:
            raise
        name = path.rsplit('/', 1)[-1].split('.')[0]
        if name == 'storeinfo':
            layout = 'compact' if compact else 'current' if path.endswith('.staticinfobody') else 'legacy'
            return _store(before, after, current, where, layout, key_layout=key_layout)
        if name == 'itemgroupinfo':
            return _group(before, after, current, where, key_layout=key_layout)
        if name == 'housingobjectgroupinfo':
            return _housing_group(before, after, current, where, key_layout=key_layout)
        raise


def _table(body, header):
    table = parse_pabgh_table(header, payload=body)
    if table.header_format != "indexed_3840" and len(header) != table.header_size + len(table.rows) * (table.key_width + 4):
        raise OverlayConflict('Unsupported table directory layout.')
    spans = table.row_spans(len(body))
    if len(spans) != len(table.rows) or (spans and spans[0][1] != 0):
        raise OverlayConflict('Incomplete table row directory.')
    records = [(row.key, body[start:end]) for row, start, end in spans]
    if len({key for key, _ in records}) != len(records):
        raise OverlayConflict('Duplicate primary keys in an overlay table.')
    return table, records


def _table_pair(before, after, current, path, head):
    tables = [_table(values[path], values[head]) for values in (before, after, current)]
    b, a, c = tables
    if len({(t.key_width, t.header_size, t.key_layout) for t, _ in tables}) != 1:
        raise OverlayConflict(f'Table layout changed in {path}.')
    compact = c[0].key_layout in ('named', 'indexed')
    def merge(old, new, present, where):
        key = next(value[0] for value in (new, present, old) if value is not None)
        raw = _row(old[1] if old else None, new[1] if new else None, present[1] if present else None,
                   f"{path} [record {int.from_bytes(key, 'little')}]", path, compact, key_layout=c[0].key_layout)
        return (key, raw) if raw is not None else None
    rows = _records(b[1], a[1], c[1], lambda r: r[0], path, merge)
    if c[0].header_format == 'indexed_3840':
        from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header, set_row_static_info_index
        key_width = c[0].key_width
        kept_keys = {k for k, _ in b[1]} | {k for k, _ in c[1]}
        used_indices = {
            struct.unpack_from('<I', raw, key_width)[0]
            for key, raw in rows
            if key in kept_keys and len(raw) >= key_width + 4
        }
        next_index = max(used_indices, default=-1) + 1
        deduped = []
        for key, raw in rows:
            if key not in kept_keys and len(raw) >= key_width + 4:
                idx = struct.unpack_from('<I', raw, key_width)[0]
                if idx in used_indices:
                    raw = set_row_static_info_index(raw, key_width, next_index)
                    idx = next_index
                    next_index += 1
                else:
                    next_index = max(next_index, idx + 1)
                used_indices.add(idx)
            deduped.append((key, raw))
        rows = tuple(deduped)
    offsets, payload = {}, bytearray()
    for key, raw in rows:
        offsets[key] = len(payload)
        payload.extend(raw)
    # Keep the directory's own order, independent of payload order.
    ordered = list(dict.fromkeys([r.key for t, _ in (c, a) for r in t.rows]))
    ordered = [key for key in ordered if key in offsets]
    count_width = c[0].header_size
    if c[0].header_format == 'indexed_3840':
        by_key = {row.key: row.string_key for table, _ in (c, a) for row in table.rows}
        entries = [(key, by_key.get(key, ''), offsets[key], len(dict(rows)[key])) for key in ordered]
        header = encode_staticinfo_3840_header(count_width, entries)
    else:
        header = len(rows).to_bytes(count_width, 'little') + b''.join(key + struct.pack('<I', offsets[key]) for key in ordered)
    _table(bytes(payload), header)
    return bytes(payload), header


def _paloc(before, after, current, where):
    from cdmw.core.paloc_format import parse_paloc, encode_paloc, add_localization_entries
    b, a, c = map(parse_paloc, (before, after, current))
    entries = _records(b.entries, a.entries, c.entries, lambda e: e.key, where)
    existing = {e.key for e in c.entries}
    kept = replace(c, entries=tuple(e for e in entries if e.key in existing))
    return encode_paloc(add_localization_entries(kept, tuple(e for e in entries if e.key not in existing)))


def _pappt(before, after, current, where):
    from cdmw.core.pappt_format import parse_pappt, encode_pappt
    b, a, c = map(parse_pappt, (before, after, current))
    return encode_pappt(replace(c,
        records=_records(b.records, a.records, c.records, lambda r: r.stem, where),
        head_records=_records(b.head_records, a.head_records, c.head_records, lambda r: r.stem, where),
        reserved=_value(b.reserved, a.reserved, c.reserved, where),
        tag_prefix=_value(b.tag_prefix, a.tag_prefix, c.tag_prefix, where)))


def _pathc(before, after, current, where):
    from cdmw.core.pathc_format import parse_pathc, encode_pathc, PathcEntry
    b, a, c = map(parse_pathc, (before, after, current))
    def records(table):
        return tuple((e.checksum, table.headers[e.header_index] if e.is_direct else None,
                      e.collision_start, e.collision_end, e.block_infos) for e in table.entries)
    merged = _records(*map(records, (b, a, c)), lambda r: r[0], where)
    headers, entries = list(c.headers), []
    for checksum, header, start, end, blocks in sorted(merged):
        if header is not None and header not in headers:
            headers.append(header)
        entries.append(PathcEntry(checksum, headers.index(header) if header is not None else 0xFFFF, start, end, blocks))
    return encode_pathc(replace(c, headers=tuple(headers), entries=tuple(entries),
        reserved=_value(b.reserved, a.reserved, c.reserved, where),
        header_size=_value(b.header_size, a.header_size, c.header_size, where),
        collisions=_value(b.collisions, a.collisions, c.collisions, where),
        filenames=_value(b.filenames, a.filenames, c.filenames, where)))


def legacy_texture_baseline(original, current, textures):
    """Undo only registrations proven to belong to the legacy archive's DDS files."""
    from cdmw.core.pathc_format import parse_pathc, encode_pathc, pathc_checksum, dds_shape, block_infos_for

    old, live = map(parse_pathc, (original, current))
    old_entries = {e.checksum: e for e in old.entries}
    entries, headers = {e.checksum: e for e in live.entries}, list(live.headers)

    def signature(table, entry):
        if entry is None:
            return None
        header = table.headers[entry.header_index] if entry.is_direct else None
        return header, entry.collision_start, entry.collision_end, entry.block_infos

    def matches(table, entry, payload):
        if entry is None or not entry.is_direct or payload is None:
            return False
        try:
            return (dds_shape(table.dds_header_for(entry)) == dds_shape(payload)
                    and entry.block_infos == block_infos_for(payload))
        except (ValueError, struct.error):
            return False

    for texture, (before, after) in textures.items():
        checksum = pathc_checksum(texture)
        previous, present = old_entries.get(checksum), entries.get(checksum)
        if signature(old, previous) == signature(live, present):
            continue
        # A collision, changed registration, or mismatching underlay has no
        # trustworthy ownership boundary. Refuse instead of restoring that row.
        if (old.header_size != live.header_size or not matches(live, present, after)
                or (previous is None and before is not None)
                or (previous is not None and not matches(old, previous, before))):
            path = 'meta/0.pathc'
            raise OverlayConflict(f'Overlay conflict in {path}; overlapping file edits cannot be separated safely.')
        if previous is None:
            entries.pop(checksum)
        else:
            header = old.headers[previous.header_index]
            if header not in headers:
                headers.append(header)
            entries[checksum] = replace(previous, header_index=headers.index(header))
    # Keep live header/collision tables: unrelated registrations may reference
    # records added after the legacy install, including shared DDS headers.
    return encode_pathc(replace(live, headers=tuple(headers), entries=tuple(entries[key] for key in sorted(entries))))


def owned_item_references(changes):
    """Item references in changed rows, excluding inherited whole-table contents."""
    from cdmw.core.iteminfo_row import parse_iteminfo_row
    from cdmw.core.item_recipe_table import parse_item_recipe
    from cdmw.core.item_reward_table import parse_item_reward_set

    references = set()
    for body, change in changes.items():
        name = body.rsplit('/', 1)[-1]
        if name not in ('iteminfo.staticinfobody', 'iteminfo.pabgb',
                        'multichangeinfo.staticinfobody', 'dropsetinfo.staticinfobody') or change['after'] is None:
            continue
        head = body.replace('.staticinfobody', '.staticinfoheader').replace('.pabgb', '.pabgh')
        if head not in changes:
            raise OverlayConflict(f'Both table files are required to compose {body}.')
        old = dict(_table(change['before'], changes[head]['before'])[1]) if change['before'] is not None else {}
        after_table, after_records = _table(change['after'], changes[head]['after'])
        for key, raw in after_records:
            if old.get(key) == raw:
                continue
            if name.startswith('iteminfo.'):
                row = parse_iteminfo_row(raw, key_layout=after_table.key_layout)
                references.update(row.socket_items)
                references.update(item for item, _count, _extra in row.add_socket_materials)
                references.update(p.item_key for p in row.price_list)
                references.update(p.item_key for level in row.enchant_levels for p in level.buy_prices)
            elif name.startswith('multichangeinfo.'):
                references.update(i.item_key for i in parse_item_recipe(raw, key_layout=after_table.key_layout).ingredients)
            else:
                references.update(i.item_key for i in parse_item_reward_set(raw, key_layout=after_table.key_layout).entries)
    return references


def _icons(before, after, current, where):
    def parts(data):
        try:
            registry = parse_icon_registry(data)
        except IconRegistryError as exc:
            raise OverlayConflict(f'Unsupported icon registry in {where}: {exc}') from exc
        return registry.remainder, tuple((row.name.lower(), row.raw) for row in registry.textures)
    b, a, c = map(parts, (before, after, current))
    prefix = _value(b[0], a[0], c[0], where)
    records = _records(b[1], a[1], c[1], lambda r: r[0], where)
    newline = b'\r\n' if b'\r\n' in current else b'\n'
    return prefix + newline.join(raw for _key, raw in records) + newline


def _bone_offsets(before, after, current, where):
    """Prefab entries merge by PrefabName; the rest of the file must not collide."""
    from cdmw.core.bone_offset_table import BoneOffsetTableError, parse_bone_offset_table
    try:
        b, a, c = map(parse_bone_offset_table, (before, after, current))
    except BoneOffsetTableError as exc:
        raise OverlayConflict(f'{exc} ({where})') from exc
    frames = (b.frame(), a.frame(), c.frame())
    kept = _value(*frames, where)
    base = a if kept == frames[1] and kept != frames[2] else c
    sides = [_indexed([(e.key, t.raw(e)) for e in t.entries], lambda r: r[0]) for t in (b, a, c)]
    merged = {}
    for identity in dict.fromkeys((*sides[2], *sides[1], *sides[0])):
        old, new, present = (side.get(identity) for side in sides)
        value = _value(old and old[1], new and new[1], present and present[1], f"{where} [{identity[0].decode()}]")
        if value is not None:
            merged[identity] = value
    out, cursor, counts = [], 0, defaultdict(int)
    for entry in base.entries:
        identity = (entry.key, counts[entry.key])
        counts[entry.key] += 1
        out.append(base.data[cursor:entry.start])
        out.append(merged.pop(identity, b''))
        cursor = entry.end
    out.append(base.data[cursor:base.insert])
    out.extend(merged.values())
    out.append(base.data[base.insert:])
    result = b''.join(out)
    try:
        parse_bone_offset_table(result)
    except BoneOffsetTableError as exc:
        raise OverlayConflict(f'{exc} ({where})') from exc
    return result


def _skeleton(before, after, current, where):
    """Bones each side appends to the shipped skeleton are combined by name."""
    from cdmw.modding.skeleton_writer import merge_appended_bones
    try:
        return merge_appended_bones(before, after, current, where)
    except ValueError as exc:
        raise OverlayConflict(f'{exc} ({where})') from exc


def merge_overlay_files(before, after, current):
    """Apply one owned change onto current files. Missing values mean no file."""
    result = dict(current)
    done = set()
    for path in dict.fromkeys((*before, *after)):
        if path in done:
            continue
        b, a, c = before.get(path), after.get(path), current.get(path)
        try:
            result[path] = _value(b, a, c, path)
            continue
        except OverlayConflict:
            if b is None or a is None or c is None:
                raise
        if path.endswith(('.staticinfoheader', '.pabgh')):
            body = path.replace('.staticinfoheader', '.staticinfobody').replace('.pabgh', '.pabgb')
        elif path.endswith(('.staticinfobody', '.pabgb')):
            body = path
        else:
            body = ''
        if body:
            head = body.replace('.staticinfobody', '.staticinfoheader').replace('.pabgb', '.pabgh')
            if any(values.get(body) is None or values.get(head) is None for values in (before, after, current)):
                raise OverlayConflict(f'Both table files are required to compose {body}.')
            result[body], result[head] = _table_pair(before, after, current, body, head)
            done.update((body, head))
        elif path.endswith('.paloc'):
            result[path] = _paloc(b, a, c, path)
        elif path.endswith('.pappt'):
            result[path] = _pappt(b, a, c, path)
        elif path == 'meta/0.pathc':
            result[path] = _pathc(b, a, c, path)
        elif path == 'ui/xml/texture/cd_item_icon.xml':
            result[path] = _icons(b, a, c, path)
        elif path == 'character/descriptors/boneoffset/boneoffsetsample.xml':
            result[path] = _bone_offsets(b, a, c, path)
        elif path.endswith('.pab'):
            result[path] = _skeleton(b, a, c, path)
        else:
            raise OverlayConflict(f'Overlay conflict in {path}; overlapping file edits cannot be separated safely.')
    return result
