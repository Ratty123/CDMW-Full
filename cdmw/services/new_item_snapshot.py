"""The read-only view of the archives a new item is planned against.

`build_snapshot` reads the tables a new item touches once (ItemInfo, StringInfo,
the part-prefab table, StoreInfo, ItemGroupInfo, StatusInfo, EquipTypeInfo and the
English localisation table) and keeps them parsed, off the UI thread, so that
validation and planning are lookups rather than archive reads. `build_context`
projects that snapshot onto the domain's :class:`NewItemContext` for one template.

The snapshot never writes. It holds the archive entries by lower-case path and a
reader, which is also how the planner reaches the template's model files.
"""

from __future__ import annotations

import hashlib
import struct
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_resident_index import ResidentArchiveIndex
from cdmw.core.item_model_family import ItemModelFamily, ItemModelFamilyError, discover_item_model_family
from cdmw.core.itemgroupinfo_table import ItemGroupRow, groups_containing, parse_item_group_table
from cdmw.domain.new_item.allocation import DEFAULT_ITEM_KEY_RANGE
from cdmw.core.iteminfo_row import ItemInfoRow, ItemInfoRowError, parse_iteminfo_row, parse_status_names
from cdmw.core.item_sources import ItemDataSources, active_item_source, resolve_item_data_sources
from cdmw.core.multichangeinfo_table import MultiChangeRow, parse_multichange_table
from cdmw.core.new_item_record import RecordError
from cdmw.core.pathc_format import PATHC_RELATIVE_PATH, PathcError, PathcTable, parse_pathc
from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable, parse_paloc, select_paloc_entries
from cdmw.core.pappt_format import PartPrefabTable, parse_pappt
from cdmw.core.storeinfo_table import StoreInfoError, StoreRow, parse_store_table
from cdmw.core.stringinfo_table import parse_stringinfo, stringinfo_index
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.new_item.rules import NewItemContext, TemplateFacts, TemplateLevelFacts
from cdmw.models import ArchiveEntry
from cdmw.services.new_item_provenance import SourceTracker, StaleNewItemSource
from cdmw.services.new_item_template_search import TemplateSearchCatalogue, build_template_search_catalogue

TABLE_DIR = "gamedata/binary__/client/bin"
PALOC_DIR = "gamedata/stringtable/binary__"
PAPPT_PATH = "character/bin__/partprefabtable.pappt"
#: Where the shipped effect binaries live; a visual effect names one by stem.
EFFECT_DIR = "effect/binary__/releasebin/"
#: The shipped prefab whose EffectComponent is the structural donor for item effects.
EFFECT_DONOR_PREFAB = "character/bin__/prefab/1_pc/01_phm/weapon/10_thrownweapon/cd_phm_10_thrownspear_0001.prefab"
#: The effect the donor names, replaced by the item's own.
EFFECT_DONOR_PATH = "pafx_kliff_titan_lightning_spear_loop_001a.level.effect"
MODEL_ROOT = "character/model/"

ReadEntry = Callable[[ArchiveEntry], bytes]


#: Undecodable ItemInfo rows read before the snapshot refuses, to tell one bad row
#: (an outdated mod, a damaged file) from a layout the game patch changed.
_FAILURE_SAMPLE = 25


class NewItemSnapshotError(RuntimeError):
    """Raised when the archives do not hold what a new item needs."""


@dataclass(frozen=True, slots=True)
class TablePair:
    """A table payload and row directory, with the entries they came from."""

    payload_entry: ArchiveEntry
    header_entry: ArchiveEntry
    payload: bytes
    header: bytes

    @property
    def descriptor(self) -> Mapping[str, object]:
        import hashlib
        return {"layout": "current" if self.payload_entry.path.endswith(".staticinfobody") else "legacy",
                "payload_path": self.payload_entry.path, "header_path": self.header_entry.path,
                "source_archive": str(self.payload_entry.pamt_path),
                "payload_sha256": hashlib.sha256(self.payload).hexdigest(),
                "header_sha256": hashlib.sha256(self.header).hexdigest()}


