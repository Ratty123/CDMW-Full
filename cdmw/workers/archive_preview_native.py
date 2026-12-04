"""Native preview-core helpers for archive preview workers."""

from __future__ import annotations

import dataclasses
import json
import math
import re
import struct
import tempfile
import time
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtGui import QImageReader

from cdmw.core.archive import build_archive_asset_family_graph, build_archive_entry_metadata_summary
from cdmw.core.filesystem import describe_storage_location
from cdmw.core.helper_progress import (
    HELPER_INACTIVITY_TIMEOUT_SECONDS,
    HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
    format_helper_stall_message,
)
from cdmw.models import (
    ArchiveEntry,
    ArchiveModelTextureReference,
    ArchivePreviewResult,
    AssetFamilyGraph,
    AssetFamilyMember,
    AssetRelation,
    RelationConfidence,
    RelationKind,
    ModelPreviewRenderSettings,
    RunCancelled,
)
from cdmw.domain.material_layer_uv import detail_mask_sources
from cdmw.rendering.native_preview_core import (
    NativePreviewCoreAttempt,
    render_settings_to_native_preview_core_dict,
    run_native_preview_core_preview_job,
)
from cdmw.rendering.dotnet_preview_package_cache import (
    create_dotnet_preview_package_staging_dir,
    dotnet_preview_package_cache_build_lock,
    lookup_dotnet_preview_package_cache,
    release_dotnet_preview_package_staging_dir,
    store_dotnet_preview_package_cache,
)
from cdmw.services.mesh_rust_preview_cache import (
    build_or_lookup_rust_preview_package,
)
from cdmw.services.preview_material_status import (
    native_preview_missing_texture_reason,
    with_preview_material_warning,
)


NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS = {".pac", ".pam", ".pamlod"}

# Geometry-only jobs never touch the material lookup, so they stay on the shorter
# budget. A texture job may have to index every .pamt in the package root before
# it can resolve a single DDS, and on slower or external storage that cold pass
# can take well over 45s -- when it overruns the client kills the whole
# preview-core service, so an over-tight budget costs the warm caches as well as
# the request. A stop_event still cancels promptly.
NATIVE_PREVIEW_CORE_GEOMETRY_TIMEOUT_S = 45.0
NATIVE_PREVIEW_CORE_TEXTURE_TIMEOUT_S = 180.0
_NATIVE_PRESENTATION_GEOMETRY_MAGIC = b"CDMWPG1\0"
_NATIVE_PRESENTATION_GEOMETRY_VERTEX_LIMIT = 10_000_000


def native_preview_core_timeout_seconds(render_settings: object) -> float:
    """Budget the preview-core job by how much material work it has to do."""

    return (
        NATIVE_PREVIEW_CORE_TEXTURE_TIMEOUT_S
        if bool(getattr(render_settings, "use_textures_by_default", False))
        else NATIVE_PREVIEW_CORE_GEOMETRY_TIMEOUT_S
    )


def _model_key(path: object) -> str:
    return str(path or "").replace("\\", "/").strip().casefold()


def _default_entry_reader(stop_event: object) -> Callable[[ArchiveEntry], bytes]:
    from cdmw.core.archive_extraction import read_archive_entry_data

    def read_entry_data(candidate: ArchiveEntry) -> bytes:
        return read_archive_entry_data(candidate, stop_event=stop_event)[0]

    return read_entry_data


def native_preview_prefab_model_selections(
    prefab_entries: Sequence[ArchiveEntry],
    stop_event: object,
    *,
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
) -> Tuple[Tuple[str, str, int], ...]:
    """Every ``(prefab path, model key, variant)`` the prefabs declare, in their order.

    The variant is the object's ``_modelPropertyIndex`` beside its
    ``_skinnedMeshFile``; an object without one selects variant 0. An index
    above 255 is not a variant the preview core can be asked for and is left out.
    """

    from cdmw.core.prefab_binary import PrefabBinaryError, decode_prefab_binary

    if read_entry_data is None:
        read_entry_data = _default_entry_reader(stop_event)
    selections: List[Tuple[str, str, int]] = []
    for entry in prefab_entries:
        if bool(getattr(stop_event, "is_set", lambda: False)()):
            raise RunCancelled("Native preview-core job cancelled.")
        if str(getattr(entry, "extension", "") or "").casefold() != ".prefab":
            continue
        try:
            document = decode_prefab_binary(bytes(read_entry_data(entry)))
        except RunCancelled:
            raise
        except (PrefabBinaryError, KeyError, OSError, RuntimeError, ValueError):
            continue
        for item in document.objects:
            values = {name: value.text for name, value in item.values}
            model_path = str(values.get("_skinnedMeshFile", "") or "").replace("\\", "/").strip()
            if not model_path:
                continue
            property_index = 0
            for number in item.numbers:
                if number.name != "_modelPropertyIndex":
                    continue
                property_index = int.from_bytes(number.raw, "little", signed=False)
                break
            if 0 <= property_index <= 255:
                selections.append((str(entry.path or ""), model_path.casefold(), property_index))
    return tuple(selections)


def native_preview_model_property_indices(
    prefab_entries: Sequence[ArchiveEntry],
    stop_event: object,
    *,
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
    model_paths: Optional[Sequence[str]] = None,
) -> Dict[str, int]:
    """Recover the material-set index each selected item prefab assigns to a model.

    A physical PAC can serve several logical items. Their prefabs select the
    intended ``ModelProperty`` block, so first-prefab authority is deliberate:
    callers order the logical item's prefab before shared physical companions.

    ``model_paths`` keeps only those models: a job may name at most 32, and a
    merged dependency list can hold prefabs for many more than it draws.
    """

    wanted = None if model_paths is None else {_model_key(path) for path in model_paths}
    selections: Dict[str, int] = {}
    for _prefab, model, index in native_preview_prefab_model_selections(
        prefab_entries, stop_event, read_entry_data=read_entry_data,
    ):
        if wanted is None or model in wanted:
            selections.setdefault(model, index)
    return selections


