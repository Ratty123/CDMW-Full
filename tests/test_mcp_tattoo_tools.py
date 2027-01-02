"""The Tattoos tool used by an AI connection: its actions, opening a body, and the mod."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.mcp.errors import ToolError
from cdmw.services import mesh_tattoo_export as export
from tests.test_mesh_tattoo import PALETTE, _entry

BODY = "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac"


class _Call:
    def __init__(self, context, arguments):
        self.context, self.arguments = context, arguments
        self.cancel_event = threading.Event()

    def check_cancelled(self):
        return None


class _HelperTab:
    """A document whose helper answers Tattoos controls as cdmw_tattoo/host.rs does."""

    def __init__(self, root: Path):
        body = SimpleNamespace(path=BODY)
        service = SimpleNamespace(_session=lambda _id: SimpleNamespace(base_mesh=body))
        self.standalone_rust_ready = True
        self.standalone_rust_authoring_session = SimpleNamespace(
            root=root, authoritative_service=service, authoritative_session_id="a")
        self.standalone_rust_editor_controls = frozenset({"tattoo"})
        self.standalone_rust_editor_control_answers = {}
        self.sent, self.kind, self.sheet = [], "body", None

    def send_editor_control(self, control, arguments):
        from cdmw.ui.mesh_editor.editor_controls import keep_editor_control_answer

        self.sent.append(dict(arguments))
        state = {"kind": self.kind}
        ok = arguments["action"] != "sheet" or self.sheet is not None
        if arguments["action"] == "sheet" and ok:
            state["sheet"] = self.sheet
        keep_editor_control_answer(self, {"token": len(self.sent), "control": control, "ok": ok,
                                          "message": "" if ok else "Place a tattoo first.", "state": state})
        return len(self.sent)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    from cdmw.mcp import mesh_tools

    tab = _HelperTab(tmp_path / "session")
    (tmp_path / "session" / "tattoo").mkdir(parents=True)
    monkeypatch.setattr(mesh_tools, "shown_document", lambda context: tab)
    monkeypatch.setattr(mesh_tools, "ready_document", lambda context, **kw: tab)
    return tab


@pytest.fixture
def game(tmp_path):
    entries = [_entry(tmp_path / "game", export.PALETTE_PATH, PALETTE),
               _entry(tmp_path / "game", "character/texture/cd_phm_00_nude_tattoo_0049.dds", b"DDS 0049"),
               _entry(tmp_path / "game", "ui/icon_0049.dds", b"DDS icon")]
    index = SimpleNamespace(by_path={entry.path.casefold(): [entry] for entry in entries})
    return SimpleNamespace(ui_call=lambda function: function(), resident_index=lambda _cancel: index)


def _run(name, arguments, context=None):
    from cdmw.mcp.mesh_tattoo_tools import mesh_tattoo_tools
    from cdmw.mcp.schema import validate_arguments

    tool = {tool.name: tool for tool in mesh_tattoo_tools()}[name]
    call = _Call(context or SimpleNamespace(ui_call=lambda function: function()),
                 validate_arguments(arguments, tool.input_schema))
    return tool.handler(call)


def test_each_action_reaches_the_editor_with_its_own_settings(helper, tmp_path):
    picture = tmp_path / "rose.png"
    picture.write_bytes(b"png")
    placed = {"action": "place", "design_id": 1, "point": [0.1, 1.4, 0.05], "width_cm": 12, "mirror": True}
    assert _run("mesh.tattoo", {"action": "add_design", "path": str(picture)})["done"] is True
    assert _run("mesh.tattoo", placed)["tattoos"] == {"kind": "body"}
    _run("mesh.tattoo", {"action": "update", "tattoo_id": 2, "wrap": True, "fit_around": True})
    _run("mesh.tattoo", {"action": "update", "tattoo_id": 2, "move_cm": [2, -1], "layer": "back", "design_id": 3})
    _run("mesh.tattoo", {"action": "duplicate", "tattoo_id": 2, "spot": "left_wrist", "width_cm": 4})
    _run("mesh.tattoo", {"action": "update_design", "design_id": 1, "name": "Red rose"})
    _run("mesh.tattoo", {"action": "base_sheet", "path": None})
    _run("mesh.tattoo", {"action": "update", "tattoo_id": 2, "stay_on_part": False})
    _run("mesh.tattoo", {"action": "show_arms", "visible": False})
    _run("mesh.tattoo", {"action": "save_project", "output_path": str(tmp_path / "mine.cdmwtattoo")})
    assert helper.sent == [
        {"action": "add_design", "path": str(picture)}, placed,
        {"action": "update", "tattoo_id": 2, "wrap": True, "fit_around": True},
        {"action": "update", "tattoo_id": 2, "design_id": 3, "layer": "back", "move_cm": [2, -1]},
        {"action": "duplicate", "tattoo_id": 2, "spot": "left_wrist", "width_cm": 4},
        {"action": "update_design", "design_id": 1, "name": "Red rose"},
        {"action": "base_sheet", "path": None},
        {"action": "update", "tattoo_id": 2, "stay_on_part": False},
        {"action": "show_arms", "visible": False},
        {"action": "save_project", "path": str(tmp_path / "mine.cdmwtattoo")}]


@pytest.mark.parametrize(("arguments", "reason"), [
    ({"action": "place", "design_id": 1}, "one of 'spot', 'point' or 'view'"),
    ({"action": "place", "design_id": 1, "point": [0, 1, 0], "view": [0.5, 0.5]}, "one of 'spot', 'point' or 'view'"),
    ({"action": "duplicate", "tattoo_id": 1, "spot": "nape", "view": [0.5, 0.5]}, "one of 'spot', 'point' or 'view'"),
    ({"action": "place", "design_id": 1, "spot": "tail"}, "spot must be one of throat"),
    ({"action": "place", "design_id": 1, "spot": "nape", "layer": "front"}, "not layer"),
    ({"action": "update_design", "design_id": 1, "path": "rose.png"}, "full path"),
    ({"action": "update", "wrap": True}, "needs tattoo_id"),
    ({"action": "undo", "tattoo_id": 1}, "nothing more"),
    ({"action": "show_arms"}, "needs visible"),
    ({"action": "show_arms", "visible": False, "stay_on_part": True}, "takes visible"),
    ({"action": "add_design", "path": "rose.png"}, "full path"),
    ({"action": "add_design", "path": None}, "needs path"),
    ({"action": "save_sheet", "output_path": "/tmp/sheet.dds"}, "ending in .png")])
def test_an_action_that_cannot_work_is_refused_before_the_editor_is_asked(helper, arguments, reason):
    with pytest.raises(ToolError, match=reason):
        _run("mesh.tattoo", arguments)
    assert not helper.sent


def test_reading_and_saving_are_told_apart_from_editing():
    from cdmw.mcp.mesh_tattoo_tools import ACTION_ARGUMENTS, mesh_tattoo_tools

    tool = {tool.name: tool for tool in mesh_tattoo_tools()}["mesh.tattoo"]
    effects = {action: tool.effect_of(_Call(None, {"action": action})) for action in ACTION_ARGUMENTS}
    assert effects.pop("state") == "read"
    assert {action for action, effect in effects.items() if effect == "output"} == {"save_project", "save_sheet"}
    assert set(effects.values()) == {"edit", "output"}
    assert all("experimental" in tool.description for tool in mesh_tattoo_tools())


def test_damianes_body_lists_the_tattoos_women_can_wear(helper, game):
    found = _run("mesh.tattoo_targets", {}, game)
    assert found["kind"] == "body" and found["worn_by"] == "women"
    assert found["tattoos"] == [{
        "path": "character/texture/cd_phm_00_nude_tattoo_0049.dds", "label": "Tattoo 0049",
        "icon_path": "ui/icon_0049.dds", "shared_by_men_and_women": True, "in_archives": True}]
    helper.kind = None
    with pytest.raises(ToolError, match="mesh_tattoo_open"):
        _run("mesh.tattoo_targets", {}, game)


def test_the_placed_tattoos_become_a_mod_of_the_chosen_game_tattoo(helper, game, tmp_path, monkeypatch):
    from cdmw.services import mesh_hair_output

    monkeypatch.setattr(mesh_hair_output, "encode_dds_like",
                        lambda source, donor, stop_event=None: Path(source).read_bytes() + b"|" + donor)
    out = tmp_path / "mods"
    out.mkdir()
    wanted = {"target": "Tattoo 0049", "folder": str(out)}
    with pytest.raises(ToolError, match="Place a tattoo first"):
        _run("mesh.tattoo_export", wanted, game)
    with pytest.raises(ToolError, match="mesh_tattoo_targets lists them"):
        _run("mesh.tattoo_export", {**wanted, "target": "Tattoo 0014"}, game)  # one only men can wear
    assert not list(out.iterdir())
    folder = tmp_path / "session" / "tattoo"
    (folder / "sheet-1.png").write_bytes(b"sheet")
    (folder / "icon-1.png").write_bytes(b"icon")
    helper.sheet = {"file": "tattoo/sheet-1.png", "icon": "tattoo/icon-1.png", "count": 2}
    made = _run("mesh.tattoo_export", wanted, game)
    written = {path.name: path.read_bytes() for path in Path(made["package_root"]).rglob("*.dds")}
    assert written == {"cd_phm_00_nude_tattoo_0049.dds": b"sheet|DDS 0049", "icon_0049.dds": b"icon|DDS icon"}
    assert made["replaced_icon"] is True and made["tattoos"] == 2 and "Not tested in game" in made["message"]
    assert "Custom Tattoo 0049" in Path(made["package_root"]).name.replace("_", " ")
    plain = _run("mesh.tattoo_export", {**wanted, "replace_icon": False, "title": "No picture"}, game)
    assert [path.name for path in Path(plain["package_root"]).rglob("*.dds")] == ["cd_phm_00_nude_tattoo_0049.dds"]


def test_a_body_is_opened_with_the_tool_on(helper, monkeypatch):
    from cdmw.mcp import mesh_hair_tools, mesh_tools
    from cdmw.ui.mesh_editor import tattoo_flow

    asked = []

    def opened(tab, model, finished):
        asked.append((tab, model.label))
        finished("" if model.character == "Damiane" else "Load the game archives first.")

    monkeypatch.setattr(tattoo_flow, "open_tattoo_model", opened)
    monkeypatch.setattr(mesh_hair_tools, "_setup_document", lambda context: helper)
    monkeypatch.setattr(mesh_tools, "_act", lambda call, start: start())
    assert _run("mesh.tattoo_open", {"character": "Damiane"}) == {
        "opened": True, "ready": True, "path": BODY, "character": "Damiane", "part": "body"}
    assert asked == [(helper, "Damiane's body")]
    with pytest.raises(ToolError, match="Load the game archives first"):
        _run("mesh.tattoo_open", {"character": "Kliff", "part": "face"})



def test_a_body_with_saved_drafts_answers_with_the_question_the_page_asks(helper, monkeypatch):
    """The tool waited its full three minutes for an editor that waited for an answer."""
    from cdmw.mcp import mesh_hair_tools, mesh_tools
    from cdmw.ui.mesh_editor import tattoo_flow

    def opened(tab, model, finished):
        tab.standalone_rust_ready, tab._pending_tattoo_start = False, model.path
        tab._draft_choice_showing = lambda: True
        finished("")

    monkeypatch.setattr(tattoo_flow, "open_tattoo_model", opened)
    monkeypatch.setattr(mesh_hair_tools, "_setup_document", lambda context: helper)
    monkeypatch.setattr(mesh_tools, "_view", lambda _context: helper)
    monkeypatch.setattr(mesh_tools, "_act", lambda call, start: start())
    answer = _run("mesh.tattoo_open", {"character": "Damiane"}, SimpleNamespace(ui_call=lambda function: function()))
    assert answer["opened"] is True and answer["ready"] is False
    assert "fresh" in answer["asks"]["answers"] and "mesh_draft_choice" in answer["message"]


def test_opening_a_body_shows_the_mesh_editor_when_it_was_never_opened(helper, monkeypatch):
    from cdmw.mcp import mesh_hair_tools, mesh_tools
    from cdmw.ui.mesh_editor import tattoo_flow

    built = []
    shell = SimpleNamespace(mesh_editor_tab="page", _activate_tool_widget=built.append)
    # The page is shown at once and its editor a moment later.
    monkeypatch.setattr(mesh_tools, "_view", lambda _context: helper if len(built) > 1 else None)
    monkeypatch.setattr(mesh_tools, "_act", lambda call, start: start())
    monkeypatch.setattr(mesh_hair_tools, "_setup_document", lambda context: helper)
    monkeypatch.setattr(tattoo_flow, "open_tattoo_model", lambda tab, model, finished: finished(""))
    context = SimpleNamespace(ui_call=lambda function: function(), window=SimpleNamespace(shell=shell))
    assert _run("mesh.tattoo_open", {"character": "Damiane"}, context)["ready"] is True
    assert built == ["page", "page"]