@dataclass(slots=True)
class NewItemSnapshot:
    entries: Mapping[str, ArchiveEntry]
    read_entry: ReadEntry
    iteminfo: TablePair
    rows: Mapping[int, ItemInfoRow]
    keys_by_name: Mapping[str, int]
    stringinfo: TablePair
    stringinfo_texts: Mapping[int, str]
    pappt_entry: ArchiveEntry
    pappt: PartPrefabTable
    storeinfo: TablePair
    stores: Tuple[StoreRow, ...]
    itemgroupinfo: TablePair
    item_groups: Tuple[ItemGroupRow, ...]
    status_names: Mapping[int, str]
    equip_type_names: Mapping[int, str]
    #: The enhancement transition table; None when the archives have no multichangeinfo pair.
    multichange: Optional[TablePair]
    multichange_rows: Mapping[int, MultiChangeRow]
    #: language code -> the .paloc entry; only English is parsed up front.
    paloc_entries: Mapping[str, ArchiveEntry]
    english: LocalizationTable
    model_stems: FrozenSet[str]
    sources: Optional[ItemDataSources] = None
    metadata_pairs: Dict[str, Tuple[TablePair, ...]] = field(default_factory=dict, repr=False)
    row_sources: Dict[str, Mapping[int, TablePair]] = field(default_factory=dict, repr=False)
    dlc_paloc_entries: Mapping[str, Tuple[ArchiveEntry, ...]] = field(default_factory=dict, repr=False)
    #: Keep the base output separate from the combined base/DLC lookup.
    pappt_base: Optional[PartPrefabTable] = None
    provenance: Optional[SourceTracker] = field(default=None, repr=False)
    base_payloads: Mapping[str, bytes] = field(default_factory=dict, repr=False)
    base_manifest: Mapping[str, object] = field(default_factory=dict, repr=False)
    base_added_paths: FrozenSet[str] = frozenset()
    _authoring_indexes: Dict[str, object] = field(default_factory=dict, repr=False)
    #: The texture registry beside the archives (`meta/0.pathc`), or None when the
    #: package root has none; a new icon needs a row in it to draw.
    pathc: Optional[PathcTable] = None
    #: Each installed DLC's own registry (`dlc/dlc_NN/meta/0.pathc`), read only: it
    #: registers the DLC's textures, which a new icon may be shaped after.
    dlc_pathcs: Tuple[PathcTable, ...] = ()
    #: The DLC folder name of each table in `dlc_pathcs` (`dlc_01`), in the same order.
    dlc_pathc_names: Tuple[str, ...] = ()
    #: Stems of the shipped effect binaries (`effect/binary__/releasebin/<stem>.pae`),
    #: what a visual effect may name.
    effect_stems: FrozenSet[str] = frozenset()
    _status_ranges: Optional[Mapping[int, Tuple[int, int, int, int]]] = field(default=None, repr=False)
    _socket_users: Optional[Mapping[int, int]] = field(default=None, repr=False)
    _item_names: Optional[Mapping[int, str]] = field(default=None, repr=False)
    _item_display_names: Mapping[int, str] = field(default_factory=dict, repr=False)
    _item_localized_names: Mapping[int, Tuple[str, ...]] = field(default_factory=dict, repr=False)
    _template_search_catalogue: Optional[TemplateSearchCatalogue] = field(default=None, repr=False)
    #: template key -> the validation context built for it; see :func:`build_context`
    _contexts: Dict[int, NewItemContext] = field(default_factory=dict, repr=False)
    _families: Dict[int, ItemModelFamily] = field(default_factory=dict, repr=False)
    _payloads: Dict[str, bytes] = field(default_factory=dict, repr=False)
    _index_maps: Optional[Tuple[Mapping[str, Sequence[ArchiveEntry]], Mapping[str, Sequence[ArchiveEntry]]]] = field(default=None, repr=False)
    _effect_binary_paths: Optional[Tuple[str, ...]] = field(default=None, repr=False)
    #: extension -> entries, when the snapshot was built over an index that has one; see
    #: :meth:`entry_paths_with_extensions`
    _entries_by_extension: Optional[Mapping[str, Sequence[ArchiveEntry]]] = field(default=None, repr=False)
    #: Exact bytes parsed before an optional stock-baseline registry rebase.
    pathc_source_digest: str = ''
    _resident_catalogue: Optional[ResidentArchiveIndex] = field(default=None, repr=False, compare=False)

    # ------------------------------------------------------------------ lookups

    def source_files_changed(self) -> bool:
        """Check on a worker before planning, including after a manager or Steam repair."""
        return self.provenance is not None and self.provenance.files_changed()

    def discovery_view(self) -> NewItemSnapshot:
        """Read discovery inputs with their own revisions, outside an author's plan."""
        reader = self.read_entry
        if self.provenance is not None and getattr(reader, "__self__", None) is self.provenance:
            reader = self.provenance.reader
        tracker = self.provenance.fork(reader) if self.provenance is not None else SourceTracker(reader)
        return replace(self, read_entry=tracker.read, provenance=tracker, _payloads={},
                       _authoring_indexes={}, _contexts={}, _families={}, metadata_pairs={}, row_sources={})

    def entry(self, path: str) -> ArchiveEntry:
        key = str(path or "").replace("\\", "/").strip("/").lower()
        entry = self.entries.get(key)
        if entry is None:
            raise NewItemSnapshotError(f"the archives have no entry {path}")
        return entry

    @property
    def socket_item_keys(self) -> FrozenSet[int]:
        """Item keys some shipped row embeds as a socket item (the Abyss Gear "perks")."""

        return frozenset(item for row in self.rows.values() for item in row.socket_items)

    @property
    def perk_item_keys(self) -> FrozenSet[int]:
        """The embedded socket items plus every row of the same category: the whole
        gem catalogue (190 Abyss Gear items of category 2501 in the shipped table), not only
        the ones some item happens to carry."""

        embedded = self.socket_item_keys
        categories = {self.rows[key].category_info for key in embedded if key in self.rows and self.rows[key].category_info is not None}
        return embedded | frozenset(key for key, row in self.rows.items() if row.category_info in categories)

    def has_entry(self, path: str) -> bool:
        return str(path or "").replace("\\", "/").strip("/").lower() in self.entries

    def entry_paths_with_extensions(self, extensions: Iterable[str]) -> Tuple[str, ...]:
        """The normalized paths of every entry whose extension is one of `extensions`.

        Over the resident catalogue, `entries` is a view of the mapped index, and walking
        its keys decodes every path in the game: about two million, 27 s a pass on
        2026-10-26. Its extension groups hold the same paths for one extension, and the
        `.pac`, `.pab` and `.xml` groups together list in a twentieth of a second.
        """

        wanted = tuple(dict.fromkeys(str(value).lower() for value in extensions))
        by_extension = self._entries_by_extension
        if not by_extension:
            return tuple(path for path in self.entries if path.endswith(wanted))
        sources = self.sources
        return tuple(dict.fromkeys(
            str(entry.path).replace("\\", "/").strip("/").lower()
            for extension in wanted
            for entry in by_extension.get(extension, ())
            if sources is None or sources.accepts(entry)
        ))

    def archive_index_maps(self) -> Tuple[Mapping[str, Sequence[ArchiveEntry]], Mapping[str, Sequence[ArchiveEntry]]]:
        """The whole listing the way the archive workflows index it: by normalized path
        and by basename, each to the entries that answer. The texture resolver walks these
        (a weapon's textures sit under `character/texture/`, not beside its mesh), so
        they cover every entry. A snapshot opened from Archive Browser retains its
        published indexes. Direct/headless callers group the names once on first use and
        look each entry up only when it is asked for: a request's private view
        (`_snapshot_view`) copies an entry on lookup, and building the maps from every
        entry copied all two million of them, 9.4 s per independent-package request on
        2026-10-26. A race between two fallback builders only builds them twice."""

        cached = self._index_maps
        if cached is not None:
            return cached
        entries = self.entries
        paths_by_name: Dict[str, List[str]] = {}
        for key in entries:
            paths_by_name.setdefault(key.rsplit("/", 1)[-1], []).append(key)
        maps = (_PathGroups(entries), _BasenameGroups(entries, paths_by_name))
        self._index_maps = maps
        return maps

    def payload(self, path: str) -> bytes:
        """The bytes of an archive entry, read once and kept.

        A read that fails is checked against the archive as it is now: another program
        rewriting the game's archives -- a mod manager mounting or unmounting, a game
        update -- moves every payload, and the entries this snapshot was built from then
        point at the wrong bytes. What comes back is not the file, so decompression or
        decryption refuses it, and the crypto message that surfaces says nothing about the
        cause. When the archive's own index disagrees with what this snapshot holds, that
        is the cause, and the answer is to read the archives again.
        """

        key = str(path or "").replace("\\", "/").strip("/").lower()
        cached = self._payloads.get(key)
        if cached is None:
            entry = self.entry(path)
            try:
                cached = bytes(self.read_entry(entry))
            except Exception as exc:  # noqa: BLE001 - re-raised either way, with the cause when there is one
                moved = _entry_moved_on_disk(entry)
                if moved:
                    raise NewItemSnapshotError(
                        f"{entry.path} is not where the workbench last saw it ({moved}). The game's archives have been "
                        "rewritten since they were read -- a mod manager mounting or unmounting them will do that -- so "
                        "read the archives again before building."
                    ) from exc
                raise
            self._payloads[key] = cached
        return cached

    def payload_or_none(self, path: str) -> Optional[bytes]:
        return self.payload(path) if self.has_entry(path) else None

    def row(self, item_key: int) -> ItemInfoRow:
        row = self.rows.get(int(item_key))
        if row is None:
            raise NewItemSnapshotError(f"item {item_key} is not in ItemInfo")
        return row

    def store(self, name: str) -> StoreRow:
        for row in self.stores:
            if row.name == name:
                return row
        raise NewItemSnapshotError(f"there is no store named {name}")

    def family(self, item_key: int) -> ItemModelFamily:
        """The template's model family, resolved once per snapshot."""

        key = int(item_key)
        cached = self._families.get(key)
        if cached is None:
            try:
                cached = discover_item_model_family(
                    self.row(key), stringinfo=self.stringinfo_texts, pappt=self.pappt,
                    read_entry=self.payload_or_none, path_exists=self.has_entry)
            except ItemModelFamilyError as original:
                row = self.row(key)
                from cdmw.core.item_layout import read_item_layout, counted_integers
                from cdmw.core.item_model_family import find_icon_string
                from cdmw.core.new_item_record import RecordError
                try:
                    uses = counted_integers(read_item_layout(row.raw), '_itemUseInfoList')
                except RecordError:
                    raise original
                if self.equip_type_name(row) or not uses:
                    raise original
                icon_hash, icon_string = find_icon_string(row, self.stringinfo_texts)
                cached = ItemModelFamily(key, '', '', (), (), icon_string, icon_hash,
                    ('Inventory-use template; no equipment model is required.',))
            self._families[key] = cached
        return cached

    def dlc_only_owned_parts(self, item_key: int) -> Tuple[str, ...]:
        """The template's own part stems that only a DLC part-prefab table holds.

        A new item's row is written to the base ItemInfo, and in game (2026-11-01) a
        base row naming a part only `partprefabtable_dlc_01.pappt` holds drew no model:
        the copy of Dommsday plate armour showed nothing while the copy with parts of its
        own in the base table rendered. Such a template's item therefore copies them.
        """

        base = self.pappt_base
        if base is None or base is self.pappt:
            return ()
        try:
            family = self.family(item_key)
        except ItemModelFamilyError:
            return ()
        held, combined = base.index(), self.pappt.index()
        return tuple(part.stem for part in family.owned_parts if part.stem in combined and part.stem not in held)

    def paloc_table(self, language: str) -> LocalizationTable:
        if language == "eng":
            return self.english
        entry = self.paloc_entries.get(language)
        if entry is None:
            raise NewItemSnapshotError(f"there is no localisation table for {language}")
        table = parse_paloc(self.payload(entry.path), name=entry.path)
        if self.dlc_paloc_entries.get(language):
            merged = dict(table.index())
            for extra in self.dlc_paloc_entries[language]:
                merged.update(parse_paloc(self.payload(extra.path),name=extra.path).index())
            table = replace(table,entries=tuple(merged.values()))
        return table

    @property
    def languages(self) -> Tuple[str, ...]:
        return tuple(sorted(self.paloc_entries))

    def equip_type_name(self, row: ItemInfoRow) -> str:
        return self.equip_type_names.get(int(row.equip_type_key or 0), "") if row.equip_type_key else ""

    def socket_item_users(self) -> Mapping[int, int]:
        """`{gem item key: how many shipped rows carry it in their socket list}`.

        Two thirds of the gem catalogue is carried by nothing the game ships, and those
        are the ones with no evidence that an equipment row may hold them at all.
        """

        if self._socket_users is None:
            users: Dict[int, int] = {}
            for key, row in self.rows.items():
                if int(key) in DEFAULT_ITEM_KEY_RANGE:
                    continue
                for item in row.socket_items:
                    users[int(item)] = users.get(int(item), 0) + 1
            self._socket_users = users
        return self._socket_users

    def item_names(self) -> Mapping[int, str]:
        """`{item key: internal name}`, the inverse of `keys_by_name`, built once.

        The studio's stat grid names price columns by the money item; it asked for this
        map on every grid build, and it builds the grid on every validation.
        """

        if self._item_names is None:
            self._item_names = {int(key): row.string_key for key, row in self.rows.items()}
        return self._item_names

    def item_display_names(self) -> Mapping[int, str]:
        """`{item key: English item name}` for rows whose localisation exists."""

        return self._item_display_names

    def item_search_names(self) -> Mapping[int, Tuple[str, ...]]:
        """All shipped translations, prepared on the snapshot worker."""
        return self._item_localized_names

    def template_search_catalogue(self) -> TemplateSearchCatalogue:
        """The immutable equipment search facts; normal snapshots prepare these before publication."""
        if self._template_search_catalogue is None:
            self._template_search_catalogue = build_template_search_catalogue(self)
        return self._template_search_catalogue

    def status_value_ranges(self) -> Mapping[int, Tuple[int, int, int, int]]:
        """`{status key: (entries, low, median, high)}` over shipped equipment rows.

        What the game's own ladders carry for a stat is the only measure of a sane value
        for it: `AttackSpeedRate` runs 30,000,000 to 90,000,000 across the five shipped
        rows that carry it, so a 1,000 written into that column is three orders of
        magnitude out. Rows in the studio's own key range are left out, since an item the
        studio wrote is not evidence of what the game ships. The whole corpus measures in
        about a fiftieth of a second and the answer is kept.
        """

        if self._status_ranges is None:
            values: Dict[int, List[int]] = {}
            for key, row in self.rows.items():
                if int(key) in DEFAULT_ITEM_KEY_RANGE or not self.equip_type_name(row):
                    continue
                for level in row.enchant_levels:
                    for stat in level.stats:
                        values.setdefault(int(stat.status_key), []).append(int(stat.value))
            ranges: Dict[int, Tuple[int, int, int, int]] = {}
            for key, numbers in values.items():
                if not numbers:
                    continue
                ordered = sorted(numbers)
                middle = len(ordered) // 2
                if len(ordered) % 2:
                    median_value = ordered[middle]
                else:
                    pair_sum = ordered[middle - 1] + ordered[middle]
                    median_value = pair_sum // 2 if pair_sum >= 0 else -((-pair_sum) // 2)
                ranges[key] = (len(ordered), ordered[0], median_value, ordered[-1])
            self._status_ranges = ranges
        return self._status_ranges


