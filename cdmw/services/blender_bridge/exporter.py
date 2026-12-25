"""Direct safe binary exporter & DMM Mod Builder for Blender Studio.

Runs on the Hub worker thread (CDMW GUI or headless bridge daemon). Reuses
CDMW's exact mesh/PAA/DMM writers and never modifies `.paz` or `.pamt` archives.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_json
from cdmw.core.atomic_file import atomic_write_bytes

_SAFE_TITLE = re.compile(r"[^A-Za-z0-9_.\- ]+")


#: Written into the manifest of every mod folder this exporter makes.
MOD_GENERATOR = "Crimson Desert Mod Workbench - Blender Bridge"


def sanitize_mod_title(title: str) -> str:
    cleaned = _SAFE_TITLE.sub("_", str(title or "").strip()).strip(" ._-")
    return cleaned or "Blender_Mod"


def _mod_manifest(mod_dir: Path) -> dict[str, Any]:
    try:
        manifest = json.loads((mod_dir / "manifest.json").read_text(encoding="utf-8"))
        return {**manifest, "overrides": [str(path) for path in manifest.get("overrides") or ()]}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def mod_pieces(mod_dir: Path) -> list[str]:
    """The models and clips a built mod folder holds, without the material files that belong to them."""

    return [path for path in _mod_manifest(mod_dir).get("overrides", ()) if not path.lower().endswith("_xml")]


def _pieces_to_keep(
    mod_dir: Path, payloads: Sequence[tuple[Any | None, str, bytes]], entry_for: Callable[[str], Any] | None,
) -> list[tuple[Any | None, str, bytes]]:
    """What a mod of that name already holds besides the piece being built, as payloads to pack again.

    An outfit is built piece by piece, so a build adds to its own earlier mod and only replaces the
    piece it is about. A folder that holds anything else is left alone.
    """

    if not mod_dir.exists() or (mod_dir.is_dir() and not any(mod_dir.iterdir())):
        return []
    manifest = _mod_manifest(mod_dir)
    before = manifest.get("overrides") or []

    def refuse() -> ValueError:
        holds = f"a mod for {PurePosixPath(sorted(before)[0]).name}" if before else "other files"
        return ValueError(f"The folder {mod_dir.name} already holds {holds}. Choose another Mod Name.")

    if str(manifest.get("generator") or "") != MOD_GENERATOR:
        raise refuse()

    # The material file of a piece goes with it: a build without new materials takes the old ones out again.
    built = {_clean_path(path).lower() for _entry, path, _data in payloads}
    materials = {f"{PurePosixPath(path).name}_xml" for path in built}
    kept = [path for path in before
            if path.lower() not in built and PurePosixPath(path.lower()).name not in materials]
    if not kept:
        return []
    in_archive = manifest.get("structure") == "archive_group"
    if in_archive != _all_in_archive(payloads):
        raise refuse()
    from cdmw.services.new_item_mod_base import mod_folder_payloads

    held = mod_folder_payloads(mod_dir)
    rows: list[tuple[Any | None, str, bytes]] = []
    for path in kept:
        entry = entry_for(path.lower()) if in_archive and entry_for is not None else None
        payload = held.get(path.lower())
        if payload is None or (in_archive and entry is None):
            raise refuse()
        rows.append((entry, path, payload.read_bytes()))
    return rows


def _clean_path(path: str) -> str:
    return str(path or "asset.pac").replace("\\", "/").strip("/")


def _all_in_archive(payloads: Sequence[tuple[Any | None, str, bytes]]) -> bool:
    return all(entry is not None and hasattr(entry, "compression_type") and hasattr(entry, "basename")
               for entry, _path, _data in payloads)


class BlenderDirectExporter:
    """Builds `.pac`/`.pam`/`.pamlod`/`.paa` payloads and DMM mod folders from Blender GLBs."""

    def export_mesh_bytes(
        self,
        *,
        glb_path: Path,
        sidecar_path: Path | None,
        original_bytes: bytes,
        source_path: str,
        route: str = "auto",
    ) -> tuple[bytes, str, list[str]]:
        from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar
        from cdmw.modding.mesh_importer import _load_obj_neutral_appearance
        from cdmw.modding.mesh_pac_builder import build_pac
        from cdmw.modding.mesh_pac_topology_builder import PacTopologyRebuildBlocked, build_pac_topology_rebuild
        from cdmw.modding.mesh_pam_builder import build_pam
        from cdmw.modding.mesh_pamlod_builder import build_pamlod
        from cdmw.modding.scene_gltf_import import import_gltf
        from cdmw.services.blender_bridge.deleted_faces import (
            deleted_face_count,
            fold_deleted_faces,
            with_deleted_faces,
        )
        from cdmw.services.blender_bridge.returns import copy_edited_channels
        from cdmw.services.mesh_service import MeshService

        warnings: list[str] = []
        service = MeshService()
        norm = str(source_path or "").replace("\\", "/").strip()
        ext = PurePosixPath(norm).suffix.lower() or ".pac"
        original_mesh = service.load_mesh_bytes(original_bytes, norm, run_roundtrip=False)

        with tempfile.TemporaryDirectory(prefix="cdmw-direct-exp-") as tmp_dir:
            work = Path(tmp_dir)
            staged_glb = work / Path(glb_path).name
            shutil.copyfile(glb_path, staged_glb)
            if sidecar_path is not None and Path(sidecar_path).is_file():
                shutil.copyfile(sidecar_path, work / f"{staged_glb.name}.meta.json")
                try:
                    edited_mesh = import_glb_with_sidecar(staged_glb)
                except ValueError:
                    edited_mesh = import_gltf(staged_glb, preserve_authoring=True).mesh
            else:
                edited_mesh = import_gltf(staged_glb, preserve_authoring=True).mesh

        try:
            from cdmw.modding.mesh_interchange_identity import recover_returned_vertex_splits

            edited_mesh = recover_returned_vertex_splits(edited_mesh, original_mesh)
        except Exception:  # noqa: BLE001 - fall back to raw imported topology below
            pass

        recorded = (getattr(edited_mesh, "_cdmw_obj_sidecar_payload", None) or {}).get("neutral_appearance")
        if recorded is not None:
            # The model was sent in the shape the character is displayed in; the file holds the bind pose.
            edited_mesh = _load_obj_neutral_appearance(recorded).to_source(edited_mesh, original_mesh)

        norm_target = norm.replace("\\", "/").strip("/").lower()
        for sub in getattr(edited_mesh, "submeshes", ()) or ():
            inter = getattr(sub, "interchange_material", None)
            extras = inter.get("extras") if isinstance(inter, Mapping) else None
            prov = extras.get("cdmw_game_material") if isinstance(extras, Mapping) else None
            donor_mesh = str((prov or {}).get("source_mesh_path") or "").replace("\\", "/").strip("/").lower()
            if donor_mesh and norm_target and donor_mesh != norm_target:
                warnings.append(
                    "Kitbashed parts from another game asset retain target shaders during direct export. Open in CDMW and choose Existing Game Materials to transplant donor .pac_xml materials and dye wiring."
                )
                break

        same_topology = len(edited_mesh.submeshes) == len(original_mesh.submeshes) and all(
            len(a.vertices) == len(b.vertices)
            and [tuple(f) for f in a.faces] == [tuple(f) for f in b.faces]
            for a, b in zip(edited_mesh.submeshes, original_mesh.submeshes)
        )
        effective_route = ("edit" if same_topology else "replacement") if route == "auto" else str(route)

        if effective_route == "edit" and not same_topology:
            raise ValueError("Triangles were added, removed or rearranged. Click Send to CDMW to finish it there.")
        if effective_route not in {"edit", "replacement"}:
            raise ValueError(f"Unsupported direct mesh export route: {effective_route!r}")

        if same_topology:
            # A replacement can keep every triangle, such as a piece that only took over another
            # piece's material. The exact writer handles it and keeps more of the source.
            merged = copy_edited_channels(
                original_mesh,
                edited_mesh,
                set(range(len(original_mesh.submeshes))),
            )
            if ext == ".pac":
                return self._repaired(original_bytes, build_pac(merged, original_bytes), warnings), effective_route, warnings
            if ext == ".pam":
                return build_pam(merged, original_bytes), effective_route, warnings
            if ext == ".pamlod":
                return build_pamlod(merged, original_bytes), effective_route, warnings
            raise ValueError(f"Unsupported mesh format for direct export: {ext}")

        if ext != ".pac":
            raise ValueError(
                f"Triangles of this {ext} piece were added, removed or rearranged, which only the Mesh Editor "
                "can write. Click Send to CDMW to finish it there."
            )
        trimmed = with_deleted_faces(edited_mesh, original_mesh)
        if trimmed is None:
            raise ValueError(
                "Direct export can move vertices and delete faces; this edit adds, joins or kitbashes geometry. "
                "Click Send to CDMW to map parts and transplant donor shaders via Existing Game Materials."
            )
        try:
            rebuilt = build_pac_topology_rebuild(original_mesh, trimmed, original_bytes)
        except PacTopologyRebuildBlocked as exc:
            try:
                rebuilt = fold_deleted_faces(trimmed, original_mesh, original_bytes)
            except ValueError:
                raise ValueError(f"Direct export cannot write this edit exactly ({exc}). "
                                 "Click Send to CDMW to build it there.") from exc
        removed = deleted_face_count(trimmed, original_mesh)
        if removed:
            warnings.append(
                f"{removed:,} removed triangle(s) are gone from the close-up model. "
                "The simpler models the game shows from far away still have them."
            )
        return self._repaired(original_bytes, rebuilt, warnings), effective_route, warnings

    @staticmethod
    def _repaired(original_bytes: bytes, rebuilt: bytes, warnings: list[str]) -> bytes:
        """The piece with the LODs rebuilt that a CDMW version before 0.12.0-alpha.6 broke."""
        from cdmw.modding.pac_lod_repair import repair_edited_pac

        try:
            rebuilt, repaired = repair_edited_pac(original_bytes, rebuilt)
        except ValueError as exc:
            warnings.append(f"The broken LODs of this piece were not rebuilt: {exc}")
            return rebuilt
        if repaired:
            warnings.append(
                f"An older CDMW version broke the simpler models of {len(repaired)} part(s) that the game shows from "
                "far away. They now use the full model.")
        return rebuilt

    def inspect_dmm_material_transplants(
        self,
        *,
        glb_path: Path,
        sidecar_path: Path | None,
        original_bytes: bytes,
        source_path: str,
    ) -> tuple[dict[str, tuple[str, str]], bool]:
        """Return unambiguous 1:1 `{target_wrapper: (donor_sidecar_or_mesh, donor_wrapper)}` and `ambiguous` flag."""

        from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar
        from cdmw.modding.mesh_parser import parse_mesh
        from cdmw.modding.scene_gltf_import import import_gltf

        norm_target = str(source_path or "").replace("\\", "/").strip("/").casefold()
        original_mesh = parse_mesh(original_bytes, source_path)
        with tempfile.TemporaryDirectory(prefix="cdmw-direct-prov-") as tmp_dir:
            work = Path(tmp_dir)
            staged_glb = work / Path(glb_path).name
            shutil.copyfile(glb_path, staged_glb)
            if sidecar_path is not None and Path(sidecar_path).is_file():
                shutil.copyfile(sidecar_path, work / f"{staged_glb.name}.meta.json")
                try:
                    edited_mesh = import_glb_with_sidecar(staged_glb)
                except ValueError:
                    edited_mesh = import_gltf(staged_glb, preserve_authoring=True).mesh
            else:
                edited_mesh = import_gltf(staged_glb, preserve_authoring=True).mesh
        try:
            from cdmw.modding.mesh_interchange_identity import recover_returned_vertex_splits

            edited_mesh = recover_returned_vertex_splits(edited_mesh, original_mesh)
        except Exception:  # noqa: BLE001
            pass

        if len(edited_mesh.submeshes) != len(original_mesh.submeshes):
            has_foreign = False
            for sub in getattr(edited_mesh, "submeshes", ()) or ():
                extras = (getattr(sub, "interchange_material", None) or {}).get("extras") or {}
                prov = extras.get("cdmw_game_material") if isinstance(extras, Mapping) else None
                dmesh = str((prov or {}).get("source_mesh_path") or "").replace("\\", "/").strip("/").casefold()
                if dmesh and dmesh != norm_target:
                    has_foreign = True
                    break
            return {}, has_foreign

        transplants_by_key: dict[str, tuple[str, tuple[str, str]]] = {}
        untouched_keys: set[str] = set()
        for orig_sub, ed_sub in zip(original_mesh.submeshes, edited_mesh.submeshes):
            target_wrapper = str(getattr(orig_sub, "name", "") or getattr(orig_sub, "material", "") or "").strip()
            target_key = target_wrapper.casefold()
            inter = getattr(ed_sub, "interchange_material", None)
            extras = inter.get("extras") if isinstance(inter, Mapping) else None
            prov = extras.get("cdmw_game_material") if isinstance(extras, Mapping) else None
            if not isinstance(prov, Mapping):
                if target_key:
                    untouched_keys.add(target_key)
                continue
            donor_mesh = str(prov.get("source_mesh_path") or "").replace("\\", "/").strip("/")
            donor_sidecar = str(prov.get("sidecar_path") or "").replace("\\", "/").strip("/")
            donor_wrapper = str(prov.get("wrapper_name") or "").strip()
            if not donor_mesh or donor_mesh.casefold() == norm_target or not donor_wrapper:
                if target_key:
                    untouched_keys.add(target_key)
                continue
            if not target_key:
                continue
            if target_key in untouched_keys:
                return {}, True
            key = (donor_sidecar or donor_mesh, donor_wrapper)
            prev_entry = transplants_by_key.get(target_key)
            if prev_entry is not None:
                prev = prev_entry[1]
                if (prev[0].casefold(), prev[1].casefold()) != (key[0].casefold(), key[1].casefold()):
                    return {}, True
                continue
            transplants_by_key[target_key] = (target_wrapper, key)
        if untouched_keys & transplants_by_key.keys():
            return {}, True
        return {wrap: key for wrap, key in transplants_by_key.values()}, False

    def export_animation_bytes(
        self,
        *,
        glb_path: Path,
        skeleton: Any,
        template_clip: Any,
    ) -> tuple[bytes, str, list[str]]:
        from tools.paa_motion.encode import encode_paa
        from tools.paa_motion.gltf_import import GltfImportError, import_animation

        if skeleton is None or template_clip is None:
            raise ValueError("Missing skeleton or original .paa template for animation export.")
        try:
            report = import_animation(glb_path, skeleton, template_clip)
        except GltfImportError as exc:
            raise ValueError(str(exc)) from exc
        data = encode_paa(report.clip)
        note = f"Encoded {len(report.matched)} animated bone(s), {report.seconds:.2f} s."
        return data, "animation", [note]

    @staticmethod
    def write_game_file(output_path: Path | str, data: bytes) -> Path:
        from cdmw.core.protected_roots import check_writable

        target = Path(output_path)
        if target.suffix.lower() not in {".pac", ".pam", ".pamlod", ".paa"}:
            raise ValueError(f"Unsupported game output file extension: {target.suffix or '<none>'}")
        check_writable(target)
        atomic_write_bytes(target, data)
        return target

    @staticmethod
    def build_dmm_mod(
        *,
        entries_payloads: Sequence[tuple[Any | None, str, bytes]],
        output_root: Path | str,
        mod_title: str,
        game_root: Path | None = None,
        entry_for: Callable[[str], Any] | None = None,
    ) -> tuple[Path, list[str]]:
        """Write a DMM-ready mod folder without touching `.paz`/`.pamt` game archives.

        A mod of the same name that Blender built keeps its other pieces; `entry_for` finds their
        archive entries by path.
        """

        if not entries_payloads:
            raise ValueError("Nothing was supplied to package into a DMM mod.")
        from cdmw.core.protected_roots import check_writable

        title = sanitize_mod_title(mod_title)
        root = Path(output_root)
        mod_dir = root / title
        check_writable(mod_dir)
        kept = _pieces_to_keep(mod_dir, entries_payloads, entry_for)
        built_for = _mod_manifest(mod_dir).get("target_game") if kept else None
        entries_payloads = [*kept, *entries_payloads]
        mod_dir.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []

        if _all_in_archive(entries_payloads):
            from cdmw.domain.archives.mutation import ArchivePatchRequest
            from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

            requests = [
                ArchivePatchRequest(entry=entry, payload_data=data)
                for entry, _rel, data in entries_payloads
            ]
            result = export_archive_overlay_package(
                requests,
                package_root=mod_dir,
                game_root=game_root,
                for_dmm=True,
            )
            if built_for and result.target_game and built_for != result.target_game:
                warnings.append("The game was updated since the other pieces in this mod were built. Build those again too.")
            manifest = {
                "format": "v1",
                "schema_version": 1,
                "kind": "archive_override_mod",
                "name": title,
                "title": title,
                "game": "Crimson Desert",
                "target_game": result.target_game,
                "version": "1.0.0",
                "author": "",
                "description": f"Exported from Blender via CDMW ({result.file_count} file(s)).",
                "generator": MOD_GENERATOR,
                "files_dir": ".",
                "manager_targets": ["dmm"],
                "manager_target_labels": ["Definitive Mod Manager"],
                "structure": "archive_group",
                "archive_group": result.group,
                "file_count": result.file_count,
                "overrides": list(result.paths),
            }
            atomic_write_json(mod_dir / "manifest.json", manifest)
            atomic_write_json(
                mod_dir / "modinfo.json",
                {
                    "name": title,
                    "title": title,
                    "version": "1.0.0",
                    "author": "",
                    "description": manifest["description"],
                },
            )
            return mod_dir, warnings

        manifest_files: list[dict[str, Any]] = []
        for _entry, rel_path, data in entries_payloads:
            clean_rel = _clean_path(rel_path)
            dest = (mod_dir / clean_rel).resolve()
            if mod_dir.resolve() not in dest.parents:
                clean_rel = PurePosixPath(clean_rel).name or "asset.pac"
                dest = mod_dir / clean_rel
            atomic_write_bytes(dest, data)
            manifest_files.append({"path": clean_rel, "size": len(data)})
        overrides = [item["path"] for item in manifest_files]
        description = f"Loose files exported from Blender via CDMW ({len(overrides)} file(s))."
        atomic_write_json(
            mod_dir / "manifest.json",
            {
                "format": "v1",
                "schema_version": 1,
                "kind": "archive_loose_mod",
                "name": title,
                "title": title,
                "game": "Crimson Desert",
                "version": "1.0.0",
                "author": "",
                "description": description,
                "generator": MOD_GENERATOR,
                "files_dir": ".",
                "manager_targets": ["dmm"],
                "manager_target_labels": ["Definitive Mod Manager"],
                "structure": "game_relative",
                "file_count": len(overrides),
                "overrides": overrides,
            },
        )
        atomic_write_json(
            mod_dir / "modinfo.json",
            {
                "name": title,
                "title": title,
                "version": "1.0.0",
                "author": "",
                "description": description,
            },
        )
        atomic_write_json(
            mod_dir / "cdmw_mod_manifest.json",
            {"title": title, "source": "blender_bridge_v3", "files": manifest_files},
        )
        warnings.append("Saved loose mod files (imported locally without a mounted archive index).")
        return mod_dir, warnings


__all__ = ["BlenderDirectExporter", "sanitize_mod_title"]
