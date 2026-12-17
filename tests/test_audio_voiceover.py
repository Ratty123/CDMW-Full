"""Voiceover & Script and batch audio: matching, script sheets, guardrails, DSP, WwiseConsole, replacements."""

from __future__ import annotations

import csv
import io
import struct
import threading
import wave
from pathlib import Path

import pytest

from cdmw.core.archive_wwise_stream import WemStreamInfo
from cdmw.core.paloc_format import LocalizationEntry, encode_paloc
from cdmw.domain.audio.audio_batch_plan import (
    DEFAULT_CONVERSION,
    ROUTE_PCM,
    ROUTE_REFUSED,
    ROUTE_WEM_AS_IS,
    ROUTE_WWISE_VORBIS,
    TARGET_MEDIA,
    TARGET_NAMED_VOICE,
    WWISE_SETUP_HELP,
    BatchPlanError,
    ConversionSource,
    NormalizationSpec,
    ReplacementInput,
    choose_route,
    detect_wwise_console,
    duration_warning,
    loudnorm_filter,
    peak_normalize_pcm16,
    plan_batch,
    size_warning,
    tool_path_argument,
    vorbis_header_refusal,
    wsources_xml,
    wwise_console_commands,
)
from cdmw.domain.audio.voiceover_matching import (
    SCRIPT_COLUMNS,
    SOURCE_BASE,
    SOURCE_DLC,
    SubtitleIndex,
    VoiceFilter,
    classify_wem_path,
    dmm_language_advisory,
    filter_voice_lines,
    format_script_sheet,
    normalize_dmm_language,
    script_sheet_rows,
    speaker_counts,
    split_speaker_and_key,
    subtitle_table_paths,
    with_speaker,
)
from cdmw.domain.cancellation import RunCancelled
from tests.test_archive_wwise_bank_structure import vorbis
from tests.test_archive_wwise_hirc import bank, sound, wem
from tests.test_audio_studio_domain import _Entry, _lookup

NAMED = "sound/windows/english(us)/unique_kliff_questdialog_main_0001_00010.wem"
NAMED_KO = "sound/windows/korean/unique_kliff_questdialog_main_0001_00010.wem"
NAMED_DLC = "sound/windows/english(us)/nhm_adult_soldier_3_aidialog_bump_00081.wem"
NUMERIC = "sound/windows/media/english(us)/1000009124.wem"


def subtitles() -> SubtitleIndex:
    index = SubtitleIndex("eng")
    index.add_table("questdialog", [("questdialog_main_0001_00010", 'We ride at dawn, "together".')])
    index.add_table("aidialog.dlc_01", [("aidialog_bump_00081", "Watch it!\nIdiot.")])
    return index


# --------------------------------------------------------------------------- matching


def test_wem_paths_classify_as_named_numeric_or_neither() -> None:
    line = classify_wem_path(NAMED.upper())
    assert (line.language, line.numeric, line.stem) == ("english(us)", False, "unique_kliff_questdialog_main_0001_00010")
    numeric = classify_wem_path(NUMERIC, dlc=True)
    assert numeric.numeric and numeric.language == "english(us)" and numeric.source == SOURCE_DLC
    assert classify_wem_path("sound/windows/media/1000346462.wem") is None  # language-free bank media
    assert classify_wem_path("sound/windows/klingon/line.wem") is None
    assert classify_wem_path("sound/windows/english(us)/line.bnk") is None


def test_speaker_is_what_precedes_the_longest_suffix_that_is_a_key() -> None:
    keys = {"questdialog_main_0001_00010", "main_0001_00010", "aidialog_bump_00081"}
    assert split_speaker_and_key("unique_kliff_questdialog_main_0001_00010", keys) == (
        "unique_kliff", "questdialog_main_0001_00010")
    assert split_speaker_and_key("nhm_adult_soldier_3_aidialog_bump_00081", keys) == (
        "nhm_adult_soldier_3", "aidialog_bump_00081")
    assert split_speaker_and_key("_circusmachine_9000_boss_00_00001", keys) == ("", "")
    numeric = classify_wem_path(NUMERIC)
    assert with_speaker(numeric, keys) is numeric


