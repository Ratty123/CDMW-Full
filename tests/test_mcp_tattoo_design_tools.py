"""An AI connection draws, imports and looks at tattoos in the Mesh Editor's Tattoos tool."""

from __future__ import annotations

import base64
import io
import json
import re
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cdmw.mcp import mesh_tattoo_tools as tattoo_tools
from cdmw.mcp.errors import ToolError
from cdmw.mcp.mesh_tattoo_design_tools import mesh_tattoo_design_tools
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ImageResult

RUST = Path(__file__).parents[1] / "tools/rust_mesh_lab/apps/cdmw_mesh_lab/src/cdmw_tattoo"
SHEET = "character/texture/cd_phm_00_nude_tattoo_0049.dds"


class _Editor:
    """The Tattoos tool of an open body, as far as these tools ask it (cdmw_tattoo/host.rs)."""

    def __init__(self, root: Path):
        self.root, self.kind, self.sent, self.given = root, "body", [], []
        self.designs: list[dict] = []
        self.base: str | None = None
        self.refuse, self.on, self.modes = "", True, ["textured"]

    def answer(self, _call, arguments, answer_s=0.0):
        self.sent.append({key: value for key, value in arguments.items() if key != "path"})
        action, extra = arguments["action"], {}
        if self.refuse:
            return {"ok": False, "message": self.refuse, "state": {}}
        if arguments.get("path"):
            path = Path(arguments["path"])
            self.given.append((path, path.read_bytes()))
        if action in ("add_design", "update_design"):
            width, height = Image.open(io.BytesIO(self.given[-1][1])).size
            if action == "add_design":
                self.designs.append({"design_id": len(self.designs) + 1})
            design = self.designs[arguments.get("design_id", 0) - 1]
            design.update(width_px=width, height_px=height, white_is_clear=arguments["white_is_clear"])
            design["name"] = arguments.get("name", design.get("name"))
        elif action == "base_sheet":
            self.base = Path(arguments["path"]).name
        elif action == "spots":
            extra = {"spots": [{"spot": "nape", "point": [0, 1.5, 0.1], "normal": [0, 0, 1]}]}
        elif action == "look":
            extra = {"look": {"target": [0, 1, 0], "eye": [0, 1, 1], "view_mode": self.modes[0]}}
            self.modes = self.modes[1:] or self.modes
        elif action in ("sheet", "design_picture"):
            name = "sheet-1.png" if action == "sheet" else "design-1.png"
            (self.root / "tattoo").mkdir(parents=True, exist_ok=True)
            pixels = np.zeros((64, 64, 4), np.uint8)
            pixels[:32, :, 3] = 255
            Image.fromarray(pixels).save(self.root / "tattoo" / name)
            extra = {"sheet" if action == "sheet" else "picture": {"file": f"tattoo/{name}"}}
        state = {"on": self.on, "kind": self.kind, "designs": self.designs, "base_sheet": self.base,
                 "tattoos": [{"tattoo_id": 7, "width_cm": 12.0}], "keep_colours": False}
        return {"ok": True, "state": {**state, **extra}}


@pytest.fixture
def editor(tmp_path, monkeypatch):
    from cdmw.mcp import editor_control, mesh_tools
    from PySide6.QtWidgets import QApplication

    editor = _Editor(tmp_path / "session")
    editor.app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(editor_control, "editor_control",
                        lambda call, control, arguments, **more: editor.answer(call, arguments, **more))
    monkeypatch.setattr(mesh_tools, "ready_document", lambda context, **kw: SimpleNamespace(
        standalone_rust_authoring_session=SimpleNamespace(root=editor.root)))
    return editor


def _run(name, arguments):
    tool = {tool.name: tool for tool in mesh_tattoo_design_tools()}[f"mesh.tattoo_{name}"]
    return tool.handler(SimpleNamespace(
        context=SimpleNamespace(ui_call=lambda function: function()), cancel_event=threading.Event(),
        check_cancelled=lambda: None, arguments=validate_arguments(arguments, tool.input_schema)))


def _png(pixels, kind="PNG") -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, kind)
    return buffer.getvalue()


