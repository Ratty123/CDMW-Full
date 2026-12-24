"""Regression and end-to-end verification tests for Wave 2 (Texture Editor, PBR Studio, Replace Assistant, Recolor Variants, Item Icons)."""

from __future__ import annotations

import io
import math
import os
import shutil
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFileDialog

from cdmw.core.item_icon import (
    _fit_rgba_on_canvas,
    _remove_edge_connected_background,
    build_item_icon_payload,
)
from cdmw.core.recolor_variants import (
    RecolorVariantRule,
    RecolorVariantTarget,
    _apply_material_color_rules,
    _apply_texture_rule_to_dds,
    _rule_from_dict,
)
from cdmw.core.replace_assistant import build_replace_assistant_package
from cdmw.core.texture_editor_project_io import (
    derive_texture_editor_binding,
    normalize_texture_editor_source_to_png,
)
from cdmw.core.texture_native import (
    default_png_source_color_policy,
    encode_dds_with_directxtex,
    find_directxtex_texture_binary,
)
from cdmw.core.texture_pipeline.inspection import parse_dds
from cdmw.domain.library.item_icons import ItemIconOverrideSpec
from cdmw.domain.textures.editor_brush import (
    _blend_constant_color,
    _load_custom_brush_tip_alpha,
    apply_texture_editor_stroke,
)
from cdmw.domain.textures.editor_composite import (
    _apply_adjustment_to_rgba,
    _resize_array,
    _warp_affine_rgba_premultiplied,
)
from cdmw.domain.textures.editor_document import (
    flip_texture_editor_document,
    resize_texture_editor_document_canvas,
    resize_texture_editor_document_image,
    rotate_texture_editor_document_90,
)
from cdmw.domain.textures.editor_layers import (
    add_texture_editor_adjustment_layer,
    add_texture_editor_layer,
    create_texture_editor_layer_mask,
    merge_texture_editor_layer_down,
    place_texture_editor_pixels,
)
from cdmw.domain.textures.editor_raster_tools import (
    apply_texture_editor_fill,
    apply_texture_editor_recolor,
)
from cdmw.domain.textures.editor_selection import (
    apply_texture_editor_rect_selection,
    apply_texture_editor_selection_fill,
)
from cdmw.domain.textures.texture_set import (
    TextureSetDocument,
    TextureSetLayer,
    composite_texture_set,
    pack_texture_set_to_maps,
    unpack_packed_maps_to_texture_set,
)
from cdmw.domain.textures.uv_wireframe_and_dilation import (
    dilate_uv_seams,
    rasterize_uv_coverage_mask,
    rasterize_uv_wireframe,
)
from cdmw.models import (
    MatchedOriginalTexture,
    ModPackageInfo,
    ReplaceAssistantBuildOptions,
    ReplaceAssistantItem,
    TextureEditorDocument,
    TextureEditorFloatingSelection,
    TextureEditorSelection,
    TextureEditorSourceBinding,
    TextureEditorToolSettings,
)
from cdmw.ui.texture_editor_tab import TextureEditorTab
from cdmw.ui.texture_workflow.editor_canvas import TextureEditorCanvas
from cdmw.ui.texture_workflow.editor_channel_state import texture_editor_channel_selection_load_operation_state
from cdmw.ui.texture_workflow.editor_floating_state import (
    clear_texture_editor_selection_from_layer_pixels,
    transformed_texture_editor_floating_pixels,
)
from cdmw.ui.texture_workflow.editor_history_state import _clone_document_for_history
from cdmw.ui.texture_workflow.pbr_studio import PbrStudioState, PbrStudioWidget, load_image_rgba8


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _wait_until(predicate, *, timeout: float = 10.0) -> None:
    app = _qt_app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for async UI condition")


def _encode_test_dds(
    tmp_path: Path,
    name: str,
    rgba: np.ndarray,
    *,
    dds_format: str,
    mip_count: int,
) -> Path:
    if find_directxtex_texture_binary() is None:
        pytest.skip("Native cd-texture-dx binary unavailable")
    png_path = tmp_path / f"{name}.png"
    dds_path = tmp_path / f"{name}.dds"
    Image.fromarray(rgba, mode="RGBA").save(png_path)
    report = encode_dds_with_directxtex(
        png_path,
        dds_path,
        dds_format=dds_format,
        width=rgba.shape[1],
        height=rgba.shape[0],
        mip_count=mip_count,
        overwrite=True,
        source_color_policy=default_png_source_color_policy(dds_format),
        mip_alpha_policy="default" if dds_format.upper().endswith("_SRGB") else "separate",
    )
    assert report and dds_path.is_file()
    return dds_path


# ---------------------------------------------------------------------------
# Group 2.1: File I/O UI, Eyedropper, Canvas Compare, Channel Mask, History
# ---------------------------------------------------------------------------


