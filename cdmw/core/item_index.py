from __future__ import annotations

import os
import re
import json
import subprocess
import struct
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import hashlittle
from cdmw.core.archive_model_references import (
    iter_archive_character_equipment_root_alias_stems,
    iter_archive_equipment_model_alias_stems,
)
from cdmw.core.common import raise_if_cancelled
from cdmw.core.paloc_format import parse_paloc
from cdmw.core.item_sources import resolve_item_data_sources
from cdmw.core.item_prefab_names import archive_prefab_names as _archive_prefab_names
from cdmw.core.structured_binary_editor import parse_pabgh_table
from cdmw.core.table_catalog import (
    TableEvidenceRecord,
    build_item_table_evidence,
    compatibility_tags_for_catalog_row,
    merge_table_evidence,
    serialize_table_evidence,
    summarize_table_evidence,
)
from cdmw.models import ArchiveEntry
from cdmw.models import RunCancelled
from cdmw.domain.archives.filters import archive_entry_package_group


#: Game text tables item search leaves out (as the native accelerator's list does). Create
#: New Item still writes an item's name into every table the game ships.
ITEM_NAME_EXCLUDED_LANGUAGES = frozenset({"rus"})


@dataclass(slots=True)
class ArchiveItemRecord:
    item_id: int
    internal_name: str
    display_name: str = ""
    description: str = ""
    equip_type: str = ""
    localized_names: tuple[str, ...] = ()
    prefab_hashes: List[int] = field(default_factory=list)
    model_stems: List[str] = field(default_factory=list)
    pac_files: List[str] = field(default_factory=list)
    icon_paths: List[str] = field(default_factory=list)
    material_tags: List[str] = field(default_factory=list)
    table_evidence: tuple[TableEvidenceRecord, ...] = ()


@dataclass(slots=True)
class ArchiveAssetCatalogEntry:
    item_id: int
    internal_name: str
    display_name: str
    category: str
    description: str = ""
    equip_type: str = ""
    group: str = ""
    category_evidence: str = ""
    pac_files: tuple[str, ...] = ()
    model_stems: tuple[str, ...] = ()
    icon_paths: tuple[str, ...] = ()
    localized_names: tuple[str, ...] = ()
    material_tags: tuple[str, ...] = ()
    material_evidence: tuple[str, ...] = ()
    variant_count: int = 1
    evidence: str = ""
    scope_filter: str = ""
    table_evidence: tuple[TableEvidenceRecord, ...] = ()
    compatibility_tags: tuple[str, ...] = ()

    def to_cache_dict(self) -> Dict[str, object]:
        return {
            "item_id": int(self.item_id),
            "internal_name": self.internal_name,
            "display_name": self.display_name,
            "category": self.category,
            "description": self.description,
            "equip_type": self.equip_type,
            "group": self.group,
            "category_evidence": self.category_evidence,
            "pac_files": list(self.pac_files),
            "model_stems": list(self.model_stems),
            "icon_paths": list(self.icon_paths),
            "localized_names": list(self.localized_names),
            "material_tags": list(self.material_tags),
            "material_evidence": list(self.material_evidence),
            "variant_count": int(self.variant_count),
            "evidence": self.evidence,
            "scope_filter": self.scope_filter,
            "table_evidence": serialize_table_evidence(self.table_evidence),
            "compatibility_tags": list(self.compatibility_tags),
        }


@dataclass(slots=True)
class ArchiveItemSearchIndex:
    items: List[ArchiveItemRecord]
    pac_to_items: Dict[str, List[ArchiveItemRecord]]
    model_base_aliases: Dict[str, str]
    model_base_display_names: Dict[str, str]
    model_base_exact_display_names: Dict[str, str]
    model_base_related_display_names: Dict[str, str]
    asset_catalog: List[ArchiveAssetCatalogEntry] = field(default_factory=list)


@dataclass(slots=True)
class _ArchiveItemIndexSources:
    localization_entries: Dict[str, ArchiveEntry] = field(default_factory=dict)
    iteminfo_entry: Optional[ArchiveEntry] = None
    #: The `.pabgh` companion that says where each `.pabgb` row starts and stops.
    iteminfo_header_entry: Optional[ArchiveEntry] = None
    #: EquipTypeInfo names the slot an item equips to; items reference it by hash.
    equiptypeinfo_entry: Optional[ArchiveEntry] = None
    equiptypeinfo_header_entry: Optional[ArchiveEntry] = None
    stringinfo_entry: Optional[ArchiveEntry] = None
    stringinfo_header_entry: Optional[ArchiveEntry] = None
    part_prefab_dye_slot_entry: Optional[ArchiveEntry] = None
    material_match_entry: Optional[ArchiveEntry] = None
    dlc_layers: Dict[str, Dict[str, ArchiveEntry]] = field(default_factory=dict)
    model_entries: List[ArchiveEntry] = field(default_factory=list)
    icon_entries: List[ArchiveEntry] = field(default_factory=list)


_ITEMINFO_MARKER = b"\x00\x01\x00\x00\x00\x00\x00\x00\x00\x07\x70\x00\x00\x00"
#: Inline sub-record tags carrying a row's localization keys. The 14-byte marker
#: above is a fragment of the first of these, which is why scanning for it finds
#: only the rows whose preceding bytes happen to match.
_ITEMINFO_NAME_KEY_TAG = b"\x07\x70\x00\x00\x00"
_ITEMINFO_DESCRIPTION_KEY_TAG = b"\x07\x71\x00\x00\x00"
_ITEM_INTERNAL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_MODEL_HASH_SUFFIXES = (
    "",
    "_in",
    "_l",
    "_r",
    "_u",
    "_s",
    "_t",
    "_c",
    "_d",
    "_index01",
    "_index02",
    "_index03",
    "_index01_l",
    "_index01_r",
    "_index02_l",
    "_index02_r",
    "_index03_l",
    "_index03_r",
    "_sub01",
    "_sub02",
    "_sub03",
)
_MODEL_TRAILING_LETTER_VARIANT_RE = re.compile(r"(?<=\d)[a-z]$", re.IGNORECASE)
_MODEL_NUMBERED_FAMILY_VARIANT_RE = re.compile(r"_(?:index|sub)\d{2}$", re.IGNORECASE)
_ITEM_ICON_STEM_PREFIXES = (
    "itemicon_prefab_",
    "itemicon_",
    "icon_prefab_",
    "icon_",
)
_ITEM_ICON_MODEL_COMPATIBILITY_TOKENS: Tuple[Tuple[str, str], ...] = (
    ("onehandsword", "01_sword"),
    ("twohandsword", "02_sword"),
    ("twohandspear", "02_spear"),
    ("halberd", "02_alebard"),
    ("alebard", "02_alebard"),
    ("hammer", "02_hammer"),
    ("spear", "spear"),
    ("shield", "03_shield"),
    ("backpack", "bag"),
    ("ring", "ring"),
    ("earring", "earring"),
    ("necklace", "necklace"),
    ("helm", "hel"),
    ("helmet", "hel"),
    ("armor", "ub"),
    ("cloak", "cloak"),
    ("glove", "hand"),
    ("boots", "foot"),
    ("saddle", "horse_ub"),
    ("horsearmor", "horse_ub"),
    ("barding", "horse_ub"),
    ("dagger", "dagger"),
    ("rapier", "rapier"),
    ("axe", "axe"),
    ("mace", "mace"),
    ("bow", "bow"),
    ("crossbow", "crossbow"),
    ("pistol", "pistol"),
    ("musket", "musket"),
    ("cannon", "cannon"),
    ("wand", "wand"),
    ("gauntlet", "hand"),
    ("bracer", "hand"),
    ("shoe", "foot"),
    ("sandal", "foot"),
    ("greave", "foot"),
    ("pants", "lb"),
    ("trouser", "lb"),
    ("skirt", "lb"),
    ("cape", "cloak"),
    ("veil", "mask"),
    ("pendant", "necklace"),
    ("amulet", "necklace"),
)
_ITEM_MODEL_GENERIC_TOKENS = frozenset(
    {
        "abyss",
        "armor",
        "armour",
        "character",
        "common",
        "customize",
        "default",
        "equip",
        "equipment",
        "hand",
        "icon",
        "index",
        "item",
        "material",
        "model",
        "mysterm",
        "normal",
        "prefab",
        "related",
        "reward",
        "standard",
        "sub",
        "texture",
        "weapon",
    }
)
_ITEMINFO_LOCALIZATION_SCAN_BYTES = 160
_ITEMINFO_PREFAB_SCAN_BYTES = 800
_ITEMINFO_MAX_PREFAB_LIST_COUNT = 32
_ITEMINFO_MAX_PREFAB_HASHES = 128
_MATERIAL_TAG_ALIASES: Mapping[str, Tuple[str, ...]] = {
    "cloth": ("cloth", "cloths", "fabric", "textile", "wool"),
    "leather": ("leather", "hide"),
    "metal": ("metal", "metalthick", "metalthin", "iron", "steel", "bronze", "copper", "silver", "gold"),
    "wood": ("wood", "timber", "branch", "bark"),
    "stone": ("stone", "rock", "marble", "granite", "slate", "gravel"),
    "fur": ("fur",),
    "hair": ("hair",),
    "skin": ("skin",),
    "bone": ("bone", "horn", "tooth", "claw"),
    "glass": ("glass",),
    "rope": ("rope", "string", "cord"),
    "crystal": ("crystal", "gem", "jewel"),
    "water": ("water", "puddle"),
    "dirt": ("dirt", "mud", "sand", "soil"),
    "grass": ("grass", "leaf", "leaves", "moss"),
}
_MATERIAL_TAG_BY_ALIAS = {
    alias.lower(): tag
    for tag, aliases in _MATERIAL_TAG_ALIASES.items()
    for alias in aliases
}
_MATERIAL_TAG_SCAN_RE = re.compile(
    r"(cloths?|fabric|textile|wool|leather|hide|metal(?:thick|thin)?|iron|steel|bronze|copper|silver|gold|wood|timber|branch|bark|stone|rock|marble|granite|slate|gravel|fur|hair|skin|bone|horn|tooth|claw|glass|rope|string|cord|crystal|gem|jewel|water|puddle|dirt|mud|sand|soil|grass|leaf|leaves|moss)",
    re.IGNORECASE,
)


def _strip_archive_model_variant_suffix(stem: str) -> str:
    normalized = str(stem or "").strip().lower()
    if not normalized:
        return ""
    non_sheath_suffixes = tuple(
        sorted((s for s in _MODEL_HASH_SUFFIXES[1:] if s != "_in"), key=len, reverse=True)
    )

    def _strip_non_sheath(value: str) -> str:
        while True:
            before = value
            for suffix in non_sheath_suffixes:
                if value.endswith(suffix) and len(value) > len(suffix):
                    value = value[: -len(suffix)]
                    break
            if value != before:
                continue
            stripped = _MODEL_NUMBERED_FAMILY_VARIANT_RE.sub("", value).strip()
            if stripped and stripped != value:
                value = stripped
                continue
            return value

    normalized = _strip_non_sheath(normalized)
    has_sheath = False
    if normalized.endswith("_in") and len(normalized) > 3:
        has_sheath = True
        normalized = _strip_non_sheath(normalized[:-3])
    stripped = _MODEL_TRAILING_LETTER_VARIANT_RE.sub("", normalized).strip()
    if stripped:
        normalized = stripped
    if has_sheath and normalized:
        normalized = f"{normalized}_in"
    return normalized or str(stem or "").strip().lower()


