"""Shared layered Preview Core & sidecar material attachment for model exports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence


class _ArchiveLookup:
    """Uniform read-only archive lookup across ArchiveBodies or index mappings."""

    def __init__(
        self,
        *,
        bodies=None,
        by_path: Mapping[str, Sequence[Any]] | None = None,
        by_basename: Mapping[str, Sequence[Any]] | None = None,
        read_entry: Callable[[Any], bytes] | None = None,
        stop_event: object = None,
    ) -> None:
        self._bodies = bodies
        self._by_path = {
            str(k or "").replace("\\", "/").strip("/").lower(): tuple(v)
            for k, v in (by_path or {}).items()
        }
        self._by_basename = {
            str(k or "").strip().lower(): tuple(v)
            for k, v in (by_basename or {}).items()
        }
        self._read_entry = read_entry
        self._stop_event = stop_event

    def entry(self, path: str):
        norm = str(path or "").replace("\\", "/").strip("/").lower()
        if not norm:
            return None
        if self._bodies is not None:
            return self._bodies.entry(norm)
        rows = self._by_path.get(norm) or ()
        if rows:
            for item in rows:
                if getattr(item, "is_active_override", False):
                    return item
            return rows[0]
        return None

    def entry_by_basename(self, name: str):
        key = str(name or "").strip().lower()
        if not key:
            return None
        if self._bodies is not None:
            for folder in ("character/texture/", "object/texture/"):
                found = self._bodies.entry(f"{folder}{key}")
                if found is not None:
                    return found
            return None
        for folder in ("character/texture/", "object/texture/"):
            found = self.entry(f"{folder}{key}")
            if found is not None:
                return found
        rows = self._by_basename.get(key) or ()
        if rows:
            for item in rows:
                if getattr(item, "is_active_override", False):
                    return item
            return rows[0]
        return None

    def read(self, entry) -> bytes:
        if self._read_entry is not None:
            return self._read_entry(entry)
        if self._bodies is not None:
            return self._bodies.read(entry)
        from cdmw.core.archive_extraction import read_archive_entry_data

        return read_archive_entry_data(entry, stop_event=self._stop_event)[0]


def find_model_sidecar_entry(entry_path: str, lookup: _ArchiveLookup):
    """Locate the matching `.pac_xml` or `.pami` sidecar archive entry for a mesh path."""

    norm = str(entry_path or "").replace("\\", "/").strip("/").lower()
    if not norm:
        return None, ""
    sidecar_suffix = ".pami" if norm.endswith((".pam", ".pamlod")) else ".pac_xml"
    candidates: list[str] = []
    if "/model/" in norm:
        prop = norm.replace("/model/", "/modelproperty/", 1)
        candidates.append(str(PurePosixPath(prop).with_suffix(sidecar_suffix)))
        if sidecar_suffix == ".pami":
            candidates.append(str(PurePosixPath(prop).with_suffix(".pac_xml")))
    candidates.append(str(PurePosixPath(norm).with_suffix(sidecar_suffix)))
    if sidecar_suffix == ".pami":
        candidates.append(str(PurePosixPath(norm).with_suffix(".pac_xml")))
    for cand_path in candidates:
        found = lookup.entry(cand_path)
        if found is not None:
            return found, str(getattr(found, "path", "") or cand_path).replace("\\", "/").strip("/")
    return None, ""


def _parse_sidecar_wrapper_meta(sidecar_text: str, sidecar_path: str) -> dict[str, tuple[str, str]]:
    """Map folded wrapper name -> (exact wrapper name, shader name)."""

    mapping: dict[str, tuple[str, str]] = {}
    if not sidecar_text.strip():
        return mapping
    if sidecar_path.lower().endswith(".pac_xml"):
        try:
            from cdmw.core.pac_xml_standard_material import find_material_wrappers

            for wrapper in find_material_wrappers(sidecar_text):
                exact = str(wrapper.submesh_name or "").strip()
                key = exact.casefold()
                if key and key not in mapping:
                    mapping[key] = (exact, str(wrapper.shader or "").strip())
            if mapping:
                return mapping
        except Exception:  # noqa: BLE001 - fall back to profile parser below
            pass
    try:
        from cdmw.modding.pac_xml_profiles import parse_pac_xml_profile

        report = parse_pac_xml_profile(sidecar_text, sidecar_path)
        for wrapper in getattr(report, "wrappers", ()) or ():
            exact = str(getattr(wrapper, "wrapper_name", "") or "").strip()
            key = exact.casefold()
            if key and key not in mapping:
                mapping[key] = (exact, str(getattr(wrapper, "shader_family", "") or "").strip())
    except Exception:  # noqa: BLE001
        pass
    return mapping


def _attach_game_material_provenance(
    entry_path: str,
    mesh,
    *,
    sidecar_path: str = "",
    sidecar_text: str = "",
) -> None:
    norm_mesh = str(entry_path or "").replace("\\", "/").strip("/")
    if not norm_mesh:
        return
    norm_sidecar = str(sidecar_path or "").replace("\\", "/").strip("/")
    wrapper_meta = _parse_sidecar_wrapper_meta(sidecar_text, norm_sidecar) if sidecar_text else {}
    for submesh in getattr(mesh, "submeshes", ()) or ():
        if getattr(submesh, "_cdmw_game_material_provenance", None):
            continue
        matched: tuple[str, str] | None = None
        for candidate in (getattr(submesh, "name", ""), getattr(submesh, "material", "")):
            key = str(candidate or "").strip().casefold()
            if key and key in wrapper_meta:
                matched = wrapper_meta[key]
                break
        wrapper_name = (
            matched[0]
            if matched is not None
            else str(getattr(submesh, "name", "") or getattr(submesh, "material", "") or "").strip()
        )
        shader = matched[1] if matched is not None else ""
        overrides = getattr(submesh, "preview_native_material_overrides", None)
        pc_source = overrides.get("preview_core_material_source") if isinstance(overrides, Mapping) else None
        batch = pc_source.get("batch") if isinstance(pc_source, Mapping) else None
        if not shader and isinstance(batch, Mapping):
            shader = str(batch.get("shader_family") or batch.get("shader") or "").strip()
        submesh._cdmw_game_material_provenance = {
            "version": 1,
            "source_mesh_path": norm_mesh,
            "sidecar_path": norm_sidecar,
            "wrapper_name": wrapper_name,
            "shader": shader,
            "baked_preview": False,
        }


def attach_preview_core_materials(
    entry,
    mesh,
    work_dir: Path,
    *,
    bodies=None,
    by_path: Mapping[str, Sequence[Any]] | None = None,
    by_basename: Mapping[str, Sequence[Any]] | None = None,
    read_entry: Callable[[Any], bytes] | None = None,
    stop_event: object = None,
    sidecar_cache: dict[str, str] | None = None,
) -> bool:
    """Bind Preview Core layered material graphs onto submeshes when native core is available."""

    from cdmw.models import ArchiveEntry, ModelPreviewRenderSettings

    if not isinstance(entry, ArchiveEntry):
        return False
    pamt_path = getattr(entry, "pamt_path", None)
    if not pamt_path or not Path(str(pamt_path)).is_file():
        return False
    try:
        from cdmw.modding.pac_xml_profiles import parse_pac_xml_profile
        from cdmw.rendering.native_preview_core import (
            find_native_preview_core_binary,
            run_native_preview_core_preview_job,
        )
        from cdmw.services.mesh_preview_material_source import _item_set_piece_package_root
        from cdmw.workers.archive_preview_native import native_preview_model_property_indices
    except Exception:  # noqa: BLE001
        return False

    if find_native_preview_core_binary() is None:
        return False

    lookup = _ArchiveLookup(
        bodies=bodies,
        by_path=by_path,
        by_basename=by_basename,
        read_entry=read_entry,
        stop_event=stop_event,
    )

    try:
        norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
        deps: list[Any] = [entry]
        seen = {norm}

        def _add_dep(cand: Any) -> None:
            if cand is None:
                return
            c_norm = str(getattr(cand, "path", "") or "").replace("\\", "/").strip("/").lower()
            if not c_norm or c_norm in seen:
                return
            seen.add(c_norm)
            deps.append(cand)

        xml_entry, xml_path = find_model_sidecar_entry(norm, lookup)
        if xml_entry is not None:
            _add_dep(xml_entry)
            try:
                xml_text = lookup.read(xml_entry).decode("utf-8", errors="replace")
                if sidecar_cache is not None and xml_path:
                    sidecar_cache[xml_path] = xml_text
                report = parse_pac_xml_profile(xml_text, xml_path or str(xml_entry.path))
                for wrapper in getattr(report, "wrappers", ()) or ():
                    for ref in getattr(wrapper, "texture_refs", ()) or ():
                        tex_path = str(getattr(ref, "texture_path", "") or "").replace("\\", "/").strip("/").lower()
                        if not tex_path:
                            continue
                        tex_entry = lookup.entry(tex_path)
                        if tex_entry is None and tex_path.startswith("texture/"):
                            tex_entry = lookup.entry(tex_path[len("texture/"):])
                        _add_dep(tex_entry)
            except Exception:  # noqa: BLE001
                pass

        pkg_root = _item_set_piece_package_root(entry, None)
        native_cache = (
            work_dir.parent / "preview_cache" / "native_core"
            if work_dir.parent.name == "blender_bridge_private" or (work_dir.parent / "preview_cache").is_dir()
            else work_dir / "native_core"
        )
        native_cache.mkdir(parents=True, exist_ok=True)
        model_indices = native_preview_model_property_indices(deps, None, model_paths=(str(entry.path),))
        from cdmw.core.helper_progress import (
            HELPER_INACTIVITY_TIMEOUT_SECONDS,
            HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        )
        attempt = run_native_preview_core_preview_job(
            entry,
            cache_root=native_cache,
            render_settings=ModelPreviewRenderSettings(use_textures_by_default=True),
            dependency_entries=tuple(deps),
            dependency_entries_complete=False,
            model_property_indices=model_indices,
            package_root=pkg_root,
            timeout_seconds=20.0,
            use_service=True,
            inactivity_timeout_seconds=HELPER_INACTIVITY_TIMEOUT_SECONDS,
            max_total_timeout_seconds=HELPER_MAX_TOTAL_TIMEOUT_SECONDS,
        )
        if not getattr(attempt, "succeeded", False) or not getattr(attempt, "package_path", None):
            return False
        pkg_path = Path(attempt.package_path)
        manifest_file = pkg_path if pkg_path.is_file() else (pkg_path / "manifest.json")
        if not manifest_file.is_file() or manifest_file.stat().st_size > 16 * 1024 * 1024:
            return False
        manifest = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
        batches = list(manifest.get("batches") or ())
        if not batches:
            return False
        conservation = manifest.get("material_conservation") or manifest.get("conservation") or {}
        pkg_dir = manifest_file.parent

        submeshes = list(getattr(mesh, "submeshes", ()) or ())
        by_submesh_idx: dict[int, Mapping[str, Any]] = {}
        by_mat_name: dict[str, list[Mapping[str, Any]]] = {}
        for batch in batches:
            if not isinstance(batch, Mapping):
                continue
            ident = batch.get("editor_identity") or {}
            if isinstance(ident, Mapping) and "source_submesh_index" in ident:
                try:
                    by_submesh_idx.setdefault(int(ident["source_submesh_index"]), batch)
                except (TypeError, ValueError):
                    pass
            mname = str(batch.get("material_name") or "").strip().casefold()
            if mname:
                by_mat_name.setdefault(mname, []).append(batch)

        bound_any = False
        for idx, submesh in enumerate(submeshes):
            matched = None
            if len(batches) == len(submeshes):
                matched = batches[idx]
            if matched is None:
                matched = by_submesh_idx.get(idx)
            if matched is None:
                for key in (
                    str(getattr(submesh, "material", "") or "").strip().casefold(),
                    str(getattr(submesh, "name", "") or "").strip().casefold(),
                ):
                    rows = by_mat_name.get(key)
                    if rows:
                        matched = rows[0]
                        break
            if matched is None and idx < len(batches):
                matched = batches[idx]
            if not isinstance(matched, Mapping):
                continue
            overrides = dict(getattr(submesh, "preview_native_material_overrides", None) or {})
            overrides["preview_core_material_source"] = {
                "package": str(pkg_dir),
                "batch": dict(matched),
                "conservation": dict(conservation) if isinstance(conservation, Mapping) else {},
                "cull_back_faces": bool(manifest.get("d3d11_cull_back_faces", False)),
            }
            submesh.preview_native_material_overrides = overrides
            bound_any = True
        return bound_any
    except Exception:  # noqa: BLE001 - preview core failures fall back to pure-Python XML extraction
        return False


def attach_pac_xml_fallback_textures(
    entry,
    mesh,
    tex_dir: Path,
    *,
    bodies=None,
    by_path: Mapping[str, Sequence[Any]] | None = None,
    by_basename: Mapping[str, Sequence[Any]] | None = None,
    read_entry: Callable[[Any], bytes] | None = None,
    stop_event: object = None,
    sidecar_cache: dict[str, str] | None = None,
) -> None:
    """Best-effort texture extraction from `.pac_xml` / `.pami` so exports show PBR materials."""

    from cdmw.core.atomic_file import atomic_write_bytes
    from cdmw.modding.pac_xml_profiles import parse_pac_xml_profile

    lookup = _ArchiveLookup(
        bodies=bodies,
        by_path=by_path,
        by_basename=by_basename,
        read_entry=read_entry,
        stop_event=stop_event,
    )
    norm = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()
    xml_entry, xml_path = find_model_sidecar_entry(norm, lookup)
    report = None
    if xml_entry is not None:
        try:
            from cdmw.domain.pac_xml_editor import decode_pac_xml_payload

            cached = (
                sidecar_cache.get(xml_path)
                if sidecar_cache is not None and xml_path in sidecar_cache
                else (sidecar_cache.get(xml_path.lower()) if sidecar_cache is not None else None)
            )
            if cached is not None:
                xml_text = cached
            else:
                xml_text, _fmt = decode_pac_xml_payload(lookup.read(xml_entry))
            if sidecar_cache is not None and xml_path and xml_path not in sidecar_cache:
                sidecar_cache[xml_path] = xml_text
                sidecar_cache[xml_path.lower()] = xml_text
            report = parse_pac_xml_profile(xml_text, xml_path)
        except Exception:  # noqa: BLE001 - textures are optional on export
            report = None
    tex_dir.mkdir(parents=True, exist_ok=True)
    extracted: dict[str, Path] = {}

    def _find_archive_texture_entry(tex_ref: str):
        tex_entry = lookup.entry(tex_ref)
        if tex_entry is None and tex_ref.startswith("texture/"):
            tex_entry = lookup.entry(tex_ref[len("texture/"):])
        if tex_entry is None:
            basename = PurePosixPath(tex_ref).name
            if basename:
                tex_entry = lookup.entry_by_basename(basename)
        return tex_entry

    def _extract_texture_ref(tex_ref: str) -> Path | None:
        if tex_ref in extracted:
            return extracted[tex_ref]
        tex_entry = _find_archive_texture_entry(tex_ref)
        if tex_entry is None:
            return None
        expected_size = int(getattr(tex_entry, "size", 0) or 0)
        offset = int(getattr(tex_entry, "data_offset", 0) or 0)
        pamt = str(getattr(tex_entry, "pamt_path", "") or "")
        fp_src = f"{tex_ref}|{expected_size}|{offset}|{pamt}"
        digest = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:12]
        local = tex_dir / f"{digest}_{PurePosixPath(tex_ref).name or 'tex.dds'}"
        if expected_size > 0 and local.is_file():
            try:
                if local.stat().st_size == expected_size:
                    extracted[tex_ref] = local
                    return local
            except OSError:
                pass
        try:
            data = lookup.read(tex_entry)
        except Exception:  # noqa: BLE001
            return None
        atomic_write_bytes(local, data)
        extracted[tex_ref] = local
        return local

    role_map = {
        "base": "base",
        "base_color": "base",
        "basecolor": "base",
        "albedo": "base",
        "diffuse": "base",
        "color": "base",
        "normal": "normal",
        "material": "material",
        "roughness_metallic": "material",
        "emissive": "emissive",
        "emission": "emissive",
        "ao": "ao",
        "occlusion": "ao",
        "alpha": "opacity",
        "opacity": "opacity",
    }
    by_submesh: dict[str, list[tuple[str, str]]] = {}
    detail_diffuse_fallback: dict[str, str] = {}
    for wrapper in getattr(report, "wrappers", ()) or ():
        sub_key = str(getattr(wrapper, "wrapper_name", "") or "").strip().casefold()
        for tex_ref_obj in getattr(wrapper, "texture_refs", ()) or ():
            if getattr(tex_ref_obj, "stock_runtime", False):
                continue
            param_name = str(getattr(tex_ref_obj, "parameter_name", "") or "").lower()
            kind = role_map.get(str(getattr(tex_ref_obj, "role", "") or "").casefold())
            tex_ref = str(getattr(tex_ref_obj, "texture_path", "") or "").replace("\\", "/").strip("/").lower()
            if not tex_ref:
                continue
            if "grime" in param_name:
                # Grime overlays belong only in composited layers, never as the part's primary base albedo.
                continue
            if "detaildiffuse" in param_name and sub_key not in detail_diffuse_fallback:
                local_detail = _extract_texture_ref(tex_ref)
                if local_detail is not None:
                    detail_diffuse_fallback[sub_key] = str(local_detail)
                continue
            if not kind:
                continue
            if kind == "material":
                stem = PurePosixPath(tex_ref).stem.lower()
                if stem.endswith(("_ma", "_mg", "_mask")) or "_mask" in stem:
                    # Layer/blend masks are not PBR metallic-roughness maps.
                    continue
            local = _extract_texture_ref(tex_ref)
            if local is not None:
                by_submesh.setdefault(sub_key, []).append((kind, str(local)))

    for submesh in getattr(mesh, "submeshes", ()) or ():
        slots = None
        matched_key = ""
        for candidate_key in (
            str(getattr(submesh, "name", "") or "").strip().casefold(),
            str(getattr(submesh, "material", "") or "").strip().casefold(),
        ):
            if candidate_key and (candidate_key in by_submesh or candidate_key in detail_diffuse_fallback):
                matched_key = candidate_key
                slots = list(by_submesh.get(candidate_key, ()))
                break
        existing = list(getattr(submesh, "texture_slots", ()) or ())
        combined = [*existing, *(slots or ())]
        present_kinds = {str(k or "").strip().lower() for k, _p in combined}
        if "base" not in present_kinds:
            stem_candidates: list[str] = []
            for raw_name in (
                getattr(submesh, "texture", ""),
                getattr(submesh, "material", ""),
                getattr(submesh, "name", ""),
            ):
                text = str(raw_name or "").strip()
                if not text or "/" in text or "\\" in text:
                    continue
                stem_low = PurePosixPath(text).stem.lower()
                if stem_low and stem_low not in stem_candidates:
                    stem_candidates.append(stem_low)
            for stem_low in stem_candidates:
                for folder in ("character/texture/", "object/texture/"):
                    base_local = _extract_texture_ref(f"{folder}{stem_low}.dds")
                    if base_local is None:
                        continue
                    combined.append(("base", str(base_local)))
                    present_kinds.add("base")
                    if "normal" not in present_kinds:
                        norm_local = _extract_texture_ref(f"{folder}{stem_low}_n.dds")
                        if norm_local is not None:
                            combined.append(("normal", str(norm_local)))
                            present_kinds.add("normal")
                    if "material" not in present_kinds:
                        mat_local = _extract_texture_ref(f"{folder}{stem_low}_sp.dds")
                        if mat_local is not None:
                            combined.append(("material", str(mat_local)))
                            present_kinds.add("material")
                    break
                if "base" in present_kinds:
                    break
        if "base" not in present_kinds and matched_key and matched_key in detail_diffuse_fallback:
            combined.append(("base", detail_diffuse_fallback[matched_key]))
            present_kinds.add("base")
        if combined != existing:
            submesh.texture_slots = combined


def attach_layered_archive_materials(
    entry,
    mesh,
    *,
    work_dir: Path,
    tex_dir: Path,
    bodies=None,
    by_path: Mapping[str, Sequence[Any]] | None = None,
    by_basename: Mapping[str, Sequence[Any]] | None = None,
    read_entry: Callable[[Any], bytes] | None = None,
    stop_event: object = None,
) -> dict[str, object]:
    """Bind Preview Core layered graphs + `.pac_xml` fallback textures + provenance."""

    sidecar_cache: dict[str, str] = {}
    preview_core_bound = attach_preview_core_materials(
        entry,
        mesh,
        work_dir,
        bodies=bodies,
        by_path=by_path,
        by_basename=by_basename,
        read_entry=read_entry,
        stop_event=stop_event,
        sidecar_cache=sidecar_cache,
    )
    fallback_subs = [
        sub for sub in getattr(mesh, "submeshes", ()) or ()
        if not (
            isinstance(getattr(sub, "preview_native_material_overrides", None), Mapping)
            and "preview_core_material_source" in sub.preview_native_material_overrides
        )
    ]
    if fallback_subs:
        attach_pac_xml_fallback_textures(
            entry,
            SimpleNamespace(submeshes=fallback_subs),
            tex_dir,
            bodies=bodies,
            by_path=by_path,
            by_basename=by_basename,
            read_entry=read_entry,
            stop_event=stop_event,
            sidecar_cache=sidecar_cache,
        )

    lookup = _ArchiveLookup(
        bodies=bodies,
        by_path=by_path,
        by_basename=by_basename,
        read_entry=read_entry,
        stop_event=stop_event,
    )
    entry_path = str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/")
    xml_entry, xml_path = find_model_sidecar_entry(entry_path, lookup)
    sidecar_text = ""
    if xml_path and xml_path in sidecar_cache:
        sidecar_text = sidecar_cache[xml_path]
    elif xml_entry is not None:
        try:
            sidecar_text = lookup.read(xml_entry).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            sidecar_text = ""
    _attach_game_material_provenance(
        entry_path,
        mesh,
        sidecar_path=xml_path,
        sidecar_text=sidecar_text,
    )
    return {
        "preview_core_bound": preview_core_bound,
        "fallback_count": len(fallback_subs),
        "sidecar_path": xml_path,
    }


def _session_submesh_entry_path(submesh, *, context=None, working_path: str = "", bodies=None) -> tuple[Any, str]:
    """Return `(archive_entry_or_stub, normalized_mesh_path)` for one session submesh."""

    from cdmw.services.mesh_asset_context import ASSET_ATTRIBUTE, is_item_set

    if is_item_set(context):
        owner = str(getattr(submesh, ASSET_ATTRIBUTE, "") or "")
        for asset in getattr(context, "assets", ()) or ():
            if str(getattr(asset, "asset_id", "")) == owner and getattr(asset, "entry", None) is not None:
                path = str(getattr(asset.entry, "path", "") or "").replace("\\", "/").strip("/")
                return asset.entry, path
    fallback = str(
        getattr(getattr(context, "selected_entry", None), "path", "") or working_path or ""
    ).replace("\\", "/").strip("/")
    if not fallback:
        return None, ""
    if bodies is not None:
        found = bodies.entry(fallback.lower())
        if found is not None:
            return found, str(getattr(found, "path", "") or fallback).replace("\\", "/").strip("/")
    return SimpleNamespace(path=fallback), fallback


def attach_session_game_material_provenance(
    mesh,
    *,
    working_path: str = "",
    archive_source=None,
    session=None,
    sidecar_cache: dict[str, tuple[str, str]] | None = None,
) -> None:
    """Attach `_cdmw_game_material_provenance` to session submeshes that lack it."""

    context = getattr(session, "archive_refit_context", None) if session is not None else None
    bodies = None
    if archive_source is not None:
        try:
            from cdmw.services.blender_bridge.bodies import ArchiveBodies

            bodies = ArchiveBodies(archive_source)
            if bodies.index() is None:
                bodies = None
        except Exception:  # noqa: BLE001
            bodies = None

    cache = sidecar_cache if sidecar_cache is not None else {}
    lookup = _ArchiveLookup(bodies=bodies) if bodies is not None else None
    grouped: dict[str, list[Any]] = {}
    for sub in getattr(mesh, "submeshes", ()) or ():
        if getattr(sub, "_cdmw_game_material_provenance", None):
            continue
        _entry, mesh_path = _session_submesh_entry_path(
            sub,
            context=context,
            working_path=working_path,
            bodies=bodies,
        )
        if not mesh_path:
            continue
        grouped.setdefault(mesh_path, []).append(sub)

    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload

    for mesh_path, subs in grouped.items():
        xml_path, xml_text = cache.get(mesh_path, ("", ""))
        if not xml_path and lookup is not None:
            xml_entry, found_xml = find_model_sidecar_entry(mesh_path, lookup)
            xml_path = found_xml
            if xml_entry is not None:
                try:
                    xml_text, _fmt = decode_pac_xml_payload(lookup.read(xml_entry))
                except Exception:  # noqa: BLE001
                    xml_text = ""
            cache[mesh_path] = (xml_path, xml_text)
        if not xml_path:
            local_cand = Path(mesh_path)
            if local_cand.is_file():
                suffix = ".pami" if mesh_path.lower().endswith((".pam", ".pamlod")) else ".pac_xml"
                side_cand = local_cand.with_suffix(suffix)
                if side_cand.is_file():
                    xml_path = str(side_cand)
                    try:
                        xml_text, _fmt = decode_pac_xml_payload(side_cand.read_bytes())
                    except Exception:  # noqa: BLE001
                        xml_text = ""
                    cache[mesh_path] = (xml_path, xml_text)
        if not xml_path and "/model/" in mesh_path.lower():
            norm = mesh_path.lower()
            suffix = ".pami" if norm.endswith((".pam", ".pamlod")) else ".pac_xml"
            prop = mesh_path.replace("/model/", "/modelproperty/", 1).replace("/Model/", "/ModelProperty/", 1)
            xml_path = str(PurePosixPath(prop).with_suffix(suffix))
        _attach_game_material_provenance(
            mesh_path,
            SimpleNamespace(submeshes=subs),
            sidecar_path=xml_path,
            sidecar_text=xml_text,
        )


def attach_archive_game_material_provenance(
    entry,
    mesh,
    *,
    bodies=None,
    by_path: Mapping[str, Sequence[Any]] | None = None,
    by_basename: Mapping[str, Sequence[Any]] | None = None,
    read_entry: Callable[[Any], bytes] | None = None,
    local_dir: Path | None = None,
    source_path: str = "",
) -> None:
    """Attach `_cdmw_game_material_provenance` to archive or local submeshes even without textures."""

    from cdmw.domain.pac_xml_editor import decode_pac_xml_payload

    raw_path = str(getattr(entry, "path", "") or source_path or "").replace("\\", "/").strip()
    if not raw_path:
        return
    xml_path = ""
    xml_text = ""
    if entry is not None:
        lookup = (
            _ArchiveLookup(bodies=bodies, by_path=by_path, by_basename=by_basename, read_entry=read_entry)
            if (bodies is not None or by_path is not None or by_basename is not None)
            else None
        )
        if lookup is not None:
            xml_entry, found_xml = find_model_sidecar_entry(raw_path, lookup)
            xml_path = found_xml
            if xml_entry is not None:
                try:
                    xml_text, _fmt = decode_pac_xml_payload(lookup.read(xml_entry))
                except Exception:  # noqa: BLE001
                    xml_text = ""
        if not xml_path and "/model/" in raw_path.lower():
            suffix = ".pami" if raw_path.lower().endswith((".pam", ".pamlod")) else ".pac_xml"
            prop = raw_path.replace("/model/", "/modelproperty/", 1).replace("/Model/", "/ModelProperty/", 1)
            xml_path = str(PurePosixPath(prop).with_suffix(suffix))
    else:
        local_candidate = Path(raw_path)
        search_dirs = [local_candidate.parent]
        if local_dir is not None and Path(local_dir) not in search_dirs:
            search_dirs.append(Path(local_dir))
        suffix = ".pami" if raw_path.lower().endswith((".pam", ".pamlod")) else ".pac_xml"
        for directory in search_dirs:
            cand = directory / f"{local_candidate.stem}{suffix}"
            if cand.is_file():
                xml_path = str(cand)
                try:
                    xml_text, _fmt = decode_pac_xml_payload(cand.read_bytes())
                except Exception:  # noqa: BLE001
                    xml_text = ""
                break
        if not xml_path and bodies is not None:
            lookup = _ArchiveLookup(bodies=bodies, by_path=by_path, by_basename=by_basename, read_entry=read_entry)
            index_obj = bodies.index() if callable(getattr(bodies, "index", None)) else getattr(bodies, "index", None)
            by_b = getattr(index_obj, "by_basename", None) or getattr(bodies, "by_basename", None) or {}
            norm_base = PurePosixPath(raw_path).name.casefold()
            matched_entry = next(iter(by_b.get(norm_base, ())), None)
            if matched_entry is not None:
                entry_path = str(getattr(matched_entry, "path", "") or "").replace("\\", "/").strip("/")
                raw_path = entry_path or raw_path
                xml_entry, found_xml = find_model_sidecar_entry(raw_path, lookup)
                xml_path = found_xml
                if xml_entry is not None:
                    try:
                        xml_text, _fmt = decode_pac_xml_payload(lookup.read(xml_entry))
                    except Exception:  # noqa: BLE001
                        xml_text = ""
    _attach_game_material_provenance(
        raw_path,
        mesh,
        sidecar_path=xml_path,
        sidecar_text=xml_text,
    )


def resolve_session_layered_materials(
    mesh,
    *,
    archive_source=None,
    session=None,
    working_path: str = "",
    work_dir: Path,
    tex_dir: Path,
    include_textures: bool = True,
    stop_event: object = None,
) -> None:
    """Resolve missing layered archive textures (when requested) and attach provenance."""

    from cdmw.modding.mesh_interchange_materials import interchange_material

    def _has_disk_texture(submesh) -> bool:
        textures = interchange_material(submesh).get("textures", {})
        for info in textures.values():
            raw = str((info or {}).get("path", "") or "").strip()
            if raw and Path(raw).is_file():
                return True
        return False

    context = getattr(session, "archive_refit_context", None) if session is not None else None
    if include_textures and archive_source is not None:
        missing = [sub for sub in getattr(mesh, "submeshes", ()) or () if not _has_disk_texture(sub)]
        if missing:
            try:
                from cdmw.services.blender_bridge.bodies import ArchiveBodies

                bodies = ArchiveBodies(archive_source)
                index = bodies.index()
            except Exception:  # noqa: BLE001
                bodies, index = None, None
            if index is not None and bodies is not None:
                grouped: dict[str, tuple[Any, list[Any]]] = {}
                for sub in missing:
                    entry, mesh_path = _session_submesh_entry_path(
                        sub,
                        context=context,
                        working_path=working_path,
                        bodies=bodies,
                    )
                    if entry is None or not mesh_path:
                        continue
                    grouped.setdefault(mesh_path.lower(), (entry, []))[1].append(sub)
                for idx, (entry, group_submeshes) in enumerate(grouped.values()):
                    attach_layered_archive_materials(
                        entry,
                        SimpleNamespace(submeshes=group_submeshes),
                        work_dir=work_dir / f"group_{idx}",
                        tex_dir=tex_dir,
                        bodies=bodies,
                        stop_event=stop_event,
                    )

    attach_session_game_material_provenance(
        mesh,
        working_path=working_path,
        archive_source=archive_source,
        session=session,
    )


__all__ = [
    "attach_archive_game_material_provenance",
    "attach_layered_archive_materials",
    "attach_pac_xml_fallback_textures",
    "attach_preview_core_materials",
    "attach_session_game_material_provenance",
    "find_model_sidecar_entry",
    "resolve_session_layered_materials",
]
