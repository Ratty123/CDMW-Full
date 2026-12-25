"""Immutable equipment search data prepared with the New Item snapshot."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Mapping

from cdmw.services.archive_workflow_service import archive_name_search_text_match, parse_archive_search_query
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.wearer_kinds import KIND_PLAYER, wearer_kind, wearer_kind_for_slot


TemplateOption = tuple[int, str, str, str]
USABLE_ITEMS_CATEGORY = -1

#: Where a row's sort values hold its in-game name.
_NAME_COLUMN = 1


@dataclass(frozen=True)
class TemplateSearchRow:
    option: TemplateOption
    name_fields: tuple[str, ...]
    all_fields: tuple[str, ...]
    sort_values: tuple[str, str, int, str, str]
    usable: bool = False
    #: Who wears it: `player` for humanoid equipment, else horse, pet, ship and so on.
    wearer_kind: str = "player"


@dataclass(frozen=True)
class TemplateSearchCatalogue:
    rows: tuple[TemplateSearchRow, ...]
    category_members: Mapping[int, frozenset[int]]

    def wearer_kind_counts(self) -> dict[str, int]:
        """How many equipment templates each wearer kind has, in `WEARER_KINDS` order."""

        from cdmw.domain.new_item.wearer_kinds import WEARER_KINDS

        counts = {kind.key: 0 for kind in WEARER_KINDS}
        for row in self.rows:
            if not row.usable:
                counts[row.wearer_kind] = counts.get(row.wearer_kind, 0) + 1
        return {key: value for key, value in counts.items() if value}


def build_template_search_catalogue(snapshot, *, stop_event=None) -> TemplateSearchCatalogue:
    """Copy just the search facts; background searches never access a live draft or widget."""

    display_names = snapshot.item_display_names()
    localized_names = snapshot.item_search_names()
    rows = []
    usable_keys = set()
    for key, row in snapshot.rows.items():
        raise_if_cancelled(stop_event)
        equip = snapshot.equip_type_name(row)
        usable = False
        if not equip:
            from cdmw.core.item_layout import item_use_prefix
            from cdmw.core.new_item_record import RecordError
            try:
                usable = not row.is_blocked and bool(item_use_prefix(row.raw, key_layout=getattr(row, "key_layout", None)))
            except RecordError:
                pass
            if not usable:
                continue
            usable_keys.add(int(key))
            equip = 'Usable item'
        key = int(key)
        internal_name = str(row.string_key or "")
        display_name = str(display_names.get(key, "") or "")
        names = tuple(dict.fromkeys(
            str(value).casefold()
            for value in (internal_name, display_name, *localized_names.get(key, ()))
            if value
        ))
        capability = "Unsupported" if row.stat_block_offset is None else "Stats" if row.enchant_levels else "Prices / sockets"
        kind = KIND_PLAYER if usable else wearer_kind_for_slot(equip)
        # The kind's label is searchable, so "ship" or "horse gear" finds the parts.
        kind_fields = () if kind == KIND_PLAYER else (wearer_kind(kind).label.casefold(),)
        rows.append(TemplateSearchRow(
            (key, internal_name, display_name, equip),
            names,
            (*names, equip.casefold(), str(key), *kind_fields),
            (internal_name.casefold(), display_name.casefold(), key, equip.casefold(), capability.casefold()),
            usable,
            kind,
        ))

    groups = {group.key: group for group in snapshot.item_groups}
    categories = {}
    categories[USABLE_ITEMS_CATEGORY] = frozenset(usable_keys)
    for group in snapshot.item_groups:
        if group.name != "ItemGroup_Category_Equipment" and not group.name.startswith("ItemGroup_SubCategory_Equip_"):
            continue
        members, visited, pending = set(), set(), [group.key]
        while pending:
            raise_if_cancelled(stop_event)
            key = pending.pop()
            if key in visited or key not in groups:
                continue
            visited.add(key)
            members.update(groups[key].members)
            pending.extend(groups[key].subgroups)
        categories[group.key] = frozenset(members)
    return TemplateSearchCatalogue(tuple(rows), MappingProxyType(categories))


def search_template_options(
    catalogue: TemplateSearchCatalogue,
    text: str = "",
    *,
    group_key: int | None = None,
    sort_column: int = -1,
    descending: bool = False,
    limit: int | None = 60,
    wearer_kinds: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    stop_event: threading.Event | None = None,
) -> list[TemplateOption]:
    """Preserve Archive Browser query semantics, exact-name ranking and complete-set sorting.

    `wearer_kinds` keeps only templates worn by those kinds (`player`, `horse`,
    `ship`, ...); None keeps every kind, as before. Usable items are worn by no one,
    so a chosen kind leaves them out; None (the "All" choice) keeps them.
    """

    raise_if_cancelled(stop_event)
    raw_needle = str(text or "").strip().casefold()
    query = parse_archive_search_query(text)
    members = catalogue.category_members.get(group_key, frozenset()) if group_key is not None else None
    kinds = frozenset(wearer_kinds) if wearer_kinds is not None else None

    @lru_cache(maxsize=8192)
    def field_matches(field, term):
        value = str(term.value or "").casefold()
        return bool(value and not term.glob and not term.phrase and value in field) or archive_name_search_text_match(field, term)

    def term_matches(term, row):
        fields = row.name_fields if term.field == "name" else row.all_fields if term.field == "any" else ()
        return any(field_matches(field, term) for field in fields if field)

    ranked = []
    for row in catalogue.rows:
        raise_if_cancelled(stop_event)
        key = row.option[0]
        if row.usable and group_key != USABLE_ITEMS_CATEGORY:
            continue
        if members is not None and key not in members:
            continue
        if kinds is not None and (row.usable or row.wearer_kind not in kinds):
            continue
        if not query.is_empty and not any(
            all(
                not term_matches(term, row) if term.negated else term_matches(term, row)
                for term in group
            )
            for group in query.groups
        ):
            continue
        rank = 0 if raw_needle and (raw_needle == str(key) or raw_needle in row.name_fields) else 1
        ranked.append((rank, row))

    raise_if_cancelled(stop_event)
    # Without a chosen column the list follows the in-game name, exact matches first.
    by_name = not 0 <= sort_column < 5
    column = _NAME_COLUMN if by_name else sort_column
    ranked.sort(key=lambda item: (item[1].sort_values[column], item[1].sort_values[0], item[1].option[0]), reverse=descending)
    if column == _NAME_COLUMN:
        # Items without an in-game name stay last in either direction.
        ranked.sort(key=lambda item: not item[1].sort_values[_NAME_COLUMN])
    if by_name:
        ranked.sort(key=lambda item: item[0])
    raise_if_cancelled(stop_event)
    return [row.option for _rank, row in (ranked if limit is None else ranked[:limit])]
