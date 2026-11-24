"""Preview in Live Edit: off-thread staging, cancellation before sending, shutdown, buttons and studio providers."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_service as S
from cdmw.ui.live_link import hub as hub_module
from cdmw.ui.live_link.hub import live_link_hub
from tests.test_live_link_service import TOKEN, install_live_edit, publish, status_doc
from tests.test_live_link_ui import wait_until


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def fresh_hub(app):
    hub_module._reset_for_tests()
    yield
    hub_module._reset_for_tests()
    app.processEvents()


class FakeLiveEdit(threading.Thread):
    """Answers every inbox command ok (or as told), the way Live Edit's dispatcher writes answers."""

    def __init__(self, mailbox: Path, code: str = "ok") -> None:
        super().__init__(daemon=True)
        self.mailbox, self.code, self.seen, self.stop = mailbox, code, [], threading.Event()

    def run(self) -> None:
        inbox, responses = self.mailbox / "inbox", self.mailbox / "responses"
        responses.mkdir(parents=True, exist_ok=True)
        while not self.stop.is_set():
            for path in sorted(inbox.glob("*.json")) if inbox.is_dir() else ():
                command = P.loads_strict(path.read_bytes(), limit=P.MAX_BYTES["command"])
                path.unlink()
                self.seen.append(command)
                answer = {"format": P.FORMAT, "kind": "response", "id": command["id"], "token": TOKEN, "tick": 1,
                          "accepted": self.code == "ok", "code": self.code, "reason": f"{command['op']} done",
                          "automatic_replay": False}
                (responses / f"{command['id']}.json").write_bytes(P.dumps(answer))
            time.sleep(0.02)


class Shell(QWidget):
    def __init__(self, game: Path) -> None:
        super().__init__()
        self.messages = []
        self.archive = type("Archive", (), {})()
        from PySide6.QtWidgets import QLineEdit

        self.archive.archive_package_root_edit = QLineEdit(str(game))

    def set_status_message(self, message, *, error=False, source=""):
        self.messages.append((message, error))


@pytest.fixture
def connected(app, tmp_path, monkeypatch, request):
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    install_live_edit(game)
    # A short folder, as a real %LOCALAPPDATA% is: pytest's own temporary paths are too deep for the
    # game's 150-character rule, which the staging step enforces.
    import shutil
    import tempfile

    local = Path(tempfile.mkdtemp(prefix="ll"))
    request.addfinalizer(lambda: shutil.rmtree(local, ignore_errors=True))
    mailbox = local / "CrimsonLiveEdit" / "live-link"
    mailbox.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    publish(mailbox, status_doc(ops=list(P.OPS)))
    snapshot = S.probe(S.LiveLinkRequest(game_root=str(game)))
    assert snapshot.connected
    from cdmw.ui.live_link.controller import LiveLinkController
    from cdmw.workers.live_link_worker import LiveLinkPoller
    from PySide6.QtCore import QThreadPool

    shell = Shell(game)
    controller = LiveLinkController(shell, poller=LiveLinkPoller(pool=QThreadPool()))
    live_link_hub().publish(snapshot)
    fake = FakeLiveEdit(mailbox)
    fake.start()
    yield shell, controller, mailbox, fake
    fake.stop.set()
    controller.request_shutdown()
    wait_until(app, lambda: not controller.previews.busy, timeout=5)
    shell.close()


def test_a_preview_is_staged_off_the_ui_thread_and_its_answer_reported(app, connected) -> None:
    shell, controller, mailbox, fake = connected
    threads = []

    def prepare(work, stop):
        threads.append(threading.current_thread() is threading.main_thread())
        return [("character/model/weapon/sword_0039.pac_xml", b"<x/>")]

    outcomes = []
    controller.previews.finished.connect(outcomes.append)
    controller.previews.send(S.PreviewSpec("import", {}, label="painted material", stage="mod", prepare=prepare))
    assert wait_until(app, lambda: outcomes)
    assert threads == [False] and outcomes[0].accepted
    assert fake.seen[0]["args"]["kind"] == "mod" and fake.seen[0]["args"]["path"].endswith("manifest.json")
    assert "Crimson Live Edit: import done" in shell.messages[-1][0]


