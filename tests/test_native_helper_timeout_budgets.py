"""Regression tests for native helper timeout budgets on slow/external storage."""

from __future__ import annotations

from pathlib import Path

from cdmw.modding import mesh_native_client, mesh_native_core, mesh_native_snapshot_create, mesh_native_snapshot_restore
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.models import ModelPreviewRenderSettings
from cdmw.rendering import native_preview_core
from cdmw.workers import archive_preview_native


def _sample_mesh(*, submesh_count: int = 8, vertices_per_part: int = 4, faces_per_part: int = 2) -> ParsedMesh:
    submeshes = []
    for index in range(submesh_count):
        verts = [(float(i), 0.0, 0.0) for i in range(vertices_per_part)]
        faces = [(0, 1, 2) for _ in range(faces_per_part)]
        submeshes.append(SubMesh(name=f"part_{index}", vertices=verts, faces=faces))
    return ParsedMesh(path="character/model/test.pac", format="pac", submeshes=submeshes)


def test_snapshot_timeout_scales_with_size_and_respects_explicit_override():
    base = mesh_native_snapshot_create.native_submesh_snapshot_timeout_seconds()
    assert base == mesh_native_snapshot_create.NATIVE_SNAPSHOT_TIMEOUT_FLOOR_SECONDS
    assert base >= 60.0

    eight_parts = mesh_native_snapshot_create.native_submesh_snapshot_timeout_seconds(
        submesh_count=8,
        total_vertices=100_000,
        total_faces=200_000,
    )
    assert eight_parts > base
    assert eight_parts <= mesh_native_snapshot_create.NATIVE_SNAPSHOT_TIMEOUT_MAX_SECONDS

    huge = mesh_native_snapshot_create.native_submesh_snapshot_timeout_seconds(
        submesh_count=100,
        total_vertices=10_000_000,
        total_faces=10_000_000,
    )
    assert huge == mesh_native_snapshot_create.NATIVE_SNAPSHOT_TIMEOUT_MAX_SECONDS == 300.0

    assert mesh_native_snapshot_create.native_submesh_snapshot_timeout_seconds(1.25, submesh_count=8) == 1.25


def test_snapshot_native_mesh_submeshes_uses_scaled_timeout(monkeypatch):
    seen_session_timeouts: list[float] = []
    seen_job_timeouts: list[float] = []

    monkeypatch.setattr(mesh_native_core, "find_native_mesh_core_binary", lambda: Path("cdmw-mesh-core.exe"))
    monkeypatch.setattr(
        mesh_native_core,
        "_ensure_native_mesh_session_submesh",
        lambda binary, mesh, submesh_index, *, stop_event=None, timeout_seconds=0.0, **_kwargs: (
            seen_session_timeouts.append(float(timeout_seconds)),
            f"sess-{submesh_index}",
        )[1],
    )

    seen_inactivity_budgets: list[object] = []

    def fake_service_job(binary, command, payload, *, stop_event=None, timeout_seconds=0.0, **kwargs):
        seen_job_timeouts.append(float(timeout_seconds))
        seen_inactivity_budgets.append(
            (kwargs.get("inactivity_timeout_seconds"), kwargs.get("max_total_timeout_seconds"))
        )
        return None

    monkeypatch.setattr(mesh_native_core, "_run_native_mesh_core_service_job", fake_service_job)

    mesh = _sample_mesh(submesh_count=8)
    assert mesh_native_snapshot_create.snapshot_native_mesh_submeshes(mesh) is None
    assert len(seen_session_timeouts) == 8
    assert all(timeout >= 92.0 for timeout in seen_session_timeouts)
    assert len(seen_job_timeouts) == 1
    assert seen_job_timeouts[0] >= 92.0
    assert seen_inactivity_budgets == [(45.0, 600.0)]


def test_restore_native_mesh_submesh_snapshot_uses_scaled_timeout(monkeypatch):
    seen_timeouts: list[float] = []

    seen_watchdogs: list[bool] = []

    monkeypatch.setattr(
        mesh_native_snapshot_restore,
        "_restore_native_submesh_snapshot_handle_sessions",
        lambda snapshot, *, stop_event=None, timeout_seconds=0.0, use_inactivity_watchdog=False, **_kwargs: (
            seen_timeouts.append(float(timeout_seconds)),
            seen_watchdogs.append(bool(use_inactivity_watchdog)),
            True,
        )[2],
    )
    monkeypatch.setattr(
        mesh_native_snapshot_restore,
        "_export_native_submesh_snapshot_handle",
        lambda snapshot, *, stop_event=None, timeout_seconds=0.0, use_inactivity_watchdog=False, **_kwargs: (
            seen_timeouts.append(float(timeout_seconds)),
            seen_watchdogs.append(bool(use_inactivity_watchdog)),
            None,
        )[2],
    )

    snapshot = {
        "kind": "native_submesh_snapshot",
        "submeshes": [{"index": i, "vertex_count": 1000, "face_count": 2000} for i in range(8)],
    }
    assert mesh_native_snapshot_restore.restore_native_mesh_submesh_snapshot(ParsedMesh(), snapshot) is False
    assert seen_timeouts
    assert all(timeout >= 92.0 for timeout in seen_timeouts)
    assert seen_watchdogs == [True, True]


def test_preview_core_and_startup_timeouts_accommodate_slow_storage():
    assert archive_preview_native.native_preview_core_timeout_seconds(
        ModelPreviewRenderSettings(use_textures_by_default=False)
    ) == 45.0
    assert archive_preview_native.native_preview_core_timeout_seconds(
        ModelPreviewRenderSettings(use_textures_by_default=True)
    ) == 180.0
    assert mesh_native_client.NATIVE_MESH_CORE_STARTUP_TIMEOUT_SECONDS >= 30.0
    assert native_preview_core.NATIVE_PREVIEW_CORE_STARTUP_TIMEOUT_SECONDS >= 30.0
