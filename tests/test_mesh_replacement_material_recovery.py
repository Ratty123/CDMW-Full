"""Recovered replacement previews keep the materials captured with their draft."""

from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import threading
from types import SimpleNamespace

from PIL import Image
import pytest

from cdmw.domain.mesh.replacement import ReplacementFile
from cdmw.domain.model_preview_materials import PreviewMaterialParameterInput, PreviewMaterialTextureInput
from cdmw.services.mesh_dotnet_material_bindings import (
    apply_dotnet_native_material_batch_binding,
    copy_dotnet_preview_material_bindings,
)
from cdmw.services.mesh_replacement_import import initial_replacement_state
from cdmw.services.mesh_replacement_materials import capture_replacement_dependencies
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from cdmw.services.mesh_rust_authoring import RustMeshProtocolError
from cdmw.services.mesh_rust_replacement_materials import prepared_replacement_material_mesh
from tests.test_mesh_editor_replacement import editor
from tests.test_mesh_editor_replacement_materials import material_fixture
from tests.test_mesh_editor_replacement_sequences import open_editor
from tests.test_mesh_rust_authoring_exact_output import _request
from tests.test_mesh_rust_replacement import command


def _texture_colors(host, state, role="base_color", *, pixel=(0, 0)):
    key = state["archive_refit_materials"]["key"]
    return _preview_colours(host, host.archive_refit_material_cache[key]["textures"], role, pixel)


def _preview_colours(host, textures, role="base_color", pixel=(0, 0)):
    result = {}
    for row in textures:
        if row["role"] == role:
            with Image.open(host.root / row["file"]["path"]) as image:
                for index in row["material_indices_by_lod"][0]:
                    assert index not in result, "A material role was published more than once"
                    result[index] = image.convert("RGBA").getpixel(pixel)
    return result


@pytest.mark.parametrize("material_choice", ["original", "imported"])
@pytest.mark.parametrize("binding_kind", ["direct", "sidecar", "native-hair", "legacy-base", "partial-cache",
                                        "empty-cache", "invalid-cache", "truncated-cache"])
