"""Track 4 T2 tests: headless Blender 5.1 validation for register/unregister, rig_tools, and i18n."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests.blender_bridge_helpers import ADDON_PARENT, blender_executable


def test_blender_51_addon_register_rig_tools_and_i18n(tmp_path: Path) -> None:
    exe = blender_executable()
    report = tmp_path / "report.json"
    script = tmp_path / "run_probe.py"
    script.write_text(
        f"""
import json
import sys
from pathlib import Path
import bpy

sys.path.insert(0, {str(ADDON_PARENT)!r})
import cdmw_blender_bridge
from cdmw_blender_bridge import i18n, rig_tools
from cdmw_blender_bridge.core import checks

# 1) Register and cleanly unregister add-on
cdmw_blender_bridge.register()
cdmw_blender_bridge.unregister()
cdmw_blender_bridge.register()

# 2) Build armature (2 bones) + donor cube + target cube and run auto_bind_to_rig / clean_and_limit_weights
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.object.armature_add(enter_editmode=True, location=(0, 0, 0))
arm = bpy.context.active_object
arm.name = "CDMW_Armature"
arm["cdmw_armature"] = True
edit_bones = arm.data.edit_bones
edit_bones[0].name = "Bone_L"
b2 = edit_bones.new("Bone_R")
b2.head = (0, 0, 1)
b2.tail = (0, 0, 2)
bpy.ops.object.mode_set(mode="OBJECT")

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
donor = bpy.context.active_object
donor.name = "DonorMesh"
vg_l = donor.vertex_groups.new(name="Bone_L")
vg_l.add(list(range(len(donor.data.vertices))), 1.0, "REPLACE")

bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
target = bpy.context.active_object
target.name = "TargetMesh"
# Pre-seed an unused vertex group and test limit/cleanup
target.vertex_groups.new(name="Bone_L")

res = rig_tools.auto_bind_to_rig([target], arm, donor=donor, max_influences=4)
assert target.parent is arm
assert any(m.type == "ARMATURE" and m.object is arm for m in target.modifiers)
for v in target.data.vertices:
    total = sum(g.weight for g in v.groups)
    assert abs(total - 1.0) < 1e-4
    assert len(v.groups) <= 4

cleaned = rig_tools.clean_and_limit_weights([target], max_influences=4, armature=arm)

# Mixed binding rows follow original IDs even after the imported mesh is reordered.
target["cdmw_asset_id"] = "asset"
target["cdmw_part_index"] = 0
keys = target.data.attributes.new("_CDMW_VERTEX_ID", "FLOAT", "POINT")
for i, row in enumerate(keys.data):
    row.value = 7 - i
target.vertex_groups.clear()
for i in range(6):
    target.vertex_groups.new(name="Joint" + str(i)).add(list(range(8)), 1/6, "REPLACE")
pkg = {{"parts": [{{"asset_id": "asset", "part_index": 0, "max_influences": 4, "vertex_count": 8,
                   "vertex_influence_limits": "44446666"}}]}}
assert rig_tools.influence_caps([target], pkg) == [4, 6]
rig_tools.clean_and_limit_weights([target], package=pkg)
assert [len(v.groups) for v in target.data.vertices] == [6] * 4 + [4] * 4

# 3) Translated plain_explanation & rig_tools ValueError under German catalog inside Blender
i18n._language = lambda: "de_DE"
i18n._catalog = None
de_explain = checks.plain_explanation({{"code": "ID_MISSING", "part": "Torso", "message": "raw"}}, translate=i18n.tr)
de_err = ""
try:
    rig_tools.transfer_weights([target], None)
except ValueError as exc:
    de_err = str(exc)

cdmw_blender_bridge.unregister()
Path({str(report)!r}).write_text(json.dumps({{
    "ok": True,
    "auto_bind": res,
    "cleaned": cleaned,
    "de_explain": de_explain,
    "de_err": de_err,
}}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    run = subprocess.run(
        [exe, "--background", "--factory-startup", "--python-exit-code", "31", "--python", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    facts = json.loads(report.read_text(encoding="utf-8"))
    assert facts["ok"] is True
    assert facts["de_explain"].startswith("Torso: ")
    assert "Ersetzung" in facts["de_explain"]
    assert "Spender-Mesh" in facts["de_err"]


def test_blender_direct_exporter_validates_payload_contract(tmp_path: Path) -> None:
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter, sanitize_mod_title

    exporter = BlenderDirectExporter()
    assert sanitize_mod_title("  Test / Mod! ") == "Test _ Mod"
    assert callable(exporter.export_mesh_bytes)
