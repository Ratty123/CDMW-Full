"""Opt-in V3 lowering of already verified, identity-bound .cdmw exports.

The normal compiler and dependency checks remain authoritative. This adapter
admits only additive existing-model items, never arbitrary binary row edits.
"""
from collections import Counter
from dataclasses import replace
from pathlib import PurePosixPath
import struct

from cdmw.core.dmm_item_fields import item_patches, stock_value
from cdmw.core.item_recipe_table import parse_item_recipe, encode_item_recipe
from cdmw.core.item_reward_table import parse_item_reward_set, encode_item_reward_set
from cdmw.core.itemgroupinfo_table import parse_item_group_row, encode_item_group_row
from cdmw.core.new_item_record import RecordError
from cdmw.core.paloc_format import parse_paloc
from cdmw.core.storeinfo_table import parse_store_row, encode_store_row, encode_stock_entry
from cdmw.core.structured_binary_editor import set_row_static_info_index
from cdmw.domain.archives.overlay_merge import _table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.spec import ModelSource, IconSource
from cdmw.services.independent_item_package import read_package, unpack_recipe, package_metadata


SOURCE_FOLDER = 'cdmw-source'


def _table_rows(body, header):
    table, records = _table(body, header)
    string_keys = {int.from_bytes(row.key, 'little'): row.string_key for row in table.rows}
    return table.key_layout, {int.from_bytes(key, 'little'): raw for key, raw in records}, string_keys


def _rows(body, header):
    return _table_rows(body, header)[1]


def _clone(source_key, new_key, patches):
    if not 0 < new_key < 1 << 31 or source_key == new_key:
        raise RecordError('DMM V3: invalid or overlapping clone identity.')
    return dict(op='clone_record', source_key=source_key, new_key=new_key, patches=patches)


def _patches(before, after):
    return [dict(path=name, new=value) for name, value in after.items() if before[name] != value]


def _recipe_values(row):
    return dict(string_key=row.name, craft_tool_info=row.tool_key, need_knowledge_info=row.knowledge_key,
        fixed_material_data_list=[dict(item_info=r.item_key, gimmick_info=r.character_key,
            character_info=r.gimmick_key, count=r.quantity, coupon_count=r.coupon_quantity,
            enchant_level=r.enhancement) for r in row.ingredients],
        recipe_item_group_info_list=[dict(item_group_info=r.group_key, count=r.quantity,
            enchant_level=r.enhancement) for r in row.group_ingredients],
        result_drop_info_list=list(row.reward_keys), additional_drop_info_list=list(row.additional_reward_keys))


def _recipe_patches(before, after, *, key_layout=None, source_string_key=None, final_string_key=None):
    source = parse_item_recipe(before, name=str(source_string_key or ''), key_layout=key_layout)
    final = parse_item_recipe(after, name=str(final_string_key or ''), key_layout=key_layout)
    supported = ('key', 'name', 'tool_key', 'knowledge_key', 'ingredients', 'group_ingredients',
                 'reward_keys', 'additional_reward_keys')
    encoded = encode_item_recipe(replace(source, **{name: getattr(final, name) for name in supported}))
    if key_layout == 'indexed' and len(after) >= 8 and len(encoded) >= 8:
        encoded = set_row_static_info_index(encoded, 4, struct.unpack_from('<I', after, 4)[0])
    if encoded != after:
        raise RecordError('DMM V3: unsupported refinement recipe changes.')
    return _patches(_recipe_values(source), _recipe_values(final))


def _reward_inline_conditions(row, index, entry, *, key_layout=None):
    if not entry.compact_condition_bytes:
        if key_layout == 'indexed':
            return (None, None, None)
        return entry.condition_references[:3]
    if entry.compact_condition_bytes == b'\x00\x00\x00':
        return (None, None, None)
    from cdmw.core.compact_static import read_compact_layout
    layout = read_compact_layout(row.compact_raw, 'dropsetinfo', key_layout=key_layout or 'indexed')
    by_name = {m.name: m.span for m in layout.members
               if m.owner == 'DropInfoData' and m.path[:1] == ('_list',) and len(m.path) > 1 and m.path[1] == index}
    from cdmw.core.dmm_item_fields import _inline_condition_value
    return tuple(_inline_condition_value(row.compact_raw[by_name[name].start:by_name[name].end])
                 for name in ('_ownerConditionInfo', '_playerConditionInfo', '_gimmickCachedTargetConditionInfo'))