def test_offline_draft_retains_original_material_previews(editor, tmp_path, material_choice, binding_kind):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    sources = tmp_path / "sources"
    sources.mkdir()
    target, context, model = material_fixture(sources, original)
    textures = [context.entries_by_normalized_path[f"character/texture/original{i}.dds"][0].paz_file
                for i in range(2)]
    Image.new("RGBA", (4, 4), (20, 50, 210, 255)).save(textures[1])
    if binding_kind == "native-hair":
        for path in textures:
            with Image.open(path) as image:
                cutout = image.convert("RGBA")
            cutout.putpixel((1, 0), (*cutout.getpixel((1, 0))[:3], 0))
            cutout.save(path)
    normal = tmp_path / "surviving-normal.dds"
    Image.new("RGBA", (4, 4), (128, 128, 255, 255)).save(normal)
    for mesh in (service._session(sid).base_mesh, service.working_mesh(sid, clone=False)):
        for index, (part, path) in enumerate(zip(mesh.submeshes, textures, strict=True)):
            part.preview_texture_dds_path = str(path)
            if binding_kind == "native-hair":
                preview = SimpleNamespace(source_submesh_index=index)
                apply_dotnet_native_material_batch_binding(preview, {
                    "material_category": "hair", "shader_family": "SkinnedMeshHair",
                    "alpha_mode": "alpha_cutout", "alpha_threshold": 0.18,
                    "dds_textures": {
                        "base": {"source_path": str(path)},
                        "material_inputs": [{
                            "slot": "base", "source_path": str(path), "owner_slot_index": index + 1,
                            "archive_path": f"character/texture/original{index}.dds",
                            "parameter_name": "_baseColorTexture", "semantic_type": "albedo",
                            "shader_family": "SkinnedMeshHair", "source_authority": "exact_sidecar",
                            "visible_class": "primary_visible", "layer_role": "layer",
                        }, {"slot": "material", "owner_slot_index": index + 2,
                            "binding_authority": "authoritative", "layer_role": "material_response"}],
                    },
                })
                copy_dotnet_preview_material_bindings(mesh, SimpleNamespace(submeshes=[preview]))
                assert part.preview_pac_material_owner_slot_index == index
            elif binding_kind in {"sidecar", "legacy-base"}:
                part.preview_material_texture_inputs = (PreviewMaterialTextureInput(
                    slot_kind="base_color", parameter_name="_diffuseTexture", source_dds_path=str(path),
                    preview_texture_path=str(path), source_texture_path=f"character/texture/original{index}.dds",
                    material_name=part.material, part_name=part.name, semantic_type="base_color",
                    confidence="sidecar", visualized=True,
                    binding_authority="guess" if binding_kind == "legacy-base" else "",
                    binding_disposition="diagnostic_only" if binding_kind == "legacy-base" else ""),)
            elif binding_kind == "partial-cache":
                part.preview_normal_texture_dds_path = str(normal)
    key = initial_replacement_state(original).parts[0].part_id
    draft = tmp_path / "draft" / "mesh_layers.json"
    with ExitStack() as stack:
        host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                               tmp_path / "host", process_generation=1)
        stack.callback(lambda: host.cancel() if not host.closed else None)
        command(host, "replacement_choose", {"scope": "selected", "part_ids": [key], "source_path": str(model),
                                               "_archive_entry": target, "_archive_dependencies": context})
        applied = command(host, "replacement_apply", {"targets": [key], "materials": material_choice})
        expected = _texture_colors(host, applied["state"])
        expected_normals = _texture_colors(host, applied["state"], "normal")
        expected_alpha = _texture_colors(host, applied["state"], pixel=(1, 0))
        if binding_kind == "native-hair":
            assert expected_alpha[1][3] == 0
        if binding_kind == "partial-cache":
            assert set(expected_normals) == ({0, 1} if material_choice == "original" else {1})
        assert set(expected) == {0, 1}
        assert expected[0] == pytest.approx((210, 30, 60, 255) if material_choice == "imported" else (20, 190, 90, 255), abs=4)
        assert expected[1] == pytest.approx((20, 50, 210, 255), abs=4)
        bundle = host.shadow_service._replacement_output_for_snapshot(
            host.shadow_service.capture_export_snapshot(host.shadow_session_id))
        shadow = host.shadow_service
        shadow._session(host.shadow_session_id).mesh_layer_project_path = draft
        shadow.retry_mesh_layer_autosave(host.shadow_session_id)
        host.cancel()
        for path in sources.iterdir():
            if path in textures and binding_kind in {"empty-cache", "invalid-cache", "truncated-cache"}:
                path.write_bytes({"empty-cache": b"", "invalid-cache": b"not a DDS",
                                  "truncated-cache": path.read_bytes()[:128]}[binding_kind])
            elif path.is_file():
                path.unlink()
        recovered_service, recovered_sid = open_editor(stack, original.original_data, original.mesh.path, draft)
        recovered = RustMeshAuthoringSession.create(
            SimpleNamespace(mesh_service=recovered_service, active_session_id=recovered_sid),
            tmp_path / "recovered", process_generation=2)
        stack.callback(lambda: recovered.cancel() if not recovered.closed else None)
        assert _texture_colors(recovered, recovered.state_payload()) == expected
        assert _texture_colors(recovered, recovered.state_payload(), "normal") == expected_normals
        assert _texture_colors(recovered, recovered.state_payload(), pixel=(1, 0)) == expected_alpha
        manifest = json.loads(recovered.manifest_path.read_text())
        active = recovered.archive_refit_material_cache[manifest["state"]["archive_refit_materials"]["key"]]
        assert manifest["textures"] == active["textures"]
        compared = command(recovered, "replacement_compare", {"mode": "original"})
        original_colors = _texture_colors(recovered, compared["state"])
        assert original_colors[0] == pytest.approx((20, 190, 90, 255), abs=4)
        assert original_colors[1] == pytest.approx((20, 50, 210, 255), abs=4)
        assert _texture_colors(recovered, command(recovered, "replacement_compare", {"mode": "output"})["state"]) == expected
        command(recovered, "replacement_compare", {"mode": "edit"})
        restore = tmp_path / "restore.obj"
        restore.write_text("o restored\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
        command(recovered, "replacement_choose", {"scope": "selected", "part_ids": [key], "source_path": str(restore)})
        restored = command(recovered, "replacement_apply", {"targets": [key], "materials": "original"})
        assert _texture_colors(recovered, restored["state"]) == original_colors
        assert _texture_colors(recovered, command(recovered, "undo")["state"]) == expected
        assert _texture_colors(recovered, command(recovered, "redo")["state"]) == original_colors
        command(recovered, "undo")
        recovered.finish(_request(recovered, "finish_request", 61))
        snapshot = recovered_service.capture_export_snapshot(recovered_sid)
        output = recovered_service._replacement_output_for_snapshot(snapshot)
        assert (output.data, output.companion_files) == (bundle.data, bundle.companion_files)
        assert snapshot.original_data == original.original_data


@pytest.mark.parametrize("matching_direct", [False, True])
def test_captured_material_rebind_preserves_resolved_owner_and_layer_metadata(editor, tmp_path, matching_direct):
    service, sid = editor
    mesh = service.capture_export_snapshot(sid).mesh
    path = tmp_path / "captured.dds"
    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(path)
    file = ReplacementFile("character/texture/owned.dds", path.read_bytes())
    parameters = (PreviewMaterialParameterInput(parameter_name="_tint", color_value=(.1, .2, .3)),)
    original = PreviewMaterialTextureInput(source_texture_path=file.path, source_dds_path="missing/cache.dds",
        preview_texture_path="missing/cache.dds", material_name="different wrapper", owner_slot_index=7,
        binding_authority="native", layer_role="blend", material_parameters=parameters)
    mesh.submeshes[0].preview_material_texture_inputs = (original,)
    direct = original.source_dds_path if matching_direct else "missing/other.dds"
    mesh.submeshes[0].preview_texture_dds_path = direct
    with prepared_replacement_material_mesh(mesh, (file,), required=False) as prepared:
        rebound = prepared.submeshes[0].preview_material_texture_inputs[0]
        assert rebound != original
        assert replace(rebound, source_dds_path=original.source_dds_path,
                       preview_texture_path=original.preview_texture_path) == original
        assert Path(rebound.source_dds_path).read_bytes() == file.data
        assert prepared.submeshes[0].preview_texture_dds_path == (rebound.source_dds_path if matching_direct else direct)
    assert mesh.submeshes[0].preview_material_texture_inputs == (original,)
    assert mesh.submeshes[0].preview_texture_dds_path == direct


def test_imported_sidecar_refreshes_shader_and_glow_without_mutating_original(editor, tmp_path):
    from cdmw.services.mesh_rust_authoring import _mesh_material_presentations

    service, sid = editor
    mesh = service.capture_export_snapshot(sid).mesh
    mesh.submeshes = mesh.submeshes[:1]
    mesh.lod_levels = [mesh.submeshes]
    part = mesh.submeshes[0]
    part.preview_sidecar_shader_family = "SkinnedMeshStandard_Ver2"
    part.preview_native_material_overrides = {
        "emissive_color": [1, 1, 1], "emissive_intensity": 0.0,
        "emission_animation": [0, 0, 0, 0], "roughness": 0.75,
        "native_material_hints": {"emissive_intensity": 0.0},
    }
    path = tmp_path / "colour.dds"
    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(path)
    xml = b'''<Root><SkinnedMeshMaterialWrapper _subMeshName="target0">
    <Material _materialName="SkinnedMeshEmissive_Ver2"><Vector Name="_parameters">
    <MaterialParameterTexture _name="_emissiveIntensityTexture" Index="0"><ResourceReferencePath_ITexture _path="character/texture/colour.dds"/></MaterialParameterTexture>
    <MaterialParameterColor _name="_emissiveColor" _value="#FF0000FF" Index="1"/>
    <MaterialParameterFloat _name="_emissiveIntensity" _value="2.5" Index="2"/>
    </Vector></Material></SkinnedMeshMaterialWrapper></Root>'''
    files = (ReplacementFile("character/model/replacement.pac_xml", xml),
             ReplacementFile("character/texture/colour.dds", path.read_bytes()))
    with prepared_replacement_material_mesh(mesh, files, required=True) as prepared:
        row = _mesh_material_presentations(prepared)[0]
        assert row["shader_family"] == "emissive_v2"
        assert row["emissive_color"] == [1, 0, 0]
        assert row["emissive_intensity"] == 2.5
    assert part.preview_sidecar_shader_family == "SkinnedMeshStandard_Ver2"
    assert part.preview_native_material_overrides["emissive_intensity"] == 0


def test_captured_sidecar_does_not_replace_a_readable_authoritative_texture(editor, tmp_path):
    service, sid = editor
    mesh = service.capture_export_snapshot(sid).mesh
    path = tmp_path / "selected.dds"
    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(path)
    mesh.submeshes[0].preview_texture_dds_path = str(path)
    xml = b'<Root><SkinnedMeshMaterialWrapper _subMeshName="target0"><Material><Vector Name="_parameters"><MaterialParameterTexture _name="_diffuseTexture" Index="0"><ResourceReferencePath_ITexture _path="character/texture/wrong.dds"/></MaterialParameterTexture></Vector></Material></SkinnedMeshMaterialWrapper></Root>'
    files = (ReplacementFile("character/model/replacement.pac_xml", xml), ReplacementFile("character/texture/wrong.dds", path.read_bytes()))
    with prepared_replacement_material_mesh(mesh, files, required=False) as prepared:
        assert prepared.submeshes[0].preview_texture_dds_path == str(path)
        assert not getattr(prepared.submeshes[0], "preview_material_texture_inputs", ())


@pytest.mark.parametrize("fault", ["unreadable-sidecar", "missing-texture", "unmatched-binding"])
@pytest.mark.parametrize("required", [False, True])
def test_incomplete_original_materials_allow_geometry_but_imported_materials_stay_strict(editor, tmp_path, fault, required):
    service, sid = editor
    snapshot = service.capture_export_snapshot(sid)
    target, context, _ = material_fixture(tmp_path, snapshot)
    files = capture_replacement_dependencies(target, context)
    if fault == "missing-texture":
        files = tuple(file for file in files if not file.path.endswith(".dds"))
    elif fault == "unmatched-binding":
        files = tuple(replace(file, data=file.data.replace(b"target", b"other"))
                      if file.path.endswith(".pac_xml") else file for file in files)
    else:
        files = tuple(replace(file, data=b"") if file.path.endswith(".pac_xml") else file for file in files)
    if required:
        with pytest.raises(ValueError, match="not readable text|Missing prepared texture|no prepared texture binding"):
            with prepared_replacement_material_mesh(snapshot.mesh, files, required=True):
                pytest.fail("Incomplete imported materials were accepted")
    else:
        with prepared_replacement_material_mesh(snapshot.mesh, files, required=False) as prepared:
            assert [part.vertices for part in prepared.submeshes] == [part.vertices for part in snapshot.mesh.submeshes]
            assert not any(getattr(part, "preview_material_texture_inputs", ()) for part in prepared.submeshes)


@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("fault", ["empty", "signature", "truncated"])
def test_damaged_captured_dds_is_rejected_without_changing_the_mesh(editor, tmp_path, required, fault):
    service, sid = editor
    snapshot = service.capture_export_snapshot(sid)
    target, context, _ = material_fixture(tmp_path, snapshot)
    files = capture_replacement_dependencies(target, context)
    damaged = next(file for file in files if file.path.endswith("original0.dds"))
    data = {"empty": b"", "signature": b"bad DDS", "truncated": damaged.data[:128]}[fault]
    files = tuple(replace(file, data=data) if file is damaged else file for file in files)
    with pytest.raises(RustMeshProtocolError, match="file limit|not a DDS|missing or truncated"):
        with prepared_replacement_material_mesh(snapshot.mesh, files, required=required):
            pytest.fail("Damaged captured DDS was accepted")
    assert not any(getattr(part, "preview_material_texture_inputs", ()) for part in snapshot.mesh.submeshes)


@pytest.mark.parametrize("has_alternative", [False, True])
def test_invalid_cache_requires_a_readable_alternative_or_captured_texture(editor, tmp_path, has_alternative):
    service, sid = editor
    mesh = service.capture_export_snapshot(sid).mesh
    bad = tmp_path / "bad.dds"
    bad.write_bytes(b"not a DDS")
    mesh.submeshes[0].preview_texture_dds_path = str(bad)
    if has_alternative:
        valid = tmp_path / "valid.dds"
        Image.new("RGBA", (4, 4), (70, 80, 90, 255)).save(valid)
        mesh.submeshes[0].preview_texture_path = str(valid)
        with prepared_replacement_material_mesh(mesh, (), required=False) as prepared:
            assert prepared.submeshes[0].preview_texture_dds_path == ""
            assert prepared.submeshes[0].preview_texture_path == str(valid)
    else:
        with pytest.raises(RustMeshProtocolError, match="not a DDS"):
            with prepared_replacement_material_mesh(mesh, (), required=False):
                pytest.fail("Unrecoverable damaged DDS was accepted")
    assert mesh.submeshes[0].preview_texture_dds_path == str(bad)


def test_cancelled_material_preparation_removes_temporary_dds_without_changing_mesh(editor, tmp_path, monkeypatch):
    service, sid = editor
    snapshot = service.capture_export_snapshot(sid)
    target, context, _ = material_fixture(tmp_path, snapshot)
    files = capture_replacement_dependencies(target, context)
    stop = threading.Event()
    staged = []
    write = Path.write_bytes

    def cancel_after_write(path, data):
        result = write(path, data)
        if path.parent.name.startswith("cdmw-replacement-preview-"):
            staged.append(path)
            stop.set()
        return result

    monkeypatch.setattr(Path, "write_bytes", cancel_after_write)
    with pytest.raises(RuntimeError, match="cancelled"):
        with prepared_replacement_material_mesh(snapshot.mesh, files, required=True, stop_event=stop):
            pytest.fail("Cancelled material preparation completed")
    assert staged and all(not path.parent.exists() for path in staged)
    assert not any(getattr(part, "preview_material_texture_inputs", ()) for part in snapshot.mesh.submeshes)


def test_placeholder_engine_textures_are_skipped_while_real_textures_stay_required(editor, tmp_path):
    service, sid = editor
    mesh = service.capture_export_snapshot(sid).mesh
    mesh.submeshes = [mesh.submeshes[0]]
    mesh.lod_levels = [mesh.submeshes]
    dds = tmp_path / "overlay.dds"
    Image.new("RGBA", (4, 4), (210, 30, 60, 255)).save(dds)

    def sidecar(rows):
        return ReplacementFile(
            "character/model/replacement.pac_xml",
            (
                '<Root><SkinnedMeshMaterialWrapper _subMeshName="target0">'
                '<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">'
                f'<Vector Name="_parameters">{rows}</Vector></Material></SkinnedMeshMaterialWrapper></Root>'
            ).encode(),
        )

    neutral_row = (
        '<MaterialParameterTexture StringItemID="_detailDiffuseMaskR" ItemID="1028073018359806" '
        '_name="_detailDiffuseMaskR" Index="0"><ResourceReferencePath_ITexture Name="_value" '
        '_path="texture/nonetexture0xff888888.dds"/></MaterialParameterTexture>'
    )
    overlay_row = (
        '<MaterialParameterTexture StringItemID="_overlayColorTexture" ItemID="1" '
        '_name="_overlayColorTexture" Index="1"><ResourceReferencePath_ITexture Name="_value" '
        '_path="character/texture/overlay.dds"/></MaterialParameterTexture>'
    )
    overlay_file = ReplacementFile("character/texture/overlay.dds", dds.read_bytes())

    with prepared_replacement_material_mesh(mesh, (sidecar(neutral_row + overlay_row), overlay_file), required=True) as prepared:
        inputs = getattr(prepared.submeshes[0], "preview_material_texture_inputs", ())
        assert [item.parameter_name for item in inputs] == ["_overlayColorTexture"]
        assert all("nonetexture" not in item.source_texture_path.casefold() for item in inputs)

    with pytest.raises(ValueError, match="Missing prepared texture for target0: character/texture/overlay.dds"):
        with prepared_replacement_material_mesh(mesh, (sidecar(neutral_row + overlay_row),), required=True):
            pytest.fail("Missing real prepared texture was accepted")

    with pytest.raises(ValueError, match="Imported material has no prepared texture binding: target0"):
        with prepared_replacement_material_mesh(mesh, (sidecar(neutral_row),), required=True):
            pytest.fail("Placeholder-only material binding was accepted")


def _existing_material_import(tmp_path, snap, *, normal=False, adjacent=False):
    from cdmw.domain.mesh.replacement import ExistingGameMaterialRef
    from tests.test_mesh_editor_replacement_materials import entry
    from tests.test_mesh_existing_materials import _pac_xml_doc

    # Use the real modelproperty layout and a donor outside the target's prepared set.
    target, context, model = material_fixture(tmp_path, snap, shader="SkinnedMeshStandard_Ver2")
    old = next(path for path in context.entries_by_normalized_path if path.endswith(".pac_xml"))
    original = context.entries_by_normalized_path.pop(old)[0]
    path = r"character\model\replacement.pac_xml" if adjacent else "character/modelproperty/replacement.pac_xml"
    xml = entry(tmp_path, path, original.paz_file.read_bytes())
    context.entries_by_normalized_path[xml.path] = context.entries_by_basename[xml.basename] = [xml]
    donor = entry(tmp_path, "character/texture/donor_d.dds", (tmp_path / "color.dds").read_bytes())
    ref = ExistingGameMaterialRef(source_mesh_path="character/model/donor.pac",
                                  sidecar_path="character/modelproperty/donor.pac_xml",
                                  wrapper_name="Donor", shader="SkinnedMeshStandard_Ver2")
    text = _pac_xml_doc([("Donor", ref.shader, donor.path, False)])
    entries = [row[0] for row in context.entries_by_normalized_path.values()]
    if normal:
        path = tmp_path / "donor_n.dds"
        Image.new("RGBA", (4, 4), (120, 134, 255, 255)).save(path)
        normal_map = entry(tmp_path, "character/texture/donor_n.dds", path.read_bytes())
        text = text.replace("</Material>", (
            '<MaterialParameterTexture StringItemID="_normalTexture" _name="normalTexture" Index="1">'
            f'<ResourceReferencePath_ITexture Name="_value" _path="{normal_map.path}"/>'
            '</MaterialParameterTexture></Material>'))
        entries.append(normal_map)
    entries.extend((entry(tmp_path, ref.sidecar_path, text.encode()), donor))
    index = SimpleNamespace(by_path={item.path: [item] for item in entries})
    return target, context, model, ref, text, donor, SimpleNamespace(open=lambda: index)


def _apply_existing(host, key, target, context, model, ref, text, source):
    command(host, "replacement_choose", {"scope": "selected", "part_ids": [key], "source_path": str(model),
                                          "_archive_entry": target, "_archive_dependencies": context})
    command(host, "replacement_pick_existing_material", {
        "token": host.pending_replacement.token, "source_index": 0, "_existing_material": ref,
        "_existing_xml_text": text,
    })
    return command(host, "replacement_apply", {"targets": [key], "materials": "existing",
                                               "_archive_source": source})["state"]


def test_automatic_materials_follow_imported_parts_when_targets_are_swapped(editor, tmp_path):
    service, sid = editor
    target, context, model, *_ = _existing_material_import(tmp_path, service.capture_export_snapshot(sid))
    blue = context.entries_by_normalized_path["character/texture/original1.dds"][0]
    Image.new("RGBA", (4, 4), (20, 50, 210, 255)).save(blue.paz_file)
    model.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\n"
                     "o target1\nf 1/1 2/2 3/3\no target0\nf 1/1 2/2 3/3\n")
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                           tmp_path / "host", process_generation=1)
    try:
        result = command(host, "replacement_choose", {"scope": "entire", "source_path": str(model),
                                                       "_archive_entry": target, "_archive_dependencies": context})
        pending = result["state"]["replacement"]["pending"]
        keys = [row["id"] for row in pending["targets"]]
        rows = pending["materials"]["existing_parts"]
        assert [row["wrapper_name"] for row in rows] == ["target1", "target0"]
        assert [row["dye_status"] for row in rows] == ["dye_limited", "dye_limited"]
        applied = command(host, "replacement_apply", {"materials": "existing", "targets": keys})["state"]
        assert _texture_colors(host, applied) == {0: (20, 50, 210, 255), 1: (20, 190, 90, 255)}
        host.finish(_request(host, "finish_request", 42))
        saved = service.capture_export_snapshot(sid).replacement_state
        assert [part.existing_material.wrapper_name for part in saved.parts] == ["target1", "target0"]
    finally:
        if not host.closed:
            host.cancel()


