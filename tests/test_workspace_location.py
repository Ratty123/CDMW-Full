"""The workspace folder the user chooses in Settings > Paths."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdmw.app import app_folder
from cdmw.domain.workspace import workspace_paths, workspace_root
from cdmw.services import workspace_location
from cdmw.services.workspace_location import (
    WorkspaceChangeUnfinished, WorkspaceLocationError, apply_pending_workspace_change, cancel_workspace_change,
    describe_workspace_location, moved_path, request_workspace_change,
)

HASHED = '{"path": "%s"}'


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A CDMW folder of its own with drafts, a cache and a temp file in its workspace."""

    root = (tmp_path / "Games" / "CDMW").resolve()
    for name in (app_folder.APP_FOLDER_ENV, app_folder.SYSTEM_TEMP_ENV):
        monkeypatch.delenv(name, raising=False)
    for name in ("TMP", "TEMP", "TMPDIR"):
        monkeypatch.setenv(name, tempfile.gettempdir())
    monkeypatch.setenv(app_folder.PROFILE_DIR_ENV, str(root))
    monkeypatch.setenv("CDMW_NO_DIALOGS", "1")
    previous_tempdir = tempfile.tempdir
    app_folder._reset_for_tests()
    workspace = root / "workspace"
    draft = workspace / "modify_original_sessions" / "helm-1"
    (draft / "mesh_layers" / "generation-1").mkdir(parents=True)
    (draft / "helm.obj").write_text("v 0 0 0", encoding="utf-8")
    (draft / "modify_original_workspace.json").write_text(
        json.dumps({"editable_obj": str(draft / "helm.obj"), "name": "Helm"}), encoding="utf-8")
    (draft / "mesh_layers" / "generation-1" / "generation.json").write_text(
        HASHED % (draft / "helm.obj").as_posix(), encoding="utf-8")
    built = workspace / "outputs" / "mod_packages" / "Helm"
    built.mkdir(parents=True)
    (built / "mod.json").write_text(HASHED % built.as_posix(), encoding="utf-8")
    (workspace / "modify_original_sessions" / "built_mods.json").write_text(
        json.dumps({"mods": [{"mod_root": str(built), "other": "D:/elsewhere"}]}), encoding="utf-8")
    (workspace / "cache" / "index").mkdir(parents=True)
    (workspace / "cache" / "index" / "big.bin").write_bytes(b"cache")
    (workspace / "ai-connection.token").write_text("secret", encoding="utf-8")
    yield root
    tempfile.tempdir = previous_tempdir
    app_folder._reset_for_tests()


def _start(progress=lambda _done, _total: None) -> str:
    """What a new CDMW process does with the saved choice."""

    app_folder._reset_for_tests()
    app_folder.prepare_process_temp()
    return apply_pending_workspace_change(progress)


def _tree(root: Path, *, without=("temp", "cache", "ai-connection.token")) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and path.relative_to(root).parts[0] not in without}


@pytest.fixture
def other_drive(monkeypatch, tmp_path):
    """Everything below ``tmp_path/E`` counts as another drive, where a rename cannot go."""

    drive = (tmp_path / "E").resolve()
    drive.mkdir()
    monkeypatch.setattr(workspace_location, "_device", lambda path: int(Path(path).is_relative_to(drive)))
    return drive


def test_without_a_choice_the_workspace_is_beside_the_settings(home) -> None:
    assert app_folder.workspace_folder() == home / "workspace"
    assert workspace_root(home) == home / "workspace"
    assert describe_workspace_location() == {
        "current": str(home / "workspace"), "default": str(home / "workspace"), "is_default": True,
        "next_start": "", "files": "", "problem": "", "earlier": "",
    }
    assert _start() == ""
    assert not app_folder.workspace_location_file().exists()


def test_a_choice_waits_for_the_next_start(home, tmp_path) -> None:
    target = tmp_path / "Short"
    report = request_workspace_change(target)
    assert report["current"] == str(home / "workspace")
    assert report["next_start"] == str(target / "workspace")
    assert report["files"] == "move"
    # Also for a process that starts now: an AI client's bridge must meet the app that runs.
    assert app_folder.reload_workspace_folder() == home / "workspace"
    assert not (target / "workspace").exists()
    assert cancel_workspace_change()["next_start"] == ""
    assert not app_folder.workspace_location_file().exists()


