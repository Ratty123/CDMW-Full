"""Transfer PAC guide influences across topology changes on owned fixtures."""

import copy
import math
import struct
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.modding.mesh_parser import _decode_pac_skin_influences
from cdmw.modding.pac_cloth import apply_pac_cloth_rules, pac_cloth_binding, pac_cloth_lods
from cdmw.modding.pac_cloth_transfer import _interpolate, _project, transfer_pac_cloth_bindings
from cdmw.modding.pac_cloth_guides import decode_pac_cloth_guides
from cdmw.models import ArchiveEntry
from cdmw.services.mesh_replacement_draft import load_replacement_state, save_replacement_state
from cdmw.services.mesh_replacement_import import _pac_parts_with_cloth_bindings
from tests.test_mesh_cloth_influence import apply_rule, cloth_fixture, shadow_output
from tests.test_mesh_editor_replacement_regressions import _distinct_lods
from tests.test_mesh_rust_authoring_exact_output import _apply_position_edit, _open_exact_session, _request
from tests.test_mesh_rust_replacement import command
from tests.test_pac_cloth_guide_builder import POINTS, FACES, create_pac_cloth_guides, guide_free_pac, rule


def _source():
    # Each LOD has a different skeletal blend. Vertex 0 is rigid at every level.
    data = bytearray(create_pac_cloth_guides(guide_free_pac(lods=3, parts=2), {0: rule()}))
    for lod, level in enumerate(pac_cloth_lods(data)):
        offsets = level.submeshes[0].source_vertex_offsets
        for i, offset in enumerate(offsets):
            struct.pack_into("<2e", data, offset + 12, 0, 0)
            word = struct.unpack_from("<I", data, offset + 24)[0] & 0xC00003FF
            struct.pack_into("<I", data, offset + 24, word | (i << 10))
            data[offset + 32:offset + 36] = bytes((255, 0, 0, 0)) if i else bytes(4)
            data[offset + 39] = 0xC0 | (lod * 10 if i else 63)
    return bytes(data)


@contextmanager
def _session(tmp_path, monkeypatch, source):
    monkeypatch.setattr("tests.test_mesh_rust_authoring_exact_output._pac_fixture", lambda **kw: source)
    _, service, host = _open_exact_session(tmp_path / "session")
    try:
        yield host, {
            "_archive_entry": ArchiveEntry("owned-rust-exact.pac", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0),
            "_archive_dependencies": SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={}),
        }
    finally:
        if not host.closed:
            host.cancel()
        service.close_edit_session(host.authoritative_session_id, force_without_saving=True)


@contextmanager
def _editor(tmp_path, monkeypatch, source, lift=0):
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        path = tmp_path / "new.obj"
        path.write_text("o insert\nv 0 0 0\nv 1 0 0\nv 0 1 0\nv 1 1 0\n"
                        f"v 0.5 0.5 {lift}\nf 1 2 5\nf 2 4 5\nf 4 3 5\nf 3 1 5\n")
        key = host.state_payload()["replacement"]["parts"][0]["id"]
        command(host, "replacement_choose", {
            "scope": "selected", "part_ids": [key], "source_path": str(path), **archive,
        })
        yield host, {"materials": "original", "targets": [key], "preserve_cloth": True}


def _bindings(data):
    return [[pac_cloth_binding(data, offset) for offset in level.submeshes[0].source_vertex_offsets]
            for level in pac_cloth_lods(data)]


def test_legacy_unbound_records_with_zero_blend_do_not_require_cloth_transfer():
    assert _pac_parts_with_cloth_bindings(_distinct_lods(), strict=True) == frozenset()


def test_mixed_rigid_edges_match_cloth_rule_rounding_and_pack_only_four_guides():
    a = (0, (0, 1, 2, 3), (100, 70, 50, 35))
    b = (0, (4, 5, 6, 7), (100, 70, 50, 35))
    half = _interpolate([a, None], (0, 1), (.5, .5))
    assert half == (PacClothRule(.5).blend(0, 0), a[1], a[2])
    combined = _interpolate([a, b], (0, 1), (.5, .5))
    assert combined == (0, (0, 4, 1, 5), (75, 75, 53, 52))


