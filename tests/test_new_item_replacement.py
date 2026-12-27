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
from cdmw.services.independent_item_package import (
    from_plan, package_bytes, read_package, recipe_plan, unpack_recipe, write_package,
)
from cdmw.services.mesh_layer_project_service import save_mesh_layer_project
from cdmw.services.mesh_replacement_import import compose_import, initial_replacement_state, mesh_with_part_ids, prepare_import
from cdmw.services.mesh_replacement_output import prepare_replacement_output
from cdmw.services.mesh_saved_work_service import MeshDraftRequest, ensure_session_draft_workspace, plan_session_draft
from cdmw.services.mesh_service_state import MeshExportSnapshot
from cdmw.services.new_item_replacement import load_replacement_model, replacement_drafts
from cdmw.services.new_item_variants import validate_variant_rig, xml_path
from tests.test_archive_overlay_manager import shop_spec
from tests.test_independent_item_physics import collision  # noqa: F401 - pytest fixture
from tests.test_independent_items import imported_game
from tests.test_mesh_replacement_imported_skinning import source_glb
from tests.test_new_item_added_bones import CAPE_RIG, PAB_PATH, palette_rig
from tests.test_new_item_service import PAC, PAC_XML, STEM, TEMPLATE, _fake_dds
from tests.test_new_item_variant_authoring import selections
from tests.test_pac_cloth_guide_builder import guide_free_pac

SOURCE = PAC.replace(STEM, "source_gear")
MAP = "character/texture/1_pc/edited_d.dds"
STOCK_MAP = f"character/texture/1_pc/{STEM}_d.dds"
SOURCE_HKX = SOURCE.replace("character/model/", "character/bin__/meshphysics/").removesuffix(".pac") + ".hkx"


def save_replacement(root, snapshot, path=PAC, *, imported=False, sculpt=False, extra=(), bones=(), dependencies=(),
                     previous=None, request=None, use_source_material=False, jiggle=None, new_part=False):
    if not find_native_mesh_core_binary():
        pytest.skip("Saving a real draft needs the Mesh Editor native core")
    original = previous or snapshot.payload(path)
    digest = hashlib.sha256(original).hexdigest()
    plan = plan_session_draft(root, snapshot.entry(path), source_sha256=digest, request=request)
    ensure_session_draft_workspace(plan, original)
    mesh = parse_pac(original, path)
    captured = MeshExportSnapshot("test", 1, 0, 0, (), mesh, None, original)
    if new_part:
        from cdmw.services.mesh_new_parts import with_new_parts
        from tests.test_mesh_new_parts import PLATE

        obj = root / "plate.obj"
        obj.write_text(PLATE)
        pending = prepare_import(captured, obj, dependencies=dependencies)
        pending, targets = with_new_parts(pending, [pending.target_part_ids[0]])
        mesh, state = compose_import(pending, targets)
        captured = pending.snapshot
        obj.unlink()
    elif imported:
        mesh.interchange_skeleton = parse_pab(snapshot.payload(PAB_PATH), PAB_PATH)
        glb = source_glb(root, names=(bones[0] if bones else "bone5", "bone2"))
        pending = prepare_import(captured, glb, palette_extension_bones=bones)
        mesh, state = compose_import(pending, (pending.target_part_ids[0],))
        glb.unlink()  # The item's source is the finished save alone.
    else:
        state = initial_replacement_state(captured)
        mesh = mesh_with_part_ids(captured, state)
    if sculpt:
        part = mesh.submeshes[0]
        x, y, z = part.vertices[0]
        part.vertices[0] = (x + .15, y, z)
    if jiggle is not None:
        state = replace(state, parts=(replace(state.parts[0], jiggle=jiggle), *state.parts[1:]))
    material = snapshot.payload(PAC_XML).replace(STOCK_MAP.encode(), MAP.encode())
    edits = () if previous or use_source_material else (ReplacementFile(xml_path(path), material), ReplacementFile(MAP, _fake_dds()))
    state = replace(state, dependencies=state.dependencies if new_part else dependencies, companion_files=(*edits, *extra))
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