def test_the_next_start_moves_the_files_and_every_path_follows(home, tmp_path) -> None:
    from PySide6.QtCore import QSettings

    from cdmw.services.settings_service import resolve_settings_file_path

    old, new = home / "workspace", tmp_path / "Short" / "workspace"
    settings = QSettings(str(home / "CrimsonDesertModWorkbench.cfg"), QSettings.Format.IniFormat)
    settings.setValue("paths/output_root", str(old / "outputs" / "rebuilt_textures"))
    settings.setValue("archive/extract_root", str(tmp_path / "my extracts"))
    settings.setValue("item_icons/roots", json.dumps([str(old / "outputs"), "D:/icons"]))
    settings.setValue("recent/files", [str(old / "modify_original_sessions" / "helm-1"), "D:/other"])
    settings.sync()
    before = _tree(old)
    request_workspace_change(tmp_path / "Short")
    assert _start() == ""

    assert app_folder.workspace_folder() == new
    assert workspace_root(home) == new and workspace_paths(home)["crash_reports_dir"] == new / "logs"
    assert Path(tempfile.gettempdir()) == new / "temp"
    assert resolve_settings_file_path().parent == home
    # Moved, not copied; the caches and the session's token stay behind.
    assert sorted(path.name for path in old.iterdir()) == ["ai-connection.token", "cache", "temp"]
    assert not (new / "cache").exists() and not (new / "ai-connection.token").exists()
    after = _tree(new)
    assert set(after) == set(before)
    draft = json.loads(after["modify_original_sessions/helm-1/modify_original_workspace.json"])
    assert draft == {"editable_obj": str(new / "modify_original_sessions" / "helm-1" / "helm.obj"), "name": "Helm"}
    built = json.loads(after["modify_original_sessions/built_mods.json"])["mods"][0]
    assert built == {"mod_root": str(new / "outputs" / "mod_packages" / "Helm"), "other": "D:/elsewhere"}
    # A project's hashed files and a built mod keep every byte.
    for name in ("modify_original_sessions/helm-1/mesh_layers/generation-1/generation.json",
                 "outputs/mod_packages/Helm/mod.json"):
        assert after[name] == before[name]

    settings = QSettings(str(home / "CrimsonDesertModWorkbench.cfg"), QSettings.Format.IniFormat)
    assert settings.value("paths/output_root") == str(new / "outputs" / "rebuilt_textures")
    assert settings.value("archive/extract_root") == str(tmp_path / "my extracts")
    assert json.loads(settings.value("item_icons/roots")) == [str(new / "outputs"), "D:/icons"]
    assert settings.value("recent/files") == [str(new / "modify_original_sessions" / "helm-1"), "D:/other"]

    report = describe_workspace_location()
    assert report["earlier"] == str(old) and not report["next_start"] and not report["is_default"]
    # Nothing is left to do, and the choice holds.
    assert _start() == "" and app_folder.workspace_folder() == new and _tree(new) == after


def test_another_app_root_keeps_its_own_workspace(home, tmp_path) -> None:
    request_workspace_change(tmp_path / "Short")
    _start()
    assert workspace_root(tmp_path / "elsewhere") == (tmp_path / "elsewhere").resolve() / "workspace"


def test_going_back_brings_the_files_home(home, tmp_path) -> None:
    before = _tree(home / "workspace")
    request_workspace_change(tmp_path / "Short")
    _start()
    report = request_workspace_change(None)
    assert report["next_start"] == str(home / "workspace") and report["files"] == "move"
    assert _start() == ""
    assert app_folder.workspace_folder() == home / "workspace"
    assert {name: json.loads(data) if name.endswith(".json") else data for name, data in _tree(home / "workspace").items()} \
        == {name: json.loads(data) if name.endswith(".json") else data for name, data in before.items()}


def test_another_drive_gets_a_copy_and_the_earlier_files_stay(home, other_drive) -> None:
    before = _tree(home / "workspace")
    report = request_workspace_change(other_drive)
    assert report["files"] == "copy"
    steps = []
    assert _start(lambda done, total: steps.append((done, total))) == ""
    assert app_folder.workspace_folder() == other_drive / "workspace"
    assert _tree(home / "workspace") == before
    assert set(_tree(other_drive / "workspace")) == set(before)
    assert steps[0][0] == 0 and steps[-1][0] == steps[-1][1] == sum(len(data) for data in before.values())
    # The copy left behind makes the way back a plain switch, never a mix of the two.
    report = request_workspace_change("", bring_files=True)
    assert report["files"] == "existing"
    assert _start() == ""
    assert _tree(home / "workspace") == before


