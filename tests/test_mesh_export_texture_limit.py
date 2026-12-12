"""The artist-facing texture cap applies to working images, never to the source."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify, textures
from cdmw.core import archive_mesh_export
from cdmw.modding.mesh_exporter import export_fbx, export_obj
from cdmw.modding.mesh_glb_interchange import export_glb
from cdmw.modding.mesh_interchange_materials import prepare_interchange_material
from cdmw.modding.scene_gltf_import import import_gltf
from cdmw.services.blender_bridge.catalog import _pull_texture_limit
from cdmw.services.mesh_interchange_export import export_editable_mesh
from cdmw.services.mesh_service import MeshService
from tests.test_archive_mesh_export_fidelity import _entry
from tests.test_mesh_interchange_authoring import authored_mesh


def _embedded(path):
    document, binary = glb_verify.parse_glb(Path(path).read_bytes())
    for image in document["images"]:
        view = document["bufferViews"][image["bufferView"]]
        start = view.get("byteOffset", 0)
        with Image.open(io.BytesIO(binary[start:start + view["byteLength"]])) as loaded:
            yield loaded.copy()


def test_sizes_are_caps_and_invalid_settings_keep_automatic_behavior():
    for pixels, _label in textures.TEXTURE_LIMITS:
        assert textures.texture_limit(str(pixels)) == pixels
        assert textures.limited_size(8192, 4096, pixels) == (pixels, pixels // 2)
        assert textures.limited_size(37, 91, pixels) == (37, 91)
    assert textures.limited_size(1, 8192, 512) == (1, 512)
    for value in (None, {}, True, "bad", 10, -512, 16384):
        assert textures.texture_limit(value) == 0


def test_blender_import_override_or_saved_default_without_qt(tmp_path, monkeypatch):
    cfg = tmp_path / "settings.cfg"
    cfg.write_text("[mesh_export]\ntexture_max_dimension=1024\n")
    monkeypatch.setattr("cdmw.services.settings_service.resolve_settings_file_path", lambda: cfg)
    assert _pull_texture_limit({"load_textures": True}) == 1024
    assert _pull_texture_limit({"load_textures": True, "texture_max_dimension": "8192"}) == 8192
    assert _pull_texture_limit({"load_textures": False, "texture_max_dimension": 512}) == 0
    cfg.write_text("[mesh_export]\ntexture_max_dimension=32768\n")
    assert _pull_texture_limit({"load_textures": True}) == 0


@pytest.mark.parametrize("kind", ["glb", "fbx", "obj"])
def test_archive_writers_publish_capped_bindings_and_protected_originals(tmp_path, monkeypatch, kind):
    mesh = authored_mesh(tmp_path / "source")
    entry = _entry(tmp_path, "object/example.pam")
    source = tmp_path / "source" / "baseColorTexture.png"
    Image.new("RGBA", (256, 1024), (40, 100, 140, 180)).save(source)
    original = source.read_bytes()
    monkeypatch.setattr(archive_mesh_export, "_parse_archive_mesh", lambda *args, **kwargs: mesh)
    dest = tmp_path / "out"
    report = archive_mesh_export.export_archive_mesh(
        entry, dest, kind, build_preview_context=False, texture_max_dimension=512,
    )
    primary = next(p for p in report.output_paths if p.suffix == f".{kind}")
    meta = json.loads(Path(str(primary) + ".meta.json").read_text(encoding="utf-8"))
    protected = dest / meta["interchange_texture_sources"][str(source)]
    assert protected in report.output_paths
    assert protected.read_bytes() == original == source.read_bytes()
    if kind == "glb":
        assert sorted(image.size for image in _embedded(primary)) == [(4, 4)] * 3 + [(128, 512)]
    elif kind == "obj":
        diffuse = next(row[7:] for row in primary.with_suffix(".mtl").read_text().splitlines()
                       if row.startswith("map_Kd "))
        with Image.open(dest / diffuse) as working:
            assert working.size == (128, 512)
    else:
        raw = primary.read_bytes()
        linked = [path for path in (dest / "textures").glob("baseColorTexture*.png") if path.name.encode() in raw]
        assert linked
        for path in linked:
            with Image.open(path) as working:
                assert working.size == (128, 512)


def test_reexport_with_different_caps_never_reuses_the_wrong_size(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    slots = mesh.submeshes[0].interchange_material["textures"]
    jpeg = tmp_path / "source" / "emission.jpg"
    Image.new("RGB", (1920, 1080), (25, 50, 75)).save(jpeg)
    slots["emissiveTexture"]["path"] = str(jpeg)
    for cap, size in ((512, (512, 288)), (1024, (1024, 576)), (8192, (1920, 1080)), (0, (1920, 1080))):
        glb = export_glb(mesh, tmp_path / "out", texture_max_dimension=cap)[0]
        assert max(image.size for image in _embedded(glb)) == size
    assert slots["emissiveTexture"]["path"] == str(jpeg)


@pytest.mark.parametrize("fallback", [False, True])
def test_dds_decoder_and_fallback_limit_normals_once(tmp_path, monkeypatch, fallback):
    mesh = authored_mesh(tmp_path / "source")
    dds = tmp_path / "map.dds"
    Image.new("RGBA", (1024, 256), (128, 40, 242, 0)).save(dds)
    original = dds.read_bytes()
    mesh.submeshes[0].interchange_material["textures"] = {"normalTexture": {"path": str(dds)}}
    if fallback:
        monkeypatch.setattr("cdmw.core.texture_native.ensure_directxtex_dds_preview_pngs", lambda *a, **k: {})
        monkeypatch.setattr("cdmw.core.texture_native.decode_dds_preview_with_directxtex", lambda *a, **k: None)
    glb = export_glb(mesh, tmp_path / "out", texture_max_dimension=512)[0]
    normal, = _embedded(glb)
    assert normal.size == (512, 128)
    assert normal.getpixel((0, 0))[:3] == (128, 215, 242)
    assert original == next((tmp_path / "out" / "textures").glob("*.dds")).read_bytes()


@pytest.mark.parametrize("ext", [".png", ".dds"])
def test_packed_channels_survive_transparent_alpha_and_legacy_split(tmp_path, ext):
    part = authored_mesh(tmp_path / "source").submeshes[0]
    packed = tmp_path / "source" / ("metallicRoughnessTexture" + ext)
    Image.new("RGBA", (1024, 256), (11, 42, 91, 0)).save(packed)
    part.interchange_material["textures"]["metallicRoughnessTexture"]["path"] = str(packed)
    root = tmp_path / "out"
    material, _, missing = prepare_interchange_material(part, root, max_dimension=512)
    assert not missing
    for key, expected in (("metallicRoughnessTexture", (11, 42, 91, 0)), ("roughnessTexture", 42), ("metallicTexture", 91)):
        with Image.open(root / material["textures"][key]["path"]) as working:
            assert working.size == (512, 128)
            assert working.getpixel((0, 0)) == expected


def test_shared_dds_uses_separate_color_and_packed_filters(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    dds = tmp_path / "shared.dds"
    Image.new("RGBA", (1024, 256), (11, 42, 91, 0)).save(dds)
    mesh.submeshes[0].interchange_material["textures"] = {
        key: {"path": str(dds)} for key in ("baseColorTexture", "metallicRoughnessTexture")
    }
    glb = export_glb(mesh, tmp_path / "out", texture_max_dimension=512)[0]
    images = list(_embedded(glb))
    assert all(image.size == (512, 128) for image in images)
    assert any(image.getpixel((0, 0)) == (11, 42, 91, 0) for image in images)


@pytest.mark.parametrize("cap", [0, 512])
@pytest.mark.parametrize("normal_first", [False, True])
def test_shared_dds_keeps_distinct_normal_and_packed_pixels_across_parts(tmp_path, cap, normal_first):
    import copy
    from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar

    mesh = authored_mesh(tmp_path / "source")
    dds = tmp_path / "shared.dds"
    Image.new("RGBA", (4, 4), (70, 35, 60, 255)).save(dds)
    normal, packed = "normalTexture", "metallicRoughnessTexture"
    slots = (normal, packed) if normal_first else (packed, normal)
    part = mesh.submeshes[0]
    part.interchange_material["textures"] = {key: {"path": str(dds)} for key in slots}
    another = copy.deepcopy(part)
    another.name, another.material = "Cloth", "ClothMat"
    mesh.submeshes.append(another)
    output = tmp_path / "out"
    files = export_glb(mesh, output, texture_max_dimension=cap)
    assert len(list(_embedded(files[0]))) == 2  # Each conversion is shared by both parts.
    meta = json.loads(Path(files[1]).read_text(encoding="utf-8"))
    assert (output / meta["interchange_texture_sources"][str(dds)]).read_bytes() == dds.read_bytes()
    for imported in import_glb_with_sidecar(files[0]).submeshes:
        for key, green in ((normal, 220), (packed, 35)):
            with Image.open(imported.interchange_material["textures"][key]["path"]) as image:
                assert image.getpixel((0, 0))[1] == green


def _edit_export(mesh, tmp_path, cap, formats):
    service = MeshService()
    view = service.open_edit_session(mesh, session_id="texture-limit", mode="edit")
    try:
        return export_editable_mesh(
            service, view.session_id, tmp_path / "out", formats=formats, texture_max_dimension=cap,
        )
    finally:
        service.close_edit_session(view.session_id)


def test_8k_glb_passes_editable_readback_without_raising_scene_bake_budget(tmp_path):
    mesh = authored_mesh(tmp_path / "source")
    with Image.new("1", (8192, 8192)) as source:
        source.save(tmp_path / "source" / "baseColorTexture.png", compress_level=1)
    glb = _edit_export(mesh, tmp_path, 8192, ("glb",))["mesh_path"]
    with pytest.raises(ValueError, match="8192x8192.*pixel limit"):
        import_gltf(glb)


@pytest.mark.parametrize("writer", [export_glb, export_obj, export_fbx, None])
def test_layered_bakes_use_requested_ceiling_for_writer_and_metadata(tmp_path, monkeypatch, writer):
    mesh = authored_mesh(tmp_path / "source")
    part = mesh.submeshes[0]
    part.interchange_material = None
    part.preview_native_material_overrides = {
        "preview_core_material_source": {
            "package": str(tmp_path),
            "batch": {"material_layers": [{"layer_role": "base"}]},
        },
    }
    sizes = []

    def bake(_source, *, max_size=4096, **kwargs):
        sizes.append(max_size)
        path = tmp_path / "source" / f"baked{max_size}.png"
        path.write_bytes((tmp_path / "source" / "baseColorTexture.png").read_bytes())
        return {"base_path": str(path)}

    monkeypatch.setattr("cdmw.modding.material_layer_bake.bake_preview_core_material", bake)
    if writer is None:
        _edit_export(mesh, tmp_path, 512, ("glb", "fbx", "obj"))
        assert sizes == [512]
    else:
        writer(mesh, str(tmp_path / "out"), "test", texture_max_dimension=512)
    assert sizes and set(sizes) == {512}
    assert part.interchange_material is None
