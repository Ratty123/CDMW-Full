"""The approximate HUD layout engine (pure): viewports, safe-zone frames, boxes, anchors, flex."""

from __future__ import annotations

import pytest

from cdmw.domain.ui_hud.css_delta import CssEdit
from cdmw.domain.ui_hud.layout_engine import (
    Rect,
    box_for,
    flex_boxes,
    frame_for,
    hud_boxes,
    moved_state,
    parse_length,
    scaled_state,
    viewport_by_id,
)
from cdmw.domain.ui_hud.quick_tweaks import SAFE_ZONE_FILE, TWEAK_TARGETS, TweakState, target_by_id, tweak_edits

MAX_SIZE = {"position": "absolute", "top": "50%", "left": "50%", "width": "100%", "max-width": "3000px",
            "height": "100%", "transform": "translate(-50%, -50%)"}
MAX_21_9 = {"width": "100%", "height": "100%", "max-width": "2520px", "max-height": "1080px"}


@pytest.mark.parametrize("viewport_id, width", [("16:9", 1920), ("16:10", 1728), ("21:9", 2560), ("32:9", 3840)])
def test_viewports_map_to_a_1080_line_logical_screen(viewport_id, width):
    viewport = viewport_by_id(viewport_id)
    assert round(viewport.logical_width) == width and viewport.logical_height == 1080
    assert frame_for(viewport, "screen", {}).rect == Rect(0, 0, width, 1080)


def test_safe_zone_frames_clamp_and_centre():
    wide = viewport_by_id("32:9")
    assert frame_for(wide, "max-size", MAX_SIZE).rect.rounded() == (420.0, 0.0, 3000.0, 1080.0)
    assert frame_for(wide, "max-size-21-9", MAX_21_9).rect.rounded() == (660.0, 0.0, 2520.0, 1080.0)
    ultrawide = viewport_by_id("21:9")
    assert frame_for(ultrawide, "max-size-21-9", MAX_21_9).rect.rounded() == (20.0, 0.0, 2520.0, 1080.0)
    # 16:9 is narrower than both clamps: the frame is the screen.
    assert frame_for(viewport_by_id("16:9"), "max-size", MAX_SIZE).rect.rounded() == (0.0, 0.0, 1920.0, 1080.0)


def test_lengths_and_absolute_edges():
    assert parse_length("40px", 100) == 40 and parse_length("25%", 200) == 50 and parse_length("12", 5) == 12
    assert parse_length("auto", 100) is None and parse_length("calc(1px)", 100) is None
    parent = Rect(100, 0, 1000, 1000)
    minimap = box_for("m", "Minimap", {"bottom": "35px", "left": "50px", "width": "200px", "height": "200px"}, parent)
    assert minimap.rect.rounded() == (150.0, 765.0, 200.0, 200.0)
    right = box_for("r", "R", {"right": "10px", "top": "5%", "width": "100px", "height": "10%"}, parent)
    assert right.rect.rounded() == (990.0, 50.0, 100.0, 100.0)
    margins = box_for("g", "G", {"width": "10px", "height": "10px", "margin-left": "7px", "margin-top": "3px"}, parent)
    assert margins.rect.rounded() == (107.0, 3.0, 10.0, 10.0)
    clamped = box_for("c", "C", {"width": "90%", "max-width": "300px", "height": "auto", "min-height": "131px"}, parent)
    assert clamped.rect.w == 300 and clamped.rect.h == 131 and any("auto" in note for note in clamped.notes)


def test_translate_forms_and_scale_about_the_nine_anchors():
    parent = Rect(0, 0, 1920, 1080)
    centred = {"top": "50%", "left": "50%", "width": "154px", "height": "154px"}
    a = box_for("a", "A", {**centred, "transform": "translate(-50%, -50%)"}, parent)
    b = box_for("b", "B", {**centred, "translate-x": "-50%", "translate-y": "-50%"}, parent)
    assert a.rect.rounded() == b.rect.rounded() == (883.0, 463.0, 154.0, 154.0)
    base = {"left": "100px", "top": "100px", "width": "100px", "height": "50px", "scale-x": "2", "scale-y": "2"}
    expected = {"0% 0%": (100, 100), "50% 50%": (50, 75), "100% 100%": (0, 50), "0% 100%": (100, 50),
                "100% 0%": (0, 100), "50% 0%": (50, 100), "0% 50%": (100, 75), "100% 50%": (0, 75),
                "50% 100%": (50, 50)}
    for origin, (x, y) in expected.items():
        box = box_for("s", "S", {**base, "transform-origin": origin}, parent)
        assert box.rect.rounded() == (float(x), float(y), 200.0, 100.0), origin
        assert box.layout_rect.rounded() == (100.0, 100.0, 100.0, 50.0)


