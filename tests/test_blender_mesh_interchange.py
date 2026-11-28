"""Real Blender interchange checks; set CDMW_TEST_BLENDER_EXE to run."""

from __future__ import annotations

import copy
import json
import os
import struct
import subprocess
from pathlib import Path

import pytest

from cdmw.modding.mesh_exporter import export_fbx, export_obj
from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
from cdmw.modding.scene_gltf_import import import_gltf
from cdmw.modding.scene_importer import import_fbx
from tests.test_mesh_interchange_authoring import authored_mesh, glb_document


_SCRIPT = r'''
import bpy, json, sys
from pathlib import Path
source, target, report = map(Path, sys.argv[sys.argv.index("--") + 1:])
bpy.ops.wm.read_factory_settings(use_empty=True)
if source.suffix == ".fbx":
    bpy.ops.import_scene.fbx(filepath=str(source))
elif source.suffix == ".obj":
    bpy.ops.wm.obj_import(filepath=str(source))
else:
    bpy.ops.import_scene.gltf(filepath=str(source))
helper_shapes = {bone.custom_shape for obj in bpy.data.objects if obj.type == "ARMATURE"
                 for bone in obj.pose.bones if bone.custom_shape}
facts = []
for obj in bpy.data.objects:
    if obj.type != "MESH" or obj in helper_shapes:
        continue
    part = {"name": obj.name, "vertices": [list(v.co) for v in obj.data.vertices],
            "uv_names": [layer.name for layer in obj.data.uv_layers],
            "colors": [a.name for a in obj.data.color_attributes],
            "groups": [group.name for group in obj.vertex_groups],
            "morphs": [key.name for key in obj.data.shape_keys.key_blocks] if obj.data.shape_keys else [],
            "morph_weights": {key.name: key.value for key in obj.data.shape_keys.key_blocks} if obj.data.shape_keys else {},
            "materials": []}
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None:
            continue
        shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        part["materials"].append({"name": mat.name, "metallic": shader.inputs["Metallic"].default_value,
                                  "roughness": shader.inputs["Roughness"].default_value,
                                  "images": [n.image.name for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.image],
                                  "linked": [i.name for i in shader.inputs if i.is_linked]})
    facts.append(part)
report.write_text(json.dumps(facts, indent=2))
bpy.ops.object.select_all(action="DESELECT")
for obj in bpy.data.objects:
    if obj not in helper_shapes and obj.type in {"MESH", "ARMATURE", "EMPTY"}:
        obj.select_set(True)
if target.suffix == ".obj":
    bpy.ops.wm.obj_export(filepath=str(target), apply_modifiers=False, export_triangulated_mesh=True,
                          export_selected_objects=True)
elif target.suffix == ".fbx":
    bpy.ops.export_scene.fbx(filepath=str(target), add_leaf_bones=False, bake_anim=False,
                             use_mesh_modifiers=False, use_selection=True)
else:
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj in helper_shapes:
            continue
        uv = obj.data.uv_layers.get("CDMW_VERTEX_ID")
        if uv is None:
            continue
        attribute = obj.data.attributes.get("_CDMW_VERTEX_ID") or obj.data.attributes.new("_CDMW_VERTEX_ID", "FLOAT", "POINT")
        seen = {}
        for loop in obj.data.loops:
            value = uv.data[loop.index].uv.x
            if loop.vertex_index in seen and abs(seen[loop.vertex_index] - value) > 0.001:
                raise RuntimeError("Vertex identity disagrees between corners")
            seen[loop.vertex_index] = value
            attribute.data[loop.vertex_index].value = value
        obj.data.uv_layers.remove(uv)
    bpy.ops.export_scene.gltf(filepath=str(target), export_format="GLTF_SEPARATE" if target.suffix == ".gltf" else "GLB",
                              export_attributes=True, export_skins=True, export_all_influences=True,
                              export_vertex_color="ACTIVE", export_morph=True, export_animations=True, use_selection=True)
'''


def blender_executable():
    executable = os.environ.get("CDMW_TEST_BLENDER_EXE", "")
    if not executable:
        pytest.skip("CDMW_TEST_BLENDER_EXE is not set")
    assert Path(executable).is_file()
    return executable


