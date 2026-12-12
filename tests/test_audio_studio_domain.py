"""Audio & Voiceover rules without Qt: HIRC trees, the init-bank mixer, audition and sound configs."""

from __future__ import annotations

import struct
import threading
import wave
from pathlib import Path

import pytest

from cdmw.core.archive_wwise_bank_plan import (
    apply_sound_bank_edit_plan,
    build_sound_bank_editor_model,
)
from cdmw.core.archive_wwise_hirc import read_hirc_graph
from cdmw.core.archive_wwise_pasound import WwiseNameIndex, wwise_short_id
from cdmw.domain.audio.bus_mixer import (
    INIT_BANK_ID,
    INIT_BANK_PATH,
    BusMixerError,
    build_bus_rows,
    bus_mixer_plan,
    describe_plan,
    init_bank_refusal,
)
from cdmw.domain.audio.hirc_tree import (
    NODE_MEDIA,
    NODE_MISSING,
    build_bank_tree,
    filter_tree,
)
from tests.test_archive_wwise_hirc import (
    EMBEDDED_A,
    EMBEDDED_B,
    actor_mixer,
    bank,
    event,
    hirc_object,
    play_action,
    props,
    random_container,
    sound,
)
from tests.test_archive_wwise_pasound import synthetic_pasound

EVENT_ID = wwise_short_id("zz_step")


def _bus_body(parent: int, properties) -> bytes:
    head = struct.pack("<I", parent) if parent else struct.pack("<II", 0, 77)
    return (
        head
        + props(properties)
        + b"\x00"  # positioning
        + b"\x00" + struct.pack("<I", 0)  # aux
        + b"\x00" + struct.pack("<HI", 0, 0) + b"\x00"
        + struct.pack("<if", 0, -96.0)
        + struct.pack("<I", 0)  # ducks
        + b"\x00" + b"\x00" + b"\x00\x00" + b"\x00\x00"
    )


def audio_bus(object_id: int, parent: int = 0, properties=()) -> bytes:
    return hirc_object(8, object_id, _bus_body(parent, list(properties)))


def aux_bus(object_id: int, parent: int, properties=()) -> bytes:
    return hirc_object(18, object_id, _bus_body(parent, list(properties)))


MASTER = wwise_short_id("master audio bus")
SFX = wwise_short_id("sfx")
REVERB = wwise_short_id("zz_reverb_aux")


def init_bank() -> bytes:
    return bank([
        audio_bus(MASTER),
        audio_bus(SFX, MASTER, [(0x04, -3.0)]),
        audio_bus(4242, SFX),
        aux_bus(REVERB, MASTER, [(0x04, -6.0)]),
    ])


def event_bank() -> bytes:
    return bank(
        [
            sound(101, 9001, len(EMBEDDED_A)),
            sound(102, 9002, len(EMBEDDED_B)),
            sound(103, 7000, 5000),
            random_container(200, [101, 102]),
            play_action(300, 200),
            play_action(301, 999),  # targets an object another bank holds
            event(EVENT_ID, [300, 301]),
            actor_mixer(500, [200]),
        ],
        media=[(9001, EMBEDDED_A), (9002, EMBEDDED_B)],
    )


# --------------------------------------------------------------------------- HIRC tree


def test_bank_tree_follows_event_action_container_sound_media_with_names() -> None:
    names = WwiseNameIndex({"sound": synthetic_pasound()})
    tree = build_bank_tree(read_hirc_graph(event_bank()), names=names, root="sound", embedded_media=(9001, 9002))
    assert len(tree.events) == 1
    step = tree.events[0]
    assert step.name == "zz_step"
    assert "radius 25 m" in step.detail and "1.50 s" in step.detail
    play, missing = step.children
    container = play.children[0]
    assert container.kind == "Random/Sequence container"
    media = [node for node in container.walk() if node.role == NODE_MEDIA]
    assert [(node.media.source_id, node.media.embedded) for node in media] == [(9001, True), (9002, True)]
    assert missing.children[0].role == NODE_MISSING
    # Sound 103 is played by no event in this bank.
    assert [node.object_id for node in tree.unreached] == [103]
    assert tree.unreached[0].children[0].media.embedded is False