@dataclasses.dataclass(frozen=True)
class ModelVariantChoice:
    """Which material variant a model opened without its item is drawn with, and why."""

    model_path: str
    index: int = 0
    #: ``(prefab path, variant)`` for each prefab in view that names the model.
    selections: Tuple[Tuple[str, int], ...] = ()
    #: The ``Index`` values of the model's ``ModelProperty`` blocks, in file order.
    available: Tuple[int, ...] = ()

    @property
    def selected_variants(self) -> Tuple[int, ...]:
        return tuple(sorted({index for _prefab, index in self.selections}))

    @property
    def from_prefab(self) -> bool:
        """The prefabs in view agree on one variant (one item, or items that share it)."""
        return len(self.selected_variants) == 1

    @property
    def selecting_prefabs(self) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(PurePosixPath(path.replace("\\", "/")).name for path, _index in self.selections))

    @property
    def worth_saying(self) -> bool:
        return self.index != 0 or len(self.available or self.selected_variants) > 1

    def to_diagnostics(self) -> Dict[str, object]:
        return {
            "model_path": self.model_path,
            "index": self.index,
            "from_prefab": self.from_prefab,
            "selecting_prefabs": list(self.selecting_prefabs),
            "selected_variants": list(self.selected_variants),
            "available": list(self.available or self.selected_variants),
        }


_MODEL_PROPERTY_INDEX = re.compile(rb'<ModelProperty\b[^>]*?\bIndex="(\d+)"')


def native_preview_model_variants(
    dependency_entries: Sequence[ArchiveEntry],
    model_path: str,
    stop_event: object,
    *,
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
) -> Tuple[int, ...]:
    """The variants the model's own ``.pac_xml`` declares, or () when it is not in view."""

    key = _model_key(model_path)
    if not key.endswith(".pac") or "/model/" not in key:
        return ()
    sidecar = key.replace("/model/", "/modelproperty/", 1) + "_xml"
    entry = next((candidate for candidate in dependency_entries if _model_key(candidate.path) == sidecar), None)
    if entry is None:
        return ()
    if read_entry_data is None:
        read_entry_data = _default_entry_reader(stop_event)
    try:
        data = bytes(read_entry_data(entry))
    except RunCancelled:
        raise
    except (KeyError, OSError, RuntimeError, ValueError):
        return ()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        data = data.decode("utf-16", errors="ignore").encode("utf-8")
    return tuple(dict.fromkeys(int(match.group(1)) for match in _MODEL_PROPERTY_INDEX.finditer(data)))


def native_preview_variant_selection(
    dependency_entries: Sequence[ArchiveEntry],
    entry: Optional[ArchiveEntry],
    stop_event: object,
    *,
    item_context: bool,
    read_entry_data: Optional[Callable[[ArchiveEntry], bytes]] = None,
) -> Tuple[Dict[str, int], Optional[ModelVariantChoice]]:
    """The model-property indices of a preview job, and for a PAC opened alone, why.

    With an item in view (``item_context``), the item's prefab comes first among
    the dependencies and its choice wins, as ``native_preview_model_property_indices``
    says. A PAC opened on its own has no such prefab: the prefabs that happen to
    be in view (its own-name prefab, usually) decide when they agree on one
    variant, and otherwise it draws variant 0, rather than whichever prefab the
    archive listed first. The returned choice says which variants exist.
    """

    selections = native_preview_prefab_model_selections(
        dependency_entries, stop_event, read_entry_data=read_entry_data,
    )
    indices: Dict[str, int] = {}
    for _prefab, model, index in selections:
        indices.setdefault(model, index)
    extension = str(getattr(entry, "extension", "") or "").casefold()
    if item_context or entry is None or extension != ".pac":
        return indices, None
    key = _model_key(entry.path)
    own = tuple((prefab, index) for prefab, model, index in selections if model == key)
    variants = {index for _prefab, index in own}
    choice = ModelVariantChoice(
        model_path=str(entry.path or ""),
        index=next(iter(variants)) if len(variants) == 1 else 0,
        selections=own,
        available=native_preview_model_variants(
            dependency_entries, entry.path, stop_event, read_entry_data=read_entry_data,
        ),
    )
    indices.pop(key, None)
    if choice.index:
        indices[key] = choice.index
    return indices, choice


def _native_presentation_geometry_payload(mesh: object, stop_event: object) -> bytes:
    """Serialize one immutable primary-model position/normal override."""

    submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
    vertex_total = sum(len(tuple(getattr(submesh, "vertices", ()) or ())) for submesh in submeshes)
    if not submeshes or vertex_total <= 0:
        raise ValueError("Character presentation geometry is empty")
    if vertex_total > _NATIVE_PRESENTATION_GEOMETRY_VERTEX_LIMIT:
        raise ValueError("Character presentation geometry exceeds the 10,000,000-vertex safety bound")
    payload = bytearray(
        struct.pack(
            "<8sII",
            _NATIVE_PRESENTATION_GEOMETRY_MAGIC,
            len(submeshes),
            vertex_total,
        )
    )
    for submesh_index, submesh in enumerate(submeshes):
        if bool(getattr(stop_event, "is_set", lambda: False)()):
            raise RunCancelled("Native character presentation preparation cancelled.")
        vertices = tuple(getattr(submesh, "vertices", ()) or ())
        normals = tuple(getattr(submesh, "normals", ()) or ())
        if len(normals) != len(vertices):
            raise ValueError(
                f"Character presentation submesh {submesh_index} has {len(vertices):,} vertices "
                f"but {len(normals):,} normals"
            )
        payload.extend(struct.pack("<II", submesh_index, len(vertices)))
        for vertex_index, (position, normal) in enumerate(zip(vertices, normals)):
            if vertex_index % 4096 == 0 and bool(getattr(stop_event, "is_set", lambda: False)()):
                raise RunCancelled("Native character presentation preparation cancelled.")
            values = tuple(float(value) for value in (*position[:3], *normal[:3]))
            if len(values) != 6 or not all(math.isfinite(value) for value in values):
                raise ValueError(f"Character presentation submesh {submesh_index} contains invalid geometry")
            payload.extend(struct.pack("<ffffff", *values))
    return bytes(payload)


def _preserve_native_preview_core_staging_package(
    cache_root: Path,
    staging_entry_dir: Path,
) -> Optional[Path]:
    """Move a complete unpublished package out of the prunable staging lane."""

    staging_entry_dir = Path(staging_entry_dir)
    package_dir = staging_entry_dir / "package"
    if not package_dir.is_dir():
        return None
    fallback_entry_dir: Optional[Path] = None
    try:
        Path(cache_root).mkdir(parents=True, exist_ok=True)
        fallback_entry_dir = Path(
            tempfile.mkdtemp(prefix="cdmw_preview_core_", dir=str(Path(cache_root)))
        )
        fallback_entry_dir.rmdir()
        staging_entry_dir.replace(fallback_entry_dir)
        return fallback_entry_dir / "package"
    except OSError:
        if fallback_entry_dir is not None:
            try:
                fallback_entry_dir.rmdir()
            except OSError:
                pass
        return None