def test_existing_game_material_survives_finish_draft_next_pass_and_build(editor, tmp_path):
    from cdmw.services.mesh_archive_results import prepare_mesh_archive_result, SOURCE_DEPENDENCY_NOTE
    from cdmw.services.mesh_rust_authoring import prime_rust_mesh_preview_context
    from cdmw.ui.archive_browser.workflow_dependencies import archive_result_dependency_context
    from cdmw.workers.mesh_editor_aux_workers import MeshArchiveMaterialContextWorker
    from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker

    service, sid = editor
    original = service.capture_export_snapshot(sid)
    src = tmp_path / "source"
    src.mkdir()
    target, context, model, ref, text, donor, source = _existing_material_import(src, original, normal=True)
    key = initial_replacement_state(original).parts[0].part_id
    draft = tmp_path / "draft" / "mesh_layers.json"
    service._session(sid).mesh_layer_project_path = draft
    for i, part in enumerate(original.mesh.submeshes):
        part.source_submesh_index = i
        part.preview_texture_dds_path = str(src / f"original{i}.dds")

    with ExitStack() as stack:
        def launch(current, session_id, name, generation, preview=None, **options):
            ctrl = SimpleNamespace(mesh_service=current, active_session_id=session_id)
            if preview is not None:
                prime_rust_mesh_preview_context(ctrl, preview, **options)
            host = RustMeshAuthoringSession.create(ctrl, tmp_path / name, process_generation=generation)
            stack.callback(lambda: host.cancel() if not host.closed else None)
            return host

        def initial_colours(host):
            manifest = json.loads(host.manifest_path.read_text())
            assert _preview_colours(host, manifest["textures"], "normal") == expected_normal
            return _preview_colours(host, manifest["textures"])

        options = dict(target_entry=target, entries_by_basename=context.entries_by_basename)
        first = launch(service, sid, "first", 1, original.mesh, **options)
        applied = _apply_existing(first, key, target, context, model, ref, text, source)
        expected = _texture_colors(first, applied)
        expected_normal = _texture_colors(first, applied, "normal")
        assert expected_normal == {0: (120, 134, 255, 255)}
        assert expected == {0: (210, 30, 60, 255), 1: (20, 190, 90, 255)}
        first.finish(_request(first, "finish_request", 61))
        service.retry_mesh_layer_autosave(sid)
        assert draft.exists()
        accepted = service.capture_export_snapshot(sid)
        assert accepted.replacement_state.parts[0].existing_material == ref
        donor.paz_file.unlink()
        (src / "donor_n.dds").unlink()
        resume = launch(service, sid, "resume", 2, original.mesh, **options)
        assert initial_colours(resume) == expected
        restored, restored_sid = open_editor(stack, original.original_data, original.mesh.path, draft)
        recovered = launch(restored, restored_sid, "recovered", 3)
        assert initial_colours(recovered) == expected

        # A game DDS must be available to another pass, but must never become a mod output.
        worker = MeshDirectOutputWorker(1, restored, restored_sid, target, kind="loose_mod",
                                        output_path=tmp_path / "mod", manager_profile="dmm")
        errors, done = [], []
        worker.error.connect(lambda _, error: errors.append(error))
        worker.completed.connect(lambda _, result: done.append(result))
        worker.run()
        assert done and not errors, errors
        xml = (tmp_path / "mod/character/modelproperty/replacement.pac_xml").read_bytes()
        assert donor.path.encode() in xml and b"original1.dds" in xml
        assert not list((tmp_path / "mod").rglob("*.dds"))
        deps = tuple(replace(row[0], prepared_path=row[0].paz_file)
                     for row in context.entries_by_normalized_path.values())
        result = prepare_mesh_archive_result(service, accepted, target, ((target.identity, deps),), tmp_path / "result")
        following = archive_result_dependency_context(result)
        captured, = following.entries_by_normalized_path[donor.path]
        assert captured.prepared_note == SOURCE_DEPENDENCY_NOTE
        assert captured.prepared_path.read_bytes() == (src / "color.dds").read_bytes()
        main = following.selected_entry
        materials = MeshArchiveMaterialContextWorker(
            2, main, entries_by_normalized_path=following.entries_by_normalized_path,
            entries_by_basename=following.entries_by_basename, native_dependencies=following,
            native_cache_root=tmp_path / "cache")
        resolved = []
        materials.context_resolved.connect(lambda _, value: resolved.append(value))
        materials.error.connect(lambda _, error: errors.append(error))
        materials.run()
        assert resolved and not errors, errors
        inputs = resolved[0]
        if inputs.material_package_lease:
            stack.callback(inputs.material_package_lease.release)
        next_service, next_sid = open_editor(stack, main.prepared_path.read_bytes(), main.path)
        next_host = launch(next_service, next_sid, "next", 4, inputs.preview_model, target_entry=main,
                           material_package_path=inputs.material_package_path, entries_by_basename=following.entries_by_basename)
        assert initial_colours(next_host) == expected