def test_tree_filter_keeps_top_level_nodes_whose_subtree_matches() -> None:
    tree = build_bank_tree(read_hirc_graph(event_bank()))
    assert filter_tree(tree.events, "9002") == tree.events
    assert filter_tree(tree.events, "no such thing") == ()
    assert filter_tree(tree.events, "") == tree.events


# --------------------------------------------------------------------------- bus mixer


def test_only_the_sound_root_init_bank_is_the_mixer_target() -> None:
    assert INIT_BANK_ID == 1355168291
    assert init_bank_refusal(INIT_BANK_PATH) == ""
    assert init_bank_refusal("SOUND\\windows\\1355168291.bnk") == ""
    assert "soundcommon/ copy" in init_bank_refusal(f"soundcommon/windows/{INIT_BANK_ID}.bnk")
    assert init_bank_refusal("sound/windows/1005410431.bnk")


def test_bus_rows_name_aux_buses_from_pasound_and_flag_guessed_bus_names() -> None:
    data = init_bank()
    names = WwiseNameIndex({"sound": synthetic_pasound()})
    rows = build_bus_rows(read_hirc_graph(data), build_sound_bank_editor_model(data), names=names)
    by_id = {row.object_id: row for row in rows}
    assert rows[0].object_id == MASTER and rows[0].depth == 0
    assert by_id[MASTER].name_source == "hash_matched" and by_id[MASTER].label.endswith("(name guessed)")
    assert by_id[REVERB].name == "zz_reverb_aux" and by_id[REVERB].name_source == "pasound"
    assert by_id[SFX].value("BusVolume") == -3.0 and by_id[SFX].depth == 1
    assert by_id[4242].depth == 2 and by_id[4242].name == ""
    assert "BusVolume" in by_id[4242].addable


def test_mixer_plan_edits_stored_values_adds_missing_ones_and_round_trips() -> None:
    data = init_bank()
    rows = build_bus_rows(read_hirc_graph(data), build_sound_bank_editor_model(data))
    plan = bus_mixer_plan(rows, {(SFX, "BusVolume"): -9.5, (4242, "BusVolume"): 2.0, (SFX, "Volume"): -1.0})
    assert [(edit.object_id, edit.target) for edit in plan.values] == [(SFX, "property:BusVolume")]
    assert {(change.object_id, change.target) for change in plan.properties} == {
        (4242, "property:BusVolume"), (SFX, "property:Volume")}
    assert any("add BusVolume" in line for line in describe_plan(rows, plan))
    edited, _changes = apply_sound_bank_edit_plan(data, plan)
    graph = read_hirc_graph(edited)
    assert graph.framing_complete and all(node.status == "parsed" for node in graph.nodes)
    after = {row.object_id: row for row in build_bus_rows(graph, build_sound_bank_editor_model(edited))}
    assert after[SFX].value("BusVolume") == -9.5
    assert after[SFX].value("Volume") == -1.0
    assert after[4242].value("BusVolume") == 2.0
    assert after[REVERB].value("BusVolume") == -6.0


@pytest.mark.parametrize("changes, reason", [
    ({(1, "BusVolume"): 0.0}, "not in the init bank"),
    ({(SFX, "Pitch"): 0.0}, "changes only"),
    ({(SFX, "BusVolume"): 99.0}, "between"),
])
def test_mixer_plan_refusals(changes, reason) -> None:
    data = init_bank()
    rows = build_bus_rows(read_hirc_graph(data), build_sound_bank_editor_model(data))
    with pytest.raises(BusMixerError, match=reason):
        bus_mixer_plan(rows, changes)