def test_a_stopped_copy_goes_on_at_the_next_start(home, other_drive) -> None:
    before = _tree(home / "workspace")
    request_workspace_change(other_drive)

    class Stopped(BaseException):
        pass

    def stop_midway(done, _total):
        if done:
            raise Stopped

    with pytest.raises(Stopped):
        _start(stop_midway)
    assert app_folder.reload_workspace_folder() == home / "workspace"
    assert _start() == ""
    assert app_folder.workspace_folder() == other_drive / "workspace"
    assert set(_tree(other_drive / "workspace")) == set(before)


def test_a_stopped_move_goes_on_at_the_next_start(home, tmp_path, monkeypatch) -> None:
    before = _tree(home / "workspace")
    request_workspace_change(tmp_path / "Short")
    rename, calls = workspace_location._rename, []

    def stop_at_the_second(source, target):
        calls.append(source)
        if len(calls) == 2:
            raise KeyboardInterrupt
        rename(source, target)

    monkeypatch.setattr(workspace_location, "_rename", stop_at_the_second)
    with pytest.raises(KeyboardInterrupt):
        _start()
    monkeypatch.setattr(workspace_location, "_rename", rename)
    assert _start() == ""
    assert set(_tree(tmp_path / "Short" / "workspace")) == set(before)


def test_a_failed_move_puts_everything_back(home, tmp_path, monkeypatch) -> None:
    before = _tree(home / "workspace")
    request_workspace_change(tmp_path / "Short")
    rename = workspace_location._rename

    def locked(source, target):
        if source == home / "workspace" / "outputs":
            raise PermissionError(13, "The file is in use", str(source))
        rename(source, target)

    monkeypatch.setattr(workspace_location, "_rename", locked)
    problem = _start()
    assert problem == f"The file is in use: {home / 'workspace' / 'outputs'}"
    assert app_folder.workspace_folder() == home / "workspace" and _tree(home / "workspace") == before
    report = describe_workspace_location()
    assert report["problem"] == problem and not report["next_start"]
    # Shown for one run.
    assert _start() == "" and describe_workspace_location()["problem"] == ""


def test_a_failed_copy_removes_only_its_copies(home, other_drive, monkeypatch) -> None:
    before = _tree(home / "workspace")
    request_workspace_change(other_drive)
    copy2, calls = shutil.copy2, []

    def full(source, target):
        calls.append(source)
        if len(calls) == 3:
            raise OSError(28, "No space left on device", str(target))
        return copy2(source, target)

    monkeypatch.setattr(workspace_location.shutil, "copy2", full)
    assert _start().startswith("No space left on device")
    assert _tree(home / "workspace") == before
    assert _tree(other_drive / "workspace") == {}
    assert app_folder.workspace_folder() == home / "workspace"


def test_too_little_room_is_known_before_copying(home, other_drive, monkeypatch) -> None:
    request_workspace_change(other_drive)
    monkeypatch.setattr(workspace_location.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(10, 9, 1))
    monkeypatch.setattr(workspace_location.shutil, "copy2", lambda *_args: pytest.fail("copied into a full drive"))
    assert "GB free and the files need" in _start()


def test_cdmw_does_not_start_between_two_half_workspaces(home, tmp_path, monkeypatch) -> None:
    from cdmw.app import bootstrap

    before = _tree(home / "workspace")
    request_workspace_change(tmp_path / "Short")
    rename, calls = workspace_location._rename, []

    def only_the_first(source, target):
        calls.append(source)
        if len(calls) > 1:
            raise PermissionError(13, "The file is in use", str(source))
        rename(source, target)

    monkeypatch.setattr(workspace_location, "_rename", only_the_first)
    with pytest.raises(WorkspaceChangeUnfinished):
        _start()
    calls.clear()
    monkeypatch.setattr(workspace_location, "_rename", lambda source, target: only_the_first(source, target))
    calls.append("already tried")
    app_folder._reset_for_tests()
    assert bootstrap._apply_workspace_change() is False
    monkeypatch.setattr(workspace_location, "_rename", rename)
    app_folder._reset_for_tests()
    assert bootstrap._apply_workspace_change() is True
    assert set(_tree(tmp_path / "Short" / "workspace")) == set(before)