class _PathGroups(Mapping[str, Sequence[ArchiveEntry]]):
    """`{path: (entry,)}` over a snapshot's entries, answered on lookup."""

    __slots__ = ("_entries",)

    def __init__(self, entries: Mapping[str, ArchiveEntry]):
        self._entries = entries

    def __getitem__(self, key: str) -> Tuple[ArchiveEntry, ...]:
        return (self._entries[key],)

    def __contains__(self, key: object) -> bool:
        return key in self._entries

    def __iter__(self):
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)


class _BasenameGroups(Mapping[str, Sequence[ArchiveEntry]]):
    """`{basename: entries}` from the grouped names; each entry is looked up on use."""

    __slots__ = ("_entries", "_paths")

    def __init__(self, entries: Mapping[str, ArchiveEntry], paths_by_name: Mapping[str, Sequence[str]]):
        self._entries, self._paths = entries, paths_by_name

    def __getitem__(self, name: str) -> Tuple[ArchiveEntry, ...]:
        return tuple(self._entries[path] for path in self._paths[name])

    def __contains__(self, name: object) -> bool:
        return name in self._paths

    def __iter__(self):
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)


def _entry_moved_on_disk(entry: ArchiveEntry) -> str:
    """How the archive's index now describes `entry`, when that differs from the entry
    itself; an empty string when it agrees or cannot be read."""

    try:
        from cdmw.core.archive_format import parse_archive_pamt

        wanted = str(entry.path).replace("\\", "/").strip("/").lower()
        for candidate in parse_archive_pamt(Path(entry.pamt_path)):
            if str(candidate.path).replace("\\", "/").strip("/").lower() != wanted:
                continue
            if int(candidate.offset) == int(entry.offset) and int(candidate.comp_size) == int(entry.comp_size):
                return ""
            return (
                f"the archive now holds it at offset {int(candidate.offset):,} over {int(candidate.comp_size):,} bytes, "
                f"the workbench read it at {int(entry.offset):,} over {int(entry.comp_size):,}"
            )
        return "the archive no longer lists it at all"
    except Exception:  # noqa: BLE001 - the original error is the one that matters
        return ""


