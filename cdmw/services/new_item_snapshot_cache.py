"""Persistent, self-validating disk cache for NewItemSnapshot.

Stores parsed game tables, localized search names, and TemplateSearchCatalogue in
a versioned, LZ4-compressed binary file beside the resident FAI3 catalogue
generation (`new-item-snapshot.bin`). Never uses `pickle`. Any change to the
application version, FAI3 generation, `.pamt` index witnesses, `meta/*` files,
or pinned archive files invalidates the cache automatically and falls back to a
fresh archive parse.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import struct
import threading
import zlib
from dataclasses import asdict
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, Mapping, Optional, Sequence, Tuple
from uuid import uuid4

try:
    import lz4.block as lz4_block
except ImportError:  # pragma: no cover - lz4 is a runtime dependency
    lz4_block = None

from cdmw.constants import APP_VERSION
from cdmw.core.item_sources import ItemDataSources
from cdmw.core.itemgroupinfo_table import ItemGroupRow
from cdmw.core.iteminfo_row import EnchantLevel, ItemInfoRow, OccupiedSlot, PriceEntry, StatValue
from cdmw.core.multichangeinfo_table import MultiChangeRow
from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable
from cdmw.core.pappt_format import HeadPrefabRecord, PartPrefabPart, PartPrefabRecord, PartPrefabTable
from cdmw.core.pathc_format import PATHC_RELATIVE_PATH, PathcError, PathcTable, parse_pathc
from cdmw.core.storeinfo_table import StockEntry, StoreRow
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry
from cdmw.services.new_item_provenance import PayloadRevision, SourceTracker, StaleNewItemSource
from cdmw.services.new_item_template_search import TemplateSearchCatalogue, TemplateSearchRow

if TYPE_CHECKING:
    from cdmw.services.new_item_snapshot import NewItemSnapshot, TablePair

_CACHE_NAME = "new-item-snapshot.bin"
_MAGIC = b"CDMWNIS1"
_FORMAT_VERSION = 1
_CACHE_SCHEMA = 2
_LOGGER = logging.getLogger(__name__)
_PREAMBLE = struct.Struct("<8sII")
_MAX_HEADER_BYTES = 16 * 1024 * 1024
_MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
_MAX_META_SMALL_BYTES = 8 * 1024 * 1024
_MAX_PATHC_BYTES = 128 * 1024 * 1024
_CANCEL_CHECK_INTERVAL = 512


class _CacheCorruptError(ValueError):
    """Raised when on-disk cache bytes are truncated, malformed, or out of bounds."""


def snapshot_cache_path(catalogue: object) -> Path:
    """Path of the cached snapshot beside the resident catalogue's `archive.ali`."""
    return Path(catalogue.source.index_path).with_name(_CACHE_NAME)


def _source_descriptor(catalogue: object) -> dict[str, Any]:
    source = asdict(catalogue.source)
    source["ignored_folders"] = list(catalogue.source.ignored_folders)
    return source


def _collect_meta_files(
    root: Path,
    stop_event: object = None,
) -> tuple[tuple[tuple[str, Optional[str]], ...], dict[str, bytes]]:
    """Read and SHA-256 hash metadata files beside the archives."""
    relatives: list[str] = ["meta/0.papgt", "meta/0.paver", PATHC_RELATIVE_PATH]
    dlc_folder = root / "dlc"
    if dlc_folder.is_dir():
        discovered: set[str] = set()
        for pattern in ("dlc_*/meta/0.papgt", "dlc_*/meta/0.pathc"):
            for candidate in sorted(dlc_folder.glob(pattern)):
                discovered.add(candidate.relative_to(root).as_posix())
        relatives.extend(sorted(discovered))

    digests: list[tuple[str, Optional[str]]] = []
    raw_by_rel: dict[str, bytes] = {}
    for relative in relatives:
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        path = root / relative
        if path.is_file():
            limit = _MAX_PATHC_BYTES if relative.endswith("0.pathc") else _MAX_META_SMALL_BYTES
            if path.stat().st_size > limit:
                raise _CacheCorruptError(f"Metadata file exceeds cache limit: {path}")
            data = path.read_bytes()
            raw_by_rel[relative] = data
            digests.append((relative, hashlib.sha256(data).hexdigest()))
        else:
            digests.append((relative, None))
    return tuple(digests), raw_by_rel


# --------------------------------------------------------------------------- binary codec


class _BinaryWriter:
    """Compact explicit binary writer with cooperative cancellation checkpoints."""

    def __init__(self, stop_event: object = None) -> None:
        self._buf = bytearray()
        self._stop_event = stop_event
        self._ops = 0

    def checkpoint(self) -> None:
        self._ops += 1
        if self._ops % _CANCEL_CHECK_INTERVAL == 0:
            raise_if_cancelled(self._stop_event, "New item snapshot cancelled.")

    def u8(self, value: int) -> None:
        self._buf.append(int(value) & 0xFF)

    def u32(self, value: int) -> None:
        self._buf += struct.pack("<I", int(value))

    def u64(self, value: int) -> None:
        self._buf += struct.pack("<Q", int(value))

    def i64(self, value: int) -> None:
        self._buf += struct.pack("<q", int(value))

    def opt_i64(self, value: Optional[int]) -> None:
        if value is None:
            self.u8(0)
        else:
            self.u8(1)
            self.i64(int(value))

    def raw_bytes(self, value: bytes) -> None:
        data = bytes(value)
        self.u32(len(data))
        self._buf += data

    def opt_bytes(self, value: Optional[bytes]) -> None:
        if value is None:
            self.u8(0)
        else:
            self.u8(1)
            self.raw_bytes(value)

    def text(self, value: str) -> None:
        encoded = str(value).encode("utf-8")
        self.u32(len(encoded))
        self._buf += encoded

    def opt_text(self, value: Optional[str]) -> None:
        if value is None:
            self.u8(0)
        else:
            self.u8(1)
            self.text(value)

    def text_tuple(self, values: Sequence[str]) -> None:
        self.u32(len(values))
        for item in values:
            self.text(item)

    def u64_tuple(self, values: Sequence[int]) -> None:
        self.u32(len(values))
        if values:
            self._buf += struct.pack(f"<{len(values)}Q", *(int(v) for v in values))

    def bytes_tuple(self, values: Sequence[bytes]) -> None:
        self.u32(len(values))
        for item in values:
            self.raw_bytes(item)

    def to_bytes(self) -> bytes:
        return bytes(self._buf)


