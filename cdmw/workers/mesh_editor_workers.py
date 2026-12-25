"""Background workers for Mesh Editor long-running work."""

from __future__ import annotations

import threading
import time
import shutil
import json
import os
import tempfile
import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass, replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from cdmw.core.atomic_file import atomic_copy_file, atomic_publish_files, atomic_publish_paths, atomic_write_bytes, atomic_write_text
from cdmw.core.mod_package import (
    MeshLooseModAsset,
    MeshLooseModFile,
    write_mesh_loose_mod_package_metadata,
    write_mod_package_manifest,
)
from cdmw.domain.packages.export_policy import (
    MOD_PACKAGE_MANAGER_PROFILES,
    mod_package_export_options_for_manager,
    normalize_mod_package_manager_profile,
)
from cdmw.domain.mesh import MeshEditCommand
from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchRequest
from cdmw.core.filesystem import describe_storage_location
from cdmw.core.helper_progress import format_helper_stall_message
from cdmw.modding.mesh_native_dispatch import last_native_mesh_core_job_stall
from cdmw.models import ModPackageInfo, RunCancelled
from cdmw.modding.mesh_importer import compact_rebuild_report_dict
from cdmw.modding.mesh_parser import ParsedMesh, parse_mesh
from cdmw.modding.mesh_exporter import export_obj
from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
from cdmw.modding.mesh_obj_importer import import_obj
from cdmw.services.mesh_service import MeshService
from cdmw.services.mesh_service_state import MeshExportSnapshot, MeshExportTextureSnapshot
from cdmw.services.archive_overlay_package_service import export_archive_overlay_package
from cdmw.domain.archives.filters import archive_entry_game_root, archive_entry_package_group
from cdmw.workers.mesh_editor_aux_workers import (
    MeshArchiveMaterialContextResult,
    MeshArchiveMaterialContextWorker,
    MeshArchiveSessionLoadResult,
    MeshArchiveSessionLoadWorker,
    MeshDotNetExperimentPackageWorker,
    MeshDotNetSceneFrameWorker,
    MeshExportValidationWorker,
    MeshFileSessionLoadWorker,
    MeshTextureSourceResolveWorker,
)
from cdmw.workers.mesh_editor_export_support import (
    artifact_row as _artifact_row,
    texture_artifact_name as _texture_artifact_name,
)
from cdmw.services.mesh_interchange_export import (
    export_editable_mesh, _raise_export_cancelled, _wait_for_texture_updates,
    _apply_export_texture_bindings, _package_reparse_report,
)
from cdmw.workers.mesh_dotnet_material_update_worker import MeshDotNetMaterialUpdateWorker

_LEGACY_DISPLAY_CLEANUP_ACTIONS = frozenset({"triangulate_display", "quadrangulate_display"})
_BASE_TEXTURE_CHANNELS = frozenset({"base", "base_color", "albedo", "diffuse"})

def _editable_package_mesh_path(path: Path) -> Path:
    if path.is_dir():
        from cdmw.services.mesh_export_support import editable_package_mesh_in_folder
        candidate = editable_package_mesh_in_folder(path)
        if candidate is not None:
            return candidate
    return path


def _game_original_reader(stop_event: threading.Event | None) -> Callable[[object], bytes]:
    """Read what a Build Mod output replaces in the game, never an earlier pass's result.

    A later edit pass reads its source and inherited outputs from the prepared
    copy of the previous result. Recorded as their own original, Update Mod sees
    no change in them and puts the game file back. The entry still names its
    game location, which is read instead; an unreadable one stays unknown.
    """

    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.dmm_runtime_mount import is_dmm_added_entry, is_dmm_note
    from cdmw.services.local_mesh_source import is_local_mesh_entry
    from cdmw.services.mesh_archive_results import RESULT_NOTES

    def read(entry) -> bytes:
        # A file DMM serves is not the game's: the game's own is read in its place,
        # and a file a DMM mod adds or opened directly from disk has no game original at all.
        if is_dmm_added_entry(entry) or is_local_mesh_entry(entry):
            raise FileNotFoundError(entry.path)  # the original stays unknown, as for an unreadable one
        if getattr(entry, "prepared_path", None) is not None and (
                entry.prepared_note in RESULT_NOTES or is_dmm_note(entry.prepared_note)):
            entry = replace(entry, prepared_path=None, prepared_sha256="", prepared_size=None, prepared_note="")
        return read_archive_entry_data(entry, stop_event=stop_event)[0]

    return read


def _ensure_editable_package_sidecar_alias(mesh_path: Path) -> None:
    sidecar_path = Path(f"{mesh_path}.meta.json")
    if sidecar_path.is_file():
        return
    cdmeta_path = mesh_path.parent / "mesh.cdmeta.json"
    if cdmeta_path.is_file():
        atomic_copy_file(cdmeta_path, sidecar_path)


class MeshEditablePackageExportWorker(QObject):
    completed = Signal(int, object, float)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        output_dir: Path | str,
        *,
        name: str = "mesh",
        expected_mesh_revision: int | None = None,
        texture_updates_waiter: Callable[[float], bool] | None = None,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.output_dir = Path(output_dir)
        self.name = str(name or "mesh")
        from cdmw.services.settings_service import read_mesh_export_texture_limit

        self.texture_max_dimension = read_mesh_export_texture_limit(getattr(service, "settings", None))
        self.expected_mesh_revision = expected_mesh_revision
        self.texture_updates_waiter = texture_updates_waiter
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        started = time.perf_counter()
        try:
            result = export_editable_mesh(
                self.service, self.session_id, self.output_dir, name=self.name,
                texture_max_dimension=self.texture_max_dimension,
                expected_mesh_revision=self.expected_mesh_revision,
                texture_updates_waiter=self.texture_updates_waiter, stop_event=self.stop_event,
            )
            if not self.stop_event.is_set():
                self.completed.emit(self.request_id, result, (time.perf_counter() - started) * 1000.0)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshEditablePackageImportWorker(QObject):
    completed = Signal(int, object, object, float)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        package_path: Path | str,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.package_path = Path(package_path)
        from cdmw.services.fbx_blender_conversion import configured_blender
        self.blender_path = configured_blender()
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            started = time.perf_counter()
            mesh_path = _editable_package_mesh_path(self.package_path)
            _ensure_editable_package_sidecar_alias(mesh_path)
            if mesh_path.suffix.lower() == ".glb":
                mesh = import_glb_with_sidecar(mesh_path)
            elif mesh_path.suffix.lower() == ".fbx":
                from cdmw.modding.scene_importer import import_fbx
                from cdmw.modding.mesh_obj_importer import roundtrip_companion_path
                if roundtrip_companion_path(mesh_path) is None:
                    raise ValueError("FBX sidecar is required for editable mesh package import.")
                mesh = import_fbx(mesh_path, blender_path=self.blender_path, stop_event=self.stop_event)
            elif mesh_path.suffix.lower() == ".obj":
                mesh = import_obj(str(mesh_path))
            else:
                raise ValueError("Choose an edited GLB, FBX, or OBJ mesh.")
            if self.stop_event.is_set():
                return
            view = self.service.replace_working_mesh(self.session_id, mesh)
            validation = self.service.validate_export(self.session_id)
            elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
            if not self.stop_event.is_set():
                self.completed.emit(self.request_id, view, validation, elapsed_ms)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshEditCommandWorker(QObject):
    progress_changed = Signal(int, int, str)
    completed = Signal(int, object)
    cancelled = Signal(int, str)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        command: MeshEditCommand,
        *,
        action_text: str = "",
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.command = command
        self.action_text = str(action_text or command.label or command.action or "mesh edit")
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
                return
            self.progress_changed.emit(self.request_id, 0, f"Applying {self.action_text}...")
            time.sleep(0.01)
            command = self.command
            action = str(command.action or "").strip().lower()
            if action in _LEGACY_DISPLAY_CLEANUP_ACTIONS:
                raise RuntimeError(
                    f"{action} is legacy display-shape cleanup and is not available in active Mesh Editor"
                )
            if action == "undo":
                result = self.service.undo(self.session_id)
            elif action == "redo":
                result = self.service.redo(self.session_id)
            elif action == "object_transform":
                params = dict(command.params or {})
                result = self.service.set_object_transform(
                    self.session_id,
                    location=params.get("location"),
                    rotation_degrees=params.get("rotation_degrees"),
                    scale=params.get("scale"),
                    label=str(command.label or self.action_text),
                    stop_event=self.stop_event,
                )
            else:
                params = dict(command.params or {})
                params["stop_event"] = self.stop_event
                result = self.service.apply_command(self.session_id, replace(command, params=params))
            if self.stop_event.is_set():
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
                return
            self.progress_changed.emit(self.request_id, 100, f"Applied {self.action_text}.")
            self.completed.emit(self.request_id, result)
        except RunCancelled:
            self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
            else:
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
        finally:
            self.finished.emit()


