"""Promote Live Edits to a CDMW Draft / Mod, and the live_link_* AI tools."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from cdmw.domain.live_link import promotion as R
from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_promotion as LP
from cdmw.services import live_link_service as S
from cdmw.ui.live_link import hub as hub_module
from cdmw.ui.live_link.hub import live_link_hub
from tests.test_live_link_service import TOKEN, install_live_edit, publish, status_doc
from tests.test_live_link_ui import wait_until

ITEM = {"slot": "MainHand", "item_key": "240026", "name": "Sword", "archive_path": "character/model/weapon/sword_0039.pac",
        "source_hash": "0123456789abcdef"}
TWEAKS = {
    "placement": {"profile": 1, "position": [0.0, 0.1, 0.0], "degrees": [0.0, 90.0, 0.0], "scale": 1.25, "editing": False},
    "material": {"enabled": True, "smoothness": 0.4, "metallic": 0.9, "emissive_enabled": True, "emissive_multiplier": 2.0,
                 "emissive_color_override": False, "emissive_tint": [1.0, 0.5, 0.0]},
    "transparency": {"modes": [0, 3, 0, 0, 0, 0, 0, 0, 7]},
    "carry": {"draw_destination": 2, "stow_destination": 4},
    "effect": {"enabled": True, "id": "ab" * 16, "reference": "fx_fire", "position": [0, 0, 0], "degrees": [0, 0, 0], "scale": 1},
    "speed": {"path": "actionchart/player/run.paac", "rate_factor": 1.5},
    "future_kind": {"x": 1},
}


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def fresh_hub(app):
    hub_module._reset_for_tests()
    yield
    hub_module._reset_for_tests()
    app.processEvents()


def record() -> R.PromotionRecord:
    return R.from_live(ITEM, TWEAKS, build={"exe": "1.0.0.3663", "exe_size": 6, "paver": "0a0b", "mod_version": "7.300"},
                       captured_unix_ms=1700000000000, source="handoff")


def test_live_edits_round_trip_through_the_stored_record() -> None:
    first = record()
    assert set(first.sections) == set(R.SECTIONS)  # A kind CDMW does not know is dropped, not kept.
    assert "editing" in first.sections["placement"]
    again = R.parse_document(first.dumps())
    assert again == first and again.dumps() == first.dumps()
    assert "Transparency: part 2 mode 3, part 9 mode 7" in first.summary_lines()
    with pytest.raises(R.PromotionError):
        R.parse_document(first.dumps().replace('"scale": 1.25', '"scale": NaN'))
    with pytest.raises(R.PromotionError):
        R.parse_document(json.dumps({**first.to_document(), "script": "x"}))
    with pytest.raises(R.PromotionError):
        R.from_live(ITEM, {"placement": {"scale": -1}})
    with pytest.raises(R.PromotionError):
        R.from_live(dict(ITEM, archive_path="../bin64/x.pac"), TWEAKS)
    with pytest.raises(R.PromotionError):
        R.from_live(ITEM, {})


def test_the_record_maps_back_to_valid_live_link_previews() -> None:
    commands, kept_only = R.preview_commands(record())
    ops = [op for op, _args in commands]
    assert ops == ["placement", "material", "material", "material"]
    assert commands[2][1] == {"part": 1, "transparency": 3} and commands[3][1] == {"part": 8, "transparency": 7}
    assert len(kept_only) == 3  # carry, effect, speed: Live Edit does not report what re-sending them needs.
    for op, args in commands:
        command = {"format": P.FORMAT, "kind": "command", "id": "1" * 32, "token": TOKEN, "session_epoch": "1",
                   "op": op, "deadline_tick": 10, "source_hash": "", "build": {"paver": "", "exe_size": 0}, "args": args}
        assert P.check("command", command).ok, (op, args)


def test_promotion_lands_with_the_items_mesh_editor_draft_or_beside_the_drafts(tmp_path) -> None:
    from cdmw.services.mesh_saved_work_service import WORKSPACE_MANIFEST_NAME

    drafts = tmp_path / "drafts"
    result = LP.promote_to_draft(record(), drafts)
    assert result.path.parent.parent == (drafts / LP.PROMOTIONS_DIRNAME).resolve() and not result.listed
    assert LP.read_promotion(result.path) == record()
    draft = drafts / "sword-0039-20261124-000000-abcdef"
    draft.mkdir()
    (draft / WORKSPACE_MANIFEST_NAME).write_text(json.dumps({
        "format": "cdmw_modify_original_workspace_v1", "source_archive_path": ITEM["archive_path"], "updated_at": 5}),
        encoding="utf-8")
    result = LP.promote_to_draft(record(), drafts)
    assert result.path == (draft / LP.RECORD_NAME).resolve() and result.listed
    assert "Mesh Editor draft" in result.message


def _short_mailbox(request) -> Path:
    local = Path(tempfile.mkdtemp(prefix="ll"))
    request.addfinalizer(lambda: shutil.rmtree(local, ignore_errors=True))
    root = local / "CrimsonLiveEdit" / "live-link"
    root.mkdir(parents=True)
    return root


def test_a_staged_preview_mod_becomes_a_listed_cdmw_mod(tmp_path, request) -> None:
    from cdmw.services.mesh_saved_work_service import list_saved_work

    root = _short_mailbox(request)
    staged = S.stage_payload(root, S.PreviewSpec("import", {}, label="painted", stage="mod", prepare=lambda w, s: [
        ("character/modelproperty/weapon/sword_0039.pac_xml", b"<xml/>"), ("character/texture/custom/p0_b.dds", b"DDS ")]))
    drafts = tmp_path / "drafts"
    result = LP.promote_preview_to_mod(staged, output_root=tmp_path / "mods", draft_root=drafts, title="Live preview painted")
    assert (result.path / "files" / "character" / "texture" / "custom" / "p0_b.dds").read_bytes() == b"DDS "
    assert json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))["files_dir"] == "files"
    assert result.listed and any(row.mod_root == (result.path / "files").resolve() or
                                 str(row.mod_root) == str(result.path / "files") for row in list_saved_work(drafts))
    textures = S.stage_payload(root, S.PreviewSpec("import", {}, stage="mod", prepare=lambda w, s: [
        ("character/texture/a.dds", b"DDS ")]))
    only = LP.promote_preview_to_mod(textures, output_root=tmp_path / "mods", draft_root=drafts, title="Textures")
    assert not only.listed and "textures only" in only.message
    model = S.stage_payload(root, S.PreviewSpec("import", {}, stage="model", prepare=lambda w, s: [("m.glb", b"glTF")]))
    with pytest.raises(ValueError, match="model file"):
        LP.promote_preview_to_mod(model, output_root=tmp_path / "mods", draft_root=drafts, title="Model")


class _Shell:
    def __init__(self, drafts: Path) -> None:
        self.messages, self.drafts = [], drafts
        self.new_item = type("NewItem", (), {"prefilled": [], "prefill_template": lambda self, key: self.prefilled.append(key)})()

        class Lazy:
            def __init__(self, widget):
                self.widget = widget

            def when_created(self, callback):
                callback(self.widget)

        self.new_item_studio_tab = Lazy(self.new_item)
        # Create New Item as the appliers reach it: its controller, whose template read is asynchronous.
        from tests.test_live_link_studio_apply import NewItemController

        self.new_item.controller = NewItemController(None)
        self._tool_widgets_by_key = {"new_item_studio": self.new_item}

    def _mesh_saved_work_root(self):
        return self.drafts

    def _activate_tool_key(self, key):
        pass

    def set_status_message(self, message, *, error=False, source=""):
        self.messages.append((message, error))


def test_promote_from_the_shell_to_a_draft_new_item_and_mod(app, tmp_path, request, monkeypatch) -> None:
    from PySide6.QtCore import QObject

    from cdmw.ui.live_link.controller import LiveLinkController
    from cdmw.workers.live_link_worker import LiveLinkPoller

    shell = _Shell(tmp_path / "drafts")
    owner = QObject()
    controller = LiveLinkController.__new__(LiveLinkController)
    QObject.__init__(controller, owner)
    controller.window, controller.hub = shell, live_link_hub()
    controller.hub.controller = controller
    controller.last_handoff = None
    controller.previews = type("Previews", (), {"last_staged_mod": None})()
    assert "no focused item" in controller.promotion_record()
    controller.last_handoff = {"item": ITEM, "tweaks": TWEAKS, "written_unix_ms": 1}
    pool = QThreadPool()
    done = []
    assert controller.promote("draft", pool=pool, on_done=lambda message, error: done.append((message, error))) == "started"
    assert wait_until(app, lambda: done)
    assert not done[0][1] and list((tmp_path / "drafts" / LP.PROMOTIONS_DIRNAME).rglob(LP.RECORD_NAME))
    controller.promote("new_item")
    assert shell.new_item.prefilled == [240026]
    assert controller.promote("mod") == "nothing staged" and shell.messages[-1][1] is True
    root = _short_mailbox(request)
    staged = S.stage_payload(root, S.PreviewSpec("import", {}, stage="mod", prepare=lambda w, s: [
        ("character/modelproperty/weapon/sword_0039.pac_xml", b"<xml/>")]))
    controller.previews.last_staged_mod = (staged, "painted material")
    monkeypatch.setattr(LP, "promoted_mods_root", lambda: tmp_path / "mods")
    done.clear()
    controller.promote("mod", pool=pool, on_done=lambda message, error: done.append((message, error)))
    assert wait_until(app, lambda: done) and not done[0][1] and "Drafts & Mods" in done[0][0]


# --- live_link_* AI tools ---------------------------------------------------------------------

class _Context:
    def __init__(self) -> None:
        self.calls = 0

    def ui_call(self, function, timeout=None):
        self.calls += 1
        return function()


class _Call:
    def __init__(self, arguments=None) -> None:
        self.arguments = dict(arguments or {})
        self.context = _Context()
        import threading

        self.cancel_event = threading.Event()


def test_the_ai_tools_are_read_only_or_ask_and_reach_only_live_link_ops(app, tmp_path, request, monkeypatch) -> None:
    from cdmw.mcp.catalogue import typed_tools
    from cdmw.mcp.errors import ToolError
    from cdmw.mcp.live_link_tools import _clear, _gear, _preview, _status
    from cdmw.mcp.names import EDIT, READ, RESERVED_PREFIXES
    from tests.test_live_link_preview_ui import FakeLiveEdit

    tools = {tool.name: tool for tool in typed_tools() if tool.name.startswith("live_link.")}
    assert {name: tool.effect for name, tool in tools.items()} == {
        "live_link.status": READ, "live_link.gear": READ, "live_link.preview": EDIT, "live_link.clear": EDIT}
    assert "live_link." in RESERVED_PREFIXES
    assert tools["live_link.preview"].input_schema["properties"]["op"]["enum"] == list(P.OPS)

    report = _status(_Call())
    assert report["state"] == "no_game_folder" and not report["connected"]
    with pytest.raises(ToolError):
        _clear(_Call())  # No controller, nothing connected: nothing is sent.

    root = _short_mailbox(request)
    monkeypatch.setenv("LOCALAPPDATA", str(root.parent.parent))
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    install_live_edit(game)
    publish(root, status_doc(ops=list(P.OPS)))
    live_link_hub().publish(S.probe(S.LiveLinkRequest(game_root=str(game))))
    live_link_hub().controller = type("Controller", (), {"request": lambda self: S.LiveLinkRequest(game_root=str(game))})()
    gear = _gear(_Call())
    assert gear["connected"] and gear["items"][0]["focused"] and gear["items"][0]["archive_path"].endswith(".pac")
    fake = FakeLiveEdit(root)
    fake.start()
    try:
        result = _preview(_Call({"op": "placement", "args": {"profile": 1, "scale": 1.2}}))
        assert result["accepted"] and result["sent_once"] and fake.seen[-1]["op"] == "placement"
        assert _clear(_Call())["accepted"] and fake.seen[-1]["op"] == "clear"
        model = tmp_path / "m.glb"
        model.write_bytes(b"glTF")
        assert _preview(_Call({"op": "import", "model_path": str(model)}))["accepted"]
        assert fake.seen[-1]["args"]["kind"] == "model"
        count = len(fake.seen)
        for bad in ({"op": "teleport"}, {"op": "import"}, {"op": "import", "model_path": str(tmp_path / "m.gltf")},
                    {"op": "material", "args": []}):
            with pytest.raises(ToolError):
                _preview(_Call(bad))
        refused = _preview(_Call({"op": "test_field", "args": {"x": 1}}))
        assert not refused["accepted"] and refused["code"] == "unknown_field"
        assert len(fake.seen) == count  # Nothing invalid reached Live Edit.
    finally:
        fake.stop.set()
