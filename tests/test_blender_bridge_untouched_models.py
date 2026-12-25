"""What Blender does to an untouched or trimmed model must not read as a different model."""

from __future__ import annotations

import copy
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core import checks, glb_verify
from cdmw.modding import mesh_pac_topology_builder
from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
from cdmw.modding.mesh_interchange_identity import recover_returned_vertex_splits, restore_repeated_faces
from cdmw.modding.mesh_parser import parse_pac
from cdmw.services.blender_bridge.deleted_faces import with_deleted_faces
from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
from tests.test_mesh_displayed_shape_exchange import (  # noqa: F401 - fixtures
    PATH, _exported, _points, character, displayed_session, opened,
)
from tests.test_mesh_pac_topology_serializer import _pac_fixture

#: two triangles on one vertex set (a hair card's front and back), and one of its own
FACES = [(0, 1, 2), (2, 1, 0), (1, 3, 2)]


# -- repeated triangles ----------------------------------------------------------------

def test_a_package_row_allows_only_the_copies_blender_drops():
    row = checks.topology_record(FACES)
    assert row["repeated_triangles"] == [[0, 1, 2]]
    assert checks.same_topology(row, FACES)
    assert checks.same_topology(row, [(0, 1, 2), (1, 3, 2)])
    assert checks.same_topology(row, [(2, 1, 0), (1, 3, 2)]), "either copy may be the one that stays"
    assert not checks.same_topology(row, [(1, 3, 2)]), "both copies gone is a deletion"
    assert not checks.same_topology(row, [(0, 1, 2)])
    assert not checks.same_topology(row, [(0, 1, 2), (2, 3, 1)]), "a turned face is a change"


def test_a_row_without_repeats_is_what_older_add_ons_expect():
    row = checks.topology_record([(0, 1, 2), (1, 3, 2)])
    assert set(row) == {"topology"}
    assert checks.same_topology(row, [(1, 3, 2), (0, 1, 2)])
    assert not checks.same_topology(row, [(0, 1, 2)])


def test_dropped_copies_come_back_from_the_source_and_deletions_do_not():
    donor = SimpleNamespace(faces=list(FACES))
    part = SimpleNamespace(faces=[(1, 2, 0), (1, 3, 2)], face_count=2)
    assert restore_repeated_faces(part, donor)
    assert part.faces == FACES and part.face_count == 3
    for faces in ([(1, 3, 2)], [(0, 1, 2), (0, 1, 3)], [(1, 2, 0)]):
        part = SimpleNamespace(faces=list(faces), face_count=len(faces))
        assert not restore_repeated_faces(part, donor)
        assert part.faces == faces


def _hair_card(tmp_path):
    """The owned PAC with a repeated triangle, its GLB, and what Blender would send back."""
    original = parse_pac(_pac_fixture(skinned=True), "target.pac")
    part = original.submeshes[0]
    part.faces = [*part.faces, tuple(reversed(part.faces[0]))]
    part.face_count = len(part.faces)
    path = Path(export_glb(original, tmp_path, "card")[0])
    returned = tmp_path / "returned.glb"
    returned.write_bytes(_with_indices(path.read_bytes(), 0, [i for face in part.faces[:-1] for i in face]))
    Path(f"{returned}.meta.json").write_bytes(Path(f"{path}.meta.json").read_bytes())
    return original, path, returned


def _with_indices(data, mesh, indices):
    """The GLB with one mesh's index list replaced by a shorter one."""
    document, binary = glb_verify.parse_glb(data)
    primitive = document["meshes"][mesh]["primitives"][0]
    accessor = document["accessors"][primitive["indices"]]
    view = document["bufferViews"][accessor["bufferView"]]
    dtype = {5121: "<u1", 5123: "<u2", 5125: "<u4"}[accessor["componentType"]]
    raw = np.asarray(indices, dtype=dtype).tobytes()
    offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    assert len(indices) <= accessor["count"]
    accessor["count"] = len(indices)
    accessor.pop("min", None), accessor.pop("max", None)
    binary = bytearray(binary)
    binary[offset:offset + len(raw)] = raw
    return glb_verify.pack_glb_chunks(document, bytes(binary))


def test_an_untouched_model_with_repeated_triangles_returns_as_itself(tmp_path):
    original, path, returned = _hair_card(tmp_path)
    sent = next(iter(glb_verify.part_tables(path.read_bytes()).values()))
    back = next(iter(glb_verify.part_tables(returned.read_bytes()).values()))
    assert sent["topology"] != back["topology"]
    assert checks.same_topology(sent, back["faces"])
    mesh = recover_returned_vertex_splits(import_glb_with_sidecar(returned), original)
    assert [tuple(face) for face in mesh.submeshes[0].faces] == [tuple(face) for face in original.submeshes[0].faces]


# -- direct export ---------------------------------------------------------------------

def _direct(path, data, source_path="target.pac"):
    return BlenderDirectExporter().export_mesh_bytes(
        glb_path=path, sidecar_path=Path(f"{path}.meta.json"), original_bytes=data, source_path=source_path)


def test_direct_export_writes_deleted_faces(tmp_path):
    data = _pac_fixture(skinned=True)
    original = parse_pac(data, "target.pac")
    path = Path(export_glb(original, tmp_path, "model")[0])
    kept = original.submeshes[0].faces[:1]
    path.write_bytes(_with_indices(path.read_bytes(), 0, [index for face in kept for index in face]))
    rebuilt, route, _warnings = _direct(path, data)
    assert route == "replacement"
    part, source = parse_pac(rebuilt, "target.pac").submeshes[0], original.submeshes[0]
    assert len(part.faces) == 1
    assert [part.vertices[index] for index in part.faces[0]] == [source.vertices[index] for index in kept[0]]
    assert [part.bone_indices[index] for index in part.faces[0]] == [source.bone_indices[index] for index in kept[0]]


