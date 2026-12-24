"""Service layer for Existing Game Materials (.pac_xml transplant and archive lookup)."""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from cdmw.core.pac_xml_material_transplant import (
    PacXmlMaterialInfo,
    assess_slot_dye_compatibility,
    list_pac_xml_materials,
    transplant_pac_xml_materials,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.replacement import ExistingGameMaterialRef, ReplacementFile
from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text
from cdmw.services.mesh_export_materials import _ArchiveLookup, find_model_sidecar_entry


def _norm_path(value: object) -> str:
    return str(value or "").replace("\\", "/").strip("/")


def _norm_key(value: object) -> str:
    return _norm_path(value).casefold()


def _sidecar_path_for_mesh(mesh_path: str) -> str:
    norm = _norm_path(mesh_path)
    if not norm:
        return ""
    low = norm.lower()
    suffix = ".pami" if low.endswith((".pam", ".pamlod")) else ".pac_xml"
    if "/model/" in low:
        idx = low.index("/model/")
        prop = norm[:idx] + "/modelproperty/" + norm[idx + len("/model/"):]
        return str(PurePosixPath(prop).with_suffix(suffix))
    return str(PurePosixPath(norm).with_suffix(suffix))


def _submesh_provenance(submesh: object) -> dict[str, Any] | None:
    inter = getattr(submesh, "interchange_material", None)
    if isinstance(inter, Mapping):
        extras = inter.get("extras")
        if isinstance(extras, Mapping):
            prov = extras.get("cdmw_game_material")
            if isinstance(prov, Mapping) and (prov.get("source_mesh_path") or prov.get("wrapper_name")):
                return dict(prov)
    direct = getattr(submesh, "_cdmw_game_material_provenance", None)
    if isinstance(direct, Mapping) and (direct.get("source_mesh_path") or direct.get("wrapper_name")):
        return dict(direct)
    return None


def inspect_import_material_provenance(
    imported_mesh: object,
    target_mesh_path: str = "",
    target_sidecar_path: str = "",
) -> dict[str, Any]:
    """Inspect imported submeshes for CDMW glTF `cdmw_game_material` provenance and baked previews."""

    target_norm = _norm_key(target_mesh_path)
    detected_by_index: dict[int, ExistingGameMaterialRef] = {}
    has_provenance = False
    has_foreign_provenance = False
    has_baked_preview = False

    for index, submesh in enumerate(getattr(imported_mesh, "submeshes", ()) or ()):
        prov = _submesh_provenance(submesh)
        if prov is None:
            continue
        source_mesh_path = _norm_path(prov.get("source_mesh_path", ""))
        sidecar_path = _norm_path(prov.get("sidecar_path", "")) or _sidecar_path_for_mesh(source_mesh_path)
        wrapper_name = str(
            prov.get("wrapper_name")
            or getattr(submesh, "material", "")
            or getattr(submesh, "name", "")
            or ""
        ).strip()
        if not sidecar_path and target_sidecar_path:
            sidecar_path = _norm_path(target_sidecar_path)
        if not wrapper_name or not sidecar_path:
            continue
        shader = str(prov.get("shader", "") or "").strip()
        baked = bool(prov.get("baked_preview", False))
        stem = PurePosixPath(source_mesh_path or sidecar_path).stem
        label = f"{stem} · {wrapper_name}" if stem else wrapper_name
        detected_by_index[index] = ExistingGameMaterialRef(
            source_mesh_path=source_mesh_path,
            sidecar_path=sidecar_path,
            wrapper_name=wrapper_name,
            shader=shader,
            auto_detected=True,
            display_label=label,
        )
        has_provenance = True
        if baked:
            has_baked_preview = True
        if source_mesh_path and target_norm and _norm_key(source_mesh_path) != target_norm:
            has_foreign_provenance = True

    default_mode = (
        "existing"
        if (has_foreign_provenance or (has_provenance and has_baked_preview))
        else "original"
    )
    return {
        "detected_by_index": detected_by_index,
        "has_provenance": has_provenance,
        "has_foreign_provenance": has_foreign_provenance,
        "has_baked_preview": has_baked_preview,
        "default_mode": default_mode,
    }


def match_target_game_materials(imported_mesh, target_mesh, state) -> dict[int, ExistingGameMaterialRef]:
    """Suggest exact donors only from the original PAC's own captured material file."""
    from cdmw.core.pac_xml_standard_material import find_material_wrappers, wrapper_key
    from cdmw.services.mesh_replacement_materials import material_binding_name

    mesh_path = _norm_path(state.target_path)
    if not mesh_path.casefold().endswith(".pac"):
        return {}
    paths = {_norm_key(_sidecar_path_for_mesh(mesh_path)), _norm_key(mesh_path) + "_xml"}
    files = [file for file in state.dependencies if _norm_key(file.path) in paths]
    if len(files) != 1:
        return {}
    sidecar = files[0]
    try:
        xml, _ = decode_pac_xml_payload(sidecar.data)
    except ValueError:
        # A failed suggestion must not prevent a geometry-only import.
        return {}

    # A donor transplant reads a single wrapper. Never guess which variant
    # to use if more than one has the same name.
    wrappers = {}
    for wrapper in find_material_wrappers(xml):
        key = wrapper_key(wrapper.submesh_name)
        if key:
            wrappers[key] = None if key in wrappers else wrapper
    # Sometimes the PAC part has a different name from its XML material.
    # Follow the same binding as Apply, without guessing from texture labels.
    aliases = {key: {key} for key in wrappers}
    for part in target_mesh.submeshes:
        key = material_binding_name(part, wrappers)
        name = wrapper_key(part.name)
        if name and key in wrappers:
            aliases.setdefault(name, set()).add(key)
    matches = {}
    for index, part in enumerate(imported_mesh.submeshes):
        if _submesh_provenance(part) is not None:
            continue
        keys = aliases.get(wrapper_key(part.name), set()) | aliases.get(wrapper_key(part.material), set())
        if len(keys) != 1:
            continue
        wrapper = wrappers[keys.pop()]
        if wrapper is None:
            continue
        name = wrapper.submesh_name.strip()
        matches[index] = ExistingGameMaterialRef(
            source_mesh_path=mesh_path, sidecar_path=sidecar.path, wrapper_name=name,
            shader=wrapper.shader, auto_detected=True,
            display_label=f"{PurePosixPath(mesh_path).stem} · {name}",
        )
    return matches


def _open_archive_bodies(archive_source, stop_event=None):
    from cdmw.core.archive_resident_index import ResidentArchiveSource
    from cdmw.services.blender_bridge.bodies import ArchiveBodies

    if archive_source is None:
        raise ValueError("Load game archives first to browse Existing Game Materials.")
    if hasattr(archive_source, "index") and hasattr(archive_source, "entry") and hasattr(archive_source, "read"):
        bodies = archive_source
    elif isinstance(archive_source, ResidentArchiveSource):
        bodies = ArchiveBodies(index=archive_source.open(stop_event))
    else:
        bodies = ArchiveBodies(archive_source)
    if bodies.index() is None:
        raise ValueError("Game archive index could not be opened.")
    return bodies


def _mesh_path_for_sidecar(sidecar_path: str) -> str:
    norm = _norm_path(sidecar_path)
    low = norm.lower()
    folder, slash, name = norm.rpartition("/")
    cand = f"{folder}{slash}{name.rsplit('.', 1)[0]}{'.pam' if low.endswith('.pami') else '.pac'}"
    if "/modelproperty/" in low:
        idx = low.index("/modelproperty/")
        cand = cand[:idx] + "/model/" + cand[idx + len("/modelproperty/"):]
    return cand


def list_archive_material_sources(
    archive_source,
    *,
    workspace: Path | None = None,
    stop_event=None,
) -> list[dict[str, str]]:
    """Every `.pac_xml` / `.pami` material source of the loaded game archives.

    Items with a name in the game come first. Takes seconds: run it on a worker thread.
    """

    bodies = _open_archive_bodies(archive_source, stop_event)
    index = bodies.index()
    entries = ()
    matching_fn = getattr(index, "matching", None)
    if callable(matching_fn):
        try:
            entries = matching_fn((".pac_xml", ".pami"))
            entries = tuple(_until_stopped(entries or (), stop_event))
        except TypeError:
            entries = ()
    if not entries and isinstance(getattr(index, "by_path", None), Mapping):
        entries = tuple(index.by_path.values())
    if not entries:
        entries = tuple(getattr(index, "entries", ()) or ())

    # One lookup table for the whole list: asking the resolver per file checks its
    # cache on disk every time, which took seconds over all game items.
    names: Mapping[str, str] = {}
    try:
        from cdmw.services.blender_bridge.item_names import resolver_for_workspace

        resolver = resolver_for_workspace(workspace)
        if resolver is not None:
            names = resolver.search_maps()[0]
    except Exception:  # noqa: BLE001
        names = {}

    named: list[dict[str, str]] = []
    unnamed: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in _until_stopped(entries, stop_event):
        raw_path = _norm_path(getattr(entry, "path", ""))
        low = raw_path.lower()
        if not low.endswith((".pac_xml", ".pami")) or low in seen:
            continue
        seen.add(low)
        mesh_path = _mesh_path_for_sidecar(raw_path)
        mesh_name = mesh_path.rsplit("/", 1)[-1]
        stem = mesh_name.rsplit(".", 1)[0]
        display_name = ""
        for key in (mesh_path, mesh_name, stem):
            display_name = names.get(key.lower(), "")
            if display_name:
                break
        (named if display_name else unnamed).append(
            {
                "sidecar_path": raw_path,
                "mesh_path": mesh_path,
                "stem": stem,
                "display_name": display_name or stem,
            }
        )
    return named + unnamed


def _until_stopped(rows, stop_event):
    for row in rows:
        raise_if_cancelled(stop_event)
        yield row


def filter_material_sources(rows, query: str = "", *, limit: int = 120) -> list[dict[str, str]]:
    """The listed sources whose item name or path holds every word of `query`."""

    tokens = str(query or "").casefold().split()
    found: list[dict[str, str]] = []
    for row in rows:
        if len(found) >= max(1, int(limit)):
            break
        text = f"{row['sidecar_path']} {row['mesh_path']} {row['display_name']}".casefold()
        if all(token in text for token in tokens):
            found.append(row)
    return found


def search_archive_material_sources(
    archive_source,
    query: str = "",
    *,
    limit: int = 120,
    workspace: Path | None = None,
) -> list[dict[str, str]]:
    """Search `.pac_xml` / `.pami` material sources across loaded game archives."""

    return filter_material_sources(
        list_archive_material_sources(archive_source, workspace=workspace), query, limit=limit)


def read_archive_sidecar_text(archive_source, sidecar_or_mesh_path: str) -> tuple[str, str, str]:
    """Resolve and decode `(mesh_path, sidecar_path, xml_text)` for an archive mesh or sidecar."""

    bodies = _open_archive_bodies(archive_source)
    raw = _norm_path(sidecar_or_mesh_path)
    low = raw.lower()
    xml_entry = None
    xml_path = ""
    mesh_path = ""
    if low.endswith((".pac_xml", ".pami")):
        xml_entry = bodies.entry(low)
        if xml_entry is not None:
            xml_path = _norm_path(getattr(xml_entry, "path", "") or raw)
        else:
            xml_path = raw
        mesh_path = _mesh_path_for_sidecar(xml_path)
    else:
        mesh_path = raw
        lookup = SimpleNamespace(entry=lambda norm: bodies.entry(norm.lower()))
        xml_entry, found_xml = find_model_sidecar_entry(raw, lookup)
        if xml_entry is None and _sidecar_path_for_mesh(raw):
            cand = _sidecar_path_for_mesh(raw)
            xml_entry = bodies.entry(cand.lower())
            found_xml = _norm_path(getattr(xml_entry, "path", "") or cand) if xml_entry is not None else ""
        xml_path = found_xml or _sidecar_path_for_mesh(raw)
    if xml_entry is None:
        local_candidate = Path(str(sidecar_or_mesh_path or "").strip())
        if not local_candidate.is_file() and raw and Path(raw).is_file():
            local_candidate = Path(raw)
        if local_candidate.suffix.lower() not in {".pac_xml", ".pami"} and local_candidate.is_file():
            stem_xml = local_candidate.with_suffix(".pac_xml")
            stem_pami = local_candidate.with_suffix(".pami")
            local_candidate = stem_xml if stem_xml.is_file() else (stem_pami if stem_pami.is_file() else local_candidate)
        if local_candidate.is_file() and local_candidate.suffix.lower() in {".pac_xml", ".pami"}:
            xml_path = _norm_path(local_candidate)
            mesh_path = _mesh_path_for_sidecar(xml_path)
            data = local_candidate.read_bytes()
        else:
            raise ValueError(f"Could not locate sidecar .pac_xml for {sidecar_or_mesh_path}.")
    else:
        data = bodies.read(xml_entry)
    xml_text, _fmt = decode_pac_xml_payload(data)
    return mesh_path, xml_path, xml_text


def load_archive_pac_xml_materials(
    archive_source,
    sidecar_or_mesh_path: str,
) -> tuple[str, str, tuple[PacXmlMaterialInfo, ...]]:
    """Return `(mesh_path, sidecar_path, materials)` parsed from an archive `.pac_xml`."""

    mesh_path, sidecar_path, xml_text = read_archive_sidecar_text(archive_source, sidecar_or_mesh_path)
    return mesh_path, sidecar_path, list_pac_xml_materials(xml_text)


def _target_sidecar_file(pending) -> ReplacementFile | None:
    target_path = _norm_key(pending.state.target_path)
    expected = _norm_key(_sidecar_path_for_mesh(pending.state.target_path))
    for source in (*pending.state.companion_files, *pending.state.dependencies):
        norm = _norm_key(source.path)
        if norm == expected:
            return source
    for source in (*pending.state.companion_files, *pending.state.dependencies):
        norm = _norm_key(source.path)
        if norm.endswith((".pac_xml", ".pami")) and PurePosixPath(norm).stem == PurePosixPath(target_path).stem:
            return source
    return None


def capture_existing_material_textures(mesh, state, archive_source, stop_event=None):
    """Keep the selected game maps for offline previews, separate from writable companions."""
    from cdmw.core.archive_model_texture_semantics import _is_placeholder_model_texture
    from cdmw.core.common import RunCancelled, raise_if_cancelled
    from cdmw.core.dds_native import inspect_dds_native
    from cdmw.modding.pac_xml_profiles import parse_pac_xml_profile
    from cdmw.domain.mesh.replacement import ExistingMaterialTexture, bound_part_indices
    from cdmw.services.archive_read_service import read_archive_entry_data
    from cdmw.services.mesh_replacement_draft import MAX_REPLACEMENT_BYTES
    from cdmw.services.mesh_replacement_import import archive_location
    from cdmw.services.mesh_replacement_materials import material_binding_name, material_binding_names

    selected = [part for part in state.parts if part.material_choice == "existing"]
    if not selected:
        return replace(state, existing_material_textures=()) if state.existing_material_textures else state
    raise_if_cancelled(stop_event)
    indices = bound_part_indices(mesh, state)
    names = material_binding_names(state)
    owners = {material_binding_name(mesh.submeshes[indices[p.part_id]], names) for p in selected}
    held = {_norm_key(file.path) for file in (*state.dependencies, *state.companion_files)}
    previous = _ArchiveLookup(by_path={_norm_key(f.path): (f,) for f in state.existing_material_textures})
    # Read the final target wrappers, including untouched donors from earlier replacements.
    paths = {}
    for file in state.companion_files:
        if not _norm_key(file.path).endswith((".pac_xml", ".pami")):
            continue
        xml, _ = decode_pac_xml_payload(file.data)
        for wrapper in parse_pac_xml_profile(xml, file.path).wrappers:
            owned = wrapper.wrapper_name.strip().casefold() in owners
            for ref in wrapper.texture_refs:
                path = _norm_key(ref.texture_path)
                if not path.endswith(".dds") or path in held:
                    continue
                # Shared detail and grime maps count too: Preview Core draws no layers
                # at all when one map in the file is missing. That includes the game's
                # tiny constant maps, which Imported Materials names on other parts.
                if _is_placeholder_model_texture(path):
                    paths.setdefault(path, "constant")
                elif owned:
                    paths.setdefault(path, ref.role)

    lookup = None
    remaining = MAX_REPLACEMENT_BYTES - sum(len(f.data) for f in (*state.dependencies, *state.companion_files))
    captured = []
    # Preserve colour coverage first on a multi-part item near the draft limit.
    for path in sorted(paths, key=lambda p: paths[p] != "base"):
        raise_if_cancelled(stop_event)
        texture = previous.texture_entry(path)
        if texture is None and archive_source is not None:
            try:
                if lookup is None:
                    lookup = _ArchiveLookup(bodies=_open_archive_bodies(archive_source, stop_event))
                entry = lookup.texture_entry(path)
                if entry is None or _norm_key(entry.path) in held:
                    continue
                size = entry.prepared_size if entry.prepared_size is not None else entry.orig_size
                if size > remaining:
                    continue
                data = read_archive_entry_data(entry, stop_event=stop_event)[0]
                if len(data) > remaining or not inspect_dds_native(data).mip_levels:
                    continue
                texture = ExistingMaterialTexture(entry.path, data, archive_location(entry))
            except RunCancelled:
                raise
            except (OSError, ValueError, RuntimeError, KeyError):
                # The XML still references the game resource. Do not retry opening
                # an unavailable archive for every map in a multi-part replacement.
                if lookup is None:
                    archive_source = None
                continue
        if texture is not None and _norm_key(texture.path) not in held and len(texture.data) <= remaining:
            captured.append(texture)
            held.add(_norm_key(texture.path))
            remaining -= len(texture.data)
    raise_if_cancelled(stop_event)
    return replace(state, existing_material_textures=tuple(captured))


def target_material_slots(pending, part_ids):
    """Resolve the actual XML slot for each part. Several parts can share one slot."""
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.services.mesh_replacement_materials import material_binding_name, material_binding_names, target_sidecar

    if target_sidecar(pending) is None:
        return {}
    original = parse_mesh(pending.snapshot.original_data, pending.state.target_path)
    bindings = material_binding_names(pending.state)
    selected = set(part_ids)
    return {part.part_id: material_binding_name(original.submeshes[part.target_index], bindings)
            for part in pending.state.parts if part.part_id in selected}


def _require_existing_ref(ref, target_wrapper):
    if ref is None:
        raise ValueError(
            f"Select an existing game material for {target_wrapper} (no provenance detected)."
        )
    return ref


def prepare_existing_and_mixed_materials(
    pending,
    targets: Sequence[str],
    output_root: Path,
    stop_event=None,
    *,
    part_choices: Mapping[str, str],
    existing_materials: Mapping[str, ExistingGameMaterialRef],
    xml_cache: Mapping[str, str] | None = None,
    archive_source=None,
    surface=None,
    skin_policy=None,
    plain_pbr=True,
) -> tuple[ReplacementFile, ...]:
    """Prepare transplanted `.pac_xml` companion files and any mixed `"imported"` parts."""

    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.services.mesh_replacement_materials import (
        material_binding_name,
        material_binding_names,
        prepare_imported_materials,
        prune_replacement_textures,
        restore_original_materials,
    )

    targets_tuple = tuple(str(t) for t in targets)
    resolved_choices: dict[str, str] = {}
    for target_id in pending.target_part_ids:
        chosen_mode = str(part_choices.get(target_id, "original") or "original")
        if target_id not in set(targets_tuple):
            # Unreplaced targets preserve their prior state binding if not overwritten.
            existing_binding = next((p for p in pending.state.parts if p.part_id == target_id), None)
            if existing_binding is not None and chosen_mode == "original":
                chosen_mode = str(existing_binding.material_choice or "original")
        if chosen_mode not in {"original", "existing", "imported"}:
            raise ValueError(f"Unsupported material choice {chosen_mode!r}.")
        resolved_choices[target_id] = chosen_mode

    files_map: dict[str, ReplacementFile] = {
        _norm_key(f.path): f for f in pending.state.companion_files
    }

    # Restore target-original wrappers first if requested on some replaced targets.
    original_targets = tuple(t for t in targets_tuple if resolved_choices.get(t) == "original")
    if original_targets:
        restored = restore_original_materials(pending, original_targets)
        files_map = {_norm_key(f.path): f for f in restored}

    existing_targets = tuple(t for t in targets_tuple if resolved_choices.get(t) == "existing")
    if existing_targets:
        target_sidecar = _target_sidecar_file(pending)
        if target_sidecar is None:
            raise ValueError(
                "Existing Game Materials require the target item's captured .pac_xml sidecar dependency."
            )
        target_baseline = next(
            (f for f in pending.state.dependencies if _norm_key(f.path) == _norm_key(target_sidecar.path)),
            target_sidecar,
        )
        # Re-read baseline target XML for the targeted wrappers while keeping unrelated companion edits.
        base_xml_file = files_map.get(_norm_key(target_sidecar.path)) or target_baseline
        target_text, target_fmt = decode_pac_xml_payload(base_xml_file.data)
        target_mesh = parse_mesh(pending.snapshot.original_data, pending.state.target_path)
        bindings = material_binding_names(pending.state)
        part_rows = {p.part_id: p for p in pending.state.parts}
        source_by_target: dict[str, int] = {}
        for src_idx, t_id in enumerate(targets_tuple):
            source_by_target.setdefault(t_id, src_idx)

        transplants: dict[str, tuple[str, str]] = {}
        local_xml_cache: dict[str, str] = {_norm_key(k): v for k, v in (xml_cache or {}).items()}
        local_xml_cache.setdefault(_norm_key(target_sidecar.path), decode_pac_xml_payload(target_baseline.data)[0])

        for target_id in existing_targets:
            row = part_rows[target_id]
            target_wrapper = material_binding_name(target_mesh.submeshes[row.target_index], bindings)
            ref = existing_materials.get(target_id)
            if ref is None:
                src_idx = source_by_target.get(target_id, -1)
                ref = getattr(pending, "detected_existing_materials", {}).get(src_idx)
            ref = _require_existing_ref(ref, target_wrapper)
            donor_xml = (
                local_xml_cache.get(_norm_key(ref.sidecar_path))
                or local_xml_cache.get(_norm_key(ref.source_mesh_path))
            )
            if donor_xml is None and archive_source is not None:
                _mpath, resolved_xml_path, donor_xml = read_archive_sidecar_text(
                    archive_source, ref.sidecar_path or ref.source_mesh_path
                )
                local_xml_cache[_norm_key(ref.sidecar_path)] = donor_xml
                local_xml_cache[_norm_key(resolved_xml_path)] = donor_xml
                if ref.source_mesh_path:
                    local_xml_cache[_norm_key(ref.source_mesh_path)] = donor_xml
            if donor_xml is None:
                raise ValueError(
                    f"Donor material sidecar {ref.sidecar_path} could not be read; pick the material from loaded archives."
                )
            transplants[target_wrapper] = (donor_xml, ref.wrapper_name)

        # A selected part can share its XML wrapper with another draw section.
        # Matching the current material is safe, changing it would also repaint
        # the untouched section. Unmapped parts inside the scope are excluded.
        untouched = {
            material_binding_name(target_mesh.submeshes[part.target_index], bindings)
            for part in pending.state.parts
            if (part.included and part.part_id not in pending.target_part_ids)
            or part.part_id in original_targets
        }
        shared = {key: donor for key, donor in transplants.items() if key in untouched}
        if shared and transplant_pac_xml_materials(target_text, shared) != target_text:
            raise ValueError("Selected parts share a material with an untouched part. Select all parts using that material.")
        transplanted_text = transplant_pac_xml_materials(target_text, transplants)
        encoded = encode_pac_xml_text(transplanted_text, target_fmt)
        files_map[_norm_key(target_sidecar.path)] = replace(target_baseline, data=encoded)

    imported_indices = [
        idx for idx, t_id in enumerate(targets_tuple) if resolved_choices.get(t_id) == "imported"
    ]
    if imported_indices:
        imported_targets = tuple(targets_tuple[i] for i in imported_indices)
        filtered_pending = pending
        if len(imported_indices) != len(targets_tuple):
            sub_mesh = copy.copy(pending.source.mesh)
            sub_mesh.submeshes = [pending.source.mesh.submeshes[i] for i in imported_indices]
            filtered_source = copy.copy(pending.source)
            filtered_source.mesh = sub_mesh
            filtered_raw = getattr(pending, "raw_mesh", None)
            replace_kwargs: dict[str, Any] = {
                "source": filtered_source,
                "state": replace(pending.state, companion_files=tuple(files_map.values())),
            }
            if (
                filtered_raw is not None
                and hasattr(filtered_raw, "submeshes")
                and len(filtered_raw.submeshes) > max(imported_indices)
            ):
                raw_subset = copy.copy(filtered_raw)
                raw_subset.submeshes = [filtered_raw.submeshes[i] for i in imported_indices]
                replace_kwargs["raw_mesh"] = raw_subset
            filtered_pending = replace(pending, **replace_kwargs)
        else:
            filtered_pending = replace(
                pending,
                state=replace(pending.state, companion_files=tuple(files_map.values())),
            )
        return prepare_imported_materials(
            filtered_pending,
            imported_targets,
            output_root,
            stop_event,
            surface=surface,
            skin_policy=skin_policy,
            plain_pbr=plain_pbr,
        )

    return prune_replacement_textures(files_map, pending.state.dependencies)


def assess_existing_ref_dye_status(
    target_mesh_path: str,
    ref: ExistingGameMaterialRef | None,
    *,
    xml_text: str = "",
    material_cache: dict[str, dict[str, PacXmlMaterialInfo]] | None = None,
) -> tuple[str, str]:
    """Compute human-friendly `(status, message)` dye compatibility for `ref`."""

    if ref is None:
        return ("none", "No donor game material selected.")
    has_dye = False
    shader = ref.shader
    if xml_text:
        # A multi-part import often uses one document for all rows. Keep this
        # index local to the status calculation so large XML files are released.
        index = material_cache.get(xml_text) if material_cache is not None else None
        if index is None:
            index = {info.wrapper_name.strip().casefold(): info for info in list_pac_xml_materials(xml_text)}
            if material_cache is not None:
                material_cache[xml_text] = index
        info = index.get(ref.wrapper_name.strip().casefold())
        if info is not None:
            has_dye = info.has_dye_wiring
            shader = shader or info.shader
    elif "ver2" in shader.casefold():
        has_dye = True
    return assess_slot_dye_compatibility(target_mesh_path, shader, has_dye)


def find_existing_material_slot_conflicts(
    pending,
    targets: Sequence[str],
    *,
    part_choices: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Require a donor on every existing-material row and detect shared slot conflicts."""

    detected = getattr(pending, "detected_existing_materials", {}) or {}
    selected = getattr(pending, "selected_existing_materials", {}) or {}
    slots = target_material_slots(pending, targets)
    first_target: dict[str, str] = {}
    by_slot: dict[str, dict[tuple[str, str], str]] = {}
    for src_idx, raw_target in enumerate(targets):
        target_id = str(raw_target)
        if part_choices.get(target_id) != "existing":
            continue
        slot = slots.get(target_id) or target_id
        first_target.setdefault(slot, target_id)
        # A matched sibling must not silently supply the donor for an unmapped row.
        ref = _require_existing_ref(selected.get(src_idx) or detected.get(src_idx), slot)
        donor_key = (
            _norm_key(getattr(ref, "sidecar_path", "") or getattr(ref, "source_mesh_path", "")),
            str(getattr(ref, "wrapper_name", "") or "").strip().casefold(),
        )
        label = str(getattr(ref, "display_label", "") or getattr(ref, "wrapper_name", "") or "donor")
        by_slot.setdefault(slot, {})[donor_key] = label

    conflicts: list[dict[str, Any]] = []
    for slot, donors_map in by_slot.items():
        if len(donors_map) <= 1:
            continue
        conflicts.append({
            "target_id": first_target[slot],
            "target_name": slot,
            "donors": tuple(donors_map.values()),
        })
    return conflicts


__all__ = [
    "assess_existing_ref_dye_status",
    "find_existing_material_slot_conflicts",
    "inspect_import_material_provenance",
    "match_target_game_materials",
    "load_archive_pac_xml_materials",
    "prepare_existing_and_mixed_materials",
    "read_archive_sidecar_text",
    "filter_material_sources",
    "list_archive_material_sources",
    "search_archive_material_sources",
    "target_material_slots",
]
