"""Transfer PAC guide influences across topology changes on owned fixtures."""

import copy
import struct
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.modding.mesh_parser import _decode_pac_skin_influences
from cdmw.modding.pac_cloth import apply_pac_cloth_rules, pac_cloth_binding, pac_cloth_lods
from cdmw.modding.pac_cloth_transfer import _interpolate, transfer_pac_cloth_bindings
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
    from pathlib import Path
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


@pytest.mark.parametrize("source,lift,reason", [
    (_source, 1, "too far"),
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
        transfer_pac_cloth_bindings(source, bytes(rebuilt), {0: (POINTS, FACES, 0)})
    data = bytearray(source)
    struct.pack_into("<2e", data, offset + 12, 9.0, 0.0)
    with pytest.raises(ValueError, match="missing cloth guide"):
        transfer_pac_cloth_bindings(bytes(data), source, {0: (POINTS, FACES, 0)})


def test_a_lower_lod_too_far_from_its_full_model_follows_the_full_model(monkeypatch):
    """Half of the game's cloth models have a last LOD this far from their own LOD0."""
    from cdmw.modding import pac_cloth_transfer

    source = _source()
    monkeypatch.setattr(
        pac_cloth_transfer, "spatial_transfer_distance_limit",
        lambda vertices, _limit=pac_cloth_transfer.spatial_transfer_distance_limit: next(limits) * _limit(vertices))
    targets = [tuple(value + 0.01 for value in point) for point in POINTS]
    limits = iter((1.0, 0.0, 0.0, 0.0))
    data = transfer_pac_cloth_bindings(source, source, {0: (targets, FACES, 0)})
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