def native_head_component_geometry(
    entry: Optional[ArchiveEntry],
    dependencies: Sequence[ArchiveEntry],
    paths: Dict[str, Sequence[ArchiveEntry]],
    basenames: Dict[str, Sequence[ArchiveEntry]],
    stop_event: object,
    *,
    dependencies_complete: bool,
    descriptor: Optional[ArchiveEntry] = None,
    scale: float = 1.0,
    appearance_path: str = "",
) -> tuple[tuple[object, ...], tuple[str, ...]]:
    """Fit a head PAC's declared eyes, teeth and other facial pieces to the head's pose.

    Native Preview Core always loads the facial PACs a ``/head/head/`` PAC's
    same-stem prefab declares, but it poses them only with presentation
    geometry handed over as context components. Without these, the pieces stay
    at their source skeleton's rest pose while the head takes its authored
    skeleton variation, so eyes sit inside the skull and teeth show through.

    ``descriptor`` is the head's authored descriptor when the caller already
    knows it (an appearance's head prefab); otherwise it is resolved from the
    head. ``scale`` is baked into the vertices because the core applies no
    context scale to these required head pieces.
    """

    if entry is None or "/head/head/" not in entry.path.replace("\\", "/").casefold():
        return (), ()
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_mesh_appearance import apply_archive_mesh_appearance
    from cdmw.core.skeleton_resolver import resolve_skeleton_descriptor_for_model
    from cdmw.domain.character_context import NativePreviewContextComponent
    from cdmw.modding.mesh_parser import parse_mesh

    dependencies = tuple(dependencies)
    read = lambda candidate: read_archive_entry_data(candidate, stop_event=stop_event)[0]
    if descriptor is None:
        resolution = resolve_skeleton_descriptor_for_model(entry, dependencies,
            archive_entries_by_normalized_path=paths, archive_entries_by_basename=basenames,
            read_entry_data=read)
        descriptor = resolution.skeleton_descriptor_entry or resolution.descriptor_entry
        if descriptor is None or resolution.skeleton_variation_entry is None:
            return (), ()
    head_path = entry.path.replace("\\", "/").casefold()
    stem = Path(entry.path).stem.casefold()
    prefabs = tuple(candidate for candidate in dependencies
        if candidate.extension.casefold() == ".prefab" and Path(candidate.path).stem.casefold() == stem)
    declared = native_preview_model_property_indices(prefabs, stop_event)
    if head_path not in declared:
        return (), ()
    components, notes = [], []
    for path in declared:
        if path == head_path:
            continue
        if len(components) >= 32:
            break
        candidates = tuple(paths.get(path, ()))
        if len(candidates) != 1 or candidates[0].extension.casefold() != ".pac":
            continue
        component = candidates[0]
        try:
            data = read(component)
            parsed = parse_mesh(data, component.path)
            presentation, detail = apply_archive_mesh_appearance(component, parsed, data,
                archive_entries_by_normalized_path=paths, archive_entries_by_basename=basenames,
                context_entries=dependencies, stop_event=stop_event, authored_descriptor=descriptor)
            notes.extend(detail)
            source = str(getattr(presentation, "_cdmw_skeleton_variation_source", "") or "")
            if presentation is parsed or not source:
                continue
            if scale != 1.0:
                presentation = dataclasses.replace(presentation, submeshes=[dataclasses.replace(mesh,
                    vertices=[tuple(float(v) * scale for v in point) for point in mesh.vertices])
                    for mesh in presentation.submeshes])
                source = f"{source}; authored scale {scale}"
            components.append(NativePreviewContextComponent(component, "face", component.basename,
                "authored", appearance_path=appearance_path or entry.path,
                dependencies_complete=bool(dependencies_complete),
                presentation_geometry_payload=_native_presentation_geometry_payload(presentation, stop_event),
                presentation_geometry_source=source))
        except RunCancelled:
            raise
        except Exception as exc:
            notes.append(f"Head component appearance was not applied for {path}: {exc}")
    return tuple(components), tuple(notes)


