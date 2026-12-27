"""Finished Mesh Editor drafts as independent item sources on owned game fixtures."""
from dataclasses import replace
import hashlib
import json
from uuid import uuid4

import pytest

from cdmw.domain.mesh.replacement import ReplacementFile
from cdmw.domain.new_item.spec import ModelSource
from cdmw.modding.mesh_native_core import (
    close_native_mesh_editor_session, find_native_mesh_core_binary, open_native_mesh_editor_session,
)
from cdmw.modding.mesh_parser import parse_pac
from cdmw.modding.skeleton_parser import parse_pab
from cdmw.services.independent_item_package import from_plan, read_package, recipe_plan, unpack_recipe, write_package
from cdmw.services.mesh_layer_project_service import save_mesh_layer_project
from cdmw.services.mesh_replacement_import import compose_import, initial_replacement_state, mesh_with_part_ids, prepare_import
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_saved_work_service import MeshDraftRequest, ensure_session_draft_workspace, plan_session_draft
from cdmw.services.mesh_service_state import MeshExportSnapshot
from cdmw.services.new_item_replacement import load_replacement_model, replacement_drafts
from cdmw.services.new_item_variants import validate_variant_rig, xml_path
from tests.test_archive_overlay_manager import shop_spec
from tests.test_independent_items import imported_game
from tests.test_mesh_replacement_imported_skinning import source_glb
from tests.test_new_item_added_bones import PAB_PATH, palette_rig
from tests.test_new_item_service import PAC, PAC_XML, STEM, TEMPLATE, _fake_dds
from tests.test_new_item_variant_authoring import selections
from tests.test_pac_cloth_guide_builder import guide_free_pac

SOURCE = PAC.replace(STEM, "source_gear")
MAP = "character/texture/1_pc/edited_d.dds"


def save_replacement(root, snapshot, path=PAC, *, imported=False, extra=(), bones=(), dependencies=(),
                     previous=None, request=None):
    if not find_native_mesh_core_binary():
        pytest.skip("Saving a real draft needs the Mesh Editor native core")
    original = previous or snapshot.payload(path)
    digest = hashlib.sha256(original).hexdigest()
    plan = plan_session_draft(root, snapshot.entry(path), source_sha256=digest, request=request)
    ensure_session_draft_workspace(plan, original)
    mesh = parse_pac(original, path)
    captured = MeshExportSnapshot("test", 1, 0, 0, (), mesh, None, original)
    if imported:
        mesh.interchange_skeleton = parse_pab(snapshot.payload(PAB_PATH), PAB_PATH)
        glb = source_glb(root, names=(bones[0] if bones else "bone5", "bone2"))
        pending = prepare_import(captured, glb, palette_extension_bones=bones)
        mesh, state = compose_import(pending, (pending.target_part_ids[0],))
        glb.unlink()  # The item's source is the finished save alone.
    else:
        state = initial_replacement_state(captured)
        mesh = mesh_with_part_ids(captured, state)
    material = snapshot.payload(PAC_XML).replace(f"character/texture/1_pc/{STEM}_d.dds".encode(), MAP.encode())
    edits = () if previous else (ReplacementFile(xml_path(path), material), ReplacementFile(MAP, _fake_dds()))
    state = replace(state, dependencies=dependencies, companion_files=(*edits, *extra))
    expected = prepare_replacement_output(replace(captured, mesh=mesh, replacement_state=state)).data
    sid = uuid4().hex
    assert open_native_mesh_editor_session(mesh, sid)
    try:
        save_mesh_layer_project(session_id=sid, mesh=mesh, project_path=plan.project_path,
                                source_asset_sha256=digest, layers=(), active_layer_id="base", copy_counter=0,
                                mesh_revision=1, layer_revision=1, replacement_state=state)
    finally:
        close_native_mesh_editor_session(sid)
    return plan, expected


def game(monkeypatch, root, rig=None, *, normal=None):
    import tests.test_new_item_provenance as provenance
    original = provenance.current_files
    monkeypatch.setattr(provenance, "current_files",
                        lambda: {**original(), SOURCE: guide_free_pac(parts=2), PAB_PATH: rig or palette_rig()})
    return imported_game(root, dangling_texture=normal)