# --------------------------------------------------------------------------- building


def _default_reader(entry: ArchiveEntry) -> bytes:
    return read_archive_entry_data(entry)[0]


def _table_pair(entries: Mapping[str, ArchiveEntry], read: ReadEntry, stem: str, *, sources: Optional[ItemDataSources] = None) -> TablePair:
    selected = sources or resolve_item_data_sources(entries.values(), read_entry=read)
    pair = selected.tables.get(stem)
    if pair is None:
        raise NewItemSnapshotError(f"the archives have no complete {stem} table pair for the selected item-data layout")
    payload_entry, header_entry = pair
    return TablePair(payload_entry, header_entry, bytes(read(payload_entry)), bytes(read(header_entry)))


def _parse_names_by_key(pair: TablePair) -> Mapping[int, str]:
    """4-byte-key tables that put `u32 len` at +4 and the name at +8 (EquipTypeInfo)."""

    table = parse_pabgh_table(pair.header, payload=pair.payload)
    names: Dict[int, str] = {}
    for row, start, end in table.row_spans(len(pair.payload)):
        if table.key_layout == 'indexed':
            names[row.row_id] = row.string_key
            continue
        if table.key_layout == 'named':
            from cdmw.core.new_item_record import named_prefix
            names[row.row_id] = named_prefix(pair.payload[start:end], table.key_width, key=row.row_id)[1]
            continue
        if end - start < 8:
            continue
        length = struct.unpack_from("<I", pair.payload, start + 4)[0]
        raw = pair.payload[start + 8:start + 8 + length].split(b"\x00", 1)[0]
        names[row.row_id] = raw.decode("utf-8", "replace")
    return names


def _entries_by_path(
    entries: Iterable[ArchiveEntry],
    published: Optional[Mapping[str, Sequence[ArchiveEntry]]],
    sources: Optional[ItemDataSources] = None,
) -> Dict[str, ArchiveEntry]:
    if sources is not None:
        if published:
            return {str(path): entry for path, candidates in published.items()
                    if (entry := active_item_source(candidates, sources)) is not None}
        from cdmw.domain.archives.filters import archive_entry_load_priority

        indexed: Dict[str, ArchiveEntry] = {}
        for entry in entries:
            if not sources.accepts(entry):
                continue
            path = str(entry.path).replace("\\", "/").strip("/").lower()
            previous = indexed.get(path)
            if previous is None or archive_entry_load_priority(entry) > archive_entry_load_priority(previous):
                indexed[path] = entry
        return indexed
    if published:
        # Archive Browser already paid to normalize and group the complete listing.
        # Retain the first mounted answer, matching the original setdefault behavior.
        return {
            str(path): candidates[0]
            for path, candidates in published.items()
            if candidates
        }
    indexed: Dict[str, ArchiveEntry] = {}
    for entry in entries:
        indexed.setdefault(str(entry.path).replace("\\", "/").strip("/").lower(), entry)
    return indexed


def _log_progress(callback: Optional[Callable[[str], None]], message: str) -> None:
    if callback is not None:
        callback(message)



