"""Independent Mesh Editor load, validation, and .NET package workers."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal, Slot

from cdmw.models import ArchiveEntry, ArchiveEntryIdentity, PbdProfileContext
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.core.skeleton_resolver import resolve_skeleton_for_model
from cdmw.modding.skeleton_parser import parse_pab
from cdmw.services.mesh_service import MeshService

_REAL_MESH_SERVICE = MeshService
from cdmw.services.mesh_rust_preview_cache import native_material_package_for_rust_preview
from cdmw.services.modify_original_workspace_service import (
    ModifyOriginalDraft,
    discover_modify_original_drafts,
)
from cdmw.services.mesh_saved_work_service import (
    MeshDraftRequest,
    draft_lineage,
    plan_session_draft,
    read_draft_manifest,
)
from cdmw.services.archive_read_service import read_archive_entry_data
from cdmw.services.archive_preview_service import build_archive_preview_result
from cdmw.services.mesh_dotnet_material_state import (
    copy_dotnet_preview_material_bindings,
    count_dotnet_own_material_bindings,
)
from cdmw.services.mesh_dotnet_material_bindings import (
    apply_dotnet_native_material_batch_bindings,
)
from cdmw.services.mesh_dotnet_reference_composite import (
    apply_dotnet_native_reference_materials,
    append_dotnet_native_reference_composite,
)
from cdmw.services.mesh_texture_sources import resolve_mesh_texture_source
from cdmw.services.mesh_physics_profiles import resolve_mesh_physics_profiles
from cdmw.services.preview_rendering_service import (
    acquire_dotnet_preview_package_cache_lease_for_path,
)
from cdmw.modding.mesh_deformer import clone_mesh_for_editing
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.modding.static_mesh_scene_frame import selection_pivot_source_from_mesh
from cdmw.modding.static_mesh_scene_frame import build_authoritative_static_scene_frame
from cdmw.modding.static_mesh_types import StaticReplacementTransform


_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MeshArchiveSessionLoadResult:
    service: MeshService
    view: object
    mesh: ParsedMesh
    source_sha256: str
    matching_drafts: tuple[ModifyOriginalDraft, ...] = ()
    resumed_manifest_path: Path | None = None
    # The saved draft this session writes to, and what a next pass inherits.
    draft_manifest_path: Path | None = None
    draft_lineage: Mapping[str, object] | None = None
    source_skeleton: object | None = None
    skeleton_source_path: str = ""
    skeleton_resolution_reason: str = ""
    appearance_warning: str = ""
    physics_profile_context: PbdProfileContext | None = None


@dataclass(frozen=True, slots=True)
class MeshArchiveMaterialContextResult:
    """Resolved model plus the exact preview package that owns its DDS paths."""

    preview_model: object
    material_package_path: str = ""
    material_package_lease: object | None = None
    source_identity: ArchiveEntryIdentity | None = None

    def release(self) -> None:
        release = getattr(self.material_package_lease, "release", None)
        if callable(release):
            release()


class MeshArchiveSessionLoadWorker(QObject):
    """Open one exact archive mesh as a resident authoring session off-thread."""

    loaded = Signal(int, object)
    # The game file's saved drafts, found before loading when offer_drafts is set.
    drafts_found = Signal(int, object)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        entry: ArchiveEntry,
        *,
        session_id: str = "",
        mode: str = "edit",
        draft_root: Path | str | None = None,
        resume_manifest_path: Path | str | None = None,
        archive_entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        archive_entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        draft_request: MeshDraftRequest | None = None,
        offer_drafts: bool = False,
        run_roundtrip: bool = True,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.entry = entry
        self.session_id = str(session_id or "")
        self.mode = str(mode or "edit")
        self.draft_root = Path(draft_root).expanduser() if draft_root is not None else None
        self.draft_request = draft_request
        self.offer_drafts = bool(offer_drafts)
        self.run_roundtrip = bool(run_roundtrip)
        if resume_manifest_path is None and draft_request is not None:
            resume_manifest_path = draft_request.resume_manifest_path
        self.resume_manifest_path = (
            Path(resume_manifest_path).expanduser().resolve()
            if resume_manifest_path is not None
            else None
        )
        self.archive_entries_by_normalized_path = archive_entries_by_normalized_path or {}
        self.archive_entries_by_basename = archive_entries_by_basename or {}
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        service = None
        view = None
        transferred = False
        try:
            if self.stop_event.is_set():
                return
            payload, _decompressed, _note = read_archive_entry_data(
                self.entry,
                stop_event=self.stop_event,
            )
            if self.stop_event.is_set():
                return
            # Drafts are keyed by the SHA-256 of the game file's bytes, the same
            # hash the parsed mesh records, so they can be found before parsing.
            drafts = (
                discover_modify_original_drafts(self.draft_root, hashlib.sha256(payload).hexdigest())
                if self.draft_root is not None and payload
                else ()
            )
            if self.offer_drafts and drafts and self.resume_manifest_path is None:
                # Ask which draft to open first, so the choice never costs a second load.
                self.drafts_found.emit(self.request_id, drafts)
                return
            service = MeshService()
            mesh = service.load_mesh_bytes(payload, self.entry.path, run_roundtrip=self.run_roundtrip)
            source_sha256 = str(getattr(mesh, "_cdmw_mesh_asset_source_hash", "") or "")
            resumed_manifest_path: Path | None = None
            draft_manifest_path: Path | None = None
            lineage: Mapping[str, object] | None = None
            if self.resume_manifest_path is not None:
                draft = next(
                    (item for item in drafts if item.manifest_path == self.resume_manifest_path),
                    None,
                )
                if draft is None:
                    raise ValueError("Requested Mesh Editor draft is unavailable or belongs to another source")
                setattr(mesh, "_cdmw_modify_original_workspace_manifest_path", str(draft.manifest_path))
                setattr(mesh, "_cdmw_mesh_layer_project_path", str(draft.mesh_layer_project_path))
                setattr(mesh, "_cdmw_modify_original_workspace_mode", draft.workspace_mode)
                resumed_manifest_path = draft.manifest_path
                draft_manifest_path = draft.manifest_path
                lineage = draft_lineage(read_draft_manifest(draft.manifest_path))
            elif self.draft_root is not None and self.draft_request is not None and len(source_sha256) == 64:
                plan = plan_session_draft(
                    self.draft_root, self.entry, source_sha256=source_sha256, request=self.draft_request,
                )
                setattr(mesh, "_cdmw_modify_original_workspace_manifest_path", str(plan.manifest_path))
                setattr(mesh, "_cdmw_mesh_layer_project_path", str(plan.project_path))
                setattr(mesh, "_cdmw_modify_original_workspace_mode", plan.manifest["workspace_mode"])
                setattr(mesh, "_cdmw_mesh_draft_plan", plan)
                if self.draft_request.seed_project_path is not None:
                    setattr(mesh, "_cdmw_mesh_layer_seed_project_path", str(self.draft_request.seed_project_path))
                draft_manifest_path = plan.manifest_path
                lineage = draft_lineage(plan.manifest)
            if self.stop_event.is_set():
                return
            open_kwargs: dict[str, object] = {
                "session_id": self.session_id or f"mesh-editor-archive:{self.entry.path}",
                "mode": self.mode,
            }
            if isinstance(service, _REAL_MESH_SERVICE):
                open_kwargs["adopt_parsed_mesh"] = True
            view = service.open_edit_session(mesh, **open_kwargs)
            # A draft continued after a game update opens its saved copy over
            # the file's new location; its saved target follows the file.
            if resumed_manifest_path is not None or getattr(mesh, "_cdmw_mesh_layer_seed_project_path", ""):
                from cdmw.services.mesh_draft_relocation import rebase_restored_archive_locations
                rebase_restored_archive_locations(service, view.session_id, self.entry)
            appearance_warning = ""
            source_geometry_notice = (
                "Loaded source geometry. Character appearance and named weight editing "
                "are unavailable because the PAC bone palette could not be resolved."
            )
            if self.entry.extension.lower() == ".pac" and (
                self.archive_entries_by_normalized_path or self.archive_entries_by_basename
            ):
                from cdmw.core.archive_mesh_appearance import (
                    UnresolvedPacBonePaletteError, apply_archive_mesh_appearance,
                )

                try:
                    appearance_mesh, _notes = apply_archive_mesh_appearance(
                        self.entry, mesh, payload,
                        archive_entries_by_normalized_path=self.archive_entries_by_normalized_path,
                        archive_entries_by_basename=self.archive_entries_by_basename,
                        stop_event=self.stop_event,
                    )
                except UnresolvedPacBonePaletteError:
                    # Exact geometry editing preserves source skin bytes and
                    # does not require a guessed character appearance transform.
                    appearance_mesh = mesh
                    appearance_warning = source_geometry_notice
                neutral_appearance = getattr(
                    appearance_mesh, "_cdmw_neutral_appearance", None,
                )
                if neutral_appearance is not None:
                    service._session(view.session_id).neutral_appearance = neutral_appearance
                if self.stop_event.is_set():
                    return
            source_skeleton: object | None = None
            skeleton_source_path = ""
            skeleton_resolution_reason = "No archive dependency index was available to find the matching PAB skeleton."
            if self.archive_entries_by_normalized_path or self.archive_entries_by_basename:
                payload_cache: dict[tuple[str, str, int, int], bytes] = {}

                def read_dependency(candidate: ArchiveEntry) -> bytes:
                    raise_if_cancelled(self.stop_event)
                    key = (
                        str(candidate.path or ""),
                        str(candidate.paz_file or ""),
                        int(candidate.offset),
                        int(candidate.comp_size),
                    )
                    cached = payload_cache.get(key)
                    if cached is None:
                        cached = read_archive_entry_data(
                            candidate,
                            stop_event=self.stop_event,
                        )[0]
                        payload_cache[key] = cached
                    return cached

                try:
                    skeleton_entry, skeleton_report = resolve_skeleton_for_model(
                        self.entry,
                        archive_entries_by_normalized_path=self.archive_entries_by_normalized_path,
                        archive_entries_by_basename=self.archive_entries_by_basename,
                        pac_data=payload,
                        read_entry_data=read_dependency,
                    )
                    skeleton_resolution_reason = str(
                        getattr(skeleton_report, "reason", "") or ""
                    ).strip()
                    if skeleton_entry is None:
                        # Humanoid bosses share bone names with the player rigs.
                        from cdmw.services.mesh_refit_reference_lookup import character_skeleton_entry
                        skeleton_entry = character_skeleton_entry(
                            self.entry, skeleton_report, self.archive_entries_by_normalized_path, read_dependency)
                        if skeleton_entry is not None:
                            skeleton_resolution_reason = "Named by the character's own nude prefab."
                    if not skeleton_resolution_reason:
                        blockers = tuple(
                            getattr(skeleton_report, "blocking_errors", ()) or ()
                        )
                        skeleton_resolution_reason = "; ".join(
                            str(item).strip() for item in blockers if str(item).strip()
                        )
                    if skeleton_entry is not None and not self.stop_event.is_set():
                        skeleton_source_path = str(skeleton_entry.path or "")
                        source_skeleton = parse_pab(
                            read_dependency(skeleton_entry),
                            skeleton_source_path,
                        )
                        if not getattr(source_skeleton, "bones", ()):
                            raise ValueError(f"PAB contains no parsed bones: {skeleton_source_path}")
                        service.attach_skeleton(
                            view.session_id,
                            source_skeleton,
                            source_path=skeleton_source_path,
                            skeleton_descriptor_source=str(
                                getattr(skeleton_report, "skeleton_descriptor_path", "") or ""
                            ),
                            skeleton_variation_source=str(
                                getattr(skeleton_report, "skeleton_variation_path", "") or ""
                            ),
                            animation_constraint_source=str(
                                getattr(skeleton_report, "animation_constraint_path", "") or ""
                            ),
                            socket_source=str(
                                getattr(skeleton_report, "socket_path", "") or ""
                            ),
                        )
                except Exception as exc:
                    if self.stop_event.is_set():
                        return
                    source_skeleton = None
                    skeleton_source_path = ""
                    skeleton_resolution_reason = (
                        f"Matching PAB skeleton could not be attached: {type(exc).__name__}: {exc}"
                    )
            physics_profiles = resolve_mesh_physics_profiles(
                self.entry, self.archive_entries_by_basename, stop_event=self.stop_event,
            )
            if not self.stop_event.is_set():
                if source_skeleton is None and self.entry.extension.lower() == ".pac" and mesh.has_bones:
                    appearance_warning = source_geometry_notice
                if source_skeleton is None and appearance_warning:
                    service.set_skeleton_resolution_reason(view.session_id, skeleton_resolution_reason)
                self.loaded.emit(
                    self.request_id,
                    MeshArchiveSessionLoadResult(
                        service=service,
                        view=view,
                        mesh=mesh,
                        source_sha256=source_sha256,
                        matching_drafts=drafts,
                        resumed_manifest_path=resumed_manifest_path,
                        draft_manifest_path=draft_manifest_path,
                        draft_lineage=lineage,
                        source_skeleton=source_skeleton,
                        skeleton_source_path=skeleton_source_path,
                        skeleton_resolution_reason=skeleton_resolution_reason,
                        appearance_warning=appearance_warning,
                        physics_profile_context=physics_profiles,
                    ),
                )
                transferred = True
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            try:
                if not transferred and service is not None and view is not None:
                    service.close_edit_session(view.session_id, force_without_saving=True)
            finally:
                self.finished.emit()


class MeshArchiveMaterialContextWorker(QObject):
    """Resolve the source archive's read-only material model off-thread."""

    resolved = Signal(int, object)
    context_resolved = Signal(int, object)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        entry: ArchiveEntry,
        *,
        companion_entry: ArchiveEntry | None = None,
        material_package_path: Path | str | None = None,
        entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        sidecar_entries_by_texture_path: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        sidecar_entries_by_texture_basename: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        native_dependencies: object | None = None,
        native_cache_root: Path | str | None = None,
        support_texture_max_dimension: int = 0,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.entry = entry
        self.companion_entry = companion_entry
        self.material_package_path = (
            Path(material_package_path) if material_package_path else None
        )
        # Opt-in: with the open's dependency context the worker builds the entry's own
        # Preview Core package when none was handed in, instead of the Python resolver
        # that feeds every tiled layer to the 256 px bake (2026-11-23).
        self.native_dependencies = native_dependencies
        self.native_cache_root = Path(native_cache_root) if native_cache_root else None
        # The size of support maps the archive resolver prepares; 0 keeps the shared
        # 256 px. The editor's own resolver asks for its synthesis size: its materials
        # are composed from these maps (Archive Refit's use of this worker keeps 256).
        self.support_texture_max_dimension = max(0, int(support_texture_max_dimension or 0))
        self.entries_by_normalized_path = entries_by_normalized_path or {}
        self.entries_by_basename = entries_by_basename or {}
        self.sidecar_entries_by_texture_path = sidecar_entries_by_texture_path or {}
        self.sidecar_entries_by_texture_basename = sidecar_entries_by_texture_basename or {}
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @staticmethod
    def _normalized_archive_path(value: object) -> str:
        return str(value or "").replace("\\", "/").strip().strip("/").casefold()

    def _preview_model_matches_entry(self, preview_model: object) -> bool:
        source_path = str(getattr(preview_model, "path", "") or "").strip()
        return bool(
            source_path
            and self._normalized_archive_path(source_path)
            == self.entry.identity.normalized_path
        )

    @staticmethod
    def _normalized_file_path(value: object) -> str:
        return str(value or "").replace("\\", "/").strip().casefold()

    def _declared_identity_matches_entry(self, declared_identity: object) -> bool:
        if not isinstance(declared_identity, Mapping):
            return False
        identity = self.entry.identity
        declared_path = str(
            declared_identity.get("normalized_path", "")
            or declared_identity.get("path", "")
            or ""
        ).strip()
        declared_pamt = str(
            declared_identity.get("source_pamt", "")
            or declared_identity.get("pamt_path", "")
            or ""
        ).strip()
        if (
            not declared_path
            or self._normalized_archive_path(declared_path)
            != identity.normalized_path
            or not declared_pamt
            or self._normalized_file_path(declared_pamt) != identity.source_pamt
            or "paz_index" not in declared_identity
        ):
            return False
        offset_key = (
            "entry_offset"
            if "entry_offset" in declared_identity
            else "offset"
            if "offset" in declared_identity
            else ""
        )
        if not offset_key:
            return False
        try:
            return bool(
                int(declared_identity["paz_index"]) == identity.paz_index
                and int(declared_identity[offset_key]) == identity.entry_offset
            )
        except (TypeError, ValueError, OverflowError):
            return False

    def _cache_dependency_matches_entry(self, package_path: Path) -> bool:
        cache_entry_path = package_path.parent / "cache_entry.json"
        if not cache_entry_path.is_file():
            return False
        try:
            candidate = json.loads(cache_entry_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        if not isinstance(candidate, Mapping):
            return False
        diagnostics = candidate.get("diagnostics")
        if not isinstance(diagnostics, Mapping):
            return False
        dependencies = diagnostics.get("cache_dependency_entries")
        if not isinstance(dependencies, Sequence) or isinstance(
            dependencies,
            (str, bytes, bytearray),
        ):
            return False
        identity = self.entry.identity
        expected_paz = self._normalized_file_path(self.entry.paz_file)
        for dependency in dependencies:
            if not isinstance(dependency, Mapping):
                continue
            try:
                exact_match = bool(
                    self._normalized_archive_path(dependency.get("path", ""))
                    == identity.normalized_path
                    and self._normalized_file_path(dependency.get("pamt_path", ""))
                    == identity.source_pamt
                    and self._normalized_file_path(dependency.get("paz_file", ""))
                    == expected_paz
                    and int(dependency["paz_index"]) == identity.paz_index
                    and int(dependency["offset"]) == identity.entry_offset
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if exact_match:
                return True
        return False

    def _package_manifest_matches_entry(
        self,
        package_path: Path,
        manifest: Mapping[str, object] | None = None,
    ) -> bool:
        payload = manifest
        if payload is None:
            manifest_path = package_path / "manifest.json"
            if not manifest_path.is_file():
                return False
            try:
                candidate = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            payload = candidate if isinstance(candidate, Mapping) else None
        if payload is None:
            return False
        source_path = str(payload.get("source_path", "") or "").strip()
        if (
            not source_path
            or self._normalized_archive_path(source_path)
            != self.entry.identity.normalized_path
        ):
            return False
        if "source_identity" in payload:
            return self._declared_identity_matches_entry(payload.get("source_identity"))
        return self._cache_dependency_matches_entry(package_path)

    def _native_package_material_model(self) -> object | None:
        self._native_material_graph_ready = False
        package_path = self.material_package_path
        if package_path is None:
            return None
        package_path = native_material_package_for_rust_preview(package_path) or package_path
        self.material_package_path = package_path
        manifest_path = package_path / "manifest.json"
        if not manifest_path.is_file():
            return None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(manifest, Mapping) or not self._package_manifest_matches_entry(
            package_path,
            manifest,
        ):
            return None
        batches = manifest.get("batches") if isinstance(manifest, Mapping) else None
        if not isinstance(batches, Sequence) or isinstance(
            batches,
            (str, bytes, bytearray),
        ) or not batches:
            return None
        if len(batches) > 4096:
            raise ValueError("Archive material manifest contains too many mesh parts.")
        source_count = len(batches)
        for fallback_index, batch in enumerate(batches):
            if not isinstance(batch, Mapping):
                continue
            identity = batch.get("editor_identity")
            identity = identity if isinstance(identity, Mapping) else {}
            try:
                component_index = int(identity.get("source_component_index", 0))
                local_index = int(identity.get(
                    "source_local_submesh_index", identity.get("source_submesh_index", fallback_index),
                ))
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Archive material manifest has an invalid mesh part identity.") from None
            if identity.get("prefab_component", False) or component_index != 0:
                continue
            if not 0 <= local_index < 4096:
                raise ValueError("Archive material manifest has an invalid mesh part identity.")
            # Preview batches omit empty parts. Their source indices still
            # address the original PAC, so the last batch can exceed len(batches).
            source_count = max(source_count, local_index + 1)
        material_sources = [
            SimpleNamespace(source_submesh_index=index)
            for index in range(source_count)
        ]
        preview_model = SimpleNamespace(
            path=str(manifest.get("source_path", "") or ""),
            meshes=material_sources,
            submeshes=material_sources,
        )
        if apply_dotnet_native_material_batch_bindings(preview_model, batches) <= 0:
            return None
        self._native_material_graph_ready = bool(
            int(manifest.get("material_graph_version", 0) or 0) >= 5
            and all(
                isinstance(batch, Mapping)
                and isinstance(batch.get("material_layers"), list)
                and isinstance(batch.get("dds_textures"), Mapping)
                and isinstance(batch["dds_textures"].get("material_inputs"), list)
                for batch in batches
            )
        )
        return (
            preview_model
            if count_dotnet_own_material_bindings(preview_model) > 0
            else None
        )

    def _resolved_context(
        self,
        preview_model: object,
        material_package_path: Path | str | None,
    ) -> MeshArchiveMaterialContextResult:
        package_text = str(material_package_path or "").strip()
        if not self._preview_model_matches_entry(preview_model):
            raise RuntimeError(
                "The resolved Archive Browser material model belongs to a different archive entry."
            )
        if package_text and not self._package_manifest_matches_entry(Path(package_text)):
            raise RuntimeError(
                "The resolved Archive Browser texture package belongs to a different archive entry."
            )
        package_lease = (
            acquire_dotnet_preview_package_cache_lease_for_path(Path(package_text))
            if package_text
            else None
        )
        if package_text and package_lease is None:
            raise RuntimeError(
                "The resolved Archive Browser texture package could not be leased."
            )
        return MeshArchiveMaterialContextResult(
            preview_model=preview_model,
            material_package_path=package_text,
            material_package_lease=package_lease,
            source_identity=self.entry.identity,
        )

    def _publish_resolved_context(
        self,
        preview_model: object,
        material_package_path: Path | str | None,
    ) -> None:
        context = self._resolved_context(preview_model, material_package_path)
        if self.stop_event.is_set():
            context.release()
            return
        self.context_resolved.emit(self.request_id, context)
        # Keep the existing model-only signal as a compatibility surface for
        # non-session consumers and focused worker tests. MeshEditorTab listens
        # to ``context_resolved`` so the package and its lease cannot be lost.
        self.resolved.emit(self.request_id, preview_model)

    def _publish_own_preview_core_package(self) -> bool:
        """Build and publish the entry's Preview Core package; False leaves the old route.

        Runs only when the caller handed in the open's dependency context. A job that
        fails, or a graph the editor cannot draw, falls through to the archive resolver
        as before.
        """
        context = self.native_dependencies
        if context is None or self.native_cache_root is None:
            return False
        entry_matching = getattr(context, "entry_matching", None)
        if not callable(entry_matching) or entry_matching(self.entry) is None:
            return False
        from cdmw.services.mesh_preview_material_source import (
            run_preview_core_job_for_context,
        )
        from cdmw.services.mesh_rust_preview_package import (
            _validated_preview_core_source,
        )

        try:
            result = run_preview_core_job_for_context(self.entry, context, self.native_cache_root, self.stop_event)
        except Exception:
            if not self.stop_event.is_set():
                _LOGGER.warning("mesh_editor_own_preview_core_job_failed path=%s", self.entry.path, exc_info=True)
            return False
        if self.stop_event.is_set() or not bool(getattr(result, "succeeded", False)):
            return False
        package = Path(str(getattr(result, "package_path", "") or ""))
        try:
            manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
            _validated_preview_core_source(package, manifest)
        except (OSError, ValueError) as exc:
            _LOGGER.warning("mesh_editor_own_preview_core_graph_unusable path=%s reason=%s", self.entry.path, exc)
            return False
        previous = self.material_package_path
        self.material_package_path = package
        model = self._native_package_material_model()
        if model is None or not self._native_material_graph_ready:
            self.material_package_path = previous
            return False
        self._publish_resolved_context(model, self.material_package_path)
        return True

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            # Current native packages conserve complete PAC/PAC_XML inputs.
            # Older flattened batches still need the archive resolver first
            # to recover dye/layer parameters omitted by their transport.
            native_fallback = self._native_package_material_model()
            if native_fallback is not None and self._native_material_graph_ready:
                # Current Preview Core batches conserve the full owner-bound
                # material parameters and layer graph. Reuse those exact inputs
                # and their DDS lease, including after a Rust cache hit.
                self._publish_resolved_context(native_fallback, self.material_package_path)
                return
            if native_fallback is None and self._publish_own_preview_core_package():
                return
            if self.stop_event.is_set():
                return
            try:
                result = build_archive_preview_result(
                    self.entry,
                    (),
                    companion_entry=self.companion_entry,
                    texture_entries_by_normalized_path=self.entries_by_normalized_path,
                    texture_entries_by_basename=self.entries_by_basename,
                    sidecar_entries_by_texture_path=self.sidecar_entries_by_texture_path,
                    sidecar_entries_by_texture_basename=self.sidecar_entries_by_texture_basename,
                    include_loose_preview_assets=False,
                    visible_texture_mode="mesh_base_first",
                    support_texture_slots=("normal", "material", "height", "emissive"),
                    quality_tier="full",
                    enable_hkx_visual_preview=False,
                    stop_event=self.stop_event,
                    support_texture_max_dimension=self.support_texture_max_dimension,
                )
            except Exception:
                if self.stop_event.is_set():
                    return
                if native_fallback is not None:
                    self._publish_resolved_context(
                        native_fallback,
                        self.material_package_path,
                    )
                    return
                raise
            if self.stop_event.is_set():
                return
            preview_model = getattr(result, "preview_model", None)
            if preview_model is None or count_dotnet_own_material_bindings(preview_model) <= 0:
                if native_fallback is not None:
                    self._publish_resolved_context(
                        native_fallback,
                        self.material_package_path,
                    )
                    return
                detail = str(
                    getattr(result, "warning_text", "")
                    or getattr(result, "detail_text", "")
                    or "The archive material resolver returned no resolved texture bindings."
                ).strip()
                self.error.emit(self.request_id, detail)
                return
            retained_package = self.material_package_path
            if retained_package is not None and not self._package_manifest_matches_entry(
                retained_package
            ):
                retained_package = None
            self._publish_resolved_context(
                preview_model,
                (
                    getattr(result, "dotnet_preview_package_path", "")
                    or retained_package
                ),
            )
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshFileSessionLoadWorker(QObject):
    loaded = Signal(int, object, object, object)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        path: Path | str,
        *,
        session_id: str = "",
        mode: str = "object",
        run_roundtrip: bool = True,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.path = Path(path)
        self.session_id = str(session_id or "")
        self.mode = str(mode or "object")
        self.run_roundtrip = bool(run_roundtrip)
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        service = None
        view = None
        transferred = False
        try:
            if self.stop_event.is_set():
                return
            service = MeshService()
            mesh = service.load_mesh_file(self.path, run_roundtrip=self.run_roundtrip)
            if self.stop_event.is_set():
                return
            open_kwargs: dict[str, object] = {
                "session_id": self.session_id or f"mesh-editor-file:{self.path.name}",
                "mode": self.mode,
            }
            if isinstance(service, _REAL_MESH_SERVICE):
                open_kwargs["adopt_parsed_mesh"] = True
            view = service.open_edit_session(mesh, **open_kwargs)
            if not self.stop_event.is_set():
                self.loaded.emit(self.request_id, service, view, mesh)
                transferred = True
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            try:
                if not transferred and service is not None and view is not None:
                    service.close_edit_session(view.session_id, force_without_saving=True)
            finally:
                self.finished.emit()


class MeshTextureSourceResolveWorker(QObject):
    resolved = Signal(int, object)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        texture: str,
        *,
        target_entry: object | None = None,
        entries_by_normalized_path: Mapping[str, Sequence[ArchiveEntry]] | None = None,
        entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] | None = None,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.texture = str(texture or "")
        self.target_entry = target_entry
        self.entries_by_normalized_path = entries_by_normalized_path or {}
        self.entries_by_basename = entries_by_basename or {}
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            result = resolve_mesh_texture_source(
                self.texture,
                target_entry=self.target_entry,
                entries_by_normalized_path=self.entries_by_normalized_path,
                entries_by_basename=self.entries_by_basename,
                stop_event=self.stop_event,
            )
            if self.stop_event.is_set():
                return
            if result.ok:
                self.resolved.emit(self.request_id, result)
            else:
                self.error.emit(self.request_id, result.message or "Mesh Editor texture source could not be resolved.")
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshExportValidationWorker(QObject):
    completed = Signal(int, object, float)
    error = Signal(int, str)
    finished = Signal()

    def __init__(self, request_id: int, service: MeshService, session_id: str) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            started = time.perf_counter()
            report = self.service.validate_export(self.session_id)
            elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
            if not self.stop_event.is_set():
                self.completed.emit(self.request_id, report, elapsed_ms)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshDotNetExperimentPackageWorker(QObject):
    completed = Signal(int, object, float)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        *,
        output_root: Path | str | None = None,
        reference_mesh: ParsedMesh | None = None,
        reference_material_source: object | None = None,
        editable_material_source: object | None = None,
        reference_native_package: Path | str | None = None,
        mirror_reference_materials_to_editable: bool = False,
        comparison_mode: str = "side_by_side",
        interaction_mode: str = "placement",
        scene_transform: StaticReplacementTransform | None = None,
        scene_generation: int = 1,
        include_material_resources: bool = True,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.output_root = Path(output_root) if output_root is not None else None
        self.reference_mesh = reference_mesh
        self.reference_material_source = reference_material_source
        self.editable_material_source = editable_material_source
        self.reference_native_package = Path(reference_native_package) if reference_native_package else None
        self.mirror_reference_materials_to_editable = bool(
            mirror_reference_materials_to_editable
        )
        self.comparison_mode = str(comparison_mode or "side_by_side")
        self.interaction_mode = str(interaction_mode or "placement")
        self.scene_transform = scene_transform
        self.scene_generation = max(1, int(scene_generation))
        self.include_material_resources = bool(include_material_resources)
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            from cdmw.services.mesh_rust_preview_package import build_rust_preview_package
            if self.stop_event.is_set():
                return
            started = time.perf_counter()
            mesh = self.service.working_mesh(self.session_id, clone=True)
            if self.editable_material_source is not None:
                copy_dotnet_preview_material_bindings(mesh, self.editable_material_source)
            view = self.service.session_view(self.session_id)
            selection_pivot = selection_pivot_source_from_mesh(mesh, view.selection)
            reference_mesh = clone_mesh_for_editing(self.reference_mesh) if self.reference_mesh is not None else None
            if reference_mesh is not None and self.reference_material_source is not None:
                copy_dotnet_preview_material_bindings(
                    reference_mesh,
                    self.reference_material_source,
                )
            if reference_mesh is not None and self.reference_native_package is not None:
                apply_dotnet_native_reference_materials(
                    reference_mesh,
                    self.reference_native_package,
                    cancelled=self.stop_event.is_set,
                )
                append_dotnet_native_reference_composite(
                    reference_mesh,
                    self.reference_native_package,
                    cancelled=self.stop_event.is_set,
                )
            if reference_mesh is not None and self.mirror_reference_materials_to_editable:
                copy_dotnet_preview_material_bindings(mesh, reference_mesh)
            if self.stop_event.is_set():
                return
            package = build_rust_preview_package(
                mesh,
                output_root=self.output_root,
                reference_mesh=reference_mesh,
                comparison_mode=self.comparison_mode,
                interaction_profile="static_replacement",
                interaction_mode=self.interaction_mode,
                scene_transform=self.scene_transform,
                scene_generation=self.scene_generation,
                scene_session_id=self.session_id,
                selection_pivot_source=selection_pivot,
                include_material_resources=self.include_material_resources,
                cancelled=self.stop_event.is_set,
            )
            elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
            if self.stop_event.is_set():
                shutil.rmtree(package.package_dir, ignore_errors=True)
                return
            self.completed.emit(self.request_id, package, elapsed_ms)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()


class MeshDotNetSceneFrameWorker(QObject):
    """Calculate one correlated resident frame without touching the Qt thread."""

    completed = Signal(int, object, float)
    error = Signal(int, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        service: MeshService,
        session_id: str,
        reference_mesh: ParsedMesh,
        transform: StaticReplacementTransform,
        *,
        source_identity: str,
        scene_generation: int,
        comparison_mode: str,
        interaction_mode: str,
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.service = service
        self.session_id = str(session_id or "")
        self.reference_mesh = reference_mesh
        self.transform = transform
        self.source_identity = str(source_identity or "")
        self.scene_generation = max(1, int(scene_generation))
        self.comparison_mode = str(comparison_mode or "replacement_only")
        self.interaction_mode = str(interaction_mode or "placement")
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        try:
            if self.stop_event.is_set():
                return
            started = time.perf_counter()
            mesh = self.service.working_mesh(self.session_id, clone=True)
            view = self.service.session_view(self.session_id)
            reference = clone_mesh_for_editing(self.reference_mesh)
            if self.stop_event.is_set():
                return
            frame = build_authoritative_static_scene_frame(
                reference,
                mesh,
                self.transform,
                source_identity=self.source_identity,
                scene_generation=self.scene_generation,
                comparison_mode=self.comparison_mode,
                interaction_mode=self.interaction_mode,
                selection_pivot_source=selection_pivot_source_from_mesh(mesh, view.selection),
                cancelled=self.stop_event.is_set,
            )
            elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
            if not self.stop_event.is_set():
                self.completed.emit(self.request_id, frame, elapsed_ms)
        except Exception as exc:
            if not self.stop_event.is_set():
                self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.finished.emit()




__all__ = [
    "MeshArchiveMaterialContextResult",
    "MeshArchiveMaterialContextWorker",
    "MeshDotNetExperimentPackageWorker",
    "MeshExportValidationWorker",
    "MeshFileSessionLoadWorker",
    "MeshTextureSourceResolveWorker",
]