class MeshRebuildReportWorker(QObject):
    progress_changed = Signal(int, int, str)
    completed = Signal(int, object)
    cancelled = Signal(int, str)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        *,
        action_text: str = "Rebuild report",
        output_path: Path | str = "",
        developer_override: bool = False,
        developer_override_reason: str = "",
        expected_mesh_revision: int | None = None,
        texture_updates_waiter: Callable[[float], bool] | None = None,
        pac_only: bool = False,
        local_source_path: Path | None = None,
        transfer_pac_shape: bool = False,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.action_text = str(action_text or "Rebuild report")
        self.output_path = Path(output_path) if str(output_path or "").strip() else None
        self.developer_override = bool(developer_override)
        self.developer_override_reason = str(developer_override_reason or "")
        self.expected_mesh_revision = expected_mesh_revision
        self.texture_updates_waiter = texture_updates_waiter
        self.pac_only = bool(pac_only)
        self.local_source_path = local_source_path
        self.transfer_pac_shape = bool(transfer_pac_shape)
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
                return
            self.progress_changed.emit(self.request_id, 0, f"Running {self.action_text}...")
            if self.output_path is not None and self.local_source_path is not None:
                if self.output_path.resolve() == Path(self.local_source_path).resolve():
                    raise RuntimeError("mesh rebuild output must not overwrite the original source asset")
            capture = getattr(self.service, "capture_export_snapshot", None)
            if not callable(capture):
                report = self._run_legacy_service()
            else:
                _wait_for_texture_updates(self.texture_updates_waiter, self.stop_event)
                snapshot = capture(
                    self.session_id,
                    stop_event=self.stop_event,
                    expected_mesh_revision=self.expected_mesh_revision,
                )
                report = self._run_snapshot_export(snapshot)
            # Once the atomic output commit succeeds it is too late to cancel.
            if self.output_path is None and self.stop_event.is_set():
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
                return
            self.progress_changed.emit(self.request_id, 100, f"Finished {self.action_text}.")
            self.completed.emit(self.request_id, report)
        except RunCancelled:
            self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
            else:
                self.cancelled.emit(self.request_id, f"Cancelled {self.action_text}.")
        finally:
            self.finished.emit()

    def _run_legacy_service(self) -> object:
        if self.pac_only or self.transfer_pac_shape:
            raise RuntimeError("PAC export requires a validated mesh snapshot.")
        kwargs = {
            "developer_override": True,
            "developer_override_reason": self.developer_override_reason,
        } if self.developer_override else {}
        if self.output_path is None:
            return self.service.rebuild_report(self.session_id, **kwargs)
        return self.service.rebuild_asset(self.session_id, self.output_path, **kwargs)

    def _run_snapshot_export(self, snapshot: MeshExportSnapshot) -> object:
        if self.pac_only:
            if str(snapshot.mesh.format).lower() != "pac" or self.output_path is None or self.output_path.suffix.lower() != ".pac":
                raise RuntimeError("Export PAC As requires a PAC mesh and a .pac destination.")
            if snapshot.archive_refit_context is not None or snapshot.hair_state is not None:
                raise RuntimeError("This edit needs multiple files. Use Build Mod to save the complete result.")
        result, report = self.service.rebuild_result_from_snapshot(
            snapshot,
            output_path=str(self.output_path or ""),
            developer_override=self.developer_override,
            developer_override_reason=self.developer_override_reason,
            **({"transfer_pac_shape": True, "stop_event": self.stop_event} if self.transfer_pac_shape else {}),
        )
        if self.output_path is None:
            return report
        if getattr(result, "companion_files", ()):
            raise RuntimeError("This edit requires companion files. Use Build Mod to export the complete result.")
        target = self.output_path
        source_text = str(getattr(snapshot.base_mesh or snapshot.mesh, "path", "") or "").strip()
        if source_text and target.resolve(strict=False) == Path(source_text).resolve(strict=False):
            raise RuntimeError("mesh rebuild output must not overwrite the original source asset")
        if snapshot.texture_resources or int(snapshot.material_generation) > 0:
            raise RuntimeError(
                "A PAC alone cannot contain these texture or material changes. Use Build Mod to include their companion files."
                if self.pac_only else "Export Mesh File cannot contain texture or material authoring changes"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f".{target.name}.rebuild-", dir=target.parent) as staging_raw:
            staging_dir = Path(staging_raw)
            staged_target = staging_dir / target.name
            atomic_write_bytes(staged_target, result.data)
            texture_rows: tuple[dict[str, object], ...] = ()
            reparsed = parse_mesh(result.data, str(target))
            output_reparse = {
                "status": "passed",
                "format": str(reparsed.format or ""),
                "submesh_count": len(tuple(reparsed.submeshes or ())),
                "vertex_count": int(reparsed.total_vertices),
                "face_count": int(reparsed.total_faces),
                "dds_readback": [dict(row.get("readback") or {}) for row in texture_rows],
            }
            artifacts = (_artifact_row(staged_target, staging_dir, "rebuilt_mesh"), *texture_rows)
            export_report = self.service.export_snapshot_report(
                snapshot,
                artifacts=artifacts,
                output_reparse=output_reparse,
            )
            if self.transfer_pac_shape:
                export_report = {**export_report, "pac_shape_transfer_lods": report.export_snapshot["pac_shape_transfer_lods"]}
            for key in ("pac_repaired_lods", "pac_lod_repair_refused"):
                if key in report.export_snapshot:
                    export_report = {**export_report, key: report.export_snapshot[key]}
            report = replace(report, output_path=str(target), export_snapshot=export_report)
            if not self.pac_only:
                staged_report = staging_dir / f"{target.name}.export.json"
                atomic_write_text(staged_report, json.dumps(compact_rebuild_report_dict(report), indent=2) + "\n")
            _raise_export_cancelled(self.stop_event)
            staged_files = tuple(path for path in staging_dir.rglob("*") if path.is_file())
            atomic_publish_files(
                {path: target.parent / path.relative_to(staging_dir) for path in staged_files}
            )
        return report


@dataclass(frozen=True, slots=True)
class MeshDirectOutputResult:
    kind: str
    output_path: Path | None
    manager_profile: str = ""
    rebuild_report: object | None = None
    zip_path: Path | None = None
    archive_result: object | None = None
    # The Drafts & Mods record for a built mod, or why it failed.
    saved_work_record: Mapping[str, object] | None = None
    saved_work_error: str = ""
    # Warnings the user needs beside the built mod, such as experimental options.
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _TextureBuildRevision:
    mesh_revision: int
    geometry_layer_revision: int
    mesh_asset_source_hash: str