def test_a_newer_preview_cancels_one_still_staging_and_nothing_is_sent_for_it(app, connected) -> None:
    shell, controller, mailbox, fake = connected
    release = threading.Event()

    def slow(work, stop):
        while not stop.is_set() and not release.is_set():
            time.sleep(0.01)
        return [("model.glb", b"glTF")]

    outcomes = []
    controller.previews.finished.connect(outcomes.append)
    controller.previews.send(S.PreviewSpec("import", {}, stage="model", prepare=slow))
    controller.previews.clear()
    assert wait_until(app, lambda: outcomes and outcomes[-1].accepted, timeout=5)
    assert [command["op"] for command in fake.seen] == ["clear"]  # The cancelled import was never sent.
    staging = mailbox / "staging"
    assert not staging.exists() or not any(path.name.startswith(".") for path in staging.iterdir())  # No half-staged folder.


def test_shutdown_returns_at_once_and_drops_a_late_answer(app, connected) -> None:
    shell, controller, mailbox, fake = connected
    fake.stop.set()  # Nobody answers now.
    outcomes = []
    controller.previews.finished.connect(outcomes.append)
    controller.previews.send(S.PreviewSpec("clear"))
    assert wait_until(app, lambda: list((mailbox / "inbox").glob("*.json")))
    workers = list(controller.iter_shutdown_workers())
    assert any(name == "game tables live link preview" for name, _thread, _worker in workers)
    started = time.monotonic()
    controller.request_shutdown()
    assert time.monotonic() - started < 0.5
    assert wait_until(app, lambda: not controller.previews.busy, timeout=5)
    assert outcomes == []


def test_the_button_is_hidden_offline_and_refuses_an_edit_it_cannot_describe(app, connected) -> None:
    from cdmw.ui.live_link.preview import PreviewInLiveEditButton

    shell, controller, mailbox, fake = connected
    button = PreviewInLiveEditButton(lambda: "Open a texture in the Texture Editor first.", op="import", parent=shell)
    shell.show()
    assert not button.isHidden()
    assert button.send_from(button._provider) == 0 and shell.messages[-1] == ("Open a texture in the Texture Editor first.", True)
    assert fake.seen == []
    live_link_hub().publish(S.LiveLinkSnapshot("waiting", "Game closed."))
    assert button.isHidden()


def test_studio_providers_capture_on_the_ui_thread_and_prepare_later(app, tmp_path, monkeypatch) -> None:
    from cdmw.ui.live_link import studio_previews as SP

    # Mesh Editor: no painted material, then a plan the shared encoder turns into files.
    class MeshTab:
        _baked_pbr_overrides = {}

        def _live_texture_draft_root(self):
            return None

    assert "Paint a material" in SP.mesh_painted_material_spec(MeshTab())
    entry = type("Entry", (), {"path": "character/model/weapon/sword_0039.pac_xml"})()
    plan = type("Plan", (), {"outputs": ("x",), "blocked": ()})()
    MeshTab._baked_pbr_overrides = {0: object()}
    MeshTab._baked_pbr_plan = lambda self: plan
    import cdmw.services.mesh_pbr_paint_output as output

    patches = (type("Patch", (), {"entry": entry, "payload_data": b"<xml/>"})(),)
    additions = (type("Add", (), {"path": "character/texture/custom/p0_b.dds", "payload_data": b"DDS "})(),)
    monkeypatch.setattr(output, "encode_baked_pbr_material_outputs", lambda plan_, work, stop_event=None: (patches, additions))
    spec = SP.mesh_painted_material_spec(MeshTab())
    assert spec.op == "import" and spec.stage == "mod"
    assert spec.prepare(tmp_path, None) == [("character/model/weapon/sword_0039.pac_xml", b"<xml/>"),
                                            ("character/texture/custom/p0_b.dds", b"DDS ")]
    assert spec.source_hash == ""  # Nothing focused in Live Edit: no fence to name.
    # Focused in Live Edit: the preview carries that item's fence, and another model is refused.
    focused = dict(status_doc()["focused"])
    live_link_hub().publish(S.LiveLinkSnapshot("ready", "", status=status_doc()))
    MeshTab._current_target_entry = lambda self: type("Entry", (), {"path": focused["archive_path"].upper()})()
    assert SP.mesh_painted_material_spec(MeshTab()).source_hash == focused["source_hash"]
    MeshTab._current_target_entry = lambda self: type("Entry", (), {"path": "character/model/armor/helm.pac"})()
    assert "Focus the same item" in SP.mesh_painted_material_spec(MeshTab())
    del MeshTab._current_target_entry
    plan.blocked = ("no wrapper",)
    assert "no wrapper" in SP.mesh_painted_material_spec(MeshTab())

    # Create New Item: the imported model, GLB or ZIP only.
    controller = type("Controller", (), {"last_model_import_path": None})()
    tab = type("Tab", (), {"workflow": type("Workflow", (), {"controller": controller})()})()
    assert "Import a model" in SP.new_item_model_spec(tab)
    model = tmp_path / "sword.glb"
    model.write_bytes(b"glTF")
    controller.last_model_import_path = model
    spec = SP.new_item_model_spec(tab)
    assert spec.stage == "model" and spec.prepare(tmp_path, None) == [("sword.glb", model)]
    assert spec.source_hash == status_doc()["focused"]["source_hash"]
    controller.last_model_import_path = tmp_path / "sword.gltf"
    assert "GLB" in SP.new_item_model_spec(tab)

    # Placement & Animations: draw and stow the current weapon.
    assert SP.draw_spec().args == {"weapon": "current"} and SP.stow_spec().op == "stow"


