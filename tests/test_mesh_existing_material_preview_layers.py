"""A part drawn with another game material shows that material's tint, dye and layers."""

from contextlib import ExitStack
import copy
import dataclasses
import json
from pathlib import Path
import re
import threading
from types import SimpleNamespace

from PIL import Image
import pytest

from cdmw.domain.cancellation import RunCancelled
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.rendering import native_preview_core
from cdmw.services import mesh_rust_replacement_materials as replacement_materials
from cdmw.services.mesh_existing_materials import capture_existing_material_textures
from cdmw.services.mesh_replacement_import import initial_replacement_state
from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
from tests.test_mesh_editor_replacement import editor
from tests.test_mesh_editor_replacement_sequences import open_editor
from tests.test_mesh_replacement_material_recovery import _apply_existing, _existing_material_import, _texture_colors
from tests.test_mesh_rust_authoring_exact_output import _request
from tests.test_mesh_rust_replacement import command

DETAIL = "character/texture/cd_texturelayer_003_0101.dds"
DONOR_TINT = "#336699ff"


class FakePreviewCore:
    """Answers a job from its prepared files, as the native helper reads them."""

    def __init__(self, root):
        self.root, self.jobs, self.conserved = root, [], True

    def __call__(self, entry, *, dependency_entries, dependency_entries_complete, stop_event, **_kwargs):
        assert dependency_entries_complete, "The helper ignores prepared files of an incomplete list"
        files = {item.path.replace("\\", "/").casefold(): item for item in dependency_entries}
        self.jobs.append(files)
        sidecar = next(item for path, item in files.items() if path.endswith(".pac_xml")).prepared_path.read_text()
        parts = parse_mesh(entry.prepared_path.read_bytes(), entry.path).submeshes
        batches, missing = [], not self.conserved
        for index, part in enumerate(parts):
            wrapper = re.search(rf'_subMeshName="{part.name}">.*?</SkinnedMeshMaterialWrapper>', sidecar, re.S).group()
            layers = []
            for path in re.findall(r'_path="([^"]+\.dds)"', wrapper):
                source = files.get(path)
                missing |= source is None
                tint = re.search(r'_name="_tintColorR" _value="#(\w{6})', wrapper)
                layers.append({
                    "owner_wrapper_item_id": f"wrapper-{index}", "material_wrapper_index": index,
                    "layer_role": "detail" if layers else "base", "mask_channel": "r", "mask_parameter": "",
                    "source_parameter": "_detailDiffuseMaskR" if layers else "_baseColorTexture",
                    "diffuse_source": str(source.prepared_path) if source else "", "diffuse_archive_path": path,
                    "weight": 1.0, "tint": [1.0, 1.0, 1.0, 1.0] if tint is None or not layers else [
                        *(int(tint[1][i:i + 2], 16) / 255 for i in (0, 2, 4)), 1.0],
                })
            batches.append({
                "index": index, "material_name": part.material, "material_layers": layers,
                "editor_identity": {"source_submesh_index": index, "source_local_submesh_index": index,
                                    "source_component_index": 0},
                "dds_textures": {"base": {"slot": "base", "source_path": layers[0]["diffuse_source"],
                                          "semantic_type": "albedo", "shader_family": "standard_v2"}},
                "material_category": "metal", "shader_family": "standard_v2", "normal_y_policy": "preserve",
                "alpha_mode": "opaque", "roughness": 0.4, "metalness": 0.8, "base_color": [1.0, 1.0, 1.0],
            })
        package = self.root / f"job-{len(self.jobs)}" / "package"
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(json.dumps({
            "schema_version": 8, "material_semantics_version": 10, "material_graph_version": 5,
            "material_conservation": {
                "schema_version": 1, "declared_parameter_count": 3, "transported_parameter_count": 3,
                "resolved_texture_count": 0, "unresolved_texture_count": 0, "conserved": not missing,
                "findings": [], "parameters": []},
            "source_path": entry.path, "format": "pac", "normalization_center": [0.0, 0.0, 0.0],
            "normalization_scale": 1.0, "batches": batches,
        }))
        return SimpleNamespace(succeeded=True, package_path=str(package))


