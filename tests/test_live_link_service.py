"""Live Link service: detection, the read-only probe, the heartbeat, handoffs and Setup's INI write."""

from __future__ import annotations

import _winapi
import json
import os
import time
from pathlib import Path

import pytest

from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_service as S

TOKEN = "0123456789abcdef0123456789abcdef"


def _now() -> int:
    return int(time.time() * 1000)


def status_doc(**changes) -> dict:
    document = {
        "format": "live_link_v1", "kind": "status", "protocol": 1, "token": TOKEN, "session_epoch": "1234", "pid": 4242,
        "tick": 100000, "written_unix_ms": _now(), "heartbeat_ms": 250,
        "build": {"exe": "1.0.0.3663", "exe_size": 6, "paver": "0a0b0c0d", "mod_version": "7.300", "mod_build": "dev"},
        "state": {"ready": True, "paused": False, "busy": False, "lease_held": False, "fatal": False, "reason": ""},
        "character": "Kliff",
        "equipped": [{"slot": "MainHand", "item_key": "240026", "name": "Sword", "archive_path": "", "source_hash": ""}],
        "focused": {"slot": "MainHand", "item_key": "240026", "name": "Sword",
                    "archive_path": "character/model/weapon/sword_0039.pac", "source_hash": "0123456789abcdef"},
        "tweaks": {"placement": {"position": [0, 0.1, 0], "scale": 1}}, "ops": [],
    }
    for key, value in changes.items():
        if key in ("state", "build"):
            document[key] = dict(document[key], **value)
        else:
            document[key] = value
    return document


@pytest.fixture
def game(tmp_path) -> Path:
    root = tmp_path / "game"
    (root / "bin64").mkdir(parents=True)
    return root


def install_live_edit(game: Path, ini: str | bytes = "[CrimsonLiveEdit]\nDataDirectory=\nLiveLink=1\n") -> None:
    (game / "bin64" / "CrimsonLiveEdit.asi").write_bytes(b"MZ")
    data = ini.encode("utf-8") if isinstance(ini, str) else ini
    (game / "bin64" / "CrimsonLiveEdit.ini").write_bytes(data)


@pytest.fixture
def mailbox(tmp_path) -> Path:
    root = tmp_path / "local" / "CrimsonLiveEdit" / "live-link"
    root.mkdir(parents=True)
    return root


def request(game: Path, mailbox: Path) -> S.LiveLinkRequest:
    return S.LiveLinkRequest(game_root=str(game), mailbox_root=str(mailbox), app_version="0.12.0-test")


def publish(mailbox: Path, document: dict) -> None:
    (mailbox / "status.json").write_bytes(P.dumps(document))


def test_the_default_folder_is_outside_the_game_in_local_app_data(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    assert S.default_mailbox_root() == tmp_path / "AppData" / "Local" / "CrimsonLiveEdit" / "live-link"
    monkeypatch.delenv("LOCALAPPDATA")
    assert S.default_mailbox_root() is None


def test_detection_reads_the_ini_as_live_edit_does(game) -> None:
    assert S.detect_install("") is None
    found = S.detect_install(game)
    assert found is not None and not found.asi_present and not found.ini_present and not found.live_link
    install_live_edit(game, "\ufeff[crimsonliveedit]\r\nliveLINK = 1 ; on\r\nCdmwDirectory=D:\\CDMW\r\n".encode("utf-8"))
    found = S.detect_install(game)
    assert found.asi_present and found.live_link and found.cdmw_directory == "D:\\CDMW"
    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=yes\n")
    assert not S.detect_install(game).live_link  # GetPrivateProfileIntW reads no digits as 0.
    install_live_edit(game, "[Keys]\nMenu=45\n")
    assert not S.detect_install(game).live_link


def test_probe_states_from_not_installed_to_ready(game, mailbox) -> None:
    assert S.probe(S.LiveLinkRequest(game_root="")).state == "no_game_folder"
    assert S.probe(request(game, mailbox)).state == "not_installed"
    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=0\n")
    snapshot = S.probe(request(game, mailbox))
    assert snapshot.state == "disabled" and snapshot.visible and not snapshot.connected
    assert snapshot.chip_text() == "Live Link: Off"
    install_live_edit(game)
    assert S.probe(request(game, mailbox)).state == "waiting"
    publish(mailbox, status_doc(written_unix_ms=_now() - 10_000))
    assert S.probe(request(game, mailbox)).state == "waiting"
    publish(mailbox, status_doc())
    snapshot = S.probe(request(game, mailbox))
    assert snapshot.state == "ready" and snapshot.connected and snapshot.token == TOKEN
    assert snapshot.chip_text() == "Live Link: Ready" and snapshot.health() == "healthy"
    items = S.game_items(snapshot)
    assert items[0].focused and items[0].archive_path.endswith("sword_0039.pac") and len(items) == 1
    for state, expected in (({"busy": True}, "busy"), ({"paused": True}, "paused"), ({"lease_held": True}, "lease_held"),
                            ({"fatal": True}, "fatal"), ({"ready": False}, "busy")):
        publish(mailbox, status_doc(state=state))
        assert S.probe(request(game, mailbox)).state == expected
    (mailbox / "status.json").write_bytes(b"\xef\xbb\xbf{}")
    assert S.probe(request(game, mailbox)).state == "refused"


def test_build_mismatch_compares_the_paver_and_the_exe_as_dmm_does(game, mailbox) -> None:
    install_live_edit(game)
    (game / "meta").mkdir()
    (game / "meta" / "0.paver").write_bytes(bytes.fromhex("0a0b0c0d"))
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"123456")
    publish(mailbox, status_doc())
    assert S.probe(request(game, mailbox)).state == "ready"
    publish(mailbox, status_doc(build={"paver": "ffffffff"}))
    snapshot = S.probe(request(game, mailbox))
    assert snapshot.state == "build_mismatch" and snapshot.chip_text() == "Live Link: Build Mismatch"
    assert snapshot.health() == "unhealthy"


