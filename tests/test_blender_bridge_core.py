"""T0: the Blender Bridge's pure core (protocol, mailbox, checks, GLB verify, features).

No Blender, no Qt. These run on every machine.
"""

from __future__ import annotations

import ast
import json
import math
import random
import struct
from pathlib import Path

import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core import checks, features, glb_verify, mailbox, protocol, registry

ADDON = Path(__file__).resolve().parents[1] / "cdmw" / "blender_addon" / "cdmw_blender_bridge"
LINK = "Body-0123abcd"


# -- I1: isolation and Python 3.11 syntax --------------------------------------

def _imports(tree: ast.AST) -> list[tuple[str, int]]:
    rows = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            rows.extend((alias.name, 0) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            rows.append((node.module or "", node.level))
    return rows


def test_core_parses_as_python_311_and_imports_neither_bpy_nor_cdmw():
    files = sorted((ADDON / "core").glob("*.py"))
    assert {f.name for f in files} >= {"protocol.py", "mailbox.py", "checks.py", "glb_verify.py", "features.py",
                                      "registry.py"}
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))
        for module, level in _imports(tree):
            root = module.split(".")[0]
            assert level > 0 or root not in {"bpy", "cdmw", "bmesh", "mathutils", "numpy", "PySide6"}, (path.name, module)


def test_whole_addon_parses_as_python_311_and_never_imports_cdmw():
    for path in sorted(ADDON.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))
        for module, level in _imports(tree):
            assert level > 0 or module.split(".")[0] != "cdmw", (path.name, module)


# -- protocol ---------------------------------------------------------------------

def test_messages_round_trip_and_refuse_every_identity_fault():
    message = protocol.make_message(protocol.TO_CDMW, LINK, 1, "hello", {"blender": "5.1.1"})
    data = protocol.encode_message(message)
    assert protocol.decode_message(data, direction=protocol.TO_CDMW, link_id=LINK, expected_seq=1) == message
    faults = {
        "SEQUENCE": dict(direction=protocol.TO_CDMW, link_id=LINK, expected_seq=2),
        "LINK_MISMATCH": dict(direction=protocol.TO_CDMW, link_id="Other-0123abcd", expected_seq=1),
        "DIRECTION": dict(direction=protocol.TO_BLENDER, link_id=LINK, expected_seq=1),
    }
    for code, options in faults.items():
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.decode_message(data, **options)
        assert caught.value.code == code
    with pytest.raises(protocol.ProtocolError, match="not a to_cdmw"):
        protocol.make_message(protocol.TO_CDMW, LINK, 1, "package_ready")
    assert json.loads(data)["protocol"] == 1


def test_messages_refuse_oversize_nan_and_bad_versions():
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.encode_message(protocol.make_message(protocol.TO_CDMW, LINK, 1, "status", {"pad": "x" * 300_000}))
    assert caught.value.code == "MESSAGE_TOO_LARGE"
    raw = b'{"protocol":1,"link_id":"%s","direction":"to_cdmw","seq":1,"type":"status","body":{"v":NaN}}' % LINK.encode()
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.decode_message(raw, direction=protocol.TO_CDMW, link_id=LINK, expected_seq=1)
    assert caught.value.code == "MESSAGE_JSON"
    future = raw.replace(b'"protocol":1', b'"protocol":2').replace(b"NaN", b"1")
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.decode_message(future, direction=protocol.TO_CDMW, link_id=LINK, expected_seq=1)
    assert caught.value.code == "PROTOCOL_VERSION"
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.make_message(protocol.TO_CDMW, LINK, 1, "return_ready", {"route": "archive", "files": []})
    assert caught.value.code == "RETURN_ROUTE"


@pytest.mark.parametrize("path", ["/etc/x", "C:/x.glb", "C:x.glb", "a/../../x", "..", "a\\b.glb", "", "./a",
                                  "\\\\server\\share\\x"])
def test_payload_paths_stay_relative_and_inside_the_link(path):
    with pytest.raises(protocol.ProtocolError):
        protocol.validate_relative_path(path)


def test_payloads_are_proven_by_size_and_digest_before_reading(tmp_path):
    payload = tmp_path / "returns" / "edit.glb"
    payload.parent.mkdir()
    payload.write_bytes(b"glTF-bytes")
    ref = protocol.file_ref(tmp_path, payload)
    assert ref["path"] == "returns/edit.glb"
    assert protocol.resolve_payload(tmp_path, ref) == payload.resolve()
    payload.write_bytes(b"glTF-bytez")
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.resolve_payload(tmp_path, ref)
    assert caught.value.code == "PAYLOAD_DIGEST"
    payload.write_bytes(b"short")
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.resolve_payload(tmp_path, ref)
    assert caught.value.code == "PAYLOAD_SIZE"
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.resolve_payload(tmp_path, {**ref, "path": "returns/missing.glb"})
    assert caught.value.code == "PAYLOAD_MISSING"


def test_link_ids_are_stem_plus_eight_hex():
    assert protocol.make_link_id("cd_phm_00_ub_0001.pac", "DEADBEEF") == "cd_phm_00_ub_0001.pac-deadbeef"
    assert protocol.make_link_id("weird name/../x", "00000000") == "weird_name_.._x-00000000"
    assert not protocol.is_valid_link_id("../x-00000000")
    with pytest.raises(protocol.ProtocolError):
        protocol.make_link_id("x", "xyz")


# -- mailbox --------------------------------------------------------------------