@pytest.fixture
def preview_core(tmp_path, monkeypatch):
    core = FakePreviewCore(tmp_path / "jobs")
    monkeypatch.setattr(native_preview_core, "find_native_preview_core_binary", lambda: Path("cdmw-preview-core.exe"))
    monkeypatch.setattr(native_preview_core, "run_native_preview_core_preview_job", core)
    return core


def _layered_import(root, snapshot):
    """A donor whose colour comes from a tinted detail layer that many game materials share."""
    from tests.test_mesh_editor_replacement_materials import entry

    root.mkdir()
    target, context, model, ref, text, donor, source = _existing_material_import(root, snapshot)
    Image.new("RGBA", (4, 4), (90, 90, 90, 255)).save(root / "detail.dds")
    text = text.replace("</Material>", (
        '<MaterialParameterTexture StringItemID="_detailDiffuseMaskR" ItemID="8" _name="_detailDiffuseMaskR" Index="1">'
        f'<ResourceReferencePath_ITexture Name="_value" _path="{DETAIL}"/></MaterialParameterTexture>'
        f'<MaterialParameterColor StringItemID="_tintColorR" ItemID="9" _name="_tintColorR" _value="{DONOR_TINT}" Index="2"/>'
        "</Vector></Material>"))
    text = re.sub(r"(<Material Name=[^>]*>)", r'\1<Vector Name="_parameters">', text)
    index = source.open()
    index.by_path[DETAIL] = [entry(root, DETAIL, (root / "detail.dds").read_bytes())]
    return target, context, model, ref, text, source


def _host(service, sid, root, generation=1):
    return RustMeshAuthoringSession.create(SimpleNamespace(mesh_service=service, active_session_id=sid),
                                           root, process_generation=generation)


def _payload(host, state):
    return host.archive_refit_material_cache[state["archive_refit_materials"]["key"]]


def _tints(payload):
    return {row["material_index"]: [[round(v * 255) for v in layer["tint"][:3]] for layer in row["layers"]]
            for row in (payload["preview_core_material_graph"] or {"materials": ()})["materials"]}


def _resources(payload):
    files = [row["file"] for row in payload["textures"]]
    files += [layer[role] for row in payload["preview_core_material_graph"]["materials"] for layer in row["layers"]
              for role in ("diffuse", "normal", "material", "height", "mask", "detail_mask") if layer.get(role)]
    return files


def test_the_picked_material_keeps_its_tint_and_layers_on_apply_and_in_a_reopened_draft(
    editor, tmp_path, preview_core,
):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    keys = [part.part_id for part in initial_replacement_state(original).parts]
    draft = tmp_path / "draft" / "mesh_layers.json"
    service._session(sid).mesh_layer_project_path = draft
    expected = {0: [[255, 255, 255], [0x33, 0x66, 0x99]]}
    with ExitStack() as stack:
        host = _host(service, sid, tmp_path / "first")
        stack.callback(lambda: host.cancel() if not host.closed else None)
        applied = _apply_existing(host, keys[0], target, context, model, ref, text, source)
        payload = _payload(host, applied)
        assert _tints(payload) == expected
        # The job saw the transplanted wrapper and the shared detail map.
        files = preview_core.jobs[-1]
        assert files[DETAIL].prepared_path.is_file()
        assert DONOR_TINT in files["character/modelproperty/replacement.pac_xml"].prepared_path.read_text()
        # What the editor checks before it draws a graph.
        graph, (row,) = payload["preview_core_material_graph"], payload["preview_core_material_graph"]["materials"]
        presentation = next(item for item in payload["material_presentations"]
                            if (item["lod_index"], item["material_index"]) == (0, 0))
        assert row["material_slot_index"] == presentation["material_slot_index"]
        assert row["material_name"] == host.shadow_service._session(host.shadow_session_id).working_mesh.submeshes[0].material
        resources = {file["sha256"].upper(): file["byte_length"] for file in _resources(payload)}
        assert (graph["unique_resource_count"], graph["unique_resource_bytes"]) == (len(resources), sum(resources.values()))
        assert all((host.root / file["path"]).is_file() for file in _resources(payload))
        assert payload["material_contract"]["graph_version"] == graph["graph_version"]
        assert payload["material_contract"]["conservation"]["conserved"] is True

        # A second part joins the first, each with its own row.
        second = _apply_existing(host, keys[1], target, context, model, ref, text, source)
        assert _tints(_payload(host, second)) == {0: expected[0], 1: expected[0]}

        host.finish(_request(host, "finish_request", 71))
        service.retry_mesh_layer_autosave(sid)
        restored, restored_sid = open_editor(stack, original.original_data, original.mesh.path, draft)
        reopened = _host(restored, restored_sid, tmp_path / "again", 2)
        stack.callback(lambda: reopened.cancel() if not reopened.closed else None)
        assert _tints(_payload(reopened, reopened.state_payload())) == {0: expected[0], 1: expected[0]}


