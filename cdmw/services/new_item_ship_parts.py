"""Create New Item for ship parts: a shipped DLC ship part as the template of a new one.

A ship part's `_prefabDataList` names only the dummy prefab `cd_t9999_empty` (for its
hull selectors), so Create New Item's model-family route has nothing to copy. A ship
template takes this route instead: the request below becomes a clone in a
`ship_recipe` (:mod:`cdmw.domain.ship_parts.recipe`), which the ship-parts planner
builds with new ItemInfo and GimmickInfo keys for the whole gimmick family. Export is a
DMM mod folder only.

The assembled preview shows what the part looks like: the primary gimmick's root mesh
and every child prefab's mesh at its decoded transform, with the material file that
dresses it. When a child prefab or mesh cannot be read the preview shows the root
alone and says why; missing shipped textures are listed and drawn untextured.

Nothing here has been loaded by the game.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence, Tuple

from cdmw.domain.ship_parts import delivery
from cdmw.domain.ship_parts.catalog import PIPELINE_RIGGED
from cdmw.domain.ship_parts.recipe import (
    MaterialEdit,
    MeshSwap,
    PriceEdit,
    RecipeError,
    ShipPartClone,
    ShipPartEdit,
    ShipRecipe,
    StatEdit,
)

__all__ = [
    "ShipCloneRequest",
    "ShipPreviewPart",
    "ShipPreviewScene",
    "ShipTemplateError",
    "assembled_preview_scene",
    "build_ship_clone",
    "clone_from_request",
    "SHIP_ROUTE_REFUSAL",
    "is_ship_template",
    "refuse_equipment_route",
    "mesh_handoff",
    "ship_preview_mesh",
    "ship_preview_source",
    "ship_template_notes",
    "write_mesh_for_editing",
]


class ShipTemplateError(ValueError):
    """A ship template request that cannot be built; the message is for the user."""


SHIP_ROUTE_REFUSAL = (
    "This template is a DLC ship part. Its model is behind its gimmicks, not its prefab list, so the item "
    "steps would make a copy without a model. Use New ship part... to copy it with its whole gimmick family.")


def refuse_equipment_route(snapshot, item_key) -> None:
    """Raise `NewItemPlanError` for a ship template on the equipment steps' route."""

    from cdmw.services.new_item_planning import NewItemPlanError

    if item_key is not None and is_ship_template(snapshot, int(item_key)):
        raise NewItemPlanError(SHIP_ROUTE_REFUSAL)


def is_ship_template(snapshot, item_key: int) -> bool:
    """True for a template in a ship equipment slot."""

    from cdmw.domain.ship_parts.catalog import is_ship_slot

    try:
        row = snapshot.row(int(item_key))
        return is_ship_slot(snapshot.equip_type_name(row))
    except Exception:  # noqa: BLE001  (a template CDMW cannot read is not a ship template)
        return False


@dataclass(frozen=True)
class ShipCloneRequest:
    """What the user chose for a new ship part in Create New Item.

    `materials` apply to every gimmick variant unless an edit names one; `hulls` are
    extra hulls for the experimental cross-hull unlock and need `cross_hull` set;
    `mesh` replaces one of the template's meshes with a local file.
    """

    template: int
    names: Mapping[str, str]
    descriptions: Mapping[str, str] = field(default_factory=dict)
    stats: Sequence[Tuple[int, int, int]] = ()
    prices: Sequence[Tuple[int, int]] = ()
    materials: Sequence[MaterialEdit] = ()
    meshes: Sequence[MeshSwap] = ()
    hulls: Sequence[str] = ()
    cross_hull: bool = False
    shops: Sequence[str] = ()
    clone_id: str = ""


def clone_from_request(request: ShipCloneRequest) -> ShipPartClone:
    if request.hulls and not request.cross_hull:
        raise ShipTemplateError("Adding hulls is the experimental cross-hull unlock. Turn it on to add hulls.")
    try:
        return ShipPartClone(
            donor=request.template, names=dict(request.names), descriptions=dict(request.descriptions),
            clone_id=request.clone_id,
            edit=ShipPartEdit(stats=tuple(StatEdit(*value) for value in request.stats),
                              prices=tuple(PriceEdit(*value) for value in request.prices),
                              materials=tuple(request.materials), meshes=tuple(request.meshes),
                              hulls=tuple(request.hulls), shops=tuple(request.shops)))
    except RecipeError as exc:
        raise ShipTemplateError(str(exc)) from exc


def ship_template_notes(part) -> Tuple[str, ...]:
    """What the user should know before cloning this part (shown with the template)."""

    notes = [f"{len(part.graph.gimmick_keys)} gimmick variant(s): every one is copied with new keys."]
    if part.pipeline == PIPELINE_RIGGED:
        notes.append("Rigged sail: a replacement mesh must keep the shipped vertex layout, because its cloth and "
                     "collision belong to that topology.")
    if part.graph.missing:
        notes.append(f"{len(part.graph.missing)} texture(s) this part names are not in the game's archives.")
    notes.append("The 3D view shows the part's assembled shape without its textures.")
    notes.append(delivery.EXPERIMENTAL_NOTE)
    return tuple(notes)


