"""Packed material maps across package creation, live edits and Blender returns."""

import io
import json

import numpy as np
import pytest
from PIL import Image

from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, protocol
from cdmw.core.pac_xml_surface_layer import MATERIAL_TEXTURE_SURFACE_SHADERS, SURFACE_LAYER_SHADERS
from cdmw.services.blender_bridge.materials import material_from_gltf, material_layout, material_to_gltf
from tests.blender_bridge_helpers import blender_executable, publish_link, run_driver
from tests.test_mesh_interchange_authoring import authored_mesh


@pytest.mark.parametrize("layout,pixel,changed", [
    ("orm", [11, 22, 33, 44], [11, 46, 99, 44]),
    ("ao_roughness_metallic_alpha", [11, 22, 33, 44], [11, 46, 99, 44]),
    ("RMA", [22, 33, 11, 44], [46, 99, 11, 44]),
    ("mra", [33, 22, 11, 44], [99, 46, 11, 44]),
])
def test_packed_channels_preserve_non_surface_edits(layout, pixel, changed):
    base = np.full((2, 3, 4), pixel, np.uint8)
    outbound = material_to_gltf(base, layout)
    assert tuple(outbound[0, 0]) == (11, 22, 33, 44)
    assert np.array_equal(material_from_gltf(outbound, base, layout), base)
    # Different canvas size, fully transparent and with different occlusion.
    # Resampling color with alpha would lose both edited values.
    painted = np.full((4, 6, 4), [251, 46, 99, 0], np.uint8)
    result = material_from_gltf(painted, base, layout)
    assert result.shape == base.shape and np.all(result == changed)
    assert np.all(base == pixel)


@pytest.mark.parametrize("shader", sorted(MATERIAL_TEXTURE_SURFACE_SHADERS))
def test_only_verified_direct_material_shaders_infer_gb(shader):
    assert material_layout({"material_provenance": {"shader": shader}}) == "orm"


@pytest.mark.parametrize("shader", [*sorted(SURFACE_LAYER_SHADERS), "SkinnedMeshHair", "Skin", "Unknown"])
def test_non_surface_and_layer_shaders_cannot_paste_even_if_image_is_packed(shader):
    with pytest.raises(ValueError):
        material_layout({"material_provenance": {"shader": shader}, "material_layout": "orm"})


@pytest.mark.parametrize("row", [
    {"name": "jacket_sp.dds"},
    {"material_provenance": {"shader": "SkinnedMeshCloth", "baked_preview_roles": ["roughness_metallic"]}},
    {"material_provenance": {"shader": "SkinnedMeshStandard"}, "material_layout": "unsupported"},
    {"material_provenance_by_name": {"One": {}, "Two": {}}, "material_layout": "rma"},
])
def test_ambiguous_materials_do_not_guess_a_layout(row):
    with pytest.raises(ValueError):
        material_layout(row)


def _texture_pixel(document, binary, slot):
    texture = document["textures"][slot["index"]]
    image = document["images"][texture["source"]]
    view = document["bufferViews"][image["bufferView"]]
    start = view.get("byteOffset", 0)
    with Image.open(io.BytesIO(binary[start:start + view["byteLength"]])) as image:
        return image.convert("RGBA").getpixel((0, 0))


def test_authored_gltf_declares_surface_packing_without_game_shader(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    link, _ = publish_link(tmp_path / "ws", mesh)
    assert material_layout(link.package["parts"][0]) == "orm"


def test_game_specular_subtype_requires_a_verified_shader(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    part.preview_material_texture_subtype = "specular"
    part.preview_material_texture_packed_channels = ("specular",)
    link, _ = publish_link(tmp_path / "ws", mesh)
    row = link.package["parts"][0]
    with pytest.raises(ValueError, match="no verified"):
        material_layout(row)
    assert material_layout({**row, "material_provenance": {"shader": "SkinnedMeshCloth"}}) == "orm"


def test_package_reorders_only_the_material_binding_of_a_shared_image(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    part.preview_material_texture_packed_channels = ("metalness", "roughness", "occlusion")
    slots = part.interchange_material["textures"]
    slots["baseColorTexture"] = dict(slots["metallicRoughnessTexture"])
    link, asset = publish_link(tmp_path / "ws", mesh)
    assert material_layout(link.package["parts"][0]) == "mra"
    document, binary = glb_verify.parse_glb(asset.glb_bytes)
    pbr = document["materials"][0]["pbrMetallicRoughness"]
    assert _texture_pixel(document, binary, pbr["baseColorTexture"]) == (180, 100, 220, 255)
    assert _texture_pixel(document, binary, pbr["metallicRoughnessTexture"]) == (220, 100, 180, 255)


def test_real_blender_material_package_paint_and_live_update(tmp_path):
    blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    mesh.submeshes[0].preview_material_texture_subtype = "rma"
    link, _ = publish_link(tmp_path / "ws", mesh)
    layout = material_layout(link.package["parts"][0])
    assert layout == "rma"
    current = np.full((4, 4, 4), [69, 180, 92, 0], np.uint8)
    path = link.root / "textures" / "update.png"
    path.parent.mkdir(exist_ok=True)
    Image.fromarray(material_to_gltf(current, layout)).save(path)
    role = "roughness_metallic"
    body = {"files": [protocol.file_ref(link.root, path, role="texture", texture_role=role,
                                        asset_id="asset", part_index=0)]}
    update = tmp_path / "update.json"
    update.write_text(json.dumps(body), encoding="utf-8")
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "image_facts"},
        {"do": "paint_role", "role": role, "rgba": [19, 53, 201, 0]},
        {"do": "send", "route": "edit", "include_textures": True},
        {"do": "inject_message", "type": "texture_update", "body": str(update)},
        {"do": "pump"}, {"do": "image_facts"},
    ], link_root=link.root, link_id=link.link_id)
    first, last = facts["images"]
    assert first[role]["first"] == [220, 180, 100, 255]
    assert last[role]["first"][:3] == [92, 69, 180]
    link.poll()
    ref = next(row for row in link.return_waiting["body"]["files"] if row.get("texture_role") == role)
    with Image.open(link.root / ref["path"]) as result:
        updated = material_from_gltf(result.convert("RGBA"), current, layout)
    assert np.all(updated == [53, 201, 92, 0])


