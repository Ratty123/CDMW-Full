"""Resolve authored glTF influences against a retained PAC rig, without retargeting."""

from __future__ import annotations

import math
from dataclasses import replace

from cdmw.modding.mesh_glb_assets import skeleton_skin, transpose
from cdmw.modding.mesh_neutral_appearance import displayed_skeleton
from cdmw.modding.mesh_parser import (
    PAC_SKIN_MAX_BONE_INDEX, PAC_SKIN_PALETTE_SLOTS, ParsedMesh, resolve_pac_bone_palette,
)
from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TOPOLOGY
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.modding.scene_geometry_utils import (
    _copy_submesh_with_transform, _identity_matrix, _invert_affine_matrix, _multiply_matrix,
)

#: Largest rest-joint offset, as a share of the rig's size, still read as the same
#: rig. Blender rebuilds each bone from head, tail and roll on export, which moves
#: small far-out bones such as toes by about 0.01%; a different rig is off by whole
#: percents. 0.1% is about a millimetre on a character rig.
REST_JOINT_TOLERANCE = 1e-3
#: The same, for bones the imported mesh is not weighted to. They still prove the
#: frame and catch a different rig, but their small drift (a face rig revised in a
#: game update, say) cannot move a single vertex, so it must not block the import.
UNUSED_REST_JOINT_TOLERANCE = 1e-2

_BLENDER_UNWEIGHTED_JOINT = "neutral_bone"


def _joint_vertex_count(part, joint_index: int) -> int:
    return sum(
        1
        for joints_row, weights_row in zip(part.bone_indices, part.bone_weights)
        if any(joint == joint_index and weight > 0.0 for joint, weight in zip(joints_row, weights_row))
    )


def _bind_matrix(values):
    if len(values) != 16:
        raise ValueError("Imported skin has an incomplete inverse bind matrix.")
    matrix = transpose(values)
    inverse = _invert_affine_matrix(matrix)
    if (len(matrix) != 16 or not all(math.isfinite(v) for v in matrix)
            or any(abs(matrix[12 + i] - (1.0 if i == 3 else 0.0)) > 1e-6 for i in range(4))
            or inverse is None or not all(math.isfinite(v) for v in inverse)):
        raise ValueError("Imported skin has an invalid or singular inverse bind matrix.")
    return matrix


def _parents(nodes):
    parents = {}
    for index, node in enumerate(nodes):
        for child in node.get("children", ()):
            if not isinstance(child, int) or not 0 <= child < len(nodes) or child in parents:
                raise ValueError("Imported rig has invalid or ambiguous joint parents.")
            parents[child] = index
    return parents


def _nearest_joint_parent(index, parents, names):
    seen = {index}
    while index in parents:
        index = parents[index]
        if index in seen:
            raise ValueError("Imported rig hierarchy contains a cycle.")
        seen.add(index)
        if index in names:
            return names[index]
    return None


def _fit_similarity(source, target):
    """The rotation, uniform scale and move that best carry ``source`` points onto ``target``."""
    import numpy as np

    centered_source = source - source.mean(axis=0)
    centered_target = target - target.mean(axis=0)
    left, _singular, right = np.linalg.svd(centered_source.T @ centered_target)
    rotation = right.T @ left.T
    if np.linalg.det(rotation) < 0:
        right[-1] *= -1
        rotation = right.T @ left.T
    scale = float(np.sum((centered_source @ rotation.T) * centered_target) / np.sum(centered_source * centered_source))
    return rotation, scale, target.mean(axis=0) - scale * (rotation @ source.mean(axis=0))


