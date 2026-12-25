"""Read-only decoder for `.pasound` (Pearl Abyss Wwise SoundbanksInfo) and the shared Wwise name index.

Crimson Desert ships 16 `.pasound` files: `sound/bin__/windows/soundbanksinfo_<lang>.pasound`
and the same eight languages under `soundcommon/`. Each one is the game's compiled form
of Wwise's SoundbanksInfo: the plain names behind the 32-bit ids that banks, HIRC objects
and numeric `.bnk` file names use.

Layout (all little-endian), confirmed on all 16 shipped files to the last byte:

- `u16 version` (3), then records until the end of the file. A record is a one-byte tag;
  every named record carries `u8 length` + the name's bytes.
- Named records also carry two keys of the lower-cased name: a Pearl Abyss key
  (`hashlittle(name, 0xC5EDE)`, the hash the rest of the game's data uses) and the Wwise
  ShortID (FNV-1 32). The decoder recomputes both for every record and refuses a mismatch.
- `O` audio device: `u32 short id, name` (no Pearl Abyss key).
- `S` switch group: `name, key, short id, u32 unknown, u8 unknown, u32 count`, then per
  switch `name, key, short id, u32 group key, u32 unknown`.
- `E` event: `name, key, short id, u32 bank key, f32 radius, f32 radius squared, u32
  duration ms (0xFFFFFFFF = endless), u8 flags`, then five counted lists whose items are
  4, 4, 12, 24 and 8 bytes long. The list items hold switch-group and switch keys.
- `B` bank: `name, key, short id, u8 flags (0 = localized), u32 count, u32 event keys`.
- `s` state group: `name, key, short id, u32 count`, then per state `name, key, short id,
  u32 group key`.
- `R` game parameter, `T` trigger, `V` auxiliary bus, `f` (an unidentified named set,
  values such as `default`, `tv`, `nightmode`): `name, key, short id`.

What is inferred rather than proven: the radius pair (the second value is the square of
the first in every record), the duration (it is the only field that differs between the
language files, for 40 voiced events), and the meaning of the event flags and lists. Their
raw values are kept as they are stored. Normal audio buses are not named in `.pasound`; only
auxiliary buses (`V`) are.

There is no writer: nothing in the game reads modded names from `.pasound`.
"""

from __future__ import annotations

import struct
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from cdmw.core.archive_format import hashlittle

PASOUND_EXTENSION = ".pasound"
PASOUND_VERSION = 3
PASOUND_KEY_SEED = 0xC5EDE
PASOUND_ROOTS = ("sound", "soundcommon")
DEFAULT_PASOUND_LANGUAGE = "english(us)"
PASOUND_LANGUAGES = (
    "chinese(prc)", "english(us)", "french", "german", "japanese", "korean", "portuguese(br)", "spanish(es)",
)
ENDLESS_DURATION = 0xFFFFFFFF
EVENT_LIST_ITEM_SIZES = (4, 4, 12, 24, 8)
"""Byte size of one item in each of an event's five lists, in stored order."""

_MAXIMUM_COUNT = 1 << 20
_FLT_MAX_BITS = 0x7F7FFFFF
_STRUCT_U32 = struct.Struct("<I")
_STRUCT_KEYS = struct.Struct("<II")
_STRUCT_EVENT = struct.Struct("<IffIB")


class PasoundError(ValueError):
    """The bytes are not a `.pasound` this decoder has confirmed, with where it stopped."""

    def __init__(self, message: str, offset: int = -1) -> None:
        super().__init__(f"{message} (offset {offset})" if offset >= 0 else message)
        self.offset = offset


def wwise_short_id(name: str | bytes) -> int:
    """Wwise ShortID: FNV-1 32 of the lower-cased name."""

    raw = name.encode("utf-8") if isinstance(name, str) else bytes(name)
    value = 0x811C9DC5
    for byte in raw.lower():
        value = (value * 0x01000193) & 0xFFFFFFFF
        value ^= byte
    return value


