"""Caches CDMW writes without an explicit path stay in the CDMW folder, never in AppData.

Under pytest the CDMW folder is the run's private profile (tests/conftest.py),
so these also show that no test writes into the user's AppData through them.
"""

from __future__ import annotations

from cdmw.app.app_folder import cdmw_folder, profile_override, workspace_folder
from cdmw.core import shader_preset_store, shader_texture_store
from cdmw.services import mocap_models

_LEGACY_TEX_ROOT = shader_texture_store._legacy_store_root
_LEGACY_PRESET_FILE = shader_preset_store._legacy_store_file
_LEGACY_MOCAP_DIR = mocap_models._legacy_mocap_models_dir


def test_the_mesh_baseline_cache_is_in_the_cdmw_folder() -> None:
    from cdmw.core.mesh_baseline import MeshBaselineCache

    root = MeshBaselineCache().root
    assert root == workspace_folder() / "mesh_baselines"
    assert root.resolve().is_relative_to(profile_override())


def test_the_pac_xml_profile_cache_defaults_to_the_cdmw_folder(monkeypatch) -> None:
    from cdmw.modding import pac_xml_profiles

    monkeypatch.delenv(pac_xml_profiles.PAC_XML_SETTINGS_DIR_ENV, raising=False)
    path = pac_xml_profiles.default_pac_xml_profile_cache_path()
    assert path.parent == cdmw_folder()
    assert path.resolve().is_relative_to(profile_override())


def test_shader_stores_and_mocap_models_live_in_workspace_with_legacy_fallback(tmp_path, monkeypatch) -> None:
    import hashlib
    from cdmw.core import shader_preset_store, shader_texture_store
    from cdmw.core.pac_xml_surface_layer import _uniform_dds
    from cdmw.services import mocap_models

    monkeypatch.delenv("CDMW_SHADER_TEXTURE_STORE", raising=False)
    monkeypatch.delenv("CDMW_SHADER_PRESET_FILE", raising=False)
    monkeypatch.delenv("CDMW_MOCAP_MODELS_DIR", raising=False)

    assert shader_texture_store.store_root() == workspace_folder() / "shader_textures"
    assert shader_texture_store.store_root().resolve().is_relative_to(profile_override())
    assert shader_preset_store.store_file() == workspace_folder() / "shader_presets.json"
    assert shader_preset_store.store_file().resolve().is_relative_to(profile_override())
    assert mocap_models.mocap_models_dir() == workspace_folder() / "libraries" / "mocap_models"
    assert mocap_models.mocap_models_dir().resolve().is_relative_to(profile_override())

    # Legacy AppData entries remain readable without copying or writing into AppData.
    local_app_data = tmp_path / "localappdata"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(shader_texture_store, "_legacy_store_root", _LEGACY_TEX_ROOT)
    monkeypatch.setattr(shader_preset_store, "_legacy_store_file", _LEGACY_PRESET_FILE)
    monkeypatch.setattr(mocap_models, "_legacy_mocap_models_dir", _LEGACY_MOCAP_DIR)

    dds = _uniform_dds(64, 64, 64)
    digest = hashlib.sha256(dds).hexdigest()
    legacy_tex = shader_texture_store._legacy_store_root() / f"{digest}.dds"
    legacy_tex.parent.mkdir(parents=True)
    legacy_tex.write_bytes(dds)
    assert shader_texture_store.read_texture(digest) == dds
    assert not (shader_texture_store.store_root() / f"{digest}.dds").exists()

    legacy_presets = shader_preset_store._legacy_store_file()
    legacy_presets.write_text(
        '{"version": 1, "presets": {"SkinnedMeshTransparency": [{"name": "Legacy", "values": {"_netPitch": [0.25]}}]}}',
        encoding="utf-8",
    )
    assert shader_preset_store.user_presets()["SkinnedMeshTransparency"][0]["name"] == "Legacy"
    assert not shader_preset_store.store_file().exists()

    spec = mocap_models.get_model_spec("fast_webcam")
    legacy_onnx = mocap_models._legacy_mocap_models_dir() / spec.filename
    legacy_onnx.parent.mkdir(parents=True)
    payload = b"legacy-onnx"
    legacy_onnx.write_bytes(payload)
    legacy_onnx.with_name(spec.filename + ".local.sha256").write_text(
        hashlib.sha256(payload).hexdigest() + "\n",
        encoding="utf-8",
    )
    assert mocap_models.resolve_model_path("fast_webcam") == legacy_onnx
    assert mocap_models.download_model("fast_webcam") == legacy_onnx
    assert not mocap_models.mocap_models_dir().exists()
