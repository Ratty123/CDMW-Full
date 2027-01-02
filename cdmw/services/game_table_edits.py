"""Game table field edits: editable row views, composed base tables and DMM mod folders.

`static_table_records` owns the closed record reads and the in-place byte edits. This
module works on a table's layers (the base copy and any `.dlc_NN` copy that replaces
rows): it lists the rows a user can edit, composes requested edits into the base copy,
and writes the result as a DMM mod folder. DMM merges rows from a mod's base-table copy
and ignores a mod's DLC-table copy, so a row whose effective copy is in the DLC layer is
handled by putting the DLC's version of the row, edited, into the base copy; a row only
the DLC has is refused.
"""

from __future__ import annotations

import json
import re
import struct
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.dye_material_tags import (
    DYE_TABLE, MATERIALS, apply_material_tags, is_tag_target, material_tags, tag_label,
)
from cdmw.core.partprefab_dye_table import parse_prefab_dye_row
from cdmw.core.static_table_records import (
    DECODED_TABLES,
    EDITABLE_FIELDS,
    EDITABLE_MEMBERS,
    FieldRule,
    StaticTableError,
    TableFieldEdit,
    apply_field_edits,
    decode_static_table,
    editable_kinds,
    table_kind_for_stem,
    table_rules,
    typed_value,
)
from cdmw.domain.cancellation import raise_if_cancelled

if TYPE_CHECKING:
    from cdmw.domain.game_tables.cdpatch_schema import Recipe
    from cdmw.services.dye_cloth_mask import ClothMaskPlan

STATIC_TABLE_ROOT = "gamedata/binarystaticinfo__/bin/"
DMM_ARCHIVE_GROUP = "0036"
CDMW_GENERATOR = "Crimson Desert Mod Workbench"
GENERATOR = f"{CDMW_GENERATOR} - game table editor"

TABLE_LABELS = {
    DYE_TABLE: "Dye materials",
    "characterinfo": "Characters and NPCs",
    "dropsetinfo": "Drop sets (loot)",
    "gameplayvariableinfo": "Gameplay switches",
    "inventory": "Inventories and bags",
    "mercenaryinfo": "Mercenaries and pets",
    "skill": "Skills",
    "wantedinfo": "Bounties",
    "aimovespeedinfo": "AI movement speeds (experimental)",
    "gimmickinfo": "Gimmicks (experimental)",
    "iteminfo": "Items",
    "storeinfo": "Shops",
    "buffinfo": "Buffs",
    "statusinfo": "Status values",
    "statchangeinfo": "Stat changes",
    "skilltreeinfo": "Skill trees",
    "vehicleinfo": "Vehicles and mounts",
    "royalsupply": "Royal supply",
    "houseinfo": "Houses",
}
FIELD_LABELS = {
    "_defaultSlotCount": "Starting slots",
    "_maxSlotCount": "Maximum slots",
    "_maxLevel": "Maximum level",
    "_cooltime": "Cooldown (raw)",
    "_allowSkillWithLowResource": "Usable with low resource",
    "_increasePrice": "Bounty increase",
    "_defaultLimitHireCount": "Hire limit",
    "_maxLimitHireCount": "Hire limit ceiling",
    "_defaultLimitSummonCount": "Summon limit",
    "_characterScale": "Model scale",
    "_callMercenaryCoolTime": "Companion call cooldown (raw)",
    "_initialVariable": "Starts switched on",
    "_percent": "drop chance",
    "_minValue": "minimum quantity",
    "_maxValue": "maximum quantity",
    "_deadDropPercent": "drop chance on death",
    "_throwDropPercent": "drop chance when thrown",
    "_experience": "experience",
    "_pushObjectSpeedRate": "Pushed object speed rate",
    "_targetMoveSpeed": "move speed",
    "_minMoveSpeed": "minimum move speed",
    "_maxRotationSpeed": "turn speed",
    "_maxStackCount": "Maximum stack",
    "_maxEndurance": "Durability",
    "_sellPercents": "Sell share (raw)",
    "_isFullRecoverWhenRevived": "Refilled on revive",
    "_isResetOnRevive": "Reset on revive",
    "_decreaseOnItemBroken": "Lowered when an item breaks",
    "_removeFogRadius": "Fog clearing radius",
    "_checkDistanceToGround": "Ground check distance",
    "_overridePlacementLimit": "Placement limit override",
    "_maxSharpness": "maximum sharpness",
    "_minPricePercent": "lowest price share (raw)",
    "_maxPricePercent": "highest price share (raw)",
    "_maxRefillCount": "restock limit",
    "_valuePerLevel": "change per level (raw)",
    "_varyStatAmount": "resource change (raw)",
    "_maxStatRate": "highest stat rate",
    "_skillLevel": "skill level",
    "_expandSlotCount": "extra slots",
    "_count": "quantity",
}
MEMBER_GROUPS = {
    "DropInfoData": "Drop",
    "CharacterEquipmentData": "Equipment",
    "CharacterLevelData": "Level",
    "AIMoveSpeedData": "Speed entry",
    "ItemInfo_SharpnessData": "Sharpness",
    "StockData": "Stock line",
    "GraphData": "Level curve",
    "UseResourceStat": "Resource use",
    "StatChangeRangeData": "Range",
    "SkillNode": "Node",
    "MercenaryExpandSlotData": "Slot expansion",
    "RoyalSupplyRandomData": "Supply entry",
}