def pasound_key(name: str | bytes) -> int:
    """The Pearl Abyss key of a `.pasound` record: `hashlittle(lower-cased name, 0xC5EDE)`."""

    raw = name.encode("utf-8") if isinstance(name, str) else bytes(name)
    return hashlittle(raw.lower(), PASOUND_KEY_SEED)


@dataclass(frozen=True, slots=True)
class PasoundDevice:
    name: str
    short_id: int


@dataclass(frozen=True, slots=True)
class PasoundNamed:
    """A record that is only a name: a game parameter, trigger, auxiliary bus or `f` value."""

    name: str
    key: int
    short_id: int


@dataclass(frozen=True, slots=True)
class PasoundSwitch:
    name: str
    key: int
    short_id: int
    group_key: int
    unknown: int


@dataclass(frozen=True, slots=True)
class PasoundSwitchGroup:
    name: str
    key: int
    short_id: int
    unknown: int
    unknown_flag: int
    switches: tuple[PasoundSwitch, ...]


@dataclass(frozen=True, slots=True)
class PasoundState:
    name: str
    key: int
    short_id: int
    group_key: int


@dataclass(frozen=True, slots=True)
class PasoundStateGroup:
    name: str
    key: int
    short_id: int
    states: tuple[PasoundState, ...]


@dataclass(frozen=True, slots=True)
class PasoundEvent:
    name: str
    key: int
    short_id: int
    bank_key: int
    radius: float
    """Largest attenuation distance (inferred); `float32` max when the event is not attenuated."""

    radius_squared: float
    duration_ms: int
    """Inferred duration; `ENDLESS_DURATION` for looping or open-ended events."""

    flags: int
    lists: tuple[tuple[bytes, ...], ...]
    """The five stored lists, each item kept as its raw bytes (see `EVENT_LIST_ITEM_SIZES`)."""

    radius_bits: int = 0
    radius_squared_bits: int = 0

    @property
    def attenuated(self) -> bool:
        return self.radius_bits != _FLT_MAX_BITS

    @property
    def endless(self) -> bool:
        return self.duration_ms == ENDLESS_DURATION

    def list_keys(self) -> tuple[int, ...]:
        """Every non-zero u32 stored in the event's lists, in order."""

        keys: list[int] = []
        for items in self.lists:
            for item in items:
                keys.extend(value for (value,) in _STRUCT_U32.iter_unpack(item) if value)
        return tuple(keys)


@dataclass(frozen=True, slots=True)
class PasoundBank:
    name: str
    key: int
    short_id: int
    flags: int
    event_keys: tuple[int, ...]

    @property
    def localized(self) -> bool:
        """Flag 0 marks exactly the banks shipped per language (`sound/windows/<lang>/`)."""

        return self.flags == 0

    @property
    def file_name(self) -> str:
        return f"{self.short_id}.bnk"


@dataclass(frozen=True, slots=True)
class PasoundFile:
    version: int
    devices: tuple[PasoundDevice, ...] = ()
    switch_groups: tuple[PasoundSwitchGroup, ...] = ()
    events: tuple[PasoundEvent, ...] = ()
    banks: tuple[PasoundBank, ...] = ()
    state_groups: tuple[PasoundStateGroup, ...] = ()
    game_parameters: tuple[PasoundNamed, ...] = ()
    triggers: tuple[PasoundNamed, ...] = ()
    aux_buses: tuple[PasoundNamed, ...] = ()
    unidentified: tuple[PasoundNamed, ...] = ()
    """`f` records; their role is not known."""

    tag_order: str = ""
    """One tag character per record, in stored order."""

    size: int = 0

    @property
    def record_count(self) -> int:
        return len(self.tag_order)


