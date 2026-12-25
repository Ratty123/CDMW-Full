"""Faces deleted from the full model leave the simpler models the game shows from far away as well."""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.topology import (
    TOPOLOGY_OPERATION_DELETE_FACES,
    compose_topology_provenance,
    identity_topology_provenance,
    topology_operation_metadata,
)
from cdmw.mcp import mesh_tools
from cdmw.modding.mesh_pac_topology_builder import build_pac_topology_rebuild, topology_rebuild_blockers
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.modding.pac_lod_face_removal import parts_with_deleted_faces, remove_deleted_faces_from_lods
from cdmw.modding.pac_lod_repair import _layout
from tests.broken_lod_fixtures import grid, intact_pac, write_lods
from tests.test_mesh_broken_lod_output import _build, _hidden, _wait
from tests.test_mesh_exact_cleanup import _command
from tests.test_mesh_mod_finish_export import accepted_cloth_edit, cloth_session  # noqa: F401
from tests.test_mesh_pac_finish_export import finished_pac  # noqa: F401

SIZES = (9, 5, 3, 2)


def reduced_pac(*, parts: int = 2) -> bytes:
    """Sheets of 8, 4, 2 and 1 quads a side: every reduced vertex is one of LOD0's."""
    data = intact_pac(parts=parts)
    levels = {}
    for part, stored in _layout(data).records.items():
        rows = []
        for size in SIZES:
            step = 8 // (size - 1)
            picked = [y * step * 9 + x * step for y in range(size) for x in range(size)]
            faces = [corner for face in grid(size)[1] for corner in face]
            rows.append((b"".join(stored[0][0][index * 40:index * 40 + 40] for index in picked),
                         struct.pack(f"<{len(faces)}H", *faces)))
        levels[part] = rows
    return write_lods(data, levels)


def _middle(part, face, axis=1):
    return sum(part.vertices[corner][axis] for corner in face) / 3


def _without(mesh, index, gone):
    """``mesh`` after Face Delete took the faces of part ``index`` that ``gone`` names."""
    import copy

    edited = copy.deepcopy(mesh)
    part, source = edited.submeshes[index], mesh.submeshes[index]
    faces = [row for row, face in enumerate(source.faces) if not gone(source, face)]
    vertices = sorted({corner for row in faces for corner in source.faces[row]})
    slot = {vertex: row for row, vertex in enumerate(vertices)}
    for channel in ("vertices", "uvs", "normals", "bone_indices", "bone_weights", "source_vertex_offsets"):
        rows = getattr(source, channel)
        setattr(part, channel, [rows[vertex] for vertex in vertices] if rows else [])
    part.faces = [tuple(slot[corner] for corner in source.faces[row]) for row in faces]
    part.source_vertex_map, part.source_vertex_map_authority = list(vertices), "topology"
    part.topology_provenance = compose_topology_provenance(
        identity_topology_provenance(len(source.vertices), len(source.faces)),
        copy_vertex_indices=tuple(vertices), face_origins=tuple(faces))
    return edited


def _upper_half(part, face):
    return _middle(part, face) > 0.5


@pytest.mark.parametrize("shift", (0.0, 3.0))
def test_reduced_triangles_on_deleted_faces_go_and_nothing_else_changes(shift):
    data = reduced_pac()
    original = parse_pac(data, "sheet.pac")
    edited = _without(original, 0, _upper_half)
    # Where the edit left the rest of the part does not decide which faces went.
    edited.submeshes[0].vertices = [(x + shift, y, z) for x, y, z in edited.submeshes[0].vertices]
    assert topology_rebuild_blockers(original, edited, data) == ()
    rebuilt = build_pac_topology_rebuild(original, edited, data)

    output, removed = remove_deleted_faces_from_lods(data, rebuilt, original, edited)

    before, after = pac_cloth_lods(rebuilt), pac_cloth_lods(output)
    assert removed == {0: {1: 16, 2: 4, 3: 1}}
    assert after[0].submeshes[0].faces == before[0].submeshes[0].faces
    for lod in range(1, 4):
        part, cut = before[lod].submeshes[0], after[lod].submeshes[0]
        assert cut.faces == [face for face in part.faces if _middle(part, face) <= 0.5]
        assert cut.vertices == part.vertices
        assert after[lod].submeshes[1].faces == before[lod].submeshes[1].faces
    assert len(output) == len(rebuilt)


