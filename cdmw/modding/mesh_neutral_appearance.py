"""Reversible PABC coordinates for the disposable character editing mesh."""

from __future__ import annotations

import copy
import math
import struct
from dataclasses import dataclass

from cdmw.modding.mesh_edit_ops import refresh_mesh_totals
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.modding.skeleton_variation_parser import _influences, _invert_affine, _matrix_multiply


def _point(value, matrix, *, normal=False):
    result = tuple(
        math.fsum(float(value[row]) * matrix[row * 4 + column] for row in range(3))
        + (0.0 if normal else matrix[12 + column])
        for column in range(3)
    )
    if not all(math.isfinite(component) for component in result):
        raise ValueError("Neutral face edit produced non-finite source coordinates")
    if normal:
        length = math.sqrt(math.fsum(component * component for component in result))
        if length > 1e-12:
            return tuple(component / length for component in result)
    return result


def _same_display_value(left, right):
    # Rust edits f32 vertices. Preserve untouched PAC values, including normals
    # whose packed source length is not exactly one, through a no-op Finish.
    return all(
        a == b or struct.pack("<f", a) == struct.pack("<f", b)
        for a, b in zip(left, right)
    )


def _posed_global(bind, skin_matrix):
    """A bone's rest matrix (row vectors) where the appearance places it.

    An appearance can scale or shear a bone. A rest pose only needs the joint's
    place and direction, and Blender drops scale from a rest bone, so every axis
    is unit length.
    """
    posed = list(_matrix_multiply(bind, skin_matrix))
    for start in (0, 4, 8):
        length = math.sqrt(math.fsum(value * value for value in posed[start:start + 3]))
        if length <= 1e-12:
            raise ValueError("A displayed bone has no usable direction.")
        posed[start:start + 3] = [value / length for value in posed[start:start + 3]]
    return tuple(posed)


def _bind_globals(skeleton, bones):
    """Every bone's global bind matrix; a skeleton without them gives each bone's local one."""
    if all(len(bone.bind_matrix) == 16 for bone in bones):
        return {int(bone.index): bone.bind_matrix for bone in bones}
    from cdmw.modding.mesh_glb_assets import skeleton_skin

    return {int(bone.index): _invert_affine(tuple(inverse))
            for bone, inverse in zip(bones, skeleton_skin(skeleton)["inverse_bind_matrices"])}


def displayed_skeleton(skeleton, appearance):
    """A copy of ``skeleton`` resting where ``appearance`` displays its bones.

    A character mesh is stored in the bind pose and displayed through its PABC.
    A file that holds the displayed shape needs a rig resting in that shape, or
    the model and its bones disagree and a later import cannot tell which of the
    two shapes it was given.
    """
    bones = list(getattr(skeleton, "bones", ()) or ())
    if appearance is None or not bones:
        return skeleton
    matrices = appearance.skin_matrices
    if any(not 0 <= int(bone.index) < len(matrices) for bone in bones):
        raise ValueError("The displayed rig needs an appearance matrix for every bone.")
    posed = {index: _posed_global(bind, matrices[index]) for index, bind in _bind_globals(skeleton, bones).items()}
    result = copy.copy(skeleton)
    result.bones = []
    for bone in bones:
        matrix = posed[int(bone.index)]
        parent = posed.get(int(bone.parent_index))
        local = matrix if parent is None else _matrix_multiply(matrix, _invert_affine(parent))
        moved = copy.copy(bone)
        moved.bind_matrix, moved.inv_bind_matrix = matrix, _invert_affine(matrix)
        moved.local_bind_matrix, moved.inv_local_bind_matrix = local, _invert_affine(local)
        moved.position, moved.rotation, moved.scale = tuple(local[12:15]), _rotation(local), (1.0, 1.0, 1.0)
        result.bones.append(moved)
    return result


