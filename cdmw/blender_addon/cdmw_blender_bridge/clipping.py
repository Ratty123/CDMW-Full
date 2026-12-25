"""Where the character's body comes through the clothes, drawn as dots and kept up to date.

The game hides skin under many of its own pieces, and those pieces do let some of it through. So
points that come through the untouched pieces as well are kept apart and drawn in a quieter colour.

A point of the body counts when clothing lies just under it, facing the same way, and nothing
covers it from outside. Bare skin has no clothing under it, so a neckline or a cuff stays quiet.
Only the view changes; no mesh is touched.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

import bpy

from . import blender_io, originals, session

#: How deep under the skin clothing still counts as the layer that should cover it, in metres.
MAX_DEPTH = 0.03
#: Clothing this far outside the skin covers it.
MAX_COVER = 0.12
#: A point closer to the clothing than this is on it, not through it.
TOUCHING = 0.0005
#: Seconds without a change before the dots are worked out again.
REFRESH_DELAY = 0.5
NEW_COLOR = (1.0, 0.12, 0.1, 1.0)
BEFORE_COLOR = (1.0, 0.8, 0.15, 1.0)
DOT_SIZE = 7.0


@dataclass
class Result:
    points: list = field(default_factory=list)
    #: Points that come through the pieces as the game made them, too.
    before: list = field(default_factory=list)
    #: Asset id (or object name) of the clothing -> how many points come through it.
    by_piece: Counter = field(default_factory=Counter)

    @property
    def count(self) -> int:
        return len(self.points)


@dataclass
class _State:
    enabled: bool = False
    result: Result | None = None
    by_pose: dict[str, int] = field(default_factory=dict)
    #: When something changed that the dots do not show yet; 0 when they are up to date.
    changed_at: float = 0.0
    handler: Any = None
    batches: tuple = ()


_state = _State()


# -- what is compared ---------------------------------------------------------------

def _shown(obj) -> bool:
    return obj.name in bpy.context.view_layer.objects and not obj.hide_viewport and not obj.hide_get()


def bodies() -> list:
    """The reference bodies of the characters in this scene, hidden ones as well."""

    return [obj for obj in bpy.data.objects
            if obj.type == "MESH" and obj.get("cdmw_reference") and obj.get("cdmw_ghost") is None
            and obj.name in bpy.context.scene.objects]


def clothes() -> list:
    """Everything visible that can cover a body: game pieces and the artist's own meshes."""

    found = []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH" or obj.get("cdmw_reference") or not _shown(obj) or not len(obj.data.polygons):
            continue
        if blender_io.is_startup_cube(obj):
            continue
        words = f"_{str(obj.get('cdmw_source_path') or '').lower().rsplit('/', 1)[-1]}_"
        if any(f"_{word}_" in words.replace(".", "_") for word in ("hair", "beard", "head", "nude")):
            continue
        found.append(obj)
    return found


# -- the test ------------------------------------------------------------------------

def _world_triangles(obj, depsgraph):
    """Evaluated points and triangles of an object in the world, with its pose and modifiers."""

    import numpy as np

    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", points)
        mesh.calc_loop_triangles()
        triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", triangles)
        normals = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("normal", normals)
    finally:
        evaluated.to_mesh_clear()
    matrix = np.array(evaluated.matrix_world, dtype=np.float64)
    points = points.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
    normals = normals.reshape(-1, 3) @ np.linalg.inv(matrix[:3, :3])
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-9)
    return points, triangles.reshape(-1, 3), normals


class _Layer:
    """Clothing as one surface that can be asked what covers a point of the skin."""

    def __init__(self, shapes: Iterable) -> None:
        import numpy as np
        from mathutils.bvhtree import BVHTree

        rows, faces, self.owners, offset = [], [], [], 0
        for owner, points, triangles in shapes:
            rows.append(points)
            faces.append(triangles + offset)
            self.owners.extend([owner] * len(triangles))
            offset += len(points)
        self.tree = None
        if faces:
            points = np.concatenate(rows)
            self.tree = BVHTree.FromPolygons(points.tolist(), np.concatenate(faces).tolist(), all_triangles=True)
            self.low, self.high = points.min(axis=0) - MAX_DEPTH, points.max(axis=0) + MAX_DEPTH

    def let_through(self, skin, normals) -> dict[int, str]:
        """Index of each skin point that comes through -> the clothing it comes through."""

        import numpy as np
        from mathutils import Vector

        found: dict[int, str] = {}
        if self.tree is None:
            return found
        near = np.flatnonzero(((skin >= self.low) & (skin <= self.high)).all(axis=1))
        cast = self.tree.ray_cast
        for index, point, normal in zip(near.tolist(), skin[near].tolist(), normals[near].tolist()):
            point, normal = Vector(point), Vector(normal)
            _hit, facing, face, depth = cast(point, -normal, MAX_DEPTH)
            if face is None or depth < TOUCHING or facing.dot(normal) < 0.35:
                continue
            if cast(point + normal * TOUCHING, normal, MAX_COVER)[2] is None:
                found[index] = self.owners[face]
        return found


