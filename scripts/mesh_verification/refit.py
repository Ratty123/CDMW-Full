"""Fit Kliff's equipped 0054 tunic and belts to a temporary chest morph.

The body is an Archive Refit driver only. The DMM case contains one upper PAC.
A static crossing count is useful for comparisons but cannot prove behavior in motion.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import inspect
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.domain.mesh import MeshEditSelection
from cdmw.modding.pac_cloth import pac_cloth_lods
from cdmw.services.mesh_archive_refit import (
    append_archive_refit, archive_refit_candidate_snapshot, archive_refit_snapshots,
)
from cdmw.services.mesh_layer_visibility import mounted_entries
from cdmw.services.mesh_service import MeshService

ARCHIVE = "0009"
BODY = "character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac"
TOP = "character/model/1_pc/1_phm/armor/9_upperbody/cd_phm_00_ub_inner_0054.pac"
PARTS = ("cd_phm_00_belt_0080_01", "cd_phm_00_belt_0014", "cd_phm_00_ub_0052")
CLEARANCE = (0.45, 0.45, 0.1)
TUNIC_TIGHTNESS = 8.


def _require(condition, reason):
    if not condition:
        raise ValueError(f"Refit verification failed: {reason}")


@contextmanager
def _edit(service, mesh):
    sid = service.open_edit_session(mesh, mode="edit", load_layer_project=False).session_id
    try:
        yield sid
    finally:
        service.close_edit_session(sid, force_without_saving=True)


def _snapshot(service, data, path):
    with _edit(service, service.load_mesh_bytes(data, path, run_roundtrip=True)) as sid:
        snapshot = service.capture_export_snapshot(sid)
        validation = service.validate_export_snapshot(snapshot)
        _require(validation.ok and validation.no_op_byte_identical,
                 f"{path} failed export validation or unchanged round trip")
        return snapshot, sorted({issue.code for issue in validation.warnings})


def _diagnostics(service, sid, targets):
    diagnostics = service.refit_diagnostics(sid, targets, sample_limit=1024)
    _require(diagnostics["status"] == "ok" and diagnostics["body_clearance"]["available"],
             "native body clearance measurement was incomplete")
    return {
        "body_clearance": diagnostics["body_clearance"],
        "layer_spacing": {key: value for key, value in diagnostics["layer_spacing"].items()
                          if key not in {"details", "details_truncated"}},
    }


def _fit(service, top, upper, driver, body):
    mesh, context, drivers = append_archive_refit(upper, top, body, driver, "body")
    _require(tuple(part.name.casefold() for part in upper.mesh.submeshes) == PARTS,
             "expected 0054 tunic and belt Parts have changed")
    targets = tuple(range(len(PARTS)))
    trunk, = [index for index in drivers if mesh.submeshes[index].name.casefold() == "cd_phm_00_nude_0001"]
    # PHM's upright bind pose, in model coordinates. Exclude the hanging arms.
    chest = tuple(i for i, (x, y, _) in enumerate(mesh.submeshes[trunk].vertices)
                  if 1.05 <= y <= 1.40 and abs(x) < 0.20)
    _require(chest, "no PHM chest vertices were found")

    def check(result):
        _require(result.ok, f"editor operation failed: {result}")

    with _edit(service, mesh) as sid:
        _, (result, _) = service.author_morph_definition(
            sid, selection=MeshEditSelection.from_maps(vertices_by_submesh={trunk: chest}),
            profile_id="verify", profile_name="Verify", definition_id="chest", label="Chest",
            rule="scale", axis="z", amount=0.1, feather=5)
        check(result)
        check(service.set_refit_driver(sid, drivers)[0])
        check(service.bind_refit(sid, targets)[0])
        before = _diagnostics(service, sid, targets)
        # Tighten the fabric slightly while preserving extra room for both belts.
        check(service.configure_refit(sid, targets, mode="surface", enabled=True,
                                      intensity_percent=100., tightness_percent=0., clearance_percent=0.)[0])
        for index, distance in enumerate(CLEARANCE[:2]):
            check(service.configure_refit(sid, (index,), clearance_percent=distance)[0])
        check(service.configure_refit(sid, (2,), tightness_percent=TUNIC_TIGHTNESS)[0])
        check(service.set_morph_value(sid, "chest", 100.)[0])
        check(service.fit_refit_to_body(sid, reference_body=False, body_weights=False)[0])
        after = _diagnostics(service, sid, targets)
        _require(after["body_clearance"]["minimum_normal_offset"] > 0,
                 "native samples still have negative or zero body clearance")
        _require(after["layer_spacing"]["available"] and after["layer_spacing"]["minimum_current_gap"] > 0,
                 "native samples could not confirm separation of corresponding layers")
        fitted = service.working_mesh(sid, clone=True)
        check(service.undo(sid))
        reverted = service.working_mesh(sid, clone=True)
        _require(any(fitted.submeshes[i].vertices != reverted.submeshes[i].vertices for i in targets),
                 "undo did not revert Fit")
        check(service.redo(sid))
        check(service.bake_morph(sid)[0])
        baked = service.working_mesh(sid, clone=True)
        _require(all(a.vertices == b.vertices for a, b in zip(fitted.submeshes, baked.submeshes, strict=True)),
                 "redo and bake changed the fitted geometry")
        _require(baked.submeshes[trunk].vertices != mesh.submeshes[trunk].vertices,
                 "procedural morph left the reference body unchanged")
        candidate = archive_refit_candidate_snapshot(service.session_view(sid), baked, context)
        (outfit, component), _ = archive_refit_snapshots(candidate)
        _require(outfit.path == top.path, "unexpected Archive Refit output")
    return component, {
        "chest_scale_z": 1.1, "selected_chest_vertices": len(chest), "feather": 5,
        "clearance_percent": list(CLEARANCE), "tightness_percent": [0., 0., TUNIC_TIGHTNESS],
        "undo_redo_bake": "verified", "before": before, "after": after,
    }


def _cuts(edges, faces):
    """Check all three edges of each triangle against the paired face."""
    a, b, c = faces.transpose(1, 0, 2)
    normal = np.cross(b - a, c - a)

    def dot(u, v):
        return np.sum(u * v, axis=1)

    squared = dot(normal, normal)
    hit = np.zeros(len(faces), dtype=bool)
    for i in range(3):
        p, q = edges[:, i], edges[:, (i + 1) % 3]
        dp, dq = dot(p - a, normal), dot(q - a, normal)
        cut = (dp * dq < 0) & (squared > 1e-24)
        t = np.divide(dp, dp - dq, out=np.zeros_like(dp), where=cut)
        point = p + (q - p) * t[:, None]
        u = dot(np.cross(point - a, c - a), normal)
        v = dot(np.cross(b - a, point - a), normal)
        hit |= cut & (u > 0) & (v > 0) & (u + v < squared)
    return hit


def _crossings(first, second):
    """Count triangle pairs with a proper edge/face crossing in either direction.

    Use blocks of bounding boxes to avoid allocating a garment x body matrix.
    Excludes coplanar overlap, tangency, endpoints and containment.
    """
    small, large = first.min(axis=1), first.max(axis=1)
    lo, hi = second.min(axis=1).T, second.max(axis=1).T
    count = 0
    for start in range(0, len(first), 128):
        low, high = small[start:start + 128], large[start:start + 128]
        overlap = (low[:, 0, None] <= hi[0]) & (high[:, 0, None] >= lo[0])
        for k in (1, 2):
            overlap &= (low[:, k, None] <= hi[k]) & (high[:, k, None] >= lo[k])
        i, j = np.nonzero(overlap)
        left, right = first[start + i], second[j]
        count += int(np.sum(_cuts(left, right) | _cuts(right, left)))
    return count


def _clipping(parts, body):
    def triangles(group):
        return np.concatenate([np.asarray(p.vertices)[np.asarray(p.faces)] for p in group if p.faces])

    return {
        "outfit_body": _crossings(triangles(parts), triangles(body.submeshes)),
        "belts_tunic": _crossings(triangles(parts[:2]), triangles(parts[2:])),
        "belt_belt": _crossings(triangles(parts[:1]), triangles(parts[1:2])),
    }


def _verify_lods(original, rebuilt, expected, transferred):
    _require(original != rebuilt and len(original) == len(rebuilt), "expected an in-place PAC edit")
    levels = []
    for lod, (before, after) in enumerate(zip(pac_cloth_lods(original), pac_cloth_lods(rebuilt), strict=True)):
        parts = []
        for i, (old, new) in enumerate(zip(before.submeshes, after.submeshes, strict=True)):
            label = f"LOD {lod} Part {i}"
            for field in ("name", "material", "source_vertex_offsets", "faces", "uvs", "bone_indices", "bone_weights"):
                _require(getattr(old, field) == getattr(new, field), f"{label} changed {field}")
            # Preserve the secondary UV/cloth indices and all packed skin, cloth and jiggle data.
            for off in old.source_vertex_offsets:
                _require(original[off + 12:off + 16] == rebuilt[off + 12:off + 16]
                         and original[off + 24:off + 40] == rebuilt[off + 24:off + 40],
                         f"{label} changed protected vertex data")
            xyz = np.asarray(new.vertices)
            _require(xyz.size and np.isfinite(xyz).all() and np.isfinite(new.normals).all(),
                     f"{label} missing or invalid geometry")
            if lod == 0:
                # LOD transfer may re-encode LOD 0 after expanding the shared bounds.
                # Allow half a 15-bit step per pass, plus float32 descriptor rounding.
                tolerance = (np.abs(new.source_bbox_extent) / 65534. * (2 if transferred else 1)
                             + 2 * np.finfo(np.float32).eps)
                _require(np.all(np.abs(xyz - expected.submeshes[i].vertices) <= tolerance),
                         f"{label} failed position readback")
            delta = np.linalg.norm(xyz - old.vertices, axis=1)
            moved = int(np.count_nonzero(delta > 0.0001))
            _require(bool(moved) == (lod == 0 or transferred), f"{label} unexpected shape transfer")
            parts.append({"name": new.name, "vertices": len(xyz), "faces": len(new.faces),
                          "moved_vertices": moved, "maximum_displacement": float(delta.max())})
        levels.append({"lod": lod, "parts": parts})
    _require(len(levels) >= 2, "expected a multi-LOD tunic")
    return levels


def _build(service, entries):
    def read(path):
        return _snapshot(service, read_archive_entry_data(entries[path], None)[0], path)

    upper, initial_warnings = read(TOP)
    body, _ = read(BODY)
    fitted, metrics = _fit(service, entries[TOP], upper, entries[BODY], body)
    rebuild = service.rebuild_result_from_snapshot
    transfer = "transfer_pac_shape" in inspect.signature(rebuild).parameters
    result, report = rebuild(fitted, **({"transfer_pac_shape": True} if transfer else {}))
    _require(report.validation_status == "passed" and not report.developer_overrides
             and not report.topology_rebuild, "exact PAC validation was not passed")
    levels = _verify_lods(upper.original_data, result.data, fitted.mesh, transfer)
    checked, final_warnings = _snapshot(service, result.data, TOP)
    _require(not (set(final_warnings) - set(initial_warnings)), "new warnings after rebuilding PAC")
    before = _clipping(upper.mesh.submeshes, body.mesh)
    after = _clipping(checked.mesh.submeshes, body.mesh)
    _require(after["outfit_body"] == 0, "LOD 0 still crosses the stock reference body")
    _require(all(after[key] <= before[key] for key in ("belt_belt", "belts_tunic")),
             "LOD 0 has more crossings between garment layers than the original")
    return result.data, {
        "output": f"{ARCHIVE}/{TOP}", "reference_body_only": f"{ARCHIVE}/{BODY}",
        "body_sha256": hashlib.sha256(body.original_data).hexdigest(),
        "source_sha256": report.source_asset_hash, "output_sha256": report.rebuilt_asset_hash,
        "output_bytes": len(result.data), "validation": report.validation_status,
        "source_warnings": initial_warnings, "writer_warnings": sorted(set(report.warnings)),
        "readback_warnings": final_warnings, "unchanged_roundtrip_byte_identical": True,
        "morph_and_fit": metrics, "lods": levels, "displacement_threshold": 0.0001,
        "lower_lods": "transferred" if transfer else "unchanged (shape transfer unavailable)",
        "static_lod0_crossing_pairs": {"before": before, "after": after,
            "scope": "Proper edge/face crossings against stock body and between layers in bind pose. "
                     "Excludes tangencies, coplanar contacts, containment, animation and lower LODs."},
    }


def run(game: Path, output: Path) -> dict:
    game, output = game.resolve(), output.resolve()
    _require(not output.is_relative_to(game), "output must be outside the game installation")
    _require(not output.exists() or (output.is_dir() and not any(output.iterdir())),
             "output must be a fresh empty directory")
    entries = mounted_entries(game, {TOP, BODY}.__contains__)
    for name in (TOP, BODY):
        _require(name in entries and entries[name].pamt_path.parent.resolve() == game / ARCHIVE,
                 f"missing expected {ARCHIVE}/{name}")
    with TemporaryDirectory(prefix="cdmw-verify-refit-") as work:
        settings = SimpleNamespace(fileName=lambda: str(Path(work) / "settings.ini"))
        data, metrics = _build(MeshService(settings=settings), entries)
    path = output / ARCHIVE / TOP
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
    _require(path.read_bytes() == data, "on-disk output did not match the verified bytes")
    return metrics