def test_direct_topology_apply_transfers_only_the_sent_subset(tmp_path, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.scene_importer import import_scene_mesh
    from cdmw.services.blender_bridge.topology import apply_topology, review_topology

    source = create_pac_cloth_guides(guide_free_pac(lods=3, parts=2), {1: rule()})
    path = tmp_path / "second.obj"
    path.write_text("o guide1\nv 3 0 0\nv 4 0 0\nv 3 1 0\nv 4 1 0\n"
                    "v 3.5 .5 0\nf 1 2 5\nf 2 4 5\nf 4 3 5\nf 3 1 5\n")
    glb = Path(export_glb(import_scene_mesh(path), tmp_path / "return", "guide1")[0])
    asset = SimpleNamespace(glb=glb, verification=glb_verify.verify_glb(glb.read_bytes()))
    staged = SimpleNamespace(route="replacement", token="subset", seq=1, assets=[asset])
    rows = [{"name": "guide1", "part_index": 0, "source_part_index": 1}]
    with _session(tmp_path, monkeypatch, source) as (host, archive):
        summary = {"warnings": []}
        review_topology(host, staged, rows, summary)
        assert summary["direct_topology"]
        apply_topology(host, staged, rows, archive, (), None)
        output = shadow_output(host)
        for before, after in zip(pac_cloth_lods(source), pac_cloth_lods(output), strict=True):
            assert [output[o:o + 40] for o in after.submeshes[0].source_vertex_offsets] == [
                source[o:o + 40] for o in before.submeshes[0].source_vertex_offsets]
            assert len(after.submeshes[1].vertices) == 5
            assert all(pac_cloth_binding(output, o) for o in after.submeshes[1].source_vertex_offsets)
        command(host, "undo")
        assert shadow_output(host) == source
        command(host, "redo")
        assert shadow_output(host) == output


def test_transfer_after_rigid_import_restores_bindings_and_keeps_custom_influence(tmp_path, monkeypatch):
    with _editor(tmp_path, monkeypatch, _source()) as (host, args):
        choose = {"scope": "selected", "part_ids": args["targets"], "source_path": str(tmp_path / "new.obj")}
        command(host, "replacement_apply", {**args, "preserve_cloth": False})
        rigid = shadow_output(host)
        assert all(binding is None for lod in _bindings(rigid) for binding in lod)

        command(host, "replacement_choose", choose)
        command(host, "replacement_apply", args)
        transferred = shadow_output(host)
        assert [sum(binding is not None for binding in lod) for lod in _bindings(transferred)] == [4, 4, 4]
        command(host, "undo")
        assert shadow_output(host) == rigid
        command(host, "redo")
        assert shadow_output(host) == transferred

        custom = PacClothRule(.5)
        apply_rule(host, tmp_path, custom)
        command(host, "replacement_choose", choose)
        command(host, "replacement_apply", args)
        assert shadow_output(host) == apply_pac_cloth_rules(transferred, {0: custom})


def test_bridge_rejects_explicit_cloth_loss_before_apply(tmp_path, monkeypatch):
    source = _source()
    with _editor(tmp_path, monkeypatch, source) as (host, args):
        pending = host.pending_replacement
        host.blender_bridge = SimpleNamespace(handoff_token=pending.token)
        try:
            with pytest.raises(ValueError, match="cannot be disabled"):
                command(host, "replacement_apply", {**args, "preserve_cloth": False})
            assert host.pending_replacement is pending
            assert shadow_output(host) == source
        finally:
            host.blender_bridge = None


def test_replacement_interpolates_cloth_at_every_lod_and_preserves_undo_draft_and_finish(tmp_path, monkeypatch):
    source = _source()
    with _editor(tmp_path, monkeypatch, source) as (host, args):
        pending = host.state_payload()["replacement"]["pending"]
        assert [row["cloth"] for row in pending["targets"]] == [True]
        assert pending["cloth_required"] is False
        response = command(host, "replacement_apply", args)
        assert any("Transferred" in note for note in response["state"]["replacement"]["weight_notes"])
        inspected = response["state"]["cloth"]["parts"][0]
        assert inspected["lod_vertices"] == [5, 5, 5] and inspected["lod_counts"] == [4, 4, 4]
        output = shadow_output(host)
        assert decode_pac_cloth_guides(output) == decode_pac_cloth_guides(source)
        original, rebuilt = pac_cloth_lods(source), pac_cloth_lods(output)
        assert len(original) == len(rebuilt) == 3
        for lod, (before, after) in enumerate(zip(original, rebuilt, strict=True)):
            part = after.submeshes[0]
            assert len(part.vertices) == 5 and len(part.faces) == 4
            for position, offset in zip(part.vertices, part.source_vertex_offsets, strict=True):
                binding = pac_cloth_binding(output, offset)
                assert _decode_pac_skin_influences(output, offset)[0] == (0, 1)
                if abs(position[0] - .5) < .001:
                    assert binding == (lod * 10, (1, 2, 0, 0), (128, 127, 0, 0))
                else:
                    i = round(position[0]) + 2 * round(position[1])
                    assert binding == pac_cloth_binding(source, before.submeshes[0].source_vertex_offsets[i])
            assert [output[o:o + 40] for o in after.submeshes[1].source_vertex_offsets] == [
                source[o:o + 40] for o in before.submeshes[1].source_vertex_offsets]
        command(host, "undo")
        assert shadow_output(host) == source
        command(host, "redo")
        assert shadow_output(host) == output
        apply_rule(host, tmp_path, PacClothRule(.5))
        assert shadow_output(host) == apply_pac_cloth_rules(output, {0: PacClothRule(.5)})
        command(host, "undo")
        assert shadow_output(host) == output
        _apply_position_edit(host)
        moved = shadow_output(host)
        assert moved != output and _bindings(moved) == _bindings(output)
        command(host, "undo")
        assert shadow_output(host) == output
        snapshot = host.shadow_service.capture_export_snapshot(host.shadow_session_id)
        payload = save_replacement_state(snapshot.replacement_state, tmp_path, tmp_path)
        assert payload["version"] == 20
        assert load_replacement_state(payload, tmp_path) == snapshot.replacement_state
        for bad in ({"version": 19}, {"version": 20}):
            malformed = copy.deepcopy(payload)
            malformed.update(bad)
            if bad["version"] == 20:
                del malformed["parts"][0]["transfer_cloth"]
            with pytest.raises(ValueError, match="cloth transfer|Cloth transfer"):
                load_replacement_state(malformed, tmp_path)
        host.finish(_request(host, "finish_request", 62))
        final = host.authoritative_service.capture_export_snapshot(host.authoritative_session_id)
        assert final.original_data == source
        assert host.authoritative_service.rebuild_result_from_snapshot(final)[0].data == output


def test_weights_taken_from_the_original_fit_the_four_bones_of_a_cloth_vertex(tmp_path, monkeypatch):
    """A model without a rig, such as an OBJ, takes weights that mix six bones between two vertices."""
    source = bytearray(_source())
    for level in pac_cloth_lods(source):
        for i, offset in enumerate(level.submeshes[0].source_vertex_offsets):
            a, b, c, d = (0, 1, 2, 3) if i < 2 else (2, 3, 4, 5)
            struct.pack_into("<I", source, offset + 20, 0xC0000000 | a | b << 10 | c << 20)
            word = struct.unpack_from("<I", source, offset + 24)[0]
            struct.pack_into("<I", source, offset + 24, word & 0xFFFFFC00 | d)
            source[offset + 28:offset + 32] = bytes((100, 80, 50, 25))
    source = bytes(source)
    with _editor(tmp_path, monkeypatch, source) as (host, args):
        command(host, "replacement_apply", args)
        output = shadow_output(host)
        for before, after in zip(pac_cloth_lods(source), pac_cloth_lods(output), strict=True):
            part = after.submeshes[0]
            for position, offset in zip(part.vertices, part.source_vertex_offsets, strict=True):
                influences = _decode_pac_skin_influences(output, offset)
                if abs(position[0] - .5) < .001:
                    assert len(influences[0]) == 4 and sum(influences[1]) == pytest.approx(1.0)
                    assert pac_cloth_binding(output, offset) is not None
                else:
                    corner = before.submeshes[0].source_vertex_offsets[round(position[0]) + 2 * round(position[1])]
                    assert influences == _decode_pac_skin_influences(source, corner)
        host.finish(_request(host, "finish_request", 62))


@pytest.mark.parametrize("source,lift,reason", [
    (_source, 1, "too far.*turn off Transfer original cloth bindings"),
    (cloth_fixture, 0, "readable original guide mesh"),
])
def test_failed_transfer_preserves_original_and_pending_import(tmp_path, monkeypatch, source, lift, reason):
    source = source()
    with _editor(tmp_path, monkeypatch, source, lift) as (host, args):
        before = host.shadow_service.session_view(host.shadow_session_id).revision
        pending = host.pending_replacement
        with pytest.raises(ValueError, match=reason):
            command(host, "replacement_apply", args)
        assert host.shadow_service.session_view(host.shadow_session_id).revision == before
        assert host.pending_replacement is pending
        assert shadow_output(host) == source


def test_transfer_refuses_active_fifth_bone_or_missing_guide_even_on_lower_lods():
    source = _source()
    offsets = pac_cloth_lods(source)[2].submeshes[0].source_vertex_offsets
    rebuilt = bytearray(source)
    offset = offsets[1]
    rebuilt[offset + 39] = 63
    rebuilt[offset + 28:offset + 36] = bytes((51, 51, 51, 51, 51, 0, 0, 0))
    with pytest.raises(ValueError, match="four skeletal influences"):
        transfer_pac_cloth_bindings(source, bytes(rebuilt), {0: (POINTS, FACES, 0, ())})
    data = bytearray(source)
    struct.pack_into("<2e", data, offset + 12, 9.0, 0.0)
    with pytest.raises(ValueError, match="missing cloth guide"):
        transfer_pac_cloth_bindings(bytes(data), source, {0: (POINTS, FACES, 0, ())})


def test_a_rigid_vertex_with_six_bones_stays_rigid_where_a_coarser_level_has_cloth_around_it():
    """A rebuilt far level repeats the full model. On a partly rigid part, its six-bone vertices
    then lay on cloth of the original's coarser surface, and the whole return was refused."""
    source = bytearray(_source())
    far = pac_cloth_lods(source)[1].submeshes[0].source_vertex_offsets
    for where in (slice(12, 16), slice(24, 28), slice(32, 36), slice(39, 40)):
        source[far[0] + where.start:far[0] + where.stop] = source[far[1] + where.start:far[1] + where.stop]
    rebuilt = bytearray(source)
    for level in pac_cloth_lods(source):
        offset = level.submeshes[0].source_vertex_offsets[0]
        rebuilt[offset + 39] = 63
        struct.pack_into("<2I", rebuilt, offset + 20, 11 | 12 << 10 | 13 << 20, 14 | 15 << 10 | 16 << 20)
        rebuilt[offset + 28:offset + 36] = bytes((20, 80, 10, 60, 70, 15, 0, 0))
    result = transfer_pac_cloth_bindings(bytes(source), bytes(rebuilt), {0: (POINTS, FACES, 0, ())})
    assert _bindings(bytes(source))[1][0] is not None
    for level in pac_cloth_lods(result):
        offsets = level.submeshes[0].source_vertex_offsets
        assert pac_cloth_binding(result, offsets[0]) is None
        assert len(_decode_pac_skin_influences(result, offsets[0])[0]) == 6
        assert pac_cloth_binding(result, offsets[1]) is not None


def test_a_vertex_an_edit_made_keeps_its_four_strongest_bones_on_cloth():
    """Subdivide mixes the bones of an edge's two ends, up to six. A cloth vertex holds
    four, and the whole edit was refused: "Review and limit the weights before applying"."""
    source = _source()
    offset = pac_cloth_lods(source)[0].submeshes[0].source_vertex_offsets[1]
    rebuilt = bytearray(source)
    rebuilt[offset + 39] = 63
    struct.pack_into("<2I", rebuilt, offset + 20, 11 | 12 << 10 | 13 << 20, 14 | 15 << 10 | 16 << 20)
    rebuilt[offset + 28:offset + 36] = bytes((20, 80, 10, 60, 70, 15, 0, 0))
    own = tuple(((vertex, 1.0),) for vertex in range(len(POINTS)))
    made = (own[0], ((1, 0.5), (2, 0.5)), *own[2:])
    result = transfer_pac_cloth_bindings(source, bytes(rebuilt), {0: (POINTS, FACES, 0, made)})
    bones, weights = _decode_pac_skin_influences(result, offset)
    assert bones == (11, 12, 14, 15)
    assert weights == pytest.approx((20 / 230, 80 / 230, 60 / 230, 70 / 230), abs=1 / 255)
    assert sum(result[offset + 28:offset + 32]) == 255
    assert pac_cloth_binding(result, offset) is not None
    with pytest.raises(ValueError, match="four skeletal influences"):  # the user's own weights
        transfer_pac_cloth_bindings(source, bytes(rebuilt), {0: (POINTS, FACES, 0, own)})


def test_a_lower_lod_too_far_from_its_full_model_follows_the_full_model(monkeypatch):
    """Half of the game's cloth models have a last LOD this far from their own LOD0."""
    from cdmw.modding import pac_cloth_transfer

    source = _source()
    monkeypatch.setattr(
        pac_cloth_transfer, "spatial_transfer_distance_limit",
        lambda vertices, _limit=pac_cloth_transfer.spatial_transfer_distance_limit: next(limits) * _limit(vertices))
    targets = [tuple(value + 0.01 for value in point) for point in POINTS]
    limits = iter((1.0, 0.0, 0.0, 0.0))
    data = transfer_pac_cloth_bindings(source, source, {0: (targets, FACES, 0, ())})
    levels = pac_cloth_lods(data)
    rows = [[pac_cloth_binding(data, offset) for offset in level.submeshes[0].source_vertex_offsets]
            for level in levels if len(level.submeshes[0].vertices) == len(POINTS)]
    assert len(rows) > 1 and all(row == rows[0] for row in rows)


def test_layers_that_touch_and_follow_different_guides_do_not_refuse_the_model():
    from cdmw.modding.pac_cloth_transfer import _project

    part = SimpleNamespace(vertices=[(0.0, 0.0, 0.0), (0.0, 0.0, 0.0)], faces=[])
    bindings = [(0, (1, 0, 0, 0), (255, 0, 0, 0)), (0, (2, 0, 0, 0), (255, 0, 0, 0))]
    assert _project(part, bindings, part.vertices, "Cape") == bindings
    third = _project(part, bindings, [*part.vertices, (0.0, 0.0, 0.0)], "Cape")[2]
    assert third[0] == 0 and set(third[1][:2]) == {1, 2} and sorted(third[2]) == [0, 0, 127, 128]


def test_unmoved_vertices_of_a_returned_file_keep_their_own_bindings():
    """GLB and Blender store single precision, so no returned position equals the PAC's own.
    Where two layers touch, the nearest surface is a coin toss between their guides."""
    import numpy as np

    corners = [(.1, .1, .3), (.7, .1, .3), (.1, .7, .3)]
    part = SimpleNamespace(vertices=corners * 2, faces=[(0, 1, 2), (5, 4, 3)])
    bindings = [(10, (i, 0, 0, 0), (255, 0, 0, 0)) for i in range(3)] + [None] * 3
    returned = [tuple(row) for row in np.asarray(part.vertices, dtype=np.float32).astype(float).tolist()]
    assert not set(returned) & set(corners)
    assert _project(part, bindings, returned, "cape") == bindings
    moved = _project(part, bindings, [(.4, .1, .3)], "cape")[0]
    assert moved is not None and set(moved[1][:2]) == {0, 1}


@contextmanager
def _rigged_return(tmp_path, edit, export, *, with_plate=False):
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.modding.scene_gltf_import import _read_glb
    from cdmw.modding.skeleton_parser import Bone, Skeleton
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from cdmw.services.mesh_service import MeshService
    from cdmw.services.mesh_skinning_preflight import export_rig_glb
    from tests.test_pac_cloth_guide_builder import PALETTE
    from tests.test_scene_importer_gltf import _write_glb

    # Two coincident sheets. Their guide weights and blends differ despite
    # identical positions. Neither set of raw weights sums to 255.
    points = tuple((.125 + .75 * x, .125 + .75 * y, z) for x, y, z in POINTS) * 2
    faces = FACES + tuple(tuple(i + 4 for i in reversed(face)) for face in FACES)
    shapes = {0: (points, faces)}
    if with_plate:
        shapes[1] = (POINTS + ((.5, .5, 0.),), ((0, 1, 4), (1, 3, 4), (3, 2, 4), (2, 0, 4)))
    original = guide_free_pac(lods=2, parts=len(shapes), shapes=shapes)
    data = bytearray(create_pac_cloth_guides(original, {0: rule()}))
    for level in pac_cloth_lods(data):
        for i, offset in enumerate(level.submeshes[0].source_vertex_offsets):
            data[offset + 32:offset + 36] = bytes((254, 0, 0, 0) if i < 4 else (128, 128, 0, 0))
            data[offset + 39] = 0xc0 | (5 if i < 4 else 20)
    source = bytes(data)
    # Translation by 1.2 cannot be represented exactly by a GLB inverse bind.
    bones = [Bone(index=i, name=f"bone{i}", name_hash=h, position=(1.2, float(i), 0.))
             for i, h in enumerate(PALETTE)]
    if export == "reskinned":
        for i, bone in enumerate(bones):
            bone.position = (float(i & 1), float(i >> 1 & 1), float(i >> 2))
    rig = Skeleton(path="cape.pab", bones=bones, bone_count=len(bones))
    path = Path(export_rig_glb(source, "cape.pac", rig, tmp_path)[0])
    if edit or export != "direct":
        doc, raw = _read_glb(path)
        position = doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]

        def offset_of(index):
            accessor = doc["accessors"][index]
            view = doc["bufferViews"][accessor["bufferView"]]
            return view.get("byteOffset", 0) + accessor.get("byteOffset", 0)

        start = offset_of(position)
        binds = offset_of(doc["skins"][0]["inverseBindMatrices"])
        changed = bytearray(raw)
        if export == "unused_bone":
            # One float32 step on the last joint's X translation.
            changed[binds + 7 * 64 + 48] ^= 1
        if export == "reskinned":
            # Rebuild bone 0's axes and skin the points into its new bind
            # pose as Blender does. Bone 0 carries 128 of the 255 counts.
            c, s = math.cos(.001), math.sin(.001)
            struct.pack_into("<16f", changed, binds, c, -s, 0, 0, s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            for i in range(len(points)):
                offset = start + i * 12
                x, y = struct.unpack_from("<2f", raw, offset)
                struct.pack_into("<2f", changed, offset,
                                 x + 128 / 255 * ((c - 1) * x - s * y),
                                 y + 128 / 255 * (s * x + (c - 1) * y))
        if edit:
            struct.pack_into("<f", changed, start, .25)
        _write_glb(path, doc, bytes(changed))

    mesh = parse_pac(source, "cape.pac")
    mesh._cdmw_original_data = source
    service = MeshService()
    sid = service.open_edit_session(mesh).session_id
    host = None
    try:
        service.attach_skeleton(sid, rig, source_path=rig.path)
        host = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "session", process_generation=1)
        command(host, "replacement_choose", {
            "scope": "entire", "source_path": str(path),
            "_archive_entry": ArchiveEntry("cape.pac", tmp_path / "0.pamt", tmp_path / "0.paz", 0, 0, 0, 0, 0),
            "_archive_dependencies": SimpleNamespace(entries_by_basename={}, entries_by_normalized_path={}),
        })
        pending = host.pending_replacement
        assert pending.skin.default_policy == "preserve"
        assert pending.returned_cloth_ids == pending.target_part_ids[:1] + (("",) if with_plate else ())
        command(host, "replacement_apply", {"materials": "original", "targets": list(pending.target_part_ids),
                                            "weights": "preserve", "preserve_cloth": True})
        yield host, source, pending
    finally:
        if host is not None and not host.closed:
            host.cancel()
        service.close_edit_session(sid, force_without_saving=True)


