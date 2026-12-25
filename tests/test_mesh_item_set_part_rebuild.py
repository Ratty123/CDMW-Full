"""Every mesh command on one part of an open set must save inside that part's own PAC."""
from __future__ import annotations

import struct

import pytest

from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection
from cdmw.domain.mesh.authoring_capability import ITEM_SET_REBUILD_ACTIONS
from cdmw.modding.mesh_native_core import native_mesh_core_available
from cdmw.modding.mesh_parser import parse_pac
from cdmw.services import mesh_item_set_rebuild, mesh_single_file_rebuild
from cdmw.services.mesh_item_set_editing import item_set_snapshots, set_item_set_inclusion
from cdmw.services.mesh_item_set_rebuild import PART_REBUILD_SERIALIZER_ID
from tests import test_mesh_item_set_references
from tests.test_mesh_item_set_editing import _set

pytestmark = pytest.mark.skipif(not native_mesh_core_available(), reason="needs the native mesh core")

_maps = MeshEditSelection.from_maps
_PART, _FACE, _EDGE = _maps(source_indices=(1,)), _maps(faces_by_submesh={1: (0,)}), _maps(edges_by_submesh={1: ((1, 2),)})


@pytest.fixture(params=[False, True], ids=["agreeing-records", "diverging-records"])
def item_set(tmp_path, monkeypatch, request):
    """A two-file set. On stock geometry neighbouring records nearly always diverge."""
    fixture = test_mesh_item_set_references._pac_fixture
    monkeypatch.setattr(test_mesh_item_set_references, "_pac_fixture",
                        lambda: fixture(protected_divergence=request.param))
    source, service, key, context = _set(tmp_path)
    yield source, service, key, context
    service.close_edit_session(key, force_without_saving=True)


def _apply(service, key, action, selection, params=None):
    result = service.apply_command(key, MeshEditCommand(action, selection=selection, params=params or {}, mode="edit"))
    assert result.ok, result
    return result


def _outputs(service, key):
    components = item_set_snapshots(service.capture_export_snapshot(key))
    return [(component, *service.rebuild_result_from_snapshot(component)) for _entry, component in components]


@pytest.mark.parametrize("action,selection,params,counts", [
    ("delete", _FACE, {}, (3, 1)),
    ("subdivide", _PART, {}, (9, 8)),
    ("refine_smooth", _PART, {"smooth_strength": 0.5, "smooth_iterations": 2}, (9, 8)),
    ("duplicate", _FACE, {}, (7, 3)),
    ("duplicate", _PART, {}, (8, 4)),
    ("extrude", _FACE, {"offset": [0.0, 0.0, 0.01]}, (7, 8)),
    ("extrude", _PART, {"offset": [0.0, 0.0, 0.01]}, (8, 10)),
    ("inset", _FACE, {"amount": 0.2}, (7, 8)),
    ("loop_cut", _EDGE, {}, (5, 4)),
    ("edge_split", _EDGE, {}, (6, 2)),
    ("split", _FACE, {}, (6, 2)),
    ("separate", _FACE, {}, (6, 2)),
    ("dissolve", _EDGE, {}, (4, 2)),
    ("fill", _maps(edges_by_submesh={1: ((0, 1), (1, 3))}), {}, (4, 3)),
    ("merge", _maps(vertices_by_submesh={1: (0, 1)}), {}, (3, 1)),
    ("mirror", _PART, {"axis": "x"}, (8, 4)),
    ("fill_holes", _PART, {}, (4, 4)),
    ("flip_normals", _PART, {}, (4, 2)),
])
def test_each_command_reads_back_from_its_own_pac(item_set, action, selection, params, counts):
    source, service, key, _context = item_set
    assert action in ITEM_SET_REBUILD_ACTIONS
    _apply(service, key, action, selection, params)
    (_first, untouched, _), (component, changed, report) = _outputs(service, key)
    assert untouched.data == source
    assert changed.data != source and report.validation_status == "passed"
    part, = parse_pac(changed.data, "lower.pac").submeshes
    wanted, = component.mesh.submeshes
    assert (len(part.vertices), len(part.faces)) == counts
    assert part.faces == wanted.faces
    assert [tuple(sorted(row)) for row in part.bone_indices] == [tuple(sorted(row)) for row in wanted.bone_indices]
    for read, value in zip(part.vertices, wanted.vertices, strict=True):
        assert read == pytest.approx(value, abs=1e-3)


