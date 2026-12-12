"""An approximate, honest simulation description of a shipped effect for the resident viewport.

The descriptor retains authored timing, forces, curves, particle geometry and material
inputs for the Rust viewport. Supported lightning deformation and static surface
spawning follow decoded shader arithmetic. Target binding, animated surface motion,
particle scheduling and final shading are still limited; diagnostics describe those
boundaries. Previewing edited bytes keeps supported controls consistent with export.

Values come from three places in this order: the effect's embedded override of the
emitter (unnamed inherited entries resolve through their stable collection keys),
the emitter file itself, and the render preset the embedded
emitter names (a blue look edited only the effect's and the emitter's ramps and drew
blue in game, so the preset's material does not win over theirs; its emissive colour
does unless `_overridePresetColor` is set). Curve ids other than 21 have no
name the exe exposes; the ones used here are read by shape: id 2 (one component, rising
then falling) as alpha over life, id 5 (three components, growing from a fraction) as
scale over life. That is a reading, not a fact, and the field docstrings say so.
"""

from __future__ import annotations

import json
import math
import random
import struct
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Callable, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple

from cdmw.core.effect_binary import EffectDocument, ReflectNode, half_floats
from cdmw.core.effect_edit import COLOR_CURVE_ID, TEMPERATURE_BRIGHTNESS, TEMPERATURE_RAMP, EmitterLayout, LookLike
from cdmw.core.effect_edit import curve_id_of, curve_is_removed, parameter_name_of
from cdmw.core.effect_edit import emitter_paths_of as _core_emitter_paths_of
from cdmw.services.effect_secondary_layer import secondary_layer, secondary_note
from cdmw.domain.cancellation import RunCancelled

__all__ = [
    "ALPHA_CURVE_ID",
    "SCALE_CURVE_ID",
    "EmitterPreview",
    "EffectPreview",
    "build_effect_preview",
    "curve_samples",
    "effect_preview_json",
    "preview_effect_from_snapshot",
]

Vec3 = Tuple[float, float, float]
#: One-component curve that rises from 0 and falls back: read as alpha over life.
ALPHA_CURVE_ID = 2
#: Three-component curve around 1: read as scale over life.
SCALE_CURVE_ID = 5
CURVE_SAMPLES = 128
SURFACE_POINTS = 96


DEFAULT_LIGHT_PRESET_NITS: Mapping[str, float] = MappingProxyType({
    "cavestone": 3.0,
    "led": 45.0,
    "down": 65.0,
    "aura": 200.0,
    "candlefire": 2500.0,
    "candlelight": 3000.0,
    "fire": 3500.0,
    "fireflakes": 4500.0,
    "breath": 160.0,
    "beam": 800.0,
    "lightning": 1000.0,
    "lava": 2500.0,
    "wildfire": 5000.0,
    "magic": 10000.0,
    "spark": 60000.0,
    "explosion": 100001.0,
    "burn": 15.01,
    "characterled": 25.0,
    "characterlightning": 600.0,
    "characterdecalled": 3000.001,
    "characterelement": 2.0,
    "trapled": 1.1,
    "backgroundled_tiny": 0.12,
    "backgroundled_extrasmall": 0.2,
    "backgroundled_small": 1.5,
    "backgroundled_mediumsmall": 2.5,
    "backgroundled": 5.0,
    "backgroundled_mediumlarge": 10.0,
    "backgroundled_large": 100.0,
    "backgroundled_extralarge": 250.0,
    "backgroundled_huge": 500.0,
    "backgroundnatural": 15.0,
    "backgroundlava": 8.0,
})


def parse_light_preset_nits(raw: bytes) -> dict[str, float]:
    """Read `<Unit Name="Nit"><Light Name="..." Value="..."/></Unit>` from `lightpreset.xml`."""

    import xml.etree.ElementTree as ET

    table: dict[str, float] = dict(DEFAULT_LIGHT_PRESET_NITS)
    if not raw:
        return table
    try:
        text = raw.decode("utf-8-sig", errors="replace").lstrip("\ufeff").strip()
        root = ET.fromstring(text)
    except ET.ParseError:
        return table
    for unit in root.findall(".//Unit"):
        if str(unit.attrib.get("Name", "")).strip().lower() != "nit":
            continue
        for light in unit.findall("Light"):
            name = str(light.attrib.get("Name", "")).strip().lower()
            try:
                value = float(light.attrib.get("Value", ""))
            except (TypeError, ValueError):
                continue
            if name and math.isfinite(value) and value >= 0.0:
                table[name] = value
    return table


@dataclass(frozen=True, slots=True)
class EmitterPreview:
    """One emitter, reduced to what a CPU billboard/beam simulation needs."""

    name: str
    #: "billboard" (a sprite quad), "beam" (a jittered polyline), "mesh" (a mesh particle)
    kind: str
    #: archive path of the sprite (or beam) texture, "" for none
    texture: str
    #: "additive" or "alpha"
    blend: str
    #: particles spawned per burst and bursts per second (spawnCount / spawnTerm)
    burst: int
    bursts_per_second: float
    max_particles: int
    life: Tuple[float, float]
    loop: bool
    #: "points" (spawn at the sampled surface points) or "spread" (a box of half-extents `spread` around the origin)
    spawn: str
    spread: Vec3
    points: Tuple[Vec3, ...]
    #: acceleration applied every second (the emitter's force range), m/s^2
    force: Tuple[Vec3, Vec3]
    damping: float
    speed_limit: float
    scale: Tuple[Vec3, Vec3]
    #: z rotation range in degrees
    rotation: Tuple[float, float]
    #: sampled at CURVE_SAMPLES points over the particle's life
    scale_over_life: Tuple[float, ...]
    alpha_over_life: Tuple[float, ...]
    #: RGB per sample, the colour curve id 21 with brightness applied
    color_over_life: Tuple[Vec3, ...]
    emissive_color: Vec3
    brightness: float
    #: beams: width in metres and jitter amplitude as a fraction of length
    beam_width: float = 0.0
    beam_jitter: float = 0.0
    mesh: str = ""
    #: how long a non-looping emitter keeps spawning (`_spawnTime`), seconds
    spawn_time: float = 0.0
    #: particle mass (`_mass`) and the emitter's time factor (`_simulationSpeed`)
    mass: float = 1.0
    simulation_speed: float = 1.0
    #: the sprite texture's flipbook grid (`_sequenceCountX/Y`), played over the particle's life
    sequence: Tuple[int, int] = (1, 1)
    #: authored logical flipbook grid before `4pack` halves it for legacy channel packing
    logical_sequence: Tuple[int, int] = (1, 1)
    #: how much the sprite stretches along its velocity (`_velocityStretch`)
    velocity_stretch: float = 0.0
    #: beams: how far the bolt runs, metres (from the emitter's own box), and along which axis
    beam_length: float = 0.0
    beam_axis: Vec3 = (0.0, 0.0, 0.0)
    #: Authored initial velocity; absence means stationary, not random drift.
    velocity: Tuple[Vec3, Vec3] = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    scale_axes_over_life: Tuple[Vec3, ...] = ()
    #: Mask textures supply coverage, not RGB. Packed textures contain four masks.
    texture_is_mask: bool = False
    texture_channels: int = 1
    particle_vertices: Tuple[Vec3, ...] = ()
    particle_uvs: Tuple[Tuple[float, float], ...] = ()
    particle_faces: Tuple[Tuple[int, int, int], ...] = ()
    rotation_3d: Tuple[Vec3, Vec3] = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    pivot_offset: Vec3 = (0.0, 0.0, 0.0)
    layer_index: int = 0
    start_delay: Tuple[float, float] = (0.0, 0.0)
    burst_min: int = 0
    loop_count: int = 0
    layer_transform: Tuple[float, ...] = ()
    source_index: int = 0
    infinite_life: bool = False
    repeat_curves: bool = False
    #: Authored GPU spawn inputs. Type 6 samples a target mesh inside a volume;
    #: it is not a point or a box that creates positions without a mesh.
    spawn_volume_type: int = 2
    spawn_volume_data: Tuple[float, ...] = ()
    spawn_volume_transform: Tuple[float, ...] = ()
    spawn_volume_additional_data: Tuple[float, ...] = ()
    # EmitterSpawnData constructor defaults, verified in the native factory.
    spawn_surface_density: float = 10000.0
    spawn_uniform_surface_density: bool = False
    spawn_normal_alignment: bool = False
    spawn_surface_area_scale_ratio: float = 0.0
    spawn_direction_density: Vec3 = (0.0, 0.0, 0.0)
    spawn_random_seed: int = 0
    spawn_use_effect_random_seed: bool = False
    use_uniform_scale_random: bool = True
    #: Variation-level tracking changes the native surface random stream, even
    #: when the preview target is static. It is not an emitter-data member.
    tracking_position_speed: float = 0.0
    spawn_surface: dict = field(default_factory=dict)
    spawn_mesh: str = ""
    #: EffectVertex normals and BGRA-authored branch controls, not display tint.
    particle_normals: Tuple[Vec3, ...] = ()
    particle_tangents: Tuple[Tuple[float, ...], ...] = ()
    particle_colors: Tuple[Tuple[float, ...], ...] = ()
    material: dict = field(default_factory=dict)
    #: ParticleAlignMode: 0 follows particle/placement rotation, 1 faces the camera.
    alignment_mode: int = 1
    #: The material's secondary layer as the preview approximates it (see
    #: `cdmw.services.effect_secondary_layer`); empty draws the sprite alone.
    secondary: dict = field(default_factory=dict)
    geometry_type: int = 0
    blend_mode: int = 0
    mask_texture: str = ""
    companion_texture: str = ""
    companion_mode: int = 0
    lit_smoke: bool = False
    sequence_play_speed: float = 0.0
    gpu_rendering_flags: int = 0
    segment_count: int = 1
    particle_average_distance: Vec3 = (0.0, 0.0, 0.0)
    use_local_space: bool = True
    uv_tiling_offset: Tuple[float, float, float, float] = (1.0, 1.0, 0.0, 0.0)
    vector_field: dict = field(default_factory=dict)
    spline_track: dict = field(default_factory=dict)
    #: Physical light preset & precomputed Nit HDR metadata.
    emissive_light_preset: str = ""
    emissive_preset_nits: float = 0.0
    precomputed_emissive: Vec3 = (0.0, 0.0, 0.0)
    force_type: int = 0
    external_force: float = 0.0
    #: Optical flow & per-pixel depth/temperature textures and GPU 128-stop temperature LUT.
    optical_flow_texture: str = ""
    optical_flow_strength: float = 0.0
    depth_offset_texture: str = ""
    depth_offset: float = 0.0
    depth_offset_is_temp: bool = False
    temperature_lut: Tuple[Tuple[float, float, float, float], ...] = ()
    temperature_brightness: float = 1.0
    distortion_only: bool = False
    #: ParticleSimulationBeamExtension arc height (metres) and curve exponent
    beam_curve_height: float = 0.0
    beam_curve_power: float = 1.0
    velocity_type: int = 0
    spawn_volume_abs_axis: int = 0
    gravity: float = 0.0
    initial_sequence_index: int = 0


