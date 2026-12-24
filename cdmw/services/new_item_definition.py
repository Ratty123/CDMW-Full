"""Source-qualified ItemInfo definition references and secondary localization."""
from dataclasses import dataclass
import xml.etree.ElementTree as ET

from cdmw.core.item_layout import read_item_layout, replace_layout_fields
from cdmw.core.iteminfo_definition import read_definition_fields, set_definition_fields, decode_local_string, encode_local_string
from cdmw.core.new_item_record import Cursor, RecordError
from cdmw.core.stringinfo_table import stringinfo_key, UNSET_TEXTURE_KEY
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.item_definition import NUMBERS, SEAL_TARGETS, encode_definition_settings
from cdmw.services.new_item_settings import _rows, _reference


@dataclass(frozen=True)
class SecondaryDescriptionPlan:
    source_key: str
    key: str
    texts: dict


@dataclass(frozen=True)
class DefinitionIndex:
    choices: dict
    compatibility_hashes: frozenset
    slot_indexes: dict
    descriptions: tuple
    map_icons: tuple
    unavailable: tuple
    localizations: dict


def independent_description(item_key: int, value: dict) -> bool:
    """Whether a decoded secondary description is the item's own text, so a copy can follow it."""

    return (value['key'] >> 32 == item_key and value['text_key'] == str(value['key'])
            and value['key'] & 0xffffffff not in (0, 0x70, 0x71))


REFERENCE_TABLES = {'knowledgeinfo': 4, 'effectinfo': 4, 'gimmickinfo': 4, 'localstringinfo': 4,
                    'characterinfo': 4, 'tribeinfo': 4, 'patterndescriptioninfo': 4, 'crafttoolinfo': 2}


def _qualified_reference(snapshot, table, key, *, stop_event=None):
    raise_if_cancelled(stop_event)
    if not key:
        return
    if table == 'iteminfo':
        item = snapshot.rows.get(key)
        if item is None or item.is_blocked:
            raise RecordError(f'Missing or blocked item definition dependency {key}.')
        _reference(snapshot, table, key, stop_event=stop_event)
        return
    width = REFERENCE_TABLES[table]
    from cdmw.services.new_item_tables import row_metadata
    entry_meta = row_metadata(snapshot, table, stop_event=stop_event, key_width=width).get(key)
    if entry_meta is None:
        raise RecordError(f'Missing {table} dependency {key}.')
    raw, sk, kl = entry_meta
    from cdmw.core.new_item_record import named_prefix
    if named_prefix(raw,width,key=key,name=sk,key_layout=kl)[2] != 0:
        raise RecordError(f'Blocked {table} dependency {key}.')


def load_definition_index(snapshot, *, stop_event=None):
    raise_if_cancelled(stop_event)
    cached = snapshot._authoring_indexes.get('item-definition')
    if cached is not None:
        return cached
    english = snapshot.english.index()
    items = []
    for key, row in snapshot.rows.items():
        raise_if_cancelled(stop_event)
        if not row.is_blocked:
            items.append((key, english[row.name_key].text if row.name_key in english else row.string_key))
    choices = {'iteminfo': tuple(sorted(items)), 'statusinfo': tuple(sorted(snapshot.status_names.items()))}
    available = snapshot.sources.tables if snapshot.sources else {}
    unavailable = []
    for table, width in REFERENCE_TABLES.items():
        raise_if_cancelled(stop_event)
        if table not in available:
            choices[table] = ()
            unavailable.append(table)
            continue
        named = []
        from cdmw.services.new_item_tables import row_metadata
        for key, (raw, sk, kl) in row_metadata(snapshot, table, key_width=width, stop_event=stop_event).items():
            raise_if_cancelled(stop_event)
            try:
                from cdmw.core.new_item_record import named_prefix
                _key,name,blocked,_generation,_cursor = named_prefix(raw,width,key=key,name=sk,key_layout=kl)
                if blocked == 0:
                    named.append((key, name))
            except (ValueError, UnicodeError):
                continue
        choices[table] = tuple(sorted(named))
    compatibility, slots, descriptions, map_icons, localizations = set(), {}, [], set(), {}
    import inspect

    accepts_key_layout = any(
        p.name == "key_layout" or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in inspect.signature(read_definition_fields).parameters.values()
    )
    for key, row in snapshot.rows.items():
        raise_if_cancelled(stop_event)
        if row.is_blocked:
            continue
        try:
            kl = getattr(row, "key_layout", None)
            layout = read_item_layout(row.raw, key_layout=kl)
            values = read_definition_fields(row.raw, key_layout=kl) if accepts_key_layout else read_definition_fields(row.raw)
            compatibility.add(values['compatibility_hash'])
            for slot in values['occupied_slots']:
                slots.setdefault(slot['name_hash'], set()).update(slot['indexes'])
            if values['map_icon']:
                map_icons.add(values['map_icon'])
            from cdmw.core.compact_static import field_payload
            description = decode_local_string(field_payload(layout,'_itemDesc2') or bytes(13))
            if independent_description(key, description) and description['text_key'] in english:
                descriptions.append((key, row.string_key))
            references = [decode_local_string(field_payload(layout,field) or bytes(13)) for field in ('_itemName', '_itemDesc', '_itemDesc2')]
            references.extend(parameter for pattern in values['pattern_descriptions'] for parameter in pattern['parameters'])
            for value in references:
                text_key = value['text_key']
                if text_key in english:
                    localizations.setdefault(text_key, {name: value[name] for name in ('category', 'key', 'text_key')})
        except (ValueError, UnicodeError):
            continue
    result = DefinitionIndex(choices, frozenset(compatibility), {key: frozenset(value) for key, value in slots.items()},
                             tuple(descriptions), tuple(sorted(map_icons)), tuple(unavailable), localizations)
    raise_if_cancelled(stop_event)
    snapshot._authoring_indexes['item-definition'] = result
    return result