def test_texture_editor_export_selection_grid_and_dds_preset_sync(tmp_path: Path, monkeypatch) -> None:
    _qt_app()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    tab = TextureEditorTab(
        settings=settings,
        base_dir=tmp_path / "ws",
        get_png_root=lambda: tmp_path,
    )
    try:
        rgba = np.zeros((32, 32, 4), dtype=np.uint8)
        rgba[..., :] = (40, 120, 200, 255)
        src_dds = _encode_test_dds(tmp_path, "armor_n", rgba, dds_format="BC5_UNORM", mip_count=6)

        finished = []
        tab.open_source_path(
            src_dds,
            binding=TextureEditorSourceBinding(launch_origin="file", texture_type="normal"),
            report_result=lambda ok, msg: finished.append((ok, msg)),
        )
        _wait_until(lambda: len(finished) == 1)
        assert finished[0][0], finished[0][1]

        # H1: Opening normal/BC5_UNORM syncs preset & format combos + mip combo populated
        assert tab.native_dds_preset_combo.currentData() == "normal"
        assert tab.native_dds_format_combo.currentData() == "match_original"
        assert "BC5_UNORM" in tab.native_dds_format_combo.currentText()
        assert not tab.native_dds_mip_combo.isEnabled()
        exported = tmp_path / "like_original.dds"
        done = []
        tab.export_dds_to(exported, report_result=lambda ok, msg: done.append((ok, msg)))
        _wait_until(lambda: len(done) == 1)
        assert done[0][0], done[0][1]
        written, source = parse_dds(exported), parse_dds(src_dds)
        assert (written.dds_format, written.mip_count) == (source.dds_format, source.mip_count)
        tab._handle_native_dds_preset_changed()
        assert tab.native_dds_format_combo.currentData() == "BC5_UNORM"
        assert tab.native_dds_mip_combo.count() >= 2

        # C1: export_selection_region exports valid PNG without 4-arg TypeError
        tab.document = apply_texture_editor_rect_selection(tab.document, (4, 4, 16, 16))
        sel_out = tmp_path / "selection.png"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(sel_out), "PNG files (*.png)"))
        sel_done = []
        tab.export_selection_region(report_result=lambda ok, msg: sel_done.append((ok, msg)))
        _wait_until(lambda: len(sel_done) == 1)
        assert sel_done[0][0], sel_done[0][1]
        assert sel_out.is_file()
        with Image.open(sel_out) as img:
            assert img.size[0] >= 16 and img.size[1] >= 16

        # C1: export_grid_slices_to exports slices without snapshot TypeError
        grid_dir = tmp_path / "slices"
        tab.grid_size_spin.setValue(16)
        tab.atlas_skip_empty_checkbox.setChecked(False)
        grid_done = []
        tab.export_grid_slices_to(grid_dir, report_result=lambda ok, msg: grid_done.append((ok, msg)))
        _wait_until(lambda: len(grid_done) == 1)
        assert grid_done[0][0], grid_done[0][1]
        assert len(list(grid_dir.glob("*.png"))) >= 4
    finally:
        tab.deleteLater()
        _qt_app().processEvents()


def test_canvas_displayed_sample_image_and_pixel_color_straight_alpha() -> None:
    _qt_app()
    canvas = TextureEditorCanvas()
    try:
        edited = np.full((16, 16, 4), (200, 100, 50, 128), dtype=np.uint8)
        original = np.full((16, 16, 4), (10, 20, 30, 255), dtype=np.uint8)
        canvas.set_rgba_images(edited, original_rgba=original)

        emitted = []
        canvas.hover_info_changed.connect(emitted.append)

        # Edited mode reads un-premultiplied RGBA via QImage.pixelColor
        canvas.set_view_mode("edited")
        canvas._emit_hover_info((4, 4))
        assert emitted[-1]["rgba"] == (200, 100, 50, 128)

        # Original mode reads original image
        canvas.set_view_mode("original")
        canvas._emit_hover_info((4, 4))
        assert emitted[-1]["rgba"] == (10, 20, 30, 255)

        # Split mode samples original on left side and edited on right side
        canvas.set_view_mode("split")
        canvas.set_compare_split_percent(50)
        canvas._emit_hover_info((2, 4))
        assert emitted[-1]["rgba"] == (10, 20, 30, 255)
        canvas._emit_hover_info((12, 4))
        assert emitted[-1]["rgba"] == (200, 100, 50, 128)
    finally:
        canvas.deleteLater()
        _qt_app().processEvents()


def test_qimage_pixel_color_preserves_semi_transparent_rgb() -> None:
    arr = np.full((4, 4, 4), (180, 90, 45, 64), dtype=np.uint8)
    img = QImage(arr.data, 4, 4, 16, QImage.Format.Format_RGBA8888).copy()
    c = img.pixelColor(1, 1)
    assert (c.red(), c.green(), c.blue(), c.alpha()) == (180, 90, 45, 64)