def build_ship_clone(source, catalog, request: ShipCloneRequest, *, reserved_keys: Sequence[int] = (),
                     earlier_clones: Mapping[str, Mapping] = (), title: str = "",
                     stop_event: Optional[threading.Event] = None):
    """The ship-parts plan of one new part (no files written)."""

    from cdmw.services.ship_parts_service import ShipPartsError, plan_ship_mod

    clone = clone_from_request(request)
    recipe = ShipRecipe(title=title or clone.names["eng"], clones=(clone,))
    try:
        return plan_ship_mod(source, catalog, recipe, reserved_keys=reserved_keys, earlier_clones=earlier_clones,
                             stop_event=stop_event)
    except ShipPartsError as exc:
        raise ShipTemplateError(str(exc)) from exc


# ----------------------------------------------------------------------------- preview


@dataclass(frozen=True, slots=True)
class ShipPreviewPart:
    """One mesh of the assembled part, placed by its world matrix (row-major 4x4)."""

    mesh: str
    matrix: Tuple[float, ...]
    prefab: str
    sidecar: str = ""
    label: str = ""
    root: bool = False


@dataclass(frozen=True, slots=True)
class ShipPreviewScene:
    item_key: int
    gimmick: int
    parts: Tuple[ShipPreviewPart, ...]
    #: True when only the root is shown because a child could not be read.
    root_only: bool = False
    notes: Tuple[str, ...] = ()
    missing_textures: Tuple[str, ...] = ()

    @property
    def roots(self) -> Tuple[ShipPreviewPart, ...]:
        return tuple(part for part in self.parts if part.root)

    def selectable(self) -> Tuple[Tuple[str, str], ...]:
        """(label, mesh) for the sub-part selector."""

        return tuple((part.label, part.mesh) for part in self.parts)


def _sidecar_for(node, mesh: str) -> str:
    """The material file that dresses `mesh`, as the graph recorded it while walking."""

    return next((sidecar for owned, sidecar in getattr(node, "mesh_materials", ()) if owned == mesh), "")


def assembled_preview_scene(part, has: Callable[[str], bool], *, gimmick: int = 0,
                            stop_event: Optional[threading.Event] = None) -> ShipPreviewScene:
    """The part's meshes at their prefab transforms, or its root alone when a child is unusable.

    Reads nothing: the graph already holds the tree, and `has` only checks that a mesh is
    in the archives, so this is cheap enough for the UI thread. Whether a mesh parses is
    found by :func:`ship_preview_mesh` on the viewport's worker. `gimmick` picks a variant
    (0: the primary gimmick, what the part looks like).
    """

    from cdmw.domain.cancellation import raise_if_cancelled

    graph = part.graph
    keys = graph.gimmick_keys
    chosen = int(gimmick) if gimmick else (keys[0] if keys else 0)
    if chosen and chosen not in keys:
        raise ShipTemplateError(f"Gimmick {gimmick} is not one of this part's variants.")
    node = next((item for item in graph.gimmicks if item.key == chosen), None)
    if node is None or node.root is None:
        return ShipPreviewScene(part.item_key, chosen, (), True, ("This part has no prefab to preview.",))
    nodes = {item.path: item for item in graph.nodes(chosen)}
    placements = graph.placements(chosen)
    unreadable = []
    for prefab in nodes.values():
        if not prefab.exists:
            unreadable.append(f"{prefab.path} is not in the game's archives")
        elif not prefab.walk_complete:
            unreadable.append(f"{prefab.path} could not be decoded to the end ({prefab.note})")
    for mesh, _matrix, _owner in placements:
        raise_if_cancelled(stop_event, "The ship preview was cancelled.")
        if not has(mesh):
            unreadable.append(f"{mesh} is not in the game's archives")
    root_path = node.root.path
    notes = []
    if unreadable:
        placements = tuple(item for item in placements if item[2] == root_path and has(item[0]))
        notes.append("Showing the root alone: " + "; ".join(unreadable[:4])
                     + (f" and {len(unreadable) - 4} more" if len(unreadable) > 4 else "") + ".")
    parts = []
    counts: dict[str, int] = {}
    for mesh, matrix, owner in placements:
        prefab = nodes.get(owner)
        name = mesh.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        counts[name] = counts.get(name, 0) + 1
        label = name if counts[name] == 1 else f"{name} #{counts[name]}"
        parts.append(ShipPreviewPart(mesh, tuple(matrix), owner, _sidecar_for(prefab, mesh) if prefab else "",
                                     label, owner == root_path))
    missing = tuple(path for path in graph.missing if path.endswith(".dds"))
    if missing:
        notes.append(f"{len(missing)} texture(s) this part names are not in the game's archives.")
    return ShipPreviewScene(part.item_key, chosen, tuple(parts), bool(unreadable), tuple(notes), missing)


