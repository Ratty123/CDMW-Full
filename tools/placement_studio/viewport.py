"""Qt-painted 3D viewport for the skeleton and its sockets.

Phase 2 needs sockets visible at correct positions, which a projected skeleton answers
directly. It deliberately does *not* drive the resident D3D11 preview yet: that helper is a
separate process, the embedded placement preview is documented as able to freeze the host, and
none of it is needed to verify socket geometry. The mesh render belongs in Phase 3, where
judging clipping actually requires it.

Everything here is read-only. Orbit with the left button, pan with the middle, wheel to zoom.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as _np

from PySide6.QtCore import QByteArray, QDataStream, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from cdmw.services.active_ui_translation import active_ui_localizer, translate_active_ui_text

from .gizmo import GizmoMixin
from .model import Vec3
from .palette import (
    _ATTACH_HELD,
    _ATTACH_STOWED,
    _BACKGROUND,
    _BODY_FILL,
    _BODY_SOLID,
    _BONE_COLOR,
    _BONE_COLOR_CARRYING,
    _CLIP_FILL,
    _LIGHT_AMBIENT,
    _LIGHT_DIR,
    _PIECE_TINTS,
    _GRID,
    _SHADE_LEVELS,
    _SOCKET_SELECTED,
    _SOCKET_UNUSED,
    _STAGE_EDGE,
    _SOCKET_USED,
    _TEXT,
    _TRIANGLE_BUDGET,
    _WEAPON_FILL,
)
from .skeleton import BoneHierarchy, PlacedSocket

def _key_light(right: Vec3, up: Vec3, forward: Vec3) -> "_np.ndarray":
    """The key light in world space, placed relative to the camera.

    `_LIGHT_DIR` is read in camera axes — right, up, and towards the viewer — so the light
    travels with the eye. Normalised here because the shading divides by the face normal's
    length alone; a light of any other length would scale every surface by the same wrong
    constant and wash the whole character out.
    """

    lx, ly, lz = _LIGHT_DIR
    light = _np.array((
        right.x * lx + up.x * ly - forward.x * lz,
        right.y * lx + up.y * ly - forward.y * lz,
        right.z * lx + up.z * ly - forward.z * lz,
    ), dtype=float)
    return light / (_np.linalg.norm(light) or 1.0)

#: Faces drawn per mesh while the playhead is running.
#:
#: 1,500 was measured against a 5,379-triangle coat, where it kept 94% of the filled area. The
#: same number against a 38,944-triangle character keeps 11%, and what is left is not a body —
#: it is a scatter of shards with the limbs missing.
#:
#: 4,000 holds ~77 fps on a fully dressed character in a bent-over pose, against 126 at 1,500.
#: 5,000 measured 62, which is too close to the floor to spend. The headroom came from the face
#: pass, which was reading numpy scalars one at a time and cost 4.2 us per triangle before it
#: was gathered into lists.
_MOVING_FACE_BUDGET = 4000

#: Faces per depth slab; see the slab comment in `_paint_meshes`.
_SLAB_FACES = 128

#: One QPainterPath element as QDataStream writes it: the element type (0 moves, 1 draws a
#: line) and the point, big-endian, which is the stream's default byte order.
_PATH_ELEMENT = _np.dtype([("type", ">i4"), ("x", ">f8"), ("y", ">f8")])
_WINDING_FILL = int(Qt.WindingFill.value)


def _same_geometry(old, new) -> bool:
    """Whether two meshes would draw the same picture.

    `_refresh_meshes` hands over a fresh mesh object on every call, also when nothing moved:
    a new rest-pose body for a selection change, a new weapon for an unchanged attachment
    matrix. Comparing the contents costs far less than the redraw it saves. Never touches a
    posed body's `vertices`, which would build one Vec3 object per vertex, some 15,000.
    """

    if old is new:
        return True
    if old is None or new is None or type(old) is not type(new):
        return False
    if old.triangles is not new.triangles:
        if isinstance(old.triangles, _np.ndarray) or isinstance(new.triangles, _np.ndarray):
            if old.triangles is None or new.triangles is None or not _np.array_equal(old.triangles, new.triangles):
                return False
        elif old.triangles != new.triangles:
            return False
    old_groups, new_groups = getattr(old, "groups", None), getattr(new, "groups", None)
    if old_groups is not new_groups and (
        old_groups is None or new_groups is None or not _np.array_equal(old_groups, new_groups)
    ):
        return False
    # A deferred pose is compared by the skinning it would run, never by running it.
    old_pose, new_pose = getattr(old, "pose_key", None), getattr(new, "pose_key", None)
    if old_pose is not None and new_pose is not None:
        return old_pose[0] == new_pose[0] and _np.array_equal(old_pose[1], new_pose[1])
    old_points, new_points = getattr(old, "points", None), getattr(new, "points", None)
    if old_points is not None or new_points is not None:
        if old_points is None or new_points is None:
            return False
        return old_points is new_points or (
            old_points.shape == new_points.shape and _np.array_equal(old_points, new_points)
        )
    return old.vertices == new.vertices


class _MeshPaintCache:
    """Brushes, pens and piece tints reused between frames.

    UI thread only, like every other Qt object here: the layer worker plans in NumPy and
    never touches one.
    """

    __slots__ = ("shades", "pens", "tint_key", "tints")

    def __init__(self) -> None:
        self.shades: Dict[tuple, QColor] = {}
        self.pens: Dict[int, QPen] = {}
        self.tint_key: Optional[tuple] = None
        self.tints: list = []

    def piece_tints(self, base: QColor, groups) -> list:
        """One colour per worn piece, with the body keeping the colour it already had.

        The tints carry the base colour's alpha so the see-through view stays see-through:
        picking a helmet must not quietly make the head opaque.
        """

        count = int(groups.max()) + 1 if len(groups) else 1
        key = (base.rgba(), count)
        if self.tint_key == key:
            return self.tints
        tints = [base]
        for index in range(1, count):
            tint = QColor(_PIECE_TINTS[(index - 1) % len(_PIECE_TINTS)])
            tint.setAlpha(base.alpha())
            tints.append(tint)
        self.tint_key = key
        self.tints = tints
        return tints

    def brush(self, source: QColor, colour: int, level: int) -> QColor:
        if len(self.shades) > 512:
            self.shades.clear()
            self.pens.clear()
        key = (colour, level)
        brush = self.shades.get(key)
        if brush is None:
            # 60 = a little over half the base lightness, 168 = two thirds brighter. The old
            # span was 68..150, which was enough for depth fog but too narrow to model a
            # shape: the difference between a shoulder and the chest under it landed inside
            # one step and read as flat.
            factor = 60 + int(level * (168 - 60) / max(1, _SHADE_LEVELS - 1))
            brush = QColor(source).lighter(factor)
            brush.setAlpha(source.alpha())
            self.shades[key] = brush
        return brush

    def pen(self, brush: QColor) -> QPen:
        key = brush.rgba()
        pen = self.pens.get(key)
        if pen is None:
            pen = self.pens[key] = QPen(brush, 1.0)
        return pen


@dataclass(frozen=True, slots=True)
class _MeshInput:
    """One mesh, as the face pass needs it: world positions and triangle indices.

    Colours travel as `QColor.rgba()` integers, never as QColor objects: the face pass runs
    on a worker, and the worker touches no Qt object at all.
    """

    #: (N, 3) positions, or a deferred pose whose `points` skin it on first use.
    world: object
    triangles: Optional["_np.ndarray"]
    triangle_count: int
    groups: Optional["_np.ndarray"]
    is_weapon: bool
    fill_key: int
    #: Colour per worn piece, indexed by `groups`, or None for one colour throughout.
    tint_keys: Optional[Tuple[int, ...]]


@dataclass(frozen=True, slots=True)
class _MeshScene:
    """Everything the face pass reads, taken on the UI thread.

    A snapshot rather than the viewport itself, so a worker can plan it while the user keeps
    changing the live scene. Nothing in it is mutated after it is taken.
    """

    frame: tuple
    meshes: Tuple[_MeshInput, ...]
    clipping: frozenset
    moving: bool
    #: Moving or dragging the view: the face budget tightens and the outline goes.
    thin: bool
    body: object
    #: `rgba -> QColor` for every colour a face can take. Read on the UI thread only.
    colours: dict


@dataclass(frozen=True, slots=True)
class _FacePlan:
    """The drawing a face pass worked out, ready for `_paint_plan` to put on screen."""

    #: The body's projected vertices `(sx, sy, depths)` for surface picking, or None.
    body_screen: Optional[tuple]
    #: The weapon's drawn triangles as `(ax, ay, bx, by, cx, cy)`, for clicking it.
    weapon_screen: list
    #: Per path, in drawing order: `colour * _SHADE_LEVELS + level`, and its face count.
    shades: List[int]
    sizes: List[int]
    #: Every path as QDataStream bytes; see `_path_stream`.
    stream: bytes
    outline: bool


_CLIP_KEY = _CLIP_FILL.rgba()


def _plan_meshes(scene: _MeshScene, cancelled=None) -> Optional[_FacePlan]:
    """Project, cull, light and depth-sort the meshes, in NumPy alone.

    Safe on any thread: it reads only the snapshot and builds no Qt object. Painting a
    QImage on a worker was tried and crashed the app in about a third of long sessions,
    in whatever the UI thread was painting at the time, so the worker stops here and the
    UI thread draws the result. None when `cancelled()` turns true part way: a superseded
    request stops rather than holding the GIL for a picture nobody will see.

    Vertices are projected *once per mesh*, not once per triangle that uses them: a body
    proxy has 3,038 vertices but 5,379 triangles, so the naive version did 3x the work.
    Back-facing triangles are dropped by screen winding, which halves the fill and is what
    makes an opaque body read as solid rather than as a wire ball.
    """

    rgt, upv, forward, eye, scale, cx, cy = scene.frame
    eye_at = _np.array((eye.x, eye.y, eye.z))
    light = _key_light(rgt, upv, forward)
    body_screen = None
    weapon_screen: list = []
    blocks = []
    for item in scene.meshes:
        if cancelled is not None and cancelled():
            return None
        world = item.world
        if not isinstance(world, _np.ndarray):
            world = world.points  # a deferred pose, skinned here: on the worker if planned there
            if world is None or not len(world):
                continue
        rel = world - eye_at
        depths = rel @ _np.array((forward.x, forward.y, forward.z))
        inv = scale / _np.where(depths > 0.02, depths, 1.0)
        sx = cx + (rel @ _np.array((rgt.x, rgt.y, rgt.z))) * inv
        sy = cy - (rel @ _np.array((upv.x, upv.y, upv.z))) * inv
        behind = depths <= 0.02
        sx[behind] = 0.0
        sy[behind] = 0.0

        is_weapon = item.is_weapon
        cull = not is_weapon
        if not is_weapon:
            body_screen = (sx, sy, depths)
        tri = item.triangles
        count = item.triangle_count
        budget = _TRIANGLE_BUDGET // 4 if scene.moving else _TRIANGLE_BUDGET
        min_area = (
            0.5 if is_weapon or count <= budget
            else 0.5 * count / budget
        )
        if tri is None:
            continue
        # The per-triangle test used to be a Python loop over every face doing a dozen
        # index lookups each — about half the mesh draw. Selecting in NumPy leaves Qt
        # objects to be built only for the faces that actually survive.
        i0, i1, i2 = tri[:, 0], tri[:, 1], tri[:, 2]
        da, db, dc = depths[i0], depths[i1], depths[i2]
        ax, ay = sx[i0], sy[i0]
        bx, by = sx[i1], sy[i1]
        gx, gy = sx[i2], sy[i2]
        area = (bx - ax) * (gy - ay) - (gx - ax) * (by - ay)
        keep = (da > 0.02) & (db > 0.02) & (dc > 0.02)
        keep &= (area >= min_area) if cull else (_np.abs(area) >= min_area)
        picked = _np.flatnonzero(keep)
        # While the playhead runs, keep only the largest faces. On the body the visible
        # 2,656 triangles carry 94% of their filled area in the largest 1,500, and the
        # ones dropped are the dense clusters around fingers and seams where neighbours
        # already overlap. Everything comes back the moment playback stops.
        if scene.thin and len(picked) > _MOVING_FACE_BUDGET:
            sizes = _np.abs(area[picked])
            picked = picked[
                _np.argpartition(sizes, len(picked) - _MOVING_FACE_BUDGET)[
                    -_MOVING_FACE_BUDGET:
                ]
            ]
        if not len(picked):
            continue
        mid = (da + db + dc) / 3.0

        # Light every surviving face by the direction it *faces*, not by how near it is.
        # Depth shading brightens the near edge of an arm and the near edge of the chest
        # identically, so the two merge into one flat patch; surface lighting separates
        # them and is what makes a limb read as round. The normal is taken from the world
        # positions, so nothing has to be carried through skinning — and it is turned
        # towards the eye, which makes it independent of winding. That matters because the
        # body is back-face culled and the weapon deliberately is not.
        corner = world[i0[picked]]
        normals = _np.cross(world[i1[picked]] - corner, world[i2[picked]] - corner)
        towards = _np.array((eye.x, eye.y, eye.z), dtype=float) - corner
        normals[_np.einsum("ij,ij->i", normals, towards) < 0.0] *= -1.0
        length = _np.linalg.norm(normals, axis=1)
        length[length == 0.0] = 1.0
        lit = _np.clip((normals @ light) / length, 0.0, 1.0)
        shade = _LIGHT_AMBIENT + (1.0 - _LIGHT_AMBIENT) * lit
        levels = _np.clip(
            (shade * (_SHADE_LEVELS - 1)).astype(_np.int32), 0, _SHADE_LEVELS - 1
        ).astype(_np.int64)

        # Worn pieces arrive as separate meshes and are merged for drawing; `groups` is the
        # only surviving record of where one ends, and it is what lets a helmet be told
        # from the head under it.
        if item.groups is not None and item.tint_keys is not None:
            colours = _np.asarray(item.tint_keys, dtype=_np.int64)[item.groups[picked]]
        else:
            colours = _np.full(len(picked), item.fill_key, dtype=_np.int64)

        corners = _np.stack((ax[picked], ay[picked], bx[picked], by[picked],
                             gx[picked], gy[picked]), axis=1)
        if is_weapon:
            if scene.clipping:
                touching = _np.isin(
                    _np.stack((i0[picked], i1[picked], i2[picked]), axis=1),
                    _np.fromiter(scene.clipping, dtype=_np.int64),
                ).any(axis=1)
                colours[touching] = _CLIP_KEY
            # Emit every triangle wound the same way round. A filled triangle looks
            # identical either way, but a winding fill *cancels* where two opposed
            # triangles overlap and punches a hole through the weapon — which is why
            # un-culled meshes used to be drawn one path at a time. Normalising here
            # is what lets them share a path with everything else.
            flipped = area[picked] < 0.0
            corners[flipped] = corners[flipped][:, [0, 1, 4, 5, 2, 3]]
            weapon_screen = [tuple(row) for row in corners.tolist()]
        blocks.append((mid[picked], corners, colours * _SHADE_LEVELS + levels))

    # The outline exists only to hide an antialiasing artefact: with NoPen, AA leaves a
    # sub-pixel gap along every shared edge and the background bleeds through as a
    # stipple. Antialiasing is already off while anything moves, so there is nothing to
    # hide then — and stroking every triangle edge costs 0.62 ms of the 1.48 ms paint.
    outline = not scene.thin
    if not blocks:
        return _FacePlan(body_screen, weapon_screen, [], [], b"", outline)
    if cancelled is not None and cancelled():
        return None
    mids = _np.concatenate([block[0] for block in blocks])
    corners = _np.concatenate([block[1] for block in blocks])
    shades = _np.concatenate([block[2] for block in blocks])

    # Back to front. A stable sort on the negated depth is the order the old
    # `list.sort(reverse=True)` gave, ties included.
    order = _np.argsort(-mids, kind="stable")
    total = len(order)

    # Batch same-shade triangles into one path per slab of depth-sorted faces.
    #
    # Batching used to key on *runs* of adjacent faces, which worked only because the shade
    # came from depth: neighbours in a depth-sorted list share a depth, so the runs were
    # thousands long. Lighting by surface direction breaks that — two faces at the same
    # depth can face opposite ways — and the naive version measured 1,977 paths a frame
    # against a few dozen, for 17 ms.
    #
    # So faces are collected into one path per shade *within a slab*, and the slab is
    # flushed before the next begins. Ordering between shades inside a slab is lost, but a
    # slab is a sixteenth of the depth range — a few centimetres on a character — and the
    # faces there are almost never the ones that occlude each other. Ordering *between*
    # slabs, which is what makes an arm sit in front of a chest, is kept exactly.
    # A fixed 128 faces per slab, not a fraction of the frame, because the artefact this
    # controls scales with geometry rather than with the picture. Clothing sits directly on
    # skin, so a coat and the chest under it are near enough coplanar that a mean-depth sort
    # flips between them — and the body speckles through the coat. Those speckles look
    # exactly like the weapon clipping this view exists to judge, which makes them worth
    # paying for: 128 costs 7.6 ms more on an idle repaint than slabs of 2,400 did, and
    # removes them. Nothing is paid while anything moves, where the face budget caps the
    # list at 1,500 and a slab is a twelfth of it.
    #
    # The grouping is done in NumPy and the paths are read from one QDataStream. Building
    # them with `moveTo`/`lineTo` was five Python calls per face, some 60,000 a frame, and
    # under a busy background loader each of those Python steps also queued for the GIL.
    sorted_shades = shades[order]
    _distinct, dense = _np.unique(sorted_shades, return_inverse=True)
    slab_keys = (_np.arange(total) // _SLAB_FACES) * (int(dense.max()) + 1) + dense
    _keys, opened, member = _np.unique(slab_keys, return_index=True, return_inverse=True)
    # Paths are drawn slab by slab, and inside a slab in the order their first face came.
    rank = _np.empty(len(opened), dtype=_np.int64)
    rank[_np.argsort(opened, kind="stable")] = _np.arange(len(opened))
    face_rank = rank[member.ravel()]
    drawn = order[_np.argsort(face_rank, kind="stable")]
    sizes = _np.bincount(face_rank, minlength=len(opened)).tolist()
    path_shades = sorted_shades[_np.sort(opened)].tolist()
    return _FacePlan(body_screen, weapon_screen, path_shades, sizes,
                     _path_stream(corners[drawn], sizes), outline)


def _paint_plan(painter: QPainter, plan: _FacePlan, colours: dict,
                cache: _MeshPaintCache) -> None:
    """Draw a face plan. UI thread only: this is where the Qt work is."""

    for shade, path in zip(plan.shades, _read_paths(plan.stream, plan.sizes)):
        colour, level = divmod(shade, _SHADE_LEVELS)
        brush = cache.brush(colours[colour], colour, level)
        if plan.outline:
            painter.setBrush(brush)
            painter.setPen(cache.pen(brush))
            painter.drawPath(path)
        else:
            painter.fillPath(path, brush)


def _paint_meshes(painter: QPainter, scene: _MeshScene, cache: _MeshPaintCache,
                  cancelled=None):
    """Plan and draw in one go; returns `(body_screen, weapon_screen)`, or None if cancelled."""

    plan = _plan_meshes(scene, cancelled)
    if plan is None:
        return None
    _paint_plan(painter, plan, scene.colours, cache)
    return plan.body_screen, plan.weapon_screen


def _path_stream(xy: "_np.ndarray", sizes: Sequence[int]) -> bytes:
    """Closed triangles as QDataStream bytes for `len(sizes)` paths, `sizes[i]` faces each.

    `xy` holds one triangle per row as `ax, ay, bx, by, cx, cy`. Each path is written as
    QPainterPath streams itself, and reads back equal to `moveTo`, `lineTo`, `lineTo`,
    `closeSubpath` per triangle, element for element: the close is a line back to A.
    """

    total = len(xy)
    elements = _np.empty((total, 4), dtype=_PATH_ELEMENT)
    elements["type"] = 1
    elements["type"][:, 0] = 0
    for slot, (x, y) in enumerate(((0, 1), (2, 3), (4, 5), (0, 1))):
        elements["x"][:, slot] = xy[:, x]
        elements["y"][:, slot] = xy[:, y]
    raw = memoryview(elements.tobytes())
    record = 4 * _PATH_ELEMENT.itemsize
    parts = []
    start = 0
    for faces in sizes:
        count = 4 * faces
        # Element count, the elements, the index of the last subpath's start, the fill rule.
        parts.append(count.to_bytes(4, "big"))
        parts.append(raw[start * record:(start + faces) * record])
        parts.append((count - 4).to_bytes(4, "big") + _WINDING_FILL.to_bytes(4, "big"))
        start += faces
    return b"".join(parts)


def _read_paths(stream: bytes, sizes: Sequence[int]):
    """The paths `_path_stream` wrote, one QPainterPath each."""

    if not sizes:
        return
    reader = QDataStream(QByteArray(stream))
    for _faces in sizes:
        path = QPainterPath()
        reader >> path
        yield path


def _triangle_paths(xy: "_np.ndarray", sizes: Sequence[int]):
    """Closed triangles as winding-fill paths: the first `sizes[0]` rows, then the next..."""

    return _read_paths(_path_stream(xy, sizes), sizes)


def _segment_on_screen(frame: tuple, a: Vec3, b: Vec3, near: float):
    """Project a line, trimming it to the near plane; see `SkeletonViewport._project_segment`."""

    right, up, forward, eye, scale, cx, cy = frame

    def depth_of(point: Vec3) -> float:
        return (
            (point.x - eye.x) * forward.x
            + (point.y - eye.y) * forward.y
            + (point.z - eye.z) * forward.z
        )

    da, db = depth_of(a), depth_of(b)
    if da <= near and db <= near:
        return None  # wholly behind the camera
    if da <= near or db <= near:
        # Slide the behind-camera end forward to where the line crosses the near plane.
        t = (near - da) / (db - da)
        crossing = Vec3(
            a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t
        )
        a, b = (crossing, b) if da <= near else (a, crossing)

    out = []
    for point in (a, b):
        rx, ry, rz = point.x - eye.x, point.y - eye.y, point.z - eye.z
        inv = scale / max(rx * forward.x + ry * forward.y + rz * forward.z, near)
        out.append(
            QPointF(
                cx + (rx * right.x + ry * right.y + rz * right.z) * inv,
                cy - (rx * up.x + ry * up.y + rz * up.z) * inv,
            )
        )
    return out[0], out[1]


def _paint_ground(painter: QPainter, frame: tuple, extent: float, near: float) -> None:
    """The measured grid; see `SkeletonViewport._draw_ground`."""

    step = 1.0  # one metre squares, always
    ticks = int(extent / step)

    minor = QPen(_GRID, 1)
    major = QPen(_GRID.lighter(140), 1)
    origin = QPen(_STAGE_EDGE, 2)
    painter.setBrush(Qt.NoBrush)
    for i in range(-ticks, ticks + 1):
        offset = i * step
        # Every fifth line brighter, and the pair through the origin brighter still, so
        # the plane reads as a measured floor rather than wallpaper.
        painter.setPen(origin if i == 0 else (major if i % 5 == 0 else minor))
        for a, b in (
            (Vec3(-extent, 0.0, offset), Vec3(extent, 0.0, offset)),
            (Vec3(offset, 0.0, -extent), Vec3(offset, 0.0, extent)),
        ):
            segment = _segment_on_screen(frame, a, b, near)
            if segment is not None:
                painter.drawLine(segment[0], segment[1])


def _paint_layer(width: int, height: int, ratio: float, rect: QRect, frame: tuple,
                 extent: float, near: float, plan: Optional[_FacePlan], colours: dict,
                 cache: _MeshPaintCache, antialias: bool = True) -> QImage:
    """The stationary picture as one image: background, floor and a face plan. UI thread."""

    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(_BACKGROUND)
    layer = QPainter(image)
    try:
        layer.setRenderHint(QPainter.Antialiasing, antialias)
        _paint_ground(layer, frame, extent, near)
        if plan is not None:
            _paint_plan(layer, plan, colours, cache)
    finally:
        layer.end()
    return image


def _render_layer(width: int, height: int, ratio: float, rect: QRect, frame: tuple,
                  extent: float, near: float, scene: Optional[_MeshScene],
                  cache: _MeshPaintCache, cancelled=None, antialias: bool = True):
    """Plan and paint a layer in one go, on the UI thread.

    Returns `(image, body_screen, weapon_screen)`, or None when `cancelled()` turned true
    before the plan was finished.
    """

    plan = None
    if scene is not None and scene.meshes:
        plan = _plan_meshes(scene, cancelled)
        if plan is None:
            return None
    image = _paint_layer(width, height, ratio, rect, frame, extent, near, plan,
                         scene.colours if scene is not None else {}, cache, antialias)
    if plan is None:
        return image, None, []
    return image, plan.body_screen, plan.weapon_screen


@dataclass(slots=True)
class Camera:
    """Orbit camera around a target point."""

    yaw: float = 30.0
    pitch: float = -12.0
    distance: float = 3.2
    target: Vec3 = field(default_factory=lambda: Vec3(0.0, 0.9, 0.0))
    fov: float = 45.0

    def clamp(self) -> None:
        self.pitch = max(-89.0, min(89.0, self.pitch))
        self.distance = max(0.35, min(24.0, self.distance))

    def basis(self) -> Tuple[Vec3, Vec3, Vec3]:
        """Camera right / up / forward unit vectors."""

        yaw, pitch = math.radians(self.yaw), math.radians(self.pitch)
        forward = Vec3(
            math.cos(pitch) * math.sin(yaw),
            math.sin(pitch),
            math.cos(pitch) * math.cos(yaw),
        )
        right = Vec3(math.cos(yaw), 0.0, -math.sin(yaw))
        up = Vec3(
            -math.sin(pitch) * math.sin(yaw),
            math.cos(pitch),
            -math.sin(pitch) * math.cos(yaw),
        )
        return right, up, forward

    def eye(self) -> Vec3:
        _right, _up, forward = self.basis()
        return Vec3(
            self.target.x - forward.x * self.distance,
            self.target.y - forward.y * self.distance,
            self.target.z - forward.z * self.distance,
        )


class SkeletonViewport(GizmoMixin, QWidget):
    """Projects bones and sockets, and reports clicks on socket markers."""

    socket_clicked = Signal(str)
    # World-space delta produced by dragging the selected socket, already snapped.
    socket_dragged = Signal(str, float, float, float)
    # World-space rotation axis plus a snapped angle in degrees.
    socket_rotated = Signal(str, float, float, float, float)
    # The weapon mesh was clicked, so the caller can select whatever positions it.
    weapon_clicked = Signal()
    # Tilt: a snapped roll in degrees. The axis is *not* sent — a roll must happen about the
    # item's own local long axis, and only the caller knows that; a world axis converted into
    # bone space rotates the item about the wrong thing and changes where the blade points.
    socket_rolled = Signal(str, float)
    # A point picked off the body surface: world x, y, z. Emitted in "pick" edit mode.
    surface_picked = Signal(float, float, float)
    frame_painted = Signal(float)
    #: A bone was clicked while the animation editor picks bones.
    bone_clicked = Signal(str)
    #: World-space rotation axis plus snapped degrees when dragging the selected bone.
    bone_rotated = Signal(str, float, float, float, float)
    #: World-space delta when dragging the selected bone in Move mode.
    bone_moved = Signal(str, float, float, float)
    #: User dragged the floor root trajectory endpoint handle (world x, world z).
    root_handle_dragged = Signal(float, float)
    #: User dragged the IK limb target handle in world space (dx, dy, dz).
    reach_handle_dragged = Signal(float, float, float)
    #: A Move, Rotate or Tilt drag on the selected point ended (the button was released).
    drag_finished = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        #: Orbit direction. True: the near side of the character follows the pointer on both
        #: axes, as in the Mesh Editor. False: the camera follows the pointer instead.
        self._orbit_follows_pointer = True
        self.setMinimumSize(420, 420)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._camera = Camera()
        self._hierarchy: Optional[BoneHierarchy] = None
        self._sockets: List[PlacedSocket] = []
        self._usage: Dict[str, int] = {}
        self._selected = ""
        self._bone_picking = False
        self._picked_bone = ""
        self._pending_bone = None
        self._motion_paths: Optional[dict] = None
        self._pose_ghosts: tuple = ()
        self._show_motion_paths: bool = True
        self._show_pose_ghosts: bool = False
        self._motion_handles: Dict[str, Vec3] = {}
        self._motion_handle_screen: Dict[str, QPointF] = {}
        self._dragging_motion_handle: str = ""
        self._hovered_motion_handle: str = ""
        self._hovered = ""
        self._attachments: Dict[str, Vec3] = {}
        self._carrying_bones: set[str] = set()
        self._show_bones = True
        self._show_labels = True
        self._show_unused = True
        self._screen: Dict[str, QPointF] = {}
        self._last_mouse: Optional[QPoint] = None
        self._drag_button = Qt.NoButton
        self._edit_mode = "off"   # off | move | rotate | tilt
        # Blade direction in world space, supplied by the caller: tilt rolls about the item's
        # own long axis, which no world X/Y/Z ring ever lines up with.
        self._blade_axis: Optional[Vec3] = None
        self._weapon_screen: List[Tuple[float, float, float, float, float, float]] = []
        # Projected body vertices from the last paint, parallel to `self._body.vertices`.
        # Picking reuses the paint's projection rather than re-deriving a ray: the surface
        # the user clicked is the surface they were looking at.
        self._body_screen: Optional[Tuple[List[float], List[float], List[float]]] = None
        self._snap = 0.020
        self._angle_snap = 5.0
        self._gizmo_anchor: Optional[Vec3] = None
        # Projected ring polylines, cached during paint so a press can hit-test them.
        self._rings: Dict[str, List[QPointF]] = {}
        self._ring_centre: Optional[QPointF] = None
        self._grabbed_axis = ""
        self._hovered_axis = ""
        self._angle_residual = 0.0
        # The free trackball's unspent degrees about camera up and right, kept between events.
        self._trackball_residual = [0.0, 0.0]
        self._grab_angle: Optional[float] = None
        self._solid = False
        # Camera frame cache. `_project` used to recompute the basis and eye for *every* point,
        # which meant ~36,600 basis() calls and 1.7M trig calls per frame at 12 FPS.
        self._frame_key: Optional[tuple] = None
        self._frame: Optional[tuple] = None

        self._drag_residual = Vec3()
        self._dragging_socket = ""
        self._dragging_bone = ""
        self._bone_dragged = False
        self._bone_gizmo_mode = "off"
        self._body = None
        self._weapon = None
        self._clipping: set[int] = set()
        self._body_tris = None
        self._weapon_tris = None
        self._body_tris_src = None
        # World positions as arrays, for the surface lighting. A `Mesh` keeps its vertices as
        # Vec3 objects; rebuilding the array per frame costs more than the shading it feeds.
        # Keyed by the vertex tuple, which also keeps it alive, so the body and the weapon do
        # not evict each other every frame.
        self._points_cache: Dict[int, tuple] = {}
        self._paint_cache = _MeshPaintCache()
        #: `(key, image)` of the stationary layer: background, floor and meshes. The key is
        #: `(view, geometry generation)`; see `_draw_scene_background`.
        self._scene_background = None
        #: Bumped whenever `set_meshes` changes what the meshes would draw.
        self._mesh_generation = 0
        #: Key of the layer image the last paint put on screen, or None after a direct draw.
        self._shown_layer = None
        self._layer_shown_once = False
        #: Layer key a worker is drawing right now, if any.
        self._pending_layer = None
        #: `(key, image)` of the last playback frame a worker drew; see `_moving_in_background`.
        self._moving_layer = None
        self._frame_complete = True
        self._layer_task = None
        #: Layers with new geometry are drawn off the UI thread. Turned off for good if a
        #: worker ever fails, so a broken worker costs speed rather than the picture.
        self.background_layers = True
        self._show_meshes = True
        # Which rig the camera was last framed for; see `set_scene`.
        self._framed_source: Optional[str] = None
        self._ground_extent = self.GROUND_EXTENT
        # Camera tracking through travelling clips; see `set_scene`.
        self._follow = True
        self._follow_anchor: Optional[Vec3] = None
        self._dragging_view = False
        self._wheel_zooming = False
        self._settle_in_background = False
        self._legend_cache = None
        self._wheel_settle_timer = QTimer(self)
        self._wheel_settle_timer.setSingleShot(True)
        self._wheel_settle_timer.setInterval(140)
        self._wheel_settle_timer.timeout.connect(self._on_wheel_settled)
        # Set while the playhead runs: heavy geometry thins out so the frame keeps up.
        self._moving = False
        self.last_paint_seconds = 0.0

    def _on_wheel_settled(self) -> None:
        self._wheel_zooming = False
        self._settle_in_background = True
        self.update()

    # ── inputs ──────────────────────────────────────────────────────

    def set_scene(
        self,
        hierarchy: Optional[BoneHierarchy],
        sockets: Sequence[PlacedSocket],
        usage: Optional[Dict[str, int]] = None,
    ) -> None:
        self._hierarchy = hierarchy
        self._sockets = list(sockets)
        self._usage = dict(usage or {})
        self._carrying_bones = {
            placed.bone.name for placed in self._sockets if placed.bone is not None
        }
        # Frame the camera when the *rig* changes, not on every scene update: playback pushes
        # a new scene every frame, and re-framing there threw away the user's orbit and zoom
        # thirty times a second. Afterwards the camera only *tracks* — the target follows the
        # character's root by its delta, so a clip that travels ten metres stays in view while
        # any orbit, zoom or pan the user applied is preserved.
        source = hierarchy.source if hierarchy is not None else ""
        anchor = self._root_anchor(hierarchy)
        if hierarchy is not None and len(hierarchy) and source != self._framed_source:
            self._framed_source = source
            low, high = hierarchy.bounds()
            self._camera.target = Vec3((low.x + high.x) / 2, (low.y + high.y) / 2, (low.z + high.z) / 2)
            span = max(high.y - low.y, high.x - low.x, 0.6)
            self._camera.distance = span * 1.9
            self._camera.clamp()
        elif anchor is not None and self._follow_anchor is not None and self._follow:
            self._camera.target = Vec3(
                self._camera.target.x + (anchor.x - self._follow_anchor.x),
                self._camera.target.y + (anchor.y - self._follow_anchor.y),
                self._camera.target.z + (anchor.z - self._follow_anchor.z),
            )
        self._follow_anchor = anchor
        self.update()

    def set_moving(self, value: bool) -> None:
        """Whether the playhead is running.

        A body proxy is 5,379 triangles and every one of them becomes a QPolygonF. Holding
        full detail through playback costs more than it shows at 60 fps, so the budget
        tightens while moving and snaps back the moment you pause.
        """

        value = bool(value)
        if value != self._moving:
            self._moving = value
            self.last_paint_seconds = 0.0
            self.update()

    def set_follow(self, value: bool) -> None:
        """Whether the camera tracks the character through a travelling clip."""

        self._follow = bool(value)

    @staticmethod
    def _root_anchor(hierarchy: Optional[BoneHierarchy]) -> Optional[Vec3]:
        """The character's root position — the thing worth tracking.

        Deliberately not the bounds centre: limbs swing it around by a hand's width every
        frame, which reads as the camera shaking.
        """

        if hierarchy is None or not len(hierarchy):
            return None
        for name in ("Bip01", "Bip01 Pelvis", "B_MoveControl_01"):
            bone = hierarchy.by_name(name)
            if bone is not None:
                return bone.world_position
        roots = hierarchy.roots()
        return roots[0].world_position if roots else None

    def set_selected(self, socket_name: str) -> None:
        self._selected = socket_name or ""
        self.update()

    def set_attachments(self, points: Dict[str, Vec3]) -> None:
        """Stowed/held attachment points for the selected equipment row."""

        self._attachments = {k: v for k, v in (points or {}).items() if v is not None}
        self.update()

    def set_motion_paths(self, paths: Optional[dict], ghosts: Sequence = (), *,
                         show_paths: bool = True, show_ghosts: bool = False,
                         handles: Optional[Dict[str, Vec3]] = None) -> None:
        """Supply 3D root trajectory, extremity motion arcs, onion-skin ghosts, and drag handles."""

        self._motion_paths = paths
        self._pose_ghosts = tuple(ghosts or ())
        self._show_motion_paths = bool(show_paths)
        self._show_pose_ghosts = bool(show_ghosts)
        self._motion_handles = {k: v for k, v in (handles or {}).items() if v is not None}
        self.update()

    def clear_motion_paths(self) -> None:
        if (self._motion_paths is None and not self._pose_ghosts and not self._motion_handles):
            return
        self._motion_paths = None
        self._pose_ghosts = ()
        self._motion_handles = {}
        self._motion_handle_screen = {}
        self._dragging_motion_handle = ""
        self._hovered_motion_handle = ""
        self.update()

    def set_show_bones(self, value: bool) -> None:
        self._show_bones = bool(value)
        self.update()

    def set_show_labels(self, value: bool) -> None:
        self._show_labels = bool(value)
        self.update()

    def set_show_unused(self, value: bool) -> None:
        self._show_unused = bool(value)
        self.update()

    def set_meshes(self, body=None, weapon=None, clipping: Sequence[int] = ()) -> None:
        """Body proxy and the placed weapon, plus the weapon vertices inside the body."""

        # Triangle indices as an array, built when the geometry changes rather than every
        # frame: the per-frame cost is the projection and the fill, not the topology.
        # Keyed on the triangle list itself, not on the mesh. A posed body is a fresh object
        # every frame while its topology is the same tuple throughout, so identity on the mesh
        # rebuilt a 5,379-row index array on every frame of playback for no change.
        body_tris_src = getattr(body, "triangles", None)
        if body_tris_src is not self._body_tris_src:
            self._body_tris_src = body_tris_src
            if body is not None and body_tris_src is not None and len(body_tris_src):
                if isinstance(body_tris_src, _np.ndarray) and body_tris_src.dtype == _np.int32:
                    self._body_tris = body_tris_src
                else:
                    self._body_tris = _np.asarray(body_tris_src, dtype=_np.int32)
            else:
                self._body_tris = None
        weapon_tris_src = getattr(weapon, "triangles", None)
        if weapon_tris_src is not getattr(self, '_weapon_tris_src', None):
            self._weapon_tris_src = weapon_tris_src
            if weapon is not None and weapon_tris_src is not None and len(weapon_tris_src):
                if isinstance(weapon_tris_src, _np.ndarray) and weapon_tris_src.dtype == _np.int32:
                    self._weapon_tris = weapon_tris_src
                else:
                    self._weapon_tris = _np.asarray(weapon_tris_src, dtype=_np.int32)
            else:
                self._weapon_tris = None
        clipping_set = set(int(i) for i in clipping)
        changed = (
            not _same_geometry(self._body, body)
            or not _same_geometry(self._weapon, weapon)
            or clipping_set != self._clipping
        )
        self._body = body
        self._weapon = weapon
        self._clipping = clipping_set
        if changed:
            self._mesh_generation += 1
            self.update()

    def set_show_meshes(self, value: bool) -> None:
        self._show_meshes = bool(value)
        self.update()

    def set_solid(self, value: bool) -> None:
        """Opaque body instead of see-through. Backface culling is what makes it read solid."""

        self._solid = bool(value)
        self.update()

    def set_edit_mode(self, mode: str) -> None:
        """`off` orbits; `move` drags; `rotate` twists; `tilt` rolls; `route` re-points a row.

        `route` deliberately grabs nothing. It is a pure pick — a click names the socket the
        selected part should use — so no gesture can nudge geometry while the user is aiming.
        `pick` is the same idea for geometry: a click names a point on the body.
        """

        self._edit_mode = (
            mode if mode in ("off", "move", "rotate", "tilt", "route", "pick") else "off"
        )
        if self._edit_mode != "rotate" and not (
            getattr(self, "_bone_picking", False)
            and getattr(self, "_picked_bone", "")
            and getattr(self, "_bone_gizmo_mode", "off") == "rotate"
        ):
            # Only rotate mode paints (and hit-tests) rings. Leaving them cached would let a
            # stale grab survive a mode change.
            self._rings = {}
            self._ring_centre = None
            self._grabbed_axis = ""
            self._hovered_axis = ""
        self.setCursor(
            {
                "move": Qt.SizeAllCursor,
                "rotate": Qt.CrossCursor,
                "tilt": Qt.SplitHCursor,
                "route": Qt.PointingHandCursor,
            }.get(self._edit_mode, Qt.ArrowCursor)
        )
        self.update()

    @property
    def edit_mode(self) -> str:
        return self._edit_mode

    def set_snap(self, step: float) -> None:
        self._snap = max(0.0, float(step))

    def set_angle_snap(self, degrees: float) -> None:
        self._angle_snap = max(0.0, float(degrees))

    def view_axes(self) -> Tuple[Vec3, Vec3, Vec3]:
        """The camera's right, up and forward (into the scene) directions, in world space.

        For controls that turn the selected item the way it looks on screen.
        """

        return self._camera.basis()

    def set_blade_axis(self, axis: Optional[Vec3]) -> None:
        """The item's long axis in world space, for tilt (roll along the blade)."""

        self._blade_axis = axis

    def set_bone_picking(self, enabled: bool) -> None:
        """While on, a click near a joint picks that bone instead of a socket."""

        self._bone_picking = bool(enabled)
        if not enabled:
            self._picked_bone = ""
            self._dragging_bone = ""
            self._bone_dragged = False
        self.update()

    def set_bone_gizmo_mode(self, mode: str) -> None:
        """Select direct bone manipulation mode while posing (`off`, `rotate`, `move`)."""

        self._bone_gizmo_mode = mode if mode in ("off", "rotate", "move") else "off"
        if self._bone_gizmo_mode != "rotate" and self._edit_mode != "rotate":
            self._rings = {}
            self._ring_centre = None
            self._grabbed_axis = ""
            self._hovered_axis = ""
        if self._edit_mode == "off" and self._bone_picking:
            self.setCursor(
                Qt.SizeAllCursor if self._bone_gizmo_mode == "move"
                else Qt.CrossCursor if self._bone_gizmo_mode == "rotate"
                else Qt.ArrowCursor
            )
        self.update()

    def set_picked_bone(self, name: str) -> None:
        self._picked_bone = name or ""
        self.update()

    def _bone_points(self):
        """Every bone's screen position and its depth in front of the camera."""

        bones = self._hierarchy.bones if self._hierarchy is not None else ()
        if not bones:
            return bones, None, None, None
        right, up, forward, eye, scale, cx, cy = self._view_frame()
        points = _np.asarray([bone.bind_matrix[12:15] for bone in bones])
        rel = points - (eye.x, eye.y, eye.z)
        depth = rel @ _np.asarray((forward.x, forward.y, forward.z))
        inv = scale / _np.where(depth > 0.02, depth, 1.0)
        sx = cx + (rel @ _np.asarray((right.x, right.y, right.z))) * inv
        sy = cy - (rel @ _np.asarray((up.x, up.y, up.z))) * inv
        return bones, sx, sy, depth

    def _bone_at(self, point) -> str:
        """The joint under `point`, within ten pixels.

        Joints crowd: a hand has its fingers within a few pixels, and a far shoulder can sit
        right behind a near one. Of the joints within three pixels of the closest, the one
        nearest the camera wins.
        """

        bones, sx, sy, depth = self._bone_points()
        if sx is None:
            return ""
        distance = _np.hypot(sx - point.x(), sy - point.y())
        valid = _np.isfinite(distance) & (depth > 0.02)
        distance = _np.where(valid, distance, _np.inf)
        best = float(distance.min())
        if not _np.isfinite(best) or best > 10.0:
            return ""
        close = _np.flatnonzero(distance <= best + 3.0)
        return bones[int(close[_np.argmin(depth[close])])].name

    def _draw_picked_bone(self, painter: QPainter) -> None:
        if not self._bone_picking or not self._picked_bone:
            return
        bones, sx, sy, depth = self._bone_points()
        if sx is None:
            return
        for index, bone in enumerate(bones):
            if bone.name == self._picked_bone and depth[index] > 0.02:
                painter.setPen(QPen(_SOCKET_SELECTED, 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(float(sx[index]), float(sy[index])), 8.0, 8.0)
                painter.drawText(QPointF(float(sx[index]) + 11, float(sy[index]) - 9), bone.name)
                return

    def set_gizmo_anchor(self, point: Optional[Vec3]) -> None:
        """Where to draw the rotation rings.

        A child socket has no world position of its own, so the caller supplies the composed
        attachment point instead — otherwise rotate mode shows no gizmo at all for exactly the
        sockets that control held orientation.
        """

        self._gizmo_anchor = point
        self.update()

    def reset_view(self) -> None:
        self._camera.yaw, self._camera.pitch = 30.0, -12.0
        # Framing is otherwise skipped for the rig already on screen, which is the whole
        # point of this button.
        self._framed_source = None
        self._follow_anchor = None
        self.set_scene(self._hierarchy, self._sockets, self._usage)

    # ── projection ──────────────────────────────────────────────────

    def _view_frame(self):
        """Camera basis, eye, and projection scale, recomputed only when the view changes."""

        key = (
            self._camera.yaw, self._camera.pitch, self._camera.distance,
            self._camera.target.x, self._camera.target.y, self._camera.target.z,
            self._camera.fov, self.width(), self.height(),
        )
        if key != self._frame_key:
            right, up, forward = self._camera.basis()
            eye = self._camera.eye()
            scale = (self.height() / 2.0) / math.tan(math.radians(self._camera.fov) / 2.0)
            self._frame = (right, up, forward, eye, scale,
                           self.width() / 2.0, self.height() / 2.0)
            self._frame_key = key
        return self._frame

    def _project(self, point: Vec3) -> Optional[QPointF]:
        right, up, forward, eye, scale, cx, cy = self._view_frame()
        rx = point.x - eye.x
        ry = point.y - eye.y
        rz = point.z - eye.z
        depth = rx * forward.x + ry * forward.y + rz * forward.z
        if depth <= 0.02:
            return None
        inv = scale / depth
        sx = (rx * right.x + ry * right.y + rz * right.z) * inv
        sy = (rx * up.x + ry * up.y + rz * up.z) * inv
        return QPointF(cx + sx, cy - sy)

    # ── painting ────────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        started = time.perf_counter()
        self._frame_complete = True
        try:
            self._paint_frame()
        finally:
            self.last_paint_seconds = time.perf_counter() - started
            # Playback asks for its next pose when a frame has painted. A playback frame still
            # still being planned on the worker is not one yet: asking then would pose again before the
            # last pose was ever shown.
            if self._frame_complete:
                self.frame_painted.emit(self.last_paint_seconds)

    def _paint_frame(self) -> None:
        painter = QPainter(self)
        # Antialiasing costs ~40% of the mesh draw. At 60 fps the stair-stepping is not
        # visible on a moving silhouette, and it comes straight back the moment you pause.
        painter.setRenderHint(
            QPainter.Antialiasing, not (self._moving or self._dragging_view)
        )
        if self._hierarchy is None or not len(self._hierarchy):
            self._scene_background = None
            self._shown_layer = None
            painter.fillRect(self.rect(), _BACKGROUND)
            painter.setPen(QPen(_TEXT))
            painter.drawText(self.rect(), Qt.AlignCenter, translate_active_ui_text("No skeleton loaded"))
            return

        self._draw_scene_background(painter)
        if self._show_bones:
            self._draw_bones(painter)
        self._draw_picked_bone(painter)
        self._draw_sockets(painter)
        show_rotate_rings = (
            (self._edit_mode == "rotate" and self._selected)
            or (
                self._bone_picking
                and self._picked_bone
                and getattr(self, "_bone_gizmo_mode", "off") == "rotate"
                and self._gizmo_anchor is not None
            )
        )
        if show_rotate_rings:
            self._draw_rotation_rings(painter)
        elif self._edit_mode == "tilt" and self._selected:
            self._draw_blade_axis(painter)
        self._draw_attachments(painter)
        self._draw_pose_ghosts(painter)
        self._draw_motion_paths(painter)
        self._draw_combat_overlay(painter)
        self._draw_legend(painter)

    def _draw_scene_background(self, painter: QPainter) -> None:
        """Reuse stationary geometry while sockets, selection and gizmos stay live."""
        ratio = self.devicePixelRatioF()
        width, height = math.ceil(self.width() * ratio), math.ceil(self.height() * ratio)
        pixels = width * height
        scale_cap = math.sqrt((4 * 1024 * 1024) / pixels) if pixels > 4 * 1024 * 1024 else 1.0
        layer_width = max(1, int(width * scale_cap))
        layer_height = max(1, int(height * scale_cap))
        layer_ratio = ratio * scale_cap
        # Interactive view moves, playback, or wheel zooms draw thinned geometry immediately.
        if self._moving or self._dragging_view or self._wheel_zooming:
            idle, self._scene_background = self._scene_background, None
            self._shown_layer = None
            if self._moving_in_background(layer_width, layer_height):
                if self._moving_layer is None and idle is not None:
                    self._moving_layer = idle  # the still picture, until the first pose lands
                self._draw_moving_layer(painter, layer_width, layer_height, layer_ratio)
                return
            self._pending_layer = None
            self._moving_layer = None
            painter.fillRect(self.rect(), _BACKGROUND)
            self._draw_ground(painter)
            if self._show_meshes:
                self._draw_meshes(painter)
            return
        settle = self._settle_in_background
        self._settle_in_background = False
        camera = self._camera
        view = (layer_width, layer_height, layer_ratio, camera.yaw, camera.pitch, camera.distance,
                camera.fov, camera.target.x, camera.target.y, camera.target.z,
                self._solid, self._show_meshes, self.GROUND_EXTENT)
        key = (view, self._mesh_generation)
        held = self._scene_background
        if held is None or held[0] != key:
            # New geometry under an unchanged camera — a body arriving, an armour piece, a
            # weapon being placed — is planned by a worker while the picture already on
            # screen stays up, and painted here when the plan lands. On the UI thread the
            # whole draw measured 40 ms alone and 2.7 s while the loaders ran Python, because
            # every NumPy pass in it gives the GIL away and then queues to get it back; the
            # Qt part left here keeps the GIL and costs about 20 ms. A programmatic camera
            # change still draws here and now so non-interactive updates answer immediately,
            # while settling after drag/wheel settles via the background worker.
            scene = self._mesh_scene() if self._show_meshes else None
            on_screen = held is not None and held[0] == self._shown_layer
            same_view = on_screen and held[0][0] == view
            resized = on_screen and not same_view and held[0][0][3:] == view[3:]
            if self.background_layers and scene is not None and scene.meshes and (
                same_view or resized or settle or not self._layer_shown_once
            ):
                self._request_layer(key, layer_width, layer_height, layer_ratio, scene)
                if same_view:
                    self._draw_layer_image(painter, held[1])
                    self._shown_layer = held[0]
                elif resized:
                    self._draw_resized(painter, held[1])
                    self._shown_layer = held[0]
                elif settle:
                    painter.fillRect(self.rect(), _BACKGROUND)
                    self._draw_ground(painter)
                    self._draw_meshes(painter, thin_override=True)
                    self._shown_layer = None
                else:
                    # The very first picture: the floor now, the meshes when they are ready.
                    image, _body, _weapon = _render_layer(
                        layer_width, layer_height, layer_ratio, QRect(self.rect()),
                        self._view_frame(), self.GROUND_EXTENT, self._NEAR, None, self._paint_cache,
                    )
                    held = self._scene_background = (view, -1), image
                    self._draw_layer_image(painter, held[1])
                    self._shown_layer = held[0]
                self._layer_shown_once = True
                return
            self._pending_layer = None
            self._scene_background = None
            image, body_screen, weapon_screen = _render_layer(
                layer_width, layer_height, layer_ratio, QRect(self.rect()), self._view_frame(),
                self.GROUND_EXTENT, self._NEAR, scene, self._paint_cache,
            )
            self._keep_screens(scene, body_screen, weapon_screen)
            self._scene_background = key, image
        self._draw_layer_image(painter, self._scene_background[1])
        self._shown_layer = self._scene_background[0]
        self._layer_shown_once = True

    def _draw_layer_image(self, painter: QPainter, image: QImage) -> None:
        if abs((image.devicePixelRatio() or 1.0) - self.devicePixelRatioF()) > 1e-6:
            painter.drawImage(self.rect(), image)
        else:
            painter.drawImage(0, 0, image)

    def _moving_in_background(self, width: int, height: int) -> bool:
        """Whether this playback frame is planned (and skinned) on the worker.

        Only while another task is running Python. Alone, a playback frame costs 7 ms here and
        shows the body and the bones of the same pose. Beside a busy loader it cost 0.6 s or
        more, every frame, and the window answered nothing in between; planned on the worker
        the window stays live, and the body trails the bones by at most one frame.
        """

        from .background import others_busy

        return (
            self._moving and not self._dragging_view and not self._wheel_zooming
            and self.background_layers
            and self._show_meshes and width * height <= 4 * 1024 * 1024
            and (self._body is not None or self._weapon is not None)
            and others_busy(excluding="viewport_layer")
        )

    def _draw_moving_layer(self, painter: QPainter, width: int, height: int, ratio: float) -> None:
        camera = self._camera
        key = ("moving", (width, height, ratio, camera.yaw, camera.pitch, camera.distance,
                          camera.fov, camera.target.x, camera.target.y, camera.target.z,
                          self._solid), self._mesh_generation)
        held = self._moving_layer
        if held is None or held[0] != key:
            self._request_layer(key, width, height, ratio, self._mesh_scene(), antialias=False)
        if held is None:
            painter.fillRect(self.rect(), _BACKGROUND)
            self._draw_ground(painter)
        elif held[1].width() == width and held[1].height() == height:
            self._draw_layer_image(painter, held[1])
        else:
            self._draw_resized(painter, held[1])
        self._frame_complete = held is not None and held[0] == key

    def _draw_resized(self, painter: QPainter, image: QImage) -> None:
        """An older layer drawn at the current size.

        The projection scales with the view's height about its centre (`_view_frame`), so a
        point drawn at `p` in the old picture belongs at `centre + (p - old centre) * k`, with
        `k` the ratio of the heights. Only the floor's far edges can be short of the frame.
        """

        ratio = image.devicePixelRatio() or 1.0
        old_width, old_height = image.width() / ratio, image.height() / ratio
        scale = self.height() / old_height if old_height else 1.0
        painter.fillRect(self.rect(), _BACKGROUND)
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.scale(scale, scale)
        painter.translate(-old_width / 2.0, -old_height / 2.0)
        painter.drawImage(0, 0, image)
        painter.restore()

    def _request_layer(self, key, width: int, height: int, ratio: float,
                       scene: _MeshScene, *, antialias: bool = True) -> None:
        """Plan the layer for `key` on a worker; `_layer_ready` paints it and shows it.

        The worker does the NumPy part only, skinning included; every Qt call stays here.
        """

        if self._pending_layer == key:
            return
        self._pending_layer = key
        if self._layer_task is None:
            from .background import LatestTask

            self._layer_task = LatestTask(self)
            self._layer_task.setObjectName("viewport_layer")
            self._layer_task.ready.connect(self._layer_ready)
        paint = (width, height, ratio, QRect(self.rect()), self._view_frame(),
                 self.GROUND_EXTENT, self._NEAR)

        def work(cancelled, _progress):
            if cancelled():
                return None
            plan = _plan_meshes(scene, cancelled) if scene.meshes else None
            if plan is None and scene.meshes:
                return None
            return key, scene, paint, antialias, plan

        self._layer_task.submit(work)

    def _layer_ready(self, result, error: str) -> None:
        if result is None:
            if error:
                # Draw on the UI thread from now on; slower, never blank.
                self.background_layers = False
                self._pending_layer = None
                self.update()
            return
        key, scene, paint, antialias, plan = result
        if key != self._pending_layer:
            return  # the scene moved on while it was planned; a newer request is queued
        self._pending_layer = None
        image = _paint_layer(*paint, plan, scene.colours, self._paint_cache, antialias)
        body_screen = plan.body_screen if plan is not None else None
        weapon_screen = plan.weapon_screen if plan is not None else []
        if key[0] == "moving":
            self._moving_layer = key, image
        else:
            self._scene_background = key, image
        self._keep_screens(scene, body_screen, weapon_screen)
        self.update()

    def _keep_screens(self, scene: Optional[_MeshScene], body_screen, weapon_screen) -> None:
        """Hit-test data for the picture now on screen, so a click picks what it shows."""

        if body_screen is not None:
            self._body_screen = body_screen
            self._body_screen_mesh = scene.body if scene is not None else None
        self._weapon_screen = weapon_screen

    def pause_rendering(self) -> None:
        """Pause deferred layer work while hidden without permanently disabling background layers."""

        self._wheel_settle_timer.stop()
        self._wheel_zooming = False
        self._settle_in_background = False
        if self._layer_task is not None:
            self._layer_task.cancel()
        self._pending_layer = None

    def stop_rendering(self) -> None:
        """Drop the layer worker; for the window's close. Later paints draw here instead."""

        self._wheel_settle_timer.stop()
        self._wheel_zooming = False
        self._settle_in_background = False
        if self._layer_task is not None:
            self._layer_task.shutdown()
            # A plan is NumPy for a fraction of a second. Waiting for it here keeps a worker
            # from still running Python while the window, or the interpreter, is torn down.
            self._layer_task.wait(2000)
            self._layer_task = None
        self.background_layers = False
        self._pending_layer = None

    def _mesh_scene(self, *, thin_override: bool = False) -> _MeshScene:
        """What the face pass needs, taken now, so it can be planned on another thread."""

        inputs = []
        colours = {_CLIP_KEY: _CLIP_FILL}
        for mesh, fill, tris, is_weapon in (
            (self._body, _BODY_SOLID if self._solid else _BODY_FILL, self._body_tris, False),
            (self._weapon, _WEAPON_FILL, self._weapon_tris, True),
        ):
            tris_src = getattr(mesh, "triangles", None) if mesh is not None else None
            if mesh is None or tris_src is None or len(tris_src) == 0:
                continue
            # Rigid meshes need the same coordinate array for lighting. Reuse it for
            # projection too, instead of walking every Vec3 in Python first. Posed
            # bodies already supply an array; unchanged rigid vertices use the cache.
            # A deferred pose goes in as it is, so whoever paints it does the skinning.
            if getattr(mesh, "deferred", False):
                world = mesh
            else:
                world = self._world_points(mesh, getattr(mesh, "points", None))
                if world is None or not len(world):
                    continue
            groups = None if is_weapon else getattr(mesh, "groups", None)
            colours[fill.rgba()] = fill
            tint_keys = None
            if groups is not None:
                tints = self._paint_cache.piece_tints(fill, groups)
                tint_keys = tuple(tint.rgba() for tint in tints)
                colours.update(zip(tint_keys, tints))
            inputs.append(_MeshInput(
                world=world,
                triangles=tris,
                triangle_count=len(mesh.triangles),
                groups=groups,
                is_weapon=is_weapon,
                fill_key=fill.rgba(),
                tint_keys=tint_keys,
            ))
        return _MeshScene(
            frame=self._view_frame(),
            meshes=tuple(inputs),
            clipping=frozenset(self._clipping),
            moving=self._moving,
            thin=self._moving or self._dragging_view or self._wheel_zooming or thin_override,
            body=self._body,
            colours=colours,
        )

    #: Half-width of the room, in metres. Fixed on purpose: a stage that resized itself per
    #: clip meant the floor squares changed size under the character and the walls jumped,
    #: which reads as the world moving rather than the character. Big enough for a ten metre
    #: run, and the camera tracks the character across it.
    GROUND_EXTENT = 9.0

    def set_ground_extent(self, extent: float) -> None:
        """Retained for callers; the room no longer resizes."""

        return

    #: How near the camera a point may be before it stops projecting. A segment crossing this
    #: plane is trimmed to it rather than discarded.
    _NEAR = 0.02

    def _project_segment(self, a: Vec3, b: Vec3):
        """Project a line, trimming it to the near plane instead of dropping it.

        `_project` returns nothing for a point behind the camera, so a naive draw discards any
        line with one endpoint behind — and a grid line runs the full width of the stage, so
        the moment the camera passes over it the whole line disappears at once. That is the
        grid "changing with the view": lines blinking out as they cross behind the eye, worst
        exactly when the camera is low or inside the grid.

        Trimming to the near plane keeps the visible part of every line on screen, so the grid
        stays the same grid from any position.
        """

        return _segment_on_screen(self._view_frame(), a, b, self._NEAR)

    def _draw_ground(self, painter: QPainter) -> None:
        """A measured grid, and nothing else.

        No fill and no walls. Both were attempts to give the floor solidity, and both had the
        same defect: what they looked like depended on where the camera was, so the ground
        appeared to move while the character stood still. A wire grid is a fixed set of lines
        in the world — it can only change by perspective, which is the one change that reads
        as the camera moving rather than the scene.
        """

        _paint_ground(painter, self._view_frame(), self.GROUND_EXTENT, self._NEAR)

    def _world_points(self, mesh, points):
        """World positions as an (N, 3) array, whatever the mesh keeps them in.

        A posed body already hands over an array. A plain `Mesh` keeps Vec3 objects, and
        rebuilding the array from three thousand of them every frame would cost more than the
        lighting it feeds — so it is cached against the vertex tuple, which only changes when
        the geometry does.
        """

        if points is not None:
            return points
        vertices = getattr(mesh, "vertices", None)
        if not vertices:
            return None
        held = self._points_cache.get(id(vertices))
        if held is not None and held[0] is vertices:
            return held[1]
        array = _np.asarray([(v.x, v.y, v.z) for v in vertices], dtype=float)
        if len(self._points_cache) > 4:
            self._points_cache.clear()
        self._points_cache[id(vertices)] = (vertices, array)
        return array

    def _draw_meshes(self, painter: QPainter, *, thin_override: bool = False) -> None:
        """Body proxy then weapon, depth-sorted back to front, drawn here and now."""

        scene = self._mesh_scene(thin_override=thin_override)
        body_screen, weapon_screen = _paint_meshes(painter, scene, self._paint_cache)
        self._keep_screens(scene, body_screen, weapon_screen)

    def _draw_bones(self, painter: QPainter) -> None:
        """Every bone segment, batched by colour into two paths.

        434 separate `drawLine` calls with a pen change between them cost ~2 ms a frame; the
        segments only ever take one of two colours, so two paths cover them.
        """

        if self._hierarchy is None:
            return
        plain = QPainterPath()
        carrying = QPainterPath()
        bones = self._hierarchy.bones
        if not bones:
            return
        # Project each bone once. Avoid repeated camera/QPointF calls for both ends of
        # every segment, especially the dense fingers and face of the player rigs.
        right, up, forward, eye, scale, cx, cy = self._view_frame()
        points = _np.asarray([bone.bind_matrix[12:15] for bone in bones])
        rel = points - (eye.x, eye.y, eye.z)
        depth = rel @ _np.asarray((forward.x, forward.y, forward.z))
        inv = scale / _np.where(depth > 0.02, depth, 1.0)
        sx = cx + (rel @ _np.asarray((right.x, right.y, right.z))) * inv
        sy = cy - (rel @ _np.asarray((up.x, up.y, up.z))) * inv
        parents = _np.asarray([bone.parent_index for bone in bones])
        children = _np.flatnonzero((parents >= 0) & (parents < len(bones)))
        starts = parents[children]
        visible = (depth[children] > 0.02) & (depth[starts] > 0.02)
        visible &= (_np.abs(sx[children] - sx[starts]) +
                    _np.abs(sy[children] - sy[starts])) >= 2.0
        for child in children[visible].tolist():
            bone = bones[child]
            parent = bone.parent_index
            target = carrying if bone.name in self._carrying_bones else plain
            target.moveTo(float(sx[parent]), float(sy[parent]))
            target.lineTo(float(sx[child]), float(sy[child]))
        painter.setBrush(Qt.NoBrush)
        for path, colour in ((plain, _BONE_COLOR), (carrying, _BONE_COLOR_CARRYING)):
            if not path.isEmpty():
                painter.setPen(QPen(colour, 1))
                painter.drawPath(path)

    def _draw_bones_unbatched(self, painter: QPainter) -> None:
        for bone in self._hierarchy:
            if bone.parent_index < 0 or bone.parent_index >= len(self._hierarchy):
                continue
            parent = self._hierarchy.bones[bone.parent_index]
            start, end = self._project(parent.world_position), self._project(bone.world_position)
            if start is None or end is None:
                continue
            carrying = bone.name in self._carrying_bones or parent.name in self._carrying_bones
            painter.setPen(QPen(_BONE_COLOR_CARRYING if carrying else _BONE_COLOR, 2 if carrying else 1))
            painter.drawLine(start, end)

    def _draw_sockets(self, painter: QPainter) -> None:
        self._screen = {}
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.0))
        painter.setFont(font)
        metrics = painter.fontMetrics()

        # Sockets cluster tightly at the hips, hands and upper back, where unmanaged labels
        # overprint into an unreadable smear. Claim a rect per label and skip any that
        # collides; the selected and hovered labels are drawn first so they always win.
        claimed: List[QRectF] = []

        def claim(anchor: QPointF, text: str) -> Optional[QPointF]:
            width = metrics.horizontalAdvance(text)
            height = metrics.height()
            rect = QRectF(anchor.x(), anchor.y() - height + 3, width, height)
            for taken in claimed:
                if rect.intersects(taken):
                    return None
            claimed.append(rect)
            return anchor

        # Selected socket paints last so its marker is never hidden behind a neighbour.
        ordered = sorted(self._sockets, key=lambda p: p.name == self._selected)
        for placed in ordered:
            used = self._usage.get(placed.name, 0) > 0
            if not used and not self._show_unused and placed.name != self._selected:
                continue
            position = self._project(placed.world_position)
            if position is None:
                continue
            self._screen[placed.name] = position

            selected = placed.name == self._selected
            hovered = placed.name == self._hovered
            color = _SOCKET_SELECTED if selected else (_SOCKET_USED if used else _SOCKET_UNUSED)
            radius = 6.0 if selected else (4.0 if used else 3.0)

            painter.setPen(QPen(color.darker(160), 1))
            painter.setBrush(color)
            painter.drawEllipse(position, radius, radius)

            if selected:
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(_SOCKET_SELECTED, 1, Qt.DashLine))
                painter.drawEllipse(position, radius + 5, radius + 5)
                if placed.bone is not None:
                    origin = self._project(placed.bone.world_position)
                    if origin is not None:
                        painter.setPen(QPen(_SOCKET_SELECTED.darker(130), 1, Qt.DotLine))
                        painter.drawLine(origin, position)

            if self._show_labels and (selected or hovered or used):
                anchor = position + QPointF(radius + 3, radius - 1)
                if selected or hovered:
                    # Always readable: reserve the space and let neighbours yield.
                    claim(anchor, placed.name)
                    placed_anchor = anchor
                else:
                    placed_anchor = claim(anchor, placed.name)
                if placed_anchor is not None:
                    painter.setPen(QPen(_TEXT if selected else color.lighter(130)))
                    painter.drawText(placed_anchor, placed.name)

    # ── combat overlays (Motion & Combat) ───────────────────────────
    #
    # Honest overlays only: the path a weapon point travels during an attack window (sampled
    # from the clip, not a hitbox: Attack events carry an id and no shape), a highlight while
    # the playhead is inside an attack window, and markers at the bones and sockets that the
    # current events place effects and attachments at. No volume is drawn: no shipped event
    # decodes to an authoritative hit shape.

    def set_combat_overlay(self, path=(), *, active: bool = False, markers=None, label: str = "", fx_events=()) -> None:
        self.__dict__["_combat_path"] = tuple(path or ())
        self.__dict__["_combat_active"] = bool(active)
        self.__dict__["_combat_markers"] = dict(markers or {})
        self.__dict__["_combat_label"] = str(label or "")
        self.__dict__["_combat_fx_events"] = tuple(fx_events or ())
        self.update()

    def combat_overlay(self) -> tuple:
        return (self.__dict__.get("_combat_path", ()), self.__dict__.get("_combat_active", False),
                dict(self.__dict__.get("_combat_markers", {})))

    def _draw_combat_overlay(self, painter: QPainter) -> None:
        path = self.__dict__.get("_combat_path", ())
        markers = self.__dict__.get("_combat_markers", {})
        fx_events = self.__dict__.get("_combat_fx_events", ())
        active = self.__dict__.get("_combat_active", False)
        if not path and not markers and not fx_events and not active:
            return
        sweep = QColor(255, 120, 60, 220 if active else 120)
        points = [p for p in (self._project(point) for point in path) if p is not None]
        if len(points) >= 2:
            painter.setPen(QPen(sweep, 3 if active else 2))
            painter.setBrush(Qt.NoBrush)
            for a, b in zip(points, points[1:]):
                painter.drawLine(a, b)
        marker = QColor(120, 220, 255)
        for name, point in markers.items():
            position = self._project(point)
            if position is None:
                continue
            painter.setPen(QPen(marker, 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(position, 4.0, 4.0)
            painter.drawText(position + QPointF(6, 4), name)
        fx_color = QColor(175, 130, 255, 225)
        for point, fx_name, progress in fx_events:
            position = self._project(point)
            if position is None:
                continue
            p = max(0.0, min(1.0, float(progress)))
            radius = 7.0 + 11.0 * p
            alpha = max(60, int(225 * (1.0 - 0.5 * p)))
            ring = QColor(fx_color)
            ring.setAlpha(alpha)
            painter.setPen(QPen(ring, 2.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(position, radius, radius)
            if fx_name:
                fm = painter.fontMetrics()
                pill_text = f"FX: {fx_name}"
                tw = fm.horizontalAdvance(pill_text) + 12
                th = fm.height() + 4
                pill = QRectF(position.x() + radius + 4, position.y() - th * 0.5, tw, th)
                painter.fillRect(pill, QColor(20, 20, 28, 200))
                painter.setPen(QPen(ring, 1.0))
                painter.drawRoundedRect(pill, 3, 3)
                painter.setPen(QPen(QColor(225, 205, 255)))
                painter.drawText(pill.adjusted(6, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, pill_text)
        if active:
            text = self.__dict__.get("_combat_label", "") or translate_active_ui_text("attack window")
            fm = painter.fontMetrics()
            max_w = max(120, self.width() - 28)
            shown = fm.elidedText(text, Qt.TextElideMode.ElideRight, max_w - 16)
            bw = min(max_w, fm.horizontalAdvance(shown) + 16)
            bh = fm.height() + 8
            badge = QRectF(max(12.0, self.width() - bw - 12.0), 12.0, bw, bh)
            painter.fillRect(badge, QColor(22, 24, 30, 220))
            painter.setPen(QPen(sweep, 1.2))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QPen(QColor(255, 175, 115)))
            painter.drawText(badge.adjusted(8, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, shown)

    def _draw_attachments(self, painter: QPainter) -> None:
        for role, point in self._attachments.items():
            position = self._project(point)
            if position is None:
                continue
            color = _ATTACH_STOWED if role == "stowed" else _ATTACH_HELD
            painter.setPen(QPen(color, 2))
            painter.setBrush(Qt.NoBrush)
            size = 7.0
            painter.drawLine(position + QPointF(-size, -size), position + QPointF(size, size))
            painter.drawLine(position + QPointF(-size, size), position + QPointF(size, -size))
            painter.drawText(position + QPointF(size + 2, -size), role)

    def _draw_pose_ghosts(self, painter: QPainter) -> None:
        if not self._show_pose_ghosts or not self._pose_ghosts:
            return
        total = max(1, len(self._pose_ghosts))
        for idx, segments in enumerate(self._pose_ghosts):
            alpha = 40 + int(45 * ((idx + 1) / total))
            painter.setPen(QPen(QColor(135, 195, 240, alpha), 1.3))
            painter.setBrush(Qt.NoBrush)
            for start_xyz, end_xyz in segments:
                a = self._project(Vec3(*start_xyz))
                b = self._project(Vec3(*end_xyz))
                if a is not None and b is not None:
                    painter.drawLine(a, b)

    def _draw_motion_paths(self, painter: QPainter) -> None:
        self._motion_handle_screen = {}
        if not self._show_motion_paths or not self._motion_paths:
            return
        joint_colors = {
            "Bip01 R Hand": QColor(245, 130, 105, 195),
            "Bip01 L Hand": QColor(105, 200, 245, 195),
            "Bip01 R Foot": QColor(150, 225, 120, 175),
            "Bip01 L Foot": QColor(120, 210, 185, 175),
            "Bip_Weapon_R": QColor(245, 205, 95, 215),
        }
        painter.setBrush(Qt.NoBrush)
        for name, points in (self._motion_paths.get("joints") or {}).items():
            projected = [p for xyz in points if (p := self._project(Vec3(*xyz))) is not None]
            if len(projected) >= 2:
                painter.setPen(QPen(joint_colors.get(name, QColor(180, 190, 210, 160)), 1.5))
                painter.drawPolyline(QPolygonF(projected))

        root_pts = self._motion_paths.get("root") or ()
        projected_root = [p for xyz in root_pts if (p := self._project(Vec3(*xyz))) is not None]
        root_color = QColor(245, 195, 75, 225)
        if len(projected_root) >= 2:
            painter.setPen(QPen(QColor(245, 195, 75, 90), 1.2, Qt.DashLine))
            painter.drawLine(projected_root[0], projected_root[-1])
            painter.setPen(QPen(root_color, 2.5))
            painter.drawPolyline(QPolygonF(projected_root))
            tip = projected_root[-1]
            prev = projected_root[-2]
            dx, dy = tip.x() - prev.x(), tip.y() - prev.y()
            length = math.hypot(dx, dy)
            if length > 2.0:
                ux, uy = dx / length, dy / length
                px, py = -uy, ux
                wing = 7.0
                painter.drawLine(tip, QPointF(tip.x() - ux * wing + px * wing * 0.55,
                                             tip.y() - uy * wing + py * wing * 0.55))
                painter.drawLine(tip, QPointF(tip.x() - ux * wing - px * wing * 0.55,
                                             tip.y() - uy * wing - py * wing * 0.55))

        handle_styles = {
            "root_end": (root_color, "Root path"),
            "reach_target": (QColor(95, 225, 245, 235), "IK target"),
        }
        for key, point in self._motion_handles.items():
            pos = self._project(point)
            if pos is None:
                continue
            self._motion_handle_screen[key] = pos
            color, caption = handle_styles.get(key, (QColor(235, 235, 235), key))
            hovered = key in (self._hovered_motion_handle, self._dragging_motion_handle)
            r = 8.0 if hovered else 6.0
            diamond = QPolygonF([
                pos + QPointF(0.0, -r),
                pos + QPointF(r, 0.0),
                pos + QPointF(0.0, r),
                pos + QPointF(-r, 0.0),
            ])
            painter.setPen(QPen(QColor(20, 22, 26), 1.4))
            painter.setBrush(color.lighter(125) if hovered else color)
            painter.drawPolygon(diamond)
            painter.setPen(QPen(color.lighter(135)))
            painter.drawText(pos + QPointF(r + 4, 4), caption)

    def _legend_strings(self) -> dict:
        localizer = active_ui_localizer()
        locale_key = (
            id(localizer),
            getattr(localizer, "language", ""),
            getattr(localizer, "_language", ""),
        )
        cached = self._legend_cache
        if cached is not None and cached[0] == locale_key:
            return cached[1]
        strings = {
            "rows": (
                (_SOCKET_USED, translate_active_ui_text("attach point in use")),
                (_SOCKET_UNUSED, translate_active_ui_text("spare attach point")),
                (_SOCKET_SELECTED, translate_active_ui_text("selected")),
                (_ATTACH_STOWED, translate_active_ui_text("where it hangs when put away")),
                (_ATTACH_HELD, translate_active_ui_text("where it is held")),
                (_WEAPON_FILL, translate_active_ui_text("weapon")),
                (_CLIP_FILL, translate_active_ui_text("inside the body")),
            ),
            "snap": translate_active_ui_text("snap"),
            "no_item_axis": translate_active_ui_text("no item axis - select a weapon"),
            "mode": translate_active_ui_text("MODE"),
            "drag_edits": translate_active_ui_text("drag edits"),
            "select_socket": translate_active_ui_text("(select a socket)"),
            "axis": translate_active_ui_text("axis"),
            "hint_edit": translate_active_ui_text(
                "Alt+drag or right-drag: turn view   middle-drag: pan   wheel: zoom   "
            ),
            "hint_orbit": translate_active_ui_text("drag: orbit   middle-drag: pan   wheel: zoom   "),
        }
        self._legend_cache = (locale_key, strings)
        return strings

    def _draw_legend(self, painter: QPainter) -> None:
        strings = self._legend_strings()
        rows = strings["rows"]
        painter.setPen(QPen(_TEXT))
        y = 18
        for color, label in rows:
            painter.setBrush(color)
            painter.setPen(QPen(color.darker(150), 1))
            painter.drawEllipse(QPointF(14, y - 4), 4, 4)
            painter.setPen(QPen(_TEXT))
            painter.drawText(QPointF(26, y), label)
            y += 15
        metrics = painter.fontMetrics()
        bottom_y = self.height() - max(14, metrics.descent() + 8)
        if self._edit_mode != "off":
            snap = (
                f"{strings['snap']} {self._snap:.3f}"
                if self._edit_mode == "move"
                else f"{strings['snap']} {self._angle_snap:.0f}°"
            )
            if self._edit_mode == "tilt" and self._blade_axis is None:
                snap += f"   [{strings['no_item_axis']}]"
            painter.setPen(QPen(_SOCKET_SELECTED))
            painter.drawText(
                QPointF(14, bottom_y - (metrics.lineSpacing() + 4)),
                f"{self._edit_mode.upper()} {strings['mode']} — "
                f"{strings['drag_edits']} "
                f"{self._selected or strings['select_socket']}   {snap}"
                + (f"   [{self._grabbed_axis or self._hovered_axis} "
                   f"{strings['axis']}]"
                   if (self._grabbed_axis or self._hovered_axis) else ""),
            )
        painter.setPen(QPen(_TEXT))
        painter.drawText(
            QPointF(14, bottom_y),
            (strings["hint_edit"] if self._edit_mode != "off" else strings["hint_orbit"])
            + f"yaw {self._camera.yaw:.0f}  pitch {self._camera.pitch:.0f}",
        )

    # ── interaction ─────────────────────────────────────────────────

    def _socket_at(self, position: QPoint) -> str:
        best, best_distance = "", 12.0
        for name, point in self._screen.items():
            distance = math.dist((position.x(), position.y()), (point.x(), point.y()))
            if distance < best_distance:
                best, best_distance = name, distance
        return best

    def pick_surface(self, position: QPoint) -> Optional[Vec3]:
        """The body vertex nearest the click, in world space.

        Snapping to a vertex rather than solving a ray/triangle intersection keeps the
        result on geometry that exists, which is what a socket wants to hang off. It also
        costs nothing: the projection was already computed to draw the frame.
        """

        if self._body is None or self._body_screen is None:
            return None
        sx, sy, depths = self._body_screen
        # The body the projection was made from, which is the one on screen: a new body can
        # be waiting for its layer to finish drawing.
        body = getattr(self, "_body_screen_mesh", None) or self._body
        points = getattr(body, "points", None)
        # A posed body builds its Vec3 tuple on first access; only a plain mesh needs it.
        vertices = body.vertices if points is None else ()
        count = len(points) if points is not None else len(vertices)
        if count == 0 or len(sx) < count:
            return None
        px, py = float(position.x()), float(position.y())
        best = None
        best_d2 = 26.0 ** 2  # a generous grab radius in pixels
        for index in range(count):
            if depths[index] <= 0.02:
                continue
            dx = sx[index] - px
            dy = sy[index] - py
            d2 = dx * dx + dy * dy
            if d2 < best_d2:
                best_d2 = d2
                best = index
        if best is None:
            return None
        if points is not None:
            x, y, z = points[best]
            return Vec3(float(x), float(y), float(z))
        return vertices[best]

    @staticmethod
    def _turns_view(event) -> bool:
        """Alt held: the drag turns the view whatever the mode, so the item can be judged
        from another side without leaving Move, Rotate or Tilt."""

        return bool(event.modifiers() & Qt.AltModifier)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        if (self._edit_mode == "pick" and event.button() == Qt.LeftButton
                and not self._turns_view(event)):
            point = self.pick_surface(event.position().toPoint())
            if point is not None:
                self.surface_picked.emit(point.x, point.y, point.z)
                event.accept()
                return
        return self._mouse_press_default(event)

    def _motion_handle_at(self, position: QPoint) -> str:
        if not self._bone_picking or not self._motion_handle_screen:
            return ""
        best, best_d = "", 14.0
        for key, pt in self._motion_handle_screen.items():
            d = math.dist((position.x(), position.y()), (pt.x(), pt.y()))
            if d < best_d:
                best, best_d = key, d
        return best

    def _drag_root_handle(self, position: QPoint) -> None:
        origin, direction = self._ray_through(position)
        if abs(direction.y) < 1e-4:
            return
        t = (0.02 - origin.y) / direction.y
        if t <= 0.05 or t > 120.0:
            return
        x = max(-25.0, min(25.0, origin.x + direction.x * t))
        z = max(-25.0, min(25.0, origin.z + direction.z * t))
        self._motion_handles["root_end"] = Vec3(x, 0.02, z)
        self.root_handle_dragged.emit(x, z)

    def _drag_reach_handle(self, dx: float, dy: float) -> None:
        right, up, _forward = self._camera.basis()
        scale = self._camera.distance * 0.0016
        mx = (right.x * dx - up.x * dy) * scale
        my = (right.y * dx - up.y * dy) * scale
        mz = (right.z * dx - up.z * dy) * scale
        cur = self._motion_handles.get("reach_target")
        if cur is not None:
            self._motion_handles["reach_target"] = Vec3(cur.x + mx, cur.y + my, cur.z + mz)
        self.reach_handle_dragged.emit(mx, my, mz)

    def _mouse_press_default(self, event) -> None:
        self._dragging_view = False
        self._last_mouse = event.position().toPoint()
        self._drag_button = event.button()
        self._drag_residual = Vec3()
        self._dragging_socket = ""
        self._dragging_bone = ""
        self._bone_dragged = False
        self._dragging_motion_handle = ""
        self._pending_bone = None
        if event.button() != Qt.LeftButton or self._turns_view(event):
            return

        if self._edit_mode == "rotate" and self._selected:
            # A ring under the cursor constrains the twist to that axis; anywhere else
            # falls back to free trackball, so the gizmo never blocks a coarse adjustment.
            self._grabbed_axis = self._ring_at(self._last_mouse)
            self._angle_residual = 0.0
            self._trackball_residual = [0.0, 0.0]
            self._grab_angle = None

        # Marker picking belongs to the *selection* modes only. In an edit mode it stole the
        # gesture: every child socket projects to the same attachment point, so there are always
        # other markers under the gizmo centre, and a twist meant for `Basic_ChildSocket` landed
        # on `Gimmick_Sub_Socket_01` instead. It applied cleanly to a socket that positions
        # nothing, so the weapon did not move and the mode looked dead.
        picked = ""
        self._pending_bone = None
        if self._edit_mode == "off" and self._bone_picking:
            gizmo_mode = getattr(self, "_bone_gizmo_mode", "off")
            if self._picked_bone and gizmo_mode == "rotate":
                ring = self._ring_at(self._last_mouse)
                if ring:
                    self._grabbed_axis = ring
                    self._dragging_bone = self._picked_bone
                    self._angle_residual = 0.0
                    self._trackball_residual = [0.0, 0.0]
                    self._grab_angle = None
                    return
            handle = self._motion_handle_at(self._last_mouse)
            if handle:
                self._dragging_motion_handle = handle
                return
            # The animation editor poses bones, not sockets: a click near a joint picks it, on
            # release and only if the pointer stayed put, so dragging from the body still just
            # turns the view instead of re-picking whatever joint the drag started on.
            bone = self._bone_at(self._last_mouse)
            if bone:
                self._pending_bone = (bone, QPoint(self._last_mouse))
                if self._picked_bone and gizmo_mode in ("rotate", "move"):
                    self._dragging_bone = self._picked_bone
                    self._angle_residual = 0.0
                    self._trackball_residual = [0.0, 0.0]
                    self._grab_angle = None
                return
            if self._picked_bone and gizmo_mode in ("rotate", "move"):
                self._dragging_bone = self._picked_bone
                self._angle_residual = 0.0
                self._trackball_residual = [0.0, 0.0]
                self._grab_angle = None
                return
        if self._edit_mode in ("off", "route"):
            picked = self._socket_at(self._last_mouse)
            if picked:
                self.socket_clicked.emit(picked)

        if (
            not picked
            and not self._grabbed_axis
            and self._edit_mode != "route"
            and self._weapon_at(self._last_mouse)
        ):
            # Clicking the item is the fastest way to reach what positions it, and it works in
            # the edit modes too — the handler re-selects synchronously, so the drag started
            # below already targets the newly selected socket. Not in route mode, where a click
            # has to mean "use this socket" and nothing else.
            self.weapon_clicked.emit()

        if self._edit_mode in ("move", "rotate", "tilt") and self._selected:
            # Grabbing anywhere drags the selected socket: at these marker sizes, requiring a
            # pixel-perfect hit on the dot makes the gizmo unusable.
            self._dragging_socket = self._selected

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        current = event.position().toPoint()
        if self._last_mouse is None or self._drag_button == Qt.NoButton:
            hovered = self._socket_at(current)
            bone_rot_active = (
                self._edit_mode == "off"
                and self._bone_picking
                and bool(self._picked_bone)
                and getattr(self, "_bone_gizmo_mode", "off") == "rotate"
            )
            ring = self._ring_at(current) if (self._edit_mode == "rotate" or bone_rot_active) else ""
            motion_hover = self._motion_handle_at(current)
            if (hovered != self._hovered or ring != self._hovered_axis
                    or motion_hover != self._hovered_motion_handle):
                self._hovered = hovered
                self._hovered_axis = ring
                self._hovered_motion_handle = motion_hover
                default_cursor = (
                    Qt.SizeAllCursor if (self._bone_picking and getattr(self, "_bone_gizmo_mode", "off") == "move")
                    else Qt.CrossCursor if (self._edit_mode == "rotate" or bone_rot_active)
                    else Qt.ArrowCursor
                )
                self.setCursor(Qt.OpenHandCursor if (ring or motion_hover) else default_cursor)
                self.update()
            self._last_mouse = current
            return

        dx = current.x() - self._last_mouse.x()
        dy = current.y() - self._last_mouse.y()
        turning = self._drag_button == Qt.RightButton or (
            self._drag_button == Qt.LeftButton and self._turns_view(event))
        if self._drag_button == Qt.LeftButton and self._dragging_motion_handle and not turning:
            if self._dragging_motion_handle == "root_end":
                self._drag_root_handle(current)
            elif self._dragging_motion_handle == "reach_target":
                self._drag_reach_handle(dx, dy)
            self._last_mouse = current
            self.update()
            return
        if turning and (self._dragging_socket or self._dragging_bone):
            # Alt pressed during an edit drag: turn the view, and re-anchor what the edit
            # measures from so letting go of Alt carries on from here rather than jumping.
            self._grab_angle = None
            self._drag_residual = Vec3()
            self._angle_residual = 0.0
            self._trackball_residual = [0.0, 0.0]
        if self._drag_button == Qt.LeftButton and self._dragging_bone and not turning:
            if self._pending_bone is not None:
                if (current - self._pending_bone[1]).manhattanLength() <= 4:
                    self._last_mouse = current
                    return
                self._pending_bone = None
            self._bone_dragged = True
            if getattr(self, "_bone_gizmo_mode", "off") == "rotate" and self._grabbed_axis:
                self._rotate_about_axis(self._last_mouse, current)
            elif getattr(self, "_bone_gizmo_mode", "off") == "rotate":
                self._emit_trackball_twist(self._dragging_bone, dx, dy, self.bone_rotated)
            else:
                self._emit_plane_drag(self._dragging_bone, dx, dy, self.bone_moved)
        elif self._drag_button == Qt.LeftButton and self._dragging_socket and not turning:
            if self._edit_mode == "tilt":
                self._tilt_socket(dx, dy)
            elif self._edit_mode == "rotate" and self._grabbed_axis:
                self._rotate_about_axis(self._last_mouse, current)
            elif self._edit_mode == "rotate":
                self._emit_trackball_twist(self._dragging_socket, dx, dy, self.socket_rotated)
            else:
                self._emit_plane_drag(self._dragging_socket, dx, dy, self.socket_dragged)
        elif self._drag_button == Qt.LeftButton or turning:
            if dx or dy:
                self._dragging_view = True
            # Turning left-right used to move the camera with the pointer, so the character
            # turned against it, while up-down followed it: the mixed reading that felt
            # inverted. Both axes now agree, either way round (`set_orbit_follows_pointer`).
            sign = 1.0 if self._orbit_follows_pointer else -1.0
            self._camera.yaw += sign * dx * 0.4
            self._camera.pitch -= sign * dy * 0.4
        elif self._drag_button == Qt.MiddleButton:
            if dx or dy:
                self._dragging_view = True
            right, up, _forward = self._camera.basis()
            scale = self._camera.distance * 0.0022
            self._camera.target = Vec3(
                self._camera.target.x - (right.x * dx - up.x * dy) * scale,
                self._camera.target.y - (right.y * dx - up.y * dy) * scale,
                self._camera.target.z - (right.z * dx - up.z * dy) * scale,
            )
        self._camera.clamp()
        self._last_mouse = current
        self.update()

    def _emit_plane_drag(self, target: str, dx: float, dy: float, signal) -> None:
        """Turn screen movement into a snapped world-space delta along the camera plane.

        Sub-step movement accumulates in a residual rather than being discarded, so a slow
        drag still advances one step at a time instead of feeling dead.
        """

        right, up, _forward = self._camera.basis()
        scale = self._camera.distance * 0.0016
        move = Vec3(
            self._drag_residual.x + (right.x * dx - up.x * dy) * scale,
            self._drag_residual.y + (right.y * dx - up.y * dy) * scale,
            self._drag_residual.z + (right.z * dx - up.z * dy) * scale,
        )
        if self._snap <= 0.0:
            self._drag_residual = Vec3()
            signal.emit(target, move.x, move.y, move.z)
            return

        steps = [round(value / self._snap) * self._snap for value in (move.x, move.y, move.z)]
        self._drag_residual = Vec3(move.x - steps[0], move.y - steps[1], move.z - steps[2])
        if any(abs(value) > 1e-9 for value in steps):
            signal.emit(target, steps[0], steps[1], steps[2])

    def _emit_trackball_twist(self, target: str, dx: float, dy: float, signal) -> None:
        """Trackball twist: horizontal drag spins about camera up, vertical about camera right."""

        right, up, _forward = self._camera.basis()
        turns = ((up, -dx * 0.5), (right, -dy * 0.5))
        step = self._angle_snap
        for index, (axis, degrees) in enumerate(turns):
            degrees += self._trackball_residual[index]
            if step > 0.0:
                snapped = round(degrees / step) * step
                self._trackball_residual[index] = degrees - snapped
                degrees = snapped
            else:
                self._trackball_residual[index] = 0.0
            if abs(degrees) < 1e-9:
                continue
            signal.emit(target, axis.x, axis.y, axis.z, degrees)

    def _drag_socket(self, dx: float, dy: float) -> None:
        self._emit_plane_drag(self._dragging_socket, dx, dy, self.socket_dragged)

    def _rotate_socket(self, dx: float, dy: float) -> None:
        self._emit_trackball_twist(self._dragging_socket, dx, dy, self.socket_rotated)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        pending, self._pending_bone = self._pending_bone, None
        if pending is not None and (event.position().toPoint() - pending[1]).manhattanLength() <= 4:
            self.set_picked_bone(pending[0])
            self.bone_clicked.emit(pending[0])
        # Full detail comes back asynchronously as soon as a view drag ends.
        was_dragging_view = self._dragging_view
        self._dragging_view = False
        if was_dragging_view:
            self._settle_in_background = True
        self.update()
        edited = bool(self._dragging_socket or self._dragging_motion_handle or self._bone_dragged)
        self._drag_button = Qt.NoButton
        self._dragging_socket = ""
        self._dragging_bone = ""
        self._bone_dragged = False
        self._dragging_motion_handle = ""
        self._drag_residual = Vec3()
        self._grabbed_axis = ""
        self._angle_residual = 0.0
        self._trackball_residual = [0.0, 0.0]
        self._grab_angle = None
        if edited:
            self.drag_finished.emit()

    def set_orbit_follows_pointer(self, follows: bool) -> None:
        """Which way a drag in the view turns it: the character with the pointer, or the camera."""

        self._orbit_follows_pointer = bool(follows)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        self._wheel_zooming = True
        self._wheel_settle_timer.start()
        self._camera.distance *= 0.88 if event.angleDelta().y() > 0 else 1.14
        self._camera.clamp()
        self.update()