def test_filters_by_speaker_language_source_and_subtitle_text() -> None:
    index = subtitles()
    lines = [with_speaker(classify_wem_path(path, dlc=path == NAMED_DLC), index.by_key)
             for path in (NAMED, NAMED_KO, NAMED_DLC, NUMERIC)]
    assert [line.speaker for line in lines] == ["unique_kliff", "unique_kliff", "nhm_adult_soldier_3", ""]
    pick = lambda **kw: [line.path for line in filter_voice_lines(lines, VoiceFilter(**kw), index)]
    assert pick(speaker="UNIQUE_KLIFF") == [NAMED, NAMED_KO]
    assert pick(language="korean") == [NAMED_KO]
    assert pick(source=SOURCE_DLC) == [NAMED_DLC]
    assert pick(source=SOURCE_BASE, named_only=True) == [NAMED, NAMED_KO]
    assert pick(text="ride at dawn") == [NAMED, NAMED_KO]
    assert pick(text="1000009124") == [NUMERIC]
    assert len(filter_voice_lines(lines, VoiceFilter(), index, limit=2)) == 2
    assert speaker_counts(lines) == [("unique_kliff", 2), ("nhm_adult_soldier_3", 1)]


def test_subtitle_tables_cover_base_and_dlc() -> None:
    assert subtitle_table_paths("eng") == tuple(
        f"gamedata/stringtable/binary__/eng/{table}{suffix}.paloc"
        for table in ("aidialog", "questdialog", "sequencer") for suffix in ("", ".dlc_01"))


def test_script_sheets_quote_csv_and_flatten_tsv() -> None:
    index = subtitles()
    lines = [with_speaker(classify_wem_path(path, dlc=path == NAMED_DLC), index.by_key) for path in (NAMED, NAMED_DLC)]
    rows = script_sheet_rows(lines, index, {NAMED: "english(us)/a.wav"})
    text = format_script_sheet(rows)
    parsed = list(csv.reader(io.StringIO(text)))
    assert tuple(parsed[0]) == SCRIPT_COLUMNS
    assert parsed[1] == [NAMED, "unique_kliff", "english(us)", "base", "questdialog", "questdialog_main_0001_00010",
                         'We ride at dawn, "together".', "english(us)/a.wav"]
    assert parsed[2][6] == "Watch it!\nIdiot." and parsed[2][4] == "aidialog.dlc_01"
    tsv = format_script_sheet(rows, delimiter="\t").splitlines()
    assert len(tsv) == 3 and tsv[2].split("\t")[6] == "Watch it! Idiot."
    with pytest.raises(ValueError):
        format_script_sheet(rows, delimiter=";")


def test_dmm_language_advisory() -> None:
    assert normalize_dmm_language("English") == "english(us)"
    assert normalize_dmm_language("korean") == "korean"
    assert normalize_dmm_language("klingon") == ""
    assert dmm_language_advisory(["english(us)"], "english(us)") == ""
    assert "korean" in dmm_language_advisory(["korean"], "en")
    assert "could not be read" in dmm_language_advisory(["korean"], "")
    assert "not one of the voice languages" in dmm_language_advisory(["korean"], "klingon")
    assert dmm_language_advisory([], "korean") == ""


# --------------------------------------------------------------------------- guardrails and DSP


def test_routes_and_the_fail_closed_refusal_for_named_voice() -> None:
    assert choose_route(TARGET_NAMED_VOICE, "line.wav", wwise_available=False) == (ROUTE_REFUSED, WWISE_SETUP_HELP)
    assert choose_route(TARGET_NAMED_VOICE, "line.MP3", wwise_available=True) == (ROUTE_WWISE_VORBIS, "")
    assert choose_route(TARGET_NAMED_VOICE, "line.wem", wwise_available=False) == (ROUTE_WEM_AS_IS, "")
    assert choose_route(TARGET_MEDIA, "boom.ogg", wwise_available=False) == (ROUTE_PCM, "")
    assert choose_route(TARGET_MEDIA, "boom.ogg", wwise_available=True, prefer_vorbis=True)[0] == ROUTE_WWISE_VORBIS
    assert choose_route(TARGET_MEDIA, "boom.txt", wwise_available=True)[0] == ROUTE_REFUSED
    assert "Wwise 2023.1" in WWISE_SETUP_HELP


def test_duration_and_size_guardrails_trigger_at_their_thresholds() -> None:
    assert duration_warning(2.0, 2.1) == ""
    assert duration_warning(2.0, 1.4).startswith("shorter")
    assert duration_warning(2.0, 5.0).startswith("much longer")
    assert duration_warning(None, 3.0) == "" and duration_warning(2.0, None) == ""
    assert size_warning(ROUTE_PCM, 1000, 3999) == ""
    assert "4.0 times" in size_warning(ROUTE_PCM, 1000, 4000)
    assert size_warning(ROUTE_WWISE_VORBIS, 1000, 9000) == ""


