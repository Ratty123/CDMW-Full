"""T2 real Blender 5.1 kitbashing round-trip: CDMW GLB provenance -> Blender 5.1 Ctrl+J/export -> Existing Game Materials."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
from cdmw.core.pac_xml_material_transplant import list_pac_xml_materials
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.services.blender_bridge.package import prepare_asset_glb, write_package
from cdmw.services.mesh_existing_materials import prepare_existing_and_mixed_materials
from cdmw.services.mesh_replacement_import import compose_import, prepare_import
from tests.blender_bridge_helpers import ADDON_PARENT, blender_executable
from tests.test_mesh_existing_materials import _pac_xml_doc
from tests.test_mesh_rust_authoring_exact_output import _open_exact_session


def test_blender51_kitbash_join_and_export_preserves_provenance_and_skips_baked_preview(tmp_path):
    blender_exe = blender_executable()

    # Build a target armor GLB and a donor armor GLB with baked layered preview textures & provenance.
    target_mesh_path = "character/model/1_pc/phm_00/arm/target_vest.pac"
    donor_mesh_path = "character/model/1_pc/phm_00/arm/donor_pauldron.pac"
    target_xml_path = "character/modelproperty/1_pc/phm_00/arm/target_vest.pac_xml"
    donor_xml_path = "character/modelproperty/1_pc/phm_00/arm/donor_pauldron.pac_xml"

    baked_target_png = tmp_path / "target_baked.png"
    baked_donor_png = tmp_path / "donor_baked.png"
    Image.new("RGBA", (8, 8), (110, 80, 50, 255)).save(baked_target_png)
    Image.new("RGBA", (8, 8), (60, 120, 140, 255)).save(baked_donor_png)

    target_sub = SubMesh(
        name="TargetVestMesh",
        material="TargetVestMat",
        texture="",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    target_sub.texture_slots = [("base", str(baked_target_png))]
    target_sub._cdmw_game_material_provenance = {
        "version": 1,
        "source_mesh_path": target_mesh_path,
        "sidecar_path": target_xml_path,
        "wrapper_name": "TargetVestWrapper",
        "shader": "SkinnedMeshStandard_Ver2",
        "baked_preview": True,
    }
    target_mesh = ParsedMesh(path=target_mesh_path, format="pac", submeshes=[target_sub], lod_levels=[[target_sub]])

    donor_sub = SubMesh(
        name="DonorPauldronMesh",
        material="DonorPauldronMat",
        texture="",
        vertices=[(2.0, 0.0, 0.0), (3.0, 0.0, 0.0), (2.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    donor_sub.texture_slots = [("base", str(baked_donor_png))]
    donor_sub._cdmw_game_material_provenance = {
        "version": 1,
        "source_mesh_path": donor_mesh_path,
        "sidecar_path": donor_xml_path,
        "wrapper_name": "DonorPauldronWrapper",
        "shader": "SkinnedMeshStandard_Ver2",
        "baked_preview": True,
    }
    donor_mesh = ParsedMesh(path=donor_mesh_path, format="pac", submeshes=[donor_sub], lod_levels=[[donor_sub]])

    export_dir = tmp_path / "cdmw_glbs"
    export_dir.mkdir()
    export_glb(target_mesh, str(export_dir), "target")
    export_glb(donor_mesh, str(export_dir), "donor")

    prep_target = prepare_asset_glb((export_dir / "target.glb").read_bytes(), asset_id="target_arm", stem="target_vest")
    prep_donor = prepare_asset_glb((export_dir / "donor.glb").read_bytes(), asset_id="donor_arm", stem="donor_pauldron")

    link_root = tmp_path / "link"
    priv_root = tmp_path / "priv"
    write_package(
        link_root,
        priv_root,
        1,
        [prep_target],
        sidecars={"target_arm": export_dir / "target.glb.meta.json"},
        extras={"kind": "pulled_mesh", "source_path": target_mesh_path},
    )
    write_package(
        link_root,
        priv_root,
        2,
        [prep_donor],
        sidecars={"donor_arm": export_dir / "donor.glb.meta.json"},
        extras={"kind": "pulled_mesh", "source_path": donor_mesh_path},
    )

    pkg1 = link_root / "packages" / "0001" / "package.json"
    pkg2 = link_root / "packages" / "0002" / "package.json"
    out_glb = tmp_path / "blender_kitbash_out.glb"
    report_json = tmp_path / "blender_report.json"

    driver = tmp_path / "kitbash_driver.py"
    driver.write_text(
        f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {json.dumps(str(ADDON_PARENT))})
import bpy
from types import SimpleNamespace
from cdmw_blender_bridge import blender_io, textures

bpy.ops.wm.read_factory_settings(use_empty=True)
pkg1 = json.loads(Path({json.dumps(str(pkg1))}).read_text(encoding="utf-8"))
pkg2 = json.loads(Path({json.dumps(str(pkg2))}).read_text(encoding="utf-8"))

# Resolve GLB paths inside package folders
glb1 = Path({json.dumps(str(pkg1))}).parent / "target_arm.glb"
glb2 = Path({json.dumps(str(pkg2))}).parent / "donor_arm.glb"

target_objs = [o for o in blender_io.load_asset(glb1, pkg1, pkg1["assets"][0], link_id="kb_lnk", generation=1) if o.type == "MESH"]
donor_objs = [o for o in blender_io.load_asset(glb2, pkg2, pkg2["assets"][0], link_id="kb_lnk", generation=2) if o.type == "MESH"]

assert len(target_objs) == 1 and len(donor_objs) == 1
t_obj = target_objs[0]
d_obj = donor_objs[0]

# Verify load_asset stored cdmw_game_material_json and marked baked preview on image
t_mat = t_obj.data.materials[0]
d_mat = d_obj.data.materials[0]
assert blender_io.material_provenance_of(t_mat)["wrapper_name"] == "TargetVestWrapper"
assert blender_io.material_provenance_of(d_mat)["wrapper_name"] == "DonorPauldronWrapper"
t_roles = textures.role_images(t_obj)
assert "albedo" in t_roles and t_roles["albedo"].get("cdmw_baked_preview")

# Verify associated_extra_objects skips uncombined donor, then picks it up when moved into target's collection
assert blender_io.associated_extra_objects([t_obj], "kb_lnk") == []
t_col = t_obj.users_collection[0]
for col in list(d_obj.users_collection):
    col.objects.unlink(d_obj)
t_col.objects.link(d_obj)
extras = blender_io.associated_extra_objects([t_obj], "kb_lnk")
assert [o.name for o in extras] == [d_obj.name]

# Verify Ctrl+J (bpy.ops.object.join) preserves BOTH materials and their provenance IDProperties, AND re-test export_parts
for o in bpy.context.view_layer.objects:
    o.select_set(False)
t_obj.select_set(True)
d_obj.select_set(True)
bpy.context.view_layer.objects.active = t_obj
res = bpy.ops.object.join()
assert "FINISHED" in res
assert len(t_obj.data.materials) == 2

# Check unmodified baked preview is NOT exported by textures.export_role_textures
tex_warnings = []
tex_refs = textures.export_role_textures(SimpleNamespace(root=Path({json.dumps(str(link_root))})), Path({json.dumps(str(tmp_path / "tex_out"))}), [t_obj], warnings_out=tex_warnings)
assert tex_refs == []

# Export via bridge export_parts
verif = blender_io.export_parts([t_obj], Path({json.dumps(str(out_glb))}))
Path({json.dumps(str(report_json))}).write_text(json.dumps({{"ok": True, "mat_count": len(t_obj.data.materials), "verif": verif}}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    run = subprocess.run(
        [blender_exe, "--background", "--factory-startup", "--python-exit-code", "31", "--python", str(driver)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert run.returncode == 0 and report_json.is_file(), (run.stdout + run.stderr)[-3000:]
    report = json.loads(report_json.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["mat_count"] == 2

    # Inspect exported GLB directly: both materials retain cdmw_game_material extras!
    exported_doc, _bin = glb_verify.parse_glb(out_glb.read_bytes())
    provs = {
        m.get("extras", {}).get("cdmw_game_material", {}).get("wrapper_name")
        for m in exported_doc.get("materials") or ()
    }
    assert {"TargetVestWrapper", "DonorPauldronWrapper"} <= provs

    # Now import the joined Blender 5.1 GLB back into CDMW replacement workflow and transplant XML!
    source, _svc, session = _open_exact_session(tmp_path / "authoring_sess")
    try:
        sess_state = session.shadow_service._session(session.shadow_session_id)
        sess_mesh = sess_state.working_mesh
        t_part_name = str(sess_mesh.submeshes[0].name or sess_mesh.submeshes[0].material or "part_0")
        t_path = str(sess_mesh.path)
        t_xml_path = (
            t_path.replace("\\", "/").replace("/model/", "/modelproperty/", 1).rsplit(".", 1)[0] + ".pac_xml"
            if "/model/" in t_path.lower()
            else t_path.rsplit(".", 1)[0] + ".pac_xml"
        )
        t_xml = _pac_xml_doc([(t_part_name, "SkinnedMeshStandard", "character/texture/orig_v.dds", False)])
        d_xml = _pac_xml_doc([("DonorPauldronWrapper", "SkinnedMeshStandard_Ver2", "character/texture/donor_p_d.dds", True)])

        from cdmw.models import ArchiveEntry
        from cdmw.domain.mesh.replacement import ReplacementFile as _RF

        entry = ArchiveEntry(t_path, tmp_path / "0/0.pamt", tmp_path / "0/0.paz", 0, 0, 0, 0, 0)
        snap = session.shadow_service.capture_export_snapshot(session.shadow_session_id)
        pending = prepare_import(
            snap,
            out_glb,
            entry=entry,
            dependencies=(_RF(t_xml_path, t_xml.encode("utf-8")),),
        )
        assert pending.has_foreign_provenance is True
        assert pending.has_baked_preview is True
        assert pending.default_material_mode == "existing"

        # Simulate mapping the DonorPauldron submesh onto target part 0 (since joined mesh split by material into 2 submeshes)
        donor_idx = next(
            i for i, sub in enumerate(pending.source.mesh.submeshes)
            if pending.detected_existing_materials.get(i)
            and pending.detected_existing_materials[i].wrapper_name == "DonorPauldronWrapper"
        )
        target_id = pending.target_part_ids[0]
        donor_ref = pending.detected_existing_materials[donor_idx]
        comp_files = prepare_existing_and_mixed_materials(
            pending,
            [target_id] * len(pending.source.mesh.submeshes),
            tmp_path / "prep",
            part_choices={target_id: "existing"},
            existing_materials={target_id: donor_ref},
            xml_cache={donor_xml_path: d_xml},
        )
        cand, rep_state = compose_import(
            pending,
            [target_id] * len(pending.source.mesh.submeshes),
            material_choice="existing",
            companion_files=comp_files,
            existing_materials={target_id: donor_ref},
        )
        assert rep_state.parts[0].material_choice == "existing"
        out_sidecar = next(f for f in rep_state.companion_files if f.path.lower() == t_xml_path.lower())
        transplanted = list_pac_xml_materials(out_sidecar.data.decode("utf-8"))
        assert transplanted[0].shader == "SkinnedMeshStandard_Ver2"
        assert transplanted[0].has_dye_wiring is True
        assert "character/texture/donor_p_d.dds" in transplanted[0].texture_paths
    finally:
        session.close()


def test_real_blender51_kitbash_fixes_delete_duplicate_crosslink_bones_and_transforms(tmp_path):
    """Real Blender 5.1 coverage for PART_MISSING -> replacement, Shift+D detach_duplicate_tags,
    cross-link donor collection, UNKNOWN_BONE remapping, and unapplied untagged transforms."""
    blender_exe = blender_executable()

    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    root_a = tmp_path / "link_edit"
    root_b = tmp_path / "link_hub"
    pkg_a = root_a / "package"
    pkg_b = root_b / "package"

    def _tri(name, mat, z=0.0):
        return SubMesh(
            name=name,
            material=mat,
            texture="",
            vertices=[(0.0, 0.0, z), (0.3, 0.0, z), (0.0, 0.3, z)],
            normals=[(0.0, 0.0, 1.0)] * 3,
            uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
            faces=[(0, 1, 2)],
        )

    vest_sub = _tri("Vest", "VestMat", 0.0)
    vest_sub._cdmw_game_material_provenance = {"schema": 1, "source_mesh_path": "target.pac", "sidecar_path": "target.pac_xml", "wrapper_name": "VestW", "shader": "SkinnedMeshStandard"}
    belt_sub = _tri("Belt", "BeltMat", 0.1)
    belt_sub._cdmw_game_material_provenance = {"schema": 1, "source_mesh_path": "target.pac", "sidecar_path": "target.pac_xml", "wrapper_name": "BeltW", "shader": "SkinnedMeshStandard"}
    pauldron_sub = _tri("Pauldron", "PauldronMat", 0.2)
    pauldron_sub._cdmw_game_material_provenance = {"schema": 1, "source_mesh_path": "donor.pac", "sidecar_path": "donor.pac_xml", "wrapper_name": "PauldronW", "shader": "SkinnedMeshStandard_Ver2"}
    mesh_a = ParsedMesh(path="target.pac", format="pac", submeshes=[vest_sub, belt_sub])
    mesh_b = ParsedMesh(path="donor.pac", format="pac", submeshes=[pauldron_sub])
    pkg_a.mkdir(parents=True, exist_ok=True)
    pkg_b.mkdir(parents=True, exist_ok=True)
    export_glb(mesh_a, pkg_a, name="target")
    export_glb(mesh_b, pkg_b, name="donor")
    glb_a = pkg_a / "target.glb"
    glb_b = pkg_b / "donor.glb"
    (pkg_a / "package.json").write_text(
        json.dumps(
            {
                "link_id": "lnk_edit",
                "source_path": "target.pac",
                "parts": [
                    {"asset_id": "tgt", "part_index": 0, "name": "Vest", "object_name": "Vest", "glb": "target.glb", "vertex_count": 3, "face_count": 1, "palette": ["Bip01 Spine"]},
                    {"asset_id": "tgt", "part_index": 1, "name": "Belt", "object_name": "Belt", "glb": "target.glb", "vertex_count": 3, "face_count": 1, "palette": ["Bip01 Spine"]},
                ],
                "skeleton": {"bones": ["Bip01 Spine"]},
            }
        ),
        encoding="utf-8",
    )
    (pkg_b / "package.json").write_text(
        json.dumps(
            {
                "link_id": "lnk_hub",
                "source_path": "donor.pac",
                "parts": [
                    {"asset_id": "dnr", "part_index": 0, "name": "Pauldron", "object_name": "Pauldron", "glb": "donor.glb", "vertex_count": 3, "face_count": 1, "palette": ["Bip01 Spine"]},
                ],
                "skeleton": {"bones": ["Bip01 Spine"]},
            }
        ),
        encoding="utf-8",
    )

    report_json = tmp_path / "b51_fixes_report.json"
    driver = tmp_path / "b51_fixes_driver.py"
    addon_parent = str(Path(__file__).resolve().parents[1] / "cdmw" / "blender_addon")
    driver.write_text(
        f"""import json, sys