class _BinaryReader:
    """Bounds-checked binary reader paired with `_BinaryWriter`."""

    def __init__(self, data: bytes, stop_event: object = None) -> None:
        self._data = memoryview(data)
        self._pos = 0
        self._stop_event = stop_event
        self._ops = 0

    def checkpoint(self) -> None:
        self._ops += 1
        if self._ops % _CANCEL_CHECK_INTERVAL == 0:
            raise_if_cancelled(self._stop_event, "New item snapshot cancelled.")

    @property
    def at_end(self) -> bool:
        return self._pos == len(self._data)

    def _take(self, count: int) -> memoryview:
        if count < 0 or self._pos + count > len(self._data):
            raise _CacheCorruptError("Unexpected end of cached snapshot payload.")
        chunk = self._data[self._pos : self._pos + count]
        self._pos += count
        return chunk

    def u8(self) -> int:
        return int(self._take(1)[0])

    def u32(self) -> int:
        return struct.unpack_from("<I", self._take(4), 0)[0]

    def u64(self) -> int:
        return struct.unpack_from("<Q", self._take(8), 0)[0]

    def i64(self) -> int:
        return struct.unpack_from("<q", self._take(8), 0)[0]

    def opt_i64(self) -> Optional[int]:
        flag = self.u8()
        if flag == 0:
            return None
        if flag == 1:
            return self.i64()
        raise _CacheCorruptError("Invalid optional integer tag in snapshot cache.")

    def raw_bytes(self) -> bytes:
        length = self.u32()
        return bytes(self._take(length))

    def opt_bytes(self) -> Optional[bytes]:
        flag = self.u8()
        if flag == 0:
            return None
        if flag == 1:
            return self.raw_bytes()
        raise _CacheCorruptError("Invalid optional bytes tag in snapshot cache.")

    def text(self) -> str:
        length = self.u32()
        return bytes(self._take(length)).decode("utf-8")

    def opt_text(self) -> Optional[str]:
        flag = self.u8()
        if flag == 0:
            return None
        if flag == 1:
            return self.text()
        raise _CacheCorruptError("Invalid optional string tag in snapshot cache.")

    def text_tuple(self) -> Tuple[str, ...]:
        count = self.u32()
        return tuple(self.text() for _ in range(count))

    def u64_tuple(self) -> Tuple[int, ...]:
        count = self.u32()
        if not count:
            return ()
        chunk = self._take(count * 8)
        return struct.unpack_from(f"<{count}Q", chunk, 0)

    def bytes_tuple(self) -> Tuple[bytes, ...]:
        count = self.u32()
        return tuple(self.raw_bytes() for _ in range(count))


def _encode_entry(w: _BinaryWriter, entry: ArchiveEntry, path_pool: dict[str, int]) -> None:
    def intern(value: Path) -> int:
        text = str(value)
        idx = path_pool.get(text)
        if idx is None:
            idx = path_pool[text] = len(path_pool)
        return idx

    w.text(entry.path)
    w.u32(intern(entry.pamt_path))
    w.u32(intern(entry.paz_file))
    w.u64(entry.offset)
    w.u64(entry.comp_size)
    w.u64(entry.orig_size)
    w.u32(entry.flags)
    w.u32(entry.paz_index)


def _decode_entry(r: _BinaryReader, pool_paths: Sequence[Path]) -> ArchiveEntry:
    path = r.text()
    pamt_idx = r.u32()
    paz_idx = r.u32()
    if pamt_idx >= len(pool_paths) or paz_idx >= len(pool_paths):
        raise _CacheCorruptError("ArchiveEntry path pool index out of range.")
    offset = r.u64()
    comp_size = r.u64()
    orig_size = r.u64()
    flags = r.u32()
    paz_index = r.u32()
    return ArchiveEntry(
        path=path,
        pamt_path=pool_paths[pamt_idx],
        paz_file=pool_paths[paz_idx],
        offset=offset,
        comp_size=comp_size,
        orig_size=orig_size,
        flags=flags,
        paz_index=paz_index,
    )


def _encode_pappt(w: _BinaryWriter, pappt: PartPrefabTable) -> None:
    w.raw_bytes(pappt.reserved)
    w.raw_bytes(pappt.tag_prefix)
    w.u32(len(pappt.records))
    for record in pappt.records:
        w.checkpoint()
        w.text(record.stem)
        w.text(record.folder)
        w.text(record.sockets_path)
        w.text(record.extra)
        w.u32(record.flag)
        w.u32(len(record.parts))
        for part in record.parts:
            w.text(part.name)
            w.u32(part.flag)
    w.u32(len(pappt.head_records))
    for head in pappt.head_records:
        w.checkpoint()
        w.text(head.stem)
        w.text(head.folder)


def _decode_pappt(r: _BinaryReader) -> PartPrefabTable:
    reserved = r.raw_bytes()
    tag_prefix = r.raw_bytes()
    rec_count = r.u32()
    records = []
    for _ in range(rec_count):
        r.checkpoint()
        stem = r.text()
        folder = r.text()
        sockets = r.text()
        extra = r.text()
        flag = r.u32()
        part_count = r.u32()
        parts = tuple(PartPrefabPart(name=r.text(), flag=r.u32()) for _ in range(part_count))
        records.append(
            PartPrefabRecord(
                stem=stem,
                folder=folder,
                sockets_path=sockets,
                extra=extra,
                flag=flag,
                parts=parts,
            )
        )
    head_count = r.u32()
    heads = []
    for _ in range(head_count):
        r.checkpoint()
        heads.append(HeadPrefabRecord(stem=r.text(), folder=r.text()))
    return PartPrefabTable(
        records=tuple(records),
        head_records=tuple(heads),
        reserved=reserved,
        tag_prefix=tag_prefix,
    )


def _build_raw_span_lookup(
    pairs: Sequence[TablePair],
) -> dict[tuple[int, int], tuple[int, int, int]]:
    """Map `(table_pair_idx, row_id) -> (pair_idx, start, end)` for raw slicing."""
    lookup: dict[tuple[int, int], tuple[int, int, int]] = {}
    for pair_idx, pair in enumerate(pairs):
        try:
            table = parse_pabgh_table(pair.header, payload=pair.payload)
            for entry, start, end in table.row_spans(len(pair.payload)):
                lookup[(pair_idx, int(entry.row_id))] = (pair_idx, start, end)
        except Exception:
            continue
    return lookup