def test_imported_materials_on_another_part_keep_the_picked_materials_layers(editor, tmp_path, preview_core):
    """Imported Materials names the game's own grey map, which no file of the edit holds."""
    from tests.test_mesh_editor_replacement_materials import entry

    grey = "texture/nonetexture0xff888888.dds"
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    Image.new("RGBA", (2, 2), (128, 128, 128, 255)).save(tmp_path / "grey.dds")
    source.open().by_path[grey] = [entry(tmp_path / "source", grey, (tmp_path / "grey.dds").read_bytes())]
    keys = [part.part_id for part in initial_replacement_state(original).parts]
    host = _host(service, sid, tmp_path / "host")
    try:
        _apply_existing(host, keys[0], target, context, model, ref, text, source)
        shadow = host.shadow_service._session(host.shadow_session_id)
        state = shadow.replacement_state
        sidecar = next(file for file in state.companion_files if file.path.endswith(".pac_xml"))
        other = re.search(rb'_subMeshName="target1">.*?</SkinnedMeshMaterialWrapper>', sidecar.data, re.S)
        named = re.sub(rb'_path="[^"]+\.dds"', b'_path="%s"' % grey.encode(), other.group())
        assert named != other.group()
        edited = dataclasses.replace(sidecar, data=sidecar.data.replace(other.group(), named))
        state = dataclasses.replace(state, companion_files=tuple(
            edited if file is sidecar else file for file in state.companion_files))
        state = capture_existing_material_textures(shadow.working_mesh, state, source)
        assert grey in {file.path for file in state.existing_material_textures}
        key = replacement_materials.stage_replacement_materials(host, shadow.working_mesh, state)
        assert _tints(host.archive_refit_material_cache[key])[0] == [[255, 255, 255], [0x33, 0x66, 0x99]]
    finally:
        host.cancel()


def test_the_picked_material_joins_the_layers_of_untouched_parts(editor, tmp_path, preview_core):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    host = _host(service, sid, tmp_path / "host")
    try:
        first = _apply_existing(host, initial_replacement_state(original).parts[0].part_id,
                                target, context, model, ref, text, source)
        key, alone = first["archive_refit_materials"]["key"], _payload(host, first)
        # Prepare the same edit again for a mesh whose other part opened with layers of its own.
        base = host.archive_refit_material_cache["base"]
        base["preview_core_material_graph"] = copy.deepcopy(alone["preview_core_material_graph"])
        base["preview_core_material_graph"]["materials"][0].update(material_index=1)
        base["material_contract"] = copy.deepcopy(alone["material_contract"])
        before = copy.deepcopy(base)
        del host.archive_refit_material_cache[key], host.archive_refit_material_references[key]
        shadow = host.shadow_service._session(host.shadow_session_id)
        assert replacement_materials.stage_replacement_materials(host, shadow.working_mesh, shadow.replacement_state) == key
        payload = host.archive_refit_material_cache[key]
        graph = payload["preview_core_material_graph"]
        assert sorted(row["material_index"] for row in graph["materials"]) == [0, 1]
        resources = {file["sha256"].upper(): file["byte_length"] for file in _resources(payload)}
        assert (graph["unique_resource_count"], graph["unique_resource_bytes"]) == (len(resources), sum(resources.values()))
        assert graph["copied_resource_count"] <= graph["unique_resource_count"]
        report = payload["material_contract"]["conservation"]
        assert report == {"conserved": True, "declared_parameter_count": 6, "transported_parameter_count": 6}
        assert base == before
    finally:
        host.cancel()