def _drawing() -> np.ndarray:
    """A black bar on white paper."""

    pixels = np.full((120, 200, 3), 255, np.uint8)
    pixels[50:70, 40:160] = 0
    return pixels


def _shown(result: ImageResult) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(result.data)).convert("L")).astype(int)


# ----- draw -------------------------------------------------------------------------------------------
def test_a_drawing_becomes_a_design_and_its_picture_comes_back(editor):
    made = _run("draw", {"svg": '<rect x="100" y="200" width="300" height="100"/>', "name": "Bar",
                         "strokes": [{"points": [[250, 250], [260, 250]], "width": 30, "colour": "#ffffff"}]})
    assert editor.sent == [{"action": "add_design", "name": "Bar", "white_is_clear": False}]
    path, data = editor.given[0]
    ink = np.asarray(Image.open(io.BytesIO(data)))[..., 3]
    assert ink.shape == (104, 304)  # cut to the ink, with a rim of 2 pixels
    assert ink[20, 50] == 255 and ink[52, 157] == 0  # the white stroke shows the skin
    assert not path.exists() and not path.parent.exists()
    assert isinstance(made, ImageResult) and made.facts["design_id"] == 1 and made.facts["name"] == "Bar"
    assert made.facts["replaced"] is False and made.facts["notes"] == []
    picture = _shown(made)
    assert picture[20, 50] < 60 and picture[52, 157] > 150


def test_a_design_is_drawn_again_in_place_and_keeps_its_name(editor):
    _run("draw", {"svg": '<rect width="400" height="400"/>', "name": "Bar"})
    again = _run("draw", {"svg": '<rect width="200" height="400"/>', "design_id": 1, "trim": False})
    assert editor.sent[-1] == {"action": "update_design", "design_id": 1, "white_is_clear": False}
    assert again.facts["replaced"] is True and again.facts["name"] == "Bar" and again.facts["width_px"] == 1024


def test_a_drawing_that_would_leave_nothing_is_refused_and_a_refusal_is_passed_on(editor):
    with pytest.raises(ToolError, match="no ink"):
        _run("draw", {"svg": '<rect width="9" height="9" fill="#fff"/>'})
    with pytest.raises(ToolError, match="svg, strokes or both"):
        _run("draw", {})
    with pytest.raises(ToolError, match="unknown field 'pressure'"):
        _run("draw", {"strokes": [{"points": [[0, 0], [9, 9]], "pressure": 1}]})
    assert not editor.sent
    editor.refuse = "There is no design 4."
    with pytest.raises(ToolError, match="There is no design 4"):
        _run("draw", {"svg": '<rect width="9" height="9"/>', "design_id": 4})


def test_a_missing_font_brings_the_list_of_those_there_are(editor):
    facts = _run("draw", {"svg": '<text y="90" font-size="80" font-family="No Such Font 123">Ink</text>'
                                 '<rect width="50" height="9"/>'}).facts
    assert "No Such Font 123" in facts["notes"][0] and isinstance(facts["installed_fonts"], list)


# ----- import ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["path", "data", "data_url"])
def test_a_drawing_on_paper_is_imported_from_a_file_or_from_the_message(editor, tmp_path, how):
    data = _png(_drawing(), "JPEG")
    (tmp_path / "scan.JPG").write_bytes(data)
    text = base64.b64encode(data).decode("ascii")
    source = {"path": {"path": str(tmp_path / "scan.JPG")}, "data": {"data": text},
              "data_url": {"data": f"data:image/jpeg;base64,{text}"}}[how]
    made = _run("import", source)
    ink = np.asarray(Image.open(io.BytesIO(editor.given[0][1])))[..., 3]
    assert ink.shape == (24, 124) and ink[12, 60] > 250 and ink[0, 0] < 10
    assert editor.sent[0]["name"] == ("scan.JPG" if how == "path" else "Picture")
    assert made.facts["as"] == "design" and made.facts["background"] == "light"
    assert made.facts["source_px"] == [200, 120]


def test_one_part_of_a_picture_can_be_taken(editor):
    pixels = _drawing()
    pixels[90:110, 20:60] = 0
    _run("import", {"data": base64.b64encode(_png(pixels)).decode(), "crop": [0, 0.7, 1, 1], "name": "Small one"})
    assert Image.open(io.BytesIO(editor.given[0][1])).size == (44, 24) and editor.sent[0]["name"] == "Small one"


