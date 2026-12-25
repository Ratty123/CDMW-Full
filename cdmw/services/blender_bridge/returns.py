"""Stage, verify, review and apply what Blender sends back.

A return is copied out of the Blender-writable link folder into CDMW's
private folder before anything reads it, verified there (size, SHA-256, GLB
structure, vertex ids, influence limits, Part names), and only then imported.
The `.meta.json` companion is always CDMW's own copy (`I8`).
"""

from __future__ import annotations

import hashlib
import io
import math
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core import checks, glb_verify
from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_bytes
from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import ProtocolError, TEXTURE_ROLES, resolve_payload

#: A cloth-bound Part whose vertices moved further than this share of its size is "heavily displaced".
CLOTH_DISPLACEMENT_RATIO = 0.05
MOVE_EPSILON = 1e-6


class ReturnRefused(ValueError):
    """The return cannot be applied; the message names why and which Part."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StagedAsset:
    asset_id: str
    glb: Path
    companion: Path | None
    renamed: Mapping[str, str]
    verification: Mapping[str, Any]


@dataclass(frozen=True)
class StagedReturn:
    link_id: str
    seq: int
    route: str
    generation: int
    token: str
    folder: Path
    assets: tuple[StagedAsset, ...]
    textures: Mapping[str, Path] = field(default_factory=dict)
    blender_summary: Mapping[str, Any] = field(default_factory=dict)
    include_textures: bool = False
    texture_warnings: tuple[str, ...] = ()
    baked_preview_modified_keys: frozenset[str] = frozenset()


def _package_rows(package: Mapping[str, Any], asset_id: str) -> list[Mapping[str, Any]]:
    return [row for row in package.get("parts", ()) if str(row.get("asset_id")) == asset_id]


def texture_parts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Look up a returned texture's asset:part prefix in the original package."""
    return {f"{row['asset_id']}:{row['part_index']}": row for row in rows
            if "asset_id" in row and "part_index" in row}


def _check_png(data: bytes, name: str) -> None:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ReturnRefused("TEXTURE_PNG", f"{name} could not be read as a PNG.") from exc


def _truncate_blender_id_name(name: str) -> str:
    encoded = str(name).encode("utf-8")
    if len(encoded) <= 63:
        return str(name)
    cut = encoded[:63]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return str(name)[:63]