def mesh_handoff(part, mesh: str, read: Callable[[str], Optional[bytes]]) -> Tuple[str, bytes, str]:
    """(mesh path, bytes, material file) for handing one mesh to the Mesh Editor, 3D PBR Paint or Blender.

    The tools edit a copy; the result comes back as a mesh replacement (`MeshSwap`).
    """

    if mesh not in part.graph.meshes():
        raise ShipTemplateError(f"{mesh} is not one of this part's meshes.")
    data = read(mesh)
    if data is None:
        raise ShipTemplateError(f"{mesh} cannot be read from the game's archives.")
    owner = next((node for node in part.graph.nodes() if mesh in node.meshes), None)
    return mesh, bytes(data), _sidecar_for(owner, mesh) if owner is not None else ""


def _row_vector(matrix: Sequence[float]) -> Tuple[float, ...]:
    """The graph's column-vector matrix (translation at 3, 7, 11) as the viewport's row-vector one."""

    return tuple(float(matrix[col * 4 + row]) for row in range(4) for col in range(4))


def _parse_mesh(path: str, data: bytes):
    from cdmw.modding.mesh_parser import parse_pac, parse_pam

    name = path.rsplit("/", 1)[-1]
    return parse_pac(data, name) if path.endswith(".pac") else parse_pam(data, name)


def ship_preview_mesh(scene: ShipPreviewScene, read: Callable[[str], Optional[bytes]], *,
                      parse: Optional[Callable[[str, bytes], object]] = None,
                      stop_event: Optional[threading.Event] = None) -> Tuple[object, Tuple[str, ...]]:
    """(one mesh holding every part at its place, notes) for the 3D view.

    A part whose mesh does not parse, or whose transform the viewport cannot take (a
    mirrored child), is left out and named; with no root left there is nothing to show.
    """

    from cdmw.domain.cancellation import raise_if_cancelled
    from cdmw.services.new_item_template_model import transform_template_mesh

    parse = parse or _parse_mesh
    placed_meshes, notes = [], list(scene.notes)
    for part in scene.parts:
        raise_if_cancelled(stop_event, "The ship preview was cancelled.")
        data = read(part.mesh)
        try:
            if data is None:
                raise ValueError("it cannot be read")
            mesh = parse(part.mesh, bytes(data))
            if not part.root or any(abs(a - b) > 1e-9 for a, b in zip(part.matrix, (1, 0, 0, 0, 0, 1, 0, 0,
                                                                                     0, 0, 1, 0, 0, 0, 0, 1))):
                mesh = transform_template_mesh(mesh, _row_vector(part.matrix))
        except Exception as exc:  # noqa: BLE001  (one part never hides the rest)
            if part.root:
                raise ShipTemplateError(f"The part's root mesh {part.mesh} cannot be shown: {exc}") from exc
            notes.append(f"Left out {part.label}: {exc}.")
            continue
        placed_meshes.append(mesh)
    if not placed_meshes:
        raise ShipTemplateError("This part has no mesh to show.")
    placed = placed_meshes[0] if len(placed_meshes) == 1 else _merged_many(placed_meshes)
    return placed, tuple(notes)


def _merged_many(meshes: Sequence[object]):
    """Merge multiple placed meshes in a single pass with bounds and totals refreshed."""

    from cdmw.services.mesh_workflow_service import clone_mesh_for_editing, refresh_mesh_totals

    merged = clone_mesh_for_editing(meshes[0])
    for extra in meshes[1:]:
        merged.submeshes.extend(clone_mesh_for_editing(extra).submeshes)
    vertices = [vertex for submesh in tuple(merged.submeshes or ()) for vertex in tuple(submesh.vertices or ())]
    if vertices:
        merged.bbox_min = tuple(min(float(vertex[axis]) for vertex in vertices) for axis in range(3))
        merged.bbox_max = tuple(max(float(vertex[axis]) for vertex in vertices) for axis in range(3))
    refresh_mesh_totals(merged)
    return merged


def _merged(first, second):
    """One mesh holding both meshes' parts, with bounds and totals refreshed."""

    return _merged_many((first, second))


def ship_preview_source(part, read: Callable[[str], Optional[bytes]], *, gimmick: int = 0,
                        has: Optional[Callable[[str], bool]] = None):
    """`(stop_event) -> ParsedMesh` for the viewport's own worker; nothing heavy runs on the caller."""

    exists = has or (lambda path: read(path) is not None)

    def build(stop_event: threading.Event):
        scene = assembled_preview_scene(part, exists, gimmick=gimmick, stop_event=stop_event)
        return ship_preview_mesh(scene, read, stop_event=stop_event)[0]

    return build


def write_mesh_for_editing(part, mesh: str, read: Callable[[str], Optional[bytes]], folder) -> "Path":
    """Write a copy of one mesh, and its material file, into `folder` for the Mesh Editor (run on a worker)."""

    from pathlib import Path

    path, data, sidecar = mesh_handoff(part, mesh, read)
    target_folder = Path(folder)
    target_folder.mkdir(parents=True, exist_ok=True)
    target = target_folder / path.rsplit("/", 1)[-1]
    target.write_bytes(data)
    if sidecar:
        payload = read(sidecar)
        if payload is not None:
            (target_folder / sidecar.rsplit("/", 1)[-1]).write_bytes(payload)
    return target