def _write_row_raw(
    w: _BinaryWriter,
    raw: bytes,
    pair_indices: Sequence[int],
    row_id: int,
    pairs: Sequence[TablePair],
    spans: Mapping[tuple[int, int], tuple[int, int, int]],
) -> None:
    for pair_idx in pair_indices:
        span = spans.get((pair_idx, int(row_id)))
        if span is not None:
            p_idx, start, end = span
            if pairs[p_idx].payload[start:end] == raw:
                w.u8(1)
                w.u32(p_idx)
                w.u32(start)
                w.u32(end)
                return
    w.u8(0)
    w.raw_bytes(raw)


def _read_row_raw(r: _BinaryReader, pairs: Sequence[TablePair]) -> bytes:
    tag = r.u8()
    if tag == 1:
        pair_idx = r.u32()
        start = r.u32()
        end = r.u32()
        if pair_idx >= len(pairs):
            raise _CacheCorruptError("Row raw slice pair index out of range.")
        payload = pairs[pair_idx].payload
        if end < start or end > len(payload):
            raise _CacheCorruptError("Row raw slice bounds out of range.")
        return payload[start:end]
    if tag == 0:
        return r.raw_bytes()
    raise _CacheCorruptError("Invalid row raw encoding tag.")


def _encode_body(snapshot: NewItemSnapshot, stop_event: object = None) -> bytes:
    body = _BinaryWriter(stop_event)
    path_pool: dict[str, int] = {}

    # 1. Shared TablePair pool preserving object identity across fields/metadata/row_sources
    pair_list: list[TablePair] = []
    pair_id_map: dict[int, int] = {}

    def register_pair(pair: Optional[TablePair]) -> int:
        if pair is None:
            return -1
        pid = id(pair)
        idx = pair_id_map.get(pid)
        if idx is None:
            idx = len(pair_list)
            pair_id_map[pid] = idx
            pair_list.append(pair)
        return idx

    iteminfo_idx = register_pair(snapshot.iteminfo)
    stringinfo_idx = register_pair(snapshot.stringinfo)
    storeinfo_idx = register_pair(snapshot.storeinfo)
    itemgroupinfo_idx = register_pair(snapshot.itemgroupinfo)
    multichange_idx = register_pair(snapshot.multichange)

    meta_pair_indices: list[tuple[str, list[int]]] = []
    for name, pairs in snapshot.metadata_pairs.items():
        meta_pair_indices.append((str(name), [register_pair(pair) for pair in pairs]))

    row_source_indices: list[tuple[str, list[tuple[int, int]]]] = []
    for name, origins in snapshot.row_sources.items():
        row_source_indices.append(
            (str(name), [(int(row_id), register_pair(pair)) for row_id, pair in origins.items()])
        )

    # Encode pairs into a sub-writer first so path_pool is populated before writing the pool
    pairs_w = _BinaryWriter(stop_event)
    pairs_w.u32(len(pair_list))
    for pair in pair_list:
        _encode_entry(pairs_w, pair.payload_entry, path_pool)
        _encode_entry(pairs_w, pair.header_entry, path_pool)
        pairs_w.raw_bytes(pair.payload)
        pairs_w.raw_bytes(pair.header)

    rest = _BinaryWriter(stop_event)
    rest.i64(iteminfo_idx)
    rest.i64(stringinfo_idx)
    rest.i64(storeinfo_idx)
    rest.i64(itemgroupinfo_idx)
    rest.i64(multichange_idx)

    rest.u32(len(meta_pair_indices))
    for name, indices in meta_pair_indices:
        rest.text(name)
        rest.u32(len(indices))
        for idx in indices:
            rest.u32(idx)

    rest.u32(len(row_source_indices))
    for name, entries in row_source_indices:
        rest.text(name)
        rest.u32(len(entries))
        for row_id, idx in entries:
            rest.checkpoint()
            rest.i64(row_id)
            rest.u32(idx)

    spans = _build_raw_span_lookup(pair_list)
    pair_lookup_by_table = {name: indices for name, indices in meta_pair_indices}
    iteminfo_pairs = pair_lookup_by_table.get("iteminfo") or ([iteminfo_idx] if iteminfo_idx >= 0 else [])
    storeinfo_pairs = pair_lookup_by_table.get("storeinfo") or ([storeinfo_idx] if storeinfo_idx >= 0 else [])
    group_pairs = pair_lookup_by_table.get("itemgroupinfo") or ([itemgroupinfo_idx] if itemgroupinfo_idx >= 0 else [])
    mc_pairs = pair_lookup_by_table.get("multichangeinfo") or ([multichange_idx] if multichange_idx >= 0 else [])

    # 2. ItemInfo rows
    rest.u32(len(snapshot.rows))
    for key, row in snapshot.rows.items():
        rest.checkpoint()
        rest.u64(key)
        _write_row_raw(rest, row.raw, iteminfo_pairs, row.key, pair_list, spans)
        rest.u64(row.key)
        rest.text(row.string_key)
        rest.u32(row.is_blocked)
        rest.u64(row.max_stack_count)
        rest.text(row.name_key)
        rest.u64(row.equip_type_key)
        rest.u32(len(row.occupied_slots))
        for slot in row.occupied_slots:
            rest.u64(slot.slot_name_hash)
            rest.u64_tuple(slot.indexes)
        rest.i64(row.prefix_end)
        rest.opt_text(row.desc_key)
        rest.opt_i64(row.desc_offset)
        rest.opt_i64(row.item_type)
        rest.opt_i64(row.item_type_offset)
        rest.opt_text(row.memo)
        rest.u64_tuple(row.socket_items)
        rest.u32(len(row.add_socket_materials))
        for a, b, c in row.add_socket_materials:
            rest.u64(a)
            rest.u64(b)
            rest.u64(c)
        rest.opt_i64(row.stat_block_offset)
        rest.u32(len(row.enchant_levels))
        for lvl in row.enchant_levels:
            rest.i64(lvl.level)
            rest.u32(len(lvl.stats))
            for st in lvl.stats:
                rest.u64(st.status_key)
                rest.i64(st.value)
                rest.i64(st.offset)
                rest.i64(st.extra)
            rest.u32(len(lvl.buy_prices))
            for pr in lvl.buy_prices:
                rest.u64(pr.item_key)
                rest.u64(pr.price)
                rest.i64(pr.offset)
                rest.u64(pr.reserved[0])
                rest.u64(pr.reserved[1])
            rest.i64(lvl.offset)
            rest.i64(lvl.end)
            rest.u64_tuple(lvl.level_stat_keys)
            rest.u64_tuple(lvl.equip_buffs)
            rest.raw_bytes(lvl.header_bytes)
            rest.bytes_tuple(lvl.level_stat_entries)
            rest.u64_tuple(lvl.equip_buff_extras)
            rest.u64(lvl.tail)
            rest.raw_bytes(lvl.passive_buffs)
        rest.opt_i64(row.enchant_count)
        rest.u32(len(row.price_list))
        for pr in row.price_list:
            rest.u64(pr.item_key)
            rest.u64(pr.price)
            rest.i64(pr.offset)
            rest.u64(pr.reserved[0])
            rest.u64(pr.reserved[1])
        rest.opt_i64(row.stat_block_end)
        rest.u32(row.stat_block_flags[0])
        rest.u32(row.stat_block_flags[1])
        rest.opt_i64(row.stat_block_marker)
        rest.opt_i64(row.category_info)
        rest.opt_i64(row.category_info_offset)
        rest.text(row.layout_generation)
        rest.opt_i64(row.stack_count_offset)
        rest.opt_text(row.key_layout)

    # 3. StringInfo texts
    rest.u32(len(snapshot.stringinfo_texts))
    for key, text in snapshot.stringinfo_texts.items():
        rest.checkpoint()
        rest.u64(key)
        rest.text(text)

    # 4. PartPrefabTable
    _encode_entry(rest, snapshot.pappt_entry, path_pool)
    if snapshot.pappt_base is None:
        rest.u8(0)
        _encode_pappt(rest, snapshot.pappt)
    else:
        rest.u8(1)
        _encode_pappt(rest, snapshot.pappt_base)
        if snapshot.pappt == snapshot.pappt_base:
            rest.u8(1)
        else:
            rest.u8(0)
            _encode_pappt(rest, snapshot.pappt)

    # 5. StoreInfo rows
    rest.u32(len(snapshot.stores))
    for store in snapshot.stores:
        rest.checkpoint()
        _write_row_raw(rest, store.raw, storeinfo_pairs, store.key, pair_list, spans)
        rest.u64(store.key)
        rest.text(store.name)
        rest.raw_bytes(store.prefix)
        rest.u64(store.buyable_count)
        rest.u64(store.sellable_count)
        rest.u64(store.store_type)
        rest.u32(len(store.entries))
        for se in store.entries:
            rest.u64(se.store_key)
            rest.u64(se.min_price_percent)
            rest.u64(se.max_price_percent)
            rest.u64(se.count)
            rest.i64(se.threshold)
            rest.u64(se.stock_index)
            rest.u64(se.order_index)
            rest.i64(se.important_save_index)
            rest.raw_bytes(se.flags)
            rest.u64(se.item_key)
            rest.raw_bytes(se.drop_bytes)
            rest.raw_bytes(se.after_bytes)
            rest.opt_bytes(se.option_block)
            rest.bytes_tuple(se.order_records)
            rest.i64(se.offset)
            rest.i64(se.end)
            rest.raw_bytes(se.condition_data)
            rest.raw_bytes(se.compact_raw)
            rest.opt_text(se.key_layout)
        rest.raw_bytes(store.tail)
        rest.i64(store.head_offset)
        rest.text(store.layout)
        rest.opt_text(store.key_layout)

    # 6. ItemGroupInfo rows
    rest.u32(len(snapshot.item_groups))
    for grp in snapshot.item_groups:
        rest.checkpoint()
        _write_row_raw(rest, grp.raw, group_pairs, grp.key, pair_list, spans)
        rest.u64(grp.key)
        rest.text(grp.name)
        rest.raw_bytes(grp.prefix)
        rest.u64_tuple(grp.subgroups)
        rest.u64_tuple(grp.members)
        rest.raw_bytes(grp.tail)
        rest.text(grp.layout)
        rest.opt_text(grp.key_layout)

    # 7. StatusInfo & EquipTypeInfo names
    rest.u32(len(snapshot.status_names))
    for key, text in snapshot.status_names.items():
        rest.checkpoint()
        rest.u64(key)
        rest.text(text)

    rest.u32(len(snapshot.equip_type_names))
    for key, text in snapshot.equip_type_names.items():
        rest.checkpoint()
        rest.u64(key)
        rest.text(text)

    # 8. MultiChangeInfo rows
    rest.u32(len(snapshot.multichange_rows))
    for key, mc in snapshot.multichange_rows.items():
        rest.checkpoint()
        rest.u64(key)
        _write_row_raw(rest, mc.raw, mc_pairs, mc.key, pair_list, spans)
        rest.u64(mc.key)
        rest.text(mc.name)
        rest.opt_i64(mc.item_key)
        rest.text(mc.layout)
        rest.opt_text(mc.key_layout)

    # 9. Localization entries & English table
    rest.u32(len(snapshot.paloc_entries))
    for lang, entry in snapshot.paloc_entries.items():
        rest.text(lang)
        _encode_entry(rest, entry, path_pool)

    rest.u32(len(snapshot.dlc_paloc_entries))
    for lang, entries in snapshot.dlc_paloc_entries.items():
        rest.text(lang)
        rest.u32(len(entries))
        for entry in entries:
            _encode_entry(rest, entry, path_pool)

    rest.raw_bytes(snapshot.english.source_container)
    rest.u32(len(snapshot.english.entries))
    for loc in snapshot.english.entries:
        rest.checkpoint()
        rest.u32(loc.category)
        rest.u32(loc.reserved)
        rest.text(loc.key)
        rest.text(loc.text)

    # 10. ItemDataSources
    sources = snapshot.sources
    if sources is None:
        rest.u8(0)
    else:
        rest.u8(1)
        rest.u32(len(sources.tables))
        for stem, (body_e, head_e) in sources.tables.items():
            rest.text(stem)
            _encode_entry(rest, body_e, path_pool)
            _encode_entry(rest, head_e, path_pool)
        rest.u32(len(sources.localizations))
        for lang, entry in sources.localizations.items():
            rest.text(lang)
            _encode_entry(rest, entry, path_pool)
        rest.u8(1 if sources.static_layout else 0)
        rest.text_tuple(tuple(sorted(sources.obsolete_packages)))
        rest.u32(len(sources.mount_priorities))
        for pkg, prio in sources.mount_priorities.items():
            rest.text(pkg)
            rest.i64(prio)

    # 11. Stems, paths, derived stats & localized search fields
    rest.text_tuple(tuple(sorted(snapshot.model_stems)))
    rest.text_tuple(tuple(sorted(snapshot.effect_stems)))
    rest.text_tuple(tuple(snapshot._effect_binary_paths or ()))

    ranges = snapshot._status_ranges or {}
    rest.u32(len(ranges))
    for key, (count, low, median, high) in ranges.items():
        rest.u64(key)
        rest.u64(count)
        rest.i64(low)
        rest.i64(median)
        rest.i64(high)

    rest.u32(len(snapshot._item_display_names))
    for key, text in snapshot._item_display_names.items():
        rest.checkpoint()
        rest.u64(key)
        rest.text(text)

    rest.u32(len(snapshot._item_localized_names))
    for key, names in snapshot._item_localized_names.items():
        rest.checkpoint()
        rest.u64(key)
        rest.text_tuple(names)

    # 12. TemplateSearchCatalogue
    catalogue = snapshot._template_search_catalogue
    if catalogue is None:
        rest.u8(0)
    else:
        rest.u8(1)
        rest.u32(len(catalogue.rows))
        for srow in catalogue.rows:
            rest.checkpoint()
            k, iname, dname, eq = srow.option
            rest.i64(k)
            rest.text(iname)
            rest.text(dname)
            rest.text(eq)
            rest.text_tuple(srow.name_fields)
            rest.text_tuple(srow.all_fields)
            sv0, sv1, sv2, sv3, sv4 = srow.sort_values
            rest.text(sv0)
            rest.text(sv1)
            rest.i64(sv2)
            rest.text(sv3)
            rest.text(sv4)
            rest.u8(1 if srow.usable else 0)
            rest.text(srow.wearer_kind)
        rest.u32(len(catalogue.category_members))
        for cat_key, members in catalogue.category_members.items():
            rest.i64(cat_key)
            rest.u64_tuple(tuple(members))

    # Write pool header first, then pairs, then rest
    pool_items = sorted(path_pool.items(), key=lambda kv: kv[1])
    body.text_tuple([item[0] for item in pool_items])
    out = body.to_bytes() + pairs_w.to_bytes() + rest.to_bytes()
    return out


