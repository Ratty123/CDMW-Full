"""Write the GLB + `package.json` CDMW sends to Blender, and keep CDMW's own companion.

CDMW's editable GLB (`export_glb`) already carries `_CDMW_VERTEX_ID`. The
bridge copy adds node extras naming each Part (`cdmw_asset_id`,
`cdmw_part_index`) so Blender identifies Parts by tag, not name (`P9`), and
gives Parts unique node names so CDMW's name matcher can never fall back to
positional order. The `.meta.json` companion stays in CDMW's private folder,
outside anything Blender writes (`I8`).
"""

from __future__ import annotations

import copy
import json
import shutil
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core import checks, glb_verify
from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_bytes, atomic_write_json

from .materials import repack_material_images, source_material_layout

PACKAGE_SCHEMA = "cdmw_blender_bridge_package_v1"


def _pack_glb_chunks(document: Mapping[str, Any], binary: bytes) -> bytes:
    return glb_verify.pack_glb_chunks(document, binary)


def rewrite_glb_json(data: bytes, edit) -> bytes:
    """Return `data` with its JSON chunk replaced by `edit(document)`; BIN is untouched."""

    document, binary = glb_verify.parse_glb(data)
    edit(document)
    return _pack_glb_chunks(document, binary)


def _part_nodes(document: Mapping[str, Any]) -> dict[int, int]:
    """glTF mesh index -> the node that instantiates it (first one)."""

    rows: dict[int, int] = {}
    for node_index, node in enumerate(document.get("nodes") or []):
        if "mesh" in node:
            rows.setdefault(int(node["mesh"]), node_index)
    return rows


