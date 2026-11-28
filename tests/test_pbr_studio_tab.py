from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from cdmw.domain.textures.texture_set import composite_texture_set
from cdmw.services.settings_service import create_settings
from cdmw.ui.main_window import MainWindow
from cdmw.ui.shell.app_context import AppContext
from cdmw.ui.texture_workflow.pbr_studio import (
    PBR_STUDIO_CHANNELS,
    PbrStudioWidget,
    load_image_rgba8,
    load_mesh_uvs,
)


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_pbr_studio_widget_demo_channels_brush_undo_and_layers(tmp_path: Path) -> None:
    app = _qt_app()
    widget = PbrStudioWidget()
    try:
        assert widget.state.document.width == 256
        assert widget.state.document.height == 256
        assert widget.layer_list.count() == len(widget.state.document.layers)

        # Channel switching renders valid RGBA8 images for every mode
        for key, _label in PBR_STUDIO_CHANNELS:
            idx = widget.channel_combo.findData(key)
            assert idx >= 0
            widget.channel_combo.setCurrentIndex(idx)
            app.processEvents()
            img = widget.state.render_channel_rgba8()
            assert img.shape == (256, 256, 4)
            assert img.dtype == np.uint8

        before = composite_texture_set(widget.state.document)
        before_albedo = before["base_color"].copy()
        before_rough = before["roughness"].copy()
        before_metal = before["metalness"].copy()

        # Paint a multi-channel stroke across center UV
        widget.state.brush.color_rgb = (240, 40, 20)
        widget.state.brush.roughness = 0.90
        widget.state.brush.metalness = 0.05
        widget.state.brush.opacity = 1.0
        widget.state.brush.radius_px = 18.0
        widget._on_stroke_started(0.5, 0.5)
        widget._on_stroke_moved(0.6, 0.55)
        widget._on_stroke_finished()

        after = composite_texture_set(widget.state.document)
        assert not np.array_equal(after["base_color"], before_albedo)
        assert not np.array_equal(after["roughness"], before_rough)
        assert not np.array_equal(after["metalness"], before_metal)

        # Undo restores exact composited channels; Redo re-applies them
        widget._handle_undo()
        restored = composite_texture_set(widget.state.document)
        assert np.array_equal(restored["base_color"], before_albedo)
        assert np.array_equal(restored["roughness"], before_rough)
        assert np.array_equal(restored["metalness"], before_metal)

        widget._handle_redo()
        redone = composite_texture_set(widget.state.document)
        assert np.array_equal(redone["base_color"], after["base_color"])

        # Add a Fill layer and exercise blend mode changes
        fill_layer = widget.state.add_fill_layer(
            "Test Fill",
            blend_mode="multiply",
            fill_color=(0.3, 0.6, 0.9, 1.0),
        )
        widget._sync_all_views()
        idx_overlay = widget.blend_mode_combo.findData("screen")
        assert idx_overlay >= 0
        widget.blend_mode_combo.setCurrentIndex(idx_overlay)
        app.processEvents()
        assert fill_layer.channel_blend_modes["base_color"] == "screen"

        # Toggle UV wireframe changes rendered image pixels around UV edges
        widget.uv_wireframe_check.setChecked(True)
        img_wf = widget.state.render_channel_rgba8("base_color")
        widget.uv_wireframe_check.setChecked(False)
        img_no_wf = widget.state.render_channel_rgba8("base_color")
        assert not np.array_equal(img_wf, img_no_wf)

        # Export packed set and verify _materialTexture R/A preservation & seam dilation
        orig_material = widget.state.document.source_maps["material"].copy()
        out_dir = tmp_path / "export"
        written = widget.state.export_packed_set(out_dir, stem="armor_test")
        assert written["albedo_dds"].is_file()
        assert written["material_dds"].is_file()
        assert written["normal_dds"].is_file()
        assert written["albedo_png"].is_file()

        from cdmw.core.texture_pipeline.inspection import parse_dds

        exported_mat_png = load_image_rgba8(written["material_png"])
        assert np.array_equal(exported_mat_png[..., 0], orig_material[..., 0])
        assert np.array_equal(exported_mat_png[..., 3], orig_material[..., 3])
        mat_info = parse_dds(written["material_dds"])
        assert mat_info.dds_format == "BC7_UNORM"
        assert mat_info.mip_count == 9
        exported_mat = load_image_rgba8(written["material_dds"])
        r_diff = np.abs(exported_mat[..., 0].astype(int) - orig_material[..., 0].astype(int))
        a_diff = np.abs(exported_mat[..., 3].astype(int) - orig_material[..., 3].astype(int))
        assert int(np.max(r_diff)) <= 6 and float(np.mean(r_diff)) <= 1.0
        assert int(np.max(a_diff)) <= 6 and float(np.mean(a_diff)) <= 1.0
        assert not np.array_equal(exported_mat[..., 1], orig_material[..., 1])
        # Verify seam dilation filled gutter corner pixel (0, 0) beyond UV island [0.12..0.88]
        exported_albedo = load_image_rgba8(written["albedo_dds"])
        assert np.any(exported_albedo[0, 0, :3] != 0)
    finally:
        widget.deleteLater()
        app.processEvents()


