"""Audio & Voiceover's read-only `audio.` MCP tools (plan #1, M3): names, events, banks, buses, voice lines, state."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core.archive_wwise_pasound import (
    SHARED_WWISE_NAME_INDEX,
    pasound_path,
    wwise_short_id,
)
from cdmw.core.paloc_format import LocalizationEntry, encode_paloc
from cdmw.domain.audio.bus_mixer import INIT_BANK_PATH
from cdmw.mcp import sound_tools
from cdmw.mcp.catalogue import typed_tools
from cdmw.mcp.names import READ
from tests.mcp_rail_helpers import RailClient, wait_for
from tests.test_archive_wwise_hirc import wem
from tests.test_archive_wwise_pasound import encode_pasound, synthetic_pasound
from tests.test_audio_studio_domain import (
    MASTER,
    REVERB,
    SFX,
    _Entry,
    event_bank,
    init_bank,
)

STEPS_PATH = f"sound/windows/{wwise_short_id('zz_bank_steps')}.bnk"
KLIFF = "sound/windows/english(us)/unique_kliff_questdialog_main_0001_00010.wem"
KLIFF_KO = "sound/windows/korean/unique_kliff_questdialog_main_0001_00010.wem"
SOLDIER_DLC = "sound/windows/english(us)/nhm_soldier_aidialog_bump_00081.wem"
NUMERIC = "sound/windows/media/english(us)/1000009124.wem"


class _DlcEntry(_Entry):
    package_folder = "dlc/dlc_01"


def _entries():
    return [
        _Entry(pasound_path("sound"), encode_pasound(synthetic_pasound())),
        _Entry(STEPS_PATH, event_bank()),
        _Entry(INIT_BANK_PATH, init_bank()),
        _Entry(KLIFF, wem(b"\x01" * 64)),
        _Entry(KLIFF_KO, wem(b"\x02" * 64)),
        _DlcEntry(SOLDIER_DLC, wem(b"\x03" * 64)),
        _Entry(NUMERIC, wem(b"\x04" * 64)),
        _Entry("gamedata/stringtable/binary__/eng/questdialog.paloc", encode_paloc(
            [LocalizationEntry(1, "questdialog_main_0001_00010", "We ride at dawn.")])),
        _Entry("gamedata/stringtable/binary__/eng/aidialog.dlc_01.paloc", encode_paloc(
            [LocalizationEntry(1, "aidialog_bump_00081", "Watch it!")])),
    ]


@pytest.fixture
def audio(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    SHARED_WWISE_NAME_INDEX.clear()
    sound_tools._CATALOG.clear()
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, *_a, **_k: (entry.data, False, ""))
    entries = _entries()
    browser = SimpleNamespace(archive_entries=entries,
                              archive_entries_by_normalized_path={entry.path.casefold(): [entry] for entry in entries})
    widgets = {}
    client = RailClient(tmp_path, window=SimpleNamespace(archive=browser,
                                                         shell=SimpleNamespace(_tool_widgets_by_key=widgets)))
    yield client, browser, widgets
    SHARED_WWISE_NAME_INDEX.clear()
    sound_tools._CATALOG.clear()


def test_every_audio_tool_but_replace_is_a_read_in_its_own_family() -> None:
    audio = [tool for tool in typed_tools() if tool.name.startswith("audio.")]
    assert {tool.name for tool in audio} == {"audio.names", "audio.events", "audio.banks", "audio.buses",
                                              "audio.voice_lines", "audio.state", "audio.sound_versions", "audio.replace"}
    assert all(tool.family == "audio" for tool in audio)
    assert {tool.name for tool in audio if tool.effect != READ} == {"audio.replace"}
    # The existing sound bank and audio import tools stay where they were.
    assert {"files.sound_bank_read", "files.sound_bank_write", "files.audio_import"} <= {
        tool.name for tool in typed_tools()}


def test_names_resolve_events_banks_and_guess_bus_names(audio) -> None:
    client, _browser, _widgets = audio
    step, steps_bank = wwise_short_id("zz_step"), wwise_short_id("zz_bank_steps")
    found = client.ok("audio.names", ids=[step, steps_bank, SFX, 4242], names=["zz_reverb_aux"])
    by_id = {row["id"]: row for row in found["ids"]}
    assert by_id[step]["names"] == [{"name": "zz_step", "kind": "event", "root": "sound"}]
    assert by_id[step]["event"]["bank"] == "zz_bank_steps"
    assert by_id[step]["event"]["radius_m"] == 25.0 and by_id[step]["event"]["duration_ms"] == 1500
    assert by_id[steps_bank]["bank"]["path"] == STEPS_PATH and by_id[steps_bank]["bank"]["events"] == 2
    assert by_id[REVERB]["asked"] == "zz_reverb_aux" and by_id[REVERB]["names"][0]["kind"] == "aux_bus"
    assert by_id[SFX]["source"] == "hash_matched" and by_id[SFX]["guess"] == "sfx"
    assert by_id[4242]["names"] == [] and by_id[4242]["source"] == ""
    assert found["notes"], "a guessed name is called a guess"
    unguessed = client.ok("audio.names", ids=[SFX], guess=False)["ids"][0]
    assert unguessed["source"] == "" and "guess" not in unguessed
    assert client.ok("audio.names", ids=[step], root="soundcommon")["ids"][0]["names"] == []
    assert client.call("audio.names")["error"]["code"] == "invalid_arguments"


def test_events_and_banks_filter_and_page(audio) -> None:
    client, _browser, _widgets = audio
    events = client.ok("audio.events", query="zz_")
    assert events["matching"] == 3 and not events["truncated"]
    loop = next(row for row in events["events"] if row["name"] == "zz_loop_lp")
    assert loop["endless"] and loop["duration_ms"] is None and loop["radius_m"] is None
    in_bank = client.ok("audio.events", bank="zz_bank_steps")
    assert sorted(row["name"] for row in in_bank["events"]) == ["zz_loop_lp", "zz_step"]
    assert client.ok("audio.events", bank=str(wwise_short_id("zz_bank_steps")))["matching"] == 2
    assert client.call("audio.events", bank="no_such_bank")["error"]["code"] == "not_found"

    banks = {row["name"]: row for row in client.ok("audio.banks")["banks"]}
    assert banks["zz_bank_steps"]["path"] == STEPS_PATH
    assert banks["zz_bank_voice"]["localized"] and banks["zz_bank_voice"]["path"] == ""
    held = {row["name"] for row in client.ok("audio.banks", in_archives_only=True)["banks"]}
    assert held == {"Init", "zz_bank_steps"}
    paged = client.ok("audio.banks", limit=1)
    assert len(paged["banks"]) == 1 and paged["total"] == 3 and paged["next_page_token"]


def test_buses_come_from_the_runtime_init_bank_with_guesses_marked(audio) -> None:
    client, _browser, _widgets = audio
    buses = client.ok("audio.buses")
    assert buses["path"] == INIT_BANK_PATH
    by_id = {row["id"]: row for row in buses["buses"]}
    assert by_id[REVERB]["name"] == "zz_reverb_aux" and by_id[REVERB]["source"] == "pasound"
    assert by_id[MASTER]["source"] == "hash_matched"
    assert by_id[SFX]["values"] == {"BusVolume": -3.0} and by_id[SFX]["parent"] == MASTER
    assert "BusVolume" in by_id[4242]["can_add"]
    assert buses["named"]["sound"]["aux_buses"] == [{"name": "zz_reverb_aux", "id": REVERB}]
    assert buses["notes"]


def test_voice_lines_search_speaker_language_source_and_subtitles(audio, monkeypatch) -> None:
    from cdmw.services import voiceover_service

    client, _browser, _widgets = audio
    builds = []
    real = voiceover_service.build_voice_catalog
    monkeypatch.setattr(voiceover_service, "build_voice_catalog",
                        lambda *args, **kwargs: builds.append(1) or real(*args, **kwargs))
    kliff = client.ok("audio.voice_lines", speaker="unique_kliff")
    assert sorted(row["language"] for row in kliff["lines"]) == ["english(us)", "korean"]
    assert kliff["lines"][0]["subtitle"] == "We ride at dawn." and kliff["lines"][0]["subtitle_table"] == "questdialog"
    assert kliff["lines_listed"] == 4
    dawn = client.ok("audio.voice_lines", text="dawn", language="english(us)")
    assert [row["path"] for row in dawn["lines"]] == [KLIFF]
    dlc = client.ok("audio.voice_lines", source="dlc_01")
    assert [(row["path"], row["subtitle_table"]) for row in dlc["lines"]] == [(SOLDIER_DLC, "aidialog.dlc_01")]
    named = client.ok("audio.voice_lines", named_only=True)
    assert NUMERIC not in {row["path"] for row in named["lines"]} and named["matching"] == 3
    keyed = client.ok("audio.voice_lines", string_key="AIDIALOG_BUMP_00081")
    assert [row["speaker"] for row in keyed["lines"]] == ["nhm_soldier"]
    assert builds == [1], "the catalog is built once per listing and language"


def test_voice_lines_reuse_the_studios_catalog_and_need_a_scan(audio, monkeypatch) -> None:
    from cdmw.domain.audio.voiceover_matching import SubtitleIndex, VoiceLine
    from cdmw.services import voiceover_service
    from cdmw.services.voiceover_service import VoiceCatalog

    client, browser, widgets = audio
    subtitles = SubtitleIndex("eng")
    subtitles.add_table("questdialog", [("k_0001", "From the studio.")])
    line = VoiceLine("sound/windows/english(us)/zz_k_0001.wem", "english(us)", "zz_k_0001", False, False, "zz", "k_0001")
    widgets["audio_studio"] = SimpleNamespace(voiceover_page=SimpleNamespace(
        catalog=VoiceCatalog((line,), subtitles, 1), subtitles=subtitles))
    monkeypatch.setattr("cdmw.ui.shell.lazy_tool_tab.created_tool_widget", lambda widget: widget)
    monkeypatch.setattr(voiceover_service, "build_voice_catalog", lambda *a, **k: pytest.fail("rebuilt"))
    shown = client.ok("audio.voice_lines")
    assert [row["subtitle"] for row in shown["lines"]] == ["From the studio."]

    browser.archive_entries_by_normalized_path = {}
    assert client.call("audio.voice_lines")["error"]["code"] == "unavailable"
    assert client.call("audio.names", ids=[1])["error"]["code"] == "unavailable"


def test_state_reports_what_the_studio_shows(audio, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    client, browser, widgets = audio
    assert client.ok("audio.state") == {
        "built": False, "note": "Audio & Voiceover has not been opened; open true opens it."}
    studio = AudioStudioWorkspace(AudioStudioHost(
        entries_by_normalized_path=lambda: browser.archive_entries_by_normalized_path, cache_dir=tmp_path / "cache"))
    widgets["audio_studio"] = studio
    try:
        studio.show()
        wait_for(lambda: studio.names is not None)
        state = client.ok("audio.state")
        assert state["built"] and state["page"] == "Voice Lines"
        assert state["names"]["counts"]["sound"]["events"] == 3
        assert state["banks_listed"] == 2 and state["open_bank"] is None
        assert (state["batch"]["targets"], state["batch"]["with_replacement"], state["batch"]["volume_changes"]) == ([], 0, 0)
    finally:
        studio.shutdown()
        studio.runner.wait_for_done(5000)
        studio.close()
        studio.deleteLater()
        QApplication.instance().processEvents()