class MeshDirectOutputWorker(QObject):
    """Capture one immutable revision and publish a mesh-only output."""

    progress_changed = Signal(int, int, str)
    completed = Signal(int, object)
    cancelled = Signal(int, str)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        entry: object,
        *,
        kind: str,
        output_path: Path | str | None = None,
        manager_profile: str = "dmm",
        package_info: ModPackageInfo | None = None,
        create_zip: bool = False,
        expected_mesh_revision: int | None = None,
        texture_updates_waiter: Callable[[float], bool] | None = None,
        archive_dependency_sources: tuple = (),
        archive_material_sources: tuple = (),
        inherited_archive_outputs: tuple = (),
        saved_work_root: Path | str | None = None,
        include_refit_body: bool = False,
        keep_layers: tuple[str, ...] = (),
        transfer_pac_shape: bool = False,
        repair_lods: bool = True,
        trim_lods: bool = True,
        jiggle_transfer: object | None = None,
        body_hiding: object | None = None,
        texture_outputs: tuple = (),
        baked_pbr_plan: object | None = None,
        texture_work_root: Path | str | None = None,
        textures_only: bool = False,
        hair_export_mode: str = "add_additive",
        hair_target_stem: str = "",
        hair_custom_icon_path: Path | str | None = None,
        send_to_dmm_mods: Path | str | None = None,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.entry = entry
        self.kind = str(kind or "").strip().lower()
        self.output_path = Path(output_path) if output_path is not None else None
        requested_profile = str(manager_profile or "").strip().lower()
        normalized_profile = normalize_mod_package_manager_profile(requested_profile)
        if requested_profile and requested_profile not in MOD_PACKAGE_MANAGER_PROFILES:
            raise ValueError(f"Unsupported mesh mod manager profile: {manager_profile}")
        if self.kind == "overlay_package" and normalized_profile != "dmm":
            raise ValueError("Mesh archive-group packages are supported only for the DMM manager profile")
        self.manager_profile = normalized_profile
        self.package_info = replace(package_info) if package_info is not None else None
        self.create_zip = bool(create_zip)
        self.expected_mesh_revision = expected_mesh_revision
        self.texture_updates_waiter = texture_updates_waiter
        self.archive_dependency_sources = archive_dependency_sources
        self.archive_material_sources = archive_material_sources
        self.inherited_archive_outputs = inherited_archive_outputs
        self.include_refit_body = bool(include_refit_body)
        self.keep_layers = tuple(str(name) for name in keep_layers)
        self.transfer_pac_shape = bool(transfer_pac_shape)
        self.repair_lods = bool(repair_lods)
        self.trim_lods = bool(trim_lods)
        if self.transfer_pac_shape and (textures_only or self.kind not in {"loose_mod", "overlay_package"}):
            raise ValueError("PAC shape transfer needs a mesh in Build Mod.")
        # Morph & Refit experimental output steps (immutable settings captured on the UI thread).
        self.jiggle_transfer = jiggle_transfer
        self.body_hiding = body_hiding
        self.hair_export_mode = str(hair_export_mode or "add_additive").strip().lower()
        self.hair_target_stem = str(hair_target_stem or "").strip()
        self.hair_custom_icon_path = Path(hair_custom_icon_path) if hair_custom_icon_path else None
        self.send_to_dmm_mods = Path(send_to_dmm_mods) if send_to_dmm_mods is not None else None
        # Step 8: textures edited from the Mesh Editor's Textures panel, already planned
        # (cdmw.services.mesh_live_texture_output); encoded here, off the UI thread.
        self.texture_outputs = tuple(texture_outputs)
        self.baked_pbr_plan = baked_pbr_plan
        has_baked_pbr = bool(baked_pbr_plan is not None and getattr(baked_pbr_plan, "outputs", ()))
        if (self.texture_outputs or has_baked_pbr) and (self.kind not in {"loose_mod", "overlay_package"} or texture_work_root is None):
            raise ValueError("Edited textures are written only by Build Mod.")
        self.texture_work_root = Path(texture_work_root) if texture_work_root is not None else None
        #: Only the edited textures: the mesh was not changed and is not written.
        self.textures_only = bool(textures_only)
        if self.textures_only and not (self.texture_outputs or has_baked_pbr):
            raise ValueError("A texture-only mod needs edited textures.")
        if self.keep_layers and self.kind not in {"loose_mod", "overlay_package"}:
            raise ValueError("Layers underneath apply only to Build Mod outputs.")
        if (self.jiggle_transfer is not None or self.body_hiding is not None) and self.kind not in {"loose_mod", "overlay_package"}:
            raise ValueError("Jiggle transfer and body hiding apply only to Build Mod outputs.")
        if self.keep_layers and self.body_hiding is not None:
            raise ValueError("Choose either Keep layers underneath or Body hiding; both change the same shrink tags.")
        self.saved_work_root = (
            Path(saved_work_root)
            if saved_work_root is not None and self.kind in {"loose_mod", "overlay_package"}
            else None
        )
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        replacement_baselines = None
        texture_workspace = None
        try:
            if self.texture_work_root is not None and (self.texture_outputs or self.baked_pbr_plan is not None):
                # Multiple documents can encode the same revision number concurrently.
                self.texture_work_root.mkdir(parents=True, exist_ok=True)
                texture_workspace = tempfile.TemporaryDirectory(prefix="build-", dir=self.texture_work_root,
                                                               ignore_cleanup_errors=True)
                self.texture_work_root = Path(texture_workspace.name)
            if self.stop_event.is_set():
                raise RunCancelled("Mesh output cancelled")
            if self.textures_only:
                from cdmw.services.mesh_live_texture_output import can_build_textures_alone

                if self.inherited_archive_outputs or self.keep_layers or self.jiggle_transfer or self.body_hiding:
                    raise ValueError("Validate this mesh before building the mod.")
                revision = None
                if self.service is not None:
                    _wait_for_texture_updates(self.texture_updates_waiter, self.stop_event)
                    session = self.service._session(self.session_id)
                    with session.export_lock:
                        if session.closed or not can_build_textures_alone(self.service, self.session_id, session):
                            raise ValueError("The mesh changed. Validate it before building the mod.")
                        revision = _TextureBuildRevision(session.revision, session.geometry_layer_revision,
                                                         session.mesh_asset_source_hash)
                result = self._write_textures_only()
                if revision is not None:
                    result = self._register_saved_work(revision, result)
                self.completed.emit(self.request_id, result)
                return
            self.progress_changed.emit(self.request_id, 0, "Capturing the validated Mesh Editor revision...")
            _wait_for_texture_updates(self.texture_updates_waiter, self.stop_event)
            snapshot = self.service.capture_export_snapshot(
                self.session_id,
                stop_event=self.stop_event,
                expected_mesh_revision=self.expected_mesh_revision,
            )
            if self.transfer_pac_shape:
                from cdmw.services.mesh_lod_output import can_transfer_pac_shape
                if not can_transfer_pac_shape(snapshot):
                    raise ValueError("Shape transfer requires a validated multi-LOD PAC with unchanged topology.")
            if self.kind == "archive_result":
                from cdmw.services.mesh_archive_results import prepare_mesh_archive_result
                if self.output_path is None:
                    raise ValueError("An archive result needs a workspace output folder.")
                prepared = prepare_mesh_archive_result(self.service, snapshot, self.entry,
                    self.archive_dependency_sources, self.output_path, stop_event=self.stop_event,
                    material_contexts=self.archive_material_sources)
                self.completed.emit(self.request_id, MeshDirectOutputResult(
                    kind=self.kind, output_path=prepared.root, archive_result=prepared))
                return
            if snapshot.hair_state is not None:
                if self.manager_profile != "dmm":
                    raise ValueError("Hairstyles currently support only DMM output.")
                from cdmw.services.mesh_hair_output import (
                    export_hair_package, export_hair_to_dmm, validate_hair_output,
                )
                entry_path = str(getattr(self.entry, "path", "") or "").strip()
                self._built_target_paths = (entry_path,) if entry_path else ()
                if self.kind == "loose_mod":
                    from cdmw.core.pathc_format import PathcError, with_stored_mip_sizes
                    from cdmw.services.mesh_replacement_import import archive_entry
                    validate_hair_output(snapshot)
                    rebuilt, report = self.service.rebuild_result_from_snapshot(snapshot)
                    state = getattr(snapshot, "replacement_state", None)
                    target_entry = self.entry
                    requests = []
                    additions = []
                    if state is not None:
                        replacement_baselines = tempfile.TemporaryDirectory(prefix="cdmw-hair-loose-baselines-")

                        def captured_entry(item, data):
                            digest = hashlib.sha256(data).hexdigest()
                            path = Path(replacement_baselines.name) / digest
                            path.write_bytes(data)
                            return replace(item, prepared_path=path, prepared_sha256=digest, prepared_size=len(data))

                        target_entry = captured_entry(target_entry, snapshot.original_data)
                        for file in rebuilt.companion_files:
                            file_data = file.data
                            if file.path.casefold().endswith(".dds") and file_data[:4] == b"DDS ":
                                try:
                                    file_data = with_stored_mip_sizes(file_data)
                                except PathcError:
                                    pass
                            companion_entry = archive_entry(file)
                            if companion_entry is not None:
                                baseline = next(
                                    (item for item in state.dependencies if item.path.casefold() == file.path.casefold()),
                                    None,
                                )
                                if baseline is None:
                                    raise ValueError(f"Hair companion has no captured baseline: {file.path}")
                                companion_entry = captured_entry(companion_entry, baseline.data)
                                requests.append(ArchivePatchRequest(companion_entry, file_data))
                            else:
                                additions.append(ArchiveAddRequest(Path(target_entry.pamt_path), file.path, file_data))
                    requests.append(ArchivePatchRequest(target_entry, rebuilt.data))
                    if self.texture_outputs:
                        from cdmw.services.mesh_live_texture_output import encode_live_texture_outputs

                        taken = {str(request.entry.path).replace("\\", "/").casefold() for request in requests}
                        taken.update(str(item.path).replace("\\", "/").casefold() for item in additions)
                        for texture in encode_live_texture_outputs(self.texture_outputs, self.texture_work_root,
                                                                   stop_event=self.stop_event):
                            if str(texture.entry.path).replace("\\", "/").casefold() in taken:
                                raise ValueError(f"{texture.entry.path} is already part of this mod; the edited texture "
                                                 "cannot change it as well.")
                            requests.append(texture)
                    baked_metadata = self._merge_baked_pbr_outputs(requests, additions)
                    self._record_output_paths(requests, additions)
                    metadata = self._metadata(snapshot, report)
                    if self.texture_outputs or baked_metadata:
                        from cdmw.services.mesh_live_texture_output import live_texture_metadata

                        meta_payload = json.loads(metadata)
                        if self.texture_outputs:
                            meta_payload["textures"] = live_texture_metadata(self.texture_outputs)
                        if baked_metadata:
                            meta_payload["baked_pbr_materials"] = baked_metadata
                        metadata = (json.dumps(meta_payload, indent=2, default=str) + "\n").encode("utf-8")
                    if self.send_to_dmm_mods is not None:
                        title = (
                            str(getattr(self.package_info, "title", "") or "").strip()
                            or f"{snapshot.hair_state.payload['template']['character']} - "
                               f"{snapshot.hair_state.payload.get('style_name', 'Hair')}"
                        )
                        saved_output, saved_zip = self.output_path, self.create_zip

                        def _write_staged(staged_dir: Path) -> None:
                            self.output_path = staged_dir
                            self.create_zip = False
                            self._write_loose_mod(tuple(requests), metadata, report, additions=tuple(additions))

                        try:
                            folder, _replaced = export_hair_to_dmm(
                                self.send_to_dmm_mods, title, _write_staged, stop_event=self.stop_event,
                            )
                        finally:
                            self.output_path = saved_output
                            self.create_zip = saved_zip
                        result = MeshDirectOutputResult(
                            kind=self.kind, output_path=folder, manager_profile="dmm", rebuild_report=report,
                        )
                    else:
                        result = self._write_loose_mod(tuple(requests), metadata, report, additions=tuple(additions))
                    result = self._register_saved_work(snapshot, result)
                    self.completed.emit(self.request_id, result)
                    return
                if self.kind != "overlay_package":
                    raise ValueError("Hairstyles require Build Mod → DMM Archive Group or DMM Loose Mod.")
                rebuilt, report = self.service.rebuild_result_from_snapshot(snapshot)
                use_additive = self.hair_export_mode != "add_full"
                notes: list[str] = []
                extra_overrides: dict[str, bytes] = {}
                extra_additions: dict[str, bytes] = {}
                if self.texture_outputs:
                    from cdmw.services.mesh_live_texture_output import encode_live_texture_outputs

                    for tex_req in encode_live_texture_outputs(
                        self.texture_outputs, self.texture_work_root, stop_event=self.stop_event,
                    ):
                        extra_overrides[str(tex_req.entry.path)] = tex_req.payload_data
                if self.baked_pbr_plan is not None and getattr(self.baked_pbr_plan, "outputs", ()):
                    from cdmw.services.mesh_pbr_paint_output import (
                        apply_baked_pbr_xml_patch,
                        encode_baked_pbr_material_outputs,
                    )

                    baked_patches, baked_adds = encode_baked_pbr_material_outputs(
                        self.baked_pbr_plan, self.texture_work_root, stop_event=self.stop_event,
                    )
                    rebuilt_comp = {
                        file.path.replace("\\", "/").casefold(): file.data
                        for file in rebuilt.companion_files
                    }
                    for patch in baked_patches:
                        patch_key = str(patch.entry.path).replace("\\", "/").casefold()
                        if patch_key in rebuilt_comp:
                            extra_overrides[str(patch.entry.path)] = apply_baked_pbr_xml_patch(
                                rebuilt_comp[patch_key].decode("utf-8-sig"),
                                self.baked_pbr_plan,
                            )
                        else:
                            extra_overrides[str(patch.entry.path)] = patch.payload_data
                    for add in baked_adds:
                        extra_additions[str(add.path)] = add.payload_data
                if self.send_to_dmm_mods is not None:
                    title = (
                        str(getattr(self.package_info, "title", "") or "").strip()
                        or f"{snapshot.hair_state.payload['template']['character']} - "
                           f"{snapshot.hair_state.payload.get('style_name', 'Hair')}"
                    )

                    def _export_staged(staged_dir: Path) -> None:
                        export_kwargs = {
                            "stop_event": self.stop_event,
                            "on_log": lambda message: self.progress_changed.emit(self.request_id, 25, message),
                            "notes": notes,
                        }
                        if self.package_info is not None:
                            export_kwargs["package_info"] = self.package_info
                        if not use_additive:
                            export_kwargs["use_dmm_additive_tables"] = False
                        if self.hair_target_stem:
                            export_kwargs["target_stem_override"] = self.hair_target_stem
                        if self.hair_custom_icon_path is not None:
                            export_kwargs["custom_icon_path"] = self.hair_custom_icon_path
                        if extra_overrides:
                            export_kwargs["extra_overrides"] = extra_overrides
                        if extra_additions:
                            export_kwargs["extra_additions"] = extra_additions
                        export_hair_package(snapshot, rebuilt, self.entry, staged_dir, **export_kwargs)

                    output, _replaced = export_hair_to_dmm(
                        self.send_to_dmm_mods, title, _export_staged, stop_event=self.stop_event, notes=notes,
                    )
                    zip_path = None
                else:
                    if self.output_path is None:
                        raise ValueError("Hairstyles require an output folder.")
                    export_kwargs = {
                        "stop_event": self.stop_event,
                        "on_log": lambda message: self.progress_changed.emit(self.request_id, 25, message),
                        "notes": notes,
                    }
                    if self.package_info is not None:
                        export_kwargs["package_info"] = self.package_info
                    if self.create_zip:
                        export_kwargs["create_zip"] = True
                    if not use_additive:
                        export_kwargs["use_dmm_additive_tables"] = False
                    if self.hair_target_stem:
                        export_kwargs["target_stem_override"] = self.hair_target_stem
                    if self.hair_custom_icon_path is not None:
                        export_kwargs["custom_icon_path"] = self.hair_custom_icon_path
                    if extra_overrides:
                        export_kwargs["extra_overrides"] = extra_overrides
                    if extra_additions:
                        export_kwargs["extra_additions"] = extra_additions
                    output = export_hair_package(snapshot, rebuilt, self.entry, self.output_path, **export_kwargs)
                    candidate_zip = output.with_name(output.name + ".zip")
                    zip_path = candidate_zip if (self.create_zip and candidate_zip.is_file()) else None
                result = MeshDirectOutputResult(
                    kind=self.kind, output_path=output, manager_profile="dmm",
                    rebuild_report=report, zip_path=zip_path, notes=tuple(notes),
                )
                result = self._register_saved_work(snapshot, result)
                self.completed.emit(self.request_id, result)
                return
            if snapshot.texture_resources or int(snapshot.material_generation) > 0:
                raise RuntimeError(
                    "Mesh-only outputs cannot contain texture or material authoring changes"
                )
            from cdmw.services.mesh_archive_results import BODY_RESULT_NOTE
            if getattr(snapshot, "archive_refit_context", None) is None:
                components = ((self.entry, snapshot),)
            else:
                from cdmw.services.mesh_archive_refit import archive_refit_snapshots
                components = archive_refit_snapshots(snapshot)
                if components[0][0].identity != self.entry.identity:
                    raise RuntimeError("Archive Refit output target no longer matches the loaded source")
            body = self._fit_body_flags(snapshot, components)
            from cdmw.services.mesh_asset_context import is_item_set
            editing_set = is_item_set(getattr(snapshot, "archive_refit_context", None))
            if editing_set:
                from cdmw.services.mesh_item_set_editing import item_set_omitted_assets
                omitted = item_set_omitted_assets(snapshot)
                body = tuple(entry.identity in omitted for entry, _component in components)
            omitted_paths = [entry.path for (entry, _component), omit in zip(components, body) if omit]
            requests = []
            additions = []
            reports = []
            written = []
            report = None
            for index, (entry, component) in enumerate(components):
                _raise_export_cancelled(self.stop_event)
                if body[index] and index:
                    continue
                # The target's rebuild report describes the output, written or not.
                rebuilt, component_report = self.service.rebuild_result_from_snapshot(
                    component, **({"transfer_pac_shape": True, "stop_event": self.stop_event}
                                  if self.transfer_pac_shape else {}),
                    **({} if self.repair_lods else {"repair_lods": False}),
                    **({} if self.trim_lods else {"trim_lods": False}))
                if not index:
                    report = component_report
                if body[index]:
                    continue
                if editing_set and rebuilt.data == component.original_data:
                    continue
                if getattr(component, "replacement_state", None) is not None:
                    from cdmw.services.mesh_replacement_import import archive_entry, archive_location
                    state = component.replacement_state
                    if state.target_path.casefold() != entry.path.casefold() or (
                        state.target_location is not None and state.target_location != archive_location(entry)
                    ):
                        raise RuntimeError("Replacement output target no longer matches the captured archive identity.")
                    if replacement_baselines is None:
                        replacement_baselines = tempfile.TemporaryDirectory(prefix="cdmw-replacement-baselines-")

                    def captured_entry(item, data):
                        digest = hashlib.sha256(data).hexdigest()
                        path = Path(replacement_baselines.name) / digest
                        path.write_bytes(data)
                        return replace(item, prepared_path=path, prepared_sha256=digest, prepared_size=len(data))

                    entry = captured_entry(entry, component.original_data)
                    for file in rebuilt.companion_files:
                        companion_entry = archive_entry(file)
                        if companion_entry is not None:
                            baseline = next((item for item in state.dependencies if item.path.casefold() == file.path.casefold()), None)
                            if baseline is None:
                                raise ValueError(f"Replacement companion has no captured baseline: {file.path}")
                            companion_entry = captured_entry(companion_entry, baseline.data)
                            requests.append(ArchivePatchRequest(companion_entry, file.data))
                        else:
                            additions.append(ArchiveAddRequest(Path(entry.pamt_path), file.path, file.data))
                requests.append(ArchivePatchRequest(entry, rebuilt.data))
                reports.append(component_report)
                written.append((entry, component))
            if editing_set and (snapshot.archive_refit_context.material_colours or snapshot.archive_refit_context.emissions):
                # Material colours and Glow of the set's pieces: each piece's own material file,
                # plus any glow map the Glow writer made for a material without one.
                from cdmw.services.mesh_material_colours import item_set_material_files
                taken = {str(request.entry.path).replace("\\", "/").casefold() for request in requests}
                for owner, colour_entry, _original, data, extras in item_set_material_files(
                        snapshot.archive_refit_context, self.stop_event):
                    if owner.entry.identity in omitted:
                        continue
                    if str(colour_entry.path).replace("\\", "/").casefold() in taken:
                        raise ValueError(f"{colour_entry.path} is already part of this mod; its colours cannot change it as well.")
                    requests.append(ArchivePatchRequest(colour_entry, data))
                    for file in extras:
                        additions.append(ArchiveAddRequest(Path(owner.entry.pamt_path), file.path, file.data))
            if self.inherited_archive_outputs:
                from cdmw.services.mesh_archive_results import ADDED_RESULT_NOTE
                from cdmw.services.archive_read_service import read_archive_entry_data
                normalize = lambda path: str(path).replace("\\", "/").casefold()
                added_paths = {normalize(item.path) for item in self.inherited_archive_outputs
                               if item.prepared_note == ADDED_RESULT_NOTE}
                # A generated companion may already have become a prepared source
                # in the next pass. It still needs an addition in the final mod.
                for request in tuple(requests):
                    if normalize(request.entry.path) in added_paths:
                        requests.remove(request)
                        additions.append(ArchiveAddRequest.from_template(request.entry, request.entry.path, request.payload_data))
                included = {normalize(request.entry.path) for request in requests}
                included.update(normalize(request.path) for request in additions)
                # An earlier pass's copy of a body left out of this mod stays out too.
                included.update(normalize(path) for path in omitted_paths)
                from cdmw.services.mesh_refit_body_sources import is_reference_body_entry
                for inherited in self.inherited_archive_outputs:
                    if is_reference_body_entry(inherited) or normalize(inherited.path) in included:
                        continue
                    if inherited.prepared_note == BODY_RESULT_NOTE and not self.include_refit_body:
                        omitted_paths.append(inherited.path)
                        included.add(normalize(inherited.path))
                        continue
                    _raise_export_cancelled(self.stop_event)
                    data = read_archive_entry_data(inherited, stop_event=self.stop_event)[0]
                    if inherited.prepared_note == ADDED_RESULT_NOTE:
                        additions.append(ArchiveAddRequest.from_template(inherited, inherited.path, data))
                    else:
                        requests.append(ArchivePatchRequest(inherited, data))
                    included.add(normalize(inherited.path))
            if self.texture_outputs:
                from cdmw.services.mesh_live_texture_output import encode_live_texture_outputs

                self.progress_changed.emit(self.request_id, 60, "Writing the edited textures...")
                taken = {str(request.entry.path).replace("\\", "/").casefold() for request in requests}
                taken.update(str(item.path).replace("\\", "/").casefold() for item in additions)
                for texture in encode_live_texture_outputs(self.texture_outputs, self.texture_work_root,
                                                           stop_event=self.stop_event):
                    if str(texture.entry.path).replace("\\", "/").casefold() in taken:
                        raise ValueError(f"{texture.entry.path} is already part of this mod; the edited texture "
                                         "cannot change it as well.")
                    requests.append(texture)
            baked_metadata = self._merge_baked_pbr_outputs(requests, additions)
            if not requests and not additions:
                if editing_set:
                    raise ValueError("The included item set files have no changes to write")
                raise ValueError("Only the body is left to write. Turn on Include the body to build it.")
            jiggle_report = None
            if self.jiggle_transfer is not None:
                from cdmw.services.mesh_service_morph_jiggle import transfer_jiggle_for_build

                self.progress_changed.emit(self.request_id, 55, "Transferring body jiggle (experimental)...")
                from cdmw.services.mesh_archive_refit import archive_refit_body_assets

                morph = self.service.cached_morph_state(self.session_id)
                bodies = {asset.entry.identity for asset in archive_refit_body_assets(
                    getattr(snapshot, "archive_refit_context", None), morph)}
                # The body as it is now: Fit sliders or sculpting may have moved it.
                body_current = next((self.service.rebuild_result_from_snapshot(component)[0].data
                                     for entry, component in components if entry.identity in bodies), None)
                requests, jiggle_report = transfer_jiggle_for_build(
                    snapshot, morph, self.jiggle_transfer, requests,
                    body_current=body_current, stop_event=self.stop_event)
            cross_report = None
            from cdmw.services.mesh_refit_cross_body import retarget_outfit_for_build, session_cross_body

            cross = session_cross_body(getattr(snapshot, "archive_refit_context", None))
            if cross is not None:
                self.progress_changed.emit(self.request_id, 57, "Checking the ported outfit's bones (experimental)...")
                requests, cross_report = retarget_outfit_for_build(
                    snapshot, self.service.cached_morph_state(self.session_id), cross, requests,
                    stop_event=self.stop_event)
            layers = None
            if self.keep_layers:
                refit_body_ids = frozenset()
                if self.include_refit_body and getattr(snapshot, "archive_refit_context", None) is not None:
                    from cdmw.services.mesh_archive_refit import archive_refit_body_assets

                    refit_body_ids = frozenset(asset.entry.identity for asset in archive_refit_body_assets(
                        snapshot.archive_refit_context, self.service.cached_morph_state(self.session_id)))
                layers = self._layer_visibility(requests, additions, written, body_identities=refit_body_ids)
            hiding = self._body_hiding_patches(requests, additions, written) if self.body_hiding is not None else None
            if self.stop_event.is_set():
                raise RunCancelled("Mesh output cancelled")
            self._record_output_paths(requests, additions)
            metadata = self._metadata(snapshot, report)
            if self.texture_outputs or baked_metadata:
                from cdmw.services.mesh_live_texture_output import live_texture_metadata

                payload = json.loads(metadata)
                if self.texture_outputs:
                    payload["textures"] = live_texture_metadata(self.texture_outputs)
                if baked_metadata:
                    payload["baked_pbr_materials"] = baked_metadata
                metadata = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
            if layers is not None:
                payload = json.loads(metadata)
                payload["layer_visibility"] = layers.record
                metadata = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
            if jiggle_report is not None or hiding is not None or cross_report is not None:
                payload = json.loads(metadata)
                if cross_report is not None:
                    payload["cross_body"] = {"settings": cross.to_dict(), **cross_report.record()}
                if jiggle_report is not None:
                    payload["jiggle_transfer"] = {
                        "experimental": True, "settings": self.jiggle_transfer.to_dict(),
                        "summary": jiggle_report.summary(),
                        "missing_palette_bones": {k: list(v) for k, v in jiggle_report.missing_palette_bones.items()}}
                if hiding is not None:
                    payload["body_hiding"] = hiding.record
                metadata = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
            if len(written) > 1 or omitted_paths or (written and written[0][0].identity != self.entry.identity):
                payload = json.loads(metadata)
                payload["assets"] = [
                    {"path": entry.path, "source_sha256": component.mesh_asset_source_hash,
                     "rebuild_report": compact_rebuild_report_dict(component_report, max_changed_byte_ranges=64)}
                    for (entry, component), component_report in zip(written, reports, strict=True)
                ]
                if omitted_paths:
                    payload["omitted_body_assets"] = list(omitted_paths)
                metadata = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
            if self.kind == "loose_mod":
                result = self._write_loose_mod(tuple(requests), metadata, report, additions=tuple(additions)) if additions else self._write_loose_mod(tuple(requests), metadata, report)
            elif self.kind == "overlay_package":
                result = self._write_overlay_package(tuple(requests), metadata, report, additions=tuple(additions)) if additions else self._write_overlay_package(tuple(requests), metadata, report)
            else:
                raise ValueError(f"Unsupported Mesh Editor output kind: {self.kind}")
            from cdmw.services.mesh_lod_output import far_model_note, lod_repair_note, lod_trim_note

            written_paths = (*(request.entry.path for request in requests), *(item.path for item in additions))
            notes = (*filter(None, (lod_repair_note(reports), lod_trim_note(reports),
                                    far_model_note(reports, written_paths))),
                     *(cross_report.notes if cross_report is not None else ()),
                     *(layers.notes if layers is not None else ()), *(hiding.notes if hiding is not None else ()),
                     *((jiggle_report.summary(), *jiggle_report.notes) if jiggle_report is not None else ()))
            if notes:
                result = replace(result, notes=tuple(dict.fromkeys(notes)))
            result = self._register_saved_work(snapshot, result)
            self.progress_changed.emit(self.request_id, 100, "Mesh-only output is ready.")
            self.completed.emit(self.request_id, result)
        except RunCancelled:
            self.cancelled.emit(self.request_id, "Mesh output cancelled.")
        except Exception as exc:
            if self.stop_event.is_set():
                self.cancelled.emit(self.request_id, "Mesh output cancelled.")
            else:
                stall_source = (
                    {
                        "recoverable_stall": True,
                        "stalled_stage": getattr(exc, "stalled_stage", ""),
                        "stall_kind": getattr(exc, "stall_kind", "inactivity"),
                        "elapsed_seconds": getattr(exc, "elapsed_seconds", 0.0),
                    }
                    if bool(getattr(exc, "recoverable_stall", False))
                    else dict(last_native_mesh_core_job_stall() or {})
                )
                if bool(stall_source.get("recoverable_stall")):
                    storage_info = None
                    for candidate in (self.output_path, tempfile.gettempdir()):
                        if not candidate:
                            continue
                        info = describe_storage_location(candidate)
                        if storage_info is None:
                            storage_info = info
                        if info is not None and getattr(info, "is_slow_or_external", False):
                            storage_info = info
                            break
                    self.error.emit(
                        self.request_id,
                        format_helper_stall_message(
                            stage=str(stall_source.get("stalled_stage") or ""),
                            stall_kind=str(stall_source.get("stall_kind") or "inactivity"),
                            elapsed_seconds=float(stall_source.get("elapsed_seconds") or 0.0),
                            storage_info=storage_info,
                        ),
                    )
                else:
                    self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            if texture_workspace is not None:
                texture_workspace.cleanup()
            if replacement_baselines is not None:
                replacement_baselines.cleanup()
            self.archive_material_sources = ()
            self.texture_outputs = ()
            self.baked_pbr_plan = None
            self.finished.emit()

    def _merge_baked_pbr_outputs(self, requests: list, additions: list) -> list[dict[str, object]]:
        plan = self.baked_pbr_plan
        if getattr(plan, "blocked", ()):
            raise ValueError("\n".join(plan.blocked))
        return [row for part in getattr(plan, "plans", (plan,))
                for row in self._merge_baked_plan(part, requests, additions)]

    def _merge_baked_plan(self, plan, requests, additions):
        if plan is None or not getattr(plan, "outputs", ()):
            return []
        from cdmw.services.mesh_pbr_paint_output import (
            apply_baked_pbr_xml_patch,
            encode_baked_pbr_material_outputs,
        )

        baked_patches, baked_additions = encode_baked_pbr_material_outputs(
            plan,
            self.texture_work_root,
            stop_event=self.stop_event,
        )

        def baked_output_path_key(path):
            return str(path).replace("\\", "/").casefold()

        def material_output_conflict(path):
            return ValueError(f"Cannot combine material edits for {path}")

        # A previous pass can have created the sidecar or its maps. Each
        # virtual path must still have only one writer, with its original role.
        existing = {baked_output_path_key(row.entry.path): (requests, i) for i, row in enumerate(requests)}
        existing.update({baked_output_path_key(row.path): (additions, i) for i, row in enumerate(additions)})
        inherited = {baked_output_path_key(row.path) for row in self.inherited_archive_outputs}
        xml_norm = baked_output_path_key(plan.xml_entry.path)
        for patch in baked_patches:
            norm = baked_output_path_key(patch.entry.path)
            if norm not in existing:
                requests.append(patch)
                continue
            rows, index = existing[norm]
            payload = patch.payload_data
            if norm == xml_norm:
                try:
                    payload = apply_baked_pbr_xml_patch(rows[index].payload_data.decode("utf-8"), plan)
                except (UnicodeDecodeError, ValueError) as exc:
                    raise material_output_conflict(norm) from exc
            rows[index] = replace(rows[index], payload_data=payload)

        for addition in baked_additions:
            norm = baked_output_path_key(addition.path)
            if norm not in existing:
                additions.append(addition)
                continue
            rows, index = existing[norm]
            previous = rows[index]
            if norm not in inherited:
                if previous.payload_data != addition.payload_data:
                    raise material_output_conflict(norm)
                continue
            if rows is additions:
                additions[index] = addition
            else:
                requests[index] = replace(previous, payload_data=addition.payload_data)
        return [
            {
                "part": out.wrapper_submesh_name,
                "base_path": out.base_path,
                "material_path": out.material_path,
                "normal_path": out.normal_path,
                "emissive_path": out.emissive_path,
                "base_format": out.base_format,
                "mip_count": out.mip_count,
            }
            for out in plan.outputs
        ]

    def _write_textures_only(self) -> MeshDirectOutputResult:
        """Build Mod with only the edited textures / baked PBR materials (step 8); the mesh stays as the game has it."""

        from cdmw.services.mesh_live_texture_output import encode_live_texture_outputs, live_texture_metadata

        self.progress_changed.emit(self.request_id, 20, "Writing the edited textures...")
        requests = list(
            encode_live_texture_outputs(self.texture_outputs, self.texture_work_root, stop_event=self.stop_event)
            if self.texture_outputs else ()
        )
        additions: list = []
        baked_metadata = self._merge_baked_pbr_outputs(requests, additions)
        self._record_output_paths(requests, additions)
        _raise_export_cancelled(self.stop_event)
        payload = {
            "format": "cdmw_mesh_editor_output_v1",
            "source_path": str(getattr(self.entry, "path", "") or ""),
            "manager_profile": self.manager_profile,
            "target_paths": list(self._built_target_paths),
            "contents": ["edited_textures"],
            "textures": live_texture_metadata(self.texture_outputs) if self.texture_outputs else [],
        }
        if baked_metadata:
            payload["baked_pbr_materials"] = baked_metadata
        metadata = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
        self.progress_changed.emit(self.request_id, 80, "Writing the mod folder...")
        if self.kind == "loose_mod":
            if self.send_to_dmm_mods is not None:
                from cdmw.services.mesh_hair_output import export_hair_to_dmm

                title = (
                    str(getattr(self.package_info, "title", "") or "").strip()
                    or Path(str(getattr(self.entry, "path", "") or "hair")).stem
                    or "Hair Textures"
                )
                saved_output, saved_zip = self.output_path, self.create_zip

                def _write_staged(staged_dir: Path) -> None:
                    self.output_path = staged_dir
                    self.create_zip = False
                    (
                        self._write_loose_mod(tuple(requests), metadata, None, additions=tuple(additions))
                        if additions else self._write_loose_mod(tuple(requests), metadata, None)
                    )

                try:
                    folder, _replaced = export_hair_to_dmm(
                        self.send_to_dmm_mods, title, _write_staged, stop_event=self.stop_event,
                    )
                finally:
                    self.output_path = saved_output
                    self.create_zip = saved_zip
                result = MeshDirectOutputResult(
                    kind=self.kind, output_path=folder, manager_profile="dmm",
                )
            else:
                result = (
                    self._write_loose_mod(tuple(requests), metadata, None, additions=tuple(additions))
                    if additions else self._write_loose_mod(tuple(requests), metadata, None)
                )
        elif self.kind == "overlay_package":
            result = (
                self._write_overlay_package(tuple(requests), metadata, None, additions=tuple(additions))
                if additions else self._write_overlay_package(tuple(requests), metadata, None)
            )
        else:
            raise ValueError(f"Unsupported Mesh Editor output kind: {self.kind}")
        self.progress_changed.emit(self.request_id, 100, "Texture output is ready.")
        return result

    def _layer_visibility(
        self,
        requests: list,
        additions: list,
        written: list | None = None,
        *,
        body_identities: frozenset = frozenset(),
    ):
        """Append the experimental prefab and shrink-rule patches for the edited outfit PAC(s)."""
        from cdmw.core.archive_extraction import read_archive_entry_data
        from cdmw.services.local_mesh_source import is_local_mesh_entry
        from cdmw.services.mesh_archive_results import BODY_RESULT_NOTE
        from cdmw.services.mesh_layer_visibility import mounted_entries, prepare_layer_visibility, wanted_for_layers
        from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

        normalize = lambda path: str(path).replace("\\", "/").casefold()
        if written is None:
            root_entry = self.entry
            pacs: tuple[str, ...] = (self.entry.path,)
        else:
            archive_pac_entries = [
                entry for entry, _component in written
                if str(entry.path).casefold().endswith(".pac")
                and not is_reference_body_entry(entry)
                and not is_local_mesh_entry(entry)
            ]
            garment_entries = [
                entry for entry in archive_pac_entries
                if getattr(entry, "identity", None) not in body_identities
            ] or archive_pac_entries
            request_paths = {normalize(request.entry.path) for request in requests}
            seen_pacs = {normalize(entry.path) for entry in garment_entries}
            for inherited in (self.inherited_archive_outputs or ()):
                norm = normalize(inherited.path)
                if (norm in request_paths and norm not in seen_pacs and norm.endswith(".pac")
                        and getattr(inherited, "prepared_note", "") != BODY_RESULT_NOTE
                        and not is_reference_body_entry(inherited) and not is_local_mesh_entry(inherited)
                        and getattr(inherited, "identity", None) not in body_identities):
                    garment_entries.append(inherited)
                    seen_pacs.add(norm)
            root_entry = garment_entries[0] if garment_entries else self.entry
            pacs = tuple(dict.fromkeys(entry.path for entry in garment_entries)) or (self.entry.path,)
        if is_local_mesh_entry(root_entry):
            raise ValueError("Layers underneath require a game archive mesh, not a standalone local file.")
        self.progress_changed.emit(self.request_id, 60, "Reading the game's prefabs and shrink rules...")
        entries = mounted_entries(archive_entry_game_root(root_entry), wanted_for_layers, stop_event=self.stop_event)
        status = ["Reading the game's prefabs and shrink rules..."]

        def log(message):
            status[0] = message
            self.progress_changed.emit(self.request_id, 70, message)

        layers = prepare_layer_visibility(
            pacs[0] if len(pacs) == 1 else pacs, self.keep_layers, entries,
            lambda item: read_archive_entry_data(item, self.stop_event)[0],
            stop_event=self.stop_event,
            on_log=log,
            # The scan's own message, moving from 70 to 80 %: it no longer sits still.
            on_progress=lambda done, total: self.progress_changed.emit(self.request_id, 70 + 10 * done // max(1, total), status[0]),
        )
        # Writing the mod reports nothing of its own; say so instead of leaving the scan's message up.
        self.progress_changed.emit(self.request_id, 80, "Writing the mod folder...")
        taken = {normalize(request.entry.path) for request in requests} | {normalize(item.path) for item in additions}
        for entry, data in layers.patches:
            if normalize(entry.path) in taken:
                raise ValueError(f"{entry.path} is already part of this mod; Layers underneath cannot change it as well.")
            requests.append(ArchivePatchRequest(entry, data))
        return layers

    def _body_hiding_patches(self, requests: list, additions: list, written: list):
        """Append the outfit prefabs' shrink-tag patches (and a custom rule's descriptor)."""
        from cdmw.core.archive_extraction import read_archive_entry_data
        from cdmw.services.local_mesh_source import is_local_mesh_entry
        from cdmw.services.mesh_body_hiding import prepare_body_hiding
        from cdmw.services.mesh_layer_visibility import mounted_entries, wanted_for_layers
        from cdmw.services.mesh_refit_body_sources import is_reference_body_entry

        if is_local_mesh_entry(self.entry):
            raise ValueError("Body hiding requires a game archive mesh, not a standalone local file.")
        pacs = [entry.path for entry, _component in written
                if str(entry.path).casefold().endswith(".pac") and not is_reference_body_entry(entry)]
        self.progress_changed.emit(self.request_id, 60, "Reading the game's prefabs and shrink rules...")
        entries = mounted_entries(archive_entry_game_root(self.entry), wanted_for_layers, stop_event=self.stop_event)
        hiding = prepare_body_hiding(
            pacs, self.body_hiding, entries, lambda item: read_archive_entry_data(item, self.stop_event)[0],
            stop_event=self.stop_event,
            on_progress=lambda done, total: self.progress_changed.emit(
                self.request_id, 60 + 20 * done // max(1, total), "Finding the prefabs that use the outfit..."),
        )
        normalize = lambda path: str(path).replace("\\", "/").casefold()
        taken = {normalize(request.entry.path) for request in requests} | {normalize(item.path) for item in additions}
        for entry, data in hiding.patches:
            if normalize(entry.path) in taken:
                raise ValueError(f"{entry.path} is already part of this mod; Body hiding cannot change it as well.")
            requests.append(ArchivePatchRequest(entry, data))
        self.progress_changed.emit(self.request_id, 80, "Writing the mod folder...")
        return hiding

    def _fit_body_flags(self, snapshot: MeshExportSnapshot, components: tuple) -> tuple[bool, ...]:
        """Mark the components that are the body a Fit follows.

        That body is a reference: shipping it would override every other mod
        that changes it, so it stays out unless Include the body was chosen.
        """
        from cdmw.services.mesh_archive_refit import archive_refit_body_assets
        from cdmw.services.mesh_archive_results import BODY_RESULT_NOTE

        from cdmw.services.mesh_refit_body_sources import is_reference_body_entry
        if self.include_refit_body:
            return tuple(is_reference_body_entry(entry) for entry, _component in components)
        context = getattr(snapshot, "archive_refit_context", None)
        if context is None:
            return (is_reference_body_entry(self.entry) or getattr(self.entry, "prepared_note", "") == BODY_RESULT_NOTE,)
        body = {asset.entry.identity for asset in archive_refit_body_assets(
            context, self.service.cached_morph_state(self.session_id))}
        return tuple(entry.identity in body or is_reference_body_entry(entry) for entry, _component in components)

    def _record_output_paths(self, requests, additions):
        from cdmw.services.mesh_saved_work_service import target_paths_from_record

        paths = [str(request.entry.path) for request in requests]
        paths.extend(str(item.path) for item in additions)
        self._built_target_paths = target_paths_from_record({"target_paths": paths})

    def _register_saved_work(self, snapshot: MeshExportSnapshot | _TextureBuildRevision, result: MeshDirectOutputResult) -> MeshDirectOutputResult:
        """Keep the built mod and its editing state for Continue Earlier Work.

        The mod is already published, so a failure here is reported beside it
        and is never turned into a failed or cancelled build.
        """

        if self.saved_work_root is None or result.output_path is None:
            return result
        from cdmw.services.mesh_saved_work_service import register_built_mod

        try:
            # Hold the session's export lock while the draft is copied, so a
            # pending autosave cannot replace its generations mid-copy.
            with self.service._session(self.session_id).export_lock:
                draft = self.service.save_mesh_draft_for_revision(
                    self.session_id, expected_mesh_revision=snapshot.mesh_revision,
                )
                # P14: the built state is clean, with a draft or without (8.8 R12), and
                # only while the session still holds it (section 8.9).
                self.service.mark_history_clean(
                    self.session_id,
                    expected_revision=int(snapshot.mesh_revision),
                    expected_layer_revision=snapshot.geometry_layer_revision,
                )
                record = register_built_mod(
                    self.saved_work_root,
                    mod_root=result.output_path,
                    entry=self.entry,
                    source_sha256=snapshot.mesh_asset_source_hash,
                    draft_manifest_path=draft,
                    zip_path=result.zip_path,
                    manager_profile=result.manager_profile,
                    kind=self.kind,
                    target_paths=getattr(self, "_built_target_paths", ()),
                )
        except Exception as exc:
            return replace(result, saved_work_error=f"{type(exc).__name__}: {exc}")
        return replace(result, saved_work_record=record)

    def _metadata(self, snapshot: MeshExportSnapshot, report: object) -> bytes:
        payload = {
            "format": "cdmw_mesh_editor_output_v1",
            "source_path": str(getattr(self.entry, "path", "") or ""),
            "source_sha256": snapshot.mesh_asset_source_hash,
            "target_paths": list(getattr(self, "_built_target_paths", ())),
            "mesh_revision": snapshot.mesh_revision,
            "native_edit_revision": snapshot.native_edit_revision,
            "manager_profile": self.manager_profile if self.kind in {"loose_mod", "overlay_package"} else "",
            "materials": "inherited_unchanged",
            "textures": "inherited_unchanged",
            "contents": ["rebuilt_mesh", "validation_metadata"],
            "rebuild_report": compact_rebuild_report_dict(report),
        }
        state = getattr(snapshot, "replacement_state", None)
        if state is not None:
            payload.update(format="cdmw_mesh_editor_output_v2", replacement_revision=state.revision,
                           materials=[{"part_id": part.part_id, "choice": part.material_choice, "included": part.included} for part in state.parts],
                           textures="prepared_bundle", contents=["rebuilt_mesh", "prepared_companions", "validation_metadata"])
        return (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")

    def _package_info(self, root: Path) -> ModPackageInfo:
        if self.package_info is not None:
            return self.package_info
        source_path = str(getattr(self.entry, "path", "") or "").replace("\\", "/").strip("/")
        return ModPackageInfo(
            title=root.name,
            version="1.0",
            description=f"Mesh Editor replacement for {source_path}.",
        )

    def _publish_mod_output(self, staging: Path, root: Path) -> Path | None:
        from cdmw.services.mesh_mod_publish import publish_mesh_mod_output

        return publish_mesh_mod_output(staging, root, manager_profile=self.manager_profile,
                                       create_zip=bool(self.create_zip), stop_event=self.stop_event)

    def _write_loose_mod(
        self,
        requests: tuple[ArchivePatchRequest, ...],
        metadata: bytes,
        report: object,
        *,
        additions: tuple[ArchiveAddRequest, ...] = (),
    ) -> MeshDirectOutputResult:
        if self.output_path is None:
            raise ValueError("Loose Mesh Editor output needs a package folder")
        if self.manager_profile == "field_json":
            raise ValueError("Field-JSON only describes DDS assets and cannot safely package a mesh payload")
        root = self.output_path.resolve()
        if root.exists():
            raise FileExistsError(f"Mesh mod output already exists: {root}")
        from cdmw.services.local_mesh_source import is_local_mesh_entry

        entry_is_local = is_local_mesh_entry(self.entry)
        assets = []
        files = []
        relative_paths = []
        for request in requests:
            relative = Path(str(request.entry.path or "").replace("\\", "/"))
            if relative.is_absolute() or relative.drive or ".." in relative.parts or not relative.name:
                raise ValueError("Archive mesh path escapes the loose package")
            if relative in relative_paths:
                raise ValueError("Archive Refit output has duplicate asset paths")
            relative_paths.append(relative)
            package_group = "local" if is_local_mesh_entry(request.entry) else archive_entry_package_group(request.entry)
            mesh_format = relative.suffix.lstrip(".").lower()
            assets.append(MeshLooseModAsset(entry_path=relative.as_posix(), package_group=package_group,
                                           format=mesh_format, note="Validated Mesh Editor replacement"))
            files.append(MeshLooseModFile(path=relative.as_posix(), package_group=package_group,
                                         format=mesh_format, note="Validated Mesh Editor replacement"))
        root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{root.name}.staging-", dir=root.parent))
        try:
            for request, relative in zip(requests, relative_paths, strict=True):
                _raise_export_cancelled(self.stop_event)
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, request.payload_data)
            for addition in additions:
                relative = Path(addition.path.replace("\\", "/"))
                if relative.is_absolute() or relative.drive or ".." in relative.parts or not relative.name or relative in relative_paths:
                    raise ValueError("Replacement companion has an invalid or duplicate package path")
                relative_paths.append(relative)
                package_group = "local" if entry_is_local else archive_entry_package_group(addition)
                mesh_format = relative.suffix.lstrip(".").lower()
                assets.append(MeshLooseModAsset(entry_path=relative.as_posix(), package_group=package_group,
                                               format=mesh_format, note="Replacement companion"))
                files.append(MeshLooseModFile(path=relative.as_posix(), package_group=package_group,
                                             format=mesh_format, note="Replacement companion", is_new=True))
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, addition.payload_data)
            atomic_write_bytes(staging / "mesh-editor-session.json", metadata)
            options = mod_package_export_options_for_manager(self.manager_profile)
            from cdmw.core.mod_compatibility import capture_patch_compatibility
            game_root = None if entry_is_local else archive_entry_game_root(self.entry)
            compatibility = capture_patch_compatibility(requests, additions,
                game_root=game_root, stop_event=self.stop_event,
                read_entry=_game_original_reader(self.stop_event))
            write_mesh_loose_mod_package_metadata(
                staging,
                self._package_info(root),
                assets=tuple(assets),
                files=tuple(files),
                include_paired_lod=False,
                export_options=options,
                create_no_encrypt_file=bool(options.create_no_encrypt_file),
                compatibility=compatibility,
                stop_event=self.stop_event,
            )
            zip_path = self._publish_mod_output(staging, root)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return MeshDirectOutputResult(
            kind=self.kind,
            output_path=root,
            manager_profile=self.manager_profile,
            rebuild_report=report,
            zip_path=zip_path,
        )

    def _write_overlay_package(
        self,
        requests: tuple[ArchivePatchRequest, ...],
        metadata: bytes,
        report: object,
        *,
        additions: tuple[ArchiveAddRequest, ...] = (),
    ) -> MeshDirectOutputResult:
        from cdmw.services.local_mesh_source import is_local_mesh_entry

        if self.output_path is None:
            raise ValueError("DMM Mesh Editor output needs a package folder")
        root = self.output_path.resolve()
        if root.exists():
            raise FileExistsError(f"Mesh mod output already exists: {root}")
        game_root = None if is_local_mesh_entry(self.entry) else archive_entry_game_root(self.entry)
        root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{root.name}.staging-", dir=root.parent))
        try:
            from cdmw.core.mod_compatibility import capture_patch_compatibility
            metadata_files = (("mesh-editor-session.json", metadata),)
            exported = export_archive_overlay_package(
                requests,
                additions=additions,
                package_root=staging,
                game_root=game_root,
                metadata_files=metadata_files,
                stop_event=self.stop_event,
                compatibility=capture_patch_compatibility(
                    requests, additions, game_root=game_root, metadata_files=metadata_files,
                    read_entry=_game_original_reader(self.stop_event), stop_event=self.stop_event,
                ),
            )
            group = str(exported.group or "").strip()
            archive_files = (f"{group}/0.pamt", f"{group}/0.paz")
            for relative in archive_files:
                if not (staging / relative).is_file():
                    raise RuntimeError(f"DMM archive-group package is missing {relative}")
            payload_paths = [*archive_files]
            # DMM assigns the mounted group and rebuilds its own mount list.
            # The shared writer's copy belongs only to this staging directory.
            (staging / "meta" / "0.papgt").unlink(missing_ok=True)
            dmm_options = replace(
                mod_package_export_options_for_manager("dmm"),
                structure="game_relative",
                create_manifest_json=True,
            )
            write_mod_package_manifest(
                staging,
                self._package_info(root),
                kind="archive_override_mod",
                all_payload_paths=tuple(payload_paths),
                export_options=dmm_options,
                create_no_encrypt_file=False,
                extra_fields={
                    "structure": "archive_group",
                    "archive_group": group,
                    "file_count": int(exported.file_count),
                    "overrides": list(exported.paths),
                },
                stop_event=self.stop_event,
            )
            for relative in archive_files:
                if not (staging / relative).is_file():
                    raise RuntimeError(f"DMM package metadata changed archive-group payload {relative}")
            zip_path = self._publish_mod_output(staging, root)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return MeshDirectOutputResult(
            kind=self.kind,
            output_path=root,
            manager_profile="dmm",
            rebuild_report=report,
            zip_path=zip_path,
        )


class MeshReportWriteWorker(QObject):
    """Stage and atomically publish a small Mesh Editor JSON report."""

    completed = Signal(int, object)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        path: Path | str,
        payload: object,
        *,
        serializer: Callable[[object], object] | None = None,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.path = Path(path)
        self.payload = payload
        self.serializer = serializer
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        staged_path: Path | None = None
        try:
            if self.stop_event.is_set():
                return
            payload = self.serializer(self.payload) if self.serializer is not None else self.payload
            text = payload if isinstance(payload, str) else json.dumps(payload, indent=2) + "\n"
            if self.stop_event.is_set():
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, staged_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
            )
            staged_path = Path(staged_name)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if self.stop_event.is_set():
                return
            atomic_publish_files({staged_path: self.path})
            staged_path = None
            if not self.stop_event.is_set():
                self.completed.emit(self.request_id, self.path)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
            self.finished.emit()


__all__ = [
    "MeshArchiveMaterialContextResult",
    "MeshArchiveMaterialContextWorker",
    "MeshArchiveSessionLoadResult",
    "MeshArchiveSessionLoadWorker",
    "MeshFileSessionLoadWorker",
    "MeshEditablePackageExportWorker",
    "MeshEditablePackageImportWorker",
    "MeshDotNetExperimentPackageWorker",
    "MeshDotNetMaterialUpdateWorker",
    "MeshDotNetSceneFrameWorker",
    "MeshDirectOutputResult",
    "MeshDirectOutputWorker",
    "MeshEditCommandWorker",
    "MeshExportValidationWorker",
    "MeshReportWriteWorker",
    "MeshRebuildReportWorker",
    "MeshTextureSourceResolveWorker",
]