def test_plan_batch_marks_routes_warnings_duplicates_and_refusals() -> None:
    inputs = [
        ReplacementInput(NAMED, "a.wav", TARGET_NAMED_VOICE, 2.0, 2.0, 1000, 192000),
        ReplacementInput(NUMERIC, "b.wav", TARGET_MEDIA, 1.0, 3.0, 1000, 288000),
        ReplacementInput(NUMERIC.upper(), "c.wav", TARGET_MEDIA),
        ReplacementInput(NAMED_KO, "d.wem", TARGET_NAMED_VOICE),
    ]
    plan = plan_batch(inputs, wwise_available=False, normalization=NormalizationSpec("peak"),
                      advisories=("DMM is set to korean", ""))
    routes = [item.route for item in plan.items]
    assert routes == [ROUTE_REFUSED, ROUTE_PCM, ROUTE_REFUSED, ROUTE_WEM_AS_IS]
    assert plan.items[2].refusal == "This file is already in the batch."
    assert any("longer" in text for text in plan.items[1].warnings)
    assert any("times the original" in text for text in plan.items[1].warnings)
    assert any("normalization does not apply" in text for text in plan.items[3].warnings)
    assert plan.advisories == ("DMM is set to korean",)
    assert len(plan.writable) == 2 and not plan.needs_wwise
    assert plan_batch(inputs[:1], wwise_available=True).needs_wwise


def _pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def test_peak_normalization_hits_its_target_and_respects_its_bounds() -> None:
    frames, gain = peak_normalize_pcm16(_pcm(0, 8192, -16384), target_db=0.0)
    assert max(abs(value) for value in struct.unpack("<3h", frames)) == 32767
    assert gain == pytest.approx(6.02, abs=0.02)
    quiet, gain = peak_normalize_pcm16(_pcm(1, -1), target_db=-1.0)
    assert gain == pytest.approx(30.0)  # capped: near-silence is not blown up to full scale
    assert struct.unpack("<2h", quiet) == (32, -32)
    assert peak_normalize_pcm16(_pcm(0, 0), target_db=-1.0) == (_pcm(0, 0), 0.0)
    assert peak_normalize_pcm16(b"", target_db=-1.0) == (b"", 0.0)
    loud, gain = peak_normalize_pcm16(_pcm(32767, -32768), target_db=-6.0)
    assert gain < 0 and max(abs(value) for value in struct.unpack("<2h", loud)) == pytest.approx(16422, abs=2)
    with pytest.raises(BatchPlanError):
        peak_normalize_pcm16(_pcm(1), target_db=3.0)


def test_loudnorm_filter_and_normalization_limits() -> None:
    assert loudnorm_filter(NormalizationSpec("loudnorm")) == "loudnorm=I=-16:TP=-1.5:LRA=11"
    for bad in (NormalizationSpec("loud"), NormalizationSpec("peak", peak_db=-40.0),
                NormalizationSpec("loudnorm", loudness_lufs=0.0), NormalizationSpec("loudnorm", true_peak_db=1.0)):
        with pytest.raises(BatchPlanError):
            bad.validated()


# --------------------------------------------------------------------------- WwiseConsole


def test_wsources_lists_ascii_sources_with_the_conversion_set() -> None:
    xml = wsources_xml(r"C:\Work\sources", [ConversionSource("src_00001.wav", "out_00001.wem")])
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<ExternalSourcesList SchemaVersion="1" Root="C:\\Work\\sources">')
    assert f'<Source Path="src_00001.wav" Conversion="{DEFAULT_CONVERSION}" Destination="out_00001.wem"/>' in xml
    from xml.etree import ElementTree

    listing = wsources_xml('a & "b"', [ConversionSource("a.wav", "a.wem")])
    escaped = ElementTree.fromstring(listing.split("?>", 1)[1].strip())
    assert escaped.get("Root") == 'a & "b"' and escaped[0].get("Destination") == "a.wem"
    for bad in (ConversionSource("línea.wav", "a.wem"), ConversionSource("..\\a.wav", "a.wem"), ConversionSource("a.wav", "x/a.wem")):
        with pytest.raises(BatchPlanError):
            wsources_xml("C:\\w", [bad])
    with pytest.raises(BatchPlanError):
        wsources_xml("C:\\w", [])