@pytest.mark.parametrize(("arguments", "reason"), [
    ({}, "exactly one of path, data or game_tattoo"),
    ({"data": "A" * 40, "game_tattoo": "Tattoo 0049"}, "exactly one of"),
    ({"data": "this is not base64!"}, "base64"),
    ({"data": base64.b64encode(b"this is not a picture").decode()}, "not a picture"),
    ({"path": "rose.png"}, "full path"),
    ({"data": "A" * 40, "file": "a.dds"}, "inside the mod")])
def test_an_import_that_cannot_work_is_refused(editor, arguments, reason):
    with pytest.raises(ToolError, match=reason):
        _run("import", arguments)
    assert not editor.sent


def test_other_files_say_what_to_do_with_them(editor, tmp_path):
    for name, reason in (("mine.cdmwtattoo", "open_project"), ("rose.heic", "does not read .heic")):
        (tmp_path / name).write_bytes(b"x")
        with pytest.raises(ToolError, match=reason):
            _run("import", {"path": str(tmp_path / name)})


def _finished(side=512) -> bytes:
    pixels = np.full((side, side, 4), 130, np.uint8)
    pixels[..., 3] = 0
    pixels[40:90, 60:200, 3] = 255
    return _png(pixels)


def test_a_finished_tattoo_from_a_mod_goes_under_everything_placed(editor, tmp_path):
    packed = tmp_path / "mod.zip"
    names = ["a/cd_phm_00_nude_tattoo_0049.png", "a/cd_phm_00_head_tattoo_0003.png"]
    with zipfile.ZipFile(packed, "w") as archive:
        for name in names:
            archive.writestr(name, _finished())
    asked = _run("import", {"path": str(packed)})
    assert asked["imported"] is False and sorted(asked["tattoo_textures"]) == sorted(names) and not editor.sent
    made = _run("import", {"path": str(packed), "file": names[0]})
    assert editor.sent == [{"action": "base_sheet"}] and editor.given[0][1] == _finished()
    assert made.facts["as"] == "sheet" and made.facts["base_sheet"] == "cd_phm_00_nude_tattoo_0049.png"
    assert not made.facts["notes"]
    face = _run("import", {"path": str(packed), "file": names[1]})
    assert "not a body tattoo" in face.facts["notes"][0]
    motif = _run("import", {"path": str(packed), "file": names[0], "as": "design", "crop": [0, 0, 0.5, 0.5]})
    assert motif.facts["as"] == "design" and motif.facts["width_px"] == 144
    with pytest.raises(ToolError, match="as: design"):
        _run("import", {"path": str(packed), "file": names[0], "as": "sheet", "design_id": 1})
    with pytest.raises(ToolError, match="no tattoo texture"):
        _run("import", {"path": str(packed), "file": "../a_tattoo.png"})


def test_a_game_tattoo_is_brought_in_by_its_label_or_path(editor, monkeypatch):
    from cdmw.mcp import mesh_tattoo_design_tools as tools
    from cdmw.services import archive_read_service

    target = SimpleNamespace(path=SHEET, label="Tattoo 0049")
    monkeypatch.setattr(tools, "_shown_mesh_path", lambda call: "body.pac")
    monkeypatch.setattr(tools, "_targets_for", lambda call, kind, path: ("men", [target]))
    monkeypatch.setattr(tools, "_entry", lambda call, path: path if path == SHEET else None)
    monkeypatch.setattr(archive_read_service, "read_archive_entry_data", lambda entry: (_finished(), "raw"))
    for wanted in ("tattoo 0049", SHEET.upper()):
        assert _run("import", {"game_tattoo": wanted}).facts["as"] == "sheet"
        assert editor.base == "cd_phm_00_nude_tattoo_0049.dds"
    with pytest.raises(ToolError, match="no tattoo Tattoo 9999"):
        _run("import", {"game_tattoo": "Tattoo 9999"})