@pytest.mark.parametrize("action,params", [
    ("weld", {"threshold": 0.00001}), ("remove_doubles", {"threshold": 0.00001}), ("delete_loose_vertices", {}),
    ("compact_orphans", {}), ("fix_winding", {}), ("bridge", {}), ("separate", {}),
])
def test_a_command_with_nothing_to_change_keeps_the_original_bytes(item_set, action, params):
    source, service, key, _context = item_set
    assert action in ITEM_SET_REBUILD_ACTIONS
    _apply(service, key, action, _PART, params)
    assert [result.data for _component, result, _report in _outputs(service, key)] == [source, source]


def test_only_the_refused_part_is_rebuilt(tmp_path):
    """The other part of the same file keeps every record at every detail level."""
    from cdmw.modding.mesh_pac_builder import (
        _find_pac_descriptors, _original_pac_lod_records, _parse_par_sections)

    source, service, key, _context = _set(tmp_path, two_parts=True)
    try:
        # Parts 0 and 1 belong to upper.pac, 2 and 3 to lower.pac.
        _apply(service, key, "extrude", _maps(faces_by_submesh={3: (0,)}), {"offset": [0.0, 0.0, 0.01]})
        (_c, first, _r), (_component, second, report) = _outputs(service, key)
        assert first.data == source
        assert report.topology_rebuild["serializer"] == PART_REBUILD_SERIALIZER_ID
        assert report.topology_rebuild["rebuilt_part_indices"] == (1,)

        def records(data):
            sections = _parse_par_sections(data)
            table = {section["index"]: section for section in sections}
            descriptors = _find_pac_descriptors(data, table[0]["offset"], table[0]["size"], 4)
            return _original_pac_lod_records(data, descriptors, table, 4, [0])[0]

        assert records(second.data) == records(source)
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_a_sibling_edit_stays_on_the_exact_writer(tmp_path):
    source, service, key, _context = _set(tmp_path, two_parts=True)
    try:
        _apply(service, key, "transform", _maps(source_indices=(2,)), {"translate": (0.0, 0.0, 0.01)})
        _apply(service, key, "extrude", _maps(faces_by_submesh={3: (0,)}), {"offset": [0.0, 0.0, 0.01]})
        _first, (component, second, report) = _outputs(service, key)
        assert report.topology_rebuild["rebuilt_part_indices"] == (1,)
        moved, extruded = parse_pac(second.data, "lower.pac").submeshes
        assert moved.vertices != parse_pac(source, "lower.pac").submeshes[0].vertices
        assert len(moved.vertices) == 3 and extruded.faces == component.mesh.submeshes[1].faces
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_an_extruded_fragment_folds_back_beside_its_source_part(item_set):
    _source, service, key, _context = item_set
    _apply(service, key, "separate", _FACE)
    _apply(service, key, "extrude", _maps(source_indices=(2,)), {"offset": [0.0, 0.0, 0.01]})
    parts = service.working_mesh(key).submeshes
    _first, (_component, result, report) = _outputs(service, key)
    assert report.topology_rebuild["rebuilt_part_indices"] == (0,)
    part, = parse_pac(result.data, "lower.pac").submeshes
    assert len(part.vertices) == sum(len(value.vertices) for value in parts[1:])
    assert len(part.faces) == sum(len(value.faces) for value in parts[1:])