def test_a_lining_behind_deleted_cloth_stays():
    """Two sheets in one place, facing opposite ways: only the outer one was deleted."""
    data = intact_pac(parts=1)
    levels = {}
    for part, stored in _layout(data).records.items():
        rows = []
        for size in SIZES:
            step = 8 // (size - 1)
            picked = [y * step * 9 + x * step for y in range(size) for x in range(size)]
            count, faces = size * size, grid(size)[1]
            corners = [corner for face in faces for corner in face]
            corners += [corner + count for a, b, c in faces for corner in (a, c, b)]
            vertices = b"".join(stored[0][0][index * 40:index * 40 + 40] for index in picked)
            rows.append((vertices * 2, struct.pack(f"<{len(corners)}H", *corners)))
        levels[part] = rows
    data = write_lods(data, levels)
    original = parse_pac(data, "coat.pac")
    edited = _without(original, 0, lambda part, face: face[0] < 81)

    output, removed = remove_deleted_faces_from_lods(
        data, build_pac_topology_rebuild(original, edited, data), original, edited)

    assert removed == {0: {1: 32, 2: 8, 3: 2}}
    for lod, size in enumerate(SIZES[1:], start=1):
        assert all(min(face) >= size * size for face in pac_cloth_lods(output)[lod].submeshes[0].faces)


def test_a_lod_that_only_showed_deleted_faces_keeps_one_tiny_triangle():
    data = reduced_pac(parts=1)
    original = parse_pac(data, "sheet.pac")
    edited = _without(original, 0, lambda part, face: _middle(part, face) > 0.13)
    output, removed = remove_deleted_faces_from_lods(
        data, build_pac_topology_rebuild(original, edited, data), original, edited)
    assert removed[0][3] == 2
    (part,) = pac_cloth_lods(output)[3].submeshes
    assert len(part.faces) == 1
    corners = [part.vertices[corner] for corner in part.faces[0]]
    assert max(abs(a - b) for one in corners for other in corners for a, b in zip(one, other)) < 0.001


def test_identical_lods_follow_a_face_delete_with_the_full_model():
    data = intact_pac()
    original = parse_pac(data, "sheet.pac")
    edited = _without(original, 0, _upper_half)
    part = edited.submeshes[0]
    edited._cdmw_edit_operations = ({
        "operation": TOPOLOGY_OPERATION_DELETE_FACES, "lod_index": 0, "submesh_index": 0,
        "vertex_count": len(part.vertices), "source": "resident_native",
        "metadata": topology_operation_metadata(
            input_vertex_count=81, input_face_count=128, output_vertex_count=len(part.vertices),
            output_face_count=len(part.faces), source_revision=0, result_revision=1)},)
    rebuilt = build_pac_topology_rebuild(original, edited, data)
    records = _layout(rebuilt).records[0]
    assert len(records[0][1]) == 64 * 6 and records[1:] == [records[0]] * 3
    assert remove_deleted_faces_from_lods(data, rebuilt, original, edited) == (rebuilt, {})


def test_merged_points_are_not_deleted_faces():
    """Remove Doubles drops the triangles it closes; what is left still covers their place."""
    data = reduced_pac(parts=1)
    original = parse_pac(data, "sheet.pac")
    edited = _without(original, 0, lambda part, face: False)
    part = edited.submeshes[0]
    # Point 40, the middle of the sheet, joined into its neighbour 39.
    faces, origins = [], []
    for row, face in enumerate(original.submeshes[0].faces):
        face = tuple(39 if corner == 40 else corner for corner in face)
        if len(set(face)) == 3:
            faces.append(tuple(corner - (corner > 40) for corner in face))
            origins.append(row)
    keep = [row for row in range(81) if row != 40]
    for channel in ("vertices", "uvs", "normals", "bone_indices", "bone_weights", "source_vertex_offsets"):
        rows = getattr(original.submeshes[0], channel)
        setattr(part, channel, [rows[row] for row in keep] if rows else [])
    part.faces, part.source_vertex_map = faces, keep
    part.topology_provenance = compose_topology_provenance(
        identity_topology_provenance(81, 128), copy_vertex_indices=tuple(keep), face_origins=tuple(origins))
    assert parts_with_deleted_faces(original, edited) == (0,)
    rebuilt = build_pac_topology_rebuild(original, edited, data)
    assert remove_deleted_faces_from_lods(data, rebuilt, original, edited) == (rebuilt, {})


