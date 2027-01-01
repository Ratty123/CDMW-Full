"""Create New Item regression coverage for the compact base/DLC generation."""
from dataclasses import replace
import struct

import pytest

from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.compact_static import read_compact_layout, field_payload
from cdmw.core.item_layout import read_item_layout
from cdmw.core.iteminfo_row import parse_iteminfo_row, rebuild_stat_block
from cdmw.core.structured_binary_editor import parse_pabgh_table, append_table_rows, replace_table_row
from cdmw.core.iteminfo_settings import read_item_settings, set_item_settings
from cdmw.core.iteminfo_inventory import read_item_inventory, set_item_inventory
from cdmw.core.iteminfo_definition import read_definition_fields, set_definition_fields
from cdmw.core.iteminfo_behavior import read_behavior_fields, set_behavior_fields
from cdmw.core.iteminfo_stats import read_item_stats, set_item_stats
from cdmw.domain.new_item.item_settings import ItemSettings, RepairEntry
from cdmw.domain.new_item.item_inventory import ItemInventorySettings
from cdmw.domain.new_item.item_stats import ItemStatSettings, StatOverride, PassiveSkill
from cdmw.services.new_item_service import NewItemService
from tests.compact_item_fixtures import files, item, table, store, group, text, OPTIONAL
from tests.test_new_item_provenance import spec
from tests.test_new_item_service import build_package, _read, TEMPLATE

ROOT = 'gamedata/binarystaticinfo__/bin/'


def setup(tmp_path, *, dlc=False, localized=False):
    source = files()
    entries = parse_archive_pamt(build_package(tmp_path/'game', source))
    if dlc:
        from cdmw.core.item_layout import replace_layout_fields
        body,head = source[ROOT+'iteminfo.staticinfobody'],source[ROOT+'iteminfo.staticinfoheader']
        raw = next(body[s:e] for row,s,e in parse_pabgh_table(head,payload=body).row_spans(len(body)) if row.row_id==TEMPLATE)
        body = replace_layout_fields(read_item_layout(raw),{'_itemMemo':text('DLC override')}).raw
        values = {}
        if localized:
            from cdmw.core.paloc_format import parse_paloc,encode_paloc,entries_like
            layout = read_item_layout(body)
            template = parse_iteminfo_row(body,structured=True)
            names = {'_itemName': '9000000000070','_itemDesc': '9000000000071'}
            body = replace_layout_fields(layout,{field:layout.data(field)[:9]+text(key) for field,key in names.items()}).raw
            for path,data in source.items():
                if path.endswith('/item.paloc'):
                    paloc = parse_paloc(data)
                    added = (entries_like(paloc,template.name_key,{names['_itemName']:'Owned DLC name'})
                             + entries_like(paloc,template.desc_key,{names['_itemDesc']:'Owned DLC description'}))
                    values[path.replace('/item.paloc','/item.dlc_01.paloc')] = encode_paloc(replace(paloc,entries=added))
        for kind, pair in (
            ('iteminfo', table([(TEMPLATE, body)])),
            ('storeinfo', table([(2003, store(2003, 'Store_Pai_BlackMarket', [TEMPLATE]))], 2)),
            ('itemgroupinfo', table([(17011, group(17011, 'ItemGroup_Equip', [TEMPLATE]))], 2))):
            values[ROOT+kind+'.dlc_01.staticinfobody'], values[ROOT+kind+'.dlc_01.staticinfoheader'] = pair
        values[ROOT+'aiactionattributeinfo.dlc_01.staticinfoheader'] = b'\0\0'
        values[ROOT+'equiptypeinfo.dlc_01.staticinfoheader'] = b'\0\0'
        entries += parse_archive_pamt(build_package(tmp_path/'game/dlc/dlc_01', values))
    service = NewItemService()
    return service, service.build_snapshot(entries, read_entry=_read)


def test_compact_snapshot_plan_export_and_readback(tmp_path):
    service, snapshot = setup(tmp_path)
    plan = service.plan(spec('CompactOwned'), snapshot, capture_independent=True)
    service.export_loose(plan, tmp_path/'output', manager='CDUMM')
    body = plan.loose_files[ROOT+'iteminfo.staticinfobody']
    header = plan.loose_files[ROOT+'iteminfo.staticinfoheader']
    rows = {r.row_id: body[s:e] for r, s, e in parse_pabgh_table(header, payload=body).row_spans(len(body))}
    owned = parse_iteminfo_row(rows[plan.spec.item_key], structured=True)
    assert owned.string_key == plan.spec.internal_name
    assert owned.layout_generation == 'compact'
    assert rows[TEMPLATE] == snapshot.rows[TEMPLATE].raw
    for kind in ('storeinfo','itemgroupinfo','multichangeinfo','dropsetinfo'):
        path = ROOT+kind+'.staticinfobody'
        if path in plan.loose_files:
            payload, directory = plan.loose_files[path], plan.loose_files[ROOT+kind+'.staticinfoheader']
            for row, start, end in parse_pabgh_table(directory, payload=payload).row_spans(len(payload)):
                assert read_compact_layout(payload[start:end],kind).integer('_key') == row.row_id
    from cdmw.services.independent_item_package import from_plan, package_bytes, read_package, unpack_recipe
    package = read_package(package_bytes(from_plan(plan, 'a'*32)))
    assert unpack_recipe(package)[0].display_names == plan.spec.display_names


def test_empty_dlc_and_populated_overrides_load_together(tmp_path):
    _, snapshot = setup(tmp_path, dlc=True)
    assert snapshot.rows[TEMPLATE].memo == 'DLC override'
    assert snapshot.row_sources['iteminfo'][TEMPLATE].payload_entry.path.endswith('.dlc_01.staticinfobody')
    assert len([g for g in snapshot.item_groups if g.key == 17011]) == 1
    assert len([s for s in snapshot.stores if s.key == 2003]) == 1
    from cdmw.services.new_item_tables import row_pair
    assert row_pair(snapshot.discovery_view(), 'storeinfo', 2003).payload_entry.path.endswith('.dlc_01.staticinfobody')