# ----- places and pictures ------------------------------------------------------------------------------------
def test_the_named_places_come_with_their_skin(editor):
    assert _run("spots", {}) == {"kind": "body", "spots": [
        {"spot": "nape", "point": [0, 1.5, 0.1], "normal": [0, 0, 1]}]}


def test_looking_turns_the_view_there_and_returns_its_picture(editor, monkeypatch):
    from cdmw.mcp import view_tools

    monkeypatch.setattr(view_tools, "_capture_mesh_editor", lambda call, side: ImageResult(
        b"view", {"view": "mesh_editor", "document": "Body", "width": side}))
    seen = _run("view", {"tattoo_id": 7, "around_degrees": 40, "max_side": 512})
    assert editor.sent == [{"action": "look", "tattoo_id": 7, "around_degrees": 40}] and seen.data == b"view"
    assert seen.facts["tattoo"] == {"tattoo_id": 7, "width_cm": 12.0} and seen.facts["width"] == 512
    assert _run("view", {"whole": "back"}).facts["shows"] == "whole"
    for picture in (_run("view", {"sheet": True}), _run("view", {"design_id": 1})):
        ink = _shown(picture)
        assert ink.shape == (64, 64) and ink[10, 10] < 60 and ink[50, 10] > 150
    editor.on = False
    editor.sent.clear()
    with pytest.raises(ToolError, match="mesh_tattoo start"):
        _run("view", {"sheet": True})
    assert editor.sent == [{"action": "state"}], "looking turns nothing on"


def test_a_picture_waits_for_the_skins_textures_or_says_that_it_shows_no_ink(editor, monkeypatch):
    from cdmw.mcp import mesh_tattoo_design_tools as tools
    from cdmw.mcp import view_tools

    monkeypatch.setattr(view_tools, "_capture_mesh_editor", lambda call, side: ImageResult(b"view", {}))
    monkeypatch.setattr(tools.time, "sleep", lambda seconds: None)
    editor.modes = ["faces", "faces", "textured"]
    assert "note" not in _run("view", {"spot": "nape"}).facts and len(editor.sent) == 3
    monkeypatch.setattr(tools, "_TEXTURES_S", 0.0)
    editor.modes = ["faces"]
    assert "shows no ink" in _run("view", {"spot": "nape"}).facts["note"]


@pytest.mark.parametrize(("arguments", "reason"), [
    ({}, "exactly one of"), ({"sheet": False}, "exactly one of"), ({"spot": "nape", "whole": "back"}, "exactly one of"),
    ({"sheet": True, "size_cm": 20}, "view of the body"), ({"spot": "tail"}, "spot must be one of")])
def test_a_view_of_nothing_or_of_two_things_is_refused(editor, arguments, reason):
    with pytest.raises(ToolError, match=reason):
        _run("view", arguments)
    assert not editor.sent


# ----- the editor's side of it ------------------------------------------------------------------------------------
def test_the_places_and_actions_are_those_the_editor_knows():
    spots = (RUST / "spots.rs").read_text(encoding="utf-8")
    for constant, names in (("BODY_SPOTS", tattoo_tools.BODY_SPOTS), ("FACE_SPOTS", tattoo_tools.FACE_SPOTS)):
        table = spots[spots.index(f"const {constant}"):]
        assert tuple(re.findall(r'\("(\w+)", \[', table[:table.index("];")])) == names
    host = (RUST / "host.rs").read_text(encoding="utf-8")
    actions = set(re.findall(r'"(\w+)"', host[host.index("const ACTIONS"):host.index("];")]))
    asked = {"spots", "look", "design_picture", "sheet"}  # by the tools of their own
    assert actions == {*tattoo_tools.ACTION_ARGUMENTS} | asked


def test_the_tools_say_they_are_experimental_and_looking_changes_nothing():
    tools = {tool.name: tool for tool in mesh_tattoo_design_tools()}
    assert all("experimental" in tool.description for tool in tools.values())
    assert {name: tool.effect for name, tool in tools.items()} == {
        "mesh.tattoo_draw": "edit", "mesh.tattoo_import": "edit", "mesh.tattoo_spots": "read",
        "mesh.tattoo_view": "read"}
    assert json.dumps([tool.input_schema for tool in tools.values()])