def _localization_reference(snapshot, value, *, stop_event=None):
    key = value['text_key']
    if not key and value['key'] == 0:
        return
    if value['key'] and key != str(value['key']):
        # Named references into the per-domain string tables (dialog, quest...)
        # carry (StringInfo hash of the name << 32) | table code. Item exports
        # never write those tables, so a consistent shipped reference stays valid.
        if key.isdigit() or value['key'] >> 32 != stringinfo_key(key):
            raise RecordError('A numeric localization reference disagrees with its text key.')
        return
    for language in snapshot.languages:
        raise_if_cancelled(stop_event)
        cache_key = ('definition-localization-counts', language)
        counts = snapshot._authoring_indexes.get(cache_key)
        if counts is None:
            counts = {}
            for entry in snapshot.paloc_table(language).entries:
                raise_if_cancelled(stop_event)
                counts[entry.key] = counts.get(entry.key, 0) + 1
            raise_if_cancelled(stop_event)
            snapshot._authoring_indexes[cache_key] = counts
        if counts.get(key) != 1:
            raise RecordError(f'Missing or ambiguous {language} localization dependency {key}.')


def resolve_map_icon(snapshot, key, *, stop_event=None):
    if not key or key == UNSET_TEXTURE_KEY:
        return None
    cache = snapshot._authoring_indexes.get(('definition-map-icon', key))
    if cache is not None:
        raise_if_cancelled(stop_event)
        return cache
    name = snapshot.stringinfo_texts.get(key)
    if not name or stringinfo_key(name) != key:
        raise RecordError('Map icon has no qualified StringInfo binding.')
    bindings, total, files = [], 0, 0
    # The .xml listing, not every resident entry (36 s a key on 2026-10-26).
    for path in snapshot.entry_paths_with_extensions(('.xml',)):
        raise_if_cancelled(stop_event)
        if not path.startswith('ui/xml/texture/'):
            continue
        files += 1
        if files > 2048:
            raise RecordError('UI texture registry scan exceeds its bound.')
        raw = snapshot.payload(path)
        total += len(raw)
        if total > 64 * 1024 * 1024:
            raise RecordError('UI texture registry data exceeds its bound.')
        # Both ordinary XML documents and the game's flat Texture entries occur.
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise RecordError('Unsupported UI texture registry declaration.')
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            try:
                root = ET.fromstring(b'<Textures>' + raw + b'</Textures>')
            except ET.ParseError as exc:
                raise RecordError('Unsupported UI texture registry XML.') from exc
        for texture in root.iter('Texture'):
            raise_if_cancelled(stop_event)
            if texture.get('Name', '').casefold() != name.casefold():
                continue
            if (texture.get('Filename') is not None and texture.get('FileName') is not None
                    and texture.get('Filename').casefold() != texture.get('FileName').casefold()):
                raise RecordError('Map icon registry has conflicting filename attributes.')
            filename = texture.get('Filename', texture.get('FileName', '')).replace('\\', '/').lstrip('/').lower()
            from cdmw.services.independent_item_package import virtual_path
            filename = virtual_path(filename)
            if not filename.endswith('.dds') or not snapshot.has_entry(filename):
                raise RecordError('Map icon texture is missing or unsupported.')
            signature = tuple(sorted((attribute.lower(), value.lower() if attribute.lower() in ('name', 'filename') else value)
                                     for attribute, value in texture.attrib.items()))
            bindings.append((path, filename, signature))
    if not bindings or len({binding[1:] for binding in bindings}) != 1:
        raise RecordError('Map icon texture binding is missing or ambiguous.')
    filename = bindings[0][1]
    from cdmw.core.pathc_format import validate_dds_payload
    validate_dds_payload(snapshot.payload(filename))
    result = (name, filename, tuple(sorted({binding[0] for binding in bindings})))
    raise_if_cancelled(stop_event)
    snapshot._authoring_indexes[('definition-map-icon', key)] = result
    return result


