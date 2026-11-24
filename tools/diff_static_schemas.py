"""Compare CDMW's closed gameplay-table schema with the executable's field labels.

Developer diagnostic, read-only; it generalizes `tools/probe_iteminfo_layout.py` from
ItemInfo to every table in `static_table_records.DECODED_TABLES`. The game's serializer
reports each field it fails to read with a message such as
"DetectInfo의 _detectDetailData를 읽어들이는데 실패했다" ("failed to read DetectInfo's
_detectDetailData"); the executable keeps one per field, grouped by owner class, roughly
in reverse field order. This tool collects those labels and, for every class a table's
current layout reaches (the newest generation in `compact_static.TABLE_GENERATIONS`, with
its reader overrides), reports:

- added: labels the schema does not name, with the labels on either side in the
  executable's order as a placement hint;
- removed: schema fields the executable no longer names;
- renamed: an added and a removed name that sit beside the same neighbour.

The report is a lead, not a layout. Label order is only roughly the field order (blocks
of labels can be rotated), a label can name a read the schema already holds under another
name (it then adds no bytes), and labels carry no widths. Place each change from the bytes
of the shipped rows, add a named generation to `cdmw/core/compact_static.py` with tests,
and keep the earlier layout readable. The app never applies a probed layout, and this tool
never writes to the game folder.

    python tools/diff_static_schemas.py --game "C:/games/Steam/steamapps/common/Crimson Desert"
    python tools/diff_static_schemas.py --exe CrimsonDesert.exe --table detectinfo --json report.json

Exit status: 0 when every class with labels matches, 1 when a difference is found, 2 when
the executable cannot be read.
"""

from __future__ import annotations

import argparse
import json
import mmap
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cdmw.core import compact_static  # noqa: E402
from cdmw.core._compact_static_schema import READERS  # noqa: E402
from cdmw.core.static_table_records import DECODED_TABLES, _generations  # noqa: E402

EXE_RELATIVE = Path("bin64") / "CrimsonDesert.exe"
#: Differences already understood on 1.0.0.3732, where every shipped row of every table decodes:
#: labels for reads the schema holds under another name or for data no shipped row carries,
#: the executable's spelling fixes (CDMW keeps its API names), and the schema's own names for
#: multi-read fields. They are reported apart and do not fail the check.
ACCEPTED_LABEL_GAPS = frozenset({
    ("AutoSpawnTargetData", "_spawnTerrainType"),
    ("BankInfo", "_exchangeItemData"),
    ("DropInfoData", "_dropResultType"),  # the byte 1.0.0.3663 reads after _enchantLevel
    ("ElementalMaterialStateData", "_elementalMaterialGimmickSoundData"),
    ("EnchantStatData", "_statList_DataDefinedStaticLevel[0]"),
    ("EnchantStatData", "_statList_DataDefinedStaticLevel[1]"),
    ("EquipInfoData", "_equipCategoryData"),
    ("FactionManagementInfo", "_spawnSocketDataList"),
    ("FactionReblockadingInfo", "_reoccupationQuestDataList"),
    ("FactionScheduleInfo", "_factionScheduleInfo_StatData"),
    ("FrameEventAttribute_Deprecated", "_jumpInfo"),
    ("GimmickInfo_FactionStructure", "_eventDataList"),
    ("InventoryInfo", "_npcUsableData"),
    ("ItemInfo", "_destroyEffecInfo"),
    ("ItemInfo", "_destroyEffectInfo"),
    ("ItemInfo", "_isDestoryWhenBroken"),
    ("ItemInfo", "_isDestroyWhenBroken"),
    ("PatrolGroupSetData", "_navigationMoveType"),
    ("QuestDialog_FilterData", "_onHearingDialogData"),
    ("QuestDialog_FilterData", "_selectSetDialogData"),
    ("SequencerStageChartDesc_SpawnDesc", "_voxelType"),
    ("SkillInfo", "_skillGroupInfoList"),
    ("SkillInfo", "_skillGroupKeyList"),
    ("TerrainRegionAutoSpawnInfo", "_voxelType"),
    ("VehicleInfo", "_callVehicleVoxelType"),
})
#: "<Owner>의 <field>를|을 읽어" in UTF-8: the owner, the possessive, the field, the object particle.
LABEL = re.compile(rb"([A-Za-z_][A-Za-z0-9_]{0,127})\xec\x9d\x98 ([A-Za-z_][A-Za-z0-9_\[\]]{0,127})"
                   rb"(?:\xeb\xa5\xbc|\xec\x9d\x84) \xec\x9d\xbd")