def _localized_item_names(rows, paloc_entries, english, read, stop_event, dlc_palocs=None):
    english_by_key = english.index()
    item_display_names: Dict[int, str] = {}
    for key, row in rows.items():
        entry = english_by_key.get(row.name_key) if row.name_key else None
        display_name = str(getattr(entry, "text", "") or "").strip()
        if display_name:
            item_display_names[int(key)] = display_name
    del english_by_key
    names_by_key: Dict[str, List[str]] = {}
    wanted_keys = frozenset(row.name_key for row in rows.values() if row.name_key)
    for language, entry in paloc_entries.items():
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        localized_entries = (
            english.entries if language == "eng"
            else select_paloc_entries(bytes(read(entry)), wanted_keys, name=entry.path)
        )
        if language != 'eng':
            for extra in (dlc_palocs or {}).get(language,()):
                localized_entries = (*localized_entries,*select_paloc_entries(bytes(read(extra)),wanted_keys,name=extra.path))
        for localized in localized_entries:
            if localized.key in wanted_keys and localized.text.strip():
                names = names_by_key.setdefault(localized.key, [])
                if localized.text.strip() not in names:
                    names.append(localized.text.strip())
    item_localized_names = {key: tuple(names_by_key.get(row.name_key, ())) for key, row in rows.items()}

    return item_display_names, item_localized_names

def _known_item(rows, entry, raw, key_layout):
    """The row read before from the same bytes, or None. The older layouts read a row by all item keys."""
    prior = rows.get(entry.row_id) if key_layout == "indexed" else None
    if prior is not None and prior.key_layout == key_layout and prior.string_key == entry.string_key and prior.raw == raw:
        return prior
    return None


