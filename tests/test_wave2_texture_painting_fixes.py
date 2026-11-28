"""Focused Wave 2 regression tests for Texture Editor, PBR Studio, and Create New Painting fixes."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from cdmw.core.painting_picture import (
    FIT_WHOLE,
    compose_picture,
    find_canvas,
    fit_picture_to_size,
    load_picture,
    plan_picture_texture,
)
from cdmw.core.texture_decode_cache import preview_sidecar_path, publish_preview_pair
from cdmw.domain.textures.editor_brush import apply_texture_editor_stroke
from cdmw.domain.textures.editor_layers import merge_texture_editor_layer_down
from cdmw.domain.textures.editor_presets import resolve_texture_editor_dds_preset
from cdmw.domain.textures.output import apply_automatic_texture_rule_adjustments
from cdmw.domain.textures.semantics import TextureUpscaleDecision
from cdmw.models import (
    DdsInfo,
    DdsOutputSettings,
    TextureEditorAdjustmentLayer,
    TextureEditorDocument,
    TextureEditorFloatingSelection,
    TextureEditorLayer,
    TextureEditorSelection,
    TextureEditorToolSettings,
)
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.ui.texture_workflow.editor_floating_state import with_composited_floating_selection
from cdmw.ui.texture_workflow.editor_history_state import (
    build_texture_editor_delta_history_record,
    texture_editor_history_record_application_state,
)
from cdmw.ui.texture_workflow.editor_tool_state import (
    texture_editor_layer_stroke_state,
    texture_editor_recolor_layer_state,
)


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_edit_mask_paint_erase_fill_gradient_and_undo_round_trip(tmp_path: Path) -> None:
    doc = TextureEditorDocument(
        title="mask_test",
        width=64,
        height=64,
        workspace_root=tmp_path,
        layers=(
            TextureEditorLayer(
                "base",
                "Base",
                "layers/base.png",
                alpha_locked=True,
                mask_layer_id="mask",
                mask_enabled=True,
            ),
        ),
        active_layer_id="base",
    )
    pixels = {
        "base": np.full((64, 64, 4), 200, dtype=np.uint8),
        "mask": np.full((64, 64, 4), 255, dtype=np.uint8),
    }
    paint_settings = TextureEditorToolSettings(tool="paint", color_hex="#000000", size=12, hardness=100)
    state = texture_editor_layer_stroke_state(
        doc,
        pixels,
        paint_settings,
        [(32, 32)],
        layer_id="mask",
        editing_mask_target=True,
        selection_bounds=None,
        layer_canvas_bounds=(0, 0, 64, 64),
        brush_dirty_bounds=(20, 20, 24, 24),
    )
    assert state is not None
    after_paint = state.layer_pixels["mask"]
    assert tuple(int(v) for v in after_paint[32, 32]) == (0, 0, 0, 0)
    assert state.document.layers[0].revision > doc.layers[0].revision

    record = build_texture_editor_delta_history_record(
        label=state.history_label,
        before_document=doc,
        after_document=state.document,
        before_layer_pixels=state.before_layer_pixels,
        after_layer_pixels=state.layer_pixels,
        kind=state.kind,
        timestamp=0.0,
        dirty_bounds=state.dirty_bounds,
        tracked_layer_ids=state.tracked_layer_ids,
    )
    undone = texture_editor_history_record_application_state(record, direction="before", current_layer_pixels=state.layer_pixels)
    assert tuple(int(v) for v in undone.layer_pixels["mask"][32, 32]) == (255, 255, 255, 255)

    fill_settings = TextureEditorToolSettings(tool="fill", color_hex="#808080", opacity=100.0)
    fill_state = texture_editor_layer_stroke_state(
        doc,
        {k: v.copy() for k, v in pixels.items()},
        fill_settings,
        [(10, 10)],
        layer_id="mask",
        editing_mask_target=True,
        selection_bounds=None,
        layer_canvas_bounds=(0, 0, 64, 64),
        brush_dirty_bounds=None,
    )
    assert fill_state is not None
    assert 125 <= int(fill_state.layer_pixels["mask"][10, 10, 3]) <= 131
    assert np.array_equal(fill_state.layer_pixels["mask"][..., 0], fill_state.layer_pixels["mask"][..., 3])

    locked_doc = replace(doc, layers=(replace(doc.layers[0], locked=True),))
    assert texture_editor_layer_stroke_state(
        locked_doc,
        {k: v.copy() for k, v in pixels.items()},
        paint_settings,
        [(32, 32)],
        layer_id="mask",
        editing_mask_target=True,
        selection_bounds=None,
        layer_canvas_bounds=(0, 0, 64, 64),
        brush_dirty_bounds=(20, 20, 24, 24),
    ) is None


def test_partial_opacity_brush_over_transparent_pixels_has_no_dark_halo(tmp_path: Path) -> None:
    doc = TextureEditorDocument(
        title="cap_test",
        width=32,
        height=32,
        workspace_root=tmp_path,
        layers=(TextureEditorLayer("base", "Base", "layers/base.png"),),
        active_layer_id="base",
    )
    canvas = np.zeros((32, 32, 4), dtype=np.uint8)
    canvas[2, 2] = (10, 20, 30, 0)
    settings = TextureEditorToolSettings(tool="paint", color_hex="#FF0000", size=12, hardness=100, opacity=50.0)
    out = apply_texture_editor_stroke(doc, {"base": canvas}, settings, [(12, 12)])
    center = out["base"][12, 12]
    assert int(center[0]) >= 245 and int(center[1]) == 0 and int(center[2]) == 0
    assert 120 <= int(center[3]) <= 135
    assert tuple(int(v) for v in out["base"][2, 2]) == (10, 20, 30, 0)


def test_recolor_offset_selection_locked_and_merge_down_rules(tmp_path: Path) -> None:
    doc = TextureEditorDocument(
        title="ops",
        width=40,
        height=40,
        workspace_root=tmp_path,
        layers=(
            TextureEditorLayer("bottom", "Bottom", "layers/b.png", visible=True),
            TextureEditorLayer("top", "Top", "layers/t.png", offset_x=10, offset_y=10, visible=True),
        ),
        adjustment_layers=(
            TextureEditorAdjustmentLayer("adj", "Hue", "hue_saturation", mask_layer_id="top"),
        ),
        active_layer_id="top",
        selection=TextureEditorSelection(mode="rect", rect=(10, 10, 10, 10)),
    )
    pixels = {
        "bottom": np.full((40, 40, 4), 255, dtype=np.uint8),
        "top": np.full((20, 20, 4), 200, dtype=np.uint8),
    }
    recolor_settings = TextureEditorToolSettings(recolor_mode="tint", recolor_target_hex="#FF0000", recolor_strength=100.0)
    recolored = texture_editor_recolor_layer_state(
        doc,
        pixels,
        recolor_settings,
        layer_id="top",
        dirty_bounds=(10, 10, 10, 10),
    )
    assert recolored is not None
    assert not np.array_equal(recolored.layer_pixels["top"][5, 5], pixels["top"][5, 5])
    assert np.array_equal(recolored.layer_pixels["top"][15, 15], pixels["top"][15, 15])

    hidden_doc = replace(doc, layers=(doc.layers[0], replace(doc.layers[1], visible=False)))
    merged_hidden_doc, _ = merge_texture_editor_layer_down(hidden_doc, pixels, "top")
    assert len(merged_hidden_doc.layers) == 2

    merged_doc, _ = merge_texture_editor_layer_down(doc, pixels, "top")
    assert len(merged_doc.layers) == 1
    assert merged_doc.adjustment_layers[0].mask_layer_id == "bottom"

    floating_doc = replace(
        doc,
        active_layer_id="bottom",
        floating_selection=TextureEditorFloatingSelection(source_layer_id="bottom", bounds=(0, 0, 5, 5)),
    )
    floating_arr = np.zeros((5, 5, 4), dtype=np.uint8)
    floating_arr[..., :] = (0, 255, 0, 255)
    _composed_doc, composed = with_composited_floating_selection(floating_doc, pixels, floating_arr)
    floating_layer_id = _composed_doc.layers[-1].layer_id
    assert tuple(int(v) for v in composed[floating_layer_id][2, 2]) == (0, 255, 0, 255)
    assert tuple(int(v) for v in pixels["bottom"][2, 2]) == (255, 255, 255, 255)


def test_output_color_policy_cache_overwrite_and_mip_alpha(tmp_path: Path) -> None:
    dds_srgb = DdsInfo(width=16, height=16, mip_count=1, dds_format="BC7_UNORM_SRGB", source_path=tmp_path / "armor_alb.dds")
    dds_lin = DdsInfo(width=16, height=16, mip_count=1, dds_format="BC5_UNORM", source_path=tmp_path / "armor_n.dds")
    out_srgb = apply_automatic_texture_rule_adjustments(
        DdsOutputSettings(dds_format="BC7_UNORM_SRGB", mip_count=1, width=16, height=16, resize_to_dimensions=False),
        Path("armor_alb.dds"),
        dds_srgb,
        has_alpha=False,
        preset="realesrgan_4x",
        semantic_decision=TextureUpscaleDecision(
            path="armor_alb.dds",
            texture_type="color",
            semantic_subtype="albedo",
            semantic_confidence=95,
            should_upscale=True,
            recommended_colorspace="srgb",
            format_strategy="srgb_color",
            recommended_dds_format="BC7_UNORM_SRGB",
            alpha_mode="none",
            preserve_alpha=False,
        ),
    )
    out_lin = apply_automatic_texture_rule_adjustments(
        DdsOutputSettings(dds_format="BC5_UNORM", mip_count=1, width=16, height=16, resize_to_dimensions=False),
        Path("armor_n.dds"),
        dds_lin,
        has_alpha=False,
        preset="realesrgan_4x",
        semantic_decision=TextureUpscaleDecision(
            path="armor_n.dds",
            texture_type="normal",
            semantic_subtype="tangent_normal",
            semantic_confidence=95,
            should_upscale=True,
            recommended_colorspace="linear",
            format_strategy="linear_normal",
            recommended_dds_format="BC5_UNORM",
            alpha_mode="none",
            preserve_alpha=False,
        ),
    )
    assert out_srgb.source_color_policy == "assume_srgb"
    assert out_lin.source_color_policy == "ignore_srgb_metadata"

    assert resolve_texture_editor_dds_preset("normal", width=16, height=16).mip_alpha_policy == "separate"
    assert resolve_texture_editor_dds_preset("mask_packed", width=16, height=16).mip_alpha_policy == "separate"
    assert resolve_texture_editor_dds_preset("base_color", width=16, height=16).mip_alpha_policy == "default"

    staged = tmp_path / "staged.png"
    final = tmp_path / "final.png"
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(staged)
    Image.new("RGBA", (4, 4), (0, 255, 0, 255)).save(final)
    old_bytes = final.read_bytes()
    preview_sidecar_path(final).write_text('{"status": "ok"}', encoding="utf-8")
    publish_preview_pair(staged, final, {"status": "ok", "width": 4, "height": 4}, overwrite=False)
    assert final.read_bytes() == old_bytes
    publish_preview_pair(staged, final, {"status": "ok", "width": 4, "height": 4}, overwrite=True)
    assert final.read_bytes() != old_bytes


def test_painting_picture_exif_alpha_16bit_oom_and_clamped_aspect(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    jpg_path = tmp_path / "rotated.jpg"
    Image.new("RGB", (20, 10), (10, 200, 30)).save(jpg_path, exif=exif)
    assert load_picture(jpg_path).size == (10, 20)

    arr16 = np.array([[0, 65535], [32768, 16384]], dtype=np.uint16)
    png16 = tmp_path / "gray16.png"
    Image.fromarray(arr16).save(png16)
    loaded16 = np.asarray(load_picture(png16))
    assert tuple(int(v) for v in loaded16[0, 0]) == (0, 0, 0)
    assert tuple(int(v) for v in loaded16[0, 1]) == (255, 255, 255)
    assert 120 <= int(loaded16[1, 0, 0]) <= 135

    rgba = np.zeros((16, 16, 4), dtype=np.uint8)
    rgba[:, :8] = (200, 40, 20, 255)
    rgba_path = tmp_path / "alpha.png"
    Image.fromarray(rgba, mode="RGBA").save(rgba_path)
    loaded_alpha = np.asarray(load_picture(rgba_path))
    assert int(loaded_alpha[8, 12, 0]) >= 180

    wide = Image.new("RGB", (10000, 4), (40, 80, 120))
    fitted = fit_picture_to_size(wide, (64, 64), fit=FIT_WHOLE)
    assert fitted.size == (64, 64)

    u0, v0, u1, v1 = -0.5, 0.0, 0.5, 1.0
    sub = SubMesh(
        name="pic",
        material="pic",
        vertices=[(-1.0, 0.5, 0.0), (1.0, 0.5, 0.0), (-1.0, -0.5, 0.0), (1.0, -0.5, 0.0)],
        uvs=[(u0, v0), (u1, v0), (u0, v1), (u1, v1)],
        faces=[(0, 1, 2), (1, 3, 2)],
    )
    mesh = ParsedMesh(path="object/frames/test.pam", format="pam", submeshes=[sub])
    canvas = find_canvas(mesh, ["pic"])
    assert canvas.size_m == pytest.approx((2.0, 1.0))
    plan = plan_picture_texture((256, 256), canvas)
    assert plan.aspect == pytest.approx(1.0, abs=1e-3)
    composed = compose_picture(Image.new("RGB", (64, 64), (10, 20, 30)), plan, fit=FIT_WHOLE)
    assert composed.size == (256, 256)


def test_painting_dialog_locks_controls_during_build_and_language_switch(monkeypatch) -> None:
    from PySide6.QtCore import QObject, Signal
    from cdmw.ui.new_item.painting_dialog import PaintingDialog

    _qt_app()

    class _StubController(QObject):
        log_message = Signal(str)
        snapshot = object()

        def start_painting_frames(self, on_done, on_error, on_cancel=None):
            catalogue = SimpleNamespace(frames=[], left_out=())
            on_done((catalogue, {}))
            return True

        def cancel_operation(self, _lane):
            pass

    dialog = PaintingDialog(_StubController())
    try:
        front_calls = []
        monkeypatch.setattr(dialog, "_request_preview", lambda: front_calls.append(True))
        dialog._language_changed(1)
        assert not front_calls

        dialog._set_building(True)
        for widget in (
            dialog.build_button,
            dialog.painting_list,
            dialog.add_button,
            dialog.frame,
            dialog.choose_picture,
            dialog.fit,
            dialog.language,
            dialog.name,
            dialog.description,
            dialog.mod_name,
            dialog.folder,
            dialog.choose_folder,
            dialog.loose_files,
        ):
            assert not widget.isEnabled()
        assert dialog.cancel_button.isEnabled()
    finally:
        dialog.request_shutdown()
        dialog.close()
        dialog.deleteLater()