class TableEditError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class TableLayer:
    """One copy of a table: `stem` is `skill` for the base copy, `skill.dlc_01` for a DLC copy."""

    stem: str
    header: bytes
    body: bytes
    source: object = None  # the archive entry pair or snapshot pair it came from

    @property
    def is_base(self) -> bool:
        return "." not in self.stem


@dataclass(frozen=True, slots=True)
class EditableValue:
    target: str | tuple
    label: str
    value: object
    rule: FieldRule
    owner: str = ""


@dataclass(frozen=True, slots=True)
class ReadOnlyField:
    """A decoded non-editable top-level field shown for context in the inspector."""

    name: str
    shape: str
    display: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class EditableRow:
    key: int
    name: str
    layer: str
    values: tuple[EditableValue, ...]
    #: The base copy also has this row, so an edit can reach DMM even when a DLC copy supplies it.
    in_base: bool = True
    #: Localized display name from `.paloc`, when available and distinct from `name`.
    display_name: str = ""
    #: Non-editable top-level fields decoded for context when `include_readonly=True`.
    readonly_fields: tuple[ReadOnlyField, ...] = ()
    #: Exact PAC identity for opening a dye row from Browse Archives.
    model_path: str = ""

    @property
    def editable(self) -> bool:
        return self.in_base


@dataclass(frozen=True, slots=True)
class TableEditIndex:
    table: str
    rows: tuple[EditableRow, ...]
    refused: int


def table_label(table: str) -> str:
    return TABLE_LABELS.get(table, table)


def target_label(target: str | tuple, owner: str = "") -> str:
    """`Maximum slots`, or `Drop 3: drop chance` for the third entry of a drop list."""

    if isinstance(target, str):
        return FIELD_LABELS.get(target, target)
    if is_tag_target(target):
        return tag_label(target, owner)
    indexes = [part for part in target if isinstance(part, int)]
    group = MEMBER_GROUPS.get(owner, owner or "Entry")
    position = " ".join(str(index + 1) for index in indexes)
    return f"{group} {position}: {FIELD_LABELS.get(target[-1], target[-1])}".replace("  ", " ")


def _value_of(rule: FieldRule, raw: int):
    value = typed_value(rule, raw)
    return round(value, 6) if rule.kind == "float32" else int(value)


def _format_readonly_field(field) -> ReadOnlyField:
    if field.shape == "nested":
        display = f"{int(field.value):,} bytes"
    elif field.shape == "text":
        display = str(field.value)
    elif isinstance(field.value, tuple):
        display = ", ".join(str(part) for part in field.value)
    else:
        display = str(field.value)
    return ReadOnlyField(
        name=field.name,
        shape=field.shape,
        display=display,
        note="Read-only (locked identifier/reference or structure)",
    )


_DYE_RULE = FieldRule("dye_tag", 0, 0, len(MATERIALS) - 1, "Dye material only. Slot numbers stay unchanged.")


def dye_material_values(layer: TableLayer, record) -> tuple[EditableValue, ...]:
    """The editor and recipe compiler must agree on every selectable part and override."""
    indexed = any(field.name == "_staticInfoIndex" for field in record.fields)
    row = parse_prefab_dye_row(layer.body[record.start:record.end], name=record.name,
                               key_layout="indexed" if indexed else "named")
    return tuple(EditableValue(tag.target, tag_label(tag.target, tag.name), tag.value, _DYE_RULE, tag.name)
                 for tag in material_tags(row))


def load_table_index(table: str, layers: Sequence[TableLayer], *,
                     stop_event: Optional[threading.Event] = None,
                     experimental: bool = False,
                     display_names: Optional[Mapping[int, str]] = None,
                     include_readonly: bool = False,
                     decoded_layers: Optional[Mapping[str, object]] = None) -> TableEditIndex:
    """Every row of `table` with its editable values, taken from the copy the game reads.

    With `experimental`, every proven fixed-width scalar is offered (`proven_scalar_rules`).
    `decoded_layers` are the copies `load_table_display_names` already read with the same choice.
    """

    if table not in editable_kinds() and not experimental:
        raise TableEditError(f"{table_label(table)} has no editable fields.")
    top, member_rules = table_rules(table, experimental=experimental)
    rows: dict[int, EditableRow] = {}
    refused: set[int] = set()
    base_keys: set[int] = set()
    skip_readonly = {"_key", "_stringKey", "_staticInfoIndex"}
    for layer in sorted(layers, key=lambda item: (not item.is_base, item.stem)):
        raise_if_cancelled(stop_event, "Table loading cancelled.")
        decoded = (decoded_layers or {}).get(layer.stem) or decode_static_table(
            table, layer.header, layer.body, member_rules=member_rules, stop_event=stop_event)
        # A newer copy supersedes the older row even when it cannot be decoded.
        for key, _reason in decoded.refused:
            refused.add(key)
            rows.pop(key, None)
            if layer.is_base:
                base_keys.add(key)
        for record in decoded.records:
            refused.discard(record.key)
            values = [EditableValue(field.name, target_label(field.name), _value_of(top[field.name], field.value),
                                    top[field.name])
                      for field in record.fields if field.name in top and isinstance(field.value, int)]
            values.extend(EditableValue(member.target, target_label(member.target, member.owner),
                                        _value_of(member.rule, member.value), member.rule, member.owner)
                          for member in record.members)
            if layer.is_base:
                base_keys.add(record.key)
            if table == DYE_TABLE:
                try:
                    values.extend(dye_material_values(layer, record))
                except ValueError:
                    refused.add(record.key)
                    rows.pop(record.key, None)
                    continue
            localized = str(display_names.get(record.key) or "").strip() if display_names else ""
            if localized == record.name:
                localized = ""
            readonly = (
                tuple(_format_readonly_field(field) for field in record.fields
                      if field.name not in top and field.name not in skip_readonly)
                if include_readonly else ()
            )
            rows[record.key] = EditableRow(
                record.key,
                record.name,
                layer.stem,
                tuple(values),
                record.key in base_keys,
                localized,
                readonly,
                record.field("_meshFileName").value if table == DYE_TABLE else "",
            )
    ordered = tuple(sorted(rows.values(), key=lambda row: ((row.display_name or row.name).casefold(),
                                                           row.name.casefold(), row.key)))
    return TableEditIndex(table, ordered, len(refused))


