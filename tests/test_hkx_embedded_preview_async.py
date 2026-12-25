from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.core.archive_format import parse_archive_pamt
from tests.archive_resident_index_fixtures import write_resident_index
from tests.test_new_item_service import build_package

from tests.hkx_editor_dialog_source_support import hkx_editor_dialog_source

from cdmw.models import (
    ArchiveEntry,
    ArchiveEntryIdentity,
    ArchivePreviewResult,
    HkxPhysicsOverlayData,
    HkxPhysicsOverlayShape,
    ModelPreviewData,
    ModelPreviewMesh,
    RunCancelled,
)
from cdmw.services import hkx_embedded_preview_service as service


def _entry() -> ArchiveEntry:
    return ArchiveEntry("character/test.pac", Path("0.pamt"), Path("0.paz"), 4, 8, 8, 0, 0)


def _request(tmp_path: Path) -> service.HkxEmbeddedPreviewRequest:
    return service.HkxEmbeddedPreviewRequest(
        ArchiveEntryIdentity("character/test.pac", "0.pamt", 0, 4),
        _entry(),
        None,
        tmp_path,
        "mesh_base_first",
        ("normal",),
    )


def test_hkx_embedded_preview_passes_cancellation_to_build_and_prepare(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stop_event = threading.Event()
    seen: list[tuple[str, object]] = []
    model = ModelPreviewData(path="character/test.pac")

    def fake_build(_entry: ArchiveEntry, **kwargs: object) -> ArchivePreviewResult:
        seen.append(("build", kwargs["stop_event"]))
        return ArchivePreviewResult(status="ok", preview_model=model)

    def fake_prepare(preview_model: object, **kwargs: object) -> tuple[object, None]:
        seen.append(("prepare", kwargs["stop_event"]))
        return preview_model, None

    monkeypatch.setattr(service, "build_archive_preview_result", fake_build)
    monkeypatch.setattr(service, "prepare_model_preview", fake_prepare)
    preview = service.build_hkx_embedded_preview(_request(tmp_path), stop_event=stop_event)

    assert preview.result.preview_model is model
    assert seen == [("build", stop_event), ("prepare", stop_event)]


def test_hkx_embedded_preview_honors_pre_cancel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stop_event = threading.Event()
    stop_event.set()
    build_called = False

    def fake_build(*_args: object, **_kwargs: object) -> ArchivePreviewResult:
        nonlocal build_called
        build_called = True
        return ArchivePreviewResult(status="ok")

    monkeypatch.setattr(service, "build_archive_preview_result", fake_build)
    with pytest.raises(RunCancelled, match="stopped by user"):
        service.build_hkx_embedded_preview(_request(tmp_path), stop_event=stop_event)

    assert build_called is False


def test_hkx_embedded_preview_dialog_dispatch_is_cancellable() -> None:
    source = hkx_editor_dialog_source(Path.cwd())
    start = source.index("def _load_hkx_embedded_preview_model")
    body = source[start : source.index("def _choose_and_load_hkx_embedded_preview_model", start)]

    assert "build_hkx_embedded_preview(preview_request, stop_event=stop_event)" in body
    assert "task_accepts_cancel=True" in body
    assert ".is_file()" not in body


def test_collision_shapes_are_drawn_as_their_own_parts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    triangle = ModelPreviewMesh(
        positions=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], indices=[0, 1, 2], source_submesh_index=4
    )
    model = ModelPreviewData(
        path="character/test.pac",
        meshes=[triangle],
        physics_overlay=HkxPhysicsOverlayData(
            shapes=(
                HkxPhysicsOverlayShape(source_shape_index=7, capsule_start=(0, 0, 0), capsule_end=(0, 0, 1), radius=0.2),
                HkxPhysicsOverlayShape(source_shape_index=8),
                HkxPhysicsOverlayShape(
                    source_shape_index=9, vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)), faces=((0, 1, 2),)
                ),
            )
        ),
    )
    drawn: list[ModelPreviewData] = []

    def fake_package(shown: ModelPreviewData, **_kwargs: object) -> SimpleNamespace:
        drawn.append(shown)
        return SimpleNamespace(package_dir=tmp_path / "package")

    monkeypatch.setattr(service, "build_archive_preview_result", lambda *_a, **_k: ArchivePreviewResult("ok", preview_model=model))
    monkeypatch.setattr(service, "build_or_lookup_rust_preview_package_from_model", fake_package)

    preview = service.build_hkx_embedded_preview(_request(tmp_path))

    # A shape without geometry has no part, and the list model stays free of the drawn lines.
    assert [part.target for part in preview.shape_parts] == ["shape/7", "shape/9"]
    assert [mesh.source_submesh_index for mesh in drawn[0].meshes] == [4, 5, 6, 7, 8]
    assert all(mesh.indices and max(mesh.indices) < len(mesh.positions) for mesh in drawn[0].meshes)
    assert len(preview.result.preview_model.meshes) == 1
    assert preview.package_path == str(tmp_path / "package")


def test_model_files_come_from_the_loaded_game_files(tmp_path: Path) -> None:
    root = tmp_path / "packages"
    entries = parse_archive_pamt(
        build_package(
            root, dict.fromkeys(("character/a.pac", "character/a.dds", "object/b.pamlod", "object/b.pam"), b"data")
        )
    )
    source = write_resident_index(root, entries, tmp_path / "generation")

    assert sorted(entry.path for entry in service.hkx_preview_model_files(source)) == [
        "character/a.pac",
        "object/b.pam",
        "object/b.pamlod",
    ]
    assert service.hkx_preview_model_files(None) == ()