def stage_return(link_root: Path, private_root: Path, message: Mapping[str, Any], package: Mapping[str, Any]) -> StagedReturn:
    body = message["body"]
    route = str(body["route"])
    generation = int(body.get("generation", -1))
    folder = Path(private_root) / "returns" / f"{int(message['seq']):06d}"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    assets_by_id = {str(a["asset_id"]): a for a in package.get("assets", ())}
    asset_order = {asset_id: index for index, asset_id in enumerate(assets_by_id)}
    sent_parts = texture_parts(package.get("parts", ()))
    if route != "new_item" and generation != int(package.get("generation", -2)):
        raise ReturnRefused("SUPERSEDED", "CDMW sent this mesh to Blender again after your edit. Check your "
                                          "edit in Blender, then send it once more.")
    staged_assets = []
    textures: dict[str, Path] = {}
    baked_preview_modified_keys: set[str] = set()
    digest = hashlib.sha256(f"{message['link_id']}:{message['seq']}:{route}".encode())
    try:
        for ref in body.get("files", ()):
            role = str(ref.get("role", "asset"))
            source = resolve_payload(link_root, ref)
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != ref["sha256"]:
                raise ReturnRefused("PAYLOAD_DIGEST", f"{ref['path']} changed while CDMW copied it.")
            digest.update(ref["sha256"].encode())
            if role == "texture":
                texture_role = str(ref.get("texture_role", ""))
                if texture_role not in TEXTURE_ROLES or not str(ref["path"]).lower().endswith(".png"):
                    raise ReturnRefused("TEXTURE_ROLE", f"{ref['path']} is not a role-mapped PNG.")
                asset_id, part_index = str(ref.get("asset_id", "")), ref.get("part_index")
                prefix = f"{asset_id}:{part_index}"
                if asset_id not in asset_order or type(part_index) is not int or prefix not in sent_parts:
                    raise ReturnRefused("TEXTURE_ROLE", f"{ref['path']} names no Part CDMW sent.")
                tex_key = f"{prefix}:{texture_role}"
                if tex_key in textures:
                    raise ReturnRefused("TEXTURE_ROLE", f"More than one texture was sent for {tex_key}.")
                _check_png(data, str(ref["path"]))
                # Staged names never carry text from the message.
                target = folder / f"asset{asset_order[asset_id]}-part{part_index}-{texture_role}.png"
                atomic_write_bytes(target, data)
                textures[tex_key] = target
                if ref.get("baked_preview_modified"):
                    baked_preview_modified_keys.add(tex_key)
                continue
            asset_id = str(ref.get("asset_id", ""))
            asset = assets_by_id.get(asset_id)
            if asset is None and route != "new_item":
                raise ReturnRefused("PART_MISSING", "The return names an asset CDMW did not send.")
            if asset is None:
                asset_id = f"model{len(staged_assets)}"
            target = folder / (f"asset{asset_order[asset_id]}.glb" if asset is not None else f"{asset_id}.glb")
            atomic_write_bytes(target, data)
            rows = _package_rows(package, asset_id)
            if route == "edit":
                expected_rows = [
                    {**row, "mesh": _truncate_blender_id_name(str(row["mesh"]))}
                    for row in rows
                ]
                verification = glb_verify.verify_glb(
                    target.read_bytes(), require_vertex_ids=True,
                    expected_parts=[{"mesh": row["mesh"], "vertices": 1} for row in expected_rows],
                    max_influences={row["mesh"]: checks.influence_limits_for(row) for row in expected_rows if row.get("skinned")})
                _verify_same_parts(verification, expected_rows)
                _verify_same_topology(target.read_bytes(), expected_rows)
                companion_source = Path(private_root) / "packages" / f"{generation:04d}" / f"{asset_id}.glb.meta.json"
                if not companion_source.is_file():
                    raise ReturnRefused("SUPERSEDED", "CDMW no longer holds the package this edit started from.")
                companion = Path(str(target) + ".meta.json")
                shutil.copyfile(companion_source, companion)
            else:
                verification = glb_verify.verify_glb(target.read_bytes())
                companion = None
            staged_assets.append(StagedAsset(asset_id=asset_id, glb=target, companion=companion,
                                             renamed=dict((asset or {}).get("renamed") or {}),
                                             verification=verification))
    except glb_verify.GlbError as exc:
        raise ReturnRefused(exc.code, str(exc)) from None
    except ProtocolError as exc:
        raise ReturnRefused(exc.code, str(exc)) from None
    if not staged_assets:
        raise ReturnRefused("RETURN_FILES", "The return carries no model.")
    return StagedReturn(link_id=str(message["link_id"]), seq=int(message["seq"]), route=route, generation=generation,
                        token=digest.hexdigest()[:32], folder=folder, assets=tuple(staged_assets), textures=textures,
                        blender_summary=dict(body.get("checks") or {}),
                        include_textures=bool(body.get("include_textures")),
                        texture_warnings=tuple(str(w) for w in (body.get("texture_warnings") or ()) if str(w).strip()),
                        baked_preview_modified_keys=frozenset(baked_preview_modified_keys))