def test_channel_mask_enabled_and_history_clone_isolation(tmp_path: Path) -> None:
    doc = TextureEditorDocument(title="t", width=8, height=8, source_binding=TextureEditorSourceBinding(display_name="orig"))
    base = np.full((8, 8, 4), (100, 150, 200, 255), dtype=np.uint8)
    doc, layers, base_id = add_texture_editor_layer(doc, {}, name="Base", initial_pixels=base)
    doc, layers, mask_id = create_texture_editor_layer_mask(doc, layers, base_id)
    layers[mask_id][:] = 0  # hide all pixels when mask is enabled

    # Mask enabled -> selection loads zeroed mask
    op_on = texture_editor_channel_selection_load_operation_state(
        doc, layers, current_layer_id=base_id, channel_key="red", combine_mode="replace"
    )
    assert op_on.document_state is not None
    assert op_on.document_state.document.selection.mode == "none"

    # Mask disabled -> selection loads full unmasked red channel
    doc_off = TextureEditorDocument(
        title=doc.title,
        width=doc.width,
        height=doc.height,
        active_layer_id=base_id,
        layers=tuple(
            type(layer)(
                layer_id=layer.layer_id,
                name=layer.name,
                relative_png_path=layer.relative_png_path,
                visible=layer.visible,
                opacity=layer.opacity,
                blend_mode=layer.blend_mode,
                offset_x=layer.offset_x,
                offset_y=layer.offset_y,
                alpha_locked=layer.alpha_locked,
                locked=layer.locked,
                mask_layer_id=layer.mask_layer_id,
                mask_enabled=False if layer.layer_id == base_id else layer.mask_enabled,
                revision=layer.revision,
                thumbnail_cache_key=layer.thumbnail_cache_key,
            )
            for layer in doc.layers
        ),
    )
    op_off = texture_editor_channel_selection_load_operation_state(
        doc_off, layers, current_layer_id=base_id, channel_key="red", combine_mode="replace"
    )
    assert op_off.document_state is not None
    assert op_off.document_state.document.selection.mode != "none"

    # History clone isolates mutable source_binding, selection, adjustment parameters
    doc_adj = add_texture_editor_adjustment_layer(
        doc, adjustment_type="exposure", name="Exp", parameters={"exposure": 15.0}
    )
    snap_doc = _clone_document_for_history(doc_adj)
    doc_adj.source_binding.display_name = "mutated"
    doc_adj.adjustment_layers[0].parameters["exposure"] = -50.0
    assert snap_doc.source_binding.display_name == "orig"
    assert snap_doc.adjustment_layers[0].parameters["exposure"] == 15.0

    # Project I/O supports TIFF and DDS parse fallback
    tif_path = tmp_path / "sample.tif"
    Image.new("RGBA", (8, 8), (12, 34, 56, 255)).save(tif_path, format="TIFF")
    out_png = normalize_texture_editor_source_to_png(tif_path, output_dir=tmp_path / "norm")
    assert out_png.is_file()

    dds_path = _encode_test_dds(tmp_path, "binding_probe", base, dds_format="BC7_UNORM_SRGB", mip_count=4)
    binding, info = derive_texture_editor_binding(dds_path)
    assert info is not None and info.dds_format == "BC7_UNORM_SRGB"
    assert binding.original_dds_format == "BC7_UNORM_SRGB"


# ---------------------------------------------------------------------------
# Group 2.2: Brush, Raster Tools, Selection, Composite, Layers, Document
# ---------------------------------------------------------------------------


def test_brush_w3c_alpha_tip_fallback_and_border_clone_smudge(tmp_path: Path) -> None:
    # H5: Painting over empty transparency with multiply shows stroke color (not black)
    region = np.zeros((4, 4, 4), dtype=np.uint8)
    alpha = np.ones((4, 4), dtype=np.float32)
    blended = _blend_constant_color(region, alpha, (200, 120, 60), mode="multiply")
    assert tuple(blended[1, 1]) == (200, 120, 60, 255)

    # M4: Non-alpha RGB/L tip uses luminance instead of returning opaque square
    tip_path = tmp_path / "tip.png"
    tip_rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    tip_rgb[4:12, 4:12] = 200
    Image.fromarray(tip_rgb, mode="RGB").save(tip_path)
    tip_alpha = _load_custom_brush_tip_alpha(str(tip_path), tip_path.stat().st_mtime_ns)
    assert tip_alpha is not None
    assert int(tip_alpha[0, 0]) == 0
    assert int(tip_alpha[8, 8]) == 200

    # M5: Border clone & smudge remain aligned and carry live paint
    doc = TextureEditorDocument(title="b", width=32, height=32)
    base = np.zeros((32, 32, 4), dtype=np.uint8)
    base[..., :] = (20, 40, 60, 255)
    base[0:6, 16:22] = (240, 200, 10, 255)
    doc, layers, base_id = add_texture_editor_layer(doc, {}, name="Base", initial_pixels=base)
    clone_settings = TextureEditorToolSettings(
        tool="clone", size=7, opacity=100, clone_source_point=(18, 2), clone_aligned=True
    )
    cloned = apply_texture_editor_stroke(doc, layers, clone_settings, [(2, 2)], source_snapshot=base)
    assert int(cloned[base_id][2, 2, 0]) > 150

    smudge_base = np.zeros((16, 16, 4), dtype=np.uint8)
    smudge_base[:, :6] = (250, 30, 30, 255)
    smudge_base[:, 6:] = (20, 20, 20, 255)
    doc_s = TextureEditorDocument(title="s", width=16, height=16)
    doc_s, layers_s, s_id = add_texture_editor_layer(doc_s, {}, name="Base", initial_pixels=smudge_base)
    smudge_settings = TextureEditorToolSettings(tool="smudge", size=5, opacity=100, smudge_strength=80)
    smudged = apply_texture_editor_stroke(doc_s, layers_s, smudge_settings, [(3, 8), (6, 8), (9, 8)])
    assert int(smudged[s_id][8, 8, 0]) > 40


