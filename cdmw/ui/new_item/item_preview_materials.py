"""Placement-scene composition and progressive material upgrades for New Item preview."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from cdmw.domain.cancellation import RunCancelled
from cdmw.services.mesh_workflow_service import ParsedMesh
from cdmw.ui.new_item.model_import import ModelPlacement, mesh_bounds

__all__ = [
    "PlacedCharacter",
    "PlacementScene",
    "flat_preview_normal_axis",
    "upgrade_item_preview_package_materials",
]


#: The body's colour: a light neutral, so that the hand stands out from the handle and the floor.
CHARACTER_TINT = (0.46, 0.48, 0.52)


@dataclass(frozen=True)
class PlacedCharacter:
    """The character around the item, in the item's own axes.

    ``upright_turn`` is the 3x3 that stands the scene up for the view. A weapon's own axes lay
    its bearer on their side. Worn items share the body's upright axes and have none.
    The first ``body_parts`` submeshes are the body itself; installed garments follow them.
    """

    mesh: Any
    body_parts: int
    upright_turn: Optional[tuple] = None


def tint_character(mesh: Any) -> Any:
    """Colour the bare body, which carries no textures of its own."""

    for submesh in tuple(getattr(mesh, "submeshes", ()) or ()):
        submesh.preview_color = CHARACTER_TINT
        submesh.preview_double_sided = True
        submesh.preview_native_material_overrides = {
            "base_tint_strength": 1.0,
            "texture_tint": CHARACTER_TINT,
            "roughness": 0.85,
            "metalness": 0.0,
            "double_sided": True,
        }
    return mesh


@dataclass
class PlacementScene:
    """Reference, editable, and optional character roles for the resident viewport."""

    template: Any
    model: Any
    placement: ModelPlacement = field(default_factory=ModelPlacement)
    model_bounds: Any = None
    model_origin: Any = None
    character: Any = None
    body_parts: int = 0
    upright_turn: Optional[tuple] = None

    def __post_init__(self) -> None:
        if isinstance(self.character, PlacedCharacter):
            self.body_parts = self.character.body_parts
            self.upright_turn = self.character.upright_turn
            self.character = self.character.mesh


def placement_package_scene(item: PlacementScene, model_mesh, template_mesh, character_mesh) -> dict:
    """The reference, camera and character arguments every placement package shares."""

    from cdmw.services.mesh_rust_preview_package import semantic_initial_view

    bounds = mesh_bounds(template_mesh if template_mesh is not None else model_mesh)
    arguments = {
        "reference_mesh": placement_reference_mesh(template_mesh, character_mesh),
        "initial_view": semantic_initial_view(bounds, "grounded"),
    }
    if character_mesh is not None and item.body_parts:
        first = len(tuple(template_mesh.submeshes or ())) if template_mesh is not None else 0
        arguments["character_submeshes"] = tuple(range(first, first + item.body_parts))
        if item.upright_turn is not None:
            arguments["character_upright_turn"] = item.upright_turn
            arguments["initial_view"] = held_item_view(bounds, mesh_bounds(character_mesh), item.upright_turn)
    return arguments


def held_item_view(item_bounds: Any, character_bounds: Any, upright_turn: Any) -> dict:
    """Look at a held item from beside its bearer, along the side that shows most of its length."""

    from cdmw.services.effect_character_reference import rotate_point

    def center(bounds):
        low, high = bounds
        return rotate_point([(float(low[axis]) + float(high[axis])) * 0.5 for axis in range(3)], upright_turn)

    def level(x: float, z: float) -> tuple:
        length = math.hypot(x, z)
        return (x / length, z / length) if length > 1e-6 else (0.0, -1.0)

    # The hand is at zero, so the item's centre is also the way its blade points.
    along = center(item_bounds)
    body = center(character_bounds)
    reach = math.hypot(along[0], along[2])
    # The characters face -Z. The camera stands before them, on the side of the hand.
    outward = level(-body[0], -body[2])
    toward = level(outward[0], outward[1] - 1.0)
    best, eye = -math.inf, toward
    for step in range(-5, 6):
        angle = math.radians(15.0 * step)
        candidate = (toward[0] * math.cos(angle) - toward[1] * math.sin(angle),
                     toward[0] * math.sin(angle) + toward[1] * math.cos(angle))
        shown = abs(along[0] * candidate[1] - along[2] * candidate[0]) / reach if reach > 1e-6 else 0.0
        score = shown + 0.4 * (candidate[0] * toward[0] + candidate[1] * toward[1])
        if score > best:
            best, eye = score, candidate
    low, high = item_bounds
    return {
        "view_direction": [-eye[0], -0.3, -eye[1]],
        "screen_up_direction": [0.0, 1.0, 0.0],
        "fit_bounds": [[float(value) for value in low], [float(value) for value in high]],
    }


def compose_template_materials(template_build, make_scene, stop_event, token, preview_context):
    """Copy native template materials into the scene before their staging tree closes."""

    def prepared_scene(template):
        # The Python decoder returns ModelPreviewData; appearance edits operate on
        # ParsedMesh. Prepare its texture slots before that conversion, just as the
        # ordinary placement package does, and leave the cached decoder result alone.
        prepared = prepare_preview_model(
            template, render_settings=preview_context.get("render_settings"), stop_event=stop_event,
        )
        return make_scene(as_parsed_mesh(prepared))

    if preview_context.get("native_preview_core_cache_root") is None:
        return prepared_scene(template_build(stop_event))

    from cdmw.services.mesh_dotnet_reference_composite import decode_dotnet_native_preview_package
    from cdmw.ui.new_item.item_preview import build_item_preview_package

    def consume_native_package(package_path):
        template = decode_dotnet_native_preview_package(package_path, cancelled=stop_event.is_set)
        return build_item_preview_package(
            prepared_scene(template),
            token=token,
            output_root=preview_context["output_root"],
            stop_event=stop_event,
            include_material_resources=True,
            render_settings=preview_context.get("render_settings"),
            cache_mode=preview_context.get("cache_mode", "off"),
            fast_package_ready=preview_context.get("fast_package_ready"),
        )

    item = template_build(
        stop_event, **preview_context, consume_native_package=consume_native_package,
    )
    return item if isinstance(item, Path) else prepared_scene(item)


def flat_preview_normal_axis(bounds: Any) -> str:
    """Face the thinnest model axis so placement stays unchanged but reads flat."""

    try:
        low, high = bounds
        extents = tuple(abs(float(high[index]) - float(low[index])) for index in range(3))
    except (IndexError, TypeError, ValueError):
        return "y"
    if not all(math.isfinite(value) for value in extents) or not any(extents):
        return "y"
    # Prefer the conventional front (Z normal) when two axes are equally thin.
    axis = min((2, 0, 1), key=lambda index: extents[index])
    return ("x", "y", "z")[axis]


def as_parsed_mesh(item: Any) -> ParsedMesh:
    if getattr(item, "meshes", None) is not None and not hasattr(item, "submeshes"):
        from cdmw.services.mesh_rust_preview_cache import parsed_mesh_from_model_preview

        return parsed_mesh_from_model_preview(item)
    return item


def placement_reference_mesh(template: Any, character: Any) -> Optional[ParsedMesh]:
    """Merge immutable template and character context into the helper's reference role."""

    meshes = [mesh for mesh in (template, character) if mesh is not None]
    if not meshes:
        return None
    if len(meshes) == 1:
        return meshes[0]
    from cdmw.services.mesh_workflow_service import clone_mesh_for_editing, refresh_mesh_totals

    merged = clone_mesh_for_editing(meshes[0])
    for mesh in meshes[1:]:
        merged.submeshes.extend(clone_mesh_for_editing(mesh).submeshes)
    vertices = [
        vertex
        for submesh in tuple(merged.submeshes or ())
        for vertex in tuple(submesh.vertices or ())
    ]
    if vertices:
        merged.bbox_min = tuple(min(float(vertex[axis]) for vertex in vertices) for axis in range(3))
        merged.bbox_max = tuple(max(float(vertex[axis]) for vertex in vertices) for axis in range(3))
    refresh_mesh_totals(merged)
    return merged


