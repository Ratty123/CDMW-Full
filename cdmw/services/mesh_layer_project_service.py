"""Atomic native-binary persistence for Mesh Editor geometry layers."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import uuid4

from cdmw.core.filesystem import filesystem_path
from cdmw.core.helper_progress import (
    HELPER_INACTIVITY_TIMEOUT_SECONDS,
    HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.modding.mesh_native_core import (
    _mesh_snapshot_metadata,
    _native_submesh_snapshot_item,
    _submesh_snapshot_metadata,
    export_native_mesh_editor_session_snapshot,
    restore_native_mesh_submesh_snapshot,
)
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.services.atomic_file_service import atomic_write_text
from cdmw.services.mesh_archive_refit import (
    load_archive_refit_context, load_archive_refit_materials, refit_replacement_garment,
    save_archive_refit_context, save_archive_refit_materials,
)


MESH_LAYER_PROJECT_FORMAT = "mesh_layer_project_v1"
MESH_LAYER_GENERATION_FORMAT = "mesh_layer_generation_v1"
MESH_REPLACEMENT_PROJECT_FORMAT = "mesh_layer_project_v2"
MESH_REPLACEMENT_GENERATION_FORMAT = "mesh_layer_generation_v2"
MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT = "mesh_layer_project_v3"
MESH_EXPERIMENTAL_REPLACEMENT_GENERATION_FORMAT = "mesh_layer_generation_v3"
MESH_LEGACY_HAIR_PROJECT_FORMAT = "mesh_layer_project_v4"
MESH_LEGACY_HAIR_GENERATION_FORMAT = "mesh_layer_generation_v4"
MESH_HAIR_PROJECT_FORMAT = "mesh_layer_project_v5"
MESH_HAIR_GENERATION_FORMAT = "mesh_layer_generation_v5"
MESH_CLOTH_PROJECT_FORMAT = "mesh_layer_project_v6"
MESH_CLOTH_GENERATION_FORMAT = "mesh_layer_generation_v6"
MESH_JIGGLE_PROJECT_FORMAT = "mesh_layer_project_v7"
MESH_JIGGLE_GENERATION_FORMAT = "mesh_layer_generation_v7"
MESH_MORPH_PROJECT_FORMAT = "mesh_layer_project_v8"
MESH_MORPH_GENERATION_FORMAT = "mesh_layer_generation_v8"


def draft_retains_original_channel_base(payload, original, working):
    """Same-topology channel drafts still need the immutable source bounds.

    Layer/topology projects retain their existing recovered-base behavior.
    Channel operations use the original base for validation and PAC quantization.
    """
    operations = payload.get("edit_operations", ())
    channel_operations = {"replace_positions_same_count", "replace_uv0_same_count",
                          "replace_normals_same_count", "replace_skin_weights_same_count",
                          "replace_tangents_same_count", "translate_vertices", "rotate_vertices",
                          "scale_vertices", "recompute_bounds", "preview_submesh_visibility"}
    return bool(operations and payload.get("requires_edit_operations")
                and all(item.get("operation") in channel_operations for item in operations)
                and len(original.submeshes) == len(working.submeshes)
                and all(len(a.vertices) == len(b.vertices) and a.faces == b.faces
                        for a, b in zip(original.submeshes, working.submeshes)))

_BINARY_OUTPUT_KEYS = (
    ("vertices_output_path", "vertices"),
    ("faces_output_path", "faces"),
    ("source_face_indices_output_path", "source-faces"),
    ("normals_output_path", "normals"),
    ("uvs_output_path", "uvs"),
    ("tangents_output_path", "tangents"),
    ("tangent_signs_output_path", "tangent-signs"),
    ("bone_counts_output_path", "bone-counts"),
    ("bone_indices_output_path", "bone-indices"),
    ("bone_weights_output_path", "bone-weights"),
    ("source_vertex_map_output_path", "source-vertex-map"),
    ("source_vertex_offsets_output_path", "source-vertex-offsets"),
)

_LINEAGE_OUTPUT_KEYS = (
    ("vertex_origin_offsets_output_path", "vertex-origin-offsets"),
    ("vertex_origin_parents_output_path", "vertex-origin-parents"),
    ("vertex_origin_weights_output_path", "vertex-origin-weights"),
)


def _lineage_part_indices(mesh: ParsedMesh, source_mesh: ParsedMesh | None) -> frozenset[int]:
    """The parts whose vertices the mesh core can trace back to the game's file.

    A continued draft needs that to be written the way it was before it closed.
    The core starts counting at the part it was given, so for a split, joined or
    imported part it names vertices of that part, not of the file.
    """

    known = set()
    for index, (part, original) in enumerate(zip(mesh.submeshes, () if source_mesh is None else source_mesh.submeshes)):
        if part.source_descriptor_offset != original.source_descriptor_offset:
            continue
        provenance = getattr(part, "topology_provenance", None)
        if provenance is None:
            if (len(part.vertices) == len(original.vertices) and part.faces == original.faces
                    and list(part.source_vertex_offsets) == list(original.source_vertex_offsets)):
                known.add(index)
        elif (provenance.original_vertex_count == len(original.vertices)
                and provenance.original_face_count == len(original.faces)):
            known.add(index)
    return frozenset(known)


def discover_mesh_layer_project_context(mesh: ParsedMesh) -> dict[str, object]:
    """Read compatible Modify Original v1 metadata beside an imported clone."""

    source_path = Path(str(getattr(mesh, "path", "") or "")).expanduser()
    manifest_path = source_path.parent / "modify_original_workspace.json"
    if not filesystem_path(manifest_path).is_file():
        return {}
    try:
        payload = json.loads(filesystem_path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, Mapping) or payload.get("format") != "cdmw_modify_original_workspace_v1":
        return {}
    source_hash = str(payload.get("source_asset_sha256") or "").strip().lower()
    raw_project = str(payload.get("mesh_layer_project") or "").strip()
    project_path = (
        Path(raw_project).expanduser()
        if raw_project
        else manifest_path.parent / "mesh_layers" / "mesh_layer_project.json"
    )
    if not project_path.is_absolute():
        project_path = manifest_path.parent / project_path
    return {
        "manifest_path": manifest_path.resolve(),
        "project_path": project_path.resolve(),
        "source_asset_sha256": source_hash,
        "workspace_mode": str(payload.get("workspace_mode") or ""),
    }


def save_mesh_layer_project(
    *,
    session_id: str,
    mesh: ParsedMesh,
    project_path: Path,
    source_asset_sha256: str,
    layers: Sequence[Mapping[str, object]],
    active_layer_id: str,
    copy_counter: int,
    mesh_revision: int,
    layer_revision: int,
    object_transform: Mapping[str, object] | None = None,
    workspace_manifest_path: Path | None = None,
    promote_persistent_draft: bool = False,
    stop_event: threading.Event | None = None,
    archive_refit_context: object | None = None,
    replacement_state: object | None = None,
    hair_state: object | None = None,
    edit_operations: Sequence[object] = (),
    requires_edit_operations: bool = False,
    morph_payload: Mapping[str, object] | None = None,
    viewport_hidden_parts: Sequence[int] = (),
    prune_superseded: bool = True,
    publish: bool = True,
    source_mesh: ParsedMesh | None = None,
) -> dict[str, object]:
    """Write one complete generation, then atomically point the project at it.

    With ``prune_superseded`` False older generations stay for the history
    journal (P14), which prunes them itself. With ``publish`` False the
    generation is written but the project keeps pointing where it did (a Mesh
    Editor state that was not finished yet); the returned descriptor then names
    it as ``current_generation`` without having been written. ``source_mesh`` is
    the game's file as it was read, when the session has it.
    """

    stop = stop_event or threading.Event()
    source_hash = str(source_asset_sha256 or "").strip().lower()
    if len(source_hash) != 64:
        raise ValueError("Mesh layer project requires the exact source asset SHA-256")
    target = Path(project_path).expanduser().resolve()
    project_root = target.parent
    filesystem_path(project_root).mkdir(parents=True, exist_ok=True)
    generation_name = f"generation-{time.time_ns()}-{uuid4().hex[:8]}"
    generation_dir = project_root / generation_name
    filesystem_path(generation_dir).mkdir(parents=False, exist_ok=False)

    raise_if_cancelled(stop, "Mesh layer autosave cancelled.")
    summary = export_native_mesh_editor_session_snapshot(
        session_id,
        stop_event=stop,
        timeout_seconds=30.0,
        inactivity_timeout_seconds=HELPER_INACTIVITY_TIMEOUT_SECONDS,
        max_total_timeout_seconds=HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        emit_progress=True,
    )
    raw_summary_items = summary.get("submeshes") if isinstance(summary, Mapping) else None
    if not isinstance(raw_summary_items, list):
        raise RuntimeError("Native Mesh Editor did not return a snapshot summary")
    # Replacement and hair output find their vertices by the donor record instead.
    lineage = (_lineage_part_indices(mesh, source_mesh)
               if replacement_state is None and hair_state is None else frozenset())
    summary_by_index: dict[int, Mapping[str, object]] = {}
    requests: list[dict[str, object]] = []
    for raw_item in raw_summary_items:
        if not isinstance(raw_item, Mapping):
            raise RuntimeError("Native Mesh Editor returned malformed snapshot metadata")
        index = _non_negative_int(raw_item.get("index"))
        if index is None:
            raise RuntimeError("Native Mesh Editor snapshot omitted a submesh index")
        summary_by_index[index] = raw_item
        request: dict[str, object] = {"index": index}
        for key, suffix in _BINARY_OUTPUT_KEYS + (_LINEAGE_OUTPUT_KEYS if index in lineage else ()):
            request[key] = str(generation_dir / f"submesh-{index:05d}-{suffix}.bin")
        requests.append(request)
    raise_if_cancelled(stop, "Mesh layer autosave cancelled.")
    report = export_native_mesh_editor_session_snapshot(
        session_id,
        requests,
        stop_event=stop,
        timeout_seconds=60.0,
        inactivity_timeout_seconds=HELPER_INACTIVITY_TIMEOUT_SECONDS,
        max_total_timeout_seconds=HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        emit_progress=True,
    )
    raw_items = report.get("submeshes") if isinstance(report, Mapping) else None
    if not isinstance(raw_items, list) or len(raw_items) != len(summary_by_index):
        raise RuntimeError("Native Mesh Editor returned an incomplete snapshot generation")

    replacement_indices = {}
    garment = refit_replacement_garment(archive_refit_context)
    if replacement_state is not None or garment is not None:
        from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, bound_part_indices
        replacement_mesh = garment.source.mesh if garment is not None else mesh
        replacement_indices = bound_part_indices(
            replacement_mesh, garment.source.replacement_state if garment is not None else replacement_state)
    garment_indices = set(garment.part_indices) if garment is not None else set()
    snapshot_items: list[dict[str, object]] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, Mapping):
            raise RuntimeError("Native Mesh Editor returned malformed snapshot payloads")
        index = _non_negative_int(raw_item.get("index"))
        summary_item = summary_by_index.get(index if index is not None else -1)
        if index is None or summary_item is None:
            raise RuntimeError("Native Mesh Editor snapshot payload did not match its summary")
        vertex_count = _non_negative_int(summary_item.get("vertex_count"))
        face_count = _non_negative_int(summary_item.get("face_count"))
        if vertex_count is None or face_count is None:
            raise RuntimeError("Native Mesh Editor snapshot counts were missing")
        metadata: dict[str, object] = {}
        from cdmw.services.mesh_asset_context import is_item_set, ASSET_ATTRIBUTE, ORIGIN_ATTRIBUTE
        if is_item_set(archive_refit_context):
            attrs = dict(summary_item.get("extra_attrs") or {})
            asset = next((item for item in archive_refit_context.assets if item.asset_id == attrs.get(ASSET_ATTRIBUTE)), None)
            origin = next((part for i, part in enumerate(asset.source.mesh.submeshes)
                           if asset.source_part_id(i) == attrs.get(ORIGIN_ATTRIBUTE)), None) if asset else None
            if origin is None:
                raise RuntimeError("Item set draft snapshot lost its source identity")
            metadata = _submesh_snapshot_metadata(origin)
        elif replacement_state is not None or index in garment_indices:
            # Native summaries carry live geometry/material identity, but omit
            # the immutable PAC record layout. Match that metadata by part ID,
            # since native and Python part orders need not agree.
            identity = dict(summary_item.get("extra_attrs") or {}).get(PART_ID_ATTRIBUTE)
            if identity not in replacement_indices:
                raise RuntimeError("Replacement draft snapshot lost its part identity")
            metadata = _submesh_snapshot_metadata(replacement_mesh.submeshes[replacement_indices[identity]])
        elif edit_operations and index < len(mesh.submeshes):
            part = mesh.submeshes[index]
            # Only add immutable layout metadata when the resident summary
            # agrees with the current host part. Native topology may be newer.
            if (vertex_count == len(part.vertices) and face_count == len(part.faces)
                    and str(summary_item.get("name") or "") == part.name
                    and str(summary_item.get("material") or "") == part.material):
                metadata = _submesh_snapshot_metadata(part)
        metadata.update({
            "name": str(summary_item.get("name") or ""),
            "material": str(summary_item.get("material") or ""),
            "texture": str(summary_item.get("texture") or ""),
        })
        if isinstance(summary_item.get("extra_attrs"), Mapping):
            metadata["extra_attrs"] = dict(summary_item["extra_attrs"])
        snapshot_item = _native_submesh_snapshot_item(
            raw_item,
            metadata=metadata,
            expected_vertices=vertex_count,
            expected_faces=face_count,
        )
        if snapshot_item is None:
            raise RuntimeError(f"Native Mesh Editor snapshot payload failed validation for submesh {index}")
        snapshot_items.append(snapshot_item)

    persisted_snapshot = _persisted_snapshot_payload(
        {
            "kind": "native_submesh_snapshot",
            "mesh": _mesh_snapshot_metadata(mesh),
            "submeshes": sorted(snapshot_items, key=lambda item: int(item["index"])),
        },
        project_root,
        stop,
    )
    from cdmw.services.mesh_replacement_draft import save_replacement_state
    experimental = replacement_state is not None and replacement_state.neutral_appearance is not None
    cloth = replacement_state is not None and any(part.cloth is not None for part in replacement_state.parts)
    jiggle = replacement_state is not None and any(part.jiggle is not None for part in replacement_state.parts)
    generation_payload = {
        "format": (MESH_JIGGLE_GENERATION_FORMAT if jiggle else
                   MESH_CLOTH_GENERATION_FORMAT if cloth else
                   MESH_HAIR_GENERATION_FORMAT if hair_state is not None else
                   MESH_EXPERIMENTAL_REPLACEMENT_GENERATION_FORMAT if experimental else
                   MESH_REPLACEMENT_GENERATION_FORMAT if replacement_state is not None else MESH_LAYER_GENERATION_FORMAT),
        "source_asset_sha256": source_hash,
        "created_at": time.time(),
        "mesh_revision": int(mesh_revision),
        "layer_revision": int(layer_revision),
        "active_layer_id": str(active_layer_id or "base"),
        "copy_counter": max(0, int(copy_counter)),
        "layers": [dict(layer) for layer in layers],
        "object_transform": dict(object_transform or {}),
        "snapshot": persisted_snapshot,
        "archive_refit": save_archive_refit_context(archive_refit_context, project_root, stop, generation_dir=generation_dir),
    }
    if viewport_hidden_parts:
        generation_payload["viewport"] = {"hidden_parts": sorted({int(index) for index in viewport_hidden_parts})}
    if edit_operations or requires_edit_operations:
        from cdmw.domain.mesh.operations import mesh_edit_operations_from_dicts, mesh_edit_operations_to_dicts
        generation_payload["edit_operations"] = mesh_edit_operations_to_dicts(mesh_edit_operations_from_dicts(edit_operations))
        generation_payload["requires_edit_operations"] = bool(requires_edit_operations)
    if archive_refit_context is not None:
        generation_payload["archive_refit_material_files"] = save_archive_refit_materials(
            persisted_snapshot, project_root, stop,
        )
    if replacement_state is not None:
        generation_payload["replacement"] = save_replacement_state(replacement_state, project_root, generation_dir, stop)
    if hair_state is not None:
        from cdmw.domain.mesh.hair import hair_state_from_payload
        generation_payload["hair"] = hair_state_from_payload(hair_state.payload).payload
        if archive_refit_context is None:
            generation_payload["archive_refit_material_files"] = save_archive_refit_materials(
                persisted_snapshot, project_root, stop,
            )
    if morph_payload is not None:
        from cdmw.services.mesh_morph_draft import persist_morph_draft
        generation_payload["morph"] = persist_morph_draft(morph_payload, generation_dir, project_root)
        generation_payload["content_format"] = generation_payload["format"]
        generation_payload["format"] = MESH_MORPH_GENERATION_FORMAT
    generation_manifest = generation_dir / "generation.json"
    atomic_write_text(generation_manifest, json.dumps(generation_payload, indent=2, sort_keys=True))
    generation_sha256 = _sha256_file(generation_manifest)

    previous_generation = ""
    previous_generation_manifest_sha256 = ""
    if filesystem_path(target).is_file():
        try:
            previous = json.loads(filesystem_path(target).read_text(encoding="utf-8"))
            if isinstance(previous, Mapping) and previous.get("format") in {MESH_LAYER_PROJECT_FORMAT, MESH_REPLACEMENT_PROJECT_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT, MESH_HAIR_PROJECT_FORMAT, MESH_LEGACY_HAIR_PROJECT_FORMAT, MESH_CLOTH_PROJECT_FORMAT, MESH_JIGGLE_PROJECT_FORMAT, MESH_MORPH_PROJECT_FORMAT}:
                previous_generation = str(previous.get("current_generation") or "")
                previous_generation_manifest_sha256 = str(
                    previous.get("current_generation_manifest_sha256") or ""
                ).strip().lower()
        except (OSError, ValueError):
            previous_generation = ""
            previous_generation_manifest_sha256 = ""
    descriptor = {
        "format": (MESH_JIGGLE_PROJECT_FORMAT if jiggle else
                   MESH_CLOTH_PROJECT_FORMAT if cloth else
                   MESH_HAIR_PROJECT_FORMAT if hair_state is not None else
                   MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT if experimental else
                   MESH_REPLACEMENT_PROJECT_FORMAT if replacement_state is not None else MESH_LAYER_PROJECT_FORMAT),
        "source_asset_sha256": source_hash,
        "current_generation": generation_name,
        "current_generation_manifest_sha256": generation_sha256,
        "previous_generation": previous_generation,
        "previous_generation_manifest_sha256": previous_generation_manifest_sha256,
        "saved_at": time.time(),
    }
    if morph_payload is not None:
        descriptor["format"] = MESH_MORPH_PROJECT_FORMAT
    raise_if_cancelled(stop, "Mesh layer autosave cancelled.")
    if not publish:
        return descriptor
    atomic_write_text(target, json.dumps(descriptor, indent=2, sort_keys=True))
    if prune_superseded:
        _prune_superseded_generations(project_root, previous_generation)
    if workspace_manifest_path is not None:
        _update_modify_original_manifest(
            workspace_manifest_path,
            project_path=target,
            source_asset_sha256=source_hash,
            promote_persistent_draft=promote_persistent_draft,
        )
    return descriptor


def load_mesh_layer_project(
    mesh: ParsedMesh,
    project_path: Path,
    *,
    expected_source_asset_sha256: str,
    stop_event: threading.Event | None = None,
    generation: tuple[str, str] | None = None,
) -> dict[str, object] | None:
    """Restore the newest valid exact-fingerprint generation, then its fallback.

    ``generation`` (a name and its ``generation.json`` SHA-256) restores that one
    generation instead, as a history journal step does (P14).
    """

    stop = stop_event or threading.Event()
    target = Path(project_path).expanduser().resolve()
    if generation is not None:
        # One named generation: it says what it holds itself. The project may
        # point elsewhere (an unfinished editor state) or not exist yet.
        manifest = (target.parent / str(generation[0] or "")).resolve() / "generation.json"
        if target.parent.resolve() not in manifest.parents:
            raise ValueError("Layer generation path escapes the project")
        raw_generation = json.loads(filesystem_path(manifest).read_text(encoding="utf-8"))
        if not isinstance(raw_generation, Mapping):
            raise ValueError("unsupported layer generation")
        descriptor = {
            "format": str(raw_generation.get("format") or "").replace("_generation_", "_project_"),
            "source_asset_sha256": raw_generation.get("source_asset_sha256"),
        }
    elif not filesystem_path(target).is_file():
        return None
    else:
        descriptor = json.loads(filesystem_path(target).read_text(encoding="utf-8"))
    if not isinstance(descriptor, Mapping) or descriptor.get("format") not in {MESH_LAYER_PROJECT_FORMAT, MESH_REPLACEMENT_PROJECT_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT, MESH_HAIR_PROJECT_FORMAT, MESH_LEGACY_HAIR_PROJECT_FORMAT, MESH_CLOTH_PROJECT_FORMAT, MESH_JIGGLE_PROJECT_FORMAT, MESH_MORPH_PROJECT_FORMAT}:
        raise ValueError("Unsupported Mesh Editor layer project descriptor")
    expected_hash = str(expected_source_asset_sha256 or "").strip().lower()
    stored_hash = str(descriptor.get("source_asset_sha256") or "").strip().lower()
    if not expected_hash or stored_hash != expected_hash:
        raise ValueError("Mesh Editor layer project source fingerprint does not match this asset")
    candidates = (
        (
            str(descriptor.get("current_generation") or ""),
            str(descriptor.get("current_generation_manifest_sha256") or "").strip().lower(),
        ),
        (
            str(descriptor.get("previous_generation") or ""),
            str(descriptor.get("previous_generation_manifest_sha256") or "").strip().lower(),
        ),
    ) if generation is None else ((str(generation[0] or ""), str(generation[1] or "").strip().lower()),)
    failures: list[str] = []
    seen: set[str] = set()
    for generation_name, expected_manifest_sha256 in candidates:
        if not generation_name or generation_name in seen:
            continue
        seen.add(generation_name)
        raise_if_cancelled(stop, "Mesh layer project load cancelled.")
        try:
            payload = _load_generation(
                target.parent,
                generation_name,
                stored_hash,
                expected_manifest_sha256=expected_manifest_sha256,
            )
            load_archive_refit_materials(
                payload["snapshot"], payload.get("archive_refit_material_files"), target.parent, stop,
            )
            if descriptor.get("format") in {MESH_REPLACEMENT_PROJECT_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_PROJECT_FORMAT, MESH_HAIR_PROJECT_FORMAT, MESH_LEGACY_HAIR_PROJECT_FORMAT, MESH_CLOTH_PROJECT_FORMAT, MESH_JIGGLE_PROJECT_FORMAT} and payload.get("format") != descriptor["format"].replace("project", "generation"):
                raise ValueError("A replacement draft cannot fall back to a generation without its output state.")
            snapshot = payload.get("snapshot")
            operations = payload.get("edit_operations", [])
            if (not isinstance(operations, list) or any(not isinstance(item, dict) for item in operations)
                    or type(payload.get("requires_edit_operations", False)) is not bool):
                raise ValueError("Invalid draft channel-operation metadata.")
            # Snapshot decoding and output-state validation can both fail after
            # changing geometry. Publish only a fully accepted generation.
            restore_target = copy.deepcopy(mesh)
            if not isinstance(snapshot, Mapping) or not restore_native_mesh_submesh_snapshot(
                restore_target,
                snapshot,
                stop_event=stop,
                timeout_seconds=None,
            ):
                raise RuntimeError("native snapshot restore failed")
            refit_context = load_archive_refit_context(
                payload.get("archive_refit"), target.parent, restored_mesh=restore_target)
            garment = refit_replacement_garment(refit_context)
            if garment is not None and garment.source.replacement_state.target_sha256 != stored_hash:
                raise ValueError("Refit garment does not match the draft's original game asset.")
            from cdmw.services.mesh_asset_context import is_item_set, item_set_bindings, PART_ATTRIBUTE
            if is_item_set(refit_context):
                item_set_bindings(restore_target, refit_context)
                if not refit_context.excluded_part_ids.issubset({getattr(part, PART_ATTRIBUTE) for part in restore_target.submeshes}):
                    raise ValueError("Item set draft inclusion lost its part identity")
            from cdmw.services.mesh_replacement_draft import load_replacement_state
            from cdmw.domain.mesh.replacement import bound_part_indices
            from cdmw.domain.mesh.hair import hair_state_from_payload
            hair = hair_state_from_payload(payload.get("hair"))
            if payload.get("format") in {MESH_HAIR_GENERATION_FORMAT, MESH_LEGACY_HAIR_GENERATION_FORMAT} and hair is None:
                raise ValueError("Hair draft omitted its authoring state.")
            replacement = load_replacement_state(payload.get("replacement"), target.parent)
            if payload.get("format") in {MESH_REPLACEMENT_GENERATION_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_GENERATION_FORMAT, MESH_HAIR_GENERATION_FORMAT, MESH_LEGACY_HAIR_GENERATION_FORMAT, MESH_CLOTH_GENERATION_FORMAT, MESH_JIGGLE_GENERATION_FORMAT} and replacement is None:
                raise ValueError("Replacement draft omitted its output state.")
            if payload.get("format") == MESH_EXPERIMENTAL_REPLACEMENT_GENERATION_FORMAT and replacement.neutral_appearance is None:
                raise ValueError("Experimental replacement draft omitted its coordinate transform.")
            if payload.get("format") == MESH_CLOTH_GENERATION_FORMAT and not any(part.cloth is not None for part in replacement.parts):
                raise ValueError("Cloth draft omitted its influence settings.")
            if replacement is not None and any(part.cloth is not None for part in replacement.parts) and payload.get("format") not in {MESH_CLOTH_GENERATION_FORMAT, MESH_JIGGLE_GENERATION_FORMAT}:
                raise ValueError("Cloth settings require a cloth-capable draft format.")
            if payload.get("format") == MESH_JIGGLE_GENERATION_FORMAT and not any(part.jiggle is not None for part in replacement.parts):
                raise ValueError("Jiggle draft omitted its settings.")
            if replacement is not None and any(part.jiggle is not None for part in replacement.parts) and payload.get("format") != MESH_JIGGLE_GENERATION_FORMAT:
                raise ValueError("Jiggle settings require a jiggle-capable draft format.")
            if replacement is not None:
                if replacement.target_sha256 != stored_hash or refit_context is not None:
                    raise ValueError("Replacement draft target or workflow does not match.")
                bound_part_indices(restore_target, replacement)
            morph = None
            if descriptor["format"] == MESH_MORPH_PROJECT_FORMAT:
                from cdmw.services.mesh_morph_draft import load_morph_draft
                morph = load_morph_draft(payload.get("morph"), target.parent)
            mesh.__dict__.update(restore_target.__dict__)
            return {**dict(payload), "loaded_generation": generation_name, "archive_refit_context": refit_context,
                    "replacement_state": replacement, "hair_state": hair, "morph_payload": morph}
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append(f"{generation_name}: {exc}")
    raise RuntimeError("No valid Mesh Editor layer-project generation: " + "; ".join(failures))


def publish_generation(project_path: Path, generation: str, manifest_sha256: str) -> dict[str, object]:
    """Point the project at an existing generation, as a history journal step does.

    The generation it pointed at becomes the fallback. Nothing is written into
    the generation itself.
    """

    target = Path(project_path).expanduser().resolve()
    descriptor = json.loads(filesystem_path(target).read_text(encoding="utf-8"))
    if not isinstance(descriptor, Mapping) or not str(descriptor.get("current_generation") or ""):
        raise ValueError("Mesh Editor layer project has no generation to step from")
    updated = dict(descriptor)
    if str(descriptor.get("current_generation")) != generation:
        updated["previous_generation"] = descriptor.get("current_generation")
        updated["previous_generation_manifest_sha256"] = descriptor.get("current_generation_manifest_sha256", "")
    updated["current_generation"] = generation
    updated["current_generation_manifest_sha256"] = str(manifest_sha256 or "").strip().lower()
    updated["saved_at"] = time.time()
    atomic_write_text(target, json.dumps(updated, indent=2, sort_keys=True))
    return updated


def _load_generation(
    project_root: Path,
    generation_name: str,
    source_hash: str,
    *,
    expected_manifest_sha256: str = "",
) -> dict[str, object]:
    generation_dir = (project_root / generation_name).resolve()
    if project_root.resolve() not in generation_dir.parents:
        raise ValueError("Layer generation path escapes the project")
    manifest_path = generation_dir / "generation.json"
    if expected_manifest_sha256 and _sha256_file(manifest_path) != expected_manifest_sha256:
        raise ValueError("layer generation manifest checksum mismatch")
    payload = json.loads(filesystem_path(manifest_path).read_text(encoding="utf-8"))
    if isinstance(payload, dict) and payload.get("format") == MESH_MORPH_GENERATION_FORMAT:
        payload = dict(payload, format=payload.get("content_format"))
        if not isinstance(payload.get("morph"), dict):
            raise ValueError("Morph & Refit generation omitted its runtime state")
    if not isinstance(payload, Mapping) or payload.get("format") not in {MESH_LAYER_GENERATION_FORMAT, MESH_REPLACEMENT_GENERATION_FORMAT, MESH_EXPERIMENTAL_REPLACEMENT_GENERATION_FORMAT, MESH_HAIR_GENERATION_FORMAT, MESH_LEGACY_HAIR_GENERATION_FORMAT, MESH_CLOTH_GENERATION_FORMAT, MESH_JIGGLE_GENERATION_FORMAT}:
        raise ValueError("unsupported layer generation")
    if str(payload.get("source_asset_sha256") or "").strip().lower() != source_hash:
        raise ValueError("layer generation fingerprint mismatch")
    restored = copy.deepcopy(dict(payload))
    snapshot = restored.get("snapshot")
    if not isinstance(snapshot, Mapping):
        raise ValueError("layer generation omitted its native snapshot")
    restored["snapshot"] = _resolved_snapshot_payload(snapshot, project_root)
    return restored


def _persisted_snapshot_payload(
    snapshot: Mapping[str, object],
    project_root: Path,
    stop_event: threading.Event,
) -> dict[str, object]:
    result = copy.deepcopy(dict(snapshot))
    for descriptor in _binary_descriptors(result):
        raise_if_cancelled(stop_event, "Mesh layer autosave cancelled.")
        path = Path(str(descriptor.get("path") or "")).resolve()
        if not filesystem_path(path).is_file() or project_root.resolve() not in path.parents:
            raise RuntimeError(f"Mesh layer snapshot blob is missing or outside the project: {path}")
        descriptor["path"] = path.relative_to(project_root.resolve()).as_posix()
        descriptor["size"] = filesystem_path(path).stat().st_size
        descriptor["sha256"] = _sha256_file(path)
    return result


def _resolved_snapshot_payload(snapshot: Mapping[str, object], project_root: Path) -> dict[str, object]:
    result = copy.deepcopy(dict(snapshot))
    for descriptor in _binary_descriptors(result):
        relative = Path(str(descriptor.get("path") or ""))
        path = (project_root / relative).resolve()
        if project_root.resolve() not in path.parents or not filesystem_path(path).is_file():
            raise RuntimeError(f"Mesh layer snapshot blob is unavailable: {relative}")
        expected_size = _non_negative_int(descriptor.get("size"))
        expected_hash = str(descriptor.get("sha256") or "").strip().lower()
        if expected_size is None or filesystem_path(path).stat().st_size != expected_size or _sha256_file(path) != expected_hash:
            raise RuntimeError(f"Mesh layer snapshot blob checksum failed: {relative}")
        descriptor["path"] = str(path)
    return result


def _binary_descriptors(value: object):
    if isinstance(value, dict):
        if "path" in value and "count" in value and "type" in value:
            yield value
        for child in value.values():
            yield from _binary_descriptors(child)
    elif isinstance(value, list):
        for child in value:
            yield from _binary_descriptors(child)


def _generation_time(name: str) -> int | None:
    parts = str(name or "").split("-")
    if len(parts) != 3 or parts[0] != "generation":
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def _prune_superseded_generations(project_root: Path, previous_generation: str) -> None:
    """Remove generations older than the recovery fallback; restore never reads them."""

    cutoff = _generation_time(previous_generation)
    if cutoff is None:
        return
    for candidate in tuple(filesystem_path(project_root).iterdir()):
        stamp = _generation_time(candidate.name)
        if stamp is None or stamp >= cutoff or not candidate.is_dir() or candidate.is_symlink():
            continue
        shutil.rmtree(candidate, ignore_errors=True)


def _update_modify_original_manifest(
    manifest_path: Path,
    *,
    project_path: Path,
    source_asset_sha256: str,
    promote_persistent_draft: bool,
) -> None:
    from cdmw.services.mesh_saved_work_service import SAVED_WORK_LOCK

    with SAVED_WORK_LOCK:
        _write_modify_original_manifest_update(
            manifest_path,
            project_path=project_path,
            source_asset_sha256=source_asset_sha256,
            promote_persistent_draft=promote_persistent_draft,
        )


def _write_modify_original_manifest_update(
    manifest_path: Path,
    *,
    project_path: Path,
    source_asset_sha256: str,
    promote_persistent_draft: bool,
) -> None:
    target = Path(manifest_path).expanduser().resolve()
    if not filesystem_path(target).is_file():
        return
    payload = json.loads(filesystem_path(target).read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping) or payload.get("format") != "cdmw_modify_original_workspace_v1":
        return
    updated = dict(payload)
    # A relative project keeps the draft valid if the workspace folder moves.
    project = Path(project_path).resolve()
    updated["mesh_layer_project"] = (
        project.relative_to(target.parent).as_posix()
        if target.parent in project.parents
        else str(project)
    )
    updated["source_asset_sha256"] = source_asset_sha256
    updated["updated_at"] = time.time()
    if promote_persistent_draft and str(updated.get("workspace_mode") or "") == "internal_app_session":
        updated["workspace_mode"] = "persistent_app_draft"
    atomic_write_text(target, json.dumps(updated, indent=2, sort_keys=True))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with filesystem_path(path).open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _non_negative_int(value: object) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= 0 else None


__all__ = [
    "MESH_LAYER_GENERATION_FORMAT",
    "MESH_LAYER_PROJECT_FORMAT",
    "discover_mesh_layer_project_context",
    "load_mesh_layer_project",
    "save_mesh_layer_project",
]
