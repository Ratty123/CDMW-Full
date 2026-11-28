"""Focused Wave 5B regression tests for Interchange, Material & Blender 5.1 Bridge fixes."""

from __future__ import annotations

import math
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from cdmw.modding.mesh_exporter import export_fbx
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_interchange_materials import (
    _is_two_channel_dds,
    interchange_material,
    prepare_interchange_material,
    prepare_legacy_material,
)
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.modding.scene_importer import import_scene_mesh_with_report
from cdmw.models import PreviewMaterialParameterInput
from tests.blender_bridge_helpers import blender_executable, publish_link, run_driver
from tests.test_mesh_interchange_authoring import authored_mesh, glb_document


def _make_submesh(name: str, material: str, **attrs) -> SubMesh:
    part = SubMesh(
        name=name,
        material=material,
        vertices=attrs.pop("vertices", [(0, 0, 0), (1, 0, 0), (0, 1, 0)]),
        faces=attrs.pop("faces", [(0, 1, 2)]),
    )
    for k, v in attrs.items():
        setattr(part, k, v)
    return part


def test_c1_interchange_material_promotes_unity_factors_for_bound_textures(tmp_path: Path) -> None:
    base_png = tmp_path / "base.png"
    mr_png = tmp_path / "sp.png"
    emi_png = tmp_path / "emissive.png"
    Image.new("RGB", (4, 4), (200, 150, 100)).save(base_png)
    Image.new("RGB", (4, 4), (255, 180, 220)).save(mr_png)
    Image.new("RGB", (4, 4), (90, 40, 200)).save(emi_png)

    submesh = _make_submesh(
        "Sword",
        "SwordMat",
        texture_slots=(
            ("base", str(base_png)),
            ("material", str(mr_png)),
            ("emissive", str(emi_png)),
        ),
    )
    mat = interchange_material(submesh)
    pbr = mat["pbrMetallicRoughness"]
    assert pbr["baseColorFactor"] == [1.0, 1.0, 1.0, 1.0]
    assert pbr["metallicFactor"] == 1.0
    assert pbr["roughnessFactor"] == 1.0
    assert mat["emissiveFactor"] == [1.0, 1.0, 1.0]

    # prepare_legacy_material preserves unity textures and skips redundant copies when OPAQUE & 1.0
    out_dir = tmp_path / "out"
    prepared, _, missing = prepare_interchange_material(submesh, out_dir)
    assert not missing
    legacy_mat, legacy_files = prepare_legacy_material(prepared, out_dir)
    assert legacy_mat["pbrMetallicRoughness"]["metallicFactor"] == 1.0
    assert legacy_files == []
    with Image.open(out_dir / legacy_mat["textures"]["metallicTexture"]["path"]) as metal_img:
        assert metal_img.convert("RGB").getpixel((0, 0))[0] == 220
    with Image.open(out_dir / legacy_mat["textures"]["emissiveTexture"]["path"]) as emi_img:
        assert emi_img.convert("RGB").getpixel((0, 0)) == (90, 40, 200)


def test_c2c_m4_prepare_interchange_material_flips_dds_normal_to_opengl_and_reconstructs_z(tmp_path: Path) -> None:
    norm_dds = tmp_path / "armor_n.dds"
    # DirectX -Y tilt: (R=128 -> x=0, G=60 -> y_dx=-0.53 -> OpenGL G should be ~195, Z>200)
    Image.new("RGB", (4, 4), (128, 60, 0)).save(norm_dds, format="DDS", pixel_format="BC5")
    part = _make_submesh("Armor", "Armor", preview_normal_texture_path=str(norm_dds))
    out = tmp_path / "out"
    material, _, missing = prepare_interchange_material(part, out)
    assert not missing
    norm_info = material["textures"]["normalTexture"]
    assert norm_info["normal_space"] == "opengl"
    with Image.open(out / norm_info["path"]) as img:
        r, g, b, a = img.convert("RGBA").getpixel((0, 0))
    assert abs(r - 128) <= 3
    assert g > 185, f"expected DirectX G=60 flipped to OpenGL G~195, got {g}"
    assert b > 200
    assert a == 255

    # DX10 R8G8_UNORM (49) & R8G8_SNORM (51) recognized as two-channel DDS
    for dxgi in (49, 51):
        hdr = bytearray(148)
        hdr[0:4] = b"DDS "
        hdr[4:8] = (124).to_bytes(4, "little")
        hdr[84:88] = b"DX10"
        hdr[128:132] = dxgi.to_bytes(4, "little")
        sample = tmp_path / f"dxgi_{dxgi}.dds"
        sample.write_bytes(bytes(hdr))
        assert _is_two_channel_dds(sample) is True


