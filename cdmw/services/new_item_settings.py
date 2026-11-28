"""Source-qualified dependencies for owned extended ItemInfo settings."""
from dataclasses import dataclass, replace

from cdmw.core.item_layout import read_item_use_layout
from cdmw.core.item_use_reward import parse_item_use_reward
from cdmw.core.item_reward_table import parse_item_reward_set, encode_item_reward_set
from cdmw.core.new_item_record import RecordError, Cursor
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.new_item_acquisition_index import optional_pair


@dataclass(frozen=True)
class UseAction:
    key: int
    name: str
    kind: int
    variant: str
    layout: object


@dataclass(frozen=True)
class ItemSettingsIndex:
    items: tuple
    actions: tuple
    rewards: tuple
    unsupported_actions: int
    unavailable: tuple = ()
    skills: tuple = ()


def load_settings_index(snapshot, *, stop_event=None):
    raise_if_cancelled(stop_event)
    cached = snapshot._authoring_indexes.get('item-settings')
    if cached is not None:
        raise_if_cancelled(stop_event)
        return cached
    english = snapshot.english.index()
    items = []
    for key, row in snapshot.rows.items():
        raise_if_cancelled(stop_event)
        if not row.is_blocked:
            items.append((key, english[row.name_key].text if row.name_key in english else row.string_key))
    actions, rewards, skills, unsupported = [], [], [], 0
    available = snapshot.sources.tables if snapshot.sources is not None else {}
    unavailable = tuple(name for name in ('itemuseinfo', 'dropsetinfo', 'skillinfo') if name not in available)
    from cdmw.services.new_item_tables import row_metadata
    import inspect

    accepts_key_layout = any(
        p.name == "key_layout" or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in inspect.signature(read_item_use_layout).parameters.values()
    )
    for key, (raw, sk, kl) in (row_metadata(snapshot, 'itemuseinfo', stop_event=stop_event) if 'itemuseinfo' in available else {}).items():
        raise_if_cancelled(stop_event)
        try:
            layout = read_item_use_layout(raw, key_layout=kl) if accepts_key_layout else read_item_use_layout(raw)
            name = Cursor(layout.data('_stringKey')).text() if '_stringKey' in layout.fields else sk
            actions.append((key, name, layout.variants[0]))
        except (RecordError, UnicodeError):
            unsupported += 1
    for key, (raw, sk, kl) in (row_metadata(snapshot, 'dropsetinfo', stop_event=stop_event) if 'dropsetinfo' in available else {}).items():
        raise_if_cancelled(stop_event)
        try:
            reward = parse_item_reward_set(raw, name=sk, key_layout=kl)
            if encode_item_reward_set(reward) == raw:
                rewards.append((key, reward.name))
        except (RecordError, UnicodeError):
            pass
    for key, (raw, sk, kl) in (row_metadata(snapshot, 'skillinfo', stop_event=stop_event) if 'skillinfo' in available else {}).items():
        raise_if_cancelled(stop_event)
        try:
            from cdmw.core.new_item_record import named_prefix
            skills.append((key, named_prefix(raw, key=key, name=sk, key_layout=kl)[1]))
        except (RecordError, UnicodeError):
            pass
    result = ItemSettingsIndex(tuple(sorted(items)), tuple(sorted(actions)), tuple(sorted(rewards)), unsupported,
                               unavailable, tuple(sorted(skills)))
    raise_if_cancelled(stop_event)
    snapshot._authoring_indexes['item-settings'] = result
    return result


def _rows(snapshot, table, *, stop_event=None, key_width=4):
    raise_if_cancelled(stop_event)
    if key_width not in (2, 4):
        raise RecordError('Unsupported dependency key width.')
    cache_key = ('item-settings-table', table) if key_width == 4 else ('item-settings-table', table, key_width)
    cached = snapshot._authoring_indexes.get(cache_key)
    if cached is None:
        from cdmw.services.new_item_tables import table_rows
        rows = table_rows(snapshot,table,stop_event=stop_event,key_width=key_width)
        raise_if_cancelled(stop_event)
        cached = rows
        snapshot._authoring_indexes[cache_key] = cached
    return cached


def _reference(snapshot, table, key, *, stop_event=None):
    if key == 0:
        return
    if key not in _rows(snapshot, table, stop_event=stop_event):
        raise RecordError(f'Missing {table} dependency {key}.')


def validate_reward(snapshot, key, *, stop_event=None):
    from cdmw.services.new_item_tables import row_metadata
    entry_meta = row_metadata(snapshot, 'dropsetinfo', stop_event=stop_event).get(key)
    if entry_meta is None:
        raise RecordError(f'Missing extraction reward {key}.')
    raw, sk, kl = entry_meta
    reward = parse_item_reward_set(raw, name=sk, key_layout=kl)
    if reward.key != key or encode_item_reward_set(reward) != raw:
        raise RecordError('The extraction reward did not round-trip.')
    for entry in reward.entries:
        raise_if_cancelled(stop_event)
        if entry.item_key not in snapshot.rows or snapshot.rows[entry.item_key].is_blocked:
            raise RecordError(f'Missing or blocked reward item {entry.item_key}.')
    return reward