class RestPoses:
    """A game skeleton in its bind pose and in the pose a character is displayed in.

    A character PAC is stored on the bind pose and displayed through its PABC
    appearance. An imported model can be in either shape: CDMW's rig export and
    a source-coordinate export are in the bind pose, and a model exported as it
    is displayed has its bones in the displayed pose. The imported rig's own
    rest joints say which, so nobody has to be asked and nothing is guessed.
    """

    def __init__(self, skeleton, appearance=None):
        self.skeleton, self.appearance = skeleton, appearance
        self.bones = tuple(getattr(skeleton, "bones", ()) or ())
        self._skins = {}

    def skin(self, displayed):
        if displayed not in self._skins:
            self._skins[displayed] = skeleton_skin(
                displayed_skeleton(self.skeleton, self.appearance) if displayed else self.skeleton)
        return self._skins[displayed]

    def _distance(self, skin, displayed):
        """How far the imported rest joints are from this pose, after the best common transform.

        A skin with one or two joints would fit either pose exactly, so those
        are compared where they are.
        """
        import numpy as np

        target = {}
        for node, inverse in zip(self.skin(displayed)["nodes"], self.skin(displayed)["inverse_bind_matrices"]):
            target.setdefault(str(node["name"]), []).append(inverse)
        inverses = skin.get("inverse_bind_matrices", ())
        pairs = [(_bind_matrix(inverses[slot]), _bind_matrix(target[name][0]))
                 for slot, name in ((slot, str(skin["nodes"][node].get("name", "")))
                                    for slot, node in enumerate(skin["joints"] if inverses else ()))
                 if len(target.get(name, ())) == 1]
        if not pairs:
            return math.inf
        source, wanted = (np.asarray([[rest[3], rest[7], rest[11]] for rest in
                                      (_invert_affine_matrix(matrix) for matrix in matrices)]) for matrices in zip(*pairs))
        if len(pairs) > 2 and np.ptp(source, axis=0).max() > 1e-8 and np.ptp(wanted, axis=0).max() > 1e-8:
            rotation, scale, move = _fit_similarity(source, wanted)
            source = scale * (source @ rotation.T) + move
        return float(np.sqrt(np.mean(np.sum((source - wanted) ** 2, axis=1))))

    def prove(self, skin, used_joints=None, notes=None):
        """The model frame of an imported rig, and whether it rests in the displayed pose."""
        displayed = (self.appearance is not None
                     and self._distance(skin, True) < self._distance(skin, False))
        return _target_bind_frame(skin, self.skin(displayed), used_joints, notes), displayed

    def convert(self, part, *, displayed, palette=None):
        """``part`` carried into the displayed pose, or back to the bind pose, by its own weights.

        ``palette`` names the skeleton bone of each influence slot; without one
        the influences are skeleton bones already.
        """
        appearance = replace(self.appearance, bone_palette=tuple(
            range(len(self.appearance.skin_matrices)) if palette is None else palette))
        single = ParsedMesh(format="pac", submeshes=[part])
        moved = appearance.to_neutral(single) if displayed else appearance.to_source(single, ParsedMesh())
        return moved.submeshes[0]


