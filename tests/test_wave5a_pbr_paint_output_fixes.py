"""Tests for Wave 5A baked PBR paint output fixes (C3, H1, H4, M3)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from cdmw.core.pac_xml_standard_material import EMISSIVE_SHADER, STANDARD_SHADER, find_material_wrappers
from cdmw.models import ArchiveEntry
from cdmw.services.mesh_pbr_paint_output import (
    BakedPbrMaterialOverride,
    apply_baked_pbr_xml_patch,
    encode_baked_pbr_material_outputs,
    plan_baked_pbr_material_outputs,
)

MESH_PATH = "character/model/test/cd_phm_01_armor.pac"
XML_PATH = "character/modelproperty/test/cd_phm_01_armor.pac_xml"


def _xml_with_flag(flag_attr: str = "") -> str:
    extra = (
        f'\n\t\t\t\t<MaterialParameterBitFlag32 StringItemID="_renderSettingFlag" ItemID="0" _name="_renderSettingFlag" _value="{flag_attr}" Index="0"/>'
        if flag_attr
        else ""
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<root>
\t<SkinnedMeshMaterialWrapper _subMeshName="Armor_Part">
\t\t<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">
\t\t\t<Vector Name="_permutations"/>
\t\t\t<Vector Name="_parameters">{extra}
\t\t\t</Vector>
\t\t</Material>
\t</SkinnedMeshMaterialWrapper>
</root>
"""


def _entry(tmp_path: Path, path: str) -> ArchiveEntry:
    return ArchiveEntry(
        path=path,
        pamt_path=tmp_path / "game" / "0009" / "0.pamt",
        paz_file=tmp_path / "game" / "0009" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )


def test_h4_cutout_preserves_existing_double_sided_render_flag(tmp_path: Path) -> None:
    xml_entry = _entry(tmp_path, XML_PATH)
    mesh_entry = _entry(tmp_path, MESH_PATH)
    ov = BakedPbrMaterialOverride(
        part_index=0,
        part_name="Armor_Part",
        material_name="Mat_Armor",
        resolution=4,
        base_color_rgba=np.full((4, 4, 4), 180, dtype=np.uint8),
        material_rgba=np.full((4, 4, 4), 128, dtype=np.uint8),
        normal_rgba=np.full((4, 4, 4), 128, dtype=np.uint8),
        has_cutout_alpha=True,
    )
    xml_text = _xml_with_flag("2")
    plan = plan_baked_pbr_material_outputs(
        mesh_entry,
        {0: ov},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: xml_text.encode("utf-8"),
    )
    wrappers = {w.submesh_name: w for w in find_material_wrappers(plan.rewritten_xml_text)}
    assert wrappers["Armor_Part"].shader == STANDARD_SHADER
    assert wrappers["Armor_Part"].value("_renderSettingFlag") == "3"

    patched = apply_baked_pbr_xml_patch(xml_text, plan).decode("utf-8")
    patched_wrappers = {w.submesh_name: w for w in find_material_wrappers(patched)}
    assert patched_wrappers["Armor_Part"].value("_renderSettingFlag") == "3"


def test_h1_m3_c3_baked_pbr_normal_y_flip_mat_bc7_alpha_and_rgb_emissive(tmp_path: Path) -> None:
    xml_entry = _entry(tmp_path, XML_PATH)
    mesh_entry = _entry(tmp_path, MESH_PATH)
    base = np.full((4, 4, 4), 190, dtype=np.uint8)
    mat = np.full((4, 4, 4), 110, dtype=np.uint8)
    mat[:, :, 0] = 211
    mat[:, :, 1] = 64
    mat[:, :, 2] = 240
    mat[:, :, 3] = 177
    norm = np.full((4, 4, 4), 128, dtype=np.uint8)
    norm[:, :, 1] = 40  # OpenGL +Y stored while normal_y_inverted=True -> DirectX -Y should flip to 215
    emissive = np.zeros((4, 4, 4), dtype=np.uint8)
    emissive[:, :, 2] = 255  # Pure blue glow (R=0, B=255)
    emissive[:, :, 3] = 255

    ov = BakedPbrMaterialOverride(
        part_index=0,
        part_name="Armor_Part",
        material_name="Mat_Armor",
        resolution=4,
        base_color_rgba=base,
        material_rgba=mat,
        normal_rgba=norm,
        emissive_rgba=emissive,
        has_cutout_alpha=False,
        normal_y_inverted=True,
    )
    xml_text = _xml_with_flag("")
    plan = plan_baked_pbr_material_outputs(
        mesh_entry,
        {0: ov},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: xml_text.encode("utf-8"),
    )
    wrappers = {w.submesh_name: w for w in find_material_wrappers(plan.rewritten_xml_text)}
    em_wrapper = wrappers["Armor_Part"]
    assert em_wrapper.shader == EMISSIVE_SHADER
    assert em_wrapper.textures["_emissiveIntensityTexture"] == plan.outputs[0].emissive_path
    assert em_wrapper.textures["_emissiveProgressTexture"] == plan.outputs[0].emissive_path
    assert em_wrapper.textures["_emissiveProgressMaskTexture"] == plan.outputs[0].emissive_path
    assert em_wrapper.value("_emissiveProgressColor") == "#FFFFFFFF"
    assert em_wrapper.value("_emissiveProgressGauge") == "1.000000"
    assert em_wrapper.value("_emissiveIntensity") == "0.000000"

    recorded: list[tuple[str, str, bool, np.ndarray]] = []

    def fake_enc(png_path, dds_path, rgba, *, dds_format, mip_count, rgb_only=False, **_kw):
        recorded.append((dds_path.name, dds_format, rgb_only, rgba.copy()))
        return b"DDS " + bytes(144)

    _patches, _additions = encode_baked_pbr_material_outputs(plan, tmp_path / "work", encoder=fake_enc)
    by_name = {name: (fmt, rgb_only, arr) for name, fmt, rgb_only, arr in recorded}

    mat_fmt, mat_rgb_only, mat_arr = by_name["p0_mat.dds"]
    assert mat_fmt == "BC7_UNORM"
    assert mat_rgb_only is False
    assert int(mat_arr[0, 0, 3]) == 177

    norm_fmt, _, norm_arr = by_name["p0_norm.dds"]
    assert norm_fmt == "BC5_UNORM"
    assert int(norm_arr[0, 0, 1]) == 215
    assert int(norm[0, 0, 1]) == 40  # Input array must not be mutated in place

    em_fmt, em_rgb_only, _ = by_name["p0_emissive.dds"]
    assert em_fmt == "BC7_UNORM_SRGB"
    assert em_rgb_only is True