@pytest.mark.parametrize("adjacent", [False, True])
def test_existing_game_material_legacy_draft_recovers_on_prepare(editor, tmp_path, monkeypatch, adjacent):
    from cdmw.ui.mesh_editor import replacement_flow
    from tests.test_mesh_rust_editor_selection import _tab, _dispose

    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, donor, source = _existing_material_import(tmp_path, original, adjacent=adjacent)
    key = initial_replacement_state(original).parts[0].part_id
    draft = tmp_path / "draft" / "mesh_layers.json"
    with ExitStack() as stack:
        first = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                                 tmp_path / "first", process_generation=1)
        stack.callback(first.cancel)
        _apply_existing(first, key, target, context, model, ref, text, None)
        shadow = first.shadow_service._session(first.shadow_session_id)
        assert not shadow.replacement_state.existing_material_textures
        shadow.mesh_layer_project_path = draft
        first.shadow_service.retry_mesh_layer_autosave(first.shadow_session_id)
        loaded, session_id = open_editor(stack, original.original_data, original.mesh.path, draft)
        ctrl = SimpleNamespace(mesh_service=loaded, active_session_id=session_id)
        opened = []
        def open_source():
            opened.append(True)
            return source.open()
        monkeypatch.setattr(replacement_flow, "_resident_archive_source", lambda _: SimpleNamespace(open=open_source))
        tab = _tab(tmp_path)
        stack.callback(_dispose, tab)
        tab._prime_rust_preview_material_context(ctrl)
        assert not opened
        host = RustMeshAuthoringSession.create(ctrl, tmp_path / "legacy", process_generation=2)
        stack.callback(host.cancel)
        assert opened == [True]
        assert _texture_colors(host, host.state_payload())[0] == (210, 30, 60, 255)
        assert not loaded._session(session_id).replacement_state.existing_material_textures