def _reward_values(row, *, key_layout=None):
    # dmm-parser 9778425d672b names the 2.05 DropInfoData byte raw_58.
    entries = []
    for index, r in enumerate(row.entries):
        c1, c2, c3 = _reward_inline_conditions(row, index, r, key_layout=key_layout)
        entries.append(dict(raw_at_120=r.item_key, dispatch_tag=0,
            lookup_4=c1, lookup_6=c2, lookup_8=c3, raw_12=r.condition_references[3],
            raw_16=r.weight, raw_32=r.sub_weight, raw_40=r.minimum, raw_48=r.maximum,
            raw_56=r.enhancement & 0xffff, variant=dict(tag=0, lookup=r.item_key),
            **({'raw_58': r.compact_enchant_extra[0]} if r.compact_enchant_extra else {})))
    return dict(string_key=row.name, list=entries,
        total_drop_rate=row.total_weight, original_string=row.original_string)


def _reward_patches(before, after, *, key_layout=None, source_string_key=None, final_string_key=None):
    source = parse_item_reward_set(before, name=str(source_string_key or ''), key_layout=key_layout)
    final = parse_item_reward_set(after, name=str(final_string_key or ''), key_layout=key_layout)
    encoded = encode_item_reward_set(replace(source, key=final.key, name=final.name, entries=final.entries,
            total_weight=final.total_weight, original_string=final.original_string))
    if key_layout == 'indexed' and len(after) >= 8 and len(encoded) >= 8:
        encoded = set_row_static_info_index(encoded, 4, struct.unpack_from('<I', after, 4)[0])
    if encoded != after:
        raise RecordError('DMM V3: unsupported reward policy changes.')
    return _patches(_reward_values(source, key_layout=key_layout), _reward_values(final, key_layout=key_layout))


def _group_intents(before, after, owned, *, key_layout=None):
    source, final = parse_item_group_row(before, key_layout=key_layout), parse_item_group_row(after, key_layout=key_layout)
    if encode_item_group_row(replace(source, members=final.members)) != after:
        raise RecordError('DMM V3: only additive item-group membership is supported.')
    additions = [key for key in final.members if key not in source.members]
    if ([key for key in final.members if key not in additions] != list(source.members)
            or len(set(additions)) != len(additions) or not set(additions) <= owned):
        raise RecordError('DMM V3: item-group removal, reordering or foreign membership is unsupported.')
    return [dict(op='array_union', key=source.key, field='item_info_list', new=additions)] if additions else []


def _parse_store_for_v3(raw, *, key_layout=None):
    layouts = ('compact',) if key_layout in ('named', 'indexed') else ('compact', 'current') if key_layout is None else ('current',)
    last_exc = None
    for store_layout in layouts:
        try:
            return parse_store_row(raw, layout=store_layout, key_layout=key_layout)
        except ValueError as exc:
            last_exc = exc
    raise RecordError(str(last_exc or 'DMM V3: unsupported store row layout.')) from last_exc


def _stock_intents(before, after, owned, *, key_layout=None):
    source, final = (_parse_store_for_v3(raw, key_layout=key_layout) for raw in (before, after))
    if encode_store_row(replace(source, entries=final.entries, buyable_count=final.buyable_count,
                                sellable_count=final.sellable_count)) != after:
        raise RecordError('DMM V3: unsupported shop policy changes.')
    # CDMW inserts buyable stock before sell-only lines and renumbers positions.
    # V3 appends additions, retaining vanilla positions. Compare all other bytes.
    def normalized(entry):
        return encode_stock_entry(replace(entry, stock_index=0), key_layout=entry.key_layout or key_layout)
    remaining = Counter(normalized(entry) for entry in source.entries)
    additions, retained = [], []
    for entry in final.entries:
        raw = normalized(entry)
        if remaining[raw]:
            remaining[raw] -= 1
            retained.append(raw)
        else:
            if entry.item_key not in owned or len(entry.condition_data) != 8:
                raise RecordError('DMM V3: shop replacements and foreign stock are unsupported.')
            additions.append(entry)
    if any(remaining.values()) or retained != [normalized(entry) for entry in source.entries]:
        raise RecordError('DMM V3: existing shop stock changed; use the existing export.')
    if (final.buyable_count != sum(e.is_buyable for e in final.entries)
            or final.sellable_count != sum(e.is_sellable for e in final.entries)):
        raise RecordError('DMM V3: inconsistent shop stock counts.')
    intents = []
    for index, entry in enumerate(additions):
        entry_kl = entry.key_layout or key_layout
        encoded = encode_stock_entry(replace(entry, stock_index=len(source.entries) + index), key_layout=entry_kl)
        intents.append(dict(op='array_append', key=source.key, field='stock_data_list',
                            new=stock_value(encoded, key_layout=entry_kl)))
    return intents