class _Reader:
    __slots__ = ("data", "offset")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    def need(self, size: int) -> int:
        start = self.offset
        if start + size > len(self.data):
            raise PasoundError("The file ends inside a record", start)
        self.offset = start + size
        return start

    def u8(self) -> int:
        return self.data[self.need(1)]

    def u32(self) -> int:
        return _STRUCT_U32.unpack_from(self.data, self.need(4))[0]

    def count(self) -> int:
        offset = self.offset
        value = self.u32()
        if value > _MAXIMUM_COUNT:
            raise PasoundError(f"A list claims {value:,} items", offset)
        return value

    def name(self) -> tuple[bytes, str]:
        offset = self.offset
        length = self.u8()
        if length == 0:
            raise PasoundError("A record has an empty name", offset)
        raw = bytes(self.data[self.need(length):self.offset])
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as error:
            raise PasoundError(f"A name is not text: {error}", offset) from error
        return raw, text

    def keyed_name(self) -> tuple[str, int, int]:
        offset = self.offset
        raw, text = self.name()
        key, short_id = _STRUCT_KEYS.unpack_from(self.data, self.need(8))
        if key != pasound_key(raw):
            raise PasoundError(f"{text!r} does not carry its Pearl Abyss key", offset)
        if short_id != wwise_short_id(raw):
            raise PasoundError(f"{text!r} does not carry its Wwise ShortID", offset)
        return text, key, short_id


def parse_pasound(data: bytes) -> PasoundFile:
    """Decodes a whole `.pasound`, refusing anything that does not end exactly on its last record."""

    data = bytes(data)
    if len(data) < 2:
        raise PasoundError("Too short to be a .pasound", 0)
    version = struct.unpack_from("<H", data, 0)[0]
    if version != PASOUND_VERSION:
        raise PasoundError(f"Version {version} is not decoded (only {PASOUND_VERSION})", 0)
    reader = _Reader(data)
    reader.offset = 2
    devices: list[PasoundDevice] = []
    switch_groups: list[PasoundSwitchGroup] = []
    events: list[PasoundEvent] = []
    banks: list[PasoundBank] = []
    state_groups: list[PasoundStateGroup] = []
    named: dict[str, list[PasoundNamed]] = {"R": [], "T": [], "V": [], "f": []}
    order: list[str] = []
    while reader.offset < len(data):
        tag_offset = reader.offset
        tag = chr(reader.u8())
        if tag == "O":
            short_id = reader.u32()
            raw, text = reader.name()
            if short_id != wwise_short_id(raw):
                raise PasoundError(f"Device {text!r} does not carry its Wwise ShortID", tag_offset)
            devices.append(PasoundDevice(text, short_id))
        elif tag == "S":
            text, key, short_id = reader.keyed_name()
            unknown = reader.u32()
            unknown_flag = reader.u8()
            switches = []
            for _index in range(reader.count()):
                child_offset = reader.offset
                child, child_key, child_id = reader.keyed_name()
                group_key, child_unknown = reader.u32(), reader.u32()
                if group_key != key:
                    raise PasoundError(f"Switch {child!r} names another group", child_offset)
                switches.append(PasoundSwitch(child, child_key, child_id, group_key, child_unknown))
            switch_groups.append(PasoundSwitchGroup(text, key, short_id, unknown, unknown_flag, tuple(switches)))
        elif tag == "s":
            text, key, short_id = reader.keyed_name()
            states = []
            for _index in range(reader.count()):
                child_offset = reader.offset
                child, child_key, child_id = reader.keyed_name()
                group_key = reader.u32()
                if group_key != key:
                    raise PasoundError(f"State {child!r} names another group", child_offset)
                states.append(PasoundState(child, child_key, child_id, group_key))
            state_groups.append(PasoundStateGroup(text, key, short_id, tuple(states)))
        elif tag == "E":
            text, key, short_id = reader.keyed_name()
            fixed = reader.need(_STRUCT_EVENT.size)
            bank_key, radius, radius_squared, duration, flags = _STRUCT_EVENT.unpack_from(data, fixed)
            radius_bits, radius_squared_bits = _STRUCT_KEYS.unpack_from(data, fixed + 4)
            lists = []
            for item_size in EVENT_LIST_ITEM_SIZES:
                count = reader.count()
                start = reader.need(item_size * count)
                lists.append(tuple(data[start + item_size * i:start + item_size * (i + 1)] for i in range(count)))
            events.append(PasoundEvent(
                text, key, short_id, bank_key, radius, radius_squared, duration, flags, tuple(lists),
                radius_bits, radius_squared_bits,
            ))
        elif tag == "B":
            text, key, short_id = reader.keyed_name()
            flags = reader.u8()
            count = reader.count()
            start = reader.need(4 * count)
            keys = struct.unpack_from(f"<{count}I", data, start) if count else ()
            banks.append(PasoundBank(text, key, short_id, flags, tuple(keys)))
        elif tag in named:
            text, key, short_id = reader.keyed_name()
            named[tag].append(PasoundNamed(text, key, short_id))
        else:
            raise PasoundError(f"Unknown record tag 0x{ord(tag):02X}", tag_offset)
        order.append(tag)
    result = PasoundFile(
        version, tuple(devices), tuple(switch_groups), tuple(events), tuple(banks), tuple(state_groups),
        tuple(named["R"]), tuple(named["T"]), tuple(named["V"]), tuple(named["f"]), "".join(order), len(data),
    )
    _verify_bank_links(result)
    return result