def build_snapshot(
    entries: Iterable[ArchiveEntry],
    *,
    read_entry: Optional[ReadEntry] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    entries_by_extension: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
    resident_catalogue: ResidentArchiveIndex | None = None,
    known: NewItemSnapshot | None = None,
) -> NewItemSnapshot:
    """Read and parse every table a new item touches. Seconds of work; run it off the UI thread.

    `known` is a snapshot of nearly the same tables: a mod base repeats the game's rows except
    its own few, so rows with the same bytes are taken from it instead of being decoded again.
    """

    known_items = known.rows if known is not None else {}
    known_stores = {row.key: row for row in known.stores} if known is not None else {}
    known_changes = known.multichange_rows if known is not None else {}
    use_disk_cache = resident_catalogue is not None and (read_entry is None or read_entry is _default_reader)
    provenance = SourceTracker(read_entry or _default_reader)
    read = provenance.read
    catalogue_digest = ""
    verified_indexes: Tuple[Tuple[Path, str], ...] = ()
    if resident_catalogue is None:
        entries = provenance.bind_catalogue(entries, stop_event=stop_event)
    else:
        try:
            from cdmw.services.archive_verification_process import verify_resident_catalogue

            catalogue_digest, verified_indexes = verify_resident_catalogue(
                resident_catalogue, provenance, stop_event=stop_event, on_log=on_log
            )
        except ValueError as exc:
            raise StaleNewItemSource(str(exc)) from exc
        if use_disk_cache:
            from cdmw.services.new_item_snapshot_cache import load_snapshot_cache

            cached = load_snapshot_cache(
                resident_catalogue,
                provenance,
                catalogue_digest=catalogue_digest,
                verified_indexes=verified_indexes,
                stop_event=stop_event,
                on_log=on_log,
            )
            if cached is not None:
                _log_progress(on_log, "Reusing the parsed item tables from the current archive catalogue.")
                _log_progress(
                    on_log,
                    f"Snapshot ready: {len(cached.rows):,} items, {len(cached.stores):,} stores, "
                    f"{len(cached.item_groups):,} item groups, {len(cached.paloc_entries)} languages.",
                )
                return cached
        entries = resident_catalogue
    try:
        sources = resolve_item_data_sources(
            resident_catalogue.item_metadata(stop_event=stop_event) if resident_catalogue is not None else entries,
            pamt_paths=(path for path in resident_catalogue.source_paths if path.suffix.lower() == ".pamt")
            if resident_catalogue is not None else (),
            read_entry=read,
        )
    except ValueError as exc:
        raise NewItemSnapshotError(str(exc)) from exc
    by_path = (resident_catalogue.selected_paths(sources) if resident_catalogue is not None
               else _entries_by_path(entries, entries_by_normalized_path, sources))
    if resident_catalogue is not None:
        entries_by_normalized_path, entries_by_basename = resident_catalogue.index_maps(sources)
        entries_by_extension = resident_catalogue.by_extension
    if not by_path:
        raise NewItemSnapshotError("no archive entries were given")
    for entry in sources.tables.get("iteminfo", ())[:1]:
        root = Path(entry.pamt_path).parent.parent
        for relative in ("meta/0.papgt", "meta/0.paver", "meta/0.pathc"):
            provenance.pin_file(root / relative)

    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    _log_progress(on_log, "Reading ItemInfo...")
    iteminfo = _table_pair(by_path, read, "iteminfo", sources=sources)
    table = parse_pabgh_table(iteminfo.header, payload=iteminfo.payload)
    spans = table.row_spans(len(iteminfo.payload))
    keys = {row.row_id for row, _s, _e in spans}
    rows: Dict[int, ItemInfoRow] = {}
    first_failure = None
    failed = 0
    for row, start, end in spans:
        # Per row: a paused preload (a Browse load, a click) parks here, not
        # after the table, which is seconds of Python.
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        if (prior := _known_item(known_items, row, iteminfo.payload[start:end], table.key_layout)) is not None:
            rows[row.row_id] = prior
            continue
        try:
            parsed = parse_iteminfo_row(
                iteminfo.payload[start:end],
                item_keys=keys,
                string_key=row.string_key,
                key_layout=table.key_layout,
            )
            if parsed.key != row.row_id or row.row_id in rows:
                raise ItemInfoRowError('ItemInfo has an inconsistent or duplicate row identity.')
            rows[row.row_id] = parsed
        except (ItemInfoRowError, RecordError, struct.error, UnicodeError) as exc:
            failed += 1
            if first_failure is None:
                first_failure = (row, start, end, exc)
            # Every key stays reserved by the table a new item is added to, so a
            # skipped row would let a new item reuse its key. Read a few more rows
            # only to say whether the whole layout changed, then refuse.
            if failed >= _FAILURE_SAMPLE:
                break
    if first_failure is not None:
        row, start, end, exc = first_failure
        scanned = len(rows) + failed
        scope = (f"None of the first {scanned} rows decode with the ItemInfo layouts this version of the app "
                 "knows, so the installed game's ItemInfo format is newer than this version supports.\n"
                 if not rows else f"{failed} of the first {scanned} rows did not decode.\n")
        raise NewItemSnapshotError(
            f"ItemInfo row {row.row_id} did not decode: {exc}\n{scope}"
            f"Source: {iteminfo.payload_entry.path} ({iteminfo.payload_entry.pamt_path}); "
            f"row offset 0x{start:X}, length {end - start} bytes."
        ) from exc
    keys_by_name = {row.string_key: key for key, row in rows.items()}

    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    _log_progress(on_log, "Reading StringInfo and the part-prefab table...")
    stringinfo = _table_pair(by_path, read, "stringinfo", sources=sources)
    texts = stringinfo_index(parse_stringinfo(stringinfo.payload, stringinfo.header, name="stringinfo",
                                              stop_event=stop_event))
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    pappt_entry = by_path.get(PAPPT_PATH)
    if pappt_entry is None:
        raise NewItemSnapshotError(f"the archives have no {PAPPT_PATH}")
    pappt = parse_pappt(bytes(read(pappt_entry)), name=PAPPT_PATH)
    pappt_base = pappt
    parts, heads = pappt.index(), {record.stem: record for record in pappt.head_records}
    # Over the resident catalogue `by_path` is a view of the mapped index, and walking its
    # keys decodes every path in the game (2.1 million, 28 s on 2026-11-10). The `.pappt`
    # extension group names the same candidates directly; `by_path` still decides which
    # of them the selected item-data sources accept.
    pappt_candidates = (
        (str(entry.path).replace("\\", "/").strip("/").lower() for entry in entries_by_extension.get(".pappt", ()))
        if entries_by_extension else by_path
    )
    for path in sorted({path for path in pappt_candidates
                        if path.startswith('character/bin__/partprefabtable_dlc_') and path.endswith('.pappt')
                        and by_path.get(path) is not None}):
        raise_if_cancelled(stop_event)
        layer = parse_pappt(bytes(read(by_path[path])), name=path)
        parts = {**parts, **layer.index()}
        heads.update({record.stem: record for record in layer.head_records})
    pappt = replace(pappt, records=tuple(parts.values()), head_records=tuple(heads.values()))

    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    _log_progress(on_log, "Reading StoreInfo, ItemGroupInfo, StatusInfo and EquipTypeInfo...")
    storeinfo = _table_pair(by_path, read, "storeinfo", sources=sources)
    try:
        stores = parse_store_table(storeinfo.payload, storeinfo.header,
                                   layout="current" if sources.static_layout else "legacy", stop_event=stop_event,
                                   known=known_stores)
    except StoreInfoError as exc:
        raise NewItemSnapshotError(f"StoreInfo did not decode: {exc}") from exc
    itemgroupinfo = _table_pair(by_path, read, "itemgroupinfo", sources=sources)
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    item_groups = parse_item_group_table(itemgroupinfo.payload, itemgroupinfo.header)
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    statusinfo = _table_pair(by_path, read, "statusinfo", sources=sources)
    status_names = parse_status_names(statusinfo.payload, statusinfo.header)
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    equiptypeinfo = _table_pair(by_path, read, "equiptypeinfo", sources=sources)
    equip_type_names = _parse_names_by_key(equiptypeinfo)
    multichange: Optional[TablePair] = None
    multichange_rows: Dict[int, MultiChangeRow] = {}
    if "multichangeinfo" in sources.tables:
        multichange = _table_pair(by_path, read, "multichangeinfo", sources=sources)
        multichange_rows = {row.key: row for row in parse_multichange_table(
            multichange.payload, multichange.header, stop_event=stop_event, known=known_changes)}

    metadata_pairs, row_sources = {}, {}
    primary = {'iteminfo':iteminfo,'stringinfo':stringinfo,'storeinfo':storeinfo,'itemgroupinfo':itemgroupinfo,
               'statusinfo':statusinfo,'equiptypeinfo':equiptypeinfo,'multichangeinfo':multichange}
    for name, base_pair in primary.items():
        pairs = ([base_pair] if base_pair is not None else []) + [
            _table_pair(by_path,read,stem,sources=sources) for stem in sorted(sources.tables) if stem.startswith(name+'.')]
        metadata_pairs[name] = tuple(pairs)
        origins = {}
        identities = {}
        for pair in pairs:
            directory = parse_pabgh_table(pair.header,payload=pair.payload)
            seen = set()
            for entry,_start,_end in directory.row_spans(len(pair.payload)):
                raise_if_cancelled(stop_event)
                if entry.row_id in seen:
                    raise NewItemSnapshotError(f'{name} has duplicate row {entry.row_id}.')
                seen.add(entry.row_id)
                if directory.key_layout in ('named', 'indexed'):
                    if directory.key_layout == 'indexed':
                        identity = entry.string_key
                    else:
                        from cdmw.core.new_item_record import named_prefix
                        identity = named_prefix(pair.payload[_start:_end],directory.key_width,key=entry.row_id)[1]
                    if entry.row_id in identities and identities[entry.row_id] != identity:
                        raise NewItemSnapshotError(f'{name} has conflicting base/DLC identities for key {entry.row_id}.')
                    identities[entry.row_id] = identity
                origins[entry.row_id] = pair
            if pair is base_pair:
                continue
            if name == 'iteminfo':
                for entry,start,end in directory.row_spans(len(pair.payload)):
                    raise_if_cancelled(stop_event)
                    prior = _known_item(known_items, entry, pair.payload[start:end], directory.key_layout)
                    if prior is not None:
                        rows[entry.row_id] = prior
                        continue
                    try:
                        parsed = parse_iteminfo_row(
                            pair.payload[start:end],
                            structured=True,
                            string_key=entry.string_key,
                            key_layout=directory.key_layout,
                        )
                    except (ItemInfoRowError, RecordError, struct.error, UnicodeError) as exc:
                        raise NewItemSnapshotError(
                            f"ItemInfo row {entry.row_id} did not decode: {exc}\n"
                            f"Source: {pair.payload_entry.path} ({pair.payload_entry.pamt_path}); "
                            f"row offset 0x{start:X}, length {end - start} bytes."
                        ) from exc
                    if parsed.key != entry.row_id:
                        raise NewItemSnapshotError('DLC ItemInfo identity differs from its directory.')
                    rows[entry.row_id] = parsed
            elif name == 'stringinfo':
                texts = {**texts, **stringinfo_index(parse_stringinfo(pair.payload,pair.header,stop_event=stop_event))}
            elif name == 'storeinfo':
                merged = {row.key:row for row in stores}
                merged.update({row.key:row for row in parse_store_table(
                    pair.payload,pair.header,layout='current' if sources.static_layout else 'legacy',stop_event=stop_event,known=known_stores)})
                stores = tuple(merged.values())
            elif name == 'itemgroupinfo':
                merged = {row.key:row for row in item_groups}
                merged.update({row.key:row for row in parse_item_group_table(pair.payload,pair.header)})
                item_groups = tuple(merged.values())
            elif name == 'statusinfo':
                status_names = {**status_names, **parse_status_names(pair.payload,pair.header)}
            elif name == 'equiptypeinfo':
                equip_type_names = {**equip_type_names, **_parse_names_by_key(pair)}
            elif name == 'multichangeinfo':
                multichange_rows.update({row.key:row for row in parse_multichange_table(
                    pair.payload,pair.header,stop_event=stop_event,known=known_changes)})
        row_sources[name] = origins
    keys_by_name = {row.string_key:key for key,row in rows.items()}

    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    _log_progress(on_log, "Reading the English localisation table...")
    paloc_entries = dict(sources.localizations)
    english_entry = paloc_entries.get("eng")
    if english_entry is None:
        raise NewItemSnapshotError("the archives have no English localisation table")
    english = parse_paloc(bytes(read(english_entry)), name=english_entry.path)
    dlc_palocs = {}
    candidates = entries_by_extension.get('.paloc',()) if entries_by_extension else (entry for path,entry in by_path.items() if path.endswith('.paloc'))
    for entry in candidates:
        path = entry.path.replace('\\','/').lower()
        if sources.accepts(entry) and path.startswith(PALOC_DIR+'/'):
            parts = path[len(PALOC_DIR)+1:].split('/')
            if len(parts)==2 and parts[1].startswith('item.dlc_') and parts[1].endswith('.paloc'):
                chosen = by_path.get(path)
                if chosen is not None and chosen == entry:
                    dlc_palocs.setdefault(parts[0],[]).append(entry)
    dlc_palocs = {language:tuple(sorted(values,key=lambda entry:entry.path)) for language,values in dlc_palocs.items()}
    if dlc_palocs.get('eng'):
        merged = dict(english.index())
        for extra in dlc_palocs['eng']:
            merged.update(parse_paloc(bytes(read(extra)),name=extra.path).index())
        english = replace(english,entries=tuple(merged.values()))
    item_display_names, item_localized_names = _localized_item_names(rows, paloc_entries, english, read, stop_event,dlc_palocs)

    model_candidates = entries_by_extension.get(".pac", ()) if entries_by_extension else (
        entry for path, entry in by_path.items() if path.startswith(MODEL_ROOT) and path.endswith(".pac")
    )
    model_paths = (
        str(entry.path).replace("\\", "/").strip("/").lower()
        for entry in model_candidates
        if sources.accepts(entry)
    )
    model_stems = frozenset(
        path[len(MODEL_ROOT):].rsplit("/", 1)[-1][:-4]
        for path in model_paths
        if path.startswith(MODEL_ROOT) and path.endswith(".pac")
    )
    from cdmw.services.effect_catalogue_dependencies import EFFECT_BINARY_EXTENSIONS

    if entries_by_extension:
        effect_candidates = (
            entry for extension in EFFECT_BINARY_EXTENSIONS
            for entry in entries_by_extension.get(extension, ())
        )
        candidate_paths = (
            str(entry.path).replace("\\", "/").strip("/").lower()
            for entry in effect_candidates if sources.accepts(entry)
        )
    else:
        candidate_paths = iter(by_path)
    effect_paths = set()
    for path in candidate_paths:
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        if path.startswith("effect/binary__/") and path.endswith(EFFECT_BINARY_EXTENSIONS):
            effect_paths.add(path)
    effect_stems = frozenset(
        path[len(EFFECT_DIR):-4]
        for path in effect_paths
        if path.startswith(EFFECT_DIR) and path.endswith(".pae") and "/" not in path[len(EFFECT_DIR):]
    )
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    pathc: Optional[PathcTable] = None
    pathc_source_digest = ''
    pathc_path = Path(iteminfo.payload_entry.pamt_path).parent.parent / PATHC_RELATIVE_PATH
    if pathc_path.is_file():
        _log_progress(on_log, "Reading the texture registry (meta/0.pathc)...")
        try:
            pathc_bytes = pathc_path.read_bytes()
            pathc = parse_pathc(pathc_bytes)
            pathc_source_digest = hashlib.sha256(pathc_bytes).hexdigest()
        except PathcError as exc:
            _log_progress(on_log, f"The texture registry did not decode; new icons will not be registered: {exc}")
    dlc_pathcs, dlc_pathc_names = [], []
    dlc_folder = pathc_path.parent.parent / "dlc"
    for dlc_pathc_path in sorted(dlc_folder.glob("dlc_*/meta/0.pathc")) if dlc_folder.is_dir() else ():
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        provenance.pin_file(dlc_pathc_path)
        try:
            dlc_pathcs.append(parse_pathc(dlc_pathc_path.read_bytes()))
            dlc_pathc_names.append(dlc_pathc_path.parent.parent.name.casefold())
        except PathcError:
            pass  # An icon shaped after one of its textures is then refused as unregistered.
    snapshot = NewItemSnapshot(
        entries=by_path,
        read_entry=read,
        iteminfo=iteminfo,
        rows=rows,
        keys_by_name=keys_by_name,
        stringinfo=stringinfo,
        stringinfo_texts=texts,
        pappt_entry=pappt_entry,
        pappt=pappt,
        pappt_base=pappt_base,
        storeinfo=storeinfo,
        stores=stores,
        itemgroupinfo=itemgroupinfo,
        item_groups=item_groups,
        status_names=status_names,
        equip_type_names=equip_type_names,
        multichange=multichange,
        multichange_rows=multichange_rows,
        paloc_entries=paloc_entries,
        english=english,
        model_stems=model_stems,
        sources=sources,
        metadata_pairs=metadata_pairs,
        row_sources=row_sources,
        dlc_paloc_entries=dlc_palocs,
        provenance=provenance,
        pathc=pathc,
        dlc_pathcs=tuple(dlc_pathcs),
        dlc_pathc_names=tuple(dlc_pathc_names),
        pathc_source_digest=pathc_source_digest,
        effect_stems=effect_stems,
        _effect_binary_paths=tuple(sorted(effect_paths)),
        _entries_by_extension=entries_by_extension or None,
        _item_display_names=item_display_names,
        _item_localized_names=item_localized_names,
        _index_maps=(entries_by_normalized_path, entries_by_basename)
        if entries_by_normalized_path and entries_by_basename and (resident_catalogue is not None or not sources.obsolete_packages)
        else None,
        _resident_catalogue=resident_catalogue,
    )
    # Measure on the snapshot worker rather than the first time a stat is offered. Keep
    # the median implementation local: importing ``statistics`` after PySide starts was
    # most of this otherwise small cold path on current Python builds.
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    snapshot.status_value_ranges()
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    snapshot._template_search_catalogue = build_template_search_catalogue(snapshot, stop_event=stop_event)
    paths = (set(resident_catalogue.source_paths) if resident_catalogue is not None
             else {entry.pamt_path for entry in entries} | {entry.paz_file for entry in entries})
    root = Path(iteminfo.payload_entry.pamt_path).parent.parent
    paths.update((root / "meta" / "0.papgt", pathc_path))
    for path in paths:
        provenance.pin_catalogue_file(Path(path))
    if resident_catalogue is not None:
        resident_catalogue.validate_sources(stop_event)
        if use_disk_cache:
            from cdmw.services.new_item_snapshot_cache import save_snapshot_cache

            save_snapshot_cache(
                resident_catalogue,
                snapshot,
                catalogue_digest=catalogue_digest,
                verified_indexes=verified_indexes,
                stop_event=stop_event,
            )
    _log_progress(on_log, f"Snapshot ready: {len(rows):,} items, {len(stores):,} stores, {len(item_groups):,} item groups, {len(paloc_entries)} languages.")
    return snapshot


