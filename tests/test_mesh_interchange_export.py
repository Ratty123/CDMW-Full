"""Regression checks for the current editor's external mesh export."""
import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from cdmw.models import RunCancelled
from cdmw.services.mesh_interchange_export import export_editable_mesh
from cdmw.services.mesh_export_readback import readback_editable_package_metadata
from cdmw.services.mesh_service import MeshService
from cdmw.workers.mesh_editor_workers import MeshEditablePackageExportWorker
from tests.test_mesh_interchange_authoring import authored_mesh, glb_document


@pytest.fixture
def source(tmp_path):
    service = MeshService()
    view = service.open_edit_session(authored_mesh(tmp_path / "source"), session_id="export-regression", mode="edit")
    try:
        yield service, view.session_id
    finally:
        service.close_edit_session(view.session_id)


def test_skinned_legacy_package_exports_all_formats_and_verified_weights(source, tmp_path):
    service, session_id = source
    errors, completed = [], []
    worker = MeshEditablePackageExportWorker(1, service, session_id, tmp_path / "package")
    worker.error.connect(lambda _request, message: errors.append(message))
    worker.completed.connect(lambda _request, result, _elapsed: completed.append(result))
    worker.run()
    assert errors == []
    assert len(completed) == 1
    package = tmp_path / "package"
    assert all((package / f"mesh.{suffix}").is_file() for suffix in ("glb", "fbx", "obj"))
    assert glb_document(package / "mesh.glb")["skins"]
    assert b"Cluster" in (package / "mesh.fbx").read_bytes()
    assert completed[0]["export_snapshot"]["output_reparse"]["status"] == "passed"


@pytest.mark.parametrize("format_name", ["glb", "fbx", "obj"])
def test_one_format_export_does_not_invoke_other_writers(source, tmp_path, format_name):
    service, session_id = source
    from contextlib import ExitStack
    with ExitStack() as stack:
        for other in {"glb", "fbx", "obj"} - {format_name}:
            stack.enter_context(patch(f"cdmw.services.mesh_interchange_export.export_{other}", side_effect=AssertionError("wrong writer")))
        result = export_editable_mesh(service, session_id, tmp_path / "out", name="outfit", formats=(format_name,))
    assert result["mesh_path"].name == f"outfit.{format_name}"
    assert result["metadata_path"].is_file()
    assert not any((tmp_path / "out" / f"outfit.{other}").exists() for other in {"glb", "fbx", "obj"} - {format_name})


@pytest.mark.parametrize("format_name", ["glb", "fbx", "obj"])
def test_metadata_checker_still_rejects_unproven_edit_permissions(source, tmp_path, format_name):
    service, session_id = source
    result = export_editable_mesh(service, session_id, tmp_path / "out", formats=(format_name,))
    path = result["metadata_path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["allowed_edit_operations"].append("arbitrary_topology_changes")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RuntimeError, match="allowed_edit_operations"):
        readback_editable_package_metadata(path.parent, "mesh", service.capture_export_snapshot(session_id).mesh, formats=(format_name,))


def test_failed_or_cancelled_export_preserves_existing_files(source, tmp_path):
    service, session_id = source
    output = tmp_path / "out"
    output.mkdir()
    existing = output / "mesh.glb"
    existing.write_bytes(b"previous export")
    stop = threading.Event()
    stop.set()
    with pytest.raises(RunCancelled):
        export_editable_mesh(service, session_id, output, formats=("glb",), stop_event=stop)
    with patch("cdmw.services.mesh_interchange_export._package_reparse_report", side_effect=RuntimeError("readback failed")):
        with pytest.raises(RuntimeError, match="readback failed"):
            export_editable_mesh(service, session_id, output, formats=("glb",))
    assert list(output.iterdir()) == [existing]
    assert existing.read_bytes() == b"previous export"
    assert not list(tmp_path.glob(".out.export-*"))


@pytest.mark.parametrize("format_name", ["glb", "fbx", "obj"])
def test_rust_export_worker_uses_edited_shadow_without_committing(source, tmp_path, format_name):
    from types import SimpleNamespace
    from PIL import Image
    from cdmw.domain.mesh import MeshEditCommand, MeshEditSelection
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from cdmw.workers.mesh_rust_editor_workers import MeshRustProtocolWorker
    from tests.test_mesh_rust_authoring import _request
    service, session_id = source
    Image.new("RGBA", (256, 1024), (60, 55, 50, 255)).save(tmp_path / "source" / "baseColorTexture.png")
    session = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=service, active_session_id=session_id),
        tmp_path / "rust-session", process_generation=1,
    )
    try:
        shadow = session.shadow_service
        shadow.configure_output_policy(session.shadow_session_id, "free_edit_rebuild", output_destination=str(tmp_path / "free-edit"))
        shadow.apply_command(session.shadow_session_id, MeshEditCommand(
            action="transform", selection=MeshEditSelection.from_maps(vertices_by_submesh={0: (0,)}), params={"translate": (0.25, 0.0, 0.0)},
        ))
        before = shadow.session_view(session.shadow_session_id)
        request = _request(session, "command_request", 1)
        request.update(command="export_mesh", arguments={
            "format": format_name, "path": str(tmp_path / "out" / f"edited.{format_name}"),
            "texture_max_dimension": 512,
        })
        worker = MeshRustProtocolWorker(1, session, request)
        completed, errors = [], []
        worker.completed.connect(lambda *args: completed.append(args))
        worker.error.connect(lambda *args: errors.append(args))
        worker.run()
        assert errors == []
        assert len(completed) == 1
        assert shadow.session_view(session.shadow_session_id).revision == before.revision
        assert service.session_view(session_id).revision == 0
        assert service.working_mesh(session_id).submeshes[0].vertices[0][0] == 0
        path = tmp_path / "out" / f"edited.{format_name}"
        with Image.open(next((path.parent / "textures").glob("baseColorTexture-*.png"))) as texture:
            assert texture.size == (128, 512)
        from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar
        if format_name == "glb":
            assert import_glb_with_sidecar(path).submeshes[0].vertices[0][0] == pytest.approx(0.25)
        from cdmw.services.mesh_rust_authoring import _editable_package_mesh_path
        assert _editable_package_mesh_path(path.parent) == path
    finally:
        session.cancel()