def compose_table_edits(table: str, layers: Sequence[TableLayer], edits: Iterable[TableFieldEdit], *,
                        experimental: bool = False) -> TableLayer:
    """The base copy of `table` with `edits` applied (`experimental`: see `load_table_index`).

    Base scalars are edited in place. Dye tags can also resize their rows and directory.
    An overridden row is edited in the DLC's version and that whole row is put in
    the base copy. DMM replaces the entire DLC row, so starting from the base version
    would drop what the DLC changed there. A row only a DLC copy has cannot reach DMM.
    """

    from cdmw.core.structured_binary_editor import parse_pabgh_table, replace_table_row, set_row_static_info_index

    edits = [edit for edit in edits if edit.table == table]
    if not edits:
        raise TableEditError(f"There are no edits for {table_label(table)}.")
    base = [layer for layer in layers if layer.is_base]
    if len(base) != 1:
        raise TableEditError(f"{table_label(table)} needs exactly one base table copy; found {len(base)}.")
    base = base[0]
    base_parsed = parse_pabgh_table(base.header, payload=base.body)
    base_keys = {row.row_id for row in base_parsed.rows}
    base_indices = (
        {
            row.row_id: struct.unpack_from("<I", base.body, start + base_parsed.key_width)[0]
            for row, start, end in base_parsed.row_spans(len(base.body))
            if end - start >= base_parsed.key_width + 4
        }
        if base_parsed.header_format == "indexed_3840"
        else {}
    )
    supplier: dict[int, TableLayer] = {}
    for layer in sorted((item for item in layers if not item.is_base), key=lambda item: item.stem):
        for row in parse_pabgh_table(layer.header, payload=layer.body).rows:
            supplier[row.row_id] = layer
    in_base: dict[tuple, object] = {}
    by_dlc: dict[str, dict[tuple, object]] = {}
    for edit in edits:
        layer = supplier.get(edit.key)
        if layer is None:
            in_base[(edit.key, edit.target)] = edit.value
        elif edit.key not in base_keys:
            raise TableEditError(
                f"{table_label(table)} row {edit.key} exists only in the DLC copy of the table, and DMM does not "
                "take a mod's copy of a DLC table.")
        else:
            by_dlc.setdefault(layer.stem, {})[(edit.key, edit.target)] = edit.value
    header, body = base.header, base.body
    field_rules, member_rules = table_rules(table, experimental=experimental)

    def apply_layer(layer, values):
        # Scalar offsets refer to the original rows. Resolve variable-length dye
        # bindings on the result, before moving an effective DLC row into the base.
        tags, scalars = {}, values
        if table == DYE_TABLE:
            tags = {key: value for key, value in values.items() if is_tag_target(key[1])}
            scalars = {key: value for key, value in values.items() if key not in tags}
        if scalars:
            result = apply_field_edits(table, layer.header, layer.body, scalars,
                                       field_rules=field_rules, member_rules=member_rules)
            layer = replace(layer, header=result.header, body=result.body)
        if tags:
            updated_header, updated_body = apply_material_tags(layer.header, layer.body, tags)
            layer = replace(layer, header=updated_header, body=updated_body)
        return layer

    try:
        if in_base:
            result = apply_layer(base, in_base)
            header, body = result.header, result.body
        for stem, values in by_dlc.items():
            layer = next(item for item in layers if item.stem == stem)
            edited = apply_layer(layer, values)
            directory = parse_pabgh_table(edited.header, payload=edited.body)
            spans = {row.row_id: (row, start, end) for row, start, end in directory.row_spans(len(edited.body))}
            for key in sorted({key for key, _target in values}):
                row_meta, start, end = spans[key]
                row_bytes = edited.body[start:end]
                if base_parsed.header_format == "indexed_3840" and key in base_indices:
                    row_bytes = set_row_static_info_index(row_bytes, base_parsed.key_width, base_indices[key])
                body, header = replace_table_row(
                    body, header, key, row_bytes,
                    string_key=row_meta.string_key if directory.header_format == "indexed_3840" else None,
                )
    except (StaticTableError, ValueError) as exc:
        raise TableEditError(str(exc)) from exc
    return TableLayer(base.stem, header, body, base.source)


