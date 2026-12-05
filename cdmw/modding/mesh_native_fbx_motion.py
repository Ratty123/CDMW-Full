"""Native `ufbx`-backed `.fbx` animation inspection and sampling client."""

from __future__ import annotations

import os
import struct
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from cdmw.modding.mesh_native_availability import find_native_mesh_core_binary
from cdmw.modding.mesh_native_dispatch import (
    _run_native_mesh_core_job,
    last_native_mesh_core_job_error,
    last_native_mesh_core_job_rejection,
)

Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]


@dataclass(frozen=True)
class NativeFbxNode:
    id: int
    name: str
    parent: int
    is_bone: bool
    is_skinned: bool


@dataclass(frozen=True)
class NativeFbxTake:
    index: int
    name: str
    time_begin: float
    time_end: float
    duration: float
    animated_node_ids: Tuple[int, ...]


@dataclass(frozen=True)
class NativeFbxInspectResult:
    nodes: Tuple[NativeFbxNode, ...]
    takes: Tuple[NativeFbxTake, ...]
    backend: str


@dataclass(frozen=True)
class NativeFbxSampleResult:
    nodes: Tuple[NativeFbxNode, ...]
    takes: Tuple[NativeFbxTake, ...]
    take_index: int
    take_name: str
    fps: float
    duration: float
    frame_count: int
    rest_candidates: Tuple[Tuple[Tuple[Vec3, Quat], ...], ...]
    frame_worlds: Tuple[Tuple[Tuple[Vec3, Quat], ...], ...]
    backend: str


def native_fbx_motion_available() -> bool:
    """Return True when the native mesh-core binary is available and not disabled."""

    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        return False
    return find_native_mesh_core_binary() is not None


def _parse_nodes_and_takes(report: dict) -> Tuple[Tuple[NativeFbxNode, ...], Tuple[NativeFbxTake, ...]]:
    raw_nodes = report.get("nodes") or ()
    nodes = tuple(
        NativeFbxNode(
            id=int(item.get("id", idx)),
            name=str(item.get("name", f"node_{idx}")),
            parent=int(item.get("parent", -1)),
            is_bone=bool(item.get("is_bone", False)),
            is_skinned=bool(item.get("is_skinned", False)),
        )
        for idx, item in enumerate(raw_nodes)
    )
    raw_takes = report.get("takes") or ()
    takes = tuple(
        NativeFbxTake(
            index=int(item.get("index", idx)),
            name=str(item.get("name", f"Take {idx + 1}")),
            time_begin=float(item.get("time_begin", 0.0)),
            time_end=float(item.get("time_end", 0.0)),
            duration=max(0.0, float(item.get("duration", 0.0))),
            animated_node_ids=tuple(int(nid) for nid in (item.get("animated_node_ids") or ())),
        )
        for idx, item in enumerate(raw_takes)
    )
    return nodes, takes


def _native_failure_detail(default_msg: str) -> str:
    detail = last_native_mesh_core_job_rejection() or last_native_mesh_core_job_error()
    return str(detail).strip() or default_msg


def inspect_native_fbx_motion(
    path: Path | str,
    *,
    stop_event: Optional[threading.Event] = None,
    timeout_seconds: float = 20.0,
) -> NativeFbxInspectResult:
    """Inspect FBX node hierarchy, bone/skin hints, and animation takes natively via `ufbx`."""

    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        raise RuntimeError("Native mesh-core helper is disabled via CDMW_DISABLE_NATIVE_MESH_CORE.")
    binary = find_native_mesh_core_binary()
    if binary is None:
        raise RuntimeError("Native mesh-core helper binary was not found.")
    src = Path(path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"FBX file does not exist: {src}")

    report = _run_native_mesh_core_job(
        binary,
        "fbx-motion-json",
        {"fbx_path": str(src), "mode": "inspect"},
        stop_event=stop_event,
        timeout_seconds=timeout_seconds,
    )
    if report is None:
        raise RuntimeError(_native_failure_detail(f"Failed inspecting FBX animation: {src.name}"))
    if str(report.get("status", "")).lower() != "ok":
        raise RuntimeError(str(report.get("error") or f"Native FBX inspect failed: {src.name}"))

    nodes, takes = _parse_nodes_and_takes(report)
    backend = str(report.get("backend") or "cdmw_mesh_core_ufbx")
    return NativeFbxInspectResult(nodes=nodes, takes=takes, backend=backend)