@dataclass(frozen=True, slots=True)
class EffectPreview:
    stem: str
    emitters: Tuple[EmitterPreview, ...]
    box_min: Vec3
    box_max: Vec3
    #: what could not be read as intended, per emitter, for the status line
    notes: Tuple[str, ...] = ()
    active_layer: int = 0
    editor_emitters: Tuple[dict, ...] = ()
    carriers: Tuple[EmitterPreview, ...] = ()
    sub_emitter_links: Tuple[dict, ...] = ()
    vector_fields: dict = field(default_factory=dict)
    spline_tracks: dict = field(default_factory=dict)

    @property
    def textures(self) -> Tuple[str, ...]:
        seen: List[str] = []
        for emitter in self.emitters:
            if emitter.texture and emitter.texture not in seen:
                seen.append(emitter.texture)
        return tuple(seen)

    @property
    def secondary_textures(self) -> Tuple[str, ...]:
        """Noise/dissolve, mask, companion, optical-flow, and depth/temp textures beyond primary sprites."""

        primary = set(self.textures)
        seen: List[str] = []
        for emitter in (*self.emitters, *self.carriers):
            candidates = (
                emitter.secondary.get("texture") if isinstance(emitter.secondary, dict) else None,
                emitter.mask_texture,
                emitter.companion_texture,
                emitter.optical_flow_texture,
                emitter.depth_offset_texture,
            )
            for path in candidates:
                if path and path not in primary and path not in seen:
                    seen.append(str(path))
        return tuple(seen)


def curve_samples(raw: bytes, components: int, *, count: int = CURVE_SAMPLES) -> Tuple[Tuple[float, ...], ...]:
    """`count` evenly spaced samples of a baked curve (`components` per stride-4-or-N sample)."""

    halves = half_floats(raw)
    if not halves or components <= 0:
        return ()
    stride = 4 if len(halves) == 512 else components
    rows = [tuple(halves[i:i + components]) for i in range(0, len(halves) - stride + 1, stride)]
    if not rows:
        return ()
    out = []
    for k in range(count):
        position = (k / max(1, count - 1)) * (len(rows) - 1)
        low = int(math.floor(position))
        high = min(len(rows) - 1, low + 1)
        t = position - low
        out.append(tuple(a + (b - a) * t for a, b in zip(rows[low], rows[high])))
    return tuple(out)


def _vec3(node: Optional[ReflectNode], name: str, default: Vec3) -> Vec3:
    value = node.value(name) if node is not None else None
    if value is None:
        return default
    raw = value.value
    if isinstance(raw, tuple) and len(raw) >= 3:
        return (float(raw[0]), float(raw[1]), float(raw[2]))
    return default


def _float_tuple(node: Optional[ReflectNode], name: str, default: tuple) -> tuple:
    value = node.value(name) if node is not None else None
    raw = value.value if value is not None else None
    if isinstance(raw, tuple) and len(raw) == len(default) and all(isinstance(v, (int, float)) and math.isfinite(v) for v in raw):
        return tuple(float(v) for v in raw)
    return default


def _number(node: Optional[ReflectNode], name: str, default: float) -> float:
    value = node.value(name) if node is not None else None
    if value is None:
        return default
    raw = value.value
    return float(raw) if isinstance(raw, (int, float)) else default


def _optional_flag(node: Optional[ReflectNode], name: str, default):
    value = node.value(name) if node is not None else None
    return bool(value.value) if value is not None and isinstance(value.value, (int, float)) else default


def _brightness(node: Optional[ReflectNode], name: str, default: float) -> float:
    value = node.value(name) if node is not None else None
    raw = value.value if value is not None else None
    if isinstance(raw, (tuple, list)) and raw:
        return max(float(v) for v in raw)
    return float(raw) if isinstance(raw, (int, float)) else default


def _first_child(node: ReflectNode, member: str) -> Optional[ReflectNode]:
    child = node.child(member)
    return child if isinstance(child, ReflectNode) else None


Ramp = Tuple[Tuple[Tuple[float, float], ...], ...]


@dataclass
class _Material:
    """What the preview reads out of one `_effectMaterialData2` (named or positional parameters)."""

    texture: str = ""
    blend: str = ""
    blend_mode: Optional[int] = None
    #: the temperature ramp: R, G, B, intensity splines as sorted (x, y) points, x in 0..1
    ramp: Ramp = ()
    temperature_brightness: Optional[float] = None
    mask: str = ""
    emissive_texture: str = ""
    base_texture: str = ""
    normal_texture: str = ""
    uv_tiling_offset: Optional[Tuple[float, float, float, float]] = None
    packed_channels: Optional[bool] = None
    texture_is_emissive: Optional[bool] = None


def _named_parameters(material: Optional[ReflectNode], layout: EmitterLayout) -> Iterable[Tuple[str, ReflectNode]]:
    if material is None:
        return
    parameters = material.child("_parameters")
    for index, parameter in enumerate(parameters if isinstance(parameters, tuple) else ()):
        label = parameter_name_of(parameter, index, layout)
        if label:
            yield label, parameter


def _spline_points(parameter: ReflectNode) -> Ramp:
    reference = parameter.child("_value")
    instance = reference.child("_splineDataInstance") if isinstance(reference, ReflectNode) else None
    components = instance.child("_dataForSerialize") if isinstance(instance, ReflectNode) else None
    if not isinstance(components, tuple):
        return ()
    ramp: List[Tuple[Tuple[float, float], ...]] = []
    for component in components:
        points = component.child("_pointListForSerialize")
        curve: List[Tuple[float, float]] = []
        for point in points if isinstance(points, tuple) else ():
            position = point.value("_position")
            if position is not None and position.size == 8:
                x, y = struct.unpack("<2f", position.raw)
            else:
                x, y = 0.0, 0.0
            curve.append((float(x), float(y)))
        ramp.append(tuple(sorted(curve)))
    return tuple(ramp)


def _read_material(material: Optional[ReflectNode], layout: EmitterLayout) -> _Material:
    out = _Material()
    if material is None:
        return out
    for label, parameter in _named_parameters(material, layout):
        if label in ("_textureEmissive", "_textureBase", "_textureMask", "_textureNormal"):
            child = _first_child(parameter, "_value")
            path = child.value("_path") if child is not None else None
            path_text = str(path.value) if path is not None and str(path.value or "") and "nonetexture" not in str(path.value).lower() else ""
            if path_text:
                if label == "_textureEmissive" and not out.emissive_texture:
                    out.emissive_texture = path_text
                elif label == "_textureBase" and not out.base_texture:
                    out.base_texture = path_text
                elif label == "_textureMask" and not out.mask:
                    out.mask = path_text
                elif label == "_textureNormal" and not out.normal_texture:
                    out.normal_texture = path_text
                if label in ("_textureEmissive", "_textureBase") and not out.texture:
                    out.texture = path_text
                    out.texture_is_emissive = label == "_textureEmissive"
        elif label == "_uvTilingAndOffset" and out.uv_tiling_offset is None:
            raw_uv = parameter.value("_value")
            if raw_uv is not None and isinstance(raw_uv.value, tuple) and len(raw_uv.value) == 4:
                vals = tuple(float(v) for v in raw_uv.value)
                if all(math.isfinite(v) for v in vals):
                    out.uv_tiling_offset = vals  # type: ignore[assignment]
        elif label == TEMPERATURE_RAMP and not out.ramp:
            ramp = _spline_points(parameter)
            if len(ramp) >= 3 and any(len(component) > 0 for component in ramp[:3]):
                out.ramp = ramp
        elif label == TEMPERATURE_BRIGHTNESS and out.temperature_brightness is None:
            value = parameter.value("_value")
            if value is not None and isinstance(value.value, (int, float)):
                out.temperature_brightness = float(value.value)
    if out.emissive_texture:
        out.texture = out.emissive_texture
        out.texture_is_emissive = True
    permutations = material.child("_permutations")
    for permutation in permutations if isinstance(permutations, tuple) else ():
        name = permutation.value("_name")
        value = permutation.value("_value")
        if name is not None and name.value == "BLEND_MODE" and value is not None and isinstance(value.value, int):
            out.blend_mode = int(value.value)
            out.blend = "alpha" if int(value.value) not in (0, 1) else "additive"
        if name is not None and name.value == "USE_4CHANNEL":
            out.packed_channels = bool(value.value) if value is not None else False
    return out


def _shader_material(sources: Sequence[_Source]) -> dict:
    """Retain the material inputs needed by procedural particle shaders.

    Resolve partial spline/parameter overrides before reading them. Keep authored
    interpolation and tangents; converting these to a linear ramp loses data.
    This descriptor does not claim that the renderer implements every material.
    """
    from cdmw.services.effect_recipe import _merge
    from cdmw.services.effect_material_spline import sample_material_spline

    resolved = None
    for source in reversed(sources):
        material = _first_child(source.node, "_effectMaterialData2")
        if material is not None:
            resolved = _merge(resolved, material) if resolved is not None else material
    if resolved is None:
        return {}
    name = resolved.value("_materialName")
    numeric, splines, textures = {}, {}, {}
    for label, parameter in _named_parameters(resolved, EmitterLayout()):
        value = parameter.value("_value")
        raw = value.value if value is not None else None
        texture_child = _first_child(parameter, "_value")
        texture_path = texture_child.value("_path") if texture_child is not None else None
        if texture_path is not None and str(texture_path.value or "") and "nonetexture" not in str(texture_path.value).lower():
            textures[label] = str(texture_path.value)
        if isinstance(raw, (int, float)) and math.isfinite(raw):
            numeric[label] = raw
        elif isinstance(raw, tuple) and len(raw) <= 4 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in raw):
            numeric[label] = raw
        reference = _first_child(parameter, "_value")
        if reference is None or reference.type_name != "SplineRef":
            continue
        instance = _first_child(reference, "_splineDataInstance")
        components = instance.child("_dataForSerialize") if instance is not None else None
        curves = []
        for component in components if isinstance(components, tuple) else ():
            points = component.child("_pointListForSerialize")
            curves.append(tuple({
                "position": _float_tuple(point, "_position", (0.0, 0.0)),
                "interpolation": int(_number(point, "_interpolateType", 0)),
                "inner_tangent": _number(point, "_innerTangent", 0.0),
                "outer_tangent": _number(point, "_outterTangent", 0.0),
            } for point in points if isinstance(point, ReflectNode)) if isinstance(points, tuple) else ())
        preset = reference.value("_splinePresetName")
        if preset is None and instance is not None:
            preset = instance.value("_presetName")
        splines[label] = {
            "preset": str(preset.value or "") if preset is not None else "",
            "components": tuple(curves),
            "samples": tuple(sample_material_spline(points) for points in curves),
        }
    result = {"name": str(name.value or "") if name is not None else "", "values": numeric, "splines": splines}
    if textures:
        # Only when present, so materials without texture parameters keep their shape.
        result["textures"] = textures
    return result


