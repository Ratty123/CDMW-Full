"""Pure closest-surface skin-weight transfer rules."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Sequence

from .skeleton import MAX_SKIN_INFLUENCES


@dataclass(frozen=True, slots=True)
class WeightTransferSample:
    bone_indices: tuple[int, ...]
    bone_weights: tuple[float, ...]
    distance: float
    source_face: tuple[int, int, int] | None


def sample_weight_row(
    target: Sequence[float],
    source_vertices: Sequence[object],
    source_faces: Sequence[object],
    source_bone_indices: Sequence[object],
    source_bone_weights: Sequence[object],
) -> WeightTransferSample:
    point = _point3(target)
    if point is None:
        raise ValueError("Target skin-weight position is not finite.")
    best: tuple[float, tuple[float, float, float], tuple[int, int, int]] | None = None
    for raw_face in source_faces:
        face = _face3(raw_face, len(source_vertices))
        if face is None:
            continue
        vertices = tuple(_point3(source_vertices[index]) for index in face)
        if any(vertex is None for vertex in vertices):
            continue
        barycentric, distance_squared = _closest_triangle_barycentric(point, vertices[0], vertices[1], vertices[2])  # type: ignore[arg-type]
        if best is None or distance_squared < best[0]:
            best = distance_squared, barycentric, face
    if best is None:
        return _nearest_vertex_sample(point, source_vertices, source_bone_indices, source_bone_weights)
    return _blended_sample(best, source_bone_indices, source_bone_weights)


def _blended_sample(best, source_bone_indices, source_bone_weights) -> WeightTransferSample:
    distance_squared, barycentric, face = best
    blended: dict[int, float] = {}
    for source_index, blend in zip(face, barycentric):
        if blend <= 1e-12:
            continue
        pairs = _weight_pairs(source_bone_indices, source_bone_weights, source_index)
        if not pairs:
            raise ValueError(f"Source skin-weight row {source_index} is empty or invalid.")
        for bone_index, weight in pairs:
            blended[bone_index] = blended.get(bone_index, 0.0) + blend * weight
    indices, weights = _pack_pairs(blended.items())
    if not indices:
        raise ValueError("Interpolated source skin weights are empty or invalid.")
    return WeightTransferSample(indices, weights, math.sqrt(max(0.0, distance_squared)), face)


def nearest_surface_samples(
    targets: Sequence[Sequence[float]],
    source_vertices: Sequence[object],
    source_faces: Sequence[object],
    source_bone_indices: Sequence[object],
    source_bone_weights: Sequence[object],
    *,
    candidates: int = 16,
    chunk: int = 64,
) -> list[WeightTransferSample]:
    """``sample_weight_row`` for many targets, with the same answers, without testing every face.

    Each target tests its ``candidates`` faces nearest by centroid, then every other face whose
    bound (centroid distance minus the face's radius) is within the best distance found: a
    face outside that bound cannot be closer, so the closest face, and the first one on a tie,
    is the brute-force answer. A body-sized donor against a whole garment stays seconds.
    """
    import numpy as np

    points = [_point3(value) for value in source_vertices]
    faces = []
    for raw_face in source_faces:
        face = _face3(raw_face, len(source_vertices))
        if face is not None and all(points[index] is not None for index in face):
            faces.append(face)
    # Vertices split along a UV seam or a hard edge share one position, and one answer.
    unique: dict[tuple[float, float, float], int] = {}
    rows = []
    for target in targets:
        point = _point3(target)
        if point is None:
            raise ValueError("Target skin-weight position is not finite.")
        rows.append(unique.setdefault(point, len(unique)))
    if not faces:
        found = [_nearest_vertex_sample(point, source_vertices, source_bone_indices, source_bone_weights)
                 for point in unique]
        return [found[row] for row in rows]
    corners = np.asarray([[points[index] for index in face] for face in faces], dtype=np.float64)
    centroids = corners.mean(axis=1)
    radii = np.sqrt(((corners - centroids[:, None, :]) ** 2).sum(axis=2)).max(axis=1)
    # About 4M distances per block (32 MB a matrix), whatever the donor's size.
    step = max(1, min(int(chunk), 4_000_000 // len(faces)))
    positions = np.asarray(list(unique), dtype=np.float64).reshape(-1, 3)
    found: list = [None] * len(positions)
    order = _spatial_order(positions)
    for start in range(0, len(order), step):
        members = order[start:start + step]
        block = positions[members]
        # Neighbours share a block. Its reach is at most the nearest centroid plus the block's own
        # size, so a face beyond that from the block's centre is no member's closest.
        centre = block.mean(axis=0)
        spread = np.sqrt(((block - centre) ** 2).sum(axis=1).max())
        apart = np.sqrt(((centroids - centre) ** 2).sum(axis=1))
        near = np.nonzero(apart - radii <= (apart.min() + 2.0 * spread) * (1.0 + 1e-9) + 1e-12)[0]
        distances = np.sqrt(sum((block[:, axis, None] - centroids[near, axis]) ** 2 for axis in range(3)))
        count = min(max(1, int(candidates)), len(near))
        tested = np.zeros(distances.shape, dtype=bool)
        np.put_along_axis(tested, np.argpartition(distances, count - 1, axis=1)[:, :count], True, axis=1)
        _face, _factors, best = _closest_faces(block, corners[near], tested)
        # The tiny margin keeps a face tied at the bound in the set, as brute force would test it.
        reach = np.sqrt(best) * (1.0 + 1e-9) + 1e-12
        tested |= distances - radii[near][None, :] <= reach[:, None]
        nearest, barycentric, best = _closest_faces(block, corners[near], tested)
        for member, index, factors, distance in zip(
                members.tolist(), near[nearest].tolist(), barycentric.tolist(), best.tolist(), strict=True):
            found[member] = _blended_sample(
                (distance, tuple(factors), faces[index]), source_bone_indices, source_bone_weights)
    return [found[row] for row in rows]


def nearest_point_indices(targets: Sequence[object], points: Sequence[object], *, chunk: int = 64) -> list[int]:
    """The point nearest each target, the first one on a tie, without measuring every pair."""
    import numpy as np

    targets = np.asarray(targets, dtype=np.float64).reshape(-1, 3)
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    result = np.zeros(len(targets), dtype=np.int64)
    order = _spatial_order(targets)
    for start in range(0, len(order), chunk):
        members = order[start:start + chunk]
        block = targets[members]
        centre = block.mean(axis=0)
        spread = np.sqrt(((block - centre) ** 2).sum(axis=1).max())
        apart = np.sqrt(((points - centre) ** 2).sum(axis=1))
        near = np.nonzero(apart <= (apart.min() + 2.0 * spread) * (1.0 + 1e-9) + 1e-12)[0]
        if not len(near):  # a coordinate that is not finite bounds nothing
            near = np.arange(len(points))
        x, y, z = (points[near, axis] - block[:, axis, None] for axis in range(3))
        result[members] = near[np.argmin(x * x + y * y + z * z, axis=1)]
    return result.tolist()


def _spatial_order(positions):
    """The positions' order along a Z curve, so that a run of them lies close together."""
    import numpy as np

    low = positions.min(axis=0, initial=math.inf)
    span = max(float((positions - low).max(initial=0.0)), 1e-300)
    with np.errstate(invalid="ignore"):
        cells = ((positions - low) / span * 1023.0).astype(np.int64)
    code = np.zeros(len(positions), dtype=np.int64)
    for bit in range(10):
        for axis in range(3):
            code |= ((cells[:, axis] >> bit) & 1) << (3 * bit + axis)
    return np.argsort(code, kind="stable")


def _closest_faces(points, corners, tested):
    """The closest tested face of each point, the first one on a tie: ``(faces, barycentrics, squared distances)``."""
    import numpy as np

    rows, faces = np.nonzero(tested)  # by point, then by face; every point tests at least one
    barycentric = np.empty((len(rows), 3))
    squared = np.empty(len(rows))
    for start in range(0, len(rows), 65_536):  # bounds the working memory
        part = slice(start, start + 65_536)
        a, b, c = np.moveaxis(corners[faces[part]], 1, 0)
        barycentric[part], squared[part] = _closest_triangle_barycentrics(points[rows[part]], a, b, c)
    first = np.nonzero(np.r_[True, rows[1:] != rows[:-1]])[0]
    best = np.minimum.reduceat(squared, first)
    ties = np.nonzero(squared == best[rows])[0]
    winners = ties[np.unique(rows[ties], return_index=True)[1]]
    return faces[winners], barycentric[winners], best


def spatial_transfer_distance_limit(source_vertices: Sequence[object]) -> float:
    points = tuple(point for value in source_vertices if (point := _point3(value)) is not None)
    if not points:
        return 0.0
    minimum = tuple(min(point[axis] for point in points) for axis in range(3))
    maximum = tuple(max(point[axis] for point in points) for axis in range(3))
    diagonal = math.sqrt(sum((maximum[axis] - minimum[axis]) ** 2 for axis in range(3)))
    return max(1e-8, diagonal * 0.05)


def percentile_95(values: Sequence[float]) -> float:
    finite = sorted(float(value) for value in values if math.isfinite(float(value)) and float(value) >= 0.0)
    if not finite:
        return 0.0
    return finite[max(0, math.ceil(len(finite) * 0.95) - 1)]


def _nearest_vertex_sample(
    target: tuple[float, float, float],
    source_vertices: Sequence[object],
    source_bone_indices: Sequence[object],
    source_bone_weights: Sequence[object],
) -> WeightTransferSample:
    candidates = (
        (sum((target[axis] - point[axis]) ** 2 for axis in range(3)), index)
        for index, value in enumerate(source_vertices)
        if (point := _point3(value)) is not None
    )
    try:
        distance_squared, source_index = min(candidates)
    except ValueError as exc:
        raise ValueError("Source mesh has no finite vertices for skin-weight transfer.") from exc
    indices, weights = _pack_pairs(_weight_pairs(source_bone_indices, source_bone_weights, source_index))
    if not indices:
        raise ValueError(f"Source skin-weight row {source_index} is empty or invalid.")
    return WeightTransferSample(indices, weights, math.sqrt(max(0.0, distance_squared)), None)


def _weight_pairs(indices: Sequence[object], weights: Sequence[object], row: int) -> tuple[tuple[int, float], ...]:
    raw_indices = tuple(indices[row]) if 0 <= row < len(indices) else ()  # type: ignore[arg-type]
    raw_weights = tuple(weights[row]) if 0 <= row < len(weights) else ()  # type: ignore[arg-type]
    merged: dict[int, float] = {}
    for raw_index, raw_weight in zip(raw_indices, raw_weights):
        try:
            index = int(raw_index)
            weight = float(raw_weight)
        except (TypeError, ValueError, OverflowError):
            continue
        if index >= 0 and math.isfinite(weight) and weight > 0.0:
            merged[index] = merged.get(index, 0.0) + weight
    total = sum(merged.values())
    if total <= 0.0:
        return ()
    return tuple((index, weight / total) for index, weight in merged.items())


def _pack_pairs(pairs: Iterable[tuple[int, float]]) -> tuple[tuple[int, ...], tuple[float, ...]]:
    strongest = sorted(
        ((int(index), float(weight)) for index, weight in pairs if int(index) >= 0 and float(weight) > 0.0),
        key=lambda item: item[1],
        reverse=True,
    )[:MAX_SKIN_INFLUENCES]
    total = sum(weight for _index, weight in strongest)
    if total <= 0.0:
        return (), ()
    normalized = sorted((index, weight / total) for index, weight in strongest)
    return tuple(index for index, _weight in normalized), tuple(weight for _index, weight in normalized)


def _point3(value: object) -> tuple[float, float, float] | None:
    try:
        point = tuple(float(component) for component in value[:3])  # type: ignore[index]
    except (TypeError, ValueError, OverflowError):
        return None
    return point if len(point) == 3 and all(math.isfinite(component) for component in point) else None


def _face3(value: object, vertex_count: int) -> tuple[int, int, int] | None:
    try:
        face = tuple(int(index) for index in value[:3])  # type: ignore[index]
    except (TypeError, ValueError, OverflowError):
        return None
    return face if len(face) == 3 and len(set(face)) == 3 and all(0 <= index < vertex_count for index in face) else None


def _closest_triangle_barycentric(
    point: tuple[float, float, float],
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    c: tuple[float, float, float],
) -> tuple[tuple[float, float, float], float]:
    ab, ac, ap = _sub(b, a), _sub(c, a), _sub(point, a)
    d1, d2 = _dot(ab, ap), _dot(ac, ap)
    if d1 <= 0.0 and d2 <= 0.0:
        return (1.0, 0.0, 0.0), _length_squared(ap)
    bp = _sub(point, b)
    d3, d4 = _dot(ab, bp), _dot(ac, bp)
    if d3 >= 0.0 and d4 <= d3:
        return (0.0, 1.0, 0.0), _length_squared(bp)
    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0 and d1 != d3:  # equal when a and b are one point
        v = d1 / (d1 - d3)
        closest = _add(a, _scale(ab, v))
        return (1.0 - v, v, 0.0), _length_squared(_sub(point, closest))
    cp = _sub(point, c)
    d5, d6 = _dot(ab, cp), _dot(ac, cp)
    if d6 >= 0.0 and d5 <= d6:
        return (0.0, 0.0, 1.0), _length_squared(cp)
    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / (d2 - d6)
        closest = _add(a, _scale(ac, w))
        return (1.0 - w, 0.0, w), _length_squared(_sub(point, closest))
    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        edge = _sub(c, b)
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        closest = _add(b, _scale(edge, w))
        return (0.0, 1.0 - w, w), _length_squared(_sub(point, closest))
    denominator = va + vb + vc
    if abs(denominator) <= 1e-20:
        return (1.0, 0.0, 0.0), _length_squared(ap)
    v, w = vb / denominator, vc / denominator
    closest = _add(a, _add(_scale(ab, v), _scale(ac, w)))
    return (1.0 - v - w, v, w), _length_squared(_sub(point, closest))


def _closest_triangle_barycentrics(point, a, b, c):
    """``_closest_triangle_barycentric`` for arrays of points and triangles.

    Every operation and region test is the scalar one, in its order, so the results
    are the same to the last bit.
    """
    import numpy as np

    def dot(left, right):
        return left[:, 0] * right[:, 0] + left[:, 1] * right[:, 1] + left[:, 2] * right[:, 2]

    ab, ac, edge = b - a, c - a, c - b
    ap, bp, cp = point - a, point - b, point - c
    d1, d2, d3, d4, d5, d6 = dot(ab, ap), dot(ac, ap), dot(ab, bp), dot(ac, bp), dot(ab, cp), dot(ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    denominator = va + vb + vc
    zero, one = np.zeros(len(a)), np.ones(len(a))
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):  # only the chosen region's values are kept
        on_ab, on_ac = d1 / (d1 - d3), d2 / (d2 - d6)
        on_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        v, w = vb / denominator, vc / denominator
        regions = (
            ((d1 <= 0.0) & (d2 <= 0.0), (one, zero, zero), ap),
            ((d3 >= 0.0) & (d4 <= d3), (zero, one, zero), bp),
            ((vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0) & (d1 != d3), (1.0 - on_ab, on_ab, zero),
             point - (a + ab * on_ab[:, None])),
            ((d6 >= 0.0) & (d5 <= d6), (zero, zero, one), cp),
            ((vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0), (1.0 - on_ac, zero, on_ac),
             point - (a + ac * on_ac[:, None])),
            ((va <= 0.0) & (d4 - d3 >= 0.0) & (d5 - d6 >= 0.0), (zero, 1.0 - on_bc, on_bc),
             point - (b + edge * on_bc[:, None])),
            (np.abs(denominator) <= 1e-20, (one, zero, zero), ap),
            (np.ones(len(a), dtype=bool), (1.0 - v - w, v, w),
             point - (a + (ab * v[:, None] + ac * w[:, None]))),
        )
        barycentric, squared = np.empty((len(a), 3)), np.empty(len(a))
        open_rows = np.ones(len(a), dtype=bool)
        for inside, factors, offset in regions:
            chosen = open_rows & inside
            open_rows &= ~inside
            for axis, factor in enumerate(factors):
                barycentric[chosen, axis] = factor[chosen]
            squared[chosen] = dot(offset[chosen], offset[chosen])
    return barycentric, squared


def _sub(left: tuple[float, float, float], right: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(left[index] - right[index] for index in range(3))  # type: ignore[return-value]


def _add(left: tuple[float, float, float], right: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(left[index] + right[index] for index in range(3))  # type: ignore[return-value]


def _scale(value: tuple[float, float, float], factor: float) -> tuple[float, float, float]:
    return tuple(component * factor for component in value)  # type: ignore[return-value]


def _dot(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    # Written out: ``sum`` of floats is compensated from Python 3.12 on, and the array version is not.
    return left[0] * right[0] + left[1] * right[1] + left[2] * right[2]


def _length_squared(value: tuple[float, float, float]) -> float:
    return _dot(value, value)


__all__ = ["WeightTransferSample", "nearest_point_indices", "nearest_surface_samples", "percentile_95", "sample_weight_row",
           "spatial_transfer_distance_limit"]