def _iter_archive_model_hash_candidate_bases(stem: str) -> Tuple[str, ...]:
    normalized = str(stem or "").strip().lower()
    if not normalized:
        return ()
    candidates: List[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = str(value or "").strip().lower()
        if value and value not in seen:
            candidates.append(value)
            seen.add(value)

    add(normalized)
    add(_strip_archive_model_variant_suffix(normalized))
    return tuple(candidates)


def _entry_package_group(entry: ArchiveEntry) -> str:
    return archive_entry_package_group(entry).lower()


def _find_archive_entry(entries: Sequence[ArchiveEntry], package_group: str, needle: str) -> Optional[ArchiveEntry]:
    normalized_group = str(package_group or "").strip().lower()
    normalized_needle = str(needle or "").strip().lower()
    if not normalized_group or not normalized_needle:
        return None
    for entry in entries:
        if _entry_package_group(entry) != normalized_group:
            continue
        if normalized_needle in entry.path.lower():
            return entry
    return None


def _collect_archive_item_index_sources(
    entries: Sequence[ArchiveEntry],
    *,
    stop_event: Optional[threading.Event] = None,
) -> _ArchiveItemIndexSources:
    sources = _ArchiveItemIndexSources()
    selected = resolve_item_data_sources(entries)
    sources.localization_entries = {language: entry for language, entry in selected.localizations.items()
                                    if language not in ITEM_NAME_EXCLUDED_LANGUAGES}
    for stem, body_field, header_field in (
        ("iteminfo", "iteminfo_entry", "iteminfo_header_entry"),
        ("equiptypeinfo", "equiptypeinfo_entry", "equiptypeinfo_header_entry"),
        ("stringinfo", "stringinfo_entry", "stringinfo_header_entry"),
        ("partprefabdyeslotinfo", "part_prefab_dye_slot_entry", None),
        ("materialmatchinfo", "material_match_entry", None),
    ):
        pair = selected.tables.get(stem)
        if pair:
            setattr(sources, body_field, pair[0])
            if header_field:
                setattr(sources, header_field, pair[1])
    for full_stem, pair in sorted(selected.tables.items()):
        if "." not in full_stem:
            continue
        base_stem, suffix = full_stem.split(".", 1)
        if base_stem not in ("iteminfo", "equiptypeinfo", "stringinfo", "partprefabdyeslotinfo"):
            continue
        layer = sources.dlc_layers.setdefault(suffix, {})
        layer[f"{base_stem}.bin"] = pair[0]
        if base_stem != "partprefabdyeslotinfo":
            layer[f"{base_stem}_header.bin"] = pair[1]
    models: Dict[str, ArchiveEntry] = {}
    icons: Dict[str, ArchiveEntry] = {}
    for index, entry in enumerate(entries):
        if index % 4096 == 0:
            raise_if_cancelled(stop_event)
        lower_path = entry.path.replace("\\", "/").lower()
        basename = os.path.basename(lower_path)
        stem = os.path.splitext(basename)[0]
        wants_model_hash = lower_path.endswith((".prefab", ".pac", ".pact"))
        wants_item_icon = lower_path.endswith(".dds") and (
            "itemicon" in lower_path
            or any(stem.startswith(prefix) for prefix in _ITEM_ICON_STEM_PREFIXES)
        )
        if not (wants_model_hash or wants_item_icon) or not selected.accepts(entry):
            continue
        target = models if wants_model_hash else icons
        previous = target.get(lower_path)
        if previous is None or selected.priority(entry) > selected.priority(previous):
            target[lower_path] = entry
    sources.model_entries = list(models.values())
    sources.icon_entries = list(icons.values())
    return sources


def _parse_archive_localization_entry(
    loc_entry: ArchiveEntry,
    *,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, str]:
    """Read a `.paloc` string table into `key -> text`.

    `paloc_format` owns this format: the record count is a footer, so a reader
    that walks the table can check it landed exactly on that count. The byte scan
    this replaced could not, and its "a key is 6-to-20 ASCII digits" filter dropped
    every non-numeric key -- 55,350 of 187,521 entries, all the quest and dialogue
    text. Item keys are numeric, so the Item Finder never saw the loss.
    """

    data, _decompressed, _note = read_archive_entry_data(loc_entry, stop_event=stop_event)
    raise_if_cancelled(stop_event)
    table = parse_paloc(data, name=str(getattr(loc_entry, "path", "") or ""))
    return {entry.key: entry.text for entry in table.entries}


def parse_archive_localization_strings(
    entries: Sequence[ArchiveEntry],
    *,
    table_name: str = "localizationstring_eng",
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, str]:
    language = str(table_name).removeprefix("localizationstring_").removesuffix(".paloc")
    loc_entry = resolve_item_data_sources(entries).localizations.get(language)
    if loc_entry is None:
        if on_log is not None:
            on_log(f"Item-name search: no active item localization table for {language}.")
        return {}

    return _parse_archive_localization_entry(loc_entry, stop_event=stop_event)


def _parse_archive_localization_tables_from_sources(
    sources: _ArchiveItemIndexSources,
    *,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, Dict[str, str]]:
    loc_tables: Dict[str, Dict[str, str]] = {}
    for language_code, loc_entry in sources.localization_entries.items():
        raise_if_cancelled(stop_event)
        try:
            table = _parse_archive_localization_entry(loc_entry, stop_event=stop_event)
        except RunCancelled:
            raise
        except Exception as exc:
            if on_log is not None:
                on_log(f"Item-name search: skipped {language_code}: {exc}")
            continue
        if table:
            loc_tables[language_code] = table
    return loc_tables


def parse_archive_localization_tables(
    entries: Sequence[ArchiveEntry],
    *,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, Dict[str, str]]:
    sources = _collect_archive_item_index_sources(entries, stop_event=stop_event)
    return _parse_archive_localization_tables_from_sources(
        sources,
        on_log=on_log,
        stop_event=stop_event,
    )


def _normalize_item_icon_model_stem(value: str) -> str:
    normalized = str(value or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    if normalized.endswith((".pac", ".prefab", ".pact")):
        normalized = os.path.splitext(normalized)[0]
    return normalized


def _record_stringinfo_icon_text(icon_hashes: Dict[int, str], text: str, stored_hash: int | None = None) -> None:
    lower_text = str(text or "").lower()
    prefix = next((value for value in _ITEM_ICON_STEM_PREFIXES if lower_text.startswith(value)), "")
    if not prefix:
        return
    model_stem = _normalize_item_icon_model_stem(text[len(prefix) :])
    if not model_stem.startswith("cd_"):
        return
    if stored_hash is not None:
        icon_hashes[int(stored_hash) & 0xFFFFFFFF] = model_stem
    icon_hashes[hashlittle(text.encode("utf-8", errors="ignore"), 0xC5EDE)] = model_stem
    icon_hashes[hashlittle(model_stem.encode("ascii", errors="ignore"), 0xC5EDE)] = model_stem


def _parse_stringinfo_model_icon_hashes_from_data(
    data: bytes,
    header_data: Optional[bytes] = None,
) -> Dict[int, str]:
    icon_hashes: Dict[int, str] = {}
    if header_data:
        try:
            from cdmw.core.stringinfo_table import parse_stringinfo

            for row in parse_stringinfo(data, header_data):
                _record_stringinfo_icon_text(icon_hashes, row.text, stored_hash=row.key)
            return icon_hashes
        except Exception:
            pass
    pos = 0
    while pos + 8 < len(data):
        slen = struct.unpack_from("<I", data, pos)[0]
        if 3 <= slen <= 180 and pos + 4 + slen + 4 <= len(data):
            raw = data[pos + 4 : pos + 4 + slen].rstrip(b"\x00")
            try:
                text = raw.decode("ascii")
            except UnicodeDecodeError:
                text = ""
            lower_text = text.lower()
            prefix = next((value for value in _ITEM_ICON_STEM_PREFIXES if lower_text.startswith(value)), "")
            if prefix:
                stored_hash = struct.unpack_from("<I", data, pos + 4 + slen)[0]
                _record_stringinfo_icon_text(icon_hashes, text, stored_hash=stored_hash)
            pos += 4 + slen + 8
            continue
        pos += 1
    return icon_hashes


def _parse_archive_stringinfo_model_icon_hashes(
    stringinfo_entry: Optional[ArchiveEntry],
    *,
    header_entry: Optional[ArchiveEntry] = None,
    stop_event: Optional[threading.Event] = None,
) -> Dict[int, str]:
    if stringinfo_entry is None:
        return {}
    data, _decompressed, _note = read_archive_entry_data(stringinfo_entry, stop_event=stop_event)
    header_data = (
        read_archive_entry_data(header_entry, stop_event=stop_event)[0]
        if header_entry is not None
        else None
    )
    return _parse_stringinfo_model_icon_hashes_from_data(data, header_data=header_data)


def _add_icon_path(index: Dict[str, List[str]], key: str, path: str) -> None:
    normalized_key = str(key or "").strip().lower()
    normalized_path = str(path or "").replace("\\", "/").strip()
    if not normalized_key or not normalized_path:
        return
    paths = index.setdefault(normalized_key, [])
    if normalized_path not in paths:
        paths.append(normalized_path)


def _build_archive_item_icon_path_index(icon_entries: Sequence[ArchiveEntry]) -> Dict[str, List[str]]:
    index: Dict[str, List[str]] = {}
    for entry in icon_entries:
        lower_path = entry.path.replace("\\", "/").lower()
        basename = lower_path.rsplit("/", 1)[-1]
        stem = os.path.splitext(basename)[0]
        model_stem = ""
        for prefix in _ITEM_ICON_STEM_PREFIXES:
            if stem.startswith(prefix):
                model_stem = _normalize_item_icon_model_stem(stem[len(prefix) :])
                break
        if not model_stem and "cd_" in stem:
            model_stem = _normalize_item_icon_model_stem(stem[stem.find("cd_") :])
        if not model_stem:
            continue
        for key in _iter_archive_model_hash_candidate_bases(model_stem):
            _add_icon_path(index, key, entry.path)
            for alias_stem in iter_archive_character_equipment_root_alias_stems(key):
                _add_icon_path(index, alias_stem, entry.path)
            for alias_stem in iter_archive_equipment_model_alias_stems(key):
                _add_icon_path(index, alias_stem, entry.path)
    return index


def _canonical_material_tag(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())
    if not normalized:
        return ""
    if normalized in _MATERIAL_TAG_BY_ALIAS:
        return _MATERIAL_TAG_BY_ALIAS[normalized]
    for match in _MATERIAL_TAG_SCAN_RE.finditer(normalized):
        alias = re.sub(r"[^a-z0-9]+", "", match.group(0).lower())
        tag = _MATERIAL_TAG_BY_ALIAS.get(alias)
        if tag:
            return tag
    return ""


def _iter_length_prefixed_ascii_strings(data: bytes) -> Tuple[Tuple[int, str], ...]:
    strings: List[Tuple[int, str]] = []
    pos = 0
    while pos + 8 <= len(data):
        slen = struct.unpack_from("<I", data, pos)[0]
        if 3 <= slen <= 260 and pos + 4 + slen <= len(data):
            raw = data[pos + 4 : pos + 4 + slen].rstrip(b"\x00")
            if raw and all(value in (9, 10, 13) or 0x20 <= value <= 0x7E for value in raw):
                try:
                    text = raw.decode("ascii").strip()
                except UnicodeDecodeError:
                    text = ""
                if text and any(char.isalpha() for char in text):
                    strings.append((pos, text))
                    pos += 4 + slen
                    continue
        pos += 1
    return tuple(strings)


def _add_material_index_value(index: Dict[str, List[str]], key: str, tags: Sequence[str]) -> None:
    normalized_key = str(key or "").replace("\\", "/").strip().lower()
    if not normalized_key:
        return
    values = index.setdefault(normalized_key, [])
    for tag in tags:
        normalized_tag = _canonical_material_tag(tag) or str(tag or "").strip().lower()
        if normalized_tag and normalized_tag not in values:
            values.append(normalized_tag)


def _parse_part_prefab_dye_slot_material_index_data(data: bytes) -> Dict[str, Tuple[str, ...]]:
    strings = _iter_length_prefixed_ascii_strings(data)
    index: Dict[str, List[str]] = {}
    record_values: List[str] = []

    def model_asset_path(value: str) -> str:
        normalized = str(value or "").replace("\\", "/").strip()
        lower = normalized.lower()
        for suffix in (".pamlod", ".prefab", ".pac", ".pam"):
            marker = lower.find(suffix)
            if marker >= 0 and "/" in lower[: marker + len(suffix)]:
                return normalized[: marker + len(suffix)]
        return ""

    def flush_for_path(path: str) -> None:
        normalized_path = model_asset_path(path)
        if not normalized_path:
            return
        tags: List[str] = []
        for value in (*record_values, normalized_path):
            tag = _canonical_material_tag(value)
            if tag and tag not in tags:
                tags.append(tag)
        if not tags:
            return
        basename = os.path.basename(normalized_path).lower()
        stem = os.path.splitext(basename)[0]
        for key in (normalized_path, basename, stem):
            _add_material_index_value(index, key, tags)
        for alias_stem in iter_archive_character_equipment_root_alias_stems(stem):
            _add_material_index_value(index, alias_stem, tags)
            _add_material_index_value(index, alias_stem + ".pac", tags)
        for alias_stem in iter_archive_equipment_model_alias_stems(stem):
            _add_material_index_value(index, alias_stem, tags)
            _add_material_index_value(index, alias_stem + ".pac", tags)

    for _offset, text in strings:
        normalized = text.replace("\\", "/").strip()
        asset_path = model_asset_path(normalized)
        if asset_path:
            flush_for_path(asset_path)
            record_values = []
            continue
        if len(record_values) < 48:
            record_values.append(normalized)
        else:
            record_values = record_values[-32:] + [normalized]
    return {key: tuple(values) for key, values in index.items() if values}


def _parse_archive_part_prefab_dye_slot_material_index(
    entry: Optional[ArchiveEntry],
    *,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, Tuple[str, ...]]:
    if entry is None:
        return {}
    data, _decompressed, _note = read_archive_entry_data(entry, stop_event=stop_event)
    return _parse_part_prefab_dye_slot_material_index_data(data)


def _material_tags_for_model_names(
    model_names: Sequence[str],
    material_tag_index: Mapping[str, Sequence[str]],
) -> Tuple[str, ...]:
    tags: List[str] = []
    seen: set[str] = set()
    for raw_name in model_names:
        normalized = str(raw_name or "").replace("\\", "/").strip().lower()
        if not normalized:
            continue
        basename = os.path.basename(normalized)
        stem = os.path.splitext(basename)[0]
        candidates = [normalized, basename, stem]
        candidates.extend(iter_archive_character_equipment_root_alias_stems(stem))
        candidates.extend(iter_archive_equipment_model_alias_stems(stem))
        for candidate in candidates:
            for tag in material_tag_index.get(candidate, ()):
                canonical = _canonical_material_tag(tag) or str(tag or "").strip().lower()
                if canonical and canonical not in seen:
                    seen.add(canonical)
                    tags.append(canonical)
    return tuple(tags)


def _material_evidence_for_item(
    item: ArchiveItemRecord,
    material_tags: Sequence[str],
) -> Tuple[TableEvidenceRecord, ...]:
    if not material_tags:
        return ()
    target_models = tuple(dict.fromkeys((*item.pac_files, *item.model_stems)))[:4]
    target_suffix = f" via {', '.join(target_models)}" if target_models else ""
    return tuple(
        TableEvidenceRecord(
            "PartPrefabDyeSlotInfo",
            "_subMeshList",
            f"{tag}{target_suffix}",
            "material_slot_tag",
            confidence="part_prefab_dye_slot_material_hint",
            note="Recovered from model/submesh dye-slot material labels.",
        )
        for tag in material_tags[:8]
    )


def _item_model_semantic_tokens(value: str) -> frozenset[str]:
    separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(value or "").strip())
    return frozenset(
        token
        for token in re.findall(r"[a-z0-9]+", separated.lower())
        if len(token) >= 4 and not token.isdigit() and token not in _ITEM_MODEL_GENERIC_TOKENS
    )


def _item_icon_model_reference_is_compatible(
    internal_name: str,
    model_stem: str,
    display_name: str = "",
) -> bool:
    normalized_internal = " ".join(
        value for value in (str(internal_name or "").strip().lower(), str(display_name or "").strip().lower()) if value
    )
    normalized_model = str(model_stem or "").strip().lower()
    if not normalized_internal or not normalized_model:
        return False
    if any(
        internal_token in normalized_internal and model_token in normalized_model
        for internal_token, model_token in _ITEM_ICON_MODEL_COMPATIBILITY_TOKENS
    ):
        return True
    internal_tokens = _item_model_semantic_tokens(normalized_internal)
    model_tokens = _item_model_semantic_tokens(normalized_model)
    if internal_tokens & model_tokens:
        return True
    return any(
        min(len(internal_token), len(model_token)) >= 6
        and (internal_token in model_token or model_token in internal_token)
        for internal_token in internal_tokens
        for model_token in model_tokens
    )


def _read_iteminfo_localization_id(data: bytes, offset: int, record_end: int) -> str:
    if offset < 0 or offset + 4 > record_end:
        return ""
    loc_len = struct.unpack_from("<I", data, offset)[0]
    if not (5 < loc_len < 25 and offset + 4 + loc_len <= record_end):
        return ""
    loc_bytes = data[offset + 4 : offset + 4 + loc_len]
    if not all(0x30 <= value <= 0x39 for value in loc_bytes):
        return ""
    return loc_bytes.decode("ascii")


def _iteminfo_localization_id_candidates(data: bytes, marker_offset: int, record_end: int) -> Tuple[str, ...]:
    expected = marker_offset + 18
    scan_start = marker_offset + len(_ITEMINFO_MARKER)
    scan_end = min(record_end, marker_offset + _ITEMINFO_LOCALIZATION_SCAN_BYTES)
    candidates: List[str] = []
    seen: set[str] = set()

    def add_at(offset: int) -> None:
        value = _read_iteminfo_localization_id(data, offset, scan_end)
        if value and value not in seen:
            candidates.append(value)
            seen.add(value)

    add_at(expected)
    max_distance = max(expected - scan_start, scan_end - expected)
    for distance in range(1, max_distance + 1):
        if expected - distance >= scan_start:
            add_at(expected - distance)
        if expected + distance < scan_end:
            add_at(expected + distance)
    return tuple(candidates)


def _parse_archive_iteminfo_data_by_marker(
    data: bytes,
    loc_tables: Mapping[str, Mapping[str, str]],
    *,
    icon_model_hashes: Optional[Mapping[int, str]] = None,
    stop_event: Optional[threading.Event] = None,
) -> List[ArchiveItemRecord]:
    """Locate rows by scanning for a byte marker.

    This recovers 4,142 of the 6,508 shipped rows because the marker is a fragment
    of the display-name sub-record rather than a record header, so any row whose
    surrounding bytes differ is invisible. It survives only for archives that ship
    no `.pabgh` companion, and says so in the log when it runs.
    """

    items: List[ArchiveItemRecord] = []
    seen_ids: set[int] = set()
    idx = 0
    while True:
        raise_if_cancelled(stop_event)
        pos = data.find(_ITEMINFO_MARKER, idx)
        if pos == -1:
            break
        idx = pos + len(_ITEMINFO_MARKER)
        null_pos = pos

        name_start = null_pos
        while name_start > 0 and 0x21 <= data[name_start - 1] <= 0x7E:
            name_start -= 1
            if null_pos - name_start > 150:
                break
        if null_pos - name_start < 3 or name_start < 8:
            continue

        name = data[name_start:null_pos].decode("ascii", errors="replace")
        if not _ITEM_INTERNAL_NAME_RE.match(name):
            continue
        try:
            name_len = struct.unpack_from("<I", data, name_start - 4)[0]
            item_id = struct.unpack_from("<I", data, name_start - 8)[0]
        except struct.error:
            continue
        if name_len not in (len(name), len(name) + 1):
            continue
        if item_id < 100 or item_id > 100_000_000 or item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        next_record_pos = data.find(_ITEMINFO_MARKER, idx)
        record_end = min(len(data), next_record_pos if next_record_pos != -1 else len(data))
        localization_ids = _iteminfo_localization_id_candidates(data, pos, record_end)
        loc_id = next(
            (
                candidate
                for candidate in localization_ids
                if any(str(table.get(candidate, "") or "").strip() for table in loc_tables.values())
            ),
            localization_ids[0] if localization_ids else "",
        )

        localized_names: List[str] = []
        seen_names: set[str] = set()
        if loc_id:
            for _language_code, table in loc_tables.items():
                localized_name = str(table.get(loc_id, "") or "").strip()
                normalized_name = localized_name.casefold()
                if localized_name and normalized_name not in seen_names:
                    localized_names.append(localized_name)
                    seen_names.add(normalized_name)
        display_name = ""
        if loc_id:
            display_name = str(loc_tables.get("eng", {}).get(loc_id, "") or "").strip()

        prefab_hashes: List[int] = []
        seen_prefab_hashes: set[int] = set()
        search_end = min(record_end, pos + _ITEMINFO_PREFAB_SCAN_BYTES)
        scan = pos + len(_ITEMINFO_MARKER)
        while scan + 15 < search_end and len(prefab_hashes) < _ITEMINFO_MAX_PREFAB_HASHES:
            if data[scan] not in {0x0E, 0x0F, 0x10}:
                scan += 1
                continue
            count1 = struct.unpack_from("<I", data, scan + 3)[0]
            count2 = struct.unpack_from("<I", data, scan + 7)[0]
            list_end = scan + 11 + count2 * 4
            if not (
                0 < count1 <= _ITEMINFO_MAX_PREFAB_LIST_COUNT
                and 0 < count2 <= _ITEMINFO_MAX_PREFAB_LIST_COUNT
                and list_end <= search_end
            ):
                scan += 1
                continue
            for hash_index in range(count2):
                value = struct.unpack_from("<I", data, scan + 11 + hash_index * 4)[0]
                if value and value not in seen_prefab_hashes:
                    prefab_hashes.append(value)
                    seen_prefab_hashes.add(value)
            scan = list_end

        model_stems: List[str] = []
        if icon_model_hashes:
            icon_search_end = min(
                len(data),
                next_record_pos if next_record_pos != -1 else pos + 2500,
                pos + 2500,
            )
            for scan in range(pos, max(pos, icon_search_end - 3)):
                value = struct.unpack_from("<I", data, scan)[0]
                model_stem = _normalize_item_icon_model_stem(icon_model_hashes.get(value, ""))
                if (
                    model_stem
                    and model_stem not in model_stems
                    and _item_icon_model_reference_is_compatible(name, model_stem, display_name)
                ):
                    model_stems.append(model_stem)

        table_evidence = build_item_table_evidence(
            item_id=item_id,
            internal_name=name,
            display_name=display_name,
            localized_names=tuple(localized_names),
            prefab_hashes=tuple(prefab_hashes),
            model_stems=tuple(model_stems),
        )
        items.append(
            ArchiveItemRecord(
                item_id=item_id,
                internal_name=name,
                display_name=display_name,
                localized_names=tuple(localized_names),
                prefab_hashes=prefab_hashes,
                model_stems=model_stems,
                table_evidence=table_evidence,
            )
        )

    return items


def _iteminfo_row_internal_name(row: bytes, expected_key: int | None = None) -> str:
    """Read the row's own name field, which follows the repeated primary key."""

    if len(row) < 8:
        return ""
    at = 4
    legacy_length = struct.unpack_from("<I", row, 4)[0]
    if expected_key is not None and (struct.unpack_from("<I", row)[0] != expected_key
            or not 0 < legacy_length <= 256 or 8 + legacy_length > len(row)):
        length = struct.unpack_from("<I", row)[0]
        if not 0 < length <= 256 or 8 + length > len(row) or struct.unpack_from("<I", row, 4 + length)[0] != expected_key:
            raise ValueError("Named table row does not repeat its directory key.")
        at = 0
    length = struct.unpack_from("<I", row, at)[0]
    if length <= 0 or length > 256 or 8 + length > len(row):
        return ""
    raw = row[at + 4 : at + 4 + length].split(b"\x00", 1)[0]
    return raw.decode("ascii", errors="replace")


def _iteminfo_sub_record_key(row: bytes, tag: bytes) -> str:
    """Read a localization key out of an inline `07 7x 00 00 00` sub-record.

    The shape is `tag, u32 repeat-key, u32 length, ascii`. The repeat-key restates
    the row's own primary key, so the tag is safe to search for inside a row span.
    """

    at = row.find(tag)
    if at < 0:
        return ""
    cursor = at + len(tag)
    if cursor + 8 > len(row):
        return ""
    length = struct.unpack_from("<I", row, cursor + 4)[0]
    if length <= 0 or length > 64 or cursor + 8 + length > len(row):
        return ""
    raw = row[cursor + 8 : cursor + 8 + length].split(b"\x00", 1)[0]
    return raw.decode("ascii", errors="replace").strip()


def _parse_equip_type_names(data: bytes, header_data: bytes) -> Dict[int, str]:
    """`hash -> equip slot name` from EquipTypeInfo.

    113 rows, each a hash key and the slot's name. Items reference the slot by
    that hash. Every key is above 2^24, which is what makes a match meaningful:
    a value equal to one is that key rather than an ordinary small integer.
    """

    names: Dict[int, str] = {}
    try:
        table = parse_pabgh_table(header_data, payload=data)
    except Exception:
        return names
    for row, start, end in table.row_spans(len(data)):
        if table.key_layout == "indexed":
            name = str(row.string_key or "").strip()
        else:
            try:
                name = _iteminfo_row_internal_name(data[start:end], int(row.row_id))
            except ValueError:
                name = str(row.string_key or "").strip()
        if name:
            names[int(row.row_id)] = name
    return names


def _iteminfo_row_equip_type(row: bytes, equip_type_names: Mapping[int, str]) -> str:
    """The slot named by this row, when it names exactly one.

    Two candidates means the field position is not established for this row, and
    a guess would be indistinguishable from a fact once it reaches the UI.
    """

    at = row.find(_ITEMINFO_NAME_KEY_TAG)
    if at >= 0 and at + 13 <= len(row):
        length = struct.unpack_from("<I", row, at + 9)[0]
        end = at + 13 + length
        if 0 < length <= 64 and end + 8 <= len(row) and row[end:end + 4] == b"\0" * 4:
            return equip_type_names.get(struct.unpack_from("<I", row, end + 4)[0], "")
    candidates: List[str] = []
    for offset in range(0, max(0, len(row) - 3)):
        name = equip_type_names.get(struct.unpack_from("<I", row, offset)[0])
        if name and name not in candidates:
            candidates.append(name)
            if len(candidates) > 1:
                return ""
    return candidates[0] if candidates else ""


def _parse_archive_iteminfo_rows(
    data: bytes,
    header_data: bytes,
    loc_tables: Mapping[str, Mapping[str, str]],
    *,
    icon_model_hashes: Optional[Mapping[int, str]] = None,
    equip_type_names: Optional[Mapping[int, str]] = None,
    prefab_names: Optional[Mapping[int, str]] = None,
    stop_event: Optional[threading.Event] = None,
) -> List[ArchiveItemRecord]:
    """Read item rows using the `.pabgh` row directory for exact boundaries.

    Every row's span, primary key, internal name, display-name key, and description
    key come from the file rather than from a scan, so recall is the row count.
    """

    table = parse_pabgh_table(header_data, payload=data)
    items: List[ArchiveItemRecord] = []
    seen_ids: set[int] = set()
    for row, start, end in table.row_spans(len(data)):
        raise_if_cancelled(stop_event)
        item_id = int(row.row_id)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        row_bytes = data[start:end]
        if table.key_layout == "indexed":
            name = str(row.string_key or "").strip()
            prefab_scan_start = 8
        else:
            try:
                name = _iteminfo_row_internal_name(row_bytes, item_id)
            except ValueError:
                name = str(row.string_key or "").strip()
            prefab_scan_start = 8 + len(name)

        name_key = _iteminfo_sub_record_key(row_bytes, _ITEMINFO_NAME_KEY_TAG)
        description_key = _iteminfo_sub_record_key(row_bytes, _ITEMINFO_DESCRIPTION_KEY_TAG)

        localized_names: List[str] = []
        seen_names: set[str] = set()
        if name_key:
            for _language_code, table_rows in loc_tables.items():
                localized_name = str(table_rows.get(name_key, "") or "").strip()
                normalized_name = localized_name.casefold()
                if localized_name and normalized_name not in seen_names:
                    localized_names.append(localized_name)
                    seen_names.add(normalized_name)
        display_name = ""
        if name_key:
            display_name = str(loc_tables.get("eng", {}).get(name_key, "") or "").strip()
        description = ""
        if description_key:
            description = str(loc_tables.get("eng", {}).get(description_key, "") or "").strip()

        prefab_hashes: List[int] = []
        seen_prefab_hashes: set[int] = set()
        scan = 0
        while scan + 15 < len(row_bytes) and len(prefab_hashes) < _ITEMINFO_MAX_PREFAB_HASHES:
            if row_bytes[scan] not in {0x0E, 0x0F, 0x10}:
                scan += 1
                continue
            count1 = struct.unpack_from("<I", row_bytes, scan + 3)[0]
            count2 = struct.unpack_from("<I", row_bytes, scan + 7)[0]
            list_end = scan + 11 + count2 * 4
            if not (
                0 < count1 <= _ITEMINFO_MAX_PREFAB_LIST_COUNT
                and 0 < count2 <= _ITEMINFO_MAX_PREFAB_LIST_COUNT
                and list_end <= len(row_bytes)
            ):
                scan += 1
                continue
            for hash_index in range(count2):
                value = struct.unpack_from("<I", row_bytes, scan + 11 + hash_index * 4)[0]
                if value and value not in seen_prefab_hashes:
                    prefab_hashes.append(value)
                    seen_prefab_hashes.add(value)
            scan = list_end

        model_stems: List[str] = []
        if prefab_names is not None:
            # Current rows include transforms before each list. Join only actual
            # StringInfo keys that also name archived prefabs; never small integers.
            prefab_hashes = list(dict.fromkeys(
                value for scan in range(min(prefab_scan_start, len(row_bytes)), max(min(prefab_scan_start, len(row_bytes)), len(row_bytes) - 3))
                if (value := struct.unpack_from("<I", row_bytes, scan)[0]) in prefab_names
            ))
        if icon_model_hashes:
            for scan in range(0, max(0, len(row_bytes) - 3)):
                value = struct.unpack_from("<I", row_bytes, scan)[0]
                model_stem = _normalize_item_icon_model_stem(icon_model_hashes.get(value, ""))
                if (
                    model_stem
                    and model_stem not in model_stems
                    and _item_icon_model_reference_is_compatible(name, model_stem, display_name)
                ):
                    model_stems.append(model_stem)

        equip_type = (
            _iteminfo_row_equip_type(row_bytes, equip_type_names)
            if equip_type_names
            else ""
        )

        table_evidence = build_item_table_evidence(
            item_id=item_id,
            internal_name=name,
            display_name=display_name,
            localized_names=tuple(localized_names),
            prefab_hashes=tuple(prefab_hashes),
            model_stems=tuple(model_stems),
            equip_type=equip_type,
        )
        items.append(
            ArchiveItemRecord(
                item_id=item_id,
                internal_name=name,
                display_name=display_name,
                description=description,
                equip_type=equip_type,
                localized_names=tuple(localized_names),
                prefab_hashes=prefab_hashes,
                model_stems=model_stems,
                table_evidence=table_evidence,
            )
        )
    return items


def _parse_archive_equip_type_names(
    equip_entry: Optional[ArchiveEntry],
    header_entry: Optional[ArchiveEntry],
    *,
    stop_event: Optional[threading.Event] = None,
) -> Dict[int, str]:
    if equip_entry is None or header_entry is None:
        return {}
    try:
        data, _decompressed, _note = read_archive_entry_data(equip_entry, stop_event=stop_event)
        header_data, _hdec, _hnote = read_archive_entry_data(header_entry, stop_event=stop_event)
    except RunCancelled:
        raise
    except Exception:
        return {}
    return _parse_equip_type_names(data, header_data)


def _parse_archive_iteminfo_entry(
    item_entry: ArchiveEntry,
    loc_tables: Mapping[str, Mapping[str, str]],
    *,
    header_entry: Optional[ArchiveEntry] = None,
    icon_model_hashes: Optional[Mapping[int, str]] = None,
    equip_type_names: Optional[Mapping[int, str]] = None,
    prefab_names: Optional[Mapping[int, str]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> List[ArchiveItemRecord]:
    data, _decompressed, _note = read_archive_entry_data(item_entry, stop_event=stop_event)
    if header_entry is not None:
        header_data, _header_decompressed, _header_note = read_archive_entry_data(
            header_entry,
            stop_event=stop_event,
        )
        try:
            return _parse_archive_iteminfo_rows(
                data,
                header_data,
                loc_tables,
                icon_model_hashes=icon_model_hashes,
                equip_type_names=equip_type_names,
                prefab_names=prefab_names,
                stop_event=stop_event,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            if on_log is not None:
                on_log(
                    "Item-name search: the iteminfo.pabgh row directory could not be read "
                    f"({exc}); falling back to the marker scan, which finds fewer items."
                )
    elif on_log is not None:
        on_log(
            "Item-name search: iteminfo.pabgh was not found beside iteminfo.pabgb; "
            "falling back to the marker scan, which finds fewer items."
        )
    return _parse_archive_iteminfo_data_by_marker(
        data,
        loc_tables,
        icon_model_hashes=icon_model_hashes,
        stop_event=stop_event,
    )


def parse_archive_iteminfo(
    entries: Sequence[ArchiveEntry],
    loc_tables: Mapping[str, Mapping[str, str]],
    *,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> List[ArchiveItemRecord]:
    sources = _collect_archive_item_index_sources(entries, stop_event=stop_event)
    item_entry = sources.iteminfo_entry
    if item_entry is None:
        if on_log is not None:
            on_log("Item-name search: no complete ItemInfo table was found.")
        return []

    return _parse_archive_iteminfo_entry(
        item_entry,
        loc_tables,
        header_entry=sources.iteminfo_header_entry,
        on_log=on_log,
        stop_event=stop_event,
    )


def _build_archive_model_hash_table_from_entries(entries: Sequence[ArchiveEntry]) -> Dict[int, str]:
    hash_to_name: Dict[int, str] = {}
    for entry in entries:
        lower_path = entry.path.lower()
        if not lower_path.endswith((".prefab", ".pac", ".pact")):
            continue
        base = os.path.splitext(os.path.basename(lower_path))[0]
        for candidate_base in _iter_archive_model_hash_candidate_bases(base):
            for suffix in _MODEL_HASH_SUFFIXES:
                name = candidate_base + suffix
                hash_to_name.setdefault(hashlittle(name.encode("ascii"), 0xC5EDE), name)
    return hash_to_name


def build_archive_model_hash_table(entries: Sequence[ArchiveEntry]) -> Dict[int, str]:
    sources = _collect_archive_item_index_sources(entries)
    return _build_archive_model_hash_table_from_entries(sources.model_entries)


def _add_display_name(display_names: Dict[str, str], base: str, display_name: str) -> None:
    normalized_base = str(base or "").strip().lower()
    normalized_name = str(display_name or "").strip()
    if not normalized_base or not normalized_name:
        return
    existing_display = display_names.get(normalized_base, "")
    if not existing_display:
        display_names[normalized_base] = normalized_name
    elif normalized_name not in existing_display.split(" / "):
        display_names[normalized_base] = f"{existing_display} / {normalized_name}"


_DISPLAY_VARIANT_SUFFIX_RE = re.compile(r"(?:\s*\(\+\d+\)|\s+\+\d+)$")
_INTERNAL_VARIANT_SUFFIX_RE = re.compile(r"(?:_?\+\d+|_lv\d+|_level\d+|_grade\d+)$", re.IGNORECASE)


def _catalog_display_base(display_name: str) -> str:
    normalized = str(display_name or "").strip()
    return _DISPLAY_VARIANT_SUFFIX_RE.sub("", normalized).strip() or normalized


def _catalog_internal_base(internal_name: str) -> str:
    normalized = str(internal_name or "").strip().lower()
    return _INTERNAL_VARIANT_SUFFIX_RE.sub("", normalized).strip("_") or normalized


def _friendly_internal_item_name(internal_name: str) -> str:
    text = _INTERNAL_VARIANT_SUFFIX_RE.sub("", str(internal_name or "")).strip("_")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text or ""))
    text = re.sub(r"[_\-]+", " ", text)
    text = re.sub(r"\b(?:item|abyssreward|reward|equip|equipment)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return str(internal_name or "").strip() or "Unnamed asset"
    return " ".join(part[:1].upper() + part[1:] for part in text.split())


def _catalog_text_matches_any(text: str, tokens: Sequence[str]) -> bool:
    raw_text = str(text or "").lower()
    normalized_text = " " + re.sub(r"[^a-z0-9]+", " ", raw_text).strip() + " "
    compact_text = re.sub(r"[^a-z0-9]+", "", raw_text)
    for token in tokens:
        raw_token = str(token or "").strip().lower()
        if not raw_token:
            continue
        if "_" in raw_token or raw_token.startswith("_") or raw_token.endswith("_"):
            if raw_token in raw_text:
                return True
            continue
        normalized_token = re.sub(r"[^a-z0-9]+", " ", raw_token).strip()
        if normalized_token and f" {normalized_token} " in normalized_text:
            return True
        compact_token = re.sub(r"[^a-z0-9]+", "", raw_token)
        if len(compact_token) >= 7 and compact_token in compact_text:
            return True
    return False


def _classify_item_definition(internal_name: str, equip_type: str) -> Optional[Tuple[str, str]]:
    """Prefer the item's own definition over translated names and linked assets.

    Keep these rules in sync with ArchiveItemCatalog.ClassifyDefinition in Full.
    A recipe for a cannon, a ship ornament and a cannon occupy different groups.
    """
    name = internal_name.lower()
    slot = equip_type.lower()
    # Socket gear can carry an equipment-slot hint without being wearable armor.
    if name.startswith("item_skill_abyssgear_"):
        return "Progression / Reward", "Skill"
    if name.startswith("item_stat_abyssgear_"):
        return "Progression / Reward", "Stat"
    ship_slots = {
        "shipsail": "Sails", "shipfigurehead": "Figureheads", "shipstern": "Sterns",
        "shipcannon": "Cannons", "shipbowcannon": "Cannons",
        "turtleshipbowcannon": "Cannons", "ghostshipbowcannon": "Cannons",
        "shipteleporter": "Teleporters",
    }
    if slot in ship_slots:
        return "Ships", ship_slots[slot]
    for category, group, slots in (
        ("Armor", "Head", ("helm",)),
        ("Armor", "Face", ("mask",)),
        ("Armor", "Body", ("upperbody",)),
        ("Armor", "Hands", ("hand", "gauntlet")),
        ("Armor", "Feet", ("foot",)),
        ("Armor", "Back / Cloak", ("cloak",)),
        ("Accessory", "Ring", ("ring",)),
        ("Accessory", "Earrings", ("earring",)),
        ("Accessory", "Necklace", ("necklace",)),
        ("Accessory", "Belt / Band", ("bracelet",)),
        ("Accessory", "Other Accessory", ("glass",)),
        ("Weapon", "Sword", ("onehandsword", "twohandsword", "twohandgiantsword")),
        ("Weapon", "Shield", ("onehandshield", "onehandshieldright", "onehandtowershield")),
        ("Weapon", "Dagger / Rapier", ("onehanddagger", "onehandrapier")),
        ("Weapon", "Axe / Mace / Hammer", ("onehandaxe", "twohandaxe", "onehandmace", "twohandhammer", "twohandwarhammer")),
        ("Weapon", "Polearm / Spear", ("twohandspear", "twohandhalberd", "twohandpike")),
        ("Weapon", "Bow / Crossbow", ("onehandbow", "onehandcrossbow")),
        ("Weapon", "Firearm", ("onehandcannon", "twohandcannon", "onehandmusket", "onehandpistol", "onehandshotgun", "onehandspeargun", "twohandblowpipe")),
        ("Weapon", "Fist / Martial", ("onehandfist",)),
        ("Weapon", "Wand / Fan", ("onehandfan", "toolpriestwandbig")),
        ("Tool", "Backpack / Pack", ("backpack",)),
        ("Tool", "Light / Lantern", ("lantern", "onehandtorch")),
        ("Tool", "Fishing", ("toolfishingrod",)),
        ("Tool", "Gathering Tool", ("onehanddrill", "onehandsaw", "toolaxe", "toolpickaxe", "toolhoe", "toolsaw", "toolshovel", "toolsythe", "toolhayfork")),
        ("Mount / Pet", "Mount Gear", ("specialvehiclearmor", "dragonarmor")),
    ):
        if slot in slots:
            return category, group
    if slot.startswith("horse"):
        return "Mount / Pet", "Horse Gear"
    if slot.startswith("pet"):
        return "Mount / Pet", "Pet Gear"
    if slot.startswith(("robot", "wagon")):
        return "Mount / Pet", "Vehicle Gear"
    if slot.startswith("tool"):
        return "Tool", "Hand Tool"

    if name.startswith("recipe_"):
        if name.startswith("recipe_riding_") and "ship" in name:
            return "Ships", "Blueprint Parts" if re.search(r"_(?:i|ii|iii|iv)$", name) else "Ship Blueprints"
        if re.match(r"recipe_item_(?:small|big|huge|turtle)?ship_", name):
            return "Ships", "Equipment Blueprints"
        return "Crafting / Recipe", "Recipe Book"
    if name.startswith("essence_riding_") and "ship" in name:
        return "Ships", "Ship Materials"
    if name.startswith("trade_"):
        return "Trade Goods", "Packaged Cargo" if name.endswith("_packedinvehicle") else "Trade Goods"
    if name.startswith(("item_set_", "dropitem_", "item_abyssgear_recipe_box_")):
        return "Progression / Reward", "Reward"
    if name.startswith("capsule_riding_"):
        return "Mount / Pet", "Vehicle"
    if name.startswith("enhanced_handcannon_"):
        return "Material", "Upgrade Material"
    if name.startswith("item_skill_"):
        return "Progression / Reward", "Skill"
    if name.startswith("gimmick_cart_"):
        return "Mount / Pet", "Vehicle"
    if name.startswith("visione_chip_"):
        return "Quest / Document", "Memory Fragment"
    if name.startswith("management_reward_"):
        return "Progression / Reward", "Reward"
    if name.startswith(("book_", "quest_book_")):
        return "Quest / Document", "Book / Diary"
    if name.startswith(("paper_", "letter_", "noticepaper_", "quest_wantedpaper_", "demeniss_paper_")):
        return "Quest / Document", "Document"
    if name.startswith(("food_", "gimbap_", "abalone_porridge", "parboiled_seafood", "cheese_grilledclams", "grilledclams", "jellyfish_salad", "shortneckclam_noodlesoup", "mussel_soup", "seapineapple_bibimbap", "seastring_seasoned", "seaweed_soup", "item_chocolate_")):
        return "Consumable", "Food / Drink"
    if name.startswith("item_rare_collect_"):
        if any(token in name for token in ("coral", "starfish")):
            return "Material", "Sea Life"
        if any(token in name for token in ("abalone", "conch", "mussel", "scallop", "seapineapple", "seaurchin", "sea_", "seacucumber", "seasquirt", "shortneckclam", "penshell")):
            return "Consumable", "Food / Drink"
    if name in ("item_mecoptera", "item_hercules_beetle", "item_eupatorus_beetle", "item_hydrothermal_snail"):
        return "Material", "Sea Life" if "snail" in name else "Insects"
    if name in ("malachite", "manganese", "hydrothermalmineral", "item_dropset_collect_manganese"):
        return "Material", "Ore / Metal"
    if name in ("obsidian", "item_natural_pearl"):
        return "Material", "Crystal / Gem"
    if name in ("ambergris", "giant_jellyfish_skin"):
        return "Material", "Creature Part"
    if name == "desert_shinystone_01":
        return "Tool", "Light / Lantern"
    if name == "item_festival_firework_01":
        return "Tool", "Throwable / Utility"
    if name == "destroyed_mechanism":
        return "Gimmick / Interactive", "Machine Part"
    if name == "snakerelic_0001":
        return "Item", "Relic"

    # These are placeable objects; their wood, stone, clothing or animal words
    # describe the prop, not an inventory material or a wearable equip slot.
    housing = name.startswith(("item_in_", "item_me_00_str_", "background_", "backgroundcd_", "collection_", "tent_", "item_tent_", "wood_tower_", "hellhound_wood_tower_", "gimmick_tower_", "gimmick_spot_wolfrider_watchtower_", "gimmick_tent_", "flag_graymane_", "item_lamp_", "lamp_", "troll_lamp_", "troll_academy_stand_lamp_", "item_straw_", "item_background_", "item_festival_", "item_cd_", "item_basecamp_", "item_carpenter_", "item_animal_feedstock_", "item_marnigolem_scarecrow_", "item_farm_fan_", "item_mantlet_", "item_barricade_", "item_product_prop_", "item_kusunsla_", "item_switch_firebellows_", "item_troll_academy_torchlight_", "item_gimmick_box_", "item_gimmick_breakable_", "item_gimmick_in_", "item_gimmick_craft_", "item_gimmick_graymane_wood_totem_", "item_gimmick_jail_", "item_gimmick_management_", "item_gimmick_lamp_", "item_gimmick_tool_windmill_", "item_gimmick_tower_", "item_gimmick_wood_bench_", "item_gimmick_island_warehouse_", "item_gimmick_tool_scarecrow_", "item_gimmick_tool_dryingstand_", "item_gimmick_tool_automata_", "item_gimmick_toilet_")) or "_housing" in name
    if housing:
        if any(token in name for token in ("tent", "shade", "stable", "gazebo", "cliff", "attachbuilding", "sawmill_000", "tower", "windmill")):
            return "Housing / Prop", "Buildings / Tents"
        if any(token in name for token in ("door", "window", "fence", "gate", "barricade", "mantlet")):
            return "Housing / Prop", "Doors / Windows / Fences"
        if any(token in name for token in ("bookcase", "cabinet", "closet", "chair", "table", "bed", "shelf", "bench", "desk", "carpenter")):
            return "Housing / Prop", "Furniture"
        if any(token in name for token in ("chest", "box", "barrel", "crate", "storage", "farm_attach_")):
            return "Housing / Prop", "Container"
        return "Housing / Prop", "Decor"
    return None


# Ammunition has no equip slot, so it is recognised by its internal name or by
# the game's arrow model code ("cd_phm_04_arw_0007"). Display names are not
# used: "Blinding Arrow" is also a faction. Keep in sync with ArchiveItemCatalog.cs.
_AMMUNITION_NAME_TOKENS = ("arrow", "arrows", "ammo", "ammunition", "quiver")
_AMMUNITION_MODEL_TOKENS = ("_arw_",)


def _classify_archive_asset_catalog_category_group(item: ArchiveItemRecord) -> Tuple[str, str]:
    definition = _classify_item_definition(item.internal_name, item.equip_type)
    if definition is not None:
        return definition
    # The keyword rules below are English. The display name is the English
    # name; the other translations would only add false friends (French
    # "Flèche plate" is a flat arrow, not plate armor).
    primary_names = (
        item.internal_name,
        item.display_name,
    )
    primary_text = " ".join(
        token.lower()
        for token in primary_names
        if token
    )
    relation_text = " ".join(
        token.lower()
        for token in (
            " ".join(item.pac_files),
            " ".join(item.model_stems),
            " ".join(item.icon_paths),
        )
        if token
    )
    text = " ".join(part for part in (primary_text, relation_text) if part)
    compact_internal_name = re.sub(r"[^a-z0-9]+", "", str(item.internal_name or "").lower())
    if _catalog_text_matches_any(primary_text, ("oblivion of the past", "artisan's hand", "artisans hand")):
        return "Weapon", "Axe / Mace / Hammer"
    if _catalog_text_matches_any(primary_text, ("broken visione",)):
        return "Armor", "Head"
    if "horsearmor" in compact_internal_name:
        return "Mount / Pet", "Horse Gear"
    if any(re.search(r"(?:^|[^a-z0-9])barding\s*$", str(name or ""), flags=re.IGNORECASE) for name in primary_names):
        return "Mount / Pet", "Horse Gear"
    if _catalog_text_matches_any(primary_text, ("glove", "gloves")):
        return "Armor", "Hands"
    if _catalog_text_matches_any(primary_text, ("boot", "boots")):
        return "Armor", "Feet"
    if _catalog_text_matches_any(primary_text, ("lantern",)):
        return "Tool", "Light / Lantern"
    high_priority_document_tests: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("Key / Permit", ("homekey", "visitorpass", "license", "permit", "permission", " key ", " pass ")),
        ("Clue / Report", ("sighting", "news", "report", "record", "clue", "evidence")),
        ("Book / Diary", ("diary", "journal", "epistle")),
        ("Document", ("letter", "note", "contract", "memo", "notepad", "noticepaper", "notice paper", "blueprint", "manual", "document", "scroll", "paper")),
    )
    for group, tokens in high_priority_document_tests:
        if _catalog_text_matches_any(primary_text, tokens) or _catalog_text_matches_any(relation_text, tokens):
            return "Quest / Document", group
    compact_primary_text = re.sub(r"[^a-z0-9]+", "", primary_text)
    if "lostletter" in compact_primary_text or (
        "letter" in compact_primary_text and compact_primary_text.endswith("letter")
    ):
        return "Quest / Document", "Document"
    if _catalog_text_matches_any(primary_text, ("recipe", "craftingrecipe", "crafting recipe")):
        return "Crafting / Recipe", "Recipe Book" if _catalog_text_matches_any(primary_text, ("recipe",)) else "Crafting"
    if _catalog_text_matches_any(text, ("itemcatch_fishingrod", "fishingrod", "fishing rod")):
        return "Tool", "Fishing"
    if _catalog_text_matches_any(
        text,
        (
            "petarmor",
            "pet armor",
            "catarmor",
            "cat armor",
            "dogarmor",
            "dog armor",
            "puppy",
            "cat outfit",
            "dog outfit",
            "pet outfit",
            "cat hat",
            "dog hat",
            "pet hat",
            "cat helm",
            "dog helm",
            "pet helm",
        ),
    ):
        return "Mount / Pet", "Pet Gear"
    if _catalog_text_matches_any(primary_text, ("potion", "medicine", "elixir", "tonic", "remedy", "recovery")):
        return "Consumable", "Potion / Medicine"
    if _catalog_text_matches_any(primary_text, ("food", "drink", "meal", "bread", "meat", "fruit", "carrot", "pear")):
        return "Consumable", "Food / Drink"
    if _catalog_text_matches_any(item.internal_name, _AMMUNITION_NAME_TOKENS) or _catalog_text_matches_any(
        relation_text, _AMMUNITION_MODEL_TOKENS
    ):
        return "Weapon", "Arrows / Ammo"
    primary_weapon_type_tests: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("Polearm / Spear", ("onehandspear", "twohandspear", "onehandlance", "lance", "spear", "halberd", "alebard", "pike", "scythe")),
    )
    for group, tokens in primary_weapon_type_tests:
        if _catalog_text_matches_any(primary_text, tokens):
            return "Weapon", group
    primary_equipment_type_tests: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
        (
            "Armor",
            "Head",
            ("helmet", "helm", "_hel", "hood", "hat", "cap", "crown", "circlet", "headdress"),
        ),
        (
            "Armor",
            "Face",
            ("face", "mask", "veil"),
        ),
        (
            "Armor",
            "Back / Cloak",
            ("cloak", "cape", "mantle", "shawl"),
        ),
        (
            "Armor",
            "Body",
            (
                "armor",
                "armour",
                "plate",
                "_ub",
                "body",
                "cuirass",
                "coat",
                "jacket",
                "vest",
                "shirt",
                "tunic",
                "robe",
                "dress",
                "gown",
                "mail",
                "hauberk",
                "jerkin",
                "chest",
                "costume",
                "outfit",
                "uniform",
            ),
        ),
        (
            "Armor",
            "Hands",
            ("glove", "gloves", "hand", "gauntlet", "gauntlets", "bracer", "bracers", "vambrace", "wrist", "sleeve"),
        ),
        (
            "Armor",
            "Legs",
            ("pants", "trouser", "trousers", "skirt", "leg", "legs", "_lb"),
        ),
        (
            "Armor",
            "Feet",
            ("boot", "boots", "foot", "feet", "shoe", "shoes", "sandal", "sabaton", "greave", "greaves", "_sho"),
        ),
        (
            "Tool",
            "Backpack / Pack",
            ("backpack", "back pack", "back_pack", "thrusterpack", "pack", "satchel", "pouch"),
        ),
    )
    for category, group, tokens in primary_equipment_type_tests:
        if _catalog_text_matches_any(primary_text, tokens):
            return category, group
    category_tests: Tuple[Tuple[str, Tuple[Tuple[str, Tuple[str, ...]], ...]], ...] = (
        (
            "Weapon",
            (
                ("Sword", ("onehandsword", "twohandsword", "twohandgiantbastard", "bastard", "sword", "01_sword", "02_sword")),
                ("Shield", ("shield", "03_shield")),
                ("Dagger / Rapier", ("onehanddagger", "dagger", "rapier")),
                ("Axe / Mace / Hammer", ("onehandaxe", "twohandaxe", "twohandgiantaxe", "onehandmace", "twohandmace", "warhammer", "warhamme", "axe", "mace", "hammer")),
                ("Polearm / Spear", ("onehandspear", "twohandspear", "onehandlance", "lance", "spear", "halberd", "alebard", "pike", "scythe")),
                ("Bow / Crossbow", ("onehandbow", "twohandbow", "bow", "crossbow")),
                ("Firearm", ("pistol", "musket", "shotgun", "cannon", "flamethrower", "icethrower", "lightningthrower", "thrower", "magicbullet", "gatling", "laser")),
                ("Fist / Martial", ("fist", "knuckle")),
                ("Wand / Fan", ("priestwand", "wand", "wingfan")),
                ("Other Weapon", ("weapon",)),
            ),
        ),
        (
            "Armor",
            (
                ("Head", ("helmet", "helm", "_hel", "head", "hood", "hat", "cap", "crown", "circlet", "headdress")),
                ("Face", ("face", "mask", "veil")),
                ("Back / Cloak", ("cloak", "cape", "mantle", "shawl", "back")),
                ("Body", ("armor", "plate", "_ub", "body", "cuirass", "coat", "jacket", "vest", "shirt", "tunic", "robe", "dress", "gown", "mail", "hauberk", "jerkin", "chest")),
                ("Hands", ("glove", "gloves", "hand", "gauntlet", "gauntlets", "bracer", "bracers", "vambrace", "wrist", "sleeve")),
                ("Legs", ("pants", "trouser", "trousers", "skirt", "leg", "legs", "_lb")),
                ("Feet", ("boot", "boots", "foot", "feet", "shoe", "shoes", "sandal", "sabaton", "greave", "greaves", "_sho")),
                ("Other Armor", ("costume", "outfit", "uniform")),
            ),
        ),
        (
            "Accessory",
            (
                ("Earrings", ("earring", "earrings")),
                ("Necklace", ("necklace", "testneck", "neck")),
                ("Ring", ("ring",)),
                ("Amulet / Charm", ("amulet", "charm", "talisman", "pendant", "necklace", "neck")),
                ("Belt / Band", ("belt", "band")),
                ("Other Accessory", ("accessory", "jewelry", "jewel", "glasses", "eyewear")),
            ),
        ),
        (
            "Mount / Pet",
            (
                ("Horse Gear", ("horsegear", "horse gear", "horse", "saddle", "stirrup", "bridle", "mount", "riding")),
                ("Pet Gear", ("petgear", "pet gear", "companionpet")),
                ("Vehicle", ("vehicle",)),
            ),
        ),
        (
            "Consumable",
            (
                ("Potion / Medicine", ("potion", "medicine", "elixir", "tonic", "remedy", "recovery")),
                ("Food / Drink", ("food", "drink", "meal", "bread", "meat", "fruit", "carrot", "pear")),
                ("Other Consumable", ("consumable",)),
            ),
        ),
        (
            "Crafting / Recipe",
            (
                ("Recipe Book", ("recipe", "craftingrecipe", "crafting recipe")),
                ("Crafting", ("craft", "crafting")),
            ),
        ),
        (
            "Tool",
            (
                ("Backpack / Pack", ("backpack", "back_pack", "thrusterpack", "pack")),
                ("Gathering Tool", ("pickaxe", "axe_tool", "gathering", "mining", "lumbering", "drill", "chainsaw", "hoe", "sickle", "trirake", "woodrake", "repairtool")),
                ("Light / Lantern", ("lantern", "torch")),
                ("Fishing", ("fishing", "rod")),
                ("Throwable / Utility", ("bomb", "installationbomb", "bola", "dart")),
                ("Hand Tool", ("broom", "rake", "saw", "stick", "abacus", "pen", "drum", "trumpet", "chain")),
                ("Other Tool", ("tool",)),
            ),
        ),
        (
            "Material",
            (
                ("Ore / Metal", ("ore", "ingot", "metal")),
                ("Cloth / Leather", ("cloth", "leather", "fabric")),
                ("Wood / Stone", ("wood", "stone", "branch")),
                ("Creature Part", ("horn", "tooth", "claw", "scale")),
                ("Crystal / Gem", ("crystal", "gem")),
                ("Other Material", ("material",)),
            ),
        ),
        (
            "Character Customization",
            (
                ("Hair", ("charactercustomize", "hair", "defulthair", "defaulthair", "tiehair")),
                ("Body / Appearance", ("aging", "deaging", "scar", "customize")),
            ),
        ),
        (
            "Gimmick / Interactive",
            (
                ("Gimmick", ("gimmick", "circusmachine")),
                ("Machine Part", ("machine", "core", "tank", "fusion")),
            ),
        ),
        (
            "Housing / Prop",
            (
                ("Furniture", ("furniture", "bookcase", "cabinet", "closet", "chair", "table", "bed", "shelf")),
                ("Decor", ("flowerpot", "pot", "lamp", "picture", "painting", "trophy", "ornament", "doll", "bell", "thurible", "sphere", "globe", "pillar")),
                ("Collection Prop", ("collection_prop", "collection prop", "housing")),
                ("Container", ("chest", "box", "barrel", "crate")),
            ),
        ),
        (
            "Quest / Document",
            (
                ("Quest", ("quest",)),
                ("Key / Permit", ("key", "homekey", "permit", "pass", "visitorpass", "license", "permission")),
                ("Book / Diary", ("book", "diary", "journal", "epistle")),
                ("Map / Treasure", ("map", "treasure", "treasuremap")),
                ("Clue / Report", ("clue", "report", "record", "log", "evidence", "degree")),
                ("Flag / Marker", ("flag", "marker", "picket")),
                ("Document", ("document", "scroll", "letter", "paper", "bundle", "blueprint", "memo", "notepad", "manual")),
                ("Token / Seal", ("token", "seal")),
            ),
        ),
        (
            "Progression / Reward",
            (
                ("Skill", ("skill",)),
                ("Stat", ("stat", "attack", "defense", "resistance", "critical")),
                ("Artifact", ("artifact",)),
                ("Reward", ("reward", "bounty", "income", "contribution")),
                ("Currency", ("money", "gold", "golden", "golden999k", "coin")),
            ),
        ),
    )
    for category, group_tests in category_tests:
        for group, tokens in group_tests:
            if category == "Armor":
                # Model files name sub-parts with plain words (an arrow's
                # "arw_head", a prop's "back" board), so only the game's slot
                # codes such as "_hel" or "_ub" count from file names.
                if _catalog_text_matches_any(primary_text, tokens) or _catalog_text_matches_any(
                    relation_text, tuple(token for token in tokens if "_" in token)
                ):
                    return category, group
            elif _catalog_text_matches_any(text, tokens):
                return category, group
    return "Item", "Unclassified"


def _archive_asset_catalog_category_evidence(
    item: ArchiveItemRecord,
    category: str,
    group: str,
    *,
    generated_display_name: bool = False,
) -> str:
    relation_text = " ".join(
        token.lower()
        for token in (
            " ".join(item.pac_files),
            " ".join(item.model_stems),
            " ".join(item.icon_paths),
        )
        if token
    )
    category_text = f"{category} {group}".strip()
    category_terms = tuple(
        term
        for term in re.split(r"[^a-z0-9]+", f"{category} {group}".lower())
        if len(term) >= 3
    )
    strong_terms = list(category_terms)
    if group == "Pet Gear":
        strong_terms.extend(("petarmor", "catarmor", "dogarmor", "petgear", "companionpet", "puppy"))
    elif group == "Fishing":
        strong_terms.extend(("itemcatch_fishingrod", "fishingrod", "fishing rod"))
    elif category == "Quest / Document":
        strong_terms.extend(("letter", "note", "contract", "sighting", "news", "report", "blueprint", "noticepaper", "lostletter"))
    elif group == "Recipe Book":
        strong_terms.extend(("recipe", "craftingrecipe", "recipe book"))
    internal_text = str(item.internal_name or "").lower()
    if internal_text and _catalog_text_matches_any(internal_text, strong_terms):
        return f"Internal ID -> {category_text}"
    if relation_text and _catalog_text_matches_any(relation_text, strong_terms):
        return f"Icon/model hint -> {category_text}"
    if item.display_name or item.localized_names:
        if generated_display_name:
            return f"Name hint -> {category_text}"
        return f"Name hint -> {category_text}"
    if item.model_stems or item.icon_paths or item.pac_files:
        if relation_text:
            return f"Icon/model hint -> {category_text}"
    return f"Name hint -> {category_text}"


def _catalog_scope_filter_for_item(item: ArchiveItemRecord) -> str:
    patterns: List[str] = []
    seen: set[str] = set()

    def add(value: str, *, wildcard: bool = False) -> None:
        normalized = str(value or "").replace("\\", "/").strip()
        if not normalized:
            return
        if wildcard:
            normalized = f"*{normalized.strip('*')}*"
        lowered = normalized.lower()
        if lowered not in seen:
            patterns.append(normalized)
            seen.add(lowered)

    if item.display_name:
        add(_catalog_display_base(item.display_name) or item.display_name)
    add(item.internal_name)
    for value in (*item.pac_files, *item.model_stems):
        base = os.path.splitext(str(value or "").replace("\\", "/").rsplit("/", 1)[-1])[0]
        add(base, wildcard=True)
    for value in item.icon_paths[:6]:
        base = os.path.splitext(str(value or "").replace("\\", "/").rsplit("/", 1)[-1])[0]
        add(base, wildcard=True)
    for value in item.material_tags[:8]:
        add(value)
    return "; ".join(patterns[:18])


def _merge_catalog_entry(existing: ArchiveAssetCatalogEntry, item: ArchiveItemRecord) -> ArchiveAssetCatalogEntry:
    def merged_tuple(*sources: Sequence[str]) -> tuple[str, ...]:
        values: List[str] = []
        seen: set[str] = set()
        for source in sources:
            for raw in source:
                value = str(raw or "").strip()
                lowered = value.lower()
                if value and lowered not in seen:
                    values.append(value)
                    seen.add(lowered)
        return tuple(values)

    display_name = existing.display_name
    item_display_base = _catalog_display_base(item.display_name)
    if item_display_base and (_DISPLAY_VARIANT_SUFFIX_RE.search(display_name) or not display_name):
        display_name = item_display_base
    pac_files = merged_tuple(existing.pac_files, item.pac_files)
    model_stems = merged_tuple(existing.model_stems, item.model_stems)
    icon_paths = merged_tuple(existing.icon_paths, item.icon_paths)
    localized_names = merged_tuple(existing.localized_names, item.localized_names)
    material_tags = merged_tuple(existing.material_tags, item.material_tags)
    material_evidence = merged_tuple(
        existing.material_evidence,
        tuple(f"{tag}: PartPrefabDyeSlotInfo" for tag in item.material_tags),
    )
    variant_count = existing.variant_count + 1
    scope_item = ArchiveItemRecord(
        item_id=existing.item_id,
        internal_name=existing.internal_name,
        display_name=display_name,
        localized_names=localized_names,
        model_stems=list(model_stems),
        pac_files=list(pac_files),
        icon_paths=list(icon_paths),
        material_tags=list(material_tags),
        table_evidence=merge_table_evidence(existing.table_evidence, item.table_evidence),
    )
    evidence_parts = [existing.evidence]
    if item.icon_paths:
        evidence_parts.append("inventory icon path")
    if item.material_tags:
        evidence_parts.append("material slot tags: " + ", ".join(material_tags[:8]))
    table_evidence = merge_table_evidence(existing.table_evidence, item.table_evidence)
    table_summary = summarize_table_evidence(table_evidence)
    if table_summary:
        evidence_parts.append(f"table fields: {table_summary}")
    evidence = "; ".join(part for part in evidence_parts if part)
    compatibility_tags = tuple(
        dict.fromkeys(
            (*existing.compatibility_tags, *compatibility_tags_for_catalog_row(existing.category, existing.group, table_evidence))
        )
    )
    return ArchiveAssetCatalogEntry(
        item_id=existing.item_id,
        internal_name=existing.internal_name,
        display_name=display_name or existing.internal_name,
        category=existing.category,
        description=existing.description or item.description,
        equip_type=existing.equip_type or item.equip_type,
        group=existing.group,
        category_evidence=existing.category_evidence,
        pac_files=pac_files,
        model_stems=model_stems,
        icon_paths=icon_paths,
        localized_names=localized_names,
        material_tags=material_tags,
        material_evidence=material_evidence,
        variant_count=variant_count,
        evidence=evidence or existing.evidence,
        scope_filter=_catalog_scope_filter_for_item(scope_item),
        table_evidence=table_evidence,
        compatibility_tags=compatibility_tags,
    )


def _build_archive_asset_catalog_entries(items: Sequence[ArchiveItemRecord]) -> List[ArchiveAssetCatalogEntry]:
    groups: Dict[str, ArchiveAssetCatalogEntry] = {}
    for item in items:
        display_base = _catalog_display_base(item.display_name)
        internal_base = _catalog_internal_base(item.internal_name)
        identity_basis = display_base.casefold() if display_base else internal_base
        scope_basis = "|".join(sorted(_strip_archive_model_variant_suffix(value) for value in item.pac_files or item.model_stems))
        group_key = f"{identity_basis}|{scope_basis or internal_base}"
        category, catalog_group = _classify_archive_asset_catalog_category_group(item)
        generated_display_name = not bool(display_base or item.display_name)
        category_evidence = _archive_asset_catalog_category_evidence(
            item,
            category,
            catalog_group,
            generated_display_name=generated_display_name,
        )
        evidence_parts = []
        if item.prefab_hashes:
            evidence_parts.append("iteminfo prefab hash")
        if item.model_stems:
            evidence_parts.append("icon/model reference")
        if item.display_name:
            evidence_parts.append("localized display name")
        if generated_display_name:
            evidence_parts.append("generated friendly name")
        if item.icon_paths:
            evidence_parts.append("inventory icon path")
        if item.material_tags:
            evidence_parts.append("material slot tags: " + ", ".join(item.material_tags[:8]))
        table_summary = summarize_table_evidence(item.table_evidence)
        if table_summary:
            evidence_parts.append(f"table fields: {table_summary}")
        compatibility_tags = compatibility_tags_for_catalog_row(category, catalog_group, item.table_evidence)
        entry = ArchiveAssetCatalogEntry(
            item_id=item.item_id,
            internal_name=item.internal_name,
            display_name=display_base or item.display_name or _friendly_internal_item_name(item.internal_name),
            category=category,
            description=item.description,
            equip_type=item.equip_type,
            group=catalog_group,
            category_evidence=category_evidence,
            pac_files=tuple(item.pac_files),
            model_stems=tuple(item.model_stems),
            icon_paths=tuple(item.icon_paths),
            localized_names=tuple(item.localized_names),
            material_tags=tuple(item.material_tags),
            material_evidence=tuple(f"{tag}: PartPrefabDyeSlotInfo" for tag in item.material_tags),
            variant_count=1,
            evidence="; ".join(evidence_parts) or "item database record",
            scope_filter=_catalog_scope_filter_for_item(item),
            table_evidence=tuple(item.table_evidence),
            compatibility_tags=compatibility_tags,
        )
        if group_key in groups:
            groups[group_key] = _merge_catalog_entry(groups[group_key], item)
        else:
            groups[group_key] = entry

    return sorted(
        groups.values(),
        key=lambda entry: (
            entry.category.lower(),
            entry.group.lower(),
            entry.display_name.lower(),
            entry.internal_name.lower(),
        ),
    )


def _build_archive_item_search_index_from_records(
    items: Sequence[ArchiveItemRecord],
    model_entries: Sequence[ArchiveEntry],
    *,
    icon_path_index: Optional[Mapping[str, Sequence[str]]] = None,
    material_tag_index: Optional[Mapping[str, Sequence[str]]] = None,
    on_log: Optional[Callable[[str], None]] = None,
) -> ArchiveItemSearchIndex:
    hash_table = _build_archive_model_hash_table_from_entries(model_entries)
    if on_log is not None:
        on_log(f"Item-name search: indexed {len(hash_table):,} model hash candidate(s).")

    pac_to_items: Dict[str, List[ArchiveItemRecord]] = {}
    model_base_aliases: Dict[str, str] = {}
    model_base_display_names: Dict[str, str] = {}
    model_base_exact_display_names: Dict[str, str] = {}
    model_base_related_display_names: Dict[str, str] = {}
    items_with_models: List[ArchiveItemRecord] = []
    icon_index = {str(key).strip().lower(): tuple(value) for key, value in (icon_path_index or {}).items()}
    material_index = {str(key).replace("\\", "/").strip().lower(): tuple(value) for key, value in (material_tag_index or {}).items()}

    for item in items:
        exact_model_names: List[str] = []
        related_model_names: List[str] = []
        for prefab_hash in item.prefab_hashes:
            resolved = hash_table.get(prefab_hash)
            if not resolved:
                continue
            if resolved not in exact_model_names:
                exact_model_names.append(resolved)
        for model_stem in item.model_stems:
            normalized_model_stem = _normalize_item_icon_model_stem(model_stem)
            if (
                normalized_model_stem
                and normalized_model_stem not in exact_model_names
                and normalized_model_stem not in related_model_names
            ):
                related_model_names.append(normalized_model_stem)

        icon_paths: List[str] = []
        for resolved in (*exact_model_names, *related_model_names):
            for candidate_key in _iter_archive_model_hash_candidate_bases(resolved):
                for icon_path in icon_index.get(candidate_key, ()):
                    if icon_path not in icon_paths:
                        icon_paths.append(str(icon_path))
        if icon_paths:
            item.icon_paths = icon_paths
            item.table_evidence = merge_table_evidence(
                item.table_evidence,
                build_item_table_evidence(
                    item_id=item.item_id,
                    internal_name=item.internal_name,
                    display_name=item.display_name,
                    localized_names=item.localized_names,
                    prefab_hashes=tuple(item.prefab_hashes),
                    model_stems=tuple(item.model_stems),
                    icon_paths=tuple(icon_paths),
                ),
            )

        for resolved, match_kind in (
            *((value, "exact") for value in exact_model_names),
            *((value, "related") for value in related_model_names),
        ):
            base = _strip_archive_model_variant_suffix(resolved)
            pac_name = base + ".pac"
            if pac_name not in item.pac_files:
                item.pac_files.append(pac_name)
            pac_to_items.setdefault(pac_name, []).append(item)
            terms = " ".join(
                token
                for token in (
                    item.display_name.lower(),
                    " ".join(name.lower() for name in item.localized_names),
                    item.internal_name.lower(),
                    base.lower(),
                    pac_name.lower(),
                    resolved.lower(),
                )
                if token
            )
            if terms:
                existing = model_base_aliases.get(base, "")
                model_base_aliases[base] = f"{existing} {terms}".strip() if existing else terms
                for root_alias in iter_archive_character_equipment_root_alias_stems(base):
                    existing = model_base_aliases.get(root_alias, "")
                    model_base_aliases[root_alias] = f"{existing} {terms}".strip() if existing else terms
            if item.display_name:
                _add_display_name(model_base_display_names, base, item.display_name)
                for root_alias in iter_archive_character_equipment_root_alias_stems(base):
                    _add_display_name(model_base_display_names, root_alias, item.display_name)
                    _add_display_name(model_base_related_display_names, root_alias, item.display_name)
                if match_kind == "exact":
                    exact_key = _normalize_item_icon_model_stem(resolved)
                    _add_display_name(model_base_exact_display_names, exact_key, item.display_name)
                    if exact_key == base:
                        _add_display_name(model_base_exact_display_names, base, item.display_name)
                else:
                    _add_display_name(model_base_related_display_names, base, item.display_name)
        if item.pac_files:
            material_tags = _material_tags_for_model_names(
                (*item.pac_files, *item.model_stems, *exact_model_names, *related_model_names),
                material_index,
            )
            if material_tags:
                item.material_tags = list(material_tags)
                item.table_evidence = merge_table_evidence(
                    item.table_evidence,
                    _material_evidence_for_item(item, material_tags),
                )
                material_terms = " ".join(material_tags)
                for model_name in (*item.pac_files, *item.model_stems, *exact_model_names, *related_model_names):
                    base = _strip_archive_model_variant_suffix(model_name)
                    if not base:
                        continue
                    existing = model_base_aliases.get(base, "")
                    model_base_aliases[base] = f"{existing} {material_terms}".strip() if existing else material_terms
                    for root_alias in iter_archive_character_equipment_root_alias_stems(base):
                        existing = model_base_aliases.get(root_alias, "")
                        model_base_aliases[root_alias] = f"{existing} {material_terms}".strip() if existing else material_terms
            items_with_models.append(item)

    if on_log is not None:
        exact_count = len(model_base_exact_display_names)
        related_count = len(model_base_related_display_names)
        on_log(
            "Item-name search: "
            f"linked {len(items_with_models):,} item(s) to model asset(s); "
            f"{exact_count:,} exact name key(s), {related_count:,} related/inferred name key(s)."
        )
        catalog_count = len(_build_archive_asset_catalog_entries(items))
        if catalog_count:
            on_log(f"Item-name search: built {catalog_count:,} deduped asset catalog row(s).")

    return ArchiveItemSearchIndex(
        items=list(items),
        pac_to_items=pac_to_items,
        model_base_aliases=model_base_aliases,
        model_base_display_names=model_base_display_names,
        model_base_exact_display_names=model_base_exact_display_names,
        model_base_related_display_names=model_base_related_display_names,
        asset_catalog=_build_archive_asset_catalog_entries(items),
    )


def _rows_to_string_map(rows: object) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not isinstance(rows, list):
        return result
    for row in rows:
        if isinstance(row, list) and len(row) >= 2:
            key = str(row[0] or "").strip().lower()
            value = str(row[1] or "").strip()
            if key and value:
                result[key] = value
    return result


def _native_item_index_records(report: Mapping[str, object]) -> List[ArchiveItemRecord]:
    items: List[ArchiveItemRecord] = []
    for row in report.get("items", []) or []:
        if not isinstance(row, Mapping):
            continue
        prefab_hashes = [int(value) for value in row.get("prefab_hashes", []) or []]
        model_stems = [str(value) for value in row.get("model_stems", []) or [] if str(value or "").strip()]
        pac_files = [str(value) for value in row.get("pac_files", []) or [] if str(value or "").strip()]
        icon_paths = [str(value) for value in row.get("icon_paths", []) or [] if str(value or "").strip()]
        localized_names = tuple(str(value) for value in row.get("localized_names", []) or [] if str(value or "").strip())
        material_tags = [str(value) for value in row.get("material_tags", []) or [] if str(value or "").strip()]
        item = ArchiveItemRecord(
            item_id=int(row.get("item_id") or 0),
            internal_name=str(row.get("internal_name") or ""),
            display_name=str(row.get("display_name") or ""),
            description=str(row.get("description") or ""),
            equip_type=str(row.get("equip_type") or ""),
            localized_names=localized_names,
            prefab_hashes=prefab_hashes,
            model_stems=model_stems,
            pac_files=pac_files,
            icon_paths=icon_paths,
            material_tags=material_tags,
        )
        item.table_evidence = merge_table_evidence(
            build_item_table_evidence(
                item_id=item.item_id,
                internal_name=item.internal_name,
                display_name=item.display_name,
                localized_names=item.localized_names,
                prefab_hashes=tuple(item.prefab_hashes),
                model_stems=tuple(item.model_stems),
                icon_paths=tuple(item.icon_paths),
                description=item.description,
                equip_type=item.equip_type,
            ),
            _material_evidence_for_item(item, item.material_tags),
        )
        if item.internal_name:
            items.append(item)
    return items


def _try_build_archive_item_search_index_native(
    entries: Sequence[ArchiveEntry],
    sources: _ArchiveItemIndexSources,
    *,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Optional[ArchiveItemSearchIndex]:
    if os.environ.get("CDMW_DISABLE_NATIVE_ITEM_INDEX", "").strip().lower() in {"1", "true", "yes"}:
        return None
    try:
        from cdmw.core.archive_accelerator import (
            _native_archive_accelerator_ready,
            _native_diagnostic_args,
            _write_browser_entries_tsv,
            find_native_archive_accelerator,
        )
        from cdmw.core.common import hidden_subprocess_kwargs
    except Exception:
        return None
    binary = find_native_archive_accelerator()
    if not _native_archive_accelerator_ready(binary) or binary is None:
        return None
    if sources.iteminfo_entry is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="cdmw_native_item_index_") as temp_dir:
            temp_path = Path(temp_dir)
            entries_path = temp_path / "entries.tsv"
            report_path = temp_path / "item_index_report.json"
            payload_root = temp_path / "payloads"
            payload_root.mkdir(parents=True, exist_ok=True)
            _write_browser_entries_tsv(entries_path, (*sources.model_entries, *sources.icon_entries))

            def write_payload(name: str, entry: Optional[ArchiveEntry]) -> None:
                if entry is None:
                    return
                data, _decompressed, _note = read_archive_entry_data(entry, stop_event=stop_event)
                (payload_root / name).write_bytes(data)

            write_payload("iteminfo.bin", sources.iteminfo_entry)
            write_payload("iteminfo_header.bin", sources.iteminfo_header_entry)
            write_payload("equiptypeinfo.bin", sources.equiptypeinfo_entry)
            write_payload("equiptypeinfo_header.bin", sources.equiptypeinfo_header_entry)
            write_payload("stringinfo.bin", sources.stringinfo_entry)
            write_payload("stringinfo_header.bin", sources.stringinfo_header_entry)
            write_payload("partprefabdyeslotinfo.bin", sources.part_prefab_dye_slot_entry)
            for language_code, loc_entry in sources.localization_entries.items():
                write_payload(f"loc_{language_code}.bin", loc_entry)
            for suffix, layer in sorted(sources.dlc_layers.items()):
                if "iteminfo.bin" not in layer:
                    continue
                dlc_dir = payload_root / "dlc" / suffix
                dlc_dir.mkdir(parents=True, exist_ok=True)
                for filename, layer_entry in layer.items():
                    data, _decompressed, _note = read_archive_entry_data(layer_entry, stop_event=stop_event)
                    (dlc_dir / filename).write_bytes(data)
            raise_if_cancelled(stop_event)
            completed = subprocess.run(
                [
                    str(binary),
                    "item-index-job",
                    str(entries_path),
                    str(payload_root),
                    str(report_path),
                    *_native_diagnostic_args(),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180.0,
                check=False,
                **hidden_subprocess_kwargs(),
            )
            raise_if_cancelled(stop_event)
            if completed.returncode != 0 or not report_path.is_file():
                return None
            report = json.loads(report_path.read_text(encoding="utf-8"))
    except RunCancelled:
        raise
    except Exception as exc:
        if on_log is not None:
            on_log(f"Item-name search: native item index unavailable; falling back to Python: {exc}")
        return None
    if not isinstance(report, Mapping) or report.get("status") != "ok":
        return None
    catalog_schema = report.get("catalog_schema")
    if catalog_schema not in (2, 3):
        if on_log is not None:
            on_log(f"Item-name search: native catalog schema {catalog_schema!r} is not supported; falling back to Python.")
        return None
    items = _native_item_index_records(report)
    pac_to_items: Dict[str, List[ArchiveItemRecord]] = {}
    for item in items:
        for pac_name in item.pac_files:
            pac_to_items.setdefault(pac_name, []).append(item)
    model_base_aliases = _rows_to_string_map(report.get("model_base_aliases"))
    model_base_display_names = _rows_to_string_map(report.get("model_base_display_names"))
    model_base_exact_display_names = _rows_to_string_map(report.get("model_base_exact_display_names"))
    model_base_related_display_names = _rows_to_string_map(report.get("model_base_related_display_names"))
    for base, terms in list(model_base_aliases.items()):
        for alias_base in (*iter_archive_character_equipment_root_alias_stems(base), *iter_archive_equipment_model_alias_stems(base)):
            existing = model_base_aliases.get(alias_base, "")
            model_base_aliases[alias_base] = f"{existing} {terms}".strip() if existing else terms
            display = model_base_display_names.get(base, "")
            if display:
                _add_display_name(model_base_display_names, alias_base, display)
                _add_display_name(model_base_related_display_names, alias_base, display)
    if on_log is not None:
        on_log(
            "Item-name search: native item index built "
            f"{len(items):,} linked item(s), "
            f"{int(report.get('model_hash_count') or 0):,} model hash candidate(s)."
        )
    return ArchiveItemSearchIndex(
        items=items,
        pac_to_items=pac_to_items,
        model_base_aliases=model_base_aliases,
        model_base_display_names=model_base_display_names,
        model_base_exact_display_names=model_base_exact_display_names,
        model_base_related_display_names=model_base_related_display_names,
        asset_catalog=_build_archive_asset_catalog_entries(items),
    )


def build_archive_item_search_index(
    entries: Sequence[ArchiveEntry],
    *,
    on_log: Optional[Callable[[str], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> ArchiveItemSearchIndex:
    try:
        if on_progress is not None:
            on_progress(0, 3, "Building item-name search... 0 / 3 phases")
        sources = _collect_archive_item_index_sources(entries, stop_event=stop_event)
        if on_progress is not None:
            on_progress(1, 3, "Building item-name search... 1 / 3 phases")
        native_index = _try_build_archive_item_search_index_native(
            entries,
            sources,
            on_log=on_log,
            stop_event=stop_event,
        )
        if native_index is not None:
            if on_progress is not None:
                on_progress(3, 3, "Building item-name search... 3 / 3 phases")
            from cdmw.core.item_prefab_names import enrich_prefab_names
            return enrich_prefab_names(native_index, sources.model_entries, stop_event=stop_event)
        if on_progress is not None:
            on_progress(2, 3, "Building item-name search... 2 / 3 phases")
        loc_tables = _parse_archive_localization_tables_from_sources(
            sources,
            on_log=on_log,
            stop_event=stop_event,
        )
        if on_log is not None:
            loaded = ", ".join(f"{language}={len(table):,}" for language, table in loc_tables.items())
            on_log(f"Item-name search: loaded localization tables ({loaded or 'none'}).")
        if sources.iteminfo_entry is None:
            if on_log is not None:
                on_log("Item-name search: no complete ItemInfo table was found.")
            items = []
        else:
            icon_path_index = _build_archive_item_icon_path_index(sources.icon_entries)
            if on_log is not None and icon_path_index:
                path_count = sum(len(paths) for paths in icon_path_index.values())
                on_log(f"Item-name search: indexed {path_count:,} item icon archive path link(s).")
            icon_model_hashes = _parse_archive_stringinfo_model_icon_hashes(
                sources.stringinfo_entry,
                header_entry=sources.stringinfo_header_entry,
                stop_event=stop_event,
            )
            equip_type_names = _parse_archive_equip_type_names(
                sources.equiptypeinfo_entry,
                sources.equiptypeinfo_header_entry,
                stop_event=stop_event,
            )
            for _suffix, layer in sorted(sources.dlc_layers.items()):
                icon_model_hashes.update(
                    _parse_archive_stringinfo_model_icon_hashes(
                        layer.get("stringinfo.bin"),
                        header_entry=layer.get("stringinfo_header.bin"),
                        stop_event=stop_event,
                    )
                )
                equip_type_names.update(
                    _parse_archive_equip_type_names(
                        layer.get("equiptypeinfo.bin"),
                        layer.get("equiptypeinfo_header.bin"),
                        stop_event=stop_event,
                    )
                )
            if on_log is not None and icon_model_hashes:
                on_log(f"Item-name search: indexed {len(icon_model_hashes):,} item icon model reference hash(es).")
            if on_log is not None and equip_type_names:
                on_log(f"Item-name search: indexed {len(equip_type_names):,} equip type name(s).")
            prefab_names = _archive_prefab_names(sources, stop_event=stop_event)
            items = _parse_archive_iteminfo_entry(
                sources.iteminfo_entry,
                loc_tables,
                header_entry=sources.iteminfo_header_entry,
                icon_model_hashes=icon_model_hashes,
                equip_type_names=equip_type_names,
                prefab_names=prefab_names,
                on_log=on_log,
                stop_event=stop_event,
            )
            by_id = {record.item_id: idx for idx, record in enumerate(items)}
            for _suffix, layer in sorted(sources.dlc_layers.items()):
                layer_entry = layer.get("iteminfo.bin")
                if layer_entry is None:
                    continue
                layer_items = _parse_archive_iteminfo_entry(
                    layer_entry,
                    loc_tables,
                    header_entry=layer.get("iteminfo_header.bin"),
                    icon_model_hashes=icon_model_hashes,
                    equip_type_names=equip_type_names,
                    prefab_names=prefab_names,
                    on_log=on_log,
                    stop_event=stop_event,
                )
                for record in layer_items:
                    existing_idx = by_id.get(record.item_id)
                    if existing_idx is not None:
                        items[existing_idx] = record
                    else:
                        by_id[record.item_id] = len(items)
                        items.append(record)
            material_tag_index = _parse_archive_part_prefab_dye_slot_material_index(
                sources.part_prefab_dye_slot_entry,
                stop_event=stop_event,
            )
            if on_log is not None and material_tag_index:
                on_log(
                    "Item-name search: indexed "
                    f"{len(material_tag_index):,} model material tag evidence link(s) from PartPrefabDyeSlotInfo."
                )
        if on_log is not None:
            on_log(f"Item-name search: parsed {len(items):,} item database record(s).")
    except RunCancelled:
        raise

    if on_progress is not None:
        on_progress(3, 3, "Building item-name search... 3 / 3 phases")
    index = _build_archive_item_search_index_from_records(
        items,
        sources.model_entries,
        icon_path_index=icon_path_index if "icon_path_index" in locals() else {},
        material_tag_index=material_tag_index if "material_tag_index" in locals() else {},
        on_log=on_log,
    )
    from cdmw.core.item_prefab_names import enrich_prefab_names
    return enrich_prefab_names(index, sources.model_entries, stop_event=stop_event)