def _decode_body(
    raw_body: bytes,
    *,
    catalogue: object,
    provenance: SourceTracker,
    meta_bytes: Mapping[str, bytes],
    on_log: Optional[Callable[[str], None]],
    stop_event: object,
) -> NewItemSnapshot:
    from cdmw.services.new_item_snapshot import NewItemSnapshot, TablePair

    r = _BinaryReader(raw_body, stop_event)
    pool_paths = tuple(Path(text) for text in r.text_tuple())

    # 1. TablePair pool
    pair_count = r.u32()
    pair_list: list[TablePair] = []
    for _ in range(pair_count):
        p_entry = _decode_entry(r, pool_paths)
        h_entry = _decode_entry(r, pool_paths)
        payload = r.raw_bytes()
        header = r.raw_bytes()
        pair_list.append(TablePair(p_entry, h_entry, payload, header))

    def pair_by_idx(idx: int) -> Optional[TablePair]:
        if idx == -1:
            return None
        if not 0 <= idx < len(pair_list):
            raise _CacheCorruptError("TablePair index out of range.")
        return pair_list[idx]

    iteminfo = pair_by_idx(r.i64())
    stringinfo = pair_by_idx(r.i64())
    storeinfo = pair_by_idx(r.i64())
    itemgroupinfo = pair_by_idx(r.i64())
    multichange = pair_by_idx(r.i64())
    if iteminfo is None or stringinfo is None or storeinfo is None or itemgroupinfo is None:
        raise _CacheCorruptError("Missing primary TablePair in snapshot cache.")

    metadata_pairs: dict[str, tuple[TablePair, ...]] = {}
    for _ in range(r.u32()):
        name = r.text()
        cnt = r.u32()
        metadata_pairs[name] = tuple(pair_by_idx(r.u32()) for _ in range(cnt))  # type: ignore[misc]

    row_sources: dict[str, dict[int, TablePair]] = {}
    for _ in range(r.u32()):
        name = r.text()
        cnt = r.u32()
        origins: dict[int, TablePair] = {}
        for _ in range(cnt):
            r.checkpoint()
            row_id = r.i64()
            pair = pair_by_idx(r.u32())
            if pair is None:
                raise _CacheCorruptError("Missing row_source TablePair.")
            origins[row_id] = pair
        row_sources[name] = origins

    # 2. ItemInfo rows
    rows: dict[int, ItemInfoRow] = {}
    row_count = r.u32()
    for _ in range(row_count):
        r.checkpoint()
        dict_key = r.u64()
        raw = _read_row_raw(r, pair_list)
        key = r.u64()
        string_key = r.text()
        is_blocked = r.u32()
        max_stack_count = r.u64()
        name_key = r.text()
        equip_type_key = r.u64()
        slot_count = r.u32()
        occupied_slots = tuple(
            OccupiedSlot(slot_name_hash=r.u64(), indexes=r.u64_tuple()) for _ in range(slot_count)
        )
        prefix_end = r.i64()
        desc_key = r.opt_text()
        desc_offset = r.opt_i64()
        item_type = r.opt_i64()
        item_type_offset = r.opt_i64()
        memo = r.opt_text()
        socket_items = r.u64_tuple()
        asm_count = r.u32()
        add_socket_materials = tuple((r.u64(), r.u64(), r.u64()) for _ in range(asm_count))
        stat_block_offset = r.opt_i64()
        lvl_count = r.u32()
        levels = []
        for _ in range(lvl_count):
            lvl_num = r.i64()
            stats = tuple(
                StatValue(status_key=r.u64(), value=r.i64(), offset=r.i64(), extra=r.i64())
                for _ in range(r.u32())
            )
            buy_prices = tuple(
                PriceEntry(
                    item_key=r.u64(),
                    price=r.u64(),
                    offset=r.i64(),
                    reserved=(r.u64(), r.u64()),
                )
                for _ in range(r.u32())
            )
            lvl_offset = r.i64()
            lvl_end = r.i64()
            level_stat_keys = r.u64_tuple()
            equip_buffs = r.u64_tuple()
            header_bytes = r.raw_bytes()
            level_stat_entries = r.bytes_tuple()
            equip_buff_extras = r.u64_tuple()
            tail = r.u64()
            passive_buffs = r.raw_bytes()
            levels.append(
                EnchantLevel(
                    level=lvl_num,
                    stats=stats,
                    buy_prices=buy_prices,
                    offset=lvl_offset,
                    end=lvl_end,
                    level_stat_keys=level_stat_keys,
                    equip_buffs=equip_buffs,
                    header_bytes=header_bytes,
                    level_stat_entries=level_stat_entries,
                    equip_buff_extras=equip_buff_extras,
                    tail=tail,
                    passive_buffs=passive_buffs,
                )
            )
        enchant_count = r.opt_i64()
        price_list = tuple(
            PriceEntry(
                item_key=r.u64(),
                price=r.u64(),
                offset=r.i64(),
                reserved=(r.u64(), r.u64()),
            )
            for _ in range(r.u32())
        )
        stat_block_end = r.opt_i64()
        stat_block_flags = (r.u32(), r.u32())
        stat_block_marker = r.opt_i64()
        category_info = r.opt_i64()
        category_info_offset = r.opt_i64()
        layout_generation = r.text()
        stack_count_offset = r.opt_i64()
        key_layout = r.opt_text()
        rows[dict_key] = ItemInfoRow(
            raw=raw,
            key=key,
            string_key=string_key,
            is_blocked=is_blocked,
            max_stack_count=max_stack_count,
            name_key=name_key,
            equip_type_key=equip_type_key,
            occupied_slots=occupied_slots,
            prefix_end=prefix_end,
            desc_key=desc_key,
            desc_offset=desc_offset,
            item_type=item_type,
            item_type_offset=item_type_offset,
            memo=memo,
            socket_items=socket_items,
            add_socket_materials=add_socket_materials,
            stat_block_offset=stat_block_offset,
            enchant_levels=tuple(levels),
            enchant_count=enchant_count,
            price_list=price_list,
            stat_block_end=stat_block_end,
            stat_block_flags=stat_block_flags,
            stat_block_marker=stat_block_marker,
            category_info=category_info,
            category_info_offset=category_info_offset,
            layout_generation=layout_generation,
            stack_count_offset=stack_count_offset,
            key_layout=key_layout,
        )
    keys_by_name = {row.string_key: key for key, row in rows.items()}

    # 3. StringInfo texts
    stringinfo_texts: dict[int, str] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        str_key = r.u64()
        stringinfo_texts[str_key] = r.text()

    # 4. PartPrefabTable
    pappt_entry = _decode_entry(r, pool_paths)
    has_pappt_base = r.u8()
    if has_pappt_base == 0:
        pappt_base = None
        pappt = _decode_pappt(r)
    elif has_pappt_base == 1:
        pappt_base = _decode_pappt(r)
        if r.u8() == 1:
            pappt = pappt_base
        else:
            pappt = _decode_pappt(r)
    else:
        raise _CacheCorruptError("Invalid pappt_base tag.")

    # 5. StoreInfo rows
    stores_list: list[StoreRow] = []
    for _ in range(r.u32()):
        r.checkpoint()
        raw = _read_row_raw(r, pair_list)
        key = r.u64()
        name = r.text()
        prefix = r.raw_bytes()
        buyable_count = r.u64()
        sellable_count = r.u64()
        store_type = r.u64()
        se_count = r.u32()
        entries = []
        for _ in range(se_count):
            entries.append(
                StockEntry(
                    store_key=r.u64(),
                    min_price_percent=r.u64(),
                    max_price_percent=r.u64(),
                    count=r.u64(),
                    threshold=r.i64(),
                    stock_index=r.u64(),
                    order_index=r.u64(),
                    important_save_index=r.i64(),
                    flags=r.raw_bytes(),
                    item_key=r.u64(),
                    drop_bytes=r.raw_bytes(),
                    after_bytes=r.raw_bytes(),
                    option_block=r.opt_bytes(),
                    order_records=r.bytes_tuple(),
                    offset=r.i64(),
                    end=r.i64(),
                    condition_data=r.raw_bytes(),
                    compact_raw=r.raw_bytes(),
                    key_layout=r.opt_text(),
                )
            )
        stores_list.append(
            StoreRow(
                raw=raw,
                key=key,
                name=name,
                prefix=prefix,
                buyable_count=buyable_count,
                sellable_count=sellable_count,
                store_type=store_type,
                entries=tuple(entries),
                tail=r.raw_bytes(),
                head_offset=r.i64(),
                layout=r.text(),
                key_layout=r.opt_text(),
            )
        )

    # 6. ItemGroupInfo rows
    groups_list: list[ItemGroupRow] = []
    for _ in range(r.u32()):
        r.checkpoint()
        raw = _read_row_raw(r, pair_list)
        groups_list.append(
            ItemGroupRow(
                raw=raw,
                key=r.u64(),
                name=r.text(),
                prefix=r.raw_bytes(),
                subgroups=r.u64_tuple(),
                members=r.u64_tuple(),
                tail=r.raw_bytes(),
                layout=r.text(),
                key_layout=r.opt_text(),
            )
        )

    # 7. StatusInfo & EquipTypeInfo names
    status_names: dict[int, str] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        s_key = r.u64()
        status_names[s_key] = r.text()

    equip_type_names: dict[int, str] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        e_key = r.u64()
        equip_type_names[e_key] = r.text()

    # 8. MultiChangeInfo rows
    multichange_rows: dict[int, MultiChangeRow] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        dict_key = r.u64()
        raw = _read_row_raw(r, pair_list)
        multichange_rows[dict_key] = MultiChangeRow(
            raw=raw,
            key=r.u64(),
            name=r.text(),
            item_key=r.opt_i64(),
            layout=r.text(),
            key_layout=r.opt_text(),
        )

    # 9. Localization entries & English table
    paloc_entries: dict[str, ArchiveEntry] = {}
    for _ in range(r.u32()):
        lang = r.text()
        paloc_entries[lang] = _decode_entry(r, pool_paths)

    dlc_paloc_entries: dict[str, tuple[ArchiveEntry, ...]] = {}
    for _ in range(r.u32()):
        lang = r.text()
        cnt = r.u32()
        dlc_paloc_entries[lang] = tuple(_decode_entry(r, pool_paths) for _ in range(cnt))

    source_container = r.raw_bytes()
    loc_count = r.u32()
    loc_entries = []
    for _ in range(loc_count):
        r.checkpoint()
        cat = r.u32()
        res = r.u32()
        loc_entries.append(LocalizationEntry(category=cat, key=r.text(), text=r.text(), reserved=res))
    english = LocalizationTable(entries=tuple(loc_entries), source_container=source_container)

    # 10. ItemDataSources
    has_sources = r.u8()
    sources: Optional[ItemDataSources] = None
    if has_sources == 1:
        tables = {r.text(): (_decode_entry(r, pool_paths), _decode_entry(r, pool_paths)) for _ in range(r.u32())}
        locs = {r.text(): _decode_entry(r, pool_paths) for _ in range(r.u32())}
        static_layout = bool(r.u8())
        obsolete_packages = frozenset(r.text_tuple())
        mount_priorities = {r.text(): r.i64() for _ in range(r.u32())}
        sources = ItemDataSources(
            tables=tables,
            localizations=locs,
            static_layout=static_layout,
            obsolete_packages=obsolete_packages,
            mount_priorities=mount_priorities,
        )
    elif has_sources != 0:
        raise _CacheCorruptError("Invalid sources tag.")

    # 11. Stems, paths, derived stats & localized search fields
    model_stems = frozenset(r.text_tuple())
    effect_stems = frozenset(r.text_tuple())
    effect_binary_paths = r.text_tuple()

    status_ranges: dict[int, tuple[int, int, int, int]] = {}
    for _ in range(r.u32()):
        sr_key = r.u64()
        status_ranges[sr_key] = (r.u64(), r.i64(), r.i64(), r.i64())

    item_display_names: dict[int, str] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        dn_key = r.u64()
        item_display_names[dn_key] = r.text()

    item_localized_names: dict[int, Tuple[str, ...]] = {}
    for _ in range(r.u32()):
        r.checkpoint()
        ln_key = r.u64()
        item_localized_names[ln_key] = r.text_tuple()

    # 12. TemplateSearchCatalogue
    has_search = r.u8()
    search_catalogue: Optional[TemplateSearchCatalogue] = None
    if has_search == 1:
        srows = []
        for _ in range(r.u32()):
            r.checkpoint()
            opt = (r.i64(), r.text(), r.text(), r.text())
            name_fields = r.text_tuple()
            all_fields = r.text_tuple()
            sv = (r.text(), r.text(), r.i64(), r.text(), r.text())
            usable = bool(r.u8())
            wearer_kind = r.text()
            srows.append(
                TemplateSearchRow(
                    option=opt,
                    name_fields=name_fields,
                    all_fields=all_fields,
                    sort_values=sv,
                    usable=usable,
                    wearer_kind=wearer_kind,
                )
            )
        categories = {r.i64(): frozenset(r.u64_tuple()) for _ in range(r.u32())}
        search_catalogue = TemplateSearchCatalogue(tuple(srows), MappingProxyType(categories))
    elif has_search != 0:
        raise _CacheCorruptError("Invalid TemplateSearchCatalogue tag.")

    if not r.at_end:
        raise _CacheCorruptError("Trailing bytes in cached snapshot body.")

    # Re-parse pathc tables directly from the already SHA-256-verified metadata bytes
    pathc: Optional[PathcTable] = None
    pathc_source_digest = ""
    raw_pathc = meta_bytes.get(PATHC_RELATIVE_PATH)
    if raw_pathc is not None:
        try:
            pathc = parse_pathc(raw_pathc)
            pathc_source_digest = hashlib.sha256(raw_pathc).hexdigest()
        except PathcError as exc:
            if on_log is not None:
                on_log(f"The texture registry did not decode; new icons will not be registered: {exc}")

    dlc_pathcs: list[PathcTable] = []
    dlc_pathc_names: list[str] = []
    for rel in sorted(meta_bytes):
        if rel.startswith("dlc/dlc_") and rel.endswith("/meta/0.pathc"):
            try:
                dlc_pathcs.append(parse_pathc(meta_bytes[rel]))
                dlc_pathc_names.append(rel.split("/")[1].casefold())
            except PathcError:
                pass

    by_path = catalogue.selected_paths(sources)
    entries_by_normalized_path, entries_by_basename = catalogue.index_maps(sources)
    entries_by_extension = catalogue.by_extension

    return NewItemSnapshot(
        entries=by_path,
        read_entry=provenance.read,
        iteminfo=iteminfo,
        rows=rows,
        keys_by_name=keys_by_name,
        stringinfo=stringinfo,
        stringinfo_texts=stringinfo_texts,
        pappt_entry=pappt_entry,
        pappt=pappt,
        pappt_base=pappt_base,
        storeinfo=storeinfo,
        stores=tuple(stores_list),
        itemgroupinfo=itemgroupinfo,
        item_groups=tuple(groups_list),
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
        dlc_paloc_entries=dlc_paloc_entries,
        provenance=provenance,
        pathc=pathc,
        dlc_pathcs=tuple(dlc_pathcs),
        dlc_pathc_names=tuple(dlc_pathc_names),
        pathc_source_digest=pathc_source_digest,
        effect_stems=effect_stems,
        _status_ranges=status_ranges,
        _item_display_names=item_display_names,
        _item_localized_names=item_localized_names,
        _template_search_catalogue=search_catalogue,
        _index_maps=(entries_by_normalized_path, entries_by_basename),
        _effect_binary_paths=effect_binary_paths,
        _entries_by_extension=entries_by_extension or None,
        _resident_catalogue=catalogue,
    )