def _run_blender(root, source, returned):
    script = root / "roundtrip.py"
    script.write_text(_SCRIPT)
    report = root / "blender.json"
    run = subprocess.run([blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
                          "--python", str(script), "--", str(source), str(returned), str(report)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    (root / "blender.log").write_text(run.stdout + run.stderr, encoding="utf-8")
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    return json.loads(report.read_text())


@pytest.mark.parametrize("source_format", ["pac", "pam", "pamlod"])
def test_archive_glb_survives_blender_with_its_roundtrip_companion(tmp_path, source_format):
    from cdmw.core.archive_mesh_export import export_archive_mesh
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview
    from tests.test_archive_mesh_export_fidelity import _entry
    from tests.test_archive_mesh_glb_export import rigged_archive
    from tests.test_mesh_import_paired_lod import _static_payload

    blender_executable()
    if source_format == "pac":
        entry, _skeleton, _texture, raw, options = rigged_archive(tmp_path)
    else:
        raw = _static_payload(lod=source_format == "pamlod")
        entry = _entry(tmp_path, f"object/body.{source_format}", raw)
        options = {}
    result = export_archive_mesh(entry, tmp_path / "export", "glb", **options,
                                 build_preview_context=False)
    assert not result.requires_confirmation
    source = tmp_path / "export/body.glb"
    returned = source.with_name("returned.glb")
    facts = _run_blender(tmp_path, source, returned)
    assert facts and all(part["vertices"] for part in facts)
    if source_format == "pac":
        assert {f"Bone{i}" for i in range(8)} <= set(facts[0]["groups"])
    else:
        assert all(not part["groups"] for part in facts)
    Path(f"{returned}.meta.json").write_bytes(Path(f"{source}.meta.json").read_bytes())
    preview = build_mesh_import_preview(entry, returned, import_mode="roundtrip")
    assert preview.rebuilt_data == raw
    assert entry.paz_file.read_bytes() == raw


@pytest.mark.parametrize("format_name", ["glb", "fbx", "obj"])
def test_current_editor_export_imports_in_blender_with_its_companion(tmp_path, format_name):
    from cdmw.services.mesh_interchange_export import export_editable_mesh
    from cdmw.services.mesh_service import MeshService
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection
    blender = blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    service = MeshService()
    view = service.open_edit_session(mesh, session_id="blender-export", mode="edit")
    try:
        service.configure_output_policy(view.session_id, "free_edit_rebuild", output_destination=str(tmp_path / "free-edit"))
        service.apply_command(view.session_id, MeshEditCommand("transform",
            selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}),
            params={"translate": (0.25, 0.0, 0.0)}))
        result = export_editable_mesh(service, view.session_id, tmp_path / "export", name="outfit", formats=(format_name,))
        returned = tmp_path / "export" / "returned.glb"
        facts = _run_blender(tmp_path, result["mesh_path"], returned)
        assert facts and facts[0]["vertices"]
        if format_name != "obj":
            assert {"Root", "Child"} <= set(facts[0]["groups"])
        else:
            assert facts[0]["groups"] == []
        Path(f"{returned}.meta.json").write_bytes(result["metadata_path"].read_bytes())
        restored = import_scene_mesh_with_report(returned, preserve_authoring=True, blender_path=blender).mesh
        expected_vertices = [(0.25, 0.0, 0.0), *mesh.submeshes[0].vertices[1:]]
        for actual, expected in zip(restored.submeshes[0].vertices, expected_vertices, strict=True):
            assert actual == pytest.approx(expected, abs=1e-5)
        assert restored.submeshes[0].bone_weights
    finally:
        service.close_edit_session(view.session_id)


