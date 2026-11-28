"""Pure skin-weight rules for the Mesh Editor Rig page, without Qt or a session.

Rows are in PAC palette-slot space: ``indices`` are palette slots and ``weights`` their
weights. Each vertex's capacity is passed in: six influences for an ordinary record,
four for a cloth-bound one. Every row a function here returns holds one to
``capacity`` unique slots with positive weights that sum to exactly one, which is what
the exact PAC writer and the replacement writer accept. Nothing here adds a slot that is
not already in the palette the caller hands over.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence

ORDINARY_SLOT_CAPACITY = 6
CLOTH_SLOT_CAPACITY = 4
#: The Rig summary's own tolerance for a row that does not sum to one.
UNNORMALIZED_TOLERANCE = 0.02
#: Weights at or below this are treated as absent.
EPSILON = 1.0e-9

ZERO_WEIGHT = "zero_weight"
UNNORMALIZED = "unnormalized"
OVER_CAP = "over_cap"
CLOTH_4SLOT = "cloth_4slot"
DIAGNOSTIC_KINDS = (ZERO_WEIGHT, UNNORMALIZED, OVER_CAP, CLOTH_4SLOT)

WeightRow = tuple[tuple[int, ...], tuple[float, ...]]


class RigWeightError(ValueError):
    """A weight operation that cannot be represented within the row contract."""


def row_pairs(indices: Iterable[object], weights: Iterable[object]) -> dict[int, float]:
    """Positive, finite influences of a row, duplicate slots merged."""
    pairs: dict[int, float] = {}
    for raw_slot, raw_weight in zip(tuple(indices or ()), tuple(weights or ())):
        try:
            slot = int(raw_slot)
            weight = float(raw_weight)
        except (TypeError, ValueError, OverflowError):
            continue
        if slot < 0 or not math.isfinite(weight) or weight <= EPSILON:
            continue
        pairs[slot] = pairs.get(slot, 0.0) + weight
    return pairs


def classify_row(indices: Sequence[object], weights: Sequence[object], capacity: int) -> frozenset[str]:
    """The diagnostic kinds a vertex row belongs to."""
    pairs = row_pairs(indices, weights)
    kinds: set[str] = set()
    if not pairs:
        kinds.add(ZERO_WEIGHT)
    elif not math.isclose(sum(pairs.values()), 1.0, rel_tol=UNNORMALIZED_TOLERANCE, abs_tol=UNNORMALIZED_TOLERANCE):
        kinds.add(UNNORMALIZED)
    if len(pairs) > int(capacity):
        kinds.add(OVER_CAP)
    if int(capacity) == CLOTH_SLOT_CAPACITY:
        kinds.add(CLOTH_4SLOT)
    return frozenset(kinds)


def classify_rows(
    index_rows: Sequence[Sequence[object]],
    weight_rows: Sequence[Sequence[object]],
    capacities: Sequence[int] | Callable[[int], int],
) -> dict[str, tuple[int, ...]]:
    """Vertex indices per diagnostic kind for one part."""
    capacity_of = capacities if callable(capacities) else (lambda vertex: int(capacities[vertex]))
    found: dict[str, list[int]] = {kind: [] for kind in DIAGNOSTIC_KINDS}
    for vertex in range(min(len(index_rows), len(weight_rows))):
        for kind in classify_row(index_rows[vertex], weight_rows[vertex], capacity_of(vertex)):
            found[kind].append(vertex)
    return {kind: tuple(rows) for kind, rows in found.items()}


def pack_row(pairs: Mapping[int, float], capacity: int) -> WeightRow:
    """Keep the ``capacity`` largest influences and normalize them to sum to exactly one.

    Raises ``RigWeightError`` when nothing positive remains: a PAC vertex needs a bone.
    """
    if int(capacity) < 1:
        raise RigWeightError("A vertex record must hold at least one influence.")
    positive = [(int(slot), float(weight)) for slot, weight in pairs.items()
                if math.isfinite(float(weight)) and float(weight) > EPSILON]
    keep = {slot for slot, _weight in sorted(positive, key=lambda item: (-item[1], item[0]))[: int(capacity)]}
    # Keep the slots in the order given (a record's existing order first), so an edit
    # changes as few record bytes as it can.
    ordered = [(slot, weight) for slot, weight in positive if slot in keep]
    total = sum(weight for _slot, weight in ordered)
    if not ordered or total <= EPSILON:
        raise RigWeightError("The edit would leave a vertex without any bones. Keep at least one influence.")
    weights = [weight / total for _slot, weight in ordered]
    # Put the rounding error on the largest influence so the sum is exactly 1.0.
    largest = max(range(len(weights)), key=lambda index: (weights[index], -index))
    weights[largest] = 1.0 - math.fsum(weight for index, weight in enumerate(weights) if index != largest)
    if weights[largest] <= 0.0:
        weights[largest] = EPSILON
    return tuple(slot for slot, _weight in ordered), tuple(weights)


def normalize_row(indices: Sequence[object], weights: Sequence[object], capacity: int) -> WeightRow:
    return pack_row(row_pairs(indices, weights), capacity)


def prune_and_normalize(
    indices: Sequence[object],
    weights: Sequence[object],
    capacity: int,
    *,
    threshold: float = 0.01,
) -> WeightRow:
    """Drop influences below ``threshold`` (keeping the largest), cap and renormalize."""
    if not math.isfinite(float(threshold)) or not 0.0 <= float(threshold) < 1.0:
        raise RigWeightError("The prune threshold must be at least 0 and below 1.")
    pairs = row_pairs(indices, weights)
    if not pairs:
        raise RigWeightError("A vertex without any bones cannot be pruned.")
    largest = max(pairs.items(), key=lambda item: (item[1], -item[0]))
    kept = {slot: weight for slot, weight in pairs.items() if weight >= float(threshold)}
    kept.setdefault(largest[0], largest[1])
    return pack_row(kept, capacity)


def set_slot_weight(
    indices: Sequence[object],
    weights: Sequence[object],
    slot: int,
    weight: float,
    capacity: int,
) -> WeightRow:
    """Give ``slot`` exactly ``weight`` and share the rest among the other influences.

    The other influences keep their proportions. A vertex the slot alone controls keeps
    it at full weight unless there is another influence to hand the rest to; setting the
    only influence to zero is refused.
    """
    slot = int(slot)
    weight = float(weight)
    if slot < 0:
        raise RigWeightError("Choose a bone in this PAC's palette first.")
    if not math.isfinite(weight) or not 0.0 <= weight <= 1.0:
        raise RigWeightError("A bone weight must be from 0 to 1.")
    pairs = row_pairs(indices, weights)
    others = {other: value for other, value in pairs.items() if other != slot}
    other_total = sum(others.values())
    if weight <= EPSILON:
        if not others:
            raise RigWeightError("The edit would leave a vertex without any bones. Keep at least one influence.")
        return pack_row(others, capacity)
    if slot not in pairs and len(pairs) >= int(capacity):
        raise RigWeightError(
            f"This vertex already holds {int(capacity)} bones, the most its record can store. "
            "Remove an influence before adding another."
        )
    if other_total <= EPSILON:
        return pack_row({slot: 1.0}, capacity)
    scale = (1.0 - weight) / other_total
    result = {other: (weight if other == slot else value * scale) for other, value in pairs.items()}
    result[slot] = weight
    return pack_row(result, capacity)


def add_slot_weight(
    indices: Sequence[object],
    weights: Sequence[object],
    slot: int,
    delta: float,
    capacity: int,
) -> WeightRow:
    """Raise (or, with a negative delta, lower) ``slot`` by ``delta``, clamped to 0..1."""
    current = row_pairs(indices, weights).get(int(slot), 0.0)
    return set_slot_weight(indices, weights, slot, min(1.0, max(0.0, current + float(delta))), capacity)


def blend_rows(rows: Iterable[tuple[Mapping[int, float], float]]) -> dict[int, float]:
    """Weighted average of influence maps."""
    blended: dict[int, float] = {}
    total = 0.0
    for pairs, factor in rows:
        factor = float(factor)
        if factor <= 0.0 or not math.isfinite(factor):
            continue
        total += factor
        for slot, weight in pairs.items():
            blended[slot] = blended.get(slot, 0.0) + weight * factor
    if total <= 0.0:
        return {}
    return {slot: weight / total for slot, weight in blended.items()}


def laplacian_smooth(
    rows: Mapping[int, WeightRow],
    adjacency: Mapping[int, Iterable[int]],
    targets: Iterable[int],
    capacity_of: Callable[[int], int],
    *,
    strength: float = 0.5,
    iterations: int = 1,
) -> dict[int, WeightRow]:
    """Blend each target vertex towards its neighbours' average, ``iterations`` times.

    Each pass reads the previous pass's rows (Jacobi), so the result does not depend on
    vertex order. Non-target vertices are read but never changed. Returns the rows that
    changed.
    """
    strength = float(strength)
    if not math.isfinite(strength) or not 0.0 < strength <= 1.0:
        raise RigWeightError("Smoothing strength must be above 0 and at most 1.")
    iterations = int(iterations)
    if not 1 <= iterations <= 32:
        raise RigWeightError("Smoothing runs 1 to 32 passes.")
    target_set = {int(vertex) for vertex in targets if int(vertex) in rows}
    current = {vertex: row_pairs(*row) for vertex, row in rows.items()}
    for _ in range(iterations):
        following = dict(current)
        for vertex in target_set:
            neighbours = [current[n] for n in adjacency.get(vertex, ()) if n in current and n != vertex]
            if not neighbours:
                continue
            average = blend_rows((pairs, 1.0) for pairs in neighbours)
            following[vertex] = blend_rows(((current[vertex], 1.0 - strength), (average, strength)))
        current = following
    changed: dict[int, WeightRow] = {}
    for vertex in sorted(target_set):
        packed = pack_row(current[vertex], capacity_of(vertex))
        if not _same_row(packed, rows[vertex]):
            changed[vertex] = packed
    return changed


def face_adjacency(faces: Iterable[Sequence[int]], vertex_count: int) -> dict[int, set[int]]:
    """Vertex neighbours along triangle edges."""
    neighbours: dict[int, set[int]] = {}
    for face in faces:
        corners = [int(index) for index in tuple(face)[:3]]
        if len(corners) != 3 or any(not 0 <= index < vertex_count for index in corners):
            continue
        for a in corners:
            for b in corners:
                if a != b:
                    neighbours.setdefault(a, set()).add(b)
    return neighbours


def _same_row(left: WeightRow, right: WeightRow) -> bool:
    a, b = row_pairs(*left), row_pairs(*right)
    return a.keys() == b.keys() and all(math.isclose(a[k], b[k], abs_tol=1e-9) for k in a)


# -- left / right bone matching ---------------------------------------------------------

_SIDE_TOKEN = re.compile(r"(?<![A-Za-z])(?:(Left|Right|left|right|LEFT|RIGHT)(?![a-z])|(L|R|l|r)(?![A-Za-z]))")
_SWAP = {"L": "R", "R": "L", "l": "r", "r": "l", "Left": "Right", "Right": "Left",
         "left": "right", "right": "left", "LEFT": "RIGHT", "RIGHT": "LEFT"}


def _side_token(match: re.Match[str]) -> tuple[str, int, int]:
    group = 1 if match.group(1) is not None else 2
    return match.group(group), match.start(group), match.end(group)


def bone_side(name: str) -> str:
    """'L', 'R' or '' for a bone name such as ``Bip01 L Thigh`` or ``B_R_Hand``."""
    match = _SIDE_TOKEN.search(str(name or ""))
    if match is None:
        return ""
    token, _s, _e = _side_token(match)
    return "L" if token.lower() in {"l", "left"} else "R"


def mirrored_bone_name(name: str) -> str | None:
    """``Bip01 L Thigh`` -> ``Bip01 R Thigh``; None for a centre bone."""
    text = str(name or "")
    match = _SIDE_TOKEN.search(text)
    if match is None:
        return None
    token, start, end = _side_token(match)
    return text[:start] + _SWAP[token] + text[end:]


def mirrored_slot_map(slot_names: Mapping[int, str]) -> dict[int, int | None]:
    """Palette slot -> the slot of its mirrored bone; a centre bone maps to itself.

    A side bone whose mirror is not in this palette maps to None: mirroring it would
    need a bone the PAC does not store.
    """
    by_name = {str(name): int(slot) for slot, name in slot_names.items()}
    result: dict[int, int | None] = {}
    for slot, name in slot_names.items():
        mirror = mirrored_bone_name(str(name))
        result[int(slot)] = int(slot) if mirror is None else by_name.get(mirror)
    return result


def mirror_row(
    indices: Sequence[object],
    weights: Sequence[object],
    slot_map: Mapping[int, int | None],
    capacity: int,
    *,
    slot_names: Mapping[int, str] | None = None,
) -> WeightRow:
    """The row with every influence moved to its mirrored bone's slot."""
    pairs = row_pairs(indices, weights)
    mirrored: dict[int, float] = {}
    missing = []
    for slot, weight in pairs.items():
        target = slot_map.get(slot, slot)
        if target is None:
            name = (slot_names or {}).get(slot, f"Slot {slot}")
            missing.append(f"{name} (no {mirrored_bone_name(name) or 'mirrored bone'})")
            continue
        mirrored[target] = mirrored.get(target, 0.0) + weight
    if missing:
        raise RigWeightError(
            "Mirroring needs bones this PAC's palette does not hold: " + ", ".join(sorted(missing))
        )
    return pack_row(mirrored, capacity)