def test_tool_paths_drop_the_long_path_prefix_and_use_short_names_for_non_ascii() -> None:
    assert tool_path_argument("\\\\?\\C:\\Work\\a.wsources") == "C:\\Work\\a.wsources"
    assert tool_path_argument("\\\\?\\UNC\\server\\share\\a") == "\\\\server\\share\\a"
    short = {"C:\\Users\\Åsa\\w": "C:\\Users\\ASA~1\\w"}
    assert tool_path_argument("C:\\Users\\Åsa\\w", short_path=short.get) == "C:\\Users\\ASA~1\\w"
    with pytest.raises(BatchPlanError, match="non-ASCII"):
        tool_path_argument("C:\\Users\\Åsa\\w", short_path=lambda _path: "")
    with pytest.raises(BatchPlanError):
        tool_path_argument("C:\\" + "a" * 300)


def test_wwise_console_command_lines() -> None:
    create, convert = wwise_console_commands("C:\\Wwise\\WwiseConsole.exe", "C:\\w\\p\\p.wproj", "C:\\w\\l.wsources",
                                             "C:\\w\\out")
    assert create == ["C:\\Wwise\\WwiseConsole.exe", "create-new-project", "C:\\w\\p\\p.wproj", "--platform", "Windows",
                      "--quiet"]
    assert convert == ["C:\\Wwise\\WwiseConsole.exe", "convert-external-source", "C:\\w\\p\\p.wproj", "--platform",
                       "Windows", "--source-file", "C:\\w\\l.wsources", "--output", "C:\\w\\out", "--quiet"]


def test_vorbis_header_check() -> None:
    ok = WemStreamInfo("Wwise Vorbis", 0xFFFF, 1, 48000)
    assert vorbis_header_refusal(ok, channels=1, sample_rate=48000) == ""
    assert "not a RIFF" in vorbis_header_refusal(None, channels=1, sample_rate=48000)
    assert "not Wwise Vorbis" in vorbis_header_refusal(WemStreamInfo("PCM", 1, 1, 48000), channels=1, sample_rate=48000)
    assert "2 channel(s)" in vorbis_header_refusal(WemStreamInfo("Wwise Vorbis", 0xFFFF, 2, 44100), channels=1,
                                                  sample_rate=48000)


def test_detection_prefers_wwise_2023_1() -> None:
    paths = ["C:\\AK\\Wwise2024.1\\WwiseConsole.exe", "C:\\AK\\Wwise2023.1.9\\WwiseConsole.exe"]
    assert detect_wwise_console(paths, is_file=lambda _path: True) == (paths[1], "")
    path, note = detect_wwise_console(paths[:1], is_file=lambda _path: True)
    assert path == paths[0] and "2023.1" in note
    assert detect_wwise_console(paths, is_file=lambda _path: False) == ("", WWISE_SETUP_HELP)


def test_wwise_console_candidates_follow_wwiseroot_and_audiokinetic_folders() -> None:
    from cdmw.services.voiceover_service import wwise_console_candidates

    environ = {"WWISEROOT": "D:\\Wwise", "ProgramFiles(x86)": "C:\\PF86"}
    found = wwise_console_candidates(environ, glob=lambda pattern: ["C:\\PF86\\Audiokinetic\\Wwise2023.1.9\\x"]
                                     if "PF86" in pattern else [])
    assert found[0].startswith("D:\\Wwise\\Authoring") and found[0].endswith("WwiseConsole.exe")
    assert found[1] == "C:\\PF86\\Audiokinetic\\Wwise2023.1.9\\x"


def _write_wav(path: Path, samples, *, rate: int = 48000, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(_pcm(*samples))
    return path


class _FakeWwise:
    """Stands in for WwiseConsole: reads the wsources list and writes one .wem per source."""

    def __init__(self, output: bytes, *, fail_at: str = "", cancel: bool = False) -> None:
        self.output, self.fail_at, self.cancel, self.commands, self.work = output, fail_at, cancel, [], None

    def __call__(self, command, stop_event, timeout_seconds=None):
        import re

        self.commands.append(list(command))
        if self.cancel:
            raise RunCancelled("stopped")
        if command[1] == self.fail_at:
            return 3, "", "license error"
        if command[1] == "convert-external-source":
            listing = Path(command[command.index("--source-file") + 1]).read_text(encoding="utf-8")
            output = Path(command[command.index("--output") + 1]) / "Windows"
            output.mkdir(parents=True, exist_ok=True)
            self.work = output.parent.parent
            for destination in re.findall(r'Destination="([^"]+)"', listing):
                (output / destination).write_bytes(self.output)
        return 0, "ok", ""


def _console(tmp_path: Path) -> str:
    path = tmp_path / "Wwise2023.1" / "WwiseConsole.exe"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"MZ")
    return str(path)


