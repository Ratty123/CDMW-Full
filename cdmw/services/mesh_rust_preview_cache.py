"""Rust Archive Preview packages derived from shared Preview Core output."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import shutil
import struct
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cdmw.core.filesystem import filesystem_path, logical_path, resolve_logical_path
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.material_layer_uv import detail_mask_sources
from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.rendering.dotnet_preview_package_cache import (
    acquire_dotnet_preview_package_cache_lease_for_path,
    create_dotnet_preview_package_staging_dir,
    dotnet_preview_package_cache_build_lock,
    lookup_dotnet_preview_package_cache,
    release_dotnet_preview_package_staging_dir,
    store_dotnet_preview_package_cache,
)
from cdmw.services.json_file_facts import json_file_fact, register_json_file_fact
from cdmw.services.mesh_dotnet_reference_composite import (
    decode_dotnet_native_preview_package,
)
from cdmw.services.mesh_rust_contract import (
    RUST_MESH_AUTHORING_PACKAGE,
    RUST_PREVIEW_BACKEND,
    RUST_PREVIEW_PACKAGE,
)
from cdmw.services.mesh_rust_preview_package import (
    RustPreviewPackage,
    _PREVIEW_CORE_MATERIAL_GRAPH_VERSION,
    _PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION,
    _PREVIEW_CORE_SCHEMA_MINIMUM,
    _PREVIEW_MANIFEST_MAX_BYTES,
    build_rust_preview_package,
    build_rust_preview_package_from_preview_core,
    build_rust_preview_prewarm_package,
    normalize_rust_preview_material_quality,
    rust_preview_package_from_path,
    semantic_initial_view,
    validate_rust_preview_package,
)
from cdmw.services.preview_part_list import preview_part_list

_PYTHON_MODEL_PREVIEW_SOURCE_MANIFEST = {
    # Schema 8 replaces cached vertical framing of horizontal placement grids.
    "schema_version": 8,
    # Rebuild imported previews that omitted separate non-DDS PBR maps.
    "material_semantics_version": 2,
    "material_graph_version": 1,
}


def _python_model_cache_identity(profile: str, identity: str, view_axis: str) -> str:
    axis = str(view_axis or "").strip().lower()
    if axis:
        # The shared cache consumes only version fields from source_manifest.
        # Encode framing in the identity so both publishing and early lookup use it.
        return "python-semantic:" + json.dumps([profile, identity, axis], separators=(",", ":"))
    return f"python:{profile}:{identity}"


_CLOTH_PARTICLE = struct.Struct("<3f")
_CLOTH_PIN = struct.Struct("<f")
_CLOTH_CONSTRAINT = struct.Struct("<2i2f")
_MAX_CLOTH_PARTICLES = 2_000_000
_MAX_CLOTH_CONSTRAINTS = 4_000_000
_LOGGER = logging.getLogger(__name__)
# Rebuild previews whose layer graph lacks the legacy families' dye rows or the
# Ver2 overlay and blend layer rows.
# Source DDS caches stay reusable; only derived renderer packages change.
# 21: packages from before imported maps were rounded up to whole blocks still hold
# textures the renderer refuses, and a placement package's key names only the model.
RUST_PREVIEW_CACHE_SCHEMA = 21


def _cancelled(callback: Callable[[], bool] | None) -> bool:
    return bool(callback is not None and callback())


def _check_cancelled(callback: Callable[[], bool] | None) -> None:
    if _cancelled(callback):
        raise RunCancelled("preview package preparation cancelled.")


def _safe_int(value: object, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def _safe_float(value: object, fallback: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return result if math.isfinite(result) else fallback


def _vec3(value: object) -> tuple[float, float, float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)) or len(value) < 3:
        return None
    parsed = tuple(_safe_float(component, float("nan")) for component in value[:3])
    return parsed if all(math.isfinite(component) for component in parsed) else None  # type: ignore[return-value]


def _package_child(package_dir: Path, value: object) -> Path | None:
    text = str(value or "").strip().replace("/", os.sep)
    if not text:
        return None
    try:
        root = package_dir.resolve()
        child = (root / text).resolve()
        child.relative_to(root)
    except (OSError, ValueError):
        return None
    return child


def _read_exact_records(
    path: Path | None,
    record: struct.Struct,
    count: int,
    *,
    cancelled: Callable[[], bool] | None,
) -> tuple[tuple[object, ...], ...]:
    if path is None or count <= 0 or not path.is_file():
        return ()
    try:
        if path.stat().st_size != count * record.size:
            return ()
        payload = path.read_bytes()
    except OSError:
        return ()
    _check_cancelled(cancelled)
    try:
        return tuple(struct.iter_unpack(record.format, payload))
    except struct.error:
        return ()


def rust_preview_overlays_from_preview_core_package(
    package_path: Path | str,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Translate Preview Core skeleton/PBD resources into scene overlay data."""

    package_dir = Path(package_path).expanduser().resolve()
    try:
        manifest = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Preview-core overlay manifest is missing or invalid.") from exc
    if not isinstance(manifest, Mapping):
        raise ValueError("Preview-core overlay manifest is not a JSON object.")
    center = _vec3(manifest.get("normalization_center"))
    scale = _safe_float(manifest.get("normalization_scale"), 0.0)
    if center is None or abs(scale) <= 1.0e-12:
        raise ValueError("Preview-core overlay normalization is invalid.")

    result: dict[str, object] = {}
    skeleton = manifest.get("skeleton_overlay")
    if isinstance(skeleton, Mapping):
        result["skeleton"] = copy.deepcopy(dict(skeleton))

    raw_batches = manifest.get("batches", ())
    if not isinstance(raw_batches, Sequence) or isinstance(raw_batches, (str, bytes, bytearray)):
        return result
    particles: list[list[float]] = []
    pins: list[float] = []
    constraints: list[list[int]] = []
    cloth_settings: Mapping[str, object] | None = None
    for batch in raw_batches:
        _check_cancelled(cancelled)
        if not isinstance(batch, Mapping) or not bool(batch.get("cloth_enabled", False)):
            continue
        particle_count = _safe_int(batch.get("cloth_particle_count"), 0)
        constraint_count = _safe_int(batch.get("cloth_constraint_count"), 0)
        if particle_count <= 0 or particle_count > _MAX_CLOTH_PARTICLES:
            raise ValueError("Preview-core cloth particle count is invalid.")
        if constraint_count < 0 or constraint_count > _MAX_CLOTH_CONSTRAINTS:
            raise ValueError("Preview-core cloth constraint count is invalid.")
        particle_rows = _read_exact_records(
            _package_child(package_dir, batch.get("cloth_particle_file")),
            _CLOTH_PARTICLE,
            particle_count,
            cancelled=cancelled,
        )
        pin_rows = _read_exact_records(
            _package_child(package_dir, batch.get("cloth_pin_file")),
            _CLOTH_PIN,
            particle_count,
            cancelled=cancelled,
        )
        constraint_rows = _read_exact_records(
            _package_child(package_dir, batch.get("cloth_constraint_file")),
            _CLOTH_CONSTRAINT,
            constraint_count,
            cancelled=cancelled,
        )
        if len(particle_rows) != particle_count or len(pin_rows) != particle_count:
            raise ValueError("Preview-core cloth particle resources are incomplete or corrupt.")
        if len(constraint_rows) != constraint_count:
            raise ValueError("Preview-core cloth constraint resources are incomplete or corrupt.")
        offset = len(particles)
        for row in particle_rows:
            particles.append(
                [
                    _safe_float(row[0]) / scale + center[0],
                    _safe_float(row[1]) / scale + center[1],
                    _safe_float(row[2]) / scale + center[2],
                ]
            )
        pins.extend(max(0.0, min(1.0, _safe_float(row[0]))) for row in pin_rows)
        for row in constraint_rows:
            a = _safe_int(row[0], -1)
            b = _safe_int(row[1], -1)
            if 0 <= a < particle_count and 0 <= b < particle_count and a != b:
                constraints.append([offset + a, offset + b])
        if cloth_settings is None:
            cloth_settings = batch

    if particles:
        settings = cloth_settings or {}
        raw_colliders = manifest.get("cloth_colliders", ())
        colliders = (
            copy.deepcopy(list(raw_colliders))
            if isinstance(raw_colliders, Sequence) and not isinstance(raw_colliders, (str, bytes, bytearray))
            else []
        )
        result["cloth"] = {
            "schema_version": 1,
            "enabled": True,
            "paused": False,
            "show_pins": False,
            "show_colliders": False,
            "wind_strength": 0.0,
            "wind_direction_degrees": 35.0,
            "reset_generation": 0,
            "gravity": _safe_float(settings.get("cloth_gravity"), -10.0),
            "damping": _safe_float(settings.get("cloth_damping"), 0.65),
            "air_resistance": _safe_float(settings.get("cloth_air_resistance"), 1.0),
            "wind_response": _safe_float(settings.get("cloth_wind_response"), 0.4),
            "solver_iterations": max(1, _safe_int(settings.get("cloth_solver_iterations"), 30)),
            "particles": particles,
            "pin_weights": pins,
            "constraints": constraints,
            "colliders": colliders,
        }
    return result