def sample_native_fbx_motion(
    path: Path | str,
    *,
    take_index: int = 0,
    fps: float = 30.0,
    stop_event: Optional[threading.Event] = None,
    timeout_seconds: float = 45.0,
) -> NativeFbxSampleResult:
    """Sample world node poses and rest-pose candidates from an FBX take natively via `ufbx`."""

    if os.environ.get("CDMW_DISABLE_NATIVE_MESH_CORE", "").strip():
        raise RuntimeError("Native mesh-core helper is disabled via CDMW_DISABLE_NATIVE_MESH_CORE.")
    binary = find_native_mesh_core_binary()
    if binary is None:
        raise RuntimeError("Native mesh-core helper binary was not found.")
    src = Path(path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"FBX file does not exist: {src}")

    with tempfile.TemporaryDirectory(prefix="cdmw_fbx_motion_") as tmp_dir:
        bin_path = Path(tmp_dir) / "fbx_motion_sample.bin"
        report = _run_native_mesh_core_job(
            binary,
            "fbx-motion-json",
            {
                "fbx_path": str(src),
                "mode": "sample",
                "take_index": int(take_index),
                "fps": float(fps),
                "output_binary_path": str(bin_path),
            },
            stop_event=stop_event,
            timeout_seconds=timeout_seconds,
        )
        if report is None:
            raise RuntimeError(_native_failure_detail(f"Failed sampling FBX animation: {src.name}"))
        if str(report.get("status", "")).lower() != "ok":
            raise RuntimeError(str(report.get("error") or f"Native FBX sample failed: {src.name}"))

        nodes, takes = _parse_nodes_and_takes(report)
        node_count = int(report.get("node_count", len(nodes)))
        candidate_count = int(report.get("candidate_count", 0))
        frame_count = int(report.get("frame_count", 0))
        expected_bytes = (candidate_count + frame_count) * node_count * 7 * 4
        reported_bytes = int(report.get("binary_bytes", -1))
        if node_count <= 0 or candidate_count <= 0 or frame_count <= 0 or reported_bytes != expected_bytes:
            raise RuntimeError(
                f"Invalid FBX motion binary header: nodes={node_count}, candidates={candidate_count}, "
                f"frames={frame_count}, reported_bytes={reported_bytes}, expected={expected_bytes}"
            )
        if not bin_path.is_file():
            raise RuntimeError("Native FBX sampler did not write its binary pose buffer.")
        raw_bytes = bin_path.read_bytes()
        if len(raw_bytes) != expected_bytes:
            raise RuntimeError(
                f"Truncated FBX motion binary buffer: got {len(raw_bytes)} bytes, expected {expected_bytes}."
            )

        slab_floats = node_count * 7
        total_slabs = candidate_count + frame_count
        float_count = total_slabs * slab_floats
        unpacked = struct.unpack_from(f"<{float_count}f", raw_bytes, 0)

        slabs = []
        for s_idx in range(total_slabs):
            base = s_idx * slab_floats
            slab = []
            for n_idx in range(node_count):
                off = base + n_idx * 7
                pos = (unpacked[off], unpacked[off + 1], unpacked[off + 2])
                rot = (unpacked[off + 3], unpacked[off + 4], unpacked[off + 5], unpacked[off + 6])
                slab.append((pos, rot))
            slabs.append(tuple(slab))

        rest_candidates = tuple(slabs[:candidate_count])
        frame_worlds = tuple(slabs[candidate_count:])
        return NativeFbxSampleResult(
            nodes=nodes,
            takes=takes,
            take_index=int(report.get("take_index", take_index)),
            take_name=str(report.get("take_name") or ""),
            fps=float(report.get("fps", fps)),
            duration=max(0.0, float(report.get("duration", 0.0))),
            frame_count=frame_count,
            rest_candidates=rest_candidates,
            frame_worlds=frame_worlds,
            backend=str(report.get("backend") or "cdmw_mesh_core_ufbx"),
        )


__all__ = [
    "NativeFbxInspectResult",
    "NativeFbxNode",
    "NativeFbxSampleResult",
    "NativeFbxTake",
    "inspect_native_fbx_motion",
    "native_fbx_motion_available",
    "sample_native_fbx_motion",
]
