"""An uneven scale tilts normals: they must stay square to the stretched surface."""

import math

import pytest

from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.modding.static_mesh_replacer import StaticReplacementTransform, source_normal_transform_for_transformed_preview
from cdmw.modding.static_mesh_runtime_builder import _transformed_replacement_sources
from cdmw.ui.new_item.model_import import ModelPlacement, bake_mesh

SLOPE = [(0.0, 0.0, 0.0), (1.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 1.0, 1.0)]
NORMAL = (-math.sqrt(0.5), 0.0, math.sqrt(0.5))
TURN = (30.0, -20.0, 70.0)


def _slope():
    part = SubMesh(name="slope", material="slope", vertices=list(SLOPE), normals=[NORMAL] * 4,
                   tangents=[(math.sqrt(0.5), 0.0, math.sqrt(0.5), 1.0)] * 4, uvs=[(0.0, 0.0)] * 4,
                   faces=[(0, 1, 2), (1, 3, 2)])
    return ParsedMesh(path="slope.obj", format="obj", submeshes=[part])


def _minus(a, b):
    return tuple(a[axis] - b[axis] for axis in range(3))


def _dot(a, b):
    return sum(a[axis] * b[axis] for axis in range(3))


def _assert_square(part):
    edges = [_minus(part.vertices[index], part.vertices[0]) for index in (1, 2)]
    for normal in part.normals:
        assert _dot(normal, normal) == pytest.approx(1.0)
        for edge in edges:
            assert _dot(normal, edge) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("scale", [(1.0, 1.0, 1.0), (2.0, 1.0, 0.25), (0.3, 4.0, 1.0)])
def test_a_baked_placement_keeps_normals_square_to_the_surface(scale):
    part = bake_mesh(_slope(), ModelPlacement(offset=(1.0, 2.0, 3.0), rotation=TURN, scale=scale)).submeshes[0]
    _assert_square(part)
    along = _minus(part.vertices[1], part.vertices[0])
    length = math.sqrt(_dot(along, along))
    assert _dot(part.tangents[0], along) == pytest.approx(length)
    assert part.tangents[0][3] == 1.0


@pytest.mark.parametrize("scale", [(1.0, 1.0, 1.0), (2.0, 1.0, 0.25), (0.3, 4.0, 1.0)])
def test_the_built_model_keeps_normals_square_to_the_surface(scale):
    mesh = _slope()
    transform = ModelPlacement(rotation=TURN, scale=scale).build_transform(origin=(0.0, 0.0, 0.0))
    part = _transformed_replacement_sources(mesh, mesh, transform, [], global_transform_source_indices={0},
                                            alignment_basis_mesh=mesh)[0]
    _assert_square(part)
    matrix = source_normal_transform_for_transformed_preview(mesh, mesh, transform, 0,
                                                             global_transform_source_indices={0}, alignment_basis_mesh=mesh)
    moved = tuple(_dot(matrix[row * 3:row * 3 + 3], NORMAL) for row in range(3))
    length = math.sqrt(_dot(moved, moved))
    assert tuple(value / length for value in moved) == pytest.approx(part.normals[0], abs=1e-6)


def test_an_even_scale_leaves_normals_exactly_as_they_were():
    mesh = _slope()
    plain, scaled = (
        _transformed_replacement_sources(mesh, mesh, StaticReplacementTransform(
            alignment_mode="manual", rotate_xyz_degrees=TURN, scale_xyz=(size,) * 3, fit_to_original_bbox=False,
            scale_to_original_length=False), [], global_transform_source_indices={0}, alignment_basis_mesh=mesh)[0]
        for size in (1.0, 3.7))
    assert scaled.normals == plain.normals