@pytest.mark.parametrize("source_format", ["obj", "fbx", "glb"])
@pytest.mark.parametrize("return_format", ["obj", "fbx", "glb", "gltf"])
def test_blender_mixed_format_return_retains_static_and_skinned_channels(tmp_path, source_format, return_format):
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    blender = blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    trim = copy.deepcopy(mesh.submeshes[0])
    trim.name, trim.material = "Trim", "TrimMat"
    trim.bone_indices, trim.bone_weights, trim.interchange_skin = [], [], {}
    trim.morph_targets, trim.morph_weights = {}, {}
    trim.interchange_node_index = 3
    trim.interchange_transform = (1.5, 0, 0, 2, 0, 2, 0, 3, 0, 0, 0.75, 4, 0, 0, 0, 1)
    mesh.interchange_nodes.append({"name": "Trim", "translation": [2, 3, 4], "scale": [1.5, 2, 0.75]})
    mesh.submeshes.append(trim)
    mesh.total_vertices, mesh.total_faces = 6, 2
    files = {"obj": export_obj, "fbx": export_fbx, "glb": export_glb}[source_format](mesh, str(tmp_path / "out"), "source")
    source = Path(files if isinstance(files, str) else files[0])
    returned = source.with_name(f"returned.{return_format}")
    _run_blender(tmp_path, source, returned)
    Path(f"{returned}.meta.json").write_bytes(Path(f"{source}.meta.json").read_bytes())
    result = import_scene_mesh_with_report(returned, preserve_authoring=True, blender_path=blender)
    restored = result.mesh
    for binding in result.material_bindings:
        assert binding.material_name == restored.submeshes[binding.submesh_index].material
        assert Path(dict(binding.texture_slots)["base"]).is_file()
    assert len(restored.submeshes) == 2
    for part, expected in zip(restored.submeshes, mesh.submeshes, strict=True):
        ids = part.interchange_vertex_ids
        assert set(ids) == {0, 1, 2}
        assert len(part.faces) == len(expected.faces)
        assert set(part.uv_sets) == set(expected.uv_sets)
        for attr, tolerance in (("vertices", 2e-5), ("normals", 2e-5), ("vertex_colors", 0.004)):
            for index, row in enumerate(getattr(part, attr)):
                assert row == pytest.approx(getattr(expected, attr)[ids[index]], abs=tolerance)
            assert len(getattr(part, attr)) == 3
        for uv_index, rows in expected.uv_sets.items():
            for index, row in enumerate(part.uv_sets[uv_index]):
                assert row == pytest.approx(rows[ids[index]], abs=2e-5)
        assert set(part.morph_targets) == set(expected.morph_targets)
        for name, rows in expected.morph_targets.items():
            for index, row in enumerate(part.morph_targets[name]):
                assert row == pytest.approx(rows[ids[index]], abs=2e-5)
        if expected.bone_indices:
            for index, (joints, weights) in enumerate(zip(part.bone_indices, part.bone_weights, strict=True)):
                actual = {joint: weight for joint, weight in zip(joints, weights) if weight > 1e-6}
                wanted = {joint: weight for joint, weight in zip(expected.bone_indices[ids[index]], expected.bone_weights[ids[index]]) if weight > 1e-6}
                assert actual == pytest.approx(wanted, abs=0.004)
        assert expected.interchange_material["textures"].keys() <= part.interchange_material["textures"].keys()
        assert all(Path(info["path"]).is_file() for info in part.interchange_material["textures"].values())
        assert Path(part.preview_texture_path).is_file()
    assert restored.interchange_nodes == mesh.interchange_nodes
    assert json.dumps(restored.interchange_animations, sort_keys=True) == json.dumps(mesh.interchange_animations, sort_keys=True)
    vertices = [vertex for part in restored.submeshes for vertex in part.vertices]
    assert restored.bbox_min == pytest.approx(tuple(min(vertex[axis] for vertex in vertices) for axis in range(3)))
    assert restored.bbox_max == pytest.approx(tuple(max(vertex[axis] for vertex in vertices) for axis in range(3)))