def test_export_rejects_unsupported_format_before_writing(source, tmp_path):
    service, session_id = source
    with pytest.raises(ValueError, match="GLB, FBX and OBJ"):
        export_editable_mesh(service, session_id, tmp_path / "out", formats=("gltf",))
    assert not (tmp_path / "out").exists()


def test_free_edit_return_keeps_glb_material_and_uv_changes_through_history_and_finish(source, tmp_path):
    from types import SimpleNamespace
    from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar
    from cdmw.services.mesh_rust_authoring import RustMeshAuthoringSession
    from tests.test_mesh_rust_authoring import _request

    service, sid = source
    host = RustMeshAuthoringSession.create(
        SimpleNamespace(mesh_service=service, active_session_id=sid), tmp_path / "session", process_generation=1,
    )
    shadow = host.shadow_service
    shadow_id = host.shadow_session_id

    def command(number, name, **args):
        message = _request(host, "command_request", number)
        message.update(command=name, arguments=args)
        host.run_command(message)

    def channels(mesh):
        part = mesh.submeshes[0]
        material = part.interchange_material
        return (part.vertices[0][0], part.uvs[0][0], part.uv_sets[1][0][0],
                material["pbrMetallicRoughness"]["metallicFactor"],
                material["textures"]["baseColorTexture"].get("texCoord", 0))

    try:
        shadow.configure_output_policy(shadow_id, "free_edit_rebuild", output_destination=str(tmp_path / "free"))
        first = tmp_path / "first" / "edited.glb"
        command(1, "export_mesh", format="glb", path=str(first))
        # Simulate another editor saving the GLB alone. Keep the original companion.
        external = authored_mesh(tmp_path / "external")
        part = external.submeshes[0]
        part.vertices[0] = (0.0875, 0, 0)
        part.uvs[0] = (0.3, 0.2)
        part.uv_sets[1][0] = (0.6, 0.3)
        part.interchange_material["pbrMetallicRoughness"]["metallicFactor"] = 0.24
        part.interchange_material["textures"]["baseColorTexture"]["texCoord"] = 1
        first.write_bytes(Path(export_glb(external, tmp_path / "external")[0]).read_bytes())
        expected = pytest.approx((0.0875, 0.3, 0.6, 0.24, 1))
        assert channels(import_glb_with_sidecar(first)) == expected
        command(2, "import_editable_package", path=str(first))
        assert channels(shadow.working_mesh(shadow_id)) == expected
        command(3, "undo")
        assert channels(shadow.working_mesh(shadow_id)) == pytest.approx((0, 0.1, 0.2, 0.72, 0))
        command(4, "redo")
        second = tmp_path / "second" / "edited.glb"
        command(5, "export_mesh", format="glb", path=str(second))
        assert channels(import_glb_with_sidecar(second)) == expected
        host.finish(_request(host, "finish_request", 6))
        assert channels(service.working_mesh(sid)) == expected
    finally:
        host.cancel()