def _target_bind_frame(skin, target_skin, used_joints=None, notes=None):
    """Prove the model frame using all known incoming joints, not just used ones.

    Blender can change each bone's local basis while keeping the same named
    hierarchy and bind-joint centers. Imported animation is discarded, so a
    proper similarity fitted to those centers is sufficient for game-space
    geometry. It is not permission to retarget a different rest skeleton.

    ``used_joints`` (glTF joint slots the mesh is weighted to) holds those bones
    to the strict tolerance and the rest to the looser unused one; ``notes``
    receives a line about unused bones that only the looser limit accepted.
    """
    target_by_name = {}
    for index, node in enumerate(target_skin["nodes"]):
        target_by_name.setdefault(str(node.get("name", "")), []).append(index)
    source_names, target_names, matches, matched_names, matched_used = {}, {}, [], [], []
    target_inverses = []
    inverses = skin.get("inverse_bind_matrices", ())
    for slot, node_index in enumerate(skin["joints"]):
        name = str(skin["nodes"][node_index].get("name", ""))
        targets = target_by_name.get(name, ())
        if not targets:
            continue  # An unused foreign joint does not define the game rig.
        if not name or len(targets) != 1 or name in source_names.values():
            raise ValueError("Imported rig has ambiguous matching joint names.")
        target = targets[0]
        source_names[node_index], target_names[target] = name, name
        source_inverse = _bind_matrix(inverses[slot]) if inverses else _identity_matrix()
        target_inverse = _bind_matrix(target_skin["inverse_bind_matrices"][target])
        target_inverses.append(target_inverse)
        matches.append((_invert_affine_matrix(source_inverse), _invert_affine_matrix(target_inverse), source_inverse))
        matched_names.append(name)
        matched_used.append(used_joints is None or slot in used_joints)
    source_parents, target_parents = _parents(skin["nodes"]), _parents(target_skin["nodes"])
    source_parent_names = {name: _nearest_joint_parent(index, source_parents, source_names)
                           for index, name in source_names.items()}
    target_parent_names = {name: _nearest_joint_parent(index, target_parents, target_names)
                           for index, name in target_names.items()}
    if source_parent_names != target_parent_names:
        raise ValueError("Imported joint hierarchy differs from the matching game skeleton.")
    if not matches:
        raise ValueError("Imported rig has no matching bind joints.")

    import numpy as np

    # A GLB stores the inverse binds as float32. Multiplying those rounded
    # inverses by the full-precision binds can move every vertex by one ULP.
    # Compare the actual export values so even a small real transform survives.
    incoming = np.asarray([inverse for _, _, inverse in matches]).reshape(-1, 4, 4)
    exported = np.asarray(target_inverses, dtype=np.float32).reshape(-1, 4, 4)
    if np.array_equal(incoming, exported):
        return _identity_matrix()
    frames = [_multiply_matrix(target, source_inverse) for _source, target, source_inverse in matches]
    if all(abs(a - b) <= 2e-5 * max(1.0, abs(a), abs(b)) for other in frames[1:] for a, b in zip(frames[0], other)):
        if _reencoded_binds(incoming, exported):
            return _identity_matrix()
        return frames[0]

    source = np.asarray([(matrix[3], matrix[7], matrix[11]) for matrix, _target, _inverse in matches])
    target = np.asarray([(matrix[3], matrix[7], matrix[11]) for _source, matrix, _inverse in matches])
    if not np.isfinite(source).all() or not np.isfinite(target).all():
        raise ValueError("Imported rig has non-finite rest-joint centers.")
    def degenerate(points):
        # Two axes must be measurable. Collinear/coincident joints leave a model
        # rotation unresolved even when the weighted part uses only one bone.
        singular = np.linalg.svd(points - points.mean(axis=0), compute_uv=False)
        return len(singular) < 2 or singular[0] <= 1e-8 or singular[1] <= singular[0] * 1e-5

    def fit(mask):
        chosen_source, chosen_target = source[mask], target[mask]
        rotation, scale, translation = _fit_similarity(chosen_source, chosen_target)
        return rotation, scale, translation, np.linalg.norm(scale * (source @ rotation.T) + translation - target, axis=1)

    if degenerate(source) or degenerate(target):
        raise ValueError("Rest-joint centers are degenerate; a common model transform cannot be proven.")
    extent = float(np.max(np.linalg.norm(target - target.mean(axis=0), axis=1)))
    strict = max(1e-7, extent * REST_JOINT_TOLERANCE)
    used_mask = np.asarray(matched_used, dtype=bool)
    inliers = np.ones(len(matches), dtype=bool)
    rotation, scale, translation, error = fit(inliers)
    # A least-squares fit spreads one drifted bone's error over every bone. Refit
    # without the worst drifted unused bone until none is past the strict limit,
    # so drift the mesh never feels cannot make its weighted bones look off.
    while math.isfinite(scale) and np.isfinite(error).all():
        candidates = np.flatnonzero(~used_mask & inliers & (error > strict))
        if not len(candidates):
            break
        trial = inliers.copy()
        trial[candidates[np.argmax(error[candidates])]] = False
        if trial.sum() < 3 or degenerate(source[trial]) or degenerate(target[trial]):
            break
        inliers = trial
        rotation, scale, translation, error = fit(inliers)
    if not math.isfinite(scale) or scale <= 0 or not np.isfinite(error).all():
        raise ValueError("Rest-joint positions do not match one rigid or uniform-scale game-rig transform.")
    limits = np.asarray([strict if used else max(1e-7, extent * UNUSED_REST_JOINT_TOLERANCE)
                         for used in matched_used])
    if bool((error > limits).any()):
        # Name the worst bone so a different rig reads apart from a few nudged bones.
        worst = int(np.argmax(error / limits))
        off = int((error > limits).sum())
        raise ValueError(
            f"Rest-joint positions do not match one rigid or uniform-scale game-rig transform: "
            f"{off} of {len(error)} matching bones are off; the worst, {matched_names[worst]}, "
            f"by {float(error[worst]):.4g} ({float(error[worst]) / max(extent, 1e-12):.2%} of the rig size).")
    # Even permitted drift on an unused extremity can exceed an intentional
    # model shift. Refit without isolated outliers, still checking every bone
    # against the same limits and keeping every weighted joint in the fit.
    precision = extent * np.finfo(np.float32).eps
    typical = np.median(error[inliers])
    stable = inliers & (used_mask | (error <= max(16 * precision, 8 * typical)))
    if (stable.sum() < inliers.sum() and stable.sum() >= 3
            and not degenerate(source[stable]) and not degenerate(target[stable])):
        fitted = fit(stable)
        if fitted[1] > 0 and np.all(fitted[3] <= limits) and np.median(fitted[3][stable]) < typical:
            rotation, scale, translation, error = fitted
    drifted = [index for index, value in enumerate(error) if value > strict]
    if drifted and notes is not None:
        worst = max(drifted, key=lambda index: float(error[index]))
        notes.append(
            f"{len(drifted)} bone(s) the model is not weighted to sit up to "
            f"{float(error[worst]) / max(extent, 1e-12):.2%} of the rig size off the game skeleton "
            f"(worst {matched_names[worst]}); they move no vertex, so the import continues.")
    # A few drifting extremities can pull the least-squares fit away from
    # stationary joints. Test the original centers only after proving the rig.
    roots = np.asarray([source_parent_names[name] is None for name in matched_names])
    if _rest_centers_unchanged(source, target, roots, precision, error, limits):
        # A chain can also drift *against* a small model shift. Independently
        # placed roots can prove the move even if the descendants cancel it.
        if (roots.all() or roots.sum() < 3 or degenerate(source[roots]) or degenerate(target[roots])):
            return _identity_matrix()
        rotation, scale, translation, residual = fit(roots)
        root_motion = np.linalg.norm(source[roots] - target[roots], axis=1)
        if not (scale > 0 and np.max(residual[roots]) < min(precision, .5 * np.median(root_motion))
                and np.all(residual <= np.minimum(limits, 16 * precision))):
            return _identity_matrix()
    return tuple(float(scale * rotation[row, column]) if column < 3 else float(translation[row])
                 for row in range(3) for column in range(4)) + (0., 0., 0., 1.)


