"""The `init.bnk` bus mixer: bus rows and the bank edit plan a mixer change becomes.

The game reads its runtime buses from `sound/windows/1355168291.bnk` (the bank named `Init`),
never from the same-named file under `soundcommon/` (in game 2026-11-02, build 1.0.0.3479).
On a bus, `BusVolume` is the bus's own gain; `Volume` reaches only sounds routed straight to it.

Writes go through `cdmw.core.archive_wwise_bank_plan` (existing values in place, missing ones as
added properties on types the shipped banks show carrying them); nothing else is touched.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from cdmw.core.archive_wwise_bank_edit import HircEdit, HircPropertyChange
from cdmw.core.archive_wwise_bank_plan import SoundBankEditorModel, SoundBankEditPlan
from cdmw.core.archive_wwise_hirc import KIND_AUX_BUS, KIND_BUS, HircGraph
from cdmw.core.archive_wwise_pasound import COMMON_BUS_WORDS, wwise_short_id

INIT_BANK_NAME = "Init"
INIT_BANK_ID = wwise_short_id(INIT_BANK_NAME)
INIT_BANK_ROOT = "sound"
INIT_BANK_PATH = f"{INIT_BANK_ROOT}/windows/{INIT_BANK_ID}.bnk"
MIXER_PROPERTIES = ("BusVolume", "Volume")
MIXER_RANGE_DB = (-96.0, 24.0)

NAME_FROM_PASOUND = "pasound"
NAME_HASH_MATCHED = "hash_matched"


class BusMixerError(ValueError):
    pass


def init_bank_refusal(path: str) -> str:
    """Why a bank path is not the runtime init bank the mixer edits, or ""."""

    normalized = str(path or "").replace("\\", "/").strip("/").casefold()
    if normalized == INIT_BANK_PATH:
        return ""
    if normalized.endswith(f"/{INIT_BANK_ID}.bnk") and normalized.startswith("soundcommon/"):
        return ("The soundcommon/ copy of the init bank is not read by the game; the mixer edits "
                f"{INIT_BANK_PATH} only.")
    return f"The bus mixer edits only the runtime init bank {INIT_BANK_PATH}."


@dataclass(frozen=True, slots=True)
class BusRow:
    object_id: int
    kind: str
    """`Audio bus` or `Auxiliary bus`."""

    name: str
    name_source: str
    """`pasound`, `hash_matched` (a guess by hashing candidate words) or "" (no name)."""

    parent_id: int
    depth: int
    values: tuple[tuple[str, float], ...]
    """Stored mixer properties, such as (("BusVolume", -3.0),)."""

    addable: tuple[str, ...]
    """Mixer properties the bus does not store but may take."""

    def value(self, prop: str) -> float | None:
        for name, value in self.values:
            if name == prop:
                return value
        return None

    @property
    def label(self) -> str:
        if not self.name:
            return str(self.object_id)
        suffix = " (name guessed)" if self.name_source == NAME_HASH_MATCHED else ""
        return f"{self.name}{suffix}"


def build_bus_rows(graph: HircGraph, model: SoundBankEditorModel, *, names=None, root: str = INIT_BANK_ROOT) -> tuple[BusRow, ...]:
    """Every bus in the bank, parents before children, with its stored and addable mixer values."""

    buses = {node.object_id: node for node in graph.nodes if node.kind in (KIND_BUS, KIND_AUX_BUS)}
    stored: dict[int, dict[str, float]] = {}
    for row in model.rows:
        if row.object_id in buses and row.target.startswith("property:"):
            prop = row.target.split(":", 1)[1]
            if prop in MIXER_PROPERTIES:
                stored.setdefault(row.object_id, {})[prop] = float(row.value)
    addable = {obj.object_id: obj.addable_properties for obj in model.objects if obj.object_id in buses}
    guessed: dict[int, str] = {}
    named: dict[int, str] = {}
    if names is not None:
        for object_id in buses:
            text = names.aux_bus_name(object_id, root=root)
            if text:
                named[object_id] = text
        missing = [object_id for object_id in buses if object_id not in named]
        guessed = names.hash_matched_names(missing, extra_words=COMMON_BUS_WORDS)

    children: dict[int, list[int]] = {}
    for object_id, node in buses.items():
        parent = node.bus_id if node.bus_id in buses else 0
        children.setdefault(parent, []).append(object_id)

    def sort_key(object_id: int):
        text = named.get(object_id) or guessed.get(object_id) or ""
        return (text == "", text.casefold(), object_id)

    rows: list[BusRow] = []
    seen: set[int] = set()

    def visit(object_id: int, depth: int) -> None:
        if object_id in seen:
            return
        seen.add(object_id)
        node = buses[object_id]
        name = named.get(object_id) or guessed.get(object_id) or ""
        source = NAME_FROM_PASOUND if object_id in named else (NAME_HASH_MATCHED if name else "")
        values = tuple(sorted(stored.get(object_id, {}).items()))
        can_add = tuple(prop for prop in MIXER_PROPERTIES
                        if prop not in dict(values) and prop in addable.get(object_id, ()))
        rows.append(BusRow(object_id, "Auxiliary bus" if node.kind == KIND_AUX_BUS else "Audio bus", name, source,
                           node.bus_id, depth, values, can_add))
        for child in sorted(children.get(object_id, ()), key=sort_key):
            visit(child, depth + 1)

    for top in sorted(children.get(0, ()), key=sort_key):
        visit(top, 0)
    for object_id in sorted(buses, key=sort_key):  # parent cycles, if a patch ever made one
        visit(object_id, 0)
    return tuple(rows)


def bus_mixer_plan(rows: Sequence[BusRow], changes: Mapping[tuple[int, str], float]) -> SoundBankEditPlan:
    """The bank edit plan for mixer changes keyed by (bus id, `BusVolume`/`Volume`)."""

    by_id = {row.object_id: row for row in rows}
    values: list[HircEdit] = []
    added: list[HircPropertyChange] = []
    for (object_id, prop), value in sorted(changes.items()):
        row = by_id.get(int(object_id))
        if row is None:
            raise BusMixerError(f"Bus {object_id} is not in the init bank.")
        if prop not in MIXER_PROPERTIES:
            raise BusMixerError(f"The mixer changes only {', '.join(MIXER_PROPERTIES)}, not {prop}.")
        number = float(value)
        low, high = MIXER_RANGE_DB
        if not low <= number <= high:
            raise BusMixerError(f"{prop} of {row.label} must be between {low:g} and {high:g} dB.")
        current = row.value(prop)
        if current is not None:
            if current != number:
                values.append(HircEdit(row.object_id, f"property:{prop}", number))
        elif prop in row.addable:
            added.append(HircPropertyChange(row.object_id, f"property:{prop}", number))
        else:
            raise BusMixerError(f"{row.label} cannot take {prop}.")
    return SoundBankEditPlan(tuple(values), tuple(added))


def describe_plan(rows: Iterable[BusRow], plan: SoundBankEditPlan) -> tuple[str, ...]:
    labels = {row.object_id: row.label for row in rows}
    lines = [f"{labels.get(edit.object_id, edit.object_id)}: {edit.target.split(':', 1)[1]} -> {edit.value:g} dB"
             for edit in plan.values]
    lines += [f"{labels.get(change.object_id, change.object_id)}: add {change.target.split(':', 1)[1]} = "
              f"{change.value:g} dB" for change in plan.properties]
    return tuple(lines)


__all__ = [
    "INIT_BANK_ID",
    "INIT_BANK_PATH",
    "INIT_BANK_ROOT",
    "MIXER_PROPERTIES",
    "MIXER_RANGE_DB",
    "NAME_FROM_PASOUND",
    "NAME_HASH_MATCHED",
    "BusMixerError",
    "BusRow",
    "build_bus_rows",
    "bus_mixer_plan",
    "describe_plan",
    "init_bank_refusal",
]