def test_dlc_shop_and_group_changes_export_back_to_their_source(tmp_path):
    from cdmw.domain.new_item.spec import Placement,PlacementKind
    from cdmw.core.storeinfo_table import parse_store_table
    from cdmw.core.itemgroupinfo_table import parse_item_group_table
    service,snapshot = setup(tmp_path,dlc=True)
    choice = replace(spec('DlcOwned'),placement=Placement(kind=PlacementKind.INSERT,store_name='Store_Pai_BlackMarket'))
    plan = service.plan(choice,snapshot)
    for kind,parser in (('storeinfo',parse_store_table),('itemgroupinfo',parse_item_group_table)):
        stem = ROOT+kind+'.dlc_01'
        values = parser(plan.loose_files[stem+'.staticinfobody'],plan.loose_files[stem+'.staticinfoheader'])
        if kind=='storeinfo': assert any(e.item_key==plan.spec.item_key for s in values for e in s.entries)
        else: assert any(plan.spec.item_key in g.members for g in values)


def test_dlc_text_is_available_without_copying_unedited_dlc_entries_into_base(tmp_path):
    from cdmw.core.paloc_format import parse_paloc
    service,snapshot = setup(tmp_path,dlc=True,localized=True)
    assert snapshot.item_display_names()[TEMPLATE] == 'Owned DLC name'
    assert snapshot.paloc_table('ara').index()['9000000000071'].text == 'Owned DLC description'
    plan = service.plan(spec('DlcText'),snapshot)
    for language in ('eng','ara'):
        result = parse_paloc(plan.loose_files[f'gamedata/stringtable/binary__/{language}/item.paloc']).index()
        assert result[plan.spec.desc_key].text == 'Owned DLC description'
        assert '9000000000071' not in result


@pytest.mark.parametrize('variant', [False, True])
def test_dlc_prefabs_resolve_and_clone_without_copying_the_dlc_table_into_base(tmp_path, variant):
    from cdmw.core.pappt_format import parse_pappt, encode_pappt
    from tests.test_new_item_variant_authoring import selections
    source = files()
    path = 'character/bin__/partprefabtable.pappt'
    dlc_path = 'character/bin__/partprefabtable_dlc_01.pappt'
    original = parse_pappt(source[path])
    base = replace(original, records=original.records[:2])
    dlc = replace(original, records=original.records[2:])
    source[path] = encode_pappt(base)
    entries = parse_archive_pamt(build_package(tmp_path/'game', source))
    entries += parse_archive_pamt(build_package(tmp_path/'game/dlc/dlc_01', {dlc_path:encode_pappt(dlc)}))
    service = NewItemService()
    snapshot = service.build_snapshot(entries, read_entry=_read)
    assert snapshot.pappt.index() == original.index()
    choice = replace(spec('DlcPrefab'), variants=(selections(snapshot)[0],)) if variant else replace(
        spec('DlcPrefab'), effect='fx_test_fire.level.effect')
    plan = service.plan(choice, snapshot)
    exported = parse_pappt(plan.loose_files[path]).index()
    clones = set(plan.manifest['pappt_records'].values()) | set(plan.manifest.get('sheathed_records', {}).values())
    assert set(exported) == set(base.index()) | clones
    assert not set(dlc.index()) & set(exported)
    assert dlc_path not in plan.loose_files
    assert snapshot.payload(dlc_path) == encode_pappt(dlc)


@pytest.mark.parametrize('in_dlc', [True, False])
def test_a_plain_copy_of_a_template_whose_parts_are_dlc_only_gets_its_own(tmp_path, in_dlc):
    # In game a base ItemInfo row naming a part only the DLC part table holds drew no
    # model, so such a template's copy gets parts, a model and a stem of its own.
    from cdmw.core.pappt_format import parse_pappt, encode_pappt
    source = files()
    path = 'character/bin__/partprefabtable.pappt'
    dlc_path = 'character/bin__/partprefabtable_dlc_01.pappt'
    original = parse_pappt(source[path])
    service = NewItemService()
    owned = {part.stem for part in service.build_snapshot(
        parse_archive_pamt(build_package(tmp_path/'probe', dict(source))), read_entry=_read).family(TEMPLATE).owned_parts}
    moved = owned if in_dlc else set()
    source[path] = encode_pappt(replace(original, records=tuple(r for r in original.records if r.stem not in moved)))
    entries = parse_archive_pamt(build_package(tmp_path/'game', source))
    if in_dlc:
        dlc = replace(original, records=tuple(r for r in original.records if r.stem in moved))
        entries += parse_archive_pamt(build_package(tmp_path/'game/dlc/dlc_01', {dlc_path: encode_pappt(dlc)}))
    snapshot = service.build_snapshot(entries, read_entry=_read)
    assert set(snapshot.dlc_only_owned_parts(TEMPLATE)) == moved
    choice = spec('DlcOnlyParts')
    assert not choice.needs_own_family
    plan = service.plan(choice, snapshot)
    assert not any(issue.code == 'stem.unused' for issue in plan.issues)
    if not in_dlc:
        assert plan.spec.stem is None and 'pappt_records' not in plan.manifest and not plan.manifest['model_files']
        return
    assert plan.spec.stem and set(plan.manifest['pappt_records']) == owned
    assert sorted(plan.manifest['dlc_part_copies']) == sorted(owned)
    exported = parse_pappt(plan.loose_files[path]).index()
    assert set(plan.manifest['pappt_records'].values()) <= set(exported) and not owned & set(exported)
    assert any(p.endswith('.pac') for p in plan.manifest['model_files'])
    assert any(p.endswith('.prefab') for p in plan.new_paths)
    assert dlc_path not in plan.loose_files