def test_existing_game_material_shared_maps_and_partial_restore(editor, tmp_path):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, donor, source = _existing_material_import(tmp_path, original)
    for mesh in (service._session(sid).base_mesh, service.working_mesh(sid, clone=False)):
        for i, part in enumerate(mesh.submeshes):
            part.preview_texture_dds_path = str(tmp_path / f"original{i}.dds")
    keys = [part.part_id for part in initial_replacement_state(original).parts]
    green, red = (20, 190, 90, 255), (210, 30, 60, 255)
    host = RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                           tmp_path / "shared", process_generation=1)
    try:
        shadow = host.shadow_service._session(host.shadow_session_id)
        _apply_existing(host, keys[0], target, context, model, ref, text, source)
        command(host, "replacement_choose", {"scope": "selected", "part_ids": [keys[1]], "source_path": str(model),
                                              "_archive_entry": target, "_archive_dependencies": context})
        mixed = command(host, "replacement_apply", {"targets": [keys[1]], "materials": "imported"})
        assert _texture_colors(host, mixed["state"])[0] == red
        assert any(f.path.endswith(".dds") for f in shadow.replacement_state.companion_files)
        _apply_existing(host, keys[1], target, context, model, ref, text, source)
        assert not any(f.path.endswith(".dds") for f in shadow.replacement_state.companion_files)
        texture, = shadow.replacement_state.existing_material_textures
        assert texture.path == donor.path
        assert _texture_colors(host, host.state_payload()) == {0: red, 1: red}
        for index, key in enumerate(keys):
            command(host, "replacement_choose", {"scope": "selected", "part_ids": [key], "source_path": str(model),
                                                  "_archive_entry": target, "_archive_dependencies": context})
            result = command(host, "replacement_apply", {"targets": [key], "materials": "original"})
            expected = {0: green, 1: red if index == 0 else green}
            assert _texture_colors(host, result["state"]) == expected
            current = shadow.replacement_state
            if index == 0:
                assert current.existing_material_textures == (texture,)
                xml, = current.companion_files
                assert b"original0.dds" in xml.data and donor.path.encode() in xml.data
                assert b"original1.dds" not in xml.data
            else:
                assert not current.existing_material_textures and not current.companion_files
            assert _texture_colors(host, command(host, "undo")["state"])[index] == red
            assert _texture_colors(host, command(host, "redo")["state"]) == expected
    finally:
        host.cancel()