def load_use_action(snapshot, key, *, stop_event=None):
    raise_if_cancelled(stop_event)
    from cdmw.services.new_item_tables import row_metadata
    entry_meta = row_metadata(snapshot, 'itemuseinfo', stop_event=stop_event).get(key)
    if entry_meta is None:
        raise RecordError(f'Missing item-use action {key}.')
    raw, sk, kl = entry_meta
    layout = read_item_use_layout(raw, key_layout=kl)
    if layout.integer('_key', width=4) != key or not layout.variants:
        raise RecordError('Unqualified item-use action identity.')
    if '_stringKey' in layout.fields:
        reader = Cursor(layout.data('_stringKey'))
        name = reader.text()
        reader.finish()
    else:
        name = sk
    kind = layout.data('_itemUseInfoData')[0]
    # These are established source references. Unknown payload bytes retain
    # their original game definitions; no generic integer is guessed to be a key.
    for member in layout.members:
        raise_if_cancelled(stop_event)
        table = 'skillinfo' if (member.owner, member.name) == ('SkillLevelData', '_skillInfo') else {
            'skill': 'skillinfo', 'conditioninfo': 'conditioninfo', 'sublevelinfo': 'sublevelinfo',
            'characterinfo': 'characterinfo', 'sequencerspawninfo': 'sequencerspawninfo',
            'levelgimmicksceneobjectinfo': 'levelgimmicksceneobjectinfo',
        }.get(member.name)
        if table is not None:
            if member.span.size != 4:
                raise RecordError('Unsupported use-action reference width.')
            _reference(snapshot, table, int.from_bytes(raw[member.span.start:member.span.end], 'little'),
                       stop_event=stop_event)
    if kind == 2:
        reward_use = parse_item_use_reward(raw, name=sk, key_layout=kl)
        validate_reward(snapshot, reward_use.reward_key, stop_event=stop_event)
    return UseAction(key, name, kind, layout.variants[0], layout)


def validate_settings_dependencies(settings, snapshot, *, stop_event=None):
    for entry in settings.repairs or ():
        raise_if_cancelled(stop_event)
        resource = snapshot.rows.get(entry.resource_item)
        if resource is None or resource.is_blocked:
            raise RecordError(f'Missing or blocked repair resource {entry.resource_item}.')
    if settings.extraction_reward:
        validate_reward(snapshot, settings.extraction_reward, stop_event=stop_event)
    for key in settings.use_actions or ():
        load_use_action(snapshot, key, stop_event=stop_event)


def inherited_settings(settings, raw, *, key_layout=None):
    from cdmw.core.iteminfo_settings import read_item_settings
    from cdmw.domain.new_item.item_settings import SETTINGS_FIELDS
    template, _quantities = read_item_settings(raw, key_layout=key_layout)
    return replace(settings, **{name: getattr(template, name) for name in SETTINGS_FIELDS
                                if name != 'quantities' and getattr(settings, name) is None})


def validate_stat_dependencies(raw, snapshot, *, stop_event=None, key_layout=None):
    from cdmw.core.iteminfo_stats import read_item_stats
    statistics, skills = read_item_stats(raw, key_layout=key_layout)
    for row in statistics:
        raise_if_cancelled(stop_event)
        if row.key == 0:
            raise RecordError('An item stat has no StatusInfo dependency.')
        _reference(snapshot, 'statusinfo', row.key, stop_event=stop_event)
    for skill in skills:
        raise_if_cancelled(stop_event)
        if skill.skill_key == 0:
            raise RecordError('An equipment passive has no SkillInfo dependency.')
        _reference(snapshot, 'skillinfo', skill.skill_key, stop_event=stop_event)


def validate_inventory_dependencies(raw, snapshot, *, stop_event=None, key_layout=None):
    from cdmw.core.iteminfo_inventory import read_item_inventory
    settings = read_item_inventory(raw, key_layout=key_layout)
    for key in settings.material_items:
        raise_if_cancelled(stop_event)
        item = snapshot.rows.get(key)
        if item is None or item.is_blocked:
            raise RecordError(f'Missing or blocked material item {key}.')
        _reference(snapshot, 'iteminfo', key, stop_event=stop_event)
    for key in settings.material_gimmicks:
        raise_if_cancelled(stop_event)
        if not key:
            raise RecordError('A material has no GimmickInfo dependency.')
        _reference(snapshot, 'gimmickinfo', key, stop_event=stop_event)
    group_counts = {}
    for group in snapshot.item_groups:
        group_counts[group.key] = group_counts.get(group.key, 0) + 1
    for entry in settings.material_groups:
        raise_if_cancelled(stop_event)
        if group_counts.get(entry.group_key, 0) != 1:
            raise RecordError(f'Missing or ambiguous itemgroupinfo dependency {entry.group_key}.')
    for entry in settings.reserve_slots:
        raise_if_cancelled(stop_event)
        if not entry.slot_key:
            raise RecordError('A reserve slot has no ReserveSlotInfo dependency.')
        _reference(snapshot, 'reserveslotinfo', entry.slot_key, stop_event=stop_event)
        _reference(snapshot, 'conditioninfo', entry.condition_key, stop_event=stop_event)
