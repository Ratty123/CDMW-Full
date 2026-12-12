"""Use real texture manifest rows and owned DDS files for a Blender material return."""

import hashlib
import zlib
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

from cdmw.services.blender_bridge.texture_batch import prepare_texture_batch
from cdmw.ui.mesh_editor.live_texture_updates import rgba8_dds_bytes
from cdmw.ui.mesh_editor.textures_panel import texture_rows_from_manifest


def _material_return(root):
    dds = root / "texture-0001-001122334455.dds"
    pixels = np.array([
        [[13, 61, 93, 0], [1, 3, 5, 7]],
        [[72, 81, 92, 63], [19, 53, 201, 255]],
    ], dtype=np.uint8)
    dds.write_bytes(rgba8_dds_bytes(2, 2, pixels.tobytes()))
    sha = hashlib.sha256(dds.read_bytes()).hexdigest()
    ref = {"sha256": sha.upper(), "path": dds.name}
    archive_path = "character/texture/skirt_sp.dds"
    manifest = {
        "textures": [{"role": "material", "label": "skirt_sp.dds", "file": ref,
                      "material_indices_by_lod": [[2]]}],
        "preview_core_material_graph": {"materials": [{
            "material_index": 2, "layers": [
                {"layer_role": "base", "material": ref, "material_archive_path": archive_path},
            ],
        }]},
    }
    group, = texture_rows_from_manifest(manifest, session_root=root, part_names={2: "Skirt"})
    assert group.rows[0].decoded_path == str(dds)
    assert group.rows[0].source_sha256 == sha
    assert group.rows[0].game_path == archive_path
    png = root / "return.png"
    Image.new("RGBA", (4, 4), (0, 100, 235, 0)).save(png)
    row = {
        "key": "asset:0:roughness_metallic", "source_part_index": 2, "path": str(png),
        "part": {"material_provenance": {"shader": "SkinnedMeshCloth"}},
    }
    return row, group, pixels


@pytest.mark.parametrize("open_edited", [False, True])
def test_material_merge_retains_dds_or_current_ao_alpha_and_undo(tmp_path, open_edited):
    row, group, pixels = _material_return(tmp_path)
    sha = group.rows[0].source_sha256
    current = {}
    if open_edited:
        pixels[0, 0] = [151, 129, 55, 33]
        current[sha] = (2, 2, pixels.tobytes())
    change, = prepare_texture_batch([row], ("document", {2: group}, current))
    assert change.sha == sha and change.document == "document" and change.in_renderer
    assert change.was_edited is open_edited
    assert zlib.decompress(change.before) == pixels.tobytes()
    expected = pixels.copy()
    expected[..., 1:3] = [100, 235]
    assert zlib.decompress(change.after) == expected.tobytes()


def test_material_batch_refuses_layered_surface(tmp_path):
    row, group, _ = _material_return(tmp_path)
    row["part"]["material_provenance"]["shader"] = "SkinnedMeshCloth_Ver2"
    with pytest.raises(ValueError, match="detail layers"):
        prepare_texture_batch([row], ("document", {2: group}, {}))


@pytest.mark.parametrize(("role", "source_role"), [("albedo", "base_color"), ("emissive", "emissive")])
def test_color_maps_still_filter_out_transparent_rgb_when_resized(tmp_path, role, source_role):
    row, group, _ = _material_return(tmp_path)
    group = replace(group, rows=(replace(group.rows[0], role=source_role),))
    row["key"] = f"asset:0:{role}"
    image = Image.new("RGBA", (4, 4), (255, 0, 0, 0))
    image.paste((0, 160, 50, 255), (0, 0, 2, 4))
    image.save(row["path"])
    change, = prepare_texture_batch([row], ("document", {2: group}, {}))
    assert zlib.decompress(change.after) == image.resize((2, 2), Image.Resampling.LANCZOS).tobytes()


def test_separate_opacity_mask_retains_its_rgb_data_with_zero_alpha(tmp_path):
    row, group, _ = _material_return(tmp_path)
    group = replace(group, rows=(replace(group.rows[0], role="opacity"),))
    row["key"] = "asset:0:alpha_cutout"
    change, = prepare_texture_batch([row], ("document", {2: group}, {}))
    assert zlib.decompress(change.after) == bytes((0, 100, 235, 0)) * 4
