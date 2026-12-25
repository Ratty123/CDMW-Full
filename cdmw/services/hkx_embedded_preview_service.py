"""Cancellable archive/model preparation for the embedded HKX preview."""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cdmw.core.archive import (
    build_archive_preview_result,
    build_hkx_physics_overlay_from_document,
    build_hkx_preview_geometry_document,
    read_archive_entry_data,
)
from cdmw.core.archive_resident_index import (
    ResidentArchiveSource,
    archive_file_indexes,
    archive_files_with_extensions,
    open_archive_files,
)
from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry, ArchiveEntryIdentity, ArchivePreviewResult, ModelPreviewData, RunCancelled
from cdmw.rendering.model_preview_prepare import prepare_model_preview
from cdmw.services.hkx_preview_shapes import HkxPreviewShapeParts, model_with_collision_shapes
from cdmw.services.mesh_rust_preview_cache import build_or_lookup_rust_preview_package_from_model

logger = logging.getLogger(__name__)

_STOPPED = "Embedded HKX preview stopped by user."


@dataclass(frozen=True, slots=True)
class HkxEmbeddedPreviewRequest:
    entry_key: ArchiveEntryIdentity
    model_entry: ArchiveEntry
    #: The loaded game files, where the model's textures and physics files are found.
    archive_source: ResidentArchiveSource | None
    package_cache_root: Path | None
    visible_texture_mode: str
    support_texture_slots: tuple[str, ...]
    #: The file open in the editor. Its shapes are drawn, not those of other files of the model.
    hkx_entry: ArchiveEntry | None = None


@dataclass(frozen=True, slots=True)
class HkxEmbeddedPreview:
    entry_key: ArchiveEntryIdentity
    path: str
    result: ArchivePreviewResult
    #: The package the 3D view draws; empty when it could not be built, and why.
    package_path: str = ""
    package_error: str = ""
    shape_parts: tuple[HkxPreviewShapeParts, ...] = ()


def hkx_preview_model_files(
    source: ResidentArchiveSource | None,
    *,
    stop_event: threading.Event | None = None,
) -> tuple[ArchiveEntry, ...]:
    """Every model of the loaded game files, for choosing one to show with an HKX file."""

    if source is None:
        return ()
    return tuple(
        archive_files_with_extensions(
            open_archive_files(source, stop_event=stop_event), sorted(ARCHIVE_MESH_EXTENSIONS), stop_event=stop_event
        )
    )


def _companion(
    entry: ArchiveEntry, by_path: Mapping[str, Sequence[ArchiveEntry]]
) -> ArchiveEntry | None:
    """The other half of a .pam/.pamlod pair."""

    path = entry.path.replace("\\", "/").strip("/").lower()
    if path.endswith(".pam"):
        wanted = path + "lod"
    elif path.endswith(".pamlod"):
        wanted = path[:-3]
    else:
        return None
    found = tuple(by_path.get(wanted) or ())
    return next((item for item in found if item.pamt_path == entry.pamt_path), found[0] if found else None)


def _with_edited_file_shapes(
    model: ModelPreviewData, hkx_entry: ArchiveEntry | None, stop_event: threading.Event | None
) -> ModelPreviewData:
    if hkx_entry is None:
        return model
    data, _decompressed, _note = read_archive_entry_data(hkx_entry, stop_event=stop_event)
    overlay = build_hkx_physics_overlay_from_document(
        build_hkx_preview_geometry_document(data, hkx_entry.path, ()),
        source_path=hkx_entry.path,
        normalization_center=model.normalization_center,
        normalization_scale=model.normalization_scale,
    )
    if overlay is None or not overlay.shapes:
        return model
    if model.physics_overlay is not None:
        overlay = dataclasses.replace(overlay, bones=model.physics_overlay.bones)
    return dataclasses.replace(model, physics_overlay=overlay)


def _with_view_package(
    request: HkxEmbeddedPreviewRequest,
    preview: HkxEmbeddedPreview,
    model: ModelPreviewData,
    stop_event: threading.Event | None,
) -> HkxEmbeddedPreview:
    if request.package_cache_root is None:
        return dataclasses.replace(preview, package_error="no folder for preview files is available")
    shown, shape_parts = model_with_collision_shapes(model)
    try:
        package = build_or_lookup_rust_preview_package_from_model(
            shown,
            cache_root=request.package_cache_root,
            archive_identity=request.model_entry.path,
            # The shapes belong to this one look at the model, so the package is not kept for later.
            cache_mode="off",
            cancelled=stop_event.is_set if stop_event is not None else None,
            # The game's own textures, without the slow made-up maps: the shapes are what matters here.
            material_quality="direct",
            metadata={
                "entry_path": request.model_entry.path,
                "surface": "hkx_editor",
                "source_decoder": "hkx_embedded_preview",
            },
        )
    except RunCancelled:
        raise
    except Exception as exc:
        raise_if_cancelled(stop_event, _STOPPED)
        logger.exception("The HKX editor's 3D preview package could not be built.")
        return dataclasses.replace(preview, package_error=str(exc) or type(exc).__name__)
    return dataclasses.replace(preview, package_path=str(package.package_dir), shape_parts=shape_parts)


def build_hkx_embedded_preview(
    request: HkxEmbeddedPreviewRequest,
    *,
    stop_event: threading.Event | None = None,
) -> HkxEmbeddedPreview:
    raise_if_cancelled(stop_event, _STOPPED)
    by_path, by_basename = archive_file_indexes(
        open_archive_files(request.archive_source, stop_event=stop_event) if request.archive_source is not None else ()
    )
    preview_result = build_archive_preview_result(
        request.model_entry,
        companion_entry=_companion(request.model_entry, by_path),
        texture_entries_by_normalized_path=by_path,
        texture_entries_by_basename=by_basename,
        include_loose_preview_assets=False,
        visible_texture_mode=request.visible_texture_mode,
        support_texture_slots=request.support_texture_slots,
        stop_event=stop_event,
    )
    preview = HkxEmbeddedPreview(request.entry_key, request.model_entry.path, preview_result)
    preview_model = preview_result.preview_model
    if isinstance(preview_model, ModelPreviewData):
        prepared_model, _geometry = prepare_model_preview(
            preview_model,
            # The preview package does its own material work and geometry.
            enable_material_combiner=False,
            build_geometry_blob=False,
            stop_event=stop_event,
        )
        if isinstance(prepared_model, ModelPreviewData):
            prepared_model = _with_edited_file_shapes(prepared_model, request.hkx_entry, stop_event)
        preview = dataclasses.replace(
            preview, result=dataclasses.replace(preview_result, preview_model=prepared_model)
        )
        if isinstance(prepared_model, ModelPreviewData) and prepared_model.meshes:
            preview = _with_view_package(request, preview, prepared_model, stop_event)
    raise_if_cancelled(stop_event, _STOPPED)
    return preview


__all__ = [
    "HkxEmbeddedPreview",
    "HkxEmbeddedPreviewRequest",
    "build_hkx_embedded_preview",
    "hkx_preview_model_files",
]
