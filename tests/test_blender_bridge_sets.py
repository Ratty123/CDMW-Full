"""T1, Slice 2: worn sets, the Archive Refit stop, test poses, the hub and the New Item handoff.

Real Mesh Editor authoring sessions on owned PACs and a fake Blender peer.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from cdmw.services.blender_bridge.controller import BlenderBridgeController
from tests.blender_bridge_helpers import FakeBlender, move_glb_vertex
from tests.test_blender_bridge_link import fake_blender_exe, run


@pytest.fixture
def worn_set(tmp_path):
    """A two-piece item set opened in one Mesh Editor session, with a connected fake Blender."""

    from cdmw.services.mesh_item_set_editing import compose_item_set
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _prepared_dds_entry
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, authority, initial = _open_exact_session(tmp_path / "initial")
    initial.cancel()
    first = authority.capture_export_snapshot(initial.authoritative_session_id)
    second_data = _pac_fixture(skinned=True)
    mesh = authority.load_mesh_bytes(second_data, "lower.pac", run_roundtrip=True)
    second_id = authority.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    second = authority.capture_export_snapshot(second_id)
    authority.close_edit_session(second_id, force_without_saving=True)
    entries = [_prepared_dds_entry(tmp_path, name, data)
               for name, data in ((first.mesh.path, source), ("lower.pac", second_data))]
    combined, context = compose_item_set([(entries[0], first, None, None), (entries[1], second, None, None)])
    key = authority.open_edit_session(combined, mode="edit", load_layer_project=False).session_id
    authority._session(key).archive_refit_context = context
    editor = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=authority, active_session_id=key),
                                            tmp_path / "set", process_generation=2)
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    editor.blender_bridge = controller
    run(editor, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    controller.poll()
    peer.receive()
    yield editor, controller, peer, context
    controller.close()
    if not editor.closed:
        editor.cancel()
    authority.close_edit_session(key, force_without_saving=True)
    authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)


def _working(editor):
    return editor.shadow_service.working_mesh(editor.shadow_session_id, clone=True)


def test_a_worn_set_package_names_each_piece(worn_set):
    editor, controller, peer, context = worn_set
    pieces = {row["piece"]: row for row in peer.package["pieces"]}
    assert set(pieces) == {"piece0", "piece1"}
    assert pieces["piece1"]["stem"] == "lower"
    assert {row["piece"] for row in peer.package["parts"]} == {"piece0", "piece1"}


@pytest.mark.parametrize("also_touch_piece0", [False, True])
def test_only_the_dirty_piece_comes_back(worn_set, also_touch_piece0):
    from cdmw.services.mesh_asset_context import item_set_bindings

    editor, controller, peer, context = worn_set
    before = _working(editor)
    rows = {row["piece"]: row for row in peer.package["parts"]}
    data = move_glb_vertex(peer.original_glb(), rows["piece1"]["mesh"], 1, (0.0, 0.0, 0.05))
    if also_touch_piece0:
        # A stray change on a piece Blender did not mark dirty is not applied.
        data = move_glb_vertex(data, rows["piece0"]["mesh"], 1, (0.0, 0.0, 0.05))
    peer.send_glb(data, dirty_pieces=["piece1"])
    controller.poll()
    review = run(editor, "blender_bridge_review")["result"]
    run(editor, "blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]})
    after = _working(editor)
    piece0, piece1 = rows["piece0"]["part_index"], rows["piece1"]["part_index"]
    assert after.submeshes[piece0].vertices == before.submeshes[piece0].vertices
    assert after.submeshes[piece1].vertices[1] != before.submeshes[piece1].vertices[1]
    assert after.submeshes[piece1].vertices[0] == before.submeshes[piece1].vertices[0]
    bindings = item_set_bindings(after, editor.shadow_service._session(editor.shadow_session_id).archive_refit_context)
    assert sorted(bindings.values()) == sorted(item_set_bindings(before, context).values())
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"
    run(editor, "undo")
    assert _working(editor).submeshes[piece1].vertices == before.submeshes[piece1].vertices


def test_an_archive_refit_keeps_the_documented_stop(worn_set):
    """T1-13..T1-16 fallback: an Archive Refit refuses Edit in Blender and Apply, untouched."""

    from dataclasses import replace

    editor, controller, peer, context = worn_set
    shadow = editor.shadow_service._session(editor.shadow_session_id)
    rows = {row["piece"]: row for row in peer.package["parts"]}
    peer.send_glb(move_glb_vertex(peer.original_glb(), rows["piece1"]["mesh"], 1, (0, 0, 0.05)),
                  dirty_pieces=["piece1"])
    controller.poll()
    review = run(editor, "blender_bridge_review")["result"]
    before = _working(editor)
    shadow.archive_refit_context = replace(context, workflow="refit")
    try:
        for command, arguments in (("blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]}),
                                   ("blender_bridge_edit", {"_blender": "blender.exe"})):
            with pytest.raises(Exception, match="Finish this refit first, then edit the result in Blender"):
                run(editor, command, arguments)
    finally:
        shadow.archive_refit_context = context
    assert _working(editor).submeshes[1].vertices == before.submeshes[1].vertices


# -- test poses ---------------------------------------------------------------------

def _clip_for(skeleton, bone_hash, rotation):
    from tools.paa_motion import parse_paa
    from tools.paa_motion import format as paa
    from tests.test_paa_motion_format import _clip_bytes, _track

    data = _clip_bytes([_track(bone_hash, rotation=[(0, rotation), (30, rotation)])], skeletal=1, roots=0,
                       flags=0, duration=1.0)
    return parse_paa(data, name="clip.paa")


def test_poses_are_sampled_from_clips_and_missing_ones_are_named():
    from cdmw.services.blender_bridge.poses import POSE_NAMES, find_pose_clips, invert_affine, sample_test_poses
    from tests.test_paa_motion_format import _two_bone_skeleton

    skeleton = _two_bone_skeleton()
    half = math.sqrt(0.5)
    clip = _clip_for(skeleton, 0x2222, (half, 0.0, 0.0, half))
    poses = sample_test_poses(skeleton, {"Idle": clip}).payload()
    assert poses["order"] == ["Rest", "Idle"]
    assert poses["poses"]["Rest"] == {}
    assert set(poses["poses"]["Idle"]) == {"Child"}
    assert set(poses["missing"]) == set(POSE_NAMES[2:])
    paths = ["character/motion/1_pc/1_phm/cd_phm_longsword_01_01_normal_stand_idle_000.paa",
             "character/motion/1_pc/1_phm/cd_phm_longsword_01_00_normal_move_walkfast_f_weapon_out_000.paa",
             "character/motion/1_pc/2_phw/cd_phw_attack_000.paa"]
    found = find_pose_clips(paths, prefix="character/motion/1_pc/1_phm/")
    assert found == {"Idle": paths[0], "Walk Stride": paths[1]}
    m = (2.0, 0, 0, 0, 0, 0, 1.0, 0, 0, -3.0, 0, 0, 1.0, 2.0, 3.0, 1.0)
    from tools.paa_motion.pose import matrix_multiply

    product = matrix_multiply(m, invert_affine(m))
    assert all(abs(a - b) < 1e-9 for a, b in zip(product, (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)))


def test_the_package_carries_the_poses_cdmw_found(tmp_path):
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session
    from cdmw.services.blender_bridge.poses import PoseSet

    source, service, session = _open_exact_session(tmp_path / "session", resolved_rig=True)
    try:
        controller = BlenderBridgeController(tmp_path / "ws", launch=lambda c: 1, alive=lambda pid: True)
        controller.pose_source = lambda skeleton: PoseSet(
            poses={"Rest": {}, "Idle": {skeleton.bones[1].name: [1.0] * 16}}, sources={"Idle": "x.paa"},
            missing={"Crouch": "No game clip for this pose was found."})
        session.blender_bridge = controller
        run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
        poses = controller.link.package["test_poses"]
        assert poses["order"] == ["Rest", "Idle"] and "Crouch" in poses["missing"]
    finally:
        session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


# -- the Blender-first hub ---------------------------------------------------------

def _body():
    from tests.test_blender_bridge_blender import _cloth_mesh

    _raw, mesh = _cloth_mesh()
    return mesh, mesh.interchange_skeleton


def test_the_hub_answers_rig_pulls_and_refuses_unknown_bodies(tmp_path):
    import json

    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, protocol, registry
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=lambda target: _body() if target == "Kliff 1_phm"
                           else "Not loaded.", alive=lambda pid: True)
    row = next(r for r in registry.read_registry(hub.link.bridge_root) if r["link_id"] == hub.link.link_id)
    assert row["kind"] == "hub" and "Damiane 2_phw" in row["targets"] and "open_asset" in row["targets"]
    peer = FakeBlender(hub.link.root, hub.link.link_id)
    peer.hello()
    hub.poll()
    peer.mailbox.send("rig_pull_request", {"target": "Kliff 1_phm"})
    assert [e["kind"] for e in hub.poll()] == ["rig_sent"]
    reply = peer.receive()[-1]
    assert reply["type"] == "package_ready" and reply["body"]["kind"] == "rig"
    reference = next(r for r in reply["body"]["files"] if r["role"] == "reference")
    document, _ = glb_verify.parse_glb(protocol.resolve_payload(hub.link.root, reference).read_bytes())
    # Nothing in the reference can be mistaken for a Part.
    assert not any("cdmw_part_index" in json.dumps(item.get("extras", {}))
                   for item in document.get("nodes", []) + document.get("meshes", []))
    assert peer.package["rig_bones"][:2] == ["Bone0", "Bone1"]
    peer.mailbox.send("rig_pull_request", {"target": "Damiane 2_phw"})
    assert hub.poll()[0] == {"kind": "rig_refused", "target": "Damiane 2_phw", "text": "Not loaded."}
    assert peer.receive()[-1]["body"]["error"] == "Not loaded."
    peer.mailbox.send("rig_pull_request", {"target": "../../etc"})
    assert hub.poll()[0]["kind"] == "rig_refused"
    hub.close()


def test_the_hub_takes_models_for_create_new_item_and_waits_for_the_next_blender(tmp_path):
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    clock = {"now": 1000.0}
    hub = BlenderBridgeHub(tmp_path / "ws", alive=lambda pid: False, clock=lambda: clock["now"])
    peer = FakeBlender(hub.link.root, hub.link.link_id)
    peer.hello(now=clock["now"])
    hub.poll()
    mesh, skeleton = _body()
    from pathlib import Path

    from cdmw.modding.mesh_glb_interchange import export_glb

    glb = Path(export_glb(mesh, str(tmp_path / "model"), "model", skeleton=skeleton)[0])
    peer.send_glb(glb.read_bytes(), route="new_item", asset_id="model")
    event = hub.poll()[-1]
    assert event["kind"] == "new_item_ready" and Path(event["path"]).is_file()
    assert hub.link.private_root in Path(event["path"]).parents
    hub.complete_new_item(accepted=True)
    peer.receive()
    assert peer.results()[-1]["outcome"] == "applied"
    peer.send_glb(glb.read_bytes(), route="edit", asset_id="model")
    assert hub.poll()[-1]["kind"] == "refused"
    clock["now"] += 120
    hub.poll()
    assert hub.link.status.state == "waiting_hello"
    hub.close()


def test_create_new_item_handoff_keeps_imported_weights(tmp_path):
    from cdmw.ui.mesh_editor.blender_bridge_flow import send_to_create_new_item

    started = []

    class Combo:
        def __init__(self):
            self.items, self.index = ["transfer", "preserve"], 0

        def findData(self, value):
            return self.items.index(value) if value in self.items else -1

        def setCurrentIndex(self, index):
            self.index = index

        def currentData(self):
            return self.items[self.index]

    panel = SimpleNamespace(import_skin_policy=Combo(), import_model=SimpleNamespace(setChecked=lambda v: None),
                            _start_import=lambda path, policy: started.append((path.name, policy)))
    page = SimpleNamespace(_panels_built=True, controller=SimpleNamespace(busy=False), model_panel=panel)
    tab = SimpleNamespace(workflow=page)
    import cdmw.ui.shell.lazy_tool_tab as lazy

    original = lazy.created_tool_widget
    lazy.created_tool_widget = lambda widget: widget
    try:
        window = SimpleNamespace(shell=SimpleNamespace(new_item_studio_tab=tab))
        assert send_to_create_new_item(window, tmp_path / "model.glb") == ""
        assert started == [("model.glb", "preserve")]
        page.controller.busy = True
        assert "busy" in send_to_create_new_item(window, tmp_path / "model.glb")
        window.shell.new_item_studio_tab = None
        assert "Open Create New Item" in send_to_create_new_item(window, tmp_path / "model.glb")
    finally:
        lazy.created_tool_widget = original



def test_a_worn_set_sent_back_unchanged_applies_nothing(worn_set):
    editor, controller, peer, context = worn_set
    before = _working(editor)
    peer.send_glb(peer.original_glb(), dirty_pieces=[])
    controller.poll()
    result = run(editor, "blender_bridge_review")["result"]
    assert result["outcome"] == "discarded"
    peer.receive()
    assert peer.results()[-1]["reasons"] == ["No piece changed in Blender."]
    assert _working(editor).submeshes[0].vertices == before.submeshes[0].vertices


def test_worn_set_cloth_facts_follow_each_parts_own_source_part(tmp_path):
    from cdmw.services.mesh_asset_context import ASSET_ATTRIBUTE, ORIGIN_ATTRIBUTE

    mesh = SimpleNamespace(submeshes=[SimpleNamespace(**{ASSET_ATTRIBUTE: "b", ORIGIN_ATTRIBUTE: "b:1"}),
                                      SimpleNamespace(**{ASSET_ATTRIBUTE: "b", ORIGIN_ATTRIBUTE: "b:0"})])
    piece = SimpleNamespace(asset_id="b", entry=SimpleNamespace(path="character/boots.pac"),
                            source=SimpleNamespace(mesh="piece-mesh", original_data=b"x"))
    session = SimpleNamespace(archive_refit_context=SimpleNamespace(assets=(piece,), workflow="item_set"),
                              original_data=b"")
    import cdmw.services.blender_bridge.controller as controller_module
    from cdmw.services import mesh_asset_context

    calls = []

    def facts(source_mesh, data):
        calls.append(source_mesh)
        if source_mesh == "piece-mesh":
            return [{"has_cloth_binding": False, "max_influences": 6}, {"has_cloth_binding": True, "max_influences": 4}]
        return [{"has_cloth_binding": False, "max_influences": None} for _ in range(2)]

    original_facts, original_is_item_set = controller_module.pac_part_facts, mesh_asset_context.is_item_set
    controller_module.pac_part_facts = facts
    mesh_asset_context.is_item_set = lambda context: True
    try:
        rows = BlenderBridgeController._part_facts(SimpleNamespace(pending_replacement=None), mesh, session)
    finally:
        controller_module.pac_part_facts = original_facts
        mesh_asset_context.is_item_set = original_is_item_set
    assert [row["has_cloth_binding"] for row in rows] == [True, False]
    assert [row["max_influences"] for row in rows] == [4, 6] and rows[0]["piece_stem"] == "boots"


def test_the_hub_registry_row_keeps_its_buttons_after_a_rig_pull(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import registry
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=lambda target: _body(), alive=lambda pid: True)
    peer = FakeBlender(hub.link.root, hub.link.link_id)
    peer.hello()
    hub.poll()
    peer.mailbox.send("rig_pull_request", {"target": "Kliff 1_phm"})
    hub.poll()
    row = next(r for r in registry.read_registry(hub.link.bridge_root) if r["link_id"] == hub.link.link_id)
    assert row["kind"] == "hub" and "Kliff 1_phm" in row["targets"]
    hub.close()


def test_the_hub_starts_once_and_hands_models_to_create_new_item(tmp_path, monkeypatch):
    import os

    from PySide6.QtCore import QCoreApplication, QObject, Signal
    from PySide6.QtWidgets import QApplication

    from cdmw.services.mesh_rust_contract import RUST_HOST_BLENDER_BRIDGE_CAPABILITY
    from cdmw.ui.mesh_editor import blender_bridge_flow as flow

    # A QApplication, not a bare QCoreApplication: a later test in the same run builds widgets on it.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    class Tab(QObject):
        status_message_requested = Signal(str, bool)

        def __init__(self):
            super().__init__()
            self.standalone_rust_capabilities = (RUST_HOST_BLENDER_BRIDGE_CAPABILITY,)
            self.blender_bridge_workspace = tmp_path / "ws"
            self.standalone_rust_authoring_session = None
            self.messages = []
            self.status_message_requested.connect(lambda text, error: self.messages.append(text))

        def window(self):
            return "window"

    monkeypatch.setattr(flow, "_HUB", flow._Hub())
    tab = Tab()
    hub = flow.ensure_hub(tab)
    assert hub is not None and flow.ensure_hub(tab) is hub
    handed = []
    monkeypatch.setattr(flow, "send_to_create_new_item", lambda window, path: handed.append((window, path)) or "")
    hub.new_item = SimpleNamespace(seq=1, assets=())
    results = []
    hub.link.send_result = lambda outcome, **kw: results.append(outcome)
    flow._HUB.receiver.changed(1, {"events": [{"kind": "new_item_ready", "path": "model.glb"}]})
    assert handed == [("window", "model.glb")] and results == ["applied"]
    assert tab.messages[-1] == "Opened Blender's model in Create New Item."
    thread = flow._HUB.thread
    flow.stop_hub()
    import time

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not thread.isFinished():
        app.processEvents()
        time.sleep(0.01)
    assert thread.isFinished()
    from PySide6.QtCore import QEvent

    from cdmw.workers import thread_lifetime

    while thread_lifetime._reaper is not None and thread_lifetime._reaper.held_count() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_hub_return_adapter_rig_preserve_exporter_manifest_and_controller_export_reply(tmp_path) -> None:
    from cdmw.services.blender_bridge.controller import _HubReturnLinkAdapter
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=lambda _t: _body(), alive=lambda _pid: True)
    peer = FakeBlender(hub.link.root, hub.link.link_id)
    peer.hello()
    hub.poll()
    hub.package = {"generation": 0, "assets": [{"asset_id": "keep"}], "parts": [{"part_index": 0}]}
    peer.mailbox.send("rig_pull_request", {"target": "Kliff 1_phm"})
    hub.poll()
    assert hub.package["assets"] == [{"asset_id": "keep"}]
    staged = SimpleNamespace(seq=2, route="edit", generation=1)
    adapter = _HubReturnLinkAdapter(hub.link, {"assets": [], "parts": []}, staged, lambda *_a, **_kw: None)
    assert adapter.status.state == "connected"
    hub.close()

    # Exporter writes DMM manifest.json + modinfo.json even in loose fallback mode.
    exporter = BlenderDirectExporter()
    mod_dir, _warns = exporter.build_dmm_mod(
        entries_payloads=[(None, "character/model/sword.pac", b"PAC")],
        output_root=tmp_path / "out",
        mod_title="BridgeSword",
    )
    assert (mod_dir / "manifest.json").is_file() and (mod_dir / "modinfo.json").is_file()

    # Edit-link controller replies to export_request instead of hanging Blender.
    from cdmw.services.blender_bridge.link import CdmwLink

    ctrl = BlenderBridgeController(tmp_path / "ws2", alive=lambda _pid: True)
    ctrl.link = CdmwLink(tmp_path / "ws2", "sword", alive=lambda _pid: True)
    ctrl.link.begin_export()
    ctrl.link.publish_package({"generation": 1}, {"assets": [], "parts": []}, mesh_revision=1)
    c_peer = FakeBlender(ctrl.link.root, ctrl.link.link_id)
    c_peer.hello()
    ctrl.poll()
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    glb = c_peer.root / "returns" / "out.glb"
    glb.parent.mkdir(parents=True, exist_ok=True)
    glb.write_bytes(b"GLB")
    c_peer.mailbox.send("export_request", {
        "request_id": 9,
        "mode": "game_file",
        "route": "edit",
        "output_path": str(tmp_path / "out.pac"),
        "files": [protocol.file_ref(c_peer.root, glb, role="asset", asset_id="asset")],
    })
    events = ctrl.poll()
    assert any(ev["kind"] == "export_failed" for ev in events)
    ctrl.close()


def test_partial_item_set_send_updates_only_selected_piece_and_preserves_rest(tmp_path):
    from cdmw.services.mesh_item_set_editing import compose_item_set
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _prepared_dds_entry
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, authority, initial = _open_exact_session(tmp_path / "initial")
    initial.cancel()
    first = authority.capture_export_snapshot(initial.authoritative_session_id)
    second_data = _pac_fixture(skinned=True)
    mesh = authority.load_mesh_bytes(second_data, "lower.pac", run_roundtrip=True)
    second_id = authority.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    second = authority.capture_export_snapshot(second_id)
    authority.close_edit_session(second_id, force_without_saving=True)
    entries = [
        _prepared_dds_entry(tmp_path, name, data)
        for name, data in ((first.mesh.path, source), ("lower.pac", second_data))
    ]
    combined, context = compose_item_set([(entries[0], first, None, None), (entries[1], second, None, None)])
    key = authority.open_edit_session(combined, mode="edit", load_layer_project=False).session_id
    authority._session(key).archive_refit_context = context
    editor = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=authority, active_session_id=key),
        tmp_path / "set",
        process_generation=2,
    )
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    editor.blender_bridge = controller
    try:
        before = _working(editor)
        run(editor, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "pieces": ["piece1"]})
        peer = FakeBlender(controller.link.root, controller.link.link_id)
        peer.hello()
        controller.poll()
        peer.receive()

        assert [row["piece"] for row in peer.package["pieces"]] == ["piece1"]
        assert len(peer.package["parts"]) == 1
        assert peer.package["parts"][0]["piece"] == "piece1"
        assert peer.package["parts"][0]["source_part_index"] == 1

        edited = move_glb_vertex(peer.original_glb(), peer.package["parts"][0]["mesh"], 1, (0.0, 0.0, 0.06))
        peer.send_glb(edited, dirty_pieces=["piece1"])
        controller.poll()
        review = run(editor, "blender_bridge_review")["result"]
        run(editor, "blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]})
        after = _working(editor)
        assert after.submeshes[0].vertices == before.submeshes[0].vertices
        assert after.submeshes[1].vertices[1] != before.submeshes[1].vertices[1]
    finally:
        controller.close()
        if not editor.closed:
            editor.cancel()
        authority.close_edit_session(key, force_without_saving=True)


def test_preview_renderer_cache_fallback_and_hub_preview_queue(tmp_path, monkeypatch):
    import threading
    import time
    from pathlib import Path
    from PIL import Image
    from cdmw.models import RunCancelled
    from cdmw.services import engine_capture
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.preview import (
        BlenderBridgePreviewRenderer,
        DEFAULT_PREVIEW_BACKGROUND,
        DEFAULT_PREVIEW_SIZE,
    )

    assert DEFAULT_PREVIEW_SIZE == 512
    assert DEFAULT_PREVIEW_BACKGROUND == "#6E727A"

    entry = SimpleNamespace(path="character/outfit.pac", size=128, data_offset=16, prepared_sha256="abc", pamt_path="")
    bodies = SimpleNamespace(
        entry=lambda p: entry if p == "character/outfit.pac" else None,
        index=lambda: SimpleNamespace(),
        read=lambda _e: b"PAC",
    )
    capture_calls = []

    def fake_capture(manifest_path, bmp_path, report_path, **kw):
        capture_calls.append((Path(manifest_path).name, kw.get("background_color"), kw.get("size")))
        Image.new("RGBA", (32, 32), (110, 114, 122, 255)).save(bmp_path, format="BMP")
        report_path.write_text(
            '{"material_ranges_rendered": 2, "texture_bound_materials": 1, "drawn_triangles": 400}',
            encoding="utf-8",
        )

    def fake_pkg_builder(_kind, _entries, **_kw):
        manifest = tmp_path / "pkg.json"
        manifest.write_text("{}", encoding="utf-8")
        return SimpleNamespace(manifest_path=manifest), ""

    renderer = BlenderBridgePreviewRenderer(
        bodies,
        catalog=None,
        cache_root=tmp_path / "cache",
        capture_fn=fake_capture,
        package_builder=fake_pkg_builder,
    )
    first = renderer.render_preview("mesh", "character/outfit.pac", size=128, yaw_degrees=90.0, pitch_degrees=10.0)
    assert first["ok"] is True and first["cached"] is False
    assert first["png_path"].is_file()
    assert capture_calls[0][1] == "#6E727A"
    assert "2 part(s)" in first["summary"] and "400 tris" in first["summary"] and "textured" in first["summary"]
    second = renderer.render_preview("mesh", "character/outfit.pac", size=128, yaw_degrees=90.0, pitch_degrees=10.0)
    assert second["cached"] is True and len(capture_calls) == 1

    # Cache key isolates background colours; fallback compositing replaces legacy (6, 8, 10)
    # background using sibling part-id BMP, while preserving natively grey renders untouched.
    custom_bg = BlenderBridgePreviewRenderer(
        bodies,
        catalog=None,
        cache_root=tmp_path / "cache",
        background_color="#808080",
        capture_fn=fake_capture,
        package_builder=fake_pkg_builder,
    )
    assert custom_bg.cache_key("mesh", "character/outfit.pac") != renderer.cache_key("mesh", "character/outfit.pac")

    def legacy_dark_capture(_manifest_path, bmp_path, report_path, **_kw):
        img = Image.new("RGBA", (8, 8), (6, 8, 10, 255))
        img.putpixel((4, 4), (200, 120, 40, 255))
        img.save(bmp_path, format="BMP")
        pid = Image.new("RGB", (8, 8), (10, 10, 10))
        pid.putpixel((4, 4), (42, 180, 90))
        pid.save(bmp_path.with_name(f"{bmp_path.stem}-part-id.bmp"), format="BMP")
        report_path.write_text('{"material_ranges_rendered": 1, "drawn_triangles": 10}', encoding="utf-8")

    fallback_renderer = BlenderBridgePreviewRenderer(
        bodies,
        catalog=None,
        cache_root=tmp_path / "fallback_cache",
        capture_fn=legacy_dark_capture,
        package_builder=fake_pkg_builder,
    )
    fb = fallback_renderer.render_preview("mesh", "character/outfit.pac", size=128)
    with Image.open(fb["png_path"]) as out_img:
        assert out_img.getpixel((0, 0))[:3] == (110, 114, 122)
        assert out_img.getpixel((4, 4))[:3] == (200, 120, 40)

    def native_grey_capture(_manifest_path, bmp_path, report_path, **_kw):
        img = Image.new("RGBA", (8, 8), (110, 114, 122, 255))
        img.putpixel((4, 4), (200, 120, 40, 255))
        img.save(bmp_path, format="BMP")
        pid = Image.new("RGB", (8, 8), (10, 10, 10))
        pid.save(bmp_path.with_name(f"{bmp_path.stem}-part-id.bmp"), format="BMP")
        report_path.write_text('{"material_ranges_rendered": 1, "drawn_triangles": 10}', encoding="utf-8")

    native_renderer = BlenderBridgePreviewRenderer(
        bodies,
        catalog=None,
        cache_root=tmp_path / "native_cache",
        capture_fn=native_grey_capture,
        package_builder=fake_pkg_builder,
    )
    nat = native_renderer.render_preview("mesh", "character/outfit.pac", size=128)
    with Image.open(nat["png_path"]) as nat_img:
        assert nat_img.getpixel((0, 0))[:3] == (110, 114, 122)
        assert nat_img.getpixel((4, 4))[:3] == (200, 120, 40)

    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(RunCancelled):
        renderer.render_preview("mesh", "character/outfit.pac", size=256, stop_event=cancelled)

    # Check Hub preview worker latest-wins superseding & clean shutdown.
    slow_gate = threading.Event()
    rendered_paths = []

    class StubPreviewer:
        def lookup_cached(self, *_a, **_kw):
            return None

        def render_preview(self, kind, path, *, stop_event=None, **_kw):
            if path == "first.pac":
                slow_gate.wait(timeout=1.0)
                if stop_event is not None and stop_event.is_set():
                    raise RunCancelled("superseded")
            rendered_paths.append(path)
            out_png = tmp_path / "stub_out.png"
            Image.new("RGBA", (16, 16), (10, 200, 10, 255)).save(out_png, format="PNG")
            return {"ok": True, "png_path": out_png, "summary": f"{path} summary", "backend": "stub", "cached": False}

    hub = BlenderBridgeHub(tmp_path / "hub_ws", preview_renderer=StubPreviewer(), alive=lambda _pid: True)
    try:
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        peer.receive()
        peer.mailbox.send("preview_request", {"request_id": 1, "kind": "mesh", "path": "first.pac", "size": 128})
        peer.mailbox.send("preview_request", {"request_id": 2, "kind": "mesh", "path": "second.pac", "size": 128})
        hub.poll()
        slow_gate.set()
        deadline = time.monotonic() + 5.0
        got = []
        while time.monotonic() < deadline and not any(m["type"] == "preview_ready" for m in got):
            got.extend(peer.receive())
            time.sleep(0.02)
        ready = [m for m in got if m["type"] == "preview_ready"]
        assert any(m["body"]["request_id"] == 2 and m["body"]["ok"] is True for m in ready)
    finally:
        hub.close()
    assert not (hub._preview_thread and hub._preview_thread.is_alive())
    # Keep engine_capture symbol exercised cleanly.
    assert hasattr(engine_capture, "CaptureUnavailable")


def test_worn_set_single_piece_send_uses_piece_source_path(tmp_path):
    from cdmw.services.mesh_item_set_editing import compose_item_set
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _prepared_dds_entry
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, authority, initial = _open_exact_session(tmp_path / "initial")
    initial.cancel()
    first = authority.capture_export_snapshot(initial.authoritative_session_id)
    second_data = _pac_fixture(skinned=True)
    second_path = "character/model/1_pc/1_phm/armor/10_lowerbody/cd_phm_00_lb_lower.pac"
    mesh = authority.load_mesh_bytes(second_data, second_path, run_roundtrip=True)
    second_id = authority.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    second = authority.capture_export_snapshot(second_id)
    authority.close_edit_session(second_id, force_without_saving=True)
    entries = [
        _prepared_dds_entry(tmp_path, name, data)
        for name, data in ((first.mesh.path, source), (second_path, second_data))
    ]
    combined, context = compose_item_set([(entries[0], first, None, None), (entries[1], second, None, None)])
    key = authority.open_edit_session(combined, mode="edit", load_layer_project=False).session_id
    authority._session(key).archive_refit_context = context
    editor = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=authority, active_session_id=key),
        tmp_path / "set",
        process_generation=2,
    )
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda _c: 4242, alive=lambda _p: True)
    editor.blender_bridge = controller
    try:
        run(editor, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "pieces": ["piece1"]})
        pkg = controller.link.package
        assert pkg["source_path"] == second_path
        assert pkg["source"] == "cd_phm_00_lb_lower.pac"
    finally:
        controller.close()
        if not editor.closed:
            editor.cancel()
        authority.close_edit_session(key, force_without_saving=True)
        authority.close_edit_session(initial.authoritative_session_id, force_without_saving=True)

