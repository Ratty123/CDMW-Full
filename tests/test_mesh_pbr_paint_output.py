"""Tests for 8D/8E 3D Paint Apply-to-Mesh, Unified Undo sync, and DMM mod output."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image
from PySide6.QtCore import QSettings, QThreadPool
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.core.pac_xml_standard_material import EMISSIVE_SHADER, STANDARD_SHADER, find_material_wrappers
from cdmw.domain.textures.original_output import check_texture_editable
from cdmw.models import ArchiveEntry
from cdmw.services.mesh_live_texture_output import LiveTextureSource
from cdmw.services.mesh_pbr_paint_output import (
    BakedPbrMaterialOverride,
    clear_baked_pbr_overrides,
    plan_baked_pbr_material_outputs,
    restore_baked_pbr_overrides,
    save_baked_pbr_overrides,
)
from cdmw.ui.mesh_editor.live_texture_reset import start_texture_edits_afresh
from cdmw.ui.mesh_editor.live_texture_updates import LiveTextureUpdates, image_rgba8, rgba8_dds_bytes
from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import has_pending_edit, has_unfinished_changes
from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin

MESH_PATH = "character/model/test/cd_phm_01_coat.pac"
XML_PATH = "character/modelproperty/test/cd_phm_01_coat.pac_xml"

SAMPLE_PAC_XML = """<?xml version="1.0" encoding="utf-8"?>
<root>
\t<SkinnedMeshMaterialWrapper _subMeshName="Coat_Part">
\t\t<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">
\t\t\t<Vector Name="_permutations"/>
\t\t\t<Vector Name="_parameters"/>
\t\t</Material>
\t</SkinnedMeshMaterialWrapper>
\t<SkinnedMeshMaterialWrapper _subMeshName="Liner_Part">
\t\t<Material Name="_resourceMaterial" _materialName="SkinnedMeshStandard_Ver2">
\t\t\t<Vector Name="_permutations"/>
\t\t\t<Vector Name="_parameters"/>
\t\t</Material>
\t</SkinnedMeshMaterialWrapper>
</root>
"""


def _xml_entry(tmp_path: Path) -> ArchiveEntry:
    return ArchiveEntry(
        path=XML_PATH,
        pamt_path=tmp_path / "game" / "0009" / "0.pamt",
        paz_file=tmp_path / "game" / "0009" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )


def _mesh_entry(tmp_path: Path) -> ArchiveEntry:
    return ArchiveEntry(
        path=MESH_PATH,
        pamt_path=tmp_path / "game" / "0009" / "0.pamt",
        paz_file=tmp_path / "game" / "0009" / "0.paz",
        offset=0,
        comp_size=1,
        orig_size=1,
        flags=0,
        paz_index=0,
    )


def test_plan_baked_pbr_converts_selected_wrapper_and_preserves_siblings(tmp_path: Path) -> None:
    xml_entry = _xml_entry(tmp_path)
    base = np.full((8, 8, 4), 180, dtype=np.uint8)
    base[0, 0, 3] = 0
    mat = np.full((8, 8, 4), 120, dtype=np.uint8)
    norm = np.full((8, 8, 4), 128, dtype=np.uint8)
    emissive = np.full((8, 8, 4), 220, dtype=np.uint8)

    ov_cutout = BakedPbrMaterialOverride(
        part_index=0,
        part_name="Coat_Part",
        material_name="Mat_Coat",
        resolution=8,
        base_color_rgba=base,
        material_rgba=mat,
        normal_rgba=norm,
        emissive_rgba=None,
        has_cutout_alpha=True,
    )
    plan_std = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path),
        {0: ov_cutout},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: SAMPLE_PAC_XML.encode("utf-8"),
    )
    assert plan_std.blocked == ()
    assert len(plan_std.outputs) == 1
    out = plan_std.outputs[0]
    assert out.base_format == "BC7_UNORM_SRGB"
    assert out.mip_count == 4
    wrappers = {w.submesh_name: w for w in find_material_wrappers(plan_std.rewritten_xml_text)}
    assert wrappers["Coat_Part"].shader == STANDARD_SHADER
    assert wrappers["Coat_Part"].value("_renderSettingFlag") == "1"
    assert wrappers["Coat_Part"].textures["_baseColorTexture"] == out.base_path
    assert wrappers["Coat_Part"].textures["_normalTexture"] == out.normal_path
    assert wrappers["Coat_Part"].textures["_materialTexture"] == out.material_path
    assert wrappers["Liner_Part"].shader == "SkinnedMeshStandard_Ver2"

    ov_emissive = BakedPbrMaterialOverride(
        part_index=0,
        part_name="Coat_Part",
        material_name="Mat_Coat",
        resolution=8,
        base_color_rgba=np.full((8, 8, 4), 200, dtype=np.uint8),
        material_rgba=mat,
        normal_rgba=None,
        emissive_rgba=emissive,
        has_cutout_alpha=False,
    )
    plan_em = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path),
        {0: ov_emissive},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: SAMPLE_PAC_XML.encode("utf-8"),
    )
    assert plan_em.outputs[0].base_format == "BC1_UNORM_SRGB"
    wrappers_em = {w.submesh_name: w for w in find_material_wrappers(plan_em.rewritten_xml_text)}
    assert wrappers_em["Coat_Part"].shader == EMISSIVE_SHADER
    assert wrappers_em["Coat_Part"].textures["_emissiveIntensityTexture"] == plan_em.outputs[0].emissive_path


def _variants(*names_by_variant) -> str:
    rows = {name: SAMPLE_PAC_XML[SAMPLE_PAC_XML.index("\t<Skinned"):SAMPLE_PAC_XML.index("\t<Skinned", 80)]
            .replace("Coat_Part", name) for names in names_by_variant for name in names}
    return "<root>" + "".join(
        '<Vector Name="_subMeshResources" IdBase="9">\n' + "".join(rows[name] for name in names) + "</Vector>\n"
        for names in names_by_variant) + "</root>"


def _painted(name: str, index: int = 0) -> BakedPbrMaterialOverride:
    pixels = np.full((8, 8, 4), 200, dtype=np.uint8)
    return BakedPbrMaterialOverride(index, name, "", 8, pixels, pixels)


def test_paint_reaches_the_part_in_every_colour_variant(tmp_path: Path) -> None:
    """Most shipped .pac_xml files list each part once per colour variant."""

    text = _variants(("Coat_Part", "Liner_Part"), ("Coat_Part", "Liner_Part"), ("Coat_Part",))
    plan = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path), {0: _painted("Coat_Part")}, {XML_PATH: (_xml_entry(tmp_path),)},
        read_entry=lambda _e: text.encode("utf-8"))

    assert plan.blocked == () and len(plan.outputs) == 1
    shaders = [(w.submesh_name, w.shader) for w in find_material_wrappers(plan.rewritten_xml_text)]
    assert shaders == [("Coat_Part", STANDARD_SHADER), ("Liner_Part", "SkinnedMeshStandard_Ver2"),
                       ("Coat_Part", STANDARD_SHADER), ("Liner_Part", "SkinnedMeshStandard_Ver2"),
                       ("Coat_Part", STANDARD_SHADER)]


def test_paint_on_one_of_several_parts_with_the_same_name_is_refused(tmp_path: Path) -> None:
    text = _variants(("Coat_Part", "Coat_Part", "Liner_Part"))
    plan = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path), {0: _painted("Coat_Part"), 2: _painted("Liner_Part", 2), 3: _painted("Gone", 3)},
        {XML_PATH: (_xml_entry(tmp_path),)}, read_entry=lambda _e: text.encode("utf-8"))

    assert [out.wrapper_submesh_name for out in plan.outputs] == ["Liner_Part"]
    assert "several parts with this name" in plan.blocked[0]
    assert "has no material for this part" in plan.blocked[1]


def test_mesh_direct_output_worker_writes_dmm_loose_mod_with_new_paths(tmp_path: Path, monkeypatch) -> None:
    import cdmw.services.mesh_pbr_paint_output as pbr_out
    from cdmw.workers.mesh_editor_workers import MeshDirectOutputWorker

    xml_entry = _xml_entry(tmp_path)
    mesh_entry = _mesh_entry(tmp_path)
    ov = BakedPbrMaterialOverride(
        part_index=0,
        part_name="Coat_Part",
        material_name="Mat_Coat",
        resolution=4,
        base_color_rgba=np.full((4, 4, 4), 190, dtype=np.uint8),
        material_rgba=np.full((4, 4, 4), 110, dtype=np.uint8),
        normal_rgba=np.full((4, 4, 4), 128, dtype=np.uint8),
        emissive_rgba=None,
        has_cutout_alpha=False,
    )
    plan = plan_baked_pbr_material_outputs(
        mesh_entry,
        {0: ov},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: SAMPLE_PAC_XML.encode("utf-8"),
    )

    real_encode = pbr_out.encode_baked_pbr_material_outputs
    monkeypatch.setattr(
        pbr_out,
        "encode_baked_pbr_material_outputs",
        lambda p, root, *, stop_event=None, on_log=None: real_encode(
            p,
            root,
            stop_event=stop_event,
            on_log=on_log,
            encoder=lambda _png, dds_path, _rgba, *, dds_format, mip_count, rgb_only=False, stop_event=None, on_log=None: (
                f"DDS:{dds_format}:{dds_path.name}".encode("utf-8")
            ),
        ),
    )

    mod_dir = tmp_path / "DMM" / "mods" / "CoatPaint-dmm"
    worker = MeshDirectOutputWorker(
        1,
        None,
        "s1",
        mesh_entry,
        kind="loose_mod",
        output_path=mod_dir,
        manager_profile="dmm",
        baked_pbr_plan=plan,
        texture_work_root=tmp_path / "work",
        textures_only=True,
    )
    results: list[object] = []
    worker.completed.connect(lambda _id, res: results.append(res))
    worker.error.connect(lambda _id, msg: results.append(AssertionError(msg)))
    worker.run()
    assert len(results) == 1 and not isinstance(results[0], Exception)

    assert (mod_dir / XML_PATH).is_file()
    out = plan.outputs[0]
    for rel in (out.base_path, out.material_path, out.normal_path):
        assert (mod_dir / rel).is_file(), f"missing {rel}"

    manifest = json.loads((mod_dir / "manifest.json").read_text(encoding="utf-8"))
    new_paths = set(manifest.get("new_paths", ()))
    assert out.base_path in new_paths
    assert out.material_path in new_paths
    assert out.normal_path in new_paths


def test_pbr_paint_apply_direct_textures_resizes_and_syncs_undo_without_echo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    session_root = tmp_path / "rust_session"
    apply_dir = session_root / "pbr_paint_apply"
    apply_dir.mkdir(parents=True)

    orig_path = tmp_path / "orig.dds"
    orig_pixels = bytes([20, 40, 60, 255] * (4 * 2))
    orig_path.write_bytes(rgba8_dds_bytes(4, 2, orig_pixels))
    orig_meta = check_texture_editable(orig_path)
    decoded_png = tmp_path / "decoded.png"
    Image.fromarray(np.full((2, 4, 4), [20, 40, 60, 255], dtype=np.uint8), mode="RGBA").save(decoded_png)

    # 3D paint exported a 16x16 stroke PNG, differing from original 4x2 DDS dimensions.
    painted_png = apply_dir / "r1_0_base_color.png"
    painted_arr = np.full((16, 16, 4), [210, 90, 30, 255], dtype=np.uint8)
    Image.fromarray(painted_arr, mode="RGBA").save(painted_png)

    sent_to_rust: list[object] = []
    live_pool = QThreadPool()
    live = LiveTextureUpdates(
        lambda: session_root,
        lambda msg: sent_to_rust.append(msg) or True,
        pool=live_pool,
    )
    sha = "ab" * 32
    live.remember_source(
        sha,
        LiveTextureSource(
            game_path="character/texture/coat_d.dds",
            original=orig_meta,
            users=("Coat_Part",),
            role="BaseColor",
        ),
    )

    from cdmw.ui.mesh_editor.shared_edit_history import SharedEditHistory
    from cdmw.ui.mesh_editor.texture_tools_dock import LiveTextureTarget, MeshEditorTextureTools
    from cdmw.ui.texture_editor_tab import TextureEditorTab

    parent = QWidget()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    dock = MeshEditorTextureTools(
        parent,
        settings=settings,
        base_dir=tmp_path,
        editor_factory=lambda _d: TextureEditorTab(
            settings=settings,
            base_dir=tmp_path,
            get_png_root=lambda: "",
            parent=_d,
        ),
    )
    try:
        history = SharedEditHistory()
        dock.shared_history = history
        dock.open_target(
            LiveTextureTarget(
                session_id="sess-1",
                source_path=str(decoded_png),
                source_sha256=sha,
                channel="BaseColor",
                display_name="coat_d.dds",
                game_path="character/texture/coat_d.dds",
            )
        )
        deadline = time.monotonic() + 5.0
        while (dock.editor.document is None or not dock.editor.history_snapshots) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert dock.editor.document is not None
        assert len(dock.editor.history_snapshots) == 1
        dock.texture_edited.connect(lambda _sid, key, qimg, changed: live.push(key, qimg, changed=changed))
        kept_marks = []
        host = SimpleNamespace(
            standalone_rust_authoring_session=SimpleNamespace(root=session_root),
            _live_texture_updates=live,
            _live_textures=lambda: live,
            _live_texture_session_id=lambda: "sess-1",
            _live_texture_keeper=lambda: SimpleNamespace(edited=lambda: kept_marks.append(True)),
            _texture_tools_panel=lambda: dock,
            _live_texture_draft_root=lambda: None,
            _shared_edit_history=history,
            standalone_rust_ready=False,
        )
        # Bind helper on host cleanly via unbound method.
        MeshEditorRustProcessMixin._handle_rust_pbr_paint_apply(
            host,
            {
                "apply_mode": "direct_textures",
                "label": "3D Paint: Detail Mask",
                "auto_sync": True,
                "open_build_mod": False,
                "textures": [
                    {
                        "role": "base_color",
                        "source_sha256": sha,
                        "file": "pbr_paint_apply/r1_0_base_color.png",
                        "width": 16,
                        "height": 16,
                    }
                ],
            },
        )
        assert kept_marks == [True]
        assert sent_to_rust == []
        edited = live.edited_textures()
        assert sha in edited
        ew, eh, eraw = image_rgba8(edited[sha])
        assert (ew, eh) == (4, 2)
        assert np.frombuffer(eraw, dtype=np.uint8).reshape(2, 4, 4)[0, 0].tolist() == [210, 90, 30, 255]

        # Unified Undo: step back in Python Texture Editor restores original pixels and notifies live channel.
        editor = dock.editor
        assert len(editor.history_snapshots) == 2
        assert editor.history_index == 1
        step = history.next_undo()
        assert step is not None and step.kind == "texture"
        editor.undo()
        app.processEvents()
        live_pool.waitForDone(2000)
        app.processEvents()
        assert editor.history_index == 0
        assert live.edited_textures() == {}
        assert len(sent_to_rust) == 1
    finally:
        if dock.editor is not None and hasattr(dock.editor, "shutdown"):
            dock.editor.shutdown()
        dock.deleteLater()
        parent.deleteLater()
        app.processEvents()


def test_baked_pbr_overrides_draft_roundtrip_and_prompt_state(tmp_path: Path) -> None:
    draft = tmp_path / "draft"
    draft.mkdir()
    ov = BakedPbrMaterialOverride(
        part_index=2,
        part_name="Pauldron",
        material_name="Mat_Pauldron",
        resolution=4,
        base_color_rgba=np.full((4, 4, 4), 100, dtype=np.uint8),
        material_rgba=np.full((4, 4, 4), 150, dtype=np.uint8),
        normal_rgba=np.full((4, 4, 4), 128, dtype=np.uint8),
        emissive_rgba=np.full((4, 4, 4), 50, dtype=np.uint8),
        has_cutout_alpha=True,
        normal_y_inverted=True,
    )
    save_baked_pbr_overrides(draft, {2: ov})
    restored = restore_baked_pbr_overrides(draft)
    assert 2 in restored
    assert restored[2].part_name == "Pauldron"
    assert restored[2].has_cutout_alpha is True
    assert restored[2].normal_y_inverted is True
    assert np.array_equal(restored[2].base_color_rgba, ov.base_color_rgba)
    assert np.array_equal(restored[2].emissive_rgba, ov.emissive_rgba)

    tab = SimpleNamespace(_baked_pbr_overrides=restored)
    assert has_pending_edit(tab)
    assert has_unfinished_changes(tab)
    start_texture_edits_afresh(tab)
    assert tab._baked_pbr_overrides == {}

    clear_baked_pbr_overrides(draft)
    assert restore_baked_pbr_overrides(draft) == {}


def test_mod_export_dialog_dmm_mods_button_populates_folder(tmp_path: Path, monkeypatch) -> None:
    import cdmw.services.dmm_send as dmm_send
    from cdmw.ui.mesh_editor.mod_export_dialog import MeshModExportDialog
    from cdmw.ui.new_item import dmm_send_ui

    app = QApplication.instance() or QApplication([])
    fake_install = tmp_path / "DMM"
    fake_mods = fake_install / "mods"
    fake_mods.mkdir(parents=True)
    (fake_install / "DMM.exe").touch()
    ini = tmp_path / "settings.ini"
    monkeypatch.setattr(dmm_send_ui, "resolve_settings_file_path", lambda: ini)
    automatic = tmp_path / "usual"
    (automatic / "mods").mkdir(parents=True)
    (automatic / "DMM.exe").touch()
    monkeypatch.setattr(dmm_send, "usual_dmm_places", lambda: [str(automatic)])
    assert MeshModExportDialog._detect_dmm_mods_folder() == automatic / "mods"
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    settings.setValue(dmm_send.DMM_FOLDER_SETTING, str(fake_install))
    settings.sync()

    parent = QWidget()
    dialog = MeshModExportDialog(
        parent,
        title="CoatTest",
        description="desc",
        output_parent="",
        output_choice="",
        manager_profile="dmm",
    )
    try:
        assert dialog.dmm_mods_button is not None
        assert not dialog.build_button.isEnabled()
        dialog.dmm_mods_button.click()
        assert dialog.output_parent.text() == str(fake_mods)
        assert dialog.build_button.isEnabled()
    finally:
        dialog.deleteLater()
        parent.deleteLater()
        app.processEvents()


def test_pbr_paint_session_warns_about_overlap_and_searches_texture_users() -> None:
    from cdmw.ui.mesh_editor.shared_texture_check import SharedTextureResult

    messages: list[tuple[str, bool]] = []
    searched: list[str] = []
    results: dict[str, SharedTextureResult] = {}
    sha = "cd" * 32
    other_sha = "ef" * 32

    class _Check:
        def search_texture_users(self, game_path: str) -> None:
            searched.append(game_path)

        def texture_users_found(self, game_path: str):
            return results.get(game_path)

    check = _Check()
    host = SimpleNamespace(
        status_message_requested=SimpleNamespace(emit=lambda text, warn: messages.append((text, warn))),
        _live_texture_updates=SimpleNamespace(sources={
            sha: LiveTextureSource(game_path="character/texture/coat_d.dds", original=None, users=(), role="BaseColor"),
        }),
        _restored_live_texture_source=lambda _sha: None,
        _shared_texture_check=lambda: check,
        _texture_tools_panel=lambda: None,
    )
    host._show_pbr_paint_sharing = lambda path, result: MeshEditorRustProcessMixin._show_pbr_paint_sharing(
        host, path, result)
    host._show_shared_texture_result = lambda path: MeshEditorRustProcessMixin._show_shared_texture_result(
        host, path)

    MeshEditorRustProcessMixin._handle_rust_pbr_paint_session(host, {
        "part_name": "Coat_Part",
        "paint_mode": "Full PBR",
        "textures": [{"source_sha256": sha, "role": "base_color"},
                     {"source_sha256": other_sha, "role": "material"}],
        "uv_overlap": {"claimed_texels": 200, "overlap_texels": 50, "mirrored_texels": 50,
                       "overlap_fraction": 0.25},
    })
    assert searched == ["character/texture/coat_d.dds"]
    assert len(messages) == 1
    assert messages[0][1] is True
    assert "25.0%" in messages[0][0] and "mirrored island" in messages[0][0]

    # The search finishes and finds another model using the texture: the painter is told once.
    results["character/texture/coat_d.dds"] = SharedTextureResult(
        game_path="character/texture/coat_d.dds", finished=True,
        other_files=("character/model/other/cd_phw_02_coat.pac",))
    MeshEditorRustProcessMixin._show_shared_texture_result(host, "character/texture/coat_d.dds")
    MeshEditorRustProcessMixin._show_shared_texture_result(host, "character/texture/coat_d.dds")
    assert len(messages) == 2
    assert "Coat_Part (coat_d.dds)" in messages[1][0]
    assert "cd_phw_02_coat.pac" in messages[1][0]

    # A session on a part without overlap or known textures says nothing and watches nothing.
    MeshEditorRustProcessMixin._handle_rust_pbr_paint_session(host, {
        "part_name": "Liner_Part", "textures": [],
        "uv_overlap": {"claimed_texels": 10, "overlap_texels": 0, "mirrored_texels": 0, "overlap_fraction": 0.0},
    })
    assert len(messages) == 2
    assert host._pbr_paint_sharing_paths == {}
    MeshEditorRustProcessMixin._show_shared_texture_result(host, "character/texture/coat_d.dds")
    assert len(messages) == 2


def test_encode_baked_pbr_outputs_uses_plain_dds_flags_mip_sizes_and_srgb_policy(tmp_path: Path, monkeypatch) -> None:
    import struct
    from cdmw.services.dmm_send import _PLAIN_DDS_FLAGS
    from cdmw.services.mesh_pbr_paint_output import encode_baked_pbr_material_outputs

    xml_entry = _xml_entry(tmp_path)
    base = np.full((8, 8, 4), 180, dtype=np.uint8)
    mat = np.full((8, 8, 4), 120, dtype=np.uint8)
    norm = np.full((8, 8, 4), 128, dtype=np.uint8)
    plan = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path),
        {0: BakedPbrMaterialOverride(0, "Coat_Part", "Mat_Coat", 8, base, mat, normal_rgba=norm, has_cutout_alpha=True)},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: SAMPLE_PAC_XML.encode("utf-8"),
    )
    policies: list[tuple[str, str]] = []
    dds_stub = bytearray(148)
    dds_stub[0:4] = b"DDS "
    struct.pack_into("<III", dds_stub, 4, 124, 0, 8)
    struct.pack_into("<II", dds_stub, 16, 8, 1)
    dds_stub[80:88] = struct.pack("<I", 4) + b"DX10"
    struct.pack_into("<I", dds_stub, 128, 99)
    dds_bytes = bytes(dds_stub) + b"\x00" * 64

    def fake_encode(png_path, dds_path, *, dds_format, source_color_policy="auto", **_kw):
        policies.append((dds_format, source_color_policy))
        dds_path.write_bytes(dds_bytes)
        return {"status": "encoded"}

    monkeypatch.setattr("cdmw.core.texture_native.encode_dds_with_directxtex", fake_encode)
    _patches, additions = encode_baked_pbr_material_outputs(plan, tmp_path / "work")
    assert ("BC7_UNORM_SRGB", "assume_srgb") in policies
    assert ("BC7_UNORM", "ignore_srgb_metadata") in policies
    assert ("BC5_UNORM", "ignore_srgb_metadata") in policies
    assert additions and all(item.flags == _PLAIN_DDS_FLAGS for item in additions)


def test_encode_baked_pbr_material_outputs_with_custom_encoder_writes_dds(tmp_path: Path) -> None:
    from cdmw.services.mesh_pbr_paint_output import encode_baked_pbr_material_outputs

    xml_entry = _xml_entry(tmp_path)
    base = np.full((8, 8, 4), 180, dtype=np.uint8)
    mat = np.full((8, 8, 4), 120, dtype=np.uint8)
    norm = np.full((8, 8, 4), 128, dtype=np.uint8)
    plan = plan_baked_pbr_material_outputs(
        _mesh_entry(tmp_path),
        {0: BakedPbrMaterialOverride(0, "Coat_Part", "Mat_Coat", 8, base, mat, normal_rgba=norm, has_cutout_alpha=False)},
        {XML_PATH: (xml_entry,)},
        read_entry=lambda _e: SAMPLE_PAC_XML.encode("utf-8"),
    )
    patches, additions = encode_baked_pbr_material_outputs(
        plan,
        tmp_path / "pbr_work",
        encoder=lambda *_a, **_kw: b"DDS " + bytes(140),
    )
    assert len(patches) == 1 and len(additions) >= 1