class ArchivePreviewNativeMixin:
    """Native preview-core package generation and metadata helpers."""

    def _native_preview_core_supported_for_entry(self) -> bool:
        if self.entry is None or self.include_loose_preview_assets or not self.native_preview_core_enabled:
            return False
        return str(getattr(self.entry, "extension", "") or "").strip().lower() in NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS

    def _emit_native_preview_core_attempt(
        self,
        native_attempt: Optional[NativePreviewCoreAttempt],
        timings: Dict[str, float],
    ) -> bool:
        if native_attempt is None:
            return False
        timings["native_preview_core_s"] = max(0.0, float(native_attempt.elapsed_ms) / 1000.0)
        if native_attempt.succeeded:
            timings["progressive_full_s"] = timings["native_preview_core_s"]
            payload = self._native_preview_core_result(native_attempt, timings)
            if not self.stop_event.is_set():
                self._emit_archive_preview_result(payload)
            return True
        if self.native_preview_core_enabled:
            timings["progressive_full_s"] = timings["native_preview_core_s"]
            payload = self._native_preview_core_failure_result(native_attempt, timings)
            if not self.stop_event.is_set():
                self._emit_archive_preview_result(payload)
            return True
        return False

    def _prepare_native_preview_presentation_geometry(self) -> tuple[bytes, str, Tuple[str, ...]]:
        entry = self.entry
        if entry is None or str(getattr(entry, "extension", "") or "").casefold() != ".pac":
            return b"", "", ()
        context_entries = tuple(getattr(self, "native_preview_dependency_entries", ()) or ())
        path_index = getattr(self, "texture_entries_by_normalized_path", {}) or {}
        basename_index = getattr(self, "texture_entries_by_basename", {}) or {}

        try:
            from cdmw.core.archive_extraction import read_archive_entry_data
            from cdmw.core.archive_mesh_appearance import apply_archive_mesh_appearance_for_preview
            from cdmw.core.skeleton_resolver import resolve_skeleton_descriptor_for_model
            from cdmw.modding.mesh_parser import parse_mesh

            def read_payload(candidate: ArchiveEntry) -> bytes:
                return read_archive_entry_data(candidate, stop_event=self.stop_event)[0]

            resolution = resolve_skeleton_descriptor_for_model(
                entry,
                context_entries,
                archive_entries_by_normalized_path=path_index,
                archive_entries_by_basename=basename_index,
                read_entry_data=read_payload,
            )
            if resolution.skeleton_variation_entry is None:
                return b"", "", ()
            pac_data = read_payload(entry)
            parsed_mesh = parse_mesh(pac_data, entry.path)
            presentation_mesh, notes = apply_archive_mesh_appearance_for_preview(
                entry,
                parsed_mesh,
                pac_data,
                path_index,
                basename_index,
                context_entries,
                self.stop_event,
            )
            source = str(getattr(presentation_mesh, "_cdmw_skeleton_variation_source", "") or "").strip()
            if presentation_mesh is parsed_mesh or not source:
                return b"", "", tuple(notes)
            return (
                _native_presentation_geometry_payload(presentation_mesh, self.stop_event),
                source,
                tuple(notes),
            )
        except RunCancelled:
            raise
        except Exception as exc:
            return b"", "", (f"Character appearance deformation was not applied for {entry.path}: {exc}",)

    def _prepare_native_head_component_geometry(self):
        """Fit declared facial pieces with the selected head's authored pose."""
        return native_head_component_geometry(
            self.entry,
            tuple(getattr(self, "native_preview_dependency_entries", ()) or ()),
            getattr(self, "texture_entries_by_normalized_path", {}) or {},
            getattr(self, "texture_entries_by_basename", {}) or {},
            self.stop_event,
            dependencies_complete=bool(getattr(self, "native_preview_dependency_entries_complete", False)),
        )

    def _emit_native_preview_progress(self, event: object) -> None:
        stop_event = getattr(self, "stop_event", None)
        if stop_event is not None and stop_event.is_set():
            return
        signal = getattr(self, "progress", None)
        emit = getattr(signal, "emit", None)
        if callable(emit):
            emit(int(getattr(self, "request_id", 0) or 0), event)

    def _run_native_preview_core_with_presentation(
        self,
        *,
        output_root: Optional[Path],
        dds_cache_max_bytes: int,
        dds_cache_target_bytes: int,
        render_settings: Optional[ModelPreviewRenderSettings] = None,
    ) -> NativePreviewCoreAttempt:
        settings = self.render_settings if render_settings is None else render_settings
        payload, source, appearance_notes = self._prepare_native_preview_presentation_geometry()
        head_components, head_notes = self._prepare_native_head_component_geometry()
        appearance_notes = (*appearance_notes, *head_notes)
        dependency_entries = tuple(
            getattr(self, "native_preview_dependency_entries", ()) or ()
        )
        # ``None``: the caller did not say whether an item is in view; its
        # dependencies' first prefab decides, as before.
        item_context = getattr(self, "native_preview_item_context", None)
        model_property_indices, variant_choice = native_preview_variant_selection(
            dependency_entries,
            self.entry,
            self.stop_event,
            item_context=item_context is not False,
        )
        attempt = run_native_preview_core_preview_job(
            self.entry,
            cache_root=self.native_preview_core_cache_root,
            render_settings=settings,
            companion_entry=self.companion_entry,
            dependency_entries=dependency_entries,
            dependency_entries_complete=bool(
                getattr(self, "native_preview_dependency_entries_complete", False)
            ),
            archive_index_path=getattr(self, "native_preview_archive_index_path", None),
            enabled_prefab_component_paths=getattr(self, "enabled_prefab_component_paths", ()),
            model_property_indices=model_property_indices,
            package_root=self.native_preview_core_package_root,
            output_root=output_root,
            timeout_seconds=native_preview_core_timeout_seconds(settings),
            stop_event=self.stop_event,
            dds_cache_max_bytes=dds_cache_max_bytes,
            dds_cache_target_bytes=dds_cache_target_bytes,
            presentation_geometry_payload=payload,
            presentation_geometry_source=source,
            preview_context_components=head_components,
            on_progress=self._emit_native_preview_progress,
            inactivity_timeout_seconds=HELPER_INACTIVITY_TIMEOUT_SECONDS,
            max_total_timeout_seconds=HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        )
        diagnostics = dict(attempt.diagnostics)
        if appearance_notes:
            diagnostics["character_appearance_notes"] = list(appearance_notes)
        if variant_choice is not None:
            diagnostics["material_variant"] = variant_choice.to_diagnostics()
        if payload and attempt.succeeded and not bool(diagnostics.get("presentation_geometry_applied", False)):
            return dataclasses.replace(
                attempt,
                status="error",
                package_path="",
                fallback_reason="Native Preview Core did not apply the required PABC presentation geometry.",
                diagnostics=diagnostics,
            )
        attempt = dataclasses.replace(attempt, diagnostics=diagnostics)
        texture_failure = (
            native_preview_missing_texture_reason(attempt.package_path)
            if attempt.succeeded and bool(getattr(settings, "use_textures_by_default", False))
            else ""
        )
        if texture_failure:
            if self.stop_event.is_set():
                raise RunCancelled("Native preview-core job cancelled.")
            # Decode a separate geometry-only contract; never send a failed
            # material graph to Rust or change the user's saved texture choice.
            geometry_attempt = self._run_native_preview_core_with_presentation(
                output_root=Path(attempt.package_path),
                dds_cache_max_bytes=dds_cache_max_bytes,
                dds_cache_target_bytes=dds_cache_target_bytes,
                render_settings=dataclasses.replace(settings, use_textures_by_default=False),
            )
            return dataclasses.replace(
                geometry_attempt,
                elapsed_ms=attempt.elapsed_ms + geometry_attempt.elapsed_ms,
                job_root_path=attempt.job_root_path or geometry_attempt.job_root_path,
                diagnostics={
                    **geometry_attempt.diagnostics,
                    "texture_preparation_error": texture_failure,
                },
            )
        return attempt

    def _try_native_preview_core(self) -> Optional[NativePreviewCoreAttempt]:
        if not self.native_preview_core_enabled or self.entry is None:
            return None
        if str(getattr(self.entry, "extension", "") or "").strip().lower() not in NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS:
            return None
        native_cache_root = self.native_preview_core_cache_root
        if native_cache_root is None:
            return NativePreviewCoreAttempt(
                status="error",
                fallback_reason="native preview-core cache root unavailable",
            )
        package_cache_root = (
            getattr(self, "native_preview_package_cache_root", None) or native_cache_root
        )
        cache_mode = str(self.native_preview_package_cache_mode or "off").strip().lower()
        durable_cache_enabled = (
            cache_mode in {"balanced", "aggressive"}
            and bool(self.native_preview_package_cache_key)
            and self.native_preview_package_cache_max_bytes > 0
        )
        staging_entry_dir: Optional[Path] = None
        output_root: Optional[Path] = None
        build_lock = None
        dds_cache_max_bytes = 96 * 1024 * 1024
        dds_cache_target_bytes = 64 * 1024 * 1024
        try:
            if durable_cache_enabled:
                build_lock = dotnet_preview_package_cache_build_lock(
                    package_cache_root,
                    self.native_preview_package_cache_key,
                )
                build_lock.acquire()
                if self.stop_event.is_set():
                    raise RunCancelled("Native preview-core job cancelled.")
                hit = lookup_dotnet_preview_package_cache(
                    package_cache_root,
                    self.native_preview_package_cache_key,
                    validate_package=self._validate_native_preview_core_package_basic,
                )
                if hit is not None:
                    diagnostics_source = hit.metadata.get("diagnostics") if isinstance(hit.metadata, Mapping) else {}
                    diagnostics = dict(diagnostics_source) if isinstance(diagnostics_source, Mapping) else {}
                    diagnostics.update(
                        {
                            "native_preview_package_cache": "hit_after_wait",
                            "native_preview_package_cache_key": self.native_preview_package_cache_key,
                            "package_path": str(hit.package_dir),
                        }
                    )
                    return NativePreviewCoreAttempt(
                        status="ok",
                        package_path=str(hit.package_dir),
                        diagnostics=diagnostics,
                    )
                dds_cache_max_bytes = 512 * 1024 * 1024 if cache_mode == "aggressive" else 192 * 1024 * 1024
                dds_cache_target_bytes = 384 * 1024 * 1024 if cache_mode == "aggressive" else 128 * 1024 * 1024
                try:
                    staging_entry_dir = create_dotnet_preview_package_staging_dir(
                        package_cache_root,
                        leased=True,
                    )
                    output_root = staging_entry_dir / "package"
                except OSError:
                    staging_entry_dir = None
                    output_root = None
            native_attempt = self._run_native_preview_core_with_presentation(
                output_root=output_root,
                dds_cache_max_bytes=dds_cache_max_bytes,
                dds_cache_target_bytes=dds_cache_target_bytes,
            )
            if native_attempt.succeeded and durable_cache_enabled and staging_entry_dir is not None:
                metadata = {
                    "entry_path": str(getattr(self.entry, "path", "") or ""),
                    # The bytes it was built from: DMM can serve another file for the path.
                    "entry_prepared_sha256": str(getattr(self.entry, "prepared_sha256", "") or "").strip().lower(),
                    "companion_path": str(getattr(self.companion_entry, "path", "") or ""),
                    "cache_mode": cache_mode,
                    "render_settings": render_settings_to_native_preview_core_dict(self.render_settings),
                    "diagnostics": dict(native_attempt.diagnostics),
                }
                hit = store_dotnet_preview_package_cache(
                    package_cache_root,
                    self.native_preview_package_cache_key,
                    staging_entry_dir,
                    metadata,
                    validate_package=self._validate_native_preview_core_package_basic,
                    max_bytes=self.native_preview_package_cache_max_bytes,
                    target_bytes=self.native_preview_package_cache_target_bytes,
                )
                diagnostics = dict(native_attempt.diagnostics)
                if hit is not None:
                    diagnostics["native_preview_package_cache"] = "stored"
                    diagnostics["native_preview_package_cache_key"] = self.native_preview_package_cache_key
                    return dataclasses.replace(
                        native_attempt,
                        package_path=str(hit.package_dir),
                        diagnostics=diagnostics,
                    )
                diagnostics["native_preview_package_cache"] = "store_failed"
                staging_package_dir = staging_entry_dir / "package"
                valid_staging, _missing = self._validate_native_preview_core_package_basic(
                    staging_package_dir
                )
                fallback_package_dir = (
                    _preserve_native_preview_core_staging_package(
                        package_cache_root,
                        staging_entry_dir,
                    )
                    if valid_staging
                    else None
                )
                if fallback_package_dir is not None:
                    diagnostics["package_path"] = str(fallback_package_dir)
                    diagnostics["native_preview_package_cache"] = "standalone_fallback"
                    return dataclasses.replace(
                        native_attempt,
                        package_path=str(fallback_package_dir),
                        diagnostics=diagnostics,
                        job_root_path=str(fallback_package_dir.parent),
                    )
                return NativePreviewCoreAttempt(
                    status="error",
                    fallback_reason="native preview-core package cache publication failed",
                    diagnostics=diagnostics,
                    elapsed_ms=native_attempt.elapsed_ms,
                )
            return native_attempt
        except RunCancelled:
            raise
        except Exception as exc:
            return NativePreviewCoreAttempt(
                status="error",
                fallback_reason=f"native preview-core failed before package generation: {exc}",
            )
        finally:
            if staging_entry_dir is not None:
                release_dotnet_preview_package_staging_dir(staging_entry_dir, cleanup=True)
            if build_lock is not None:
                build_lock.release()

    @staticmethod
    def _validate_native_preview_core_package_basic(package_dir: Path) -> Tuple[bool, Tuple[str, ...]]:
        package_dir = Path(package_dir)
        manifest_path = package_dir / "manifest.json"
        if not manifest_path.is_file():
            return False, (f"missing manifest:{manifest_path}",)
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, (f"invalid manifest:{exc}",)
        if not isinstance(manifest, Mapping):
            return False, ("manifest is not a JSON object",)
        missing: List[str] = []
        material_conservation = manifest.get("material_conservation")
        if (
            isinstance(material_conservation, Mapping)
            and material_conservation.get("conserved") is not True
        ):
            findings = tuple(material_conservation.get("findings", ()) or ())
            detail = str(findings[0] if findings else "no finding reported").strip()
            missing.append(f"material graph is not conserved:{detail}")

        def check_path(raw_value: object, *, package_relative: bool) -> None:
            text = str(raw_value or "").strip()
            if not text:
                return
            try:
                path = Path(text)
                if package_relative or not path.is_absolute():
                    path = package_dir / text
                if not path.is_file():
                    missing.append(str(path))
            except (OSError, ValueError) as exc:
                missing.append(f"{text}:{exc}")

        for batch in tuple(manifest.get("batches", ()) or ()):
            if not isinstance(batch, Mapping):
                continue
            check_path(batch.get("vertex_file"), package_relative=True)
            if bool(batch.get("cloth_enabled")):
                for key in ("cloth_particle_file", "cloth_pin_file", "cloth_constraint_file"):
                    check_path(batch.get(key), package_relative=True)
            textures = batch.get("textures")
            if isinstance(textures, Mapping):
                for value in textures.values():
                    check_path(value, package_relative=True)
            dds_textures = batch.get("dds_textures")
            if isinstance(dds_textures, Mapping):
                for descriptor in dds_textures.values():
                    if isinstance(descriptor, Mapping):
                        if not bool(descriptor.get("available", True)):
                            continue
                        if not bool(descriptor.get("direct_upload_candidate", True)):
                            continue
                        check_path(descriptor.get("source_path"), package_relative=False)
            # A direct DDS slot is not a complete inventory of the material graph.
            # Reject expired layer sources here so a cache hit triggers decoding
            # again instead of repeatedly failing during Rust package conversion.
            for layer in tuple(batch.get("material_layers", ()) or ()):
                if isinstance(layer, Mapping):
                    for role in ("diffuse", "normal", "material", "height", "mask"):
                        check_path(layer.get(f"{role}_source"), package_relative=False)
            if len(missing) >= 8:
                break
        # The Ver2 grime and scratch rules read `_detailMaskTexture`, which no
        # layer row names. An expired one would cost the preview its wear.
        for source in detail_mask_sources(manifest):
            check_path(source, package_relative=False)
        return not missing, tuple(missing[:8])

    def _archive_entry_for_native_asset_path(self, path: str) -> Optional[ArchiveEntry]:
        normalized = str(path or "").replace("\\", "/").strip().lower()
        if not normalized:
            return None
        for candidate in tuple(self.texture_entries_by_normalized_path.get(normalized, ()) or ()):
            if str(getattr(candidate, "path", "") or "").replace("\\", "/").strip().lower() == normalized:
                return candidate
        basename = PurePosixPath(normalized).name
        for candidate in tuple(self.texture_entries_by_basename.get(basename, ()) or ()):
            if str(getattr(candidate, "path", "") or "").replace("\\", "/").strip().lower() == normalized:
                return candidate
        candidates = tuple(self.texture_entries_by_basename.get(basename, ()) or ())
        return candidates[0] if candidates else None

    def _native_preview_core_manifest_metadata(
        self,
        package_path: str,
    ) -> Tuple[Tuple[ArchiveModelTextureReference, ...], Optional[AssetFamilyGraph], Tuple[str, ...], int]:
        lines: List[str] = []
        package_dir = Path(str(package_path or ""))
        manifest_path = package_dir / "manifest.json"
        if not manifest_path.is_file():
            return (), None, ("Preview Core manifest metadata is missing; the decode package cannot be converted.",), 0
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return (), None, (f"Native manifest metadata read failed: {exc}",), 0
        schema_version = int(manifest.get("schema_version") or 0)
        asset_payload = manifest.get("asset_family")
        if not isinstance(asset_payload, dict):
            return (), None, ("Preview Core manifest has no asset_family payload; the decode package cannot be converted.",), schema_version

        source_entry = self.entry
        root_path = str(asset_payload.get("root_path") or getattr(source_entry, "path", "") or "").replace("\\", "/")
        family_key = str(asset_payload.get("family_key") or PurePosixPath(root_path).stem)
        summary = str(asset_payload.get("summary") or "").strip()

        references: List[ArchiveModelTextureReference] = []
        for item in list(asset_payload.get("references") or ()):
            if not isinstance(item, dict):
                continue
            resolved_path = str(item.get("resolved_archive_path") or item.get("path") or "").replace("\\", "/").strip()
            reference_name = str(item.get("reference_name") or PurePosixPath(resolved_path).name or "").strip()
            if not resolved_path and not reference_name:
                continue
            resolved_entry = self._archive_entry_for_native_asset_path(resolved_path)
            references.append(
                ArchiveModelTextureReference(
                    reference_name=reference_name or resolved_path,
                    material_name=str(item.get("material_name") or ""),
                    semantic_label=str(item.get("semantic_label") or ""),
                    semantic_hint=str(item.get("semantic_hint") or ""),
                    sidecar_parameter_name=str(item.get("sidecar_parameter_name") or ""),
                    sidecar_kind=str(item.get("sidecar_kind") or ""),
                    shader_family=str(item.get("shader_family") or ""),
                    texture_role=str(item.get("texture_role") or ""),
                    resolution_status=str(item.get("resolution_status") or ("resolved" if resolved_entry is not None else "missing")),
                    resolved_archive_path=resolved_path,
                    resolved_package_label=str(item.get("resolved_package_label") or getattr(resolved_entry, "package_label", "") or ""),
                    resolved_entry=resolved_entry,
                    usage_count=1,
                    reference_kind=str(item.get("reference_kind") or "metadata"),
                    relation_group=str(item.get("relation_group") or "Metadata / Other"),
                    relation_reason=str(item.get("relation_reason") or "Recovered by native preview-core."),
                    relation_confidence=str(item.get("relation_confidence") or RelationConfidence.DERIVED_SAME_STEM.value),
                    source_table=str(item.get("source_table") or ""),
                    source_field=str(item.get("source_field") or ""),
                )
            )

        member_rows: List[AssetFamilyMember] = []
        grouped_paths: Dict[str, List[str]] = defaultdict(list)
        members: List[str] = []
        seen_members: set[str] = set()
        for item in list(asset_payload.get("member_rows") or ()):
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").replace("\\", "/").strip()
            display_name = str(item.get("display_name") or PurePosixPath(path).name or "").strip()
            if not path and not display_name:
                continue
            resolved_entry = self._archive_entry_for_native_asset_path(path)
            row = AssetFamilyMember(
                group=str(item.get("group") or "Other"),
                role=str(item.get("role") or "Related File"),
                display_name=display_name,
                path=path,
                status=str(item.get("status") or "Resolved"),
                confidence=str(item.get("confidence") or item.get("evidence") or "Hint"),
                source_evidence=str(item.get("evidence") or item.get("confidence") or "Hint"),
                include_policy=str(item.get("include_policy") or "manual"),
                reason=str(item.get("reason") or "Recovered by native preview-core."),
                warning=str(item.get("warning") or ""),
                resolved_entry=resolved_entry,
                source_table=str(item.get("source_table") or ""),
                source_field=str(item.get("source_field") or ""),
            )
            member_rows.append(row)
            if path and path.casefold() not in seen_members:
                seen_members.add(path.casefold())
                members.append(path)
            if path:
                grouped_paths[row.group].append(path)

        relations: List[AssetRelation] = []
        for reference in references:
            relations.append(
                AssetRelation(
                    source_path=root_path,
                    target_path=reference.resolved_archive_path or reference.reference_name,
                    relation_kind=reference.reference_kind,
                    confidence=reference.relation_confidence,
                    role_label=reference.semantic_label,
                    status=reference.resolution_status,
                    source_evidence=reference.relation_reason,
                    include_policy="required" if reference.resolution_status == "resolved" else "manual",
                    reason=reference.relation_reason,
                    source_entry=source_entry,
                    target_entry=reference.resolved_entry,
                    semantic_label=reference.semantic_label,
                    semantic_hint=reference.semantic_hint,
                    sidecar_parameter_name=reference.sidecar_parameter_name,
                    material_name=reference.material_name,
                    package_label=reference.resolved_package_label,
                    source_table=reference.source_table,
                    source_field=reference.source_field,
                )
            )

        graph = AssetFamilyGraph(
            root_path=root_path,
            family_key=family_key,
            members=tuple(members),
            member_rows=tuple(member_rows),
            relations=tuple(relations),
            attachment_evidence=(),
            grouped_paths={key: tuple(value) for key, value in grouped_paths.items()},
            summary=summary,
        )
        if isinstance(source_entry, ArchiveEntry):
            python_graph = build_archive_asset_family_graph(source_entry, tuple(references))
            graph.attachment_evidence = tuple(getattr(python_graph, "attachment_evidence", ()) or ())
        lines.append(
            f"Native Asset Family: schema=v{schema_version}; rows={len(member_rows):,}; references={len(references):,}; source=native-core."
        )
        return tuple(references), graph, tuple(lines), schema_version

    @staticmethod
    def _native_preview_core_shader_fidelity_lines(package_path: str) -> Tuple[str, ...]:
        package_dir = Path(str(package_path or ""))
        manifest_path = package_dir / "manifest.json"
        if not manifest_path.is_file():
            return ()
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return ()
        if not isinstance(manifest, Mapping):
            return ()
        status = manifest.get("shader_asset_fidelity_status")
        if not isinstance(status, Mapping):
            return ()
        summary = [
            str(line or "").strip()
            for line in tuple(status.get("ui_summary", ()) or ())
            if str(line or "").strip()
        ]
        if not summary:
            return ()
        lines = ["Shader Fidelity: " + summary[0]]
        lines.extend(f"Shader Fidelity: {line}" for line in summary[1:5])
        return tuple(lines)

    def _native_preview_core_result(
        self,
        native_attempt: NativePreviewCoreAttempt,
        timings: Mapping[str, float],
    ) -> ArchivePreviewResult:
        entry = self.entry
        cache_root = (
            getattr(self, "native_preview_package_cache_root", None)
            or self.native_preview_core_cache_root
        )
        if cache_root is None:
            return self._native_preview_core_failure_result(
                NativePreviewCoreAttempt(
                    status="error",
                    fallback_reason="Preview cache root unavailable",
                    diagnostics=dict(native_attempt.diagnostics),
                    elapsed_ms=native_attempt.elapsed_ms,
                ),
                timings,
            )
        rust_started_at = time.perf_counter()

        def fast_package_ready(rust_package) -> None:
            if self.stop_event.is_set():
                return
            fast_timings = dict(timings)
            rust_elapsed = max(0.0, time.perf_counter() - rust_started_at)
            fast_timings["rust_preview_direct_s"] = rust_elapsed
            fast_timings["progressive_fast_s"] = max(
                0.0,
                float(fast_timings.get("native_preview_core_s", 0.0)) + rust_elapsed,
            )
            payload = self._native_preview_core_package_result(
                native_attempt,
                fast_timings,
                rust_package,
                quality_tier="fast",
                material_quality="direct",
            )
            if not self.stop_event.is_set():
                self._emit_archive_preview_result(payload)

        progressive_callback = (
            fast_package_ready
            if bool(getattr(self, "progressive_material_preview", False))
            and bool(getattr(self.render_settings, "use_textures_by_default", False))
            and not native_attempt.diagnostics.get("texture_preparation_error")
            and getattr(self, "static_thumbnail_size", None) is None
            else None
        )
        try:
            rust_package = build_or_lookup_rust_preview_package(
                native_attempt.package_path,
                cache_root=Path(cache_root),
                archive_identity=(
                    str(self.native_preview_package_cache_key or "").strip()
                    or str(getattr(entry, "path", "") or native_attempt.package_path)
                ),
                sidecar_generation=self.sidecar_generation,
                cache_mode=self.native_preview_package_cache_mode,
                max_bytes=self.native_preview_package_cache_max_bytes,
                target_bytes=self.native_preview_package_cache_target_bytes,
                cancelled=self.stop_event.is_set,
                metadata={
                    "entry_path": str(getattr(entry, "path", "") or ""),
                    "native_preview_core_package": native_attempt.package_path,
                },
                fast_package_ready=progressive_callback,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            diagnostics = dict(native_attempt.diagnostics)
            diagnostics["rust_preview_package_error"] = str(exc)
            return self._native_preview_core_failure_result(
                NativePreviewCoreAttempt(
                    status="error",
                    fallback_reason=f"canonical preview package generation failed: {exc}",
                    diagnostics=diagnostics,
                    elapsed_ms=native_attempt.elapsed_ms,
                ),
                timings,
            )
        full_timings = dict(timings)
        rust_elapsed = max(0.0, time.perf_counter() - rust_started_at)
        full_timings["rust_preview_full_s"] = rust_elapsed
        full_timings["progressive_full_s"] = max(
            0.0,
            float(full_timings.get("native_preview_core_s", 0.0)) + rust_elapsed,
        )
        return self._native_preview_core_package_result(
            native_attempt,
            full_timings,
            rust_package,
            quality_tier="full",
            material_quality="full",
        )

    def _native_preview_core_package_result(
        self,
        native_attempt: NativePreviewCoreAttempt,
        timings: Mapping[str, float],
        rust_package,
        *,
        quality_tier: str,
        material_quality: str,
    ) -> ArchivePreviewResult:
        entry = self.entry
        metadata_summary = build_archive_entry_metadata_summary(entry) if entry is not None else "Native preview"
        model_texture_references, asset_family_graph, metadata_lines, native_schema_version = (
            self._native_preview_core_manifest_metadata(native_attempt.package_path)
        )
        diagnostics = dict(native_attempt.diagnostics)
        if diagnostics.get("texture_preparation_error"):
            material_quality = "geometry"
        diagnostics["rust_preview_package_path"] = str(rust_package.package_dir)
        diagnostics["rust_preview_material_quality"] = str(material_quality)
        notes = tuple(str(note) for note in tuple(diagnostics.get("notes", ()) or ()) if str(note).strip())
        appearance_notes = tuple(
            str(note) for note in tuple(diagnostics.get("character_appearance_notes", ()) or ()) if str(note).strip()
        )
        base_quality_notes = tuple(
            str(note)
            for note in tuple(diagnostics.get("base_quality_notes", ()) or ())
            if str(note).strip()
        )
        selected_texture_examples = tuple(
            str(note)
            for note in tuple(diagnostics.get("selected_texture_examples", ()) or ())
            if str(note).strip()
        )
        rejected_texture_examples = tuple(
            str(note)
            for note in tuple(diagnostics.get("rejected_texture_examples", ()) or ())
            if str(note).strip()
        )
        diagnostic_lines = [
            "Preview Core decoded the archive model for the canonical Preview package.",
            "Preview package source: canonical Preview Core decode",
            f"Preview material tier: {material_quality}",
            native_attempt.diagnostic_line(),
            (
                "Native Material Quality: "
                f"safe={bool(diagnostics.get('material_quality_safe', False))}; "
                f"missing_base={int(diagnostics.get('base_missing_count', 0) or 0)}; "
                f"low_res_base={int(diagnostics.get('base_low_res_count', 0) or 0)}; "
                f"low_confidence_base={int(diagnostics.get('base_low_confidence_count', 0) or 0)}; "
                f"technical_base={int(diagnostics.get('base_technical_count', 0) or 0)}"
            ),
        ]
        variant = diagnostics.get("material_variant")
        if isinstance(variant, Mapping):
            # A PAC opened on its own: which material variant it shows, and which exist.
            shown = int(variant.get("index", 0) or 0)
            available = tuple(variant.get("available", ()) or ())
            listed = ", ".join(str(value) for value in available)
            if variant.get("from_prefab") and (shown or len(available) > 1):
                prefabs = ", ".join(str(name) for name in variant.get("selecting_prefabs", ()) or ())
                diagnostic_lines.append(
                    f"Material variant {shown} is shown, as {prefabs} selects; this model has variants {listed}."
                )
            elif not variant.get("from_prefab") and len(available) > 1:
                # No prefab in view names it, or they disagree (several items).
                diagnostic_lines.append(
                    f"Material variant 0 is shown; this model has variants {listed}. Open the model from its "
                    "item to see that item's colours."
                )
        shader_fidelity_lines = self._native_preview_core_shader_fidelity_lines(native_attempt.package_path)
        if shader_fidelity_lines:
            diagnostic_lines.extend(shader_fidelity_lines)
        if notes:
            diagnostic_lines.append("Native Material Notes: " + "; ".join(notes[:8]))
        if appearance_notes:
            diagnostic_lines.append("Character Appearance: " + "; ".join(appearance_notes[:4]))
        if base_quality_notes:
            diagnostic_lines.append("Native Base Quality Notes: " + "; ".join(base_quality_notes[:8]))
        if selected_texture_examples:
            diagnostic_lines.append("Native Selected Textures: " + "; ".join(selected_texture_examples[:8]))
        if rejected_texture_examples:
            diagnostic_lines.append("Native Rejected Texture Candidates: " + "; ".join(rejected_texture_examples[:8]))
        if metadata_lines:
            diagnostic_lines.extend(metadata_lines)
        detail_text = "\n".join(
            part
            for part in diagnostic_lines
            if part
        )
        return with_preview_material_warning(ArchivePreviewResult(
            status="ok",
            title=entry.basename if entry is not None else "Native Preview",
            metadata_summary=metadata_summary,
            detail_text=detail_text,
            quality_tier=quality_tier,
            timings=dict(timings),
            preview_model=None,
            model_texture_references=model_texture_references,
            asset_family_graph=asset_family_graph,
            dotnet_preview_package_path=str(rust_package.package_dir),
            native_preview_diagnostics=diagnostics,
            preferred_view="model",
            sidecar_generation=self.sidecar_generation,
        ))

    def _native_preview_core_failure_result(
        self,
        native_attempt: NativePreviewCoreAttempt,
        timings: Mapping[str, float],
    ) -> ArchivePreviewResult:
        entry = self.entry
        metadata_summary = build_archive_entry_metadata_summary(entry) if entry is not None else "Native preview"
        reason = str(
            getattr(native_attempt, "fallback_reason", "")
            or "native Preview Core did not produce a Preview package"
        )
        diagnostics = dict(getattr(native_attempt, "diagnostics", {}) or {})
        file_error = diagnostics.get("file_error")
        file_kind = str(file_error.get("kind", "")) if isinstance(file_error, Mapping) else ""
        guidance = {
            "missing": "A required file is missing. Refresh the archive catalogue and select the model again.",
            "access_denied": "Access was denied. Check permissions for the workspace and source files.",
            "path_too_long": "A file path is too long. Use a shorter app or workspace location.",
            "invalid_path": "A file path is invalid. Check the workspace and source locations.",
        }.get(file_kind, "Select the model again to retry.")
        stalled = bool(getattr(native_attempt, "stalled", False))
        stall_message = ""
        if stalled:
            storage_info = describe_storage_location(
                getattr(entry, "package_path", None)
                or getattr(self, "native_preview_core_package_root", None)
            )
            stall_stage = str(getattr(native_attempt, "stalled_stage", "") or "")
            stall_kind = str(getattr(native_attempt, "stall_kind", "") or "inactivity")
            elapsed_seconds = max(
                0.0, float(getattr(native_attempt, "elapsed_ms", 0.0) or 0.0) / 1000.0
            )
            stall_message = format_helper_stall_message(
                stage=stall_stage,
                stall_kind=stall_kind,
                elapsed_seconds=elapsed_seconds,
                storage_info=storage_info,
            )
            diagnostics["recoverable_stall"] = True
            diagnostics["stalled_stage"] = stall_stage
            diagnostics["stall_kind"] = stall_kind
            diagnostics["stall_message"] = stall_message
            guidance = stall_message
        detail_text = "\n".join(
            part
            for part in (
                stall_message or "Preview Core did not produce a canonical Preview package.",
                "" if stall_message else guidance,
                native_attempt.diagnostic_line(),
                f"Native failure reason: {reason}",
            )
            if part
        )
        diagnostics.setdefault("fallback_reason", reason)
        return ArchivePreviewResult(
            status="error",
            title=entry.basename if entry is not None else "Native Preview",
            metadata_summary=metadata_summary,
            detail_text=detail_text,
            timings=dict(timings),
            preview_model=None,
            native_preview_diagnostics=diagnostics,
            preferred_view="details",
            sidecar_generation=self.sidecar_generation,
        )

    @staticmethod
    def _attach_native_preview_core_note(
        payload: ArchivePreviewResult,
        native_attempt: NativePreviewCoreAttempt,
    ) -> ArchivePreviewResult:
        note = native_attempt.diagnostic_line()
        if not note:
            return payload
        detail_text = str(getattr(payload, "detail_text", "") or "")
        if note in detail_text:
            return payload
        updated_detail = f"{detail_text.rstrip()}\n\n{note}".strip()
        diagnostics = dict(getattr(payload, "native_preview_diagnostics", {}) or {})
        diagnostics.update(native_attempt.diagnostics)
        diagnostics.setdefault("fallback_reason", native_attempt.fallback_reason)
        return dataclasses.replace(
            payload,
            detail_text=updated_detail,
            native_preview_diagnostics=diagnostics,
        )


__all__ = ["ArchivePreviewNativeMixin", "NATIVE_PREVIEW_CORE_MODEL_EXTENSIONS"]