def _pair(root):
    cdmw = mailbox.Mailbox(root, LINK, outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
    blender = mailbox.Mailbox(root, LINK, outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
    return cdmw, blender


def test_mailbox_delivers_in_order_and_ignores_staged_tmp_files(tmp_path):
    cdmw, blender = _pair(tmp_path)
    blender.send("hello", {"n": 1})
    blender.send("status", {"dirty": True})
    (tmp_path / protocol.TO_CDMW / "00000003-status.json.4242.tmp").write_text("{")
    got = cdmw.receive()
    assert [m["seq"] for m in got] == [1, 2]
    assert [m["type"] for m in got] == ["hello", "status"]
    assert cdmw.receive() == []


def test_mailbox_resumes_after_either_side_restarts(tmp_path):
    cdmw, blender = _pair(tmp_path)
    blender.send("hello")
    assert len(cdmw.receive()) == 1
    blender.send("status")
    restarted_cdmw, restarted_blender = _pair(tmp_path)
    restarted_blender.send("goodbye")
    assert [m["seq"] for m in restarted_cdmw.receive()] == [2, 3]
    assert restarted_cdmw.last_received == 3


def test_mailbox_redelivers_when_the_handler_fails(tmp_path):
    cdmw, blender = _pair(tmp_path)
    blender.send("hello")

    def boom(_message):
        raise RuntimeError("handler crashed")

    with pytest.raises(RuntimeError):
        cdmw.receive(boom)
    assert [m["seq"] for m in cdmw.receive()] == [1]


def test_mailbox_faults_on_a_gap_or_a_forged_file(tmp_path):
    cdmw, blender = _pair(tmp_path)
    blender.send("hello")
    blender.send("status")
    (tmp_path / protocol.TO_CDMW / "00000001-hello.json").unlink()
    with pytest.raises(protocol.ProtocolError) as caught:
        cdmw.receive()
    assert caught.value.code == "SEQUENCE"
    forged_root = tmp_path / "forged"
    cdmw2, _blender2 = _pair(forged_root)
    (forged_root / protocol.TO_CDMW / "00000001-hello.json").write_text(json.dumps(
        {"protocol": 1, "link_id": "Other-0123abcd", "direction": "to_cdmw", "seq": 1, "type": "hello", "body": {}}))
    with pytest.raises(protocol.ProtocolError) as caught:
        cdmw2.receive()
    assert caught.value.code == "LINK_MISMATCH"
    big_root = tmp_path / "big"
    cdmw3, _ = _pair(big_root)
    (big_root / protocol.TO_CDMW / "00000001-hello.json").write_bytes(b" " * (protocol.MAX_MESSAGE_BYTES + 1))
    with pytest.raises(protocol.ProtocolError) as caught:
        cdmw3.receive()
    assert caught.value.code == "MESSAGE_TOO_LARGE"


def test_mailbox_prunes_old_consumed_messages(tmp_path):
    cdmw, blender = _pair(tmp_path)
    for _ in range(mailbox.KEEP_CONSUMED + 5):
        blender.send("status")
    cdmw.receive(limit=1000)
    remaining = sorted((tmp_path / protocol.TO_CDMW).glob("*.json"))
    assert len(remaining) == mailbox.KEEP_CONSUMED
    blender.send("status")
    assert [m["seq"] for m in cdmw.receive()] == [mailbox.KEEP_CONSUMED + 6]


def test_heartbeats_report_age(tmp_path):
    mailbox.write_heartbeat(tmp_path, "blender", pid=123, now=100.0)
    assert mailbox.read_heartbeat(tmp_path, "blender")["pid"] == 123
    assert mailbox.heartbeat_age(tmp_path, "blender", now=112.5) == pytest.approx(12.5)
    assert mailbox.heartbeat_age(tmp_path, "cdmw") is None


# -- registry -------------------------------------------------------------------

def test_registry_lists_live_links_and_ignores_malformed_rows(tmp_path):
    (tmp_path / LINK).mkdir()
    registry.register_link(tmp_path, link_id=LINK, asset_label="Body", cdmw_pid=10, now=50.0)
    registry.register_link(tmp_path, link_id="Dead-00000000", asset_label="Dead", cdmw_pid=11, now=50.0)
    assert {row["link_id"] for row in registry.read_registry(tmp_path)} == {LINK, "Dead-00000000"}
    live = registry.live_links(tmp_path, lambda pid: pid == 10, now=60.0)
    assert [row["link_id"] for row in live] == [LINK] and not live[0]["stale"]
    assert registry.prune_registry(tmp_path, lambda pid: pid == 10) == ["Dead-00000000"]
    payload = json.loads(registry.registry_path(tmp_path).read_text())
    payload["links"].append({"link_id": "../escape-00000000", "folder": "../escape-00000000"})
    payload["links"].append({"link_id": "Ok-00000000", "folder": "../elsewhere"})
    registry.registry_path(tmp_path).write_text(json.dumps(payload))
    assert [row["link_id"] for row in registry.read_registry(tmp_path)] == [LINK]
    registry.unregister_link(tmp_path, LINK)
    assert registry.read_registry(tmp_path) == []


# -- features ---------------------------------------------------------------------

def _props(pinned):
    rows = {}
    for name, value in pinned.items():
        rows[name] = {"type": "ENUM", "enum": [value, "OTHER"]} if isinstance(value, str) else {"type": "BOOLEAN"}
    return rows


def test_pinned_options_are_exactly_12_import_and_31_export():
    assert len(features.PINNED_IMPORT) == 12
    assert len(features.PINNED_EXPORT) == 31
    assert features.PINNED_EXPORT["export_image_format"] == "AUTO"
    assert features.PINNED_EXPORT["export_animations"] is False
    assert features.PINNED_EXPORT["export_try_sparse_sk"] is False
    assert features.PINNED_IMPORT["import_shading"] == "NORMALS"


def test_feature_detection_fails_closed_naming_the_exact_option():
    imports, exports = _props(features.PINNED_IMPORT), _props(features.PINNED_EXPORT)
    features.require_options(imports, exports)
    del exports["export_rest_position_armature"]
    imports["import_shading"] = {"type": "ENUM", "enum": ["FLAT", "SMOOTH"]}
    with pytest.raises(features.FeatureError) as caught:
        features.require_options(imports, exports)
    assert caught.value.missing == ["import.import_shading=NORMALS", "export.export_rest_position_armature"]
    # Blender 5.1 builds `export_format` dynamically: no listed items is not a missing value.
    exports = _props(features.PINNED_EXPORT)
    exports["export_format"] = {"type": "ENUM", "enum": []}
    features.require_options(_props(features.PINNED_IMPORT), exports)


def test_version_notes():
    assert "older than 4.5" in features.version_note((4, 2, 0), ["5.1.1"])
    assert features.version_note((5, 1, 1), ["5.1.1"]) == ""
    assert "untested" in features.version_note((5, 3, 0), ["5.1.1"])


# -- checks -----------------------------------------------------------------------

def _quad_snapshot(**overrides):
    snapshot = {
        "object": "Body.001",
        "asset_id": "a", "part_index": 0,
        "positions": [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
        "faces": [[0, 1, 2], [0, 2, 3]],
        "vertex_ids": [0.0, 1.0, 2.0, 3.0],
        "corner_normals": [(0, 0, 1)] * 6,
        "corner_uvs": [(0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)],
        "weights": [[("Bone0", 1.0)]] * 4,
        "modifiers": [],
    }
    snapshot.update(overrides)
    if "corner_uvs" not in overrides:
        uv = {0: (0, 0), 1: (1, 0), 2: (1, 1), 3: (0, 1)}
        ids = [int(v) for v in snapshot["vertex_ids"]] if snapshot["vertex_ids"] else list(range(4))
        snapshot["corner_uvs"] = [uv.get(ids[i], (0, 0)) for face in snapshot["faces"] for i in face]
    if "corner_normals" not in overrides:
        snapshot["corner_normals"] = [(0, 0, 1)] * sum(len(face) for face in snapshot["faces"])
    return snapshot


def _quad_expected(**overrides):
    expected = {"name": "Body", "asset_id": "a", "part_index": 0, "vertex_count": 4,
                "topology": checks.topology_signature([[0, 1, 2], [0, 2, 3]]), "skinned": True,
                "palette": ["Bone0", "Bone1", "Bone2", "Bone3", "Bone4", "Bone5", "Bone6"], "max_influences": 6,
                "source_normals": [(0, 0, 1)] * 4}
    expected.update(overrides)
    return expected


def _codes(findings):
    return sorted({f.code for f in findings})


def test_a_clean_part_passes_every_rule():
    assert checks.check_part(_quad_snapshot(), _quad_expected()) == []


def test_moving_vertices_and_regrouping_faces_is_still_the_same_topology():
    moved = _quad_snapshot(positions=[(0, 0, 0.5), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
    assert checks.check_part(moved, _quad_expected()) == []
    # Blender turned the two triangles into one quad: same triangles in id space.
    quad = _quad_snapshot(faces=[[0, 1, 2, 3]])
    assert checks.check_part(quad, _quad_expected()) == []


def test_identity_and_topology_codes():
    assert _codes(checks.check_part(_quad_snapshot(vertex_ids=None), _quad_expected())) == ["ID_MISSING"]
    assert _codes(checks.check_part(_quad_snapshot(vertex_ids=[0, 1, 2, 9]), _quad_expected())) == ["ID_INVALID"]
    assert _codes(checks.check_part(_quad_snapshot(vertex_ids=[0, 1, 2, 2.5]), _quad_expected())) == ["ID_INVALID"]
    flipped = _quad_snapshot(faces=[[0, 2, 1], [0, 2, 3]])
    assert _codes(checks.check_part(flipped, _quad_expected())) == ["TOPOLOGY_CHANGED"]
    extra = _quad_snapshot(positions=[*_quad_snapshot()["positions"], (2, 2, 0)], vertex_ids=[0, 1, 2, 3, 3],
                           weights=[[("Bone0", 1.0)]] * 5, faces=[[0, 1, 2], [0, 2, 3], [3, 2, 4]])
    assert "TOPOLOGY_CHANGED" in _codes(checks.check_part(extra, _quad_expected()))


def test_a_ripped_vertex_that_moved_is_topology_even_with_the_same_signature():
    # Vertex 3 duplicated (same id) and the copy moved: ids, count and signature all match.
    ripped = _quad_snapshot(positions=[(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 0.3)],
                            vertex_ids=[0, 1, 2, 3, 0], weights=[[("Bone0", 1.0)]] * 5,
                            faces=[[0, 1, 2], [4, 2, 3]])
    assert checks.topology_signature([[0, 1, 2], [0, 2, 3]]) == _quad_expected()["topology"]
    assert "TOPOLOGY_CHANGED" in _codes(checks.check_part(ripped, _quad_expected()))
    # A copy that only differs in its normal is a split CDMW folds back.
    split = _quad_snapshot(positions=[(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 0)],
                           vertex_ids=[0, 1, 2, 3, 0], weights=[[("Bone0", 1.0)]] * 5,
                           faces=[[0, 1, 2], [4, 2, 3]])
    assert checks.check_part(split, _quad_expected()) == []


def test_hard_edges_and_uv_seams():
    tilt = math.radians(40)
    hard = _quad_snapshot()
    hard["corner_normals"] = [(0, 0, 1)] * 3 + [(0, math.sin(tilt), math.cos(tilt))] * 3
    assert _codes(checks.check_part(hard, _quad_expected(source_normals=[(1, 0, 0)] * 4))) == ["HARD_EDGE"]
    # One corner still carries the source normal: CDMW keeps it, so this folds.
    assert checks.check_part(hard, _quad_expected()) == []
    seam = _quad_snapshot()
    seam["corner_uvs"] = [(0, 0), (1, 0), (1, 1), (0.5, 0), (1, 1), (0, 1)]
    assert _codes(checks.check_part(seam, _quad_expected())) == ["UV_SEAM_ADDED"]


def test_weight_rules_follow_the_package_limit():
    six = [[(f"Bone{i}", 1 / 6) for i in range(6)]] * 4
    five = [[(f"Bone{i}", 0.2) for i in range(5)]] * 4
    assert checks.check_part(_quad_snapshot(weights=six), _quad_expected()) == []
    cloth = _quad_expected(max_influences=None, has_cloth_binding=True)
    found = checks.check_part(_quad_snapshot(weights=five), cloth)
    assert _codes(found) == ["INFLUENCE_LIMIT"] and "cloth binding keeps 4" in found[0].message
    assert found[0].fixer == "limit_weights"
    seven = [[(f"Bone{i}", 1 / 7) for i in range(7)]] * 4
    assert _codes(checks.check_part(_quad_snapshot(weights=seven), _quad_expected())) == ["INFLUENCE_LIMIT"]
    zero = _quad_snapshot(weights=[[("Bone0", 0.0)], [("Bone0", 1.0)], [("Bone0", 1.0)], [("Bone0", 1.0)]])
    assert _codes(checks.check_part(zero, _quad_expected())) == ["ZERO_WEIGHT"]
    unknown = _quad_snapshot(weights=[[("Spine", 1.0)]] + [[("Bone0", 1.0)]] * 3)
    assert _codes(checks.check_part(unknown, _quad_expected())) == ["UNKNOWN_BONE"]
    nan = _quad_snapshot(positions=[(0, 0, float("nan")), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
    assert "NON_FINITE" in _codes(checks.check_part(nan, _quad_expected()))


def test_mixed_cloth_limits_follow_the_original_ids_after_blender_reorders_vertices():
    cloth = _quad_expected(max_influences=4, has_cloth_binding=True, vertex_influence_limits="4466")
    six = [(f"Bone{i}", 1 / 6) for i in range(6)]
    four = [(f"Bone{i}", 0.25) for i in range(4)]
    snapshot = _quad_snapshot(vertex_ids=[2, 3, 0, 1], weights=[six, six, four, four])
    assert checks.check_part(snapshot, cloth) == []
    for bad in (None, "6666", "44", "4476"):
        assert _codes(checks.check_part(snapshot, {**cloth, "vertex_influence_limits": bad})) == ["INFLUENCE_LIMIT"]
    snapshot["weights"][2] = six
    finding, = checks.check_part(snapshot, cloth)
    assert finding.code == "INFLUENCE_LIMIT" and tuple(finding.elements) == (2,)
    snapshot["weights"][0] = [(f"Bone{i}", 1 / 7) for i in range(7)]
    finding, = checks.check_part(snapshot, cloth)
    assert tuple(finding.elements) == (0, 2)


def test_warnings_and_information_codes():
    snapshot = _quad_snapshot(
        positions=[*_quad_snapshot()["positions"], (5, 5, 5)], vertex_ids=[0, 1, 2, 3, 3],
        weights=[[("Bone0", 1.0)]] * 5,
        modifiers=[{"type": "SUBSURF", "name": "Subdivision"}, {"type": "DISPLACE", "name": "Displace"},
                   {"type": "ARMATURE", "name": "Armature"}, {"type": "MIRROR", "enabled": False}],
        transform_changed=True, shape_keys=[{"name": "Basis", "value": 0.0}, {"name": "Smile", "value": 0.4}],
        normals_edited=True, unreturned=["UV1", "Color"])
    codes = _codes(checks.check_part(snapshot, _quad_expected()))
    assert codes == ["LOOSE_VERTICES", "MODIFIER_NOT_SENT", "MODIFIER_TOPOLOGY", "NORMALS_EDITED", "NOT_RETURNED",
                     "SHAPE_KEY_ACTIVE", "TOPOLOGY_CHANGED", "TRANSFORM_CHANGED"]
    assert set(codes) <= set(checks.RULES)


def test_scene_rules_find_missing_and_duplicated_parts_and_respect_dirty_pieces():
    parts = [_quad_expected(), _quad_expected(part_index=1, name="Trim"), _quad_expected(asset_id="b", name="Boots")]
    snaps = [_quad_snapshot(), _quad_snapshot(part_index=1), _quad_snapshot(part_index=1, object="Trim.001"),
             _quad_snapshot(asset_id="b", part_index=7)]
    found = checks.check_scene(snaps, parts, extra_objects=["Cube"])
    by_code = {f.code: f for f in found}
    assert set(by_code) == {"PART_DUPLICATED", "PART_MISSING", "EXTRA_OBJECT"}
    assert by_code["PART_MISSING"].part == "Boots"
    assert checks.check_scene(snaps[:1], parts, dirty_only=["a"]) [0].code == "PART_MISSING"
    assert [f.code for f in checks.check_scene(snaps[:2], parts, dirty_only=["a"])] == []
    summary = checks.summarize(found, "edit")
    assert summary["blocked"] and summary["blocking_codes"] == ["PART_DUPLICATED", "PART_MISSING"]


def test_route_blocking_matches_the_plan_table():
    assert checks.RULES["TOPOLOGY_CHANGED"][1] == frozenset({"edit"})
    found = [checks.finding("TOPOLOGY_CHANGED", "Body", "x"), checks.finding("LOOSE_VERTICES", "Body", "y")]
    assert [f.code for f in checks.blocking(found, "edit")] == ["TOPOLOGY_CHANGED"]
    assert checks.blocking(found, "replacement") == []
    assert checks.finding("TOPOLOGY_CHANGED", "Body", "x").suggest_route == "replacement"


def test_weight_helpers():
    limited = checks.limit_and_normalize([("a", 0.4), ("b", 0.3), ("c", 0.2), ("d", 0.05), ("e", 0.05)], 4)
    assert [n for n, _w in limited] == ["a", "b", "c", "d"]
    assert sum(w for _n, w in limited) == pytest.approx(1.0)
    assert checks.limit_and_normalize([("a", 0.0)], 4) == []
    parents = {"Hand_L": "Forearm_L", "Forearm_L": "UpperArm_L", "UpperArm_L": None}
    assert checks.remap_to_palette("Hand_L", parents, ["UpperArm_L"]) == "UpperArm_L"
    assert checks.remap_to_palette("Hand_L", parents, ["Spine"]) is None


# -- rule parity with CDMW's importer --------------------------------------------

def test_split_and_influence_rules_match_cdmw():
    from cdmw.modding import mesh_interchange_identity as identity
    from cdmw.modding.mesh_pac_skin_contract import pac_skin_row_capacity
    from cdmw.modding.mesh_parser import PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_OFFSET

    assert checks.SOURCE_NORMAL_TOLERANCE == identity._SOURCE_NORMAL_TOLERANCE
    assert checks.COPY_NORMAL_TOLERANCE == pytest.approx(identity._COPY_NORMAL_TOLERANCE, abs=1e-15)
    record = bytearray(40)
    record[PAC_SKIN_GATE_OFFSET] = PAC_SKIN_GATE_DISABLED
    assert pac_skin_row_capacity(bytes(record), 0) == checks.ORDINARY_MAX_INFLUENCES
    record[PAC_SKIN_GATE_OFFSET] = 0xC0
    assert pac_skin_row_capacity(bytes(record), 0) == checks.CLOTH_RETAINED_MAX_INFLUENCES


def test_split_normal_folding_agrees_with_cdmw_on_random_corners():
    from types import SimpleNamespace

    from cdmw.modding.mesh_interchange_identity import _split_normal

    rng = random.Random(7)

    def unit():
        v = [rng.gauss(0, 1) for _ in range(3)]
        n = math.hypot(*v)
        return tuple(x / n for x in v)

    def near(base, degrees):
        axis = unit()
        mix = [b + a * math.tan(math.radians(degrees)) for b, a in zip(base, axis)]
        n = math.hypot(*mix)
        return tuple(x / n for x in mix)

    agreed = 0
    for case in range(400):
        base = unit()
        copies = [near(base, rng.choice([0.01, 5, 12, 20, 35, 60])) for _ in range(rng.randint(2, 4))]
        source = rng.choice([base, copies[0], unit(), tuple(-v for v in copies[-1])])
        part = SimpleNamespace(normals=list(copies))
        try:
            _split_normal(part, list(range(len(copies))), source, "Part", 0)
            cdmw_folds = True
        except ValueError:
            cdmw_folds = False
        assert checks.split_normal_folds(copies, source) is cdmw_folds, case
        agreed += 1
    assert agreed == 400


# -- glb_verify -------------------------------------------------------------------

def _authored_glb(tmp_path):
    from cdmw.modding.mesh_glb_interchange import export_glb
    from tests.test_mesh_interchange_authoring import authored_mesh

    files = export_glb(authored_mesh(tmp_path / "source"), tmp_path / "out", "mesh")
    return Path(files[0]).read_bytes()


def _rewrite_json(data: bytes, edit) -> bytes:
    document, binary = glb_verify.parse_glb(data)
    edit(document)
    raw = json.dumps(document).encode()
    raw += b" " * (-len(raw) % 4)
    total = 12 + 8 + len(raw) + (8 + len(binary) if binary else 0)
    out = struct.pack("<III", glb_verify.GLB_MAGIC, 2, total) + struct.pack("<II", len(raw), glb_verify.CHUNK_JSON) + raw
    if binary:
        out += struct.pack("<II", len(binary), glb_verify.CHUNK_BIN) + binary
    return out


def test_glb_verify_reads_a_cdmw_export(tmp_path):
    data = _authored_glb(tmp_path)
    summary = glb_verify.verify_glb(data, require_vertex_ids=True, expected_parts=[{"mesh": "Body", "vertices": 3}],
                                    max_influences={"Body": 6})
    assert summary["meshes"][0]["primitives"][0]["has_vertex_ids"]
    assert summary["meshes"][0]["primitives"][0]["max_influences"] == 2
    tables = glb_verify.part_tables(data)
    assert tables["Body"]["vertex_count"] == 3
    assert tables["Body"]["topology"] == checks.topology_signature([[0, 1, 2]])
    assert tables["Body"]["source_normals"][0] == pytest.approx([0, 0, 1])


def test_glb_verify_detects_tampering(tmp_path):
    data = _authored_glb(tmp_path)
    cases = {
        "GLB_LENGTH": data[:-4],
        "GLB_MAGIC": b"xxxx" + data[4:],
        "GLB_VERSION": data[:4] + struct.pack("<I", 1) + data[8:],
        "GLB_CHUNK": data[:16] + struct.pack("<I", glb_verify.CHUNK_BIN) + data[20:],
    }
    for code, tampered in cases.items():
        with pytest.raises(glb_verify.GlbError) as caught:
            glb_verify.verify_glb(tampered)
        assert caught.value.code == code, code

    def overrun(document):
        document["accessors"][0]["count"] += 1000

    with pytest.raises(glb_verify.GlbError) as caught:
        glb_verify.verify_glb(_rewrite_json(data, overrun))
    assert caught.value.code == "GLB_ACCESSOR"

    def drop_ids(document):
        del document["meshes"][0]["primitives"][0]["attributes"]["_CDMW_VERTEX_ID"]

    no_ids = _rewrite_json(data, drop_ids)
    glb_verify.verify_glb(no_ids)
    with pytest.raises(glb_verify.GlbError) as caught:
        glb_verify.verify_glb(no_ids, require_vertex_ids=True)
    assert caught.value.code == "ID_MISSING"

    def rename(document):
        document["meshes"][0]["name"] = "Body.001"

    with pytest.raises(glb_verify.GlbError) as caught:
        glb_verify.verify_glb(_rewrite_json(data, rename), max_influences={"Body": 4})
    assert caught.value.code == "PART_MISSING"
    with pytest.raises(glb_verify.GlbError) as caught:
        glb_verify.verify_glb(data, max_influences={"Body": 1})
    assert caught.value.code == "INFLUENCE_LIMIT"


def test_glb_verify_refuses_non_finite_positions(tmp_path):
    data = bytearray(_authored_glb(tmp_path))
    document, binary = glb_verify.parse_glb(bytes(data))
    accessor = document["accessors"][document["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    view = document["bufferViews"][accessor["bufferView"]]
    json_length = struct.unpack_from("<I", data, 12)[0]
    offset = 20 + json_length + 8 + view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    struct.pack_into("<f", data, offset, float("nan"))
    with pytest.raises(glb_verify.GlbError) as caught:
        glb_verify.verify_glb(bytes(data))
    assert caught.value.code == "NON_FINITE"


def test_every_tested_blender_version_has_its_proof_on_disk():
    listing = json.loads((ADDON / "tested_versions.json").read_text(encoding="utf-8-sig"))
    repo = ADDON.parents[2]
    for row in listing["versions"]:
        proof = repo / row["proof"]
        assert proof.is_file(), row
        assert json.loads(proof.read_text(encoding="utf-8-sig"))["blender"] == row["version"]


def test_animation_route_and_pinned_animation_export_contract(tmp_path):
    assert "animation" in protocol.RETURN_ROUTES
    assert features.PINNED_EXPORT["export_animations"] is False
    assert features.PINNED_ANIMATION_EXPORT["export_animations"] is True
    assert features.PINNED_ANIMATION_EXPORT["export_rest_position_armature"] is False
    assert features.PINNED_ANIMATION_EXPORT["export_apply"] is False
    payload = tmp_path / "returns" / "000001" / "animation.glb"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"glTF")
    msg = protocol.make_message(
        protocol.TO_CDMW,
        "anim-12345678",
        1,
        "return_ready",
        {
            "route": "animation",
            "generation": 1,
            "include_textures": False,
            "files": [protocol.file_ref(tmp_path, payload, role="asset", asset_id="animation")],
        },
    )
    protocol.validate_message(msg, direction=protocol.TO_CDMW, link_id="anim-12345678", expected_seq=1)


def test_browse_and_hub_status_messages_round_trip_and_validate():
    req = protocol.make_message(protocol.TO_CDMW, LINK, 1, "search_request",
                                {"request_id": 1, "kind": "mesh", "query": "plate armor", "ext": ".pac", "limit": 50})
    protocol.decode_message(protocol.encode_message(req), direction=protocol.TO_CDMW, link_id=LINK, expected_seq=1)
    pull = protocol.make_message(protocol.TO_CDMW, LINK, 2, "asset_pull_request",
                                 {"kind": "mesh", "path": "character/model/1_pc/1_phm/body.pac"})
    protocol.decode_message(protocol.encode_message(pull), direction=protocol.TO_CDMW, link_id=LINK, expected_seq=2)
    status = protocol.make_message(protocol.TO_BLENDER, LINK, 1, "hub_status",
                                   {"archives_loaded": True, "archive_entries": 42})
    protocol.decode_message(protocol.encode_message(status), direction=protocol.TO_BLENDER, link_id=LINK, expected_seq=1)
    res = protocol.make_message(protocol.TO_BLENDER, LINK, 2, "search_results",
                                {"request_id": 1, "kind": "mesh", "total": 1, "results": [{"path": "a.pac"}]})
    protocol.decode_message(protocol.encode_message(res), direction=protocol.TO_BLENDER, link_id=LINK, expected_seq=2)

    for bad_type, bad_body, code in (
        ("search_request", {"kind": "audio", "query": "x", "limit": 10}, "BROWSE_KIND"),
        ("search_request", {"kind": "mesh", "query": "x", "limit": 0}, "BROWSE_LIMIT"),
        ("asset_pull_request", {"kind": "mesh", "path": "   "}, "BROWSE_PATH"),
    ):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.make_message(protocol.TO_CDMW, LINK, 1, bad_type, bad_body)
        assert caught.value.code == code
    with pytest.raises(protocol.ProtocolError) as caught:
        protocol.make_message(protocol.TO_BLENDER, LINK, 1, "search_results", {"results": "bad"})
    assert caught.value.code == "SEARCH_RESULTS"


def test_v3_protocol_messages_and_plain_explanations_validate(tmp_path):
    assert protocol.ADDON_VERSION == "3.4.1"
    assert "all" in protocol.BROWSE_CATEGORIES
    assert {"game_file", "dmm_mod", "live_preview"} <= set(protocol.EXPORT_MODES)

    glb = tmp_path / "exports" / "out.glb"
    glb.parent.mkdir(parents=True)
    glb.write_bytes(b"glTF")

    valid = [
        protocol.make_message(
            protocol.TO_CDMW,
            LINK,
            1,
            "search_request",
            {"request_id": 5, "kind": "mesh", "category": "weapons", "query": "sword", "limit": 25},
        ),
        protocol.make_message(
            protocol.TO_CDMW,
            LINK,
            2,
            "local_import_request",
            {"path": str(glb.with_suffix(".pac")), "options": {"load_textures": True}},
        ),
        protocol.make_message(
            protocol.TO_CDMW,
            LINK,
            3,
            "config_update",
            {"game_root": "C:/Games/CrimsonDesert", "dmm_mods_root": "C:/DMM/mods"},
        ),
        protocol.make_message(
            protocol.TO_CDMW,
            LINK,
            4,
            "export_request",
            {
                "request_id": 6,
                "mode": "game_file",
                "route": "auto",
                "output_path": str(tmp_path / "out.pac"),
                "files": [protocol.file_ref(tmp_path, glb, role="asset", asset_id="piece_0")],
            },
        ),
        protocol.make_message(
            protocol.TO_CDMW,
            LINK,
            5,
            "export_request",
            {"request_id": 7, "mode": "live_preview", "route": "edit"},
        ),
    ]
    for idx, msg in enumerate(valid, 1):
        protocol.decode_message(protocol.encode_message(msg), direction=protocol.TO_CDMW, link_id=LINK, expected_seq=idx)

    res = protocol.make_message(
        protocol.TO_BLENDER,
        LINK,
        1,
        "export_result",
        {"request_id": 6, "ok": True, "mode": "game_file", "output_path": "out.pac", "message": "Exported"},
    )
    protocol.decode_message(protocol.encode_message(res), direction=protocol.TO_BLENDER, link_id=LINK, expected_seq=1)

    for direction, mtype, bad_body, code in (
        (protocol.TO_CDMW, "search_request", {"kind": "mesh", "category": "bogus", "limit": 10}, "BROWSE_CATEGORY"),
        (protocol.TO_CDMW, "local_import_request", {"path": "   "}, "LOCAL_PATH"),
        (protocol.TO_CDMW, "export_request", {"mode": "upload", "route": "edit"}, "EXPORT_MODE"),
        (protocol.TO_CDMW, "export_request", {"mode": "game_file", "route": "edit"}, "RETURN_FILES"),
        (protocol.TO_CDMW, "config_update", {"game_root": 123}, "CONFIG_VALUE"),
        (protocol.TO_BLENDER, "export_result", {"ok": "yes"}, "EXPORT_RESULT"),
    ):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.make_message(direction, LINK, 1, mtype, bad_body)
        assert caught.value.code == code

    text = checks.plain_explanation({"code": "INFLUENCE_LIMIT", "max_influences": 4})
    assert "4 on cloth" in text and "Fix" in text


def test_rig_tools_pair_bone_boundaries_and_session_no_draw_mode_switch(monkeypatch) -> None:
    import importlib
    import sys
    from types import SimpleNamespace

    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(),
        data=SimpleNamespace(objects=[]),
        ops=SimpleNamespace(object=SimpleNamespace(mode_set=lambda **_kw: None)),
        props=SimpleNamespace(),
        types=SimpleNamespace(Panel=object, Operator=object, PropertyGroup=object, UIList=object, Menu=object, AddonPreferences=object),
        utils=SimpleNamespace(),
        app=SimpleNamespace(translations=SimpleNamespace()),
    )
    fake_mathutils = SimpleNamespace(
        Matrix=lambda *a: a,
        Vector=lambda v: v,
        kdtree=SimpleNamespace(KDTree=object),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "mathutils", fake_mathutils)

    rig_tools = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.rig_tools")
    assert rig_tools._pair_bone_name("Bip01 L Thigh") == "Bip01 R Thigh"
    assert rig_tools._pair_bone_name("Bip01_R_Calf") == "Bip01_L_Calf"
    assert rig_tools._pair_bone_name("Arm.L") == "Arm.R"
    assert rig_tools._pair_bone_name("Hip_Leg") is None
    assert rig_tools._bone_side("Bip01_Lower") == ""
    assert rig_tools._bone_side("Hand_L") == "L"

    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session.blender_io, "tagged_parts", lambda _lid: [SimpleNamespace(name="Part0", get=lambda k, d="": d)])
    sess = object.__new__(addon_session.BridgeSession)
    sess.link_id = "l1"
    sess.link_kind = "edit"
    sess.package = {}
    sess.pulled_assets = {}
    sess.active_animation = None
    sess.check = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("Panel.draw must not run check()/mode_set"))
    ctx = sess.detect_export_context(inspect_mesh=False)
    assert ctx["kind"] == "mesh_edit" and ctx["ready"] is True


def test_preview_protocol_validation_and_weights_omitted_check(tmp_path) -> None:
    png = tmp_path / "preview.png"
    png.write_bytes(b"PNG")
    assert protocol.RIG_DISPLAY_MODES == ("connected", "stick", "hidden", "octahedral")

    valid_req = protocol.make_message(
        protocol.TO_CDMW,
        LINK,
        1,
        "preview_request",
        {
            "request_id": 11,
            "kind": "mesh",
            "path": "character/outfit.pac",
            "size": 256,
            "yaw_degrees": 90.0,
            "pitch_degrees": 10.0,
        },
    )
    protocol.decode_message(protocol.encode_message(valid_req), direction=protocol.TO_CDMW, link_id=LINK, expected_seq=1)

    valid_res = protocol.make_message(
        protocol.TO_BLENDER,
        LINK,
        1,
        "preview_ready",
        {
            "request_id": 11,
            "ok": True,
            "kind": "mesh",
            "path": "character/outfit.pac",
            "summary": "2 part(s) · textured",
            "backend": "resident_wgpu",
            "cached": False,
            "files": [protocol.file_ref(tmp_path, png, role="preview", asset_id="preview")],
        },
    )
    protocol.decode_message(protocol.encode_message(valid_res), direction=protocol.TO_BLENDER, link_id=LINK, expected_seq=1)

    for direction, mtype, bad_body, code in (
        (protocol.TO_CDMW, "preview_request", {"kind": "bogus", "path": "a.pac"}, "BROWSE_KIND"),
        (protocol.TO_CDMW, "preview_request", {"kind": "mesh", "path": "   "}, "BROWSE_PATH"),
        (protocol.TO_CDMW, "preview_request", {"kind": "mesh", "path": "a.pac", "size": 9999}, "PREVIEW_SIZE"),
        (protocol.TO_CDMW, "preview_request", {"kind": "mesh", "path": "a.pac", "yaw_degrees": "nan"}, "PREVIEW_CAMERA"),
        (protocol.TO_BLENDER, "preview_ready", {"ok": "yes"}, "PREVIEW_RESULT"),
    ):
        with pytest.raises(protocol.ProtocolError) as caught:
            protocol.make_message(direction, LINK, 1, mtype, bad_body)
        assert caught.value.code == code

    unskinned_snap = _quad_snapshot(weights=[[] for _ in range(4)])
    omitted_expected = _quad_expected(weights_omitted=True, skinned=True)
    assert checks.check_part(unskinned_snap, omitted_expected) == []


def test_addon_import_popup_metrics_and_preview_size(monkeypatch) -> None:
    import importlib
    import sys
    from types import SimpleNamespace

    class _Operator:
        pass

    class _ExportHelper:
        pass

    class _ImportHelper:
        pass

    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(),
        data=SimpleNamespace(objects=[]),
        ops=SimpleNamespace(object=SimpleNamespace(mode_set=lambda **_kw: None)),
        props=SimpleNamespace(
            BoolProperty=lambda **_kw: None,
            CollectionProperty=lambda **_kw: None,
            EnumProperty=lambda **_kw: None,
            IntProperty=lambda **_kw: None,
            PointerProperty=lambda **_kw: None,
            StringProperty=lambda **_kw: None,
        ),
        types=SimpleNamespace(Panel=_Operator, Operator=_Operator, PropertyGroup=_Operator, UIList=_Operator, Menu=_Operator, AddonPreferences=_Operator),
        utils=SimpleNamespace(),
        app=SimpleNamespace(translations=SimpleNamespace()),
    )

    fake_bpy_extras = SimpleNamespace(io_utils=SimpleNamespace(ExportHelper=_ExportHelper, ImportHelper=_ImportHelper))
    fake_mathutils = SimpleNamespace(
        Matrix=lambda *a: a,
        Vector=lambda v: v,
        kdtree=SimpleNamespace(KDTree=object),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bpy.props", fake_bpy.props)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "bpy_extras", fake_bpy_extras)
    monkeypatch.setitem(sys.modules, "bpy_extras.io_utils", fake_bpy_extras.io_utils)
    monkeypatch.setitem(sys.modules, "mathutils", fake_mathutils)

    previews_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.previews")
    ui_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    assert previews_mod.DEFAULT_PREVIEW_SIZE == 512

    def ctx(w: int, h: int, *, sys_scale: float = 1.0, view_scale: float = 1.0, region_w: int = 360):
        return SimpleNamespace(
            window=SimpleNamespace(width=w, height=h),
            region=SimpleNamespace(width=region_w),
            preferences=SimpleNamespace(
                system=SimpleNamespace(ui_scale=sys_scale),
                view=SimpleNamespace(ui_scale=view_scale),
            ),
        )

    w1080, split1080, rows1080, icon1080 = ui_mod._import_popup_metrics(ctx(1920, 1080), show_preview=True)
    assert w1080 == 1320 and split1080 == 0.45 and rows1080 >= 20 and icon1080 == 26.0

    w125, split125, rows125, icon125 = ui_mod._import_popup_metrics(
        ctx(1920, 1080, sys_scale=1.25), show_preview=True
    )
    assert 1000 <= w125 <= 1320 and split125 == 0.45 and rows125 >= 18 and 20.0 <= icon125 <= 26.0

    w720, split720, rows720, icon720 = ui_mod._import_popup_metrics(ctx(1280, 720), show_preview=True)
    assert 960 <= w720 <= 1200 and split720 == 0.45 and rows720 >= 12 and 15.0 <= icon720 <= 20.0

    # Background mode: system.ui_scale == 0.0 must fall back cleanly instead of dividing by zero.
    w_bg, _s_bg, _r_bg, icon_bg = ui_mod._import_popup_metrics(
        ctx(1920, 1080, sys_scale=0.0, view_scale=1.0), show_preview=True
    )
    assert w_bg == 1320 and icon_bg == 26.0

    w_noprev, split_noprev, rows_noprev, _icon_noprev = ui_mod._import_popup_metrics(
        ctx(1920, 1080), show_preview=False
    )
    assert w_noprev == 960 and split_noprev == 1.0 and rows_noprev >= 18

    # Toggling preview off/on mid-dialog respects existing dialog_width.
    w_mid, split_mid, _r_mid, _i_mid = ui_mod._import_popup_metrics(
        ctx(1920, 1080), show_preview=False, dialog_width=1320
    )
    assert w_mid == 1320 and split_mid == 1.0


def test_addon_search_coalescing_stale_drop_preview_cache_and_adaptive_timer(tmp_path, monkeypatch):
    import importlib
    import sys
    from types import SimpleNamespace
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, protocol
    from tests.blender_bridge_helpers import FakeBlender
    from tests.test_mesh_interchange_authoring import authored_mesh
    from cdmw.modding.mesh_glb_interchange import export_glb

    # 1. Verify glb_verify iter_unpack fast path matches part_tables_from_parsed.
    mesh = authored_mesh(tmp_path / "src")
    glb_path = Path(export_glb(mesh, tmp_path / "exp", "part")[0])
    glb_bytes = glb_path.read_bytes()
    doc, binary = glb_verify.parse_glb(glb_bytes)
    assert glb_verify.part_tables(glb_bytes) == glb_verify.part_tables_from_parsed(doc, binary)

    class _Operator:
        pass

    class _ExportHelper:
        pass

    class _ImportHelper:
        pass

    scene_state = SimpleNamespace(
        browse_source="FAVORITES",
        browse_category="all",
        search_query="",
        hide_lods=True,
        show_preview=True,
        preview_angle="front",
        search_results=[],
        search_index=0,
    )
    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(scene=SimpleNamespace(cdmw_bridge=scene_state)),
        data=SimpleNamespace(objects=[]),
        ops=SimpleNamespace(object=SimpleNamespace(mode_set=lambda **_kw: None)),
        props=SimpleNamespace(
            BoolProperty=lambda **_kw: None,
            CollectionProperty=lambda **_kw: None,
            EnumProperty=lambda **_kw: None,
            IntProperty=lambda **_kw: None,
            PointerProperty=lambda **_kw: None,
            StringProperty=lambda **_kw: None,
        ),
        types=SimpleNamespace(Panel=_Operator, Operator=_Operator, PropertyGroup=_Operator, UIList=_Operator, Menu=_Operator, AddonPreferences=_Operator),
        utils=SimpleNamespace(previews=SimpleNamespace(new=lambda: {}, remove=lambda _c: None)),
        app=SimpleNamespace(translations=SimpleNamespace(), background=True, timers=SimpleNamespace(is_registered=lambda _fn: True)),
    )
    fake_bpy_extras = SimpleNamespace(io_utils=SimpleNamespace(ExportHelper=_ExportHelper, ImportHelper=_ImportHelper))
    fake_mathutils = SimpleNamespace(Matrix=lambda *a: a, Vector=lambda v: v, kdtree=SimpleNamespace(KDTree=object))
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bpy.props", fake_bpy.props)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "bpy_extras", fake_bpy_extras)
    monkeypatch.setitem(sys.modules, "bpy_extras.io_utils", fake_bpy_extras.io_utils)
    monkeypatch.setitem(sys.modules, "mathutils", fake_mathutils)

    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    addon_previews = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.previews")
    addon_ui = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    monkeypatch.setattr(addon_ui, "bpy", fake_bpy)
    addon_previews.clear()

    link_root = tmp_path / "ws" / "CDMW-deadbeef"
    link_root.mkdir(parents=True)
    sess = addon_session.BridgeSession(link_root, "CDMW-deadbeef")
    sess.state = "connected"
    sess.archives_loaded = True
    try:
        # 2. Stale search_results (request_id < search_seq) are dropped cleanly.
        sess.request_search("mesh", "first")
        req2 = sess.request_search("mesh", "second")
        assert req2["body"]["request_id"] == 2
        assert addon_session.pump_all() == addon_session.ACTIVE_PUMP_INTERVAL
        sess._handle({"type": "search_results", "body": {"request_id": 1, "query": "first", "results": [{"path": "stale.pac"}], "total": 1}})
        assert sess.search_pending is True
        assert sess.search_results == []
        sess._handle({"type": "search_results", "body": {"request_id": 2, "query": "second", "results": [{"path": "fresh.pac"}], "total": 1}})
        assert sess.search_pending is False
        assert sess.search_results == [{"path": "fresh.pac"}]
        assert addon_session.pump_all() == addon_session.IDLE_PUMP_INTERVAL

        # 3. Preview local _meta_cache avoids redundant preview_request for cached angles/items.
        sent_previews = []
        fake_hub = SimpleNamespace(
            request_preview=lambda kind, path, **kw: sent_previews.append((kind, path, kw.get("yaw_degrees"))) or len(sent_previews)
        )
        req_id = addon_previews.request_for(fake_hub, "mesh", "a.pac", angle="front")
        assert req_id == 1 and len(sent_previews) == 1
        assert addon_previews.on_preview_ready(sess, {"request_id": 1, "ok": True, "kind": "mesh", "path": "a.pac", "summary": "a", "files": []})
        addon_previews.request_for(fake_hub, "mesh", "b.pac", angle="front")
        assert len(sent_previews) == 2
        assert addon_previews.on_preview_ready(sess, {"request_id": 2, "ok": True, "kind": "mesh", "path": "b.pac", "summary": "b", "files": []})
        # Switching back to a.pac hits local _meta_cache without sending a new request_preview!
        assert addon_previews.request_for(fake_hub, "mesh", "a.pac", angle="front") == 0
        assert len(sent_previews) == 2
        assert addon_previews.state()["summary"] == "a" and addon_previews.state()["cached"] is True
        # force=True still re-requests.
        assert addon_previews.request_for(fake_hub, "mesh", "a.pac", angle="front", force=True) == 3

        # 4. CDMW_OT_set_category triggers one search request even when browse_source + browse_category both update.
        search_reqs = []
        monkeypatch.setattr(addon_ui, "_request_current_search", lambda s: search_reqs.append((s.browse_source, s.browse_category)))
        op = SimpleNamespace(category="weapons")
        res = addon_ui.CDMW_OT_set_category.execute(op, SimpleNamespace(scene=SimpleNamespace(cdmw_bridge=scene_state)))
        assert res == {"FINISHED"}
        assert search_reqs == [("ARCHIVE", "weapons")]
    finally:
        addon_previews.clear()
        sess.goodbye("test")


def test_shutdown_on_exit_sends_goodbye_without_touching_bpy_context(tmp_path, monkeypatch):
    import importlib
    import sys
    from types import SimpleNamespace

    context_accesses: list[str] = []

    class _PoisonContext:
        def __getattr__(self, name: str):
            context_accesses.append(name)
            raise AssertionError(f"bpy.context.{name} must not be accessed during exit")

    fake_bpy = SimpleNamespace(
        context=_PoisonContext(),
        data=SimpleNamespace(objects=[]),
        ops=SimpleNamespace(),
        types=SimpleNamespace(),
        utils=SimpleNamespace(),
        app=SimpleNamespace(background=True),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)

    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)

    link_root = tmp_path / "ws" / "CDMW-00000001"
    link_root.mkdir(parents=True)
    sess = addon_session.BridgeSession(link_root, "CDMW-00000001")
    try:
        addon_session._shutdown_on_exit()
        assert context_accesses == []
        assert sess.closed is True
        assert addon_session.active_sessions() == []

        cdmw_mailbox = mailbox.Mailbox(link_root, "CDMW-00000001", outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
        received = cdmw_mailbox.receive()
        assert [(m["type"], m["body"]) for m in received] == [("goodbye", {"reason": "blender_exit"})]

        # Re-enabling / normal disconnect still runs _tag_redraw() via bpy.context.window_manager.
        addon_session.register_exit_handler()
        wm_accesses: list[str] = []

        class _InteractiveContext:
            @property
            def window_manager(self):
                wm_accesses.append("window_manager")
                return None

        monkeypatch.setattr(fake_bpy, "context", _InteractiveContext())
        link_root_2 = tmp_path / "ws" / "CDMW-00000002"
        link_root_2.mkdir(parents=True)
        sess2 = addon_session.BridgeSession(link_root_2, "CDMW-00000002")
        sess2.goodbye("user")
        assert wm_accesses == ["window_manager"]
        assert sess2.closed is True
    finally:
        for leftover in addon_session.active_sessions():
            leftover.goodbye("cleanup", redraw=False)
        addon_session.register_exit_handler()


def test_blender_addon_defaults_textures_off_for_faster_imports():
    import ast

    ui_path = Path(__file__).resolve().parents[1] / "cdmw" / "blender_addon" / "cdmw_blender_bridge" / "ui.py"
    tree = ast.parse(ui_path.read_text(encoding="utf-8"), filename=str(ui_path))
    defaults: dict[str, bool] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name in {"CDMWBridgePreferences", "CDMWBridgeSceneState"}:
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id in {"default_load_textures", "load_textures"}
                    and isinstance(stmt.annotation, ast.Call)
                ):
                    for kw in stmt.annotation.keywords:
                        if kw.arg == "default" and isinstance(kw.value, ast.Constant):
                            defaults[f"{node.name}.{stmt.target.id}"] = bool(kw.value.value)
    assert defaults == {
        "CDMWBridgePreferences.default_load_textures": False,
        "CDMWBridgeSceneState.load_textures": False,
    }


def test_a_part_that_cannot_be_written_or_read_back_is_caught_before_it_is_sent():
    assert _codes(checks.check_part(_quad_snapshot(faces=[]), _quad_expected())) == ["EMPTY_PART"]
    assert "EXTRA_MATERIAL" in _codes(checks.check_part(_quad_snapshot(used_materials=2), _quad_expected()))
    assert "TOPOLOGY_CHANGED" in _codes(checks.check_part(_quad_snapshot(mirrored=True), _quad_expected()))
    assert not _codes(checks.check_part(_quad_snapshot(used_materials=1, mirrored=False), _quad_expected()))


def test_a_bookmarks_file_that_is_not_ours_is_ignored(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge import session

    (tmp_path / "blender_bookmarks.json").write_text("[1, 2]", encoding="utf-8")
    assert session.load_bookmarks(tmp_path) == {"favorites": [], "recents": []}