def _simulation_material_values(sources: Sequence[_Source]) -> Tuple[str, dict]:
    """Resolve merged numeric parameters from `_simulationMaterial` (for example `ParticleSimulationBeamExtension`)."""

    from cdmw.services.effect_recipe import _merge

    resolved = None
    for source in reversed(sources):
        material = _first_child(source.node, "_simulationMaterial")
        if material is not None:
            resolved = _merge(resolved, material) if resolved is not None else material
    if resolved is None:
        return "", {}
    name = resolved.value("_materialName")
    mat_name = str(name.value or "") if name is not None else ""
    numeric: dict[str, float] = {}
    for label, parameter in _named_parameters(resolved, EmitterLayout()):
        value = parameter.value("_value")
        raw = value.value if value is not None else None
        if isinstance(raw, (int, float)) and math.isfinite(raw):
            numeric[label] = float(raw)
    return mat_name, numeric


def _evaluate_points(points: Sequence[Tuple[float, float]], x: float) -> float:
    if not points:
        return 0.0
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            span = x1 - x0
            return y0 if span <= 1e-9 else y0 + (y1 - y0) * (x - x0) / span
    return points[-1][1]


def _ramp_color(ramp: Ramp, temperature: float) -> Vec3:
    """The ramp's RGB at a normalised temperature, times its intensity spline."""

    x = max(0.0, min(1.0, temperature))
    intensity = _evaluate_points(ramp[3], x) if len(ramp) > 3 and ramp[3] else 1.0
    return tuple(max(0.0, _evaluate_points(ramp[channel], x)) * max(0.0, intensity) for channel in range(3))  # type: ignore[return-value]


def _sample_surface(mesh_path: str, meshes: Mapping[str, Sequence[Vec3]], count: int) -> Tuple[Vec3, ...]:
    vertices = list(meshes.get(mesh_path, ()) or ())
    if not vertices:
        return ()
    if len(vertices) <= count:
        return tuple((float(x), float(y), float(z)) for x, y, z in vertices)
    rng = random.Random(len(vertices))
    picked = rng.sample(range(len(vertices)), count)
    return tuple((float(vertices[i][0]), float(vertices[i][1]), float(vertices[i][2])) for i in sorted(picked))


def _sample_parsed_mesh_surface(parsed: object, count: int) -> Tuple[Vec3, ...]:
    """Take the same deterministic global sample as :func:`_sample_surface` without
    flattening every vertex in a potentially very large spawn mesh first."""

    groups = []
    for submesh in tuple(getattr(parsed, "submeshes", ()) or ()):
        vertices = getattr(submesh, "vertices", ())
        if vertices is not None and len(vertices):
            groups.append(vertices)
    total = sum(len(vertices) for vertices in groups)
    if total <= 0 or count <= 0:
        return ()
    picked = list(range(total)) if total <= count else sorted(random.Random(total).sample(range(total), count))
    sampled = []
    group_index = 0
    group_start = 0
    for index in picked:
        while index >= group_start + len(groups[group_index]):
            group_start += len(groups[group_index])
            group_index += 1
        vertex = groups[group_index][index - group_start]
        sampled.append(tuple(float(component) for component in vertex[:3]))
    return tuple(sampled)  # type: ignore[return-value]


#: What a shipped emitter says, for the ones that are not shipped at all. Medians over the
#: 562 `.paem` files in the archives, measured 2026-08-20; `_loopCount` is not a median but
#: a count, because all 208 emitters that state it state -1 and none states anything else.
#: Used only when the emitter file an effect names is missing, which is a third of them:
#: with the file in hand its own values win and these are never consulted.
#: An empty mapping to default the optional arguments to. A tuple stood there and read as
#: empty to everything that asked it a truth question, right up to `meshes.get(...)`, which
#: an effect that names a spawn mesh reaches and nothing else does.
_NOTHING: Mapping = MappingProxyType({})

_MISSING_EMITTER_DEFAULTS: Mapping[str, float] = {
    "_spawnCountMax": 5.0,
    "_spawnTermMin": 0.02,
    "_spawnTermMax": 0.05,
    "_lifeTimeMin": 0.65,
    "_lifeTimeMax": 1.25,
    "_spawnTime": 0.2,
    "_loopCount": -1.0,
}


@dataclass
class _Source:
    """One place an emitter's values can come from, in priority order: the effect's
    embedded override (inherited identities through `layout`), the render preset the
    embedded emitter names, the emitter file itself."""

    node: ReflectNode
    layout: EmitterLayout
    group: str = ""


RENDER_PRESET_TYPE = "EmitterRenderGroupData"


def _group_node(source: _Source, group: str) -> Optional[ReflectNode]:
    """`source`'s `group` child (`_spawnData`, ...); a render preset's root is its own
    render data, and `group` "" is the root itself."""

    if not group:
        return source.node
    if source.group == group:
        return _first_child(source.node, group) or source.node
    if group == "_renderData" and source.node.type_name == RENDER_PRESET_TYPE:
        return source.node
    return _first_child(source.node, group)


def _read(sources: Sequence[_Source], group: str, name: str, default, reader):
    """The first source whose `group` node carries `name`, else the default."""

    for source in sources:
        node = _group_node(source, group)
        if node is not None and node.value(name) is not None:
            return reader(node, name, default)
    return default


def _alignment_mode(sources: Sequence[_Source]) -> int:
    presets = [source for source in sources if source.node.type_name == RENDER_PRESET_TYPE]
    if presets and not _read(sources, '_renderData', '_overrideParticleAlignMode', 0, _number):
        sources = presets + [source for source in sources if source not in presets]
    return int(_read(sources, '_renderData', '_alignMode', 1, _number))


def _curve_from(sources: Sequence[_Source], curve_id: int, assumed_components: int) -> Tuple[Tuple[float, ...], ...]:
    """The first source carrying curve `curve_id` with data, respecting inherited keys
    and removals. Keyless legacy records use the base layout. The component count is
    the entry's `_componentCount` when it says, else `assumed_components`."""

    for source in sources:
        entries = source.node.child("_curveEntryDataList")
        for index, entry in enumerate(entries if isinstance(entries, tuple) else ()):
            found = curve_id_of(entry, index, source.layout)
            if found != curve_id:
                continue
            samples = entry.value("_splineData")
            if samples is None or not samples.raw:
                continue
            count_value = entry.value("_componentCount")
            components = int(count_value.value) if count_value is not None and isinstance(count_value.value, int) and count_value.value > 0 else assumed_components
            return curve_samples(samples.raw, components)
        if curve_is_removed(source.node, curve_id):
            return ()
    return ()


def _string_from(sources: Sequence[_Source], name: str) -> str:
    for source in sources:
        value = source.node.value(name)
        if value is not None:
            return str(value.value or "")
    return ""