def test_unchanged_values_make_an_empty_plan() -> None:
    data = init_bank()
    rows = build_bus_rows(read_hirc_graph(data), build_sound_bank_editor_model(data))
    assert bus_mixer_plan(rows, {(SFX, "BusVolume"): -3.0}).empty


# --------------------------------------------------------------------------- service


class _Entry:
    def __init__(self, path: str, data: bytes = b"") -> None:
        self.path, self.data = path, data
        self.paz_file, self.offset, self.comp_size, self.orig_size = "x.paz", 0, len(data), len(data)

    @property
    def basename(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def extension(self) -> str:
        return "." + self.path.rsplit(".", 1)[-1].lower()


def _lookup(*entries):
    by_path = {entry.path.casefold(): (entry,) for entry in entries}
    return lambda path: by_path.get(str(path).casefold(), ())


@pytest.fixture
def fake_reads(monkeypatch):
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, **_kw: (entry.data, False, ""))


def _write_wav(path: Path, samples, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def test_wav_envelope_reads_peaks_and_duration(tmp_path: Path) -> None:
    from cdmw.services.audio_studio_service import wav_envelope

    path = tmp_path / "tone.wav"
    _write_wav(path, [0] * 400 + [16384] * 400 + [-32768] * 200)
    envelope, duration = wav_envelope(path, buckets=10)
    assert duration == pytest.approx(1000 / 8000)
    assert len(envelope) == 10
    assert envelope[0] == 0.0 and envelope[5] == 0.5 and envelope[-1] == 1.0


def test_mixer_view_refuses_the_soundcommon_init_bank_and_reads_the_sound_one(fake_reads) -> None:
    from cdmw.services.audio_studio_service import AudioStudioError, load_mixer_view

    lookup = _lookup(_Entry(INIT_BANK_PATH, init_bank()), _Entry(f"soundcommon/windows/{INIT_BANK_ID}.bnk", init_bank()))
    with pytest.raises(AudioStudioError, match="soundcommon"):
        load_mixer_view(lookup, None, path=f"soundcommon/windows/{INIT_BANK_ID}.bnk")
    view = load_mixer_view(lookup, None)
    assert view.path == INIT_BANK_PATH and len(view.rows) == 4


def test_bank_view_lists_banks_and_builds_the_tree(fake_reads) -> None:
    from cdmw.services.audio_studio_service import bank_choices, load_bank_view

    names = WwiseNameIndex({"sound": synthetic_pasound()})
    steps = f"sound/windows/{wwise_short_id('zz_bank_steps')}.bnk"
    voice = f"sound/windows/korean/{wwise_short_id('zz_bank_voice')}.bnk"
    lookup = _lookup(_Entry(steps, event_bank()), _Entry(voice, event_bank()))
    choices = bank_choices(names, lookup)
    assert [(choice.bank.name, choice.path) for choice in choices] == [("zz_bank_steps", steps), ("zz_bank_voice", voice)]
    view = load_bank_view(lookup, steps, names)
    assert view.bank_name == "zz_bank_steps"
    assert [ordinal for _source, ordinal, _size in view.embedded_media] == [1, 2]
    assert view.tree.events[0].name == "zz_step"


def test_audition_requests_pick_embedded_subsongs_or_loose_media() -> None:
    from cdmw.domain.audio.hirc_tree import MediaReference
    from cdmw.services.audio_studio_service import (
        AudioStudioError,
        audition_request_for_media,
        loose_media_paths,
    )

    embedded = ((9001, 1, 10), (9002, 2, 10))
    request = audition_request_for_media("b.bnk", MediaReference(9002, "Vorbis", "in memory", True, True), embedded,
                                         _lookup())
    assert (request.bank_path, request.subsong) == ("b.bnk", 2)
    loose = _lookup(_Entry("sound/windows/media/korean/7000.wem"))
    request = audition_request_for_media("b.bnk", MediaReference(7000, "Vorbis", "streamed", False, True), embedded, loose)
    assert request.wem_path == "sound/windows/media/korean/7000.wem"
    assert loose_media_paths(5)[0] == "sound/windows/media/5.wem"
    with pytest.raises(AudioStudioError):
        audition_request_for_media("b.bnk", MediaReference(1, "Vorbis", "streamed", False, True), embedded, _lookup())


@pytest.mark.parametrize("root", ["sound", "soundcommon"])
def test_streamed_auditions_prefer_the_open_bank_language_and_root(root):
    from cdmw.domain.audio.hirc_tree import MediaReference
    from cdmw.services.audio_studio_service import audition_request_for_media

    bank = f"{root}/windows/korean/12.bnk"
    local = f"{root}/windows/media/korean/123.wem"
    neutral = f"{root}/windows/media/123.wem"
    other = "sound/windows/media/english(us)/123.wem"
    streamed = MediaReference(123, "Vorbis", "streamed", False, True)
    all_files = _lookup(*(_Entry(path) for path in (other, neutral, local, "sound/windows/media/korean/123.wem")))
    assert audition_request_for_media(bank, streamed, (), all_files).wem_path == local
    missing_local = _lookup(_Entry(other), _Entry(neutral), _Entry("sound/windows/media/123.wem"))
    assert audition_request_for_media(bank, streamed, (), missing_local).wem_path == neutral
    assert audition_request_for_media(bank, streamed, (), _lookup(_Entry(other))).wem_path == other
    embedded = ((123, 2, 100),)
    prefetched = MediaReference(123, "Vorbis", "prefetched", True, True)
    assert audition_request_for_media(bank, prefetched, embedded, all_files).wem_path == local
    resident = MediaReference(123, "Vorbis", "in memory", True, True)
    assert audition_request_for_media(bank, resident, embedded, all_files).subsong == 2


def test_same_size_audio_changes_and_bank_subsongs_get_distinct_cached_wavs(fake_reads, monkeypatch, tmp_path):
    from cdmw.services import audio_studio_service as service

    entry = _Entry("sound/windows/media/123.wem", b"\x00\x00")

    def decode(source, output, *, subsong):
        amplitude = subsong * 500 if subsong else struct.unpack("<h", source.data)[0]
        _write_wav(output, [amplitude] * 800)

    monkeypatch.setattr("cdmw.core.archive_audio.export_archive_audio_as_wav", decode)
    lookup = _lookup(entry)
    request = service.AuditionRequest(wem_path=entry.path)
    silent = service.decode_audition(lookup, request, tmp_path)
    entry.data = struct.pack("<h", 16384)
    audible = service.decode_audition(lookup, request, tmp_path)
    assert (max(silent.envelope), max(audible.envelope)) == (0, 0.5)
    assert audible.wav_path != silent.wav_path
    container = _Entry("sound/windows/12.bnk", bank([], media=[(10, b"one"), (20, b"two")]))
    previews = [service.decode_audition(_lookup(container),
                                        service.AuditionRequest(bank_path=container.path, subsong=ordinal), tmp_path)
                for ordinal in (1, 2)]
    assert previews[0].wav_path != previews[1].wav_path
    assert [max(preview.envelope) for preview in previews] == [500 / 32768, 1000 / 32768]


def test_decode_audition_publishes_the_cached_wav_atomically_and_reuses_it(fake_reads, monkeypatch, tmp_path) -> None:
    from cdmw.services import audio_studio_service as service

    calls = []

    def fake_export(entry, output_path, *, subsong=0):
        calls.append((entry.path, Path(output_path).name, subsong))
        assert ".part" in Path(output_path).name
        _write_wav(Path(output_path), [1000] * 800)
        return Path(output_path)

    monkeypatch.setattr("cdmw.core.archive_audio.export_archive_audio_as_wav", fake_export)
    lookup = _lookup(_Entry("sound/windows/media/1.wem", b"not riff"))
    request = service.AuditionRequest(wem_path="sound/windows/media/1.wem")
    first = service.decode_audition(lookup, request, tmp_path)
    second = service.decode_audition(lookup, request, tmp_path)
    assert first.wav_path == second.wav_path and Path(first.wav_path).is_file()
    assert len(calls) == 1
    assert first.duration_seconds == pytest.approx(0.1)
    assert [item.name for item in tmp_path.iterdir()] == [Path(first.wav_path).name]
    assert service.clear_audition_cache(tmp_path) == 1


def test_a_cancelled_decode_leaves_no_partial_file(fake_reads, monkeypatch, tmp_path) -> None:
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.services import audio_studio_service as service

    stop = threading.Event()

    def fake_export(entry, output_path, *, subsong=0):
        _write_wav(Path(output_path), [1] * 10)
        stop.set()  # the user moved on while the decoder ran
        return Path(output_path)

    monkeypatch.setattr("cdmw.core.archive_audio.export_archive_audio_as_wav", fake_export)
    lookup = _lookup(_Entry("sound/windows/media/1.wem"))
    with pytest.raises(RunCancelled):
        service.decode_audition(lookup, service.AuditionRequest(wem_path="sound/windows/media/1.wem"), tmp_path,
                                stop_event=stop)
    assert list(tmp_path.iterdir()) == []


def test_sound_configs_are_read_only_text_with_resolved_names(fake_reads) -> None:
    from cdmw.services.audio_studio_service import read_sound_configs

    xml = b'<SoundConfig><PreLoad Event="zz_step" Bank="zz_bank_steps"/><Group Name="zz_surface"/></SoundConfig>'
    names = WwiseNameIndex({"sound": synthetic_pasound()})
    views = read_sound_configs(_lookup(_Entry("sound/soundconfig.xml", xml)), names)
    assert [view.path for view in views] == ["sound/soundconfig.xml"]
    assert dict(views[0].named) == {"zz_step": "zz_step", "zz_bank_steps": "zz_bank_steps (bank)",
                                    "zz_surface": "zz_surface (switch group)"}


def test_dmm_selected_language_is_read_only_and_tolerant(tmp_path: Path) -> None:
    from cdmw.services.audio_studio_service import dmm_selected_language

    (tmp_path / "config.json").write_text('{"selectedLanguage": "korean", "modsPath": "mods"}', encoding="utf-8")
    before = (tmp_path / "config.json").read_bytes()
    assert dmm_selected_language(tmp_path) == "korean"
    assert (tmp_path / "config.json").read_bytes() == before
    assert dmm_selected_language(tmp_path / "missing") == ""
    assert dmm_selected_language(None) == ""


# --------------------------------------------------------------------------- read-only game corpus


@pytest.mark.real_game
def test_the_shipped_init_bank_mixer_round_trips_and_soundcommon_is_refused() -> None:
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_wwise_pasound import build_wwise_name_index
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    found = {}
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if path.endswith(f"/{INIT_BANK_ID}.bnk") or path.endswith(".pasound"):
            found[path] = read_archive_entry_data(entry)[0]
    assert f"soundcommon/windows/{INIT_BANK_ID}.bnk" in found
    assert init_bank_refusal(f"soundcommon/windows/{INIT_BANK_ID}.bnk")
    data = found[INIT_BANK_PATH]
    names = build_wwise_name_index(found.get)
    graph = read_hirc_graph(data)
    rows = build_bus_rows(graph, build_sound_bank_editor_model(data), names=names)
    assert len(rows) == 178
    assert sum(1 for row in rows if row.name_source == "pasound") == 53
    stored = next(row for row in rows if row.value("BusVolume") is not None)
    added = next(row for row in rows if "BusVolume" in row.addable)
    plan = bus_mixer_plan(rows, {(stored.object_id, "BusVolume"): stored.value("BusVolume") - 1.0,
                                 (added.object_id, "BusVolume"): -2.0})
    edited, _changes = apply_sound_bank_edit_plan(data, plan)
    after_graph = read_hirc_graph(edited)
    assert after_graph.framing_complete and len(after_graph.nodes) == len(graph.nodes)
    after = {row.object_id: row for row in build_bus_rows(after_graph, build_sound_bank_editor_model(edited))}
    assert after[stored.object_id].value("BusVolume") == stored.value("BusVolume") - 1.0
    assert after[added.object_id].value("BusVolume") == -2.0
    # Undoing the change restores the shipped bytes exactly.
    undo = bus_mixer_plan(tuple(after.values()), {(stored.object_id, "BusVolume"): stored.value("BusVolume")})
    restored, _changes = apply_sound_bank_edit_plan(edited, undo)
    removed, _changes = apply_sound_bank_edit_plan(
        restored, type(plan)((), (type(plan.properties[0])(added.object_id, "property:BusVolume", None),)))
    assert removed == data


@pytest.fixture
def loaded_names():
    from cdmw.core.archive_wwise_pasound import SHARED_WWISE_NAME_INDEX

    SHARED_WWISE_NAME_INDEX.clear()
    names = SHARED_WWISE_NAME_INDEX.get(("test",), lambda: WwiseNameIndex({"sound": synthetic_pasound()}))
    yield names
    SHARED_WWISE_NAME_INDEX.clear()


def test_bank_preview_names_the_bank_and_its_events(loaded_names) -> None:
    from cdmw.core.archive_media_preview import build_bnk_soundbank_preview

    data = bytearray(event_bank())
    struct.pack_into("<I", data, 12, wwise_short_id("zz_bank_steps"))  # BKHD bank id
    text, _detail = build_bnk_soundbank_preview(bytes(data), names=loaded_names, path="sound/windows/x.bnk")
    assert "- Bank name: zz_bank_steps (from .pasound)" in text
    assert "zz_step, zz_loop_lp" in text
    assert f"event {EVENT_ID} (zz_step)" in text
    plain, _detail = build_bnk_soundbank_preview(bytes(data))
    assert "Bank name" not in plain


def test_asset_family_and_used_by_carry_the_bank_name_when_names_are_loaded(loaded_names, tmp_path) -> None:
    from cdmw.core.archive_asset_family import build_archive_entry_related_references
    from cdmw.core.archive_reverse_references import incoming_reference, reference_evidence_group
    from cdmw.core.archive_wwise_pasound import pasound_path
    from cdmw.models import ArchiveEntry

    bank_path = f"sound/windows/{wwise_short_id('zz_bank_steps')}.bnk"
    package = tmp_path / "0004"
    package.mkdir()
    (package / "0.paz").write_bytes(b"x")

    def make(path):
        return ArchiveEntry(path, package / "0.pamt", package / "0.paz", 0, 1, 1, 0, 0)

    source, names_file, wem_entry = make(bank_path), make(pasound_path("sound")), make("sound/windows/media/7000.wem")
    refs = build_archive_entry_related_references(
        source, binary_data=event_bank(),
        archive_entries_by_basename={entry.basename: [entry] for entry in (names_file, wem_entry)},
        archive_entries_by_normalized_path={entry.path: [entry] for entry in (names_file, wem_entry)},
    )
    named = [ref for ref in refs if ref.relation_confidence == "wwise_name"]
    assert len(named) == 1 and named[0].relation_reason == "names this bank zz_bank_steps"
    assert reference_evidence_group("wwise_name") == "Confirmed references"
    used_by, _supported = incoming_reference(wem_entry, source, event_bank())
    assert used_by.relation_confidence == "wwise_media_id" and used_by.relation_reason == "7000 in bank zz_bank_steps"