def test_unselected_variants_of_dlc_only_parts_get_unchanged_copies(tmp_path):
    # The selected variant is copied anyway; an unselected part the base table lacks
    # must be copied too, or the new base row points at a part it cannot reach.
    from cdmw.core.pappt_format import parse_pappt, encode_pappt
    from cdmw.services.new_item_variants import variant_bindings
    from tests.test_new_item_variant_authoring import selections
    source = files()
    path = 'character/bin__/partprefabtable.pappt'
    dlc_path = 'character/bin__/partprefabtable_dlc_01.pappt'
    original = parse_pappt(source[path])
    service = NewItemService()
    probe = service.build_snapshot(parse_archive_pamt(build_package(tmp_path/'probe', dict(source))), read_entry=_read)
    parts = {part.stem: part for part, _path in variant_bindings(probe.family(TEMPLATE))}
    assert len(parts) > 1
    source[path] = encode_pappt(replace(original, records=tuple(r for r in original.records if r.stem not in parts)))
    entries = parse_archive_pamt(build_package(tmp_path/'game', source))
    dlc = replace(original, records=tuple(r for r in original.records if r.stem in parts))
    entries += parse_archive_pamt(build_package(tmp_path/'game/dlc/dlc_01', {dlc_path: encode_pappt(dlc)}))
    snapshot = service.build_snapshot(entries, read_entry=_read)
    chosen = selections(snapshot)[0]
    plan = service.plan(replace(spec('DlcVariant'), variants=(chosen,)), snapshot)
    mapping = plan.manifest['pappt_records']
    assert set(mapping) == set(parts)
    exported = parse_pappt(plan.loose_files[path]).index()
    assert set(mapping.values()) <= set(exported) and not set(parts) & set(exported)
    unselected = [row for row in plan.manifest['variants'] if row['prefab_path'].casefold() != chosen.prefab_path.casefold()]
    assert unselected and all(row['appearance'] == 'owned template copy' and row['companion'] for row in unselected)
    assert all(any(p.endswith(f'{mapping[stem]}.prefab') for p in plan.new_paths) for stem in parts)
    assert dlc_path not in plan.loose_files


def test_unavailable_dlc_recipe_and_reward_keys_are_still_reserved(tmp_path):
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.services.new_item_acquisition_index import load_acquisition_index
    from tests.compact_item_fixtures import recipe, reward
    from tests.test_new_item_service import OTHER
    service, snapshot = setup(tmp_path)
    entries = list(snapshot.entries.values())
    values = {}
    for kind,raw in (('multichangeinfo',recipe(1990000,'ReservedDlc',OTHER,1990000)),
                     ('dropsetinfo',reward(1990000,OTHER))):
        raw = replace_layout_fields(read_compact_layout(raw,kind),{'_isBlocked':b'\1'}).raw
        values[ROOT+kind+'.dlc_01.staticinfobody'],values[ROOT+kind+'.dlc_01.staticinfoheader'] = table([(1990000,raw)])
    entries += parse_archive_pamt(build_package(tmp_path/'game/dlc/dlc_01',values))
    snapshot = service.build_snapshot(entries,read_entry=_read)
    index = load_acquisition_index(snapshot)
    assert 1990000 in index.unsupported['multichangeinfo'] and 1990000 in index.unsupported['dropsetinfo']
    plan = service.plan(spec('Reserved'),snapshot)
    for kind in ('multichangeinfo','dropsetinfo'):
        body,head = plan.loose_files[ROOT+kind+'.staticinfobody'],plan.loose_files[ROOT+kind+'.staticinfoheader']
        added = {r.row_id for r in parse_pabgh_table(head,payload=body).rows if r.row_id >= 1990000}
        assert added and 1990000 not in added


def test_compact_recipe_conditions_decode_and_survive_edits():
    from cdmw.core.acquisition_compact import encode_compact_recipe, parse_compact_recipe
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.core.new_item_record import RecordError
    from tests.compact_item_fixtures import recipe
    from tests.test_new_item_service import OTHER
    # The installed WarMachine recipe's shape: one condition key and its localized refusal.
    message = bytes.fromhex('0dd00004000500000000') [:9] + struct.pack('<I', 11) + b'21475098832'
    conditions = struct.pack('<II', 1, 1001581) + message
    states = struct.pack('<I', 1) + text('Burning')
    raw = replace_layout_fields(read_compact_layout(recipe(1990000, 'Conditional', OTHER, 1990000), 'multichangeinfo'),
                                {'_conditionList': conditions, '_elementalMaterialStateList': states}).raw
    row = parse_compact_recipe(raw)
    edited = replace(row, ingredients=(replace(row.ingredients[0], quantity=7),))
    encoded = encode_compact_recipe(edited)
    layout = read_compact_layout(encoded, 'multichangeinfo')
    assert layout.data('_conditionList') == conditions and layout.data('_elementalMaterialStateList') == states
    assert parse_compact_recipe(encoded).ingredients[0].quantity == 7
    with pytest.raises(RecordError):
        truncated = replace_layout_fields(read_compact_layout(raw, 'multichangeinfo'), {'_conditionList': conditions[:-3]}).raw
        parse_compact_recipe(truncated)


def test_a_new_shop_line_keeps_the_unordered_index_of_shipped_stores():
    from cdmw.core.storeinfo_compact import parse_compact_store
    from cdmw.core.storeinfo_table import UNLIMITED_STOCK, insert_stock_entry
    # Every stocked line of the installed 1.0.0.3446 tables has order index 0xFFFFFFFF.
    row = parse_compact_store(store(6600, 'Store_Camp_Equipment', [101, 102], order=0xFFFFFFFF))
    updated = insert_stock_entry(row, 1990000, keep_requirement=False, count=UNLIMITED_STOCK)
    reread = parse_compact_store(updated.raw)
    assert [entry.order_index for entry in reread.entries] == [0xFFFFFFFF] * 3
    assert [entry.item_key for entry in reread.entries] == [101, 102, 1990000]
    assert [entry.stock_index for entry in reread.entries] == [0, 1, 2]
    numbered = insert_stock_entry(parse_compact_store(store(6600, 'Store_Camp_Equipment', [101, 102])), 1990000)
    assert [entry.order_index for entry in numbered.entries] == [0, 1, 2]


@pytest.mark.parametrize('dlc',[False,True])
def test_compact_stock_export_preserves_source_table_and_optional_fields(tmp_path,dlc):
    from cdmw.services.independent_item_operations import stock_item_operations,from_declared_iteminfo_operations,lower_field_operations
    from cdmw.services.new_item_tables import row_pair
    _,snapshot = setup(tmp_path,dlc=dlc)
    choice = replace(spec('Stock'),inventory_settings=ItemInventorySettings(max_stack_count=333))
    operations = stock_item_operations(snapshot,choice)
    package = from_declared_iteminfo_operations(snapshot,'b'*32,'Stock',operations)
    changes = lower_field_operations(package,snapshot,{})
    pair = row_pair(snapshot,'iteminfo',TEMPLATE)
    assert set(changes) == {pair.payload_entry.path,pair.header_entry.path}
    body,head = changes[pair.payload_entry.path]['after'],changes[pair.header_entry.path]['after']
    raw = next(body[s:e] for row,s,e in parse_pabgh_table(head,payload=body).row_spans(len(body)) if row.row_id==TEMPLATE)
    assert read_item_inventory(raw).max_stack_count == 333
    assert read_item_layout(raw).data('_lostItemRecoveryType') == b'\2'


