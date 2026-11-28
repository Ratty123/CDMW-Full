"""Remove embedded perk price contributions without changing shipped perks."""
from dataclasses import replace

from cdmw.core.iteminfo_row import clone_iteminfo_row, parse_iteminfo_row, rebuild_stat_block
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.new_item.allocation import allocate_item_key, localization_keys


def _item_key_layout(snapshot):
    pair = getattr(snapshot, "iteminfo", None)
    if pair is not None and getattr(pair, "header", None) is not None:
        return parse_pabgh_table(pair.header, payload=pair.payload).key_layout
    return next((getattr(r, "key_layout", None) for r in snapshot.rows.values() if getattr(r, "key_layout", None) is not None), None)


def own_zero_price_perks(row_bytes, snapshot, reserved_keys=(), *, allocate_key=None, key_layout=None):
    """Return the equipment row and its distinct owned perk copies (source, clone)."""
    kl = key_layout if key_layout is not None else _item_key_layout(snapshot)
    temp_key = int.from_bytes(row_bytes[:4], "little") if len(row_bytes) >= 4 else None
    temp_row = snapshot.rows.get(temp_key)
    row = parse_iteminfo_row(row_bytes, item_keys=set(snapshot.rows),
                             string_key=temp_row.string_key if temp_row is not None else "", key_layout=kl)
    used = set(snapshot.rows) | set(reserved_keys) | {row.key}
    copies, mapped = [], {}
    for key in row.socket_items:
        if key in mapped:
            continue
        perk = snapshot.rows[key]
        if not any(p.price for p in perk.price_list) and not any(p.price for level in perk.enchant_levels for p in level.buy_prices):
            mapped[key] = key
            continue
        if perk.stat_block_offset is None:
            raise ValueError(f"Cannot remove the price contribution of undecoded perk {perk.string_key}.")
        clone_key = allocate_item_key(used) if allocate_key is None else allocate_key(key, used)
        used.add(clone_key)
        name_key, desc_key = localization_keys(clone_key)
        clone_name = f"CDMW_Perk_{row.key}_{key}"
        raw = clone_iteminfo_row(perk, key=clone_key, string_key=clone_name,
                                 name_key=name_key, desc_key=desc_key if perk.desc_key else None)
        clone = parse_iteminfo_row(raw, item_keys=used, string_key=clone_name, key_layout=getattr(perk, "key_layout", kl))
        levels = tuple(replace(level, buy_prices=tuple(replace(p, price=0) for p in level.buy_prices)) for level in clone.enchant_levels)
        raw = rebuild_stat_block(clone, levels=levels, price_list=tuple(replace(p, price=0) for p in clone.price_list))
        clone = parse_iteminfo_row(raw, item_keys=used, string_key=clone_name, key_layout=getattr(perk, "key_layout", kl))
        copies.append((perk, clone))
        mapped[key] = clone_key
    sockets = tuple(mapped[key] for key in row.socket_items)
    return rebuild_stat_block(row, socket_items=sockets) if copies else row_bytes, tuple(copies)