def test_encoder_runs_create_then_convert_and_always_removes_its_work_folder(tmp_path) -> None:
    from cdmw.services.voiceover_service import WwiseConsoleEncoder

    wav = _write_wav(tmp_path / "in.wav", [1, 2, 3])
    fake = _FakeWwise(b"RIFF-vorbis")
    encoder = WwiseConsoleEncoder(_console(tmp_path), tmp_path / "work", run=fake, short_path=lambda _path: "")
    result = encoder.encode([(wav, "line.wem")])
    assert result == {"line.wem": b"RIFF-vorbis"}
    assert [command[1] for command in fake.commands] == ["create-new-project", "convert-external-source"]
    assert not fake.work.exists() and list((tmp_path / "work").iterdir()) == []

    failing = WwiseConsoleEncoder(encoder.console, tmp_path / "work", run=_FakeWwise(b"", fail_at="convert-external-source"),
                                  short_path=lambda _path: "")
    with pytest.raises(BatchPlanError, match="exit 3"):
        failing.encode([(wav, "line.wem")])
    cancelled = WwiseConsoleEncoder(encoder.console, tmp_path / "work", run=_FakeWwise(b"", cancel=True),
                                    short_path=lambda _path: "")
    with pytest.raises(RunCancelled):
        cancelled.encode([(wav, "line.wem")])
    assert list((tmp_path / "work").iterdir()) == []
    with pytest.raises(BatchPlanError, match="not found"):
        WwiseConsoleEncoder(str(tmp_path / "missing.exe"), tmp_path / "work").encode([(wav, "line.wem")])


# --------------------------------------------------------------------------- service


def test_prepare_input_without_ffmpeg_accepts_only_matching_wav_and_normalizes(tmp_path) -> None:
    from cdmw.services.audio_studio_service import AudioStudioError
    from cdmw.services.voiceover_service import prepare_input_wav, read_wav_frames

    source = _write_wav(tmp_path / "a.wav", [0, 1000, -2000])
    out, note = prepare_input_wav(source, tmp_path / "out.wav", sample_rate=48000, channels=1,
                                  spec=NormalizationSpec("loudnorm"), ffmpeg="")
    assert "peak normalized" in note and "no ffmpeg" in note
    _channels, _width, _rate, frames = read_wav_frames(out)
    assert max(abs(value) for value in struct.unpack("<3h", frames)) == pytest.approx(29204, abs=2)  # -1 dBFS
    with pytest.raises(AudioStudioError, match="must already be"):
        prepare_input_wav(_write_wav(tmp_path / "b.wav", [1], rate=44100), tmp_path / "o2.wav", sample_rate=48000,
                          channels=1, spec=NormalizationSpec(), ffmpeg="")
    (tmp_path / "c.mp3").write_bytes(b"ID3")
    with pytest.raises(AudioStudioError, match="needs ffmpeg"):
        prepare_input_wav(tmp_path / "c.mp3", tmp_path / "o3.wav", sample_rate=48000, channels=1,
                          spec=NormalizationSpec(), ffmpeg="")


def test_export_publishes_one_finished_folder_or_nothing(tmp_path) -> None:
    from cdmw.services.voiceover_service import export_voice_lines

    index = subtitles()
    lines = [with_speaker(classify_wem_path(path), index.by_key) for path in (NAMED, NAMED_KO, NUMERIC)]
    lookup = _lookup(_Entry(NAMED), _Entry(NAMED_KO))

    def fake_export(entry, target):
        _write_wav(Path(target), [1, 2])

    result = export_voice_lines(lines, lookup, tmp_path, subtitles=index, delimiter="\t", export_wav=fake_export)
    folder = Path(result.folder)
    assert folder.name == "voice_export" and result.wav_count == 2
    assert sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.wav")) == [
        "english(us)/unique_kliff_questdialog_main_0001_00010.wav", "korean/unique_kliff_questdialog_main_0001_00010.wav"]
    sheet = Path(result.sheet_path).read_text(encoding="utf-8-sig").splitlines()
    assert sheet[0].split("\t") == list(SCRIPT_COLUMNS) and len(sheet) == 4
    assert result.failures == ((NUMERIC, "not in the archives"),)
    assert not any(path.name.startswith(".cdmw-export") for path in tmp_path.iterdir())

    stop = threading.Event()

    def stopping(entry, target):
        _write_wav(Path(target), [1])
        stop.set()

    with pytest.raises(RunCancelled):
        export_voice_lines(lines, lookup, tmp_path, subtitles=index, export_wav=stopping, stop_event=stop)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["voice_export"]