def game(monkeypatch, root, rig=None, *, normal=None, files=None):
    import tests.test_new_item_provenance as provenance
    original = provenance.current_files
    monkeypatch.setattr(provenance, "current_files",
                        lambda: {**original(), SOURCE: guide_free_pac(parts=2), PAB_PATH: rig or palette_rig(),
                                 **(files or {})})
    return imported_game(root, dangling_texture=normal)


def test_shape_lods_matches_mesh_editor_and_never_changes_the_saved_project(tmp_path, monkeypatch):
    from cdmw.modding.pac_lod_shape import transfer_pac_lod_positions

    service, snapshot = game(monkeypatch, tmp_path)
    root = tmp_path / "drafts"
    _, default = save_replacement(root, snapshot, SOURCE, sculpt=True)
    choice, = replacement_drafts(root)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    expected, _ = transfer_pac_lod_positions(snapshot.payload(SOURCE), default)
    assert expected != default
    files = load_replacement_model(root, choice, snapshot, target.identity, shape_lods=True)
    assert files.pac_data == expected and files.shape_lods
    assert load_replacement_model(root, choice, snapshot, target.identity).pac_data == default
    spec = replace(shop_spec("Sculpt"), model_source=ModelSource.IMPORTED,
                   variants=(replace(target, custom_model=True, material_route="builder"),))
    plan = service.plan(spec, snapshot, variant_models={target.identity: files}, capture_independent=True)
    replay = recipe_plan(from_plan(plan, uuid4().hex), snapshot).plan
    assert [a.payload_data for a in replay.additions if a.path.endswith(".pac")] == [expected]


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
    with pytest.raises(ValueError, match="unchanged topology"):
        load_replacement_model(root, choice, snapshot, target.identity, shape_lods=True)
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
    # Even a package that renamed all the pins and sidecars consistently
    # cannot bind a model from a different wearer's folder when reopening it.
    other_path = "character/model/1_pc/2_phw/armor/01_ub/other_wearer.pac"
    recipe = json.loads(json.dumps(package.recipe))
    prepared = recipe["variants"][0]["model"]
    prepared["replacement_source"][0] = other_path
    prepared["side_files"][xml_path(other_path)] = prepared["side_files"].pop(xml_path(SOURCE))
    dependencies = dict(package.dependencies)
    dependencies[other_path] = dependencies.pop(SOURCE)
    tampered = replace(package, recipe=recipe, dependencies=dependencies)
    with pytest.raises(IndependentItemError, match="replacement draft binding"):
        unpack_recipe(tampered)
    with pytest.raises(IndependentItemError, match="replacement draft binding"):
        read_package(package_bytes(tampered))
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


def test_rigid_weapon_draft_keeps_the_template_socket_through_replay(tmp_path, monkeypatch):
    from cdmw.core.prefab_binary import decode_prefab_binary
    from tests.test_new_item_variant_rig import _pac

    original = _pac(weighted_accessory=True)
    service, snapshot = game(monkeypatch, tmp_path, files={SOURCE: original, xml_path(SOURCE): _source_material()})
    root = tmp_path / "drafts"
    request = MeshDraftRequest(edit_pass=2, game_source_sha256=hashlib.sha256(original).hexdigest())
    _, expected = save_replacement(root, snapshot, SOURCE, previous=_pac(), request=request)
    # The fixture has a model reference but no socket metadata. Stand in only
    # for the socket inspector and require the exact PAC named by this prefab.
    def attached(prefab, path):
        return path in {ref.text for ref in decode_prefab_binary(prefab).resource_strings()}

    monkeypatch.setattr("cdmw.services.new_item_variants._has_exact_socket_attachment", attached)
    model, dmm, replay = _plans(service, snapshot, root)
    assert model.pac_data == expected
    for plan in (dmm, replay):
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]