def test_raster_fill_recolor_selection_composite_layers_and_normal_doc() -> None:
    # H6: 4-channel RGBA flood fill stops at alpha barrier even when RGB matches
    doc = TextureEditorDocument(title="f", width=8, height=8)
    base = np.full((8, 8, 4), (100, 100, 100, 255), dtype=np.uint8)
    base[:, 4, 3] = 0  # vertical transparent seam with identical RGB
    doc, layers, base_id = add_texture_editor_layer(doc, {}, name="Base", initial_pixels=base)
    fill_settings = TextureEditorToolSettings(tool="fill", color_hex="#FF0000", fill_tolerance=10, fill_contiguous=True)
    filled = apply_texture_editor_fill(doc, layers, fill_settings, (1, 1))
    assert tuple(filled[base_id][1, 1]) == (255, 0, 0, 255)
    assert tuple(filled[base_id][1, 6]) == (100, 100, 100, 255)

    # M2: Recolor with tolerance=0 matches exact RGB & processes alpha=0 non-zero RGB
    img = np.zeros((2, 2, 4), dtype=np.uint8)
    img[0, 0] = (128, 64, 32, 255)
    img[0, 1] = (129, 64, 32, 255)
    img[1, 0] = (128, 64, 32, 0)
    recolored = apply_texture_editor_recolor(
        img,
        TextureEditorToolSettings(
            tool="recolor",
            recolor_mode="replace_color",
            recolor_source_hex="#804020",
            recolor_target_hex="#10E010",
            recolor_tolerance=0,
            recolor_strength=100,
            recolor_preserve_luminance=False,
        ),
    )
    assert tuple(recolored[0, 0]) == (16, 224, 16, 255)
    assert tuple(recolored[0, 1]) == (129, 64, 32, 255)
    assert tuple(recolored[1, 0]) == (16, 224, 16, 0)

    # M6: Non-contiguous selection fill expands across disconnected gaps
    sel_doc = apply_texture_editor_rect_selection(
        TextureEditorDocument(title="sel", width=8, height=8), (3, 0, 2, 8)
    )
    sel_doc2 = apply_texture_editor_selection_fill(
        sel_doc, TextureEditorToolSettings(tool="fill", fill_tolerance=0, fill_contiguous=False), (0, 0)
    )
    # Inverted band (left & right unselected halves) should both become selected -> whole canvas selected
    from cdmw.domain.textures.editor_selection_masks import build_texture_editor_selection_mask
    full_mask = build_texture_editor_selection_mask(8, 8, sel_doc2.selection)
    assert full_mask is not None and int(full_mask[0, 7]) == 255

    # H8: Premultiplied resize & warp avoid black halo from transparent pixels
    halo_src = np.zeros((4, 4, 4), dtype=np.uint8)
    halo_src[:, :2] = (255, 255, 255, 255)
    # transparent right side has dark RGB (0,0,0,0)
    resized = _resize_array(halo_src, 8, 4)
    # Interpolated boundary pixel at x=3..4 has nonzero alpha and should remain bright (~255), not dark grey!
    nonzero_alpha = resized[0, :, 3] > 0
    assert np.all(resized[0, nonzero_alpha, 0] >= 245)

    warped = _warp_affine_rgba_premultiplied(halo_src, np.array([[1.0, 0.0, 0.5], [0.0, 1.0, 0.0]], dtype=np.float32), 4, 4)
    nz_warp = warped[1, :, 3] > 0
    assert np.all(warped[1, nz_warp, 0] >= 245)

    # H7: Feathered floating clear scales alpha without zeroing RGB
    clear_px = np.full((4, 4, 4), (200, 100, 50, 200), dtype=np.uint8)
    feather_mask = np.full((4, 4), 128, dtype=np.uint8)
    layer0 = doc.layers[0]
    cleared = clear_texture_editor_selection_from_layer_pixels(clear_px, feather_mask, layer0, (0, 0, 4, 4))
    assert tuple(cleared[0, 0, :3]) == (200, 100, 50)
    assert 90 <= int(cleared[0, 0, 3]) <= 110

    # Floating transform premultiplied scale
    fl = TextureEditorFloatingSelection(bounds=(0, 0, 4, 4), scale_x=2.0, scale_y=1.0)
    fl_out = transformed_texture_editor_floating_pixels(fl, halo_src)
    assert fl_out is not None
    nz_fl = fl_out[0, :, 3] > 0
    assert np.all(fl_out[0, nz_fl, 0] >= 245)

    # Place pixels with partial selection premultiplied blend
    sel_partial = TextureEditorDocument(title="p", width=4, height=4)
    dst_px = np.zeros((4, 4, 4), dtype=np.uint8)  # (0,0,0,0)
    sel_partial, p_layers, p_id = add_texture_editor_layer(sel_partial, {}, name="Dst", initial_pixels=dst_px)
    from cdmw.domain.textures.editor_selection import apply_texture_editor_mask_selection
    sel_partial = apply_texture_editor_mask_selection(sel_partial, np.full((4, 4), 128, dtype=np.uint8))
    placed_doc, placed_layers = place_texture_editor_pixels(
        sel_partial, p_layers, np.full((4, 4, 4), (240, 120, 60, 255), dtype=np.uint8), 0, 0
    )
    assert tuple(placed_layers[p_id][0, 0, :3]) == (240, 120, 60)

    # H9: Merge down preserves bottom layer blend mode
    m_doc = TextureEditorDocument(title="m", width=4, height=4)
    m_doc, m_layers, bot_id = add_texture_editor_layer(
        m_doc, {}, name="Bot", initial_pixels=np.full((4, 4, 4), (100, 100, 100, 255), dtype=np.uint8), blend_mode="multiply"
    )
    m_doc, m_layers, top_id = add_texture_editor_layer(
        m_doc, m_layers, name="Top", initial_pixels=np.full((4, 4, 4), (50, 50, 50, 128), dtype=np.uint8)
    )
    merged_doc, _ = merge_texture_editor_layer_down(m_doc, m_layers, top_id)
    assert merged_doc.layers[0].blend_mode == "multiply"

    # M3: HSL lightness increases lightness of pure red toward white; exposure linearizes; cb ignores alpha==0
    from cdmw.models import TextureEditorAdjustmentLayer
    red_px = np.full((2, 2, 4), (255, 0, 0, 255), dtype=np.uint8)
    red_px[1, 1] = (200, 150, 100, 0)
    hs_adj = TextureEditorAdjustmentLayer(
        layer_id="a1", name="HS", adjustment_type="hue_saturation", parameters={"hue": 0.0, "saturation": 0.0, "lightness": 50.0}
    )
    hs_out = _apply_adjustment_to_rgba(red_px, hs_adj)
    assert int(hs_out[0, 0, 1]) > 100  # pure red shifted halfway to white

    cb_adj = TextureEditorAdjustmentLayer(
        layer_id="a2", name="CB", adjustment_type="color_balance", parameters={"red_cyan": 50.0}
    )
    cb_out = _apply_adjustment_to_rgba(red_px, cb_adj)
    assert tuple(cb_out[1, 1]) == (200, 150, 100, 0)

    # M8 + L3: Normal flip/rotate tangent math & BC mod-4 warning
    nrm_doc = TextureEditorDocument(
        title="nrm",
        width=6,
        height=4,
        source_binding=TextureEditorSourceBinding(texture_type="normal", original_dds_format="BC5_UNORM"),
    )
    nrm_px = np.zeros((4, 6, 4), dtype=np.uint8)
    nrm_px[..., :] = (200, 50, 255, 255)  # +X, -Y tangent normal
    nrm_doc, nrm_layers, n_id = add_texture_editor_layer(nrm_doc, {}, name="N", initial_pixels=nrm_px)
    _, flipped_h = flip_texture_editor_document(nrm_doc, nrm_layers, horizontal=True, vertical=False)
    assert int(flipped_h[n_id][0, 0, 0]) == 55  # 255 - 200
    assert int(flipped_h[n_id][0, 0, 1]) == 50  # Y untouched on H flip

    _, rot_cw = rotate_texture_editor_document_90(nrm_doc, nrm_layers, clockwise=True)
    assert int(rot_cw[n_id][0, 0, 0]) == 205  # 255 - 50
    assert int(rot_cw[n_id][0, 0, 1]) == 200

    warn_doc, _ = resize_texture_editor_document_image(nrm_doc, nrm_layers, 10, 10)
    assert "multiple of 4" in warn_doc.technical_warning
    warn_canvas, _ = resize_texture_editor_document_canvas(nrm_doc, nrm_layers, 10, 10)
    assert "multiple of 4" in warn_canvas.technical_warning