def measure() -> Result:
    """Every body point that comes through the clothes, in the pose the scene is in now."""

    depsgraph = bpy.context.evaluated_depsgraph_get()
    result = Result()
    worn = clothes()
    now = _Layer((str(obj.get("cdmw_asset_id") or obj.name), *_world_triangles(obj, depsgraph)[:2]) for obj in worn)
    untouched = None
    for body in bodies():
        skin, _triangles, normals = _world_triangles(body, depsgraph)
        found = now.let_through(skin, normals)
        if not found:
            continue
        if untouched is None:
            shapes = ((obj.name, originals.world_shape(obj)) for obj in worn)
            untouched = _Layer((name, *shape) for name, shape in shapes if shape is not None)
        same = untouched.let_through(skin, normals)
        lifted = skin + normals * 0.0015
        for index, owner in found.items():
            if index in same:
                result.before.append(tuple(lifted[index]))
            else:
                result.points.append(tuple(lifted[index]))
                result.by_piece[owner] += 1
    return result


def check_poses(objects: Iterable, package: Mapping[str, Any]) -> dict[str, int]:
    """How many new points come through in every test pose. The current pose comes back afterwards."""

    from . import poses

    parts = [*objects, *bodies()]
    before = poses.active_pose(parts)
    counts = {}
    try:
        for name in poses.pose_names(package):
            poses.apply_pose(parts, package, name)
            bpy.context.view_layer.update()
            counts[name] = measure().count
    finally:
        poses.apply_pose(parts, package, before)
        bpy.context.view_layer.update()
    _state.by_pose = counts
    return counts


# -- showing it ------------------------------------------------------------------------

def is_on() -> bool:
    return _state.enabled


def result() -> Result | None:
    return _state.result


def pose_counts() -> dict[str, int]:
    return dict(_state.by_pose)


def _draw() -> None:
    if not _state.batches or not _state.enabled:
        return
    import gpu

    shader = gpu.shader.from_builtin("POINT_UNIFORM_COLOR")
    gpu.state.depth_test_set("LESS_EQUAL")
    gpu.state.point_size_set(DOT_SIZE * bpy.context.preferences.system.pixel_size)
    shader.bind()
    for color, batch in _state.batches:
        shader.uniform_float("color", color)
        batch.draw(shader)
    gpu.state.point_size_set(1.0)
    gpu.state.depth_test_set("NONE")


def _rebuild_batch() -> None:
    _state.batches = ()
    if bpy.app.background or not _state.result:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader

    shader = gpu.shader.from_builtin("POINT_UNIFORM_COLOR")
    _state.batches = tuple(
        (color, batch_for_shader(shader, "POINTS", {"pos": [tuple(map(float, point)) for point in points]}))
        for color, points in ((BEFORE_COLOR, _state.result.before), (NEW_COLOR, _state.result.points)) if points
    )


def turn_on() -> Result:
    _state.enabled = True
    if _state.handler is None and not bpy.app.background:
        _state.handler = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_VIEW")
    refresh()
    return _state.result


def turn_off() -> None:
    _state.enabled = False
    if _state.handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_state.handler, "WINDOW")
    _state.handler = _state.result = None
    _state.batches = ()
    _state.by_pose = {}
    session._tag_redraw()


def refresh() -> None:
    _state.changed_at = 0.0
    _state.result = measure()
    _rebuild_batch()
    session._tag_redraw()


def note_changed(*, only_posed: bool = False) -> None:
    """Something moved. Unless it was only the pose, the counts of the test poses no longer hold either."""

    if _state.enabled:
        _state.changed_at = time.monotonic()
        if not only_posed:
            _state.by_pose = {}


def tick() -> bool:
    """Work the dots out again once the artist has stopped changing things."""

    if not _state.enabled or not _state.changed_at or time.monotonic() - _state.changed_at < REFRESH_DELAY:
        return False
    refresh()
    return True


__all__ = ["Result", "bodies", "check_poses", "clothes", "is_on", "measure", "note_changed",
           "pose_counts", "refresh", "result", "tick", "turn_off", "turn_on"]