def group_edits(edits: Iterable[TableFieldEdit]) -> dict[str, list[TableFieldEdit]]:
    grouped: dict[str, list[TableFieldEdit]] = {}
    for edit in edits:
        if table_kind_for_stem(edit.table) != edit.table:
            raise TableEditError(f"{edit.table} is not an editable table name.")
        grouped.setdefault(edit.table, []).append(edit)
    return grouped


def describe_edit(edit: TableFieldEdit, owner: str = "") -> str:
    value = MATERIALS[edit.value] if edit.table == DYE_TABLE and is_tag_target(edit.target) else edit.value
    return f"{table_label(edit.table)} row {edit.key}, {target_label(edit.target, owner)} = {value}"


def archive_table_layers(
    game_root: Path | str,
    table: str,
    *,
    scan: Optional[Callable[[Path], Iterable[object]]] = None,
    read: Optional[Callable[[object], bytes]] = None,
    stop_event: Optional[threading.Event] = None,
) -> list[TableLayer]:
    """The base and DLC copies of `table` in the game folder, chosen by the item-data rules.

    `source` on each layer is its `(header_entry, body_entry)` pair.
    """

    from cdmw.core.archive_resident_index import archive_table_files
    from cdmw.core.item_sources import resolve_item_data_sources

    text = str(game_root or "").strip()
    if not text or not Path(text).is_dir():
        raise TableEditError("Set the game folder in Browse Archives before editing game tables.")
    if scan is None:
        from cdmw.core.archive_scan_cache import scan_archive_entries as scan
    if read is None:
        from cdmw.core.archive_extraction import read_archive_entry_data
        read = lambda entry: read_archive_entry_data(entry, stop_event=stop_event)[0]  # noqa: E731
    raise_if_cancelled(stop_event, "Reading the game archives was cancelled.")
    entries = [entry for entry in archive_table_files(scan(Path(text)), stop_event=stop_event)
               if str(entry.path).replace("\\", "/").lower().startswith(STATIC_TABLE_ROOT)]
    sources = resolve_item_data_sources(entries, read_entry=read)
    layers = []
    for stem in sorted(sources.tables):
        if stem != table and not stem.startswith(table + "."):
            continue
        body_entry, header_entry = sources.tables[stem]
        raise_if_cancelled(stop_event, "Reading the game archives was cancelled.")
        layers.append(TableLayer(stem, bytes(read(header_entry)), bytes(read(body_entry)), (header_entry, body_entry)))
    if not layers:
        raise TableEditError(f"The game archives have no {table} table.")
    return layers


def composed_files(layer: TableLayer) -> dict[str, tuple[object, bytes]]:
    """The edited pair as {game path: (archive entry, bytes)} for `write_table_edit_mod`."""

    header_entry, body_entry = layer.source
    return {str(body_entry.path).replace("\\", "/"): (body_entry, layer.body),
            str(header_entry.path).replace("\\", "/"): (header_entry, layer.header)}


@dataclass(frozen=True, slots=True)
class TableModResult:
    folder: Path
    replaced: bool
    title: str
    paths: tuple[str, ...]


def mod_destination(parent: Path, title: str) -> tuple[Path, bool]:
    """The mod folder for `title`; an existing folder is replaced only when this editor wrote it."""

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    folder = Path(parent) / sanitize_mod_package_folder_name(title)
    if not folder.exists():
        return folder, False
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None
    if isinstance(manifest, dict) and manifest.get("generator") == GENERATOR:
        return folder, True
    raise TableEditError(f"A folder named {folder.name} already exists and the game table editor did not write it. "
                         "Choose another mod name.")


def manifest_keys(manifest: Mapping[str, object], extra: Optional[Mapping[str, object]]) -> dict:
    """`extra` as manifest keys; a key the writer already sets is refused, not replaced."""

    extra = dict(extra or {})
    taken = sorted(set(extra) & set(manifest))
    if taken:
        raise TableEditError(f"The mod manifest already sets {', '.join(taken)}.")
    return extra


def _staging_parent(folder: Path) -> Path:
    above = folder.parent.parent
    if above != folder.parent and above.drive.lower() == folder.parent.drive.lower():
        try:
            probe = Path(tempfile.mkdtemp(prefix=".cdmw-probe-", dir=above))
        except OSError:
            return folder.parent
        probe.rmdir()
        return above
    return folder.parent