@pytest.mark.parametrize("refused", [False, True])
def test_a_deletion_leaves_the_close_up_model(tmp_path, monkeypatch, refused):
    # Its simpler model has two triangles as well, so the close-up model ends up with fewer than it.
    data = _pac_fixture(skinned=True, lower_matches_lod0=True)
    if refused:
        def refuse(*_args, **_kwargs):
            raise mesh_pac_topology_builder.PacTopologyRebuildBlocked(("TOPOLOGY_CONTRACT_UNSUPPORTED",), "refused")
        monkeypatch.setattr(mesh_pac_topology_builder, "build_pac_topology_rebuild", refuse)
    original = parse_pac(data, "target.pac")
    path = Path(export_glb(original, tmp_path, "model")[0])
    path.write_bytes(_with_indices(path.read_bytes(), 0, [int(index) for index in original.submeshes[0].faces[1]]))
    rebuilt, _route, warnings = _direct(path, data)
    part, source = parse_pac(rebuilt, "target.pac").submeshes[0], original.submeshes[0]
    if refused:
        assert len(rebuilt) == len(data) and part.vertices == source.vertices
        assert [tuple(face) for face in part.faces] == [tuple(source.faces[1])] * 2, "the removed triangle hides on the other"
    else:
        assert part.faces == [source.faces[1]] and part.vertices == source.vertices
    assert warnings and "1 removed triangle(s)" in warnings[0]


def test_deleted_faces_are_told_from_other_changes():
    original = parse_pac(_pac_fixture(skinned=True), "target.pac")
    edited = copy.deepcopy(original)
    part = edited.submeshes[0]
    part.faces, part.face_count = part.faces[:1], 1
    part.vertices[0] = (part.vertices[0][0] + .01, *part.vertices[0][1:])
    trimmed = with_deleted_faces(edited, original).submeshes[0]
    assert trimmed.topology_provenance.face_origins == (0,)
    assert trimmed.vertices[0] == part.vertices[0], "a moved vertex keeps its move"

    added = copy.deepcopy(edited)
    added.submeshes[0].faces = [*part.faces, (0, 1, 3)]
    assert with_deleted_faces(added, original) is None
    extra = copy.deepcopy(edited)
    extra.submeshes.append(copy.deepcopy(part))
    assert with_deleted_faces(extra, original) is None
    unknown = copy.deepcopy(edited)
    unknown.submeshes[0].source_vertex_map = [99, *part.source_vertex_map[1:]]
    assert with_deleted_faces(unknown, original) is None


def test_direct_export_of_another_change_says_what_to_do(tmp_path):
    data = _pac_fixture(skinned=True)
    original = parse_pac(data, "target.pac")
    path = Path(export_glb(original, tmp_path, "model")[0])
    # A face turned over is not one of the original's.
    path.write_bytes(_with_indices(path.read_bytes(), 0, [2, 1, 0]))
    with pytest.raises(ValueError, match="Click Send to CDMW"):
        _direct(path, data)


def test_direct_export_stores_a_displayed_character_in_the_bind_pose(character, tmp_path):  # noqa: F811
    path = _exported(character, tmp_path, displayed=True)
    rebuilt, route, _warnings = _direct(path, character.data, PATH)
    assert route == "edit"
    np.testing.assert_allclose(_points(parse_pac(rebuilt, PATH)), _points(character.bind), atol=2e-3)


# -- the open editor -------------------------------------------------------------------

@pytest.mark.parametrize("displayed", [True, False])
def test_a_return_lands_in_the_shape_the_editor_shows(character, displayed_session, tmp_path, displayed):  # noqa: F811
    from cdmw.services.blender_bridge.returns import StagedAsset, import_session_edit

    path = _exported(character, tmp_path / "sent", displayed=displayed)
    asset = StagedAsset("asset", path, Path(f"{path}.meta.json"), {}, {})
    rows = [{"part_index": index} for index in range(2)]
    mesh = import_session_edit(displayed_session.host, asset, rows)
    np.testing.assert_allclose(_points(mesh), _points(displayed_session.working()), atol=1e-5)


# -- the add-on ------------------------------------------------------------------------

def test_shading_smooth_keeps_the_normals_the_file_holds(monkeypatch):
    """Blender turns a face's custom normals when only its smooth flag changes."""
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(types=SimpleNamespace(), data=None, ops=None))
    from cdmw.blender_addon.cdmw_blender_bridge import blender_io

    class Mesh:
        has_custom_normals = True

        def __init__(self):
            self.normals, self.smooth = [(0., 0., 1.), (0., 1., 0.), (1., 0., 0.)], False
            self.polygons = type("Polygons", (list,), {"foreach_set": lambda _self, name, rows: self._shade(rows)})([0])

        def _shade(self, rows):
            self.smooth, self.normals = all(rows), [(.6, .8, 0.)] * 3

        @property
        def corner_normals(self):
            return [SimpleNamespace(vector=row) for row in self.normals]

        def normals_split_custom_set(self, rows):
            self.normals = list(rows)

        def update(self):
            pass

    mesh = Mesh()
    blender_io._shade_smooth(mesh)
    assert mesh.smooth and mesh.normals == [(0., 0., 1.), (0., 1., 0.), (1., 0., 0.)]
    plain = Mesh()
    plain.has_custom_normals = False
    blender_io._shade_smooth(plain)
    assert plain.smooth and plain.normals == [(.6, .8, 0.)] * 3, "a model without its own normals gets smooth ones"
