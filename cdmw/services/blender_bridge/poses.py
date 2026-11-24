"""Built-in CDMW Test Poses for Blender, sampled from game clips with `tools/paa_motion`.

Each pose is one frame of a real `.paa` clip. For every bone the package
carries `delta = world_pose @ inverse(world_rest)` in CDMW's model space;
Blender applies it to the bone's rest matrix, so the result does not depend
on how Blender's importer re-orients bones. A pose whose clip cannot be found
is omitted and named in `missing`; nothing is invented.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

POSE_NAMES = ("Rest", "Idle", "Arms Raised", "Crouch", "Walk Stride", "Weapon Swing")
#: Words a clip's archive path must contain to stand for a pose, checked in order.
POSE_KEYWORDS: dict[str, tuple[tuple[str, ...], ...]] = {
    "Idle": (("stand_idle",), ("normal_stand",)),
    "Arms Raised": (("hands_up",), ("arm_up",), ("cheer",), ("surrender",)),
    "Crouch": (("crouch",), ("squat",), ("sit_std",)),
    "Walk Stride": (("walkfast_f",), ("walk_f",), ("move_walk",)),
    "Weapon Swing": (("attack",), ("swing",), ("slash",)),
}
#: Frame sampled from each clip: a third of the way in shows the motion, not its blend-in.
SAMPLE_AT = 1.0 / 3.0
_IDENTITY = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


@dataclass(frozen=True)
class PoseSet:
    poses: dict[str, dict[str, list[float]]]
    sources: dict[str, str]
    missing: dict[str, str]

    def payload(self) -> dict[str, Any]:
        return {"poses": self.poses, "sources": self.sources, "missing": self.missing,
                "order": [name for name in POSE_NAMES if name in self.poses]}


def find_pose_clips(paths: Iterable[str], *, prefix: str = "") -> dict[str, str]:
    """Pick one clip path per pose from an archive listing, by the keywords above."""

    candidates = sorted(str(p).replace("\\", "/") for p in paths
                        if str(p).lower().endswith(".paa") and str(p).replace("\\", "/").lower().startswith(prefix.lower()))
    chosen: dict[str, str] = {}
    for pose, alternatives in POSE_KEYWORDS.items():
        for words in alternatives:
            hit = next((path for path in candidates if all(word in path.lower() for word in words)), None)
            if hit is not None:
                chosen[pose] = hit
                break
    return chosen


def invert_affine(m: Sequence[float]) -> tuple[float, ...]:
    """Inverse of a column-major 4x4 affine matrix (rotation, scale, translation)."""

    a = [[m[c * 4 + r] for c in range(4)] for r in range(4)]
    a3 = [row[:3] for row in a[:3]]
    det = (a3[0][0] * (a3[1][1] * a3[2][2] - a3[1][2] * a3[2][1])
           - a3[0][1] * (a3[1][0] * a3[2][2] - a3[1][2] * a3[2][0])
           + a3[0][2] * (a3[1][0] * a3[2][1] - a3[1][1] * a3[2][0]))
    if abs(det) < 1e-12 or not math.isfinite(det):
        raise ValueError("A bone matrix cannot be inverted.")
    inv = [[0.0] * 3 for _ in range(3)]
    for r in range(3):
        for c in range(3):
            minor = [[a3[i][j] for j in range(3) if j != r] for i in range(3) if i != c]
            cofactor = (minor[0][0] * minor[1][1] - minor[0][1] * minor[1][0]) * (-1 if (r + c) % 2 else 1)
            inv[r][c] = cofactor / det
    t = [a[0][3], a[1][3], a[2][3]]
    it = [-sum(inv[r][k] * t[k] for k in range(3)) for r in range(3)]
    out = [0.0] * 16
    for r in range(3):
        for c in range(3):
            out[c * 4 + r] = inv[r][c]
        out[12 + r] = it[r]
    out[15] = 1.0
    return tuple(out)


def _multiply(a: Sequence[float], b: Sequence[float]) -> tuple[float, ...]:
    from tools.paa_motion.pose import matrix_multiply

    return tuple(matrix_multiply(tuple(a), tuple(b)))


def _rest_clip(clip):
    from dataclasses import replace

    return replace(clip, tracks=())


def sample_test_poses(skeleton, clips: Mapping[str, object], *, sources: Mapping[str, str] | None = None,
                      missing_reasons: Mapping[str, str] | None = None) -> PoseSet:
    """Rest plus one sampled frame per found clip, as per-bone deltas in model space."""

    from tools.paa_motion.pose import world_matrices

    poses: dict[str, dict[str, list[float]]] = {"Rest": {}}
    missing = dict(missing_reasons or {})
    bones = list(getattr(skeleton, "bones", ()) or ())
    for name in POSE_NAMES[1:]:
        clip = clips.get(name)
        if clip is None:
            missing.setdefault(name, "No game clip for this pose was found.")
            continue
        frame = max(0.0, float(getattr(clip, "duration", 0.0)) * 30.0 * SAMPLE_AT)
        rest = world_matrices(skeleton, _rest_clip(clip), 0.0)
        posed = world_matrices(skeleton, clip, frame)
        deltas = {}
        for bone, before, after in zip(bones, rest, posed):
            delta = _multiply(after, invert_affine(before))
            if any(abs(x - y) > 1e-6 for x, y in zip(delta, _IDENTITY)):
                deltas[str(bone.name)] = [round(v, 7) for v in delta]
        poses[name] = deltas
    return PoseSet(poses=poses, sources=dict(sources or {}), missing=missing)


def poses_from_archive(skeleton, list_paths: Callable[[], Iterable[str]], read: Callable[[str], bytes | None], *,
                       prefix: str) -> PoseSet:
    """Find each pose's clip in an archive listing, parse it, and sample it."""

    from tools.paa_motion import parse_paa

    found = find_pose_clips(list_paths(), prefix=prefix)
    clips, missing = {}, {}
    for pose, path in found.items():
        data = read(path)
        if not data:
            missing[pose] = f"{path} could not be read."
            continue
        try:
            clips[pose] = parse_paa(data, name=path)
        except Exception as exc:  # noqa: BLE001 - one bad clip omits one pose
            missing[pose] = f"{path}: {exc}"
    return sample_test_poses(skeleton, clips, sources=found, missing_reasons=missing)


__all__ = ["POSE_KEYWORDS", "POSE_NAMES", "PoseSet", "find_pose_clips", "invert_affine", "poses_from_archive",
           "sample_test_poses"]