def parsed_mesh_from_model_preview(model: object) -> ParsedMesh:
    """Adapt the Python preview decoder result to the canonical package input."""

    center = _vec3(getattr(model, "normalization_center", (0.0, 0.0, 0.0))) or (0.0, 0.0, 0.0)
    scale = _safe_float(getattr(model, "normalization_scale", 1.0), 1.0)
    if abs(scale) <= 1.0e-12:
        scale = 1.0
    submeshes: list[SubMesh] = []
    for fallback_index, source in enumerate(tuple(getattr(model, "meshes", ()) or ())):
        positions = [
            (
                _safe_float(position[0]) / scale + center[0],
                _safe_float(position[1]) / scale + center[1],
                _safe_float(position[2]) / scale + center[2],
            )
            for position in tuple(getattr(source, "positions", ()) or ())
            if isinstance(position, Sequence) and len(position) >= 3
        ]
        raw_indices = tuple(getattr(source, "indices", ()) or ())
        indices = [_safe_int(value, -1) for value in raw_indices]
        faces = [
            (indices[offset], indices[offset + 1], indices[offset + 2])
            for offset in range(0, len(indices) - 2, 3)
            if all(0 <= indices[offset + corner] < len(positions) for corner in range(3))
        ]
        if not positions or not faces:
            continue
        source_index = _safe_int(getattr(source, "source_submesh_index", fallback_index), fallback_index)
        submesh = SubMesh(
            name=str(getattr(source, "editor_part_name", "") or f"part_{source_index}"),
            material=str(getattr(source, "material_name", "") or ""),
            texture=str(getattr(source, "texture_name", "") or ""),
            vertices=positions,
            uvs=list(tuple(getattr(source, "texture_coordinates", ()) or ())),
            normals=list(tuple(getattr(source, "normals", ()) or ())),
            faces=faces,
            source_vertex_map=list(tuple(getattr(source, "source_vertex_indices", ()) or ())),
            source_vertex_map_authority="python_preview_decoder",
            vertex_count=len(positions),
            face_count=len(faces),
            source_index_count=len(faces) * 3,
        )
        copy_extra_submesh_attrs(source, submesh)
        setattr(submesh, "preview_role", str(getattr(source, "preview_role", "") or "archive_model"))
        setattr(
            submesh,
            "preview_source_asset_path",
            str(getattr(source, "preview_source_asset_path", "") or getattr(model, "path", "") or ""),
        )
        setattr(submesh, "cdmw_mesh_edit_topology_source_submesh_index", source_index)
        setattr(submesh, "cdmw_native_source_submesh_index", source_index)
        setattr(submesh, "cdmw_native_source_local_submesh_index", source_index)
        submeshes.append(submesh)
    if not submeshes:
        raise ValueError("Python preview decoder produced no canonical mesh geometry.")
    minimum = tuple(min(vertex[axis] for submesh in submeshes for vertex in submesh.vertices) for axis in range(3))
    maximum = tuple(max(vertex[axis] for submesh in submeshes for vertex in submesh.vertices) for axis in range(3))
    mesh = ParsedMesh(
        path=str(getattr(model, "path", "") or getattr(model, "source_path", "") or ""),
        format=str(getattr(model, "format", "") or "pac"),
        bbox_min=minimum,
        bbox_max=maximum,
        submeshes=submeshes,
        has_uvs=all(len(submesh.uvs) == len(submesh.vertices) for submesh in submeshes),
    )
    refresh_mesh_totals(mesh)
    setattr(mesh, "cdmw_preview_overlays", rust_preview_overlays_from_model(model))
    return mesh


