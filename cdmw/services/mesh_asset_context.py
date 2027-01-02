"""Immutable source ownership shared by archive Refit and item-set editing."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from uuid import uuid4

from cdmw.modding.mesh_neutral_appearance import NeutralMeshAppearance
from cdmw.services.mesh_service_state import MeshExportSnapshot

ASSET_ATTRIBUTE = "_cdmw_mesh_asset_id"
PART_ATTRIBUTE = "_cdmw_mesh_asset_part_id"
ORIGIN_ATTRIBUTE = "_cdmw_mesh_asset_origin_id"

#: Why Import Replacement and the panels that need one file are closed while a set is open.
ITEM_SET_REASON = ("Open one piece on its own for this. A set opened together offers Material colours, Glow, Include, "
                   "Cloth amount and Jiggle amount.")


@dataclass(frozen=True, slots=True)
class MeshAsset:
    entry: object
    source: MeshExportSnapshot
    part_indices: tuple[int, ...]
    role: str
    preview_lease: object | None = None
    neutral_appearance: NeutralMeshAppearance | None = None
    dependency_context: object | None = None
    _asset_id: str = field(init=False, repr=False)

    def __post_init__(self):
        path = str(getattr(self.entry, "path", "")).replace("\\", "/").casefold()
        digest = hashlib.sha256(getattr(self.source, "original_data", b"")).hexdigest()
        object.__setattr__(self, "_asset_id", hashlib.sha256((path + "\n" + digest).encode()).hexdigest())

    @property
    def asset_id(self) -> str:
        return self._asset_id

    def source_part_id(self, index: int) -> str:
        return f"{self.asset_id}:{index}"


def asset_preview_leases(asset) -> tuple[object, ...]:
    """A set's piece holds a tuple of them, some of it empty; Refit's assets hold one or none."""
    held = getattr(asset, "preview_lease", None)
    return tuple(lease for lease in (held if isinstance(held, (tuple, list)) else (held,)) if lease is not None)


def asset_archive_dependencies(asset):
    """The archive files this asset was opened with, or None for a draft restored from its saved bytes."""
    context = getattr(asset, "dependency_context", None)
    if context is not None:
        return context
    return next((found for lease in asset_preview_leases(asset)
                 if (found := getattr(lease, "archive_dependencies", None)) is not None), None)


@dataclass(frozen=True, slots=True)
class MeshAssetContext:
    assets: tuple[MeshAsset, ...]
    context_id: str = field(default_factory=lambda: uuid4().hex)
    neutral_coordinates: bool = False
    workflow: str = "refit"
    excluded_part_ids: frozenset[str] = frozenset()
    # Material colours of a set's pieces: ((asset_id, folded wrapper name,
    # ((parameter, "#RRGGBB"), ...)), ...), sorted. Each piece's .pac_xml gets them at Build Mod.
    material_colours: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = ()
    # Each edited piece's .pac_xml as the archive had it when its colours were first
    # changed: (asset_id, ArchiveEntry, bytes). Build Mod and drafts need no archive.
    material_colour_files: tuple[tuple[str, object, bytes], ...] = ()
    # Glow of a set's pieces: ((asset_id, folded wrapper name, EmissionChoice), ...).
    emissions: tuple[tuple[str, str, object], ...] = ()
    # Cloth amount and Jiggle amount of a set's parts: ((source part id, PacClothRule or
    # None, PacJiggleRule or None), ...), sorted. Written into each part's own file.
    physics_rules: tuple[tuple[str, object, object], ...] = ()
    # Optional, versioned Morph & Refit records ((key, JSON-ready dict), ...), sorted:
    # jiggle transfer, body hiding and cross-body settings. Drafts without them load
    # unchanged; an older app ignores them.
    refit_extensions: tuple[tuple[str, object], ...] = ()

    def refit_extension(self, key: str):
        return next((value for name, value in self.refit_extensions if name == key), None)

    def with_refit_extension(self, key: str, value) -> "MeshAssetContext":
        from dataclasses import replace

        rows = {name: record for name, record in self.refit_extensions if name != key}
        if value is not None:
            rows[key] = value
        return replace(self, refit_extensions=tuple(sorted(rows.items())))

    @property
    def draft_identity(self) -> str:
        hashes = sorted(hashlib.sha256(asset.source.original_data).hexdigest() for asset in self.assets)
        return hashlib.sha256("\n".join(hashes).encode("ascii")).hexdigest()


def is_item_set(context) -> bool:
    return isinstance(context, MeshAssetContext) and context.workflow == "item_set"


def item_set_bindings(mesh, context):
    """Validate live identities and derive indices; indices never establish ownership."""
    assets = {asset.asset_id: asset for asset in context.assets}
    if not assets or len(assets) != len(context.assets):
        raise ValueError("Item set contains duplicate source files")
    bindings = {key: [] for key in assets}
    seen = set()
    for index, part in enumerate(mesh.submeshes):
        owner = str(getattr(part, ASSET_ATTRIBUTE, ""))
        identity = str(getattr(part, PART_ATTRIBUTE, ""))
        origin = str(getattr(part, ORIGIN_ATTRIBUTE, ""))
        asset = assets.get(owner)
        if asset is None or not identity.startswith(owner + ":") or identity in seen:
            raise ValueError("Item set lost a part's unique source identity")
        origins = {asset.source_part_id(i) for i in range(len(asset.source.mesh.submeshes))}
        if origin not in origins:
            raise ValueError(f"Part does not belong to its source file: {asset.entry.basename}")
        seen.add(identity)
        bindings[owner].append(index)
    for asset in context.assets:
        if not bindings[asset.asset_id] or not any(
                mesh.submeshes[index].vertices and mesh.submeshes[index].faces
                for index in bindings[asset.asset_id]):
            raise ValueError(f"Cannot delete every part of a source file: {asset.entry.basename}")
    return {key: tuple(value) for key, value in bindings.items()}