def prepare_preview_model(
    item: Any,
    *,
    render_settings: object | None,
    stop_event: threading.Event,
) -> Any:
    if getattr(item, "meshes", None) is None or hasattr(item, "submeshes"):
        return item
    from cdmw.services.preview_rendering_service import prepare_model_preview

    prepared, _prepared_payload = prepare_model_preview(
        item,
        render_settings=render_settings,
        stop_event=stop_event,
        enable_material_combiner=False,
    )
    return prepared


def upgrade_item_preview_package_materials(
    geometry_package: Path,
    source: Any,
    *,
    output_root: Path,
    stop_event: threading.Event,
    render_settings: object | None = None,
) -> Path:
    """Attach canonical materials to a copied geometry package without re-exporting it."""

    from cdmw.services.mesh_rust_preview_package import build_rust_preview_package

    root = Path(output_root).resolve(strict=False)
    base = Path(geometry_package).resolve(strict=False)
    try:
        relative = base.relative_to(root)
    except ValueError as exc:
        raise ValueError("The progressive geometry package is outside this preview workspace.") from exc
    if len(relative.parts) != 1 or not relative.name.startswith("package_"):
        raise ValueError("The progressive geometry package is not workspace-owned.")
    if stop_event.is_set():
        raise RunCancelled("Item preview material upgrade cancelled.")
    item = source(stop_event) if callable(source) else source
    if not isinstance(item, PlacementScene):
        raise TypeError("A progressive material upgrade requires a placement scene.")
    model = as_parsed_mesh(
        prepare_preview_model(item.model, render_settings=render_settings, stop_event=stop_event)
    )
    template = (
        as_parsed_mesh(
            prepare_preview_model(item.template, render_settings=render_settings, stop_event=stop_event)
        )
        if item.template is not None
        else None
    )
    character = (
        as_parsed_mesh(
            prepare_preview_model(item.character, render_settings=render_settings, stop_event=stop_event)
        )
        if item.character is not None
        else None
    )
    target = root / f"package_{time.time_ns()}_materials"
    package = build_rust_preview_package(
        model,
        output_package_dir=target,
        **placement_package_scene(item, model, template, character),
        comparison_mode="overlay",
        interaction_profile="static_replacement",
        interaction_mode="placement",
        reference_draw="wire",
        grid_normal_axis="y",
        scene_transform=item.placement.build_transform(origin=item.model_origin),
        cancelled=stop_event.is_set,
        include_material_resources=True,
    )
    return Path(package.package_dir)