def test_h2_alpha_mode_normalization_cutoff_and_opacity_pack_upgrade(tmp_path: Path) -> None:
    op_png = tmp_path / "trans.png"
    base_png = tmp_path / "base.png"
    Image.new("L", (4, 4), 200).save(op_png)  # transparency=200/255 => opacity~55/255
    Image.new("RGBA", (4, 4), (255, 255, 255, 255)).save(base_png)

    cutout_part = _make_submesh(
        "Hair",
        "HairMat",
        preview_alpha_mode="cutout",
        preview_material_parameters=(
            PreviewMaterialParameterInput(parameter_kind="float", parameter_name="_gltfAlphaCutoff", value="0.35", numeric_value=0.35),
        ),
    )
    cutout_mat = interchange_material(cutout_part)
    assert cutout_mat["alphaMode"] == "MASK"
    assert cutout_mat["alphaCutoff"] == pytest.approx(0.35)

    blend_part = _make_submesh("Glass", "GlassMat", preview_alpha_mode="blend")
    assert interchange_material(blend_part)["alphaMode"] == "BLEND"

    # Separate transparency texture on an OPAQUE base upgrades alphaMode -> BLEND and inverts map_Tr
    trans_part = _make_submesh(
        "Leaf",
        "LeafMat",
        texture_slots=(("base", str(base_png)), ("transparency", str(op_png))),
    )
    out = tmp_path / "pack"
    packed_mat, _, missing = prepare_interchange_material(trans_part, out)
    assert not missing
    assert packed_mat["alphaMode"] == "BLEND"
    with Image.open(out / packed_mat["textures"]["baseColorTexture"]["path"]) as out_base:
        assert out_base.convert("RGBA").getpixel((0, 0))[3] == 55


def test_c3_glb_replacement_import_respects_roundtrip_sidecar_uv_origin(tmp_path: Path) -> None:
    mesh = authored_mesh(tmp_path / "src")
    exported = export_glb(mesh, tmp_path / "with_sidecar")
    with_sidecar_glb = Path(exported[0])

    # Replacement import path on GLB WITH .meta.json sidecar vs WITHOUT sidecar.
    res_with = import_scene_mesh_with_report(with_sidecar_glb, preserve_skinning=True)
    assert res_with.uvs_v_flipped is False

    no_sidecar_glb = tmp_path / "plain.glb"
    no_sidecar_glb.write_bytes(with_sidecar_glb.read_bytes())
    res_without = import_scene_mesh_with_report(no_sidecar_glb, preserve_skinning=True)
    assert res_without.uvs_v_flipped is True

    # Expected PAC top-origin UVs match mesh.submeshes[0].uvs in BOTH modes:
    for part in res_without.mesh.submeshes:
        if res_without.uvs_v_flipped:
            part.uvs = [(u, 1.0 - v) for u, v in part.uvs]
    for a, b in zip(res_with.mesh.submeshes[0].uvs, mesh.submeshes[0].uvs, strict=True):
        assert a == pytest.approx(b, abs=1e-5)
    for a, b in zip(res_without.mesh.submeshes[0].uvs, mesh.submeshes[0].uvs, strict=True):
        assert a == pytest.approx(b, abs=1e-5)