def test_the_probe_writes_nothing_and_off_creates_no_folder(game, tmp_path) -> None:
    install_live_edit(game, "[CrimsonLiveEdit]\nLiveLink=0\n")
    absent = tmp_path / "never" / "live-link"
    S.probe(request(game, absent))
    assert not absent.exists()
    install_live_edit(game)
    S.probe(request(game, absent))
    assert not absent.exists()


def test_the_heartbeat_follows_a_current_status_only(game, mailbox) -> None:
    install_live_edit(game)
    session = S.LiveLinkSession()
    session.poll(request(game, mailbox))
    assert not (mailbox / "cdmw.json").exists()  # No status yet: CDMW writes nothing.
    publish(mailbox, status_doc())
    session.poll(request(game, mailbox))
    raw = (mailbox / "cdmw.json").read_bytes()
    assert P.validate("client", raw, {"now_unix_ms": _now()}).ok and session.heartbeats == 1
    assert json.loads(raw)["app_version"] == "0.12.0-test"


def test_handoffs_are_taken_once_and_foreign_ones_dropped(game, mailbox) -> None:
    install_live_edit(game)
    publish(mailbox, status_doc())
    (mailbox / "handoff").mkdir()
    item = {"slot": "MainHand", "item_key": "240026", "name": "Sword", "archive_path": "character/model/weapon/a.pac",
            "source_hash": ""}

    def handoff(identifier: str, **changes) -> None:
        document = {"format": "live_link_v1", "kind": "handoff", "id": identifier, "token": TOKEN, "session_epoch": "1234",
                    "written_unix_ms": _now(), "item": item, "tweaks": {}, "target": "mesh", **changes}
        (mailbox / "handoff" / f"{identifier}.json").write_bytes(P.dumps(document))

    handoff("a" * 32)
    handoff("b" * 32, token="f" * 32)
    handoff("c" * 32, written_unix_ms=_now() - 600_000)
    snapshot, taken, dropped = S.LiveLinkSession().poll(request(game, mailbox))
    assert [document["id"] for document in taken] == ["a" * 32]
    assert len(dropped) == 2 and not list((mailbox / "handoff").iterdir())
    assert S.LiveLinkSession().poll(request(game, mailbox))[1] == []


def test_links_inside_the_folder_are_refused(game, mailbox, tmp_path) -> None:
    install_live_edit(game)
    publish(mailbox, status_doc())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.json").write_bytes(b"{}")
    _winapi.CreateJunction(str(elsewhere), str(mailbox / "handoff"))
    assert S.escapes(mailbox, mailbox / "handoff" / "x.json")
    assert S.read_bounded(mailbox, mailbox / "handoff" / "x.json", 1024) is None
    assert S.take_handoffs(mailbox, S.probe(request(game, mailbox))) == ([], [])
    assert (elsewhere / "x.json").exists()  # Nothing behind the link was removed.
    linked_root = tmp_path / "linked-root"
    _winapi.CreateJunction(str(mailbox), str(linked_root))
    assert S.probe(request(game, linked_root)).state == "refused"
    assert S.escapes(mailbox, tmp_path / "outside.json")
    os.rmdir(mailbox / "handoff")
    os.rmdir(linked_root)


