"""Texture job inputs and destructive edits preserve the composite the user sees."""
import time

import numpy as np
from PIL import Image
import pytest

from cdmw.core.texture_editor_project_io import save_texture_editor_project
from cdmw.domain.textures.editor_composite import flatten_texture_editor_layers as flatten
from cdmw.domain.textures.editor_document import crop_texture_editor_document_to_selection
from cdmw.domain.textures.editor_layers import merge_texture_editor_layer_down
from cdmw.models import (
    TextureEditorAdjustmentLayer, TextureEditorDocument, TextureEditorLayer,
    TextureEditorSelection, TextureEditorSourceBinding,
)
from cdmw.ui.texture_workflow.job_operations import TextureJobOperationsMixin
from cdmw.ui.texture_workflow.workspace_ui import TextureJobUiMixin
from tests.test_texture_editor_build_steps import _app, _close, _editor


class _Workspace(TextureJobOperationsMixin):
    """Use the production session synchronization and input selection with no list widget."""
    _syncing_texture_assets = False
    _synchronize_texture_job = TextureJobUiMixin._synchronize_texture_job

    def _refresh_texture_assets(self):
        pass


def _layer(key, **kwargs):
    return TextureEditorLayer(key, key, key + ".png", **kwargs)


def _pixels(value, width=8):
    return np.full((8, width, 4), (value, value, value, 255), np.uint8)


@pytest.mark.parametrize("clear", [False, True], ids=["reopen", "clear-history"])
def test_conversion_receives_edited_pixels_at_history_zero(tmp_path, clear):
    source = tmp_path / "coat.dds"
    Image.fromarray(_pixels(40)).save(source)
    binding = TextureEditorSourceBinding(
        source_path=str(source), original_dds_path=str(source), relative_path="coat.dds",
    )
    doc = TextureEditorDocument("coat", 8, 8, active_layer_id="a", layers=(_layer("a"),),
                                source_binding=binding)
    project = tmp_path / "coat.ctfedit.json"
    save_texture_editor_project(doc, {"a": _pixels(210)}, project)
    app = _app()
    editor = _editor(tmp_path)
    workspace = _Workspace()
    workspace.editor_container = editor
    workspace.job = editor.job
    try:
        results = []
        editor.load_project(project, report_result=lambda *args: results.append(args))
        deadline = time.monotonic() + 10
        while editor._busy() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert results and results[0][0], results
        if clear:
            editor.duplicate_layer()
            assert workspace.capture_texture_job_inputs()[0].document is not None
            editor.clear_history()
        assert editor.history_index == 0
        expected = flatten(editor.document, editor.layer_pixels)
        assert expected[0, 0].tolist() == [210, 210, 210, 255]
        item, = workspace.capture_texture_job_inputs()
        if item.document is None:
            # This is the original-file branch in write_texture_job_input.
            from cdmw.services.texture_job_service import write_texture_job_input
            out = tmp_path / "output.dds"
            write_texture_job_input(item, out, stop_event=None)
            with Image.open(out) as image:
                actual = np.asarray(image.convert("RGBA")).copy()
        else:
            actual = flatten(item.document, item.layer_pixels)
        assert np.array_equal(actual, expected), (actual[0, 0], expected[0, 0])
    finally:
        _close(editor)


@pytest.mark.parametrize("kind", ["normal", "mask_packed", "mask", "roughness"])
@pytest.mark.parametrize("alpha", [0, 1, 255])
def test_image_size_keeps_low_alpha_data_channels_after_save(tmp_path, kind, alpha):
    from cdmw.core.texture_editor_project_io import load_texture_editor_project
    from cdmw.domain.textures.editor_document import resize_texture_editor_document_image

    doc = TextureEditorDocument("material", 8, 8, active_layer_id="a", layers=(_layer("a"),),
                                source_binding=TextureEditorSourceBinding(texture_type=kind))
    pixel = (72, 152, 231, alpha)
    resized, layers = resize_texture_editor_document_image(doc, {"a": np.full((8, 8, 4), pixel, np.uint8)}, 4, 4)
    path = tmp_path / "small.ctfedit.json"
    save_texture_editor_project(resized, layers, path)
    stored, restored, _ = load_texture_editor_project(path)
    np.testing.assert_array_equal(flatten(stored, restored), np.full((4, 4, 4), pixel, np.uint8))


def test_image_size_still_filters_transparent_colour_edges():
    from cdmw.domain.textures.editor_document import resize_texture_editor_document_image

    doc = TextureEditorDocument("color", 2, 1, active_layer_id="a", layers=(_layer("a"),),
                                source_binding=TextureEditorSourceBinding(texture_type="base_color"))
    pixels = np.array([[[255, 0, 0, 255], [0, 255, 0, 0]]], np.uint8)
    _, layers = resize_texture_editor_document_image(doc, {"a": pixels}, 1, 1)
    assert tuple(layers["a"][0, 0]) == (255, 0, 0, 128)