def validate_definition_dependencies(raw, snapshot, *, stop_event=None, key_layout=None):
    values = read_definition_fields(raw, key_layout=key_layout)
    for name, (_field, _width, _section, table) in NUMBERS.items():
        if table:
            _qualified_reference(snapshot, table, values[name], stop_event=stop_event)
    resolve_map_icon(snapshot, values['map_icon'], stop_event=stop_event)
    for bundle in values['bundles']:
        _qualified_reference(snapshot, 'gimmickinfo', bundle['gimmick'], stop_event=stop_event)
    sharpness = values['sharpness']
    _qualified_reference(snapshot, 'crafttoolinfo', sharpness['craft_tool'], stop_event=stop_event)
    for family in ('maximum', 'regeneration', 'static', 'parameters'):
        for stat in sharpness[family]:
            raise_if_cancelled(stop_event)
            _reference(snapshot, 'statusinfo', stat['stat'], stop_event=stop_event)
    index = load_definition_index(snapshot, stop_event=stop_event)
    if values['compatibility_hash'] and values['compatibility_hash'] not in index.compatibility_hashes:
        raise RecordError('Equipment compatibility hash has no source definition.')
    for slot in values['occupied_slots']:
        if slot['name_hash'] not in index.slot_indexes or set(slot['indexes']) - index.slot_indexes[slot['name_hash']]:
            raise RecordError('Equipment slot or index has no source definition.')
    for pattern in values['pattern_descriptions']:
        _qualified_reference(snapshot, 'patterndescriptioninfo', pattern['pattern'], stop_event=stop_event)
        for parameter in pattern['parameters']:
            _localization_reference(snapshot, parameter, stop_event=stop_event)
    for name in ('sealable_items', 'sealable_characters', 'sealable_gimmicks', 'sealable_tags', 'sealable_tribes'):
        for target in values[name]:
            _qualified_reference(snapshot, 'iteminfo', target['item'], stop_event=stop_event)
            table = SEAL_TARGETS[target['target_type']]
            if table not in (None, 'tag'):
                _qualified_reference(snapshot, table, target['target'], stop_event=stop_event)
    for name in ('costs', 'prices'):
        for entry in values['faction'][name]:
            _qualified_reference(snapshot, 'iteminfo', entry['item'], stop_event=stop_event)


def apply_definition(raw, settings, snapshot, item_key, template_key, *, stop_event=None, key_layout=None):
    encode_definition_settings(settings)
    if settings.fields:
        raw = set_definition_fields(raw, dict(settings.fields), key_layout=key_layout)
    plan = None
    text = settings.secondary_description
    if text is None:
        from cdmw.core.compact_static import field_payload
        inherited = decode_local_string(field_payload(read_item_layout(raw, key_layout=key_layout),'_itemDesc2') or bytes(13))
        _localization_reference(snapshot, inherited, stop_event=stop_event)
    if text is not None:
        layout = read_item_layout(raw, key_layout=key_layout)
        if not text['texts']:
            from cdmw.core.compact_static import field_bytes
            raw = replace_layout_fields(layout, {'_itemDesc2': field_bytes(layout,'_itemDesc2',bytes(13))}).raw
        else:
            source_key = text['source_item'] or template_key
            _qualified_reference(snapshot, 'iteminfo', source_key, stop_event=stop_event)
            from cdmw.core.compact_static import field_payload,field_bytes
            source_row = snapshot.rows[source_key]
            source = decode_local_string(field_payload(read_item_layout(source_row.raw, key_layout=getattr(source_row, 'key_layout', key_layout)),'_itemDesc2') or bytes(13))
            if not independent_description(source_key, source):
                raise RecordError('Choose a source item with an independent numeric secondary description.')
            if set(text['texts']) - set(snapshot.languages):
                raise RecordError('A secondary description language is unavailable in this source.')
            _localization_reference(snapshot, source, stop_event=stop_event)
            new_key = (item_key << 32) | (source['key'] & 0xffffffff)
            value = dict(source, key=new_key, text_key=str(new_key))
            raw = replace_layout_fields(layout, {'_itemDesc2': field_bytes(layout,'_itemDesc2',encode_local_string(value))}).raw
            plan = SecondaryDescriptionPlan(source['text_key'], str(new_key), dict(text['texts']))
    validate_definition_dependencies(raw, snapshot, stop_event=stop_event, key_layout=key_layout)
    return raw, plan