def test_scan_keeps_one_line_per_path_and_marks_dlc(monkeypatch) -> None:
    from cdmw.services import voiceover_service as service

    class Entry(_Entry):
        def __init__(self, path, package):
            super().__init__(path)
            self.package_folder = package

    entries = [Entry(NAMED, "0006"), Entry(NAMED_DLC, "dlc/dlc_01/0006"), Entry(NUMERIC, "0004"),
               Entry("sound/windows/media/1.wem", "0004"), Entry("ui/x.dds", "0012")]
    monkeypatch.setattr("cdmw.domain.archives.filters.active_archive_entry_for_virtual_path", lambda group: group[-1])
    lines = service.scan_voice_lines(entries + [Entry(NAMED, "dlc/dlc_01/0006")])
    # Named lines first, by language and name; the copy the game loads decides base or DLC.
    assert [(line.path, line.dlc) for line in lines] == [(NAMED_DLC, True), (NAMED, True), (NUMERIC, False)]


def test_subtitles_load_from_base_and_dlc_tables(monkeypatch) -> None:
    from cdmw.services.voiceover_service import load_subtitles

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    base = encode_paloc([LocalizationEntry(1, "questdialog_main_0001_00010", "Base text")])
    dlc = encode_paloc([LocalizationEntry(1, "questdialog_main_0001_00010", "DLC text"),
                        LocalizationEntry(1, "questdialog_dlc_0002", "Only in DLC")])
    lookup = _lookup(_Entry("gamedata/stringtable/binary__/eng/questdialog.paloc", base),
                     _Entry("gamedata/stringtable/binary__/eng/questdialog.dlc_01.paloc", dlc))
    index = load_subtitles(lookup, "eng")
    assert index.get("QUESTDIALOG_MAIN_0001_00010").text == "Base text"
    assert index.get("questdialog_dlc_0002").table == "questdialog.dlc_01"
    assert len(index) == 2


def _plan_for(items, **kw):
    return plan_batch(items, **kw)


def test_batch_replacements_write_named_lines_alone_and_media_with_their_banks(tmp_path, monkeypatch) -> None:
    from cdmw.core.archive_wwise_hirc import read_hirc_graph
    from cdmw.services.voiceover_service import build_batch_replacements

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    original_named = vorbis(8, 32)
    original_media = wem(b"\x10" * 400, channels=1, rate=48000)
    media_path = "sound/windows/media/english(us)/7000.wem"
    bank_path = "sound/windows/1234.bnk"
    bank_entry = _Entry(bank_path, bank([sound(101, 7000, len(original_media))]))
    entries = [_Entry(NAMED, original_named), _Entry(media_path, original_media), bank_entry]
    lookup = _lookup(*entries)
    user_wem = tmp_path / "mine.wem"
    user_wem.write_bytes(vorbis(4, 16))
    user_wav = _write_wav(tmp_path / "boom.wav", [100] * 480)
    plan = _plan_for([ReplacementInput(NAMED, str(user_wem), TARGET_NAMED_VOICE),
                      ReplacementInput(media_path, str(user_wav), TARGET_MEDIA)], wwise_available=False)
    output = build_batch_replacements(plan, lookup, entries, work_root=tmp_path / "work")
    files = dict(output.files)
    assert files[NAMED.casefold()] == user_wem.read_bytes()
    assert set(files) == {NAMED.casefold(), media_path, bank_path}
    new_bank = read_hirc_graph(files[bank_path])
    source = new_bank.by_id()[101].source
    assert source.plugin_id == 0x00010001 and source.in_memory_size == len(files[media_path])
    assert any("PCM" in note for note in output.notes)
    assert list((tmp_path / "work").iterdir()) == []