@pytest.mark.parametrize("painted", [False, True])
def test_free_edit_reimport_recovers_untouched_capped_image_and_packs_opacity_once(source, tmp_path, painted):
    from PIL import Image
    from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar

    service, sid = source
    service.configure_output_policy(sid, "free_edit_rebuild", output_destination=str(tmp_path / "free"))
    mesh = service.working_mesh(sid)
    textures = mesh.submeshes[0].interchange_material["textures"]
    Image.new("RGBA", (1024, 512), (20, 40, 60, 180)).save(textures["baseColorTexture"]["path"])
    textures["opacityTexture"] = dict(textures["metallicRoughnessTexture"])
    path = export_glb(mesh, tmp_path / "first", texture_max_dimension=512)[0]
    if painted:
        external = authored_mesh(tmp_path / "external")
        image = external.submeshes[0].interchange_material["textures"]["baseColorTexture"]["path"]
        Image.new("RGBA", (512, 256), (255, 0, 0, 91)).save(image)
        Path(path).write_bytes(Path(export_glb(external, tmp_path / "external")[0]).read_bytes())
    service.replace_working_mesh(sid, import_glb_with_sidecar(path))
    exported = export_editable_mesh(service, sid, tmp_path / "second", formats=("glb",))
    result = import_glb_with_sidecar(exported["mesh_path"]).submeshes[0]
    with Image.open(result.interchange_material["textures"]["baseColorTexture"]["path"]) as image:
        assert image.size == ((512, 256) if painted else (1024, 512))
        assert image.getpixel((0, 0)) == ((255, 0, 0, 91) if painted else (20, 40, 60, 180 * 180 // 255))


def test_free_edit_return_aligns_reordered_rows_and_recovers_omitted_uvs_and_bindings(source, tmp_path):
    from cdmw.modding.mesh_glb_interchange import _attach_glb_sidecar, _load_glb_roundtrip_sidecar
    from cdmw.modding.scene_gltf_import import import_gltf

    service, sid = source
    service.configure_output_policy(sid, "free_edit_rebuild", output_destination=str(tmp_path / "free"))
    original = service.working_mesh(sid).submeshes[0]
    path = export_editable_mesh(service, sid, tmp_path / "package", formats=("glb",))["mesh_path"]
    incoming = import_gltf(path, preserve_authoring=True).mesh
    part = incoming.submeshes[0]
    order = [2, 0, 1]
    for attr in ("vertices", "normals", "uvs", "bone_indices", "bone_weights", "interchange_vertex_ids"):
        setattr(part, attr, [getattr(part, attr)[i] for i in order])
    part.faces = [(1, 2, 0)]
    part.uv_sets = {0: list(part.uvs)}
    part.interchange_material["textures"].pop("normalTexture")
    _attach_glb_sidecar(incoming, _load_glb_roundtrip_sidecar(path), path.name)
    service.replace_working_mesh(sid, incoming)
    accepted = service.working_mesh(sid).submeshes[0]
    assert accepted.vertices == original.vertices
    assert accepted.uv_sets[1] == original.uv_sets[1]
    assert accepted.interchange_material["textures"]["normalTexture"]["scale"] == 0.7
    assert accepted.bone_indices == original.bone_indices and accepted.bone_weights == original.bone_weights


def test_free_edit_recovers_separate_scalar_maps_from_unedited_capped_glb(source, tmp_path):
    from PIL import Image
    from cdmw.modding.mesh_glb_interchange import export_glb, import_glb_with_sidecar

    service, sid = source
    service.configure_output_policy(sid, "free_edit_rebuild", output_destination=str(tmp_path / "free"))
    mesh = service.working_mesh(sid)
    textures = mesh.submeshes[0].interchange_material["textures"]
    scalar = textures.pop("metallicRoughnessTexture")
    textures.pop("baseColorTexture")
    Image.new("RGB", (1024, 512), (140, 0, 0)).save(scalar["path"])
    for role in ("metallicTexture", "roughnessTexture", "opacityTexture"):
        textures[role] = dict(scalar)
    path = export_glb(mesh, tmp_path / "first", texture_max_dimension=512)[0]
    service.replace_working_mesh(sid, import_glb_with_sidecar(path))
    exported = export_editable_mesh(service, sid, tmp_path / "second", formats=("glb",))
    result = import_glb_with_sidecar(exported["mesh_path"]).submeshes[0]
    for role in ("metallicRoughnessTexture", "baseColorTexture"):
        with Image.open(result.interchange_material["textures"][role]["path"]) as image:
            assert image.size == (1024, 512)
            assert image.getpixel((0, 0))[-1] == 140


def test_exact_game_return_keeps_protected_material_and_secondary_uvs(tmp_path):
    from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    _, service, host = _open_exact_session(tmp_path / "session", resolved_rig=True)
    try:
        shadow, sid = host.shadow_service, host.shadow_session_id
        original = shadow.working_mesh(sid).submeshes[0]
        path = export_editable_mesh(shadow, sid, tmp_path / "package", formats=("glb",))["mesh_path"]
        incoming = import_glb_with_sidecar(path)
        part = incoming.submeshes[0]
        part.interchange_material["pbrMetallicRoughness"]["metallicFactor"] = 0.24
        part.uv_sets[1] = [(0.8, 0.4)] * len(part.vertices)
        prepared = shadow.prepare_working_mesh_replacement(sid, incoming)
        accepted = prepared.working_mesh.submeshes[0]
        assert accepted.interchange_material == original.interchange_material
        assert accepted.uv_sets == original.uv_sets
    finally:
        host.cancel()
        service.close_edit_session(host.authoritative_session_id, force_without_saving=True)


def test_open_package_folder_takes_the_mesh_saved_after_the_export(tmp_path):
    # Export writes mesh.glb; Blender's result saved beside it is the return.
    import os

    from cdmw.services.mesh_export_support import editable_package_mesh_in_folder
    from cdmw.services.mesh_rust_authoring import RustMeshValidationError, _editable_package_mesh_path

    exported = tmp_path / "mesh.glb"
    exported.write_bytes(b"export")
    (tmp_path / "mesh.glb.meta.json").write_text("{}", encoding="utf-8")
    edited = tmp_path / "sword_edit.glb"
    edited.write_bytes(b"blender")
    os.utime(exported, ns=(1_000_000_000_000, 1_000_000_000_000))
    os.utime(edited, ns=(1_100_000_000_000, 1_100_000_000_000))
    assert _editable_package_mesh_path(tmp_path) == edited

    # The formats of one export are written together: the documented order decides.
    for name in ("mesh.fbx", "mesh.obj"):
        (tmp_path / name).write_bytes(b"export")
    edited.unlink()
    for name in ("mesh.glb", "mesh.fbx", "mesh.obj"):
        os.utime(tmp_path / name, ns=(1_000_000_000_000, 1_000_000_000_000))
    assert editable_package_mesh_in_folder(tmp_path) == exported
    os.utime(tmp_path / "mesh.fbx", ns=(1_200_000_000_000, 1_200_000_000_000))
    assert editable_package_mesh_in_folder(tmp_path) == tmp_path / "mesh.fbx"

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(RustMeshValidationError, match="does not contain"):
        _editable_package_mesh_path(empty)


@pytest.mark.parametrize("channel,expected", [
    ("base_color", ("BC7_UNORM_SRGB", "assume_srgb")),
    ("base", ("BC7_UNORM_SRGB", "assume_srgb")),
    ("normal", ("BC5_UNORM", "ignore_srgb_metadata")),
    ("roughness", ("R8_UNORM", "ignore_srgb_metadata")),
])
def test_painted_texture_snapshot_is_encoded_for_its_channel(tmp_path, monkeypatch, channel, expected):
    # A painted normal or mask is data: one BC7 sRGB preset for every channel
    # gamma-shifted it and threw away its two-channel layout.
    from cdmw.core import texture_native
    from cdmw.services.mesh_interchange_export import _encode_bgra_snapshot_dds
    from cdmw.services.mesh_service_state import MeshExportTextureSnapshot

    calls = []

    def encode(png_path, target, **kwargs):
        calls.append((kwargs["dds_format"], kwargs["source_color_policy"]))
        Path(target).write_bytes(b"DDS ")
        return {"ok": True}

    monkeypatch.setattr(texture_native, "find_directxtex_texture_binary", lambda: Path("cd-texture-dx.exe"))
    monkeypatch.setattr(texture_native, "encode_dds_with_directxtex", encode)
    resource = MeshExportTextureSnapshot("painted", channel, (0,), 1, width=2, height=2, row_pitch=8,
                                         bgra_data=bytes(range(16)))
    _encode_bgra_snapshot_dds(resource, tmp_path / "painted.dds", threading.Event())
    assert calls == [expected]