def write_table_edit_mod(
    composed: Mapping[str, tuple[object, bytes]],
    *,
    parent: Path,
    title: str,
    edits: Sequence[TableFieldEdit],
    game_root: Optional[Path] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
    manifest_extra: Optional[Mapping[str, object]] = None,
    stage_hook: Optional[Callable[[Path], None]] = None,
    validate_output: Optional[Callable[[Path], None]] = None,
    require_new: bool = False,
    cloth_shading: Sequence[ClothMaskPlan] = (),
) -> TableModResult:
    """Write `composed` ({game path: (archive entry, bytes)}) as a DMM mod folder under `parent`.

    The edited base table bodies and their corresponding row directories are written.
    The archive is read back before the folder is published. `manifest_extra` adds keys to
    the root `manifest.json` (it cannot replace the keys this writer sets); `stage_hook`
    receives the staged folder just before it is published.
    """

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.domain.archives.mutation import ArchivePatchRequest
    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

    title = str(title or "").strip()
    if not title:
        raise TableEditError("Name the mod before writing it.")
    if not composed:
        raise TableEditError("There are no table edits to write.")
    folder, replaced = mod_destination(parent, title)
    if require_new:
        if replaced:
            raise TableEditError(f"{folder.name} already exists. Choose a new name for the merged mod.")
        if validate_output is not None:
            validate_output(folder)
    # Include the reviewed XML in the same overlay, compatibility data, read-back and atomic publish.
    if cloth_shading:
        from cdmw.domain.packages.layout import normalize_mod_package_payload_path

        composed = dict(composed)
        occupied = {path.casefold() for path in composed}
        for plan in cloth_shading:
            path = plan.entry.path.replace("\\", "/")
            if (not plan.changes or not path.lower().endswith(".pac_xml") or path.casefold() in occupied
                    or normalize_mod_package_payload_path(path).as_posix() != path):
                raise TableEditError("Invalid material sidecar path.")
            occupied.add(path.casefold())
            composed[path] = (plan.entry, plan.payload)
    requests = [ArchivePatchRequest(entry, bytes(data)) for entry, data in composed.values()]
    from cdmw.core.protected_roots import check_writable

    check_writable(folder)  # decision 46
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cdmw-tables-", dir=_staging_parent(folder)) as staging:
        stage = Path(staging) / folder.name
        stage.mkdir()
        shared = export_archive_overlay_package(requests, package_root=stage, group=DMM_ARCHIVE_GROUP,
                                                game_root=game_root, on_log=on_log, stop_event=stop_event)
        wanted = {path.lower(): bytes(data) for path, (_entry, data) in composed.items()}
        packaged = parse_archive_pamt(stage / shared.group / "0.pamt")
        if len(packaged) != len(wanted) or any(
                read_archive_entry_data(item)[0] != wanted.get(item.path.replace("\\", "/").lower())
                for item in packaged):
            raise TableEditError("The written mod archive does not read back as the edited tables.")
        lines = [describe_edit(edit) for edit in edits]
        description = f"{len(lines)} game table value(s) changed."
        manifest = {
            "format": "v1", "schema_version": 1, "kind": "archive_override_mod", "name": title, "title": title,
            "game": "Crimson Desert", "target_game": shared.target_game, "version": "1.0", "author": "",
            "description": description, "generator": GENERATOR, "files_dir": ".", "manager_targets": ["dmm"],
            "structure": "archive_group", "archive_group": shared.group, "file_count": shared.file_count,
            "overrides": list(shared.paths),
            "table_edits": [{"table": edit.table, "key": int(edit.key),
                             "target": edit.target if isinstance(edit.target, str) else list(edit.target),
                             "value": edit.value} for edit in edits],
        }
        if cloth_shading:
            manifest["adjust_cloth_shading"] = True
            lines.append("\nMaterial files with adjusted cloth shading")
            lines.extend(plan.entry.path for plan in cloth_shading)
        manifest.update(manifest_keys(manifest, manifest_extra))
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                             encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps(
            {"name": title, "title": title, "version": "1.0", "author": "", "description": description},
            indent=2) + "\n", encoding="utf-8")
        (stage / "README.txt").write_text(
            f"{title}\n\n{description}\n\n" + "".join(f"  {line}\n" for line in lines) +
            "\nAdd this folder in DMM and enable it there. These values have not been confirmed in game; "
            "disable the mod in DMM to undo it. The game's own files were only read.\n", encoding="utf-8")
        if stage_hook is not None:
            stage_hook(stage)
        else:
            # The table editor can reopen a recipe export. The archive alone
            # does not contain its shop and group additions.
            from cdmw.services.cdpatch_service import _append_targets, manifest_recipes
            from cdmw.services.dmm_mod_base import read_operations

            targets = _append_targets(manifest_recipes(manifest))
            if targets:
                from cdmw.services.dmm_send import write_operations

                write_operations(stage, title, targets)
            existing = read_operations(folder)
            if existing is not None and existing != targets:
                raise TableEditError("Writing this mod would replace different item registrations. Choose a new name.")
        raise_if_cancelled(stop_event, "Table mod export cancelled.")
        mod_destination(parent, title)
        if validate_output is not None:
            validate_output(folder)
            raise_if_cancelled(stop_event, "Table mod export cancelled.")
        atomic_publish_directory(stage, folder, replace_existing=replaced)
    return TableModResult(folder, replaced, title, tuple(shared.paths))


@dataclass(frozen=True, slots=True)
class LoadedTableMod:
    """Game table edits reloaded from a mod folder written by this editor."""

    folder: Path
    title: str
    edits: tuple[TableFieldEdit, ...]
    experimental: bool
    tables: tuple[str, ...]
    recipes: tuple[Recipe, ...] = ()
    stack_relative: bool = False
    priority: tuple[str, ...] = ()
    row_names: Mapping[tuple[str, int], str] = field(default_factory=dict)
    adjust_cloth_shading: bool = False

    def retains_recipes(self, edits: Sequence[TableFieldEdit]) -> bool:
        return bool(self.recipes) and set(self.edits) == set(edits)


@dataclass(frozen=True, slots=True)
class LooseTableExportResult:
    """Result of writing edited static table pairs as loose files."""

    output_dir: Path
    paths: tuple[Path, ...]