def test_real_blender_linked_scalar_edits_send_only_changes_and_preserve_later_edits(tmp_path):
    blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    link, _ = publish_link(tmp_path / "ws", mesh)
    reply = tmp_path / "applied.json"
    reply.write_text(json.dumps({"outcome": "applied", "synced_revision": 1}), encoding="utf-8")
    png = link.root / "host-edit.png"
    Image.new("RGBA", (4, 4), (180, 122, 110, 255)).save(png)
    update = tmp_path / "host-edit.json"
    update.write_text(json.dumps({"files": [protocol.file_ref(
        link.root, png, role="texture", texture_role="roughness_metallic", asset_id="asset", part_index=0,
    )]}), encoding="utf-8")
    ack = [{"do": "inject_message", "type": "return_result", "body": str(reply)}, {"do": "pump"}]
    send = {"do": "send", "route": "edit", "include_textures": True}
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "surface_factors"},
        {"do": "surface_factors", "Roughness": 1.0}, {**send, "expect_refused": True},
        {"do": "surface_factors", "Roughness": 0.25, "Metallic": 0.125},
        send, {"do": "surface_factors", "Metallic": 0.36}, *ack,
        {"do": "surface_factors"}, send, *ack, {"do": "surface_factors"},
        {"do": "inject_message", "type": "texture_update", "body": str(update)},
        {"do": "pump"}, {"do": "surface_factors"}, send,
        {"do": "move", "vertices": [0], "dx": 0.02},
        {"do": "inject_message", "type": "texture_update", "body": str(update)},
        {"do": "pump"}, {"do": "surface_factors"},
    ], link_root=link.root, link_id=link.link_id)
    assert facts["refused"][0]["blocking_codes"] == ["MATERIAL_FACTOR"]
    assert "clip" in facts["refused"][0]["findings"][0]["message"]
    assert [row["changed"] for row in facts["factors"]] == [False, True, True, True, True, False, False, False]
    assert [row["dirty"] for row in facts["factors"]] == [[], *[["asset"]] * 4, [], [], ["asset"]]
    assert facts["factors"][-1]["Roughness"] == pytest.approx(0.17)
    assert facts["factors"][-1]["Metallic"] == pytest.approx(0.72)
    paths = sorted((link.root / "returns").glob("*/*-roughness_metallic.png"))
    assert len(paths) == 2  # Acknowledging the second edit prevents a duplicate third send.
    # CDMW keeps the original .17/.72 factors. Preserve those values and
    # change the game channels by the ratio of the two Blender factors.
    for path, expected in zip(paths, [(180, 147, 38, 255), (180, 147, 110, 255)], strict=True):
        with Image.open(path) as image:
            assert image.convert("RGBA").getpixel((0, 0)) == expected


@pytest.mark.parametrize("base, factor, issue", [
    (0.0, 0.5, "nonzero"), (0.5, 1.0, "clip"), (1.0, float("nan"), "new value"),
])
def test_impossible_surface_factor_edits_fail_without_clipping(base, factor, issue):
    from cdmw.blender_addon.cdmw_blender_bridge import material_factors

    class Material(dict):
        name = "Skirt"

    material = Material(cdmw_original_surface_factors=[base, 1.0])
    with pytest.raises(ValueError, match=issue):
        material_factors.apply(bytes([0, 245, 100, 255]), material, (factor, 1.0))
