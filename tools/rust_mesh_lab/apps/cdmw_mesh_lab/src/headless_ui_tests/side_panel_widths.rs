//! The Mesh Editor's side panels take the width their content needs, so the
//! viewport keeps the room beside a docked Texture Editor. Widths come from the
//! painted panels (the viewport between them), not from the production helper.

use super::*;
use egui::containers::panel::PanelState;

const RIGHT_HEADERS: [&str; 10] = [
    "Parts",
    "Mesh islands",
    "Material",
    "Vertex",
    "Layers",
    "History",
    "Paint",
    "Translucency (experimental)",
    "Glow (experimental)",
    "Shader experiments",
];
pub(super) const LANGUAGES: [&str; 13] = [
    "de", "es-ES", "es-419", "fr", "it", "pt-BR", "pl", "tr", "ja", "ko", "zh-Hans", "zh-Hant",
    "en",
];
/// The tools with a panel beside the rail.
const PANEL_TOOLS: [&str; 4] = ["Cloth", "Jiggle", "Rig & Weights", "Morph & Refit"];
const TOOL_PANEL_DEFAULT: f32 = 280.0;
const RIGHT_OPEN_DEFAULT: f32 = 340.0;

type Error = Box<dyn std::error::Error>;

/// The theme payload of a language, with its shipped translations.
pub(super) fn language(code: &str, size: f32) -> Result<Value, Error> {
    let resources =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../../cdmw/resources/localization");
    let catalog: Value =
        serde_json::from_slice(&std::fs::read(resources.join(format!("{code}.json")))?)?;
    Ok(json!({
        "language": code, "translations": catalog["translations"], "font_point_size": size,
    }))
}

fn side_panel_ui(theme: &Value) -> Result<HeadlessUi, Error> {
    // Tall enough that no collapsed header scrolls out of sight.
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1600.0, 1400.0));
    // The material sections appear only with their host state, and Translucency
    // has the longest collapsed header of the Inspector.
    for key in ["translucency", "emission", "shader_controls"] {
        ui.application.cdmw_state[key] = json!({"available": false, "parts": []});
    }
    ui.application.apply_cdmw_theme_payload(theme);
    ui.settle_layout();
    Ok(ui)
}

/// The painted (left, right) panel widths: the room the viewport leaves.
fn panel_widths(ui: &HeadlessUi) -> Result<(f32, f32), Error> {
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    Ok((viewport.left(), ui.size.x - viewport.right()))
}

/// A header painted whole inside the Inspector; an error when it is clipped or missing.
fn header_rect(ui: &HeadlessUi, label: &str) -> Result<Rect, Error> {
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    ui.label_rect_where(label, |rect| {
        rect.top() >= 0.0 && rect.bottom() <= viewport.bottom() && rect.left() >= viewport.right()
    })
    .ok_or_else(|| format!("{label:?} is cut off or missing").into())
}

/// Where the laid-out text of the header painted at `rect` ends. A glyph's ink
/// can stop short of its advance (a full-width closing bracket, for example).
fn laid_out_right(ui: &HeadlessUi, label: &str, rect: Rect) -> f32 {
    ui.output
        .shapes
        .iter()
        .find_map(|clipped| match &clipped.shape {
            egui::Shape::Text(text)
                if text.galley.job.text == label && text.visual_bounding_rect() == rect =>
            {
                Some(text.pos.x + text.galley.rect.right())
            }
            _ => None,
        })
        .unwrap_or(rect.right())
        .max(rect.right())
}

/// Checks that every heading fits cleanly inside the Inspector, and returns its width.
fn assert_collapsed_fit(
    ui: &HeadlessUi,
    translate: &dyn Fn(&str) -> String,
    case: &str,
) -> Result<f32, Error> {
    let (_, width) = panel_widths(ui)?;
    let left = ui.application.viewport_rect.ok_or("viewport")?.right();
    for header in RIGHT_HEADERS {
        let label = translate(header);
        let rect = header_rect(ui, &label).map_err(|error| format!("{case}: {error}"))?;
        let end = laid_out_right(ui, &label, rect) - left;
        assert!(
            end <= width + 1.0,
            "{case}: the Inspector ({width} px) is narrower than {header:?} ({end} px)"
        );
    }
    Ok(width)
}