def test_batch_replacements_refuse_what_the_plan_refused_and_check_wwise_output(tmp_path, monkeypatch) -> None:
    from cdmw.services.voiceover_service import (
        WwiseConsoleEncoder,
        build_batch_replacements,
    )

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    entries = [_Entry(NAMED, vorbis(8, 32))]
    lookup = _lookup(*entries)
    user_wav = _write_wav(tmp_path / "line.wav", [100] * 480)
    refused = _plan_for([ReplacementInput(NAMED, str(user_wav), TARGET_NAMED_VOICE)], wwise_available=False)
    with pytest.raises(BatchPlanError, match="refused"):
        build_batch_replacements(refused, lookup, entries, work_root=tmp_path / "work")
    plan = _plan_for([ReplacementInput(NAMED, str(user_wav), TARGET_NAMED_VOICE)], wwise_available=True)
    with pytest.raises(BatchPlanError, match="needs WwiseConsole"):
        build_batch_replacements(plan, lookup, entries, work_root=tmp_path / "work")
    monkeypatch.setattr("cdmw.services.voiceover_service.ffmpeg_path", lambda: "")
    good = WwiseConsoleEncoder(_console(tmp_path), tmp_path / "wwise", run=_FakeWwise(vorbis(4, 16)),
                               short_path=lambda _path: "")
    output = build_batch_replacements(plan, lookup, entries, work_root=tmp_path / "work", encoder=good)
    assert dict(output.files)[NAMED.casefold()] == vorbis(4, 16)
    stereo = vorbis(4, 16)
    stereo = stereo.replace(struct.pack("<HHI", 0xFFFF, 1, 48000), struct.pack("<HHI", 0xFFFF, 2, 48000), 1)
    bad = WwiseConsoleEncoder(good.console, tmp_path / "wwise", run=_FakeWwise(stereo), short_path=lambda _path: "")
    with pytest.raises(BatchPlanError, match="2 channel"):
        build_batch_replacements(plan, lookup, entries, work_root=tmp_path / "work", encoder=bad)
    assert list((tmp_path / "work").iterdir()) == [] and list((tmp_path / "wwise").iterdir()) == []


def test_measure_batch_reads_original_and_new_durations(tmp_path, monkeypatch) -> None:
    from cdmw.services.voiceover_service import measure_batch

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    lookup = _lookup(_Entry(NAMED, vorbis(8, 32, samples=96000)))
    user = _write_wav(tmp_path / "line.wav", [1] * 24000)
    (measured,) = measure_batch([(NAMED, str(user))], lookup)
    assert measured.target_kind == TARGET_NAMED_VOICE and measured.language == "english(us)"
    assert measured.original_duration == pytest.approx(2.0) and measured.new_duration == pytest.approx(0.5)
    assert measured.new_pcm_size == 48000


# --------------------------------------------------------------------------- read-only game corpus


@pytest.mark.real_game
def test_shipped_named_voice_lines_match_dialogue_string_keys() -> None:
    from cdmw.services.voiceover_service import build_voice_catalog
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    entries, by_path = [], {}
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        entries.append(entry)
        by_path.setdefault(corpus.normalize_game_path(entry.path), []).append(entry)
    catalog = build_voice_catalog(entries, lambda path: by_path.get(path, ()), "eng")
    english = [line for line in catalog.lines if line.language == "english(us)" and not line.numeric]
    numeric = [line for line in catalog.lines if line.numeric]
    assert len(english) == 74_971  # 1.0.0.4084 removed 21 named recordings per voice language.
    assert len(numeric) == 208_583  # 26,073 per language, 26,072 in Korean
    matched = [line for line in english if line.string_key]
    assert len(matched) >= 72_000  # 72,604 on 1.0.0.4084
    speakers = dict(speaker_counts(english))
    assert {"unique_kliff", "unique_oongka", "unique_damian"} <= set(speakers)
    assert sum(1 for line in english if line.dlc) > 9_000
    tables = {catalog.subtitles.get(line.string_key).table for line in matched}
    assert {"aidialog", "questdialog", "sequencer", "sequencer.dlc_01"} <= tables
    assert all(catalog.subtitles.get(line.string_key).text for line in matched)


@pytest.mark.skipif(not __import__("cdmw.services.voiceover_service", fromlist=["ffmpeg_path"]).ffmpeg_path(),
                    reason="needs ffmpeg")