def test_draft_palette_coexists_with_another_components_append_only_rig_edit(tmp_path, monkeypatch):
    from cdmw.modding.skeleton_writer import read_pab_document, write_pab_document
    from cdmw.services.new_item_planning import ModelFiles
    from cdmw.services.pab_skeleton_edit_service import PabAppendEdit
    from tests.test_new_item_service import imported_pac

    shipped = CAPE_RIG.apply(palette_rig()).data
    service, snapshot = game(monkeypatch, tmp_path, shipped)
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, imported=True, bones=("Cape_00",))
    choice, = replacement_drafts(root)
    left, right = (replace(row, custom_model=True, material_route="builder")
                   for row in selections(snapshot) if row.model_path == PAC)
    draft = load_replacement_model(root, choice, snapshot, left.identity)
    extra = replace(CAPE_RIG, add_bones=(PabAppendEdit("bone0", "Tail_00"),))
    other = ModelFiles(imported_pac(100), {PAC_XML: snapshot.payload(PAC_XML)}, skeleton_edit=extra)
    spec = replace(shop_spec("CombinedRig"), model_source=ModelSource.IMPORTED, variants=(left, right))
    plan = service.plan(spec, snapshot, variant_models={left.identity: draft, right.identity: other},
                        capture_independent=True)
    for result in (plan, recipe_plan(from_plan(plan, uuid4().hex), snapshot).plan):
        assert any(row.payload_data == expected for row in result.additions)
        assert result.loose_files[PAB_PATH] == extra.apply(shipped).data

    # A moved source bone must never be treated as an unrelated append.
    document = read_pab_document(plan.loose_files[PAB_PATH])
    changed = replace(document.bones[0], position=(4., 0., 0.))
    invalid = write_pab_document(replace(document, bones=(changed, *document.bones[1:])))
    with pytest.raises(ValueError, match="changes the source skeleton"):
        validate_variant_rig(snapshot, SOURCE, expected, attachment_path=PAC,
                             palette_extension=draft.palette_extension, rigs={PAB_PATH: invalid})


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


@pytest.mark.parametrize("kind", ["texture", "bad_texture", "paint", "component", "baked", "bad_baked"])
def test_separate_texture_layers_are_reported_before_copying(tmp_path, kind):
    import numpy as np
    from cdmw.services.mesh_pbr_paint_output import BakedPbrMaterialOverride, save_baked_pbr_overrides

    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    draft, _ = save_replacement(root, snapshot)
    choice, = replacement_drafts(root)
    if kind == "baked":
        image = np.full((4, 4, 4), 255, dtype=np.uint8)
        edits = save_baked_pbr_overrides(draft.workspace_dir, {0: BakedPbrMaterialOverride(
            0, "part", "material", 4, image, image)})
    else:
        path, data = {
            "texture": ("textures/manifest.json", json.dumps({"textures": {MAP: {"in_place": True}}})),
            "bad_texture": ("textures/manifest.json", "{"),
            "paint": ("pbr_paint_edit/edit-0000.json", "{}"),
            "component": ("pbr_paint_edit/component.json", "{}"),
            "bad_baked": ("pbr_paint_overrides/overrides.json", "{"),
        }[kind]
        edits = draft.workspace_dir / path
        edits.parent.mkdir()
        edits.write_text(data)
    before = edits.read_bytes()
    with pytest.raises(ValueError, match="Texture Editor or PBR Paint"):
        load_replacement_model(root, choice, snapshot, selections(snapshot)[0].identity)
    assert edits.read_bytes() == before


def test_multi_file_draft_is_not_a_single_piece_candidate(tmp_path):
    _, snapshot = imported_game(tmp_path)
    root = tmp_path / "drafts"
    save_replacement(root, snapshot, request=MeshDraftRequest(target_paths=(PAC, SOURCE)))
    assert replacement_drafts(root) == ()


def _plans(service, snapshot, root):
    from cdmw.services.new_item_replacement import replacement_has_physics

    choice, = replacement_drafts(root)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    model = load_replacement_model(root, choice, snapshot, target.identity)
    variant = replace(target, custom_model=True, material_route=model.material_route,
                      keep_template_physics=replacement_has_physics(model))
    spec = replace(shop_spec("SavedGear"), model_source=ModelSource.IMPORTED, variants=(variant,))
    models = {target.identity: model}
    dmm = service.plan(spec, snapshot, variant_models=models)
    portable = service.plan(spec, snapshot, variant_models=models, capture_independent=True)
    package = read_package(package_bytes(from_plan(portable, uuid4().hex)))
    replay = recipe_plan(package, snapshot).plan
    return model, dmm, replay