def test_draft_rebuild_and_independent_package_keep_the_source_rig(tmp_path, monkeypatch):
    from cdmw.core.prefab_binary import decode_prefab_binary

    service, snapshot = game(monkeypatch, tmp_path)
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, imported=True)
    choice, = replacement_drafts(root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    with pytest.raises(ValueError, match="rigid"):
        validate_variant_rig(snapshot, PAC, expected)
    files = load_replacement_model(root, choice, snapshot, target.identity)
    assert files.pac_data == expected
    part = parse_pac(expected, SOURCE).submeshes[0]
    assert dict(zip(part.bone_indices[0], part.bone_weights[0])) == pytest.approx({5: .25, 2: .75}, abs=1/255)
    spec = replace(shop_spec("SavedGear"), model_source=ModelSource.IMPORTED,
                   variants=(replace(target, custom_model=True, material_route="builder", keep_template_physics=True),))
    plan = service.plan(spec, snapshot, variant_models={target.identity: files}, capture_independent=True)
    assert plan.spec.item_key != TEMPLATE
    path = tmp_path / "item.cdmw"
    write_package(from_plan(plan, uuid4().hex), path)
    package = read_package(path)
    assert SOURCE in package.dependencies and PAB_PATH in package.dependencies
    assert unpack_recipe(package)[2][target.identity].replacement_source == (SOURCE, choice.digest)
    from cdmw.domain.new_item.independent import IndependentItemError
    with pytest.raises(IndependentItemError, match="replacement draft binding"):
        unpack_recipe(replace(package, dependencies={**package.dependencies, SOURCE: "0" * 64}))
    for result in (plan, recipe_plan(package, snapshot).plan):
        outputs = {request.path: bytes(request.payload_data) for request in result.additions}
        assert not {SOURCE, PAC, PAC_XML, MAP, PAB_PATH} & outputs.keys()
        model, = [name for name in outputs if name.endswith(".pac")]
        assert outputs[model] == expected
        texture, = [name for name in outputs if name.endswith(".dds")]
        assert outputs[texture] == _fake_dds()
        assert texture.encode() in outputs[xml_path(model)] and MAP.encode() not in outputs[xml_path(model)]
        prefabs = [data for name, data in outputs.items() if name.endswith(".prefab")]
        assert prefabs
        for prefab in prefabs:
            assert model in {r.text for r in decode_prefab_binary(prefab).resource_strings()}
        assert not any(p.entry.path in (SOURCE, PAC, PAC_XML, MAP, PAB_PATH) for p in result.patches)
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    # Send two independent copies together. Neither may claim the original
    # paths, and resolving the packages has no access to the Mesh Editor draft.
    from cdmw.services.virtual_loader_composition import compose_packages
    other = tmp_path / "second.cdmw"
    write_package(from_plan(plan, uuid4().hex), other)
    _, composed, _, _ = compose_packages((path, other), (), tmp_path / "game")
    assert len([p for p, data in composed.items() if p.endswith(".pac") and data == expected]) == 2
    assert not {SOURCE, PAC, PAC_XML, MAP, PAB_PATH} & composed.keys()


def test_draft_extended_game_palette_survives_package_and_dmm(tmp_path, monkeypatch):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from tests.test_new_item_added_bones import CAPE_RIG

    normal = "character/texture/1_pc/edited_n.dds"
    service, snapshot = game(monkeypatch, tmp_path, CAPE_RIG.apply(palette_rig()).data, normal=normal)
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, imported=True, bones=("Cape_00",),
                                   extra=(ReplacementFile(normal, _fake_dds(4, 4)),))
    choice, = replacement_drafts(root)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    files = load_replacement_model(root, choice, snapshot, target.identity)
    assert files.palette_extension.appended_names == ("Cape_00",)
    assert 8 in parse_pac(files.pac_data, SOURCE).submeshes[0].bone_indices[0]
    spec = replace(shop_spec("SavedCape"), model_source=ModelSource.IMPORTED,
                   variants=(replace(target, custom_model=True, material_route="builder"),))
    models = {target.identity: files}
    plan = service.plan(spec, snapshot, variant_models=models, capture_independent=True)
    package = from_plan(plan, uuid4().hex)
    additions = recipe_plan(package, snapshot).plan.additions
    assert any(item.payload_data == expected for item in additions)
    private, = [item.path for item in additions if item.path.endswith("_n.dds")]
    assert private != normal
    assert any(private.encode() in item.payload_data for item in additions if item.path.endswith(".pac_xml"))
    folder = tmp_path / "saved-cape"
    service.export_loose(service.plan(spec, snapshot, variant_models=models), folder, manager="DMM")
    entries = parse_archive_pamt(folder / "0036/0.pamt")
    model, = [e for e in entries if e.path.endswith(".pac")]
    assert model.path not in (PAC, SOURCE) and read_archive_entry_data(model)[0] == expected
    texture, = [e for e in entries if e.path.endswith("_n.dds")]
    assert texture.path != normal and read_archive_entry_data(texture)[0] == _fake_dds(4, 4)


def test_changed_material_dependency_refuses_the_entire_copy(tmp_path):
    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    save_replacement(root, snapshot, dependencies=(ReplacementFile(PAC_XML, b"old material"),))
    choice, = replacement_drafts(root)
    with pytest.raises(ValueError, match="dependency.*pac_xml"):
        load_replacement_model(root, choice, snapshot, selections(snapshot)[0].identity)