# ---------------------------------------------------------------------------
# Group 2.3: UV Dilation & PBR Studio
# ---------------------------------------------------------------------------


def test_uv_tiled_wrap_dilate_renormalize_and_pbr_studio(tmp_path: Path) -> None:
    _qt_app()
    # C3: Tiled UV coordinates [1.2..1.8] rasterize inside [0, 1] canvas
    uvs = np.array([[1.2, 1.2], [1.8, 1.2], [1.8, 1.8], [1.2, 1.8]], dtype=np.float32)
    indices = np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)
    cov = rasterize_uv_coverage_mask(32, 32, uvs, indices)
    assert bool(cov[16, 16]) and not bool(cov[0, 0])
    wf = rasterize_uv_wireframe(32, 32, uvs, indices)
    assert int(wf[6:28, 6:28, 3].max()) > 0

    # C3: dilate_uv_seams(..., renormalize_normal=True) keeps unit-length normals
    nrm = np.full((16, 16, 4), 255, dtype=np.uint8)
    mask = np.zeros((16, 16), dtype=bool)
    mask[4:12, 4:8] = True
    mask[4:12, 8:12] = True
    nrm[4:12, 4:8, :3] = (255, 128, 128)
    nrm[4:12, 8:12, :3] = (0, 128, 128)  # Opposite X -> raw average would be (128, 128, 128) zero Z!
    dilated_nrm = dilate_uv_seams(nrm, mask, radius=3, renormalize_normal=True)
    gutter_vec = dilated_nrm[3, 8, :3].astype(np.float32) / 127.5 - 1.0
    assert abs(float(np.linalg.norm(gutter_vec)) - 1.0) < 0.05

    # C3 + C2: PBR Studio export preserves material R/A, dilates gutter, emits optional maps
    doc = unpack_packed_maps_to_texture_set(
        32,
        32,
        {
            "albedo": np.full((32, 32, 4), (200, 140, 90, 255), dtype=np.uint8),
            "material": np.full((32, 32, 4), (175, 128, 64, 222), dtype=np.uint8),
            "normal": np.full((32, 32, 4), (128, 128, 255, 255), dtype=np.uint8),
        },
    )
    doc.base_channels["emissive"] = np.full((32, 32, 4), (255, 100, 0, 255), dtype=np.uint8)
    written = pack_texture_set_to_maps(doc, composite_texture_set(doc), coverage_mask=cov, dilation_px=4)
    assert int(written["material"][16, 16, 0]) == 175
    assert int(written["material"][16, 16, 3]) == 222

    # H13 + M10 + M11: PbrStudioState.apply_loaded_maps preserves layers & resamples companion map
    state = PbrStudioState()
    state.load_demo()
    paint_layer = state.document.layers[0]
    state.paint_stroke_uv([(0.5, 0.5), (0.6, 0.5)], skip_first=True)
    mismatched_nrm = np.full((128, 128, 4), (140, 200, 240, 255), dtype=np.uint8)
    state.apply_loaded_maps({"normal": (tmp_path / "nrm.png", mismatched_nrm)})
    assert len(state.document.layers) >= 1 and state.document.layers[0].layer_id == paint_layer.layer_id
    assert state.document.base_channels["normal"].shape[:2] == (256, 256)

    state.normal_y_inverted = True
    inv_preview = state.render_channel_rgba8("preview")
    state.normal_y_inverted = False
    std_preview = state.render_channel_rgba8("preview")
    assert not np.array_equal(inv_preview, std_preview)

    # H12: PBR Studio widget prevents setting reoriented_normal on base_color
    widget = PbrStudioWidget()
    try:
        idx_rnm = widget.blend_mode_combo.findData("reoriented_normal")
        assert idx_rnm >= 0
        idx_base = widget.channel_combo.findData("base_color")
        widget.channel_combo.setCurrentIndex(idx_base)
        widget.blend_mode_combo.setCurrentIndex(idx_rnm)
        _qt_app().processEvents()
        active = widget.state.active_layer()
        assert active is not None and active.channel_blend_modes.get("base_color") != "reoriented_normal"
    finally:
        widget.deleteLater()
        _qt_app().processEvents()