def test_the_files_can_stay(home, tmp_path) -> None:
    before = _tree(home / "workspace")
    report = request_workspace_change(tmp_path / "Short", bring_files=False)
    assert report["files"] == "stay"
    assert _start() == ""
    assert app_folder.workspace_folder() == tmp_path / "Short" / "workspace"
    assert _tree(home / "workspace") == before and _tree(tmp_path / "Short" / "workspace") == {}


def test_choosing_the_workspace_folder_itself_means_that_folder(home, tmp_path) -> None:
    chosen = tmp_path / "Short" / "workspace"
    chosen.mkdir(parents=True)
    assert request_workspace_change(chosen)["next_start"] == str(chosen.resolve())


@pytest.mark.parametrize("folder", ["relative/folder", "{home}", "{home}/workspace/inside", "{game}/tools"])
def test_folders_that_cannot_hold_it_are_refused(home, tmp_path, folder) -> None:
    game = tmp_path / "Crimson Desert"
    (game / "meta").mkdir(parents=True)
    (game / "meta" / "0.papgt").write_bytes(b"papgt")
    before = sorted(path.as_posix() for path in tmp_path.rglob("*"))
    with pytest.raises(WorkspaceLocationError):
        request_workspace_change(folder.format(home=home, game=game))
    assert sorted(path.as_posix() for path in tmp_path.rglob("*")) == before


def test_the_configured_game_folder_is_refused(home, tmp_path) -> None:
    with pytest.raises(WorkspaceLocationError, match="game"):
        request_workspace_change(tmp_path / "Game" / "CDMW", game_folder=str(tmp_path / "Game"))


def test_a_folder_that_is_gone_stops_the_start_and_says_how_to_go_on(home, tmp_path, capsys) -> None:
    request_workspace_change(tmp_path / "Short")
    _start()
    (tmp_path / "Short").rename(tmp_path / "unplugged")
    app_folder._reset_for_tests()
    with pytest.raises(app_folder.WorkspaceFolderUnavailable) as raised:
        app_folder.prepare_process_temp()
    assert not (tmp_path / "Short").exists(), "a missing folder must not be replaced by an empty one"
    app_folder.report_unwritable_folder(raised.value)
    text = capsys.readouterr().err
    assert str(tmp_path / "Short" / "workspace") in text and str(app_folder.workspace_location_file()) in text
    # What the message says: without the file CDMW is back in its own folder.
    app_folder.workspace_location_file().unlink()
    app_folder._reset_for_tests()
    app_folder.prepare_process_temp()
    assert app_folder.workspace_folder() == home / "workspace"


@pytest.mark.parametrize("text", ["{", "[]", '{"folder": 3}', '{"folder": "relative"}'])
def test_a_damaged_choice_never_opens_an_empty_workspace(home, text) -> None:
    app_folder.workspace_location_file().write_text(text, encoding="utf-8")
    app_folder._reset_for_tests()
    with pytest.raises(app_folder.WorkspaceFolderUnavailable):
        app_folder.prepare_process_temp()


def test_long_draft_paths_come_along(home, other_drive) -> None:
    deep = home / "workspace" / "modify_original_sessions" / ("d" * 90) / ("e" * 90) / ("f" * 90)
    from cdmw.core.filesystem import filesystem_path

    filesystem_path(deep).mkdir(parents=True)
    filesystem_path(deep / "layer.bin").write_bytes(b"layer")
    request_workspace_change(other_drive)
    assert _start() == ""
    copied = other_drive / "workspace" / deep.relative_to(home / "workspace") / "layer.bin"
    assert filesystem_path(copied).read_bytes() == b"layer"


def test_only_whole_folder_names_are_followed() -> None:
    old, new = Path("/a/workspace"), Path("/b/workspace")
    assert moved_path(str(old / "x" / "y.png"), old, new) == str(new / "x" / "y.png")
    assert moved_path(str(old), old, new) == str(new)
    # A path saved with forward slashes keeps them on Windows too.
    assert moved_path("/a/workspace/x/y.png", old, new) == "/b/workspace/x/y.png"
    assert moved_path("/a/workspace-old/x", old, new) == "/a/workspace-old/x"
    assert moved_path("Helm of /a/workspace", old, new) == "Helm of /a/workspace"


