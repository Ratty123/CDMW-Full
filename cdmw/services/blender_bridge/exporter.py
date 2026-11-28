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
from typing import Any, Mapping, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_json
from cdmw.core.atomic_file import atomic_write_bytes

_SAFE_TITLE = re.compile(r"[^A-Za-z0-9_.\- ]+")


def sanitize_mod_title(title: str) -> str:
    cleaned = _SAFE_TITLE.sub("_", str(title or "").strip()).strip(" ._-")
    return cleaned or "Blender_Mod"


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
        from cdmw.modding.mesh_pac_builder import build_pac
        from cdmw.modding.mesh_pac_topology_builder import PacTopologyRebuildBlocked, build_pac_topology_rebuild
        from cdmw.modding.mesh_pam_builder import build_pam
        from cdmw.modding.mesh_pamlod_builder import build_pamlod
        from cdmw.modding.scene_gltf_import import import_gltf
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
                edited_mesh = import_glb_with_sidecar(staged_glb)
            else:
                edited_mesh = import_gltf(staged_glb, preserve_authoring=True).mesh

        try:
            from cdmw.modding.mesh_interchange_identity import recover_returned_vertex_splits

            edited_mesh = recover_returned_vertex_splits(edited_mesh, original_mesh)
        except Exception:  # noqa: BLE001 - fall back to raw imported topology below
            pass

        same_topology = len(edited_mesh.submeshes) == len(original_mesh.submeshes) and all(
            len(a.vertices) == len(b.vertices)
            and [tuple(f) for f in a.faces] == [tuple(f) for f in b.faces]
            for a, b in zip(edited_mesh.submeshes, original_mesh.submeshes)
        )
        effective_route = ("edit" if same_topology else "replacement") if route == "auto" else str(route)

        if effective_route == "edit":
            if not same_topology:
                raise ValueError("Topology changed; choose Full Replacement or switch to Replacement mode.")
            merged = copy_edited_channels(
                original_mesh,
                edited_mesh,
                set(range(len(original_mesh.submeshes))),
            )
            if ext == ".pac":
                return build_pac(merged, original_bytes), "edit", warnings
            if ext == ".pam":
                return build_pam(merged, original_bytes), "edit", warnings
            if ext == ".pamlod":
                return build_pamlod(merged, original_bytes), "edit", warnings
            raise ValueError(f"Unsupported mesh format for direct export: {ext}")

        if effective_route == "replacement":
            if ext != ".pac":
                raise ValueError(
                    f"Direct topology replacement supports .pac meshes; open {ext} edits in CDMW Mesh Editor instead."
                )
            try:
                rebuilt = build_pac_topology_rebuild(original_mesh, edited_mesh, original_bytes)
                warnings.append("Built topology replacement .pac directly from Blender.")
                return rebuilt, "replacement", warnings
            except PacTopologyRebuildBlocked as exc:
                raise ValueError(
                    f"Direct topology rebuild could not handle this swap ({exc}); click Open in CDMW to finish in Mesh Editor."
                ) from exc

        raise ValueError(f"Unsupported direct mesh export route: {effective_route!r}")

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
    ) -> tuple[Path, list[str]]:
        """Write a DMM-ready mod folder without touching `.paz`/`.pamt` game archives."""

        if not entries_payloads:
            raise ValueError("Nothing was supplied to package into a DMM mod.")
        from cdmw.core.protected_roots import check_writable

        title = sanitize_mod_title(mod_title)
        root = Path(output_root)
        mod_dir = root / title
        check_writable(mod_dir)
        mod_dir.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []

        all_archive_entries = all(
            entry is not None and hasattr(entry, "compression_type") and hasattr(entry, "basename")
            for entry, _rel, _data in entries_payloads
        )
        if all_archive_entries:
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
                "generator": "Crimson Desert Mod Workbench - Blender Bridge",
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
            clean_rel = str(rel_path or "asset.pac").replace("\\", "/").strip("/")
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
                "generator": "Crimson Desert Mod Workbench - Blender Bridge",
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