from pathlib import Path
from types import SimpleNamespace
import bpy

sys.path.insert(0, {json.dumps(addon_parent)})
from cdmw_blender_bridge import autofix, blender_io
from cdmw_blender_bridge.core import checks
from cdmw_blender_bridge.session import BridgeSession

bpy.ops.wm.read_factory_settings(use_empty=True)
target_col = bpy.data.collections.new("TargetArmor")
bpy.context.scene.collection.children.link(target_col)
bpy.ops.import_scene.gltf(filepath={json.dumps(str(glb_a))})
objs_a = [o for o in bpy.data.objects if o.type == "MESH"]
vest = next(o for o in objs_a if o.name.startswith("Vest"))
belt = next(o for o in objs_a if o.name.startswith("Belt"))
for o, idx, pname in ((vest, 0, "Vest"), (belt, 1, "Belt")):
    target_col.objects.link(o)
    bpy.context.scene.collection.objects.unlink(o)
    o["cdmw_link_id"] = "lnk_edit"
    o["cdmw_asset_id"] = "tgt"
    o["cdmw_part_index"] = idx
    o["cdmw_part_name"] = pname
    o["cdmw_vertex_ids"] = [0, 1, 2]
    o.vertex_groups.new(name="Bip01 Spine")

# Delete Belt -> PART_MISSING; Duplicate Vest -> PART_DUPLICATED
bpy.data.objects.remove(belt, do_unlink=True)
dup_vest = vest.copy()
dup_vest.data = vest.data.copy()
dup_vest.name = "Vest.001"
target_col.objects.link(dup_vest)

