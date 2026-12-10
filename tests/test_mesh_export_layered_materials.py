"""Tests for layered archive export material binding and GLB provenance."""

from __future__ import annotations

import io
import json
import struct
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from cdmw.core.archive_mesh_export import _fbx_export_texture_mesh
from cdmw.modding.mesh_deformer import copy_extra_submesh_attrs
from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
from cdmw.modding.mesh_interchange_materials import interchange_material
from cdmw.modding.scene_gltf_authoring import authored_material
from cdmw.services.mesh_export_materials import (
    attach_layered_archive_materials,
    attach_session_game_material_provenance,
)
from cdmw.services.mesh_interchange_export import export_editable_mesh


def _dds_bytes(rgba: tuple[int, int, int, int] = (140, 110, 80, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (4, 4), rgba).save(buf, format="DDS")
    return buf.getvalue()


def _minimal_mesh(name: str = "CD_PHM_00_Vest_0071_01_01_01", material: str = "CD_PHM_00_Vest_0071_01_01_01"):
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    sub = SubMesh(
        name=name,
        material=material,
        texture="",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    return ParsedMesh(
        path="character/model/1_pc/phm_00/arm/cd_phm_00_arm_0071.pac",
        format="pac",
        submeshes=[sub],
        lod_levels=[[sub]],
    )


def _glb_json(path: Path) -> dict:
    raw = path.read_bytes()
    json_len, chunk_type = struct.unpack_from("<II", raw, 12)
    assert chunk_type == 0x4E4F534A
    return json.loads(raw[20 : 20 + json_len].decode("utf-8"))


def test_attach_layered_materials_and_provenance_roundtrip_glb(tmp_path, monkeypatch):
    monkeypatch.setattr("cdmw.rendering.native_preview_core.find_native_preview_core_binary", lambda: None)

    dds_path = "character/texture/cd_phm_00_vest_0071_d.dds"
    xml_path = "character/modelproperty/1_pc/phm_00/arm/cd_phm_00_arm_0071.pac_xml"
    pac_path = "character/model/1_pc/phm_00/arm/cd_phm_00_arm_0071.pac"
    xml_text = (
        '<PacXml>\n'
        '  <SkinnedMeshMaterialWrapper _subMeshName="CD_PHM_00_Vest_0071_01_01_01">\n'
        '    <Material Name="_resourceMaterial" _materialName="CharacterArmorVer2">\n'
        '      <MaterialParameterTexture StringItemID="_diffuseTexture" ItemID="1" _name="diffuse" Index="0">\n'
        f'        <ResourceReferencePath_ITexture Name="_value" _path="{dds_path}" />\n'
        '      </MaterialParameterTexture>\n'
        '    </Material>\n'
        '  </SkinnedMeshMaterialWrapper>\n'
        '</PacXml>\n'
    )
    pac_entry = SimpleNamespace(path=pac_path, basename="cd_phm_00_arm_0071.pac")
    xml_entry = SimpleNamespace(path=xml_path, basename="cd_phm_00_arm_0071.pac_xml")
    dds_entry = SimpleNamespace(path=dds_path, basename="cd_phm_00_vest_0071_d.dds")
    by_path = {
        pac_path: (pac_entry,),
        xml_path: (xml_entry,),
        dds_path: (dds_entry,),
    }
    by_basename = {
        pac_entry.basename: (pac_entry,),
        xml_entry.basename: (xml_entry,),
        dds_entry.basename: (dds_entry,),
    }
    payloads = {
        xml_path: xml_text.encode("utf-8"),
        dds_path: _dds_bytes(),
    }

    mesh = _minimal_mesh()
    summary = attach_layered_archive_materials(
        pac_entry,
        mesh,
        work_dir=tmp_path / "work",
        tex_dir=tmp_path / "tex",
        by_path=by_path,
        by_basename=by_basename,
        read_entry=lambda entry: payloads[entry.path],
    )
    assert summary["sidecar_path"] == xml_path
    assert summary["fallback_count"] == 1
    sub = mesh.submeshes[0]
    assert sub._cdmw_game_material_provenance == {
        "version": 1,
        "source_mesh_path": pac_path,
        "sidecar_path": xml_path,
        "wrapper_name": "CD_PHM_00_Vest_0071_01_01_01",
        "shader": "CharacterArmorVer2",
        "baked_preview": False,
    }

    # Verify interchange_material and export_glb -> import_glb_with_sidecar roundtrip.
    mat = interchange_material(sub)
    assert mat["extras"]["cdmw_game_material"]["wrapper_name"] == "CD_PHM_00_Vest_0071_01_01_01"

    glb_out = tmp_path / "export"
    glb_out.mkdir()
    export_glb(mesh, str(glb_out), "vest")
    doc = _glb_json(glb_out / "vest.glb")
    assert doc["materials"][0]["extras"]["cdmw_game_material"]["sidecar_path"] == xml_path

    reimported = import_glb_with_sidecar(str(glb_out / "vest.glb"))
    assert reimported.submeshes[0].interchange_material["extras"]["cdmw_game_material"]["shader"] == "CharacterArmorVer2"
    assert reimported.submeshes[0].interchange_material["extras"]["cdmw_game_material"]["source_mesh_path"] == pac_path


def test_interchange_material_prefers_baked_preview_over_unbaked_slot(tmp_path, monkeypatch):
    baked_png = tmp_path / "baked_base.png"
    Image.new("RGBA", (4, 4), (110, 90, 70, 255)).save(baked_png)
    raw_dds = tmp_path / "raw_d.dds"
    raw_dds.write_bytes(_dds_bytes((255, 255, 255, 255)))

    monkeypatch.setattr(
        "cdmw.modding.material_layer_bake.bake_preview_core_material",
        lambda _source: {"base_path": str(baked_png)},
    )

    sub = SimpleNamespace(
        name="CD_PHM_00_Vest_0071_01_01_01",
        material="CD_PHM_00_Vest_0071_01_01_01",
        texture="",
        texture_slots=[("base", str(raw_dds))],
        preview_native_material_overrides={
            "preview_core_material_source": {
                "batch": {
                    "shader_family": "CharacterArmorVer2",
                    "base_color_texture": str(raw_dds),
                    "material_layers": [
                        {"layer_index": 0, "base_color_texture": str(raw_dds), "color_multiplier": [0.5, 0.4, 0.3, 1.0]}
                    ],
                },
                "package": str(tmp_path),
                "conservation": {},
            },
        },
        _cdmw_game_material_provenance={
            "version": 1,
            "source_mesh_path": "character/model/1_pc/phm_00/vest.pac",
            "sidecar_path": "character/modelproperty/1_pc/phm_00/vest.pac_xml",
            "wrapper_name": "CD_PHM_00_Vest_0071_01_01_01",
            "shader": "CharacterArmorVer2",
            "baked_preview": False,
        },
    )

    dst = SimpleNamespace()
    copy_extra_submesh_attrs(sub, dst)
    assert dst._cdmw_game_material_provenance["wrapper_name"] == "CD_PHM_00_Vest_0071_01_01_01"

    mat = interchange_material(dst)
    assert Path(mat["textures"]["baseColorTexture"]["path"]) == baked_png
    assert mat["extras"]["cdmw_game_material"]["baked_preview"] is True


def test_fbx_export_texture_mesh_preserves_extracted_preview_slots(tmp_path):
    baked_png = tmp_path / "baked.png"
    baked_png.write_bytes(b"png")
    sub = SimpleNamespace(
        name="PartA",
        material="MatA",
        texture="",
        texture_slots=[("base", str(baked_png))],
        preview_native_material_overrides={
            "preview_core_material_source": {"batch": {"material_layers": [{"layer_index": 0}]}},
        },
    )
    out_mesh = _fbx_export_texture_mesh(SimpleNamespace(submeshes=[sub]), (), tmp_path)
    assert out_mesh.submeshes[0].texture_slots == [("base", str(baked_png))]


def test_export_editable_mesh_runs_provenance_without_textures(tmp_path):
    from cdmw.services.mesh_service_state import MeshExportSnapshot

    mesh = _minimal_mesh()

    class _Svc:
        def capture_export_snapshot(self, _sid, *, stop_event=None, expected_mesh_revision=None, include_textures=True):
            return MeshExportSnapshot(
                session_id="sess1",
                mesh_revision=1,
                native_edit_revision=0,
                material_generation=0,
                texture_revisions=(),
                mesh=mesh,
                base_mesh=mesh,
                original_data=b"",
            )

        def export_snapshot_report(self, _snap, *, artifacts=None, output_reparse=None):
            return {"artifacts": list(artifacts or ()), "output_reparse": output_reparse or {"status": "ok"}}

    result = export_editable_mesh(
        _Svc(),
        "sess1",
        tmp_path / "out",
        name="armor",
        formats=("glb",),
        include_textures=False,
        provenance_resolver=lambda m: attach_session_game_material_provenance(m, working_path=mesh.path),
        verify_reparse=False,
    )
    doc = _glb_json(Path(result["mesh_path"]))
    prov = doc["materials"][0]["extras"]["cdmw_game_material"]
    assert prov["source_mesh_path"] == mesh.path
    assert prov["sidecar_path"] == "character/modelproperty/1_pc/phm_00/arm/cd_phm_00_arm_0071.pac_xml"


def test_resolve_session_layered_materials_does_not_bake_when_disk_source_exists(tmp_path, monkeypatch):
    import cdmw.services.mesh_export_materials as mem

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    diff = pkg / "det.png"
    mask = pkg / "mask.png"
    Image.new("RGBA", (4, 4), (200, 100, 80, 255)).save(diff)
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(mask)

    sub = SimpleNamespace(
        name="ArmorSub",
        material="ArmorMat",
        texture="",
        texture_slots=(),
        preview_native_material_overrides={
            "preview_core_material_source": {
                "package": str(pkg),
                "batch": {
                    "shader_family": "SkinnedMeshStandard_Ver2",
                    "material_layers": [
                        {"layer_role": "base", "shader_family": "SkinnedMeshStandard_Ver2"},
                        {
                            "layer_role": "detail",
                            "mask_channel": "r",
                            "mask_source": str(mask),
                            "diffuse_source": str(diff),
                        },
                    ],
                },
            }
        },
    )
    mesh = SimpleNamespace(path="character/model/1_pc/armor.pac", submeshes=[sub])

    monkeypatch.setattr(
        "cdmw.modding.material_layer_bake.bake_preview_core_material",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not bake")),
    )
    monkeypatch.setattr(
        mem,
        "attach_layered_archive_materials",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not re-attach")),
    )
    provenance_calls: list[object] = []
    monkeypatch.setattr(
        mem,
        "attach_session_game_material_provenance",
        lambda m, **_kw: provenance_calls.append(m),
    )

    mem.resolve_session_layered_materials(
        mesh,
        archive_source=object(),
        session=None,
        working_path=mesh.path,
        work_dir=tmp_path / "work",
        tex_dir=tmp_path / "tex",
        include_textures=True,
    )
    assert provenance_calls == [mesh]


def test_controller_fallback_resolver_uses_persistent_layered_cache(tmp_path, monkeypatch):
    from cdmw.services.blender_bridge.controller import BlenderBridgeController
    import cdmw.services.mesh_export_materials as mem

    seen: dict[str, Path] = {}

    def _fake_resolve(_mesh, **kwargs):
        seen["work_dir"] = Path(kwargs["work_dir"])
        seen["tex_dir"] = Path(kwargs["tex_dir"])

    monkeypatch.setattr(mem, "resolve_session_layered_materials", _fake_resolve)
    cache_root = tmp_path / "blender_bridge_private" / "_layered_cache"
    resolver = BlenderBridgeController._archive_texture_fallback_resolver(
        archive_source=object(),
        session=SimpleNamespace(archive_refit_context=None),
        working=SimpleNamespace(path="character/model/armor.pac"),
        cache_dir=cache_root,
    )
    resolver(SimpleNamespace(submeshes=[]))
    assert seen["work_dir"] == cache_root / "_layered_work"
    assert seen["tex_dir"] == cache_root / "_archive_textures"
