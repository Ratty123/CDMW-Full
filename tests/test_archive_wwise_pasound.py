"""`.pasound` decoder and the shared Wwise name index.

The synthetic file is built here from invented names by a test-only encoder; the same encoder
re-encodes every shipped file in the `real_game` gate, which proves the decoder keeps every byte.
"""

from __future__ import annotations

import struct
import unittest
from collections import Counter

import pytest

from cdmw.core.archive_wwise_pasound import (
    ENDLESS_DURATION,
    EVENT_LIST_ITEM_SIZES,
    PasoundBank,
    PasoundDevice,
    PasoundError,
    PasoundEvent,
    PasoundFile,
    PasoundNamed,
    PasoundState,
    PasoundStateGroup,
    PasoundSwitch,
    PasoundSwitchGroup,
    WwiseNameIndex,
    WwiseNameIndexCache,
    bank_path_root,
    build_wwise_name_index,
    parse_pasound,
    pasound_key,
    pasound_path,
    pasound_root_and_language,
    unresolved_event_list_keys,
    wwise_short_id,
)


def _name(text: str) -> bytes:
    raw = text.encode("utf-8")
    return bytes([len(raw)]) + raw


def _keyed(text: str) -> bytes:
    return _name(text) + struct.pack("<II", pasound_key(text), wwise_short_id(text))


def encode_pasound(source: PasoundFile) -> bytes:
    """Test-only encoder: rebuilds a file from the decoded records in stored order."""

    queues = {
        "O": iter(source.devices), "S": iter(source.switch_groups), "E": iter(source.events),
        "B": iter(source.banks), "s": iter(source.state_groups), "R": iter(source.game_parameters),
        "T": iter(source.triggers), "V": iter(source.aux_buses), "f": iter(source.unidentified),
    }
    out = bytearray(struct.pack("<H", source.version))
    for tag in source.tag_order:
        record = next(queues[tag])
        out += tag.encode("ascii")
        if tag == "O":
            out += struct.pack("<I", record.short_id) + _name(record.name)
        elif tag == "S":
            out += _keyed(record.name) + struct.pack("<IBI", record.unknown, record.unknown_flag, len(record.switches))
            for switch in record.switches:
                out += _keyed(switch.name) + struct.pack("<II", switch.group_key, switch.unknown)
        elif tag == "s":
            out += _keyed(record.name) + struct.pack("<I", len(record.states))
            for state in record.states:
                out += _keyed(state.name) + struct.pack("<I", state.group_key)
        elif tag == "E":
            out += _keyed(record.name) + struct.pack(
                "<IIIIB", record.bank_key, record.radius_bits, record.radius_squared_bits, record.duration_ms,
                record.flags,
            )
            for items in record.lists:
                out += struct.pack("<I", len(items)) + b"".join(items)
        elif tag == "B":
            out += _keyed(record.name) + struct.pack(f"<BI{len(record.event_keys)}I", record.flags,
                                                     len(record.event_keys), *record.event_keys)
        else:
            out += _keyed(record.name)
    return bytes(out)


def _float_bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def _event(name: str, bank: str, *, radius: float | None = 25.0, duration: int = 1500, flags: int = 0,
           lists=((), (), (), (), ())) -> PasoundEvent:
    radius_bits = 0x7F7FFFFF if radius is None else _float_bits(radius)
    squared_bits = 0x7F7FFFFF if radius is None else _float_bits(radius * radius)
    as_float = lambda bits: struct.unpack("<f", struct.pack("<I", bits))[0]
    return PasoundEvent(name, pasound_key(name), wwise_short_id(name), pasound_key(bank), as_float(radius_bits),
                        as_float(squared_bits), duration, flags, tuple(tuple(items) for items in lists),
                        radius_bits, squared_bits)