def edits_require_experimental(edits: Iterable[TableFieldEdit]) -> bool:
    """True when any edit targets a non-curated table, field, or nested member."""

    curated = editable_kinds()
    for edit in edits:
        if edit.table == DYE_TABLE and is_tag_target(edit.target):
            continue
        if edit.table not in curated:
            return True
        if isinstance(edit.target, str):
            if edit.target not in EDITABLE_FIELDS.get(edit.table, {}):
                return True
        else:
            member_name = edit.target[-1] if edit.target else ""
            if not any(name == member_name for (_owner, name) in EDITABLE_MEMBERS.get(edit.table, {})):
                return True
    return False


def load_table_display_names(
    game_root: Path | str,
    table: str,
    layers: Sequence[TableLayer],
    *,
    entries: Optional[Sequence[object]] = None,
    read: Optional[Callable[[object], bytes]] = None,
    language: str = "eng",
    stop_event: Optional[threading.Event] = None,
    decoded_layers: Optional[dict[str, object]] = None,
    experimental: bool = False,
) -> dict[int, str]:
    """Localized `.paloc` display names (`{row_key: display_name}`) for `table`, or `{}` when absent.

    `decoded_layers` keeps the rows read here, by layer stem, for `load_table_index` with the same
    `experimental` choice: the Items table holds thousands of rows, so reading it twice shows.
    """

    from cdmw.core.archive_resident_index import archive_table_files
    from cdmw.core.paloc_format import PalocFormatError, parse_paloc
    from cdmw.domain.archives.filters import archive_entry_load_priority
    from cdmw.services.game_table_relation_service import STRING_ROOT, _name_fields, name_category

    if table not in DECODED_TABLES or not layers:
        return {}
    name_fields = _name_fields(table)
    if not name_fields:
        return {}

    text_root = str(game_root or "").strip()
    if entries is None:
        if not text_root or not Path(text_root).is_dir():
            return {}
        from cdmw.core.archive_scan_cache import scan_archive_entries

        entries = scan_archive_entries(Path(text_root))

    lang = str(language or "eng").strip().lower()
    category = name_category(table).lower()
    prefix = f"{STRING_ROOT}/"
    candidates: dict[str, object] = {}
    for entry in archive_table_files(entries, stop_event=stop_event):
        norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
        if not norm.startswith(prefix) or not norm.endswith(".paloc"):
            continue
        prev = candidates.get(norm)
        if prev is None or archive_entry_load_priority(entry) > archive_entry_load_priority(prev):
            candidates[norm] = entry

    def _paloc_layer_entries(base_stem: str) -> list[object]:
        selected: list[object] = []
        base_entry = candidates.get(f"{base_stem}.paloc")
        if base_entry is not None:
            selected.append(base_entry)
        dlc_prefix = f"{base_stem}.dlc_"
        for norm_path in sorted(candidates):
            if norm_path.startswith(dlc_prefix):
                selected.append(candidates[norm_path])
        return selected

    selected_entries = _paloc_layer_entries(f"{STRING_ROOT}/{lang}/{category}")
    if not selected_entries:
        selected_entries = _paloc_layer_entries(f"{STRING_ROOT}/localizationstring_{lang}")
    if not selected_entries:
        return {}

    if read is None:
        from cdmw.core.archive_extraction import read_archive_entry_data

        read = lambda item: read_archive_entry_data(item, stop_event=stop_event)[0]  # noqa: E731

    texts: dict[str, str] = {}
    for entry in selected_entries:
        raise_if_cancelled(stop_event, "Reading localized table names was cancelled.")
        try:
            parsed = parse_paloc(read(entry), name=str(getattr(entry, "path", "") or ""))
        except (OSError, ValueError, PalocFormatError):
            continue
        for item in parsed.entries:
            texts[item.key] = item.text
    if not texts:
        return {}

    rank = {name: idx for idx, name in enumerate(name_fields)}
    member_rules = table_rules(table, experimental=experimental)[1] if decoded_layers is not None else {}
    resolved: dict[int, str] = {}
    for layer in sorted(layers, key=lambda item: (not item.is_base, item.stem)):
        raise_if_cancelled(stop_event, "Reading localized table names was cancelled.")
        decoded = decode_static_table(table, layer.header, layer.body, member_rules=member_rules,
                                      stop_event=stop_event)
        if decoded_layers is not None:
            decoded_layers[layer.stem] = decoded
        for record in decoded.records:
            string_keys: list[tuple[int, int]] = []
            for field in record.fields:
                field_rank = rank.get(field.name)
                if field_rank is not None and field.end - field.start >= 9:
                    pos = field.start - record.start
                    if 0 <= pos and pos + 9 <= len(layer.body) - record.start:
                        str_key = struct.unpack_from("<Q", layer.body, field.start + 1)[0]
                        string_keys.append((field_rank, str_key))
            chosen = ""
            for _field_rank, str_key in sorted(string_keys):
                text = texts.get(str(str_key), "").strip()
                if text:
                    chosen = text
                    break
            if chosen:
                resolved[record.key] = chosen
            else:
                resolved.pop(record.key, None)
    return resolved


def _recipe_id_for_title(title: str) -> str:
    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    raw = sanitize_mod_package_folder_name(title).lower()
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("._-")
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "m-" + cleaned if cleaned else "game-table-edits"
    return cleaned[:64]