@pytest.fixture
def source_pac():
    return reduced_pac()


@pytest.fixture
def deleted_faces(source_pac, monkeypatch):
    """The shared Finish fixture opens this file and deletes the upper half of its first sheet."""
    def delete(session, _tmp_path, _rule, **_kwargs):
        part = parse_pac(source_pac, "sheet.pac").submeshes[0]
        rows = [row for row, face in enumerate(part.faces) if _upper_half(part, face)]
        _command(session, 1, "topology", action="delete", params={}, selection={
            "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {"0": rows}, "source_indices": []})

    monkeypatch.setattr("tests.test_mesh_mod_finish_export.cloth_fixture", lambda: source_pac)
    monkeypatch.setattr("tests.test_mesh_mod_finish_export.apply_rule", delete)


def _counts(data):
    return [[len(part.faces) for part in level.submeshes] for level in pac_cloth_lods(data)]


@pytest.mark.parametrize("trim", (True, False))
def test_build_mod_offers_it_and_follows_the_choice(deleted_faces, finished_pac, monkeypatch, tmp_path, trim):
    tab, _service, _session, entry, source, warnings = finished_pac
    said = []
    tab.status_message_requested.connect(lambda text, error: said.append(text))

    def use(dialog):
        assert not dialog.trim_lods.isHidden() and dialog.trim_lods.isChecked()
        dialog.trim_lods.setChecked(trim)

    folder = _build(tab, monkeypatch, tmp_path, use)
    assert not warnings
    lower = [[16, 32], [4, 8], [1, 2]] if trim else [[32, 32], [8, 8], [2, 2]]
    assert _counts((folder / entry.path).read_bytes()) == [[64, 128], *lower]
    assert any("Also removed 21 triangle(s) from the simpler models" in text for text in said) == trim
    assert entry.paz_file.read_bytes() == source


@pytest.mark.parametrize(("asked", "trims"), (({}, True), ({"trim_lods": False}, False)))
def test_ai_build_mod_does_it_unless_told_not_to(deleted_faces, finished_pac, monkeypatch, tmp_path, asked, trims):
    tab, _service, _session, entry, _source, warnings = finished_pac
    monkeypatch.setattr(mesh_tools, "shown_document", lambda context: tab)
    monkeypatch.setattr(mesh_tools, "_act", lambda call, function: function())
    answer = mesh_tools._build_mod(SimpleNamespace(context=SimpleNamespace(), arguments={
        "output_folder": str(tmp_path), "mod_name": "Short cloak", **asked}))
    assert answer["started"] and answer["deletes_faces_from_lods"] is trims
    _wait(tab)
    assert not warnings
    assert (_counts((Path(answer["destination"]) / entry.path).read_bytes())[1][0] == 16) is trims


def test_nothing_is_offered_without_deleted_faces(source_pac, monkeypatch, request, tmp_path):
    monkeypatch.setattr("tests.test_mesh_mod_finish_export.cloth_fixture", lambda: source_pac)
    monkeypatch.setattr("tests.test_mesh_mod_finish_export.apply_rule", lambda *args, **kwargs: None)
    tab, _service, _session, entry, _source, _warnings = request.getfixturevalue("finished_pac")
    folder = _build(tab, monkeypatch, tmp_path, lambda dialog: _hidden(dialog.trim_lods))
    assert (folder / entry.path).read_bytes() == source_pac