def build_field_json(export, title, *, stop_event=None):
    """Lower the whole reviewed contribution, refusing any unrepresented output."""
    export.validate(stop_event)
    files = {path: data for path, data, _flags in export.files}
    if len(files) != len(export.files) or set(files) != set(export.originals):
        raise RecordError('DMM V3: incomplete source/output inventory.')
    tables, table_layouts, table_string_keys, seen_stems, locales, handled = {}, {}, {}, {}, {}, set()
    def _table_sort_key(path_item: str) -> tuple[int, str]:
        p = PurePosixPath(path_item)
        if path_item.endswith(('.staticinfobody', '.staticinfoheader')):
            stem = p.name.rsplit('.staticinfo', 1)[0]
            return (0 if '.' not in stem else 1, path_item)
        return (2, path_item)

    for path in sorted(files, key=_table_sort_key):
        raise_if_cancelled(stop_event)
        if export.originals[path] is None:
            raise RecordError('DMM V3 requires existing models and icons; new resources are unsupported.')
        name = PurePosixPath(path).name
        if path.endswith('.staticinfobody'):
            stem = name[:-len('.staticinfobody')]
            family = stem.split('.')[0]
            if family not in ('iteminfo', 'multichangeinfo', 'dropsetinfo', 'storeinfo', 'itemgroupinfo'):
                raise RecordError(f'DMM V3: unsupported table {family}.')
            header = path[:-len('.staticinfobody')] + '.staticinfoheader'
            if header not in files or export.originals[header] is None:
                raise RecordError('DMM V3: missing or ambiguous table source.')
            seen = seen_stems.setdefault(family, set())
            if stem in seen:
                raise RecordError('DMM V3: missing or ambiguous table source.')
            seen.add(stem)
            source_layout, source_rows, source_sk = _table_rows(export.originals[path], export.originals[header])
            final_layout, final_rows, final_sk = _table_rows(files[path], files[header])
            if family not in tables:
                tables[family] = (dict(source_rows), dict(final_rows))
                table_layouts[family] = final_layout or source_layout
                table_string_keys[family] = (dict(source_sk), dict(final_sk))
            else:
                merged_src, merged_dst = tables[family]
                merged_src_sk, merged_dst_sk = table_string_keys[family]
                for key, after_raw in final_rows.items():
                    before_raw = source_rows.get(key)
                    if before_raw == after_raw and key in merged_src:
                        continue
                    if key in merged_src and merged_src[key] != merged_dst.get(key):
                        raise RecordError(f'DMM V3: conflicting layer edits for {family} record {key}.')
                    if key not in merged_src and key in merged_dst and merged_dst[key] != after_raw:
                        raise RecordError(f'DMM V3: conflicting layer edits for {family} record {key}.')
                    if before_raw is not None:
                        merged_src[key] = before_raw
                    else:
                        merged_src.pop(key, None)
                    merged_dst[key] = after_raw
                for key in set(source_rows) - set(final_rows):
                    if key in merged_src and key in merged_dst and merged_src[key] == merged_dst[key]:
                        merged_dst.pop(key, None)
                    elif key not in merged_src:
                        merged_src[key] = source_rows[key]
                merged_src_sk.update(source_sk)
                merged_dst_sk.update(final_sk)
                table_layouts[family] = final_layout or source_layout or table_layouts[family]
            handled.update((path, header))
        elif path.endswith('.paloc'):
            # New split item tables and the legacy localization target have the
            # same manager-facing name. No paths from a package are guessed.
            parts = PurePosixPath(path).parts
            if len(parts) == 5 and parts[:3] == ('gamedata', 'stringtable', 'binary__') and name == 'item.paloc':
                language = parts[3]
            else:
                raise RecordError('DMM V3 requires current split item localization tables.')
            if language in locales:
                raise RecordError('DMM V3: ambiguous item localization.')
            locales[language] = (parse_paloc(export.originals[path]), parse_paloc(files[path]))
            handled.add(path)
    if handled != set(files) or 'iteminfo' not in tables:
        raise RecordError('DMM V3 supports current item tables only; use the existing export for other payloads.')

    mappings = {name: {} for name in ('iteminfo', 'multichangeinfo', 'dropsetinfo')}
    def bind(family, key, donor):
        if key in mappings[family] and mappings[family][key] != donor:
            raise RecordError('DMM V3: conflicting retained clone identities.')
        mappings[family][key] = donor
    for raw in export.packages:
        raise_if_cancelled(stop_event)
        package = read_package(raw, stop_event=stop_event)
        meta = package_metadata(package)
        if meta.get('version') == 2 and any(module['type'] not in
                ('item.legacy', 'item.properties', 'item.stats') for module in meta['modules']):
            raise RecordError('DMM V3 cannot preserve stock field edits, package links or texture modules.')
        spec, model, variants, icon = unpack_recipe(package)
        if spec.model_source is not ModelSource.TEMPLATE or spec.icon is not IconSource.TEMPLATE or model or variants or icon or package.blobs:
            raise RecordError('DMM V3 requires existing models and icons without prepared resources.')
        binding = export.bindings['items'][package.identity]['values']
        for family, values in binding.items():
            if values and family not in mappings:
                raise RecordError(f'DMM V3: unsupported owned namespace {family}.')
        for symbol, key in binding.get('iteminfo', {}).items():
            if symbol == 'item':
                donor = spec.template_key
            elif symbol.startswith('perk:'):
                donor = int(symbol.split(':')[1])
            else:
                raise RecordError('DMM V3: unknown owned ItemInfo symbol.')
            bind('iteminfo', key, donor)
        for symbol, key in binding.get('multichangeinfo', {}).items():
            if not symbol.startswith('recipe:') or symbol.count(':') != 1:
                raise RecordError('DMM V3: unknown recipe symbol.')
            bind('multichangeinfo', key, int(symbol.split(':')[1]))
        for symbol, key in binding.get('dropsetinfo', {}).items():
            parts = symbol.split(':')
            if len(parts) != 3 or parts[0] != 'recipe' or 'multichangeinfo' not in tables:
                raise RecordError('DMM V3: unsupported owned reward symbol.')
            recipe_key = int(parts[1])
            recipe = parse_item_recipe(
                tables['multichangeinfo'][0][recipe_key],
                name=table_string_keys.get('multichangeinfo', ({}, {}))[0].get(recipe_key, ''),
                key_layout=table_layouts.get('multichangeinfo'),
            )
            rewards = recipe.reward_keys + recipe.additional_reward_keys
            index = int(parts[2])
            if not 0 <= index < len(rewards):
                raise RecordError('DMM V3: invalid owned reward index.')
            bind('dropsetinfo', key, rewards[index])

    owned = set(mappings['iteminfo'])
    targets = []
    for family in ('dropsetinfo', 'multichangeinfo', 'iteminfo', 'itemgroupinfo', 'storeinfo'):
        if family not in tables:
            continue
        source, final = tables[family]
        source_sk, final_sk = table_string_keys.get(family, ({}, {}))
        family_layout = table_layouts.get(family)
        if set(source) - set(final):
            raise RecordError('DMM V3 cannot remove source records.')
        intents = []
        for key in sorted(final):
            raise_if_cancelled(stop_event)
            if key in source:
                if source[key] == final[key]:
                    continue
                if family == 'itemgroupinfo':
                    intents += _group_intents(source[key], final[key], owned, key_layout=family_layout)
                elif family == 'storeinfo':
                    intents += _stock_intents(source[key], final[key], owned, key_layout=family_layout)
                else:
                    raise RecordError(f'DMM V3 cannot preserve an edit to existing {family} record {key}.')
            else:
                donor = mappings.get(family, {}).get(key)
                if donor not in source:
                    raise RecordError(f'DMM V3: no witnessed donor for {family} record {key}.')
                lower = {'iteminfo': item_patches, 'multichangeinfo': _recipe_patches,
                         'dropsetinfo': _reward_patches}[family]
                intents.append(_clone(
                    donor,
                    key,
                    lower(
                        source[donor],
                        final[key],
                        key_layout=family_layout,
                        source_string_key=source_sk.get(donor, ''),
                        final_string_key=final_sk.get(key, ''),
                    ),
                ))
        if intents:
            targets.append(dict(file=family + '.pabgb', intents=intents))
    for language, (source, final) in sorted(locales.items()):
        before, after = source.index(), final.index()
        if (len(before) != len(source.entries) or len(after) != len(final.entries)
                or any(after.get(key) != value for key, value in before.items())):
            raise RecordError('DMM V3: existing localization changed or has duplicate keys.')
        intents = []
        for key in sorted(set(after) - set(before), key=int):
            row = after[key]
            if (not key.isascii() or not key.isdecimal() or str(int(key)) != key
                    or row.reserved or int(key) >> 32 not in owned or int(key) & 0xffffffff not in (0x70, 0x71)):
                raise RecordError('DMM V3: unsupported localization identity.')
            intents.append(dict(op='new_record', entry=key, key=row.category, field='value', new=row.text))
        if intents:
            targets.append(dict(file=f'localizationstring_{language}.paloc', intents=intents))
    if not targets:
        raise RecordError('DMM V3: no supported item additions.')
    return dict(format=3, modinfo=dict(name=title, version='1.0.0',
        description='Experimental existing-model item export from CDMW.'), targets=targets)