def build_cdpatch_manifest_extra(
    edits: Sequence[TableFieldEdit],
    layers_by_table: Mapping[str, Sequence[TableLayer]],
    *,
    title: str,
    game_root: Optional[Path] = None,
    experimental: bool = False,
    row_names: Optional[Mapping[tuple[str, int], str]] = None,
    reopened: Optional[LoadedTableMod] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> dict:
    """Build embedded `cdpatch_recipes` + `cdpatch_build` manifest entries for `edits`, or `{}`."""

    from cdmw.domain.game_tables.cdpatch_schema import (
        MAX_RULES,
        MAX_TEXT,
        CdpatchError,
        Operation,
        Recipe,
        Rule,
        Selector,
    )
    from cdmw.services.cdpatch_service import (
        CdpatchServiceError,
        build_cdpatch,
        embedded_recipes,
        game_build,
        manifest_entries,
        table_witness,
    )

    edit_list = list(edits)
    if not edit_list:
        return {}
    keep_recipes = reopened is not None and reopened.retains_recipes(edit_list)
    if not keep_recipes and len(edit_list) > MAX_RULES:
        if on_log is not None:
            on_log(f"Skipping embedded .cdpatch recipe: {len(edit_list):,} changes exceed {MAX_RULES:,} rules.")
        return {}
    names = dict(reopened.row_names) if reopened else {}
    names.update(row_names or {})
    rules: list[Rule] = []
    for idx, edit in enumerate(() if keep_recipes else edit_list, start=1):
        skey = names.get((edit.table, int(edit.key)))
        if skey is not None:
            skey = str(skey)[:MAX_TEXT]
            if not skey or any(ord(ch) < 32 and ch not in "\t\n" for ch in skey):
                skey = None
        target = edit.target if isinstance(edit.target, str) else tuple(edit.target)
        rules.append(
            Rule(
                id=f"r{idx}",
                table=edit.table,
                selector=Selector("row", key=int(edit.key), string_key=skey),
                target=target,
                operation=Operation("set", value=edit.value),
            )
        )
    try:
        # A plain round trip keeps the original query rules, relative operations
        # and merge settings. Edited values become explicit row rules.
        priority, stack = (), False
        if keep_recipes:
            recipes = reopened.recipes
            priority, stack = reopened.priority, reopened.stack_relative
        else:
            appends = [item for recipe in (reopened.recipes if reopened else ()) for item in recipe.dmm_appends]
            recipes = (Recipe(
                id=_recipe_id_for_title(title),
                title=str(title or "")[:MAX_TEXT],
                rules=tuple(rules),
                experimental_scalars=bool(experimental),
                dmm_appends=tuple(replace(item, id=f"a{i}") for i, item in enumerate(appends, 1)),
            ),)
        build = build_cdpatch(recipes, layers_by_table, stack_relative=stack, priority=priority,
                              stop_event=stop_event)
        if build.blocked or not build.edits:
            if on_log is not None and build.problems():
                on_log("Skipping embedded .cdpatch recipe: " + "; ".join(build.problems()[:3]))
            return {}
        built_for = game_build(game_root)
        pinned = embedded_recipes(build, built_for=built_for, on_log=on_log)
        witness = table_witness(layers_by_table, set().union(*(recipe.tables() for recipe in recipes)))
        return manifest_entries(pinned, build, witness=witness, built_for=built_for,
                                stack_relative=stack, priority=priority)
    except (CdpatchError, CdpatchServiceError, ValueError) as exc:
        if on_log is not None:
            on_log(f"Skipping embedded .cdpatch recipe: {exc}")
        return {}


def read_table_edit_mod(
    folder: Path | str,
    *,
    layers_loader: Optional[Callable[[Sequence[str]], Mapping[str, Sequence[TableLayer]]]] = None,
    game_root: Optional[Path | str] = None,
    stop_event: Optional[threading.Event] = None,
) -> LoadedTableMod:
    """Reload pending table edits from a mod folder written by CDMW's table editor."""

    from cdmw.services.cdpatch_service import (
        CdpatchServiceError, _append_targets, build_cdpatch, manifest_build, manifest_recipes,
    )
    from cdmw.services.dmm_mod_base import read_operations

    root = Path(folder)
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise TableEditError(f"{root.name} does not contain a readable manifest.json.")
    if manifest_path.stat().st_size > 16 * 1024 * 1024:
        raise TableEditError(f"{manifest_path.name} is too large to read.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise TableEditError(f"Could not read {manifest_path.name}: {exc}") from exc
    if not isinstance(manifest, dict):
        raise TableEditError("The mod manifest is not a JSON object.")

    title = str(manifest.get("title") or manifest.get("name") or root.name).strip() or root.name
    try:
        recipes = manifest_recipes(manifest)
        operations = read_operations(root)
        expected = _append_targets(recipes)
    except ValueError as exc:
        raise TableEditError(str(exc)) from exc
    if operations is not None and operations != expected:
        raise TableEditError("The item registrations do not match the table recipes. Reopen the original recipes.")
    settings = manifest_build(manifest).get("settings")
    settings = settings if isinstance(settings, Mapping) else {}
    stack = bool(settings.get("stack_relative", False))
    priority = settings.get("priority") or ()
    if not isinstance(priority, (list, tuple)) or not all(isinstance(item, str) for item in priority):
        raise TableEditError("The table recipes have an invalid priority order.")
    priority = tuple(priority)
    names = {}
    raw_edits = manifest.get("table_edits")
    edits: list[TableFieldEdit] = []
    # When a game is available the pinned selectors, not the old numeric results,
    # identify rows. Keep legacy numeric-only mods and offline inspection working.
    if isinstance(raw_edits, list) and raw_edits and not (recipes and (layers_loader is not None or game_root)):
        for item in raw_edits:
            if not isinstance(item, dict):
                raise TableEditError("The mod manifest contains an invalid table_edits entry.")
            table = str(item.get("table") or "")
            if table not in DECODED_TABLES:
                raise TableEditError(f"Table {table!r} in the mod is not supported by this build.")
            key = item.get("key")
            if isinstance(key, bool) or not isinstance(key, int):
                raise TableEditError(f"Invalid row key {key!r} in table_edits.")
            raw_target = item.get("target")
            if isinstance(raw_target, str):
                target: str | tuple = raw_target
            elif isinstance(raw_target, list) and raw_target:
                target = tuple(raw_target)
            else:
                raise TableEditError(f"Invalid field target {raw_target!r} in table_edits.")
            value = item.get("value")
            if table == DYE_TABLE and isinstance(target, tuple) and (
                    not is_tag_target(target) or type(value) is not int or not 0 <= value < len(MATERIALS)):
                raise TableEditError("Invalid dye material edit in table_edits.")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TableEditError(f"Invalid field value {value!r} in table_edits.")
            edits.append(TableFieldEdit(table, key, target, value))
        experimental = edits_require_experimental(edits)
    else:
        if not recipes:
            raise TableEditError("This folder does not contain game table edits CDMW can reopen.")
        needed_tables = sorted(set().union(*(recipe.tables() for recipe in recipes)))
        if layers_loader is not None:
            layers_by_table = layers_loader(needed_tables)
        elif game_root:
            layers_by_table = {
                table: archive_table_layers(game_root, table, stop_event=stop_event)
                for table in needed_tables
            }
        else:
            raise TableEditError("Set the game folder in Browse Archives before reopening .cdpatch mods.")
        try:
            build = build_cdpatch(recipes, layers_by_table, stack_relative=stack, priority=priority,
                                  stop_event=stop_event)
        except CdpatchServiceError as exc:
            raise TableEditError(str(exc)) from exc
        if build.blocked:
            raise TableEditError("Could not compile the mod's recipes:\n" + "\n".join(build.problems()))
        edits = list(build.edits)
        names = {(change.table, change.key): change.string_key for item in build.compiled
                 for change in item.changes if change.string_key}
        experimental = any(recipe.experimental_scalars for recipe in recipes) or edits_require_experimental(edits)

    if not edits:
        raise TableEditError("This folder does not contain game table edits CDMW can reopen.")
    tables = tuple(dict.fromkeys(edit.table for edit in edits))
    shading = manifest.get("adjust_cloth_shading", False)
    if type(shading) is not bool or (shading and DYE_TABLE not in tables):
        raise TableEditError("Invalid cloth shading setting in the mod manifest.")
    return LoadedTableMod(root, title, tuple(edits), experimental, tables, recipes, stack, priority, names,
                          adjust_cloth_shading=shading)


def write_loose_table_edits(
    composed: Mapping[str, tuple[object, bytes]],
    *,
    output_dir: Path,
    stop_event: Optional[threading.Event] = None,
) -> LooseTableExportResult:
    """Write edited table pairs to `output_dir` keeping `gamedata/binarystaticinfo__/bin/` layout."""

    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.protected_roots import check_writable

    if not composed:
        raise TableEditError("There are no table edits to write.")
    root = Path(output_dir)
    check_writable(root)
    root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for game_path, (_entry, payload) in sorted(composed.items()):
        raise_if_cancelled(stop_event, "Loose table export cancelled.")
        clean = str(game_path).replace("\\", "/").lstrip("/")
        rel = PurePosixPath(clean)
        if not rel.parts or any(part in ("", ".", "..") or ":" in part for part in rel.parts):
            raise TableEditError(f"Refusing unsafe loose output path: {game_path!r}.")
        target = root / Path(*rel.parts)
        check_writable(target)
        data = bytes(payload)
        atomic_write_bytes(target, data)
        if target.read_bytes() != data:
            raise TableEditError(f"Written loose file {target.name} did not read back as expected.")
        written.append(target)
    return LooseTableExportResult(root, tuple(written))


__all__ = [
    "DMM_ARCHIVE_GROUP",
    "EditableRow",
    "EditableValue",
    "GENERATOR",
    "LoadedTableMod",
    "LooseTableExportResult",
    "ReadOnlyField",
    "STATIC_TABLE_ROOT",
    "TABLE_LABELS",
    "TableEditError",
    "TableEditIndex",
    "TableLayer",
    "TableModResult",
    "archive_table_layers",
    "build_cdpatch_manifest_extra",
    "composed_files",
    "compose_table_edits",
    "describe_edit",
    "edits_require_experimental",
    "group_edits",
    "load_table_display_names",
    "load_table_index",
    "mod_destination",
    "read_table_edit_mod",
    "table_label",
    "target_label",
    "write_loose_table_edits",
    "write_table_edit_mod",
]