def _reencoded_binds(incoming, exported):
    """Some exporters invert the float32 binds twice, rounding at each step."""
    import numpy as np

    try:
        repacked = np.linalg.inv(np.linalg.inv(exported))
    except np.linalg.LinAlgError:
        return False
    different = (incoming != exported) & (incoming != repacked)
    if not different.any():
        return True
    # One rounded component on an otherwise matching rig does not establish
    # a shared model shift. In particular, keep the full precision around zero.
    return (len(incoming) > 1 and np.count_nonzero(different) == 1
            and np.all(np.abs(incoming[different] - exported[different]) <= np.abs(np.spacing(exported[different]))))


def _rest_centers_unchanged(source, target, roots, precision, error, limits):
    """Distinguish accumulated bone-head drift from a coherent model transform."""
    import numpy as np

    distance = np.linalg.norm(source - target, axis=1)
    typical = np.median(distance)
    if typical > 16 * precision or np.any(distance > limits):
        return False
    # Rotation around a line of stationary joints may move only a minority.
    if np.max(error) < .5 * np.max(distance):
        return False
    # Independently placed roots can resolve a small coherent shift even
    # when deep descendants have already lost it to float32 rounding.
    if any(roots) and np.median(error[roots]) < .5 * np.median(distance[roots]):
        return False
    # Scattered rounding and a few outliers give the typical joint little
    # benefit from fitting. A real shift, however small, moves joints together.
    if np.median(error) >= .9 * typical:
        return True
    # Blender accumulates error down parent chains. The fit can improve the
    # descendants while moving the accurately placed roots far off their marks.
    return (any(roots) and not all(roots)
            and np.max(error[roots]) > 4 * max(precision, np.max(distance[roots])))