@pytest.mark.parametrize("format_name", ["glb", "fbx"])
def test_blender_and_direct_import_retain_all_six_influences(tmp_path, format_name):
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    from cdmw.modding.scene_geometry_utils import _identity_matrix
    blender = blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    skin = part.interchange_skin
    for index in range(4):
        node_index = len(skin["nodes"])
        skin["nodes"].append({"name": f"Extra{index}"})
        skin["nodes"][0]["children"].append(node_index)
        skin["joints"].append(node_index)
        skin["inverse_bind_matrices"].append(list(_identity_matrix()))
    part.bone_indices, part.bone_weights = [(0, 1, 2, 3, 4, 5)] * 3, [(0.1, 0.15, 0.2, 0.25, 0.1, 0.2)] * 3
    files = {"glb": export_glb, "fbx": export_fbx}[format_name](mesh, str(tmp_path / "out"), "mesh")
    source = Path(files if isinstance(files, str) else files[0])
    returned = source.with_name("returned.glb")
    _run_blender(tmp_path, source, returned)
    Path(f"{returned}.meta.json").write_bytes(Path(f"{source}.meta.json").read_bytes())
    for path in (source, returned):
        restored = import_scene_mesh_with_report(path, preserve_authoring=True, blender_path=blender).mesh.submeshes[0]
        for joints, weights in zip(restored.bone_indices, restored.bone_weights, strict=True):
            actual = {joint: weight for joint, weight in zip(joints, weights) if weight > 1e-6}
            assert actual == pytest.approx(dict(zip(part.bone_indices[0], part.bone_weights[0])), abs=1e-5)


def test_blender_python_fbx_fallback_retains_mixed_numeric_attributes(tmp_path, monkeypatch):
    from cdmw.modding.scene_importer import import_scene_mesh_with_report
    blender = blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    part.bone_indices, part.bone_weights, part.interchange_skin = [], [], {}
    part.morph_targets, part.morph_weights = {}, {}
    mesh.interchange_animations = []
    monkeypatch.setattr("cdmw.modding.mesh_exporter._export_fbx_native", lambda *a, **k: False)
    monkeypatch.setattr("cdmw.modding.mesh_exporter._fbx_geometry_native", lambda *a, **k: None)
    monkeypatch.setattr("cdmw.modding.mesh_exporter._allow_python_export_fallback", lambda *a, **k: True)
    source = Path(export_fbx(mesh, str(tmp_path / "out"), "mesh", scale=1))
    restored = import_scene_mesh_with_report(source, preserve_authoring=True, blender_path=blender).mesh.submeshes[0]
    for attr, tolerance in (("vertices", 2e-5), ("normals", 2e-5), ("vertex_colors", 0.004)):
        for actual, expected in zip(getattr(restored, attr), getattr(part, attr), strict=True):
            assert actual == pytest.approx(expected, abs=tolerance)
    for index, rows in part.uv_sets.items():
        for actual, expected in zip(restored.uv_sets[index], rows, strict=True):
            assert actual == pytest.approx(expected, abs=2e-5)


@pytest.mark.parametrize("format_name", ["glb", "fbx", "obj"])
def test_blender_import_and_export_rich_channels(tmp_path, format_name):
    blender = blender_executable()
    mesh = authored_mesh(tmp_path / "source")
    files = {"glb": export_glb, "fbx": export_fbx, "obj": export_obj}[format_name](mesh, str(tmp_path / "out"), "mesh")
    source = Path(files if isinstance(files, str) else files[0])
    returned = source.with_name("edited.glb")
    part = _run_blender(tmp_path, source, returned)[0]
    assert len(part["vertices"]) == 3
    assert len(part["materials"][0]["images"]) >= 4
    returned_part = import_gltf(returned, preserve_authoring=True).mesh.submeshes[0]
    for actual, expected in zip(returned_part.uvs, mesh.submeshes[0].uvs, strict=True):
        assert actual == pytest.approx(expected, abs=2e-6)
    if format_name in {"glb", "fbx"}:
        assert len(part["uv_names"]) >= 2
        assert part["colors"]
        assert {"Root", "Child"} <= set(part["groups"])
        assert "Smile" in part["morphs"]
        assert part["morph_weights"]["Smile"] == pytest.approx(0.25)
    if format_name == "glb":
        Path(str(returned) + ".meta.json").write_bytes(Path(str(source) + ".meta.json").read_bytes())
        imported = import_glb_with_sidecar(returned)
        assert imported.submeshes[0].source_vertex_map == [0, 1, 2]
        assert imported.submeshes[0].morph_targets
        pbr = glb_document(returned)["materials"][0]["pbrMetallicRoughness"]
        assert pbr["metallicFactor"] == pytest.approx(0.72)
        assert pbr["roughnessFactor"] == pytest.approx(0.17)
        assert imported.interchange_animations
    if format_name == "fbx":
        imported = import_fbx(source, blender_path=blender)
        assert imported.submeshes[0].source_vertex_map == [0, 1, 2]
        assert imported.submeshes[0].bone_weights == mesh.submeshes[0].bone_weights
        assert set(imported.submeshes[0].uv_sets) == {0, 1}
        for actual, expected in zip(imported.submeshes[0].vertex_colors, mesh.submeshes[0].vertex_colors, strict=True):
            assert actual == pytest.approx(expected, abs=0.004)
    if format_name in {"obj", "fbx"}:
        from PIL import Image
        material = import_gltf(returned, preserve_authoring=True).mesh.submeshes[0].interchange_material
        pbr = material["pbrMetallicRoughness"]
        with Image.open(material["textures"]["metallicRoughnessTexture"]["path"]) as image:
            _, rough, metal = image.convert("RGB").getpixel((0, 0))
        assert metal / 255 * pbr.get("metallicFactor", 1) == pytest.approx(220 / 255 * 0.72, abs=1 / 255)
        assert rough / 255 * pbr.get("roughnessFactor", 1) == pytest.approx(100 / 255 * 0.17, abs=1 / 255)
        assert material["textures"]["normalTexture"].get("scale", 1) == pytest.approx(0.7)
    # The returned GLB also has to be readable by the application, not only Blender.
    assert import_gltf(returned, preserve_authoring=True).mesh.total_faces == 1


