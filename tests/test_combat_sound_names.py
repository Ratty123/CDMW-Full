"""Sound event keys in action charts resolve to Wwise names through the shared `.pasound` index.

The synthetic charts reuse the builder of `test_action_chart_binary`; the `real_game` test walks
every shipped chart and checks the measured offsets still name `.pasound` records.
"""

from __future__ import annotations

import struct

import pytest

from cdmw.core.action_chart_binary import (
    FRAME_EVENT_KINDS,
    FRAME_EVENT_SIZES,
    FRAME_EVENT_SOUND_KEYS,
    decode_action_chart,
    event_sound_keys,
    frame_event_at,
    walk_frame_events,
)
from cdmw.services.action_chart_edit_service import animation_event_rows
from cdmw.services.combat_sound_service import chart_sound_cues
from tests import test_action_chart_binary as fixtures

SOUND = FRAME_EVENT_KINDS.index("SoundEvent")
VOICE = FRAME_EVENT_KINDS.index("VoiceSound")
EVENT_KEY = 0x1234ABCD
SWITCH_GROUP_KEY = 0x0BADF00D
SWITCH_KEY = 0x00C0FFEE


class _Names:
    """The part of `WwiseNameIndex` the tools use."""

    def __init__(self, mapping):
        self.mapping = mapping

    def name_for_key(self, key: int, *, root: str = "") -> str:
        return self.mapping.get(int(key), "")


def _sound_events() -> bytes:
    sound = bytearray(FRAME_EVENT_SIZES[SOUND])
    struct.pack_into("<5H", sound, 0, SOUND, 0, 0, 0x102, 0xFFFF)
    struct.pack_into("<I", sound, 196, EVENT_KEY)
    voice = bytearray(FRAME_EVENT_SIZES[VOICE])
    struct.pack_into("<5H", voice, 0, VOICE, 0, 0, 0x102, 0xFFFF)
    struct.pack_into("<II", voice, 12, SWITCH_GROUP_KEY, 0)
    struct.pack_into("<I", voice, 32, SWITCH_KEY)
    return bytes(sound) + bytes(voice)