@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("export", ["direct", "unused_bone", "reskinned"])
def test_rigged_return_keeps_touching_layers_and_only_projects_edits(tmp_path, monkeypatch, edit, export):
    from cdmw.modding import pac_cloth_transfer

    queries = []
    sample = pac_cloth_transfer.nearest_surface_samples

    def trace(targets, *args, **kwargs):
        queries.extend(targets)
        return sample(targets, *args, **kwargs)

    monkeypatch.setattr(pac_cloth_transfer, "nearest_surface_samples", trace)
    with _rigged_return(tmp_path, edit, export) as (host, source, pending):
        assert len(queries) == (2 if edit else 0)
        assert all(point[0] == .25 for point in queries)
        if export == "reskinned":
            state = host.shadow_service.capture_export_snapshot(host.shadow_session_id).replacement_state
            assert state.parts[0].cloth_rest_mask == bytes([int(not edit)] + [1] * 7)
            assert state.parts[0].import_positions[1] == pending.raw_mesh.submeshes[0].vertices[1]
            payload = save_replacement_state(state, tmp_path, tmp_path)
            assert payload["version"] == 23 and load_replacement_state(payload, tmp_path) == state
            for key, value in (("version", 20), ("transfer_cloth", False),
                               ("cloth_rest_mask", payload["parts"][0]["import_positions"])):
                malformed = copy.deepcopy(payload)
                (malformed if key == "version" else malformed["parts"][0])[key] = value
                with pytest.raises(ValueError, match="cloth transfer"):
                    load_replacement_state(malformed, tmp_path)
        host.finish(_request(host, "finish_request", 62))
        service = host.authoritative_service
        snapshot = service.capture_export_snapshot(host.authoritative_session_id)
        assert snapshot.original_data == source
        output = service.rebuild_result_from_snapshot(snapshot)[0].data
        assert decode_pac_cloth_guides(output) == decode_pac_cloth_guides(source)
        for old, new in zip(_bindings(source), _bindings(output), strict=True):
            assert new[1:] == old[1:]
            assert (new[0] != old[0]) == edit
        x = pac_cloth_lods(output)[0].submeshes[0].vertices[0][0]
        assert x == pytest.approx(pending.raw_mesh.submeshes[0].vertices[0][0], abs=2e-5)