@pytest.mark.parametrize("source_format", ["pac", "pam", "pamlod"])
@pytest.mark.parametrize("exchange_format", ["obj", "fbx", "glb"])
def test_blender_no_edit_game_mesh_rebuild_is_byte_identical(tmp_path, source_format, exchange_format):
    blender_executable()
    from tests.test_static_skin_weight_export import _skinned_pac
    from tests.test_mesh_import_paired_lod import _static_payload
    from tests.test_archive_mesh_export_fidelity import _entry
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview
    if source_format == "pac":
        raw, original = _skinned_pac()
        raw = bytearray(raw)
        for offset in original.submeshes[0].source_vertex_offsets:
            word = struct.unpack_from("<I", raw, offset + 16)[0]
            struct.pack_into("<I", raw, offset + 16, _pack_pac_normal((0, 0, 1), word))
        raw = bytes(raw)
    else:
        raw = _static_payload(lod=source_format == "pamlod")
    source_path = tmp_path / f"source.{source_format}"
    source_path.write_bytes(raw)
    mesh = parse_mesh(raw, str(source_path))
    mesh._cdmw_original_data = raw
    files = {"glb": export_glb, "fbx": export_fbx, "obj": export_obj}[exchange_format](mesh, str(tmp_path / "out"), "mesh")
    exported = Path(files if isinstance(files, str) else files[0])
    returned = exported.with_name("edited.glb")
    _run_blender(tmp_path, exported, returned)
    Path(str(returned) + ".meta.json").write_bytes(Path(str(exported) + ".meta.json").read_bytes())
    entry = _entry(tmp_path / "archive", f"object/source.{source_format}", raw)
    result = build_mesh_import_preview(entry, returned, import_mode="roundtrip")
    assert result.rebuilt_data == raw
    assert source_path.read_bytes() == raw