# --------------------------------------------------------------------------- public load / save


def _compress_body(raw_body: bytes) -> tuple[str, bytes]:
    if lz4_block is not None:
        return "lz4", lz4_block.compress(raw_body, store_size=False)
    return "zlib", zlib.compress(raw_body, level=1)


def _decompress_body(compressed: bytes, method: str, uncompressed_size: int) -> bytes:
    if not 0 <= uncompressed_size <= _MAX_UNCOMPRESSED_BYTES:
        raise _CacheCorruptError("Uncompressed snapshot size is out of bounds.")
    if method == "lz4":
        if lz4_block is None:
            raise _CacheCorruptError("lz4 is unavailable to decode snapshot cache.")
        data = lz4_block.decompress(compressed, uncompressed_size=uncompressed_size)
    elif method == "zlib":
        decompressor = zlib.decompressobj()
        data = decompressor.decompress(compressed, _MAX_UNCOMPRESSED_BYTES + 1)
        if not decompressor.eof or len(data) > _MAX_UNCOMPRESSED_BYTES:
            raise _CacheCorruptError("Zlib snapshot cache exceeds uncompressed bound.")
    else:
        raise _CacheCorruptError(f"Unsupported snapshot cache compression: {method}")
    if len(data) != uncompressed_size:
        raise _CacheCorruptError("Decompressed snapshot cache length mismatch.")
    return data