def test_excluded_parts_stay_out_of_a_rebuilt_file(tmp_path):
    from cdmw.services.mesh_asset_context import PART_ATTRIBUTE

    _source, service, key, _context = _set(tmp_path, two_parts=True)
    try:
        _apply(service, key, "extrude", _maps(faces_by_submesh={3: (0,)}), {"offset": [0.0, 0.0, 0.01]})
        hidden = getattr(service.working_mesh(key).submeshes[2], PART_ATTRIBUTE)
        set_item_set_inclusion(service, key, [hidden], False)
        _first, (component, result, _report) = _outputs(service, key)
        parts = parse_pac(result.data, "lower.pac").submeshes
        assert parts[-1].faces == component.mesh.submeshes[1].faces
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_undo_returns_to_the_original_bytes(item_set):
    source, service, key, _context = item_set
    _apply(service, key, "inset", _PART, {"amount": 0.3})
    assert _outputs(service, key)[1][1].data != source
    assert service.undo(key).ok
    assert [result.data for _component, result, _report in _outputs(service, key)] == [source, source]


def test_an_oversized_subdivide_is_refused_before_it_runs(tmp_path, monkeypatch):
    _source, service, key, _context = _set(tmp_path)
    try:
        monkeypatch.setattr(mesh_single_file_rebuild, "TOPOLOGY_MAX_PAC_VERTEX_COUNT", 8)
        with pytest.raises(ValueError, match="would have 9 vertices.*at most 8"):
            service.apply_command(key, MeshEditCommand("subdivide", selection=_PART, mode="edit"))
        assert service.session_view(key).revision == 0
        _apply(service, key, "extrude", _FACE, {"offset": [0.0, 0.0, 0.01]})
    finally:
        service.close_edit_session(key, force_without_saving=True)


def test_an_unrelated_refusal_is_not_hidden_by_a_rebuild(item_set, monkeypatch):
    _source, service, key, _context = item_set
    _apply(service, key, "extrude", _FACE, {"offset": [0.0, 0.0, 0.01]})
    _first, (_entry, component) = item_set_snapshots(service.capture_export_snapshot(key))

    def refuse(_snapshot):
        raise RuntimeError("mesh rebuild blocked: skeleton")

    with pytest.raises(RuntimeError, match="skeleton"):
        mesh_item_set_rebuild.build_with_rebuilt_parts(component, refuse)


def _record(second_uv, *, uv=(0.25, 0.75), gate=63):
    data = bytearray(40)
    struct.pack_into("<2e", data, 8, *uv)
    struct.pack_into("<2e", data, 12, *second_uv)
    data[39] = gate
    return bytes(data)


def test_second_uv_set_is_blended_and_cloth_guides_are_left_alone():
    from cdmw.domain.mesh.topology import VertexOrigin

    rows = mesh_item_set_rebuild._second_uv_rows
    middle, direct = VertexOrigin((0, 1), (0.5, 0.5)), VertexOrigin((1,), (1.0,))
    records = [_record((0.0, 0.0)), _record((0.5, 1.0))]
    assert rows(records, [False, False], [direct, middle], [1, 0], [(0.1, 0.1)] * 2) == [
        records[1][12:16], struct.pack("<2e", 0.25, 0.5)]
    # A second set that repeats the first keeps repeating it.
    records = [_record((0.25, 0.75)), _record((0.25, 0.75))]
    assert rows(records, [False, False], [None], [0], [(0.125, 0.5)]) == [struct.pack("<2e", 0.125, 0.5)]
    # A cloth record keeps simulation guides in these bytes.
    records = [_record((0.0, 0.0), gate=0), _record((0.5, 1.0))]
    assert rows(records, [True, False], [middle], [0], [(0.1, 0.1)]) == [None]


def test_blended_skin_rows_keep_only_what_a_record_holds():
    limited = mesh_item_set_rebuild._limited_skin_row
    bones, weights = limited((1, 2, 3, 4, 5), (0.3, 0.3, 0.2, 0.15, 0.05), 4)
    assert bones == (1, 2, 3, 4) and sum(weights) == pytest.approx(1.0)
    assert limited((1, 2), (0.5, 0.5), 4) == ((1, 2), (0.5, 0.5))