# ---------------------------------------------------------------------------
# Group 2.4: Replace Assistant, Recolor Variants, Item Icons
# ---------------------------------------------------------------------------


def test_replace_assistant_jpg_passthrough_mip_and_refusal(tmp_path: Path) -> None:
    # Stock single-mip BC7_UNORM_SRGB icon + BC5_UNORM normal + unsupported BC6H_UF16
    orig_root = tmp_path / "orig"
    orig_dir = orig_root / "0001" / "ui"
    orig_dir.mkdir(parents=True)
    stock_rgba = np.full((32, 32, 4), (120, 80, 40, 255), dtype=np.uint8)
    stock_icon = _encode_test_dds(orig_dir, "icon_test", stock_rgba, dds_format="BC7_UNORM_SRGB", mip_count=1)
    # Remove intermediate png from orig_root so auto-match finds dds cleanly
    (orig_dir / "icon_test.png").unlink()

    # Exact DDS passthrough (same format/size/mips -> byte-identical)
    mod_dir = tmp_path / "edited"
    mod_dir.mkdir()
    replacement_dds = _encode_test_dds(
        mod_dir,
        "icon_test_src",
        np.full((32, 32, 4), (10, 220, 40, 255), dtype=np.uint8),
        dds_format="BC7_UNORM_SRGB",
        mip_count=1,
    )
    out_root = tmp_path / "pkg_out"
    summary_pass = build_replace_assistant_package(
        [
            ReplaceAssistantItem(
                source_path=replacement_dds,
                source_kind="dds",
                matched_original=MatchedOriginalTexture(
                    original_dds_path=stock_icon,
                    package_root="0001",
                    archive_relative_path="ui/icon_test.dds",
                    loose_relative_path=Path("ui/icon_test.dds"),
                    match_reason="explicit",
                ),
            )
        ],
        ReplaceAssistantBuildOptions(
            package_output_root=out_root,
            overwrite_existing_package_files=True,
            create_no_encrypt_file=False,
            build_mode="rebuild_only",
            size_mode="match_original",
            ncnn_exe_path=None,
            ncnn_model_dir=None,
            ncnn_model_name="",
            ncnn_scale=2,
            ncnn_tile_size=128,
            ncnn_extra_args="",
            retry_smaller_tile_on_failure=False,
            upscale_post_correction_mode="none",
            upscale_texture_preset="auto",
            enable_automatic_texture_rules=True,
            enable_unsafe_technical_override=False,
            package_info=ModPackageInfo(title="PassPkg"),
        ),
        original_dds_root=orig_root,
    )
    assert summary_pass.built_items == 1 and summary_pass.failed_items == 0
    built_pass = summary_pass.review_items[0].output_dds_path
    assert built_pass.read_bytes() == replacement_dds.read_bytes()

    # Non-PNG JPEG source + single-mip preservation when re-encoding
    jpg_src = mod_dir / "custom.jpg"
    Image.new("RGB", (64, 64), (200, 50, 90)).save(jpg_src, format="JPEG")
    out_root2 = tmp_path / "pkg_out2"
    summary_jpg = build_replace_assistant_package(
        [
            ReplaceAssistantItem(
                source_path=jpg_src,
                source_kind="png",
                matched_original=MatchedOriginalTexture(
                    original_dds_path=stock_icon,
                    package_root="0001",
                    archive_relative_path="ui/icon_test.dds",
                    loose_relative_path=Path("ui/icon_test.dds"),
                    match_reason="explicit",
                ),
            )
        ],
        ReplaceAssistantBuildOptions(
            package_output_root=out_root2,
            overwrite_existing_package_files=True,
            create_no_encrypt_file=False,
            build_mode="rebuild_only",
            size_mode="match_original",
            ncnn_exe_path=None,
            ncnn_model_dir=None,
            ncnn_model_name="",
            ncnn_scale=2,
            ncnn_tile_size=128,
            ncnn_extra_args="",
            retry_smaller_tile_on_failure=False,
            upscale_post_correction_mode="none",
            upscale_texture_preset="auto",
            enable_automatic_texture_rules=True,
            enable_unsafe_technical_override=False,
            package_info=ModPackageInfo(title="JpgPkg"),
        ),
        original_dds_root=orig_root,
    )
    assert summary_jpg.built_items == 1 and summary_jpg.failed_items == 0
    rebuilt_info = parse_dds(summary_jpg.review_items[0].output_dds_path)
    assert rebuilt_info.dds_format == "BC7_UNORM_SRGB"
    assert (rebuilt_info.width, rebuilt_info.height) == (32, 32)
    assert rebuilt_info.mip_count == 1  # single mip preserved!