def _source_material():
    from tests.test_pac_xml_standard_material import HEAD, STANDARD_SHADER, TAIL, texture, wrapper

    params = texture('_baseColorTexture', '0', STOCK_MAP, 0)
    return (HEAD + wrapper("guide0", STANDARD_SHADER, params, 1)
            + wrapper("guide1", STANDARD_SHADER, params, 2) + TAIL).encode()


@pytest.mark.parametrize("second", [(), ("Cape_01",)])
def test_second_pass_rebuilds_all_palette_extensions_against_the_game(tmp_path, monkeypatch, second):
    from cdmw.services.pab_skeleton_edit_service import PabAppendEdit

    edits = (*CAPE_RIG.add_bones, PabAppendEdit("bone0", "Cape_01", position=(7., 0., 0.)))
    rig = replace(CAPE_RIG, add_bones=edits).apply(palette_rig()).data
    service, snapshot = game(monkeypatch, tmp_path, rig, files={xml_path(SOURCE): _source_material()})
    _, previous = save_replacement(tmp_path / "first", snapshot, SOURCE, imported=True, bones=("Cape_00",),
                                   use_source_material=True)
    digest = hashlib.sha256(snapshot.payload(SOURCE)).hexdigest()
    request = MeshDraftRequest(edit_pass=2, game_source_sha256=digest)
    root = tmp_path / "second"
    _, expected = save_replacement(root, snapshot, SOURCE, previous=previous, request=request,
                                   imported=bool(second), bones=second)
    model, dmm, replay = _plans(service, snapshot, root)
    assert model.palette_extension.target_sha256 == digest
    assert model.palette_extension.appended_names == ("Cape_00", *second)
    assert (9 if second else 8) in parse_pac(expected, SOURCE).submeshes[0].bone_indices[0]
    for plan in (dmm, replay):
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]
        assert not any(patch.entry.path == PAB_PATH for patch in plan.patches)


@pytest.mark.parametrize("reordered", [False, True])
def test_later_pass_rejects_non_append_or_unknown_bone_slots(tmp_path, monkeypatch, reordered):
    from tests.test_pac_cloth_guide_builder import PALETTE

    _, snapshot = game(monkeypatch, tmp_path)
    digest = hashlib.sha256(snapshot.payload(SOURCE)).hexdigest()
    request = MeshDraftRequest(edit_pass=2, game_source_sha256=digest)
    invalid = tuple(reversed(PALETTE)) if reordered else (*PALETTE, 0x12345678)
    root = tmp_path / "drafts"
    save_replacement(root, snapshot, SOURCE, previous=guide_free_pac(parts=2, palette=invalid), request=request)
    choice, = replacement_drafts(root)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    with pytest.raises(ValueError, match="original bone slots" if reordered else "missing from the game skeleton"):
        load_replacement_model(root, choice, snapshot, target.identity)


def test_added_part_and_its_material_survive_planning_and_replay(tmp_path, monkeypatch):
    material = ReplacementFile(xml_path(SOURCE), _source_material())
    service, snapshot = game(monkeypatch, tmp_path, files={material.path: material.data})
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, new_part=True, use_source_material=True,
                                   dependencies=(material,))
    model, dmm, replay = _plans(service, snapshot, root)
    assert [part.name for part in parse_pac(model.pac_data, SOURCE).submeshes] == ["guide0", "guide1", "Leg_Plate"]
    for plan in (dmm, replay):
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]
        xml, = [a.payload_data for a in plan.additions if a.path.endswith(".pac_xml")]
        assert b'_subMeshName="leg_plate"' in xml  # PAC_XML stores the case-folded wrapper name.
    assert snapshot.payload(material.path) == material.data


