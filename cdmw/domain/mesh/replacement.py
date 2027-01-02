"""Immutable output intent for the optional archive replacement workflow.

Editable parts keep their geometry. Inclusion is interpreted only by the
replacement writer; it has no relationship to viewport visibility.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import TYPE_CHECKING
from .cloth import PacClothRule
from .cloth_guides import PacClothGuideRule
from .collision_volumes import CollisionVolumeEdit
from .jiggle import PacJiggleRule
from .physics_profile import PacPhysicsProfileRule
from .emission import EmissionChoice
from .shader_controls import ShaderControls

if TYPE_CHECKING:
    from cdmw.modding.mesh_neutral_appearance import NeutralMeshAppearance
    from cdmw.modding.pac_palette_extension import PacPaletteExtension
    from cdmw.modding.pac_part_extension import PacPartExtension


@dataclass(frozen=True, slots=True)
class ExistingGameMaterialRef:
    """Reference to a donor game `.pac_xml` / `.pami` material wrapper."""

    source_mesh_path: str
    sidecar_path: str
    wrapper_name: str
    shader: str = ""
    auto_detected: bool = False
    display_label: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "source_mesh_path": self.source_mesh_path,
            "sidecar_path": self.sidecar_path,
            "wrapper_name": self.wrapper_name,
            "shader": self.shader,
            "auto_detected": bool(self.auto_detected),
            "display_label": self.display_label,
        }

    @classmethod
    def from_dict(cls, payload: object) -> ExistingGameMaterialRef:
        if not isinstance(payload, dict):
            raise ValueError("Invalid existing game material reference.")
        source_mesh_path = str(payload.get("source_mesh_path", "") or "").strip()
        sidecar_path = str(payload.get("sidecar_path", "") or "").strip()
        wrapper_name = str(payload.get("wrapper_name", "") or "").strip()
        if not sidecar_path or not wrapper_name:
            raise ValueError("Existing game material reference requires a sidecar path and wrapper name.")
        return cls(
            source_mesh_path=source_mesh_path,
            sidecar_path=sidecar_path,
            wrapper_name=wrapper_name,
            shader=str(payload.get("shader", "") or "").strip(),
            auto_detected=bool(payload.get("auto_detected", False)),
            display_label=str(payload.get("display_label", "") or "").strip(),
        )


@dataclass(frozen=True, slots=True)
class ReplacementFile:
    path: str
    data: bytes
    # Archive location, when this file replaces an existing archive member.
    archive_location: tuple[str, str, int, int, int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class ExistingMaterialTexture(ReplacementFile):
    # The editor asks for its material key on every command. Hash large game
    # maps once as they enter the session, not on each geometry operation.
    digest: bytes = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "digest", hashlib.sha256(self.data).digest())


#: For each vertex, the earlier vertices it is a copy or a blend of, and their weights.
VertexSources = tuple[tuple[tuple[int, float], ...], ...]


@dataclass(frozen=True, slots=True)
class ReplacementPart:
    part_id: str
    target_index: int
    source_part_ids: tuple[str, ...] = ()
    included: bool = True
    material_choice: str = "original"
    source_label: str = ""
    import_positions: tuple[tuple[float, float, float], ...] = ()
    # None identifies older drafts that did not retain the imported normal frame.
    import_normals: tuple[tuple[float, float, float], ...] | None = None
    cloth: PacClothRule | None = None
    jiggle: PacJiggleRule | None = None
    physics_profiles: tuple[PacPhysicsProfileRule, ...] = ()
    translucency: tuple[float, float] | None = None
    cloth_guides: PacClothGuideRule | None = None
    translucency_surface: tuple[float | None, float | None] | None = None
    emission: EmissionChoice | None = None
    shader_controls: ShaderControls | None = None
    # Retained original LOD0 triangle IDs; applied only to the exported PAC.
    excluded_island_faces: tuple[int, ...] = ()
    # Edited RGB of colour rows the part's PAC material already has, as
    # ((parameter, "#RRGGBB"), ...) sorted by name; each row keeps its alpha.
    material_colours: tuple[tuple[str, str], ...] = ()
    existing_material: ExistingGameMaterialRef | None = None
    # Reproject the original PAC's render bindings onto an imported part at each LOD.
    transfer_cloth: bool = False
    # How many leading vertices were the part's own when geometry was joined onto it (Add
    # to this part, Combine parts). Only those follow the original cloth. 0: nothing joined.
    kept_vertices: int = 0
    # One byte per original vertex whose returned position was reskinned by
    # the glTF importer. Cloth projection alone uses the original position.
    cloth_rest_mask: bytes = b""
    # Set once an edit added or removed vertices of a part with ``transfer_cloth``: the
    # vertices of ``import_positions`` that each vertex was made of, with their weights.
    vertex_sources: VertexSources = ()
    # Set once an edit added or removed vertices: ``import_positions`` no longer names the
    # part's vertices by place, also when a later edit brings the count back.
    vertices_renumbered: bool = False

    def cloth_rest_mask_matches_import(self, neutral_appearance) -> bool:
        """A rest mask covers only the part's own vertices, never a joined suffix."""
        count = len(self.import_positions)
        return (neutral_appearance is None and self.transfer_cloth is True
                and bool(self.source_part_ids) and self.cloth_guides is None
                and type(self.kept_vertices) is int and 0 <= self.kept_vertices <= count
                and isinstance(self.cloth_rest_mask, bytes)
                and 0 < len(self.cloth_rest_mask) == (self.kept_vertices or count)
                and set(self.cloth_rest_mask) <= {0, 1})


