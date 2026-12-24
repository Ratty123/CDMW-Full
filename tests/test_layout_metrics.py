"""P11 step 4: spacing from one place for the Qt stylesheet and the helper's surfaces."""
from __future__ import annotations

from cdmw.ui.layout_metrics import font_pixels, layout_metrics, stylesheet_metrics


def test_compact_gives_every_control_24_pixels_and_every_row_22_at_nine_points() -> None:
    metrics = layout_metrics("compact", 9, 1.0)
    assert (metrics.control_height, metrics.row_height) == (24, 22)
    sheet = stylesheet_metrics(metrics)
    # What the style sheet adds around the inner height, padding and border, gives that height again.
    for minimum, pad in (("control_min_h", "field_pad_y"), ("button_min_h", "button_pad_y"),
                         ("tab_min_h", "tab_pad_top"), ("progress_min_h", "button_pad_y")):
        assert sheet[minimum] + 2 * sheet[pad] + 2 == metrics.control_height
    assert sheet["row_min_h"] == metrics.row_height


def test_comfortable_is_next_s_detailed_rule_and_text_stays_the_same() -> None:
    compact = layout_metrics("compact", 10, 1.0)
    comfortable = layout_metrics("comfortable", 10, 1.0)
    assert comfortable.font_pixels == compact.font_pixels
    assert comfortable.item_spacing == (9, 6) and comfortable.window_pad == (12, 12)  # 1.5 times
    assert comfortable.scrollbar == round(11 * 1.25) and comfortable.rounding == compact.rounding
    assert layout_metrics("unknown", 10).density == "compact"


def test_controls_follow_the_text_and_the_screen_is_bounded() -> None:
    small, large = layout_metrics("compact", 7), layout_metrics("compact", 14)
    # The room around the text is the same at every size: the text decides the height.
    assert small.control_height - font_pixels(7) == large.control_height - font_pixels(14) == 12
    assert small.row_height - font_pixels(7) == large.row_height - font_pixels(14) == 10
    assert layout_metrics("compact", 10, 0.1).window_pad == layout_metrics("compact", 10, 0.72).window_pad
    assert stylesheet_metrics(large)["button_min_h"] > stylesheet_metrics(small)["button_min_h"]


def test_the_stylesheet_takes_its_heights_from_the_text_size() -> None:
    from cdmw.ui.themes import build_app_stylesheet

    small = build_app_stylesheet("graphite", base_font_size=8)
    large = build_app_stylesheet("graphite", base_font_size=14)
    assert small != large
    assert f"min-height: {stylesheet_metrics(layout_metrics('compact', 14))['button_min_h']}px" in large


def test_the_helper_surfaces_get_the_same_metrics(tmp_path) -> None:
    from PySide6.QtWidgets import QApplication, QWidget

    from cdmw.ui.new_item.rust_ui_document import theme_snapshot
    from tests.test_mesh_rust_editor_selection import _dispose, _tab

    application = QApplication.instance() or QApplication([])
    application.setProperty("_cdmw_ui_density", "comfortable")
    tab = _tab(tmp_path)
    try:
        editor = tab._rust_theme_payload()["layout_metrics"]
        assert editor["density"] == editor["density"].lower() and editor["control_height"] > editor["font_pixels"]
        widget = QWidget()
        page = theme_snapshot(widget)["layout_metrics"]
        assert page["density"] == "comfortable" and page["item_spacing"] == [9, 6]
        widget.deleteLater()
    finally:
        application.setProperty("_cdmw_ui_density", None)
        _dispose(tab)