def test_edited_stock_dds_gets_private_paths_in_package_and_loose_dmm(tmp_path, monkeypatch):
    from cdmw.core.pathc_format import register_dds, with_stored_mip_sizes

    service, snapshot = game(monkeypatch, tmp_path, files={xml_path(SOURCE): _source_material()})
    stock, edited = snapshot.payload(STOCK_MAP), _fake_dds(16, 16)
    assert stock != edited
    root = tmp_path / "drafts"
    save_replacement(root, snapshot, SOURCE, imported=True, use_source_material=True,
                     extra=(ReplacementFile(STOCK_MAP, edited),))
    _, plain_dmm, plain_replay = _plans(service, snapshot, root)
    taken = {a.path for plan in (plain_dmm, plain_replay) for a in plan.additions if a.path.endswith(".dds")}
    for path in sorted(taken):
        snapshot.pathc = register_dds(snapshot.pathc, path, stock)
    model, dmm, replay = _plans(service, snapshot, root)
    for plan in (dmm, replay):
        files = {a.path: a.payload_data for a in plan.additions}
        assert not {SOURCE, STOCK_MAP, xml_path(SOURCE)} & files.keys()
        assert not any(patch.entry.path == STOCK_MAP for patch in plan.patches)
        path, = [path for path in files if path.endswith(".dds")]
        assert path not in taken and files[path] == edited
        xml, = [files[name] for name in files if name.endswith(".pac_xml")]
        assert path.encode() in xml and STOCK_MAP.encode() not in xml
    folder = tmp_path / "dmm"
    service.export_loose(dmm, folder, manager="DMM", loose_files=True)
    texture, = list(folder.rglob("*.dds"))
    # DMM needs uncompressed mip sizes in the loose file's header.
    assert texture.read_bytes() == with_stored_mip_sizes(edited) and not (folder / STOCK_MAP).exists()
    sidecar, = list(folder.rglob("*.pac_xml"))
    assert texture.name.encode() in sidecar.read_bytes()
    mesh, = list(folder.rglob("*.pac"))
    assert mesh.read_bytes() == model.pac_data and not (folder / SOURCE).exists()
    assert snapshot.payload(STOCK_MAP) == stock


def test_verified_cloth_keeps_its_guides_and_profile_in_both_outputs(tmp_path, monkeypatch):
    from cdmw.services.new_item_cloth_check import CATALOGUE_PATH, verify_painted_cloth
    from tests.test_new_item_cloth_check import CATALOGUE, PROFILE_DOCUMENT, SIDECAR, painted

    material = SIDECAR % b' _pbdSimulationMaterialName="Cloth_Skirt"'
    service, snapshot = game(monkeypatch, tmp_path, files={
        SOURCE: painted().rebuilt_data, xml_path(SOURCE): material,
        CATALOGUE_PATH: CATALOGUE, PROFILE_DOCUMENT: b"<Profile/>"})
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, use_source_material=True)
    model, dmm, replay = _plans(service, snapshot, root)
    assert model.cloth_painted
    for plan in (dmm, replay):
        assert plan.spec.variants[0].keep_template_physics
        pac, = [a.payload_data for a in plan.additions if a.path.endswith(".pac")]
        xml, = [a.payload_data for a in plan.additions if a.path.endswith(".pac_xml")]
        assert pac == expected
        assert verify_painted_cloth(pac, xml, catalogue=CATALOGUE).profile_paths == (PROFILE_DOCUMENT,)