def _verify_same_parts(verification: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    returned = [m["name"] for m in verification.get("meshes", ())]
    expected = [str(row["mesh"]) for row in rows]
    missing = sorted(set(expected) - set(returned))
    extra = sorted(set(returned) - set(expected))
    if missing:
        raise ReturnRefused("PART_MISSING", "The edit lost Parts: " + ", ".join(missing))
    if extra:
        raise ReturnRefused("EXTRA_OBJECT", "The edit added Parts CDMW did not send: " + ", ".join(extra)
                            + ". Send as Replacement instead.")


def _verify_same_topology(data: bytes, rows: Sequence[Mapping[str, Any]]) -> None:
    tables = glb_verify.part_tables(data)
    for row in rows:
        table = tables.get(str(row["mesh"]))
        if table is None:
            continue
        if not table["has_vertex_ids"]:
            raise ReturnRefused("ID_MISSING", f"{row['name']}: the vertex numbers CDMW needs are gone. "
                                              "Undo the step in Blender that removed them, then send it again.")
        if table["vertex_count"] != int(row["vertex_count"]) or not checks.same_topology(row, table["faces"]):
            raise ReturnRefused("TOPOLOGY_CHANGED", f"{row['name']}: vertices or faces changed. "
                                                    "Send it as a Replacement instead.")


# -- importing a staged edit ------------------------------------------------------

def import_staged_edit(asset: StagedAsset):
    """Read a staged edit with CDMW's companion and give Parts back their source names."""

    from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar

    mesh = import_glb_with_sidecar(asset.glb)
    for part in mesh.submeshes:
        original = asset.renamed.get(str(part.name))
        if original is not None:
            part.name = original
    return mesh


def import_session_edit(authoring, asset: StagedAsset, package_rows: Sequence[Mapping[str, Any]] = ()):
    """A staged edit in the shape the open Mesh Editor session edits in.

    A model pulled into Blender from the archives is in the bind pose; a
    character open in the editor is in the shape it is displayed in.
    """

    from cdmw.services.mesh_displayed_space import to_session_space

    mesh = import_staged_edit(asset)
    service = authoring.shadow_service
    working = service.working_mesh(authoring.shadow_session_id, clone=False)
    mapping = _source_part_map(package_rows, len(mesh.submeshes), len(working.submeshes))
    if len(mapping) != len(mesh.submeshes):
        return mesh  # Review and Apply name the Parts that do not match.
    try:
        return to_session_space(service._session(authoring.shadow_session_id), mesh, working,
                                [target for _edited, target, _row in mapping])
    except ValueError as exc:
        raise ReturnRefused("RIG_SHAPE", str(exc)) from exc


def _distance(a, b) -> float:
    return math.dist(tuple(map(float, a)), tuple(map(float, b)))


def _bbox_diagonal(points) -> float:
    if not points:
        return 0.0
    columns = list(zip(*points))
    return math.dist([min(c) for c in columns], [max(c) for c in columns])


def _source_part_map(
    package_rows: Sequence[Mapping[str, Any]],
    edited_count: int,
    working_count: int,
) -> list[tuple[int, int, Mapping[str, Any]]]:
    if package_rows and len(package_rows) == edited_count:
        mapped: list[tuple[int, int, Mapping[str, Any]]] = []
        for edited_idx, row in enumerate(package_rows):
            target_idx = int(row.get("source_part_index", row.get("part_index", edited_idx)))
            if 0 <= target_idx < working_count:
                mapped.append((edited_idx, target_idx, row))
        return mapped
    rows_by_index = {int(r.get("part_index", idx)): r for idx, r in enumerate(package_rows)}
    return [
        (idx, idx, rows_by_index.get(idx, {}))
        for idx in range(min(edited_count, working_count))
    ]


def _recover_for_target_subset(edited, working, target_indices: Sequence[int]):
    import copy
    from cdmw.modding.mesh_interchange_identity import recover_returned_vertex_splits

    if len(edited.submeshes) == len(working.submeshes) and list(target_indices) == list(range(len(working.submeshes))):
        return recover_returned_vertex_splits(edited, working)
    subset = copy.copy(working)
    subset.submeshes = [working.submeshes[i] for i in target_indices]
    return recover_returned_vertex_splits(edited, subset)


def review_summary(original_mesh, edited_mesh, package_rows: Sequence[Mapping[str, Any]], *, route: str,
                   conflict: bool = False, fit_active: bool = False, archive_refit: bool = False,
                   textures: Mapping[str, Path] | None = None, live_link: bool = False,
                   verification: Mapping[str, Any] | None = None,
                   renamed: Mapping[str, str] | None = None,
                   texture_warnings: Sequence[str] = (),
                   baked_preview_modified_keys: Sequence[str] | frozenset[str] = ()) -> dict[str, Any]:
    """Per-Part counts the Review panel shows, plus the reasons Fast Apply must pause."""

    parts = []
    cloth_heavy, cloth_transfer = [], []
    if route == "edit":
        mapping = _source_part_map(
            package_rows,
            len(edited_mesh.submeshes),
            len(original_mesh.submeshes),
        )
        recovered = _recover_for_target_subset(
            edited_mesh,
            original_mesh,
            [target_idx for _edited_idx, target_idx, _row in mapping],
        )
        for edited_idx, target_idx, row in mapping:
            before = original_mesh.submeshes[target_idx]
            after = recovered.submeshes[edited_idx]
            moved = [i for i, (a, b) in enumerate(zip(before.vertices, after.vertices)) if _distance(a, b) > MOVE_EPSILON]
            largest = max((_distance(before.vertices[i], after.vertices[i]) for i in moved), default=0.0)
            normals = sum(1 for a, b in zip(before.normals or (), after.normals or ()) if _distance(a, b) > 1e-3)
            uvs = sum(1 for a, b in zip(before.uvs or (), after.uvs or ()) if _distance(a, b) > 1e-5)
            if row.get("weights_omitted"):
                weights = 0
            else:
                weights = sum(1 for a, b, c, d in zip(before.bone_indices or (), before.bone_weights or (),
                                                       after.bone_indices or (), after.bone_weights or ())
                              if {i: round(float(w), 4) for i, w in zip(a, b) if w} != {i: round(float(w), 4) for i, w in zip(c, d) if w})
            size = _bbox_diagonal(before.vertices)
            ratio = largest / size if size > 0 else 0.0
            heavy = bool(row.get("has_cloth_binding")) and ratio > CLOTH_DISPLACEMENT_RATIO
            if heavy:
                cloth_heavy.append(str(before.name))
            parts.append({"index": target_idx, "name": str(before.name), "vertices": len(before.vertices),
                          "moved": len(moved), "largest_move": round(largest, 6), "normals": normals, "uv0": uvs,
                          "weights": weights, "cloth": bool(row.get("has_cloth_binding")),
                          "jiggle": bool(row.get("has_jiggle")), "heavy_cloth_displacement": heavy})
    else:
        for row in package_rows:
            if row.get("has_cloth_binding"):
                cloth_transfer.append(str(row.get("name")))
        if edited_mesh is not None:
            for index, part in enumerate(edited_mesh.submeshes):
                parts.append({"index": index, "name": str(part.name), "vertices": len(part.vertices),
                              "faces": len(part.faces)})
        elif verification is not None:
            renamed_map = dict(renamed or {})
            for index, mesh_row in enumerate(verification.get("meshes") or ()):
                mesh_name = str(mesh_row.get("name") or f"Part {index}")
                display_name = renamed_map.get(mesh_name, mesh_name)
                faces = sum(int(prim.get("indices", 0) or 0) // 3 for prim in (mesh_row.get("primitives") or ()))
                parts.append({"index": index, "name": str(display_name),
                              "vertices": int(mesh_row.get("vertices", 0) or 0), "faces": faces})
    warnings = []
    if fit_active:
        warnings.append({"code": "FIT_BAKE", "text": "A Morph or Fit profile is active. Apply keeps the profile and "
                         "commits Blender's geometry under it, in one Undo step; check the fitted result."})
    if cloth_heavy:
        warnings.append({"code": "CLOTH_DISPLACED", "text": "Cloth-bound Parts moved a long way: "
                         + ", ".join(cloth_heavy) + ". Check them under Cloth so the old guide shapes "
                         "do not pull the edited geometry back."})
    if cloth_transfer:
        warnings.append({"code": "CLOTH_TRANSFER", "text": "CDMW will transfer and verify cloth bindings for "
                         + ", ".join(cloth_transfer) + ". If the transfer fails, Apply leaves the mesh unchanged."})
    if conflict:
        warnings.append({"code": "BOTH_CHANGED", "text": "The mesh also changed in CDMW since it was sent. Choose "
                         "Update Blender instead, or Apply Blender's version."})
    if archive_refit:
        warnings.append({"code": "ARCHIVE_REFIT", "text": "Finish this refit first, then edit the result in Blender."})
    texture_rows = []
    sent_parts = texture_parts(package_rows)
    for key in sorted(textures or {}):
        prefix, role = key.rsplit(":", 1)
        part = sent_parts.get(prefix, {})
        texture_rows.append({"part_index": int(part.get("source_part_index", prefix.rsplit(":", 1)[1])), "role": role})
    if texture_rows:
        # A texture from Blender replaces what the Texture Editor holds; Review it, never Fast Apply.
        warnings.append({"code": "TEXTURE_OVERWRITE", "text": "Blender sent textures: "
                         + ", ".join(f"{row['role']} (Part {row['part_index']})" for row in texture_rows)
                         + ". Apply and Undo include these maps with the mesh."})
    seen_tex_warns: set[str] = set()
    for warn_text in texture_warnings or ():
        clean = str(warn_text or "").strip()
        if clean and clean not in seen_tex_warns:
            seen_tex_warns.add(clean)
            warnings.append({"code": "BAKED_PREVIEW_TEXTURE", "text": clean})
    if baked_preview_modified_keys and not seen_tex_warns:
        warnings.append({
            "code": "BAKED_PREVIEW_TEXTURE",
            "text": "You painted on a picture CDMW made from several game layers. Applying it replaces those layers with "
                    "one flat texture, and the part may no longer take dye.",
        })
    pause = sorted({w["code"] for w in warnings} | ({"TOPOLOGY"} if route != "edit" else set()))
    return {"route": route, "parts": parts, "warnings": warnings, "fast_apply_pauses": pause,
            "textures": texture_rows, "live_link": bool(live_link),
            "fit_active": bool(fit_active and route == "edit"), "changed_parts": sum(1 for p in parts if p.get("moved")
                                                                             or p.get("normals") or p.get("uv0")
                                                                             or p.get("weights"))}


# Keep the two skin arrays atomic, just as they are in the edit operation.
EDITED_CHANNELS = {
    "positions": ("vertices",),
    "normals": ("normals",),
    "uv0": ("uvs",),
    "skin_weights": ("bone_indices", "bone_weights"),
}


def dirty_part_indices(package_rows: Sequence[Mapping[str, Any]], dirty_pieces: Sequence[str] | None) -> set[int]:
    if not dirty_pieces:
        return {int(row["part_index"]) for row in package_rows}
    wanted = set(map(str, dirty_pieces))
    return {int(row["part_index"]) for row in package_rows if str(row.get("piece")) in wanted}


def copy_edited_channels(working, edited, parts: set[int], *, package_rows: Sequence[Mapping[str, Any]] = (),
                         lod_index: int = 0):
    """The working mesh with Blender's channels on `parts`; every other Part and attribute unchanged.

    Worn-set and selectively exported Parts carry their source file's identity in
    private attributes a GLB cannot hold, so the edit is copied onto a copy of
    the working mesh rather than replacing it.
    """

    import copy
    from cdmw.domain.mesh.operations import mesh_edit_operation_changed_channel, mesh_edit_operations_from_dicts

    mapping = _source_part_map(package_rows, len(edited.submeshes), len(working.submeshes))
    if not package_rows and len(edited.submeshes) != len(working.submeshes):
        raise ReturnRefused("PART_MISSING", "The edit does not hold every Part of the set.")
    if package_rows and len(mapping) != len(edited.submeshes):
        raise ReturnRefused("PART_MISSING", "The edit does not match the Parts CDMW sent.")
    edited = _recover_for_target_subset(edited, working, [target_idx for _ed, target_idx, _row in mapping])
    out = copy.deepcopy(working)
    changed_targets = {}
    for edited_idx, target_idx, row in mapping:
        part_key = int(row.get("part_index", edited_idx)) if package_rows else edited_idx
        if part_key not in parts:
            continue
        before, after = out.submeshes[target_idx], edited.submeshes[edited_idx]
        name = str(before.name)
        if len(after.vertices) != len(before.vertices) or [tuple(f) for f in after.faces] != [tuple(f) for f in before.faces]:
            raise ReturnRefused("TOPOLOGY_CHANGED", f"{name}: vertices or faces changed. Send it as a Replacement.")
        weights_omitted = bool(row.get("weights_omitted"))
        for channel, attrs in EDITED_CHANNELS.items():
            if weights_omitted and channel == "skin_weights":
                continue
            if not all(len(getattr(after, attr, ()) or ()) == len(before.vertices) for attr in attrs):
                continue
            if all(getattr(before, attr) == getattr(after, attr) for attr in attrs):
                continue
            for attr in attrs:
                setattr(before, attr, [tuple(v) for v in getattr(after, attr)])
            changed_targets[edited_idx, channel] = target_idx
    if package_rows and changed_targets:
        # Replay reads the working mesh's operation list. Carry the companion's
        # verified operations for the channels we just copied, addressing the
        # original Part and LOD rather than the smaller exported selection.
        operations = list(getattr(out, "_cdmw_edit_operations", ()) or ())
        for op in mesh_edit_operations_from_dicts(getattr(edited, "_cdmw_edit_operations", ())):
            target = changed_targets.get((op.submesh_index, mesh_edit_operation_changed_channel(op.operation)))
            if target is not None:
                operations.append(replace(op, submesh_index=target, lod_index=lod_index).to_dict())
        out._cdmw_edit_operations = tuple(operations)
    return out


def apply_staged_edit(authoring, staged: StagedReturn, stop_event=None, *, package_rows=(),
                      dirty_pieces=None, send_options: Mapping[str, Any] | None = None,
                      texture_batch=()) -> dict[str, Any]:
    """Commit a verified same-topology edit as one Mesh Editor Undo step."""

    from cdmw.services.mesh_asset_context import is_item_set

    if staged.route != "edit" or len(staged.assets) != 1:
        raise ReturnRefused("RETURN_ROUTE", "Only a same-topology edit of one asset applies here.")
    service = authoring.shadow_service
    session = service._session(authoring.shadow_session_id)
    context = session.archive_refit_context
    if context is not None and not is_item_set(context):
        raise ReturnRefused("ARCHIVE_REFIT", "Finish this refit first, then edit the result in Blender.")
    mesh = import_session_edit(authoring, staged.assets[0], package_rows)
    selective = any(
        bool(row.get("weights_omitted"))
        or int(row.get("source_part_index", row.get("part_index", idx))) != idx
        for idx, row in enumerate(package_rows)
    ) or bool(
        send_options
        and (
            not send_options.get("include_textures", True)
            or not send_options.get("include_rig", True)
            or send_options.get("partial_pieces", False)
        )
    )
    if context is not None or selective:
        working = service.working_mesh(authoring.shadow_session_id, clone=True)
        mesh = copy_edited_channels(
            working,
            mesh,
            dirty_part_indices(package_rows, dirty_pieces),
            package_rows=package_rows,
            lod_index=int(session.lod_index or 0),
        )
    authoring._raise_if_cancelled(stop_event)
    prepared = service.prepare_working_mesh_replacement(authoring.shadow_session_id, mesh)
    if texture_batch:
        prepared = replace(prepared, blender_texture_batch=texture_batch)
    admitted = authoring._preflight_mesh_document_capacity(prepared.working_mesh)
    view = authoring._commit_morph_preserving_replacement(prepared, imported_target=True,
                                                          history_action="blender_bridge_apply",
                                                          history_label="Apply Blender Edit")
    authoring.max_state_document_bytes = max(authoring.max_state_document_bytes, admitted)
    return {"session_id": view.session_id, "mesh_revision": view.revision,
            "validation": service.validate_export(authoring.shadow_session_id),
            "blender_bridge": {"outcome": "applied", "token": staged.token, "seq": staged.seq}}


__all__ = ["CLOTH_DISPLACEMENT_RATIO", "ReturnRefused", "StagedAsset", "StagedReturn", "apply_staged_edit",
           "import_session_edit", "import_staged_edit", "review_summary", "stage_return"]
