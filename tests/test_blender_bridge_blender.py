"""T2: real Blender in `--background` drives the shipped add-on over a real link.

CDMW's side runs here (link, package, staging, rebuild); Blender runs the
add-on's `session.py`, `blender_io.py` and `autofix.py`. Set
CDMW_TEST_BLENDER_EXE to run; without it these skip, and a skip is not a pass.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.blender_bridge_helpers import blender_executable, publish_link, run_driver


def _cloth_mesh():
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.modding.skeleton_parser import Bone, Skeleton
    from tests.test_mesh_cloth_influence import cloth_fixture

    raw = cloth_fixture()
    mesh = parse_pac(raw, "cloth.pac")
    mesh._cdmw_original_data = raw
    mesh.interchange_skeleton = Skeleton(bones=[Bone(index=i, name=f"Bone{i}", parent_index=i - 1,
                                                     position=(0, i, 0)) for i in range(8)])
    return raw, mesh


def _lod0_offsets(raw):
    from cdmw.modding.mesh_parser import parse_pac

    return list(parse_pac(raw, "cloth.pac").submeshes[0].source_vertex_offsets)


def _receive_return(link):
    events = link.poll()
    assert any(e["kind"] == "return_ready" for e in events), events
    return link.return_waiting


def _rebuild(tmp_path, raw, staged):
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview
    from tests.test_archive_mesh_export_fidelity import _entry

    entry = _entry(tmp_path / "archive", "object/cloth.pac", raw)
    return build_mesh_import_preview(entry, staged.assets[0].glb, import_mode="roundtrip").rebuilt_data


def _assert_cloth_intact(raw, rebuilt, offsets):
    from cdmw.modding.pac_cloth import decode_pac_cloth_binding, pac_cloth_binding

    for vertex, offset in enumerate(offsets):
        if vertex == 0:
            assert decode_pac_cloth_binding(rebuilt, offset) is None
            continue
        assert rebuilt[offset + 39] & 63 != 63, vertex
        assert pac_cloth_binding(rebuilt, offset) is not None, vertex
        source, now = decode_pac_cloth_binding(raw, offset), decode_pac_cloth_binding(rebuilt, offset)
        assert now[1] == source[1] and now[2] == source[2], vertex  # guide indices and guide weights
        assert rebuilt[offset + 32:offset + 36] == raw[offset + 32:offset + 36]


def test_package_reports_cloth_parts_with_a_four_influence_limit(tmp_path):
    raw, mesh = _cloth_mesh()
    _link, prepared = publish_link(tmp_path / "ws", mesh, original_data=raw)
    row = prepared.parts[0]
    assert row["has_cloth_binding"] and row["max_influences"] == 4 and row["skinned"]
    assert raw[_lod0_offsets(raw)[1] + 39] & 63 != 63


def test_cloth_same_topology_edit_keeps_guide_lanes_and_gate(tmp_path):
    blender_executable()
    raw, mesh = _cloth_mesh()
    link, prepared = publish_link(tmp_path / "ws", mesh, original_data=raw)
    palette = prepared.parts[0]["palette"]
    facts = run_driver(tmp_path / "blender", None, [
        # The fixture's quantized bounds are flat in z; move inside them, in x.
        {"do": "move", "vertices": [1], "dx": -0.05}, {"do": "move", "vertices": [2], "dx": 0.05},
        {"do": "weights", "rows": {"1": {palette[0]: 0.5, palette[1]: 0.3, palette[2]: 0.2}}},
        {"do": "check"}, {"do": "send", "route": "edit"},
    ], link_root=link.root, link_id=link.link_id)
    assert facts["session_state"] == "connected"
    assert not facts["checks"][0]["blocked"], facts["checks"][0]
    assert facts["sent"][0]["route"] == "edit"
    from cdmw.services.blender_bridge.returns import stage_return

    staged = stage_return(link.root, link.private_root, _receive_return(link), link.package)
    rebuilt = _rebuild(tmp_path, raw, staged)
    offsets = _lod0_offsets(raw)
    _assert_cloth_intact(raw, rebuilt, offsets)
    from cdmw.modding.mesh_parser import parse_pac

    before, after = parse_pac(raw).submeshes[0], parse_pac(rebuilt).submeshes[0]
    assert after.vertices[1][0] == pytest.approx(before.vertices[1][0] - 0.05, abs=1e-3)
    assert after.vertices[2][0] == pytest.approx(before.vertices[2][0] + 0.05, abs=1e-3)
    assert after.vertices[3] == pytest.approx(before.vertices[3], abs=1e-4)
    assert rebuilt != raw


def test_cloth_part_over_four_weights_is_blocked_then_fixed(tmp_path):
    blender_executable()
    raw, mesh = _cloth_mesh()
    link, prepared = publish_link(tmp_path / "ws", mesh, original_data=raw)
    palette = prepared.parts[0]["palette"]
    five = {name: 0.2 for name in palette[:5]}
    assert len(five) == 5
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "weights", "rows": {"2": five}},
        {"do": "send", "route": "edit", "expect_refused": True},
        {"do": "autofix", "fixer": "limit_weights"},
        {"do": "check"}, {"do": "send", "route": "edit"},
    ], link_root=link.root, link_id=link.link_id)
    refused = facts["refused"][0]
    assert refused["blocking_codes"] == ["INFLUENCE_LIMIT"]
    assert "cloth binding keeps 4" in refused["findings"][0]["message"]
    assert facts["autofix"][0]["total"] == 1
    assert not facts["checks"][0]["blocked"]
    from cdmw.services.blender_bridge.returns import stage_return

    staged = stage_return(link.root, link.private_root, _receive_return(link), link.package)
    rebuilt = _rebuild(tmp_path, raw, staged)
    _assert_cloth_intact(raw, rebuilt, _lod0_offsets(raw))
    from cdmw.modding.mesh_parser import parse_pac

    weights = [w for w in parse_pac(rebuilt).submeshes[0].bone_weights[2] if w > 0]
    assert 1 <= len(weights) <= 4


def test_cloth_topology_change_goes_to_replacement_and_disables_the_gate(tmp_path, monkeypatch):
    blender_executable()
    from cdmw.modding.mesh_parser import PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_OFFSET, parse_pac
    from cdmw.models import ArchiveEntry
    from cdmw.services.blender_bridge.returns import review_summary, stage_return
    from tests.test_mesh_cloth_influence import cloth_fixture, shadow_output
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session
    from tests.test_mesh_rust_replacement import command

    raw, mesh = _cloth_mesh()
    link, _prepared = publish_link(tmp_path / "ws", mesh, original_data=raw)
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "add_face", "from": [1, 3], "lift": 0.2},
        {"do": "send", "route": "edit", "expect_refused": True},
        {"do": "send", "route": "replacement", "expect_refused": True},
        {"do": "autofix", "fixer": "assign_nearest_weight"},
        {"do": "check", "route": "replacement"}, {"do": "send", "route": "replacement"},
    ], link_root=link.root, link_id=link.link_id)
    assert "TOPOLOGY_CHANGED" in facts["refused"][0]["blocking_codes"]
    assert facts["refused"][1]["blocking_codes"] == ["ZERO_WEIGHT"]
    assert facts["autofix"][0]["total"] == 1
    assert not facts["checks"][0]["blocked"], facts["checks"][0]
    staged = stage_return(link.root, link.private_root, _receive_return(link), link.package)
    assert staged.route == "replacement" and staged.assets[0].companion is None
    summary = review_summary(mesh, None, link.package["parts"], route="replacement")
    assert "PAC_SKIN_GATE_DISABLED" in summary["fast_apply_pauses"]

    monkeypatch.setattr("tests.test_mesh_rust_authoring_exact_output._pac_fixture", lambda **kw: cloth_fixture())
    source, service, session = _open_exact_session(tmp_path / "session")
    from cdmw.services.blender_bridge.controller import BlenderBridgeController

    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    controller.link, controller.staged, controller.review = link, staged, summary
    session.blender_bridge = controller
    handed = controller.replacement_handoff(staged.token)
    assert controller.pending_cloth_drop
    try:
        entry = ArchiveEntry("owned-rust-exact.pac", tmp_path / "0009/0.pamt", tmp_path / "0009/0.paz", 0, 0, 0, 0, 0)
        context = SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={})
        result = command(session, "replacement_choose", {"scope": "entire", "source_path": str(handed.assets[0].glb),
                                                         "_archive_entry": entry, "_archive_dependencies": context})
        targets = [row["id"] for row in result["state"]["replacement"]["pending"]["targets"]]
        # Keep Imported Weights needs the target skeleton, which this owned fixture lacks; the bridge
        # preselects it only where available, as here.
        from cdmw.services.blender_bridge.handoff import preferred_weight_policy

        assert preferred_weight_policy(session.pending_replacement) == ""
        policy = "transfer"
        result = command(session, "replacement_apply", {"targets": targets, "materials": "original", "weights": policy})
        # The bridge hand-off drops the old cloth binding inside Apply itself: no extra click.
        assert result["result"]["blender_bridge_cloth_dropped"] >= 1
        assert not controller.pending_cloth_drop and controller.handoff_seq is None
        output = shadow_output(session)
        results = [json.loads(p.read_text()) for p in sorted((link.root / "to_blender").glob("*-return_result.json"))]
        assert results[-1]["body"]["outcome"] == "applied"
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)
    part = parse_pac(output).submeshes[0]
    assert len(part.vertices) > 4
    from cdmw.modding.pac_cloth import decode_pac_cloth_binding

    for offset in part.source_vertex_offsets:
        assert output[offset + PAC_SKIN_GATE_OFFSET] & 63 == PAC_SKIN_GATE_DISABLED
        assert decode_pac_cloth_binding(output, offset) is None
        # No stale guide lanes are left behind for the game to fetch.
        assert output[offset + 32:offset + 36] == bytes(4)
    assert source == cloth_fixture()


def test_pbr_normal_maps_get_the_directx_flip_and_updates_land_in_place(tmp_path):
    """PBR wiring flips DirectX normals once; a newer package swaps mesh data onto the same object (P5)."""
    blender_executable()
    import json

    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.services.blender_bridge.package import prepare_asset_glb, write_package
    from tests.test_mesh_interchange_authoring import authored_mesh

    mesh = authored_mesh(tmp_path / "source")
    link, _prepared = publish_link(tmp_path / "ws", mesh, part_facts=[{"normal_space": "directx"}])
    moved = authored_mesh(tmp_path / "source2")
    moved.submeshes[0].vertices = [(0.0, 0.0, 0.5), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
    glb = Path(export_glb(moved, str(link.private_root / "export2"), "asset")[0])
    second = prepare_asset_glb(glb.read_bytes(), asset_id="asset", stem="source",
                               part_facts=[{"normal_space": "directx"}])
    body = write_package(link.root, link.private_root, 2, [second], sidecars={"asset": Path(str(glb) + ".meta.json")})
    (tmp_path / "body2.json").write_text(json.dumps(body))
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "facts"}, {"do": "modifier", "type": "DISPLACE", "name": "UserDisplace"},
        # CDMW publishes generation 2 while this Blender is open.
        {"do": "inject_package", "body": str(tmp_path / "body2.json"), "seq": 2},
        {"do": "pump"}, {"do": "facts"},
    ], link_root=link.root, link_id=link.link_id)
    first, after = facts["first_facts"], facts["facts"]
    assert len(first) == 1 and first[0]["flip_nodes"] == 3, first  # separate, invert, combine
    assert len(after) == 1 and after[0]["name"] == first[0]["name"], after
    assert after[0]["tags"]["cdmw_generation"] == 2
    assert after[0]["modifiers"] == ["DISPLACE"]
    assert after[0]["smooth"] and after[0]["custom_normals"] and after[0]["flip_nodes"] == 3
    assert after[0]["vertex0"] != first[0]["vertex0"]


def test_paint_weights_in_blender_opens_weight_paint_on_the_bone_in_real_blender(tmp_path):
    """The Rig page's Paint Weights in Blender...: the real controller's package, the shipped add-on.

    Background Blender (no timers): this proves the add-on's load path and `_start_mode`, not the
    windowed timer that loads a package in an interactive Blender.
    """
    blender_executable()
    from cdmw.services.blender_bridge.controller import BlenderBridgeController
    from tests.test_blender_bridge_link import fake_blender_exe, run
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    _source, service, session = _open_exact_session(tmp_path / "session", resolved_rig=True)
    try:
        controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 1, alive=lambda pid: True)
        session.blender_bridge = controller
        run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path), "start_in": "weight_paint",
                                             "bone": "Bone 3"})
        assert controller.link.package["start"] == {"mode": "weight_paint", "bone": "Bone 3"}
        facts = run_driver(tmp_path / "blender", None, [
            {"do": "mode_state"}, {"do": "collections"}, {"do": "send", "route": "edit"},
        ], link_root=controller.link.root, link_id=controller.link.link_id)
        state = facts["mode_states"][0]
        assert state["context_mode"] == "PAINT_WEIGHT" and state["object_mode"] == "WEIGHT_PAINT", state
        assert state["active_is_part"] and state["selected"] == [state["active"]], state
        assert state["active_group"] == "Bone 3", state
        # Opening Weight Paint is not an edit: nothing is dirty, and a send from it still goes back.
        assert facts["dirty"] == []
        assert facts["sent"] and facts["sent"][0]["route"] == "edit"
        controller.poll()
        assert controller.link.return_waiting is not None
    finally:
        session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_real_blender_stick_rig_display_and_geometry_only_preserves_cloth_and_previews(tmp_path):
    from PIL import Image
    from cdmw.services.blender_bridge.returns import stage_return

    blender = blender_executable()
    raw, mesh = _cloth_mesh()
    offsets = _lod0_offsets(raw)

    # 1. Default rig_display='stick' sets STICK and keeps armature visible.
    link_stick, _ = publish_link(tmp_path / "ws_stick", mesh, original_data=raw, extras={"send_options": {"rig_display": "stick"}})
    facts_stick = run_driver(
        tmp_path / "blender_stick",
        blender,
        [{"do": "armature_state"}],
        link_root=link_stick.root,
        link_id=link_stick.link_id,
    )
    assert facts_stick["armatures"]
    assert facts_stick["armatures"][0]["display_type"] == "STICK"
    assert facts_stick["armatures"][0]["hide_viewport"] is False

    # 2. Geometry-only round-trip omits weights on send and preserves cloth + weights on rebuild.
    from cdmw.modding.mesh_parser import parse_pac
    mesh_no_rig = parse_pac(raw, "cloth.pac")
    mesh_no_rig.interchange_skeleton = None
    for sub in mesh_no_rig.submeshes:
        sub.interchange_skin = None
        sub.bone_indices = []
        sub.bone_weights = []
    no_rig_facts = [{"has_cloth_binding": False, "max_influences": None, "skinned": False, "palette": [], "weights_omitted": True}]
    link_geo, _ = publish_link(
        tmp_path / "ws_geo",
        mesh_no_rig,
        original_data=raw,
        part_facts=no_rig_facts,
        extras={"send_options": {"include_rig": False, "include_textures": False, "rig_display": "hidden"}},
    )
    pkg_data = dict(link_geo.package)

    facts_geo = run_driver(
        tmp_path / "blender_geo",
        blender,
        [
            {"do": "move", "vertices": [1], "dx": -0.04},
            {"do": "check"},
            {"do": "send", "route": "edit"},
        ],
        link_root=link_geo.root,
        link_id=link_geo.link_id,
    )
    assert not facts_geo["checks"][0]["blocked"], facts_geo["checks"][0]
    waiting = _receive_return(link_geo)
    staged = stage_return(link_geo.root, link_geo.private_root, waiting, pkg_data)
    rebuilt = _rebuild(tmp_path / "rebuild_geo", raw, staged)
    _assert_cloth_intact(raw, rebuilt, offsets)

    # 3. previews.on_preview_ready loads real PNGs (including 512x512 full-res) into bpy.utils.previews in headless Blender.
    preview_png = tmp_path / "thumb.png"
    Image.new("RGBA", (32, 32), (80, 160, 220, 255)).save(preview_png, format="PNG")
    preview_512 = tmp_path / "thumb512.png"
    Image.new("RGBA", (512, 512), (110, 114, 122, 255)).save(preview_512, format="PNG")
    facts_prev = run_driver(
        tmp_path / "blender_prev",
        blender,
        [{"do": "preview_test", "png": str(preview_png), "png_512": str(preview_512)}],
        link_root=link_stick.root,
        link_id=link_stick.link_id,
    )
    ps = facts_prev["preview_state"]
    assert ps["stale"] is False and ps["changed"] is True
    assert ps["loaded"]["status"] == "ready"
    assert ps["collection_len"] == 1 and ps["image_size"] == [32, 32]
    assert ps["hi_res_size"] == [512, 512]
    assert ps["images_left"] == 0
    if not ps["background"]:
        assert ps["loaded"]["icon_id"] > 0
    assert ps["after_clear"]["icon_id"] == 0 and ps["after_clear"]["status"] == "idle"
