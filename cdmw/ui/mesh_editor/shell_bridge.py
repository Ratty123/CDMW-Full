"""Mesh Editor bridge methods owned by the shell MainWindow."""

from __future__ import annotations

import copy
import hashlib
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Optional, Sequence

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from cdmw.domain.archives.filters import archive_entry_identity_key
from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
from cdmw.domain.mesh.session import MeshImportSetupSelection
from cdmw.models import ArchiveEntry
from cdmw.services.json_file_facts import json_file_fact, register_json_file_fact
from cdmw.services.mesh_workflow_service import SceneImportResult
from cdmw.services.mesh_rust_preview_cache import native_material_package_for_rust_preview
from cdmw.services.preview_rendering_service import (
    acquire_dotnet_preview_package_cache_lease_for_path,
)
from cdmw.ui.archive_browser.workflow_dependencies import (
    ArchiveWorkflowDependenciesUnavailable,
    archive_workflow_dependency_context,
)
from cdmw.ui.mesh_editor.replace_from_archive_flow import ReplaceFromArchiveFlowController
from cdmw.ui.mesh_editor.session import MeshEditorSessionRequest

#: Browse's first results for a model: shown at once, without the full material graph.
_INTERIM_PREVIEW_TIERS = frozenset({"quick", "fast"})
#: How long an open waits for Browse's full preview, and how often it looks.
_FULL_PREVIEW_WAIT_S = 60.0
_FULL_PREVIEW_POLL_MS = 250
WAITING_FOR_FULL_PREVIEW_TEXT = "Waiting for Browse's full preview before Mesh Editor opens..."


def _manifest_match_facts(payload: object) -> tuple[object, bool, object] | None:
    """What the archive-entry match reads from a preview manifest, and nothing more.

    A manifest can be megabytes; only these fields are kept between calls.
    """

    if not isinstance(payload, Mapping):
        return None
    return (
        payload.get("source_path", ""),
        "source_identity" in payload,
        copy.deepcopy(payload.get("source_identity")),
    )


register_json_file_fact("manifest.json", _manifest_match_facts, encoding="utf-8-sig")


def _manifest_set_reuse_facts(payload: object) -> bool:
    """Whether a Preview Core manifest carries conserved schema-8+ set batches."""

    if not isinstance(payload, Mapping):
        return False
    try:
        schema_version = int(payload.get("schema_version") or 0)
    except (TypeError, ValueError, OverflowError):
        return False
    conservation = payload.get("material_conservation")
    batches = payload.get("batches")
    return bool(
        schema_version >= 8
        and isinstance(conservation, Mapping)
        and conservation.get("conserved") is True
        and isinstance(batches, Sequence)
        and not isinstance(batches, (str, bytes, bytearray))
        and len(batches) > 0
    )


register_json_file_fact("manifest.json", _manifest_set_reuse_facts, encoding="utf-8-sig")


def _interim_preview(result: object) -> bool:
    return str(getattr(result, "quality_tier", "") or "").strip().lower() in _INTERIM_PREVIEW_TIERS


def _package_source_bytes_match(package: Path, entry, load_path_mapping) -> bool:
    """Whether Browse's package was built from ``entry``'s bytes, as far as it records them.

    DMM can serve another file for the same archive entry, and turning its overlay
    on or off changes which one an entry holds. A package that records other
    bytes is refused; one that records none is refused only for a file DMM serves.
    """
    from cdmw.services.dmm_runtime_mount import is_dmm_note

    expected = str(getattr(entry, "prepared_sha256", "") or "").strip().lower()
    metadata = load_path_mapping(Path(package).parent / "cache_entry.json")
    recorded = metadata.get("entry_prepared_sha256") if isinstance(metadata, Mapping) else None
    source = str(metadata.get("source_package", "") or "") if isinstance(metadata, Mapping) else ""
    if recorded is None and source:
        # A Rust preview package records the Preview Core package it was built from.
        source_metadata = load_path_mapping(Path(source).parent / "cache_entry.json")
        if isinstance(source_metadata, Mapping):
            recorded = source_metadata.get("entry_prepared_sha256")
    if isinstance(recorded, str) and recorded.strip():
        return not expected or recorded.strip().lower() == expected
    return not is_dmm_note(getattr(entry, "prepared_note", ""))