def test_an_applied_transfer_is_built_once_and_reused_by_the_editor_and_finish(tmp_path, monkeypatch):
    from cdmw.modding import pac_cloth_transfer

    calls, transfer = [], pac_cloth_transfer.transfer_pac_cloth_bindings
    monkeypatch.setattr(pac_cloth_transfer, "transfer_pac_cloth_bindings",
                        lambda *args, **kwargs: calls.append(1) or transfer(*args, **kwargs))
    with _editor(tmp_path, monkeypatch, _source()) as (host, args):
        response = command(host, "replacement_apply", args)
        assert response["state"]["cloth"]["parts"][0]["lod_counts"] == [4, 4, 4]
        host.finish(_request(host, "finish_request", 62))
        assert len(calls) == 1


@pytest.mark.parametrize("model,returned", [
    # The part's own triangles, reshaped.
    ("o a\nv 0 0 .2\nv 1.2 0 0\nv 0 1 .1\nv 1 1.3 0\nf 1 2 3\nf 2 4 3\n", True),
    # Cut and extended: most vertices stay where they were.
    ("o a\nv 0 0 0\nv 1 0 0\nv 0 1 0\nv 1 1 0\nv .5 .5 0\nf 1 2 5\nf 2 4 5\nf 4 3 5\nf 3 1 5\n", True),
    # Another model that only lies close to the part.
    ("o a\nv .1 .1 .01\nv .9 .1 .01\nv .1 .9 .01\nf 1 2 3\n", False),
    # Same counts, different triangles and positions.
    ("o a\nv .1 .1 .01\nv .9 .1 .01\nv .1 .9 .01\nv .9 .9 .01\nf 1 2 4\nf 1 4 3\n", False),
])
def test_only_an_edited_copy_of_the_part_starts_with_its_cloth(tmp_path, monkeypatch, model, returned):
    with _session(tmp_path, monkeypatch, _source()) as (host, archive):
        (tmp_path / "new.obj").write_text(model)
        key = host.state_payload()["replacement"]["parts"][0]["id"]

        def choose():
            return command(host, "replacement_choose", {"scope": "selected", "part_ids": [key],
                "source_path": str(tmp_path / "new.obj"), **archive})["state"]["replacement"]["pending"]["sources"]

        assert [row["cloth_target"] for row in choose()] == [key if returned else ""]
        # Once an import made the part rigid it has no moving cloth to keep.
        command(host, "replacement_apply", {"materials": "original", "targets": [key]})
        assert [row["cloth_target"] for row in choose()] == [""]