/// The Parts list's minimum Inspector width: its Physics, View and Include columns plus 140.
fn parts_list_minimum(ui: &HeadlessUi) -> f32 {
    let context = &ui.application.egui_context;
    let style = context.global_style();
    let font = egui::TextStyle::Body.resolve(&style);
    let header = |text: &str| {
        context.fonts_mut(|fonts| {
            fonts
                .layout_no_wrap(text.to_owned(), font.clone(), Color32::WHITE)
                .size()
                .x
        }) + style.spacing.button_padding.x * 2.0
    };
    let columns = header("Physics").max(58.0)
        + header("View").max(style.spacing.interact_size.y)
        + header("Include").max(style.spacing.interact_size.y);
    (columns + style.spacing.item_spacing.x * 6.0 + 140.0).max(260.0)
}

#[test]
fn the_inspector_fits_its_headers_in_every_language_up_to_15_pt() -> TestResult {
    let mut ui = side_panel_ui(&json!({"font_point_size": 10.0}))?;
    let right = assert_collapsed_fit(&ui, &|text| text.to_owned(), "en 10 pt")?;
    assert!(
        right >= parts_list_minimum(&ui) && right >= RIGHT_OPEN_DEFAULT - 1.0,
        "right panel {right}"
    );
    for code in LANGUAGES {
        let theme = language(code, 15.0)?;
        let translations = &theme["translations"];
        ui.application.apply_cdmw_theme_payload(&theme);
        ui.settle_layout();
        let translate = |source: &str| translations[source].as_str().unwrap_or(source).to_owned();
        assert_collapsed_fit(&ui, &translate, &format!("{code} 15 pt"))?;
    }
    Ok(())
}

pub(super) fn assert_text_not_clipped(ui: &HeadlessUi, area: Rect, context: &str) {
    for clipped in &ui.output.shapes {
        if let egui::Shape::Text(text) = &clipped.shape {
            let rect = text.visual_bounding_rect();
            if area.contains(rect.left_top()) && area.contains_rect(clipped.clip_rect) {
                assert!(
                    rect.right() <= clipped.clip_rect.right() + 1.0,
                    "{context}: horizontally clipped text {:?}: {rect:?} vs {:?}",
                    text.galley.job.text,
                    clipped.clip_rect
                );
            }
        }
    }
}

#[test]
fn menus_leave_the_side_panels_alone_and_paint_their_text_whole() -> TestResult {
    for font in [8.0_f32, 10.0, 15.0] {
        let mut ui =
            HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1600.0, 1800.0));
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font}));
        ui.settle_layout();
        let before = panel_widths(&ui)?;
        for menu in CdmwTopMenu::ALL {
            ui.open_menu(menu);
            assert_eq!(panel_widths(&ui)?, before, "{font} pt {menu:?}");
            let rect = ui.menu_rect(menu).ok_or("menu")?;
            assert_text_not_clipped(&ui, rect, &format!("{font} pt {menu:?}"));
        }
    }
    Ok(())
}