@pytest.mark.parametrize("exchange_format", ["fbx", "glb"])
def test_blender_position_and_weight_edits_change_only_owned_pac_bytes(tmp_path, exchange_format, monkeypatch):
    from tests.test_static_skin_weight_export import _skinned_pac
    from tests.test_archive_mesh_export_fidelity import _entry
    from cdmw.modding.skeleton_parser import Bone, Skeleton
    from cdmw.modding.mesh_parser import parse_pac, PAC_SKIN_WEIGHT_OFFSET, PAC_SKIN_INFLUENCES, PAC_SKIN_SLOT_GROUPS
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview

    monkeypatch.setattr("cdmw.services.fbx_blender_conversion.configured_blender", blender_executable)

    raw, original = _skinned_pac()
    raw = bytearray(raw)
    for offset in original.submeshes[0].source_vertex_offsets:
        word = struct.unpack_from("<I", raw, offset + 16)[0]
        struct.pack_into("<I", raw, offset + 16, _pack_pac_normal((0, 0, 1), word))
    raw = bytes(raw)
    mesh = parse_pac(raw, "source.pac")
    mesh._cdmw_original_data = raw
    mesh.interchange_skeleton = Skeleton(bones=[Bone(index=i, name=f"Bone{i}", parent_index=i - 1,
                                                    position=(0, i, 0)) for i in range(3)])
    files = {"fbx": export_fbx, "glb": export_glb}[exchange_format](mesh, str(tmp_path / "out"), "mesh")
    exported = Path(files if isinstance(files, str) else files[0])
    returned = exported.with_name(f"edited.{exchange_format}")
    edit = '''
obj = next(o for o in bpy.data.objects if o.type == "MESH" and o.vertex_groups.get("Bone0"))
obj.data.vertices[0].co.x += 0.125
for group in obj.vertex_groups:
    group.remove([0])
obj.vertex_groups["Bone0"].add([0], 0.5, "REPLACE")
obj.vertex_groups["Bone1"].add([0], 0.5, "REPLACE")
'''
    script = _SCRIPT.replace("facts = []", edit + "\nfacts = []")
    if exchange_format == "fbx":
        script = script.replace('bpy.ops.export_scene.gltf(filepath=str(target), export_format="GLB", export_attributes=True,\n'
                                '                          export_skins=True, export_morph=True, export_animations=True)',
                                'bpy.ops.export_scene.fbx(filepath=str(target), add_leaf_bones=False, bake_anim=False)')
    path = tmp_path / "edit.py"
    path.write_text(script)
    run = subprocess.run([blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
                          "--python", str(path), "--", str(exported), str(returned), str(tmp_path / "edit.json")],
                         capture_output=True, text=True, timeout=60)
    (tmp_path / "edit.log").write_text(run.stdout + run.stderr)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    Path(str(returned) + ".meta.json").write_bytes(Path(str(exported) + ".meta.json").read_bytes())
    entry = _entry(tmp_path / "archive", "object/source.pac", raw)
    result = build_mesh_import_preview(entry, returned, import_mode="roundtrip")
    (tmp_path / "rebuilt.pac").write_bytes(result.rebuilt_data)
    part = parse_pac(result.rebuilt_data).submeshes[0]
    assert part.vertices[0][0] == pytest.approx(mesh.submeshes[0].vertices[0][0] + 0.125, abs=1e-4)
    weights = {i: w for i, w in zip(part.bone_indices[0], part.bone_weights[0]) if w}
    assert weights == pytest.approx({0: 0.5, 1: 0.5}, abs=1 / 255)
    offset = mesh.submeshes[0].source_vertex_offsets[0]
    allowed = set(range(offset, offset + 6)) | set(range(offset + PAC_SKIN_WEIGHT_OFFSET, offset + PAC_SKIN_WEIGHT_OFFSET + PAC_SKIN_INFLUENCES))
    for slot_offset in PAC_SKIN_SLOT_GROUPS:
        allowed.update(range(offset + slot_offset, offset + slot_offset + 4))
    changed = {i for i, (before, after) in enumerate(zip(raw, result.rebuilt_data, strict=True)) if before != after}
    assert changed and changed <= allowed