def _serialize_entry_json(entry: ArchiveEntry) -> list[Any]:
    return [
        entry.path,
        str(entry.pamt_path),
        str(entry.paz_file),
        int(entry.offset),
        int(entry.comp_size),
        int(entry.orig_size),
        int(entry.flags),
        int(entry.paz_index),
    ]


def _deserialize_entry_json(raw: Sequence[Any]) -> ArchiveEntry:
    if not isinstance(raw, (list, tuple)) or len(raw) != 8:
        raise _CacheCorruptError("Malformed cached PayloadRevision entry.")
    return ArchiveEntry(
        path=str(raw[0]),
        pamt_path=Path(str(raw[1])),
        paz_file=Path(str(raw[2])),
        offset=int(raw[3]),
        comp_size=int(raw[4]),
        orig_size=int(raw[5]),
        flags=int(raw[6]),
        paz_index=int(raw[7]),
    )


def load_snapshot_cache(
    catalogue: object,
    provenance: SourceTracker,
    *,
    catalogue_digest: str,
    verified_indexes: Sequence[tuple[Path, str]],
    stop_event: object = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> Optional[NewItemSnapshot]:
    """Load and verify a cached NewItemSnapshot, or return None on miss/mismatch."""
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    path = snapshot_cache_path(catalogue)
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            preamble = handle.read(_PREAMBLE.size)
            if len(preamble) != _PREAMBLE.size:
                return None
            magic, version, header_len = _PREAMBLE.unpack(preamble)
            if magic != _MAGIC or version != _FORMAT_VERSION or not 2 <= header_len <= _MAX_HEADER_BYTES:
                return None
            header_bytes = handle.read(header_len)
            if len(header_bytes) != header_len:
                return None
            header = json.loads(header_bytes.decode("utf-8"))
            if not isinstance(header, dict):
                return None
            if (
                header.get("schema") != _CACHE_SCHEMA
                or header.get("app_version") != APP_VERSION
                or header.get("catalogue_digest") != catalogue_digest
                or header.get("source") != _source_descriptor(catalogue)
            ):
                return None
            expected_indexes = sorted([str(p), c] for p, c in verified_indexes)
            if header.get("indexes") != expected_indexes:
                return None
            pkg_root = Path(catalogue.source.package_root).resolve()
            meta_root = Path(str(header["meta_root"]))
            meta_resolved = meta_root.resolve()
            if meta_resolved != pkg_root and not meta_resolved.is_relative_to(pkg_root):
                return None
            live_meta, meta_bytes = _collect_meta_files(meta_root, stop_event)
            if header.get("meta_digests") != [[rel, dg] for rel, dg in live_meta]:
                return None

            pinned_files = [
                (Path(str(item[0])), tuple(item[1]) if item[1] is not None else None)
                for item in header["pinned_files"]
            ]
            catalogue_files = [Path(str(item)) for item in header["catalogue_files"]]
            payloads = [
                PayloadRevision(_deserialize_entry_json(item[0]), str(item[1]))
                for item in header["payload_revisions"]
            ]

            compressed = handle.read()
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        if hashlib.sha256(compressed).hexdigest() != header.get("body_sha256"):
            return None
        raw_body = _decompress_body(
            compressed,
            str(header.get("compression", "")),
            int(header.get("uncompressed_size", -1)),
        )
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        snapshot = _decode_body(
            raw_body,
            catalogue=catalogue,
            provenance=provenance,
            meta_bytes=meta_bytes,
            on_log=on_log,
            stop_event=stop_event,
        )
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        if Path(snapshot.iteminfo.payload_entry.pamt_path).parent.parent.resolve() != meta_resolved:
            return None
        provenance.restore_cached_provenance(
            pinned_files=pinned_files,
            catalogue_files=catalogue_files,
            payloads=payloads,
            stop_event=stop_event,
        )
        catalogue.validate_sources(stop_event)
        if provenance.files_changed():
            return None
        return snapshot
    except (
        _CacheCorruptError,
        StaleNewItemSource,
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        struct.error,
        UnicodeDecodeError,
        zlib.error,
    ) as exc:
        if lz4_block is not None and isinstance(exc, lz4_block.LZ4BlockError):
            return None
        return None
    except Exception as exc:  # noqa: BLE001 - lz4 error or unexpected format quirk falls back safely
        if lz4_block is not None and isinstance(exc, getattr(lz4_block, "LZ4BlockError", ())):
            return None
        raise


def save_snapshot_cache(
    catalogue: object,
    snapshot: NewItemSnapshot,
    *,
    catalogue_digest: str,
    verified_indexes: Sequence[tuple[Path, str]],
    stop_event: object = None,
) -> None:
    """Serialize and atomically publish `snapshot` beside the FAI3 catalogue."""
    raise_if_cancelled(stop_event, "New item snapshot cancelled.")
    path = snapshot_cache_path(catalogue)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid4().hex[:8]}.tmp")
    try:
        meta_root = Path(snapshot.iteminfo.payload_entry.pamt_path).parent.parent
        meta_digests, _meta_bytes = _collect_meta_files(meta_root, stop_event)
        raw_body = _encode_body(snapshot, stop_event)
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        compression, compressed = _compress_body(raw_body)
        revision = snapshot.provenance.capture() if snapshot.provenance is not None else None
        if revision is None:
            return
        header = {
            "schema": _CACHE_SCHEMA,
            "app_version": APP_VERSION,
            "source": _source_descriptor(catalogue),
            "catalogue_digest": catalogue_digest,
            "indexes": sorted([str(p), c] for p, c in verified_indexes),
            "meta_root": str(meta_root),
            "meta_digests": [[rel, dg] for rel, dg in meta_digests],
            "pinned_files": [
                [str(file_path), list(stamp) if stamp is not None else None]
                for file_path, stamp in revision.files
            ],
            "catalogue_files": [str(file_path) for file_path in revision.catalogue_files],
            "payload_revisions": [
                [_serialize_entry_json(rev.entry), rev.sha256]
                for rev in revision.payloads
            ],
            "compression": compression,
            "uncompressed_size": len(raw_body),
            "body_sha256": hashlib.sha256(compressed).hexdigest(),
        }
        header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
        if len(header_bytes) > _MAX_HEADER_BYTES:
            return
        preamble = _PREAMBLE.pack(_MAGIC, _FORMAT_VERSION, len(header_bytes))
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("wb") as handle:
            handle.write(preamble)
            handle.write(header_bytes)
            handle.write(compressed)
            handle.flush()
        raise_if_cancelled(stop_event, "New item snapshot cancelled.")
        tmp_path.replace(path)
    except (OSError, struct.error, ValueError, OverflowError) as exc:
        # Cache serialization or unwritable/locked directory errors never block snapshot creation.
        if not isinstance(exc, OSError):
            _LOGGER.warning("Skipping New Item snapshot disk cache save: %s", exc)
        return
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
