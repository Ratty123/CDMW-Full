"""The built-in test poses CDMW shares between Blender Bridge and the Mesh Editor Rig page.

One table drives both: Blender Bridge turns a rule into a quaternion for its pose
package, and the Rig page turns the same rule into the Euler degrees its live pose
preview takes. A pose only ever turns bones; it never moves the bind pose, and the Rig
page never exports it.
"""

from __future__ import annotations

from collections.abc import Iterable

POSE_NAMES = ("Rest", "Idle", "Arms Raised", "Crouch", "Walk Stride", "Weapon Swing")

#: pose -> ((bone name words, (axis x, y, z), degrees), ...); "L"/"R" sides mirror the angle.
PROCEDURAL_RULES: dict[str, tuple[tuple[tuple[str, ...], tuple[float, float, float], float], ...]] = {
    "Idle": ((("spine",), (1.0, 0.0, 0.0), 3.0), (("upperarm", "upper_arm"), (0.0, 0.0, 1.0), 8.0)),
    "Arms Raised": ((("upperarm", "upper_arm", "shoulder"), (0.0, 0.0, 1.0), 75.0),
                    (("forearm", "lowerarm"), (0.0, 0.0, 1.0), 20.0)),
    "Crouch": ((("thigh",), (1.0, 0.0, 0.0), 60.0), (("calf", "knee", "shin"), (1.0, 0.0, 0.0), -95.0),
               (("spine",), (1.0, 0.0, 0.0), 15.0)),
    "Walk Stride": ((("thigh",), (1.0, 0.0, 0.0), 28.0), (("calf", "knee", "shin"), (1.0, 0.0, 0.0), -20.0),
                    (("upperarm", "upper_arm"), (1.0, 0.0, 0.0), -18.0)),
    "Weapon Swing": ((("spine",), (0.0, 1.0, 0.0), 30.0), (("upperarm", "upper_arm"), (0.0, 0.0, 1.0), 70.0),
                     (("forearm", "lowerarm"), (0.0, 1.0, 0.0), 40.0)),
}
#: For a rig no keyword matches: which bones (by hierarchy depth) turn, and how far, per pose.
GENERIC_POSE_RULES = {"Idle": (1, 6.0), "Arms Raised": (2, 70.0), "Crouch": (3, -60.0), "Walk Stride": (1, 25.0),
                      "Weapon Swing": (2, 45.0)}
_GENERIC_AXES = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0))


def side_sign(name: str) -> float:
    """-1 for a right-side bone, +1 otherwise (so a pose mirrors across the body)."""
    lowered = name.lower()
    tokens = lowered.replace("_", " ").replace(".", " ").replace("-", " ").split()
    if "r" in tokens or "right" in lowered or lowered.endswith(("_r", " r", ".r")):
        return -1.0
    return 1.0


def hierarchy_depths(bones: Iterable[object]) -> list[int]:
    depths: list[int] = []
    for index, bone in enumerate(bones):
        parent = int(getattr(bone, "parent_index", -1))
        depths.append(depths[parent] + 1 if 0 <= parent < index else 0)
    return depths


def pose_axis_turns(bones: Iterable[object], pose: str) -> dict[int, tuple[tuple[float, float, float], float]]:
    """Bone ordinal -> (axis, degrees) for a pose; never empty on a rig with two bones."""
    bones = list(bones)
    turns: dict[int, tuple[tuple[float, float, float], float]] = {}
    for words, axis, degrees in PROCEDURAL_RULES.get(pose, ()):
        for ordinal, bone in enumerate(bones):
            name = str(getattr(bone, "name", "")).lower()
            if any(word in name for word in words) and ordinal not in turns:
                turns[ordinal] = (axis, degrees * side_sign(str(getattr(bone, "name", ""))))
    if not turns and len(bones) > 1 and pose in GENERIC_POSE_RULES:
        depth_wanted, degrees = GENERIC_POSE_RULES[pose]
        depths = hierarchy_depths(bones)
        chosen = [i for i, d in enumerate(depths) if d == depth_wanted] or [i for i, d in enumerate(depths) if d > 0]
        for order, ordinal in enumerate(chosen[:4]):
            turns[ordinal] = (_GENERIC_AXES[order % 3], degrees * (1 if order % 2 == 0 else -1))
    return turns


def stress_pose_rotations(bones: Iterable[object], pose: str) -> dict[int, tuple[float, float, float]]:
    """Skeleton bone index -> XYZ Euler degrees for the Rig page's live pose preview.

    Every rule turns about one principal axis, so the degrees land on that component.
    ``Rest`` (or an unknown pose) is empty: the bind pose.
    """
    bones = list(bones)
    rotations: dict[int, tuple[float, float, float]] = {}
    for ordinal, (axis, degrees) in pose_axis_turns(bones, pose).items():
        index = int(getattr(bones[ordinal], "index", ordinal))
        rotations[index] = tuple(float(component) * float(degrees) for component in axis)  # type: ignore[assignment]
    return rotations


__all__ = ["GENERIC_POSE_RULES", "POSE_NAMES", "PROCEDURAL_RULES", "hierarchy_depths", "pose_axis_turns",
           "side_sign", "stress_pose_rotations"]