def _verify_bank_links(result: PasoundFile) -> None:
    bank_keys = {bank.key for bank in result.banks}
    event_keys = {event.key for event in result.events}
    for event in result.events:
        if event.bank_key not in bank_keys:
            raise PasoundError(f"Event {event.name!r} names a bank the file does not list")
    for bank in result.banks:
        for key in bank.event_keys:
            if key not in event_keys:
                raise PasoundError(f"Bank {bank.name!r} lists an event the file does not hold")


def unresolved_event_list_keys(result: PasoundFile) -> tuple[tuple[str, int], ...]:
    """(event, key) pairs whose list keys name no switch group or switch in the same file."""

    known = {group.key for group in result.switch_groups}
    known.update(switch.key for group in result.switch_groups for switch in group.switches)
    return tuple((event.name, key) for event in result.events for key in event.list_keys() if key not in known)


def pasound_path(root: str, language: str = DEFAULT_PASOUND_LANGUAGE) -> str:
    return f"{root}/bin__/windows/soundbanksinfo_{language}.pasound"


def pasound_root_and_language(path: str) -> tuple[str, str]:
    """`("sound", "english(us)")` for a shipped `.pasound` path; empty strings otherwise."""

    parts = str(path or "").replace("\\", "/").strip("/").casefold().split("/")
    if len(parts) != 4 or parts[1:3] != ["bin__", "windows"] or not parts[3].endswith(PASOUND_EXTENSION):
        return "", ""
    stem = parts[3][: -len(PASOUND_EXTENSION)]
    if not stem.startswith("soundbanksinfo_"):
        return "", ""
    return parts[0], stem[len("soundbanksinfo_"):]


def bank_path_root(path: str) -> tuple[str, int, str]:
    """`(root, bank short id, language folder)` for a numeric bank path such as `sound/windows/korean/12.bnk`."""

    parts = str(path or "").replace("\\", "/").strip("/").casefold().split("/")
    if len(parts) not in (3, 4) or parts[1] != "windows" or not parts[-1].endswith(".bnk"):
        return "", 0, ""
    try:
        short_id = int(parts[-1][:-4])
    except ValueError:
        return "", 0, ""
    return parts[0], short_id, parts[2] if len(parts) == 4 else ""


# --------------------------------------------------------------------------- name index


@dataclass(frozen=True, slots=True)
class WwiseName:
    kind: str
    """`event`, `bank`, `switch_group`, `switch`, `state_group`, `state`, `game_parameter`,
    `trigger`, `aux_bus`, `audio_device` or `unidentified`."""

    name: str
    root: str