def test_c4_dae_m5_collada_matrix_opacity_shininess_and_bindings(tmp_path: Path) -> None:
    tex = tmp_path / "wood.png"
    Image.new("RGBA", (4, 4), (160, 120, 80, 255)).save(tex)
    dae = tmp_path / "prop.dae"
    dae.write_text(
        f"""<?xml version="1.0" encoding="utf-8"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
  <library_images>
    <image id="img0"><init_from>{tex.name}</init_from></image>
  </library_images>
  <library_effects>
    <effect id="eff0">
      <profile_COMMON>
        <newparam sid="surf0"><surface type="2D"><init_from>img0</init_from></surface></newparam>
        <newparam sid="samp0"><sampler2D><source>surf0</source></sampler2D></newparam>
        <technique sid="common">
          <phong>
            <diffuse><texture texture="samp0" texcoord="UVMap"/></diffuse>
            <shininess><float>50.0</float></shininess>
            <transparent opaque="RGB_ZERO"><color>0.2 0.2 0.2 1.0</color></transparent>
            <transparency><float>1.0</float></transparency>
          </phong>
        </technique>
      </profile_COMMON>
    </effect>
  </library_effects>
  <library_materials>
    <material id="Mat0" name="WoodMat"><instance_effect url="#eff0"/></material>
  </library_materials>
  <library_geometries>
    <geometry id="geom0">
      <mesh>
        <source id="pos"><float_array id="pos-arr" count="9">0 0 0 1 0 0 0 1 0</float_array>
          <technique_common><accessor source="#pos-arr" count="3" stride="3">
            <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
          </accessor></technique_common>
        </source>
        <vertices id="verts"><input semantic="POSITION" source="#pos"/></vertices>
        <triangles material="Mat0" count="1">
          <input semantic="VERTEX" source="#verts" offset="0"/>
          <p>0 1 2</p>
        </triangles>
      </mesh>
    </geometry>
  </library_geometries>
  <library_visual_scenes>
    <visual_scene id="Scene">
      <node id="PropNode">
        <matrix>1 0 0 2 0 1 0 3 0 0 1 4 0 0 0 1</matrix>
        <instance_geometry url="#geom0">
          <bind_material><technique_common>
            <instance_material symbol="Mat0" target="#Mat0"/>
          </technique_common></bind_material>
        </instance_geometry>
      </node>
    </visual_scene>
  </library_visual_scenes>
  <scene><instance_visual_scene url="#Scene"/></scene>
</COLLADA>
""",
        encoding="utf-8",
    )
    res = import_scene_mesh_with_report(dae)
    assert res.material_bindings, "DAE imports must populate material_bindings"
    sm = res.mesh.submeshes[0]
    assert sm.vertices[0] != (0.0, 0.0, 0.0)
    params = {p.parameter_name: p.numeric_value for p in sm.preview_material_parameters}
    assert params["_glossinessFactor"] == pytest.approx(0.5, abs=1e-4)
    assert params["_alphaFactor"] == pytest.approx(0.8, abs=1e-3)


def _walk_fbx_nodes(data: bytes, start: int = 27, end: int | None = None):
    if end is None:
        end = len(data) - 13
    pos = start
    nodes = []
    while pos + 13 <= end:
        end_offset, _num_props, prop_len, name_len = struct.unpack_from("<IIIB", data, pos)
        if end_offset == 0:
            break
        name = data[pos + 13 : pos + 13 + name_len].decode("utf-8", errors="replace")
        props_start = pos + 13 + name_len
        children = _walk_fbx_nodes(data, props_start + prop_len, end_offset) if props_start + prop_len < end_offset else []
        nodes.append((name, data[props_start : props_start + prop_len], children))
        pos = end_offset
    return nodes


def test_h4_l3_native_fbx_single_layer0_unique_textures_uvset_properties70_and_clamped_colors(tmp_path: Path) -> None:
    mesh = authored_mesh(tmp_path / "src")
    part = mesh.submeshes[0]
    part.bone_indices, part.bone_weights, part.interchange_skin = [], [], None
    part.vertex_colors = [(-0.2, 1.5, 0.5, 1.2), (0.0, 0.5, 1.0, 1.0), (1.0, 0.25, 0.0, -0.1)]
    fbx_path = Path(export_fbx(mesh, str(tmp_path / "out"), "prop", scale=1))
    tree = _walk_fbx_nodes(fbx_path.read_bytes())
    objects = next(ch for name, _, ch in tree if name == "Objects")
    geom = next(ch for name, _, ch in objects if name == "Geometry")
    layer_zeros = [
        props for name, props, _ in geom
        if name == "Layer" and len(props) >= 5 and props[0:1] == b"I" and struct.unpack_from("<i", props, 1)[0] == 0
    ]
    assert len(layer_zeros) == 1, f"expected single Layer 0, got {len(layer_zeros)}"

    tex_nodes = [(props, ch) for name, props, ch in objects if name == "Texture"]
    tex_names = [props for props, _ in tex_nodes]
    assert len(tex_names) == len(set(tex_names)) >= 3
    for _, children in tex_nodes:
        assert any(n == "Properties70" and any(b"UVSet" in cp for _, cp, _ in ch) for n, _, ch in children)

    color_node = next(ch for name, _, ch in geom if name == "LayerElementColor")
    colors_props = next(props for name, props, _ in color_node if name == "Colors")
    arr_len = struct.unpack_from("<I", colors_props, 1)[0]
    vals = struct.unpack_from(f"<{arr_len}d", colors_props, 13)
    assert all(0.0 <= v <= 1.0 and math.isfinite(v) for v in vals)