def test_later_pass_reuses_verified_mesh_and_material_baseline(tmp_path, monkeypatch):
    _, snapshot = game(monkeypatch, tmp_path)
    _, previous = save_replacement(tmp_path / "first", snapshot, SOURCE, imported=True)
    original = hashlib.sha256(snapshot.payload(SOURCE)).hexdigest()
    assert original != hashlib.sha256(previous).hexdigest()
    root = tmp_path / "next"
    material = tmp_path / "edited.pac_xml"
    material.write_bytes(snapshot.payload(PAC_XML).replace(b"/>", b" />"))
    entry = replace(snapshot.entry(PAC_XML), path=xml_path(SOURCE), prepared_path=material)
    request = MeshDraftRequest(edit_pass=2, game_source_sha256=original, baseline_entries=(entry,))
    plan, expected = save_replacement(root, snapshot, SOURCE, previous=previous, request=request,
                                      dependencies=(ReplacementFile(entry.path, material.read_bytes()),))
    choice, = replacement_drafts(root)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    result = load_replacement_model(root, choice, snapshot, target.identity)
    assert result.pac_data == expected and result.replacement_source == (SOURCE, original)
    assert result.side_files[entry.path] == material.read_bytes()
    saved = json.loads(plan.manifest_path.read_text())["baseline"]["files"][0]
    (plan.workspace_dir / saved["file"]).write_bytes(b"damaged")
    with pytest.raises(ValueError, match="saved source file"):
        load_replacement_model(root, choice, snapshot, target.identity)


def test_replacement_source_cannot_bypass_plan_validation(tmp_path, monkeypatch):
    from cdmw.services.new_item_planning import ModelFiles
    from tests.test_new_item_variant_rig import _pac

    service, snapshot = game(monkeypatch, tmp_path)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    spec = replace(shop_spec("UnsafeSource"), model_source=ModelSource.IMPORTED,
                   variants=(replace(target, custom_model=True),))
    digest = hashlib.sha256(snapshot.payload(SOURCE)).hexdigest()
    files = ModelFiles(_pac(weighted_accessory=True), replacement_source=(SOURCE, digest))
    with pytest.raises(ValueError, match="palette"):
        service.plan(spec, snapshot, variant_models={target.identity: files})
    for source, problem in (((SOURCE, "0" * 64), "changed"), (("character/model/other/gear.pac", digest), "wearer")):
        with pytest.raises(ValueError, match=problem):
            service.plan(spec, snapshot, variant_models={target.identity: replace(files, replacement_source=source)})


def test_draft_rejects_stale_mismatched_and_damaged_sources(tmp_path):
    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    draft, _ = save_replacement(root, snapshot)
    choice, = replacement_drafts(root)
    target = selections(snapshot)[0].identity
    with pytest.raises(ValueError, match="same wearer"):
        load_replacement_model(root, choice, snapshot, (target[0], "character/model/other/gear.pac"))
    with pytest.raises(ValueError, match="changed"):
        load_replacement_model(root, replace(choice, generation="0"*64), snapshot, target)
    data = snapshot.payload(PAC)
    snapshot._payloads[PAC] = b"changed"
    with pytest.raises(ValueError, match="missing or changed"):
        load_replacement_model(root, choice, snapshot, target)
    snapshot._payloads[PAC] = data
    descriptor = json.loads(draft.project_path.read_text())
    generation = draft.project_path.parent / descriptor["current_generation"] / "generation.json"
    generation.write_bytes(generation.read_bytes() + b" ")
    with pytest.raises(RuntimeError, match="checksum"):
        load_replacement_model(root, choice, snapshot, target)


def test_unsupported_draft_companions_are_never_silently_dropped(tmp_path):
    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    save_replacement(root, snapshot, extra=(ReplacementFile("character/model/volume.pabv", b"volume"),))
    choice, = replacement_drafts(root)
    with pytest.raises(ValueError, match="volume.pabv"):
        load_replacement_model(root, choice, snapshot, selections(snapshot)[0].identity)


def test_separate_texture_layers_are_reported_before_copying(tmp_path):
    from cdmw.services.mesh_draft_textures import MANIFEST_NAME, TEXTURES_FOLDER

    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    draft, _ = save_replacement(root, snapshot)
    choice, = replacement_drafts(root)
    edits = draft.workspace_dir / TEXTURES_FOLDER / MANIFEST_NAME
    edits.parent.mkdir()
    edits.write_text(json.dumps({"textures": {MAP: {"in_place": True}}}))
    with pytest.raises(ValueError, match="Texture Editor"):
        load_replacement_model(root, choice, snapshot, selections(snapshot)[0].identity)