def test_compact_unset_and_virtual_root_texture_references(tmp_path):
    from types import SimpleNamespace
    from cdmw.services.new_item_behavior import texture_reference
    from cdmw.services.new_item_definition import resolve_map_icon
    from cdmw.core.stringinfo_table import stringinfo_key
    from tests.test_pathc_format import dds_header,dds_payload
    assert resolve_map_icon(SimpleNamespace(),0xeac5e173) is None
    texture_reference(SimpleNamespace(),0xeac5e173)
    cleared = set_behavior_fields(item(),{'default_texture':''})
    assert read_behavior_fields(cleared)['default_texture'] == 0xeac5e173
    name = '/character/texture/owned.dds'
    payloads = {name.lstrip('/'):dds_payload(dds_header(width=4,height=4))}
    snapshot = SimpleNamespace(stringinfo_texts={stringinfo_key(name):name},has_entry=payloads.__contains__,payload=payloads.__getitem__)
    texture_reference(snapshot,stringinfo_key(name))
    with pytest.raises(ValueError,match='Unqualified'):
        texture_reference(snapshot,123456)


def test_compact_texture_hash_is_traced_and_pinned_by_stock_export(tmp_path):
    from cdmw.core.stringinfo_table import append_stringinfo_strings,stringinfo_key
    from cdmw.services.independent_item_operations import stock_item_operations,from_declared_iteminfo_operations
    from tests.test_pathc_format import dds_header,dds_payload
    source = files()
    name = '/character/texture/owned.dds'
    source[name.lstrip('/')] = dds_payload(dds_header(width=4,height=4))
    sb,sh = ROOT+'stringinfo.staticinfobody',ROOT+'stringinfo.staticinfoheader'
    source[sb],source[sh],_keys = append_stringinfo_strings(source[sb],source[sh],[name])
    ib,ih = ROOT+'iteminfo.staticinfobody',ROOT+'iteminfo.staticinfoheader'
    raw = next(source[ib][s:e] for r,s,e in parse_pabgh_table(source[ih],payload=source[ib]).row_spans(len(source[ib])) if r.row_id==TEMPLATE)
    raw = set_behavior_fields(raw,{'default_texture':stringinfo_key(name)})
    source[ib],source[ih] = replace_table_row(source[ib],source[ih],TEMPLATE,raw)
    service = NewItemService()
    snapshot = service.build_snapshot(parse_archive_pamt(build_package(tmp_path/'game',source)),read_entry=_read)
    choice = replace(spec('Texture'),inventory_settings=ItemInventorySettings(max_stack_count=333))
    package = from_declared_iteminfo_operations(snapshot,'c'*32,'Texture',stock_item_operations(snapshot,choice))
    assert name.lstrip('/') in package.dependencies


@pytest.mark.parametrize('absent', [(), tuple(OPTIONAL)])
def test_compact_optional_fields_edit_and_preserve_unassigned_bytes(absent):
    raw = item(absent=absent)
    before = read_item_layout(raw)
    assert read_item_settings(raw)[0].important_item is None
    assert read_item_inventory(raw).quick_slot_index is None
    raw = set_item_settings(raw, ItemSettings(repairs=(RepairEntry(1, 50, 0, 1<<40),), cooldowns=(0,1<<63,9)))
    assert read_item_settings(raw)[0].repairs[0].resource_count == 1<<40
    raw = set_item_inventory(raw, ItemInventorySettings(max_stack_count=(1<<64)-1, tags=(42,)))
    assert read_item_inventory(raw).max_stack_count == (1<<64)-1
    raw = set_definition_fields(raw, {'inventory_routing': list(range(12))})
    assert read_definition_fields(raw)['inventory_routing'] == list(range(12))
    raw = set_behavior_fields(raw, {'memo':'Owned DLC 日本語','default_texture':123})
    assert read_behavior_fields(raw)['default_texture'] == 123
    after = read_item_layout(raw)
    changed = {'_repairDataList','_cooltime','_maxStackCount','_itemTagList','_itemPushInventoryContentsType','_itemMemo','_defaultTexturePath'}
    assert all(before.data(name) == after.data(name) for name in before.fields if name not in changed)
    assert field_payload(after,'_itemDesc2') == (None if absent else bytes(13))


def test_compact_stats_rebuild_and_resized_directory():
    raw = item()
    original = parse_iteminfo_row(raw, structured=True)
    assert rebuild_stat_block(original) == raw
    changed = set_item_stats(raw, ItemStatSettings((StatOverride('regeneration',0,123,-(1<<40)),), (PassiveSkill(765,4),)))
    values, skills = read_item_stats(changed)
    assert values[0].value == -(1<<40) and skills == (PassiveSkill(765,4),)
    body, header = table([(original.key, raw)])
    body, header = replace_table_row(body, header, original.key, changed)
    second = item(fields={'_key':struct.pack('<I',1990042),'_stringKey':text('Other')})
    body, header = append_table_rows(body, header, [second])
    parsed = parse_pabgh_table(header,payload=body)
    assert parsed.key_layout == 'named'
    assert [r.row_id for r in parsed.rows] == [original.key,1990042]
    assert body == changed+second


def test_compact_noop_rebuild_keeps_absent_values_and_passive_buffs():
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.core.iteminfo_declared_fields import read_field,write_field
    raw = item(absent=OPTIONAL)
    row = parse_iteminfo_row(raw,structured=True)
    assert rebuild_stat_block(row,levels=(),socket_items=(),add_socket_materials=(),price_list=row.price_list) == raw
    raw = item()
    layout = read_item_layout(raw)
    field = bytearray(field_payload(layout,'_enchantDataList'))
    passive = next(m.span for m in layout.members if m.owner=='EnchantData' and m.name=='_equipPassiveBuffs')
    offset = passive.start - layout.fields['_enchantDataList'].start - 1
    field[offset:offset+4] = struct.pack('<III',1,765,2)
    raw = replace_layout_fields(layout,{'_enchantDataList':b'\1'+field}).raw
    values = read_field(raw,('progression','enchantments'))
    values[0]['static'][0]['value'] += 1
    changed = write_field(raw,('progression','enchantments'),values)
    assert parse_iteminfo_row(changed,structured=True).enchant_levels[0].passive_buffs == struct.pack('<III',1,765,2)