# --------------------------------------------------------------------------- context


def template_facts(snapshot: NewItemSnapshot, template_key: int) -> TemplateFacts:
    """What the validator needs to know about one template item."""

    row = snapshot.row(template_key)
    model_stem = ""
    owned: Tuple[str, ...] = ()
    try:
        family = snapshot.family(template_key)
        model_stem, owned = family.model_stem, family.owned_stems
    except ItemModelFamilyError:
        pass
    levels = tuple(
        TemplateLevelFacts(
            level=level.level,
            status_keys=tuple(stat.status_key for stat in level.stats),
            buy_price_items=tuple(price.item_key for price in level.buy_prices),
        )
        for level in row.enchant_levels
    )
    uses = ()
    price_items = tuple(price.item_key for price in row.price_list)
    if not snapshot.equip_type_name(row) or row.stat_block_offset is None:
        from cdmw.core.item_layout import read_item_layout, counted_integers
        from cdmw.core.iteminfo_settings import item_quantities
        from cdmw.core.new_item_record import RecordError
        try:
            layout = read_item_layout(row.raw)
            uses = counted_integers(layout, '_itemUseInfoList') if not snapshot.equip_type_name(row) else ()
            price_items = tuple(amount.key for amount in item_quantities(layout) if amount.kind == 'price')
        except RecordError:
            pass
    return TemplateFacts(
        key=row.key,
        internal_name=row.string_key,
        equip_type_name=snapshot.equip_type_name(row),
        item_type=row.item_type,
        has_description=row.desc_offset is not None,
        has_stat_block=row.stat_block_offset is not None,
        model_stem=model_stem,
        owned_stems=owned,
        copies_dlc_parts=bool(snapshot.dlc_only_owned_parts(template_key)),
        levels=levels,
        price_items=price_items,
        max_stack_count=int(row.max_stack_count),
        item_group_keys=tuple(group.key for group in groups_containing(snapshot.item_groups, row.key)),
        socket_items=tuple(row.socket_items),
        use_actions=uses,
    )