#[test]
fn the_panel_beside_the_rail_has_one_width_for_every_tool_and_cuts_nothing_off() -> TestResult {
    for font in [8.0_f32, 10.0, 15.0] {
        let mut ui = side_panel_ui(&json!({"font_point_size": font}))?;
        let (rail, _) = panel_widths(&ui)?;
        for tool in PANEL_TOOLS {
            ui.click_tool_button(tool)?;
            let panel = ui.tool_panel_rect().ok_or(tool)?;
            let (left, _) = panel_widths(&ui)?;
            assert!(
                (left - rail - TOOL_PANEL_DEFAULT).abs() <= 1.0,
                "{font} pt {tool}: {left} beside a rail of {rail}"
            );
            assert_text_not_clipped(&ui, panel, &format!("{font} pt {tool}"));
        }
        // A tool whose options are in the strip gives the room back.
        ui.click_tool_button("Grab")?;
        assert_eq!(panel_widths(&ui)?.0, rail, "{font} pt");
    }
    for code in LANGUAGES {
        let mut ui = side_panel_ui(&language(code, 15.0)?)?;
        let (rail, _) = panel_widths(&ui)?;
        for tool in PANEL_TOOLS {
            ui.click_tool_button(tool)?;
            let panel = ui.tool_panel_rect().ok_or(tool)?;
            let (left, _) = panel_widths(&ui)?;
            // Long words may widen it a little, never push the view away.
            assert!(
                left - rail <= 360.0,
                "{code} 15 pt {tool}: {left} beside {rail}"
            );
            assert_text_not_clipped(&ui, panel, &format!("{code} 15 pt {tool}"));
        }
    }
    Ok(())
}

#[test]
fn the_parts_list_shows_its_columns_without_a_click_and_keeps_them_beside_every_tab() -> TestResult
{
    let mut ui = side_panel_ui(&json!({"font_point_size": 10.0}))?;
    let minimum = parts_list_minimum(&ui);
    let (_, initial) = panel_widths(&ui)?;
    assert!(
        initial >= minimum && (initial - RIGHT_OPEN_DEFAULT).abs() <= 1.0,
        "initial right panel {initial}, list minimum {minimum}"
    );
    for tab in [
        CdmwInspectorTab::Material,
        CdmwInspectorTab::Vertex,
        CdmwInspectorTab::Layers,
        CdmwInspectorTab::History,
        CdmwInspectorTab::Paint,
    ] {
        ui.open_tab(tab);
        let (_, open) = panel_widths(&ui)?;
        assert!(
            (open - initial).abs() <= 1.0,
            "{tab:?}: right panel {open}, initial {initial}"
        );
        for column in ["View", "Include"] {
            header_rect(&ui, column)?;
        }
    }
    Ok(())
}

#[test]
fn both_side_panels_keep_their_remembered_widths() -> TestResult {
    let mut ui = side_panel_ui(&json!({"font_point_size": 10.0}))?;
    let (rail, _) = panel_widths(&ui)?;
    crate::cdmw_layout::restore(
        &ui.application.egui_context,
        &json!({"cdmw_tool_rail": 319.0, "cdmw_right_panels": 507.0}),
    );
    ui.settle_layout();
    let right = assert_collapsed_fit(&ui, &|text| text.to_owned(), "remembered widths")?;
    assert!(
        (right - 507.0).abs() <= 1.0,
        "remembered Inspector: {right}"
    );
    // Other tools and tabs, and closing the panel, leave both widths alone.
    for (tool, tab) in [
        ("Morph & Refit", CdmwInspectorTab::Material),
        ("Rig & Weights", CdmwInspectorTab::History),
    ] {
        ui.click_tool_button(tool)?;
        ui.open_tab(tab);
        ui.settle_layout();
        let (left, right) = panel_widths(&ui)?;
        assert!(
            (left - rail - 319.0).abs() <= 1.0 && (right - 507.0).abs() <= 1.0,
            "{tool}, {tab:?}: {left} beside a rail of {rail}, and {right}"
        );
        ui.click_tool_button(tool)?;
        assert_eq!(panel_widths(&ui)?.0, rail);
    }
    for (key, expected) in [("cdmw_tool_rail", 319.0), ("cdmw_right_panels", 507.0)] {
        let panel =
            PanelState::load(&ui.application.egui_context, egui::Id::new(key)).ok_or(key)?;
        assert!((panel.size().x - expected).abs() <= 1.0, "{key}: {panel:?}");
    }
    Ok(())
}