def reskinned_cloth_vertices(raw, imported, donor, skeleton) -> bytes:
    """Which original vertices a glTF importer skinned into its rebuilt rest pose.

    The bridge restores the original coordinates before editing. A manual
    Blender import can instead move *every* vertex, by different amounts
    according to its skin. Preserve the actual geometry in both cases.
    """
    import numpy as np
    from cdmw.modding.skeleton_variation_parser import _deform_positions

    skin = raw.interchange_skin
    ids = getattr(raw, "interchange_vertex_ids", None) or ()
    count = len(donor.vertices)
    if (not skin or not skin.get("inverse_bind_matrices") or not count
            or len(raw.vertices) != count or len(ids) != count
            or any(i != vertex for i, vertex in enumerate(ids))
            or not np.array_equal(raw.vertices, imported.vertices)):
        return b""
    original = np.asarray(donor.vertices, dtype=np.float32)
    returned = np.asarray(raw.vertices)
    if np.count_nonzero(np.all(original == returned, axis=1)) > count // 2:
        return b""
    # Blender removes duplicate triangles on import. The stable IDs must
    # still describe the same surface, including its winding.
    if set(raw.faces) != set(donor.faces):
        return b""
    target = skeleton_skin(skeleton)
    by_name = {node["name"]: inverse for node, inverse in zip(target["nodes"], target["inverse_bind_matrices"])}
    matrices = [_identity_matrix()] * len(skin["joints"])
    for joint in {i for row in raw.bone_indices for i in row}:
        inverse = by_name.get(skin["nodes"][skin["joints"][joint]].get("name"))
        if inverse is None:
            return b""
        bind = _invert_affine_matrix(_bind_matrix(skin["inverse_bind_matrices"][joint]))
        matrices[joint] = transpose(_multiply_matrix(bind, transpose(inverse)))
    # Predict the bind-pose displacement from the two rigs. It must explain
    # the motion substantially better than a translation of the whole part.
    predicted = _deform_positions(replace(raw, vertices=donor.vertices), range(len(matrices)), matrices)
    delta = returned - original
    error = np.linalg.norm(returned - predicted, axis=1)
    scatter = np.linalg.norm(delta - np.median(delta, axis=0), axis=1)
    if np.median(error) >= .5 * np.median(scatter):
        return b""
    # A weighted affine transform rounds several times at the model's scale.
    # The mask affects only cloth projection. Edited vertices still sample the surface.
    rounding = 4 * np.finfo(np.float32).eps * np.max(np.linalg.norm(original, axis=1))
    unchanged = error <= rounding
    return unchanged.tobytes() if np.count_nonzero(unchanged) > count // 2 else b""