def test_colour_and_glow_edits_start_from_the_picked_material(editor, tmp_path, preview_core, monkeypatch):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    key = initial_replacement_state(original).parts[0].part_id
    host = _host(service, sid, tmp_path / "host")
    try:
        _apply_existing(host, key, target, context, model, ref, text, source)
        archive = {"part_ids": [key], "_archive_entry": target, "_archive_dependencies": context}
        state = command(host, "replacement_material_colours", {**archive, "colours": {"_tintColorR": "#FF0000"}})["state"]
        assert _tints(_payload(host, state))[0][1] == [255, 0, 0]

        # Glow composes the part's maps again: from the picked wrapper, not from the imported model.
        sources, _owner = next(iter(host.existing_material_sources.values()))
        seen = []
        bake = replacement_materials._bake_edited_native_layers
        monkeypatch.setattr(replacement_materials, "_bake_edited_native_layers",
                            lambda *args, **kwargs: (seen.append(kwargs["sources"]), bake(*args, **kwargs))[1])
        from cdmw.domain.mesh.emission import EmissionChoice
        command(host, "replacement_emission", {**archive, "emission": EmissionChoice((1.0, 0.2, 0.1)).to_dict()})
        assert seen == [sources]
        part = replacement_materials._part_with_material(
            host.shadow_service._session(host.shadow_session_id).working_mesh.submeshes[0], sources[0])
        assert Path(part.preview_texture_dds_path).is_file()
        assert Path(part.preview_texture_dds_path).read_bytes() == (tmp_path / "source" / "color.dds").read_bytes()
    finally:
        host.cancel()


@pytest.mark.parametrize("fault", ["missing helper", "incomplete graph", "helper error"])
def test_without_a_complete_graph_the_picked_material_shows_its_plain_textures(
    editor, tmp_path, preview_core, monkeypatch, fault,
):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    if fault == "missing helper":
        monkeypatch.setattr(native_preview_core, "find_native_preview_core_binary", lambda: None)
    elif fault == "incomplete graph":
        preview_core.conserved = False
    else:
        def fail(*_args, **_kwargs):
            raise OSError("helper stopped")
        monkeypatch.setattr(native_preview_core, "run_native_preview_core_preview_job", fail)
    host = _host(service, sid, tmp_path / "host")
    try:
        applied = _apply_existing(host, initial_replacement_state(original).parts[0].part_id,
                                  target, context, model, ref, text, source)
        assert _texture_colors(host, applied)[0] == (210, 30, 60, 255)
        assert not _payload(host, applied)["preview_core_material_graph"]
        assert not host.existing_material_sources
    finally:
        host.cancel()


def test_cancelling_the_job_stops_the_preview(editor, tmp_path, preview_core, monkeypatch):
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    host = _host(service, sid, tmp_path / "host")
    folders = []

    def cancel(entry, **_kwargs):
        folders.append(entry.prepared_path.parent)
        raise RunCancelled("stopped")

    try:
        _apply_existing(host, initial_replacement_state(original).parts[0].part_id,
                        target, context, model, ref, text, source)
        monkeypatch.setattr(native_preview_core, "run_native_preview_core_preview_job", cancel)
        state = host.shadow_service._session(host.shadow_session_id).replacement_state
        with pytest.raises(RunCancelled):
            replacement_materials._native_existing_materials(host, state, threading.Event())
        assert folders and not folders[0].exists()
    finally:
        host.cancel()