# --- Setup ----------------------------------------------------------------------------------

INI = ("; Crimson Live Edit\r\n[CrimsonLiveEdit]\r\nDataDirectory=\r\nCdmwDirectory=\r\nProfile=My playthrough\r\n\r\n"
       "[Keys]\r\nMenu=45\r\n")


def test_setup_changes_only_its_two_keys_and_keeps_the_rest(game, tmp_path) -> None:
    install_live_edit(game, INI)
    install = S.detect_install(game)
    update = S.plan_ini_update(install, live_link=True, cdmw_directory=Path("D:/Mods/CDMW"))
    assert update.changed and update.changes == ("LiveLink=1 (added)", f"CdmwDirectory: (empty) -> {Path('D:/Mods/CDMW')}")
    text = update.updated.decode("utf-8")
    assert text == INI.replace("Profile=My playthrough\r\n", f"Profile=My playthrough\r\nLiveLink=1\r\n").replace(
        "CdmwDirectory=\r\n", f"CdmwDirectory={Path('D:/Mods/CDMW')}\r\n")
    backup = S.apply_ini_update(update, backup_folder=tmp_path / "backups")
    assert backup.read_bytes() == INI.encode("utf-8")
    assert (game / "bin64" / "CrimsonLiveEdit.ini").read_bytes() == update.updated
    again = S.plan_ini_update(S.detect_install(game), live_link=True, cdmw_directory=None)
    assert not again.changed and S.apply_ini_update(again, backup_folder=tmp_path / "backups") is None
    off = S.plan_ini_update(S.detect_install(game), live_link=False, cdmw_directory=None)
    assert off.changes == ("LiveLink: 1 -> 0",)


def test_setup_keeps_a_byte_order_mark_and_adds_a_missing_section(game, tmp_path) -> None:
    install_live_edit(game, b"\xef\xbb\xbf[Keys]\nMenu=45\n")
    update = S.plan_ini_update(S.detect_install(game), live_link=True, cdmw_directory=None)
    assert update.updated == b"\xef\xbb\xbf[Keys]\nMenu=45\n\n[CrimsonLiveEdit]\nLiveLink=1\n"


def test_setup_refuses_a_file_that_changed_since_it_was_read(game, tmp_path) -> None:
    install_live_edit(game, INI)
    update = S.plan_ini_update(S.detect_install(game), live_link=True, cdmw_directory=None)
    (game / "bin64" / "CrimsonLiveEdit.ini").write_text("[CrimsonLiveEdit]\nLiveLink=0\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        S.apply_ini_update(update, backup_folder=tmp_path / "backups")


def test_setup_is_the_only_writer_let_into_a_protected_game_folder(game, tmp_path) -> None:
    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.core.protected_roots import ProtectedGameFolderWrite, add_game_root

    (game / "meta").mkdir()
    (game / "meta" / "0.papgt").write_bytes(b"x")
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")
    assert add_game_root(game) is not None
    install_live_edit(game, INI)
    with pytest.raises(ProtectedGameFolderWrite):
        atomic_write_bytes(game / "bin64" / "CrimsonLiveEdit.ini", b"[CrimsonLiveEdit]\nLiveLink=1\n")
    update = S.plan_ini_update(S.detect_install(game), live_link=True, cdmw_directory=None)
    S.apply_ini_update(update, backup_folder=tmp_path / "backups")
    assert S.detect_install(game).live_link
    with pytest.raises(PermissionError):
        S.apply_ini_update(S.IniUpdate(game / "bin64" / "other.ini", b"", b"x", ("x",)), backup_folder=tmp_path / "b")


def test_helper_directory_is_offered_only_for_a_copy_with_python(monkeypatch, tmp_path) -> None:
    import cdmw.app.app_folder as app_folder

    monkeypatch.setattr(app_folder, "default_app_folder", lambda: tmp_path)
    assert S.helper_cdmw_directory() is None
    (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
    (tmp_path / ".venv" / "Scripts" / "python.exe").write_bytes(b"")
    assert S.helper_cdmw_directory() == tmp_path