@pytest.mark.parametrize("exchange_format", ["obj", "fbx", "glb"])
@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("skinned", [False, True])
def test_blender_transformed_scene_returns_to_original_local_coordinates(tmp_path, exchange_format, mirrored, skinned):
    from cdmw.modding.mesh_obj_importer import import_obj
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    if not skinned:
        part.bone_indices, part.bone_weights, part.interchange_skin = [], [], {}
    mesh.interchange_animations = []
    scale_x = -2 if mirrored else 2
    part.interchange_transform = (scale_x, 0, 0, 3, 0, 3, 0, 4, 0, 0, 1, 5, 0, 0, 0, 1)
    mesh.interchange_nodes[2].update(translation=[3, 4, 5], scale=[scale_x, 3, 1])
    files = {"obj": export_obj, "fbx": export_fbx, "glb": export_glb}[exchange_format](mesh, str(tmp_path / "out"), "mesh")
    exported = Path(files if isinstance(files, str) else files[0])
    returned = exported.with_name("returned.glb")
    _run_blender(tmp_path, exported, returned)
    Path(str(returned) + ".meta.json").write_bytes(Path(str(exported) + ".meta.json").read_bytes())
    restored = import_glb_with_sidecar(returned).submeshes[0]
    for vertex, expected in zip(restored.vertices, part.vertices, strict=True):
        assert vertex == pytest.approx(expected, abs=2e-6)
    assert restored.faces == part.faces
    assert restored.interchange_transform == part.interchange_transform
    if exchange_format == "obj":
        imported = import_obj(str(exported)).submeshes[0]
        for vertex, expected in zip(imported.vertices, part.vertices, strict=True):
            assert vertex == pytest.approx(expected, abs=2e-6)