def rust_preview_overlays_from_model(model: object) -> dict[str, object]:
    center = _vec3(getattr(model, "normalization_center", (0.0, 0.0, 0.0))) or (0.0, 0.0, 0.0)
    scale = _safe_float(getattr(model, "normalization_scale", 1.0), 1.0)
    if abs(scale) <= 1.0e-12:
        scale = 1.0

    def source_point(value: object) -> list[float]:
        point = _vec3(value) or (0.0, 0.0, 0.0)
        return [point[axis] / scale + center[axis] for axis in range(3)]

    result: dict[str, object] = {}
    physics = getattr(model, "physics_overlay", None)
    bones = []
    for bone in tuple(getattr(physics, "bones", ()) or ())[:4096]:
        bones.append(
            {
                "name": str(getattr(bone, "name", "") or ""),
                "index": _safe_int(getattr(bone, "index", -1), -1),
                "parent_index": _safe_int(getattr(bone, "parent_index", -1), -1),
                "parent_name": str(getattr(bone, "parent_name", "") or ""),
                "position": source_point(getattr(bone, "position", ())),
                "parent_position": source_point(getattr(bone, "parent_position", ())),
                "source_path": str(getattr(bone, "source_path", "") or ""),
            }
        )
    if bones:
        result["skeleton"] = {
            "schema_version": 1,
            "enabled": True,
            "read_only": True,
            "bone_count": len(bones),
            "pose_enabled": bool(getattr(physics, "skeleton_pose_enabled", False)),
            "selected_bone_index": _safe_int(
                getattr(physics, "skeleton_selected_bone_index", -1),
                -1,
            ),
            "bones": bones,
        }

    particles: list[list[float]] = []
    pins: list[float] = []
    constraints: list[list[int]] = []
    settings: object | None = None
    cloth = getattr(model, "cloth_preview", None)
    for batch in tuple(getattr(cloth, "batches", ()) or ()):
        offset = len(particles)
        batch_positions = tuple(getattr(batch, "positions", ()) or ())
        particles.extend(source_point(position) for position in batch_positions)
        batch_pins = tuple(getattr(batch, "pin_weights", ()) or ())
        pins.extend(
            max(0.0, min(1.0, _safe_float(batch_pins[index], 0.0)))
            if index < len(batch_pins)
            else 0.0
            for index in range(len(batch_positions))
        )
        for constraint in tuple(getattr(batch, "constraints", ()) or ()):
            a = _safe_int(getattr(constraint, "a", -1), -1)
            b = _safe_int(getattr(constraint, "b", -1), -1)
            if 0 <= a < len(batch_positions) and 0 <= b < len(batch_positions) and a != b:
                constraints.append([offset + a, offset + b])
        settings = settings or getattr(batch, "material_settings", None)
    if particles:
        colliders = []
        for shape in tuple(getattr(physics, "shapes", ()) or ())[:4096]:
            kind = str(getattr(shape, "shape_type", "") or "").strip().lower()
            if "capsule" in kind:
                colliders.append(
                    {
                        "kind": "capsule",
                        "a": source_point(getattr(shape, "capsule_start", ())),
                        "b": source_point(getattr(shape, "capsule_end", ())),
                        "radius": max(0.0, _safe_float(getattr(shape, "radius", 0.0)) / scale),
                    }
                )
            elif "sphere" in kind:
                colliders.append(
                    {
                        "kind": "sphere",
                        "center": source_point(getattr(shape, "center", ())),
                        "radius": max(0.0, _safe_float(getattr(shape, "radius", 0.0)) / scale),
                    }
                )
            elif "box" in kind or "aabb" in kind:
                colliders.append(
                    {
                        "kind": "aabb",
                        "a": source_point(getattr(shape, "bounds_min", ())),
                        "maximum": source_point(getattr(shape, "bounds_max", ())),
                    }
                )
        result["cloth"] = {
            "schema_version": 1,
            "enabled": True,
            "paused": False,
            "show_pins": False,
            "show_colliders": False,
            "wind_strength": 0.0,
            "wind_direction_degrees": 35.0,
            "reset_generation": 0,
            "gravity": _safe_float(getattr(settings, "gravity", -10.0), -10.0),
            "damping": _safe_float(getattr(settings, "damping", 0.65), 0.65),
            "air_resistance": _safe_float(getattr(settings, "air_resistance", 1.0), 1.0),
            "wind_response": _safe_float(getattr(settings, "wind_response", 0.4), 0.4),
            "solver_iterations": max(1, _safe_int(getattr(settings, "solver_iterations", 30), 30)),
            "particles": particles,
            "pin_weights": pins,
            "constraints": constraints,
            "colliders": colliders,
        }
    return result