def test_obj_uv_loader_and_textures_workspace_pbr_studio_tab(tmp_path: Path, monkeypatch) -> None:
    app = _qt_app()
    obj_path = tmp_path / "quad.obj"
    obj_path.write_text(
        "\n".join(
            [
                "v 0 0 0",
                "v 1 0 0",
                "v 1 1 0",
                "v 0 1 0",
                "vt 0.1 0.1",
                "vt 0.9 0.1",
                "vt 0.9 0.9",
                "vt 0.1 0.9",
                "f 1/1 2/2 3/3 4/4",
            ]
        ),
        encoding="utf-8",
    )
    uvs, faces = load_mesh_uvs(obj_path)
    assert len(faces) == 2
    assert len(uvs) == 4

    settings = create_settings(settings_file_path=tmp_path / "pbr_studio.cfg")
    settings.setValue("ui/active_tool_key", "archive_browser")
    monkeypatch.setenv("CDMW_GUI_STARTUP_SMOKE", "1")
    window = MainWindow(app_context=AppContext.from_settings(settings))
    try:
        window._activate_tool_key("textures")
        textures = window.textures
        assert "pbr_studio" in textures.mode_buttons
        textures.set_texture_mode("pbr_studio")
        app.processEvents()
        assert textures.job.mode == "pbr_studio"
        assert textures.texture_pages.currentWidget() is textures.pbr_studio_container
        assert textures._pbr_studio_widget is not None
        assert isinstance(textures._pbr_studio_widget, PbrStudioWidget)
    finally:
        window._close_force_accept = True
        window.close()
        window.deleteLater()
        app.processEvents()


def test_pbr_studio_counts_uv_overlap_off_the_ui_thread_and_warns(tmp_path: Path) -> None:
    import time

    app = _qt_app()
    obj_path = tmp_path / "mirrored.obj"
    # Two quads on the same UVs, the second wound the other way: a mirrored island.
    obj_path.write_text(
        "\n".join(
            [
                "v 0 0 0", "v 1 0 0", "v 1 1 0", "v 0 1 0",
                "v 3 0 0", "v 4 0 0", "v 4 1 0", "v 3 1 0",
                "vt 0.1 0.1", "vt 0.9 0.1", "vt 0.9 0.9", "vt 0.1 0.9",
                "f 1/1 2/2 3/3 4/4",
                "f 5/1 8/4 7/3 6/2",
            ]
        ),
        encoding="utf-8",
    )
    widget = PbrStudioWidget()

    def wait_for_overlap():
        deadline = time.monotonic() + 20.0
        while widget._overlap_future is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()

    try:
        wait_for_overlap()
        demo = widget.state.current_uv_overlap()
        assert demo is not None and not demo.has_overlap
        assert widget.overlap_warning_label.isHidden()

        widget.state.load_mesh_uv_file(obj_path)
        assert widget.state.current_uv_overlap() is None
        widget._request_uv_overlap()
        assert widget._overlap_future is not None
        wait_for_overlap()
        result = widget.state.current_uv_overlap()
        assert result is not None and result.has_overlap
        assert result.mirrored_texels == result.overlap_texels > 0
        assert not widget.overlap_warning_label.isHidden()
        assert widget.overlap_warning_label.text().startswith("Warning:")
        assert "mirrored island" in widget.overlap_warning_label.text()

        widget.state.view_channel = "base_color"
        widget.state.show_uv_wireframe = False
        plain = widget.state.render_channel_rgba8()
        widget.uv_overlap_check.setChecked(True)
        tinted = widget.state.render_channel_rgba8()
        changed = np.any(tinted != plain, axis=2)
        assert np.array_equal(changed, result.mirrored_mask)

        # A result for an older layout is dropped rather than shown on the new one.
        old_key = widget.state.uv_overlap_key()
        widget.state.load_demo()
        assert widget.state.set_uv_overlap(old_key, result) is False
        assert widget.state.current_uv_overlap() is None
    finally:
        widget.shutdown_uv_overlap()
        widget.deleteLater()
        app.processEvents()