@pytest.mark.parametrize("stage", ["load", "dmm", "package"])
@pytest.mark.parametrize("problem, message", [
    ("external", "_physicsFileName"),
    ("unknown", "not in the game's profile catalogue"),
    ("missing_material", "Missing material"),
    ("missing_catalogue", "not in the game's profile catalogue"),
    ("missing_document", "cloth_skirt.xml"),
])
def test_saved_cloth_refuses_unverified_physics_at_load_and_export(tmp_path, monkeypatch, stage, problem, message):
    from cdmw.services.new_item_cloth_check import CATALOGUE_PATH
    from cdmw.services.new_item_planning import ModelFiles
    from tests.test_new_item_cloth_check import CATALOGUE, PROFILE_DOCUMENT, SIDECAR, painted

    mesh = painted().rebuilt_data
    stock = SIDECAR % b' _pbdSimulationMaterialName="Cloth_Skirt"'
    material = stock
    if problem == "external":
        # Even a different node from the profile owner can refer to an external file.
        material = stock.replace(b'_subMeshName="belt"', b'_subMeshName="belt" _physicsFileName="custom.hkx"')
    elif problem == "unknown":
        material = stock.replace(b'Cloth_Skirt', b'NonExistent_Cloth_Profile')
    files = {SOURCE: mesh}
    side = {}
    if problem != "missing_material":
        files[xml_path(SOURCE)] = stock
        side[xml_path(SOURCE)] = material
    if problem != "missing_catalogue":
        files[CATALOGUE_PATH] = CATALOGUE
    if problem != "missing_document":
        files[PROFILE_DOCUMENT] = b"<Profile/>"
    service, snapshot = game(monkeypatch, tmp_path, files=files)
    target = next(row for row in selections(snapshot) if row.model_path == PAC)
    if stage == "load":
        root = tmp_path / "drafts"
        save_replacement(root, snapshot, SOURCE, use_source_material=True,
                         extra=tuple(ReplacementFile(path, data) for path, data in side.items()))
        choice, = replacement_drafts(root)
        with pytest.raises(ValueError, match=message):
            load_replacement_model(root, choice, snapshot, target.identity)
    else:
        # Plans also accept already-built models, including those unpacked from older packages.
        model = ModelFiles(mesh, side, "builder", cloth_painted=True,
                           replacement_source=(SOURCE, hashlib.sha256(mesh).hexdigest()))
        variant = replace(target, custom_model=True, material_route="builder", keep_template_physics=True)
        spec = replace(shop_spec("SavedCloth"), model_source=ModelSource.IMPORTED, variants=(variant,))
        with pytest.raises(ValueError, match=message):
            service.plan(spec, snapshot, variant_models={target.identity: model}, capture_independent=stage == "package")
    assert snapshot.payload_or_none(xml_path(SOURCE)) == files.get(xml_path(SOURCE))


@pytest.mark.parametrize("sculpt", [False, True])
def test_saved_cloth_profile_edit_with_collision_is_independent_of_mesh_edits(
        tmp_path, monkeypatch, collision, sculpt):
    from cdmw.domain.new_item.independent import IndependentItemError
    from cdmw.services.independent_item_references import audit_references
    from cdmw.services.new_item_cloth_check import CATALOGUE_PATH, verify_painted_cloth
    from tests.test_new_item_cloth_check import CATALOGUE, PROFILE_DOCUMENT, SIDECAR, painted

    mesh = painted().rebuilt_data
    stock = SIDECAR % b' _pbdSimulationMaterialName="Cloth_Skirt"'
    edited = SIDECAR % b' _pbdSimulationMaterialName="wing" _physicsFileName=""'
    profile = "character/descriptors/pbd/material/wing.xml"
    service, snapshot = game(monkeypatch, tmp_path, files={
        SOURCE: mesh, SOURCE_HKX: collision, xml_path(SOURCE): stock, CATALOGUE_PATH: CATALOGUE,
        PROFILE_DOCUMENT: b"<Original/>", profile: b"<Alternate/>"})
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, use_source_material=True, sculpt=sculpt,
                                   extra=(ReplacementFile(xml_path(SOURCE), edited),))
    assert (expected != mesh) == sculpt
    _, dmm, replay = _plans(service, snapshot, root)
    for plan in (dmm, replay):
        assert [a.payload_data for a in plan.additions if a.path.endswith(".hkx")] == [collision]
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]
        xml, = [a.payload_data for a in plan.additions if a.path.endswith(".pac_xml")]
        assert verify_painted_cloth(expected, xml, catalogue=CATALOGUE).profile_paths == (profile,)
    assert {CATALOGUE_PATH, profile, SOURCE_HKX} <= {r.path for r in replay.reference_assessment.resources}
    folder = tmp_path / "dmm"
    service.export_loose(dmm, folder, manager="DMM", loose_files=True)
    assert [path.read_bytes() for path in folder.rglob("*.hkx")] == [collision]
    assert [path.read_bytes() for path in folder.rglob("*.pac_xml")] == [edited]
    assert snapshot.payload(xml_path(SOURCE)) == stock

    # The independent audit must check the actual output even after a valid load.
    for suffix, bad_data, message in (
            (".pac_xml", edited.replace(b'_physicsFileName=""', b'_physicsFileName="custom.hkx"'), "_physicsFileName"),
            (".hkx", collision[:-1], "unchanged template physics")):
        changed = replace(replay, additions=tuple(
            replace(row, payload_data=bad_data) if row.path.endswith(suffix) else row for row in replay.additions))
        with pytest.raises(IndependentItemError, match=message):
            audit_references(changed, snapshot)