def _exact_archive_identity_matches(declared_identity: object, entry, normalized_path, normalized_file_path) -> bool:
    identity = entry.identity
    expected_paz = normalized_file_path(entry.paz_file)
    if isinstance(declared_identity, Mapping):
        declared_path = normalized_path(
            declared_identity.get("normalized_path", "")
            or declared_identity.get("path", "")
        )
        declared_pamt = normalized_file_path(
            declared_identity.get("source_pamt", "")
            or declared_identity.get("pamt_path", "")
        )
        declared_paz = normalized_file_path(
            declared_identity.get("paz_file", "")
            or declared_identity.get("source_paz", "")
        )
        try:
            declared_paz_index = int(declared_identity["paz_index"])
            declared_offset = int(
                declared_identity.get(
                    "entry_offset",
                    declared_identity.get("offset"),
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        return bool(
            declared_path == identity.normalized_path
            and declared_pamt == identity.source_pamt
            and declared_paz == expected_paz
            and declared_paz_index == identity.paz_index
            and declared_offset == identity.entry_offset
        )

    raw = str(declared_identity or "").strip()
    if not raw:
        return False
    parts = raw.split("::")
    # Reference-preview packages retain this explicit archive identity.
    if len(parts) == 5:
        pamt, paz, offset, comp_size, source_path = parts
        try:
            return bool(
                normalized_file_path(pamt) == identity.source_pamt
                and normalized_file_path(paz) == expected_paz
                and int(offset) == identity.entry_offset
                and int(comp_size) == int(entry.comp_size)
                and normalized_path(source_path) == identity.normalized_path
            )
        except (TypeError, ValueError, OverflowError):
            return False
    # Archive Browser's durable Python-preview cache key begins with
    # the complete selected-entry identity before renderer settings.
    if len(parts) >= 12 and parts[6].startswith("quality:"):
        try:
            return bool(
                normalized_path(parts[0]) == identity.normalized_path
                and normalized_file_path(parts[1]) == identity.source_pamt
                and normalized_file_path(parts[3]) == expected_paz
                and int(parts[7]) == identity.entry_offset
                and int(parts[8]) == int(entry.comp_size)
                and int(parts[9]) == int(entry.orig_size)
                and int(parts[10]) == int(entry.flags)
                and int(parts[11]) == identity.paz_index
            )
        except (TypeError, ValueError, OverflowError):
            return False
    return False


def _open_target_key(entry: object, item_set_contexts: Sequence[object], *, edit_item_set: bool) -> tuple:
    """Match the editable scope as well as the ordered files shown in the viewport.

    A single PAC with reference pieces and a fully editable set can show the
    same files in the same order. Only the single PAC allows Import Replacement.
    """

    identities = tuple(getattr(getattr(context, "selected_entry", None), "identity", None)
                       for context in item_set_contexts or ())
    if len(identities) <= 1 or None in identities:
        identities = (getattr(entry, "identity", None),)
    return edit_item_set, identities


def _document_target_key(document: object, entry: ArchiveEntry) -> tuple:
    from cdmw.services.mesh_asset_context import is_item_set

    contexts = getattr(document, "item_set_contexts", ())
    edit_set = bool(getattr(document, "edit_item_set", False))
    if not edit_set:
        # A draft can restore the entire set from an open of its first PAC.
        # Read the live edit (or the finished session) without waiting on a session view.
        authoring = getattr(document, "standalone_rust_authoring_session", None)
        controller = getattr(document, "standalone_controller", None)
        try:
            if authoring is not None and not authoring.closed:
                session = authoring.shadow_service._session(authoring.shadow_session_id)
            else:
                session = controller.mesh_service._session(controller.active_session_id)
        except (AttributeError, KeyError):
            session = None
        edit_set = is_item_set(getattr(session, "archive_refit_context", None))
    return _open_target_key(entry, contexts, edit_item_set=edit_set)


class _UiThreadRelay(QObject):
    """Runs callables on the thread this object lives on (the UI thread).

    A plain function connected to a worker's signal runs on the worker's thread;
    emitting ``call`` from there queues the callable for this object's thread.
    """

    call = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.call.connect(self._run)

    @Slot(object)
    def _run(self, callback: object) -> None:
        if callable(callback):
            callback()


def _ui_thread_relay(owner: object) -> _UiThreadRelay:
    relay = getattr(owner, "_mesh_editor_ui_thread_relay", None)
    if not isinstance(relay, _UiThreadRelay):
        relay = _UiThreadRelay(owner if isinstance(owner, QObject) else None)
        setattr(owner, "_mesh_editor_ui_thread_relay", relay)
    return relay


class MeshEditorShellBridgeMixin:
    """Route shell/archive actions into Mesh Editor sessions."""
    def _open_local_mesh_editor_file(self) -> None:
        from cdmw.ui.mesh_editor.local_mesh_open import prompt_open_local_mesh

        prompt_open_local_mesh(self)

    def _handle_mesh_editor_dropped_paths(self, tab: object, paths: object) -> None:
        from cdmw.ui.mesh_editor.local_mesh_drop import handle_mesh_editor_dropped_paths

        raw = tuple(paths) if isinstance(paths, (list, tuple)) else ()
        handle_mesh_editor_dropped_paths(self, tab, raw)

    def _export_current_archive_mesh(self, export_format: str) -> None:
        current_entry = self.archive._current_archive_mesh_entry()
        if current_entry is None:
            self.set_status_message("Select a supported archive mesh to export.", error=True)
            return
        self.archive._start_archive_mesh_export(current_entry, export_format)

    def _open_mesh_editor_for_entry(
        self,
        entry: ArchiveEntry,
        *,
        mode: str = "modify_original",
        source_path: Optional[Path] = None,
        source_entry: Optional[ArchiveEntry] = None,
        source_skeleton: object | None = None,
        supplemental_files: Sequence[Path] = (),
        scene_import_result: Optional[SceneImportResult] = None,
        activate: bool = True,
        ) -> Optional[MeshEditorSessionRequest]:
        if not isinstance(entry, ArchiveEntry) or entry.extension not in ARCHIVE_MESH_EXTENSIONS:
            self.set_status_message("Select a supported archive mesh before opening Mesh Editor.", error=True)
            return None
        self.archive._strip_archive_preview_heavy_payloads_for_mesh_editor(entry)
        request_supplemental_files = tuple(path for path in tuple(supplemental_files or ()) if isinstance(path, Path))
        request = MeshEditorSessionRequest(
            target_entry=entry,
            mode=str(mode or "modify_original").strip() or "modify_original",
            source_path=source_path,
            source_entry=source_entry,
            source_skeleton=source_skeleton,
            supplemental_files=request_supplemental_files,
            scene_import_result=scene_import_result,
        )
        self._reset_mesh_editor_d3d11_view_state_for_session(self._mesh_editor_session_request_key(request))
        if not hasattr(self, "mesh_editor_tab"):
            return request
        self.mesh_editor_tab.open_session(request)
        if activate:
            self._activate_tool_widget(self.mesh_editor_tab)
        return request

    def _mesh_editor_session_request_key(self, request: object) -> str:
        if request is None:
            return ""
        target_entry = getattr(request, "target_entry", None)
        source_entry = getattr(request, "source_entry", None)
        source_path = getattr(request, "source_path", None)
        source_skeleton = getattr(request, "source_skeleton", None)
        try:
            source_path_key = str(Path(source_path).expanduser().resolve()).replace("\\", "/").lower() if source_path else ""
        except (OSError, RuntimeError, TypeError, ValueError):
            source_path_key = str(source_path or "").replace("\\", "/").strip().lower()
        supplemental = []
        for path in tuple(getattr(request, "supplemental_files", ()) or ()):
            try:
                supplemental.append(str(Path(path).expanduser().resolve()).replace("\\", "/").lower())
            except (OSError, RuntimeError, TypeError, ValueError):
                supplemental.append(str(path or "").replace("\\", "/").strip().lower())
        parts = {
            "target": archive_entry_identity_key(target_entry) if isinstance(target_entry, ArchiveEntry) else self._mesh_editor_entry_key(target_entry),
            "target_prepared_sha256": str(getattr(target_entry, "prepared_sha256", "") or ""),
            "target_edited_result": (str(target_entry.prepared_path)
                if isinstance(target_entry, ArchiveEntry) and target_entry.prepared_note == "Mesh Editor edited result" else ""),
            "mode": str(getattr(request, "mode", "") or "").strip().lower(),
            "source_entry": archive_entry_identity_key(source_entry) if isinstance(source_entry, ArchiveEntry) else self._mesh_editor_entry_key(source_entry),
            "source_path": source_path_key,
            "source_skeleton": str(getattr(source_skeleton, "path", "") or "") if source_skeleton is not None else "",
            "has_source_skeleton": source_skeleton is not None,
            "supplemental": tuple(sorted(value for value in supplemental if value)),
            "has_scene_import": bool(getattr(request, "scene_import_result", None) is not None),
        }
        encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8", "replace")
        return hashlib.sha256(encoded).hexdigest()

    def _reset_mesh_editor_d3d11_view_state_for_session(self, session_key: str) -> None:
        normalized = str(session_key or "").strip()
        if not normalized:
            return
        if str(getattr(self, "mesh_editor_d3d11_session_key", "") or "") == normalized:
            return
        self.mesh_editor_d3d11_session_key = normalized
        self.mesh_editor_d3d11_view_state_reset_generation = int(
            getattr(self, "mesh_editor_d3d11_view_state_reset_generation", 0) or 0
        ) + 1

    def _mesh_editor_entry_key(self, entry: object) -> str:
        return str(getattr(entry, "path", "") or getattr(entry, "name", "") or "").replace("\\", "/").strip().lower()

    def _mesh_editor_active_builder(self) -> Optional[QWidget]:
        if not hasattr(self, "mesh_editor_tab"):
            return None
        try:
            return self.mesh_editor_tab.active_builder()
        except RuntimeError:
            return None

    def _mesh_editor_active_builder_entry_key(self) -> str:
        active_builder = self._mesh_editor_active_builder()
        if active_builder is not None:
            for key, dialog in list(self._modeless_alignment_dialogs.items()):
                try:
                    if dialog is active_builder:
                        return str(key or "").split("|", 1)[0]
                except RuntimeError:
                    self._modeless_alignment_dialogs.pop(str(key or ""), None)
        if not hasattr(self, "mesh_editor_tab"):
            return ""
        active_request = getattr(self.mesh_editor_tab, "current_request", None)
        active_entry = getattr(active_request, "target_entry", None)
        return self._mesh_editor_entry_key(active_entry)

    def _mesh_editor_selected_backend_is_rust(self) -> bool:
        """Compatibility query for callers that still name the retired selector."""

        return True

    @staticmethod
    def _mesh_editor_package_matches_archive_entry(
        package_path: Path,
        entry: ArchiveEntry,
    ) -> bool:
        package = Path(package_path)
        expected_path = entry.identity.normalized_path

        def normalized_path(value: object) -> str:
            return str(value or "").replace("\\", "/").strip().strip("/").casefold()

        def load_mapping(name: str) -> Mapping[str, object] | None:
            try:
                payload = json.loads((package / name).read_text(encoding="utf-8-sig"))
            except (OSError, TypeError, ValueError):
                return None
            return payload if isinstance(payload, Mapping) else None

        def load_path_mapping(path: Path) -> Mapping[str, object] | None:
            try:
                payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            except (OSError, TypeError, ValueError):
                return None
            return payload if isinstance(payload, Mapping) else None

        def normalized_file_path(value: object) -> str:
            return str(value or "").replace("\\", "/").strip().casefold()

        def declared_identity_matches(declared_identity: object) -> bool:
            if not isinstance(declared_identity, Mapping):
                return False
            identity = entry.identity
            declared_identity_path = normalized_path(
                declared_identity.get("normalized_path", "")
                or declared_identity.get("path", "")
            )
            declared_pamt = normalized_file_path(
                declared_identity.get("source_pamt", "")
                or declared_identity.get("pamt_path", "")
            )
            if (
                not declared_identity_path
                or declared_identity_path != identity.normalized_path
                or not declared_pamt
                or declared_pamt != identity.source_pamt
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

        def cache_dependency_identity_matches(cache_metadata: object) -> bool:
            if not isinstance(cache_metadata, Mapping):
                return False
            diagnostics = cache_metadata.get("diagnostics")
            if not isinstance(diagnostics, Mapping):
                return False
            dependencies = diagnostics.get("cache_dependency_entries")
            if not isinstance(dependencies, Sequence) or isinstance(
                dependencies,
                (str, bytes, bytearray),
            ):
                return False
            return any(
                _exact_archive_identity_matches(dependency, entry, normalized_path, normalized_file_path)
                for dependency in dependencies
            )

        if not _package_source_bytes_match(package, entry, load_path_mapping):
            return False
        manifest_path = package / "manifest.json"
        if manifest_path.is_file():
            # Parsed once per unchanged manifest: the launch asks this several
            # times, and a set piece's manifest is megabytes (281 ms on the UI
            # thread in the review).
            try:
                facts = json_file_fact(manifest_path, _manifest_match_facts, encoding="utf-8-sig")
            except (OSError, TypeError, ValueError):
                return False
            if facts is None:
                return False
            source_path, has_source_identity, source_identity = facts
            if normalized_path(source_path) != expected_path:
                return False
            if has_source_identity:
                return declared_identity_matches(source_identity)
            return cache_dependency_identity_matches(
                load_path_mapping(package.parent / "cache_entry.json")
            )

        # Resident Vortice packages compiled from the Python preview model do
        # not retain preview-core's manifest.json.  Their public identity is
        # the source mesh named by net_materials.json; the launch manifest
        # binds that material payload and scene state into one package.
        launch = load_mapping("dotnet_launch.json")
        scene = load_mapping("dotnet_scene.json")
        materials = load_mapping("net_materials.json")
        if launch is None or scene is None or materials is None:
            return False
        launch_input = launch.get("input")
        if (
            launch.get("format") != "cdmw_mesh_dotnet_experiment_handoff_v1"
            or not isinstance(launch_input, Mapping)
            or normalized_path(launch_input.get("scene_state", "")) != "dotnet_scene.json"
            or normalized_path(launch_input.get("materials", "")) != "net_materials.json"
            or scene.get("renderer_authority") != "dotnet_vortice_resident_scene"
            or materials.get("renderer_authority") != "dotnet_mesh_editor"
        ):
            return False
        if normalized_path(materials.get("source_mesh", "")) != expected_path:
            return False
        scene_identity = scene.get("source_identity")
        cache_metadata = load_path_mapping(package.parent / "cache_entry.json")
        cache_identity = None
        if cache_metadata is not None:
            cache_identity = cache_metadata.get(
                "source_identity"
            ) or cache_metadata.get("archive_identity")
        if not (
            _exact_archive_identity_matches(scene_identity, entry, normalized_path, normalized_file_path)
            or _exact_archive_identity_matches(cache_identity, entry, normalized_path, normalized_file_path)
        ):
            return False
        launch_signature = str(launch_input.get("material_signature", "") or "").strip()
        material_signature = str(materials.get("material_signature", "") or "").strip()
        return bool(launch_signature) and launch_signature == material_signature

    def _mesh_editor_active_textured_package_for_entry(
        self,
        entry: ArchiveEntry,
    ) -> Path | None:
        # A hidden Archive Browser queues renderer application until it is
        # shown. The prepared, validated package already belongs to its host
        # and can be leased by Mesh Editor without waiting for that viewport.
        pending_result = getattr(self.archive, "_archive_pending_texture_result", None)
        pending_path = str(getattr(pending_result, "dotnet_preview_package_path", "") or "")
        if (
            pending_path
            and bool(getattr(self.archive, "_archive_texture_request_loading", False))
            and int(getattr(self.archive, "_archive_texture_request_id", 0) or 0)
            == int(getattr(self.archive, "archive_preview_request_id", -1) or -1)
        ):
            from cdmw.ui.archive_browser.preview_state import archive_model_package_has_textures

            package = native_material_package_for_rust_preview(Path(pending_path)) or Path(pending_path)
            if (
                not _interim_preview(pending_result)
                and self._mesh_editor_package_matches_archive_entry(package, entry)
                and archive_model_package_has_textures(package)
            ):
                return package
        package_path = getattr(
            self.archive,
            "archive_isolated_renderer_active_package",
            None,
        )
        has_textures = getattr(self.archive, "_archive_active_package_has_textures", None)
        if package_path is None or not callable(has_textures):
            return self._mesh_editor_retained_textured_package_for_entry(entry)
        try:
            package = Path(package_path)
            if not bool(has_textures()):
                return self._mesh_editor_retained_textured_package_for_entry(entry)
            package = native_material_package_for_rust_preview(package) or package
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        return (
            package
            if self._mesh_editor_package_matches_archive_entry(package, entry)
            else None
        )

    def _mesh_editor_retained_textured_package_for_entry(
        self,
        entry: ArchiveEntry,
    ) -> Path | None:
        """The textured package of the preview the Archive Browser still holds for ``entry``.

        Opening Mesh Editor pauses the Archive Browser's renderer, so a second
        open of the same model (Close, then Open Selected Mesh) finds no active
        package. The preview result keeps its resolved material model and its
        package, which stays on disk; reusing them opens the model exactly as
        the first time instead of rebuilding its materials from the package's
        flattened batches, which can pair a part with another part's material.
        """
        current_preview = getattr(self.archive, "current_archive_preview_result", None)
        if getattr(current_preview, "preview_model", None) is None:
            return None
        current_entry_getter = getattr(self.archive, "_current_archive_entry", None)
        current_entry = current_entry_getter() if callable(current_entry_getter) else None
        requested_entry = getattr(self.archive, "archive_preview_request_entry", None)
        if not (
            isinstance(current_entry, ArchiveEntry)
            and archive_entry_identity_key(current_entry) == archive_entry_identity_key(entry)
            and (not isinstance(requested_entry, ArchiveEntry)
                 or archive_entry_identity_key(requested_entry) == archive_entry_identity_key(entry))
        ):
            return None
        package_text = str(getattr(current_preview, "dotnet_preview_package_path", "") or "").strip()
        if not package_text:
            return None
        from cdmw.ui.archive_browser.preview_state import archive_model_package_has_textures

        try:
            package = native_material_package_for_rust_preview(Path(package_text)) or Path(package_text)
            if not package.is_dir() or not archive_model_package_has_textures(package):
                return None
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        return package if self._mesh_editor_package_matches_archive_entry(package, entry) else None

    def _mesh_editor_active_set_package_for_contexts(
        self,
        entry: ArchiveEntry,
        item_set_contexts: Sequence[object],
        *,
        textured_package: Path | None = None,
    ) -> Path | None:
        """Return Browse's conserved Preview Core set package when it covers this set."""
        candidates: list[Path] = []
        if textured_package is not None:
            candidates.append(textured_package)
        for context in item_set_contexts:
            member = getattr(context, "selected_entry", None)
            if not isinstance(member, ArchiveEntry) or member.identity == entry.identity:
                continue
            member_package = self._mesh_editor_active_textured_package_for_entry(member)
            if member_package is not None and member_package not in candidates:
                candidates.append(member_package)
        for candidate in candidates:
            manifest_path = candidate / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                reusable = bool(
                    json_file_fact(manifest_path, _manifest_set_reuse_facts, encoding="utf-8-sig")
                )
            except (OSError, TypeError, ValueError):
                reusable = False
            if reusable:
                return candidate
        return None

    def _record_set_package_lookup(self, entry: ArchiveEntry, textured_package: object, set_package: object) -> None:
        """Say in the runtime record whether a set open found Browse's set package, and if
        not, where the lookup stopped: without it every file builds its own materials."""

        recorder = getattr(self, "_record_runtime_event", None)
        if not callable(recorder):
            return
        archive = self.archive
        active = getattr(archive, "archive_isolated_renderer_active_package", None)
        has_textures = getattr(archive, "_archive_active_package_has_textures", None)
        facts: dict[str, object] = {
            "path": str(getattr(entry, "path", "") or ""),
            "set_package": str(set_package or ""),
            "textured_package": str(textured_package or ""),
            "active_package": str(active or ""),
        }
        try:
            facts["active_has_textures"] = bool(has_textures()) if callable(has_textures) else None
            if active:
                native = native_material_package_for_rust_preview(Path(active)) or Path(active)
                facts["active_native_package"] = str(native)
                facts["active_matches_entry"] = self._mesh_editor_package_matches_archive_entry(native, entry)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            facts["lookup_error"] = f"{type(exc).__name__}: {exc}"
        current = getattr(archive, "_current_archive_entry", lambda: None)()
        requested = getattr(archive, "archive_preview_request_entry", None)
        facts["current_entry"] = str(getattr(current, "path", "") or "")
        facts["requested_entry"] = str(getattr(requested, "path", "") or "")
        recorder("mesh_editor_set_package_lookup", **facts)

    def _defer_rust_mesh_editor_for_archive_textures(
        self,
        entry: ArchiveEntry,
    ) -> bool:
        """Wait for Archive Browser's exact native material package before Rust."""
        identity = archive_entry_identity_key(entry)
        if getattr(self, "_mesh_editor_rust_texture_bypass_identity", None) == identity:
            self._mesh_editor_rust_texture_bypass_identity = None
            return False
        if getattr(self, "_mesh_editor_full_preview_given_up", None) == identity:
            self._mesh_editor_full_preview_given_up = None
        elif self._archive_preview_interim_for(entry) or self._archive_preview_building_for(entry):
            # Browse shows a quick preview and is building the full one, or has not
            # shown this file yet. A texture load now would replace that build and hand
            # the editor a package without the material graph: grey cloth, the occlusion
            # map taken as colour, or every layer baked into one 256 px map. Wait.
            self._wait_for_full_archive_preview(entry, identity)
            return True
        if self._mesh_editor_active_textured_package_for_entry(entry) is not None:
            return False

        pending = getattr(self, "_mesh_editor_pending_rust_texture_launch", None)
        if isinstance(pending, Mapping):
            if (
                pending.get("identity") == identity
                and int(pending.get("request_id", 0) or 0)
                == int(getattr(self.archive, "_archive_texture_request_id", 0) or 0)
                and bool(getattr(self.archive, "_archive_texture_request_loading", False))
            ):
                return True
            self._mesh_editor_pending_rust_texture_launch = None

        current_entry = getattr(self.archive, "_current_archive_entry", lambda: None)()
        if not isinstance(current_entry, ArchiveEntry) or current_entry.identity != identity:
            return False
        request_textures = getattr(self.archive, "_request_archive_preview_textures", None)
        if not callable(request_textures):
            return False
        request_textures(automatic=True)
        request_id = int(getattr(self.archive, "_archive_texture_request_id", 0) or 0)
        if not request_id or not bool(
            getattr(self.archive, "_archive_texture_request_loading", False)
        ):
            return False
        generation = int(
            getattr(self, "_mesh_editor_rust_texture_launch_generation", 0) or 0
        ) + 1
        self._mesh_editor_rust_texture_launch_generation = generation
        self._mesh_editor_pending_rust_texture_launch = {
            "generation": generation,
            "request_id": request_id,
            "identity": identity,
            "entry": copy.deepcopy(entry),
        }
        self._start_preloaded_mesh_editor_session(entry)
        self.set_status_message(
            "Resolving this mesh's textures before Mesh Editor opens..."
        )
        return True

    def _archive_preview_interim_for(self, entry: ArchiveEntry) -> bool:
        """Browse shows ``entry``'s quick or fast preview, not its full one yet."""

        current = getattr(self.archive, "_current_archive_entry", lambda: None)()
        if not isinstance(current, ArchiveEntry) or archive_entry_identity_key(current) != archive_entry_identity_key(entry):
            return False
        return _interim_preview(getattr(self.archive, "current_archive_preview_result", None))

    def _archive_preview_building_for(self, entry: ArchiveEntry) -> bool:
        """Browse is building its first preview of ``entry`` and still shows another file's.

        Selecting a row starts its preview at once but keeps the last result on screen
        until the new one arrives, so an open pressed in between (mesh_open does it the
        moment the row is current) found no package of this file and the editor fell
        back to its own materials: every layer baked into one 256 px map per part
        (Fredric, 2026-11-23, Demenissian Council Robes). A texture request has its own
        hand-off and is left to it.
        """

        archive = self.archive
        key = archive_entry_identity_key(entry)
        current = getattr(archive, "_current_archive_entry", lambda: None)()
        requested = getattr(archive, "archive_preview_request_entry", None)
        if not (
            isinstance(current, ArchiveEntry) and archive_entry_identity_key(current) == key
            and isinstance(requested, ArchiveEntry) and archive_entry_identity_key(requested) == key
        ):
            return False
        if bool(getattr(archive, "_archive_texture_request_loading", False)):
            return False
        building = (
            getattr(archive, "archive_preview_worker", None) is not None
            or getattr(archive, "scheduled_archive_preview_request", None) is not None
            or getattr(archive, "pending_archive_preview_request", None) is not None
        )
        return building and self._mesh_editor_active_textured_package_for_entry(entry) is None

    def _disconnect_full_archive_preview_wait(self) -> None:
        deadline_timer = getattr(self, "_mesh_editor_full_preview_deadline_timer", None)
        self._mesh_editor_full_preview_deadline_timer = None
        if deadline_timer is not None:
            try:
                deadline_timer.stop()
                deadline_timer.deleteLater()
            except RuntimeError:
                pass
        wait = getattr(self, "_mesh_editor_full_preview_wait", None)
        if not isinstance(wait, dict):
            return
        connections = wait.pop("connections", ()) or ()
        wait.pop("worker", None)
        for signal, callback in connections:
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass

    def _connect_full_archive_preview_signals(self, wait: dict[str, object]) -> bool:
        """Subscribe directly to Browse's preview completion signals when available."""
        token = int(wait.get("token", 0) or 0)
        connections: list[tuple[object, object]] = []
        worker = getattr(self.archive, "archive_preview_worker", None)
        # The worker emits on its own thread; the handlers below touch widgets and may
        # open the Mesh Editor, so they run on the UI thread.
        relay = _ui_thread_relay(self)

        def attach(signal: object, *, terminal: bool = False) -> None:
            connect = getattr(signal, "connect", None)
            if not callable(connect):
                return

            def on_signal(*_args: object, wait_token: int = token, is_terminal: bool = terminal) -> None:
                relay.call.emit(
                    lambda: self._handle_full_archive_preview_signal(wait_token, terminal=is_terminal)
                )

            try:
                connect(on_signal)
            except (RuntimeError, TypeError):
                return
            connections.append((signal, on_signal))

        if worker is not None:
            attach(getattr(worker, "completed", None), terminal=False)
            attach(getattr(worker, "error", None), terminal=True)
            attach(getattr(worker, "finished", None), terminal=True)
        for signal_name in ("archive_preview_ready", "preview_ready", "preview_finished"):
            attach(getattr(self.archive, signal_name, None), terminal=False)
        if not connections:
            return False
        wait["worker"] = worker
        wait["connections"] = tuple(connections)
        remaining_ms = max(1, int((float(wait.get("deadline", 0.0)) - time.monotonic()) * 1000.0))
        parent = self if isinstance(self, QObject) else None
        timer = QTimer(parent)
        timer.setSingleShot(True)
        timer.timeout.connect(self._check_full_archive_preview_wait)
        self._mesh_editor_full_preview_deadline_timer = timer
        timer.start(remaining_ms)
        return True

    def _handle_full_archive_preview_signal(self, wait_token: int, *, terminal: bool = False) -> None:
        wait = getattr(self, "_mesh_editor_full_preview_wait", None)
        if not isinstance(wait, dict) or int(wait.get("token", 0) or 0) != int(wait_token):
            return
        if terminal:
            self._disconnect_full_archive_preview_wait()
            QTimer.singleShot(0, self._check_full_archive_preview_wait)
            return
        self._check_full_archive_preview_wait()

    def _wait_for_full_archive_preview(self, entry: ArchiveEntry, identity: object) -> None:
        wait = getattr(self, "_mesh_editor_full_preview_wait", None)
        if isinstance(wait, Mapping) and wait.get("identity") == identity:
            return  # already waiting for this file (another click on Open)
        self._disconnect_full_archive_preview_wait()
        token = int(getattr(self, "_mesh_editor_full_preview_wait_token", 0) or 0) + 1
        self._mesh_editor_full_preview_wait_token = token
        wait_state: dict[str, object] = {
            "token": token,
            "identity": identity,
            "entry": copy.deepcopy(entry),
            "deadline": time.monotonic() + _FULL_PREVIEW_WAIT_S,
        }
        self._mesh_editor_full_preview_wait = wait_state
        self._start_preloaded_mesh_editor_session(entry)
        self.set_status_message(WAITING_FOR_FULL_PREVIEW_TEXT)
        if not self._connect_full_archive_preview_signals(wait_state):
            QTimer.singleShot(_FULL_PREVIEW_POLL_MS, self._check_full_archive_preview_wait)

    def _check_full_archive_preview_wait(self) -> None:
        """Open once Browse has the full preview; drop the open if another file was
        chosen meanwhile; after a minute without it, open on what there is, as before."""

        wait = getattr(self, "_mesh_editor_full_preview_wait", None)
        if not isinstance(wait, Mapping) or bool(getattr(self, "_shutting_down", False)):
            self._disconnect_full_archive_preview_wait()
            if bool(getattr(self, "_shutting_down", False)):
                self._mesh_editor_full_preview_wait = None
                self._cancel_preloaded_mesh_editor_session()
            return
        entry = wait.get("entry")
        current = getattr(self.archive, "_current_archive_entry", lambda: None)()
        if (
            not isinstance(entry, ArchiveEntry)
            or not isinstance(current, ArchiveEntry)
            or archive_entry_identity_key(current) != wait.get("identity")
        ):
            self._disconnect_full_archive_preview_wait()
            self._mesh_editor_full_preview_wait = None
            self._cancel_preloaded_mesh_editor_session()
            return
        still_interim = self._archive_preview_interim_for(entry) or self._archive_preview_building_for(entry)
        if still_interim and time.monotonic() < float(wait.get("deadline", 0.0)):
            active_worker = getattr(self.archive, "archive_preview_worker", None)
            connected_worker = wait.get("worker") if isinstance(wait, dict) else None
            if isinstance(wait, dict) and wait.get("connections") and (
                connected_worker is None or connected_worker is active_worker
            ):
                return  # signal-driven: still attached to the running preview worker
            self._disconnect_full_archive_preview_wait()
            if isinstance(wait, dict) and self._connect_full_archive_preview_signals(wait):
                return
            QTimer.singleShot(_FULL_PREVIEW_POLL_MS, self._check_full_archive_preview_wait)
            return
        self._disconnect_full_archive_preview_wait()
        self._mesh_editor_full_preview_wait = None
        if still_interim:
            self._mesh_editor_full_preview_given_up = wait.get("identity")
        self._launch_archive_mesh_editor_for_entry(entry)

    def _start_preloaded_mesh_editor_session(self, entry: ArchiveEntry) -> bool:
        """Overlap PAC parsing, draft lookup, appearance and skeleton loading with Browse's wait."""
        if bool(getattr(self, "_shutting_down", False)) or not isinstance(entry, ArchiveEntry):
            return False
        from cdmw.ui.shell.lazy_tool_tab import LazyToolTab, created_tool_widget

        tab_container = getattr(self, "mesh_editor_tab", None)
        tab_widget = created_tool_widget(tab_container)
        if tab_widget is None and not isinstance(tab_container, LazyToolTab):
            tab_widget = tab_container
        if tab_widget is None:
            return False
        draft_root = getattr(tab_widget, "mesh_editor_draft_root", None)
        owner = self if isinstance(self, QObject) else (tab_widget if isinstance(tab_widget, QObject) else None)
        if draft_root is None or not isinstance(owner, QObject):
            return False
        archive_dependencies = None
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and bool(getattr(remote_bridge, "displays_v2", False)):
            try:
                archive_dependencies = archive_workflow_dependency_context(self, entry, owned=True)
            except ArchiveWorkflowDependenciesUnavailable:
                return False
            load_entry = copy.deepcopy(archive_dependencies.selected_entry)
            path_index = archive_dependencies.entries_by_normalized_path
            basename_index = archive_dependencies.entries_by_basename
        else:
            path_index = getattr(self.archive, "archive_entries_by_normalized_path", None) or {}
            basename_index = getattr(self.archive, "archive_entries_by_basename", None) or {}
            if not path_index and not basename_index:
                return False
            load_entry = copy.deepcopy(entry)

        target_key = (
            load_entry.identity,
            str(load_entry.prepared_sha256 or ""),
            str(load_entry.path or "").casefold(),
        )
        existing_ready = getattr(self, "_mesh_editor_preloaded_session", None)
        if isinstance(existing_ready, Mapping) and existing_ready.get("key") == target_key:
            return True
        if getattr(self, "_mesh_editor_preload_active_key", None) == target_key and getattr(
            self, "_mesh_editor_preload_worker", None
        ) is not None:
            return True

        self._cancel_preloaded_mesh_editor_session()
        from cdmw.ui.mesh_editor.saved_work_launch import default_session_draft_request
        from cdmw.workers.mesh_editor_aux_workers import MeshArchiveSessionLoadWorker

        request_id = int(getattr(self, "_mesh_editor_preload_request_id", 0) or 0) + 1
        self._mesh_editor_preload_request_id = request_id
        self._mesh_editor_preload_active_key = target_key
        worker = MeshArchiveSessionLoadWorker(
            request_id,
            load_entry,
            session_id=f"mesh-editor-archive:{load_entry.path}",
            mode="edit",
            draft_root=draft_root,
            archive_entries_by_normalized_path=path_index,
            archive_entries_by_basename=basename_index,
            draft_request=default_session_draft_request(load_entry, archive_dependencies),
            offer_drafts=True,
        )
        thread = QThread(owner)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        # These run on the worker's thread; the relay hands them to the UI thread so the
        # request-id check and the stored result cannot race a take or cancel there.
        relay = _ui_thread_relay(owner)
        worker.loaded.connect(
            lambda rid, result, key=target_key: relay.call.emit(
                lambda: self._handle_preloaded_mesh_editor_session_loaded(rid, result, key)
            )
        )
        worker.drafts_found.connect(
            lambda rid, _drafts: relay.call.emit(
                lambda: self._handle_preloaded_mesh_editor_session_aborted(rid)
            )
        )
        worker.error.connect(
            lambda rid, _message: relay.call.emit(
                lambda: self._handle_preloaded_mesh_editor_session_aborted(rid)
            )
        )

        def finish_worker_thread(target_worker: object = worker, owner_obj: QObject = owner) -> None:
            current = QThread.currentThread()
            worker_thread = getattr(target_worker, "thread", None)
            move_to_thread = getattr(target_worker, "moveToThread", None)
            if callable(worker_thread) and callable(move_to_thread) and worker_thread() is current:
                try:
                    move_to_thread(owner_obj.thread())
                except RuntimeError:
                    pass
            current.quit()

        worker.finished.connect(finish_worker_thread, Qt.DirectConnection)
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_preloaded_mesh_editor_session_loader(
                target_thread,
                target_worker,
            )
        )
        retained = getattr(self, "_mesh_editor_preload_retained", None)
        if not isinstance(retained, set):
            retained = set()
            self._mesh_editor_preload_retained = retained
        retained.add((thread, worker))
        if not getattr(owner, "_cdmw_preload_destroy_connected", False):
            try:
                owner.destroyed.connect(self._cancel_preloaded_mesh_editor_session)
                setattr(owner, "_cdmw_preload_destroy_connected", True)
            except (AttributeError, RuntimeError):
                pass
        self._mesh_editor_preload_thread = thread
        self._mesh_editor_preload_worker = worker
        thread.start(QThread.LowPriority)
        return True

    @staticmethod
    def _discard_preloaded_session_result(result: object) -> None:
        service = getattr(result, "service", None)
        view = getattr(result, "view", None)
        session_id = getattr(view, "session_id", "") if view is not None else ""
        if service is not None and session_id:
            try:
                service.close_edit_session(session_id, force_without_saving=True)
            except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
                pass

    def _handle_preloaded_mesh_editor_session_loaded(
        self,
        request_id: int,
        result: object,
        target_key: tuple[object, ...],
    ) -> None:
        if (
            int(request_id) != int(getattr(self, "_mesh_editor_preload_request_id", 0) or 0)
            or bool(getattr(self, "_shutting_down", False))
        ):
            self._discard_preloaded_session_result(result)
            return
        previous = getattr(self, "_mesh_editor_preloaded_session", None)
        if isinstance(previous, Mapping) and previous.get("result") is not None:
            self._discard_preloaded_session_result(previous.get("result"))
        self._mesh_editor_preloaded_session = {"key": target_key, "result": result}
        self._mesh_editor_preload_active_key = None

    def _handle_preloaded_mesh_editor_session_aborted(self, request_id: int) -> None:
        if int(request_id) != int(getattr(self, "_mesh_editor_preload_request_id", 0) or 0):
            return
        self._mesh_editor_preload_active_key = None

    def _cleanup_preloaded_mesh_editor_session_loader(
        self,
        thread: QThread,
        worker: object,
    ) -> None:
        try:
            if not thread.wait(0):
                QTimer.singleShot(
                    0,
                    lambda target_thread=thread, target_worker=worker: self._cleanup_preloaded_mesh_editor_session_loader(
                        target_thread,
                        target_worker,
                    ),
                )
                return
        except RuntimeError:
            return
        retained = getattr(self, "_mesh_editor_preload_retained", None)
        if isinstance(retained, set):
            retained.discard((thread, worker))
        if getattr(self, "_mesh_editor_preload_thread", None) is thread:
            self._mesh_editor_preload_thread = None
        if getattr(self, "_mesh_editor_preload_worker", None) is worker:
            self._mesh_editor_preload_worker = None
            self._mesh_editor_preload_active_key = None
        try:
            worker.deleteLater()
        except (AttributeError, RuntimeError):
            pass
        try:
            thread.deleteLater()
        except RuntimeError:
            pass

    def _cancel_preloaded_mesh_editor_session(self, *_args: object) -> None:
        self._mesh_editor_preload_request_id = int(
            getattr(self, "_mesh_editor_preload_request_id", 0) or 0
        ) + 1
        self._mesh_editor_preload_active_key = None
        ready = getattr(self, "_mesh_editor_preloaded_session", None)
        self._mesh_editor_preloaded_session = None
        if isinstance(ready, Mapping) and ready.get("result") is not None:
            self._discard_preloaded_session_result(ready.get("result"))
        worker = getattr(self, "_mesh_editor_preload_worker", None)
        thread = getattr(self, "_mesh_editor_preload_thread", None)
        if worker is not None:
            try:
                worker.stop()
            except (AttributeError, RuntimeError):
                pass
        if thread is not None:
            try:
                thread.requestInterruption()
                thread.quit()
            except RuntimeError:
                pass

    def _take_preloaded_mesh_editor_session(self, entry: ArchiveEntry) -> object | None:
        ready = getattr(self, "_mesh_editor_preloaded_session", None)
        self._mesh_editor_preloaded_session = None
        target_key = (
            entry.identity,
            str(entry.prepared_sha256 or ""),
            str(entry.path or "").casefold(),
        )
        matched = (
            ready.get("result")
            if isinstance(ready, Mapping) and ready.get("key") == target_key
            else None
        )
        if matched is None and isinstance(ready, Mapping) and ready.get("result") is not None:
            self._discard_preloaded_session_result(ready.get("result"))
        # Invalidate and stop any still-running background preload so late results are discarded.
        self._cancel_preloaded_mesh_editor_session()
        return matched

    def _finish_pending_rust_mesh_editor_texture_launch(
        self,
        *,
        request_id: int,
        success: bool,
        message: str = "",
    ) -> None:
        failure_reason = str(message or "").strip()
        pending = getattr(self, "_mesh_editor_pending_rust_texture_launch", None)
        if not isinstance(pending, Mapping):
            return
        if int(pending.get("request_id", 0) or 0) != int(request_id or 0):
            return
        generation = int(pending.get("generation", 0) or 0)
        if generation != int(
            getattr(self, "_mesh_editor_rust_texture_launch_generation", 0) or 0
        ):
            return
        self._mesh_editor_pending_rust_texture_launch = None
        if bool(getattr(self, "_shutting_down", False)):
            self._cancel_preloaded_mesh_editor_session()
            return
        entry = pending.get("entry")
        identity = pending.get("identity")
        current_entry = getattr(self.archive, "_current_archive_entry", lambda: None)()
        if (
            not isinstance(entry, ArchiveEntry)
            or not isinstance(current_entry, ArchiveEntry)
            or current_entry.identity != identity
        ):
            self._cancel_preloaded_mesh_editor_session()
            return
        textured_package = self._mesh_editor_active_textured_package_for_entry(entry)
        failed = not bool(success) or textured_package is None
        if failed:
            self._mesh_editor_rust_texture_bypass_identity = identity
        self._launch_archive_mesh_editor_for_entry(entry)
        if failed and failure_reason:
            tab = getattr(self, "mesh_editor_tab", None)
            if tab is not None:
                tab.standalone_rust_texture_unavailable_reason = failure_reason
            self.set_status_message(
                "Texture loading failed; the untextured model remains available: "
                f"{failure_reason}",
                error=True,
            )

    def _refresh_active_rust_material_context_from_archive(
        self,
        entry: ArchiveEntry,
    ) -> bool:
        tab = getattr(self, "mesh_editor_tab", None)
        replace_lease = getattr(
            tab,
            "_replace_archive_material_context_package_lease",
            None,
        )
        package = self._mesh_editor_active_textured_package_for_entry(entry)
        if package is None or not callable(replace_lease):
            return False
        material_source_identity = getattr(
            tab, "archive_material_context_source_identity", None
        )
        if material_source_identity != entry.identity:
            tab.archive_material_context_verified_for_rust = False
            return False
        lease = acquire_dotnet_preview_package_cache_lease_for_path(package)
        if lease is None:
            return False
        try:
            replace_lease(lease)
            tab.archive_material_context_package_path = str(package)
            preview_model = getattr(
                tab,
                "standalone_archive_material_preview_model",
                None,
            )
            model_ready = getattr(
                tab,
                "_archive_material_preview_model_ready",
                None,
            )
            tab.archive_material_context_verified_for_rust = bool(
                callable(model_ready) and model_ready(preview_model)
            )
            tab.standalone_rust_texture_unavailable_reason = ""
        except RuntimeError:
            release = getattr(lease, "release", None)
            if callable(release):
                release()
            return False
        return True

    def _relaunch_idle_rust_editor_for_active_session(
        self,
        entry: ArchiveEntry | None = None,
    ) -> bool:
        """Redispatch an exited Rust child without replacing its edit session."""
        tab = getattr(self, "mesh_editor_tab", None)
        controller = getattr(tab, "standalone_controller", None)
        rust_task_active = getattr(tab, "_rust_editor_task_active", None)
        launch_selected = getattr(tab, "_start_selected_mesh_editor", None)
        if (
            controller is None
            or not callable(rust_task_active)
            or not callable(launch_selected)
        ):
            return False
        try:
            if bool(rust_task_active()):
                queue_relaunch = getattr(
                    tab,
                    "_queue_rust_relaunch_after_dispose",
                    None,
                )
                if callable(queue_relaunch) and bool(queue_relaunch(controller)):
                    if isinstance(entry, ArchiveEntry):
                        self._refresh_active_rust_material_context_from_archive(entry)
                    self.set_status_message("Launching Mesh Editor...")
                    return True
                return False
        except RuntimeError:
            return False
        if isinstance(entry, ArchiveEntry):
            self._refresh_active_rust_material_context_from_archive(entry)
        self.set_status_message("Launching Mesh Editor...")
        launch_selected(controller)
        return True

    def _prepare_mesh_editor_archive_launch(self, entry: ArchiveEntry, *, replace_same: bool = False,
                                            item_set_contexts: Sequence[object] = (),
                                            edit_item_set: bool = False) -> bool:
        """Reuse a document only when it edits the requested piece or set."""
        if not isinstance(entry, ArchiveEntry):
            return False
        if not hasattr(self, "mesh_editor_tab"):
            return True
        wanted = _open_target_key(entry, item_set_contexts, edit_item_set=edit_item_set)
        active_builder = self._mesh_editor_active_builder()
        has_standalone = bool(self.mesh_editor_tab.has_active_standalone_session())
        # P15: a document already editing this file is shown; another file opens
        # beside an unfinished edit instead of replacing it.
        if self._show_document_editing(entry, replace_same=replace_same, wanted=wanted):
            return False
        if has_standalone and self._open_in_other_document(entry, replace_same=replace_same, wanted=wanted):
            return True
        has_standalone = bool(self.mesh_editor_tab.has_active_standalone_session())
        if active_builder is None and not has_standalone:
            return True
        if has_standalone:
            current_target = self.mesh_editor_tab._current_target_entry()
            same_source = (isinstance(current_target, ArchiveEntry) and current_target.identity == entry.identity
                           and current_target.prepared_sha256 == entry.prepared_sha256
                           and _document_target_key(self.mesh_editor_tab, current_target) == wanted)
            if same_source and "Mesh Editor edited result" in (current_target.prepared_note, entry.prepared_note):
                same_source = current_target.prepared_path == entry.prepared_path
            if not replace_same and same_source:
                self._activate_tool_widget(self.mesh_editor_tab)
                if self._relaunch_idle_rust_editor_for_active_session(entry):
                    return False
                self.set_status_message("Mesh Editor is already open for this target.")
                return False
            # One question for every replacement of an edit (P4 V3): Finish, Discard or Keep editing.
            from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import DISCARD, FINISH, NONE, resolve_pending_edit

            answer = resolve_pending_edit(self, self.mesh_editor_tab)
            if answer == NONE:
                self.mesh_editor_tab.close_standalone_session()  # nothing in it to lose
                return True
            if answer == DISCARD:
                return True
            if answer == FINISH:
                self.set_status_message(
                    "Finishing the current edit. Open the selected mesh again when it has finished."
                )
            if not getattr(self.archive, "editing_in_place", False):
                self._activate_tool_widget(self.mesh_editor_tab)
            return False
        if self._mesh_editor_active_builder_entry_key() == self._mesh_editor_entry_key(entry):
            self._activate_tool_widget(self.mesh_editor_tab)
            self.set_status_message("Mesh Editor is already open for this target.")
            return False
        result = QMessageBox.question(
            self,
            "Replace Mesh Editor Workflow",
            "Mesh Editor already has an active workflow.\n\n"
            "Close the current Mesh Editor workflow and open the selected archive mesh?\n\n"
            "Any alignment or mesh edits that have not been built/exported will be discarded.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if result != QMessageBox.Yes:
            self._activate_tool_widget(self.mesh_editor_tab)
            return False
        try:
            if isinstance(active_builder, QDialog):
                active_builder.reject()
            else:
                self.mesh_editor_tab.show_empty_state("Previous Mesh Editor workflow closed.")
            QApplication.processEvents()
        except RuntimeError:
            pass
        return True

    def _mesh_documents(self):
        from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

        try:
            view = created_tool_widget(getattr(self, "mesh_editor_tab", None))
        except (AttributeError, RuntimeError, TypeError):
            return None
        return view if callable(getattr(view, "open_new_document", None)) else None

    def _show_document_editing(self, entry: ArchiveEntry, *, replace_same: bool, wanted: tuple) -> bool:
        """Show another document already editing the requested target (P15)."""

        from cdmw.services.local_mesh_source import is_local_mesh_entry

        view = self._mesh_documents()
        if view is None or replace_same:
            return False
        for document in view.documents:
            if document is view.active:
                continue
            target = getattr(document, "_current_target_entry", None)
            current = target() if callable(target) else None
            has = getattr(document, "has_active_standalone_session", None)
            if (callable(has) and has() and isinstance(current, ArchiveEntry)
                    and current.identity == entry.identity and current.prepared_sha256 == entry.prepared_sha256
                    and (not (is_local_mesh_entry(entry) or is_local_mesh_entry(current))
                         or current.prepared_path == entry.prepared_path)
                    and _document_target_key(document, current) == wanted):
                view.set_active(view.index_of(document))
                self._activate_tool_widget(self.mesh_editor_tab)
                self.set_status_message("Mesh Editor is already open for this target.")
                return True
        return False

    def _open_in_other_document(self, entry: ArchiveEntry, *, replace_same: bool, wanted: tuple) -> bool:
        """The shown document has an unfinished edit of another target: open ``entry`` beside it (P15)."""

        from cdmw.services.local_mesh_source import is_local_mesh_entry
        from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import has_pending_edit

        view = self._mesh_documents()
        # Replacing the shown document's own target (Hair Tools set up again on the open
        # hairstyle) is no second file: it asks first, as every replacement of an edit does.
        if view is None or replace_same:
            return False
        current = view.active
        target = getattr(current, "_current_target_entry", None)
        current_entry = target() if callable(target) else None
        if (isinstance(current_entry, ArchiveEntry)
                and current_entry.identity == entry.identity
                and (not (is_local_mesh_entry(entry) or is_local_mesh_entry(current_entry))
                     or current_entry.prepared_path == entry.prepared_path)
                and _document_target_key(current, current_entry) == wanted):
            return False
        if not has_pending_edit(current):
            return False  # nothing to keep: the shown document takes the new mesh
        return view.open_new_document() is not None

    def _mesh_editor_open_blocked(self) -> bool:
        """Report a Mesh Editor that cannot start before any archive work begins."""
        tab = getattr(self, "mesh_editor_tab", None)
        preflight = getattr(tab, "_rust_open_preflight_reason", None)
        if not callable(preflight):
            return False
        try:
            preflight_reason = str(preflight() or "").strip()
        except RuntimeError as exc:
            preflight_reason = str(exc or "Mesh Editor preflight failed").strip()
        if not preflight_reason:
            return False
        sync_controls = getattr(tab, "_sync_mesh_editor_backend_controls", None)
        if callable(sync_controls):
            sync_controls()
        self._activate_tool_widget(tab)
        self.set_status_message(
            f"Mesh Editor cannot open: {preflight_reason}.",
            error=True,
        )
        return True

    def _take_pending_hidden_parts_for_open(self) -> None:
        """Every open takes the Scene panel's unticked parts for itself, or none: what an
        earlier, refused open left behind never reaches a later one (P5, section 8.9)."""

        self._mesh_editor_hidden_parts_for_open = getattr(self, "_mesh_editor_pending_hidden_parts", None)
        self._mesh_editor_pending_hidden_parts = None

    def _launch_archive_mesh_editor_for_entry(self, entry: ArchiveEntry) -> None:
        self._take_pending_hidden_parts_for_open()
        if not isinstance(entry, ArchiveEntry) or entry.extension not in ARCHIVE_MESH_EXTENSIONS:
            self.set_status_message("Select a supported archive mesh before opening Mesh Editor.", error=True)
            return
        # View first (P4 V4): Browse shows the editor on its model before anything
        # else of the open runs; the open below hands that binding on or drops it.
        self._show_browse_view_first(entry)
        if getattr(self, "_early_browse_binding", None) is not None:
            # Let Qt draw the folded Browse layout around the view before the rest of
            # the open, which runs on this thread, takes it for a moment.
            QTimer.singleShot(0, lambda current=entry: self._continue_archive_mesh_editor_launch(current))
            return
        self._continue_archive_mesh_editor_launch(entry)

    def _continue_archive_mesh_editor_launch(self, entry: ArchiveEntry) -> None:
        try:
            self._launch_archive_mesh_editor_after_view(entry)
        finally:
            self._drop_early_browse_binding()

    def _show_browse_view_first(self, entry: ArchiveEntry) -> None:
        self._early_browse_binding = None
        archive = self.archive
        current = getattr(archive, "_current_archive_entry", None)
        shown = current() if callable(current) else None
        requested = getattr(archive, "archive_preview_request_entry", None)
        if not (isinstance(shown, ArchiveEntry)
                and archive_entry_identity_key(shown) == archive_entry_identity_key(entry)
                and (not isinstance(requested, ArchiveEntry)
                     or archive_entry_identity_key(requested) == archive_entry_identity_key(entry))):
            return
        begin = getattr(archive, "begin_edit_in_place", None)
        binding = begin(entry) if callable(begin) else None
        if binding is None:
            return
        if not binding.show_view_now():
            binding.end()
            return
        self._early_browse_binding = binding
        recorder = getattr(self, "_record_runtime_event", None)
        if callable(recorder):
            recorder("mesh_editor_view_requested", path=str(getattr(entry, "path", "") or ""))

    def _take_early_browse_binding(self, entry: ArchiveEntry):
        binding = getattr(self, "_early_browse_binding", None)
        self._early_browse_binding = None
        if binding is None or binding.is_ended:
            return None
        return binding

    def _drop_early_browse_binding(self) -> None:
        binding = self._take_early_browse_binding(None)  # type: ignore[arg-type]
        if binding is not None:
            binding.end()  # the open went another way: Browse shows its own view again

    def _launch_archive_mesh_editor_after_view(self, entry: ArchiveEntry) -> None:
        if self._mesh_editor_open_blocked():
            return
        # Loading, texture resolution and session preparation all compete with
        # Finder thumbnails and Create New Item's preload for Python's lock.
        from cdmw.ui.mesh_editor.tab_rust_editor import hold_warmups_for_mesh_editor_open

        hold_warmups_for_mesh_editor_open(self.archive, self)
        edited_resolver = getattr(self.archive, "edited_result_context", None)
        edited_context = edited_resolver(entry) if callable(edited_resolver) else None
        if edited_context is not None:
            materials = edited_context.material_context_for(entry)
            try:
                material_arguments = materials.open_arguments() if materials is not None else {}
            except (OSError, RuntimeError, ValueError) as exc:
                self.set_status_message(str(exc), error=True)
                return
            if not self._prepare_mesh_editor_archive_launch(entry):
                lease = material_arguments.get("material_package_lease")
                if lease is not None:
                    lease.release()
                return
            # The result continues the draft it was made from, as Start next edit pass does.
            request_resolver = getattr(self.archive, "edited_result_draft_request", None)
            draft_request = request_resolver(entry) if callable(request_resolver) else None
            self.mesh_editor_tab.open_archive_session(entry, archive_dependencies=edited_context,
                                                      draft_request=draft_request, **material_arguments)
            self._activate_tool_widget(self.mesh_editor_tab)
            self.set_status_message(f"Opening edited {entry.basename} with its source dependencies.")
            return
        from cdmw.ui.mesh_editor.item_set_preparation import prepare_item_set_for_editor
        if prepare_item_set_for_editor(self, entry):
            return
        if self._defer_rust_mesh_editor_for_archive_textures(entry):
            return
        archive_dependencies = None
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and bool(getattr(remote_bridge, "displays_v2", False)):
            try:
                # The model's own set: another model's prepared set can list this one
                # without its sidecar, textures or rig.
                archive_dependencies = archive_workflow_dependency_context(self, entry, owned=True)
            except ArchiveWorkflowDependenciesUnavailable as exc:
                current_entry = getattr(self.archive, "_current_archive_entry", lambda: None)()
                render_preview = getattr(self.archive, "_render_archive_preview", None)
                if (isinstance(current_entry, ArchiveEntry) and current_entry.identity == entry.identity
                        and callable(render_preview)):
                    # A right-click selects without previewing; prepare it, as Asset Family does.
                    render_preview(current_entry)
                    action = "Open in Mesh Editor"
                    self.set_status_message(
                        f"Preparing {entry.basename} and its related files. Open {action} again when its preview finishes."
                    )
                else:
                    self.set_status_message(str(exc), error=True)
                return
            entry = archive_dependencies.selected_entry
        self._open_archive_mesh_editor_with_dependencies(entry, archive_dependencies)

    def _open_archive_mesh_editor_with_dependencies(
        self,
        entry: ArchiveEntry,
        archive_dependencies: object | None,
        **session_options: object,
    ) -> None:
        """Open ``entry`` with the Archive Browser's matching materials, if any."""
        item_set_contexts = tuple(session_options.get("item_set_contexts") or ())
        if not self._prepare_mesh_editor_archive_launch(
            entry, item_set_contexts=item_set_contexts, edit_item_set=bool(session_options.get("edit_item_set"))
        ):
            cancel_preload = getattr(self, "_cancel_preloaded_mesh_editor_session", None)
            if callable(cancel_preload):
                cancel_preload()
            return
        current_preview = getattr(self.archive, "current_archive_preview_result", None)
        prepared_preview = getattr(self.archive, "_archive_pending_texture_result", None)
        prepared_path = str(getattr(prepared_preview, "dotnet_preview_package_path", "") or "")
        textured_package = self._mesh_editor_active_textured_package_for_entry(entry)
        if prepared_path and textured_package is not None:
            prepared_package = native_material_package_for_rust_preview(Path(prepared_path)) or Path(prepared_path)
            if prepared_package == textured_package:
                current_preview = prepared_preview
        material_preview_model = getattr(current_preview, "preview_model", None)
        current_entry_getter = getattr(self.archive, "_current_archive_entry", None)
        current_preview_entry = (
            current_entry_getter() if callable(current_entry_getter) else entry
        )
        # A right-click selects a row without previewing it, so the selection alone
        # does not say whose preview is shown: the entry it was requested for does.
        requested_entry = getattr(self.archive, "archive_preview_request_entry", None)
        preview_matches_entry = bool(
            isinstance(current_preview_entry, ArchiveEntry)
            and archive_entry_identity_key(current_preview_entry)
            == archive_entry_identity_key(entry)
            and (not isinstance(requested_entry, ArchiveEntry)
                 or archive_entry_identity_key(requested_entry) == archive_entry_identity_key(entry))
        )
        if not preview_matches_entry:
            material_preview_model = None
        material_package_path = str(
            getattr(current_preview, "dotnet_preview_package_path", "") or ""
        ).strip()
        if not preview_matches_entry:
            material_package_path = ""
        material_source_identity = (
            entry.identity if material_preview_model is not None else None
        )
        material_context_verified_for_rust = False
        if textured_package is not None:
            # Keep the Archive Browser's resolved PAC/PAC_XML material model.
            # The native package owns the immutable DDS lease, while rebuilding
            # from flattened batch rows would drop dye/layer parameters.
            material_package_path = str(textured_package)
            material_context_verified_for_rust = bool(
                material_preview_model is not None
                and material_source_identity == entry.identity
            )
        item_set_material_package_path = ""
        if item_set_contexts:
            # The browser package combines several PACs. Keep the single-file
            # material context empty so single-file priming never borrows combined
            # owners; retain Browse's conserved Preview Core set package (with a
            # cache lease) so each editable file binds directly from it: every
            # piece of an editable set, and the one file of a view-only set open
            # (Browse's Mesh button with an Item Finder set in scope).
            find_set_package = getattr(self, "_mesh_editor_active_set_package_for_contexts", None)
            set_package = (
                find_set_package(
                    entry,
                    item_set_contexts,
                    textured_package=textured_package,
                )
                if callable(find_set_package)
                else None
            )
            if set_package is not None:
                item_set_material_package_path = str(set_package)
            self._record_set_package_lookup(entry, textured_package, set_package)
            material_preview_model = None
            material_package_path = ""
            material_source_identity = None
            material_context_verified_for_rust = False
        lease_target = material_package_path or item_set_material_package_path
        material_package_lease = (
            acquire_dotnet_preview_package_cache_lease_for_path(
                Path(lease_target)
            )
            if lease_target
            else None
        )
        if item_set_material_package_path and material_package_lease is None:
            item_set_material_package_path = ""
        material_companion_entry = (None if item_set_contexts
                                    else self.archive._find_archive_preview_companion_entry(entry))
        if item_set_contexts:
            cancel_preload = getattr(self, "_cancel_preloaded_mesh_editor_session", None)
            if callable(cancel_preload):
                cancel_preload()
            preloaded_result = None
        else:
            take_preload = getattr(self, "_take_preloaded_mesh_editor_session", None)
            preloaded_result = take_preload(entry) if callable(take_preload) else None
        # P4 V3: a model (or item set) Browse already shows is edited in Browse's own viewport.
        binding = self._browse_edit_binding(entry, preview_matches_entry, session_options)
        if binding is None:
            # The tab edits: Browse's copy of the model is not needed meanwhile. An
            # edit in Browse's viewport keeps it, since that viewport shows it.
            self.archive._strip_archive_preview_heavy_payloads_for_mesh_editor(entry)
        open_options = dict(session_options)
        if item_set_material_package_path:
            open_options["item_set_material_package_path"] = item_set_material_package_path
        if preloaded_result is not None and "prepared_result" not in open_options:
            open_options["prepared_result"] = preloaded_result
        self.mesh_editor_tab.open_archive_session(
            entry,
            material_preview_model=material_preview_model,
            material_companion_entry=material_companion_entry,
            material_package_path=material_package_path,
            material_package_lease=material_package_lease,
            material_context_verified_for_rust=material_context_verified_for_rust,
            material_source_identity=material_source_identity,
            archive_dependencies=archive_dependencies,
            **open_options,
        )
        # P5: parts left unticked in the Scene panel start with View off.
        pending = getattr(self, "_mesh_editor_hidden_parts_for_open", None)
        self._mesh_editor_hidden_parts_for_open = None
        if pending:
            from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

            document = created_tool_widget(self.mesh_editor_tab)
            if document is not None:
                document.pending_view_hidden_parts = dict(pending)
        if binding is not None:
            self.set_status_message(f"Editing {entry.basename} in Browse Archives.")
            return
        self._activate_tool_widget(self.mesh_editor_tab)
        self.set_status_message(f"Opening {entry.basename} directly in Mesh Editor.")

    def _browse_shows_item_set(
        self,
        entry: ArchiveEntry,
        preview_matches_entry: bool,
        item_set_contexts: Sequence[object],
    ) -> bool:
        """Whether Browse's viewport is already showing the full item set being opened."""
        set_identities = {
            ctx.selected_entry.identity
            for ctx in item_set_contexts
            if isinstance(getattr(ctx, "selected_entry", None), ArchiveEntry)
        }
        if not set_identities:
            return False
        if not preview_matches_entry:
            current_getter = getattr(self.archive, "_current_archive_entry", None)
            current_entry = current_getter() if callable(current_getter) else None
            requested_entry = getattr(self.archive, "archive_preview_request_entry", None)
            if not (
                isinstance(current_entry, ArchiveEntry)
                and current_entry.identity in set_identities
                and (
                    not isinstance(requested_entry, ArchiveEntry)
                    or requested_entry.identity in set_identities
                )
            ):
                return False
        if _interim_preview(getattr(self.archive, "current_archive_preview_result", None)):
            return False
        bridge = getattr(self.archive, "archive_remote_bridge", None)
        if bridge is not None:
            contains = getattr(bridge, "item_set_contains", None)
            members = tuple(getattr(bridge, "item_set_members", ()) or ())
            if members and callable(contains):
                if not all(
                    contains(ctx.selected_entry)
                    for ctx in item_set_contexts
                    if isinstance(getattr(ctx, "selected_entry", None), ArchiveEntry)
                ):
                    return False
        return True

    def _browse_edit_binding(self, entry: ArchiveEntry, preview_matches_entry: bool,
                             session_options: Mapping[str, object]):
        """Bind the Mesh Editor to Browse's viewport when it shows ``entry`` (or its set) and can edit it."""

        item_set_contexts = tuple(session_options.get("item_set_contexts") or ())
        if item_set_contexts:
            if not MeshEditorShellBridgeMixin._browse_shows_item_set(
                self, entry, preview_matches_entry, item_set_contexts,
            ):
                return None
        elif not preview_matches_entry:
            return None
        live_edit = getattr(self.mesh_editor_tab, "live_edit", None)
        begin = getattr(self.archive, "begin_edit_in_place", None)
        if live_edit is None or not callable(begin):
            return None
        binding = self._take_early_browse_binding(entry)
        fresh = binding is None
        if fresh:
            binding = begin(entry)
        if binding is None:
            return None
        # Each document's editor is connected once (section 8.7 A5: not only the first).
        # Marked on the component itself: an id() can be reused by a later one (8.8 R13).
        if not getattr(live_edit, "_cdmw_browse_moves_connected", False):
            live_edit.moved_to_own_viewport.connect(self._browse_edit_moved_to_tab)
            live_edit._cdmw_browse_moves_connected = True
        live_edit.edit_in_viewport(binding)
        self._watch_documents_for_browse_edit()
        if fresh:
            # View first (P4 V4): the editor shows Browse's model now; the session follows.
            binding.show_view_now()
        return binding

    def _watch_documents_for_browse_edit(self) -> None:
        """The Mesh page's tab of the document Browse is editing shows Browse's page
        as the Mesh workspace (P15 step 5a): its window is Browse's."""

        from cdmw.ui.shell.lazy_tool_tab import created_tool_widget

        view = created_tool_widget(self.mesh_editor_tab)
        changed = getattr(view, "document_changed", None)
        if changed is None or getattr(view, "_cdmw_watched_for_browse_edit", False):
            return
        object.__setattr__(view, "_cdmw_watched_for_browse_edit", True)  # not forwarded to a document

        def shown(index: int, view=view) -> None:
            documents = tuple(getattr(view, "documents", ()) or ())
            browse = getattr(view, "browse_document", lambda: None)()
            if (0 <= index < len(documents) and browse is not None and documents[index] is browse
                    and self._current_navigation_widget() is self.mesh_editor_tab):
                QTimer.singleShot(0, self._move_browse_edit_to_mesh_workspace)

        changed.connect(shown)

    def _browse_edit_moved_to_tab(self, reason: str) -> None:
        """Browse's viewport could not hold the edit: the Mesh Editor tab shows it."""

        self._activate_tool_widget(self.mesh_editor_tab)
        self.set_status_message("Opened the edit in the Mesh Editor tab.")
        recorder = getattr(self, "_record_runtime_event", None)
        if callable(recorder):
            recorder("mesh_editor_edit_moved_to_tab", reason=str(reason or ""))

    def _open_current_archive_mesh_editor(self) -> None:
        current_entry = self.archive._current_archive_mesh_entry()
        if current_entry is None:
            self.set_status_message("Select a supported archive mesh before opening Mesh Editor.", error=True)
            return
        self._launch_archive_mesh_editor_for_entry(current_entry)

    def _mesh_editor_modify_original_requested(self, entry: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        self._set_last_active_operation(
            "mesh_replacement_modify_original",
            path=getattr(entry, "path", ""),
            package=str(getattr(entry, "pamt_path", "") or ""),
        )
        recorder = getattr(self, "_record_runtime_event", None)
        if callable(recorder):
            recorder(
                "mesh_editor_archive_open_requested",
                path=str(entry.path or ""),
                package=str(entry.pamt_path or ""),
                source="archive_browser",
                mode="modify_original",
            )
        QTimer.singleShot(0, lambda current_entry=entry: self.archive._start_archive_modify_original_workspace(current_entry))

    def _mesh_editor_import_replacement_requested(self, entry: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        self._open_mesh_editor_for_entry(entry, mode="external_import", activate=True)
        self.archive._start_archive_mesh_patch(entry)

    def _mesh_editor_import_preview_requested(self, entry: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        self._open_mesh_editor_for_entry(entry, mode="external_import", activate=True)
        self.archive._start_archive_mesh_import_preview(entry)

    def _mesh_editor_rebuilt_asset_setup(self, output_path: object, *, action: str) -> Optional[MeshImportSetupSelection]:
        rebuilt_path = Path(output_path)
        if not rebuilt_path.is_file():
            self.set_status_message(f"Rebuilt mesh asset is missing: {rebuilt_path}", error=True)
            return None
        return MeshImportSetupSelection(
            scene_path=rebuilt_path,
            import_mode="static_replacement",
            source_label=f"Rebuilt asset: {rebuilt_path.name}",
            placement_review_title=f"{action} rebuilt asset",
            placement_context_note=f"{action} the Mesh Editor rebuilt asset through the existing archive workflow.",
        )

    def _mesh_editor_preview_rebuilt_asset_requested(self, entry: object, output_path: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        setup = self._mesh_editor_rebuilt_asset_setup(output_path, action="Preview")
        if setup is None:
            return
        self.archive._start_archive_mesh_import_preview(entry, preset_setup=setup)

    def _mesh_editor_package_rebuilt_asset_requested(self, entry: object, output_path: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        setup = self._mesh_editor_rebuilt_asset_setup(output_path, action="Package")
        if setup is None:
            return
        self.archive._start_archive_mesh_patch(entry, preset_setup=setup)

    def _mesh_editor_in_game_swap_requested(self, entry: object) -> None:
        """Compatibility entry point for the retired target-arming swap surface."""

        self._mesh_editor_replace_from_archive_requested(entry)

    def _mesh_editor_replace_from_archive_requested(self, entry: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            self.set_status_message("Mesh Editor has no valid target mesh.", error=True)
            return
        controller = getattr(self, "_replace_from_archive_flow_controller", None)
        if not isinstance(controller, ReplaceFromArchiveFlowController):
            controller = ReplaceFromArchiveFlowController(self)
            self._replace_from_archive_flow_controller = controller
        controller.start(entry)

    def _mesh_editor_show_archive_target_requested(self, entry: object) -> None:
        if not isinstance(entry, ArchiveEntry):
            return
        self.textures._show_archive_browser_from_texture_editor(entry.path, entry)

    def _mesh_editor_route_active_builder_action(self, action: object) -> Optional[bool]:
        active_builder = self._mesh_editor_active_builder()
        if active_builder is None:
            return None
        handler = getattr(active_builder, "_mesh_editor_action_bar_action_requested", None)
        if not callable(handler):
            return None
        return bool(handler(action))

    def _mesh_editor_action_requested(self, action: object) -> None:
        key = str(getattr(action, "key", "") or "").strip()
        text = str(getattr(action, "text", "") or key or "tool").strip()
        command = str(getattr(action, "command", "") or "").strip()
        mode = str(getattr(action, "mode", "") or "").strip()
        # The descriptor declares an element kind, never a drag gesture. Passing
        # it as the gesture is what reset a reader's Lasso to Brush the moment
        # they picked an edge tool.
        element_type = str(getattr(action, "element_type", "") or "").strip()
        routed = self._mesh_editor_route_active_builder_action(action)
        if routed is not False and hasattr(self, "mesh_editor_tab"):
            self.mesh_editor_tab.set_active_tool_state(
                mode=mode if command == "set_mode" else "",
                active_element_type=element_type,
                active_tool_key=key if command in {"brush", "select"} or key == "transform_move" else "",
            )
        if routed is True:
            self.set_status_message(f"Mesh Editor action sent: {text}.")
        elif routed is False:
            self.set_status_message(f"Mesh Editor action is not available in the embedded builder yet: {text}.")
        else:
            self.set_status_message(f"Mesh Editor tool selected: {text}.")

    def _modify_current_archive_original_mesh(self) -> None:
        current_entry = self.archive._current_archive_mesh_entry()
        if current_entry is None:
            self.set_status_message("Select a supported archive mesh to modify.", error=True)
            return
        self._set_last_active_operation(
            "mesh_replacement_modify_original",
            path=getattr(current_entry, "path", ""),
            package=str(getattr(current_entry, "pamt_path", "") or ""),
        )
        QTimer.singleShot(
            0,
            lambda current_entry=current_entry: self.archive._start_archive_modify_original_workspace(current_entry),
        )

__all__ = ["MeshEditorShellBridgeMixin"]