def rust_preview_package_cache_key(
    archive_identity: str,
    *,
    sidecar_generation: int = 0,
    source_manifest: Mapping[str, object] | None = None,
) -> str:
    manifest = source_manifest if isinstance(source_manifest, Mapping) else {}
    payload = {
        "schema": RUST_PREVIEW_PACKAGE,
        "cache_schema": RUST_PREVIEW_CACHE_SCHEMA,
        "compiler_schema": RUST_MESH_AUTHORING_PACKAGE,
        "preview_backend": RUST_PREVIEW_BACKEND,
        "archive_identity": str(archive_identity or ""),
        "sidecar_generation": max(0, int(sidecar_generation)),
        "source_schema": _safe_int(manifest.get("schema_version"), 0),
        "source_material_semantics": _safe_int(manifest.get("material_semantics_version"), 0),
        "source_material_graph": _safe_int(manifest.get("material_graph_version"), 0),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def rust_preview_package_cache_root(cache_root: Path | str) -> Path:
    """Return the renderer-specific cache tier without touching legacy data."""

    return Path(cache_root) / "rust_wgpu_v1"


def _build_transient_package(
    cache_root: Path,
    builder: Callable[[Path], RustPreviewPackage],
    cancelled: Callable[[], bool] | None,
) -> RustPreviewPackage:
    _check_cancelled(cancelled)
    filesystem_path(cache_root).mkdir(parents=True, exist_ok=True)
    transient = logical_path(tempfile.mkdtemp(prefix="cdmw_rust_preview_", dir=os.fspath(filesystem_path(cache_root))))
    try:
        package = builder(transient / "package")
        _check_cancelled(cancelled)
        return package  # Successful output is transferred to the caller.
    except BaseException:
        shutil.rmtree(filesystem_path(transient), ignore_errors=True)
        raise


def _discard_undelivered_transient(package: RustPreviewPackage, cache_root: Path) -> None:
    """Release this request's private output if its consumer did not accept it."""

    package_dir = resolve_logical_path(package.package_dir)
    transient = package_dir.parent
    if (
        package_dir.name == "package"
        and transient.name.startswith("cdmw_rust_preview_")
        and transient.parent == resolve_logical_path(cache_root)
    ):
        shutil.rmtree(filesystem_path(transient), ignore_errors=True)


def build_or_lookup_rust_preview_package_with_builder(
    *,
    cache_root: Path,
    archive_identity: str,
    cache_mode: str,
    max_bytes: int,
    target_bytes: int,
    builder: Callable[[Path], RustPreviewPackage],
    cancelled: Callable[[], bool] | None = None,
    metadata: Mapping[str, object] | None = None,
) -> RustPreviewPackage:
    """Atomically cache a caller-composed immutable Rust preview package."""

    if str(cache_mode or "off").strip().lower() not in {"balanced", "aggressive"} or max_bytes <= 0:
        return _build_transient_package(Path(cache_root), builder, cancelled)
    cache_key = rust_preview_package_cache_key(
        f"composed:{archive_identity}",
        source_manifest=_PYTHON_MODEL_PREVIEW_SOURCE_MANIFEST,
    )
    derived_root = rust_preview_package_cache_root(cache_root)
    with dotnet_preview_package_cache_build_lock(derived_root, cache_key):
        _check_cancelled(cancelled)
        hit = lookup_dotnet_preview_package_cache(
            derived_root,
            cache_key,
            validate_package=_validate_rust_cache_package,
        )
        if hit is not None:
            return rust_preview_package_from_path(hit.package_dir)
        staging = create_dotnet_preview_package_staging_dir(derived_root, leased=True)
        try:
            builder(staging / "package")
            _check_cancelled(cancelled)
            hit = store_dotnet_preview_package_cache(
                derived_root,
                cache_key,
                staging,
                dict(metadata or {}),
                validate_package=_validate_rust_cache_package,
                max_bytes=max(0, int(max_bytes)),
                target_bytes=max(0, int(target_bytes)),
            )
            if hit is None:
                raise RuntimeError("preview package cache publication failed.")
            return rust_preview_package_from_path(hit.package_dir)
        finally:
            release_dotnet_preview_package_staging_dir(staging, cleanup=True)


def _validate_rust_cache_package(
    package_dir: Path, *, hash_unverified: bool = True,
) -> tuple[bool, tuple[str, ...]]:
    missing = validate_rust_preview_package(package_dir, hash_unverified=hash_unverified)
    return not missing, missing


def validate_rust_preview_cache_package(
    package_dir: Path | str, *, hash_unverified: bool = True,
) -> tuple[bool, tuple[str, ...]]:
    """Validate one derived Rust package without touching its source package."""

    return _validate_rust_cache_package(Path(package_dir), hash_unverified=hash_unverified)


def validate_resident_rust_preview_package(package_dir: Path | str) -> tuple[bool, tuple[str, ...]]:
    """The UI thread's check of a package this process already prepared.

    It hashes nothing: structure, sizes and containment only, plus any digest
    this process has already verified for the same unchanged file.
    """

    return _validate_rust_cache_package(Path(package_dir), hash_unverified=False)


def _source_manifest(package_dir: Path) -> Mapping[str, object]:
    try:
        payload = json.loads(filesystem_path(package_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, Mapping) else {}


def _material_quality_identity(archive_identity: str, quality: str) -> str:
    return str(archive_identity or "") if quality == "full" else f"fast-direct-v1:{archive_identity}"


@dataclass(frozen=True, slots=True)
class _PreviewCorePackageRequest:
    source_package: Path
    source_manifest: Mapping[str, object]
    cache_root: Path
    archive_identity: str
    sidecar_generation: int
    cache_mode: str
    max_bytes: int
    target_bytes: int
    cancelled: Callable[[], bool] | None
    metadata: Mapping[str, object] | None

    @property
    def derived_cache_root(self) -> Path:
        return rust_preview_package_cache_root(self.cache_root)

    @property
    def durable(self) -> bool:
        return self.cache_mode in {"balanced", "aggressive"} and self.max_bytes > 0

    def cache_key(self, quality: str) -> str:
        return rust_preview_package_cache_key(
            _material_quality_identity(self.archive_identity, quality),
            sidecar_generation=self.sidecar_generation,
            source_manifest=self.source_manifest,
        )

    def build(
        self, output_package_dir: Path, quality: str,
        direct_package: RustPreviewPackage | None = None,
    ) -> RustPreviewPackage:
        if quality == "full" and direct_package is not None:
            from cdmw.services.mesh_rust_preview_promotion import (
                promote_rust_preview_package_from_preview_core,
            )

            return promote_rust_preview_package_from_preview_core(
                direct_package,
                self.source_package,
                source_manifest=self.source_manifest,
                output_package_dir=output_package_dir,
                cancelled=self.cancelled,
            )
        overlays = rust_preview_overlays_from_preview_core_package(
            self.source_package,
            cancelled=self.cancelled,
        )
        _check_cancelled(self.cancelled)
        if _safe_int(self.source_manifest.get("schema_version"), 0) >= 8:
            return build_rust_preview_package_from_preview_core(
                self.source_package,
                source_manifest=self.source_manifest,
                output_package_dir=output_package_dir,
                preview_overlays=overlays,
                material_quality=quality,
                cancelled=self.cancelled,
            )
        mesh = decode_dotnet_native_preview_package(self.source_package, cancelled=self.cancelled)
        return build_rust_preview_package(
            mesh,
            output_package_dir=output_package_dir,
            preview_overlays=overlays,
            material_package_path=self.source_package,
            material_quality=quality,
            cancelled=self.cancelled,
        )

    def cache_metadata(self, quality: str) -> dict[str, object]:
        result = dict(self.metadata or {})
        result.update(
            {
                "renderer": "rust_wgpu",
                "preview_schema": RUST_PREVIEW_PACKAGE,
                "preview_backend": RUST_PREVIEW_BACKEND,
                "archive_identity": str(self.archive_identity or ""),
                "sidecar_generation": max(0, int(self.sidecar_generation)),
                "source_package": str(self.source_package),
                "material_quality": quality,
            }
        )
        # The source package has a cache of its own and can go before this one does.
        parts = preview_part_list(self.source_manifest)
        if parts is not None:
            result["part_list"] = parts
        return result

    def _lookup_locked(self, cache_key: str) -> RustPreviewPackage | None:
        hit = lookup_dotnet_preview_package_cache(
            self.derived_cache_root,
            cache_key,
            validate_package=_validate_rust_cache_package,
        )
        return rust_preview_package_from_path(hit.package_dir) if hit is not None else None

    def _publish_locked(
        self, cache_key: str, quality: str,
        direct_package: RustPreviewPackage | None = None,
    ) -> RustPreviewPackage:
        staging_entry = create_dotnet_preview_package_staging_dir(
            self.derived_cache_root,
            leased=True,
        )
        try:
            self.build(staging_entry / "package", quality, direct_package)
            hit = store_dotnet_preview_package_cache(
                self.derived_cache_root,
                cache_key,
                staging_entry,
                self.cache_metadata(quality),
                validate_package=validate_resident_rust_preview_package,
                max_bytes=self.max_bytes,
                target_bytes=self.target_bytes,
            )
            if hit is None:
                raise RuntimeError("preview cache publication failed.")
            return rust_preview_package_from_path(hit.package_dir)
        finally:
            release_dotnet_preview_package_staging_dir(staging_entry, cleanup=True)

    def build_or_lookup_quality(
        self, quality: str, direct_package: RustPreviewPackage | None = None,
    ) -> RustPreviewPackage:
        if not self.durable:
            return _build_transient_package(
                self.cache_root,
                lambda output: self.build(output, quality, direct_package),
                self.cancelled,
            )
        cache_key = self.cache_key(quality)
        with dotnet_preview_package_cache_build_lock(self.derived_cache_root, cache_key):
            _check_cancelled(self.cancelled)
            return self._lookup_locked(cache_key) or self._publish_locked(cache_key, quality, direct_package)

    def emit_direct(
        self,
        callback: Callable[[RustPreviewPackage], None],
        *,
        retain_lease: bool,
    ) -> tuple[RustPreviewPackage | None, object | None]:
        lease = None
        package = None
        delivered = False
        try:
            package = self.build_or_lookup_quality("direct")
            if retain_lease:
                lease = acquire_dotnet_preview_package_cache_lease_for_path(package.package_dir)
            _check_cancelled(self.cancelled)
            callback(package)
            delivered = True  # A normal callback return transfers ownership.
            _check_cancelled(self.cancelled)
            return package, lease
        except RunCancelled:
            if lease is not None:
                lease.release()
            raise
        except Exception:
            if lease is not None:
                lease.release()
            _LOGGER.warning(
                "rust_preview_direct_tier_failed source=%s; continuing with full quality",
                self.source_package,
                exc_info=True,
            )
            return None, None
        finally:
            if package is not None and not delivered and not self.durable:
                _discard_undelivered_transient(package, self.cache_root)

    def _progressive_durable(
        self,
        callback: Callable[[RustPreviewPackage], None],
    ) -> RustPreviewPackage:
        full_key = self.cache_key("full")
        with dotnet_preview_package_cache_build_lock(self.derived_cache_root, full_key):
            _check_cancelled(self.cancelled)
            hit = self._lookup_locked(full_key)
            if hit is not None:
                return hit
            direct_package, fast_lease = self.emit_direct(callback, retain_lease=True)
            try:
                return self._publish_locked(full_key, "full", direct_package)
            finally:
                if fast_lease is not None:
                    fast_lease.release()

    def run(
        self,
        quality: str,
        fast_package_ready: Callable[[RustPreviewPackage], None] | None,
    ) -> RustPreviewPackage:
        progressive = (
            quality == "full"
            and fast_package_ready is not None
            and _safe_int(self.source_manifest.get("schema_version"), 0) >= 8
            and not self.all_layer_sources_prepared()
        )
        if not progressive:
            return self.build_or_lookup_quality(quality)
        if self.durable:
            return self._progressive_durable(fast_package_ready)
        direct_package, _ = self.emit_direct(fast_package_ready, retain_lease=False)
        return self.build_or_lookup_quality("full", direct_package)

    def all_layer_sources_prepared(self) -> bool:
        from cdmw.services.mesh_rust_preview_package import _preview_core_material_source

        batches = self.source_manifest.get("batches", ())
        if not batches:
            return False
        for batch in batches:
            _check_cancelled(self.cancelled)
            if not isinstance(batch, Mapping) or not isinstance(batch.get("material_layers"), list):
                return False
            for layer in batch["material_layers"]:
                if not isinstance(layer, Mapping):
                    return False
                for role in ("diffuse", "normal", "material", "height", "mask"):
                    source = str(layer.get(f"{role}_source", "") or "").strip()
                    if layer.get(f"{role}_archive_path") and not source:
                        return False
                    if source and _preview_core_material_source(self.source_package, source) is None:
                        return False
        # The Ver2 grime and scratch rules read `_detailMaskTexture`, which no layer row names.
        for source in detail_mask_sources(self.source_manifest):
            if _preview_core_material_source(self.source_package, source) is None:
                return False
        return True


def build_or_lookup_rust_preview_package(
    preview_core_package_dir: Path | str,
    *,
    cache_root: Path,
    archive_identity: str,
    sidecar_generation: int = 0,
    cache_mode: str = "balanced",
    max_bytes: int = 0,
    target_bytes: int = 0,
    cancelled: Callable[[], bool] | None = None,
    metadata: Mapping[str, object] | None = None,
    material_quality: str = "full",
    fast_package_ready: Callable[[RustPreviewPackage], None] | None = None,
) -> RustPreviewPackage:
    """Build the Rust viewport package from authoritative Preview Core output.

    The source Preview Core package remains immutable; only the Rust cache
    namespace receives derived renderer input.
    """

    source_package = Path(preview_core_package_dir).expanduser().resolve()
    manifest = _source_manifest(source_package)
    if not manifest:
        raise ValueError("Preview-core package manifest is missing or invalid.")
    quality = normalize_rust_preview_material_quality(material_quality)
    if quality != "full" and fast_package_ready is not None:
        raise ValueError("A direct preview package cannot request another fast tier.")
    started = time.perf_counter()
    request = _PreviewCorePackageRequest(
        source_package=source_package,
        source_manifest=manifest,
        cache_root=Path(cache_root),
        archive_identity=str(archive_identity or ""),
        sidecar_generation=max(0, int(sidecar_generation)),
        cache_mode=str(cache_mode or "off").strip().lower(),
        max_bytes=max(0, int(max_bytes)),
        target_bytes=max(0, int(target_bytes)),
        cancelled=cancelled,
        metadata=metadata,
    )
    package = request.run(quality, fast_package_ready)
    _LOGGER.info(
        "rust_preview_package source=%s schema=%d material_quality=%s elapsed_ms=%.3f",
        source_package,
        _safe_int(manifest.get("schema_version"), 0),
        quality,
        max(0.0, (time.perf_counter() - started) * 1000.0),
    )
    return package


@dataclass(frozen=True, slots=True)
class _ModelPreviewPackageRequest:
    model: object
    cache_root: Path
    archive_identity: str
    sidecar_generation: int
    cache_mode: str
    max_bytes: int
    target_bytes: int
    cancelled: Callable[[], bool] | None
    metadata: Mapping[str, object] | None
    interaction_profile: str
    semantic_view_axis: str

    @property
    def derived_cache_root(self) -> Path:
        return rust_preview_package_cache_root(self.cache_root)

    @property
    def durable(self) -> bool:
        return self.cache_mode in {"balanced", "aggressive"} and self.max_bytes > 0

    def cache_key(self, quality: str) -> str:
        identity = _material_quality_identity(self.archive_identity, quality)
        return rust_preview_package_cache_key(
            _python_model_cache_identity(self.interaction_profile, identity, self.semantic_view_axis),
            sidecar_generation=self.sidecar_generation,
            source_manifest=_PYTHON_MODEL_PREVIEW_SOURCE_MANIFEST,
        )

    def build(self, output_package_dir: Path, quality: str) -> RustPreviewPackage:
        mesh = parsed_mesh_from_model_preview(self.model)
        _check_cancelled(self.cancelled)
        initial_view = None
        grid_normal_axis = "y"
        if self.semantic_view_axis:
            bounds = (
                tuple(float(value) for value in mesh.bbox_min[:3]),
                tuple(float(value) for value in mesh.bbox_max[:3]),
            )
            view_axis = self.semantic_view_axis
            if view_axis == "auto":
                extents = tuple(abs(bounds[1][index] - bounds[0][index]) for index in range(3))
                view_axis = ("x", "y", "z")[min((2, 0, 1), key=extents.__getitem__)]
            initial_view = semantic_initial_view(bounds, view_axis)
            grid_normal_axis = "y" if view_axis == "grounded" else view_axis
        return build_rust_preview_package(
            mesh,
            output_package_dir=output_package_dir,
            cancelled=self.cancelled,
            preview_overlays=getattr(mesh, "cdmw_preview_overlays", None),
            interaction_profile=self.interaction_profile,
            material_quality=quality,
            initial_view=initial_view,
            grid_normal_axis=grid_normal_axis,
        )

    def cache_metadata(self, quality: str) -> dict[str, object]:
        result = dict(self.metadata or {})
        result.update(
            {
                "renderer": "rust_wgpu",
                "preview_schema": RUST_PREVIEW_PACKAGE,
                "preview_backend": RUST_PREVIEW_BACKEND,
                "archive_identity": self.archive_identity,
                "sidecar_generation": self.sidecar_generation,
                "source_decoder": "python_model_preview",
                "material_quality": quality,
            }
        )
        return result

    def _lookup_locked(self, cache_key: str) -> RustPreviewPackage | None:
        hit = lookup_dotnet_preview_package_cache(
            self.derived_cache_root,
            cache_key,
            validate_package=_validate_rust_cache_package,
        )
        return rust_preview_package_from_path(hit.package_dir) if hit is not None else None

    def _publish_locked(self, cache_key: str, quality: str) -> RustPreviewPackage:
        staging_entry = create_dotnet_preview_package_staging_dir(
            self.derived_cache_root,
            leased=True,
        )
        try:
            self.build(staging_entry / "package", quality)
            hit = store_dotnet_preview_package_cache(
                self.derived_cache_root,
                cache_key,
                staging_entry,
                self.cache_metadata(quality),
                validate_package=validate_resident_rust_preview_package,
                max_bytes=self.max_bytes,
                target_bytes=self.target_bytes,
            )
            if hit is None:
                raise RuntimeError("preview package cache publication failed.")
            return rust_preview_package_from_path(hit.package_dir)
        finally:
            release_dotnet_preview_package_staging_dir(staging_entry, cleanup=True)

    def build_or_lookup_quality(self, quality: str) -> RustPreviewPackage:
        if not self.durable:
            return _build_transient_package(
                self.cache_root, lambda output: self.build(output, quality), self.cancelled,
            )
        cache_key = self.cache_key(quality)
        with dotnet_preview_package_cache_build_lock(self.derived_cache_root, cache_key):
            _check_cancelled(self.cancelled)
            return self._lookup_locked(cache_key) or self._publish_locked(cache_key, quality)

    def emit_direct(
        self,
        callback: Callable[[RustPreviewPackage], None],
        *,
        retain_lease: bool,
    ) -> object | None:
        lease = None
        package = None
        delivered = False
        try:
            package = self.build_or_lookup_quality("direct")
            if retain_lease:
                lease = acquire_dotnet_preview_package_cache_lease_for_path(package.package_dir)
            _check_cancelled(self.cancelled)
            callback(package)
            delivered = True  # Later cancellation must preserve the receiver's files.
            _check_cancelled(self.cancelled)
            return lease
        except RunCancelled:
            if lease is not None:
                lease.release()
            raise
        except Exception:
            if lease is not None:
                lease.release()
            _LOGGER.warning(
                "rust_model_preview_direct_tier_failed identity=%s; continuing with full quality",
                self.archive_identity,
                exc_info=True,
            )
            return None
        finally:
            if package is not None and not delivered and not self.durable:
                _discard_undelivered_transient(package, self.cache_root)

    def _progressive_durable(
        self,
        callback: Callable[[RustPreviewPackage], None],
    ) -> RustPreviewPackage:
        full_key = self.cache_key("full")
        with dotnet_preview_package_cache_build_lock(self.derived_cache_root, full_key):
            _check_cancelled(self.cancelled)
            hit = self._lookup_locked(full_key)
            if hit is not None:
                return hit
            fast_lease = self.emit_direct(callback, retain_lease=True)
            try:
                return self._publish_locked(full_key, "full")
            finally:
                if fast_lease is not None:
                    fast_lease.release()

    def run(
        self,
        quality: str,
        fast_package_ready: Callable[[RustPreviewPackage], None] | None,
    ) -> RustPreviewPackage:
        if quality != "full" or fast_package_ready is None:
            return self.build_or_lookup_quality(quality)
        if self.durable:
            return self._progressive_durable(fast_package_ready)
        self.emit_direct(fast_package_ready, retain_lease=False)
        return self.build_or_lookup_quality("full")


def build_or_lookup_rust_preview_package_from_model(
    model: object,
    *,
    cache_root: Path,
    archive_identity: str,
    sidecar_generation: int = 0,
    cache_mode: str = "balanced",
    max_bytes: int = 0,
    target_bytes: int = 0,
    cancelled: Callable[[], bool] | None = None,
    metadata: Mapping[str, object] | None = None,
    interaction_profile: str = "read_only",
    semantic_view_axis: str = "",
    material_quality: str = "full",
    fast_package_ready: Callable[[RustPreviewPackage], None] | None = None,
) -> RustPreviewPackage:
    """Build a Rust package from the Python archive preview decoder."""

    profile = str(interaction_profile or "read_only").strip().lower()
    if profile not in {"read_only", "static_replacement"}:
        raise ValueError(f"Unsupported preview interaction profile: {profile}")
    quality = normalize_rust_preview_material_quality(material_quality)
    if quality != "full" and fast_package_ready is not None:
        raise ValueError("A direct preview package cannot request another fast tier.")
    request = _ModelPreviewPackageRequest(
        model=model,
        cache_root=Path(cache_root),
        archive_identity=str(archive_identity or ""),
        sidecar_generation=max(0, int(sidecar_generation)),
        cache_mode=str(cache_mode or "off").strip().lower(),
        max_bytes=max(0, int(max_bytes)),
        target_bytes=max(0, int(target_bytes)),
        cancelled=cancelled,
        metadata=metadata,
        interaction_profile=profile,
        semantic_view_axis=str(semantic_view_axis or "").strip().lower(),
    )
    return request.run(quality, fast_package_ready)


def lookup_rust_preview_package_from_preview_core_identity(
    *,
    cache_root: Path,
    archive_identity: str,
    cancelled: Callable[[], bool] | None = None,
) -> RustPreviewPackage | None:
    """Find the current canonical native package before decoding its source.

    The identity must include the archive revisions, native compiler revision,
    and rendering inputs, just as it does when publishing the native package.
    Source versions come from the owning converter's accepted contract.
    """

    _check_cancelled(cancelled)
    cache_key = rust_preview_package_cache_key(
        archive_identity,
        source_manifest={
            "schema_version": _PREVIEW_CORE_SCHEMA_MINIMUM,
            "material_semantics_version": _PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION,
            "material_graph_version": _PREVIEW_CORE_MATERIAL_GRAPH_VERSION,
        },
    )
    hit = lookup_dotnet_preview_package_cache(
        rust_preview_package_cache_root(cache_root), cache_key,
        validate_package=_validate_rust_cache_package,
    )
    _check_cancelled(cancelled)
    return rust_preview_package_from_path(hit.package_dir) if hit is not None else None


def lookup_rust_preview_package_from_model_identity(
    *,
    cache_root: Path,
    archive_identity: str,
    sidecar_generation: int = 0,
    interaction_profile: str = "read_only",
    material_quality: str = "full",
    semantic_view_axis: str = "",
    cancelled: Callable[[], bool] | None = None,
) -> RustPreviewPackage | None:
    """Return a valid canonical Python-model package without decoding its source."""

    hit = lookup_rust_preview_package_hit_from_model_identity(
        cache_root=cache_root,
        archive_identity=archive_identity,
        sidecar_generation=sidecar_generation,
        interaction_profile=interaction_profile,
        material_quality=material_quality,
        semantic_view_axis=semantic_view_axis,
        cancelled=cancelled,
    )
    return hit[0] if hit is not None else None


def lookup_rust_preview_package_hit_from_model_identity(
    *,
    cache_root: Path,
    archive_identity: str,
    sidecar_generation: int = 0,
    interaction_profile: str = "read_only",
    material_quality: str = "full",
    semantic_view_axis: str = "",
    cancelled: Callable[[], bool] | None = None,
) -> tuple[RustPreviewPackage, dict[str, object]] | None:
    """Return a canonical Python-model package and its publication metadata."""

    _check_cancelled(cancelled)
    profile = str(interaction_profile or "read_only").strip().lower()
    if profile not in {"read_only", "static_replacement"}:
        raise ValueError(f"Unsupported preview interaction profile: {profile}")
    quality = normalize_rust_preview_material_quality(material_quality)
    identity = _material_quality_identity(str(archive_identity or ""), quality)
    cache_key = rust_preview_package_cache_key(
        _python_model_cache_identity(profile, identity, semantic_view_axis),
        sidecar_generation=sidecar_generation,
        source_manifest=_PYTHON_MODEL_PREVIEW_SOURCE_MANIFEST,
    )
    hit = lookup_dotnet_preview_package_cache(
        rust_preview_package_cache_root(cache_root),
        cache_key,
        validate_package=_validate_rust_cache_package,
    )
    _check_cancelled(cancelled)
    if hit is None:
        return None
    return rust_preview_package_from_path(hit.package_dir), dict(hit.metadata)


def build_rust_preview_cache_prewarm_package(cache_root: Path) -> RustPreviewPackage:
    """Compatibility alias for the viewport-only Rust prewarm package."""

    return build_rust_preview_prewarm_package(cache_root)


def _rust_manifest_source_fact(payload: object) -> tuple[object, str]:
    manifest = payload if isinstance(payload, Mapping) else {}
    source = manifest.get("source")
    path = source.get("path") if isinstance(source, Mapping) else None
    return manifest.get("schema"), (path if path else "")


def _native_manifest_source_fact(payload: object) -> tuple[object, bool]:
    manifest = payload if isinstance(payload, Mapping) else {}
    return manifest.get("source_path"), isinstance(manifest.get("batches"), list)


register_json_file_fact("manifest.json", _rust_manifest_source_fact, encoding="utf-8-sig")
register_json_file_fact("manifest.json", _native_manifest_source_fact, encoding="utf-8-sig")


def native_material_package_for_rust_preview(package_dir: Path) -> Path | None:
    """Find the conserved native material graph behind a cached Rust preview.

    Rust owns its render resources, while the source package also retains the
    complete PAC XML parameter inputs used by authoring. Bind the cache link to
    its exact source cache key; callers still verify the selected archive entry
    and acquire the native package's lease before handing it to the editor.
    """

    def read_mapping(path: Path) -> Mapping[str, object]:
        io_path = filesystem_path(path)
        if io_path.stat().st_size > 8 * 1024 * 1024:
            return {}
        value = json.loads(io_path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, Mapping) else {}

    def read_fact(path: Path, fact):
        # The manifests are megabytes and this runs on the UI thread before a
        # Mesh Editor launch: each is parsed once while it is unchanged. The
        # limit is the one Preview Core manifests are written and read under; a
        # set's package passes 8 MiB (Demenissian Council Robes: 10.4 MB).
        if filesystem_path(path).stat().st_size > _PREVIEW_MANIFEST_MAX_BYTES:
            return fact({})
        return json_file_fact(path, fact, encoding="utf-8-sig")

    try:
        package = resolve_logical_path(package_dir)
        schema, source_path = read_fact(package / "manifest.json", _rust_manifest_source_fact)
        if schema != RUST_PREVIEW_PACKAGE:
            return None
        if not source_path:
            return None
        metadata = read_mapping(package.parent / "cache_entry.json")
        source_text = str(metadata.get("source_package", "") or "").strip()
        if not source_text:
            return None
        native_package = resolve_logical_path(source_text, strict=True)
        if native_package == package:
            return None
        native_metadata = read_mapping(native_package.parent / "cache_entry.json")
        native_key = str(native_metadata.get("cache_key", "") or "")
        if not native_key or metadata.get("archive_identity") != native_key:
            return None
        native_source_path, native_has_batches = read_fact(
            native_package / "manifest.json", _native_manifest_source_fact,
        )
        def normalized(value: object) -> str:
            return str(value or "").replace("\\", "/").strip().strip("/").casefold()

        if normalized(source_path) != normalized(native_source_path):
            return None
        if not native_has_batches:
            return None
        return native_package
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


__all__ = [
    "build_or_lookup_rust_preview_package",
    "build_or_lookup_rust_preview_package_from_model",
    "build_or_lookup_rust_preview_package_with_builder",
    "build_rust_preview_cache_prewarm_package",
    "rust_preview_overlays_from_model",
    "rust_preview_overlays_from_preview_core_package",
    "rust_preview_package_cache_key",
    "lookup_rust_preview_package_from_model_identity",
    "lookup_rust_preview_package_from_preview_core_identity",
    "lookup_rust_preview_package_hit_from_model_identity",
    "parsed_mesh_from_model_preview",
    "native_material_package_for_rust_preview",
    "rust_preview_package_cache_root",
    "RUST_PREVIEW_CACHE_SCHEMA",
    "validate_rust_preview_package",
    "validate_resident_rust_preview_package",
    "validate_rust_preview_cache_package",
]