def _picked_state(editor, tmp_path, **edit):
    """The state of a part whose picked material needs a bake, with a material edit on it."""
    service, sid = editor
    original = service.capture_export_snapshot(sid)
    target, context, model, ref, text, source = _layered_import(tmp_path / "source", original)
    host = _host(service, sid, tmp_path / "host")
    try:
        _apply_existing(host, initial_replacement_state(original).parts[0].part_id,
                        target, context, model, ref, text, source)
        state = host.shadow_service._session(host.shadow_session_id).replacement_state
    finally:
        host.cancel()
    donors = {file.path: file.data for file in state.existing_material_textures}
    assert set(donors) == {DETAIL, "character/texture/donor_d.dds"}
    parts = (dataclasses.replace(state.parts[0], **edit), *state.parts[1:])
    return dataclasses.replace(state, parts=parts), parse_mesh(original.original_data, state.target_path), donors


@pytest.mark.parametrize("choice", ["translucency", "glow", "glass"])
def test_material_edits_bake_from_the_picked_materials_textures(editor, tmp_path, preview_core, monkeypatch, choice):
    from cdmw.domain.mesh.emission import EmissionChoice
    from cdmw.domain.mesh.shader_controls import ShaderControls
    from cdmw.services import new_item_template_materials
    from cdmw.services.mesh_emission import build_emission_files
    from cdmw.services.mesh_shader_controls import build_shader_control_files
    from cdmw.services.mesh_translucency import build_translucency_files

    edit, build = {
        "translucency": ({"translucency": (0.5, 0.5)}, build_translucency_files),
        "glow": ({"emission": EmissionChoice((1.0, 0.2, 0.1))}, build_emission_files),
        "glass": ({"shader_controls": ShaderControls("SkinnedMeshTranslucent")}, build_shader_control_files),
    }[choice]
    state, original, donors = _picked_state(editor, tmp_path, **edit)
    if choice == "glow":
        # Glow bakes skin materials only.
        state = dataclasses.replace(state, companion_files=tuple(
            dataclasses.replace(file, data=file.data.replace(b"SkinnedMeshStandard_Ver2", b"SkinnedMeshSkin_Ver2"))
            for file in state.companion_files))
    read = []

    def bake(_row, _bindings, payloads, *_args):
        read.append(dict(payloads))
        return {"base": b"DDS baked"}

    monkeypatch.setattr(new_item_template_materials, "_bake_material_maps", bake)
    monkeypatch.setattr(new_item_template_materials, "_BAKE_CACHE", type(new_item_template_materials._BAKE_CACHE)())
    files = {file.path: file.data for file in build(state, original, state.companion_files)}
    assert read == [donors]
    # The mod gets the edit's own copy, never the game's shared textures.
    assert b"DDS baked" in files.values()
    assert not donors.keys() & files.keys()
    # Without the donor's textures the edit still says what is missing.
    with pytest.raises(ValueError, match="missing texture"):
        build(dataclasses.replace(state, existing_material_textures=()), original, state.companion_files)


def test_shader_masks_come_from_the_picked_material(editor, tmp_path, preview_core):
    from cdmw.domain.mesh.shader_controls import ShaderControls, family_for
    from cdmw.services.mesh_shader_controls import _capture_control_textures

    shader = "SkinnedMeshAnisotropy"
    state, original, _donors = _picked_state(editor, tmp_path, shader_controls=ShaderControls(shader))
    sidecar = next(file for file in state.companion_files if file.path.endswith(".pac_xml"))
    prepared = (dataclasses.replace(sidecar, data=sidecar.data.replace(
        b'_name="diffuseTexture"', f'_name="{family_for(shader).mask}"'.encode())),)
    assert _capture_control_textures(state, original, prepared, None, None).dependencies == state.dependencies
    with pytest.raises(ValueError, match="shader mask is unavailable"):
        _capture_control_textures(dataclasses.replace(state, existing_material_textures=()),
                                  original, prepared, None, None)