def test_ffmpeg_resamples_downmixes_and_loudness_normalizes(tmp_path) -> None:
    import math

    from cdmw.services.voiceover_service import input_duration, prepare_input_wav, read_wav_frames

    tone = [int(3000 * math.sin(2 * math.pi * 440 * index / 44100)) for index in range(44100)]
    stereo = [value for sample in tone for value in (sample, sample)]
    source = _write_wav(tmp_path / "tone.wav", stereo, rate=44100, channels=2)
    out, note = prepare_input_wav(source, tmp_path / "out.wav", sample_rate=48000, channels=1,
                                  spec=NormalizationSpec("loudnorm", loudness_lufs=-16.0))
    channels, width, rate, frames = read_wav_frames(out)
    assert (channels, width, rate) == (1, 2, 48000)
    assert note == "loudness normalized (ffmpeg loudnorm)"
    assert input_duration(out) == pytest.approx(1.0, abs=0.05)
    peak = max(abs(value) for value in struct.unpack(f"<{len(frames) // 2}h", frames))
    assert peak > 3000  # a quiet tone is brought up towards -16 LUFS, under the -1.5 dBTP ceiling
    assert peak <= int(32767 * 10 ** (-1.4 / 20))


def test_localized_media_retarget_only_language_free_and_same_language_banks(tmp_path, monkeypatch) -> None:
    from cdmw.services.voiceover_service import build_batch_replacements

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    original = wem(b"\x10" * 400, channels=1, rate=48000)
    english = "sound/windows/media/english(us)/7000.wem"
    banks = {path: _Entry(path, bank([sound(101, 7000, len(original))])) for path in (
        "sound/windows/1.bnk", "sound/windows/english(us)/2.bnk", "sound/windows/korean/3.bnk")}
    entries = [_Entry(english, original), *banks.values()]
    user = _write_wav(tmp_path / "boom.wav", [100] * 480)
    plan = _plan_for([ReplacementInput(english, str(user), TARGET_MEDIA)], wwise_available=False)
    files = dict(build_batch_replacements(plan, _lookup(*entries), entries, work_root=tmp_path / "work").files)
    assert set(files) == {english, "sound/windows/1.bnk", "sound/windows/english(us)/2.bnk"}

    french = "sound/windows/media/french/7000.wem"
    entries = [_Entry(french, original), *banks.values()]
    plan = _plan_for([ReplacementInput(french, str(user), TARGET_MEDIA)], wwise_available=False)
    output = build_batch_replacements(plan, _lookup(*entries), entries, work_root=tmp_path / "work")
    assert set(dict(output.files)) == {french, "sound/windows/1.bnk"}
    assert any("not measured" in note for note in output.notes)


def test_a_stopped_filter_ends_early() -> None:
    lines = [classify_wem_path(NAMED)] * 50_000
    assert filter_voice_lines(lines, VoiceFilter(), stopped=lambda: True) == []
    assert len(filter_voice_lines(lines, VoiceFilter(), stopped=lambda: False)) == 50_000


def test_prefetched_sounds_audition_from_their_loose_file() -> None:
    from cdmw.domain.audio.hirc_tree import MediaReference
    from cdmw.services.audio_studio_service import audition_request_for_media

    loose = _lookup(_Entry("sound/windows/media/9001.wem"))
    prefetched = MediaReference(9001, "Vorbis", "prefetched stream", True, True)
    assert audition_request_for_media("b.bnk", prefetched, ((9001, 1, 10),), loose).wem_path == "sound/windows/media/9001.wem"
    in_memory = MediaReference(9001, "Vorbis", "in memory", True, True)
    assert audition_request_for_media("b.bnk", in_memory, ((9001, 1, 10),), loose).subsong == 1
    assert audition_request_for_media("b.bnk", prefetched, ((9001, 1, 10),), _lookup()).subsong == 1


def test_named_voice_input_follows_the_original_header(tmp_path, monkeypatch) -> None:
    from cdmw.services.voiceover_service import WwiseConsoleEncoder, build_batch_replacements

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data", lambda entry, **_kw: (entry.data, False, ""))
    monkeypatch.setattr("cdmw.services.voiceover_service.ffmpeg_path", lambda: "")
    original = vorbis(8, 32, rate=44100)
    entries = [_Entry(NAMED, original)]
    user = _write_wav(tmp_path / "line.wav", [100] * 441, rate=44100)
    plan = _plan_for([ReplacementInput(NAMED, str(user), TARGET_NAMED_VOICE)], wwise_available=True)
    encoded = vorbis(4, 16, rate=44100)
    encoder = WwiseConsoleEncoder(_console(tmp_path), tmp_path / "wwise", run=_FakeWwise(encoded),
                                  short_path=lambda _path: "")
    output = build_batch_replacements(plan, _lookup(*entries), entries, work_root=tmp_path / "work", encoder=encoder)
    assert dict(output.files)[NAMED.casefold()] == encoded