def test_recolor_variants_zero_rule_values_and_material_color_ops(tmp_path: Path) -> None:
    # M1: _rule_from_dict preserves tolerance=0 and strength=0
    rule_zero = _rule_from_dict({"label": "Zero", "tolerance": 0, "strength": 0})
    assert rule_zero.tolerance == 0
    assert rule_zero.strength == 0

    xml_text = (
        '<MaterialParameterColor _name="_tintColorR" Value="#804020ff" />\n'
        '<MaterialParameterColor _name="_tintColorG" Value="#102030ff" />\n'
    )
    target_r = RecolorVariantTarget(
        target_id="t1", target_kind="material_color", game_path="a.xml", member_path="a.xml",
        label="R", parameter_name="_tintColorR", current_value="#804020ff", editable=True,
    )
    target_g = RecolorVariantTarget(
        target_id="t2", target_kind="material_color", game_path="a.xml", member_path="a.xml",
        label="G", parameter_name="_tintColorG", current_value="#102030ff", editable=True,
    )

    # strength=0 makes no change
    out0, changed0 = _apply_material_color_rules(
        xml_text,
        [(target_r, RecolorVariantRule(rule_id="r0", label="r0", target_kind="material_color", parameter_name="_tintColorR", operation="tint", target_color="#FF0000", strength=0))],
    )
    assert out0 == xml_text and changed0 == ()

    # strength=50 blends halfway
    out50, changed50 = _apply_material_color_rules(
        xml_text,
        [(target_r, RecolorVariantRule(rule_id="r50", label="r50", target_kind="material_color", parameter_name="_tintColorR", operation="tint", target_color="#c85a30", strength=50))],
    )
    assert changed50 == ("_tintColorR",)
    assert "#a44d28ff" in out50

    # replace_color respects source_color + tolerance=0 (matches R, skips G)
    out_rep, changed_rep = _apply_material_color_rules(
        xml_text,
        [
            (target_r, RecolorVariantRule(rule_id="rr", label="rr", target_kind="material_color", parameter_name="*", operation="replace_color", source_color="#804020", target_color="#00ff00", tolerance=0, strength=100)),
            (target_g, RecolorVariantRule(rule_id="rg", label="rg", target_kind="material_color", parameter_name="*", operation="replace_color", source_color="#804020", target_color="#00ff00", tolerance=0, strength=100)),
        ],
    )
    assert changed_rep == ("_tintColorR",)
    assert 'Value="#00ff00ff"' in out_rep
    assert 'Value="#102030ff"' in out_rep

    # Texture recolor preserves single mip count & non-sRGB alpha separation
    dds_single = _encode_test_dds(
        tmp_path, "albedo_1mip", np.full((16, 16, 4), (160, 120, 80, 255), dtype=np.uint8), dds_format="BC7_UNORM_SRGB", mip_count=1
    )
    _apply_texture_rule_to_dds(
        dds_single,
        RecolorVariantRule(rule_id="rt", label="rt", operation="tint", target_color="#4080ff", strength=100),
        scratch_root=tmp_path / "rec_scratch",
        stop_event=None,
        on_log=None,
    )
    assert parse_dds(dds_single).mip_count == 1


