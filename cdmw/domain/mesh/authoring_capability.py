"""What the Mesh Editor can author, keyed by format, LOD, and operation.

The limits themselves already exist and are enforced: the exact serializer
refuses what it cannot write byte for byte, and `export_validation` reports a
stable blocker code when a contract stops describing its own geometry. What did
not exist was a way to ask *before* editing. A reader discovered an unsupported
combination by doing the work and then being refused, and eleven topology
actions were simply hidden, which reads as "unfinished" rather than "blocked,
and here is why".

This module answers the question ahead of time. It is a description, not an
enforcement point: it neither writes nor validates anything, and it deliberately
carries no opinion the writer does not already hold. When the two could
disagree, the writer wins and this is stale -- so the reasons here name the
measured limit rather than restating a rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from cdmw.domain.mesh.topology import (
    TOPOLOGY_OPERATION_DELETE_FACES,
    TOPOLOGY_OPERATION_LOOP_CUT,
    TOPOLOGY_OPERATION_SUBDIVIDE_MIDPOINT,
    TOPOLOGY_OPERATION_REMOVE_DOUBLES,
)


class AuthoringSupport(str, Enum):
    """How well a combination is supported."""

    #: Proven: the exact writer produces the target bytes and round-trips.
    EXACT = "exact"
    #: Authorable, but through a generic rebuild rather than the exact writer.
    REBUILD = "rebuild"
    #: Possible in principle, unproven in practice; refused rather than guessed.
    UNPROVEN = "unproven"
    #: Cannot be authored at all for this combination.
    BLOCKED = "blocked"
    #: The format is readable but this build never writes it.
    READ_ONLY = "read_only"


class MeshOutputPolicy(str, Enum):
    """What kind of output the active editor session is allowed to produce."""

    EXACT_GAME_ASSET = "exact_game_asset"
    REPLACEMENT_GAME_ASSET = "replacement_game_asset"
    FREE_EDIT = "free_edit_rebuild"
    READ_ONLY = "read_only"


AUTHORABLE_SUPPORT = frozenset({AuthoringSupport.EXACT, AuthoringSupport.REBUILD})


@dataclass(frozen=True, slots=True)
class AuthoringCapability:
    """One answer, with the reason a refusal has to carry."""

    support: AuthoringSupport
    reason: str = ""
    detail: str = ""

    @property
    def authorable(self) -> bool:
        return self.support in AUTHORABLE_SUPPORT

    @property
    def message(self) -> str:
        """Reason and detail as sentences, or "" without either."""
        return ". ".join(part for part in (self.reason.strip(), self.detail.strip()) if part)

    def as_payload(self) -> dict[str, object]:
        return {
            "support": self.support.value,
            "authorable": bool(self.authorable),
            "reason": str(self.reason or ""),
            "detail": str(self.detail or ""),
        }


@dataclass(frozen=True, slots=True)
class MeshOutputPolicyState:
    """Session output truth, separate from the final writer/validator verdict."""

    mesh_format: str
    lod_index: int
    policy: MeshOutputPolicy
    output_destination: str
    destination_ready: bool
    output_capability: AuthoringCapability
    exact_write_status: AuthoringSupport

    @property
    def authoring_enabled(self) -> bool:
        return bool(self.output_capability.authorable)

    @property
    def reason(self) -> str:
        return self.output_capability.message

    def as_payload(self) -> dict[str, object]:
        return {
            "mesh_format": self.mesh_format,
            "lod_index": self.lod_index,
            "output_policy": self.policy.value,
            "output_destination": self.output_destination,
            "destination_ready": self.destination_ready,
            "authoring_enabled": self.authoring_enabled,
            "exact_write_status": self.exact_write_status.value,
            "output_capability": self.output_capability.as_payload(),
            "reason": self.reason,
        }


#: Formats this build can author geometry into, and the one it cannot.
AUTHORABLE_MESH_FORMATS = frozenset({"pac", "pam", "pamlod"})
READ_ONLY_MESH_FORMATS = frozenset({"meshinfo"})
FREE_EDIT_WORKING_MESH_FORMATS = frozenset({"obj", "fbx", "dae", "gltf", "glb"})

#: The LOD the exact topology path is proven on.
PROVEN_AUTHORING_LOD = 0


def normalize_mesh_format(value: object) -> str:
    text = str(value or "").strip().lower().lstrip(".")
    return text


#: The second half of every refusal of a command that adds, removes or reorders geometry.
NO_EXACT_ROUTE_DETAIL = (
    "It adds, removes or reorders vertices or faces, and this output keeps them as they are. "
    "Free Edit, under Output, saves such changes in a new OBJ package."
)

_UNSUPPORTED_FORMAT = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "Unsupported mesh format",
    "CDMW edits .pac, .pam and .pamlod models.",
)

_READ_ONLY_FORMAT = AuthoringCapability(
    AuthoringSupport.READ_ONLY,
    "This format is read-only",
    "CDMW can show .meshinfo files, but not write them.",
)

_UNPROVEN_LOD = AuthoringCapability(
    AuthoringSupport.UNPROVEN,
    "Only the full-detail model can be edited",
    "The simpler models shown at a distance (LOD1 and above) are copied unchanged.",
)

_FREE_EDIT_DESTINATION_REQUIRED = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "Choose a folder for Free Edit first",
    "Free Edit saves a new OBJ package there and never changes the opened file.",
)

_FREE_EDIT_REBUILD = AuthoringCapability(
    AuthoringSupport.REBUILD,
    "",
    "The edit is saved as a new OBJ package, not as a game file.",
)

#: Topology operations, and what the exact PAC LOD0 writer can do with each.
#:
#: Face deletion derives no new vertices, so every surviving record is carried
#: through byte for byte and it is exact wherever the contract holds. Loop Cut
#: and midpoint Subdivide derive new vertices, and a derived record is only
#: admissible when every parent agrees on every protected byte -- measured at
#: 0.0072% of 151,927 unique LOD0 edges across twelve shipped PACs, so in
#: practice they are blocked on stock geometry rather than merely uncommon.
_TOPOLOGY_CAPABILITY: dict[str, AuthoringCapability] = {
    TOPOLOGY_OPERATION_DELETE_FACES: AuthoringCapability(AuthoringSupport.EXACT),
    TOPOLOGY_OPERATION_REMOVE_DOUBLES: AuthoringCapability(AuthoringSupport.EXACT),
    TOPOLOGY_OPERATION_LOOP_CUT: AuthoringCapability(
        AuthoringSupport.UNPROVEN,
        "Loop Cut cannot be saved in this file",
        NO_EXACT_ROUTE_DETAIL,
    ),
    TOPOLOGY_OPERATION_SUBDIVIDE_MIDPOINT: AuthoringCapability(
        AuthoringSupport.UNPROVEN,
        "Subdivide cannot be saved in this file",
        NO_EXACT_ROUTE_DETAIL,
    ),
}

#: Implemented editor actions that the exact writer cannot publish. Some stay
#: hidden because they can never become available in an exact session; others
#: remain visible for imported working meshes and must be disabled with their
#: reason when an exact output is active.
_BLOCKED_EXACT_AUTHORING_ACTIONS: dict[str, str] = {
    "dissolve": "Dissolve cannot be saved in this file",
    "split": "Split cannot be saved in this file",
    "mirror": "Mirror cannot be saved in this file",
    "delete_loose_vertices": "Delete Loose Vertices cannot be saved in this file",
    "compact_orphans": "Compact Orphans cannot be saved in this file",
    "fix_winding": "Repair Winding cannot be saved in this file",
    "fill_holes": "Fill Holes cannot be saved in this file",
    "uv_auto_unwrap": "Auto Unwrap can split vertices, so it cannot be saved in this file",
    "edge_split": "Edge Split cannot be saved in this file",
    "bridge": "Bridge cannot be saved in this file",
    "extrude": "Extrude cannot be saved in this file",
    "inset": "Inset cannot be saved in this file",
    "merge": "Merge cannot be saved in this file",
    "weld": "Weld cannot be saved in this file",
    "fill": "Fill cannot be saved in this file",
    "copy": "Copy cannot be saved in this file",
    "paste": "Paste cannot be saved in this file",
    "layer_delete": "Layer Delete cannot be saved in this file",
    "duplicate": "Duplicate cannot be saved in this file",
    "separate": "Create Part cannot be saved in this file",
    "refine_smooth": "Refine Smooth cannot be saved in this file",
}

#: These actions have executable native/service/history coverage and can be
#: published by the Free Edit OBJ package route. Keeping this explicit prevents
#: an action descriptor from becoming a user promise by merely existing.
FREE_EDIT_PROVEN_ACTIONS = frozenset(
    {
        "delete",
        "dissolve",
        "subdivide",
        "refine_smooth",
        "split",
        "separate",
        "duplicate",
        "copy",
        "paste",
        "layer_delete",
        "mirror",
        "extrude",
        "inset",
        "loop_cut",
        "edge_split",
        "merge",
        "weld",
        "bridge",
        "fill",
        "remove_doubles",
        "delete_loose_vertices",
        "compact_orphans",
        "fix_winding",
        "fill_holes",
        "recalculate_normals",
        "generate_tangents",
        "flip_normals",
        "sharpen_normals",
        "soften_normals",
        "weighted_normals",
        "copy_normals",
        "uv_transform",
        "uv_flip_u",
        "uv_flip_v",
        "uv_rotate_90",
        "uv_island_transform",
        "uv_normalize",
        "uv_align_u",
        "uv_align_v",
        "uv_planar_project",
        "uv_box_project",
        "uv_cylindrical_project",
        "uv_auto_unwrap",
        "uv_pack",
        "uv_snap_grid",
        "uv_snap_pixels",
    }
)

#: Changes an item set can write that one Exact file cannot: a part whose new
#: vertices or faces the exact writer refuses is rebuilt from its own original
#: records, inside its own PAC (``cdmw.services.mesh_item_set_rebuild``).
ITEM_SET_REBUILD_ACTIONS = frozenset(
    {
        "delete",
        "dissolve",
        "subdivide",
        "refine_smooth",
        "split",
        "separate",
        "duplicate",
        "mirror",
        "extrude",
        "inset",
        "loop_cut",
        "edge_split",
        "merge",
        "weld",
        "bridge",
        "fill",
        "remove_doubles",
        "delete_loose_vertices",
        "compact_orphans",
        "fix_winding",
        "fill_holes",
        "flip_normals",
        "uv_auto_unwrap",
    }
)

#: Where CDMW does not rebuild a PAM or PAMLOD (``mesh_single_file_rebuild``), their exact
#: writers keep the source face list, so Face Delete is PAC only there.
_STATIC_TOPOLOGY_BLOCKED = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "Deleted faces cannot be saved in this file",
    NO_EXACT_ROUTE_DETAIL,
)

_FLIP_NORMALS_BLOCKED = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "Flip Normals cannot be saved in this file",
    NO_EXACT_ROUTE_DETAIL,
)

#: Actions refused only under Exact output: key -> (formats or None for all, capability).
_EXACT_ONLY_BLOCKED_ACTIONS: dict[str, tuple[frozenset[str] | None, AuthoringCapability]] = {
    "flip_normals": (None, _FLIP_NORMALS_BLOCKED),
    "delete": (frozenset({"pam", "pamlod"}), _STATIC_TOPOLOGY_BLOCKED),
}

#: Normal and tangent tools. PAM and PAMLOD store neither channel: the writer
#: keeps positions and UVs, and normals are computed from the faces when the
#: file is read, so these tools would report a change the file never gets.
STATIC_NORMAL_ACTIONS = frozenset(
    {
        "recalculate_normals",
        "generate_tangents",
        "sharpen_normals",
        "soften_normals",
        "weighted_normals",
        "copy_normals",
    }
)
STATIC_MESH_FORMATS = frozenset({"pam", "pamlod"})

_STATIC_NORMALS_NOT_STORED = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "PAM and PAMLOD files store no normals or tangents",
    "The game computes them from the faces, so a normal or tangent edit would change nothing in the file.",
)


def geometry_authoring_capability(
    mesh_format: object,
    *,
    lod_index: int = PROVEN_AUTHORING_LOD,
) -> AuthoringCapability:
    """Whether geometry can be authored into this format and LOD at all.

    Answers before the operation is chosen, because a format or LOD that cannot
    be written makes every operation moot.
    """

    normalized = normalize_mesh_format(mesh_format)
    if normalized in READ_ONLY_MESH_FORMATS:
        return _READ_ONLY_FORMAT
    if normalized not in AUTHORABLE_MESH_FORMATS:
        return _UNSUPPORTED_FORMAT
    if int(lod_index) != PROVEN_AUTHORING_LOD:
        return _UNPROVEN_LOD
    return AuthoringCapability(AuthoringSupport.EXACT)


def topology_authoring_capability(
    mesh_format: object,
    *,
    lod_index: int = PROVEN_AUTHORING_LOD,
    topology_operation: object = None,
) -> AuthoringCapability:
    """Whether a topology-changing operation can be authored exactly.

    ``topology_operation`` is the stable contract name, not the UI action key.
    Passing ``None`` asks about a geometry-only edit, which changes no topology
    and is answered by the format and LOD alone.
    """

    geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
    if not geometry.authorable:
        return geometry
    if topology_operation is None:
        return geometry
    name = str(topology_operation or "").strip()
    if name == TOPOLOGY_OPERATION_REMOVE_DOUBLES and normalize_mesh_format(mesh_format) != "pac":
        return AuthoringCapability(
            AuthoringSupport.BLOCKED, "Remove Doubles cannot be saved in this file", NO_EXACT_ROUTE_DETAIL,
        )
    capability = _TOPOLOGY_CAPABILITY.get(name)
    if capability is not None:
        return capability
    return AuthoringCapability(
        AuthoringSupport.BLOCKED,
        f"{name or 'This command'} cannot be saved in this file",
        NO_EXACT_ROUTE_DETAIL,
    )


def action_authoring_capability(
    action_key: object,
    *,
    mesh_format: object = "pac",
    lod_index: int = PROVEN_AUTHORING_LOD,
    output_policy: MeshOutputPolicy | str = MeshOutputPolicy.EXACT_GAME_ASSET,
    free_edit_destination_ready: bool = False,
    native_capabilities: object | None = None,
) -> AuthoringCapability | None:
    """The capability for an authoring-sensitive native editor action.

    Topology and topology-capable actions always return a result, including the
    exact Face Delete route. ``None`` is reserved for controls and same-count
    edits whose format/session validation remains authoritative elsewhere.
    """

    key = str(action_key or "").strip().lower()
    normalized_format = normalize_mesh_format(mesh_format)
    try:
        policy = MeshOutputPolicy(str(getattr(output_policy, "value", output_policy) or ""))
    except ValueError:
        policy = MeshOutputPolicy.READ_ONLY
    if policy is MeshOutputPolicy.READ_ONLY:
        return geometry_authoring_capability("meshinfo", lod_index=lod_index)
    if policy is MeshOutputPolicy.FREE_EDIT and normalized_format not in (
        AUTHORABLE_MESH_FORMATS | FREE_EDIT_WORKING_MESH_FORMATS
    ):
        return geometry_authoring_capability(normalized_format, lod_index=lod_index)
    if policy is MeshOutputPolicy.FREE_EDIT:
        if key not in FREE_EDIT_PROVEN_ACTIONS:
            return None
        if not free_edit_destination_ready:
            return _FREE_EDIT_DESTINATION_REQUIRED
        if native_capabilities is not None:
            try:
                available = {str(value or "").strip().lower() for value in native_capabilities}
            except TypeError:
                available = set()
            if key not in available:
                return AuthoringCapability(
                    AuthoringSupport.BLOCKED,
                    f"{key.replace('_', ' ').title()} is unavailable in the resident native editor",
                    "The action remains hidden until the active renderer advertises it.",
                )
        return _FREE_EDIT_REBUILD
    from cdmw.domain.mesh.topology import TOPOLOGY_OPERATION_BY_NATIVE_ACTION

    operation = TOPOLOGY_OPERATION_BY_NATIVE_ACTION.get(key)
    reason = _BLOCKED_EXACT_AUTHORING_ACTIONS.get(key)
    if key in STATIC_NORMAL_ACTIONS and normalized_format in STATIC_MESH_FORMATS:
        geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
        return geometry if not geometry.authorable else _STATIC_NORMALS_NOT_STORED
    if policy is MeshOutputPolicy.EXACT_GAME_ASSET:
        # Import Replacement rebuilds the Part, so these stay open there; the
        # exact writer keeps the source faces and their winding.
        exact_only = _EXACT_ONLY_BLOCKED_ACTIONS.get(key)
        if exact_only is not None and (exact_only[0] is None or normalized_format in exact_only[0]):
            geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
            return geometry if not geometry.authorable else exact_only[1]
    if operation is None and reason is None:
        return None
    geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
    if not geometry.authorable:
        return geometry
    if reason is not None:
        return AuthoringCapability(AuthoringSupport.BLOCKED, reason, NO_EXACT_ROUTE_DETAIL)
    return topology_authoring_capability(mesh_format, lod_index=lod_index, topology_operation=operation)


def output_policy_state(
    mesh_format: object,
    *,
    lod_index: int = PROVEN_AUTHORING_LOD,
    requested_policy: MeshOutputPolicy | str | None = None,
    output_destination: object = "",
    destination_ready: bool = False,
) -> MeshOutputPolicyState:
    """Resolve explicit session policy without mutating geometry or writing output."""

    normalized = normalize_mesh_format(mesh_format)
    if requested_policy is None:
        if normalized in AUTHORABLE_MESH_FORMATS:
            policy = MeshOutputPolicy.EXACT_GAME_ASSET
        elif normalized in FREE_EDIT_WORKING_MESH_FORMATS:
            policy = MeshOutputPolicy.FREE_EDIT
        else:
            policy = MeshOutputPolicy.READ_ONLY
    else:
        try:
            policy = MeshOutputPolicy(str(getattr(requested_policy, "value", requested_policy) or ""))
        except ValueError:
            policy = MeshOutputPolicy.READ_ONLY

    destination = str(output_destination or "").strip()
    if policy is MeshOutputPolicy.REPLACEMENT_GAME_ASSET:
        capability = geometry_authoring_capability(normalized, lod_index=lod_index)
        if capability.support is AuthoringSupport.EXACT:
            return MeshOutputPolicyState(
                normalized, int(lod_index), policy, "", False,
                AuthoringCapability(AuthoringSupport.REBUILD, "", "Prepared archive replacement output"),
                AuthoringSupport.REBUILD,
            )
        policy = MeshOutputPolicy.READ_ONLY
    if policy is MeshOutputPolicy.EXACT_GAME_ASSET:
        capability = geometry_authoring_capability(normalized, lod_index=lod_index)
        if capability.support not in {AuthoringSupport.EXACT, AuthoringSupport.UNPROVEN}:
            policy = MeshOutputPolicy.READ_ONLY
        else:
            return MeshOutputPolicyState(
                normalized,
                int(lod_index),
                policy,
                "",
                False,
                capability,
                capability.support,
            )
    if policy is MeshOutputPolicy.FREE_EDIT and normalized not in (
        AUTHORABLE_MESH_FORMATS | FREE_EDIT_WORKING_MESH_FORMATS
    ):
        policy = MeshOutputPolicy.READ_ONLY
    if policy is MeshOutputPolicy.FREE_EDIT:
        capability = _FREE_EDIT_REBUILD if destination_ready and destination else _FREE_EDIT_DESTINATION_REQUIRED
        return MeshOutputPolicyState(
            normalized,
            int(lod_index),
            policy,
            destination,
            bool(destination_ready and destination),
            capability,
            AuthoringSupport.REBUILD,
        )
    read_only = geometry_authoring_capability(normalized, lod_index=lod_index)
    if read_only.support not in {AuthoringSupport.READ_ONLY, AuthoringSupport.BLOCKED}:
        read_only = AuthoringCapability(
            AuthoringSupport.READ_ONLY,
            "This session is read-only",
            "Selection, inspection, comparison, and safe export remain available.",
        )
    return MeshOutputPolicyState(
        normalized,
        int(lod_index),
        MeshOutputPolicy.READ_ONLY,
        "",
        False,
        read_only,
        read_only.support,
    )


#: Geometry Layer actions the exact PAC LOD0 writer can publish: at output each
#: pasted copy folds into the game Part whose records it copies. Only the Rust
#: editor's Layers panel offers this route; the action bar keeps them blocked.
EXACT_LAYER_FOLD_ACTIONS = frozenset({"copy", "paste", "layer_delete"})

_LAYER_FOLD_PAC_ONLY = AuthoringCapability(
    AuthoringSupport.BLOCKED,
    "Pasted layers cannot be saved in this file",
    NO_EXACT_ROUTE_DETAIL,
)


def geometry_layer_authoring_capability(
    action_key: object,
    *,
    mesh_format: object = "pac",
    lod_index: int = PROVEN_AUTHORING_LOD,
    output_policy: MeshOutputPolicy | str = MeshOutputPolicy.EXACT_GAME_ASSET,
    free_edit_destination_ready: bool = False,
    rebuilds_parts: bool = False,
) -> AuthoringCapability | None:
    """Like :func:`action_authoring_capability`, with Exact layer folding.

    ``rebuilds_parts`` says that the session writes a changed part of its file again.
    """

    key = str(action_key or "").strip().lower()
    try:
        policy = MeshOutputPolicy(str(getattr(output_policy, "value", output_policy) or ""))
    except ValueError:
        policy = MeshOutputPolicy.READ_ONLY
    if policy is MeshOutputPolicy.EXACT_GAME_ASSET and key in EXACT_LAYER_FOLD_ACTIONS:
        geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
        if not geometry.authorable:
            return geometry
        if normalize_mesh_format(mesh_format) != "pac" and not rebuilds_parts:
            return _LAYER_FOLD_PAC_ONLY
        return AuthoringCapability(AuthoringSupport.EXACT)
    return action_authoring_capability(
        key,
        mesh_format=mesh_format,
        lod_index=lod_index,
        output_policy=policy,
        free_edit_destination_ready=free_edit_destination_ready,
    )


def capability_matrix(mesh_format: object, *, lod_index: int = PROVEN_AUTHORING_LOD) -> dict[str, object]:
    """One structure a capability panel can render at session start."""

    geometry = geometry_authoring_capability(mesh_format, lod_index=lod_index)
    return {
        "format": normalize_mesh_format(mesh_format),
        "lod_index": int(lod_index),
        "geometry": geometry.as_payload(),
        "topology_operations": {
            operation: topology_authoring_capability(
                mesh_format,
                lod_index=lod_index,
                topology_operation=operation,
            ).as_payload()
            for operation in sorted(_TOPOLOGY_CAPABILITY)
        },
        "blocked_actions": {
            key: action_authoring_capability(
                key,
                mesh_format=mesh_format,
                lod_index=lod_index,
            ).as_payload()
            for key in sorted(_BLOCKED_EXACT_AUTHORING_ACTIONS)
        },
    }


__all__ = [
    "AUTHORABLE_MESH_FORMATS",
    "AUTHORABLE_SUPPORT",
    "EXACT_LAYER_FOLD_ACTIONS",
    "FREE_EDIT_PROVEN_ACTIONS",
    "FREE_EDIT_WORKING_MESH_FORMATS",
    "PROVEN_AUTHORING_LOD",
    "READ_ONLY_MESH_FORMATS",
    "AuthoringCapability",
    "AuthoringSupport",
    "MeshOutputPolicy",
    "MeshOutputPolicyState",
    "action_authoring_capability",
    "capability_matrix",
    "geometry_authoring_capability",
    "geometry_layer_authoring_capability",
    "normalize_mesh_format",
    "output_policy_state",
    "topology_authoring_capability",
]