def fold_target(skin, node_index, bones, palette_names):
    """The palette bone that takes a weight on ``node_index``, which the palette lacks.

    The nearest ancestor the PAC's palette lists, by the game skeleton's own
    hierarchy. A joint the game skeleton does not have climbs the imported rig
    until it reaches one it has. Returns "" when no ancestor is in the palette.
    """
    nodes = skin["nodes"]
    parents = _parents(nodes)
    by_name, by_id = {}, {int(bone.index): bone for bone in bones}
    for bone in bones:
        by_name.setdefault(str(bone.name), []).append(bone)
    seen = {node_index}
    name = str(nodes[node_index].get("name", ""))
    while name not in palette_names and name not in by_name:
        node_index = parents.get(node_index)
        if node_index is None or node_index in seen:
            return ""
        seen.add(node_index)
        name = str(nodes[node_index].get("name", ""))
    if name in palette_names:
        return name
    if len(by_name[name]) != 1:
        return ""
    bone, visited = by_name[name][0], set()
    while bone is not None and int(bone.index) not in visited:
        if str(bone.name) in palette_names:
            return str(bone.name)
        visited.add(int(bone.index))
        bone = by_id.get(int(bone.parent_index))
    return ""


def retain_imported_skinning(source, snapshot, state, notes=None, *, fold=False):
    """Map used joints by exact name and one common bind-space transform.

    PAC vertex influences address palette slots, never skeleton indices. The
    captured target bytes are authoritative for that palette. No bone-name
    guessing, posed-geometry bake or donor-weight fallback is allowed for an
    authored skin; a palette extension arrives as already-extended target bytes.

    With ``fold`` a weight on a bone the palette lacks moves to that bone's
    nearest ancestor in the palette (``fold_target``), so the vertices follow
    that ancestor rigidly. ``notes`` receives which bones moved where.

    The result is in the target session's shape: the displayed one when
    ``state.neutral_coordinates`` is set, else the bind one. A rig resting in
    the other pose brings its part there through ``state.neutral_appearance``.
    """
    skinned = {id(part) for part in source.submeshes if part.interchange_skin or part.bone_indices or part.bone_weights}
    if not skinned:
        return source
    source_format = str(source.format).casefold()
    if source_format not in {"gltf", "glb"} and not (
        source_format == "pac" and all(part.interchange_skin for part in source.submeshes if id(part) in skinned)
    ):
        raise ValueError("Skinned replacement requires a GLB/glTF exported from the matching game armature; use editable-package import for round-trip packages.")
    if str(snapshot.mesh.format).casefold() != "pac":
        raise ValueError("Imported skin weights require a PAC target with a resolved bone palette.")
    skeleton = getattr(snapshot.mesh, "interchange_skeleton", None)
    bones = tuple(getattr(skeleton, "bones", ()) or ())
    palette = tuple(resolve_pac_bone_palette(snapshot.original_data, skeleton))
    if not bones or not palette:
        raise ValueError("Imported skin weights need the target's matching skeleton and resolved PAC bone palette. Open the target with its skeleton before importing.")
    if len(palette) > PAC_SKIN_MAX_BONE_INDEX + 1 or len(set(palette)) != len(palette):
        raise ValueError("Target PAC bone palette is ambiguous or exceeds the supported influence slots.")
    if state.neutral_coordinates and (
            state.neutral_appearance is None or tuple(state.neutral_appearance.bone_palette) != palette):
        raise ValueError("The displayed target rig does not match its resolved PAC palette.")
    poses = RestPoses(skeleton, getattr(state, "neutral_appearance", None))
    slots_by_name = {}
    for slot, bone_index in enumerate(palette):
        slots_by_name.setdefault(str(bones[bone_index].name), []).append((slot, bone_index))
    palette_names = {name for name, matches in slots_by_name.items() if len(matches) == 1}
    folded_names = {}
    for index, part in enumerate(source.submeshes):
        if id(part) not in skinned:
            continue
        skin = part.interchange_skin
        if not skin or len(part.bone_indices) != len(part.vertices) or len(part.bone_weights) != len(part.vertices):
            raise ValueError(f"Imported skin requires complete joint weights in {part.name}.")
        nodes, joints = skin["nodes"], skin["joints"]
        used = {joint for row in part.bone_indices for joint in row}
        for joint in sorted(used):
            if not 0 <= joint < len(joints):
                raise ValueError(f"Imported skin references an invalid joint in {part.name}.")
        for joint in sorted(used):
            name = str(nodes[joints[joint]].get("name", ""))
            if name == _BLENDER_UNWEIGHTED_JOINT and name not in slots_by_name:
                unweighted = _joint_vertex_count(part, joint)
                part_label = part.name or f"Part {index}"
                raise ValueError(
                    f"Blender created neutral_bone because {part_label} has vertices with zero bone weight ({unweighted:,} unweighted). "
                    "Weight every vertex to game bones in Blender "
                    "(Edit Mode > Select > Select All by Trait > Ungrouped Vertices, or Weight Paint > Overlays > Zero Weights) "
                    "and export again."
                )
        remap, used_names, kept = {}, set(), set()
        for joint in sorted(used):
            name = str(nodes[joints[joint]].get("name", ""))
            if name and name not in used_names and fold and name not in slots_by_name:
                target = fold_target(skin, joints[joint], bones, palette_names)
                if not target:
                    raise ValueError(f"Imported joint {name} has no parent bone in the target PAC bone palette, "
                                     "so its weight has nowhere to move. Use the matching game armature and target item.")
                used_names.add(name)
                folded_names[name] = target
                remap[joint] = slots_by_name[target][0][0]
                continue
            matches = slots_by_name.get(name, ())
            if not name or name in used_names or len(matches) != 1:
                raise ValueError(f"Imported joint {name or '<unnamed>'} has no unique match in the target PAC bone palette. Use the matching game armature and target item.")
            used_names.add(name)
            kept.add(joint)
            slot, _bone_index = matches[0]
            remap[joint] = slot
        if not remap:
            raise ValueError(f"Imported skin has no non-zero influences in {part.name}.")
        try:
            # A folded bone moves no vertex any more, so only the looser limit applies to it.
            frame, displayed = poses.prove(skin, kept if fold else used, notes)
        except ValueError as exc:
            raise ValueError(f"Imported joint bind frames disagree in {part.name}: {exc} Rig retargeting is unavailable.") from exc
        indices, weights = [], []
        for joints_row, weights_row in zip(part.bone_indices, part.bone_weights):
            if len(joints_row) != len(weights_row):
                raise ValueError(f"Imported skin has incomplete influence rows in {part.name}.")
            merged = {}
            for joint, weight in zip(joints_row, weights_row):
                if not math.isfinite(weight) or weight <= 0:
                    raise ValueError(f"Imported skin has invalid weights in {part.name}.")
                slot = remap[joint]
                merged[slot] = merged.get(slot, 0.0) + weight
            if not merged or len(merged) > PAC_SKIN_PALETTE_SLOTS or abs(sum(merged.values()) - 1.0) > 1e-3:
                raise ValueError(f"Imported skin requires normalized non-zero weights with at most six influences per vertex in {part.name}.")
            indices.append(tuple(merged))
            weights.append(tuple(merged.values()))
        mapped = _copy_submesh_with_transform(part, frame)
        mapped.bone_indices, mapped.bone_weights = indices, weights
        if displayed != bool(state.neutral_coordinates):
            mapped = poses.convert(mapped, displayed=bool(state.neutral_coordinates), palette=palette)
        mapped.source_vertex_map_authority = SOURCE_VERTEX_MAP_TOPOLOGY
        # Indices now address the game PAC palette, not the glTF joint array.
        mapped.interchange_skin = {}
        source.submeshes[index] = mapped
    if folded_names and notes is not None:
        notes.append("Moved weights to parent bones the original model uses: "
                     + ", ".join(f"{name} to {target}" for name, target in sorted(folded_names.items())) + ".")
    refresh_mesh_totals(source)
    return source
