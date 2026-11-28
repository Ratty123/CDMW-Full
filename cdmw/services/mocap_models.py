"""On-demand ONNX pose model catalogue, SHA-256 verification, and atomic local cache."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.request import Request, urlopen


class MocapModelError(RuntimeError):
    """Raised when downloading or validating an ONNX pose model fails."""


@dataclass(frozen=True)
class MocapModelSpec:
    tier_id: str
    label: str
    description: str
    filename: str
    url: str
    sha256: str
    size_bytes: int
    backend_kind: str
    has_hands: bool


MOCAP_MODEL_SPECS: tuple[MocapModelSpec, ...] = (
    MocapModelSpec(
        tier_id="fast_webcam",
        label="Fast / Webcam (BlazePose 3D)",
        description="Lightweight 12 MB CPU model for responsive webcam and quick video capture.",
        filename="pose_landmarks_detector_full.onnx",
        url="https://huggingface.co/unity/inference-engine-blaze-pose/resolve/main/models/pose_landmarks_detector_full.onnx",
        sha256="ae17ee8f076a5bbc28f65b939f46139c10f10c51ec4392a011e56d06d3f76c5d",
        size_bytes=12_765_405,
        backend_kind="blazepose",
        has_hands=False,
    ),
    MocapModelSpec(
        tier_id="accurate_video",
        label="High Accuracy / Video (RTMW3D-L Body + Hands)",
        description="56 MB whole-body 3D ONNX model predicting 133 body, foot, and hand joints.",
        filename="rtmw3d-l-int8-all.onnx",
        url="https://huggingface.co/RabbitDaisuke/rtmw3d-webgpu-onnx/resolve/main/onnx/rtmw3d-l-int8-all.onnx",
        sha256="4fbc4576a1197bea676a999e1a1d627b1180205477c7460acdf50bb0eab8d239",
        size_bytes=58_555_576,
        backend_kind="rtmw3d",
        has_hands=True,
    ),
)

_SPEC_BY_ID = {spec.tier_id: spec for spec in MOCAP_MODEL_SPECS}


def get_model_spec(tier_id: str) -> MocapModelSpec:
    spec = _SPEC_BY_ID.get(str(tier_id or "").strip())
    if spec is None:
        raise MocapModelError(f"Unknown mocap model tier: {tier_id!r}")
    return spec


def mocap_models_dir(override: Optional[Path | str] = None) -> Path:
    """Workspace directory for cached ONNX pose weights."""

    if override is not None:
        return Path(override)
    env_dir = os.environ.get("CDMW_MOCAP_MODELS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    from cdmw.app.app_folder import workspace_folder

    return workspace_folder() / "libraries" / "mocap_models"


def _legacy_mocap_models_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return base / "CDMW" / "mocap_models"


_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_LOCAL_SIDECAR_SUFFIX = ".local.sha256"


def file_sha256(path: Path) -> str:
    """Compute hex SHA-256 of `path`, memoized by `(path, size, mtime_ns)`."""

    stat = path.stat()
    key = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    cached_digest = _SHA256_CACHE.get(key)
    if cached_digest is not None:
        return cached_digest
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    out = digest.hexdigest()
    if len(_SHA256_CACHE) > 64:
        _SHA256_CACHE.clear()
    _SHA256_CACHE[key] = out
    return out


def _local_sidecar_path(dest: Path) -> Path:
    return dest.with_name(dest.name + _LOCAL_SIDECAR_SUFFIX)


def _verified_model_at(cached: Path, spec: MocapModelSpec) -> Optional[Path]:
    if not cached.is_file():
        return None
    actual = file_sha256(cached).lower()
    if actual == spec.sha256.lower():
        return cached
    sidecar = _local_sidecar_path(cached)
    if sidecar.is_file():
        try:
            if sidecar.read_text(encoding="utf-8").strip().lower() == actual:
                return cached
        except (OSError, UnicodeDecodeError):
            return None
    return None


def resolve_model_path(
    tier_id: str,
    *,
    cache_dir: Optional[Path | str] = None,
    local_override: Optional[Path | str] = None,
) -> Optional[Path]:
    """Return a usable model path for `tier_id` if an override or hash-verified cache exists."""

    spec = get_model_spec(tier_id)
    if local_override:
        override = Path(local_override)
        if override.is_file():
            return override
    found = _verified_model_at(mocap_models_dir(cache_dir) / spec.filename, spec)
    if found is not None:
        return found
    if cache_dir is None and not os.environ.get("CDMW_MOCAP_MODELS_DIR", "").strip():
        return _verified_model_at(_legacy_mocap_models_dir() / spec.filename, spec)
    return None


def register_local_model(
    tier_id: str,
    source_path: Path | str,
    *,
    cache_dir: Optional[Path | str] = None,
) -> Path:
    """Copy a user-supplied offline `.onnx` model into the verified cache folder."""

    spec = get_model_spec(tier_id)
    src = Path(source_path)
    if not src.is_file():
        raise MocapModelError(f"Selected model file does not exist: {src}")
    if src.suffix.lower() != ".onnx":
        raise MocapModelError("Select a valid .onnx pose model file.")
    dest_dir = mocap_models_dir(cache_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / spec.filename
    part = dest_dir / f"{spec.filename}.{uuid.uuid4().hex}.part"
    try:
        shutil.copy2(src, part)
        digest = file_sha256(part)
        os.replace(part, dest)
        _local_sidecar_path(dest).write_text(digest + "\n", encoding="utf-8")
    finally:
        if part.exists():
            part.unlink(missing_ok=True)
    return dest


def download_model(
    tier_id: str,
    *,
    cache_dir: Optional[Path | str] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    opener: Optional[Callable[[Request], object]] = None,
) -> Path:
    """Download `tier_id` into `<cache>/<filename>.<uuid>.part`, verify SHA-256, and promote atomically."""

    spec = get_model_spec(tier_id)
    dest_dir = mocap_models_dir(cache_dir)
    dest = dest_dir / spec.filename
    existing = resolve_model_path(tier_id, cache_dir=cache_dir)
    if existing is not None:
        if on_progress is not None:
            on_progress(spec.size_bytes, spec.size_bytes)
        return existing
    dest_dir.mkdir(parents=True, exist_ok=True)

    part = dest_dir / f"{spec.filename}.{uuid.uuid4().hex}.part"
    req = Request(spec.url, headers={"User-Agent": "CrimsonDesertModWorkbench/mocap"})
    open_fn = opener or (lambda r: urlopen(r, timeout=5))
    digest = hashlib.sha256()
    received = 0
    try:
        with open_fn(req) as resp:  # type: ignore[attr-defined]
            total = int(getattr(resp, "headers", {}).get("Content-Length") or spec.size_bytes)
            with part.open("wb") as handle:
                while True:
                    if should_stop is not None and should_stop():
                        raise MocapModelError("Model download cancelled.")
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    if should_stop is not None and should_stop():
                        raise MocapModelError("Model download cancelled.")
                    handle.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    if on_progress is not None:
                        on_progress(received, total)
        actual_hash = digest.hexdigest().lower()
        if actual_hash != spec.sha256.lower():
            raise MocapModelError(
                f"Downloaded model checksum mismatch for {spec.filename} "
                f"(expected {spec.sha256[:12]}, got {actual_hash[:12]})."
            )
        os.replace(part, dest)
        return dest
    except Exception:
        part.unlink(missing_ok=True)
        raise


__all__ = [
    "MOCAP_MODEL_SPECS",
    "MocapModelError",
    "MocapModelSpec",
    "download_model",
    "file_sha256",
    "get_model_spec",
    "mocap_models_dir",
    "register_local_model",
    "resolve_model_path",
]