def test_existing_game_material_twenty_slots_share_preview_budget_and_cancel(tmp_path, monkeypatch):
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, MeshReplacementState, ReplacementPart
    from cdmw.services import mesh_replacement_draft
    from cdmw.services.mesh_existing_materials import capture_existing_material_textures
    from tests.test_mesh_editor_replacement_materials import entry
    from tests.test_mesh_existing_materials import _pac_xml_doc

    # Several different wrappers may share the same maps. Declare the normal
    # first to check that a tight preview budget still retains the base colour.
    parts = tuple(ReplacementPart(f"slot{i}", i, material_choice="existing") for i in range(20))
    mesh = SimpleNamespace(submeshes=[
        SimpleNamespace(name=p.part_id, material="", **{PART_ID_ATTRIBUTE: p.part_id}) for p in parts
    ])
    base = "character/texture/shared_d.dds"
    normal = "character/texture/shared_n.dds"
    text = _pac_xml_doc([(p.part_id, "SkinnedMeshStandard_Ver2", normal, False) for p in parts])
    text = text.replace("diffuseTexture", "normalTexture").replace("</Material>", (
        '<MaterialParameterTexture _name="_diffuseTexture" Index="1">'
        f'<ResourceReferencePath_ITexture _path="texture/{base}"/></MaterialParameterTexture></Material>'))
    sidecar = ReplacementFile("character/modelproperty/chest.pac_xml", text.encode())
    state = MeshReplacementState("character/model/chest.pac", "0" * 64, parts, companion_files=(sidecar,))
    dds = tmp_path / "source.dds"
    Image.new("RGBA", (4, 4), (210, 30, 60, 255)).save(dds)
    data = dds.read_bytes()
    by_path = {path: [entry(tmp_path, path, data)] for path in (base, normal)}
    source = SimpleNamespace(open=lambda: SimpleNamespace(by_path=by_path))
    full = capture_existing_material_textures(mesh, state, source)
    assert [f.path for f in full.existing_material_textures] == [base, normal]
    monkeypatch.setattr(mesh_replacement_draft, "MAX_REPLACEMENT_BYTES", len(sidecar.data) + len(data))
    limited = capture_existing_material_textures(mesh, state, source)
    assert [f.path for f in limited.existing_material_textures] == [base]
    offline = capture_existing_material_textures(mesh, full, None)
    assert offline.existing_material_textures == limited.existing_material_textures
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(RunCancelled):
        capture_existing_material_textures(mesh, state, source, cancelled)
    assert not state.existing_material_textures and state.companion_files == (sidecar,)