def unique_part_names(names: Sequence[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for index, name in enumerate(names):
        base = str(name or f"Part {index}")
        if base in seen or names.count(name) > 1:
            out.append(f"{base} [{index}]")
        else:
            out.append(base)
        seen[base] = seen.get(base, 0) + 1
    return out


@dataclass
class PreparedAsset:
    asset_id: str
    stem: str
    glb_bytes: bytes
    parts: list[dict[str, Any]]
    #: unique bridge node name -> original submesh name
    renamed: dict[str, str] = field(default_factory=dict)
    display_name: str = ""


def prepare_asset_glb(
    data: bytes,
    *,
    asset_id: str,
    stem: str,
    part_facts: Sequence[Mapping[str, Any]] = (),
    display_name: str = "",
) -> PreparedAsset:
    """Tag a CDMW editable GLB for the bridge and describe each Part for `package.json`.

    `part_facts[i]` may carry `has_cloth_binding`, `has_jiggle`,
    `max_influences` and `normal_space` for glTF mesh `i` (= submesh `i`).
    """

    document, binary = glb_verify.parse_glb(data)
    meshes = document.get("meshes") or []
    nodes_by_mesh = _part_nodes(document)
    original = [str(m.get("name") or f"submesh_{i}") for i, m in enumerate(meshes)]
    unique = unique_part_names(original)
    renamed = {new: old for new, old in zip(unique, original) if new != old}

    nodes = document.get("nodes") or []
    for index, mesh in enumerate(meshes):
        mesh["name"] = unique[index]
        # Blender gives a skinned node's extras to an Empty it adds above the mesh object;
        # mesh extras land on the mesh datablock, so the Part is tagged either way.
        mesh_extras = dict(mesh.get("extras") or {})
        mesh_extras.update({"cdmw_asset_id": asset_id, "cdmw_part_index": index})
        mesh["extras"] = mesh_extras
        node_index = nodes_by_mesh.get(index)
        if node_index is None:
            continue
        node = nodes[node_index]
        if str(node.get("name") or "") in {original[index], ""}:
            node["name"] = unique[index]
        extras = dict(node.get("extras") or {})
        extras.update({"cdmw_asset_id": asset_id, "cdmw_part_index": index})
        node["extras"] = extras

    tables = glb_verify.part_tables_from_parsed(document, binary)
    document_materials = document.get("materials") or []
    parts = []
    for index, mesh in enumerate(meshes):
        name = str(mesh["name"])
        node = nodes[nodes_by_mesh[index]] if index in nodes_by_mesh else {}
        facts = dict(part_facts[index]) if index < len(part_facts) else {}
        weights_omitted = bool(facts.get("weights_omitted", False))
        is_skinned = False if weights_omitted else ("skin" in node or bool(facts.get("skinned")))
        if (is_skinned and facts.get("pac_bind_positions") and "skin" in node
                and not any(key in node for key in ("matrix", "translation", "scale", "rotation"))
                and len(mesh.get("primitives", ())) == 1 and not mesh["primitives"][0].get("targets")):
            # Blender skins positions into its reconstructed bind pose on import.
            # Only these PAC meshes already have coordinates in rest space.
            mesh["extras"]["cdmw_pac_bind_positions"] = True
        palette: list[str] = []
        if is_skinned and facts.get("palette"):
            palette = [str(n) for n in facts["palette"]]
        elif is_skinned and "skin" in node:
            skin = document["skins"][int(node["skin"])]
            palette = [str(nodes[j].get("name") or "") for j in skin.get("joints", [])]
        table = tables[name]
        mat_prov_primary: dict[str, Any] | None = None
        mat_prov_by_name: dict[str, dict[str, Any]] = {}
        for prim in mesh.get("primitives") or ():
            mat_idx = prim.get("material")
            if isinstance(mat_idx, int) and 0 <= mat_idx < len(document_materials):
                mat_doc = document_materials[mat_idx] or {}
                prov = (mat_doc.get("extras") or {}).get("cdmw_game_material")
                if isinstance(prov, Mapping):
                    prov_copy = dict(prov)
                    if mat_prov_primary is None:
                        mat_prov_primary = prov_copy
                    mat_name = str(mat_doc.get("name") or "").strip()
                    if mat_name:
                        mat_prov_by_name[mat_name] = prov_copy
        row = {
            "asset_id": asset_id, "part_index": index,
            "source_part_index": int(facts.get("source_part_index", index)),
            "name": original[index], "mesh": name,
            "node": str(node.get("name") or name), "vertex_count": table["vertex_count"],
            **{key: table[key] for key in ("topology", "repeated_triangles", "topology_once") if key in table},
            "source_normals": table["source_normals"],
            "skinned": is_skinned, "palette": palette,
            "weights_omitted": weights_omitted,
            "has_cloth_binding": bool(facts.get("has_cloth_binding", False)),
            "has_jiggle": bool(facts.get("has_jiggle", False)),
            "normal_space": str(facts.get("normal_space", "directx")),
            # A worn set is one GLB; each Part names the piece (source PAC) it belongs to.
            "piece": str(facts.get("piece") or asset_id),
            "piece_stem": str(facts.get("piece_stem") or stem),
        }
        if facts.get("piece_source_path"):
            row["piece_source_path"] = str(facts["piece_source_path"])
            if "piece_part_index" in facts:
                row["piece_part_index"] = int(facts["piece_part_index"])
        if facts.get("material_layout"):
            row["material_layout"] = facts["material_layout"]
        if mat_prov_primary is not None:
            row["material_provenance"] = mat_prov_primary
        if mat_prov_by_name:
            row["material_provenance_by_name"] = mat_prov_by_name
        if facts.get("piece_display_name"):
            row["piece_display_name"] = str(facts["piece_display_name"])
        row["max_influences"] = int(facts.get("max_influences") or checks.max_influences_for(row))
        if is_skinned and facts.get("vertex_influence_limits"):
            row["vertex_influence_limits"] = facts["vertex_influence_limits"]
        parts.append(row)
    binary = repack_material_images(document, binary, parts)
    return PreparedAsset(
        asset_id=asset_id,
        stem=stem,
        glb_bytes=_pack_glb_chunks(document, binary),
        parts=parts,
        renamed=renamed,
        display_name=str(display_name or "").strip(),
    )


def normal_space_for_submesh(part: object) -> str:
    """Return 'opengl' when the exported glTF normal map will be OpenGL +Y, else 'directx'."""

    normal_path = str(getattr(part, "preview_normal_texture_path", "") or "").strip()
    if not normal_path:
        for slot_kind, slot_val in tuple(getattr(part, "texture_slots", ()) or ()):
            if str(slot_kind or "").strip().lower() == "normal" and slot_val:
                normal_path = str(slot_val).strip()
                break
    if not normal_path:
        interchange = getattr(part, "interchange_material", None)
        if isinstance(interchange, Mapping):
            norm_info = (interchange.get("textures") or {}).get("normalTexture") or {}
            if isinstance(norm_info, Mapping):
                if str(norm_info.get("normal_space", "") or "").strip().lower() == "opengl":
                    return "opengl"
                normal_path = str(norm_info.get("path", "") or "").strip()
    if not normal_path:
        from cdmw.modding.mesh_interchange_materials import preview_core_normal_path

        normal_path = preview_core_normal_path(part)
    norm_space_attr = str(getattr(part, "preview_normal_texture_space", "") or "").strip().lower()
    norm_policy = str(getattr(part, "preview_normal_y_policy", "") or "").strip().lower()
    # prepare_interchange_material decodes .dds normals to OpenGL +Y PNGs, and
    # glTF/preview PNGs are already OpenGL +Y unless explicitly tagged DirectX.
    is_opengl_normal = bool(normal_path) and (
        norm_space_attr in {"green_up", "opengl", "ogl"}
        or norm_policy == "invert_green_for_directx"
        or normal_path.lower().endswith((".dds", ".png"))
    )
    return "opengl" if is_opengl_normal else "directx"


def sync_normal_space_from_sidecar(metadata_path: Path, part_facts: list[dict[str, Any]]) -> None:
    """Propagate actual exported OpenGL normal_space from GLB sidecar to bridge `part_facts`."""

    try:
        payload = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    normal_spaces = payload.get("interchange_normal_spaces")
    if isinstance(normal_spaces, Sequence) and not isinstance(normal_spaces, (str, bytes)):
        for idx, space in enumerate(normal_spaces):
            if idx >= len(part_facts):
                break
            if str(space or "").strip().lower() == "opengl":
                part_facts[idx]["normal_space"] = "opengl"
    submesh_groups = []
    lods = payload.get("lods")
    if isinstance(lods, Sequence) and not isinstance(lods, (str, bytes)) and lods:
        first_lod = lods[0]
        if isinstance(first_lod, Mapping) and isinstance(first_lod.get("submeshes"), Sequence):
            submesh_groups.append(first_lod["submeshes"])
    if isinstance(payload.get("submeshes"), Sequence):
        submesh_groups.append(payload["submeshes"])
    for entries in submesh_groups:
        for idx, entry in enumerate(entries):
            if idx >= len(part_facts) or not isinstance(entry, Mapping):
                break
            norm_info = ((entry.get("interchange_material") or {}).get("textures") or {}).get("normalTexture") or {}
            if str(norm_info.get("normal_space", "") or "").strip().lower() == "opengl":
                part_facts[idx]["normal_space"] = "opengl"


def pac_part_facts(mesh: object, original_data: bytes | None) -> list[dict[str, Any]]:
    """Cloth facts per Part from the source PAC's 40-byte records."""

    from cdmw.modding.mesh_pac_skin_contract import pac_skin_row_capacity
    from cdmw.modding.pac_cloth import decode_pac_cloth_binding

    skeleton = getattr(mesh, "interchange_skeleton", None)
    bones = tuple(getattr(skeleton, "bones", ()) or ()) if skeleton is not None else ()
    mesh_palette = tuple(getattr(mesh, "interchange_bone_palette", ()) or ())
    resolved_palette = [
        str(getattr(bones[ordinal], "name", ""))
        for ordinal in mesh_palette
        if 0 <= int(ordinal) < len(bones) and str(getattr(bones[ordinal], "name", ""))
    ]
    rows = []
    for part in getattr(mesh, "submeshes", ()) or ():
        cloth = False
        limit = None
        capacities = []
        stride = int(getattr(part, "source_vertex_stride", 0) or 0)
        offsets = tuple(getattr(part, "source_vertex_offsets", ()) or ())
        if original_data and stride == 40 and offsets:
            for offset in offsets:
                offset = int(offset)
                if offset < 0 or offset + 40 > len(original_data):
                    continue
                capacities.append(pac_skin_row_capacity(original_data, offset))
                try:
                    binding = decode_pac_cloth_binding(original_data, offset)
                except ValueError:
                    binding = None
                if binding is not None and any(binding[2]):
                    cloth = True
            if capacities:
                limit = min(capacities)
        part_row: dict[str, Any] = {
            "has_cloth_binding": cloth,
            "max_influences": checks.CLOTH_RETAINED_MAX_INFLUENCES if cloth else limit,
            "normal_space": normal_space_for_submesh(part),
        }
        # A PAC can mix cloth and ordinary vertices within one Part. The GLB
        # writes _CDMW_VERTEX_ID in this order. The scalar stays conservative
        # for older peers or when there is no complete source correspondence.
        if capacities and len(capacities) == len(offsets) == len(getattr(part, "vertices", ()) or ()):
            part_row["pac_bind_positions"] = True
            if len(set(capacities)) > 1:
                part_row["vertex_influence_limits"] = "".join(map(str, capacities))
        layout = source_material_layout(part)
        if layout:
            part_row["material_layout"] = layout
        part_bones = tuple(getattr(part, "bone_indices", ()) or ())
        if resolved_palette and (part_bones or bool(getattr(part, "skin_weights", None))):
            part_row["palette"] = list(resolved_palette)
            part_row["skinned"] = True
        rows.append(part_row)
    return rows


def rename_private_sidecar(sidecar_path: Path, renamed: Mapping[str, str]) -> None:
    """Give CDMW's own companion the unique bridge names the GLB now carries."""

    if not renamed:
        return
    payload = json.loads(Path(sidecar_path).read_text(encoding="utf-8"))
    by_original: dict[str, list[str]] = {}
    for new, old in renamed.items():
        by_original.setdefault(old, []).append(new)
    for entry in payload.get("submeshes", []) or []:
        if not isinstance(entry, dict):
            continue
        index = entry.get("submesh_index")
        name = str(entry.get("name", ""))
        for new in by_original.get(name, []):
            if new.endswith(f" [{index}]"):
                entry["name"] = new
    atomic_write_json(Path(sidecar_path), payload)


def write_package(link_root: Path, private_root: Path, generation: int, assets: Sequence[PreparedAsset], *,
                  sidecars: Mapping[str, Path], extras: Mapping[str, Any] | None = None,
                  reference_glb: Path | None = None) -> dict[str, Any]:
    """Publish `packages/<gen>/` in the link folder and CDMW's companions privately.

    Returns the `package_ready` body: file refs plus summary counts.
    """

    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import file_ref

    folder = Path(link_root) / "packages" / f"{int(generation):04d}"
    private = Path(private_root) / "packages" / f"{int(generation):04d}"
    staging = folder.with_name(folder.name + ".staging")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    private.mkdir(parents=True, exist_ok=True)
    package: dict[str, Any] = {"schema": PACKAGE_SCHEMA, "generation": int(generation), "assets": [], "parts": []}
    package.update(copy.deepcopy(dict(extras or {})))
    for asset in assets:
        glb_name = f"{asset.asset_id}.glb"
        atomic_write_bytes(staging / glb_name, asset.glb_bytes)
        companion = private / f"{asset.asset_id}.glb.meta.json"
        shutil.copyfile(sidecars[asset.asset_id], companion)
        rename_private_sidecar(companion, asset.renamed)
        (private / f"{asset.asset_id}.glb").write_bytes(asset.glb_bytes)
        asset_entry: dict[str, Any] = {
            "asset_id": asset.asset_id,
            "stem": asset.stem,
            "glb": glb_name,
            "renamed": dict(asset.renamed),
        }
        if asset.display_name:
            asset_entry["display_name"] = asset.display_name
        package["assets"].append(asset_entry)
        package["parts"].extend(asset.parts)
    if reference_glb is not None:
        shutil.copyfile(reference_glb, staging / "reference.glb")
        package["reference"] = "reference.glb"
    atomic_write_json(staging / "package.json", package)
    if folder.exists():
        shutil.rmtree(folder)
    staging.replace(folder)
    files = [file_ref(link_root, folder / "package.json", role="package")]
    for asset in package["assets"]:
        files.append(file_ref(link_root, folder / asset["glb"], role="asset", asset_id=asset["asset_id"]))
    if reference_glb is not None:
        files.append(file_ref(link_root, folder / "reference.glb", role="reference"))
    return {"generation": int(generation), "files": files, "assets": len(package["assets"]),
            "parts": len(package["parts"])}


__all__ = ["PACKAGE_SCHEMA", "PreparedAsset", "normal_space_for_submesh", "pac_part_facts", "prepare_asset_glb",
           "rename_private_sidecar", "rewrite_glb_json", "sync_normal_space_from_sidecar", "unique_part_names", "write_package"]