@pytest.fixture
def sound_chart(monkeypatch):
    events = _sound_events()
    monkeypatch.setattr(fixtures, "frame_events", lambda: events)
    # The builder's first animation points at dwords 0 and 8; move the second to the voice event.
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    second = chart.animations[0].events[1]
    struct.pack_into("<I", data, second.offset + 8, FRAME_EVENT_SIZES[SOUND] // 4)
    return bytes(data)


def test_offsets_are_inside_their_events():
    for kind, fields in FRAME_EVENT_SOUND_KEYS.items():
        for _role, offset, _kind in fields:
            assert 12 <= offset <= FRAME_EVENT_SIZES[kind] - 4


def test_keys_resolve_through_the_name_index(sound_chart):
    chart = decode_action_chart(sound_chart)
    names = _Names({EVENT_KEY: "sfx_wpn_sword_swing", SWITCH_GROUP_KEY: "voice", SWITCH_KEY: "atk_ready"})
    events = walk_frame_events(sound_chart, chart.frame_event_buffer)
    assert [event.kind for event in events] == [SOUND, VOICE]
    assert [(key.role, key.key) for key in event_sound_keys(sound_chart, events[0])] == [("event", EVENT_KEY)]

    cues = chart_sound_cues(chart, sound_chart, names, animation=0)
    assert [cue.label for cue in cues] == ["sfx_wpn_sword_swing", "atk_ready"]
    assert cues[0].event_key == EVENT_KEY and cues[1].event_key == 0

    rows = animation_event_rows(chart, sound_chart, 0, names=names)
    assert rows[0].sounds == (("event", EVENT_KEY, "sfx_wpn_sword_swing"),)
    # Names are shown, never offered as editable text; the key itself is a typed number (Tier A).
    assert all(not isinstance(value, str) for _name, value in rows[0].fields)
    assert rows[0].field_value("event key") == EVENT_KEY
    assert rows[1].sound_text == "switch group: voice, switch: atk_ready"


def test_without_names_keys_show_in_hex(sound_chart):
    chart = decode_action_chart(sound_chart)
    cue = chart_sound_cues(chart, sound_chart, None, animation=0)[0]
    assert cue.label == f"0x{EVENT_KEY:08X}"
    assert animation_event_rows(chart, sound_chart, 0)[0].sound_text == f"event: 0x{EVENT_KEY:08X}"


@pytest.mark.real_game
def test_every_shipped_sound_key_names_a_pasound_record():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_pasound import build_wwise_name_index
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    charts, pasound = {}, {}
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if path.endswith(".paac"):
            charts[path] = entry
        elif path.endswith(".pasound"):
            pasound[path] = entry
    names = build_wwise_name_index(lambda p: read_archive_entry_data(pasound[p])[0] if p in pasound else None)
    kinds = {}
    for root in names._roots.values():
        for key, items in root.by_key.items():
            kinds.setdefault(key, {item.kind for item in items})
    walked = keyed = 0
    for path, entry in charts.items():
        data = read_archive_entry_data(entry)[0]
        chart = decode_action_chart(data, virtual_path=path)
        if chart.frame_event_buffer is None:
            continue
        walk_frame_events(data, chart.frame_event_buffer)  # every chart walks with the size table
        walked += 1
        for animation in chart.animations:
            for ref in animation.events:
                event = frame_event_at(chart, data, ref)
                for key in event_sound_keys(data, event):
                    keyed += 1
                    assert key.name_kind in kinds.get(key.key, ()), (path, key)
    assert walked >= 558 and keyed > 9000


def test_a_moves_cues_are_found_by_its_clip(sound_chart):
    from cdmw.services.combat_sound_service import clip_sound_cues

    names = _Names({EVENT_KEY: "sfx_wpn_sword_swing"})
    cues = clip_sound_cues(sound_chart, "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac",
                           fixtures.CLIPS[0].upper(), names)
    assert [cue.animation for cue in cues] == [0, 0] and cues[0].label == "sfx_wpn_sword_swing"
    assert clip_sound_cues(sound_chart, "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac",
                           "1_pc/1_phm/none.paa", names) == ()


def test_motion_services_audition_uses_workspace_audio_audition_cache_and_requests_prune(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    from cdmw.ui.archive_browser.speed_tuning_actions import ArchiveSpeedTuningActionsMixin

    class _DummyHost(ArchiveSpeedTuningActionsMixin):
        def __init__(self, settings_path: Path):
            self.shell = SimpleNamespace(settings_file_path=settings_path)
            self.archive_entries_by_normalized_path = {}

        def _action_chart_root(self):
            return tmp_path / "game"

    settings_path = tmp_path / "app" / "CrimsonDesertModWorkbench.cfg"
    host = _DummyHost(settings_path)
    captured = {}

    def fake_audition(lookup, names, event_key, cache_dir):
        captured["cache_dir"] = Path(cache_dir)
        captured["event_key"] = event_key
        return "ok"

    monkeypatch.setattr("cdmw.services.combat_sound_service.audio_mapping_with_fallback", lambda _r, m, **_kw: m)
    monkeypatch.setattr("cdmw.services.combat_sound_service.sound_names_with_fallback", lambda _r, _m, **_kw: None)
    monkeypatch.setattr("cdmw.services.combat_sound_service.audition_sound_event", fake_audition)

    services = host.motion_services()
    assert services.audition(EVENT_KEY)() == "ok"
    assert captured["event_key"] == EVENT_KEY
    assert captured["cache_dir"] == tmp_path / "app" / "workspace" / "cache" / "audio_audition"


def test_decode_audition_triggers_bounded_cache_prune_for_audio_audition(tmp_path, monkeypatch):
    from pathlib import Path
    import wave
    from types import SimpleNamespace
    from cdmw.services import audio_studio_service

    cache_dir = tmp_path / "cache" / "audio_audition"
    entry = SimpleNamespace(path="sound/windows/media/123.wem", paz_file="0.paz", offset=0)

    def fake_export(_entry, dest: Path, **_kwargs):
        with wave.open(str(dest), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(48_000)
            handle.writeframes(b"\x00\x00" * 16)

    prune_roots = []
    monkeypatch.setattr("cdmw.core.archive_audio.export_archive_audio_as_wav", fake_export)
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda _entry: (b"", False, ""))
    monkeypatch.setattr("cdmw.core.archive_wwise_stream.read_wem_stream_info", lambda _data: None)
    monkeypatch.setattr("cdmw.core.temp_cache.request_app_temp_cache_prune", lambda **kw: prune_roots.append(kw.get("root")))

    result = audio_studio_service.decode_audition(
        lambda _p: (entry,),
        audio_studio_service.AuditionRequest(wem_path="sound/windows/media/123.wem", source_id=123),
        cache_dir,
    )
    assert Path(result.wav_path).is_file()
    assert prune_roots == [tmp_path / "cache"]