def test_crop_keeps_a_masked_adjustment_off_pixels_outside_its_mask():
    doc = TextureEditorDocument(
        "image", 8, 8, active_layer_id="a",
        layers=(_layer("a"), _layer("mask", offset_x=6, visible=False)),
        adjustment_layers=(TextureEditorAdjustmentLayer(
            "adj", "Lighten", "brightness_contrast", parameters={"brightness": 50},
            mask_layer_id="mask",
        ),),
        selection=TextureEditorSelection(mode="rect", rect=(0, 0, 4, 8)),
    )
    pixels = {"a": _pixels(40), "mask": _pixels(255, 2)}
    expected = flatten(doc, pixels)[:, :4]
    actual = flatten(*crop_texture_editor_document_to_selection(doc, pixels))
    assert np.array_equal(actual, expected), (actual[0, 0], expected[0, 0])


def test_merge_down_keeps_visible_color_or_declines_unsupported_blend():
    doc = TextureEditorDocument(
        "image", 8, 8, active_layer_id="top",
        layers=(_layer("a"), _layer("b", blend_mode="multiply"), _layer("top")),
    )
    pixels = {"a": _pixels(64), "b": _pixels(128), "top": _pixels(255)}
    expected = flatten(doc, pixels)
    actual = flatten(*merge_texture_editor_layer_down(doc, pixels, "top"))
    assert np.array_equal(actual, expected), (actual[0, 0], expected[0, 0])



def test_only_the_original_dds_checkpoint_reuses_source_bytes(tmp_path):
    source = tmp_path / "coat.dds"
    Image.fromarray(_pixels(40)).save(source)
    binding = TextureEditorSourceBinding(
        source_path=str(source), original_dds_path=str(source), relative_path="coat.dds",
    )
    app, editor, workspace = _app(), _editor(tmp_path), _Workspace()
    workspace.editor_container, workspace.job = editor, editor.job
    try:
        results = []
        editor.open_source_path(source, binding=binding, report_result=lambda *args: results.append(args))
        deadline = time.monotonic() + 10
        while editor._busy() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert results and results[0][0], results
        assert workspace.capture_texture_job_inputs()[0].document is None
        editor.duplicate_layer()
        assert workspace.capture_texture_job_inputs()[0].document is not None
        editor.undo()
        assert workspace.capture_texture_job_inputs()[0].document is None
        editor.clear_history()
        assert workspace.capture_texture_job_inputs()[0].document is None
        editor.duplicate_layer()
        editor.clear_history()
        assert workspace.capture_texture_job_inputs()[0].document is not None
    finally:
        _close(editor)


@pytest.mark.parametrize("offset", [2, 6, 12])
def test_cropped_mask_survives_saving_and_reopening(tmp_path, offset):
    from cdmw.core.texture_editor_project_io import load_texture_editor_project

    doc = TextureEditorDocument(
        "image", 8, 8, active_layer_id="a",
        layers=(_layer("a"), _layer("mask", offset_x=offset, visible=False)),
        adjustment_layers=(TextureEditorAdjustmentLayer(
            "adj", "Lighten", "brightness_contrast", parameters={"brightness": 50},
            mask_layer_id="mask",
        ),),
        selection=TextureEditorSelection(mode="rect", rect=(0, 0, 4, 8)),
    )
    pixels = {"a": _pixels(40), "mask": _pixels(255, 4)}
    expected = flatten(doc, pixels)[:, :4]
    next_doc, raster = crop_texture_editor_document_to_selection(doc, pixels)
    project = tmp_path / "crop.ctfedit.json"
    save_texture_editor_project(next_doc, raster, project)
    reopened, restored, _ = load_texture_editor_project(project)
    np.testing.assert_array_equal(flatten(reopened, restored), expected)


def test_merge_normal_layers_keeps_offsets_opacity_and_mask_result():
    bottom, top = _layer("a"), _layer("b", offset_x=3, opacity=70, mask_layer_id="mask")
    doc = TextureEditorDocument("image", 8, 8, active_layer_id="b", layers=(bottom, top))
    pixels = {"a": _pixels(40), "b": _pixels(210), "mask": _pixels(255)}
    pixels["mask"][:4, :, 3] = 0
    merged, data = merge_texture_editor_layer_down(doc, pixels, "b")
    assert len(merged.layers) == 1
    np.testing.assert_array_equal(flatten(merged, data), flatten(doc, pixels))
