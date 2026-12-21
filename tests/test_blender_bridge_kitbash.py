"""Unit tests for Blender Bridge provenance preservation, kitbashing rules, and baked-preview guardrails."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core import features, glb_verify
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.blender_bridge.package import prepare_asset_glb
from cdmw.services.blender_bridge.returns import stage_return


def _sample_pac_mesh(source_path: str, name: str, material_name: str, wrapper_name: str, shader: str = "SkinnedMeshStandard_Ver2") -> ParsedMesh:
    sub = SubMesh(
        name=name,
        material=material_name,
        texture="",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    sub._cdmw_game_material_provenance = {
        "version": 1,
        "source_mesh_path": source_path,
        "sidecar_path": source_path.replace("/model/", "/modelproperty/").replace(".pac", ".pac_xml"),
        "wrapper_name": wrapper_name,
        "shader": shader,
        "baked_preview": True,
    }
    return ParsedMesh(path=source_path, format="pac", submeshes=[sub], lod_levels=[[sub]])


def test_pinned_export_remains_unchanged_and_pack_glb_roundtrips():
    assert features.PINNED_EXPORT["export_extras"] is False
    doc = {"asset": {"version": "2.0"}, "materials": [{"name": "MatA", "extras": {"cdmw_game_material": {"wrapper_name": "MatA"}}}]}
    packed = glb_verify.pack_glb_chunks(doc, b"\x01\x02\x03\x04")
    parsed_doc, parsed_bin = glb_verify.parse_glb(packed)
    assert parsed_doc == doc
    assert parsed_bin == b"\x01\x02\x03\x04"


def test_prepare_asset_glb_records_material_provenance(tmp_path):
    pac_path = "character/model/1_pc/phm_00/arm/cd_phm_00_arm_0071.pac"
    mesh = _sample_pac_mesh(pac_path, "VestPart", "VestMat", "CD_PHM_00_Vest_0071_01_01_01")
    export_glb(mesh, str(tmp_path), "vest")
    glb_bytes = (tmp_path / "vest.glb").read_bytes()

    prepared = prepare_asset_glb(
        glb_bytes,
        asset_id="arm_0071",
        stem="cd_phm_00_arm_0071",
    )
    assert len(prepared.parts) == 1
    part = prepared.parts[0]
    assert part["material_provenance"]["source_mesh_path"] == pac_path
    assert part["material_provenance"]["wrapper_name"] == "CD_PHM_00_Vest_0071_01_01_01"
    assert part["material_provenance"]["baked_preview"] is True
    assert "VestMat" in part["material_provenance_by_name"]

    # Re-verifying the tagged GLB succeeds.
    verified = glb_verify.verify_glb(prepared.glb_bytes, require_vertex_ids=True)
    assert verified["nodes"] >= 1


def test_stage_return_records_texture_warnings_and_baked_preview_modified_keys(tmp_path):
    from PIL import Image

    link_root = tmp_path / "link"
    priv_root = tmp_path / "priv"
    link_root.mkdir()
    priv_root.mkdir()

    # Valid minimal GLB for route="replacement"
    mesh = _sample_pac_mesh("character/model/a.pac", "PartA", "MatA", "WrapperA")
    export_glb(mesh, str(link_root), "asset")
    glb_path = link_root / "asset.glb"
    tex_path = link_root / "albedo.png"
    Image.new("RGBA", (2, 2)).save(tex_path)

    package = {
        "generation": 1,
        "assets": [{"asset_id": "a0", "stem": "a"}],
        "parts": [{"asset_id": "a0", "part_index": 0}],
    }
    message = {
        "link_id": "lnk1",
        "seq": 2,
        "body": {
            "route": "replacement",
            "generation": 1,
            "include_textures": True,
            "texture_warnings": ["PartA: painted over a baked layered preview"],
            "files": [
                {
                    "role": "asset",
                    "asset_id": "a0",
                    "path": "asset.glb",
                    "size": glb_path.stat().st_size,
                    "sha256": hashlib.sha256(glb_path.read_bytes()).hexdigest(),
                },
                {
                    "role": "texture",
                    "texture_role": "albedo",
                    "asset_id": "a0",
                    "part_index": 0,
                    "path": "albedo.png",
                    "size": tex_path.stat().st_size,
                    "sha256": hashlib.sha256(tex_path.read_bytes()).hexdigest(),
                    "baked_preview_modified": True,
                },
            ],
        },
    }
    staged = stage_return(link_root, priv_root, message, package)
    assert staged.texture_warnings == ("PartA: painted over a baked layered preview",)
    assert staged.baked_preview_modified_keys == frozenset({"a0:0:albedo"})


def test_exporter_warns_when_foreign_provenance_present_in_direct_export(tmp_path, monkeypatch):
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter

    target_pac = "character/model/1_pc/phm_00/arm/target.pac"
    donor_pac = "character/model/1_pc/phm_00/arm/donor.pac"
    mesh = _sample_pac_mesh(donor_pac, "PartA", "MatA", "DonorWrapper")
    export_glb(mesh, str(tmp_path), "edited")
    glb_path = tmp_path / "edited.glb"

    orig_mesh = _sample_pac_mesh(target_pac, "PartA", "MatA", "TargetWrapper")
    orig_mesh.submeshes[0].source_vertex_offsets = [0, 40, 80]

    class _FakeMeshSvc:
        def load_mesh_bytes(self, _data, _norm, *, run_roundtrip=False):
            return orig_mesh

    monkeypatch.setattr("cdmw.services.mesh_service.MeshService", lambda: _FakeMeshSvc())
    monkeypatch.setattr(
        "cdmw.modding.mesh_pac_topology_builder.build_pac_topology_rebuild",
        lambda _orig, _edited, raw: b"PAC_OUT:" + raw,
    )

    out_bytes, used_route, warnings = BlenderDirectExporter().export_mesh_bytes(
        glb_path=glb_path,
        sidecar_path=None,
        original_bytes=b"ORIG",
        source_path=target_pac,
        route="replacement",
    )
    assert out_bytes == b"PAC_OUT:ORIG"
    assert used_route == "replacement"
    assert any("Existing Game Materials" in w for w in warnings)


def test_associated_extra_objects_kitbash_vs_character_sibling(monkeypatch):
    import importlib
    import sys

    class _FakeCol:
        def __init__(self, name):
            self.name = name

    class _FakeMod:
        def __init__(self, arm):
            self.type = "ARMATURE"
            self.object = arm

    class _FakeObj:
        def __init__(self, name, *, cols=(), parent=None, arm=None, selected=False, **props):
            self.name = name
            self.type = "MESH"
            self.users_collection = list(cols)
            self.parent = parent
            self.modifiers = [_FakeMod(arm)] if arm is not None else []
            self._selected = selected
            self._arm = arm
            self._props = props

        def find_armature(self):
            return self._arm

        def select_get(self):
            return self._selected

        def hide_get(self):
            return False

        def keys(self):
            return list(self._props.keys())

        def get(self, key, default=None):
            return self._props.get(key, default)

        def __getitem__(self, key):
            return self._props[key]

    fake_bpy = SimpleNamespace(
        data=SimpleNamespace(collections={}, objects=[]),
        context=SimpleNamespace(
            view_layer=SimpleNamespace(objects=None),
            scene=SimpleNamespace(collection=_FakeCol("Scene Collection")),
        ),
        ops=SimpleNamespace(),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    monkeypatch.setattr(blender_io, "bpy", fake_bpy)
    monkeypatch.setattr(blender_io, "_active_cdmw_link_ids", lambda lid: {lid, "other_link"})

    class _FakeArmature:
        def __init__(self, name):
            self.type = "ARMATURE"
            self.name = name

    col_target = _FakeCol("TargetArmor")
    col_donor = _FakeCol("DonorArmor")
    shared_rig = _FakeArmature("SharedRig")

    target_part = _FakeObj(
        "TargetVest",
        cols=(col_target,),
        arm=shared_rig,
        cdmw_link_id="lnk1",
        cdmw_asset_id="target_arm",
        cdmw_part_index=0,
        cdmw_character_stem="phm_01",
    )
    donor_pulled_arm_combined = _FakeObj(
        "DonorPauldron",
        cols=(col_target,),
        arm=shared_rig,
        cdmw_link_id="lnk1",
        cdmw_asset_id="donor_arm",
        cdmw_part_index=0,
    )
    sibling_uncombined = _FakeObj(
        "SiblingBoots",
        cols=(col_donor,),
        arm=shared_rig,
        cdmw_link_id="lnk1",
        cdmw_asset_id="sibling_boots",
        cdmw_part_index=0,
        cdmw_character_stem="phm_01",
    )
    donor_uncombined = _FakeObj(
        "UnrelatedSword",
        cols=(col_donor,),
        arm=None,
        cdmw_link_id="lnk1",
        cdmw_asset_id="sword_other",
        cdmw_part_index=0,
    )
    other_link_uncombined = _FakeObj(
        "OtherSessionMesh",
        cols=(col_donor,),
        arm=_FakeArmature("OtherRig"),
        cdmw_link_id="other_link",
        cdmw_asset_id="other",
        cdmw_part_index=0,
    )
    cross_link_attached = _FakeObj(
        "HubDonorAttached",
        cols=(col_donor,),
        arm=shared_rig,
        cdmw_link_id="other_link",
        cdmw_asset_id="hub_donor",
        cdmw_part_index=0,
    )

    fake_bpy.data.objects = [
        target_part,
        donor_pulled_arm_combined,
        sibling_uncombined,
        donor_uncombined,
        other_link_uncombined,
        cross_link_attached,
    ]
    fake_bpy.context.view_layer.objects = {o.name: o for o in fake_bpy.data.objects}

    extras = blender_io.associated_extra_objects([target_part], "lnk1")
    assert [o.name for o in extras] == ["DonorPauldron", "HubDonorAttached"]


def test_provenance_attached_when_textures_disabled_and_for_local_files(tmp_path):
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.mesh_export_materials import attach_archive_game_material_provenance

    pac_path = tmp_path / "phm_vest.pac"
    xml_path = tmp_path / "phm_vest.pac_xml"
    xml_path.write_text(
        "<PacXml>\n"
        '  <SkinnedMeshMaterialWrapper Name="wrapper" _subMeshName="VestMat">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">\n'
        '      <MaterialParameterTexture StringItemID="_diffuseTexture" ItemID="1" _name="diffuseTexture" Index="0">\n'
        '        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/vest_d.dds" />\n'
        '      </MaterialParameterTexture>\n'
        '    </Material>\n'
        '  </SkinnedMeshMaterialWrapper>\n'
        "</PacXml>\n",
        encoding="utf-8",
    )
    mesh = ParsedMesh(
        path=str(pac_path),
        format="pac",
        submeshes=[SubMesh(name="Vest", material="VestMat", texture="", vertices=[], normals=[], uvs=[], faces=[])],
    )
    attach_archive_game_material_provenance(None, mesh, local_dir=tmp_path, source_path=str(pac_path))
    prov = getattr(mesh.submeshes[0], "_cdmw_game_material_provenance", None)
    assert prov is not None
    assert prov["version"] == 1
    assert prov["shader"] == "SkinnedMeshStandard_Ver2"
    assert prov["wrapper_name"] == "VestMat"
    assert prov["sidecar_path"].endswith("phm_vest.pac_xml")
    assert prov["source_mesh_path"].endswith("phm_vest.pac")


def test_checks_and_autofixers_kitbash_rules_and_detachment(monkeypatch):
    import importlib
    import sys
    from cdmw.blender_addon.cdmw_blender_bridge.core import checks

    assert "replacement" not in checks.RULES["UNKNOWN_BONE"][1]
    assert "edit" in checks.RULES["UNKNOWN_BONE"][1]
    assert checks.finding("UNKNOWN_BONE", "Body", "bone").suggest_route == "replacement"
    assert checks.finding("PART_MISSING", "Body", "gone").suggest_route == "replacement"
    dup = checks.finding("PART_DUPLICATED", "Body", "dup")
    assert dup.fixer == "detach_duplicate_tags"
    assert dup.suggest_route == "replacement"

    # Exercise detach_duplicate_tags & remap_unknown_bones with stubbed Blender modules
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(data=SimpleNamespace(objects=[]), ops=SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mathutils", SimpleNamespace(Matrix=object, Vector=object))
    autofix = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.autofix")
    importlib.reload(autofix)

    class _GroupList(list):
        def get(self, name):
            return next((g for g in self if g.name == name), None)

        def new(self, *, name):
            weights = {}
            def _add(vids, w, _mode):
                for vid in vids:
                    weights[vid] = w
            def _remove(vids):
                for vid in vids:
                    weights.pop(vid, None)
            g = SimpleNamespace(name=name, index=len(self), weights=weights, add=_add, remove=_remove)
            self.append(g)
            return g

    class _Obj:
        def __init__(self, name, vg_names=(), weighted_verts=0, **props):
            self.name = name
            self.type = "MESH"
            self.props = dict(props)
            self.vertex_groups = _GroupList()
            for n in vg_names:
                g = self.vertex_groups.new(name=n)
                g.weights.update({i: 1.0 for i in range(weighted_verts)})
            self.data = SimpleNamespace(
                vertices=[
                    SimpleNamespace(
                        index=i,
                        groups=[SimpleNamespace(group=idx, weight=1.0) for idx in range(len(self.vertex_groups))],
                    )
                    for i in range(weighted_verts)
                ]
            )

        def find_armature(self):
            return None

        def keys(self):
            return list(self.props.keys())

        def get(self, k, d=None):
            return self.props.get(k, d)

        def __contains__(self, k):
            return k in self.props

        def __delitem__(self, k):
            del self.props[k]

        def __getitem__(self, k):
            return self.props[k]

        def __setitem__(self, k, v):
            self.props[k] = v

    orig = _Obj("Vest", cdmw_link_id="l1", cdmw_asset_id="a1", cdmw_part_index=0, cdmw_node_name="Vest")
    dup_obj = _Obj("Vest.001", cdmw_link_id="l1", cdmw_asset_id="a1", cdmw_part_index=0, cdmw_node_name="Vest", cdmw_game_material="keep")
    res = autofix.detach_duplicate_tags([orig, dup_obj], {"link_id": "l1"})
    assert res == {"Vest.001": 1}
    assert "cdmw_part_index" not in dup_obj
    assert "cdmw_link_id" not in dup_obj
    assert "cdmw_asset_id" not in dup_obj
    assert dup_obj["cdmw_game_material"] == "keep"
    assert "cdmw_part_index" in orig

    donor_unknown = _Obj("DonorHorn", vg_names=("WeirdBone",), weighted_verts=2, cdmw_game_material="x")
    count = autofix.remap_unknown_bones(
        donor_unknown,
        {"skeleton": {"bones": ["Bip01 Spine", "WeirdParent"]}, "parts": [{"palette": ["Bip01 Spine"]}]},
    )
    assert count == 2
    assert donor_unknown.vertex_groups.get("Bip01 Spine") is not None
    assert donor_unknown.vertex_groups.get("Bip01 Spine").weights == {0: 1.0, 1: 1.0}


def test_review_summary_pauses_fast_apply_on_baked_preview_texture_warning():
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge import returns

    sub = SubMesh(name="Body", material="M", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)])
    mesh = ParsedMesh(path="a.pac", format="pac", submeshes=[sub])
    pkg_rows = [{"asset_id": "a1", "source_path": "character/model/a.pac", "label": "Armor", "parts": [{"part_index": 0, "name": "Body"}]}]
    summary = returns.review_summary(
        mesh,
        mesh,
        pkg_rows,
        route="replacement",
        texture_warnings=["Could not inspect baked preview slot on Vest."],
        baked_preview_modified_keys=["vest::diffuse"],
    )
    codes = [w["code"] for w in summary["warnings"]]
    assert "BAKED_PREVIEW_TEXTURE" in codes
    assert "BAKED_PREVIEW_TEXTURE" in summary["fast_apply_pauses"]


def test_version_warning_and_item_set_replacement_flow(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import ADDON_VERSION
    from cdmw.services.blender_bridge import returns as _ret
    from cdmw.services.blender_bridge.controller import BlenderBridgeController
    from cdmw.services.blender_bridge.link import CdmwLink
    from tests.blender_bridge_helpers import FakeBlender

    assert ADDON_VERSION == "3.1.3"
    ws = tmp_path / "ws"
    ctrl = BlenderBridgeController(ws)
    link = CdmwLink(ws, "a", alive=lambda _pid: True)
    link.begin_export()
    link.mark_launch()
    link.mark_launched(4242)
    link.package = {"link_id": link.link_id, "parts": [{"part_index": 0, "has_cloth_binding": False}]}
    ctrl.link = link

    peer = FakeBlender(link.root, link.link_id, pid=4242)
    peer.mailbox.send(
        "hello",
        {
            "blender": "5.1.1",
            "version": [5, 1, 1],
            "pid": 4242,
            "addon_version": "3.0.0",
            "missing_options": [],
            "capabilities": ["edit_v1"],
            "version_note": "",
        },
    )
    ctrl.poll()
    assert "3.0.0" in ctrl.version_note
    assert ADDON_VERSION in ctrl.version_note
    assert ctrl.state()["version_note"] == ctrl.version_note

    link.send_result = lambda *_a, **_kw: None
    staged = _ret.StagedReturn(
        link_id=link.link_id,
        seq=1,
        route="replacement",
        generation=0,
        token="tok1",
        folder=tmp_path,
        assets=(_ret.StagedAsset(asset_id="a1", glb=tmp_path / "ret.glb", companion=None, renamed={}, verification={}),),
        texture_warnings=("Modified baked preview cannot edit shader maps",),
        baked_preview_modified_keys=frozenset({"vest::diffuse"}),
    )
    link.return_waiting = {"seq": staged.seq}
    reviewed = ctrl._record_review(staged, {}, 0)
    handed = ctrl.replacement_handoff(reviewed.token, mesh_revision=0)
    assert handed.token == reviewed.token
    warnings = ctrl.take_handoff_warnings()
    assert warnings == ("Modified baked preview cannot edit shader maps",)
    assert ctrl.take_handoff_warnings() == ()


def test_hub_export_merges_client_warnings_and_transplants_unambiguous_dmm_xml(tmp_path):
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.mesh_existing_materials import list_pac_xml_materials
    from cdmw.services.mesh_existing_materials import transplant_pac_xml_materials

    target_xml_path = "character/modelproperty/1_pc/phm_00/arm/target.pac_xml"
    donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor.pac_xml"
    (tmp_path / target_xml_path).parent.mkdir(parents=True, exist_ok=True)
    target_xml_text = (
        "<PacXml>\n"
        '  <SkinnedMeshMaterialWrapper Name="wrapper" _subMeshName="TargetSlot">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard">\n'
        '      <MaterialParameterTexture StringItemID="_diffuseTexture" ItemID="1" _name="diffuseTexture" Index="0">\n'
        '        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/orig.dds" />\n'
        '      </MaterialParameterTexture>\n'
        '    </Material>\n'
        '  </SkinnedMeshMaterialWrapper>\n'
        "</PacXml>\n"
    )
    donor_xml_text = (
        "<PacXml>\n"
        '  <SkinnedMeshMaterialWrapper Name="wrapper" _subMeshName="DonorWrapper">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">\n'
        '      <MaterialParameterTexture StringItemID="_diffuseTexture" ItemID="1" _name="diffuseTexture" Index="0">\n'
        '        <ResourceReferencePath_ITexture Name="_value" _path="character/texture/donor.dds" />\n'
        '      </MaterialParameterTexture>\n'
        '    </Material>\n'
        '  </SkinnedMeshMaterialWrapper>\n'
        "</PacXml>\n"
    )
    (tmp_path / target_xml_path).write_text(target_xml_text, encoding="utf-8")
    (tmp_path / donor_xml_path).write_text(donor_xml_text, encoding="utf-8")

    sub = SubMesh(name="DonorMesh", material="DonorMat", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)])
    sub._cdmw_game_material_provenance = {
        "schema": 1,
        "source_mesh_path": "character/model/1_pc/phm_00/arm/donor.pac",
        "sidecar_path": donor_xml_path,
        "wrapper_name": "DonorWrapper",
        "shader": "SkinnedMeshStandard_Ver2",
        "texture_slots": ["Diffuse=character/texture/donor.dds"],
    }
    mesh = ParsedMesh(path="direct.glb", format="glb", submeshes=[sub])
    export_glb(mesh, tmp_path, name="direct")
    glb_path = tmp_path / "direct.glb"

    target_parsed = ParsedMesh(
        path="character/model/1_pc/phm_00/arm/target.pac",
        format="pac",
        submeshes=[SubMesh(name="TargetSlot", material="TargetSlot", texture="", vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)])],
    )
    import cdmw.modding.mesh_parser as _mp
    orig_parse = _mp.parse_mesh
    _mp.parse_mesh = lambda _d, _p: target_parsed
    try:
        exp = BlenderDirectExporter()
        transplants, ambiguous = exp.inspect_dmm_material_transplants(
            glb_path=glb_path,
            sidecar_path=None,
            original_bytes=b"dummy_pac",
            source_path="character/model/1_pc/phm_00/arm/target.pac",
        )
        assert ambiguous is False
        assert transplants == {"TargetSlot": (donor_xml_path, "DonorWrapper")}
        out_xml = transplant_pac_xml_materials(
            target_xml_text,
            {"TargetSlot": (donor_xml_text, "DonorWrapper")},
        )
        mats = list_pac_xml_materials(out_xml)
        assert mats[0].shader == "SkinnedMeshStandard_Ver2"
        assert "character/texture/donor.dds" in mats[0].texture_paths
    finally:
        _mp.parse_mesh = orig_parse


def test_direct_exporter_sidecar_topology_fallback_and_mixed_wrapper_ambiguity(tmp_path: Path) -> None:
    import json
    import pytest
    from types import SimpleNamespace
    from cdmw.core.pac_xml_material_transplant import transplant_pac_xml_materials
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    import cdmw.modding.mesh_parser as _mp

    donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor.pac_xml"
    donor_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<PacXml>\n"
        '  <SkinnedMeshMaterialWrapper _subMeshName="Body_Inside" Type="SkinnedMeshMaterialWrapper">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"></Material>\n'
        "  </SkinnedMeshMaterialWrapper>\n"
        '  <SkinnedMeshMaterialWrapper _subMeshName="Body" Type="SkinnedMeshMaterialWrapper">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2"></Material>\n'
        "  </SkinnedMeshMaterialWrapper>\n"
        "</PacXml>\n"
    )
    target_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<PacXml>\n"
        '  <SkinnedMeshMaterialWrapper _subMeshName="SlotA" Type="SkinnedMeshMaterialWrapper">\n'
        '    <Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard"></Material>\n'
        "  </SkinnedMeshMaterialWrapper>\n"
        "</PacXml>\n"
    )
    # Exact wrapper lookup must match Body (not Body_Inside), and allow_append=False rejects missing target wrapper.
    transplanted = transplant_pac_xml_materials(target_xml, {"SlotA": (donor_xml, "Body")}, allow_append=False)
    assert "SkinnedMeshStandard_Ver2" in transplanted
    with pytest.raises(ValueError, match="DoesNotExist"):
        transplant_pac_xml_materials(target_xml, {"DoesNotExist": (donor_xml, "Body")}, allow_append=False)

    # Export edited GLB with extra triangle so sidecar recovery raises ValueError -> inspect falls back to import_gltf.
    sub0 = SubMesh(
        name="SlotA", material="WrongMaterialName", texture="",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)],
        normals=[(0, 0, 1)] * 4, uvs=[(0, 0), (1, 0), (0, 1), (1, 1)],
        faces=[(0, 1, 2), (1, 3, 2)],
    )
    sub0._cdmw_game_material_provenance = {
        "version": 1,
        "source_mesh_path": "character/model/1_pc/phm_00/arm/donor.pac",
        "sidecar_path": donor_xml_path,
        "wrapper_name": "Body",
        "shader": "SkinnedMeshStandard_Ver2",
    }
    sub1 = SubMesh(
        name="SlotB", material="WrongB", texture="",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)],
    )
    orig0 = SubMesh(
        name="SlotA", material="WrongMaterialName", texture="",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)],
    )
    orig1_same_wrapper = SubMesh(
        name="slota", material="WrongB", texture="",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)],
    )

    glb_mesh = ParsedMesh(path="edit.glb", format="glb", submeshes=[sub0, sub1])
    export_glb(glb_mesh, tmp_path, name="edit")
    glb_path = tmp_path / "edit.glb"
    sidecar_path = tmp_path / "edit.glb.meta.json"
    # Break vertex_ids in sidecar to force import_glb_with_sidecar ValueError.
    sidecar_payload = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar_payload["interchange_report"] = {"vertex_count": 999}
    sidecar_path.write_text(json.dumps(sidecar_payload), encoding="utf-8")

    exp = BlenderDirectExporter()
    orig_parse = _mp.parse_mesh
    try:
        # Different target wrappers: uses orig_sub.name ("SlotA") before orig_sub.material.
        _mp.parse_mesh = lambda _d, _p: ParsedMesh(
            path="character/model/1_pc/phm_00/arm/target.pac",
            format="pac",
            submeshes=[orig0, sub1],
        )
        transplants, ambiguous = exp.inspect_dmm_material_transplants(
            glb_path=glb_path, sidecar_path=sidecar_path, original_bytes=b"dummy",
            source_path="character/model/1_pc/phm_00/arm/target.pac",
        )
        assert ambiguous is False
        assert transplants == {"SlotA": (donor_xml_path, "Body")}

        # Mixed donor + untouched on case-insensitively identical target wrapper -> ambiguous=True.
        _mp.parse_mesh = lambda _d, _p: ParsedMesh(
            path="character/model/1_pc/phm_00/arm/target.pac",
            format="pac",
            submeshes=[orig0, orig1_same_wrapper],
        )
        _t2, amb2 = exp.inspect_dmm_material_transplants(
            glb_path=glb_path, sidecar_path=sidecar_path, original_bytes=b"dummy",
            source_path="character/model/1_pc/phm_00/arm/target.pac",
        )
        assert amb2 is True
    finally:
        _mp.parse_mesh = orig_parse


def test_fast_apply_pauses_baked_preview_and_hub_emits_version_mismatch_and_piece_source(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from cdmw.domain.mesh.blender_bridge import fast_apply_decision
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_interchange_materials import interchange_material
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.package import prepare_asset_glb
    from cdmw.services.mesh_export_materials import _attach_game_material_provenance

    allow, reasons = fast_apply_decision(enabled=True, route="edit", pauses=("BAKED_PREVIEW_TEXTURE",))
    assert allow is False
    assert "BAKED_PREVIEW_TEXTURE" in reasons

    # Single-layer Preview Core batch with no actual bake must NOT set baked_preview=True.
    sub = SubMesh(
        name="PlainPart", material="PlainMat", texture="",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
        normals=[(0, 0, 1)] * 3, uvs=[(0, 0), (1, 0), (0, 1)], faces=[(0, 1, 2)],
    )
    sub.preview_native_material_overrides = {
        "preview_core_material_source": {
            "package": str(tmp_path),
            "batch": {"shader_family": "SkinnedMeshStandard", "material_layers": [{"layer_role": "base"}]},
            "conservation": {},
        }
    }
    _attach_game_material_provenance("character/model/a/b.pac", SimpleNamespace(submeshes=[sub]))
    mat = interchange_material(sub)
    assert mat["extras"]["cdmw_game_material"]["baked_preview"] is False

    # piece_source_path survives prepare_asset_glb.
    mesh = ParsedMesh(path="set.pac", format="pac", submeshes=[sub])
    export_glb(mesh, tmp_path, name="set")
    prep = prepare_asset_glb(
        (tmp_path / "set.glb").read_bytes(),
        asset_id="set_1",
        stem="set",
        part_facts=[{"part_index": 0, "piece": "piece0", "piece_stem": "piece0", "piece_source_path": "character/model/piece0.pac"}],
    )
    assert prep.parts[0]["piece_source_path"] == "character/model/piece0.pac"

    # Hub detects outdated v3.0.0 add-on on hello and emits addon_version_mismatch event.
    hub = BlenderBridgeHub(tmp_path / "ws")
    try:
        from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox as _mb

        # Simulate peer writing hello message into to_cdmw queue.
        peer = _mb.Mailbox(hub.link.root, hub.link.link_id, outbox="to_cdmw", inbox="to_blender")
        peer.send("hello", {"blender": "5.1.1", "addon_version": "3.0.0"})
        events = hub.poll()
        assert any(ev.get("kind") == "addon_version_mismatch" for ev in events)
        assert "3.0.0" in hub.version_note
    finally:
        hub.close()