def _emitter_texture_parameters(sources, sequence):
    texture, mask, blend, ramp, temperature_brightness = "", "", "", (), None
    emissive_tex, base_tex, normal_tex = "", "", ""
    uv_tiling_offset = None
    blend_mode = None
    packed_channels = None
    texture_is_emissive = None
    for source in sources:
        material = _read_material(_first_child(source.node, "_effectMaterialData2"), source.layout)
        if not emissive_tex and material.emissive_texture:
            emissive_tex = material.emissive_texture
        if not base_tex and material.base_texture:
            base_tex = material.base_texture
        if not normal_tex and material.normal_texture:
            normal_tex = material.normal_texture
        if not texture and material.texture:
            texture = material.texture
            texture_is_emissive = material.texture_is_emissive
        mask = mask or material.mask
        if uv_tiling_offset is None and material.uv_tiling_offset is not None:
            uv_tiling_offset = material.uv_tiling_offset
        if blend_mode is None and material.blend_mode is not None:
            blend_mode = material.blend_mode
        if packed_channels is None:
            packed_channels = material.packed_channels
        blend = blend or material.blend
        ramp = ramp or material.ramp
        if temperature_brightness is None:
            temperature_brightness = material.temperature_brightness
    if emissive_tex:
        texture = emissive_tex
        texture_is_emissive = True
    texture_is_mask = not texture and bool(mask)
    texture = texture or mask
    dedicated_mask = mask if (mask and mask != texture) else ""
    companion_texture, companion_mode = "", 0
    if base_tex and base_tex != texture:
        companion_texture, companion_mode = base_tex, 1
    elif normal_tex and normal_tex != texture:
        companion_texture, companion_mode = normal_tex, 2
    packed_channels = False
    if "4pack" in texture.lower():
        # These atlases pack four masks into each RGBA texel; the authored
        # logical grid counts the four channels as a 2x2 subdivision.
        sequence = (max(1, (sequence[0] + 1) // 2), max(1, (sequence[1] + 1) // 2))
        packed_channels = True
    uses_base_colour = texture_is_mask or texture_is_emissive is False
    blend = blend or ("alpha" if uses_base_colour else "additive")
    if temperature_brightness is None:
        temperature_brightness = 1.0
    return (
        texture,
        blend,
        ramp,
        temperature_brightness,
        packed_channels,
        texture_is_mask,
        uses_base_colour,
        sequence,
        dedicated_mask,
        companion_texture,
        companion_mode,
        uv_tiling_offset or (1.0, 1.0, 0.0, 0.0),
        blend_mode if blend_mode is not None else (3 if blend == "alpha" else 0),
        bool(normal_tex),
        texture_is_emissive,
        bool(emissive_tex),
        bool(base_tex),
    )


def _emitter_preview(
    name: str,
    sources: Sequence[_Source],
    meshes: Mapping[str, Sequence[Vec3]],
    notes: List[str],
    *,
    emitter_file_read: bool = True,
) -> EmitterPreview:
    def fallback(key: str, shipped: float) -> float:
        """What to use when nothing in `sources` says.

        With the emitter file in hand the gaps are small and the old zeros were harmless.
        Without it -- a third of the emitters effects name are not in the archives at all
        -- the gaps are most of the emitter, and a default of "no spawn window, not
        looping" meant the preview drew one particle and stopped. The stand-ins are what
        the 562 shipped emitter files actually say.
        """

        return _MISSING_EMITTER_DEFAULTS[key] if not emitter_file_read and key in _MISSING_EMITTER_DEFAULTS else shipped

    burst = int(_read(sources, "_spawnData", "_spawnCountMax", fallback("_spawnCountMax", 1), _number))
    term_min = float(_read(sources, "_spawnData", "_spawnTermMin", fallback("_spawnTermMin", 0.05), _number))
    term_max = float(_read(sources, "_spawnData", "_spawnTermMax", term_min, _number))
    term = max(0.0, (term_min + term_max) / 2.0)
    life = (
        float(_read(sources, "_spawnData", "_lifeTimeMin", fallback("_lifeTimeMin", 1.0), _number)),
        float(_read(sources, "_spawnData", "_lifeTimeMax", fallback("_lifeTimeMax", 1.0), _number)),
    )
    max_particles = int(_read(sources, "_spawnData", "_maxParticleCount", 200, _number))
    loop_count = int(_read(sources, "_spawnData", "_loopCount", fallback("_loopCount", 1), _number))
    loop = loop_count < 0 or loop_count >= 1_000_000
    infinite_life = bool(_read(sources, "_spawnData", "_isInfiniteParticle", 0, _number))
    spawn_time = float(_read(sources, "_spawnData", "_spawnTime", fallback("_spawnTime", 0.0), _number))
    mass = float(_read(sources, "_simulationData", "_mass", 1.0, _number))
    simulation_speed = float(_read(sources, "_simulationData", "_simulationSpeed", 1.0, _number))
    velocity_stretch = float(_read(sources, "_renderData", "_velocityStretch", 0.0, _number))
    sequence = (
        max(1, int(_read(sources, "_renderData", "_sequenceCountX", 1, _number))),
        max(1, int(_read(sources, "_renderData", "_sequenceCountY", 1, _number))),
    )
    force = (
        _read(sources, "_simulationData", "_forceMin", (0.0, 0.0, 0.0), _vec3),
        _read(sources, "_simulationData", "_forceMax", (0.0, 0.0, 0.0), _vec3),
    )
    force_type = int(_read(sources, "_simulationData", "_forceType", 0, _number))
    external_force = float(_read(sources, "_simulationData", "_externalForce", 0.0, _number))
    damping = float(_read(sources, "_simulationData", "_damping", 0.0, _number))
    speed_limit = float(_read(sources, "_simulationData", "_velocityLimitMax", 0.0, _number))
    scale = (
        _read(sources, "_simulationData", "_scaleMin", (1.0, 1.0, 1.0), _vec3),
        _read(sources, "_simulationData", "_scaleMax", (1.0, 1.0, 1.0), _vec3),
    )
    rotation = (
        float(_read(sources, "_simulationData", "_rotationMin", (0.0, 0.0, 0.0), _vec3)[2]),
        float(_read(sources, "_simulationData", "_rotationMax", (0.0, 0.0, 0.0), _vec3)[2]),
    )
    # the emitter's colour is the render preset's unless it says otherwise
    override_flag = _read(sources, "_renderData", "_overridePresetColor", 0.0, _number)
    presets = [source for source in sources if source.node.type_name == RENDER_PRESET_TYPE]
    emissive_sources = sources if override_flag or not presets else presets + [source for source in sources if source not in presets]
    emissive = _read(emissive_sources, "_renderData", "_emissiveColor", (1.0, 1.0, 1.0), _vec3)
    brightness = float(_read(sources, "_renderData", "_emissiveBrightness", 1.0, _brightness))
    emissive_light_preset = ""
    # `_emissiveLightPreset` follows the emitter's own `_renderData` priority (like `_emissiveBrightness`), falling back to presets when unset.
    for src in sources:
        rd_node = _group_node(src, "_renderData")
        val = rd_node.value("_emissiveLightPreset") if rd_node is not None else None
        if val is not None and str(val.value or "").strip():
            emissive_light_preset = str(val.value).strip()
            break
    logical_sequence = sequence
    # The renderer samples procedural volumes from their own shape data.
    # Only legacy descriptors use the generic box spread.
    spread = (0.0, 0.0, 0.0)
    velocity = (
        _read(sources, "_emitterDynamicData", "_velocityMin", (0.0, 0.0, 0.0), _vec3),
        _read(sources, "_emitterDynamicData", "_velocityMax", (0.0, 0.0, 0.0), _vec3),
    )

    (
        texture, blend, ramp, temperature_brightness, packed_channels, texture_is_mask, uses_base_colour,
        sequence, mask_texture, companion_texture, companion_mode, uv_tiling_offset, material_blend_mode,
        has_normal_map, texture_is_emissive, has_emissive_tex, has_base_tex,
    ) = _emitter_texture_parameters(
        sources, sequence,
    )

    geometry_type = int(_read(sources, "_renderData", "_geometryType", 0, _number))
    raw_blend_mode = _read(sources, "_renderData", "_blendMode", None, _number)
    if raw_blend_mode is not None and math.isfinite(float(raw_blend_mode)):
        blend_mode_int = int(raw_blend_mode)
        if blend_mode_int in (2, 3):
            blend = "alpha"
    else:
        blend_mode_int = material_blend_mode
    if blend_mode_int == 3 and (not texture_is_emissive or max(emissive) <= 1e-6 or brightness <= 1e-6):
        uses_base_colour = True
    sequence_play_speed = float(_read(sources, "_renderData", "_sequencePlaySpeed", 0.0, _number))
    gpu_flags = int(_read(sources, "_renderData", "_gpuParticleRenderingFlags", 0, _number)) | int(
        _read(sources, "_renderData", "_particleRenderingFlags", 0, _number)
    )
    segment_count = max(1, int(_read(sources, "_renderData", "_particleSegmentCount", 1, _number)))
    particle_average_distance = _read(sources, "_renderData", "_particleAverageDistance", (0.0, 0.0, 0.0), _vec3)
    use_local_space = bool(_read(sources, "_simulationData", "_useLocalSpace", True, _optional_flag))
    if not _read(sources, "", "_useLocalSpace", True, _optional_flag):
        use_local_space = False

    vf_path = ""
    for vf_key in ("_vectorFieldTextureName", "_vectorFieldTexture"):
        for src in sources:
            val = src.node.value(vf_key) or (src.node.child("_simulationData").value(vf_key) if src.node.child("_simulationData") else None)
            if val is not None and str(val.value or "").strip():
                vf_path = str(val.value).strip()
                break
        if vf_path:
            break
    vector_field_desc: dict = {}
    if vf_path and "nonetexture" not in vf_path.lower():
        vector_field_desc = {
            "path": vf_path.lstrip("/"),
            "strength": float(_read(sources, "_simulationData", "_vectorFieldStrength", 0.0, _number))
            or float(_read(sources, "", "_vectorFieldStrength", 0.0, _number)),
            "strength_max": float(_read(sources, "_simulationData", "_vectorFieldStrengthMax", 0.0, _number))
            or float(_read(sources, "", "_vectorFieldStrengthMax", 0.0, _number)),
            "scale": list(_read(sources, "_simulationData", "_vectorFieldScale", _read(sources, "", "_vectorFieldScale", (1.0, 1.0, 1.0), _vec3), _vec3)),
            "position": list(_read(sources, "_simulationData", "_vectorFieldPosition", _read(sources, "", "_vectorFieldPosition", (0.0, 0.0, 0.0), _vec3), _vec3)),
            "rotation_speed": list(_read(sources, "_simulationData", "_vectorFieldRotationSpeed", _read(sources, "", "_vectorFieldRotationSpeed", (0.0, 0.0, 0.0), _vec3), _vec3)),
            "tightness": float(_read(sources, "_simulationData", "_vectorFieldTightness", _read(sources, "", "_vectorFieldTightness", 0.5, _number), _number)),
            "vortex": float(_read(sources, "_simulationData", "_vectorFieldVortex", _read(sources, "", "_vectorFieldVortex", 0.0, _number), _number)),
            "flags": int(_read(sources, "_simulationData", "_vectorFieldFlags", _read(sources, "", "_vectorFieldFlags", 0, _number), _number)),
        }

    spline_path = ""
    for sp_key in ("_splineDataPath", "_splineFileName", "_splineObjectName", "_splinePath"):
        candidate = _string_from(sources, sp_key)
        if candidate and "none" not in candidate.lower():
            spline_path = candidate.strip()
            break
    spline_move_type = int(_read(sources, "_simulationData", "_splineMoveType", _read(sources, "", "_splineMoveType", 0, _number), _number))
    spline_speed = float(_read(sources, "_simulationData", "_splineSpeed", _read(sources, "", "_splineSpeed", 1.0, _number), _number))
    spline_track_desc: dict = {}
    if spline_path or spline_move_type > 0:
        spline_track_desc = {
            "path": spline_path.lstrip("/"),
            "move_type": spline_move_type,
            "speed": spline_speed,
        }

    mesh_name = _string_from(sources, "_spawnMeshSurfaceFileName")
    points = _sample_surface(mesh_name, meshes, SURFACE_POINTS) if mesh_name else ()
    if mesh_name and not points:
        notes.append(f"{name}: spawn mesh {mesh_name.rsplit('/', 1)[-1]} was not read; choose an item or character surface for the preview")
    particle_mesh = _string_from(sources, "_meshObjectFileName")
    # Only mesh-capable geometry types (2 = mesh, 5 = decal mesh) consume `_meshObjectFileName`.
    if geometry_type not in (2, 5):
        particle_mesh = ""
    # EmitterSpawnData's native constructor initializes this enum to 2.
    spawn_volume = int(_read(sources, "_spawnData", "_spawnVolumeType", 2, _number))
    if spawn_volume in (5, 6) and not points:
        notes.append(f"{name}: spawn type {spawn_volume} requires a target mesh surface. An empty surface produces no particles; the preview requires an item or character surface selected in the Surface control. That preview selection does not verify the game target binding.")
    elif spawn_volume not in range(9) and not points:
        notes.append(f"{name}: spawn volume type {spawn_volume} is not simulated; the preview uses the placed origin, so particle distribution can differ in game.")
    shader_material = _shader_material(sources)
    material_name = str(shader_material.get("name", "") or "")
    mat_values = shader_material.get("values", {}) if isinstance(shader_material, dict) else {}
    raw_flags = mat_values.get("_materialFlags") if isinstance(mat_values, dict) else None
    if (
        mask_texture
        and raw_flags is not None
        and int(raw_flags) != 0
        and (int(raw_flags) & 0x2000) == 0
        and any(tok in material_name.lower() for tok in ("uberstandard", "topviewlayer", "gameuber"))
    ):
        # DXIL `c424fdfd_ps` L2024 gates `_textureMask` sampling on `_materialFlags & 0x2000`.
        mask_texture = ""
    distortion_only = ("distortion" in material_name.lower()) and not has_emissive_tex and not has_base_tex
    secondary, unmodelled_secondary = secondary_layer(shader_material)
    if "4pack" in mask_texture.lower():
        # A separate animated opacity sheet follows the same logical frames
        # as the primary. Ordinary masks (including those on flames) stay static.
        secondary["mask_fourpack"] = True
    if distortion_only and "scene_distortion" not in secondary:
        secondary["scene_distortion"] = 0.25
    secondary_status = secondary_note(name, secondary, unmodelled_secondary)
    if secondary_status:
        notes.append(secondary_status)
    if "lightning" in material_name.lower():
        values = shader_material.get("values", {})
        has_points = lambda spline: any(bool(component) for component in spline.get("components", ()))
        splines_valid = all(
            (not has_points(spline) and not spline.get("preset"))
            or (bool(spline.get("samples")) and all(len(samples) == 128 for samples in spline["samples"]))
            for spline in shader_material.get("splines", {}).values()
        )
        base_supported = material_name == "EffectTest_Lightning" and bool(int(values.get("_materialFlags", 0)) & 0x4000) and splines_valid
        exact_noise = not any(values.get(key, 0) for key in ("_noiseType", "_smallRatioVertexNoiseAmplitude", "_bigRatioVertexNoiseAmplitude"))
        if base_supported and exact_noise:
            notes.append(f"{name}: lightning previews decoded branch thickness, bending and pivot noise when packed vertex controls are available. Supported untextured additive variants also use authored visibility pulses and emissive curves. Particle counts are limited by preview quality; other shader features and game lighting remain approximate.")
        elif base_supported:
            notes.append(f"{name}: lightning previews decoded branch thickness, bending and approximated pivot noise for its procedural noise mode when packed vertex controls are available. Vertex noise offsets and game lighting remain approximate.")
        else:
            notes.append(f"{name}: this lightning material variant has unsupported deformation inputs; it is shown as a static mesh. Shader masks and emissive response remain approximate.")

    scale_curve = _curve_from(sources, SCALE_CURVE_ID, 3)
    alpha_curve = _curve_from(sources, ALPHA_CURVE_ID, 1)
    color_curve = _curve_from(sources, COLOR_CURVE_ID, 4)
    scale_over_life = tuple(max(0.0, sum(s[:3]) / max(1, len(s[:3]))) for s in scale_curve) if scale_curve else tuple(1.0 for _ in range(CURVE_SAMPLES))
    if alpha_curve:
        alpha_over_life = tuple(max(0.0, min(1.0, s[0])) for s in alpha_curve)
    elif infinite_life:
        # Persistent particles keep their original births. An invented fade
        # would leave an otherwise looping flame permanently invisible.
        alpha_over_life = (1.0,) * CURVE_SAMPLES
    else:
        alpha_over_life = tuple(_bell(k / (CURVE_SAMPLES - 1)) for k in range(CURVE_SAMPLES))
    color_over_life = _colors_over_life(color_curve, ramp, temperature_brightness, emissive)
    if uses_base_colour:
        # An unlit mask is coverage for the base colour. Applying the emitter's
        # emissive colour here turned authored black smoke into white light.
        base = _read(emissive_sources, "_renderData", "_color", (1.0, 1.0, 1.0), _vec3)
        # Curve 21 and its temperature ramp describe emissive output. Their
        # often tiny RGB values must not extinguish the separate base colour.
        color_over_life = tuple(base for _ in range(CURVE_SAMPLES))
        brightness = float(_read(sources, "_renderData", "_brightness", 1.0, _brightness))
    opacity = max(0.0, min(1.0, float(_read(sources, "_renderData", "_opacity", 1.0, _number))))
    # Base opacity is separate from emissive output: shipped additive fire has
    # zero base opacity and still emits light. Curve 2 controls its coverage.
    if blend == "alpha":
        alpha_over_life = tuple(a * opacity for a in alpha_over_life)

    mat_textures = shader_material.get("textures") if isinstance(shader_material, dict) else {}
    mat_splines = shader_material.get("splines") if isinstance(shader_material, dict) else {}
    optical_flow_texture = str((mat_textures or {}).get("_textureOpticalFlow") or "").strip().lstrip("/")
    optical_flow_strength = 0.0
    if optical_flow_texture:
        raw_op = float(mat_values.get("_opticalFlowStrength", 1.0) or 0.0) if isinstance(mat_values, dict) else 1.0
        op_spline = (mat_splines or {}).get("_opticalFlowStrengthSpline")
        op_samples = op_spline.get("samples") if isinstance(op_spline, Mapping) else None
        if isinstance(op_samples, (tuple, list)) and op_samples and op_samples[0]:
            avg_sp = sum(float(v) for v in op_samples[0]) / max(1, len(op_samples[0]))
            raw_op *= avg_sp
        optical_flow_strength = max(0.0, min(4.0, raw_op))
    depth_offset_texture = str((mat_textures or {}).get("_depthOffsetTexture") or "").strip().lstrip("/")
    raw_depth_off = float(mat_values.get("_depthOffset", 0.0) or 0.0) if isinstance(mat_values, dict) else 0.0
    depth_offset = max(0.0, raw_depth_off) if depth_offset_texture else 0.0
    depth_offset_is_temp = bool(depth_offset_texture) and "temp" in depth_offset_texture.lower()
    temp_spline_samples = None
    temp_sp = (mat_splines or {}).get("_temperatureColorSpline")
    if isinstance(temp_sp, Mapping) and temp_sp.get("samples"):
        temp_spline_samples = temp_sp.get("samples")
    mat_temp_bright = mat_values.get("_temperatureBrightness") if isinstance(mat_values, dict) else None
    effective_temp_bright = float(mat_temp_bright) if isinstance(mat_temp_bright, (int, float)) else float(temperature_brightness)
    temperature_lut: Tuple[Tuple[float, float, float, float], ...] = ()
    if not uses_base_colour and _is_non_trivial_ramp(ramp, temp_spline_samples):
        temperature_lut = _build_temperature_lut(ramp, temp_spline_samples, count=CURVE_SAMPLES)

    sim_mat_name, sim_mat_values = _simulation_material_values(sources)

    kind = "billboard"
    beam_width = 0.0
    beam_jitter = 0.0
    beam_length = 0.0
    beam_axis: Vec3 = (0.0, 0.0, 0.0)
    beam_curve_height = 0.0
    beam_curve_power = 1.0
    # A textured lightning or spark sprite already contains its authored shape.
    # The line fallback is only for an untextured beam whose geometry is unavailable.
    lowered = name.lower()
    if geometry_type == 4:
        kind = "ribbon"
    elif geometry_type == 6 or (not texture and not particle_mesh and ("beam" in lowered or "lightning" in lowered)):
        kind = "beam"
        # Textured flipbook bolts occupy only a fraction of each cell width, so keep the
        # full particle scale as card width; untextured procedural lines stay narrower.
        beam_width = float(max(0.02, max(scale[1]))) if texture else float(max(0.01, min(scale[1]) * 0.25))
        beam_jitter = 0.15
        box_low = _read(sources, "", "_emitterBoundBoxMin", (0.0, 0.0, 0.0), _vec3)
        box_high = _read(sources, "", "_emitterBoundBoxMax", (0.0, 0.0, 0.0), _vec3)
        extents = [abs(h - l) for l, h in zip(box_low, box_high)]
        beam_length = float(max(0.1, max(extents) * 0.6 or 0.5))
        # the bolt runs along the box's long axis, toward the side the box reaches further on
        axis = max(range(3), key=lambda i: extents[i]) if max(extents) > 1e-6 else 1
        sign = -1.0 if abs(box_low[axis]) > abs(box_high[axis]) else 1.0
        beam_axis = tuple(sign if i == axis else 0.0 for i in range(3))
        if "beamextension" in sim_mat_name.lower() or any(
            k in sim_mat_values
            for k in (
                "_limitedCurveLengthMin",
                "_limitedCurveLengthMax",
                "_curveHeightMin",
                "_curveHeightMax",
            )
        ):
            len_min = max(0.0, float(sim_mat_values.get("_limitedCurveLengthMin", 0.0)))
            len_max = max(len_min, float(sim_mat_values.get("_limitedCurveLengthMax", 0.0)))
            if len_max > 1e-4:
                beam_length = float(max(0.1, (len_min + len_max) * 0.5))
            h_min = max(0.0, float(sim_mat_values.get("_curveHeightMin", 0.0)))
            h_max = max(h_min, float(sim_mat_values.get("_curveHeightMax", 0.0)))
            if h_max > 1e-4:
                beam_curve_height = float((h_min + h_max) * 0.5)
            raw_power = float(sim_mat_values.get("_curvePower", 1.0))
            if raw_power > 1e-4:
                beam_curve_power = float(max(0.1, min(4.0, raw_power)))
            noise = float(sim_mat_values.get("_noiseIntensity", 0.0))
            if noise > 1e-4:
                beam_jitter = float(max(0.05, min(0.5, noise)))
    elif geometry_type in (3, 5):
        kind = "decal"
    elif particle_mesh:
        kind = "mesh"

    lit_smoke = blend == "alpha" and (
        has_normal_map
        or companion_mode == 2
        or any(token in lowered for token in ("smoke", "dust", "splash", "water", "mist", "fog"))
        or (uses_base_colour and brightness <= 1.2)
    )

    return EmitterPreview(
        name=name, kind=kind, texture=texture, blend=blend,
        infinite_life=infinite_life,
        repeat_curves=bool(_read(sources, "_spawnData", "_useCureveRepeat", 0, _number)),
        spawn_volume_type=spawn_volume,
        spawn_volume_abs_axis=int(_read(sources, "_spawnData", "_spawnVolumeAbsAxis", 0, _number)) & 7,
        spawn_mesh=mesh_name,
        spawn_volume_data=_read(sources, "_emitterDynamicData", "_spawnVolumeData", (0.0,) * 4, _float_tuple),
        spawn_volume_transform=_read(sources, "_emitterDynamicData", "_spawnVolumeTransform", (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0), _float_tuple),
        spawn_volume_additional_data=_read(sources, "_spawnData", "_spawnVolumeAdditionalData", (0.0,) * 4, _float_tuple),
        spawn_surface_density=_read(sources, "_spawnData", "_surfaceDensity", 10000.0, _number),
        spawn_uniform_surface_density=_read(sources, "_spawnData", "_useUniformSurfaceDensity", False, _optional_flag),
        spawn_normal_alignment=_read(sources, "_spawnData", "_particleLookAtSpawnNormal", False, _optional_flag),
        spawn_surface_area_scale_ratio=_read(sources, "_spawnData", "_surfaceAreaScaleRatio", 0.0, _number),
        spawn_direction_density=_read(sources, "_spawnData", "_spawnDensity", (0.0, 0.0, 0.0), _vec3),
        spawn_random_seed=int(_read(sources, "_spawnData", "_randomSeed", 0, _number)) & 0xFFFFFFFF,
        spawn_use_effect_random_seed=_read(sources, "_spawnData", "_useEffectRandomSeed", False, _optional_flag),
        use_uniform_scale_random=_read(sources, "_simulationData", "_useUniformScaleRandom", True, _optional_flag),
        material=shader_material,
        secondary=secondary,
        geometry_type=geometry_type,
        blend_mode=blend_mode_int,
        mask_texture=mask_texture,
        companion_texture=companion_texture,
        companion_mode=companion_mode,
        lit_smoke=lit_smoke,
        sequence_play_speed=sequence_play_speed,
        initial_sequence_index=max(0, int(_read(sources, "_renderData", "_initialSequenceIndex", 0, _number))),
        gpu_rendering_flags=gpu_flags,
        segment_count=segment_count,
        particle_average_distance=particle_average_distance,
        use_local_space=use_local_space,
        uv_tiling_offset=uv_tiling_offset,
        vector_field=vector_field_desc,
        spline_track=spline_track_desc,
        loop_count=loop_count,
        burst_min=max(0, int(_read(sources, '_spawnData', '_spawnCountMin', burst, _number))),
        start_delay=(float(_read(sources, '_spawnData', '_spawnDelayMin', 0.0, _number)), float(_read(sources, '_spawnData', '_spawnDelayMax', 0.0, _number))),
        burst=max(0, burst), bursts_per_second=1.0 / term if term > 0.0 else 0.0, max_particles=max(1, min(max_particles, 2000)),
        life=(max(0.01, life[0]), max(0.01, max(life))), loop=loop,
        spawn="points" if points else "spread", spread=tuple(abs(float(v)) for v in spread), points=points,  # type: ignore[arg-type]
        force=force, damping=damping, speed_limit=speed_limit, scale=scale, rotation=rotation,
        scale_over_life=scale_over_life, alpha_over_life=alpha_over_life, color_over_life=color_over_life,
        emissive_color=emissive, brightness=brightness, beam_width=beam_width, beam_jitter=beam_jitter, mesh=particle_mesh,
        spawn_time=max(0.0, spawn_time), mass=max(0.0, mass), simulation_speed=max(0.01, simulation_speed),
        sequence=sequence, logical_sequence=logical_sequence,
        velocity_stretch=max(0.0, velocity_stretch), beam_length=beam_length, beam_axis=beam_axis,
        alignment_mode=_alignment_mode(sources),
        velocity=velocity, scale_axes_over_life=tuple(tuple(max(0.0, float(v)) for v in s[:3]) for s in scale_curve),
        texture_is_mask=texture_is_mask, texture_channels=4 if packed_channels else 1,
        rotation_3d=(
            _read(sources, "_simulationData", "_rotationMin", (0.0, 0.0, 0.0), _vec3),
            _read(sources, "_simulationData", "_rotationMax", (0.0, 0.0, 0.0), _vec3),
        ),
        pivot_offset=_read(sources, "_simulationData", "_pivotOffset", (0.0, 0.0, 0.0), _vec3),
        emissive_light_preset=emissive_light_preset,
        force_type=force_type,
        # The shipped masters store types 0, 1, 3 and 4 explicitly. Their
        # omitted mode (e.g. spherical spark bursts) is inferred to be 2.
        velocity_type=int(_read(sources, "_emitterDynamicData", "_velocityType", 2, _number)),
        gravity=float(_read(sources, "_simulationData", "_gravity", 0.0, _number)),
        external_force=external_force,
        optical_flow_texture=optical_flow_texture,
        optical_flow_strength=optical_flow_strength,
        depth_offset_texture=depth_offset_texture,
        depth_offset=depth_offset,
        depth_offset_is_temp=depth_offset_is_temp,
        temperature_lut=temperature_lut,
        temperature_brightness=effective_temp_bright,
        distortion_only=distortion_only,
        beam_curve_height=beam_curve_height,
        beam_curve_power=beam_curve_power,
    )


def _bell(t: float) -> float:
    return max(0.0, math.sin(math.pi * max(0.0, min(1.0, t))))


def _variation_id(node: ReflectNode, name: str) -> Optional[int]:
    value = node.value(name)
    if value is not None and value.type_name == "EmitterVariationID" and len(value.raw) == 4:
        return int.from_bytes(value.raw, "little")
    return None


def _nonspawning_subemitters(
    variations: Sequence[ReflectNode], sources: Mapping[int, Sequence[_Source]],
) -> set[int]:
    """Suppress only proven parent-driven births from a zero-count ancestor.

    Draw visibility does not stop a carrier. Match both directions of the link by
    unique variation IDs, not array positions, and leave unknown graphs intact.
    This does not approximate trigger timing or recover a moving carrier's path.
    """
    indices: dict[int, List[int]] = {}
    for index, variation in enumerate(variations):
        identity = _variation_id(variation, "_emitterVariationID")
        if identity is not None:
            indices.setdefault(identity, []).append(index)
    unique = {identity: matches[0] for identity, matches in indices.items() if len(matches) == 1}
    children: dict[int, set[int]] = {}
    for identity, parent in unique.items():
        links = variations[parent].child("_subEmitterDataList")
        for link in links if isinstance(links, tuple) else ():
            child = unique.get(_variation_id(link, "_subEmitterVariationID"))
            if (child not in sources
                    or _variation_id(variations[child], "_superEmitterVariationID") != identity
                    or _read(sources[child], "_spawnData", "_emitterSpawnType", None, _number) != 1):
                continue
            children.setdefault(parent, set()).add(child)
    inactive = {index for index, inputs in sources.items()
                if _read(inputs, "_spawnData", "_spawnCountMax", None, _number) == 0}
    pending = list(inactive)
    suppressed: set[int] = set()
    while pending:
        for child in children.get(pending.pop(), ()):
            suppressed.add(child)
            if child not in inactive:
                inactive.add(child)
                pending.append(child)
    return suppressed


def _sub_emitter_links(
    variations: Sequence[ReflectNode],
    sources: Mapping[int, Sequence[_Source]],
    suppressed: set[int],
) -> Tuple[Tuple[int, ...], Tuple[dict, ...]]:
    """Collect active parent-child sub-emitter carrier indices and trigger links."""

    indices: dict[int, List[int]] = {}
    for index, variation in enumerate(variations):
        identity = _variation_id(variation, "_emitterVariationID")
        if identity is not None:
            indices.setdefault(identity, []).append(index)
    unique = {identity: matches[0] for identity, matches in indices.items() if len(matches) == 1}
    carrier_indices: List[int] = []
    links_out: List[dict] = []
    for identity, parent in unique.items():
        if parent in suppressed:
            continue
        links = variations[parent].child("_subEmitterDataList")
        for link in links if isinstance(links, tuple) else ():
            child = unique.get(_variation_id(link, "_subEmitterVariationID"))
            if (
                child is None
                or child in suppressed
                or child not in sources
                or _variation_id(variations[child], "_superEmitterVariationID") != identity
                or _read(sources[child], "_spawnData", "_emitterSpawnType", None, _number) != 1
            ):
                continue
            if parent not in carrier_indices:
                carrier_indices.append(parent)
            trigger = int(_number(link, "_subEmitterType", 0))
            inherit_vel = float(_number(link, "_inheritParentVelocityRate", 0.0))
            interval = float(_number(link, "_subSpawnInterval", 0.0))
            links_out.append({
                "parent_source_index": parent,
                "child_source_index": child,
                "trigger": trigger,
                "inherit_velocity": inherit_vel,
                "spawn_interval": interval,
            })
    return tuple(carrier_indices), tuple(links_out)


#: The colour curve's fourth channel is a temperature and the ramp is written over a
#: normalised one, but nothing in the binaries says what the temperature's units are, and
#: the corpus does not agree with itself: across forty shipped effects the channel tops out
#: at 1.4 on one fire, 10 on an artifact aura, 268 on another, and 2039 on a third. A fixed
#: divisor therefore reads most curves at the very bottom of their ramp, which is where the
#: ramp is nearly black -- the fire sweep drew in (0.004, 0, 0), a red so dark it read as
#: soot. Each curve is normalised by its own hottest sample instead, so an emitter's hottest
#: moment reads the top of its own ramp and the curve's shape still moves the hue over the
#: particle's life. The fire sweep then lands on the ramp's (1.0, 0.12, 0.03), which is the
#: same orange its own sibling emitter carries as an emissive colour.


def _is_non_trivial_ramp(ramp: Ramp, samples: Optional[Sequence[Sequence[float]]] = None) -> bool:
    """Return False when `_temperatureColorSpline` is absent or only the flat `(1,1,1,1)` default."""

    if samples:
        for ch_idx, ch in enumerate(samples[:4]):
            if not ch:
                continue
            vals = [float(v) for v in ch]
            if max(vals) - min(vals) > 1e-3:
                return True
            if ch_idx < 3 and any(abs(v - 1.0) > 1e-3 for v in vals):
                return True
        return False
    if not ramp:
        return False
    for ch_idx, ch in enumerate(ramp[:4]):
        if not ch:
            continue
        ys = [float(y) for _x, y in ch]
        if max(ys) - min(ys) > 1e-3:
            return True
        if ch_idx < 3 and any(abs(y - 1.0) > 1e-3 for y in ys):
            return True
    return False


def _build_temperature_lut(
    ramp: Ramp,
    samples: Optional[Sequence[Sequence[float]]],
    *,
    count: int = CURVE_SAMPLES,
) -> Tuple[Tuple[float, float, float, float], ...]:
    """Sample a 4-channel `(R, G, B, intensity)` temperature LUT at `count` stops in `0..1`."""

    out: List[Tuple[float, float, float, float]] = []
    if samples and len(samples) >= 3 and any(samples[:3]):
        def eval_s(ch_idx: int, x: float, default: float) -> float:
            if ch_idx >= len(samples) or not samples[ch_idx]:
                return default
            row = samples[ch_idx]
            if len(row) == 1:
                return float(row[0])
            pos = max(0.0, min(1.0, x)) * (len(row) - 1)
            lo = int(math.floor(pos))
            hi = min(len(row) - 1, lo + 1)
            f = pos - lo
            return float(row[lo]) + (float(row[hi]) - float(row[lo])) * f

        for k in range(count):
            t = k / max(1, count - 1)
            out.append((
                max(0.0, eval_s(0, t, 1.0)),
                max(0.0, eval_s(1, t, 1.0)),
                max(0.0, eval_s(2, t, 1.0)),
                max(0.0, eval_s(3, t, 1.0)),
            ))
        return tuple(out)
    for k in range(count):
        t = k / max(1, count - 1)
        intensity = _evaluate_points(ramp[3], t) if len(ramp) > 3 and ramp[3] else 1.0
        out.append((
            max(0.0, _evaluate_points(ramp[0], t) if len(ramp) > 0 and ramp[0] else 1.0),
            max(0.0, _evaluate_points(ramp[1], t) if len(ramp) > 1 and ramp[1] else 1.0),
            max(0.0, _evaluate_points(ramp[2], t) if len(ramp) > 2 and ramp[2] else 1.0),
            max(0.0, intensity),
        ))
    return tuple(out)


def _colors_over_life(color_curve: Sequence[Sequence[float]], ramp: Ramp, temperature_brightness: float, emissive: Vec3) -> Tuple[Vec3, ...]:
    """The colour curve's RGB plus the temperature ramp read at the sample's temperature
    (the fourth channel over the curve's own hottest sample), times `_temperatureBrightness`;
    without a colour curve, the emitter's `_emissiveColor` throughout. Not scaled by the
    emissive brightness: the renderer applies it once before tone mapping."""

    if not color_curve:
        return tuple((max(0.0, emissive[0]), max(0.0, emissive[1]), max(0.0, emissive[2])) for _ in range(CURVE_SAMPLES))
    active_ramp = _is_non_trivial_ramp(ramp)
    hottest = max((float(sample[3]) for sample in color_curve if len(sample) > 3), default=0.0)
    out: List[Vec3] = []
    for sample in color_curve:
        rgb = [max(0.0, float(v)) for v in list(sample[:3]) + [0.0] * (3 - len(sample[:3]))]
        if active_ramp and len(sample) > 3 and hottest > 0.0:
            temperature = float(sample[3]) / hottest
            if temperature > 0.0:
                warm = _ramp_color(ramp, temperature)
                rgb = [rgb[i] + warm[i] * temperature_brightness for i in range(3)]
        out.append((rgb[0], rgb[1], rgb[2]))
    if all(max(c) <= 1e-6 for c in out):
        return tuple((max(0.0, emissive[0]), max(0.0, emissive[1]), max(0.0, emissive[2])) for _ in out)
    return tuple(out)


def _paem_path_from_name(raw_name: str) -> str:
    cleaned = str(raw_name or "").strip().replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.casefold() == "none":
        return ""
    if cleaned.lower().startswith("effect/") and cleaned.lower().endswith(".paem"):
        return cleaned
    stem = cleaned.split("/", 1)[-1] if cleaned.startswith("emitter/") else cleaned.rsplit("/", 1)[-1]
    if stem.lower().endswith(".paem"):
        stem = stem[:-5]
    return f"effect/binary__/emitter/{stem}.paem" if stem else ""


def emitter_paths_of(document: EffectDocument) -> Tuple[str, ...]:
    """External `.paem` paths referenced by `document`, including null-`_internalEmitterData` variations."""

    paths = list(_core_emitter_paths_of(document))
    variations = document.root.child("_emitterVariationDataArray")
    for variation in variations if isinstance(variations, tuple) else ():
        if _first_child(variation, "_internalEmitterData") is not None:
            continue
        name_value = variation.value("_emitterDataName")
        if name_value is None:
            continue
        candidate = _paem_path_from_name(str(name_value.value or ""))
        if candidate and candidate not in paths:
            paths.append(candidate)
    return tuple(paths)


def build_effect_preview(
    stem: str,
    document: EffectDocument,
    *,
    emitter_documents: Mapping[str, EffectDocument] = _NOTHING,
    layouts: Mapping[str, EmitterLayout] = _NOTHING,
    preset_documents: Mapping[str, EffectDocument] = _NOTHING,
    meshes: Mapping[str, Sequence[Vec3]] = _NOTHING,
    light_preset_nits: Mapping[str, float] = _NOTHING,
) -> EffectPreview:
    """The preview of `document` (an effect, `.pae`), with its emitter files decoded in
    `emitter_documents` (archive path -> document), their `layouts` for positional
    overrides, the render presets in `preset_documents` (preset name -> document; what
    the emitter file leaves unsaid comes from the `_renderGroupPreset` it names, and its
    emissive colour is the preset's unless `_overridePresetColor` says otherwise), and
    `meshes` (archive path of a spawn mesh -> its vertices)."""

    notes: List[str] = []
    emitters: List[EmitterPreview] = []
    editor_emitters = []
    sources_by_index: dict[int, Sequence[_Source]] = {}
    paths = emitter_paths_of(document)
    variations = document.root.child("_emitterVariationDataArray")
    variations = variations if isinstance(variations, tuple) else ()
    emitters_by_index: dict[int, EmitterPreview] = {}
    from dataclasses import replace
    for index, variation in enumerate(variations):
        name_value = variation.value("_emitterDataName")
        name = str(name_value.value) if name_value is not None else f"emitter {index}"
        embedded = _first_child(variation, "_internalEmitterData")
        base_doc = None
        if embedded is None:
            path = _paem_path_from_name(name)
            if path and emitter_documents:
                base_doc = emitter_documents.get(path)
                if base_doc is None:
                    target_name = path.rsplit("/", 1)[-1].casefold()
                    base_doc = next(
                        (doc for key, doc in emitter_documents.items() if key.rsplit("/", 1)[-1].casefold() == target_name),
                        None,
                    )
            if base_doc is None:
                notes.append(f"{name}: no embedded emitter data")
                continue
            sources = [_Source(base_doc.root, EmitterLayout())]
        else:
            path = embedded.type_name.lstrip("/")
            sources = [_Source(embedded, (layouts.get(path) if layouts else None) or EmitterLayout())]
            base_doc = emitter_documents.get(path) if emitter_documents else None
            if base_doc is not None:
                sources.append(_Source(base_doc.root, EmitterLayout()))
            elif embedded.type_name != "EmitterData":
                notes.append(
                    f"{name}: the emitter file {path.rsplit('/', 1)[-1]} is not in the archives; the effect's own overrides "
                    "describe it, and what they leave out is what a shipped emitter typically does"
                )
        preset_name = _string_from(sources, "_renderGroupPreset")
        preset = preset_documents.get(preset_name) if preset_name and preset_documents else None
        if preset is not None:
            sources.append(_Source(preset.root, EmitterLayout()))
        simulation_name = _string_from(sources, "_simulationGroupPreset")
        simulation = preset_documents.get(("simulation", simulation_name)) if simulation_name else None
        if simulation is not None:
            sources.append(_Source(simulation.root, EmitterLayout(), "_simulationData"))
        elif simulation_name:
            notes.append(f"{name}: simulation preset {simulation_name} is missing")
        sources_by_index[index] = sources
        enabled = bool(_read(sources, "", "_enableParticleRender", 1, _number))
        field_names = set()
        for holder in (document, base_doc, preset, simulation):
            if holder is not None:
                reachable = {n.type_name for source in sources for n in source.node.walk()}
                field_names.update(m.name for t in holder.types if t.type_name in reachable for m in t.members)
        field_values = {"_spawnVolumeType": (2,), "_surfaceDensity": (10000.0,), "_useUniformSurfaceDensity": (0,),
                        "_particleLookAtSpawnNormal": (0,)}
        for source in reversed(sources):
            for value in source.node.all_values():
                if value.kind not in (0, 2):
                    continue
                decoded = value.value
                if isinstance(decoded, (int, float)) or (isinstance(decoded, tuple) and len(decoded) <= 4 and all(isinstance(v, (int, float)) for v in decoded)):
                    field_values[value.name] = decoded if isinstance(decoded, tuple) else (decoded,)
        field_values['_alignMode'] = (_alignment_mode(sources),)
        inline_embedded = embedded is not None and embedded.type_name == "EmitterData"
        editor_emitters.append({"index": index, "name": name, "enabled": enabled, "fields": sorted(field_names), "values": field_values, "resolved": document.walk_complete and (bool(base_doc and base_doc.walk_complete) or inline_embedded)})
        raw_built = _emitter_preview(name, sources, meshes, notes if enabled else [], emitter_file_read=base_doc is not None or inline_embedded)
        nit_table = light_preset_nits or DEFAULT_LIGHT_PRESET_NITS
        preset_key = raw_built.emissive_light_preset.strip().lower()
        preset_nits = float(nit_table.get(preset_key, DEFAULT_LIGHT_PRESET_NITS.get(preset_key, 0.0))) if preset_key else 0.0
        built = replace(
            raw_built,
            source_index=index,
            tracking_position_speed=_number(variation, "_trackingPositionSpeed", 0.0),
            precomputed_emissive=_vec3(variation, "_precomputeEmissiveLightLinearColor", (0.0, 0.0, 0.0)),
            emissive_preset_nits=preset_nits,
        )
        emitters_by_index[index] = built
        if enabled:
            emitters.append(built)
    suppressed = _nonspawning_subemitters(variations, sources_by_index)
    emitters = [emitter for emitter in emitters if emitter.source_index not in suppressed]
    carrier_indices, sub_links = _sub_emitter_links(variations, sources_by_index, suppressed)
    drawn_indices = {emitter.source_index for emitter in emitters}
    carriers = tuple(
        emitters_by_index[idx]
        for idx in carrier_indices
        if idx in emitters_by_index and idx not in drawn_indices
    )
    box_min = _vec3(document.root, "_boundingBoxMin", (-0.5, -0.5, -0.5))
    box_max = _vec3(document.root, "_boundingBoxMax", (0.5, 0.5, 0.5))
    if not emitters and not paths:
        notes.append("the effect names no emitters")
    return EffectPreview(
        stem=stem,
        emitters=tuple(emitters),
        box_min=box_min,
        box_max=box_max,
        notes=tuple(dict.fromkeys(notes)),
        editor_emitters=tuple(editor_emitters),
        carriers=carriers,
        sub_emitter_links=sub_links,
    )


class _SnapshotLike(Protocol):
    def has_entry(self, path: str) -> bool: ...
    def payload(self, path: str) -> bytes: ...


def preview_effect_from_snapshot(
    snapshot: _SnapshotLike,
    effect_reference: str,
    look: Optional[LookLike] = None,
    *,
    parse_mesh: Optional[Callable[[bytes, str], object]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> EffectPreview:
    """Read `effect_reference` (`<stem>.pae` or a stem) and everything it names out of the
    archives, apply `look` the way the plan will (:func:`apply_effect_look` on the effect,
    its emitters and its render presets), and build the preview. Spawn meshes are parsed
    with `parse_mesh` (default: the app's mesh parser); one that fails to read is a note,
    not an error. Expensive archive, binary and spawn-mesh stages observe
    ``cancelled`` so a superseded placement request can leave the worker lane promptly."""

    from cdmw.core.effect_binary import decode_effect_binary
    from cdmw.core.effect_edit import apply_effect_look, emitter_layout_of, preset_names_of, preset_path
    from cdmw.domain.new_item.effect_authoring import split_effect_reference
    from cdmw.services.new_item_snapshot import EFFECT_DIR

    def check_cancelled() -> None:
        if cancelled is not None and cancelled():
            raise RunCancelled

    check_cancelled()
    stem = split_effect_reference(effect_reference)[0]
    effect_path = "".join((EFFECT_DIR, stem, ".pae"))
    if not snapshot.has_entry(effect_path):
        raise KeyError(f"the archives have no {effect_path}")
    source = snapshot.payload(effect_path)
    if look is not None:
        from cdmw.services.effect_recipe import compile_effect_recipe
        source = compile_effect_recipe(snapshot, source, look, cancelled=cancelled or (lambda: False))
    check_cancelled()
    document = decode_effect_binary(source)
    emitter_documents: dict = {}
    layouts: dict = {}
    emitter_sources: dict = {}
    for emitter_path in emitter_paths_of(document):
        check_cancelled()
        if not snapshot.has_entry(emitter_path):
            continue
        data = snapshot.payload(emitter_path)
        check_cancelled()
        emitter_sources[emitter_path] = data
        layouts[emitter_path] = emitter_layout_of(decode_effect_binary(data))
    preset_sources: dict = {}
    referenced_presets = list(preset_names_of(document))
    for data in emitter_sources.values():
        check_cancelled()
        referenced_presets.extend(preset_names_of(decode_effect_binary(data)))
    for kind, name in referenced_presets:
        check_cancelled()
        key = name if kind == "render" else (kind, name)
        if key in preset_sources:
            continue
        path = preset_path(kind, name)
        if snapshot.has_entry(path):
            preset_sources[key] = snapshot.payload(path)
    apply = look is not None and not getattr(look, "is_default", False)
    if apply:
        check_cancelled()
        source, _report = apply_effect_look(source, look, emitter_layouts=layouts)
        check_cancelled()
        document = decode_effect_binary(source)
    for emitter_path, data in emitter_sources.items():
        check_cancelled()
        if apply:
            data, _report = apply_effect_look(data, look)
        emitter_documents[emitter_path] = decode_effect_binary(data)
    preset_documents = {}
    for name, data in preset_sources.items():
        check_cancelled()
        if apply:
            data, _report = apply_effect_look(data, look)
        preset_documents[name] = decode_effect_binary(data)
    meshes: dict = {}
    surfaces: dict = {}
    parser = parse_mesh
    if parser is None:
        from cdmw.modding.mesh_parser import parse_mesh as _parse_mesh

        parser = _parse_mesh
    for holder in (document, *emitter_documents.values()):
        for node in holder.root.walk():
            check_cancelled()
            value = node.value("_spawnMeshSurfaceFileName")
            if value is None or not str(value.value or "") or str(value.value) in meshes:
                continue
            path = str(value.value)
            if not snapshot.has_entry(path):
                continue
            try:
                check_cancelled()
                parsed = parser(snapshot.payload(path), path.rsplit("/", 1)[-1])
                check_cancelled()
                from cdmw.services.effect_spawn_surface import spawn_surface_geometry
                surfaces[path] = spawn_surface_geometry(parsed, check_cancelled)
                from cdmw.services.effect_preview_geometry import sample_spawn_surface
                vertices = sample_spawn_surface(parsed, SURFACE_POINTS, check_cancelled)
                if not vertices:
                    vertices = _sample_parsed_mesh_surface(parsed, SURFACE_POINTS)
            except RunCancelled:
                raise
            except Exception:  # noqa: BLE001 - a spawn mesh that does not parse is a spread, and a note
                vertices = []
            if vertices:
                meshes[path] = vertices
    check_cancelled()
    light_preset_nits: Mapping[str, float] = DEFAULT_LIGHT_PRESET_NITS
    if snapshot.has_entry("miscellaneous/lightpreset.xml"):
        light_preset_nits = parse_light_preset_nits(snapshot.payload("miscellaneous/lightpreset.xml"))
    preview = build_effect_preview(stem, document, emitter_documents=emitter_documents, layouts=layouts, preset_documents=preset_documents, meshes=meshes, light_preset_nits=light_preset_nits)
    from dataclasses import replace
    from cdmw.services.effect_spline_track import bake_spline_xml
    from cdmw.services.effect_vector_field import VectorFieldDecodeError, decode_vector_field_dds

    vector_fields: dict = {}
    spline_tracks: dict = {}
    for emitter in (*preview.emitters, *preview.carriers):
        vf_path = str(emitter.vector_field.get("path") or "").strip() if isinstance(emitter.vector_field, dict) else ""
        if vf_path and vf_path not in vector_fields:
            for candidate in (vf_path, vf_path.lower()):
                if snapshot.has_entry(candidate):
                    try:
                        decoded = decode_vector_field_dds(snapshot.payload(candidate), path=vf_path)
                        vector_fields[vf_path] = decoded.to_dict()
                    except VectorFieldDecodeError:
                        pass
                    break
        sp_path = str(emitter.spline_track.get("path") or "").strip() if isinstance(emitter.spline_track, dict) else ""
        if sp_path and sp_path not in spline_tracks:
            candidates = (
                sp_path,
                f"miscellaneous/{sp_path}",
                f"{sp_path}.spline",
                f"miscellaneous/{sp_path}.spline",
                f"miscellaneous/{sp_path}.xml",
                f"{sp_path}.spline2d",
                f"miscellaneous/{sp_path}.spline2d",
            )
            for candidate in candidates:
                if snapshot.has_entry(candidate):
                    baked = bake_spline_xml(snapshot.payload(candidate), path=sp_path, target_name=sp_path)
                    if baked is not None:
                        spline_tracks[sp_path] = baked.to_dict()
                    break

    preview = replace(
        preview,
        emitters=tuple(replace(emitter, spawn_surface=surfaces.get(emitter.spawn_mesh, {})) for emitter in preview.emitters),
        carriers=tuple(replace(carrier, spawn_surface=surfaces.get(carrier.spawn_mesh, {})) for carrier in preview.carriers),
        vector_fields=vector_fields,
        spline_tracks=spline_tracks,
    )
    from cdmw.services.effect_preview_geometry import load_particle_geometry

    return load_particle_geometry(preview, snapshot, parser, check_cancelled)


#: The rest after a one-shot effect finishes before the preview plays it again.
REPLAY_PAUSE_SECONDS = 0.5


def replay_seconds(preview: Optional[EffectPreview]) -> float:
    """One play of a one-shot effect plus a short rest, for the viewer's Loop playback;
    0 when an emitter loops or keeps an infinite-life particle, since that effect never
    finishes. Follows the viewer's own timing: start delay, spawning time over every
    repeat, the longest life, all at the emitter's simulation speed."""

    if preview is None or not preview.emitters:
        return 0.0
    longest = 0.0
    for emitter in preview.emitters:
        if emitter.loop or emitter.infinite_life:
            return 0.0
        spawning = emitter.spawn_time * max(1, emitter.loop_count) if emitter.spawn_time > 0 else 0.0
        span = max(emitter.start_delay) + spawning + max(emitter.life)
        longest = max(longest, span / max(0.01, emitter.simulation_speed))
    return min(3600.0, longest + REPLAY_PAUSE_SECONDS) if longest > 0 else 0.0


def _emitter_payload(emitter: EmitterPreview) -> dict:
    item = asdict(emitter)
    item["life"] = list(emitter.life)
    item["spread"] = list(emitter.spread)
    item["points"] = [list(p) for p in emitter.points]
    item["force"] = [list(emitter.force[0]), list(emitter.force[1])]
    item["scale"] = [list(emitter.scale[0]), list(emitter.scale[1])]
    item["rotation"] = list(emitter.rotation)
    item["scale_over_life"] = list(emitter.scale_over_life)
    item["alpha_over_life"] = list(emitter.alpha_over_life)
    item["color_over_life"] = [list(c) for c in emitter.color_over_life]
    item["emissive_color"] = list(emitter.emissive_color)
    item["sequence"] = list(emitter.sequence)
    item["logical_sequence"] = list(emitter.logical_sequence)
    item["beam_axis"] = list(emitter.beam_axis)
    item["particle_average_distance"] = list(emitter.particle_average_distance)
    item["uv_tiling_offset"] = list(emitter.uv_tiling_offset)
    item["precomputed_emissive"] = list(emitter.precomputed_emissive)
    if emitter.temperature_lut:
        item["temperature_lut"] = [list(stop) for stop in emitter.temperature_lut]
    return item


def effect_preview_json(preview: EffectPreview) -> str:
    """The preview as the viewer reads it: `effect_preview.json`, schema 1."""

    payload = {
        "schema": 1,
        "stem": preview.stem,
        "box_min": list(preview.box_min),
        "box_max": list(preview.box_max),
        "notes": list(preview.notes),
        "emitters": [_emitter_payload(emitter) for emitter in preview.emitters],
        "active_layer": preview.active_layer,
    }
    if preview.carriers:
        payload["carriers"] = [_emitter_payload(carrier) for carrier in preview.carriers]
    if preview.sub_emitter_links:
        payload["sub_emitter_links"] = [dict(link) for link in preview.sub_emitter_links]
    if preview.vector_fields:
        payload["vector_fields"] = dict(preview.vector_fields)
    if preview.spline_tracks:
        payload["spline_tracks"] = dict(preview.spline_tracks)
    return json.dumps(payload, indent=1)