# Import cross-link donor from link_hub into same collection + add unknown bone + unapplied scale (no cdmw_matrix)
bpy.ops.import_scene.gltf(filepath={json.dumps(str(glb_b))})
pauldron = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("Pauldron"))
target_col.objects.link(pauldron)
bpy.context.scene.collection.objects.unlink(pauldron)
pauldron["cdmw_link_id"] = "lnk_hub"
pauldron["cdmw_asset_id"] = "dnr"
pauldron["cdmw_part_index"] = 0
pauldron["cdmw_part_name"] = "Pauldron"
vg_weird = pauldron.vertex_groups.new(name="WeirdExtraBone")
vg_weird.add([0, 1, 2], 1.0, "REPLACE")
pauldron.scale = (1.5, 1.5, 1.5)
bpy.context.view_layer.update()

# Verify transform_changed detection without cdmw_matrix
snap_p = blender_io.snapshot(pauldron)
assert snap_p["transform_changed"] is True

# Verify cross-link collection + autofix detach_duplicate_tags + remap_unknown_bones + apply_transforms
orig_active = getattr(blender_io, "_active_cdmw_link_ids", None)
blender_io._active_cdmw_link_ids = lambda lid: {{"lnk_edit", "lnk_hub"}}
extras = blender_io.associated_extra_objects([vest], "lnk_edit")
assert pauldron in extras