@dataclass(slots=True)
class _RootIndex:
    root: str
    language: str
    source: PasoundFile
    by_short_id: dict[int, list[WwiseName]] = field(default_factory=dict)
    by_key: dict[int, list[WwiseName]] = field(default_factory=dict)
    events_by_id: dict[int, PasoundEvent] = field(default_factory=dict)
    events_by_key: dict[int, PasoundEvent] = field(default_factory=dict)
    banks_by_id: dict[int, PasoundBank] = field(default_factory=dict)
    banks_by_key: dict[int, PasoundBank] = field(default_factory=dict)


class WwiseNameIndex:
    """Plain names for Wwise ids, per archive root (`sound`, `soundcommon`).

    The same name recurs across kinds (a game parameter and an effect share set, say), so a
    lookup by id returns every match unless a kind is asked for. Ids are Wwise ShortIDs
    unless a method says it takes a Pearl Abyss key.
    """

    def __init__(self, files: Mapping[str, PasoundFile], *, language: str = DEFAULT_PASOUND_LANGUAGE) -> None:
        self.language = language
        self._roots: dict[str, _RootIndex] = {}
        for root, source in files.items():
            self._roots[str(root).casefold()] = self._build(str(root).casefold(), source)

    @staticmethod
    def _build(root: str, source: PasoundFile) -> _RootIndex:
        index = _RootIndex(root, "", source)

        def add(kind: str, name: str, short_id: int, key: int | None) -> None:
            item = WwiseName(kind, name, root)
            index.by_short_id.setdefault(short_id, []).append(item)
            if key is not None:
                index.by_key.setdefault(key, []).append(item)

        for device in source.devices:
            add("audio_device", device.name, device.short_id, None)
        for group in source.switch_groups:
            add("switch_group", group.name, group.short_id, group.key)
            for switch in group.switches:
                add("switch", switch.name, switch.short_id, switch.key)
        for group in source.state_groups:
            add("state_group", group.name, group.short_id, group.key)
            for state in group.states:
                add("state", state.name, state.short_id, state.key)
        for event in source.events:
            add("event", event.name, event.short_id, event.key)
            index.events_by_id[event.short_id] = event
            index.events_by_key[event.key] = event
        for bank in source.banks:
            add("bank", bank.name, bank.short_id, bank.key)
            index.banks_by_id[bank.short_id] = bank
            index.banks_by_key[bank.key] = bank
        for kind, records in (("game_parameter", source.game_parameters), ("trigger", source.triggers),
                              ("aux_bus", source.aux_buses), ("unidentified", source.unidentified)):
            for record in records:
                add(kind, record.name, record.short_id, record.key)
        return index

    # ------------------------------------------------------------------ queries

    @property
    def roots(self) -> tuple[str, ...]:
        return tuple(self._roots)

    def source(self, root: str) -> PasoundFile | None:
        found = self._roots.get(str(root).casefold())
        return found.source if found is not None else None

    def _scoped(self, root: str = "") -> Iterable[_RootIndex]:
        if root:
            found = self._roots.get(str(root).casefold())
            return (found,) if found is not None else ()
        return self._roots.values()

    def names_for_id(self, short_id: int, *, root: str = "", kind: str = "") -> tuple[WwiseName, ...]:
        found: list[WwiseName] = []
        for index in self._scoped(root):
            for item in index.by_short_id.get(int(short_id), ()):
                if not kind or item.kind == kind:
                    found.append(item)
        return tuple(found)

    def name_for_id(self, short_id: int, *, root: str = "", kind: str = "") -> str:
        """The first name with this ShortID (of `kind` when given), or ""."""

        found = self.names_for_id(short_id, root=root, kind=kind)
        return found[0].name if found else ""

    def name_for_key(self, key: int, *, root: str = "") -> str:
        for index in self._scoped(root):
            items = index.by_key.get(int(key))
            if items:
                return items[0].name
        return ""

    def event(self, short_id: int, *, root: str = "") -> PasoundEvent | None:
        for index in self._scoped(root):
            found = index.events_by_id.get(int(short_id))
            if found is not None:
                return found
        return None

    def event_name(self, short_id: int, *, root: str = "") -> str:
        found = self.event(short_id, root=root)
        return found.name if found is not None else ""

    def bank(self, short_id: int, *, root: str = "") -> PasoundBank | None:
        for index in self._scoped(root):
            found = index.banks_by_id.get(int(short_id))
            if found is not None:
                return found
        return None

    def bank_name(self, short_id: int, *, root: str = "") -> str:
        found = self.bank(short_id, root=root)
        return found.name if found is not None else ""

    def bank_for_path(self, path: str) -> PasoundBank | None:
        root, short_id, _language = bank_path_root(path)
        return self.bank(short_id, root=root) if root else None

    def event_for_key(self, key: int, *, root: str = "") -> tuple[str, PasoundEvent] | None:
        """(root, event) for a Pearl Abyss event key, as action chart sound events store them."""

        for index in self._scoped(root):
            event = index.events_by_key.get(int(key))
            if event is not None:
                return index.root, event
        return None

    def bank_for_key(self, key: int, *, root: str = "") -> PasoundBank | None:
        for index in self._scoped(root):
            bank = index.banks_by_key.get(int(key))
            if bank is not None:
                return bank
        return None

    def event_bank(self, event_short_id: int, *, root: str = "") -> PasoundBank | None:
        """The bank an event is built into, by the event's ShortID."""

        for index in self._scoped(root):
            event = index.events_by_id.get(int(event_short_id))
            if event is not None:
                return index.banks_by_key.get(event.bank_key)
        return None

    def events_in_bank(self, bank_short_id: int, *, root: str = "") -> tuple[PasoundEvent, ...]:
        for index in self._scoped(root):
            bank = index.banks_by_id.get(int(bank_short_id))
            if bank is not None:
                return tuple(index.events_by_key[key] for key in bank.event_keys if key in index.events_by_key)
        return ()

    def banks(self, *, root: str = "") -> tuple[tuple[str, PasoundBank], ...]:
        return tuple((index.root, bank) for index in self._scoped(root) for bank in index.source.banks)

    def events(self, *, root: str = "") -> tuple[tuple[str, PasoundEvent], ...]:
        return tuple((index.root, event) for index in self._scoped(root) for event in index.source.events)

    def aux_bus_name(self, short_id: int, *, root: str = "") -> str:
        return self.name_for_id(short_id, root=root, kind="aux_bus")

    def device_name(self, short_id: int, *, root: str = "") -> str:
        return self.name_for_id(short_id, root=root, kind="audio_device")

    def switch_name(self, short_id: int, *, root: str = "") -> str:
        return self.name_for_id(short_id, root=root, kind="switch") or self.name_for_id(
            short_id, root=root, kind="switch_group"
        )

    def state_name(self, short_id: int, *, root: str = "") -> str:
        return self.name_for_id(short_id, root=root, kind="state") or self.name_for_id(
            short_id, root=root, kind="state_group"
        )

    def game_parameter_name(self, short_id: int, *, root: str = "") -> str:
        return self.name_for_id(short_id, root=root, kind="game_parameter")

    def describe_id(self, short_id: int, *, root: str = "") -> str:
        """`name (kind)` for display next to a raw id, or "" when the id has no name."""

        found = self.names_for_id(short_id, root=root)
        if not found:
            return ""
        first = found[0]
        return first.name if first.kind == "event" else f"{first.name} ({first.kind.replace('_', ' ')})"

    def counts(self) -> dict[str, dict[str, int]]:
        result = {}
        for index in self._roots.values():
            source = index.source
            result[index.root] = {
                "events": len(source.events), "banks": len(source.banks), "switch_groups": len(source.switch_groups),
                "switches": sum(len(group.switches) for group in source.switch_groups),
                "state_groups": len(source.state_groups),
                "states": sum(len(group.states) for group in source.state_groups),
                "game_parameters": len(source.game_parameters), "triggers": len(source.triggers),
                "aux_buses": len(source.aux_buses), "audio_devices": len(source.devices),
            }
        return result

    def hash_matched_names(self, short_ids: Iterable[int], extra_words: Iterable[str] = ()) -> dict[int, str]:
        """Names for ids `.pasound` does not store (normal audio buses), found by hashing candidate words.

        Candidates are every stored name, every run of its `_`-separated words, those runs with a
        `bus_` or `master_` prefix, and `extra_words`. A match is a guess: FNV-1 32 can collide, and
        the game never states these names.
        """

        wanted = {int(value) for value in short_ids}
        if not wanted:
            return {}
        words: set[str] = {str(word).casefold() for word in extra_words}
        for index in self._roots.values():
            for items in index.by_short_id.values():
                for item in items:
                    parts = item.name.casefold().split("_")
                    for end in range(1, len(parts) + 1):
                        for start in range(end):
                            words.add("_".join(parts[start:end]))
        found: dict[int, str] = {}
        for word in sorted(words):
            for candidate in (word, "bus_" + word, "master_" + word):
                short_id = wwise_short_id(candidate)
                if short_id in wanted and short_id not in found:
                    found[short_id] = candidate
        return found