def test_stage_payload_publishes_a_whole_mod_and_refuses_links(request) -> None:
    import _winapi
    import shutil
    import tempfile

    tmp_path = Path(tempfile.mkdtemp(prefix="ll"))  # Short, as a real %LOCALAPPDATA% is (150-character rule).
    request.addfinalizer(lambda: shutil.rmtree(tmp_path, ignore_errors=True))
    root = tmp_path / "ll"
    root.mkdir()
    spec = S.PreviewSpec("import", {}, label="t", stage="mod",
                         prepare=lambda work, stop: [("character/a.pac_xml", b"x"), ("character/b.dds", b"y")])
    path = Path(S.stage_payload(root, spec))
    assert path.name == "manifest.json" and (path.parent / "files" / "character" / "b.dds").read_bytes() == b"y"
    assert not [p for p in (root / "staging").iterdir() if p.name.startswith(".")]
    with pytest.raises(ValueError):
        S.stage_payload(root, S.PreviewSpec("import", {}, stage="mod", prepare=lambda w, s: [("../escape.dds", b"x")]))
    other = tmp_path / "other"
    other.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    _winapi.CreateJunction(str(other), str(linked / "staging"))
    with pytest.raises(PermissionError):
        S.stage_payload(linked, spec)
    assert not list(other.iterdir())
    os.rmdir(linked / "staging")


def test_blender_bridge_detects_live_link_and_previews_through_the_shared_lane(app, connected, monkeypatch) -> None:
    from cdmw.services import live_link as registry
    from cdmw.services.blender_bridge import live_link as bridge
    from cdmw.ui.live_link import studio_previews

    shell, controller, mailbox, fake = connected
    assert registry.preview_service() is controller.preview_provider
    assert bridge.live_link_available() is True
    # Detection reads only the published snapshot, so the bridge's review worker may ask too.
    answers = []
    worker = threading.Thread(target=lambda: answers.append(bridge.live_link_available()))
    worker.start()
    worker.join()
    assert answers == [True]

    tab = object()
    seen_tabs = []

    def geometry(chosen):
        seen_tabs.append(chosen)
        return S.PreviewSpec("import", {}, label="geometry sword_0039.pac", stage="mod",
                             prepare=lambda work, stop: [("character/model/weapon/sword_0039.pac", b"PAC")])

    monkeypatch.setattr(studio_previews, "mesh_geometry_spec", geometry)
    outcomes = []
    controller.previews.finished.connect(outcomes.append)
    assert bridge.preview_in_live_edit(tab) == ""
    assert seen_tabs == [tab]
    assert wait_until(app, lambda: outcomes)
    assert outcomes[0].accepted and fake.seen[-1]["args"]["path"].endswith("manifest.json")

    monkeypatch.setattr(studio_previews, "mesh_geometry_spec", lambda chosen: "Open a game model in the Mesh Editor first.")
    assert bridge.preview_in_live_edit(tab) == "Live Link could not preview it: Open a game model in the Mesh Editor first."

    live_link_hub().publish(S.LiveLinkSnapshot("not_running", "Crimson Live Edit is not running."))
    assert bridge.live_link_available() is False
    controller.request_shutdown()
    assert registry.preview_service() is None and bridge.live_link_available() is False