pkg_dict = json.loads(Path({json.dumps(str(pkg_a / "package.json"))}).read_text(encoding="utf-8"))
det = autofix.detach_duplicate_tags([vest, dup_vest], pkg_dict)
assert det == {{"Vest.001": 1}}
assert "cdmw_part_index" not in dup_vest and "cdmw_link_id" not in dup_vest

remapped = autofix.remap_unknown_bones(pauldron, pkg_dict)
assert remapped == 3
spine_vg = pauldron.vertex_groups.get("Bip01 Spine")
assert spine_vg is not None and spine_vg.weight(0) > 0.99

applied = autofix.apply_transforms(pauldron, pkg_dict)
assert applied == 1
assert tuple(round(v, 5) for v in pauldron.scale) == (1.0, 1.0, 1.0)

# Verify BridgeSession.detect_export_context detects PART_MISSING -> replacement + is_kitbash
sess = BridgeSession.__new__(BridgeSession)
sess.link = SimpleNamespace(root=Path({json.dumps(str(root_a))}), read_package=lambda: pkg_dict)
sess.package = pkg_dict
sess.link_id = "lnk_edit"
sess.link_kind = "edit"
sess.active_animation = None
sess.pulled_assets = {{}}
sess.hello = lambda: None
ctx = sess.detect_export_context()
assert ctx["route"] == "replacement"
assert ctx["is_kitbash"] is True
assert any(f.get("code") == "PART_MISSING" for f in ctx.get("issues", ()))