COMMON_BUS_WORDS = (
    "master audio bus", "master secondary bus", "bgm", "sfx", "voice", "ui", "env", "music", "dialogue",
    "motion", "cinematic", "cutscene", "ambience",
)
"""Extra candidates for `WwiseNameIndex.hash_matched_names` (Wwise's default bus names and common words)."""


# --------------------------------------------------------------------------- loading and cache

ReadBytes = Callable[[str], bytes | None]
"""Returns the bytes of an archive path, or None when the archives do not hold it."""


def build_wwise_name_index(read_bytes: ReadBytes, *, language: str = DEFAULT_PASOUND_LANGUAGE) -> WwiseNameIndex:
    """Reads `sound/` and `soundcommon/` `.pasound` for `language` (English when it is missing).

    A root whose file is missing is left out; one that does not decode raises `PasoundError`.
    """

    files: dict[str, PasoundFile] = {}
    chosen = language
    for root in PASOUND_ROOTS:
        data = None
        for candidate in (language, DEFAULT_PASOUND_LANGUAGE, *PASOUND_LANGUAGES):
            data = read_bytes(pasound_path(root, candidate))
            if data is not None:
                if root == PASOUND_ROOTS[0]:
                    chosen = candidate
                break
        if data is not None:
            files[root] = parse_pasound(data)
    return WwiseNameIndex(files, language=chosen)


