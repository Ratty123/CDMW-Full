"""One sound's versions, and replacing sounds and voice lines, through the experimental audio tools."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QWidget

from cdmw.core.archive_wwise_bank import read_bank_embedded_bytes, read_embedded_media
from cdmw.core.archive_wwise_pasound import SHARED_WWISE_NAME_INDEX, pasound_path, wwise_short_id
from cdmw.models import ArchiveEntry
from cdmw.ui.archive_browser import patch_actions
from cdmw.ui.archive_browser.audio_studio_actions import ArchiveAudioStudioActionsMixin
from cdmw.ui.archive_browser.mod_ready_export import ArchiveModReadyExportMixin
from tests.mcp_rail_helpers import RailClient
from tests.test_archive_wwise_hirc import wem
from tests.test_archive_wwise_pasound import encode_pasound, synthetic_pasound
from tests.test_audio_studio_domain import event_bank

STEPS_PATH = f"sound/windows/{wwise_short_id('zz_bank_steps')}.bnk"
LINE = "sound/windows/english(us)/unique_kliff_questdialog_main_0001_00010.wem"


@pytest.fixture
def audio(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    SHARED_WWISE_NAME_INDEX.clear()
    files = {pasound_path("sound"): encode_pasound(synthetic_pasound()), STEPS_PATH: event_bank(),
             LINE: wem(b"\x01" * 64)}
    entries = tuple(ArchiveEntry(path, tmp_path / "x.pamt", tmp_path / "x.paz", 0, len(data), len(data), 0, 0)
                    for path, data in files.items())
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, *_a, **_k: (files[entry.path], False, ""))
    exported = []

    def export(requests, *, parent_root, package_info, **_kwargs):
        package = Path(parent_root) / package_info.title
        package.mkdir(parents=True)
        exported.append({request.entry.path: request.payload_data for request in requests})
        return patch_actions.ArchiveLooseExportResult(package, [])

    monkeypatch.setattr(patch_actions, "export_archive_payloads_to_mod_ready_loose", export)

    class Shell:
        settings_file_path = tmp_path / "settings" / "cdmw.ini"

        def set_status_message(self, message, error=False):
            assert not error, message

        def schedule_settings_save(self):
            pass

        def _run_utility_task(self, *, task, on_complete=None, task_accepts_cancel=False, **_kw):
            on_complete(task(lambda _line: None, None) if task_accepts_cancel else task(lambda _line: None))

    class Browser(ArchiveAudioStudioActionsMixin, patch_actions.ArchivePatchActionsMixin, ArchiveModReadyExportMixin,
                  QWidget):
        def __init__(self):
            super().__init__()
            self.shell = Shell()
            self.archive_entries = entries
            self.archive_entries_by_normalized_path = {entry.path.casefold(): [entry] for entry in entries}
            fields = ("export_root", "package_title", "package_version", "package_author", "package_description")
            self.textures = SimpleNamespace(collect_config=lambda: SimpleNamespace(mod_ready_export_root=""),
                                            mod_ready_create_no_encrypt_checkbox=QCheckBox(),
                                            mod_ready_profile_checkboxes={},
                                            **{f"mod_ready_{field}_edit": QLineEdit() for field in fields})

    browser = Browser()
    waiting = SimpleNamespace(cache_dir=tmp_path / "cache" / "audition",
                              replacements=SimpleNamespace(wwise_console=lambda: "", targets=["left alone"]))
    monkeypatch.setattr("cdmw.mcp.audio_sound_tools.page", lambda _call, _key: waiting)
    client = RailClient(tmp_path, window=SimpleNamespace(archive=browser, shell=browser.shell))
    mods = tmp_path / "mods"
    mods.mkdir()
    yield client, exported, mods, waiting
    browser.deleteLater()
    SHARED_WWISE_NAME_INDEX.clear()


def test_a_sound_lists_the_versions_its_event_plays(audio) -> None:
    client, _exported, _mods, _waiting = audio
    found = client.ok("audio.sound_versions", sound="zz_step")
    assert (found["name"], found["bank"], found["root"]) == ("zz_step", STEPS_PATH, "sound")
    assert [row["target"] for row in found["versions"]] == [f"{STEPS_PATH}#9001", f"{STEPS_PATH}#9002"]
    assert all(row["only_in_bank"] for row in found["versions"])
    assert client.ok("audio.sound_versions", sound=str(wwise_short_id("zz_step")))["versions"] == found["versions"]
    assert client.call("audio.sound_versions", sound="no_such_sound")["error"]["code"] == "not_found"


def test_replacing_a_version_and_a_voice_line_writes_one_mod(audio, tmp_path) -> None:
    client, exported, mods, waiting = audio
    sound, line = tmp_path / "step.wem", tmp_path / "line.wem"
    sound.write_bytes(wem(b"\x20" * 200, channels=1, rate=48000))
    line.write_bytes(wem(b"\x30" * 64))
    target = f"{STEPS_PATH}#9001"
    written = client.ok("audio.replace", folder=str(mods), title="Steps",
                        replacements=[{"target": target, "source": str(sound)}])
    assert written["saved"] == [str(mods / "Steps")]
    assert written["replacements"][0]["target"] == target and not written["replacements"][0]["refused"]
    ((path, data),) = exported[-1].items()
    assert path == STEPS_PATH
    media = next(item for item in read_embedded_media(data) if item.source_id == 9001)
    assert read_bank_embedded_bytes(data, media).startswith(sound.read_bytes())
    assert waiting.replacements.targets == ["left alone"], "the list in Audio & Voiceover is the user's own"


def test_refused_or_missing_replacements_write_nothing(audio, tmp_path) -> None:
    from tests.test_archive_audio_loose_mod_actions import _tone

    client, exported, mods, _waiting = audio
    tone = str(_tone(tmp_path / "line.wav"))
    refused = client.call("audio.replace", folder=str(mods), replacements=[{"target": LINE, "source": tone}])
    assert refused["error"]["code"] == "refused" and "Wwise" in refused["error"]["message"]
    missing = client.call("audio.replace", folder=str(mods),
                          replacements=[{"target": LINE, "source": str(tmp_path / "none.wav")}])
    assert missing["error"]["code"] == "not_found"
    twice = client.call("audio.replace", folder=str(mods),
                        replacements=[{"target": LINE, "source": tone}, {"target": LINE, "source": tone}])
    assert twice["error"]["code"] == "invalid_arguments"
    unknown = client.call("audio.replace", folder=str(mods),
                          replacements=[{"target": "sound/windows/none.wem", "source": tone}])
    assert unknown["error"]["code"] == "unavailable"
    assert exported == [] and list(mods.iterdir()) == []


def test_the_tools_say_that_they_are_experimental() -> None:
    from cdmw.mcp.audio_sound_tools import audio_sound_tools

    replace = next(tool for tool in audio_sound_tools() if tool.name == "audio.replace")
    assert replace.description.startswith("Experimental") and replace.output_folders == ("folder",)
