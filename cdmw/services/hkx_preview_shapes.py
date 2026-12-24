"""Collision shapes as thin lines the 3D view can draw next to the model."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterator, Sequence

from cdmw.models import HkxPhysicsOverlayShape, ModelPreviewData, ModelPreviewMesh

SHAPE_COLOR = (0.20, 0.80, 0.95)
SELECTED_SHAPE_COLOR = (1.0, 0.72, 0.10)
MAX_SHAPES = 512
MAX_LINES_PER_SHAPE = 4_000
MAX_LINES = 24_000
_CIRCLE_STEPS = 20

_Point = tuple[float, float, float]
_Line = tuple[_Point, _Point]


@dataclasses.dataclass(frozen=True, slots=True)
class HkxPreviewShapeParts:
    """The parts one collision shape has in the preview package."""

    target: str
    outline_part: int
    selected_part: int


def _point(value: object) -> _Point | None:
    if not isinstance(value, Sequence) or len(value) < 3:
        return None
    try:
        point = (float(value[0]), float(value[1]), float(value[2]))
    except (TypeError, ValueError):
        return None
    return point if all(math.isfinite(axis) for axis in point) else None


def _sub(a: _Point, b: _Point) -> _Point:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: _Point, b: _Point) -> _Point:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(value: _Point) -> _Point | None:
    length = math.sqrt(sum(axis * axis for axis in value))
    return (value[0] / length, value[1] / length, value[2] / length) if length > 1.0e-9 else None


def _side_axes(direction: _Point) -> tuple[_Point, _Point]:
    helper = (0.0, 0.0, 1.0) if abs(direction[2]) < 0.9 else (1.0, 0.0, 0.0)
    side = _unit(_cross(direction, helper)) or (1.0, 0.0, 0.0)
    return side, _cross(direction, side)


def _circle(center: _Point, radius: float, u: _Point, v: _Point) -> Iterator[_Line]:
    points = [
        tuple(
            center[axis] + radius * (math.cos(angle) * u[axis] + math.sin(angle) * v[axis]) for axis in range(3)
        )
        for angle in (2.0 * math.pi * step / _CIRCLE_STEPS for step in range(_CIRCLE_STEPS))
    ]
    yield from zip(points, points[1:] + points[:1])


def _face_lines(shape: HkxPhysicsOverlayShape) -> list[_Line]:
    points = [_point(vertex) for vertex in shape.vertices]
    if not shape.faces and len(points) == 2 and None not in points:
        return [(points[0], points[1])]
    edges: dict[tuple[int, int], None] = {}
    for face in shape.faces:
        corners = [int(corner) for corner in face if 0 <= int(corner) < len(points) and points[int(corner)] is not None]
        for first, second in zip(corners, corners[1:] + corners[:1]):
            if first != second:
                edges.setdefault((min(first, second), max(first, second)))
        if len(edges) >= MAX_LINES_PER_SHAPE:
            break
    return [(points[first], points[second]) for first, second in edges]


def _bounds_lines(low: _Point, high: _Point) -> list[_Line]:
    corners = [tuple((high if mask >> axis & 1 else low)[axis] for axis in range(3)) for mask in range(8)]
    return [(corners[mask], corners[mask | 1 << axis]) for mask in range(8) for axis in range(3) if not mask >> axis & 1]


def shape_lines(shape: HkxPhysicsOverlayShape) -> list[_Line]:
    """The outline of one decoded collision shape, in the model preview's own space."""

    radius = max(0.0, float(shape.radius or 0.0))
    start, end = _point(shape.capsule_start), _point(shape.capsule_end)
    if start is not None and end is not None:
        direction = _unit(_sub(end, start))
        if direction is None or radius <= 0.0:
            return [(start, end)]
        u, v = _side_axes(direction)
        lines = [*_circle(start, radius, u, v), *_circle(end, radius, u, v)]
        for side in (u, v):
            for sign in (radius, -radius):
                offset = tuple(axis * sign for axis in side)
                lines.append(
                    (tuple(start[i] + offset[i] for i in range(3)), tuple(end[i] + offset[i] for i in range(3)))
                )
        return lines
    lines = _face_lines(shape)
    if lines:
        return lines
    center = _point(shape.center)
    if center is not None and radius > 0.0:
        x, y, z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
        return [line for u, v in ((x, y), (y, z), (z, x)) for line in _circle(center, radius, u, v)]
    low, high = _point(shape.bounds_min), _point(shape.bounds_max)
    return _bounds_lines(low, high) if low is not None and high is not None and low != high else []


def _line_mesh(lines: Sequence[_Line], thickness: float, *, name: str, color: _Point, part: int) -> ModelPreviewMesh:
    mesh = ModelPreviewMesh(material_name=name, preview_color=color, source_submesh_index=part)
    for start, end in lines:
        direction = _unit(_sub(end, start))
        if direction is None:
            continue
        u, v = _side_axes(direction)
        base = len(mesh.positions)
        for point in (start, end):
            for step in range(3):
                angle = 2.0 * math.pi * step / 3.0
                normal = tuple(math.cos(angle) * u[axis] + math.sin(angle) * v[axis] for axis in range(3))
                mesh.positions.append(tuple(point[axis] + thickness * normal[axis] for axis in range(3)))
                mesh.normals.append(normal)
                mesh.texture_coordinates.append((0.0, 0.0))
        for step in range(3):
            a, b = base + step, base + (step + 1) % 3
            mesh.indices.extend((a, b, b + 3, a, b + 3, a + 3))
    return mesh


def model_with_collision_shapes(model: ModelPreviewData) -> tuple[ModelPreviewData, tuple[HkxPreviewShapeParts, ...]]:
    """Add every collision shape twice: a thin outline, and a bright one for the selected row."""

    shapes = tuple(getattr(model.physics_overlay, "shapes", ()) or ())[:MAX_SHAPES]
    points = [point for mesh in model.meshes for point in mesh.positions]
    if not shapes or not points:
        return model, ()
    size = max(max(point[axis] for point in points) - min(point[axis] for point in points) for axis in range(3))
    part = max(int(mesh.source_submesh_index) for mesh in model.meshes) + 1
    part = max(part, len(model.meshes))
    meshes: list[ModelPreviewMesh] = []
    parts: list[HkxPreviewShapeParts] = []
    remaining = MAX_LINES
    for fallback_index, shape in enumerate(shapes):
        lines = shape_lines(shape)[:MAX_LINES_PER_SHAPE]
        if not lines or len(lines) > remaining:
            continue
        remaining -= len(lines)
        index = shape.source_shape_index if shape.source_shape_index >= 0 else fallback_index
        for offset, (width, color) in enumerate(((0.0012, SHAPE_COLOR), (0.0035, SELECTED_SHAPE_COLOR))):
            meshes.append(
                _line_mesh(lines, size * width, name=f"Collision shape {index}", color=color, part=part + offset)
            )
        parts.append(HkxPreviewShapeParts(f"shape/{index}", part, part + 1))
        part += 2
    if not meshes:
        return model, ()
    return dataclasses.replace(model, meshes=[*model.meshes, *meshes]), tuple(parts)


__all__ = ["HkxPreviewShapeParts", "model_with_collision_shapes", "shape_lines"]
