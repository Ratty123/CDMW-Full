"""Offline example of a same-topology 0022 hair trim using native PAC position words.

Run `python -m scripts.mesh_verification.existing GAME EMPTY_OUTPUT`. This
builds one loose PAC for inspection. It never mounts a mod or opens Blender.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import struct

import numpy as np

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.modding.mesh_pac_builder import _quantize_pac_u16
from cdmw.modding.pac_cloth import pac_cloth_binding, pac_cloth_lods
from cdmw.modding.pac_cloth_guides import decode_pac_cloth_guides
from .appearance import ARCHIVE, _entries

PAC = "character/model/1_pc/1_phm/head/hair/phm_00_hair_00_0022_player.pac"
LAYOUT = (("CD_PHM_00_Hair_Base_0022", "CD_PHM_00_Hair_Base_0013"),
          ("CD_PHM_00_Hair_0022", "CD_PHM_00_Hair_0003"))


def _require(ok, reason):
    if not ok:
        raise ValueError(f"Existing hair 0022. {reason}")


def _trim_y(y):
    # Lift the tips by 12 mm. Fade over 10 cm with zero slope at both ends.
    t = min(1.0, max(0.0, (1.69 - y) / 0.10))
    return y + 0.012 * t * t * (3 - 2 * t)


def _normals(part):
    a, b, c = np.asarray(part.vertices)[np.asarray(part.faces)].transpose(1, 0, 2)
    return np.cross(b - a, c - a)


def _verify(original, rebuilt, levels):
    guides = decode_pac_cloth_guides(original)
    _require(guides is not None and guides.vertices and decode_pac_cloth_guides(rebuilt) == guides,
             "Original cloth guides missing or changed.")
    after = pac_cloth_lods(rebuilt)
    _require(len(after) == len(levels) == 4, "Expected four LODs.")
    restored = bytearray(rebuilt)
    measurements = []
    for lod, (old, new) in enumerate(zip(levels, after, strict=True)):
        before, now = old.submeshes[1], new.submeshes[1]
        _require(before.faces == now.faces and before.source_vertex_offsets == now.source_vertex_offsets,
                 f"LOD {lod} lost its original cards.")
        changed = bound = 0
        peak = 0.0
        half_step = before.source_bbox_extent[1] / 65534 + 1e-9
        for offset, (_, y, _), (_, edited, _) in zip(before.source_vertex_offsets, before.vertices, now.vertices, strict=True):
            binding = pac_cloth_binding(original, offset)
            _require(binding == pac_cloth_binding(rebuilt, offset), "A cloth binding changed.")
            if binding is not None:
                _require(max(binding[1]) < len(guides.vertices), "Cloth binding outside original guides.")
                bound += 1
            _require(abs(edited - _trim_y(y)) <= half_step, "Unexpected card height.")
            if y != edited:
                _require(y < 1.69 and edited > y, "An untouched card moved.")
                changed += 1
                peak = max(peak, edited - y)
                restored[offset + 2:offset + 4] = original[offset + 2:offset + 4]
        _require(bound and 0 < changed < len(before.vertices) and 0.011 < peak < 0.0121,
                 f"Unexpected tip lift or missing physics at LOD {lod}.")
        n0, n1 = _normals(before), _normals(now)
        areas = np.linalg.norm(n0, axis=1)
        live = areas > 0
        ratios = np.linalg.norm(n1[live], axis=1) / areas[live]
        _require(live.any() and (np.sum(n0[live] * n1[live], axis=1) > 0).all()
                 and ratios.min() >= 0.8 and ratios.max() <= 1.05, f"LOD {lod} card distorted or inverted.")
        measurements.append({"lod": lod, "vertices": len(before.vertices), "triangles": len(before.faces),
                             "lifted": changed, "peak_lift_mm": round(peak * 1000, 3), "bindings": bound,
                             "min_area_ratio": round(float(ratios.min()), 4)})
    # This includes the scalp, indices, normals, UVs, colors/alpha, material IDs,
    # weights, jiggle and cloth lanes, guide tables, descriptors and padding.
    _require(restored == original, "Bytes outside the edited height words changed.")
    return {"lods": measurements, "guides": len(guides.vertices),
            "bindings": sum(row["bindings"] for row in measurements), "non_height_bytes_identical": True}


def _trim(source):
    levels = pac_cloth_lods(source)
    _require(len(levels) == 4 and all(tuple((p.name, p.material) for p in level.submeshes) == LAYOUT
                                      for level in levels), "Wrong donor layout or LOD count.")
    out = bytearray(source)
    for level in levels:
        cards = level.submeshes[1]
        low, extent = cards.source_bbox_min[1], cards.source_bbox_extent[1]
        for offset, (_, y, _) in zip(cards.source_vertex_offsets, cards.vertices, strict=True):
            if y < 1.69:
                height = _quantize_pac_u16(_trim_y(y), low, extent)
                struct.pack_into("<H", out, offset + 2, height)
    rebuilt = bytes(out)
    return rebuilt, _verify(source, rebuilt, levels)


def run(game: Path, output: Path) -> dict:
    game, output = game.resolve(), output.resolve()
    _require(not output.is_relative_to(game) and not game.is_relative_to(output), "Separate output from the game.")
    _require(not output.exists() or (output.is_dir() and not any(output.iterdir())), "Output must be empty.")
    entry = _entries(game, (PAC,))[PAC]
    source = read_archive_entry_data(entry)[0]
    rebuilt, report = _trim(source)
    path = output / ARCHIVE / PAC
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(rebuilt)
    _require(path.read_bytes() == rebuilt, "File readback failed.")
    return {"case": "existing", "files": [path.relative_to(output).as_posix()],
            "source_sha256": sha256(source).hexdigest(), "output_sha256": sha256(rebuilt).hexdigest(), **report}


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.game, args.output), indent=2, allow_nan=False))