def synthetic_pasound() -> PasoundFile:
    group = "zz_surface"
    switches = tuple(
        PasoundSwitch(name, pasound_key(name), wwise_short_id(name), pasound_key(group), 0x1000 + index)
        for index, name in enumerate(("zz_grass", "zz_stone"))
    )
    states = tuple(
        PasoundState(name, pasound_key(name), wwise_short_id(name), pasound_key("zz_weather"))
        for name in ("zz_rain", "zz_clear")
    )
    key = struct.Struct("<I").pack
    switch_lists = (
        (key(pasound_key(group)),), (key(switches[0].key),), (key(pasound_key(group)) + bytes(8),),
        tuple(key(pasound_key(group)) + key(item.key) + bytes(16) for item in switches),
        (key(pasound_key(group)) + key(switches[1].key),),
    )
    events = (
        _event("zz_step", "zz_bank_steps", flags=0x18, lists=switch_lists),
        _event("zz_loop_lp", "zz_bank_steps", radius=None, duration=ENDLESS_DURATION, flags=1),
        _event("zz_voice_line", "zz_bank_voice", duration=2300, flags=0x10),
    )
    banks = (
        PasoundBank("Init", pasound_key("Init"), wwise_short_id("Init"), 15, ()),
        PasoundBank("zz_bank_steps", pasound_key("zz_bank_steps"), wwise_short_id("zz_bank_steps"), 15,
                    (events[0].key, events[1].key)),
        PasoundBank("zz_bank_voice", pasound_key("zz_bank_voice"), wwise_short_id("zz_bank_voice"), 0,
                    (events[2].key,)),
    )
    named = lambda text: PasoundNamed(text, pasound_key(text), wwise_short_id(text))
    return PasoundFile(
        3,
        devices=(PasoundDevice("ZZ_SPEAKER", wwise_short_id("ZZ_SPEAKER")),),
        switch_groups=(PasoundSwitchGroup(group, pasound_key(group), wwise_short_id(group), 0x4242, 0, switches),),
        events=events,
        banks=banks,
        state_groups=(PasoundStateGroup("zz_weather", pasound_key("zz_weather"), wwise_short_id("zz_weather"), states),),
        game_parameters=(named("zz_bus_vol_sfx"),),
        triggers=(named("zz_stinger"),),
        aux_buses=(named("zz_reverb_aux"),),
        unidentified=(named("zz_preset"),),
        tag_order="OSEEEBBBsRTVf",
    )


class HashTests(unittest.TestCase):
    def test_short_id_is_fnv1_of_the_lower_cased_name(self) -> None:
        # Published Wwise behaviour: ShortID = FNV-1 32 of the lower-cased name.
        self.assertEqual(wwise_short_id("Play_Footstep"), wwise_short_id("play_footstep"))
        self.assertEqual(wwise_short_id(""), 0x811C9DC5)
        self.assertEqual(wwise_short_id("a"), 0x050C5D7E)

    def test_pasound_key_is_case_insensitive(self) -> None:
        self.assertEqual(pasound_key("ENV_Rain"), pasound_key("env_rain"))
        self.assertNotEqual(pasound_key("env_rain"), wwise_short_id("env_rain"))


class SyntheticDecodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = synthetic_pasound()
        self.data = encode_pasound(self.source)

    def test_every_record_round_trips(self) -> None:
        decoded = parse_pasound(self.data)
        self.assertEqual(decoded.tag_order, self.source.tag_order)
        self.assertEqual(decoded.events, self.source.events)
        self.assertEqual(decoded.banks, self.source.banks)
        self.assertEqual(decoded.switch_groups, self.source.switch_groups)
        self.assertEqual(decoded.state_groups, self.source.state_groups)
        self.assertEqual(encode_pasound(decoded), self.data)
        self.assertEqual(decoded.size, len(self.data))
        self.assertEqual(unresolved_event_list_keys(decoded), ())

    def test_event_fields_read_as_stored(self) -> None:
        decoded = parse_pasound(self.data)
        step, loop, _voice = decoded.events
        self.assertTrue(step.attenuated)
        self.assertEqual((step.radius, step.radius_squared), (25.0, 625.0))
        self.assertEqual([len(items) for items in step.lists], [1, 1, 1, 2, 1])
        self.assertEqual([len(item) for items in step.lists for item in items[:1]], list(EVENT_LIST_ITEM_SIZES))
        self.assertFalse(loop.attenuated)
        self.assertTrue(loop.endless)

    def test_a_trailing_byte_is_refused(self) -> None:
        with self.assertRaises(PasoundError):
            parse_pasound(self.data + b"\x00")

    def test_a_truncated_file_is_refused(self) -> None:
        for cut in (3, len(self.data) // 2, len(self.data) - 1):
            with self.subTest(cut=cut), self.assertRaises(PasoundError):
                parse_pasound(self.data[:cut])

    def test_a_wrong_hash_is_refused(self) -> None:
        data = bytearray(self.data)
        name_end = self.data.index(b"zz_surface") + len("zz_surface")
        data[name_end] ^= 0xFF
        with self.assertRaisesRegex(PasoundError, "Pearl Abyss key"):
            parse_pasound(bytes(data))

    def test_another_version_and_unknown_tags_are_refused(self) -> None:
        with self.assertRaisesRegex(PasoundError, "Version 4"):
            parse_pasound(b"\x04\x00" + self.data[2:])
        with self.assertRaisesRegex(PasoundError, "Unknown record tag"):
            parse_pasound(self.data + b"Q")

    def test_an_event_in_an_unlisted_bank_is_refused(self) -> None:
        broken = PasoundFile(3, events=self.source.events[:1], banks=(), tag_order="E")
        with self.assertRaisesRegex(PasoundError, "names a bank"):
            parse_pasound(encode_pasound(broken))


class NameIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.index = WwiseNameIndex({"sound": synthetic_pasound()})

    def test_events_banks_and_groups_resolve_by_short_id(self) -> None:
        index = self.index
        self.assertEqual(index.event_name(wwise_short_id("zz_step")), "zz_step")
        self.assertEqual(index.bank_name(wwise_short_id("zz_bank_voice")), "zz_bank_voice")
        self.assertEqual(index.event_bank(wwise_short_id("zz_voice_line")).name, "zz_bank_voice")
        self.assertEqual([event.name for event in index.events_in_bank(wwise_short_id("zz_bank_steps"))],
                         ["zz_step", "zz_loop_lp"])
        self.assertEqual(index.switch_name(wwise_short_id("zz_grass")), "zz_grass")
        self.assertEqual(index.state_name(wwise_short_id("zz_weather")), "zz_weather")
        self.assertEqual(index.aux_bus_name(wwise_short_id("zz_reverb_aux")), "zz_reverb_aux")
        self.assertEqual(index.device_name(wwise_short_id("ZZ_SPEAKER")), "ZZ_SPEAKER")
        self.assertEqual(index.describe_id(wwise_short_id("zz_surface")), "zz_surface (switch group)")
        self.assertEqual(index.name_for_key(pasound_key("zz_stone")), "zz_stone")
        self.assertEqual(index.describe_id(12345), "")

    def test_roots_are_kept_apart(self) -> None:
        index = WwiseNameIndex({"sound": synthetic_pasound(), "soundcommon": PasoundFile(3)})
        bank_id = wwise_short_id("zz_bank_steps")
        self.assertEqual(index.bank_name(bank_id, root="sound"), "zz_bank_steps")
        self.assertEqual(index.bank_name(bank_id, root="soundcommon"), "")
        self.assertEqual(index.bank_for_path(f"sound/windows/{bank_id}.bnk").name, "zz_bank_steps")
        self.assertIsNone(index.bank_for_path(f"soundcommon/windows/{bank_id}.bnk"))

    def test_hash_matched_names_are_found_only_for_missing_ids(self) -> None:
        wanted = {wwise_short_id("bus_vol"), wwise_short_id("master audio bus"), 7}
        found = self.index.hash_matched_names(wanted, extra_words=("master audio bus",))
        self.assertEqual(found, {wwise_short_id("bus_vol"): "bus_vol",
                                 wwise_short_id("master audio bus"): "master audio bus"})


class LoadingTests(unittest.TestCase):
    def test_paths_and_roots(self) -> None:
        self.assertEqual(pasound_path("soundcommon", "korean"), "soundcommon/bin__/windows/soundbanksinfo_korean.pasound")
        self.assertEqual(pasound_root_and_language("Sound\\bin__\\windows\\SoundBanksInfo_English(US).pasound"),
                         ("sound", "english(us)"))
        self.assertEqual(pasound_root_and_language("sound/other.pasound"), ("", ""))
        self.assertEqual(bank_path_root("sound/windows/korean/12.bnk"), ("sound", 12, "korean"))
        self.assertEqual(bank_path_root("soundcommon/windows/1355168291.bnk"), ("soundcommon", 1355168291, ""))
        self.assertEqual(bank_path_root("sound/windows/notanumber.bnk"), ("", 0, ""))

    def test_build_falls_back_to_english_and_skips_a_missing_root(self) -> None:
        data = encode_pasound(synthetic_pasound())
        reads = []

        def read(path: str):
            reads.append(path)
            return data if path == pasound_path("sound", "english(us)") else None

        index = build_wwise_name_index(read, language="german")
        self.assertEqual(index.roots, ("sound",))
        self.assertEqual(index.language, "english(us)")
        self.assertEqual(reads[0], pasound_path("sound", "german"))

    def test_cache_builds_once_per_signature_and_keeps_failures(self) -> None:
        cache = WwiseNameIndexCache()
        built = []

        def build():
            built.append(1)
            return WwiseNameIndex({"sound": synthetic_pasound()})

        self.assertIsNone(cache.current())
        first = cache.get(("a",), build)
        self.assertIs(cache.get(("a",), build), first)
        self.assertEqual(len(built), 1)

        def broken():
            raise PasoundError("bad")

        self.assertIsNone(cache.get(("b",), broken))
        self.assertIn("bad", cache.error)
        self.assertIsNone(cache.get(("b",), build))
        self.assertEqual(len(built), 1)


# --------------------------------------------------------------------------- read-only game corpus


def _game_pasound_and_banks():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    pasound: dict[str, bytes] = {}
    banks: list[tuple[str, object]] = []
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if path.endswith(".pasound"):
            pasound[path] = read_archive_entry_data(entry)[0]
        elif path.endswith(".bnk"):
            banks.append((path, entry))
    return pasound, banks, read_archive_entry_data


@pytest.mark.real_game
def test_every_shipped_pasound_decodes_to_the_last_byte_and_every_bank_and_event_resolves() -> None:
    from cdmw.core.archive_wwise_hirc import KIND_EVENT, read_hirc_graph

    pasound, banks, read = _game_pasound_and_banks()
    assert len(pasound) == 16, sorted(pasound)
    decoded = {}
    flags, group_flags, bank_flags = Counter(), Counter(), Counter()
    for path, data in sorted(pasound.items()):
        source = parse_pasound(data)
        assert source.size == len(data), path
        assert encode_pasound(source) == data, path
        assert unresolved_event_list_keys(source) == (), path
        for event in source.events:
            flags[event.flags] += 1
            if event.attenuated:
                assert event.radius_squared == struct.unpack("<f", struct.pack("<f", event.radius ** 2))[0]
            else:
                assert event.radius_squared_bits == 0x7F7FFFFF
            if any(event.lists):
                assert event.flags & 0x08, event.name
        group_flags.update(group.unknown_flag for group in source.switch_groups)
        bank_flags.update(bank.flags for bank in source.banks)
        decoded[pasound_root_and_language(path)] = source

    # Values pinned from the 2026-11-24 corpus; a patch that adds others is worth a look.
    assert set(flags) <= {0, 1, 2, 3, 4, 6, 8, 9, 11, 16, 17, 18, 19, 20, 22, 24, 25, 32, 33, 35, 48, 49, 56, 58}
    assert set(group_flags) == {0, 1}
    assert set(bank_flags) == {0, 15}
    english = decoded[("sound", "english(us)")]
    for (root, _language), source in decoded.items():
        reference = english if root == "sound" else decoded[("soundcommon", "english(us)")]
        # Languages store the same records; only some event durations differ.
        assert source.tag_order == reference.tag_order
        assert [event.name for event in source.events] == [event.name for event in reference.events]

    index = WwiseNameIndex({"sound": english, "soundcommon": decoded[("soundcommon", "english(us)")]})
    unnamed_banks, unnamed_events, events = [], [], 0
    localized_mismatch = []
    for path, entry in banks:
        bank = index.bank_for_path(path)
        if bank is None:
            unnamed_banks.append(path)
            continue
        if bank.localized != bool(bank_path_root(path)[2]):
            localized_mismatch.append(path)
        root = bank_path_root(path)[0]
        for node in read_hirc_graph(read(entry)[0]).nodes:
            if node.kind == KIND_EVENT:
                events += 1
                if not index.event_name(node.object_id, root=root):
                    unnamed_events.append((path, node.object_id))
    assert len(banks) >= 3400  # 3,450 on 1.0.0.4014 (3,455 on 1.0.0.3999)
    assert unnamed_banks == []
    assert localized_mismatch == []
    assert events >= 8797
    assert unnamed_events == []