def rest_skeleton(mesh, skeleton=None):
    """The rig that rests in the shape ``mesh`` holds, and that pose's name.

    ``skeleton`` is in the bind pose; None uses the one the mesh carries.
    """
    skeleton = skeleton or getattr(mesh, "interchange_skeleton", None)
    appearance = getattr(mesh, "_cdmw_neutral_appearance", None)
    if appearance is None:
        return skeleton, "bind"
    return displayed_skeleton(skeleton, appearance), "displayed"


def displayed_skin(skin, appearance):
    """The glTF skin of ``displayed_skeleton``, from a bind-pose skin CDMW wrote.

    Only the bones CDMW numbered in the skin's nodes can move with the
    appearance. A skin without those numbers is returned unchanged.
    """
    from cdmw.modding.mesh_glb_assets import skeleton_skin
    from cdmw.modding.skeleton_parser import Bone, Skeleton

    nodes = list(skin.get("nodes", ()))
    indices = [(node.get("extras") or {}).get("cdmw_bone_index") for node in nodes]
    if not nodes or any(type(index) is not int for index in indices) or len(set(indices)) != len(indices):
        return skin
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("children", ())}
    matrices = {}

    def world(node_index):
        if node_index not in matrices:
            local = tuple(float(value) for value in nodes[node_index]["matrix"])
            parent = parents.get(node_index)
            matrices[node_index] = local if parent is None else _matrix_multiply(local, world(parent))
        return matrices[node_index]

    skeleton = Skeleton(path=str(skin.get("name", "")), bones=[
        Bone(index=bone_index, name=str(nodes[node_index].get("name", "")),
             parent_index=indices[parents[node_index]] if node_index in parents else -1,
             bind_matrix=world(node_index))
        for node_index, bone_index in enumerate(indices)
    ])
    posed = skeleton_skin(displayed_skeleton(skeleton, appearance))
    result = copy.deepcopy(skin)
    result["nodes"] = [{**node, "matrix": moved["matrix"]} for node, moved in zip(result["nodes"], posed["nodes"])]
    result["inverse_bind_matrices"] = [posed["inverse_bind_matrices"][joint] for joint in result["joints"]]
    return result