@dataclass(frozen=True, slots=True)
class MeshReplacementState:
    target_path: str
    target_sha256: str
    parts: tuple[ReplacementPart, ...]
    revision: int = 0
    target_location: tuple[str, str, int, int, int, int, int] | None = None
    dependencies: tuple[ReplacementFile, ...] = ()
    companion_files: tuple[ReplacementFile, ...] = ()
    # Present only after explicit experimental opt-in. Drafts retain the exact
    # display transform; the shadow edits neutral coordinates, Finish stores source.
    neutral_appearance: NeutralMeshAppearance | None = None
    neutral_coordinates: bool = False
    # Explicit experimental cloth-contact capsules on rigid weapon parts.
    weapon_collisions: bool = False
    # File-level experiment only, pending current-game consumer qualification.
    palette_extension: PacPaletteExtension | None = None
    # Explicit resize/move/copy/remove of the PAC's own collision volumes and of
    # body/head PABV sets, one edit per source. A PABV's source bytes are kept in
    # dependencies under its archive path.
    collision_edits: tuple[CollisionVolumeEdit, ...] = ()
    # Parts the game's file does not have, behind its own. The session's source bytes and
    # base mesh hold them too; ``target_sha256`` stays the game file's.
    part_extension: PacPartExtension | None = None
    # Read-only game DDS used by the transplanted wrappers. Never package these as edits.
    existing_material_textures: tuple[ExistingMaterialTexture, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self):
        if type(self.weapon_collisions) is not bool:
            raise ValueError("Weapon collision authoring must be explicitly enabled or disabled.")
        if (not isinstance(self.collision_edits, tuple)
                or any(not isinstance(edit, CollisionVolumeEdit) for edit in self.collision_edits)
                or len({edit.source.casefold() for edit in self.collision_edits}) != len(self.collision_edits)
                or len(self.collision_edits) > 8):
            raise ValueError("Collision volume edits must name each source once.")

    @property
    def base_sha256(self) -> str:
        """The digest of the source bytes every part's ``target_index`` counts in."""
        return self.target_sha256 if self.part_extension is None else self.part_extension.result_sha256

    def has_mesh_replacement(self) -> bool:
        """Whether this state modifies mesh geometry/inclusion/materials beyond standalone appearance tweaks."""
        if self.palette_extension is not None or self.part_extension is not None:
            return True
        return any(
            bool(
                part.source_part_ids
                or part.import_positions
                or part.excluded_island_faces
                or not part.included
                or str(part.material_choice or "original") != "original"
            )
            for part in self.parts
        )


PART_ID_ATTRIBUTE = "_cdmw_replacement_part_id"
REPLACEMENT_POLICY = "replacement_game_asset"


def bound_part_indices(mesh, state: MeshReplacementState) -> dict[str, int]:
    """Resolve stable identities, refusing a lost/duplicated identity."""
    actual = [str(getattr(part, PART_ID_ATTRIBUTE, "")) for part in mesh.submeshes]
    expected = {part.part_id for part in state.parts}
    if len(actual) != len(expected) or len(set(actual)) != len(actual) or set(actual) != expected:
        raise ValueError("Replacement part identities changed. Undo the part operation before exporting.")
    return {part_id: index for index, part_id in enumerate(actual)}