@pytest.mark.parametrize("six", [False, True])
def test_unused_profile_keeps_collision_and_all_skeletal_weights(tmp_path, monkeypatch, collision, six):
    from tests.test_new_item_armour_import import _with_influences_at_lod

    pac = guide_free_pac(parts=2)
    if six:
        pac = _with_influences_at_lod(pac, 6, 0)
    material = _source_material().replace(b'_jiggleWindWeight="0"', b'_pbdSimulationMaterialName="TestCloth"')
    service, snapshot = game(monkeypatch, tmp_path, files={
        SOURCE: pac, SOURCE_HKX: collision, xml_path(SOURCE): material})
    root = tmp_path / "drafts"
    _, expected = save_replacement(root, snapshot, SOURCE, imported=not six, use_source_material=True)
    model, dmm, replay = _plans(service, snapshot, root)
    assert not model.cloth_painted and model.warnings
    if six:
        assert len(parse_pac(expected, SOURCE).submeshes[0].bone_indices[0]) == 6
    for plan in (dmm, replay):
        assert not plan.spec.variants[0].keep_template_physics
        assert [a.payload_data for a in plan.additions if a.path.endswith(".hkx")] == [collision]
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]
        xml, = [a.payload_data for a in plan.additions if a.path.endswith(".pac_xml")]
        assert b"TestCloth" not in xml
    assert snapshot.payload(xml_path(SOURCE)) == material


@pytest.mark.parametrize("external_profile, influences", [
    (None, 4), (None, 6), (b'_physicsFileName="custom.hkx"', 4), (b'_pbdSimulationMaterialName="TestCloth"', 4),
])
def test_saved_jiggle_keeps_vertex_strength_and_wind_or_refuses_ambiguous_binding(
        tmp_path, monkeypatch, collision, external_profile, influences):
    from cdmw.domain.mesh.jiggle import PacJiggleRule
    from cdmw.modding.pac_cloth import pac_cloth_lods
    from cdmw.services.mesh_layer_project_service import MESH_JIGGLE_PROJECT_FORMAT
    from tests.test_new_item_armour_import import _with_influences_at_lod

    pac = bytearray(_with_influences_at_lod(guide_free_pac(parts=2), influences, 0))
    for level in pac_cloth_lods(bytes(pac)):
        for offset in level.submeshes[0].source_vertex_offsets:
            pac[offset + 38] = 0xf0
    wind = b'_jiggleWindWeight="0.5"'
    material = _source_material().replace(b'_jiggleWindWeight="0"', wind)
    if external_profile:
        material = material.replace(wind, wind + b' ' + external_profile)
    service, snapshot = game(monkeypatch, tmp_path, files={
        SOURCE: bytes(pac), SOURCE_HKX: collision, xml_path(SOURCE): material})
    root = tmp_path / "drafts"
    draft, expected = save_replacement(root, snapshot, SOURCE, use_source_material=True, jiggle=PacJiggleRule(retained=0.5))
    assert json.loads(draft.project_path.read_text())["format"] == MESH_JIGGLE_PROJECT_FORMAT
    assert expected != bytes(pac)
    if external_profile:
        with pytest.raises(ValueError, match="self-contained jiggle"):
            _plans(service, snapshot, root)
        return
    model, dmm, replay = _plans(service, snapshot, root)
    assert not model.cloth_painted
    assert len(parse_pac(expected, SOURCE).submeshes[0].bone_indices[0]) == influences
    for plan in (dmm, replay):
        assert not plan.spec.variants[0].keep_template_physics
        assert [a.payload_data for a in plan.additions if a.path.endswith(".hkx")] == [collision]
        assert [a.payload_data for a in plan.additions if a.path.endswith(".pac")] == [expected]
        xml, = [a.payload_data for a in plan.additions if a.path.endswith(".pac_xml")]
        assert wind in xml