def _tilted_quad_return(tmp_path, exchange_format):
    """Export the owned quad PAC, tilt one face in Blender, and return the edited file."""
    from cdmw.modding.mesh_obj_importer import import_obj
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.modding.mesh_parser import parse_pac
    from tests.test_mesh_pac_topology_serializer import _pac_fixture

    raw = bytearray(_pac_fixture())
    for offset in parse_pac(bytes(raw), "source.pac").submeshes[0].source_vertex_offsets:
        word = struct.unpack_from("<I", raw, offset + 16)[0]
        struct.pack_into("<I", raw, offset + 16, _pack_pac_normal((0, 0, 1), word))
    raw = bytes(raw)
    mesh = parse_pac(raw, "source.pac")
    mesh._cdmw_original_data = raw
    files = {"glb": export_glb, "obj": export_obj}[exchange_format](mesh, str(tmp_path / "out"), "mesh")
    exported = Path(files if isinstance(files, str) else files[0])
    returned = exported.with_name(f"edited.{exchange_format}")
    # Blender's glTF importer shades a region flat when its normals equal the face normal
    # (PAC packing leaves this fixture a thousandth short, so shade it here). Vertices 1 and
    # 2 are shared by both faces; lifting the outer corners folds the quad along that edge,
    # which writes them once per face, and neither copy keeps the source normal.
    edit = '''
obj = next(o for o in bpy.data.objects if o.type == "MESH")
for polygon in obj.data.polygons:
    polygon.use_smooth = False
up = obj.data.polygons[0].normal.copy()
obj.data.vertices[0].co += up * 0.1
obj.data.vertices[3].co += up * 0.1
'''
    script = tmp_path / "tilt.py"
    script.write_text(_SCRIPT.replace("facts = []", edit + "\nfacts = []"))
    run = subprocess.run([blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
                          "--python", str(script), "--", str(exported), str(returned), str(tmp_path / "tilt.json")],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    (tmp_path / "tilt.log").write_text(run.stdout + run.stderr, encoding="utf-8")
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    Path(str(returned) + ".meta.json").write_bytes(Path(str(exported) + ".meta.json").read_bytes())
    reader = import_glb_with_sidecar if exchange_format == "glb" else (lambda path: import_obj(str(path)))
    assert len(reader(returned).submeshes[0].vertices) > 4, "Blender did not split a shared vertex"
    return raw, mesh.submeshes[0], returned, reader


def _assert_tilted(part, source):
    assert len(part.vertices) == 4
    assert part.faces == source.faces
    lift = part.vertices[0][2] - source.vertices[0][2]
    assert abs(lift) == pytest.approx(0.1, abs=1e-4)
    assert part.vertices[3][2] - source.vertices[3][2] == pytest.approx(lift, abs=1e-4)
    for index in (0, 3):
        assert part.vertices[index][:2] == pytest.approx(source.vertices[index][:2], abs=1e-4)
    for index in (1, 2):
        assert part.vertices[index] == pytest.approx(source.vertices[index], abs=1e-4)
        # The fold's two face normals lean about 8 degrees either way; their mean is straight up.
        assert part.normals[index][:2] == pytest.approx((0.0, 0.0), abs=5e-3)
        assert abs(part.normals[index][2]) == pytest.approx(1.0, abs=1e-3)


@pytest.mark.parametrize("exchange_format", ["glb", "obj"])
def test_blender_split_copies_of_a_tilted_face_rebuild_the_edited_pac(tmp_path, exchange_format):
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview
    from cdmw.modding.mesh_parser import parse_pac
    from tests.test_archive_mesh_export_fidelity import _entry

    raw, source, returned, _reader = _tilted_quad_return(tmp_path, exchange_format)
    entry = _entry(tmp_path / "archive", "object/source.pac", raw)
    result = build_mesh_import_preview(entry, returned, import_mode="roundtrip")
    _assert_tilted(parse_pac(result.rebuilt_data).submeshes[0], source)


@pytest.mark.parametrize("exchange_format", ["glb", "obj"])
def test_blender_split_copies_of_a_tilted_face_keep_the_mesh_editor_edit(tmp_path, exchange_format):
    from cdmw.modding import mesh_native_core
    from cdmw.modding.mesh_parser import parse_pac
    from cdmw.services.mesh_service import MeshService

    if not mesh_native_core.native_mesh_core_available():
        pytest.skip("native mesh core is required for a Mesh Editor session")
    raw, source, returned, reader = _tilted_quad_return(tmp_path, exchange_format)
    session_mesh = parse_pac(raw, "source.pac")
    session_mesh._cdmw_original_data = raw
    service = MeshService()
    session_id = service.open_edit_session(session_mesh, mode="edit").session_id
    try:
        # Before the split was merged, this Part came back as its original vertices.
        service.replace_working_mesh(session_id, reader(returned))
        _assert_tilted(service.working_mesh(session_id, clone=True).submeshes[0], source)
    finally:
        service.close_edit_session(session_id, force_without_saving=True)


@pytest.mark.parametrize("source_format", ["pac", "pam", "pamlod"])
def test_bridge_blender_io_no_edit_round_trip_is_byte_identical(tmp_path, source_format):
    """I4 through the shipped Blender Bridge `blender_io`, with all 42 pinned glTF options."""
    from tests.blender_bridge_helpers import bridge_package, companion_return, run_driver
    from tests.test_static_skin_weight_export import _skinned_pac
    from tests.test_mesh_import_paired_lod import _static_payload
    from tests.test_archive_mesh_export_fidelity import _entry
    from cdmw.modding.mesh_parser import parse_mesh
    from cdmw.modding.mesh_pac_builder import _pack_pac_normal
    from cdmw.core.archive_mesh_import_preview import build_mesh_import_preview

    blender_executable()
    if source_format == "pac":
        raw, original = _skinned_pac()
        raw = bytearray(raw)
        for offset in original.submeshes[0].source_vertex_offsets:
            word = struct.unpack_from("<I", raw, offset + 16)[0]
            struct.pack_into("<I", raw, offset + 16, _pack_pac_normal((0, 0, 1), word))
        raw = bytes(raw)
    else:
        raw = _static_payload(lod=source_format == "pamlod")
    source_path = tmp_path / f"source.{source_format}"
    source_path.write_bytes(raw)
    mesh = parse_mesh(raw, str(source_path))
    mesh._cdmw_original_data = raw
    package, private, prepared = bridge_package(tmp_path, mesh, original_data=raw)
    returned = tmp_path / "returned" / "edit.glb"
    facts = run_driver(tmp_path / "blender", package, [{"do": "facts"}, {"do": "check"},
                                                       {"do": "export", "path": str(returned)}])
    assert facts["missing_options"] == []
    assert all(row["has_ids"] and row["smooth"] and row["tags"]["cdmw_asset_id"] == "asset" for row in facts["facts"])
    assert not facts["checks"][0]["blocked"], facts["checks"][0]
    assert {m["name"] for m in facts["exports"][0]["meshes"]} == {p["mesh"] for p in prepared.parts}
    companion_return(private, "asset", returned)
    entry = _entry(tmp_path / "archive", f"object/source.{source_format}", raw)
    result = build_mesh_import_preview(entry, returned, import_mode="roundtrip")
    assert result.rebuilt_data == raw
    assert source_path.read_bytes() == raw