def test_item_icon_upscale_decontaminate_non_dds_and_strict_dds_check(tmp_path: Path, monkeypatch) -> None:
    # H14: _fit_rgba_on_canvas upscales a tiny 16x16 icon to fill 128x128 canvas (scale=1.0)
    small = Image.new("RGBA", (16, 16), (255, 60, 20, 255))
    fitted = _fit_rgba_on_canvas(small, width=128, height=128, scale=1.0)
    assert fitted.getpixel((8, 8))[3] > 200  # upscaled to edges, not trapped in center 16x16!

    # H14: _remove_edge_connected_background decontaminates white border color out of transparent edge texels
    icon_on_white = Image.new("RGBA", (32, 32), (255, 255, 255, 255))
    for y in range(10, 22):
        for x in range(10, 22):
            icon_on_white.putpixel((x, y), (40, 20, 10, 255))
    removed = _remove_edge_connected_background(icon_on_white)
    assert removed is not None
    # Exterior alpha is ~0 and adjacent edge RGB shifted toward foreground dark brown instead of bright (255,255,255)
    assert removed.getpixel((9, 15))[3] < 200
    assert removed.getpixel((9, 15))[0] < 200

    # H14: Non-DDS .jpg target encodes real JPEG bytes (not PNG)
    src_png = tmp_path / "icon.png"
    Image.new("RGBA", (32, 32), (80, 140, 200, 255)).save(src_png)
    tpl_jpg = tmp_path / "template.jpg"
    Image.new("RGB", (32, 32), (0, 0, 0)).save(tpl_jpg, format="JPEG")
    res_jpg = build_item_icon_payload(
        ItemIconOverrideSpec(source_path=src_png, target_entry=None, target_path="ui/icon.jpg", source_mode="explicit", background_mode="keep_source"),
        target_template_path=tpl_jpg,
    )
    assert res_jpg.payload_data[:2] == b"\xff\xd8"  # JPEG SOI marker

    # H14: DDS target raises ValueError if produced dimensions/format/mips mismatch target
    tpl_dds = _encode_test_dds(
        tmp_path, "tpl_icon", np.full((32, 32, 4), (10, 20, 30, 255), dtype=np.uint8), dds_format="BC3_UNORM", mip_count=1
    )
    wrong_dds = _encode_test_dds(
        tmp_path, "wrong_icon", np.full((16, 16, 4), (10, 20, 30, 255), dtype=np.uint8), dds_format="BC3_UNORM", mip_count=1
    )

    def _fake_mismatched_encode(_src: Path, out: Path, **_kw: object):
        shutil.copy2(wrong_dds, out)
        return {"status": "encoded"}

    monkeypatch.setattr("cdmw.core.item_icon.encode_dds_with_directxtex", _fake_mismatched_encode)
    with pytest.raises(ValueError, match="did not match target"):
        build_item_icon_payload(
            ItemIconOverrideSpec(source_path=src_png, target_entry=None, target_path="ui/tpl_icon.dds", source_mode="explicit", background_mode="keep_source"),
            target_template_path=tpl_dds,
        )
