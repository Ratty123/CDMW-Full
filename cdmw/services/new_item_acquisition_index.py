"""Lazy, revision-tracked recipe/reward catalogues shared by planning and UI."""
from dataclasses import dataclass, field
from types import MappingProxyType

from cdmw.core.item_recipe_table import parse_item_recipe, encode_item_recipe
from cdmw.core.item_recipe_links import recipe_item_connections
from cdmw.core.item_reward_table import parse_item_reward_set, encode_item_reward_set
from cdmw.core.item_use_reward import parse_item_use_reward, encode_item_use_reward, item_use_list
from cdmw.core.new_item_record import RecordError, Cursor
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.services.new_item_snapshot import TablePair


@dataclass(frozen=True)
class AcquisitionIndex:
    pairs: object
    recipes: object
    rewards: object
    uses: object
    all_use_keys: frozenset
    consumers: tuple
    tools: object
    knowledge: object
    unsupported: object
    recipe_items: object = field(default_factory=dict)


def optional_pair(snapshot, name):
    from cdmw.services.new_item_tables import table_pairs, table_rows
    pairs = table_pairs(snapshot,name)
    if not pairs:
        raise ValueError(f"The active game generation has no complete {name} table.")
    return pairs[0]


def _rows(pair):
    return ((row.row_id, pair.payload[start:end]) for row, start, end in
            parse_pabgh_table(pair.header, payload=pair.payload).row_spans(len(pair.payload)))


# Decoded indexes by the content of the tables they come from. Each plan reads through
# its own snapshot view, whose cache starts empty, and decoding about 40,000 recipes
# took 15-30 s a plan; Apply plans every package once or twice.
_SHARED = {}
_SHARED_LIMIT = 4
# The rows of the index read last, as (table, row key) -> (source, decoded row or the reason
# there is none). A mod base differs from the game in a handful of rows, so planning on one
# decodes only those again.
_ROWS = {}


def _content_key(snapshot):
    import hashlib
    from cdmw.services.new_item_tables import table_pairs
    key = []
    for name in ("multichangeinfo", "dropsetinfo", "itemuseinfo", "crafttoolinfo", "knowledgeinfo", "iteminfo"):
        for pair in table_pairs(snapshot, name):
            key.append((name, hashlib.sha256(pair.header).digest(), hashlib.sha256(pair.payload).digest()))
    return tuple(key)


def load_acquisition_index(snapshot, *, stop_event=None):
    cached = snapshot._authoring_indexes.get("acquisition")
    if cached is not None:
        return cached
    pairs = {name: optional_pair(snapshot, name) for name in ("multichangeinfo", "dropsetinfo", "itemuseinfo", "crafttoolinfo", "knowledgeinfo")}
    # Reading the pairs above records them as this view's inputs; only decoding is shared.
    content = _content_key(snapshot)
    shared = _SHARED.get(content)
    if shared is not None:
        # The pairs name this game's archive entries; only the decoded rows are shared.
        from dataclasses import replace
        result = replace(shared, pairs=MappingProxyType(pairs))
        snapshot._authoring_indexes["acquisition"] = result
        return result
    unsupported, decoded, read = {}, {}, {}
    for name, parser, encoder in (("multichangeinfo", parse_item_recipe, encode_item_recipe),
                                  ("dropsetinfo", parse_item_reward_set, encode_item_reward_set),
                                  ("itemuseinfo", parse_item_use_reward, encode_item_use_reward)):
        rows, errors = {}, {}
        from cdmw.services.new_item_tables import row_metadata
        for key, (raw, sk, kl) in row_metadata(snapshot, name, stop_event=stop_event).items():
            raise_if_cancelled(stop_event, "Acquisition index cancelled.")
            known = _ROWS.get((name, key))
            if known is not None and known[0] == (raw, sk, kl):
                read[name, key] = known
                (errors if isinstance(known[1], str) else rows)[key] = known[1]
                continue
            try:
                row = parser(raw, name=sk, key_layout=kl)
                # An unedited compact row is written back as the bytes it was read from, and checking
                # that by encoding it would decode it a second time (half of a first Build Plan).
                if row.key != key or (getattr(row, "compact_raw", b"") or encoder(row)) != raw:
                    raise RecordError("Static table round trip failed")
                rows[key] = row
            except (ValueError, UnicodeError) as exc:
                errors[key] = str(exc)
            read[name, key] = ((raw, sk, kl), rows[key] if key in rows else errors[key])
        decoded[name] = MappingProxyType(rows)
        unsupported[name] = MappingProxyType(errors)
    names = {}
    for name, width in (("crafttoolinfo", 2), ("knowledgeinfo", 4)):
        rows = {}
        from cdmw.services.new_item_tables import row_metadata
        for key, (raw, sk, kl) in row_metadata(snapshot, name, stop_event=stop_event, key_width=width).items():
            raise_if_cancelled(stop_event, "Acquisition index cancelled.")
            if kl == 'indexed':
                rows[key] = sk
                continue
            cursor = Cursor(raw)
            if kl == 'prefix':
                cursor.take(width)
            rows[key] = cursor.text()
        names[name] = MappingProxyType(rows)
    uses, rewards = decoded["itemuseinfo"], decoded["dropsetinfo"]
    from cdmw.services.new_item_tables import row_metadata, table_rows
    all_use_keys = frozenset(table_rows(snapshot,'itemuseinfo',stop_event=stop_event))
    consumers = []
    for item in snapshot.rows.values():
        raise_if_cancelled(stop_event, "Acquisition index cancelled.")
        known = _ROWS.get(("iteminfo", item.key))
        if known is None or known[0] != (item.raw, item.string_key, item.key_layout):
            try:
                keys = item_use_list(item)[1]
            except RecordError:
                keys = ()
            known = ((item.raw, item.string_key, item.key_layout), keys)
        read["iteminfo", item.key] = known
        keys = known[1]
        if any(key not in all_use_keys for key in keys):
            continue
        for position, key in enumerate(keys):
            use = uses.get(key)
            if use is not None and use.reward_key in rewards:
                consumers.append((item.key, position, key, use.reward_key))
    recipe_items = recipe_item_connections(decoded["multichangeinfo"], rewards,
        check=lambda: raise_if_cancelled(stop_event, "Acquisition index cancelled."))
    result = AcquisitionIndex(MappingProxyType(pairs), decoded["multichangeinfo"], rewards, uses,
                              all_use_keys, tuple(consumers), names["crafttoolinfo"], names["knowledgeinfo"],
                              MappingProxyType(unsupported), MappingProxyType(recipe_items))
    snapshot._authoring_indexes["acquisition"] = result
    while len(_SHARED) >= _SHARED_LIMIT:
        _SHARED.pop(next(iter(_SHARED)))
    _SHARED[content] = result
    _ROWS.clear()
    _ROWS.update(read)
    return result