class WwiseNameIndexCache:
    """One index per archive state, shared by every tool. Thread-safe; building runs on the caller's thread.

    `signature` identifies the archive state (for example the `.pasound` entries' offsets and
    sizes): a changed signature rebuilds, an unchanged one returns the built index.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._signature: object = None
        self._index: WwiseNameIndex | None = None
        self._error: str = ""

    def current(self) -> WwiseNameIndex | None:
        """The last built index without building one (safe on the UI thread)."""

        with self._lock:
            return self._index

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def get(self, signature: object, build: Callable[[], WwiseNameIndex]) -> WwiseNameIndex | None:
        with self._lock:
            if self._signature == signature and (self._index is not None or self._error):
                return self._index
        with self._build_lock:
            with self._lock:
                if self._signature == signature and (self._index is not None or self._error):
                    return self._index
            try:
                index, error = build(), ""
            except (PasoundError, OSError, ValueError) as failure:
                index, error = None, str(failure)
            with self._lock:
                self._signature, self._index, self._error = signature, index, error
            return index

    def clear(self) -> None:
        with self._lock:
            self._signature, self._index, self._error = None, None, ""


SHARED_WWISE_NAME_INDEX = WwiseNameIndexCache()
"""The process-wide cache Browse Archives, Audio & Voiceover and the bank editor share."""


def current_wwise_name_index() -> WwiseNameIndex | None:
    """The shared index if one has been built; never reads archives."""

    return SHARED_WWISE_NAME_INDEX.current()


EntryLookup = Callable[[str], Sequence[object]]
"""Returns every archive entry stored at a normalized (lower-case, `/`) path."""


def entry_lookup_from_mapping(entries_by_normalized_path: Mapping[str, Sequence[object]]) -> EntryLookup:
    """For Browse Archives' `archive_entries_by_normalized_path` (keys are `path.casefold()`).

    Takes its 16 `.pasound` paths out of the mapping now, so the lookup can be handed to a worker
    while the mapping is replaced by a rescan.
    """

    found: dict[str, tuple[object, ...]] = {}
    for root in PASOUND_ROOTS:
        for language in PASOUND_LANGUAGES:
            path = pasound_path(root, language)
            entries = entries_by_normalized_path.get(path) if entries_by_normalized_path else None
            if entries:
                found[path] = tuple(entries) if isinstance(entries, (list, tuple)) else (entries,)
    return lambda path: found.get(path, ())


def entry_lookup_from_entries(entries: Iterable[object]) -> EntryLookup:
    """Scans a flat listing once for its `.pasound` entries."""

    found: dict[str, list[object]] = {}
    for entry in entries:
        path = str(getattr(entry, "path", "") or "")
        if path[-len(PASOUND_EXTENSION):].casefold() == PASOUND_EXTENSION:
            found.setdefault(path.replace("\\", "/").strip("/").casefold(), []).append(entry)
    return lambda path: found.get(path, ())


def wwise_name_index_for_archives(
    lookup: EntryLookup,
    *,
    language: str = DEFAULT_PASOUND_LANGUAGE,
    cache: WwiseNameIndexCache | None = None,
) -> WwiseNameIndex | None:
    """The shared index for the scanned archives, built from their `.pasound` on first use.

    Reads archives, so call it off the UI thread. Returns None when the archives hold no
    `.pasound` or it does not decode; `cache.error` then says why.
    """

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.domain.archives.filters import active_archive_entry_for_virtual_path

    cache = cache if cache is not None else SHARED_WWISE_NAME_INDEX
    chosen: dict[str, object] = {}
    for root in PASOUND_ROOTS:
        for candidate in (language, DEFAULT_PASOUND_LANGUAGE, *PASOUND_LANGUAGES):
            path = pasound_path(root, candidate)
            entries = tuple(lookup(path))
            if entries:
                active = entries[0] if len(entries) == 1 else active_archive_entry_for_virtual_path(entries)
                if active is not None:
                    chosen[path] = active
    signature = (language, tuple(sorted(
        (path, str(getattr(entry, "paz_file", "")), int(getattr(entry, "offset", 0) or 0),
         int(getattr(entry, "comp_size", 0) or 0), int(getattr(entry, "orig_size", 0) or 0))
        for path, entry in chosen.items()
    )))
    if not chosen:
        return None

    def read(path: str) -> bytes | None:
        entry = chosen.get(path)
        return read_archive_entry_data(entry)[0] if entry is not None else None

    return cache.get(signature, lambda: build_wwise_name_index(read, language=language))


__all__ = [
    "COMMON_BUS_WORDS",
    "DEFAULT_PASOUND_LANGUAGE",
    "ENDLESS_DURATION",
    "EVENT_LIST_ITEM_SIZES",
    "PASOUND_LANGUAGES",
    "PASOUND_ROOTS",
    "PASOUND_VERSION",
    "SHARED_WWISE_NAME_INDEX",
    "PasoundBank",
    "PasoundDevice",
    "PasoundError",
    "PasoundEvent",
    "PasoundFile",
    "PasoundNamed",
    "PasoundState",
    "PasoundStateGroup",
    "PasoundSwitch",
    "PasoundSwitchGroup",
    "WwiseName",
    "WwiseNameIndex",
    "WwiseNameIndexCache",
    "bank_path_root",
    "build_wwise_name_index",
    "current_wwise_name_index",
    "entry_lookup_from_entries",
    "entry_lookup_from_mapping",
    "parse_pasound",
    "pasound_key",
    "pasound_path",
    "pasound_root_and_language",
    "unresolved_event_list_keys",
    "wwise_name_index_for_archives",
    "wwise_short_id",
]