def side_axis_sign(bones: Iterable[object]) -> float:
    """+1 when left-side bones sit at positive X, -1 when at negative X, 0 when unknown."""
    left, right = [], []
    for bone in bones:
        position = tuple(getattr(bone, "position", ()) or ())
        if len(position) < 3:
            continue
        side = bone_side(str(getattr(bone, "name", "")))
        if side == "L":
            left.append(float(position[0]))
        elif side == "R":
            right.append(float(position[0]))
    if not left or not right:
        return 0.0
    difference = sum(left) / len(left) - sum(right) / len(right)
    if abs(difference) <= EPSILON:
        return 0.0
    return 1.0 if difference > 0.0 else -1.0


def mirror_vertex_partners(
    positions: Sequence[Sequence[float]],
    targets: Iterable[int],
    *,
    tolerance: float,
) -> dict[int, int]:
    """Target vertex -> the vertex nearest its X-mirrored position, within ``tolerance``."""
    tolerance = float(tolerance)
    if not math.isfinite(tolerance) or tolerance <= 0.0:
        raise RigWeightError("Mirror tolerance must be positive.")
    cell = tolerance
    grid: dict[tuple[int, int, int], list[int]] = {}
    for index, raw in enumerate(positions):
        x, y, z = (float(value) for value in tuple(raw)[:3])
        grid.setdefault((math.floor(x / cell), math.floor(y / cell), math.floor(z / cell)), []).append(index)
    partners: dict[int, int] = {}
    for vertex in targets:
        x, y, z = (float(value) for value in tuple(positions[vertex])[:3])
        mx = -x
        key = (math.floor(mx / cell), math.floor(y / cell), math.floor(z / cell))
        best, best_distance = None, tolerance * tolerance
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for other in grid.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                        ox, oy, oz = (float(value) for value in tuple(positions[other])[:3])
                        distance = (ox - mx) ** 2 + (oy - y) ** 2 + (oz - z) ** 2
                        if distance <= best_distance:
                            best, best_distance = other, distance
        if best is not None:
            partners[int(vertex)] = best
    return partners


__all__ = [
    "CLOTH_4SLOT", "CLOTH_SLOT_CAPACITY", "DIAGNOSTIC_KINDS", "OVER_CAP", "ORDINARY_SLOT_CAPACITY",
    "RigWeightError", "UNNORMALIZED", "UNNORMALIZED_TOLERANCE", "WeightRow", "ZERO_WEIGHT",
    "add_slot_weight", "blend_rows", "bone_side", "classify_row", "classify_rows", "face_adjacency",
    "laplacian_smooth", "mirror_row", "mirror_vertex_partners", "mirrored_bone_name",
    "mirrored_slot_map", "normalize_row", "pack_row", "prune_and_normalize", "row_pairs",
    "set_slot_weight", "side_axis_sign",
]