def test_h5_m1_obj_mtl_ka_ao_hdr_ke_ns_bm_options_and_zero_normal_scale(tmp_path: Path) -> None:
    for fn in ("albedo.png", "ao.png", "bump.png", "optioned.png"):
        Image.new("RGBA", (4, 4), (180, 140, 100, 255)).save(tmp_path / fn)
    mtl = tmp_path / "mat.mtl"
    mtl.write_text(
        "\n".join([
            "newmtl Steel",
            "Kd 0.8 0.8 0.8",
            "Ke 3.0 1.5 0.0",
            "Ns 500",
            "map_Kd -s 1 1 1 albedo.png",
            "map_Ka ao.png",
            "map_Bump -bm 0.45 bump.png",
        ]),
        encoding="utf-8",
    )
    obj = tmp_path / "mesh.obj"
    obj.write_text(
        "mtllib mat.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\nvn 0 0 1\nusemtl Steel\nf 1/1/1 2/2/1 3/3/1\n",
        encoding="utf-8",
    )
    res = import_scene_mesh_with_report(obj)
    sm = res.mesh.submeshes[0]
    assert sm.texture == "albedo.png"
    assert Path(sm.preview_texture_path).name == "albedo.png"
    assert sm.preview_normal_texture_strength == pytest.approx(0.45)
    params = {p.parameter_name: p for p in sm.preview_material_parameters}
    assert params["_emissiveIntensity"].numeric_value == pytest.approx(3.0)
    assert params["_emissiveColor"].color_value == pytest.approx((1.0, 0.5, 0.0), abs=1e-4)
    assert params["_glossinessFactor"].numeric_value == pytest.approx(1.0 - math.sqrt(2.0 / 502.0), abs=1e-4)

    # M1: explicit normalTexture.scale == 0.0 must not fall back to 0.75
    zero_part = _make_submesh("Flat", "Flat")
    from cdmw.modding.scene_material_audit import _apply_scene_material_slots_to_submesh, _scene_material_slot

    _apply_scene_material_slots_to_submesh(
        zero_part,
        (_scene_material_slot("normal", str(tmp_path / "bump.png"), parameters=(
            PreviewMaterialParameterInput(parameter_kind="float", parameter_name="_gltfTextureScale", value="0", numeric_value=0.0),
        )),),
    )
    assert zero_part.preview_normal_texture_strength == 0.0


def test_l2_new_item_materials_merges_shared_material_submeshes(tmp_path: Path) -> None:
    from cdmw.services.new_item_materials import source_materials_from_import

    base_png = tmp_path / "b.png"
    norm_png = tmp_path / "n.png"
    mat_png = tmp_path / "m.png"
    for p in (base_png, norm_png, mat_png):
        Image.new("RGBA", (4, 4), (180, 180, 180, 255)).save(p)
    sm0 = _make_submesh("BladeA", "SharedSteel", vertices=[(0, 0, 0)], faces=[], texture_slots=(("base", str(base_png)),))
    sm1 = _make_submesh("BladeB", "SharedSteel", vertices=[(0, 0, 0)], faces=[], texture_slots=(("normal", str(norm_png)), ("material", str(mat_png))))
    mesh = ParsedMesh(path="sword.gltf", format="gltf", submeshes=[sm0, sm1])
    scene = SimpleNamespace(mesh=mesh, discovered_texture_files=(base_png, norm_png, mat_png), material_bindings=())
    section = SimpleNamespace(target_submesh_name="target0", source_material_name="SharedSteel", atlas_rects=())
    res = SimpleNamespace(source_owned_output_draw_sections=(section,))
    merged = source_materials_from_import(res, scene)["target0"]
    assert merged.base == base_png
    assert merged.normal == norm_png
    assert merged.material == mat_png


def test_wave5b_blender_51_bridge_normal_preservation_alpha_cutout_no_alias_and_dirty_save(tmp_path: Path) -> None:
    blender_executable()
    from cdmw.services.blender_bridge.returns import stage_return

    mesh = authored_mesh(tmp_path / "source")
    link, _prepared = publish_link(tmp_path / "ws", mesh, part_facts=[{"normal_space": "directx"}])
    facts = run_driver(
        tmp_path / "blender",
        None,
        [
            {"do": "image_facts"},
            {"do": "paint_role", "role": "albedo", "rgba": [20, 200, 40, 255]},
            {"do": "send", "route": "edit", "include_textures": True},
        ],
        link_root=link.root,
        link_id=link.link_id,
    )
    roles = facts["images"][0]
    # H3 #2: alpha_cutout must not alias albedo when MASK/BLEND wires the same Base Color image to Alpha
    assert "albedo" in roles
    assert "alpha_cutout" not in roles

    link.poll()
    staged = stage_return(link.root, link.private_root, link.return_waiting, link.package)
    # C2a: export_parts temporarily bypassed flip nodes so normalTexture survived in returned GLB
    returned_doc = glb_document(staged.assets[0].glb)
    assert "normalTexture" in returned_doc["materials"][0]
    assert {k.split(":")[2] for k in staged.textures} == {"albedo"}