def test_compact_equipment_bonus_supports_multiple_effects_at_one_level():
    from cdmw.core.buffinfo_table import parse_equipment_buff,encode_equipment_buff
    # One-byte discriminant, compact common data, then type-2's 12-byte body.
    effect = b'\0\2'+bytes(34)+text('Owned bonus')+bytes(76)
    raw = (text('OwnedBuff')+struct.pack('<I',765)+b'\0\1'+bytes(15)
           +struct.pack('<iiI',0,2,3)+b''.join(struct.pack('<i',level)+effect for level in (1,1,2))+bytes(4))
    value = parse_equipment_buff(raw)
    assert encode_equipment_buff(value) == raw
    assert [level.level for level in value.levels] == [1,1,2]
    assert value.supports(0) and value.supports(2) and not value.supports(3)


def test_pre_dlc_static_mod_base_cannot_replace_compact_tables(tmp_path):
    from tests.test_new_item_provenance import current_files
    from cdmw.services.new_item_mod_base import build_mod_base_snapshot
    service,snapshot = setup(tmp_path)
    folder = tmp_path/'older-mod'
    original = current_files()
    for suffix in ('staticinfobody','staticinfoheader'):
        relative = ROOT+'iteminfo.'+suffix
        path = folder/relative
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(original[relative])
    with pytest.raises(ValueError,match='different static-table format'):
        build_mod_base_snapshot(service,snapshot,folder,read_entry=_read)
    assert (folder/(ROOT+'iteminfo.staticinfobody')).read_bytes() == original[ROOT+'iteminfo.staticinfobody']