@dataclass(frozen=True)
class OwnerDiff:
    owner: str
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()
    #: added label -> (the label before it, the label after it) in the executable's order.
    hints: tuple[tuple[str, str, str], ...] = ()
    labelled: bool = True

    @property
    def new(self) -> tuple[str, ...]:
        """Added or removed names that `ACCEPTED_LABEL_GAPS` does not already explain."""
        return tuple(name for name in (*self.added, *self.removed) if (self.owner, name) not in ACCEPTED_LABEL_GAPS)

    @property
    def differs(self) -> bool:
        return bool(self.new) and self.labelled

    @property
    def known(self) -> bool:
        return bool(self.added or self.removed) and not self.new


@dataclass(frozen=True)
class TableDiff:
    table: str
    generation: str
    owners: tuple[OwnerDiff, ...] = field(default_factory=tuple)

    @property
    def differs(self) -> bool:
        return any(owner.differs for owner in self.owners)


def scan_labels(data) -> dict[str, list[str]]:
    """{owner: field labels in the order they appear in `data`} (bytes or an mmap)."""

    owners: dict[str, list[str]] = {}
    for match in LABEL.finditer(data):
        owners.setdefault(match.group(1).decode("ascii"), []).append(match.group(2).decode("ascii"))
    return owners


def read_labels(exe: Path) -> dict[str, list[str]]:
    with open(exe, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
        return scan_labels(view)


def exe_order(labels: Mapping[str, Sequence[str]], owner: str) -> list[str]:
    """The owner's labels in field order (the reverse of their order in the executable), once each."""

    seen, ordered = set(), []
    for name in reversed(list(labels.get(owner, ()))):
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def _current(kind: str):
    """(label, root program, reader overrides) of the newest layout CDMW reads `kind` with."""
    program, overrides = _generations(kind)[-1]
    label = compact_static.table_generations(kind)[-1][0] if kind in compact_static.TABLE_GENERATIONS else (
        "3663" if kind == "dropsetinfo" else kind)
    return label, program, overrides


def schema_fields(kind: str) -> dict[str, list[str]]:
    """{owner: its field names in read order} for every class `kind`'s current layout reaches."""

    _label, program, overrides = _current(kind)
    owners: dict[str, list[str]] = {}
    seen_readers: set[int] = set()

    def visit(op):
        stack = [op]
        while stack:
            node = stack.pop()
            if isinstance(node, Mapping):
                stack.extend(reversed(list(node.values())))
                continue
            if not isinstance(node, tuple) or not node:
                continue
            code = node[0]
            if code in ("call", "optional"):
                if node[1] not in seen_readers:
                    seen_readers.add(node[1])
                    stack.append(overrides.get(node[1], READERS[node[1]]))
                continue
            if code == "seq":
                for child in node[1:]:
                    if isinstance(child, tuple) and child and child[0] == "field":
                        names = owners.setdefault(child[1], [])
                        if child[2] not in names:
                            names.append(child[2])
                stack.extend(reversed([c for c in node[1:] if isinstance(c, (tuple, Mapping))]))
                continue
            if code == "field":
                names = owners.setdefault(node[1], [])
                if node[2] not in names:
                    names.append(node[2])
                stack.append(node[3])
                continue
            stack.extend(reversed([c for c in node[1:] if isinstance(c, (tuple, Mapping))]))

    visit(program)
    return owners


def diff_owner(owner: str, schema: Sequence[str], labels: Sequence[str]) -> OwnerDiff:
    if not labels:
        return OwnerDiff(owner, labelled=False)
    known, named = set(schema), set(labels)
    added = tuple(name for name in labels if name not in known)
    removed = tuple(name for name in schema if name not in named)
    order = list(labels)
    hints = []
    for name in added:
        at = order.index(name)
        hints.append((name, order[at - 1] if at else "", order[at + 1] if at + 1 < len(order) else ""))
    renamed = []
    for old in removed:
        at = list(schema).index(old)
        before = schema[at - 1] if at else ""
        for name, previous, _after in hints:
            if previous == before and (old, name) not in renamed:
                renamed.append((old, name))
    return OwnerDiff(owner, added, removed, tuple(renamed), tuple(hints))


def diff_table(kind: str, labels: Mapping[str, Sequence[str]]) -> TableDiff:
    generation = _current(kind)[0]
    owners = tuple(diff_owner(owner, names, exe_order(labels, owner)) for owner, names in schema_fields(kind).items())
    return TableDiff(kind, generation, owners)


def diff_tables(labels: Mapping[str, Sequence[str]], tables: Iterable[str] = ()) -> list[TableDiff]:
    names = sorted(set(tables) or DECODED_TABLES)
    unknown = sorted(set(names) - DECODED_TABLES)
    if unknown:
        raise ValueError(f"No closed schema for: {', '.join(unknown)}")
    return [diff_table(kind, labels) for kind in names]


def render(diffs: Sequence[TableDiff]) -> str:
    lines = []
    owners = sum(len(d.owners) for d in diffs)
    unlabelled = sorted({o.owner for d in diffs for o in d.owners if not o.labelled})
    differing = [d for d in diffs if d.differs]
    lines.append(f"{len(diffs)} tables, {owners} class uses; {len(differing)} tables differ from the executable's labels.")
    for table in differing:
        lines.append(f"\n{table.table} (layout {table.generation}):")
        for owner in table.owners:
            if not owner.differs:
                continue
            added = [name for name in owner.added if name in owner.new]
            removed = [name for name in owner.removed if name in owner.new]
            if added:
                lines.append(f"  {owner.owner}: added {', '.join(added)}")
                for name, before, after in owner.hints:
                    if name in added:
                        lines.append(f"    {name}: between {before or '(start)'} and {after or '(end)'} in the labels")
            if removed:
                lines.append(f"  {owner.owner}: no label for {', '.join(removed)}")
            for old, new in owner.renamed:
                lines.append(f"    possibly renamed: {old} -> {new}")
    known = sorted({(o.owner, name) for d in diffs for o in d.owners if o.known for name in (*o.added, *o.removed)})
    if known:
        lines.append(f"\n{len(known)} known label gaps (ACCEPTED_LABEL_GAPS, no byte change on 1.0.0.3732): "
                     + ", ".join(f"{owner}.{name}" for owner, name in known))
    if unlabelled:
        lines.append(f"\nNo labels found for {len(unlabelled)} classes (not checked): {', '.join(unlabelled[:20])}"
                     + (" ..." if len(unlabelled) > 20 else ""))
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--game", help="installed game folder (read-only); uses bin64/CrimsonDesert.exe")
    source.add_argument("--exe", help="a CrimsonDesert.exe to read")
    parser.add_argument("--table", action="append", default=[], help="limit to a table (repeatable)")
    parser.add_argument("--json", help="also write the report as JSON to this path")
    args = parser.parse_args(argv)
    exe = Path(args.exe) if args.exe else Path(args.game) / EXE_RELATIVE
    try:
        labels = read_labels(exe)
    except (OSError, ValueError) as exc:
        print(f"Cannot read {exe}: {exc}", file=sys.stderr)
        return 2
    try:
        diffs = diff_tables(labels, args.table)
    except ValueError as exc:
        parser.error(str(exc))
    sys.stdout.write(render(diffs))
    if args.json:
        Path(args.json).write_text(json.dumps([asdict(d) for d in diffs], indent=1), encoding="utf-8")
    return 1 if any(d.differs for d in diffs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