def build_context(snapshot: NewItemSnapshot, template_key: int) -> NewItemContext:
    """The domain's read-only view for validating a spec against `template_key`.

    Built once per template and kept on the snapshot. The snapshot is read-only, and
    everything here but the template facts is a frozenset over the whole of it: every
    item key and name, every StringInfo text, every part-prefab stem, every English
    localisation key, every store's stock. The studio validates the draft on every edit
    and used to rebuild all of that each time.
    """

    key = int(template_key)
    cached = snapshot._contexts.get(key)
    if cached is not None:
        return cached
    if snapshot._contexts:
        from dataclasses import replace

        context = replace(next(iter(snapshot._contexts.values())), template=template_facts(snapshot, key))
        snapshot._contexts[key] = context
        return context
    stock_names: Dict[str, FrozenSet[str]] = {}
    for store in snapshot.stores:
        names = set()
        for entry in store.entries:
            row = snapshot.rows.get(entry.item_key)
            if row is not None:
                names.add(row.string_key)
        stock_names[store.name] = frozenset(names)
    context = NewItemContext(
        template=template_facts(snapshot, key),
        item_keys=frozenset(snapshot.rows),
        internal_names=frozenset(snapshot.keys_by_name),
        stringinfo_texts=frozenset(snapshot.stringinfo_texts.values()),
        pappt_stems=frozenset(snapshot.pappt.index()),
        model_stems=snapshot.model_stems,
        store_names=frozenset(store.name for store in snapshot.stores),
        store_stock_names=stock_names,
        stores_without_lines=frozenset(store.name for store in snapshot.stores if not store.buyable_entries),
        localization_keys=frozenset(entry.key for entry in snapshot.english.entries),
        status_keys=frozenset(snapshot.status_names),
        item_group_keys=frozenset(group.key for group in snapshot.item_groups),
        socket_item_keys=snapshot.socket_item_keys,
        effect_stems=snapshot.effect_stems,
        store_insert_supported=True,
        stat_shape_edits_supported=True,
    )
    snapshot._contexts[key] = context
    return context


__all__ = [
    "EFFECT_DIR",
    "EFFECT_DONOR_PATH",
    "EFFECT_DONOR_PREFAB",
    "PALOC_DIR",
    "PAPPT_PATH",
    "TABLE_DIR",
    "NewItemSnapshot",
    "NewItemSnapshotError",
    "TablePair",
    "build_context",
    "build_snapshot",
    "template_facts",
]