def test_the_bridge_of_an_ai_client_follows_a_change(home, tmp_path) -> None:
    from cdmw.mcp import transport

    assert transport.token_path().parent == home / "workspace"
    request_workspace_change(tmp_path / "Short")
    assert transport.token_path().parent == home / "workspace"
    # The app applied it in its own process; this one has not started again.
    app_folder.workspace_location_file().write_text(
        json.dumps({"version": 1, "folder": str(tmp_path / "Short")}), encoding="utf-8")
    assert transport.token_path().parent == tmp_path / "Short" / "workspace"


# ----- Settings > Paths and the AI tools ----------------------------------------------
@pytest.fixture
def group(home):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.workspace_folder_group import WorkspaceFolderGroup

    app = QApplication.instance() or QApplication([])
    settings = QSettings(str(home / "CrimsonDesertModWorkbench.cfg"), QSettings.Format.IniFormat)
    widget = WorkspaceFolderGroup(settings)
    yield widget
    widget.deleteLater()
    app.processEvents()


def test_settings_show_choose_and_cancel(home, group, tmp_path, monkeypatch) -> None:
    from cdmw.ui import workspace_folder_group

    assert group.folder_edit.text() == str(home / "workspace") and group.folder_edit.isReadOnly()
    assert not group.default_button.isEnabled() and group.cancel_button.isHidden()
    monkeypatch.setattr(workspace_folder_group.QFileDialog, "getExistingDirectory",
                        lambda *_args: str(tmp_path / "Short"))
    group.choose_button.click()
    assert str(tmp_path / "Short" / "workspace") in group.status_label.text()
    assert group.folder_edit.text() == str(home / "workspace") and not group.cancel_button.isHidden()
    group.cancel_button.click()
    assert group.cancel_button.isHidden() and group.status_label.text() == ""
    monkeypatch.setattr(workspace_folder_group.QFileDialog, "getExistingDirectory", lambda *_args: str(home))
    group.choose_button.click()
    assert "already keeps its files" in group.status_label.text() and not group.status_label.isHidden()
    group.bring_checkbox.setChecked(False)
    assert group.choose(str(tmp_path / "Short"))["files"] == "stay"
    assert "Your current files stay in" in group.status_label.text()


def test_settings_say_what_the_last_start_did(home, group, tmp_path) -> None:
    group.choose(str(tmp_path / "Short"))
    _start()
    group.refresh()
    assert group.folder_edit.text() == str(tmp_path / "Short" / "workspace") and group.default_button.isEnabled()
    assert group.status_label.text().startswith(f"CDMW no longer uses {home / 'workspace'}. You can delete it")
    shutil.rmtree(home / "workspace")
    group.refresh()
    assert group.status_label.text() == ""
    app_folder.workspace_location_file().write_text(json.dumps(
        {"folder": str(tmp_path / "Short"), "problem": "The file is in use"}), encoding="utf-8")
    group.refresh()
    assert group.status_label.text() == "CDMW could not change the folder and kept this one. The file is in use"


def test_the_ai_tools_make_the_same_choice(home, group, tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from cdmw.mcp import workspace_folder_tools
    from cdmw.mcp.errors import ToolError

    monkeypatch.setattr(workspace_folder_tools, "_group", lambda _call: group)
    read, choose = workspace_folder_tools.workspace_folder_tools()

    def run(tool, **arguments):
        return tool.handler(SimpleNamespace(arguments=arguments, context=SimpleNamespace(ui_call=lambda work: work())))

    assert "xperimental" in read.description and "xperimental" in choose.description
    assert run(read)["current"] == str(home / "workspace")
    chosen = run(choose, action="choose", folder=str(tmp_path / "Short"))
    assert chosen["experimental"] and chosen["files"] == "move"
    assert run(read)["next_start"] == str(tmp_path / "Short" / "workspace")
    assert run(choose, action="cancel")["next_start"] == ""
    for arguments in ({"action": "choose"}, {"action": "cancel", "folder": str(tmp_path)}, {"action": "default"}):
        with pytest.raises(ToolError):
            run(choose, **arguments)