def test_removed_controls_are_disabled_without_disabling_the_settings_editor(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication
    from tests.test_new_item_settings_editor import editor_fixture
    from tests import test_new_item_provenance as original
    values = files()
    monkeypatch.setattr(original,'current_files',lambda:dict(values))
    app = QApplication.instance() or QApplication([])
    controller,panel,editor = editor_fixture(tmp_path)
    try:
        assert editor.pages.isEnabled()
        assert not editor.policies['important_item'].isEnabled()
        assert editor.policies['discardable'].isEnabled()
        assert not editor.inventory.numbers['quick_slot_index'].isEnabled()
        assert not editor.inventory.overrides['consumable_types'].isEnabled()
        assert editor.inventory.overrides['tags'].isEnabled()
        assert editor.definition.isEnabled() and editor.behavior.isEnabled()
    finally:
        panel.deleteLater();controller.deleteLater();app.processEvents()


def test_compact_definition_and_behavior_trees_cover_every_field(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication
    from tests.test_new_item_settings_editor import editor_fixture
    from tests.test_new_item_definition_editor import select_field
    from tests import test_new_item_provenance as original
    from cdmw.core.iteminfo_behavior import default_value
    from cdmw.domain.new_item.item_behavior import BEHAVIOR_FIELDS, DOCKING, INSPECTION
    from cdmw.domain.new_item.item_definition import FLAGS, NUMBERS, COLLECTIONS
    values = files()
    body,head = values[ROOT+'iteminfo.staticinfobody'],values[ROOT+'iteminfo.staticinfoheader']
    rows = []
    for row,start,end in parse_pabgh_table(head,payload=body).row_spans(len(body)):
        raw = body[start:end]
        if row.row_id == TEMPLATE:
            docking = dict(default_value(DOCKING),owner_condition=0,use_cooldown=True)
            inspection = dict(default_value(INSPECTION),extract_distance_bits=123,extract_angle_bits=456)
            raw = set_behavior_fields(raw,{'docking':docking,'inspections':[inspection]})
        rows.append((row.row_id,raw))
    values[ROOT+'iteminfo.staticinfobody'],values[ROOT+'iteminfo.staticinfoheader'] = table(rows)
    monkeypatch.setattr(original,'current_files',lambda:dict(values))
    app = QApplication.instance() or QApplication([])
    controller,panel,settings = editor_fixture(tmp_path)
    try:
        for name,(_field,section) in FLAGS.items(): select_field(settings.definition,section,name)
        for name,(_field,_width,section,_table) in NUMBERS.items(): select_field(settings.definition,section,name)
        for name,(_field,_kind,section) in COLLECTIONS.items(): select_field(settings.definition,section,name)
        select_field(settings.definition,'world','faction')
        settings.definition.tree.setCurrentIndex(settings.definition._nodes[('synergies',)].index())
        settings.definition.add.click()
        assert controller.draft.definition_settings.fields['faction']['synergies'] == [0]
        for name,(_field,_shape,section) in BEHAVIOR_FIELDS.items():
            select_field(settings.behavior,section,name)
        select_field(settings.behavior,'interaction','docking')
        assert settings.behavior._shape(('owner_condition',)) == 'u32'
        assert settings.behavior._nodes[('use_cooldown',)].isCheckable()
        select_field(settings.behavior,'inspection','inspections')
        settings.behavior._nodes[(0,'extract_distance_bits')].setText('789')
        assert controller.draft.behavior_settings.fields['inspections'][0]['extract_distance_bits'] == 789
        output = set_behavior_fields(controller.snapshot.rows[TEMPLATE].raw,controller.draft.behavior_settings.fields)
        assert read_behavior_fields(output)['docking']['use_cooldown'] is True
    finally:
        panel.deleteLater();controller.deleteLater();app.processEvents()


def dlc_game(root, *, template_in_dlc=True):
    """A compact game with a DLC layer that overrides Store_Pai_BlackMarket.

    `template_in_dlc` moves the template item out of the base table into the DLC.
    """
    source, dlc = files(), {}
    body, head = source[ROOT+'iteminfo.staticinfobody'], source[ROOT+'iteminfo.staticinfoheader']
    rows = [(row.row_id, body[s:e]) for row, s, e in parse_pabgh_table(head, payload=body).row_spans(len(body))]
    if template_in_dlc:
        source[ROOT+'iteminfo.staticinfobody'], source[ROOT+'iteminfo.staticinfoheader'] = table([r for r in rows if r[0] != TEMPLATE])
        dlc[ROOT+'iteminfo.dlc_01.staticinfobody'], dlc[ROOT+'iteminfo.dlc_01.staticinfoheader'] = table([r for r in rows if r[0] == TEMPLATE])
    dlc[ROOT+'storeinfo.dlc_01.staticinfobody'], dlc[ROOT+'storeinfo.dlc_01.staticinfoheader'] = table(
        [(2003, store(2003, 'Store_Pai_BlackMarket', [TEMPLATE]))], 2)
    build_package(root, source)
    build_package(root/'dlc/dlc_01', dlc)
    return root


def test_independent_items_use_dlc_templates_and_the_dlc_copy_of_a_shop(tmp_path):
    from cdmw.core.storeinfo_table import parse_store_table
    from cdmw.domain.new_item.spec import Placement, PlacementKind
    from cdmw.services.independent_item_package import from_plan, stock_snapshot
    snapshot = stock_snapshot(dlc_game(tmp_path/'game'), overlay_changes=())
    assert snapshot.row_sources['iteminfo'][TEMPLATE].payload_entry.path.endswith('.dlc_01.staticinfobody')
    choice = replace(spec('DlcOwned'), placement=Placement(kind=PlacementKind.INSERT, store_name='Store_Pai_BlackMarket'))
    plan = NewItemService().plan(choice, snapshot, capture_independent=True)
    # The game reads the DLC's copy of the shop, so the new line belongs there.
    stores = parse_store_table(plan.loose_files[ROOT+'storeinfo.dlc_01.staticinfobody'],
                               plan.loose_files[ROOT+'storeinfo.dlc_01.staticinfoheader'])
    assert any(line.item_key == plan.spec.item_key for shop in stores for line in shop.entries)
    package = from_plan(plan, 'b'*32)
    assert {ROOT+'iteminfo.dlc_01.staticinfobody', ROOT+'storeinfo.dlc_01.staticinfobody'} <= set(package.dependencies)


@pytest.mark.parametrize('path, shipped', [
    ('game/0035/0.pamt', True), ('game/0036/0.pamt', False), ('game/dmmgen/0.pamt', False),
    ('game/dlc/dlc_01/0040/0.pamt', True), ('game/mods/dlc_01/0040/0.pamt', False)])
def test_every_dlc_group_is_shipped_but_overlay_numbers_are_not(path, shipped):
    from cdmw.services.independent_item_package import shipped_group
    assert shipped_group(path) is shipped


def test_a_package_made_from_a_dlc_template_refuses_on_a_game_without_the_dlc(tmp_path):
    import shutil
    from cdmw.domain.new_item.independent import IndependentItemError
    from cdmw.services.independent_item_dlc import portable_package
    from cdmw.services.independent_item_install import resolve_items
    from cdmw.services.independent_item_package import from_plan, package_bytes, stock_snapshot
    owner = dlc_game(tmp_path/'owner/game')
    made_with = from_plan(NewItemService().plan(spec('WithDlc'), stock_snapshot(owner, overlay_changes=()),
                                                capture_independent=True), 'c'*32)
    package, differences = portable_package(made_with, owner)
    assert package is made_with and differences[0].startswith('the item cannot be made without it')
    shutil.rmtree(owner/'dlc')
    with pytest.raises(IndependentItemError, match=r'DLC content this game does not have \(dlc_01\)'):
        resolve_items([package_bytes(made_with)], owner, target='virtual')


def shipped_game(root, *, shop=False, group=False, template=False):
    """One compact base game, plus a DLC replacing the black market, ItemGroup_Equip or the template.

    Shipped compact shops leave every line unordered, and both games share the base files.
    """
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.core.itemgroupinfo_table import parse_item_group_table
    from cdmw.core.storeinfo_table import parse_store_table
    from tests.compact_item_fixtures import group as group_row
    from tests.test_new_item_service import OTHER
    source, dlc = files(), {}
    def put(values, kind, rows, width=4):
        values[ROOT+kind+'.staticinfobody'], values[ROOT+kind+'.staticinfoheader'] = table(rows, width)
    stores = parse_store_table(source[ROOT+'storeinfo.staticinfobody'], source[ROOT+'storeinfo.staticinfoheader'], layout='current')
    put(source, 'storeinfo', [(s.key, store(s.key, s.name, [e.item_key for e in s.entries], order=0xFFFFFFFF)) for s in stores], 2)
    if shop:
        black = next(s for s in stores if s.name == 'Store_Pai_BlackMarket')
        put(dlc, 'storeinfo.dlc_01', [(black.key, store(black.key, black.name, [OTHER, *(e.item_key for e in black.entries)], order=0xFFFFFFFF))], 2)
    if group:
        equip = next(g for g in parse_item_group_table(source[ROOT+'itemgroupinfo.staticinfobody'], source[ROOT+'itemgroupinfo.staticinfoheader'])
                     if TEMPLATE in g.members)
        put(dlc, 'itemgroupinfo.dlc_01', [(equip.key, group_row(equip.key, equip.name, [*equip.members, OTHER]))], 2)
    if template:
        body, head = source[ROOT+'iteminfo.staticinfobody'], source[ROOT+'iteminfo.staticinfoheader']
        raw = next(body[s:e] for row, s, e in parse_pabgh_table(head, payload=body).row_spans(len(body)) if row.row_id == TEMPLATE)
        put(dlc, 'iteminfo.dlc_01', [(TEMPLATE, replace_layout_fields(read_item_layout(raw), {'_itemMemo': text('DLC override')}).raw)])
    build_package(root, source)
    if dlc:
        build_package(root/'dlc/dlc_01', dlc)
    return root


def black_market_spec(name):
    from cdmw.domain.new_item.spec import Placement, PlacementKind
    return replace(spec(name), placement=Placement(kind=PlacementKind.INSERT, store_name='Store_Pai_BlackMarket'))


def test_a_package_the_dlc_only_extends_pins_the_base_game_and_installs_with_and_without_it(tmp_path):
    from cdmw.core.storeinfo_table import parse_store_table
    from cdmw.services.independent_item_dlc import game_root, portable_package
    from cdmw.services.independent_item_install import resolve_items
    from cdmw.services.independent_item_package import dlc_content, from_plan, package_bytes, stock_snapshot
    owner = shipped_game(tmp_path/'owner/game', shop=True, group=True)
    plan = NewItemService().plan(black_market_spec('Portable'), stock_snapshot(owner, overlay_changes=()), capture_independent=True)
    written = from_plan(plan, 'e'*32)
    assert dlc_content(written.dependencies) == ('dlc_01',) and game_root(plan) == owner.resolve()
    # The DLC replaces the shop and group the item joins, but the item adds the same line and member to either copy.
    package, differences = portable_package(written, owner)
    assert differences == () and not dlc_content(package.dependencies)
    for root, layer in ((owner, '.dlc_01'), (shipped_game(tmp_path/'plain/game'), '')):
        (_package, changes), = resolve_items([package_bytes(package)], root, target='virtual').contributions
        path = ROOT + 'storeinfo' + layer + '.staticinfobody'
        stores = {s.name: s for s in parse_store_table(changes[path]['after'], changes[path.replace('body', 'header')]['after'])}
        assert len(stores['Store_Pai_BlackMarket'].entries) == len(
            {s.name: s for s in parse_store_table(changes[path]['before'], changes[path.replace('body', 'header')]['before'])}
            ['Store_Pai_BlackMarket'].entries) + 1
        assert (ROOT + 'itemgroupinfo.dlc_01.staticinfobody' in changes) == bool(layer)


def test_a_dlc_that_replaces_the_template_keeps_its_pins_and_refuses_base_packages(tmp_path):
    from cdmw.domain.new_item.independent import IndependentItemError
    from cdmw.services.independent_item_dlc import portable_package
    from cdmw.services.independent_item_install import resolve_items
    from cdmw.services.independent_item_package import dlc_content, from_plan, package_bytes, stock_snapshot
    owner = shipped_game(tmp_path/'owner/game', template=True)
    written = from_plan(NewItemService().plan(spec('Changed'), stock_snapshot(owner, overlay_changes=()), capture_independent=True), 'f'*32)
    package, differences = portable_package(written, owner)
    assert package is written and dlc_content(package.dependencies) == ('dlc_01',)
    assert any(difference.startswith('iteminfo record') for difference in differences)
    plain = shipped_game(tmp_path/'plain/game')
    made_without = from_plan(NewItemService().plan(spec('Plain'), stock_snapshot(plain, overlay_changes=()), capture_independent=True), '1'*32)
    with pytest.raises(IndependentItemError, match=r'\(dlc_01\), which changes what it adds: iteminfo record'):
        resolve_items([package_bytes(made_without)], owner, target='virtual')


@pytest.mark.parametrize('corruption', ['truncated','trailer','presence','count'])
def test_compact_corruption_is_rejected(corruption):
    raw = item()
    layout = read_item_layout(raw)
    if corruption == 'truncated': raw = raw[:-1]
    elif corruption == 'trailer': raw += b'\0'
    else:
        field = '_itemDesc2' if corruption == 'presence' else '_itemGroupInfoList'
        span = layout.fields[field]
        bad = b'\2' if corruption == 'presence' else b'\xff'*4
        raw = raw[:span.start]+bad+raw[span.start+len(bad):]
    with pytest.raises(ValueError): read_compact_layout(raw)


def test_acquisition_index_is_decoded_once_per_table_content(tmp_path):
    from cdmw.services.new_item_acquisition_index import load_acquisition_index
    _service, snapshot = setup(tmp_path)
    first = load_acquisition_index(snapshot.discovery_view())
    second = load_acquisition_index(snapshot.discovery_view())
    # Each plan reads through its own view; Apply used to decode every recipe again per plan.
    assert second.recipes is first.recipes and second.rewards is first.rewards
    assert second.pairs is not first.pairs


def _to_indexed_3840_row(raw, kind, static_index=0):
    layout = read_compact_layout(raw, kind)
    return layout.data('_key') + struct.pack('<I', static_index) + raw[layout.fields['_key'].end:]


def _item_3840(base, *, static_index=0):
    from tests.test_iteminfo_patch_3732 import patched as patched_3732
    from tests.test_iteminfo_patch_layout import patched as patched_3527
    return _to_indexed_3840_row(patched_3732(patched_3527(base)), 'iteminfo', static_index=static_index)


def _indexed_3840_table(rows, width=4, count_width=2):
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header
    body = bytearray()
    directory = []
    for key, name, raw in rows:
        directory.append((key.to_bytes(width, 'little'), name, len(body), len(raw)))
        body.extend(raw)
    return bytes(body), encode_staticinfo_3840_header(count_width, directory)


def test_imported_model_repeated_plans_keep_indexed_strings_stable(tmp_path):
    from cdmw.core.stringinfo_table import build_stringinfo_row, parse_stringinfo
    from cdmw.core.structured_binary_editor import set_row_static_info_index
    from cdmw.domain.new_item.spec import ModelSource
    from cdmw.services.new_item_planning import ModelFiles
    from tests.test_new_item_service import imported_pac

    source = files()
    body, head = ROOT + 'stringinfo.staticinfobody', ROOT + 'stringinfo.staticinfoheader'
    names = [row.text for row in parse_stringinfo(source[body], source[head])]
    names.extend(f'part_{i}' for i in range(512))
    rows = []
    for i, name in enumerate(names):
        raw = set_row_static_info_index(build_stringinfo_row(name), 4, i)
        rows.append((int.from_bytes(raw[:4], 'little'), '', raw))
    source[body], source[head] = _indexed_3840_table(rows)
    service = NewItemService()
    snapshot = service.build_snapshot(parse_archive_pamt(build_package(tmp_path / 'game', source)), read_entry=_read)
    choice = replace(spec('Imported'), model_source=ModelSource.IMPORTED)
    model = ModelFiles(pac_data=imported_pac(1))
    first = service.plan(choice, snapshot, model=model)
    second = service.plan(choice, snapshot, model=model)
    assert first.loose_files == second.loose_files
    output = first.loose_files
    assert output[body].startswith(source[body])
    updated = parse_stringinfo(output[body], output[head])
    assert f'{first.spec.stem}_r_in' in {row.text for row in updated[len(names):]}


def test_indexed_3840_index_zero_rows_work_in_portable_package_and_usable_search(tmp_path):
    from cdmw.core.item_layout import replace_layout_fields
    from cdmw.domain.new_item.spec import ItemGroupsChoice, Placement, PlacementKind
    from cdmw.services.independent_item_dlc import portable_package
    from cdmw.services.independent_item_package import dlc_content, from_plan, stock_snapshot
    from cdmw.services.new_item_template_search import USABLE_ITEMS_CATEGORY, build_template_search_catalogue
    from tests.compact_item_fixtures import group as group_row
    from tests.test_new_item_service import OTHER

    source = files()
    # Convert iteminfo, storeinfo, and itemgroupinfo to indexed_3840 with index-0 rows.
    usable_key = OTHER
    it_body, it_head = source[ROOT + 'iteminfo.staticinfobody'], source[ROOT + 'iteminfo.staticinfoheader']
    it_tbl = parse_pabgh_table(it_head, payload=it_body)
    by_id = {r.row_id: (r.string_key, it_body[s:e]) for r, s, e in it_tbl.row_spans(len(it_body))}
    usable_base = replace_layout_fields(
        read_item_layout(by_id[usable_key][1]),
        {'_equipTypeInfo': bytes(4), '_itemUseInfoList': b'\1' + struct.pack('<II', 1, 9001)},
    ).raw
    equip_raw = _item_3840(by_id[TEMPLATE][1], static_index=1)
    usable_raw = _item_3840(usable_base, static_index=0)
    source[ROOT + 'iteminfo.staticinfobody'], source[ROOT + 'iteminfo.staticinfoheader'] = _indexed_3840_table(
        [(usable_key, by_id[usable_key][0], usable_raw), (TEMPLATE, by_id[TEMPLATE][0], equip_raw)], width=4)
    # Put ItemGroup_Category_Equipment (key 18167) at staticInfoIndex=0 in both base and dlc_01.
    base_group = _to_indexed_3840_row(group_row(18167, 'ItemGroup_Category_Equipment', [TEMPLATE]), 'itemgroupinfo', 0)
    dlc_group = _to_indexed_3840_row(group_row(18167, 'ItemGroup_Category_Equipment', [TEMPLATE, usable_key]), 'itemgroupinfo', 0)
    source[ROOT + 'itemgroupinfo.staticinfobody'], source[ROOT + 'itemgroupinfo.staticinfoheader'] = _indexed_3840_table(
        [(18167, 'ItemGroup_Category_Equipment', base_group)], width=2)
    # Use a 3840 store row (DropInfoData carries 3 absent Condition optionals instead of 3x u32).
    stock_3840 = (struct.pack('<HQQIiIiI', 2003, 1000000, 1000000, 1, -1, 0, -1, 0xFFFFFFFF)
                  + b'\1\1\1\0'
                  + b'\1' + struct.pack('<QB', TEMPLATE, 0) + b'\0\0\0'
                  + struct.pack('<IQQQQhI', 0, 1000000, 0, 1, 1, 0, TEMPLATE)
                  + bytes(8) + b'\0' + bytes(8) + bytes(4))
    base_store = (struct.pack('<HI', 2003, 0) + bytes(10) + bytes(24) + bytes(4)
                  + struct.pack('<Q', 1000000) + bytes(4) + struct.pack('<I', 1) + stock_3840 + bytes(8))
    source[ROOT + 'storeinfo.staticinfobody'], source[ROOT + 'storeinfo.staticinfoheader'] = _indexed_3840_table(
        [(2003, 'Store_Pai_BlackMarket', base_store)], width=2)
    # multichangeinfo & dropsetinfo in 3840 layout
    mc_body, mc_head = source[ROOT + 'multichangeinfo.staticinfobody'], source[ROOT + 'multichangeinfo.staticinfoheader']
    mc_tbl = parse_pabgh_table(mc_head, payload=mc_body)
    mc_rows = [(r.row_id, r.string_key, _to_indexed_3840_row(mc_body[s:e], 'multichangeinfo', idx))
               for idx, (r, s, e) in enumerate(mc_tbl.row_spans(len(mc_body)))]
    source[ROOT + 'multichangeinfo.staticinfobody'], source[ROOT + 'multichangeinfo.staticinfoheader'] = _indexed_3840_table(mc_rows, width=4)
    drop_3840 = (b'\1' + struct.pack('<QB', TEMPLATE, 0) + b'\0\0\0'
                 + struct.pack('<IQQQQhI', 0, 1000000, 0, 1, 1, 1, TEMPLATE))
    ds_body, ds_head = source[ROOT + 'dropsetinfo.staticinfobody'], source[ROOT + 'dropsetinfo.staticinfoheader']
    ds_tbl = parse_pabgh_table(ds_head, payload=ds_body)
    ds_rows = [(r.row_id, r.string_key,
                struct.pack('<II', r.row_id, idx) + bytes(13) + struct.pack('<I', 1) + drop_3840
                + bytes(8) + struct.pack('<Q', 1000000) + bytes(16))
               for idx, (r, s, e) in enumerate(ds_tbl.row_spans(len(ds_body)))]
    source[ROOT + 'dropsetinfo.staticinfobody'], source[ROOT + 'dropsetinfo.staticinfoheader'] = _indexed_3840_table(ds_rows, width=4)

    owner = tmp_path / 'game'
    build_package(owner, source)
    dlc_files = {
        ROOT + 'itemgroupinfo.dlc_01.staticinfobody': _indexed_3840_table([(18167, 'ItemGroup_Category_Equipment', dlc_group)], width=2)[0],
        ROOT + 'itemgroupinfo.dlc_01.staticinfoheader': _indexed_3840_table([(18167, 'ItemGroup_Category_Equipment', dlc_group)], width=2)[1],
    }
    build_package(owner / 'dlc/dlc_01', dlc_files)

    snapshot = stock_snapshot(owner, overlay_changes=())
    catalogue = build_template_search_catalogue(snapshot)
    assert usable_key in catalogue.category_members[USABLE_ITEMS_CATEGORY]

    plan = NewItemService().plan(
        replace(spec('IndexedZeroPortable'), item_groups=ItemGroupsChoice.EXPLICIT, explicit_item_groups=(18167,),
                placement=Placement(kind=PlacementKind.INSERT, store_name='Store_Pai_BlackMarket')),
        snapshot, capture_independent=True,
    )
    written = from_plan(plan, '9' * 32)
    assert dlc_content(written.dependencies) == ('dlc_01',)
    package, differences = portable_package(written, owner)
    assert differences == () and not dlc_content(package.dependencies)