def test_display_none_and_opacity():
    parent = Rect(0, 0, 100, 100)
    assert box_for("x", "X", {"display": "none"}, parent).visible is False
    assert box_for("x", "X", {"display": "!none"}, parent).visible is False
    assert box_for("x", "X", {"display": "flex", "opacity": "0.4"}, parent).opacity == pytest.approx(0.4)
    assert box_for("x", "X", {"opacity": "3"}, parent).opacity == 1.0


def test_flex_row_and_column_boxes():
    box = Rect(0, 0, 100, 60)
    sizes = [(20, 10), (30, 10)]
    assert [r.rounded() for r in flex_boxes(box, sizes)] == [(0, 0, 20, 10), (20, 0, 30, 10)]
    assert [r.x for r in flex_boxes(box, sizes, justify="flex-end")] == [50, 70]
    assert [r.x for r in flex_boxes(box, sizes, justify="center", gap=10)] == [20, 50]
    assert [r.x for r in flex_boxes(box, sizes, justify="space-between")] == [0, 70]
    assert [r.y for r in flex_boxes(box, sizes, direction="column", justify="flex-end")] == [40, 50]
    assert [r.y for r in flex_boxes(box, sizes, direction="column-reverse")] == [50, 40]
    assert [r.x for r in flex_boxes(box, sizes, direction="row-reverse")] == [80, 50]


def test_hud_boxes_apply_recipe_edits_and_quick_tweak_moves():
    from tests.ui_hud_fixtures import hud_stylesheets
    from cdmw.core.ui_css_patch import parse_css_bytes

    documents = {path: parse_css_bytes(data) for path, data in hud_stylesheets().items()}

    def properties(file, path):
        document = documents.get(file)
        block = document.find(path) if document else None
        return block.properties() if block else None

    viewport = viewport_by_id("32:9")
    layout = hud_boxes(viewport, TWEAK_TARGETS, properties, [], frame_id="max-size", safe_zone_file=SAFE_ZONE_FILE)
    assert layout.frame.rect.rounded() == (420.0, 0.0, 3000.0, 1080.0) and not layout.missing
    minimap = layout.box("minimap")
    assert minimap.rect.rounded() == (470.0, 845.0, 200.0, 200.0)
    target = target_by_id("minimap")
    state = moved_state(TweakState(), 30.4, -20)
    edits = tweak_edits(target, state, documents[target.file])
    edits += [CssEdit(SAFE_ZONE_FILE, (".ui-view-max-size",), "max-width", "1920px")]
    moved = hud_boxes(viewport, TWEAK_TARGETS, properties, edits, frame_id="max-size", safe_zone_file=SAFE_ZONE_FILE)
    assert moved.frame.rect.rounded() == (960.0, 0.0, 1920.0, 1080.0)
    assert moved.box("minimap").rect.rounded() == (960.0 + 50 + 30, 845.0 - 20, 200.0, 200.0)
    assert moved.hit(1200, 840).id == "minimap" and moved.hit(1100, 1000).id == "gauges"  # later boxes on top
    assert moved.hit(5, 5) is None
    gone = hud_boxes(viewport, TWEAK_TARGETS, lambda f, p: None, [], safe_zone_file=SAFE_ZONE_FILE)
    assert len(gone.missing) == len(TWEAK_TARGETS)


def test_scale_handle_states_stay_in_the_tweak_range():
    assert scaled_state(TweakState(scale=1.0), 1.33).scale == 1.35
    assert scaled_state(TweakState(scale=3.9), 3).scale == 4.0
    assert scaled_state(TweakState(scale=0.2), 0.01).scale == 0.1
    assert moved_state(TweakState(dx=5), 2.6, -0.4) == TweakState(dx=8, dy=0)