def _rotation(matrix):
    """The xyzw rotation of a unit-scale row-vector matrix."""
    # Row vectors transpose the usual column-vector rotation matrix.
    m = [[matrix[column * 4 + row] for column in range(3)] for row in range(3)]
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = math.sqrt(trace + 1.0) * 2
        quaternion = ((m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4)
    else:
        i = max(range(3), key=lambda axis: m[axis][axis])
        j, k = (i + 1) % 3, (i + 2) % 3
        s = math.sqrt(1.0 + m[i][i] - m[j][j] - m[k][k]) * 2
        parts = [0.0, 0.0, 0.0]
        parts[i], parts[j], parts[k] = s / 4, (m[j][i] + m[i][j]) / s, (m[k][i] + m[i][k]) / s
        quaternion = (*parts, (m[k][j] - m[j][k]) / s)
    length = math.sqrt(math.fsum(value * value for value in quaternion))
    return tuple(value / length for value in quaternion)


def _mesh_parts(mesh):
    seen = set()
    for level in (mesh.submeshes, *(mesh.lod_levels or ())):
        for part in level:
            if id(part) not in seen:
                seen.add(id(part))
                yield part


@dataclass(frozen=True, slots=True)
class NeutralMeshAppearance:
    """The same resolved bone palette and neutral transforms as Archive Preview."""

    source: str
    bone_palette: tuple[int, ...]
    skin_matrices: tuple[tuple[float, ...], ...]
    # PABC records may deliberately restore a bone to its bind pose. Retain
    # that ownership when composing a head over a body's neutral appearance;
    # it cannot be inferred by testing whether a skin matrix is identity.
    authored_bone_indices: tuple[int, ...] = ()

    def bone_position(self, index: int, position):
        if 0 <= index < len(self.skin_matrices):
            return _point(position, self.skin_matrices[index])
        return position

    def _normal_matrices(self):
        matrices = []
        for matrix in self.skin_matrices:
            inverse = _invert_affine(matrix)
            matrices.append(tuple(
                inverse[column * 4 + row] if row < 3 and column < 3
                else (1.0 if row == column else 0.0)
                for row in range(4) for column in range(4)
            ))
        return tuple(matrices)

    def _vertex_matrices(self, part, normal_matrices):
        count = len(part.vertices)
        if len(part.bone_indices) != count or len(part.bone_weights) != count:
            if part.bone_indices or part.bone_weights:
                raise ValueError("Neutral face editing requires complete vertex skin weights")
            return [None] * count
        cache = {}
        result = []
        for slots, weights in zip(part.bone_indices, part.bone_weights):
            influences = _influences(slots, weights, self.bone_palette, len(self.skin_matrices))
            if not influences:
                result.append(None)
                continue
            pair = cache.get(influences)
            if pair is None:
                pair = tuple(tuple(
                    math.fsum(weight * matrices[bone][index] for bone, weight in influences)
                    for index in range(16)
                ) for matrices in (self.skin_matrices, normal_matrices))
                # Blended matrices must themselves be invertible. Blending the
                # inverse bone transforms would not undo linear blend skinning.
                _invert_affine(pair[0])
                _invert_affine(pair[1])
                cache[influences] = pair
            result.append(pair)
        return result

    def to_neutral(self, mesh: ParsedMesh) -> ParsedMesh:
        result = copy.deepcopy(mesh)
        normal_matrices = self._normal_matrices()
        for part in _mesh_parts(result):
            matrices = self._vertex_matrices(part, normal_matrices)
            part.vertices = [_point(value, pair[0]) if pair else value for value, pair in zip(part.vertices, matrices)]
            if len(part.normals) == len(matrices):
                part.normals = [_point(value, pair[1], normal=True) if pair else value for value, pair in zip(part.normals, matrices)]
            # Tangents belong to the source coordinate frame. Regenerate them
            # through the normal editor command when needed.
            if any(matrices):
                part.tangents = []
        refresh_mesh_totals(result)
        return result

    def to_source(self, mesh: ParsedMesh, source: ParsedMesh) -> ParsedMesh:
        result = copy.deepcopy(mesh)
        originals = list(_mesh_parts(source))
        normal_matrices = self._normal_matrices()
        for part_index, part in enumerate(_mesh_parts(result)):
            matrices = self._vertex_matrices(part, normal_matrices)
            original = originals[part_index] if part_index < len(originals) else None
            if original is not None and (
                original.name != part.name
                or len(original.vertices) != len(part.vertices)
                or original.source_vertex_map != part.source_vertex_map
                or original.source_vertex_offsets != part.source_vertex_offsets
            ):
                original = None
            restored_positions = []
            restored_normals = []
            for index, pair in enumerate(matrices):
                if pair is None:
                    restored_positions.append(part.vertices[index])
                    if len(part.normals) == len(matrices):
                        restored_normals.append(part.normals[index])
                    continue
                position_matrix, normal_matrix = pair
                value = part.vertices[index]
                original_position = original.vertices[index] if original is not None else None
                if original_position is not None and _same_display_value(value, _point(original_position, position_matrix)):
                    restored_positions.append(original_position)
                else:
                    restored_positions.append(_point(value, _invert_affine(position_matrix)))
                if len(part.normals) == len(matrices):
                    value = part.normals[index]
                    original_normal = (
                        original.normals[index]
                        if original is not None and len(original.normals) == len(matrices) else None
                    )
                    if original_normal is not None and _same_display_value(value, _point(original_normal, normal_matrix, normal=True)):
                        restored_normals.append(original_normal)
                    else:
                        restored_normals.append(_point(value, _invert_affine(normal_matrix), normal=True))
            part.vertices = restored_positions
            if restored_normals:
                part.normals = restored_normals
            if any(matrices):
                part.tangents = (
                    list(original.tangents)
                    if original is not None and part.vertices == original.vertices
                    and part.normals == original.normals and part.uvs == original.uvs else []
                )
        refresh_mesh_totals(result)
        return result