Path({json.dumps(str(report_json))}).write_text(json.dumps({{"ok": True, "route": ctx["route"], "is_kitbash": ctx["is_kitbash"]}}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    run = subprocess.run(
        [blender_exe, "--background", "--factory-startup", "--python-exit-code", "31", "--python", str(driver)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert run.returncode == 0 and report_json.is_file(), (run.stdout + run.stderr)[-3000:]
    rep = json.loads(report_json.read_text(encoding="utf-8"))
    assert rep["ok"] is True
    assert rep["route"] == "replacement"
    assert rep["is_kitbash"] is True


def test_blender51_v31_audit_regressions(tmp_path: Path) -> None:
    """Verify v3.1.0 audit fixes in real Blender 5.1: provenance isolation, donor preservation, ORM paint warning, and worn-set rules."""

    blender_exe = blender_executable()
    report_json = tmp_path / "audit_report.json"
    driver = tmp_path / "audit_driver.py"
    driver.write_text(
        f"""
import hashlib, json, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, {json.dumps(str(ADDON_PARENT))})
import bpy
from mathutils import Vector
from cdmw_blender_bridge import autofix, blender_io, session as bridge_session, textures

bpy.ops.wm.read_factory_settings(use_empty=True)

def _mk_mesh(name, mat):
    mesh = bpy.data.meshes.new(name + "_m")
    mesh.from_pydata([(0,0,0), (1,0,0), (0,1,0)], [], [(0,1,2)])
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj

# 1) _inject_exported_material_provenance must NOT match untagged ArmorMat.001 to ArmorMat.
mat_tagged = bpy.data.materials.new("ArmorMat")
mat_tagged["cdmw_game_material_json"] = json.dumps({{"version": 1, "source_mesh_path": "character/model/a.pac", "wrapper_name": "WrapA", "baked_preview": True, "baked_preview_roles": ["albedo", "roughness_metallic"]}})
mat_custom = bpy.data.materials.new("ArmorMat.001")
obj_t = _mk_mesh("ObjTagged", mat_tagged)
obj_c = _mk_mesh("ObjCustom", mat_custom)
# Wire ORM baked image onto mat_tagged and custom albedo image onto mat_custom.
mat_tagged.use_nodes = True
tree = mat_tagged.node_tree
bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
img_alb = bpy.data.images.new("alb.png", width=4, height=4, alpha=True)
img_orm = bpy.data.images.new("orm.png", width=4, height=4, alpha=True)
t_alb = tree.nodes.new("ShaderNodeTexImage"); t_alb.image = img_alb
t_orm = tree.nodes.new("ShaderNodeTexImage"); t_orm.image = img_orm
tree.links.new(t_alb.outputs["Color"], bsdf.inputs["Base Color"])
tree.links.new(t_orm.outputs["Color"], bsdf.inputs["Roughness"])

# Export both and check ArmorMat.001 has NO cdmw_game_material extras.
glb_out = tmp_path_glb = Path({json.dumps(str(tmp_path / "prov_iso.glb"))})
blender_io.export_objects([obj_t, obj_c], glb_out)
from cdmw_blender_bridge.core import glb_verify
doc, _bin = glb_verify.parse_glb(glb_out.read_bytes())
mats_doc = {{m["name"]: m for m in doc.get("materials", [])}}
assert "cdmw_game_material" in (mats_doc["ArmorMat"].get("extras") or {{}})
assert "cdmw_game_material" not in (mats_doc["ArmorMat.001"].get("extras") or {{}})

# 2) textures.mark_sources & modified_baked_preview_warnings detect painted baked ORM texture.
textures.mark_sources([obj_t])
assert img_orm.get("cdmw_baked_preview") is True
px = list(img_orm.pixels)
px[0] = 0.2 if abs(px[0] - 0.2) > 0.05 else 0.9
img_orm.pixels[:] = px
b_warns, b_keys = textures.modified_baked_preview_warnings([obj_t])
assert len(b_warns) == 1 and b_keys[0][2] == "roughness_metallic"

# 3) detach_duplicate_tags preserves healthy cross-link donor tags while stripping duplicates.
obj_t["cdmw_link_id"] = "edit_lnk"; obj_t["cdmw_asset_id"] = "target"; obj_t["cdmw_part_index"] = 0; obj_t["cdmw_node_name"] = "ObjTagged"
obj_dup = _mk_mesh("ObjTagged.001", mat_custom)
obj_dup["cdmw_link_id"] = "edit_lnk"; obj_dup["cdmw_asset_id"] = "target"; obj_dup["cdmw_part_index"] = 0; obj_dup["cdmw_node_name"] = "ObjTagged"
obj_donor = _mk_mesh("DonorCross", mat_tagged)
obj_donor["cdmw_link_id"] = "hub_lnk"; obj_donor["cdmw_asset_id"] = "donor_x"; obj_donor["cdmw_part_index"] = 0; obj_donor["cdmw_node_name"] = "DonorCross"
det = autofix.detach_duplicate_tags(
    [obj_t, obj_dup, obj_donor],
    {{"_target_link_id": "edit_lnk", "parts": [{{"asset_id": "target", "part_index": 0}}]}},
)
assert "ObjTagged.001" in det
assert "cdmw_asset_id" in obj_donor and obj_donor["cdmw_asset_id"] == "donor_x"

# 4) BridgeSession._kitbash_info ignores worn-set sibling pieces & local .pac filename match,
#    and dirty_assets() catches whole-piece deletion.
p0 = _mk_mesh("Worn0", mat_custom); p0["cdmw_asset_id"] = "piece0"; p0["cdmw_source_path"] = "character/model/piece0.pac"
p1 = _mk_mesh("Worn1", mat_custom)
mat_w1 = bpy.data.materials.new("Worn1Mat")
mat_w1["cdmw_game_material_json"] = json.dumps({{"version": 1, "source_mesh_path": "character/model/piece1.pac", "wrapper_name": "W1"}})
p1.data.materials[0] = mat_w1
p1["cdmw_asset_id"] = "piece1"; p1["cdmw_source_path"] = "character/model/piece1.pac"
sess = bridge_session.BridgeSession.__new__(bridge_session.BridgeSession)
sess.link_id = "worn_lnk"; sess.link_kind = "edit"; sess.pulled_assets = {{}}
sess._associated_extras = lambda _parts: []
extras, donors = sess._kitbash_info([p0, p1], "character/model/piece0.pac")
assert donors == [], f"Unexpected false worn-set donors: {{donors}}"

# Whole-piece deletion check in dirty_assets:
sess.baseline = {{"piece0": "aaa", "piece1": "bbb"}}
sess._fingerprints = lambda: {{"piece0": "aaa"}}
assert sess.dirty_assets() == ["piece1"]

Path({json.dumps(str(report_json))}).write_text(json.dumps({{"ok": True}}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    run = subprocess.run(
        [blender_exe, "--background", "--factory-startup", "--python-exit-code", "31", "--python", str(driver)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
    )
    assert run.returncode == 0 and report_json.is_file(), (run.stdout + run.stderr)[-3000:]

