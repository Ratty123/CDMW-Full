#![forbid(unsafe_code)]

use super::*;
use egui::{Button, ComboBox, ScrollArea, Spinner};

mod blender_bridge;
mod delete_guidance;
mod morph_refit_extensions;
pub(crate) use delete_guidance::driven_by_automation;
pub(crate) use morph_refit_extensions::RefitExtensionEdits;
pub(crate) mod keyboard;
mod morph_authoring;
mod morph_body_controls;
mod morph_outfit_workflows;
mod morph_workflow;
mod refit_diagnostics;
mod replacement_mapping;
#[cfg(test)]
pub(crate) use refit_diagnostics::cdmw_pose_display_deformation_reference;
#[cfg(test)]
mod theme_readability;
pub(crate) mod camera_navigator;
pub(crate) mod viewport_shading;

pub(crate) mod numeric {
    //! Shared precision controls. Increments are per-widget session UI state,
    //! never part of a mesh, material, physics profile or undo command.
    use egui::{Response, SliderClamping, Ui, Widget, emath::Numeric};
    use std::ops::RangeInclusive;

    pub(crate) struct Number<'a> {
        get_set: Box<dyn FnMut(Option<f64>) -> f64 + 'a>,
        range: RangeInclusive<f64>,
        step: f64,
        integer: bool,
        slider: bool,
        clamping: SliderClamping,
        text: egui::WidgetText,
        suffix: String,
        min_decimals: usize,
        compact_width: Option<f32>,
    }

    pub(crate) fn value<N: Numeric>(value: &mut N) -> Number<'_> {
        Number {
            get_set: Box::new(move |next| {
                if let Some(next) = next.filter(|next| next.is_finite()) {
                    *value = N::from_f64(next);
                }
                value.to_f64()
            }),
            range: N::MIN.to_f64()..=N::MAX.to_f64(),
            step: if N::INTEGRAL { 1.0 } else { 0.01 },
            integer: N::INTEGRAL,
            slider: false,
            clamping: SliderClamping::Always,
            text: Default::default(),
            suffix: String::new(),
            min_decimals: 0,
            compact_width: None,
        }
    }

    pub(crate) fn slider<N: Numeric>(value: &mut N, range: RangeInclusive<N>) -> Number<'_> {
        let mut number = self::value(value).range(range);
        number.slider = true;
        if !number.integer {
            let span = number.range.end() - number.range.start();
            number.step = 10.0_f64
                .powf((span / 100.0).log10().floor())
                .clamp(0.000001, 1.0);
        }
        number
    }

    impl Number<'_> {
        /// Bounded display width with full precision in the scrollable text editor.
        pub(crate) fn compact_width(mut self, width: f32) -> Self {
            self.compact_width = Some(width);
            self
        }
        pub(crate) fn range<N: Numeric>(mut self, range: RangeInclusive<N>) -> Self {
            self.range = range.start().to_f64()..=range.end().to_f64();
            self
        }

        pub(crate) fn speed(mut self, step: impl Into<f64>) -> Self {
            self.step = step.into();
            self
        }

        pub(crate) fn step_by(self, step: f64) -> Self {
            self.speed(step)
        }

        pub(crate) fn text(mut self, text: impl Into<egui::WidgetText>) -> Self {
            self.text = text.into();
            self
        }

        pub(crate) fn suffix(mut self, suffix: impl ToString) -> Self {
            self.suffix = suffix.to_string();
            self
        }

        pub(crate) fn clamping(mut self, clamping: SliderClamping) -> Self {
            self.clamping = clamping;
            self
        }

        pub(crate) fn max_decimals(mut self, decimals: usize) -> Self {
            // Decimal limits on old controls identified integer-valued fields.
            // Float text entry must retain precision independently of the step.
            self.integer |= decimals == 0;
            self
        }

        pub(crate) fn fixed_decimals(mut self, decimals: usize) -> Self {
            self.min_decimals = decimals;
            self.max_decimals(decimals)
        }
    }

    fn bounded(value: f64, range: &RangeInclusive<f64>, integer: bool) -> f64 {
        let value = if integer { value.round() } else { value };
        value.clamp(*range.start(), *range.end())
    }

    fn parse(text: &str) -> Option<f64> {
        text.trim()
            .replace('−', "-")
            .replace(',', ".")
            .parse::<f64>()
            .ok()
            .filter(|value| value.is_finite())
    }

    fn arrows(ui: &mut Ui, id: egui::Id) -> f64 {
        if !ui.is_enabled() || !ui.memory(|memory| memory.has_focus(id)) {
            return 0.0;
        }
        ui.input_mut(|input| {
            input.count_and_consume_key(egui::Modifiers::NONE, egui::Key::ArrowUp) as f64
                - input.count_and_consume_key(egui::Modifiers::NONE, egui::Key::ArrowDown) as f64
        })
    }

    pub(crate) fn menu(ui: &mut Ui, label: &str, content: impl FnOnce(&mut Ui)) -> Response {
        egui::containers::menu::MenuButton::new(label)
            .config(
                egui::containers::menu::MenuConfig::new()
                    .close_behavior(egui::PopupCloseBehavior::CloseOnClickOutside),
            )
            .ui(ui, content)
            .0
    }

    fn increment(ui: &mut Ui, id: egui::Id, step: &mut f64, integer: bool) {
        menu(ui, "⋮", |ui| {
            ui.label(crate::localization::tr("Custom increment"));
            let mut custom = *step;
            if ui
                .add(
                    egui::DragValue::new(&mut custom)
                        .range(if integer { 1.0..=1e12 } else { 1e-9..=1e12 })
                        .speed(*step / 10.0)
                        .max_decimals(if integer { 0 } else { 9 })
                        .custom_parser(parse),
                )
                .changed()
                && custom.is_finite()
                && custom > 0.0
            {
                *step = if integer {
                    custom.round().max(1.0)
                } else {
                    custom
                };
            }
            ui.separator();
            ui.label(crate::localization::tr("Increment"));
            for candidate in [
                0.000001, 0.0001, 0.001, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0, 100.0,
            ] {
                if integer && candidate < 1.0 {
                    continue;
                }
                if ui
                    .selectable_value(step, candidate, candidate.to_string())
                    .clicked()
                {
                    ui.close();
                }
            }
        })
        .on_hover_text(crate::localization::tr(format!("Increment: {step}")));
        ui.data_mut(|data| data.insert_temp(id, *step));
    }

    // Only a focused number under the pointer consumes the wheel. Raw events
    // give one step per notch, rather than one per smoothed animation frame.
    fn wheel(ui: &mut Ui, response: &Response) -> f64 {
        let remainder_id = response.id.with("wheel-remainder");
        if !response.enabled() || !response.hovered() || !response.has_focus() {
            ui.data_mut(|data| data.remove::<f64>(remainder_id));
            return 0.0;
        }
        let delta = ui.input_mut(|input| {
            let mut ticks = 0.0;
            input.events.retain(|event| {
                if let egui::Event::MouseWheel {
                    unit,
                    delta,
                    modifiers,
                    ..
                } = event
                    && !modifiers.ctrl
                    && !modifiers.command
                    && delta.y.is_finite()
                    && delta.y != 0.0
                {
                    ticks += match unit {
                        egui::MouseWheelUnit::Line => f64::from(delta.y),
                        egui::MouseWheelUnit::Point => f64::from(delta.y) / 40.0,
                        egui::MouseWheelUnit::Page => f64::from(delta.y.signum()),
                    };
                    false
                } else {
                    true
                }
            });
            input.smooth_scroll_delta = egui::Vec2::ZERO;
            ticks
        });
        ui.data_mut(|data| {
            let sum = data.get_temp::<f64>(remainder_id).unwrap_or_default() + delta;
            data.insert_temp(remainder_id, sum.fract());
            sum.trunc()
        })
    }

    /// Preserve the vertex inspector's empty/mixed and invalid draft text while
    /// adding the same increment UI and focused scrolling to its staged fields.
    pub(crate) fn text(
        ui: &mut Ui,
        field: &mut String,
        baseline: Option<f64>,
        id: egui::Id,
        width: f32,
        range: RangeInclusive<f64>,
        hint: &str,
    ) -> Response {
        let step_id = id.with("numeric-increment");
        let mut step = ui
            .data_mut(|data| data.get_temp::<f64>(step_id))
            .unwrap_or(0.01);
        let mut ticks = arrows(ui, id);
        let response = ui.horizontal(|ui| {
            let response = ui.add(
                egui::TextEdit::singleline(field)
                    .id(id)
                    .hint_text(crate::localization::tr(hint))
                    .desired_width((width - 24.0).max(24.0)),
            );
            ticks += wheel(ui, &response);
            increment(ui, step_id, &mut step, false);
            response
        });
        let mut response = response.inner;
        if ticks != 0.0 {
            let current = if field.trim().is_empty() {
                baseline
            } else {
                parse(field)
            };
            if let Some(current) = current {
                let next = current + ticks * step;
                if next.is_finite() {
                    *field = bounded(next, &range, false).to_string();
                    response.mark_changed();
                }
            }
        }
        response
    }

    impl Widget for Number<'_> {
        fn ui(mut self, ui: &mut Ui) -> Response {
            let id = ui.next_auto_id().with("numeric-increment");
            let mut step = ui
                .data_mut(|data| data.get_temp::<f64>(id))
                .unwrap_or(self.step);
            if self.integer {
                step = step.round().max(1.0);
            }
            let old = (self.get_set)(None);
            let mut next = old;
            if self.clamping == SliderClamping::Always {
                next = bounded(next, &self.range, self.integer);
            }
            let response = ui.vertical(|ui| {
                let draw_number = |ui: &mut Ui| {
                    let value_id = ui.next_auto_id();
                    let cancel = ui.input(|input| input.key_pressed(egui::Key::Escape));
                    let ticks = arrows(ui, ui.next_auto_id());
                    if ticks != 0.0 {
                        next = bounded(next + ticks * step, &self.range, self.integer);
                        ui.data_mut(|data| data.remove::<String>(ui.next_auto_id()));
                    }
                    let mut drag = egui::DragValue::new(&mut next)
                        .speed(step).suffix(&self.suffix)
                        .min_decimals(self.min_decimals)
                        .max_decimals(if self.integer { 0 } else { 9 })
                        .custom_parser(parse).update_while_editing(false);
                    if self.clamping != SliderClamping::Never {
                        drag = drag.range(self.range.clone()).clamp_existing_to_range(false);
                    }
                    let old_size = ui.spacing().interact_size;
                    // Values are drawn as entry fields, like text boxes, so they read
                    // apart from the action buttons and the increment menu beside them.
                    let button_widgets = ui.visuals().widgets.clone();
                    let field = ui.visuals().text_edit_bg_color();
                    let widgets = &mut ui.visuals_mut().widgets;
                    for state in [&mut widgets.inactive, &mut widgets.hovered] {
                        state.weak_bg_fill = field;
                        state.bg_fill = field;
                    }
                    let mut response = if let Some(width) = self.compact_width {
                        ui.spacing_mut().interact_size.x = width;
                        let response = if ui.memory(|memory| memory.has_focus(value_id)) {
                            drop(drag);
                            let mut text = ui.data_mut(|data| data.get_temp::<String>(value_id)).unwrap_or_else(|| next.to_string());
                            let response = ui.add(egui::TextEdit::singleline(&mut text).id(value_id)
                                .font(ui.style().drag_value_text_style.clone()).desired_width(width - 2.0 * ui.spacing().button_padding.x)
                                .min_size(egui::vec2(width, old_size.y)).margin(ui.spacing().button_padding));
                            if response.gained_focus() {
                                let mut state = egui::TextEdit::load_state(ui.ctx(), value_id).unwrap_or_default();
                                state.cursor.set_char_range(Some(egui::text::CCursorRange::two(
                                    egui::text::CCursor::default(), egui::text::CCursor::new(text.chars().count()))));
                                state.store(ui.ctx(), response.id);
                            }
                            if response.lost_focus() && !cancel && let Some(value) = parse(&text) { next = value; }
                            ui.data_mut(|data| data.insert_temp(value_id, text));
                            response
                        } else {
                            let painter = ui.painter().clone();
                            let font = ui.style().drag_value_text_style.resolve(ui.style());
                            let colour = ui.visuals().text_color();
                            let suffix = self.suffix.clone();
                            let text_width = width - 2.0 * ui.spacing().button_padding.x - 2.0;
                            let response = ui.add(drag.custom_formatter(move |value, _| {
                                let fits = |text: &str| painter.layout_no_wrap(format!("{text}{suffix}"), font.clone(), colour).size().x <= text_width;
                                for precision in (0..=9).rev() {
                                    let text = format!("{value:.precision$}");
                                    let text = if text.contains('.') { text.trim_end_matches('0').trim_end_matches('.') } else { &text };
                                    if value != 0.0 && text.parse::<f64>() == Ok(0.0) { continue; }
                                    if fits(text) { return text.to_owned(); }
                                    let compact = text.strip_prefix("0.").map(|v| format!(".{v}"))
                                        .or_else(|| text.strip_prefix("-0.").map(|v| format!("-.{v}")));
                                    if let Some(text) = compact && fits(&text) { return text; }
                                }
                                for precision in (0..=3).rev() {
                                    let text = format!("{value:.precision$e}");
                                    if fits(&text) { return text; }
                                }
                                // Hover or click exposes the exact value when the rail is narrow.
                                "…".to_owned()
                            }));
                            if response.clicked() { ui.data_mut(|data| data.insert_temp(value_id, next.to_string())); }
                            response
                        };
                        ui.spacing_mut().interact_size = old_size;
                        response.on_hover_text(format!("{old}{}", self.suffix))
                    } else { ui.add(drag) }.on_hover_text(crate::localization::tr(
                        "Click to type. Scroll or use Up/Down while focused. Choose an increment with ⋮."
                    ));
                    ui.visuals_mut().widgets = button_widgets;
                    if cancel {
                        next = old;
                        ui.data_mut(|data| data.remove::<String>(value_id));
                    }
                    if response.drag_started() {
                        ui.data_mut(|data| data.insert_temp(id.with("drag-origin"), old));
                    }
                    if response.dragged() {
                        let origin = ui.data_mut(|data| data.get_temp::<f64>(id.with("drag-origin"))).unwrap_or(old);
                        next = origin + ((next - origin) / step).round() * step;
                    }
                    let ticks = wheel(ui, &response);
                    if ticks != 0.0 {
                        next += ticks * step;
                        // egui 0.36.1 caches its edit text under the value's ID.
                        // Clear it after an external step so Enter cannot restore
                        // the pre-scroll number and the display refreshes as well.
                        ui.data_mut(|data| data.remove::<String>(response.id));
                        ui.ctx().request_repaint();
                    }
                    increment(ui, id, &mut step, self.integer);
                    if !self.text.is_empty() { response |= ui.label(self.text); }
                    response
                };
                let mut response = if self.slider { ui.horizontal_wrapped(draw_number) }
                    else { ui.horizontal(draw_number) }.inner;
                if self.slider {
                    // The slider edits a copy so merely opening a panel or
                    // selecting a coarser step never quantizes authored values.
                    let mut position = next;
                    // Keep every rail aligned to the panel, independently of
                    // label length, precision, suffixes and increment menus.
                    ui.spacing_mut().slider_width = ui.available_width();
                    // egui paints the rail in the button fill, which nearly vanishes on
                    // dark panels. Use the theme's control outline (at least 3:1 against
                    // the panel) for the rail, and the accent for the part up to the value.
                    let saved = ui.visuals().clone();
                    ui.visuals_mut().widgets.inactive.bg_fill = super::cdmw_slider_rail(&saved);
                    ui.visuals_mut().selection.bg_fill = saved.hyperlink_color;
                    let slider = ui.add(egui::Slider::new(&mut position, self.range.clone())
                        .show_value(false).clamping(SliderClamping::Edits)
                        .step_by(step).smart_aim(false).trailing_fill(true));
                    *ui.visuals_mut() = saved;
                    if slider.changed() { next = position; }
                    response |= slider;
                }
                response
            }).inner;
            if next != old && next.is_finite() {
                if self.clamping != SliderClamping::Never {
                    next = bounded(next, &self.range, self.integer);
                }
                (self.get_set)(Some(next));
            }
            let mut response = response;
            // DragValue also reports edits to its uncommitted text buffer.
            // Callers must only apply a material/profile after a value commits.
            response.flags.remove(egui::response::Flags::CHANGED);
            if (self.get_set)(None) != old {
                response.mark_changed();
            }
            response
        }
    }
}

pub(super) mod layout {
    //! Presentation-only layout and preferences, persisted in the existing user cfg.

    use egui::{Context, Id, Pos2, Rect, containers::panel::PanelState};
    use serde_json::{Value, json};

    const PANELS: [&str; 3] = [
        "cdmw_tool_rail",
        "cdmw_right_panels",
        "cdmw_pinned_tool_settings",
    ];

    #[derive(Clone, Default)]
    struct Layout {
        values: Value,
        dirty: bool,
    }

    fn state_id() -> Id {
        Id::new("cdmw-persistent-layout")
    }

    pub(crate) fn restore(context: &Context, value: &Value) {
        let mut values = json!({});
        for key in PANELS {
            if let Some(width) = value[key]
                .as_f64()
                .filter(|n| n.is_finite() && (64.0..=8192.0).contains(n))
            {
                let state = PanelState {
                    outer_rect: Rect::from_min_size(Pos2::ZERO, egui::vec2(width as f32, 1.0)),
                };
                context.data_mut(|data| data.insert_persisted(Id::new(key), state));
                values[key] = json!(width);
            }
        }
        if value["floating"].is_object() {
            values["floating"] = value["floating"].clone();
        }
        if let Some(enabled) = value["auto_open_parts_on_hover"].as_bool() {
            values["auto_open_parts_on_hover"] = json!(enabled);
        }
        context.data_mut(|data| {
            data.insert_temp(
                state_id(),
                Layout {
                    values,
                    dirty: false,
                },
            )
        });
    }

    pub(crate) fn auto_open_parts_on_hover(context: &Context) -> bool {
        context.data_mut(|data| {
            data.get_temp::<Layout>(state_id())
                .unwrap_or_default()
                .values["auto_open_parts_on_hover"]
                .as_bool()
                .unwrap_or(false)
        })
    }

    pub(crate) fn set_auto_open_parts_on_hover(context: &Context, enabled: bool) {
        context.data_mut(|data| {
            let mut layout = data.get_temp::<Layout>(state_id()).unwrap_or_default();
            layout.values["auto_open_parts_on_hover"] = json!(enabled);
            layout.dirty = true;
            data.insert_temp(state_id(), layout);
        });
    }

    pub(crate) fn position(context: &Context, key: &str, fallback: Pos2) -> Pos2 {
        context.data_mut(|data| {
            let layout = data.get_temp::<Layout>(state_id()).unwrap_or_default();
            let point = &layout.values["floating"][key];
            match (point[0].as_f64(), point[1].as_f64()) {
                (Some(x), Some(y))
                    if x.is_finite()
                        && y.is_finite()
                        && x.abs() <= 32768.0
                        && y.abs() <= 32768.0 =>
                {
                    egui::pos2(x as f32, y as f32)
                }
                _ => fallback,
            }
        })
    }

    pub(crate) fn remember_position(context: &Context, key: &str, point: Pos2) {
        context.data_mut(|data| {
            let mut layout = data.get_temp::<Layout>(state_id()).unwrap_or_default();
            layout.values["floating"][key] = json!([point.x, point.y]);
            layout.dirty = true;
            data.insert_temp(state_id(), layout);
        });
    }

    pub(crate) fn changed(context: &Context) -> Option<Value> {
        let mut layout =
            context.data_mut(|data| data.get_temp::<Layout>(state_id()).unwrap_or_default());
        for key in PANELS {
            // This is egui's actual panel resize handle. Window/DPI changes and
            // responsive constraints do not overwrite the user's stored width.
            let dragging = context
                .read_response(Id::new(key).with("__resize"))
                .is_some_and(|response| response.dragged() || response.drag_stopped());
            if dragging && let Some(panel) = PanelState::load(context, Id::new(key)) {
                let width = json!(panel.size().x);
                if layout.values[key] != width {
                    layout.values[key] = width;
                    layout.dirty = true;
                }
            }
        }
        let result = layout.dirty.then(|| layout.values.clone());
        layout.dirty = false;
        context.data_mut(|data| data.insert_temp(state_id(), layout));
        result
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        fn frame(context: &Context, events: Vec<egui::Event>) -> Option<Value> {
            let mut saved = None;
            let mut output = context.run_ui(
                egui::RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, egui::vec2(1200.0, 800.0))),
                    events,
                    ..Default::default()
                },
                |ui| {
                    egui::Panel::left(PANELS[0])
                        .default_size(264.0)
                        .min_size(100.0)
                        .max_size(600.0)
                        .resizable(true)
                        .show(ui, |ui| {
                            ui.set_min_width(ui.available_width());
                            ui.label("Tools");
                        });
                    if let Some(value) = changed(context) {
                        saved = Some(value);
                    }
                },
            );
            output.textures_delta.clear();
            saved
        }

        #[test]
        fn persistent_panel_drag_round_trips_a_fresh_context() {
            let context = Context::default();
            restore(&context, &json!({PANELS[0]: 310.0}));
            for _ in 0..3 {
                assert!(frame(&context, vec![]).is_none());
            }
            let rect = PanelState::load(&context, Id::new(PANELS[0]))
                .unwrap()
                .outer_rect;
            assert!((rect.width() - 310.0).abs() < 1.0, "{rect:?}");
            let start = egui::pos2(rect.right(), rect.center().y);
            let end = start + egui::vec2(82.0, 0.0);
            let button = |pos, pressed| egui::Event::PointerButton {
                pos,
                button: egui::PointerButton::Primary,
                pressed,
                modifiers: egui::Modifiers::NONE,
            };
            frame(&context, vec![egui::Event::PointerMoved(start)]);
            frame(&context, vec![button(start, true)]);
            frame(&context, vec![egui::Event::PointerMoved(end)]);
            let saved = frame(&context, vec![button(end, false)])
                .expect("a real panel drag must publish geometry");
            assert!(saved[PANELS[0]].as_f64().unwrap() > 380.0, "{saved}");
            let reopened = Context::default();
            restore(&reopened, &saved);
            for _ in 0..3 {
                assert!(frame(&reopened, vec![]).is_none());
            }
            let width = PanelState::load(&reopened, Id::new(PANELS[0]))
                .unwrap()
                .size()
                .x;
            assert!((f64::from(width) - saved[PANELS[0]].as_f64().unwrap()).abs() < 1.0);
        }

        #[test]
        fn auto_open_parts_on_hover_round_trips_and_defaults_to_disabled() {
            let context = Context::default();
            assert!(!auto_open_parts_on_hover(&context));
            restore(&context, &json!({"auto_open_parts_on_hover": "false"}));
            assert!(!auto_open_parts_on_hover(&context));
            restore(
                &context,
                &json!({PANELS[0]: 310.0, "floating": {"Viewport": [120.0, 180.0]}}),
            );
            for enabled in [false, true] {
                set_auto_open_parts_on_hover(&context, enabled);
                let saved = changed(&context).expect("preference change must be saved");
                assert_eq!(saved[PANELS[0]], json!(310.0));
                assert_eq!(saved["floating"]["Viewport"], json!([120.0, 180.0]));
                let reopened = Context::default();
                restore(&reopened, &saved);
                assert_eq!(auto_open_parts_on_hover(&reopened), enabled);
                assert!(changed(&reopened).is_none());
            }
        }

        #[test]
        fn persistent_layout_keeps_floating_positions_and_ignores_invalid_widths() {
            let context = Context::default();
            restore(&context, &json!({PANELS[0]: -30.0, PANELS[1]: "wrong"}));
            assert!(PanelState::load(&context, Id::new(PANELS[0])).is_none());
            remember_position(&context, "Viewport", egui::pos2(120.0, 180.0));
            let saved = changed(&context).unwrap();
            let reopened = Context::default();
            restore(&reopened, &saved);
            assert_eq!(
                position(&reopened, "Viewport", Pos2::ZERO),
                egui::pos2(120.0, 180.0)
            );
            assert!(changed(&reopened).is_none());
        }
    }
}

/// The editor's Display menu: the shared list every viewport offers (P4 V3).
const CDMW_VIEW_MODES: [(ViewMode, &str); 16] = {
    let mut modes = [(ViewMode::TexturedSolid, ""); 16];
    let mut index = 0;
    while index < 16 {
        let (_, mode, label, _) = crate::view_modes::SHARED_VIEW_MODES[index];
        modes[index] = (mode, label);
        index += 1;
    }
    modes
};

const CDMW_WIDE_CHROME_MIN_WIDTH: f32 = 1_280.0;
pub(super) const CDMW_TOOLS_SIDEBAR: &str = "cdmw_tools_sidebar_visible";
pub(super) const CDMW_INSPECTOR_SIDEBAR: &str = "cdmw_inspector_sidebar_visible";
const CDMW_REVEAL_OUTPUT: &str = "cdmw_reveal_output_section";
const CDMW_REVEAL_BLENDER_BRIDGE: &str = "cdmw_reveal_blender_bridge";
const CDMW_RAIL_TOOLS: [(CdmwRailPage, &str, Option<ViewportTool>); 18] = [
    (CdmwRailPage::Select, "Select", Some(ViewportTool::Select)),
    (CdmwRailPage::Move, "Move", Some(ViewportTool::Move)),
    (CdmwRailPage::Rotate, "Rotate", Some(ViewportTool::Rotate)),
    (CdmwRailPage::Scale, "Scale", Some(ViewportTool::Scale)),
    (CdmwRailPage::Grab, "Grab", Some(ViewportTool::Grab)),
    (CdmwRailPage::Bend, "Bend", Some(ViewportTool::Bend)),
    (CdmwRailPage::Smooth, "Smooth", Some(ViewportTool::Smooth)),
    (
        CdmwRailPage::Inflate,
        "Inflate",
        Some(ViewportTool::Inflate),
    ),
    (CdmwRailPage::Pinch, "Pinch", Some(ViewportTool::Pinch)),
    (CdmwRailPage::VertexParameters, "Vertex Parameters", None),
    (CdmwRailPage::Topology, "Topology", None),
    (CdmwRailPage::Cleanup, "Cleanup", None),
    (CdmwRailPage::Normals, "Normals & Tangents", None),
    (CdmwRailPage::Uv, "UV", None),
    (CdmwRailPage::Cloth, "Cloth", None),
    (CdmwRailPage::Jiggle, "Jiggle", None),
    (CdmwRailPage::RigWeights, "Rig & Weights", None),
    (CdmwRailPage::MorphRefit, "Morph & Refit", None),
];
// The first tool of each rail group: Selection, Transform, Sculpt, Mesh Data, Rig, Morph & Refit.
const CDMW_RAIL_GROUP_STARTS: [CdmwRailPage; 6] = [
    CdmwRailPage::Select,
    CdmwRailPage::Move,
    CdmwRailPage::Grab,
    CdmwRailPage::VertexParameters,
    CdmwRailPage::RigWeights,
    CdmwRailPage::MorphRefit,
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CdmwSidebarPage {
    Viewport,
    Output,
    Tool(CdmwRailPage),
}

impl CdmwSidebarPage {
    fn layer(self) -> egui::LayerId {
        egui::LayerId::new(
            egui::Order::Foreground,
            egui::Id::new(("cdmw-tool-window", self.label())),
        )
    }

    fn label(self) -> &'static str {
        match self {
            Self::Viewport => "Viewport",
            Self::Output => "Output",
            Self::Tool(page) => CDMW_RAIL_TOOLS
                .iter()
                .find(|(candidate, _, _)| *candidate == page)
                .map_or("Rig & Weights", |(_, label, _)| *label),
        }
    }
}

#[derive(Clone, Default)]
struct CdmwSidebarSettings {
    // Focus order is independent of the active viewport tool. Each page can be
    // open once, with one optional dock; egui remembers each floating position.
    open: Vec<CdmwSidebarPage>,
    pinned: Option<CdmwSidebarPage>,
}

impl CdmwSidebarSettings {
    fn show(&mut self, page: CdmwSidebarPage, context: &egui::Context) {
        self.open.retain(|candidate| *candidate != page);
        self.open.push(page);
        context.move_to_top(page.layer());
    }

    fn close(&mut self, page: CdmwSidebarPage) {
        self.open.retain(|candidate| *candidate != page);
        if self.pinned == Some(page) {
            self.pinned = None;
        }
    }

    fn load(context: &egui::Context) -> Self {
        context.data_mut(|data| {
            data.get_temp(egui::Id::new("cdmw-sidebar-settings"))
                .unwrap_or_default()
        })
    }

    fn store(self, context: &egui::Context) {
        context.data_mut(|data| data.insert_temp(egui::Id::new("cdmw-sidebar-settings"), self));
        context.request_repaint();
    }
}

#[derive(Clone, Copy)]
enum CdmwSidebarIcon {
    Chevron(bool),
    Close,
    Pin,
    Page(CdmwSidebarPage),
}

// Vector icons use the current widget palette and scale with the controls. Their
// stable response IDs also expose the real hit targets to the headless UI tests.
fn cdmw_sidebar_button(
    ui: &mut egui::Ui,
    label: &str,
    icon: CdmwSidebarIcon,
    selected: bool,
    minimum_size: f32,
) -> egui::Response {
    cdmw_sidebar_button_with_tooltip(
        ui,
        label,
        crate::localization::tr(label),
        icon,
        selected,
        minimum_size,
    )
}

/// `tooltip` adds a shortcut hint; `label` stays the widget's stable name.
fn cdmw_sidebar_button_with_tooltip(
    ui: &mut egui::Ui,
    label: &str,
    tooltip: String,
    icon: CdmwSidebarIcon,
    selected: bool,
    minimum_size: f32,
) -> egui::Response {
    let side = ui.spacing().interact_size.y.max(minimum_size);
    let (_, rect) = ui.allocate_space(egui::vec2(side, side));
    let response = ui.interact(
        rect,
        egui::Id::new(("cdmw-sidebar-button", label)),
        egui::Sense::click(),
    );
    response.widget_info(|| {
        egui::WidgetInfo::selected(egui::WidgetType::Button, ui.is_enabled(), selected, label)
    });
    if ui.is_rect_visible(rect) {
        let visuals = ui.style().interact_selectable(&response, selected);
        let painter = ui.painter();
        painter.rect(
            rect,
            visuals.corner_radius,
            visuals.bg_fill,
            visuals.bg_stroke,
            egui::StrokeKind::Inside,
        );
        let stroke = egui::Stroke::new((side / 22.0).clamp(1.4, 2.0), visuals.fg_stroke.color);
        let center = rect.center();
        let radius = side * 0.28;
        let p = |x: f32, y: f32| center + egui::vec2(x, y) * radius;
        let line = |a: [f32; 2], b: [f32; 2]| {
            painter.line_segment([p(a[0], a[1]), p(b[0], b[1])], stroke);
        };
        let path = |points: &[[f32; 2]]| {
            painter.add(egui::Shape::line(
                points.iter().map(|v| p(v[0], v[1])).collect(),
                stroke,
            ));
        };
        let curve = |points: [[f32; 2]; 4]| {
            painter.add(egui::epaint::CubicBezierShape::from_points_stroke(
                points.map(|point| p(point[0], point[1])),
                false,
                Color32::TRANSPARENT,
                stroke,
            ));
        };
        let square = |a: [f32; 2], b: [f32; 2]| {
            painter.rect_stroke(
                egui::Rect::from_two_pos(p(a[0], a[1]), p(b[0], b[1])),
                0.0,
                stroke,
                egui::StrokeKind::Inside,
            );
        };
        match icon {
            CdmwSidebarIcon::Chevron(right) => {
                let direction = if right { 1.0 } else { -1.0 };
                path(&[
                    [-0.4 * direction, -0.7],
                    [0.4 * direction, 0.0],
                    [-0.4 * direction, 0.7],
                ]);
            }
            CdmwSidebarIcon::Close => {
                line([-0.6, -0.6], [0.6, 0.6]);
                line([-0.6, 0.6], [0.6, -0.6]);
            }
            CdmwSidebarIcon::Pin => {
                path(&[
                    [-0.5, -0.9],
                    [0.5, -0.9],
                    [0.4, -0.1],
                    [0.7, 0.3],
                    [-0.7, 0.3],
                    [-0.4, -0.1],
                    [-0.5, -0.9],
                ]);
                line([0.0, 0.3], [0.0, 1.0]);
            }
            CdmwSidebarIcon::Page(CdmwSidebarPage::Viewport) => {
                square([-1.0, -0.8], [1.0, 0.6]);
                line([-0.6, 1.0], [0.6, 1.0]);
                line([0.0, 0.6], [0.0, 1.0]);
            }
            CdmwSidebarIcon::Page(CdmwSidebarPage::Output) => {
                // A tray with an outgoing arrow.
                path(&[[-1.0, 0.1], [-1.0, 0.9], [1.0, 0.9], [1.0, 0.1]]);
                line([0.0, 0.45], [0.0, -0.95]);
                path(&[[-0.45, -0.5], [0.0, -0.95], [0.45, -0.5]]);
            }
            CdmwSidebarIcon::Page(CdmwSidebarPage::Tool(page)) => match page {
                CdmwRailPage::Select => path(&[
                    [-0.62, -0.95],
                    [0.78, 0.18],
                    [0.02, 0.18],
                    [-0.41, 0.84],
                    [-0.62, -0.95],
                ]),
                CdmwRailPage::Move => {
                    line([-1.0, 0.0], [1.0, 0.0]);
                    line([0.0, -1.0], [0.0, 1.0]);
                    for direction in [-1.0, 1.0] {
                        path(&[
                            [direction * 0.65, -0.35],
                            [direction, 0.0],
                            [direction * 0.65, 0.35],
                        ]);
                        path(&[
                            [-0.35, direction * 0.65],
                            [0.0, direction],
                            [0.35, direction * 0.65],
                        ]);
                    }
                }
                CdmwRailPage::Rotate => {
                    let points: Vec<_> = (0..33)
                        .map(|i| {
                            let angle = 0.5 + i as f32 * 5.4 / 32.0;
                            [angle.cos() * 0.9, angle.sin() * 0.9]
                        })
                        .collect();
                    path(&points);
                    path(&[[0.48, -0.57], [0.85, -0.34], [0.98, -0.73]]);
                }
                CdmwRailPage::Scale => {
                    square([-0.95, 0.22], [-0.22, 0.95]);
                    line([-0.13, 0.13], [0.9, -0.9]);
                    path(&[[0.27, -0.9], [0.9, -0.9], [0.9, -0.27]]);
                }
                CdmwRailPage::Grab => {
                    curve([[-0.2, 1.0], [-0.42, 1.0], [-0.47, 0.87], [-0.58, 0.67]]);
                    line([-0.58, 0.67], [-1.0, -0.06]);
                    curve([[-1.0, -0.06], [-1.12, -0.3], [-0.83, -0.38], [-0.55, 0.04]]);
                    line([-0.55, 0.04], [-0.55, -0.65]);
                    curve([
                        [-0.55, -0.65],
                        [-0.55, -0.95],
                        [-0.23, -0.95],
                        [-0.23, -0.65],
                    ]);
                    path(&[[-0.23, -0.65], [-0.23, -0.12], [-0.23, -0.87]]);
                    curve([[-0.23, -0.87], [-0.23, -1.15], [0.1, -1.15], [0.1, -0.87]]);
                    path(&[[0.1, -0.87], [0.1, -0.12], [0.1, -0.7]]);
                    curve([[0.1, -0.7], [0.1, -0.98], [0.43, -0.98], [0.43, -0.7]]);
                    path(&[[0.43, -0.7], [0.43, -0.05], [0.43, -0.43]]);
                    curve([[0.43, -0.43], [0.43, -0.68], [0.76, -0.68], [0.76, -0.43]]);
                    line([0.76, -0.43], [0.76, 0.0]);
                    curve([[0.76, 0.0], [0.8, 0.38], [0.68, 0.67], [0.43, 0.94]]);
                    curve([[0.43, 0.94], [0.38, 1.02], [0.06, 1.0], [-0.2, 1.0]]);
                }
                CdmwRailPage::Bend => {
                    curve([[-0.85, 0.8], [-0.85, -0.9], [0.7, -0.9], [0.7, 0.45]]);
                    painter.circle_filled(p(-0.85, 0.8), radius * 0.16, stroke.color);
                    path(&[[0.35, 0.1], [0.7, 0.45], [1.0, 0.05]]);
                }
                CdmwRailPage::Smooth => {
                    curve([[-1.0, 0.1], [-0.65, -0.52], [-0.37, -0.52], [0.0, 0.0]]);
                    curve([[0.0, 0.0], [0.37, 0.52], [0.65, 0.52], [1.0, -0.1]]);
                }
                CdmwRailPage::Inflate => {
                    painter.circle_stroke(center, radius * 0.5, stroke);
                    for direction in [-1.0, 1.0] {
                        line([direction * 0.73, 0.0], [direction * 1.1, 0.0]);
                        path(&[
                            [direction * 0.91, -0.2],
                            [direction * 1.1, 0.0],
                            [direction * 0.91, 0.2],
                        ]);
                        line([0.0, direction * 0.73], [0.0, direction * 1.1]);
                        path(&[
                            [-0.2, direction * 0.91],
                            [0.0, direction * 1.1],
                            [0.2, direction * 0.91],
                        ]);
                    }
                }
                CdmwRailPage::Pinch => {
                    for direction in [-1.0, 1.0] {
                        line([direction, 0.0], [direction * 0.26, 0.0]);
                        path(&[
                            [direction * 0.53, -0.27],
                            [direction * 0.26, 0.0],
                            [direction * 0.53, 0.27],
                        ]);
                        line([0.0, direction], [0.0, direction * 0.26]);
                        path(&[
                            [-0.27, direction * 0.53],
                            [0.0, direction * 0.26],
                            [0.27, direction * 0.53],
                        ]);
                    }
                }
                CdmwRailPage::VertexParameters => {
                    // A vertex connected to its neighbours, beside value rows.
                    line([-0.6, -0.05], [-0.95, -0.85]);
                    line([-0.6, -0.05], [-0.95, 0.85]);
                    painter.circle_stroke(p(-0.6, -0.05), radius * 0.23, stroke);
                    for y in [-0.65, 0.0, 0.65] {
                        line([0.1, y], [1.0, y]);
                    }
                }
                CdmwRailPage::Topology => {
                    path(&[
                        [0.0, -1.0],
                        [1.0, 0.0],
                        [0.0, 1.0],
                        [-1.0, 0.0],
                        [0.0, -1.0],
                    ]);
                    line([-1.0, 0.0], [1.0, 0.0]);
                    line([0.0, -1.0], [0.0, 1.0]);
                    for offset in [-0.45, 0.45] {
                        line([-0.55, offset], [0.55, offset]);
                        line([offset, -0.55], [offset, 0.55]);
                    }
                }
                CdmwRailPage::Cleanup => {
                    path(&[[-0.32, 0.88], [-0.83, 0.38], [0.34, -0.79]]);
                    curve([[0.34, -0.79], [0.39, -0.84], [0.47, -0.84], [0.53, -0.79]]);
                    line([0.53, -0.79], [0.92, -0.4]);
                    curve([[0.92, -0.4], [0.98, -0.34], [0.98, -0.31], [0.92, -0.25]]);
                    line([0.92, -0.25], [-0.32, 0.88]);
                    line([-0.54, 0.1], [-0.05, 0.61]);
                    line([-0.88, 0.98], [0.95, 0.98]);
                }
                CdmwRailPage::Normals => {
                    curve([[-0.42, 0.0], [-0.68, 0.2], [-0.91, 0.45], [-1.0, 0.58]]);
                    curve([[-1.0, 0.58], [-0.42, 0.43], [0.12, 0.57], [0.63, 0.86]]);
                    line([0.63, 0.86], [1.0, 0.28]);
                    line([-0.2, 0.25], [-0.2, -0.95]);
                    path(&[[-0.44, -0.71], [-0.2, -0.95], [0.04, -0.71]]);
                    curve([[0.06, -0.02], [0.4, -0.02], [0.65, 0.0], [0.96, 0.02]]);
                    path(&[[0.72, -0.17], [0.96, 0.02], [0.72, 0.16]]);
                }
                CdmwRailPage::Uv => {
                    square([-0.85, -0.85], [0.85, 0.85]);
                    line([0.0, -0.85], [0.0, 0.85]);
                    line([-0.85, 0.0], [0.85, 0.0]);
                }
                CdmwRailPage::Cloth => {
                    line([-1.0, 0.7], [-0.48, -0.72]);
                    curve([[-0.48, -0.72], [-0.3, -1.05], [0.0, -1.0], [0.22, -0.72]]);
                    curve([[0.22, -0.72], [0.4, -0.51], [0.68, -0.55], [0.82, -0.6]]);
                    line([0.82, -0.6], [1.0, 0.8]);
                    curve([[1.0, 0.8], [0.64, 1.08], [0.27, 1.08], [0.07, 0.88]]);
                    curve([[0.07, 0.88], [-0.42, 0.53], [-0.7, 0.33], [-1.0, 0.7]]);
                    line([0.22, -0.72], [0.07, 0.88]);
                }
                CdmwRailPage::Jiggle => {
                    path(&[[-0.6, -0.5], [0.0, -1.0], [0.6, -0.5]]);
                    path(&[[-0.6, 0.5], [0.0, 1.0], [0.6, 0.5]]);
                    curve([[-0.9, 0.0], [-0.3, -0.6], [0.3, 0.6], [0.9, 0.0]]);
                }
                CdmwRailPage::MorphRefit => {
                    for [x, y] in [[-0.75, -0.75], [0.75, -0.75], [0.75, 0.75], [-0.75, 0.75]] {
                        painter.circle_stroke(p(x, y), radius * 0.18, stroke);
                    }
                    curve([[-0.5, -0.74], [-0.17, -0.5], [0.17, -0.5], [0.5, -0.74]]);
                    curve([[0.74, -0.5], [0.5, -0.17], [0.5, 0.17], [0.74, 0.5]]);
                    curve([[0.5, 0.74], [0.17, 0.5], [-0.17, 0.5], [-0.5, 0.74]]);
                    curve([[-0.74, 0.5], [-0.5, 0.17], [-0.5, -0.17], [-0.74, -0.5]]);
                }
                CdmwRailPage::RigWeights => {
                    painter.circle_stroke(center, radius * 0.7, stroke);
                }
            },
        }
    }
    response.on_hover_text(tooltip)
}
const REFIT_BODY_COLOUR: Color32 = Color32::from_rgb(100, 190, 245);
const REFIT_ARMOR_COLOUR: Color32 = Color32::from_rgb(240, 190, 95);
const REFIT_READY_COLOUR: Color32 = Color32::from_rgb(110, 210, 160);

const REFIT_SETTING_KEYS: [&str; 6] = [
    "enabled",
    "mode",
    "intensity_percent",
    "tightness_percent",
    "clearance_percent",
    "skin_pull_percent",
];

pub(super) struct RefitFeedback {
    detail: String,
    reveal: bool,
    preview_revision: (Option<u64>, Option<u64>, usize),
    highlight: bool,
    overlay: Option<FaceSelectionOverlay>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct PartHoverTarget {
    pub part: u32,
    pub island_faces: Option<Vec<u32>>,
}

pub(super) fn cdmw_colour_name_atoms<'a>(
    label: impl egui::IntoAtoms<'a>,
    colour: Option<[f32; 4]>,
) -> egui::Atoms<'a> {
    let mut atoms = egui::Atoms::new(label);
    if let Some([r, g, b, _]) = colour {
        let white = egui::epaint::WHITE_UV;
        atoms.push_left(
            egui::Image::new((egui::TextureId::default(), egui::vec2(10.0, 10.0)))
                .uv(egui::Rect::from_min_max(white, white))
                .tint(Color32::from(egui::Rgba::from_rgb(r, g, b))),
        );
    }
    atoms
}

pub(super) struct PartNameRow {
    part: u32,
    island_faces: Option<Vec<u32>>,
    response: egui::Response,
    clip_rect: egui::Rect,
    scroll_root: Option<egui::Id>,
}

impl PartNameRow {
    fn matches(&self, part: u32, source_face: Option<u32>) -> bool {
        self.part == part
            && self
                .island_faces
                .as_ref()
                .is_none_or(|faces| source_face.is_some_and(|face| faces.contains(&face)))
    }

    fn fully_visible(&self) -> bool {
        self.clip_rect.is_positive()
            && self.response.rect.intersect(self.clip_rect).height() + 0.5
                >= self.response.rect.height().min(self.clip_rect.height())
    }
}

pub(super) struct PartNameScroll {
    part: u32,
    island: Option<egui::Id>,
    targets: HashSet<egui::Id>,
    viewport_layer: egui::LayerId,
    viewport_revision: u64,
}

#[derive(Default)]
pub(super) struct RefitSettingsEdits {
    fields: std::collections::BTreeSet<&'static str>,
    targets: Vec<u32>,
    profile_id: String,
}

impl RefitSettingsEdits {
    pub(super) fn is_dirty(&self) -> bool {
        !self.fields.is_empty()
    }

    pub(super) fn mark(&mut self, key: &'static str) {
        debug_assert!(REFIT_SETTING_KEYS.contains(&key));
        self.fields.insert(key);
    }

    fn retarget(&mut self, profile_id: &str, targets: &[u32]) -> bool {
        if self.profile_id == profile_id && self.targets.as_slice() == targets {
            return false;
        }
        self.fields.clear();
        self.profile_id = profile_id.to_owned();
        self.targets = targets.to_vec();
        true
    }

    fn arguments(&self, targets: &[u32], values: &Value) -> Value {
        let mut arguments = json!({"submesh_indices": targets});
        for key in &self.fields {
            if let Some(value) = values.get(*key) {
                arguments[*key] = value.clone();
            }
        }
        arguments
    }
}

fn refit_setting_values(setting: Option<&Value>) -> Value {
    let mode = setting
        .and_then(|row| row.get("mode"))
        .and_then(Value::as_str)
        .unwrap_or("surface");
    let tightness = if mode != "rigid"
        && setting
            .and_then(|row| row.get("tightness_initialized"))
            .and_then(Value::as_bool)
            == Some(false)
    {
        100.0
    } else {
        setting
            .and_then(|row| row.get("tightness_percent"))
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
    };
    json!({
        "enabled": setting.and_then(|row| row.get("enabled")).and_then(Value::as_bool).unwrap_or(true),
        "mode": mode,
        "intensity_percent": setting.and_then(|row| row.get("intensity_percent")).and_then(Value::as_f64).unwrap_or(100.0),
        "tightness_percent": tightness,
        "clearance_percent": setting.and_then(|row| row.get("clearance_percent")).and_then(Value::as_f64).unwrap_or(0.0),
        "skin_pull_percent": setting.and_then(|row| row.get("skin_pull_percent")).and_then(Value::as_f64).unwrap_or(0.0),
    })
}

fn refit_mixed_fields(refit: &Value, targets: &[u32]) -> std::collections::BTreeSet<&'static str> {
    let rows = refit
        .get("garment_settings")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|row| {
            row.get("submesh_index")
                .and_then(Value::as_u64)
                .map(|index| (index, row))
        })
        .collect::<std::collections::HashMap<_, _>>();
    let values = targets
        .iter()
        .map(|index| refit_setting_values(rows.get(&u64::from(*index)).copied()))
        .collect::<Vec<_>>();
    let Some(first) = values.first() else {
        return Default::default();
    };
    REFIT_SETTING_KEYS
        .into_iter()
        .filter(|key| {
            values
                .iter()
                .skip(1)
                .any(|value| value.get(*key) != first.get(*key))
        })
        .collect()
}

fn refit_apply_button(
    ui: &mut egui::Ui,
    actions: &mut Vec<UiAction>,
    label: &str,
    targets: &[u32],
    values: &Value,
    edits: &RefitSettingsEdits,
) -> egui::Response {
    let enabled = !targets.is_empty() && edits.is_dirty();
    let response = ui
        .add_enabled(
            enabled,
            cdmw_primary_button(ui, crate::localization::tr(label), enabled),
        )
        .on_disabled_hover_text(crate::localization::tr(if targets.is_empty() {
            "Select one or more bound garment Parts first"
        } else {
            "Change a setting before applying"
        }));
    if response.clicked() {
        actions.push(UiAction::CdmwCommand {
            command: "refit_configure",
            arguments: edits.arguments(targets, values),
            label: "Apply garment refit settings",
        });
    }
    response
}

fn refit_mixed_numeric_choice(
    ui: &mut egui::Ui,
    key: &'static str,
    mixed: bool,
    enabled: bool,
    edits: &mut RefitSettingsEdits,
) {
    if mixed && !edits.fields.contains(key) {
        ui.horizontal(|ui| {
            ui.weak(crate::localization::tr("Mixed"));
            let label = match key {
                "intensity_percent" => "Use displayed following",
                "tightness_percent" => "Use displayed tightness",
                "skin_pull_percent" => "Use displayed pull",
                _ => "Use displayed clearance",
            };
            if ui.add_enabled(enabled, Button::new(crate::localization::tr(label)).small())
                .on_hover_text(crate::localization::tr("Apply this displayed value to the chosen garments. Other fields keep their own values."))
                .clicked()
            {
                edits.mark(key);
            }
        });
    }
}

/// The recommended next action of a workflow, filled with the theme accent.
/// Callers pass `primary` only while the button itself is enabled.
pub(super) fn cdmw_primary_button<'a>(ui: &egui::Ui, text: String, primary: bool) -> Button<'a> {
    if !primary || !ui.is_enabled() {
        return Button::new(text);
    }
    let accent = ui.visuals().hyperlink_color;
    // Prefer the theme's own text colour for the accent; otherwise the stronger of black and white.
    let text_colour = ui
        .ctx()
        .data(|data| data.get_temp::<Color32>(egui::Id::new(CDMW_ACCENT_TEXT)))
        .unwrap_or(
            if cdmw_contrast(Color32::BLACK, accent) >= cdmw_contrast(Color32::WHITE, accent) {
                Color32::BLACK
            } else {
                Color32::WHITE
            },
        );
    Button::new(RichText::new(text).strong().color(text_colour)).fill(accent)
}

/// A destructive action (delete, clear), its label in the theme's error colour.
pub(crate) fn cdmw_danger_button<'a>(ui: &egui::Ui, text: String) -> Button<'a> {
    Button::new(RichText::new(text).color(cdmw_danger_colour(ui.visuals())))
}

/// The theme's error colour, moved toward the button text until it reads at 4.5:1 on a button.
pub(crate) fn cdmw_danger_colour(visuals: &egui::Visuals) -> Color32 {
    let background = visuals.widgets.inactive.weak_bg_fill;
    (0..=20)
        .map(|step| {
            cdmw_mix(
                visuals.strong_text_color(),
                visuals.error_fg_color,
                step as f32 / 20.0,
            )
        })
        .find(|candidate| cdmw_contrast(*candidate, background) >= 4.5)
        .unwrap_or(visuals.strong_text_color())
}

/// The slider rail: the theme's control outline, lifted to at least 3:1 against the panel.
pub(crate) fn cdmw_slider_rail(visuals: &egui::Visuals) -> Color32 {
    let outline = visuals.widgets.inactive.bg_stroke.color;
    (0..=20)
        .map(|step| cdmw_mix(visuals.strong_text_color(), outline, step as f32 / 20.0))
        .find(|colour| cdmw_contrast(*colour, visuals.panel_fill) >= 3.0)
        .unwrap_or(outline)
}

/// A numbered workflow step: completed steps are ticked, the current step uses the accent.
fn cdmw_step_heading(ui: &mut egui::Ui, title: &str, done: bool, current: bool) {
    ui.horizontal(|ui| {
        if done {
            ui.colored_label(cdmw_readable(ui, REFIT_READY_COLOUR), "✔");
        }
        let text = RichText::new(crate::localization::tr(title)).strong();
        ui.label(if current {
            text.color(ui.visuals().hyperlink_color)
        } else {
            text
        });
    });
}

/// A translated count: `one` for exactly one, otherwise `other` with its `{}` filled in.
/// Translations phrase plurals generically; the singular needs its own key.
fn cdmw_count(count: usize, one: &str, other: &str) -> String {
    crate::localization::tr(if count == 1 {
        one.to_owned()
    } else {
        other.replacen("{}", &count.to_string(), 1)
    })
}

/// The first unfinished Setup step: 1 body, 2 garments, 3 bind, 4 ready to fit.
fn cdmw_refit_setup_step(body: &[u32], bound: &[u32], selected: &[u32]) -> u8 {
    if body.is_empty() {
        1
    } else if !bound.is_empty() {
        4
    } else if selected.is_empty() || selected.iter().any(|part| body.contains(part)) {
        2
    } else {
        3
    }
}

fn cdmw_section<R>(
    ui: &mut egui::Ui,
    id: &str,
    title: &str,
    open: Option<bool>,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> egui::CollapsingResponse<R> {
    // CollapsingHeader creates a child UI; give that child a stable parent even
    // when preceding controls appear, disappear, or change their contents.
    ui.push_id(id, |ui| {
        crate::localization::collapsing(title)
            .id_salt(id)
            .default_open(false)
            .open(open)
            .show(ui, body)
    })
    .inner
}

fn cdmw_text_width(ui: &egui::Ui, text: String, style: egui::TextStyle) -> f32 {
    ui.painter()
        .layout_no_wrap(text, style.resolve(ui.style()), ui.visuals().text_color())
        .size()
        .x
}

/// The width a collapsed section header needs: the chevron's indent, the
/// translated title in the button font and the padding after it.
fn cdmw_collapsed_header_width(ui: &egui::Ui, title: &str) -> f32 {
    (ui.spacing().indent
        + cdmw_text_width(ui, crate::localization::tr(title), egui::TextStyle::Button)
        + ui.spacing().button_padding.x)
        .max(ui.spacing().interact_size.x)
}

/// The width of a side panel's top row: its collapse chevron and its title.
fn cdmw_panel_title_width(ui: &egui::Ui, title: &str) -> f32 {
    ui.spacing().interact_size.y.max(24.0)
        + ui.spacing().item_spacing.x
        + cdmw_text_width(ui, crate::localization::tr(title), egui::TextStyle::Body)
}

fn cdmw_tool_button_padding_x(ui: &egui::Ui) -> f32 {
    // Horizontal button padding plus 2 pt slack for subpixel glyph rounding
    // so single-line or single-word tool labels never break mid-word inside
    // `Button::wrap()`.
    ui.spacing().button_padding.x * 2.0 + 2.0
}

/// The width a tool button needs to show its translated name on one line.
fn cdmw_tool_button_width(ui: &egui::Ui, label: &str) -> f32 {
    (cdmw_text_width(ui, crate::localization::tr(label), egui::TextStyle::Button)
        + cdmw_tool_button_padding_x(ui))
    .ceil()
}

/// How a rail group lays out its tool buttons: equal columns in the panel's width.
struct CdmwToolGrid {
    /// Each column's width.
    columns: Vec<f32>,
    rows: usize,
}

/// The width a tool button needs for its longest word, the narrowest it can
/// be when its name wraps between words.
fn cdmw_tool_button_word_width(ui: &egui::Ui, label: &str) -> f32 {
    (crate::localization::tr(label)
        .split_whitespace()
        .map(|word| cdmw_text_width(ui, word.to_owned(), egui::TextStyle::Button))
        .fold(0.0_f32, f32::max)
        + cdmw_tool_button_padding_x(ui))
    .ceil()
}

/// The height of a tool button `width` wide: its name wrapped between words
/// to fit, and never less than one row.
fn cdmw_tool_button_height(ui: &egui::Ui, label: &str, width: f32) -> f32 {
    let padding = ui.spacing().button_padding;
    let text = ui
        .painter()
        .layout(
            crate::localization::tr(label),
            egui::TextStyle::Button.resolve(ui.style()),
            ui.visuals().text_color(),
            (width - padding.x * 2.0).max(1.0),
        )
        .size()
        .y;
    (text + padding.y * 2.0)
        .max(ui.spacing().interact_size.y)
        .ceil()
}

impl CdmwToolGrid {
    /// The tool index shown at `row`, `column`, if any.
    fn index(&self, row: usize, column: usize) -> usize {
        row * self.columns.len() + column
    }
}

/// Lays out tool buttons in equal-width columns (at most three per row) inside
/// `available` width. Rows are balanced (four buttons make two rows of two, not
/// three and one) so the layout stays orderly at every panel width. When only
/// one full-label column fits in a group of three or more tools, two equal
/// columns are used if every longest single word fits cleanly without
/// mid-word breaks.
fn cdmw_tool_grid(ui: &egui::Ui, labels: &[&str], available: f32) -> CdmwToolGrid {
    let spacing = ui.spacing().item_spacing.x;
    let count = labels.len().max(1);
    let widest_full = labels
        .iter()
        .map(|label| cdmw_tool_button_width(ui, label))
        .fold(0.0_f32, f32::max);
    let widest_word = labels
        .iter()
        .map(|label| cdmw_tool_button_word_width(ui, label))
        .fold(0.0_f32, f32::max);
    let column_width = |columns: usize| {
        ((available - spacing * (columns - 1) as f32) / columns as f32)
            .floor()
            .max(1.0)
    };
    let max_columns = count.min(3);
    let mut columns = (1..=max_columns)
        .rev()
        .map(|fitting| {
            let rows = count.div_ceil(fitting);
            count.div_ceil(rows)
        })
        .find(|&cols| widest_full <= column_width(cols))
        .unwrap_or(1);
    if columns == 1 && count > 2 && widest_word <= column_width(2) {
        columns = 2;
    }
    CdmwToolGrid {
        columns: vec![column_width(columns); columns],
        rows: count.div_ceil(columns),
    }
}

/// The outer width a side panel needs to show rows of these content widths
/// whole: the panel's frame margin, its separator line and a scroll bar's room.
fn cdmw_side_panel_fit(ui: &egui::Ui, rows: impl IntoIterator<Item = f32>) -> f32 {
    let scroll = &ui.spacing().scroll;
    let content = rows.into_iter().fold(0.0, f32::max);
    (content
        + egui::Frame::side_top_panel(ui.style())
            .total_margin()
            .sum()
            .x
        + ui.visuals().widgets.noninteractive.bg_stroke.width.round()
        + scroll.bar_inner_margin
        + scroll.bar_width
        + scroll.bar_outer_margin)
        .ceil()
}

/// Shows a side panel at its user-chosen or default width without auto-shrinking
/// or snapping narrower when collapsible sections open and close.
fn cdmw_show_fitted_side_panel<R>(
    root_ui: &mut egui::Ui,
    panel: egui::Panel,
    _id: egui::Id,
    _compact: f32,
    _needs_room: bool,
    add_contents: impl FnOnce(&mut egui::Ui, &mut bool) -> R,
) -> R {
    let mut open = false;
    panel.show(root_ui, |ui| add_contents(ui, &mut open)).inner
}

// Both lists share the same aligned View / Include columns. Names and physics
// truncate inside their cells; growing text never pushes a checkbox off-screen.
pub(super) fn cdmw_list_columns(ui: &egui::Ui, detail: &str) -> [f32; 4] {
    cdmw_list_columns_fitting(ui, detail, &[])
}

/// The list's columns when the detail column holds `values` (drawn small): it is as
/// wide as its header or its widest value, whichever is wider, but it leaves the name
/// at least 30 % of the list. A value that still does not fit truncates in its cell,
/// and its tooltip has the whole text.
pub(super) fn cdmw_list_columns_fitting(
    ui: &egui::Ui,
    detail: &str,
    values: &[String],
) -> [f32; 4] {
    let measure = |text: String, style: egui::TextStyle| {
        ui.painter()
            .layout_no_wrap(text, style.resolve(ui.style()), ui.visuals().text_color())
            .size()
            .x
            + ui.spacing().button_padding.x * 2.0
    };
    let header = |text: &str| measure(crate::localization::tr(text), egui::TextStyle::Body);
    let view = header("View").max(ui.spacing().interact_size.y);
    let include = header("Include").max(ui.spacing().interact_size.y);
    let spacing = ui.spacing().item_spacing.x * 3.0;
    let available = ui.available_width();
    let wanted = values
        .iter()
        .map(|value| measure(value.clone(), egui::TextStyle::Small))
        .fold(header(detail).max(58.0), f32::max);
    let room = available - view - include - spacing - available * 0.3;
    let detail = wanted.min(room).max(header(detail).max(58.0));
    let name = (available - view - include - detail - spacing).max(24.0);
    [name, detail, view, include]
}

/// The visibility actions of Browse's Scene panel, on a part or a file of the
/// Parts list (P5). Viewport visibility only: Include is not touched.
pub(super) fn cdmw_part_visibility_actions(
    targets: &[u32],
    all: &[u32],
) -> [(&'static str, Vec<UiAction>); 2] {
    let others: Vec<u32> = all
        .iter()
        .copied()
        .filter(|part| !targets.contains(part))
        .collect();
    [
        (
            "Isolate",
            vec![
                UiAction::SetPartVisibility {
                    indices: others,
                    visible: false,
                },
                UiAction::SetPartVisibility {
                    indices: targets.to_vec(),
                    visible: true,
                },
            ],
        ),
        (
            "Hide",
            vec![UiAction::SetPartVisibility {
                indices: targets.to_vec(),
                visible: false,
            }],
        ),
    ]
}

pub(super) fn cdmw_part_visibility_menu(
    ui: &mut egui::Ui,
    actions: &mut Vec<UiAction>,
    targets: &[u32],
    all: &[u32],
    any_hidden: bool,
) {
    for (label, chosen) in cdmw_part_visibility_actions(targets, all) {
        if ui.button(crate::localization::tr(label)).clicked() {
            actions.extend(chosen);
            ui.close();
        }
    }
    if ui
        .add_enabled(any_hidden, Button::new(crate::localization::tr("Show All")))
        .clicked()
    {
        actions.push(UiAction::SetPartVisibility {
            indices: all.to_vec(),
            visible: true,
        });
        ui.close();
    }
}

pub(super) fn cdmw_list_cell<R>(
    ui: &mut egui::Ui,
    width: f32,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> R {
    let size = egui::vec2(width, ui.spacing().interact_size.y);
    ui.allocate_ui_with_layout(
        size,
        egui::Layout::left_to_right(egui::Align::Center),
        |ui| {
            ui.set_min_size(size);
            body(ui)
        },
    )
    .inner
}

pub(super) fn cdmw_list_header(
    ui: &mut egui::Ui,
    widths: [f32; 4],
    name: &str,
    detail: &str,
) -> [egui::Id; 2] {
    ui.horizontal(|ui| {
        cdmw_list_cell(ui, widths[0], |ui| ui.weak(crate::localization::tr(name)));
        cdmw_list_cell(ui, widths[1], |ui| ui.weak(crate::localization::tr(detail)));
        let mut ids = [egui::Id::NULL; 2];
        for (index, title) in ["View", "Include"].into_iter().enumerate() {
            ids[index] = cdmw_list_cell(ui, widths[index + 2], |ui| {
                ui.with_layout(
                    egui::Layout::centered_and_justified(egui::Direction::LeftToRight),
                    |ui| {
                        ui.label(crate::localization::tr(title)).on_hover_text(
                            crate::localization::tr("View: viewport only · Include: exported mesh"),
                        )
                    },
                )
                .inner
                .id
            });
        }
        ids
    })
    .inner
}

fn cdmw_chrome_row_height(context: &egui::Context) -> f32 {
    let style = context.style_of(context.theme());
    (style.spacing.interact_size.y + 6.0).max(24.0)
}

fn cdmw_chrome_fits_one_row(context: &egui::Context, available_width: f32) -> bool {
    let style = context.style_of(context.theme());
    let control_scale = (style.spacing.interact_size.y / 24.0).max(1.0);
    available_width >= CDMW_WIDE_CHROME_MIN_WIDTH * control_scale
}

pub(super) fn cdmw_sidebar_visible(context: &egui::Context, id: &str) -> bool {
    context.data_mut(|data| data.get_temp::<bool>(egui::Id::new(id)).unwrap_or(true))
}

/// Whether Escape now closes a floating tool panel (the front one that is not pinned).
/// Closing it comes before clearing the selection.
pub(super) fn cdmw_escape_closes_a_panel(context: &egui::Context) -> bool {
    let current = CdmwSidebarSettings::load(context);
    current
        .open
        .iter()
        .any(|page| Some(*page) != current.pinned)
}

pub(super) fn set_cdmw_sidebar_expanded(context: &egui::Context, id: &str, expanded: bool) {
    context.data_mut(|data| data.insert_temp(egui::Id::new(id), expanded));
    context.request_repaint();
}

/// Display modes that sample the material textures. Without an uploaded
/// texture they would draw a flat white model, so they are offered only once
/// one is bound.
pub(crate) const fn cdmw_view_mode_needs_textures(mode: ViewMode) -> bool {
    matches!(
        mode,
        ViewMode::TexturedSolid
            | ViewMode::BaseColor
            | ViewMode::GameOutdoor
            | ViewMode::NormalMap
            | ViewMode::BaseAlpha
            | ViewMode::MaterialResponse
            | ViewMode::LayerMask
    )
}

fn cdmw_view_mode_label(mode: ViewMode, islands: bool) -> &'static str {
    if mode == ViewMode::PartId && islands {
        return "Island colors";
    }
    if mode == ViewMode::UvChecker {
        return "UV Checker";
    }
    CDMW_VIEW_MODES
        .iter()
        .find_map(|(candidate, label)| (*candidate == mode).then_some(*label))
        .unwrap_or(ViewMode::TexturedSolid.label())
}

fn cdmw_screen_grid_id() -> egui::Id {
    egui::Id::new("cdmw_screen_grid_visible")
}

fn cdmw_screen_grid_visible(context: &egui::Context) -> bool {
    context.data_mut(|data| {
        data.get_temp::<bool>(cdmw_screen_grid_id())
            .unwrap_or(false)
    })
}

fn set_cdmw_screen_grid_visible(context: &egui::Context, visible: bool) {
    context.data_mut(|data| data.insert_temp(cdmw_screen_grid_id(), visible));
}

// The palette's text colour for the accent, chosen by the host for each theme.
const CDMW_ACCENT_TEXT: &str = "cdmw_accent_text_colour";

/// WCAG contrast ratio between two opaque colours.
pub(crate) fn cdmw_contrast(a: Color32, b: Color32) -> f32 {
    let luminance = |colour: Color32| {
        let [red, green, blue, _] = colour.to_array();
        [red, green, blue]
            .map(|channel| {
                let value = f32::from(channel) / 255.0;
                if value <= 0.04045 {
                    value / 12.92
                } else {
                    ((value + 0.055) / 1.055).powf(2.4)
                }
            })
            .into_iter()
            .zip([0.2126, 0.7152, 0.0722])
            .map(|(value, weight)| value * weight)
            .sum::<f32>()
    };
    let (a, b) = (luminance(a), luminance(b));
    (a.max(b) + 0.05) / (a.min(b) + 0.05)
}

/// `amount` of `a` over `b`, as an opaque colour.
pub(crate) fn cdmw_mix(a: Color32, b: Color32, amount: f32) -> Color32 {
    let (a, b) = (a.to_array(), b.to_array());
    let channel = |index: usize| {
        (f32::from(a[index]) * amount + f32::from(b[index]) * (1.0 - amount)).round() as u8
    };
    Color32::from_rgb(channel(0), channel(1), channel(2))
}

/// A fixed status colour, kept in hue but darkened or lightened until it reads at
/// 4.5:1 on this theme's panels and windows. Fixed colours were chosen for dark themes.
pub(crate) fn cdmw_readable(ui: &egui::Ui, colour: Color32) -> Color32 {
    cdmw_readable_in(ui.visuals(), colour)
}

pub(crate) fn cdmw_readable_in(visuals: &egui::Visuals, colour: Color32) -> Color32 {
    let backgrounds = [visuals.panel_fill, visuals.window_fill];
    let target = if visuals.dark_mode {
        Color32::WHITE
    } else {
        Color32::BLACK
    };
    (0..=20)
        .map(|step| cdmw_mix(target, colour, step as f32 / 20.0))
        .find(|candidate| {
            backgrounds
                .iter()
                .all(|background| cdmw_contrast(*candidate, *background) >= 4.5)
        })
        .unwrap_or(target)
}

/// A colour legend entry: the true swatch colour beside text in the normal colour.
/// Measured as one item so wrapping rows move it to the next line as a whole.
pub(crate) fn cdmw_legend(
    ui: &mut egui::Ui,
    colour: Color32,
    text: impl Into<egui::WidgetText>,
) -> egui::Response {
    let galley = text.into().into_galley(
        ui,
        Some(egui::TextWrapMode::Extend),
        f32::INFINITY,
        egui::TextStyle::Body,
    );
    let side = galley.size().y * 0.7;
    let gap = ui.spacing().item_spacing.x * 0.5;
    let (rect, response) = ui.allocate_exact_size(
        egui::vec2(side + gap + galley.size().x, galley.size().y),
        egui::Sense::hover(),
    );
    if ui.is_rect_visible(rect) {
        let swatch = egui::Rect::from_center_size(
            egui::pos2(rect.left() + side / 2.0, rect.center().y),
            egui::vec2(side, side),
        );
        ui.painter().rect(
            swatch,
            2.0,
            colour,
            ui.visuals().widgets.noninteractive.fg_stroke,
            egui::StrokeKind::Inside,
        );
        ui.painter().galley(
            egui::pos2(rect.left() + side + gap, rect.top()),
            galley,
            ui.visuals().text_color(),
        );
    }
    response
}

/// The font range CDMW sends (points); 6 to 16 when an older host sends none.
fn cdmw_font_range(theme: &Value) -> (f64, f64) {
    let min = theme
        .get("font_min_points")
        .and_then(Value::as_f64)
        .unwrap_or(6.0)
        .clamp(1.0, 72.0);
    let max = theme
        .get("font_max_points")
        .and_then(Value::as_f64)
        .unwrap_or(16.0)
        .clamp(min, 96.0);
    (min, max)
}

pub(crate) fn apply_host_theme_to_context(egui_context: &egui::Context, theme: &Value) {
    crate::localization::configure(egui_context, theme);
    crate::new_item_ui::fonts::configure_editor(egui_context, theme);
    let density = theme
        .get("density")
        .and_then(Value::as_str)
        .unwrap_or("compact");
    // Qt point sizes are typographic points; egui sizes are logical pixels.
    // At the Windows 96-DPI baseline this 4/3 conversion makes the embedded
    // text match the surrounding PySide controls instead of appearing tiny.
    // One font range on every surface (P11): CDMW sends it with the sizes.
    let (min_points, max_points) = cdmw_font_range(theme);
    let font_size = (theme
        .get("font_point_size")
        .and_then(Value::as_f64)
        .unwrap_or(10.0)
        .clamp(min_points, max_points) as f32)
        * (96.0 / 72.0);
    let data_font_size = (theme
        .get("data_font_point_size")
        .and_then(Value::as_f64)
        .unwrap_or(f64::from(font_size) * 72.0 / 96.0)
        .clamp(min_points, max_points) as f32)
        * (96.0 / 72.0);
    let min_font_size = min_points as f32 * (96.0 / 72.0);
    let window = cdmw_theme_colour(theme, "window", Color32::from_rgb(30, 30, 30));
    let dark = cdmw_theme_is_dark(theme, window);
    let active_theme = if dark {
        egui::Theme::Dark
    } else {
        egui::Theme::Light
    };
    let mut style = (*egui_context.style_of(active_theme)).clone();
    let (item_spacing, button_padding, interaction_height): (egui::Vec2, egui::Vec2, f32) =
        if density.eq_ignore_ascii_case("comfortable") {
            (egui::vec2(10.0, 8.0), egui::vec2(12.0, 7.0), 34.0)
        } else if density.eq_ignore_ascii_case("normal") {
            (egui::vec2(8.0, 6.0), egui::vec2(10.0, 5.0), 29.0)
        } else {
            (egui::vec2(6.0, 4.0), egui::vec2(8.0, 4.0), 25.0)
        };
    let _ = interaction_height;
    let metrics = theme.get("layout_metrics");
    let metric_pair = |name: &str, fallback: egui::Vec2| {
        metrics
            .and_then(|value| value.get(name))
            .and_then(Value::as_array)
            .and_then(|pair| {
                Some(egui::vec2(
                    pair.first()?.as_f64()? as f32,
                    pair.get(1)?.as_f64()? as f32,
                ))
            })
            .unwrap_or(fallback)
    };
    let metric = |name: &str| {
        metrics
            .and_then(|value| value.get(name))
            .and_then(Value::as_f64)
    };
    // The spacing the Qt stylesheet uses (P11 step 4).
    // ...but never looser than CDMW Native's editor (6,4 spacing, 5,3 padding,
    // 5,4 window margin): the side panels stay tight at every density.
    style.spacing.item_spacing =
        metric_pair("item_spacing", item_spacing).min(egui::vec2(6.0, 4.0));
    style.spacing.button_padding =
        metric_pair("frame_pad", button_padding).min(egui::vec2(5.0, 3.0));
    let window_pad = metric_pair("window_pad", egui::vec2(7.0, 6.0)).min(egui::vec2(5.0, 4.0));
    style.spacing.window_margin = egui::Margin::symmetric(window_pad.x as i8, window_pad.y as i8);
    if let Some(indent) = metric("indent") {
        style.spacing.indent = indent as f32;
    }
    if let Some(scrollbar) = metric("scrollbar") {
        style.spacing.scroll.bar_width = scrollbar as f32;
    }
    // Controls follow the text and its padding, not a fixed height.
    style.spacing.interact_size.y = font_size + 2.0 * style.spacing.button_padding.y;
    for (text_style, size, family) in [
        (
            egui::TextStyle::Small,
            (font_size - 96.0 / 72.0).max(min_font_size),
            egui::FontFamily::Proportional,
        ),
        (
            egui::TextStyle::Body,
            font_size,
            egui::FontFamily::Proportional,
        ),
        (
            egui::TextStyle::Button,
            font_size,
            egui::FontFamily::Proportional,
        ),
        (
            egui::TextStyle::Heading,
            font_size + 3.0,
            egui::FontFamily::Proportional,
        ),
        (
            egui::TextStyle::Monospace,
            data_font_size,
            egui::FontFamily::Monospace,
        ),
    ] {
        style
            .text_styles
            .insert(text_style, egui::FontId::new(size, family));
    }

    let surface = cdmw_theme_colour(theme, "surface", style.visuals.window_fill);
    let surface_alt = cdmw_theme_colour(theme, "surface_alt", style.visuals.faint_bg_color);
    let field = cdmw_theme_colour(theme, "field", style.visuals.extreme_bg_color);
    let field_alt = cdmw_theme_colour(theme, "field_alt", style.visuals.code_bg_color);
    let border = cdmw_theme_colour(theme, "border", style.visuals.window_stroke.color);
    let border_strong = cdmw_theme_colour(theme, "border_strong", border);
    let text = cdmw_theme_colour(theme, "text", style.visuals.text_color());
    let text_muted = cdmw_theme_colour(theme, "text_muted", text.gamma_multiply(0.72));
    let text_strong = cdmw_theme_colour(theme, "text_strong", text);
    let button = cdmw_theme_colour(theme, "button", surface_alt);
    let button_hover = cdmw_theme_colour(theme, "button_hover", button);
    let button_pressed = cdmw_theme_colour(theme, "button_pressed", surface);
    let button_border = cdmw_theme_colour(theme, "button_border", border_strong);
    let accent = cdmw_theme_colour(theme, "accent", Color32::from_rgb(53, 150, 215));
    let accent_soft = cdmw_theme_colour(theme, "accent_soft", accent.gamma_multiply(0.55));
    let mut visuals = if dark {
        egui::Visuals::dark()
    } else {
        egui::Visuals::light()
    };
    visuals.panel_fill = window;
    visuals.window_fill = surface;
    visuals.window_stroke = Stroke::new(1.0, border);
    visuals.faint_bg_color = surface_alt;
    visuals.extreme_bg_color = field;
    visuals.text_edit_bg_color = Some(field);
    visuals.code_bg_color = field_alt;
    visuals.weak_text_color = Some(text_muted);
    visuals.hyperlink_color = accent;
    visuals.warn_fg_color = cdmw_theme_colour(theme, "warning_text", visuals.warn_fg_color);
    visuals.error_fg_color = cdmw_theme_colour(theme, "error", visuals.error_fg_color);
    visuals.selection.bg_fill = accent_soft;
    // Selected controls use the muted accent surface, not the bright accent.
    visuals.selection.stroke = Stroke::new(1.0, text_strong);
    visuals.widgets.noninteractive.bg_fill = surface;
    visuals.widgets.noninteractive.weak_bg_fill = surface;
    visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0, border);
    visuals.widgets.noninteractive.fg_stroke = Stroke::new(1.0, text);
    visuals.widgets.inactive.bg_fill = button;
    visuals.widgets.inactive.weak_bg_fill = button;
    visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, button_border);
    visuals.widgets.inactive.fg_stroke = Stroke::new(1.0, text_strong);
    visuals.widgets.hovered.bg_fill = button_hover;
    visuals.widgets.hovered.weak_bg_fill = button_hover;
    visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, border_strong);
    visuals.widgets.hovered.fg_stroke = Stroke::new(1.0, text_strong);
    visuals.widgets.active.bg_fill = button_pressed;
    visuals.widgets.active.weak_bg_fill = button_pressed;
    visuals.widgets.active.bg_stroke = Stroke::new(1.0, accent);
    visuals.widgets.active.fg_stroke = Stroke::new(1.0, text_strong);
    visuals.widgets.open = visuals.widgets.hovered;
    // egui draws a disabled control with its enabled fill and border and only
    // fades it, so the fade alone must set it apart. Fade each theme as far as
    // its own disabled button text (as the host app draws it) and never below
    // 4.5:1, so disabled labels stay readable but no longer look clickable.
    let disabled_text = cdmw_contrast(
        cdmw_theme_colour(theme, "button_disabled_text", text_muted),
        cdmw_theme_colour(theme, "button_disabled", surface),
    );
    let target = disabled_text
        .min(cdmw_contrast(text_strong, button) * 0.6)
        .max(4.5);
    visuals.disabled_alpha = (35..=90)
        .map(|percent| percent as f32 / 100.0)
        .find(|alpha| {
            let fill = cdmw_mix(button, window, *alpha);
            cdmw_contrast(cdmw_mix(text_strong, fill, *alpha), fill) >= target
        })
        .unwrap_or(0.9);
    let accent_text = cdmw_theme_colour(theme, "accent_text", Color32::PLACEHOLDER);
    egui_context.data_mut(|data| {
        if accent_text == Color32::PLACEHOLDER {
            data.remove::<Color32>(egui::Id::new(CDMW_ACCENT_TEXT));
        } else {
            data.insert_temp(egui::Id::new(CDMW_ACCENT_TEXT), accent_text);
        }
    });
    style.visuals = visuals;
    egui_context.set_style_of(active_theme, style);
    // An explicit preference is required: egui-winit also reports the OS
    // theme, which previously replaced CDMW's dark style with a white UI.
    egui_context.set_theme(active_theme);
}

fn cdmw_theme_colour(theme: &Value, key: &str, fallback: Color32) -> Color32 {
    let Some(value) = theme
        .get("palette")
        .and_then(|palette| palette.get(key))
        .and_then(Value::as_str)
        .map(str::trim)
    else {
        return fallback;
    };
    let hex = value.strip_prefix('#').unwrap_or(value);
    if hex.len() != 6 {
        return fallback;
    }
    let Ok(red) = u8::from_str_radix(&hex[0..2], 16) else {
        return fallback;
    };
    let Ok(green) = u8::from_str_radix(&hex[2..4], 16) else {
        return fallback;
    };
    let Ok(blue) = u8::from_str_radix(&hex[4..6], 16) else {
        return fallback;
    };
    Color32::from_rgb(red, green, blue)
}

fn cdmw_theme_is_dark(theme: &Value, window: Color32) -> bool {
    match theme.get("variant").and_then(Value::as_str) {
        Some(value) if value.eq_ignore_ascii_case("light") => false,
        Some(value) if value.eq_ignore_ascii_case("dark") => true,
        _ => {
            let [red, green, blue, _] = window.to_array();
            (u32::from(red) * 299 + u32::from(green) * 587 + u32::from(blue) * 114) < 128_000
        }
    }
}

impl LabApplication {
    pub(super) fn apply_cdmw_theme(&mut self) {
        let Some(bridge) = &self.cdmw_bridge else {
            return;
        };
        self.apply_cdmw_theme_payload(&bridge.manifest().theme);
        crate::cdmw_layout::restore(&self.egui_context, &bridge.manifest().theme["layout"]);
        crate::shortcuts::apply_app_command_chords(&bridge.manifest().theme);
        let shortcuts = bridge.manifest().theme.get("shortcuts").cloned();
        let preview_settings = bridge.manifest().theme.get("preview_settings").cloned();
        self.apply_shortcut_overrides(shortcuts.as_ref());
        // The shared Preview settings come with the launch theme too. Only a later
        // theme update used to apply them, so a newly opened editor drew with its own
        // defaults (a near-black background, the default lighting) instead of what
        // Browse shows, and did not publish its own changes until then.
        if let Some(settings) = preview_settings {
            self.apply_shared_preview_settings(&settings);
        }
    }

    pub(super) fn current_shared_preview_settings(&self) -> serde_json::Value {
        let background = self.viewport_background_colour;
        serde_json::json!({
            "lighting_preset": self.lighting_preset.id(),
            "shadows": self.lighting_depth.shadows,
            "ambient_occlusion": self.lighting_depth.ambient_occlusion,
            "ground": self.ground_visible,
            "ground_grid": self.ground_grid,
            // One view mode and one background for every viewport (P4 V3). A session
            // without textures draws Faces, but the mode asked for is what is shared.
            "view_mode": crate::view_modes::shared_id(
                self.cdmw_preferred_view_mode(),
                self.cdmw_island_colours,
            ),
            "background_color": crate::view_modes::hex_colour([background.r(), background.g(), background.b()]),
        })
    }

    /// Adopt the host's shared Preview settings (Browse, dialogs and Create New
    /// Item use the same ones).
    pub(super) fn apply_shared_preview_settings(&mut self, settings: &serde_json::Value) {
        if let Some(preset) = settings
            .get("lighting_preset")
            .and_then(serde_json::Value::as_str)
            .and_then(cdmw_render_wgpu::LightingPreset::from_id)
        {
            self.lighting_preset = preset;
        }
        let flag = |name: &str, current: bool| {
            settings
                .get(name)
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(current)
        };
        self.lighting_depth.shadows = flag("shadows", self.lighting_depth.shadows);
        self.lighting_depth.ambient_occlusion =
            flag("ambient_occlusion", self.lighting_depth.ambient_occlusion);
        self.ground_visible = flag("ground", self.ground_visible);
        self.ground_grid = flag("ground_grid", self.ground_grid);
        if let Some((mode, islands)) = settings
            .get("view_mode")
            .and_then(serde_json::Value::as_str)
            .and_then(crate::view_modes::from_shared_id)
        {
            // The host's mode is the preference from here on, whatever this session
            // fell back from.
            self.cdmw_textured_view_mode_wanted = None;
            if (mode, islands) != (self.view_mode, self.cdmw_island_colours) {
                if islands && self.cdmw_state["mesh_islands"]["color_faces"].is_array() {
                    self.set_cdmw_island_colours(true);
                } else {
                    self.set_cdmw_display_mode(mode);
                }
            }
            if self.cdmw_mode() {
                self.follow_cdmw_texture_availability();
            }
        }
        if let Some([r, g, b]) = settings
            .get("background_color")
            .and_then(serde_json::Value::as_str)
            .and_then(crate::view_modes::parse_hex_colour)
        {
            self.viewport_background_colour = Color32::from_rgb(r, g, b);
        }
        self.shared_preview_settings = Some(self.current_shared_preview_settings());
    }

    pub(super) fn publish_shared_preview_settings_if_changed(&mut self) {
        let Some(agreed) = &self.shared_preview_settings else {
            // A host without shared settings (standalone runs) has nothing to follow.
            return;
        };
        let current = self.current_shared_preview_settings();
        if &current == agreed {
            return;
        }
        if let Some(bridge) = &self.cdmw_bridge
            && bridge.publish_preview_settings(current.clone()).is_ok()
        {
            self.shared_preview_settings = Some(current);
        }
    }

    pub(super) fn apply_cdmw_theme_payload(&self, theme: &Value) {
        self.remember_cdmw_host_scale(theme);
        apply_host_theme_to_context(&self.egui_context, theme);
    }

    pub(super) fn draw_cdmw_ui(&mut self, root_ui: &mut egui::Ui) -> Vec<UiAction> {
        let _language = crate::localization::enter(&self.egui_context);
        // Before any widget reads this frame's keys (Esc in a combo closes the combo only).
        self.popup_open_at_frame_start = egui::Popup::is_any_open(&self.egui_context);
        self.cdmw_hovered_part = None;
        self.cdmw_viewport_hovered_part = None;
        self.cdmw_part_name_rows.clear();
        self.shortcuts_live = true;
        let escape_free = self.selection_gesture.is_none()
            && self.edit_gesture.is_none()
            && !self.cdmw_pbr_paint.stroke_in_flight
            && !self.cdmw_pbr_paint.uv_drag_active
            && !self.cdmw_tattoo.gesture_active()
            && !self.egui_context.text_edit_focused()
            && !egui::Popup::is_any_open(&self.egui_context)
            && !self.cdmw_delete_guidance_open()
            && self.shortcut_editor.capture.is_none();
        if self.cdmw_browsing() {
            // Browse Archives is shown around the edit (P15 step 5a): the view only,
            // no panels, no shortcuts; clicks orbit. CDMW's Finish (its end-edit
            // prompt) still runs; its other commands wait for the editor, as keys do.
            self.shortcuts_live = false;
            self.shortcut_numpad_presses.clear();
            self.shortcut_direct_chords.clear();
            let mut actions = Vec::new();
            if let Some(index) = self
                .pending_host_commands
                .iter()
                .position(|command| command == "session.finish")
            {
                self.pending_host_commands.remove(index);
                actions.push(UiAction::FinishCdmw);
            }
            self.draw_cdmw_viewport(root_ui);
            actions.append(&mut self.pending_ui_actions);
            return actions;
        }
        let mut actions = Vec::new();
        self.draw_cdmw_delete_guidance(root_ui.ctx(), &mut actions);
        self.dispatch_cdmw_shortcuts(&root_ui.ctx().clone(), &mut actions);
        self.draw_cdmw_shortcut_editor(&root_ui.ctx().clone());
        self.draw_cdmw_session_bar(root_ui, &mut actions);
        self.draw_cdmw_handoff_banner(root_ui);
        self.draw_cdmw_blender_bridge_banner(root_ui, &mut actions);
        self.draw_cdmw_save_failed_banner(root_ui);
        self.draw_cdmw_correction_comparison_banner(root_ui, &mut actions);
        self.draw_cdmw_bottom_bar(root_ui, &mut actions);
        let tools_expanded = cdmw_sidebar_visible(&self.egui_context, CDMW_TOOLS_SIDEBAR);
        let rail = if self.hair.active() {
            if !CdmwSidebarSettings::load(&self.egui_context)
                .open
                .is_empty()
            {
                CdmwSidebarSettings::default().store(&self.egui_context);
            }
            None
        } else if tools_expanded {
            self.draw_cdmw_left_rail(root_ui, &mut actions);
            None
        } else {
            Some(self.draw_cdmw_icon_rail(root_ui))
        };
        if cdmw_sidebar_visible(&self.egui_context, CDMW_INSPECTOR_SIDEBAR) {
            self.draw_cdmw_right_panels(root_ui, &mut actions);
        } else {
            egui::Panel::right("cdmw_inspector_edge")
                .exact_size(root_ui.spacing().interact_size.y.max(24.0) + 8.0)
                .frame(egui::Frame::side_top_panel(root_ui.style()).inner_margin(4.0))
                .show(root_ui, |ui| {
                    if cdmw_sidebar_button(
                        ui,
                        "Expand Inspector",
                        CdmwSidebarIcon::Chevron(false),
                        false,
                        24.0,
                    )
                    .clicked()
                    {
                        set_cdmw_sidebar_expanded(ui.ctx(), CDMW_INSPECTOR_SIDEBAR, true);
                    }
                });
        }
        if rail.is_some() {
            self.draw_cdmw_compact_settings(root_ui, &mut actions);
        }
        self.draw_cdmw_viewport(root_ui);
        actions.append(&mut self.pending_ui_actions);
        self.draw_pbr_2d_uv_window(root_ui.ctx());
        self.escape_to_orbit(&root_ui.ctx().clone(), escape_free, &mut actions);
        let vertex_parameters_visible = !self.hair.active()
            && if tools_expanded {
                self.cdmw_rail_page == Some(CdmwRailPage::VertexParameters)
            } else {
                CdmwSidebarSettings::load(&self.egui_context)
                    .open
                    .contains(&CdmwSidebarPage::Tool(CdmwRailPage::VertexParameters))
            };
        self.tick_vertex_inspector(vertex_parameters_visible);
        if let Some(layout) = crate::cdmw_layout::changed(&self.egui_context)
            && let Some(bridge) = &self.cdmw_bridge
            && let Err(error) = bridge.publish_layout(layout)
        {
            self.status = format!("Could not save editor layout: {error}");
        }
        actions
    }

    fn cdmw_show_busy_controls(&self) -> bool {
        // Selection and weapon placement are already shown locally. Keep the UI steady
        // while the host records it; cdmw_busy still guards edits until the reply.
        self.cdmw_pending_request.as_ref().is_some_and(|pending| {
            !matches!(
                pending.origin,
                Some(
                    CdmwRequestOrigin::Selection
                        | CdmwRequestOrigin::WeaponPlacement
                        | CdmwRequestOrigin::ClipFrame
                )
            )
        }) || self.hair.preparing()
    }

    fn draw_cdmw_session_bar(&mut self, root_ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let busy = self.cdmw_show_busy_controls();
        let undo_count = state_u64(&self.cdmw_state, "undo_count");
        let redo_count = state_u64(&self.cdmw_state, "redo_count");
        let authoring = state_bool(&self.cdmw_state, "authoring_enabled");
        let policy_reason = state_str(&self.cdmw_state, "output_policy_reason").unwrap_or("");
        let cursor = state_u64(&self.cdmw_state, "history_cursor");
        let selected = self.selected_counts();
        let wide = cdmw_chrome_fits_one_row(&self.egui_context, root_ui.available_width());
        let row_height = cdmw_chrome_row_height(&self.egui_context);
        egui::Panel::top("cdmw_session_bar")
            .frame(
                egui::Frame::side_top_panel(root_ui.style())
                    .inner_margin(egui::Margin::symmetric(8, 3)),
            )
            .exact_size(if wide { row_height } else { row_height * 2.0 })
            .show(root_ui, |ui| {
                ui.horizontal(|ui| {
                    if self.cdmw_pending_request.as_ref().is_some_and(|pending| {
                        !matches!(
                            pending.origin,
                            Some(CdmwRequestOrigin::Selection | CdmwRequestOrigin::WeaponPlacement)
                        )
                    }) || self.hair.saving()
                    {
                        ui.add(Spinner::new());
                    }
                    if wide {
                        self.draw_cdmw_selection_history_controls(
                            ui, actions, busy, authoring, selected, cursor, undo_count, redo_count,
                        );
                    }
                    let available = ui.available_width().max(0.0);
                    ui.allocate_ui_with_layout(
                        egui::vec2(available, ui.spacing().interact_size.y),
                        egui::Layout::right_to_left(egui::Align::Center),
                        |ui| {
                            self.draw_cdmw_finish_control(
                                ui,
                                actions,
                                busy,
                                authoring,
                                policy_reason,
                            );
                            // Hair Tools has no tool rail to open Output in.
                            if !self.hair.active() {
                                self.draw_cdmw_output_chip(ui);
                            }
                        },
                    );
                });
                if !wide {
                    ui.horizontal_wrapped(|ui| {
                        self.draw_cdmw_selection_history_controls(
                            ui, actions, busy, authoring, selected, cursor, undo_count, redo_count,
                        );
                    });
                }
            });
    }

    #[allow(clippy::too_many_arguments)]
    fn draw_cdmw_selection_history_controls(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        busy: bool,
        authoring: bool,
        selected: SelectedCounts,
        cursor: u64,
        undo_count: u64,
        redo_count: u64,
    ) {
        use crate::shortcuts::ShortcutAction as Shortcut;
        let hinted = |response: egui::Response, action| match self.shortcut_tooltip(action) {
            Some(hint) => response.on_hover_text(hint),
            None => response,
        };
        ui.label(RichText::new(crate::localization::tr("Selection")).strong());
        if hinted(
            ui.add_enabled(
                !busy,
                Button::new(crate::localization::tr("Clear Selection")),
            ),
            Shortcut::ClearSelection,
        )
        .on_disabled_hover_text(crate::localization::tr(
            "Wait for the edit to finish.",
        ))
        .clicked()
        {
            actions.push(UiAction::ClearSelection);
        }
        let select_all = match self.selection_domain {
            SelectionDomain::Vertex => UiAction::SelectAllVertices,
            SelectionDomain::Edge => UiAction::SelectAllEdges,
            SelectionDomain::Face => UiAction::SelectAllFaces,
        };
        if hinted(
            ui.add_enabled(!busy, Button::new(crate::localization::tr("Select All"))),
            Shortcut::SelectAll,
        )
        .on_disabled_hover_text(crate::localization::tr(
            "Wait for the edit to finish.",
        ))
        .clicked()
        {
            actions.push(select_all);
        }
        let has_selection = if self.hair.active()
            && self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_none_or(|v| v == "edit")
        {
            !self.hair.selected.is_empty()
        } else {
            selected.total() > 0
        };
        if hinted(
            ui.add_enabled(
                !busy && has_selection,
                Button::new(crate::localization::tr("Invert")),
            ),
            Shortcut::InvertSelection,
        )
        .on_disabled_hover_text(crate::localization::tr(if busy {
            "Wait for the edit to finish."
        } else {
            "Select an element first"
        }))
        .clicked()
        {
            actions.push(UiAction::InvertSelection(self.selection_domain));
        }
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("History")).strong());
        let paint = self
            .cdmw_tattoo
            .active_history_counts()
            .or_else(|| self.cdmw_pbr_paint.active_history_counts());
        let (undo_count, redo_count) = paint.unwrap_or((undo_count, redo_count));
        let cursor = if paint.is_some() { undo_count } else { cursor };
        let drawing =
            self.cdmw_pbr_paint.gesture_active() || self.cdmw_tattoo.gesture_active();
        let can_step = !busy && !drawing && (paint.is_some() || authoring);
        if hinted(
            ui.add_enabled(
                can_step && undo_count > 0,
                Button::new(crate::localization::tr(if paint.is_some() { "Undo Paint" } else { "Undo" })),
            ),
            Shortcut::Undo,
        )
        .on_disabled_hover_text(crate::localization::tr(if drawing {
            "Wait for the active Mesh Editor stroke to finish."
        } else if busy {
            "Wait for the edit to finish."
        } else if paint.is_some() {
            "No paint step to undo"
        } else {
            "No Mesh Editor action to undo"
        }))
        .clicked()
        {
            actions.push(UiAction::Undo);
        }
        if hinted(
            ui.add_enabled(
                can_step && redo_count > 0,
                Button::new(crate::localization::tr(if paint.is_some() { "Redo Paint" } else { "Redo" })),
            ),
            Shortcut::Redo,
        )
        .on_disabled_hover_text(crate::localization::tr(if drawing {
            "Wait for the active Mesh Editor stroke to finish."
        } else if busy {
            "Wait for the edit to finish."
        } else if paint.is_some() {
            "No paint step to redo"
        } else {
            "No Mesh Editor action to redo"
        }))
        .clicked()
        {
            actions.push(UiAction::Redo);
        }
        ui.label(crate::localization::tr(format!(
            "Step {cursor} · {undo_count} undo · {redo_count} redo"
        )));
    }

    fn draw_cdmw_finish_control(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        busy: bool,
        authoring: bool,
        policy_reason: &str,
    ) {
        let enabled = (!busy || self.hair.active())
            && !self.hair.pending_finish
            && authoring
            && !self.cdmw_morph_comparison_active()
            && state_str(&self.cdmw_state["morph_refit"], "shape_restore_source")
                .unwrap_or("")
                .is_empty()
            && self.cdmw_host_connected;
        // Once there are edits to keep, Finish is the next step.
        let primary = enabled && state_u64(&self.cdmw_state, "undo_count") > 0;
        if ui
            .add_enabled(
                enabled,
                cdmw_primary_button(
                    ui,
                    crate::localization::tr(if self.hair.pending_finish {
                        "Saving hair before Finish…"
                    } else {
                        self.cdmw_finish_label()
                    }),
                    primary,
                ),
            )
            .on_disabled_hover_text(crate::localization::tr(if busy || self.hair.pending_finish {
                "Wait for the edit to finish."
            } else if self.cdmw_morph_comparison_active() {
                "Turn outfit corrections back on before finishing."
            } else if !state_str(&self.cdmw_state["morph_refit"], "shape_restore_source")
                .unwrap_or("")
                .is_empty()
            {
                "Apply or Cancel Restore fitting shape before finishing."
            } else if !authoring {
                policy_reason
            } else {
                "Waiting for the CDMW authoring host"
            }))
            .clicked()
        {
            actions.push(UiAction::FinishCdmw);
        }
    }

    fn draw_cdmw_status_contents(&self, ui: &mut egui::Ui) {
        let selected = self.selected_counts();
        let status_label = if self.selection_gesture.is_some() {
            "Live"
        } else if selected.total() > 0 {
            "Selected"
        } else {
            "Ready"
        };
        let colour = match status_label {
            "Selected" => Color32::from_rgb(96, 210, 135),
            "Live" => Color32::from_rgb(245, 190, 75),
            _ => Color32::from_gray(170),
        };
        ui.colored_label(
            cdmw_readable(ui, colour),
            RichText::new(crate::localization::tr(status_label)).strong(),
        );
        ui.separator();
        ui.label(crate::localization::tr(format!(
            "{} vertices · {} edges · {} faces",
            selected.vertices, selected.edges, selected.faces
        )));
        ui.separator();
        let failed = self.status.to_ascii_lowercase().contains("failed")
            || self.status.to_ascii_lowercase().contains("rejected")
            || self.status.to_ascii_lowercase().contains("error");
        let text = if failed {
            RichText::new(crate::localization::tr(&self.status))
                .color(cdmw_readable(ui, Color32::from_rgb(245, 105, 105)))
        } else {
            RichText::new(crate::localization::tr(&self.status))
        };
        let details = ui.small_button(crate::localization::tr("Details"));
        egui::Popup::from_toggle_button_response(&details)
            .close_behavior(egui::PopupCloseBehavior::CloseOnClickOutside)
            .show(|ui| {
                ui.set_max_width(560.0);
                ScrollArea::vertical().max_height(240.0).show(ui, |ui| {
                    ui.add(
                        egui::Label::new(crate::localization::tr(&self.status))
                            .wrap()
                            .selectable(true),
                    );
                });
                if ui.button(crate::localization::tr("Copy")).clicked() {
                    ui.ctx().copy_text(self.status.clone());
                }
            });
        ui.add(egui::Label::new(text).truncate())
            .on_hover_text(crate::localization::tr(&self.status));
    }

    fn draw_cdmw_bottom_bar(&mut self, root_ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let wide = cdmw_chrome_fits_one_row(&self.egui_context, root_ui.available_width());
        let row_height = cdmw_chrome_row_height(&self.egui_context);
        egui::Panel::bottom("cdmw_bottom_bar")
            .frame(
                egui::Frame::side_top_panel(root_ui.style())
                    .inner_margin(egui::Margin::symmetric(8, 3)),
            )
            .exact_size(if wide {
                row_height
            } else {
                row_height * 2.0
            })
            .show(root_ui, |ui| {
                ui.horizontal(|ui| {
                    use crate::shortcuts::ShortcutAction as Shortcut;
                    let hinted = |response: egui::Response, action| match self.shortcut_tooltip(action) {
                        Some(hint) => response.on_hover_text(hint),
                        None => response,
                    };
                    ui.label(RichText::new(crate::localization::tr("Navigation")).strong());
                    if hinted(
                        ui.add(Button::new(crate::localization::tr("Orbit")).selected(self.cdmw_orbit_mode))
                            .on_hover_text(
                                crate::localization::tr("Neutral navigation mode; edit gestures are inactive. RMB orbits, MMB pans, and the wheel zooms."),
                            ),
                        Shortcut::Orbit,
                    )
                    .clicked()
                    {
                        actions.push(UiAction::OrbitMode);
                    }
                    if hinted(ui.button(crate::localization::tr("Fit")), Shortcut::FrameAll).clicked() {
                        actions.push(UiAction::FrameAll);
                    }
                    if hinted(ui.button(crate::localization::tr("Frame Selected")), Shortcut::FrameSelected).clicked() {
                        actions.push(UiAction::FrameSelected);
                    }
                    ui.separator();
                    ui.label(RichText::new(crate::localization::tr("Views")).strong());
                    for (label, view, shortcut) in [
                        ("Front", StandardView::Front, Shortcut::ViewFront),
                        ("Back", StandardView::Back, Shortcut::ViewBack),
                        ("Top", StandardView::Top, Shortcut::ViewTop),
                        ("Left", StandardView::Left, Shortcut::ViewLeft),
                        ("Right", StandardView::Right, Shortcut::ViewRight),
                        ("Bottom", StandardView::Bottom, Shortcut::ViewBottom),
                    ] {
                        if hinted(ui.small_button(crate::localization::tr(label)), shortcut).clicked() {
                            actions.push(UiAction::StandardView(view));
                        }
                    }
                    ui.separator();
                    if hinted(ui.small_button(crate::localization::tr("Yaw -15°")), Shortcut::YawMinus15).clicked() {
                        actions.push(UiAction::OrbitYaw(-15.0));
                    }
                    if hinted(ui.small_button(crate::localization::tr("Yaw +15°")), Shortcut::YawPlus15).clicked() {
                        actions.push(UiAction::OrbitYaw(15.0));
                    }
                    if wide {
                        ui.separator();
                        self.draw_cdmw_status_contents(ui);
                    }
                });
                if !wide {
                    ui.horizontal(|ui| self.draw_cdmw_status_contents(ui));
                }
            });
    }

    fn sidebar_refusal(&self, page: CdmwSidebarPage) -> Option<String> {
        match page {
            CdmwSidebarPage::Tool(tool) => self.rail_page_refusal(tool),
            // Read-only documents still need the route picker and viewport.
            CdmwSidebarPage::Viewport | CdmwSidebarPage::Output => self
                .cdmw_show_busy_controls()
                .then(|| "Wait for the edit to finish.".to_owned()),
        }
    }

    fn draw_cdmw_icon_rail(&mut self, root_ui: &mut egui::Ui) -> egui::Rect {
        let width = root_ui.spacing().interact_size.y.max(32.0) + 12.0;
        egui::Panel::left("cdmw_tool_icons")
            .exact_size(width)
            .frame(egui::Frame::side_top_panel(root_ui.style()).inner_margin(6.0))
            .show(root_ui, |ui| {
                if cdmw_sidebar_button(
                    ui,
                    "Expand Tools",
                    CdmwSidebarIcon::Chevron(true),
                    false,
                    32.0,
                )
                .clicked()
                {
                    set_cdmw_sidebar_expanded(ui.ctx(), CDMW_TOOLS_SIDEBAR, true);
                    CdmwSidebarSettings::default().store(ui.ctx());
                }
                ui.separator();
                ScrollArea::vertical()
                    .id_salt("cdmw-icon-scroll")
                    .show(ui, |ui| {
                        for page in [CdmwSidebarPage::Viewport, CdmwSidebarPage::Output]
                            .into_iter()
                            .chain(
                                CDMW_RAIL_TOOLS
                                    .iter()
                                    .map(|(page, _, _)| CdmwSidebarPage::Tool(*page)),
                            )
                        {
                            // Separate the session pages and each tool group, as in the expanded rail.
                            if let CdmwSidebarPage::Tool(tool) = page
                                && CDMW_RAIL_GROUP_STARTS.contains(&tool)
                            {
                                ui.separator();
                            }
                            let refusal = self.sidebar_refusal(page);
                            let preparing = matches!(page, CdmwSidebarPage::Tool(tool)
                                if self.cdmw_tool_groups.refusal(tool).is_some());
                            let settings = CdmwSidebarSettings::load(ui.ctx());
                            let selected = match page {
                                CdmwSidebarPage::Viewport | CdmwSidebarPage::Output => settings.open.contains(&page),
                                CdmwSidebarPage::Tool(tool) => self.cdmw_rail_page == Some(tool),
                            };
                            let tooltip = self.shortcut_named(page.label(), match page {
                                CdmwSidebarPage::Viewport => Some(crate::shortcuts::ShortcutAction::PageViewport),
                                CdmwSidebarPage::Output => Some(crate::shortcuts::ShortcutAction::PageOutput),
                                CdmwSidebarPage::Tool(tool) => keyboard::rail_page_action(tool),
                            });
                            let response = ui
                                .add_enabled_ui(preparing || refusal.is_none(), |ui| {
                                    cdmw_sidebar_button_with_tooltip(
                                        ui,
                                        page.label(),
                                        tooltip,
                                        CdmwSidebarIcon::Page(page),
                                        selected,
                                        32.0,
                                    )
                                })
                                .inner;
                            if let Some(reason) = refusal {
                                let reason = crate::localization::tr(&reason);
                                if preparing {
                                    if response.on_hover_text(&reason).clicked() {
                                        self.status = reason;
                                    }
                                } else {
                                    response.on_disabled_hover_text(reason);
                                }
                                continue;
                            }
                            if response.clicked() {
                                let mut settings = settings;
                                if settings.open.last() == Some(&page) && selected {
                                    settings.close(page);
                                } else {
                                    if let CdmwSidebarPage::Tool(tool) = page {
                                        let viewport_tool = CDMW_RAIL_TOOLS
                                            .iter()
                                            .find(|(candidate, _, _)| *candidate == tool)
                                            .and_then(|(_, _, tool)| *tool);
                                        self.activate_cdmw_rail_page(tool, viewport_tool);
                                    }
                                    settings.show(page, ui.ctx());
                                }
                                settings.store(ui.ctx());
                            }
                        }
                    });
            })
            .response
            .rect
    }

    pub(super) fn activate_cdmw_rail_page(
        &mut self,
        page: CdmwRailPage,
        tool: Option<ViewportTool>,
    ) {
        self.disarm_cdmw_pbr_paint();
        if page != CdmwRailPage::RigWeights {
            self.cdmw_rig.brush = None;
        }
        if page != CdmwRailPage::Cloth {
            self.cdmw_cloth_paint.brush = None;
        }
        self.cdmw_rail_page = Some(page);
        if page == CdmwRailPage::MorphRefit {
            self.cancel_active_gesture("Morph & Refit opened");
            self.cdmw_orbit_mode = true;
        } else if page == CdmwRailPage::RigWeights {
            self.cancel_active_gesture("Rig inspection cancelled the previous gesture");
            self.viewport_tool = ViewportTool::Select;
            self.selection_domain = SelectionDomain::Vertex;
            self.cdmw_orbit_mode = false;
        } else if let Some(tool) = tool {
            if self.viewport_tool != tool {
                self.cancel_active_gesture("Tool change cancelled the previous gesture");
            }
            self.viewport_tool = tool;
            self.cdmw_orbit_mode = false;
        }
    }

    pub(super) fn open_cdmw_tool_settings(&mut self, context: &egui::Context, page: CdmwRailPage) {
        let tool = CDMW_RAIL_TOOLS
            .iter()
            .find(|(candidate, _, _)| *candidate == page)
            .and_then(|(_, _, tool)| *tool);
        self.activate_cdmw_rail_page(page, tool);
        if !cdmw_sidebar_visible(context, CDMW_TOOLS_SIDEBAR) {
            let mut settings = CdmwSidebarSettings::load(context);
            settings.show(CdmwSidebarPage::Tool(page), context);
            settings.store(context);
        }
    }

    fn draw_cdmw_settings_header(&mut self, ui: &mut egui::Ui, page: CdmwSidebarPage) {
        ui.horizontal(|ui| {
            let mut settings = CdmwSidebarSettings::load(ui.ctx());
            let pinned = settings.pinned == Some(page);
            let title_width = (ui.available_width()
                - ui.spacing().interact_size.y.max(24.0) * 2.0
                - ui.spacing().item_spacing.x * 2.0)
                .max(1.0);
            let title = ui.add_sized(
                [title_width, ui.spacing().interact_size.y],
                egui::Label::new(RichText::new(crate::localization::tr(page.label())).strong())
                    .truncate()
                    .halign(egui::Align::Min)
                    .selectable(false)
                    .sense(egui::Sense::hover()),
            );
            if !pinned {
                title
                    .on_hover_cursor(egui::CursorIcon::Grab)
                    .on_hover_text(crate::localization::tr("Drag to move this panel"));
            }
            let label = format!(
                "{} {} settings",
                if pinned { "Unpin" } else { "Pin" },
                page.label()
            );
            if cdmw_sidebar_button(ui, &label, CdmwSidebarIcon::Pin, pinned, 24.0).clicked() {
                // Replacing the dock leaves its previous page open and floating.
                settings.pinned = if pinned { None } else { Some(page) };
                settings.show(page, ui.ctx());
                settings.clone().store(ui.ctx());
            }
            if cdmw_sidebar_button(
                ui,
                &format!("Close {} settings", page.label()),
                CdmwSidebarIcon::Close,
                false,
                24.0,
            )
            .clicked()
            {
                settings.close(page);
                settings.store(ui.ctx());
            }
        });
        ui.separator();
    }

    fn draw_cdmw_compact_settings(&mut self, root_ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let context = root_ui.ctx().clone();
        let settings = CdmwSidebarSettings::load(&context);
        if settings.open.is_empty() {
            return;
        }
        let nested_popup = egui::Popup::is_any_open(&context);
        let had_gesture = self.selection_gesture.is_some() || self.edit_gesture.is_some();
        let had_text_focus = context.text_edit_focused();
        if let Some(page) = settings.pinned {
            egui::Panel::left("cdmw_pinned_tool_settings")
                .default_size(280.0)
                .min_size(230.0)
                .max_size(340.0)
                .resizable(true)
                .show(root_ui, |ui| {
                    self.draw_cdmw_settings_header(ui, page);
                    let morph_active = page == CdmwSidebarPage::Tool(CdmwRailPage::MorphRefit);
                    let footer_height = if morph_active {
                        self.cdmw_morph_footer_height(ui)
                    } else {
                        0.0
                    };
                    ScrollArea::vertical()
                        .max_height((ui.available_height() - footer_height).max(1.0))
                        .id_salt(("cdmw-settings-scroll", page.label()))
                        .auto_shrink([false, !morph_active])
                        .show(ui, |ui| {
                            self.draw_cdmw_sidebar_page(ui, page, actions);
                        });
                    if morph_active {
                        self.draw_cdmw_morph_footer(ui, actions);
                    }
                });
        }
        let bounds = root_ui
            .available_rect_before_wrap()
            .intersect(root_ui.max_rect());
        let width = 280.0_f32.min(bounds.width());
        let pressed_layer = context
            .input(|input| {
                input
                    .pointer
                    .interact_pos()
                    .filter(|_| input.pointer.any_pressed())
            })
            .and_then(|point| context.layer_id_at(point));
        for (index, page) in settings
            .open
            .iter()
            .copied()
            .filter(|page| Some(*page) != settings.pinned)
            .enumerate()
        {
            if pressed_layer == Some(page.layer()) {
                let mut current = CdmwSidebarSettings::load(&context);
                current.show(page, &context);
                current.store(&context);
            }
            // New panels cascade so their separate headers are apparent. Once
            // moved, egui retains the position through closing and docking.
            let offset = 28.0 * index as f32;
            let position = bounds.left_top()
                + egui::vec2(
                    offset.min((bounds.width() - width).max(0.0)),
                    offset.min((bounds.height() - 100.0).max(0.0)),
                );
            let area = egui::Area::new(page.layer().id)
                .order(egui::Order::Foreground)
                .movable(true)
                .default_pos(crate::cdmw_layout::position(
                    &context,
                    page.label(),
                    position,
                ))
                .constrain_to(bounds)
                .default_size(egui::vec2(width, 0.0))
                .show(&context, |ui| {
                    // Reset the previous measured size so expanded sections can
                    // grow to the remaining editor height and use the full width.
                    ui.set_width(width);
                    ui.set_max_height((bounds.bottom() - ui.cursor().top()).max(1.0));
                    let frame = egui::Frame::popup(ui.style()).inner_margin(6.0);
                    let frame_margin = frame.total_margin();
                    frame.show(ui, |ui| {
                        ui.set_width((width - frame_margin.sum().x).max(1.0));
                        self.draw_cdmw_settings_header(ui, page);
                        let morph_active = page == CdmwSidebarPage::Tool(CdmwRailPage::MorphRefit);
                        let footer_height = if morph_active {
                            self.cdmw_morph_footer_height(ui)
                        } else {
                            0.0
                        };
                        let height =
                            (bounds.bottom() - ui.cursor().top() - 6.0 - footer_height).max(1.0);
                        ScrollArea::vertical()
                            .id_salt(("cdmw-settings-scroll", page.label()))
                            .max_height(height)
                            .auto_shrink([false, true])
                            .show(ui, |ui| {
                                self.draw_cdmw_sidebar_page(ui, page, actions);
                            });
                        if morph_active {
                            self.draw_cdmw_morph_footer(ui, actions);
                        }
                    });
                });
            if area.response.dragged() {
                context.set_cursor_icon(egui::CursorIcon::Grabbing);
                crate::cdmw_layout::remember_position(
                    &context,
                    page.label(),
                    area.response.rect.min,
                );
            }
        }
        // Viewport input never dismisses tool windows. Escape closes only the
        // front floating panel after nested widgets and mesh gestures cancel.
        let mut current = CdmwSidebarSettings::load(&context);
        if !nested_popup
            && !had_gesture
            && !had_text_focus
            && let Some(page) = current
                .open
                .iter()
                .rev()
                .copied()
                .find(|page| Some(*page) != current.pinned)
            && context
                .input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Escape))
        {
            current.close(page);
            current.store(&context);
        }
    }

    fn draw_cdmw_sidebar_page(
        &mut self,
        ui: &mut egui::Ui,
        page: CdmwSidebarPage,
        actions: &mut Vec<UiAction>,
    ) {
        if let CdmwSidebarPage::Tool(tool) = page
            && let Some(reason) = self.cdmw_tool_groups.refusal(tool)
        {
            ui.label(crate::localization::tr(reason));
            return;
        }
        let enabled = self.sidebar_refusal(page).is_none();
        // Explicit IDs keep collapsing sections and edit fields alive when their
        // settings move between the expanded rail, floating area and dock.
        ui.scope_builder(
            egui::UiBuilder::new().id(egui::Id::new(("cdmw-settings-page", page.label()))),
            |ui| {
                ui.spacing_mut().combo_width = (ui.available_width() * 0.45).clamp(64.0, 112.0);
                ui.add_enabled_ui(enabled, |ui| match page {
                    CdmwSidebarPage::Viewport => self.draw_cdmw_viewport_section(ui, actions),
                    CdmwSidebarPage::Output => self.draw_cdmw_output_section(ui, actions),
                    CdmwSidebarPage::Tool(page) => match page {
                        CdmwRailPage::Select => self.draw_cdmw_selection_page(ui, actions),
                        CdmwRailPage::Move | CdmwRailPage::Rotate | CdmwRailPage::Scale => {
                            self.draw_cdmw_transform_page(ui, actions, page)
                        }
                        CdmwRailPage::Grab
                        | CdmwRailPage::Smooth
                        | CdmwRailPage::Inflate
                        | CdmwRailPage::Pinch => self.draw_cdmw_brush_page(ui, page),
                        CdmwRailPage::Bend => self.draw_bend_settings(ui),
                        CdmwRailPage::VertexParameters => {
                            self.draw_vertex_parameters_body(ui, actions)
                        }
                        CdmwRailPage::Topology => self.draw_cdmw_topology_page(ui, actions),
                        CdmwRailPage::Cleanup => self.draw_cdmw_cleanup_page(ui, actions),
                        CdmwRailPage::Normals => self.draw_cdmw_normals_page(ui, actions),
                        CdmwRailPage::Uv => self.draw_cdmw_uv_page(ui, actions),
                        CdmwRailPage::Cloth => self.draw_cdmw_cloth_page(ui, actions),
                        CdmwRailPage::Jiggle => self.draw_cdmw_jiggle_page(ui, actions),
                        CdmwRailPage::RigWeights => self.draw_cdmw_rig_weights_page(ui, actions),
                        CdmwRailPage::MorphRefit => self.draw_cdmw_morph_page(ui, actions),
                    },
                });
            },
        );
    }

    fn draw_cdmw_left_rail(&mut self, root_ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let busy = self.cdmw_show_busy_controls();
        let authoring = state_bool(&self.cdmw_state, "authoring_enabled");
        let policy_reason = state_str(&self.cdmw_state, "output_policy_reason")
            .unwrap_or("Authoring is unavailable under the current output policy")
            .to_owned();
        // While it shows headers, tool-button groups, Viewport, or Output, the
        // rail stays at its compact width; only an active tool's settings page
        // widens the panel.
        let compact = cdmw_side_panel_fit(
            root_ui,
            std::iter::once(cdmw_panel_title_width(root_ui, "Tools"))
                .chain(
                    [
                        "Viewport",
                        "Output",
                        "Selection",
                        "Transform",
                        "Sculpt",
                        "Mesh Data",
                        "Rig",
                        "Morph & Refit",
                    ]
                    .map(|title| cdmw_collapsed_header_width(root_ui, title)),
                )
                // An open group's buttons fit at this width (two to a row, long
                // names wrapped between words), so opening a group never needs a
                // wider rail.
                .chain(std::iter::once(
                    CDMW_RAIL_TOOLS[1..17]
                        .iter()
                        .map(|(_, label, _)| cdmw_tool_button_word_width(root_ui, label))
                        .fold(0.0_f32, f32::max)
                        * 2.0
                        + root_ui.spacing().item_spacing.x,
                ))
                .chain(
                    [
                        CDMW_RAIL_TOOLS[1].1,
                        CDMW_RAIL_TOOLS[2].1,
                        CDMW_RAIL_TOOLS[3].1,
                    ]
                    .map(|label| cdmw_tool_button_width(root_ui, label)),
                ),
        );
        let panel = egui::Panel::left("cdmw_tool_rail")
            .default_size(264.0_f32.max(compact))
            .min_size(compact)
            .max_size(480.0_f32.max(compact))
            .resizable(true);
        cdmw_show_fitted_side_panel(
            root_ui,
            panel,
            egui::Id::new("cdmw_tool_rail"),
            compact,
            self.cdmw_rail_page.is_some(),
            |ui, open| {
                ui.horizontal(|ui| {
                    if cdmw_sidebar_button(
                        ui,
                        "Collapse Tools",
                        CdmwSidebarIcon::Chevron(false),
                        false,
                        24.0,
                    )
                    .clicked()
                    {
                        set_cdmw_sidebar_expanded(ui.ctx(), CDMW_TOOLS_SIDEBAR, false);
                        CdmwSidebarSettings::default().store(ui.ctx());
                    }
                    ui.label(RichText::new(crate::localization::tr("Tools")).strong());
                });
                ui.separator();
                let morph_active = self.cdmw_rail_page == Some(CdmwRailPage::MorphRefit);
                let footer_height = if morph_active {
                    self.cdmw_morph_footer_height(ui)
                } else {
                    0.0
                };
                ScrollArea::vertical()
                    .max_height((ui.available_height() - footer_height).max(1.0))
                    .auto_shrink([false, false])
                    .id_salt("cdmw-tool-scroll")
                    .show(ui, |ui| {
                        ui.add_enabled_ui(!busy, |ui| {
                            ui.push_id("cdmw-viewport-root", |ui| {
                                // The Viewport shortcut asks for this section once.
                                let reveal = ui
                                    .ctx()
                                    .data_mut(|data| {
                                        data.remove_temp::<bool>(egui::Id::new(
                                            keyboard::CDMW_REVEAL_VIEWPORT,
                                        ))
                                    })
                                    .unwrap_or(false);
                                let section = crate::localization::collapsing("Viewport")
                                    .id_salt("cdmw-viewport")
                                    .default_open(false)
                                    .open(reveal.then_some(true))
                                    .show_unindented(ui, |ui| {
                                        self.draw_cdmw_sidebar_page(
                                            ui,
                                            CdmwSidebarPage::Viewport,
                                            actions,
                                        )
                                    });
                                if reveal {
                                    section.header_response.scroll_to_me(Some(egui::Align::Min));
                                }
                            });
                            ui.push_id("cdmw-output-root", |ui| {
                                // The Output chip beside Finish asks for this section once.
                                let reveal = ui
                                    .ctx()
                                    .data_mut(|data| {
                                        data.remove_temp::<bool>(egui::Id::new(CDMW_REVEAL_OUTPUT))
                                    })
                                    .unwrap_or(false);
                                let output_title = self.cdmw_blender_bridge_output_title(
                                    crate::localization::tr("Output"),
                                );
                                let section = egui::CollapsingHeader::new(output_title)
                                    .id_salt("cdmw-output")
                                    .default_open(false)
                                    .open(reveal.then_some(true))
                                    .show_unindented(ui, |ui| {
                                        self.draw_cdmw_sidebar_page(
                                            ui,
                                            CdmwSidebarPage::Output,
                                            actions,
                                        )
                                    });
                                if reveal {
                                    section.header_response.scroll_to_me(Some(egui::Align::Min));
                                }
                            });
                        });
                        ui.separator();
                        *open |= self.draw_cdmw_tool_group(
                            ui,
                            actions,
                            "Selection",
                            &CDMW_RAIL_TOOLS[0..1],
                            busy,
                            authoring,
                            &policy_reason,
                        );
                        *open |= self.draw_cdmw_tool_group(
                            ui,
                            actions,
                            "Transform",
                            &CDMW_RAIL_TOOLS[1..4],
                            busy,
                            authoring,
                            &policy_reason,
                        );
                        *open |= self.draw_cdmw_tool_group(
                            ui,
                            actions,
                            "Sculpt",
                            &CDMW_RAIL_TOOLS[4..9],
                            busy,
                            authoring,
                            &policy_reason,
                        );
                        *open |= self.draw_cdmw_tool_group(
                            ui,
                            actions,
                            "Mesh Data",
                            &CDMW_RAIL_TOOLS[9..16],
                            busy,
                            authoring,
                            &policy_reason,
                        );
                        *open |= self.draw_cdmw_tool_group(
                            ui,
                            actions,
                            "Rig",
                            &CDMW_RAIL_TOOLS[16..17],
                            busy,
                            authoring,
                            &policy_reason,
                        );
                        ui.add_space(3.0);
                        let active = self.cdmw_rail_page == Some(CdmwRailPage::MorphRefit);
                        let morph = ui
                            .add_enabled_ui(active || (!busy && authoring), |ui| {
                                crate::localization::collapsing("Morph & Refit")
                                    .id_salt("cdmw-morph-root")
                                    .default_open(false)
                                    .open(Some(active))
                                    .show_unindented(ui, |ui| {
                                        egui::Frame::group(ui.style()).show(ui, |ui| {
                                            self.draw_cdmw_sidebar_page(
                                                ui,
                                                CdmwSidebarPage::Tool(CdmwRailPage::MorphRefit),
                                                actions,
                                            );
                                        });
                                    })
                            })
                            .inner;
                        *open |= morph.openness > 0.0;
                        if morph
                            .header_response
                            .on_disabled_hover_text(crate::localization::tr(&policy_reason))
                            .clicked()
                        {
                            if active {
                                self.cdmw_rail_page = None;
                                self.cancel_active_gesture("Morph & Refit collapsed");
                                self.cdmw_orbit_mode = true;
                            } else {
                                self.activate_cdmw_rail_page(CdmwRailPage::MorphRefit, None);
                            }
                        }
                    });
                if morph_active {
                    self.draw_cdmw_morph_footer(ui, actions);
                }
            },
        );
    }

    /// Draws a tool group and says whether it shows a settings page, which is
    /// what needs the rail's working width. An open group of buttons fits the
    /// compact rail.
    #[allow(clippy::too_many_arguments)]
    fn draw_cdmw_tool_group(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        heading: &str,
        tools: &[(CdmwRailPage, &str, Option<ViewportTool>)],
        busy: bool,
        authoring: bool,
        policy_reason: &str,
    ) -> bool {
        ui.add_space(3.0);
        let active = tools
            .iter()
            .any(|(page, _, _)| self.cdmw_rail_page == Some(*page));
        let direct_selection = tools.len() == 1 && tools[0].0 == CdmwRailPage::Select;
        let group = ui
            .push_id(("cdmw-tool-group-root", heading), |ui| {
                if direct_selection && busy && !active {
                    ui.disable();
                }
                crate::localization::collapsing(heading)
                    .id_salt(("cdmw-tool-group", heading))
                    .default_open(false)
                    .open(if direct_selection {
                        Some(active)
                    } else {
                        active.then_some(true)
                    })
                    .show_unindented(ui, |ui| {
                        if !direct_selection {
                            let labels: Vec<&str> =
                                tools.iter().map(|(_, label, _)| *label).collect();
                            let grid = cdmw_tool_grid(ui, &labels, ui.available_width());
                            for row in 0..grid.rows {
                                // A wrapped name makes its row taller; every
                                // button of the row gets that height.
                                let height = grid
                                    .columns
                                    .iter()
                                    .enumerate()
                                    .filter_map(|(column, &width)| {
                                        let (_, label, _) = tools.get(grid.index(row, column))?;
                                        Some(cdmw_tool_button_height(ui, label, width))
                                    })
                                    .fold(0.0_f32, f32::max);
                                ui.horizontal(|ui| {
                                    for (column, &width) in grid.columns.iter().enumerate() {
                                        let Some(&tool) = tools.get(grid.index(row, column)) else {
                                            continue;
                                        };
                                        self.draw_cdmw_tool_tab(
                                            ui,
                                            tool,
                                            egui::vec2(width, height),
                                            busy,
                                            authoring,
                                            policy_reason,
                                        );
                                    }
                                });
                            }
                        }
                        // Keep the navigation together instead of inserting a
                        // settings page between rows of related tool buttons.
                        if let Some(active_page) = tools
                            .iter()
                            .map(|(page, _, _)| *page)
                            .find(|page| self.cdmw_rail_page == Some(*page))
                        {
                            ui.push_id(format!("cdmw-tool-page-{active_page:?}"), |ui| {
                                egui::Frame::group(ui.style()).show(ui, |ui| {
                                    self.draw_cdmw_sidebar_page(
                                        ui,
                                        CdmwSidebarPage::Tool(active_page),
                                        actions,
                                    );
                                });
                            });
                        }
                    })
            })
            .inner;
        if group.header_response.clicked() && active {
            if let Some(mut state) =
                egui::collapsing_header::CollapsingState::load(ui.ctx(), group.header_response.id)
            {
                state.set_open(false);
                state.store(ui.ctx());
            }
            self.cdmw_rail_page = None;
            self.cancel_active_gesture("Tool section collapsed");
            self.cdmw_orbit_mode = true;
        } else if group.header_response.clicked() && direct_selection && !busy {
            self.activate_cdmw_rail_page(CdmwRailPage::Select, Some(ViewportTool::Select));
        }
        // Selection's body is its page, so it needs room while it is (still
        // partly) open; other groups only while one of their tools is active.
        group.openness > 0.0 && (direct_selection || active)
    }

    fn draw_cdmw_tool_tab(
        &mut self,
        ui: &mut egui::Ui,
        (page, label, tool): (CdmwRailPage, &str, Option<ViewportTool>),
        size: egui::Vec2,
        busy: bool,
        authoring: bool,
        policy_reason: &str,
    ) {
        // Every button is one grid column wide and as tall as its row; a
        // longer name (a "Preparing" note) wraps inside it.
        ui.allocate_ui_with_layout(
            size,
            egui::Layout::top_down_justified(egui::Align::Center),
            |ui| {
                ui.set_width(size.x);
                self.draw_cdmw_tool_tab_button(
                    ui,
                    (page, label, tool),
                    size,
                    busy,
                    authoring,
                    policy_reason,
                );
            },
        );
    }

    fn draw_cdmw_tool_tab_button(
        &mut self,
        ui: &mut egui::Ui,
        (page, label, tool): (CdmwRailPage, &str, Option<ViewportTool>),
        size: egui::Vec2,
        busy: bool,
        authoring: bool,
        policy_reason: &str,
    ) {
        let active = self.cdmw_rail_page == Some(page);
        if let Some(reason) = self.cdmw_tool_groups.refusal(page).map(str::to_owned) {
            // Visible and focusable while its back end prepares (P4 V4): using it says why.
            let text = format!(
                "{} ({})",
                crate::localization::tr(label),
                crate::localization::tr("Preparing")
            );
            let response = ui
                .add(Button::new(text).min_size(size).wrap())
                .on_hover_text(crate::localization::tr(&reason));
            if response.clicked() {
                self.status = crate::localization::tr(&reason);
            }
            return;
        }
        let requires_authoring = !matches!(
            page,
            CdmwRailPage::Select | CdmwRailPage::VertexParameters | CdmwRailPage::RigWeights
        );
        let mut response = ui.add_enabled(
            !busy
                && (!requires_authoring || authoring)
                && (!self.cdmw_morph_comparison_active() || page == CdmwRailPage::Select),
            Button::new(crate::localization::tr(label))
                .selected(active)
                .min_size(size)
                .wrap(),
        );
        if let Some(hint) =
            keyboard::rail_page_action(page).and_then(|action| self.shortcut_tooltip(action))
        {
            response = response.on_hover_text(hint);
        }
        if response
            .on_disabled_hover_text(crate::localization::tr(if busy {
                "Wait for the edit to finish."
            } else if self.cdmw_morph_comparison_active() {
                "Turn outfit corrections back on to continue editing."
            } else {
                policy_reason
            }))
            .clicked()
        {
            if active {
                self.cdmw_rail_page = None;
                self.cancel_active_gesture("Tool closed");
                self.cdmw_orbit_mode = true;
            } else {
                self.activate_cdmw_rail_page(page, tool);
            }
        }
    }

    fn draw_cdmw_viewport_section(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        if self.view_mode != ViewMode::UvChecker
            && !CDMW_VIEW_MODES
                .iter()
                .any(|(mode, _)| *mode == self.view_mode)
        {
            self.view_mode = ViewMode::TexturedSolid;
        }
        self.follow_cdmw_texture_availability();
        let display_label = ui.label(crate::localization::tr("Display"));
        ComboBox::from_id_salt("Display")
            .width(ui.available_width())
            // Tall enough to show every mode: at the default 200 px the list
            // scrolls and the last choice sits out of sight.
            .height(480.0)
            .truncate()
            .selected_text(crate::localization::tr(cdmw_view_mode_label(
                self.view_mode,
                self.cdmw_island_colours,
            )))
            .show_ui(ui, |ui| {
                for (mode, label) in CDMW_VIEW_MODES {
                    let islands = label == "Island colors";
                    let enabled = (!cdmw_view_mode_needs_textures(mode)
                        || self.cdmw_textured_mode_available)
                        && (!islands || self.cdmw_state["mesh_islands"]["color_faces"].is_array());
                    let response = ui
                        .add_enabled(
                            enabled,
                            Button::new(crate::localization::tr(label)).selected(
                                self.view_mode == mode
                                    && (mode != ViewMode::PartId
                                        || self.cdmw_island_colours == islands),
                            ),
                        )
                        .on_disabled_hover_text(crate::localization::tr(
                            &self.cdmw_textured_mode_reason,
                        ));
                    if response.clicked() {
                        if islands {
                            self.set_cdmw_island_colours(true);
                        } else {
                            self.set_cdmw_display_mode(mode);
                        }
                    }
                }
            })
            .response
            .labelled_by(display_label.id);
        if !self.cdmw_textured_mode_available {
            ui.label(
                RichText::new(crate::localization::tr(&self.cdmw_textured_mode_reason))
                    .small()
                    .color(cdmw_readable(ui, Color32::from_rgb(230, 170, 90))),
            );
        }
        egui::ComboBox::from_id_salt("lighting_preset")
            .width(ui.available_width())
            .truncate()
            .selected_text(crate::localization::tr(self.lighting_preset.label()))
            .show_ui(ui, |ui| {
                for preset in cdmw_render_wgpu::LightingPreset::MENU {
                    ui.selectable_value(
                        &mut self.lighting_preset,
                        preset,
                        crate::localization::tr(preset.label()),
                    );
                }
            });
        if self.lighting_preset == cdmw_render_wgpu::LightingPreset::StudioFixed {
            let custom_label = self
                .custom_hdri_path
                .as_deref()
                .and_then(|path| path.file_name())
                .and_then(|name| name.to_str())
                .map(str::to_owned);
            let look_res = viewport_shading::draw_studio_look_panel_controls(
                ui,
                &mut self.studio_look,
                custom_label.as_deref(),
                self.custom_hdri_preview.is_some(),
                self.custom_hdri_error.as_deref(),
            );
            if look_res.browse_custom_hdri {
                actions.push(UiAction::BrowseCustomHdri);
            }
            if look_res.clear_custom_hdri {
                actions.push(UiAction::ClearCustomHdri);
            }
        }
        ui.horizontal_wrapped(|ui| {
            ui.checkbox(&mut self.show_normals, crate::localization::tr("Normals"))
                .on_hover_text(
                    crate::localization::tr("Shows short, sampled cyan lines pointing along vertex normals. These are direction guides, not bones or geometry."),
                );
            ui.checkbox(&mut self.show_bounds, crate::localization::tr("Bounds"));
            ui.checkbox(&mut self.lighting_depth.shadows, crate::localization::tr("Shadows"));
            ui.checkbox(&mut self.lighting_depth.ambient_occlusion, crate::localization::tr("Ambient occlusion"));
            ui.checkbox(&mut self.ground_visible, crate::localization::tr("Ground"))
                .on_hover_text(crate::localization::tr("Shows a floor under the model that receives its shadow."));
            ui.add_enabled(
                self.ground_visible,
                egui::Checkbox::new(&mut self.ground_grid, crate::localization::tr("Ground grid")),
            )
            .on_hover_text(crate::localization::tr("Draws grid lines on the floor, with the X axis in red and the Z axis in blue."));
            let bones_ready = !self.skeleton_overlay_lines.is_empty();
            ui.add_enabled(
                bones_ready,
                egui::Checkbox::new(&mut self.show_bones, crate::localization::tr("Bones")),
            )
            .on_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason))
            .on_disabled_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason));
        });
        ui.checkbox(
            &mut self.deformation_heatmap_enabled,
            crate::localization::tr("Persistent edit colours"),
        )
        .on_hover_text(
            crate::localization::tr("Shows cumulative deformation from the loaded topology: green for a small change, yellow for a medium change, and red for a large change. Turning this off only hides the preview; it never changes or saves the material."),
        );
        let mut screen_grid_visible = cdmw_screen_grid_visible(ui.ctx());
        if ui
            .checkbox(&mut screen_grid_visible, crate::localization::tr("Screen grid (overlay)"))
            .on_hover_text(
                crate::localization::tr("Optional two-dimensional alignment guide. It is off by default because it is drawn above the mesh."),
            )
            .changed()
        {
            set_cdmw_screen_grid_visible(ui.ctx(), screen_grid_visible);
        }
        ui.horizontal_wrapped(|ui| {
            if ui.small_button(crate::localization::tr("Fit")).clicked() {
                actions.push(UiAction::FrameAll);
            }
            if ui
                .small_button(crate::localization::tr("Selected"))
                .clicked()
            {
                actions.push(UiAction::FrameSelected);
            }
        });
        cdmw_section(
            ui,
            "cdmw-overlay-appearance",
            "Overlay appearance",
            None,
            |ui| {
                colour_row(ui, "Wire", &mut self.overlay_wire_colour);
                colour_row(ui, "Vertices", &mut self.overlay_vertex_colour);
                colour_row(ui, "Selection", &mut self.overlay_selection_colour);
                colour_row(
                    ui,
                    "Live selection",
                    &mut self.overlay_live_selection_colour,
                );
                ui.add(
                    crate::cdmw_ui::numeric::slider(&mut self.overlay_wire_width, 0.5..=6.0)
                        .text(crate::localization::tr("Wire width")),
                );
                ui.add(
                    crate::cdmw_ui::numeric::slider(&mut self.overlay_vertex_size, 0.5..=10.0)
                        .text(crate::localization::tr("Vertex size")),
                );
                colour_row(ui, "Background", &mut self.viewport_background_colour);
                // Also Shift+H; this works whatever the keyboard layout or focus.
                if ui.checkbox(&mut self.selection_highlight_hidden, crate::localization::tr("Hide selection highlight"))
                    .on_hover_text(crate::localization::tr(
                        "Stops tinting the selected part so its material can be judged. The part stays selected. Shortcut: Shift+H."))
                    .changed() {
                    self.face_selection_overlay = None;
                }
                ui.add_enabled_ui(screen_grid_visible, |ui| {
                    colour_row(ui, "Screen grid", &mut self.viewport_grid_colour);
                });
                if ui
                    .add(Button::new(crate::localization::tr("Reset appearance")).wrap())
                    .clicked()
                {
                    self.overlay_wire_colour = Color32::from_rgb(105, 125, 155);
                    self.overlay_vertex_colour = Color32::from_gray(205);
                    self.overlay_selection_colour = Color32::from_rgb(255, 145, 35);
                    self.overlay_live_selection_colour = Color32::from_rgb(80, 190, 255);
                    self.viewport_background_colour = Color32::from_rgb(6, 8, 10);
                    self.viewport_grid_colour = Color32::from_rgb(42, 48, 58);
                    self.overlay_wire_width = 1.2;
                    self.overlay_vertex_size = 2.5;
                    self.deformation_heatmap_enabled = true;
                }
            },
        );
        ui.separator();
        if ui
            .add(Button::new(crate::localization::tr("Keyboard Shortcuts...")).wrap())
            .clicked()
        {
            self.shortcut_editor.open = true;
        }
    }

    /// The mapping step's Weights choice for a rigged import. Returns None when the
    /// import has no weights, otherwise the chosen policy ("" until one is chosen).
    fn draw_cdmw_replacement_weights(
        ui: &mut egui::Ui,
        token: &str,
        weights: &Value,
    ) -> Option<String> {
        if !weights["rigged"].as_bool().unwrap_or(false) {
            return None;
        }
        let options = weights["options"].as_array().cloned().unwrap_or_default();
        let enabled = |policy: &str| {
            options.iter().any(|option| {
                option["policy"] == policy && option["enabled"].as_bool().unwrap_or(false)
            })
        };
        let id = egui::Id::new(("replacement_weights", token));
        let mut policy = ui
            .ctx()
            .data_mut(|data| data.get_temp::<String>(id))
            .unwrap_or_else(|| weights["default"].as_str().unwrap_or("").to_owned());
        if !policy.is_empty() && !enabled(&policy) {
            policy.clear();
        }
        ui.strong(crate::localization::tr("Weights"));
        ui.horizontal_wrapped(|ui| {
            for (value, title, help) in [
                ("preserve", "Keep Imported Weights", "Use the model's own weights. Its rig must be this model's game skeleton: export it with Export Rig GLB…, weight to it in Blender and keep the bones where they are."),
                ("reduce", "Reduce to Six Influences", "Keep each vertex's six strongest bones and rebalance them. A game vertex holds six."),
                ("fold", "Move to Parent Bones", "Keep the model's weights, but move weight on a bone the original model does not use to its nearest parent bone that it does. Those vertices then follow that parent rigidly."),
                ("extend", "Add Bones to Model (Experimental)", "Keep the model's weights exactly and add the game bones it uses to this model's bone list. Not yet tested in game."),
                ("transfer", "Transfer from Original", "Replace the model's weights with the original model's weights at the nearest surface. Works with any rig, or none."),
            ] {
                let available = enabled(value);
                let radio = ui.add_enabled(available, egui::RadioButton::new(policy == value, crate::localization::tr(title)));
                if radio.clicked() {
                    policy = value.to_owned();
                }
                let reason = options.iter().find(|option| option["policy"] == value)
                    .and_then(|option| option["reason"].as_str()).unwrap_or("");
                if available {
                    radio.on_hover_text(crate::localization::tr(help));
                } else if !reason.is_empty() {
                    radio.on_disabled_hover_text(crate::localization::tr(reason));
                }
            }
        });
        ui.ctx()
            .data_mut(|data| data.insert_temp(id, policy.clone()));
        if let Some(summary) = weights["summary"]
            .as_str()
            .filter(|summary| !summary.is_empty())
        {
            ui.small(crate::localization::tr(summary));
        }
        if policy.is_empty() {
            ui.colored_label(
                ui.visuals().warn_fg_color,
                crate::localization::tr(
                    "Choose how to handle this model's weights before applying.",
                ),
            );
        } else if policy == "transfer" {
            ui.small(crate::localization::tr("Transferred weights follow the nearest original surface, so rigid pieces such as horns may bend with what they touch. Check and fix them in Rig & Weights after applying."));
        } else if policy == "extend" {
            ui.colored_label(ui.visuals().warn_fg_color, crate::localization::tr("A model with added bones has not been tested in game yet. Test it in game before sharing the mod; if it fails, import again with Move to Parent Bones."));
        }
        Some(policy)
    }

    fn draw_cdmw_output_section(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        ui.add_enabled_ui(
            !self.cdmw_busy() && !self.cdmw_morph_comparison_active(),
            |ui| {
                ui.menu_button(crate::localization::tr("Export…"), |ui| {
                    for (format, label) in [
                        ("glb", "GLB (.glb)"),
                        ("fbx", "FBX (.fbx)"),
                        ("obj", "OBJ (.obj)"),
                    ] {
                        if ui.button(label).clicked() {
                            actions.push(UiAction::ChooseCdmwExport(format));
                            ui.close();
                        }
                    }
                    ui.small(crate::localization::tr(
                        "Keep the companion files to import your edits back into CDMW.",
                    ));
                });
            },
        );
        ui.separator();
        ui.add_enabled_ui(!self.cdmw_morph_comparison_active(), |ui| {
            self.draw_cdmw_output_policy(ui, actions, false);
        });
        if self.cdmw_returns_to_new_item() {
            self.draw_cdmw_blender_bridge_section(ui, actions);
            return;
        }
        ui.separator();
        if ui
            .add_enabled(
                state_bool(&self.cdmw_state, "authoring_enabled")
                    && !self.cdmw_morph_comparison_active(),
                Button::new(crate::localization::tr("Open Package in CDMW...")).wrap(),
            )
            .on_disabled_hover_text(crate::localization::tr(if self.cdmw_morph_comparison_active() {
                "Turn outfit corrections back on to continue editing."
            } else {
                "This session is read-only; choose an editable output route first"
            }))
            .clicked()
        {
            actions.push(UiAction::ChooseCdmwImportPackage);
        }
        self.draw_cdmw_blender_bridge_section(ui, actions);
    }

    /// The current output route as a short mode name and a one-line status.
    fn cdmw_output_summary(&self) -> (&'static str, &'static str) {
        let policy = state_str(&self.cdmw_state, "output_policy").unwrap_or("exact_game_asset");
        let ready = state_bool(&self.cdmw_state, "output_destination_ready");
        if self.cdmw_has_item_set() {
            return ("Item set", "Item set · original game files");
        }
        if self.cdmw_has_archive_refit() {
            return ("Archive Refit", "Archive Refit · original game files");
        }
        if self.cdmw_returns_to_new_item() {
            return (
                "Create New Item",
                "Finish sends the edit back to Create New Item",
            );
        }
        match policy {
            "replacement_game_asset" => ("Replacement", "Replacement · prepared game-asset output"),
            "exact_game_asset" => ("Exact", "Protected game-asset output"),
            "free_edit_rebuild" if ready => ("Free Edit", "Free Edit package folder ready"),
            "free_edit_rebuild" => ("Free Edit", "Choose a writable package folder"),
            _ => (
                "Read-only",
                "Read-only until an authoring output is selected",
            ),
        }
    }

    // Beside Finish, so the route that Finish follows is always visible.
    fn draw_cdmw_output_chip(&self, ui: &mut egui::Ui) {
        let (mode, status) = self.cdmw_output_summary();
        let text = format!(
            "{}: {}",
            crate::localization::tr("Output"),
            crate::localization::tr(mode)
        );
        if ui
            .button(text)
            .on_hover_text(format!(
                "{}\n{}",
                crate::localization::tr(status),
                crate::localization::tr("Click to choose how Finish saves this mesh.")
            ))
            .clicked()
        {
            let context = ui.ctx();
            if cdmw_sidebar_visible(context, CDMW_TOOLS_SIDEBAR) {
                context.data_mut(|data| data.insert_temp(egui::Id::new(CDMW_REVEAL_OUTPUT), true));
            } else {
                let mut settings = CdmwSidebarSettings::load(context);
                settings.show(CdmwSidebarPage::Output, context);
                settings.store(context);
            }
            context.request_repaint();
        }
    }

    pub(super) fn free_edit_refusal(&self) -> Option<&'static str> {
        if self.cdmw_has_archive_refit() {
            Some("Archive Refit keeps original game files. Open a separate mesh for Free Edit.")
        } else if self.cdmw_has_item_set()
            || self.cdmw_returns_to_new_item()
            || state_str(&self.cdmw_state, "output_policy") == Some("replacement_game_asset")
        {
            Some("Open a single original mesh for Free Edit.")
        } else {
            None
        }
    }

    // `heading` titles the controls where no Output header already does.
    fn draw_cdmw_output_policy(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        heading: bool,
    ) {
        let policy = state_str(&self.cdmw_state, "output_policy").unwrap_or("exact_game_asset");
        let exact = policy == "exact_game_asset";
        let free_edit = policy == "free_edit_rebuild";
        let replacement = policy == "replacement_game_asset";
        let free_edit_refusal = self.free_edit_refusal();
        if self.cdmw_returns_to_new_item() {
            self.draw_cdmw_handoff_output(ui, heading);
            return;
        }
        if heading {
            ui.label(RichText::new(crate::localization::tr("Output")).strong());
        }
        ui.horizontal_wrapped(|ui| {
            if ui.add_enabled(!replacement, Button::new(crate::localization::tr("Exact")).selected(exact)).clicked() && !exact {
                actions.push(UiAction::CdmwCommand {
                    command: "configure_output_policy",
                    arguments: json!({"policy": "exact_game_asset", "destination": ""}),
                    label: "Switch to exact output",
                });
            }
            if ui
                .add_enabled(free_edit_refusal.is_none(), Button::new(crate::localization::tr("Free Edit")).selected(free_edit))
                .on_hover_text(crate::localization::tr("Allows adding and removing geometry. Choose a folder for a new OBJ package."))
                .on_disabled_hover_text(crate::localization::tr(free_edit_refusal.unwrap_or("")))
                .clicked()
                && !free_edit
            {
                actions.push(UiAction::ChooseCdmwFreeEdit);
            }
        });
        let ready = state_bool(&self.cdmw_state, "output_destination_ready");
        let reason = state_str(&self.cdmw_state, "output_policy_reason").unwrap_or("");
        let summary = self.cdmw_output_summary().1;
        ui.label(crate::localization::tr(summary));
        if !reason.trim().is_empty() && reason.trim() != summary {
            ui.small(crate::localization::tr(reason));
        }
        if free_edit {
            let destination = state_str(&self.cdmw_state, "output_destination").unwrap_or("");
            let folder_label = if destination.is_empty() {
                "Choose output folder..."
            } else {
                "Change output folder..."
            };
            if ui
                .add_enabled(
                    free_edit_refusal.is_none(),
                    Button::new(crate::localization::tr(folder_label)).wrap(),
                )
                .on_hover_text(crate::localization::tr(
                    "Choose the parent folder for a new OBJ package.",
                ))
                .clicked()
            {
                actions.push(UiAction::ChooseCdmwFreeEdit);
            }
            if !destination.is_empty() {
                ui.small(destination);
            }
        } else {
            return;
        }
        if ui
            .add_enabled(
                ready && free_edit_refusal.is_none(),
                Button::new(crate::localization::tr("Export Free Edit Package")).wrap(),
            )
            .on_disabled_hover_text(crate::localization::tr(
                free_edit_refusal.unwrap_or("Choose a writable package folder"),
            ))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "export_free_edit",
                arguments: json!({}),
                label: "Export Free Edit OBJ",
            });
        }
    }

    pub(super) fn cdmw_has_archive_refit(&self) -> bool {
        !self.cdmw_has_item_set()
            && self
                .cdmw_state
                .get("archive_refit_assets")
                .and_then(Value::as_array)
                .is_some_and(|assets| !assets.is_empty())
    }

    pub(super) fn cdmw_has_item_set(&self) -> bool {
        self.cdmw_state["replacement"]["item_set"] == true
    }

    /// A static model (PAM or PAMLOD). Their exact writers keep the source
    /// faces and store no normals or tangents.
    pub(super) fn cdmw_static_model(&self) -> bool {
        matches!(
            state_str(&self.cdmw_state, "mesh_format"),
            Some("pam") | Some("pamlod")
        )
    }

    fn draw_cdmw_selection_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        ui.label(RichText::new(crate::localization::tr("Selection")).strong());
        ui.horizontal(|ui| {
            ui.selectable_value(
                &mut self.selection_domain,
                SelectionDomain::Vertex,
                crate::localization::tr("Vertex"),
            );
            ui.selectable_value(
                &mut self.selection_domain,
                SelectionDomain::Edge,
                crate::localization::tr("Edge"),
            );
            ui.selectable_value(
                &mut self.selection_domain,
                SelectionDomain::Face,
                crate::localization::tr("Face"),
            );
        });
        crate::localization::combo("Shape")
            .selected_text(crate::localization::tr(self.selection_tool.label()))
            .show_ui(ui, |ui| {
                for tool in [
                    SelectionTool::Click,
                    SelectionTool::Brush,
                    SelectionTool::Rectangle,
                    SelectionTool::Lasso,
                ] {
                    ui.selectable_value(
                        &mut self.selection_tool,
                        tool,
                        crate::localization::tr(tool.label()),
                    );
                }
            });
        crate::localization::combo("Operation")
            .selected_text(crate::localization::tr(format!(
                "{:?}",
                self.selection_operation
            )))
            .show_ui(ui, |ui| {
                for operation in [
                    SelectionOperation::Replace,
                    SelectionOperation::Add,
                    SelectionOperation::Subtract,
                    SelectionOperation::Toggle,
                ] {
                    ui.selectable_value(
                        &mut self.selection_operation,
                        operation,
                        crate::localization::tr(format!("{operation:?}")),
                    );
                }
            });
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Depth"));
            ui.selectable_value(
                &mut self.selection_visible_only,
                true,
                crate::localization::tr("Visible"),
            );
            ui.selectable_value(
                &mut self.selection_visible_only,
                false,
                crate::localization::tr("X-Ray"),
            );
        });
        if self.selection_tool == SelectionTool::Brush {
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                    .text(crate::localization::tr("Radius px")),
            );
        }
        let selected = self.selected_counts().for_domain(self.selection_domain);
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(selected > 0, Button::new(crate::localization::tr("Linked")))
                .clicked()
            {
                actions.push(UiAction::SelectLinked(self.selection_domain));
            }
            if ui
                .add_enabled(selected > 0, Button::new(crate::localization::tr("Grow")))
                .clicked()
            {
                actions.push(UiAction::GrowSelection(self.selection_domain));
            }
            if ui
                .add_enabled(selected > 0, Button::new(crate::localization::tr("Shrink")))
                .clicked()
            {
                actions.push(UiAction::ShrinkSelection(self.selection_domain));
            }
            if ui.button(crate::localization::tr("Invert")).clicked() {
                actions.push(UiAction::InvertSelection(self.selection_domain));
            }
        });
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        if ui
            .add_enabled(
                free_edit
                    && !self.cdmw_morph_comparison_active()
                    && self.selected_counts().faces > 0,
                Button::new(crate::localization::tr("Create Part")),
            )
            .on_disabled_hover_text(crate::localization::tr(
                "Create Part requires selected faces and Free Edit output",
            ))
            .clicked()
        {
            actions.push(UiAction::CdmwTopology {
                action: "separate",
                label: "Create part from selection",
                params: json!({}),
            });
        }
    }

    fn draw_cdmw_transform_page(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        page: CdmwRailPage,
    ) {
        let selected = self.selected_counts().total() > 0;
        match page {
            CdmwRailPage::Rotate => {
                ui.label(crate::localization::tr("Angle °")).on_hover_text(
                    crate::localization::tr(
                        "Drag a gizmo axis, ring, or center handle in the viewport.",
                    ),
                );
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.transform_rotate_step)
                        .speed(0.5)
                        .range(-360.0..=360.0),
                );
                let degrees = self.transform_rotate_step;
                ui.horizontal_wrapped(|ui| {
                    for (label, axis) in [
                        ("Rotate X", Vec3::X),
                        ("Rotate Y", Vec3::Y),
                        ("Rotate Z", Vec3::Z),
                    ] {
                        if ui
                            .add_enabled(selected, Button::new(crate::localization::tr(label)))
                            .clicked()
                        {
                            actions.push(UiAction::RotateStep { axis, degrees });
                        }
                    }
                });
            }
            CdmwRailPage::Scale => {
                ui.label(crate::localization::tr("Factor"))
                    .on_hover_text(crate::localization::tr(
                        "Drag a gizmo axis, ring, or center handle in the viewport.",
                    ));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.transform_scale_factor)
                        .speed(0.01)
                        .range(0.001..=100.0),
                );
                let factor = self.transform_scale_factor.max(0.001);
                ui.horizontal_wrapped(|ui| {
                    for (label, scale) in [
                        ("Scale X", Vec3::new(factor, 1.0, 1.0)),
                        ("Scale Y", Vec3::new(1.0, factor, 1.0)),
                        ("Scale Z", Vec3::new(1.0, 1.0, factor)),
                        ("Scale Uniform", Vec3::splat(factor)),
                    ] {
                        if ui
                            .add_enabled(selected, Button::new(crate::localization::tr(label)))
                            .clicked()
                        {
                            actions.push(UiAction::ScaleStep(scale));
                        }
                    }
                });
            }
            _ => {
                ui.label(crate::localization::tr("Axis step"))
                    .on_hover_text(crate::localization::tr(
                        "Drag a gizmo axis, ring, or center handle in the viewport.",
                    ));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.transform_translate_step).speed(0.001),
                );
                let step = self.transform_translate_step;
                ui.horizontal_wrapped(|ui| {
                    for (label, axis, sign) in [
                        ("-X", "x", -1.0),
                        ("+X", "x", 1.0),
                        ("-Y", "y", -1.0),
                        ("+Y", "y", 1.0),
                        ("-Z", "z", -1.0),
                        ("+Z", "z", 1.0),
                    ] {
                        if ui
                            .add_enabled(selected, Button::new(crate::localization::tr(label)))
                            .clicked()
                        {
                            let mut delta = [0.0_f32; 3];
                            let index = match axis {
                                "x" => 0,
                                "y" => 1,
                                _ => 2,
                            };
                            delta[index] = step * sign;
                            actions.push(UiAction::Nudge(Vec3::from_array(delta)));
                        }
                    }
                });
            }
        }
        if !selected {
            ui.small(crate::localization::tr(
                "Select vertices, edges, faces, or parts before transforming.",
            ));
        }
    }

    fn draw_cdmw_brush_page(&mut self, ui: &mut egui::Ui, page: CdmwRailPage) {
        ui.add(
            crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                .text(crate::localization::tr("Radius px")),
        )
        .on_hover_text(crate::localization::tr(
            if self.selected_counts().total() == 0 {
                "No selection: the brush affects vertices under its painted area."
            } else {
                "Selected: the painted brush area is clipped to the explicit selection."
            },
        ));
        if page != CdmwRailPage::Grab {
            let range = if page == CdmwRailPage::Inflate {
                -1.0..=1.0
            } else {
                0.01..=1.0
            };
            // An inactive Smooth/Pinch panel must not clamp Inflate's negative
            // strength just because both settings windows are being drawn.
            let clamping = if self.cdmw_rail_page == Some(page) {
                egui::SliderClamping::Always
            } else {
                egui::SliderClamping::Edits
            };
            let strength = ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.brush_strength, range)
                    .clamping(clamping)
                    .text(crate::localization::tr("Strength")),
            );
            if page == CdmwRailPage::Inflate {
                strength.on_hover_text(crate::localization::tr(
                    "Positive inflates; negative deflates along the surface normals.",
                ));
            }
        }
        crate::localization::combo("Falloff")
            .selected_text(crate::localization::tr(self.brush_falloff.label()))
            .show_ui(ui, |ui| {
                for falloff in [
                    BrushFalloff::Smooth,
                    BrushFalloff::Linear,
                    BrushFalloff::Constant,
                ] {
                    ui.selectable_value(
                        &mut self.brush_falloff,
                        falloff,
                        crate::localization::tr(falloff.label()),
                    );
                }
            });
        crate::localization::combo("Symmetry")
            .selected_text(crate::localization::tr(self.sculpt_symmetry.label()))
            .show_ui(ui, |ui| {
                for symmetry in [
                    SculptSymmetry::Off,
                    SculptSymmetry::X,
                    SculptSymmetry::Y,
                    SculptSymmetry::Z,
                ] {
                    ui.selectable_value(
                        &mut self.sculpt_symmetry,
                        symmetry,
                        crate::localization::tr(symmetry.label()),
                    );
                }
            })
            .response
            .on_hover_text(crate::localization::tr(format!(
                "{} mirrors in object space; unmatched vertices stay untouched.",
                self.sculpt_symmetry.label()
            )));
        if page == CdmwRailPage::Smooth {
            crate::localization::combo("Passes")
                .selected_text(crate::localization::tr(format_pass_count(
                    self.smooth_iterations,
                )))
                .show_ui(ui, |ui| {
                    for passes in 1..=8 {
                        ui.selectable_value(
                            &mut self.smooth_iterations,
                            passes,
                            crate::localization::tr(format_pass_count(passes)),
                        );
                    }
                });
        }
    }

    fn draw_cdmw_topology_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        // The PAM and PAMLOD exact writers keep the source face list, so an
        // exact Delete Selection there would only be refused at Finish.
        let static_exact_delete = state_str(&self.cdmw_state, "output_policy")
            == Some("exact_game_asset")
            && !self.cdmw_has_item_set()
            && self.cdmw_static_model();
        let selected = self.selected_counts();
        ui.label(RichText::new(crate::localization::tr("Tool options")).strong());
        egui::Grid::new("cdmw-topology-options")
            .num_columns(2)
            .min_col_width(0.0)
            .max_col_width((ui.available_width() - 112.0).max(70.0))
            .spacing([6.0, 6.0])
            .show(ui, |ui| {
                ui.label(crate::localization::tr("Extrude distance"));
                ui.add(crate::cdmw_ui::numeric::value(&mut self.extrude_distance).speed(0.001));
                ui.end_row();
                ui.label(crate::localization::tr("Extrude axis"));
                ComboBox::from_id_salt("cdmw_extrude_axis")
                    .width(44.0)
                    .selected_text(crate::localization::tr(
                        self.cdmw_extrude_axis.to_ascii_uppercase(),
                    ))
                    .show_ui(ui, |ui| {
                        for axis in ["x", "y", "z"] {
                            ui.selectable_value(
                                &mut self.cdmw_extrude_axis,
                                axis.to_owned(),
                                crate::localization::tr(axis.to_ascii_uppercase()),
                            );
                        }
                    });
                ui.end_row();
                ui.label(crate::localization::tr("Inset amount"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.inset_amount)
                        .speed(0.01)
                        .range(0.01..=0.95),
                );
                ui.end_row();
                ui.label(crate::localization::tr("Loop cuts"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_loop_cut_count)
                        .speed(1)
                        .range(1..=16),
                );
                ui.end_row();
                ui.label(crate::localization::tr("Cut position"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_loop_cut_factor)
                        .speed(0.01)
                        .range(0.001..=0.999),
                );
                ui.end_row();
                ui.label(crate::localization::tr("Smooth strength"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_refine_strength)
                        .speed(0.01)
                        .range(0.0..=1.0),
                );
                ui.end_row();
                ui.label(crate::localization::tr("Smooth passes"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_refine_iterations)
                        .speed(1)
                        .range(1..=12),
                );
                ui.end_row();
                ui.label(crate::localization::tr("Weld distance"));
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_weld_distance)
                        .speed(0.00001)
                        .range(0.000001..=1.0),
                );
                ui.end_row();
            });
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("Actions")).strong());
        ui.horizontal_wrapped(|ui| {
            for (label, action, availability) in [
                ("Delete Selection", "delete", selected.total() > 0 && !static_exact_delete),
                (
                    "Duplicate Selection",
                    "duplicate",
                    free_edit && selected.total() > 0,
                ),
                ("Subdivide", "subdivide", free_edit && selected.faces > 0),
                (
                    "Refine Smooth",
                    "refine_smooth",
                    free_edit && selected.faces > 0,
                ),
                ("Loop Cut", "loop_cut", free_edit && selected.edges > 0),
                ("Edge Split", "edge_split", free_edit && selected.edges > 0),
                ("Split", "split", free_edit && selected.total() > 0),
                ("Dissolve", "dissolve", free_edit && selected.total() > 0),
                ("Bridge", "bridge", free_edit && selected.edges > 0),
                ("Fill", "fill", free_edit && selected.edges > 0),
                ("Merge", "merge", free_edit && selected.vertices > 1),
                ("Weld", "weld", free_edit && selected.vertices > 1),
                ("Separate", "separate", free_edit && selected.faces > 0),
            ] {
                if ui
                    .add_enabled(
                        availability,
                        if action == "delete" {
                            cdmw_danger_button(ui, crate::localization::tr(label))
                        } else {
                            Button::new(crate::localization::tr(label))
                        },
                    )
                    .on_disabled_hover_text(crate::localization::tr(
                        if action == "delete" && static_exact_delete {
                            "Exact PAM and PAMLOD output keeps the source faces. Choose Free Edit to delete faces on this model."
                        } else if !free_edit && action != "delete" {
                            "This topology action requires Free Edit output"
                        } else {
                            "Select the required mesh elements first"
                        },
                    ))
                    .clicked()
                {
                    let params = match action {
                        "loop_cut" => json!({
                            "cuts": self.cdmw_loop_cut_count,
                            "factor": self.cdmw_loop_cut_factor,
                        }),
                        "refine_smooth" => json!({
                            "smooth_strength": self.cdmw_refine_strength,
                            "smooth_iterations": self.cdmw_refine_iterations,
                        }),
                        "weld" => json!({"threshold": self.cdmw_weld_distance}),
                        _ => json!({}),
                    };
                    actions.push(UiAction::CdmwTopology {
                        action,
                        label,
                        params,
                    });
                }
            }
        });
        ui.horizontal(|ui| {
            let extrude_label = if selected.faces > 0 {
                "Extrude Faces"
            } else {
                "Extrude Edges"
            };
            if ui
                .add_enabled(
                    free_edit && (selected.faces > 0 || selected.edges > 0),
                    Button::new(crate::localization::tr(extrude_label)),
                )
                .on_disabled_hover_text(crate::localization::tr(if !free_edit {
                    "Extrude requires Free Edit output"
                } else {
                    "Select faces or edges first"
                }))
                .clicked()
            {
                let offset = match self.cdmw_extrude_axis.as_str() {
                    "x" => [self.extrude_distance, 0.0, 0.0],
                    "y" => [0.0, self.extrude_distance, 0.0],
                    _ => [0.0, 0.0, self.extrude_distance],
                };
                actions.push(UiAction::CdmwTopology {
                    action: "extrude",
                    label: if selected.faces > 0 {
                        "Extrude faces"
                    } else {
                        "Extrude edges"
                    },
                    params: json!({"offset": offset}),
                });
            }
            if ui
                .add_enabled(
                    free_edit && selected.faces > 0,
                    Button::new(crate::localization::tr("Inset")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwTopology {
                    action: "inset",
                    label: "Inset faces",
                    params: json!({"amount": self.inset_amount}),
                });
            }
        });
    }

    fn draw_cdmw_cleanup_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        let exact_pac = state_str(&self.cdmw_state, "output_policy") == Some("exact_game_asset")
            && state_str(&self.cdmw_state, "mesh_format") == Some("pac")
            && self.cdmw_state.get("lod_index").and_then(Value::as_u64) == Some(0)
            && state_bool(&self.cdmw_state, "authoring_enabled");
        let selected =
            self.selected_counts().total() > 0 || !self.selected_part_indices().is_empty();
        ui.label(RichText::new(crate::localization::tr("Cleanup & Repair")).strong());
        if exact_pac {
            ui.label(format!(
                "{}: {}",
                crate::localization::tr("Exact"),
                crate::localization::tr("Remove Doubles"),
            ));
        } else if !free_edit {
            ui.colored_label(
                cdmw_readable(ui, Color32::from_rgb(245, 190, 75)),
                crate::localization::tr("Cleanup is locked by Exact output. Choose Free Edit under Output to allow topology repair."),
            );
        }
        ui.vertical(|ui| {
            ui.label(crate::localization::tr("Merge distance"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_cleanup_merge_distance)
                    .speed(0.00001)
                    .range(0.000001..=1.0),
            );
        });
        let threshold = self.cdmw_cleanup_merge_distance;
        ui.horizontal_wrapped(|ui| {
            for (label, action, params) in [
                (
                    "Remove Doubles",
                    "remove_doubles",
                    json!({"threshold": threshold}),
                ),
                ("Delete Loose Vertices", "delete_loose_vertices", json!({})),
                ("Compact Orphans", "compact_orphans", json!({})),
                ("Repair Winding", "fix_winding", json!({})),
                ("Fill Holes", "fill_holes", json!({})),
            ] {
                if ui
                    .add_enabled(
                        free_edit || (exact_pac && action == "remove_doubles"),
                        Button::new(crate::localization::tr(label)),
                    )
                    .on_hover_text(crate::localization::tr(if selected {
                        "Remove Doubles uses selected vertices. Other cleanup actions repair each selected element's owning Part."
                    } else {
                        "No selection: cleanup applies to every editable Part."
                    }))
                    .on_disabled_hover_text(
                        crate::localization::tr("Cleanup that changes topology requires Free Edit output"),
                    )
                    .clicked()
                {
                    actions.push(UiAction::CdmwMeshAction {
                        action,
                        label,
                        params,
                    });
                }
            }
        });
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("Mirror Copy")).strong());
        ui.horizontal_wrapped(|ui| {
            for (label, axis) in [("Mirror X", "x"), ("Mirror Y", "y"), ("Mirror Z", "z")] {
                if ui
                    .add_enabled(
                        free_edit && selected,
                        Button::new(crate::localization::tr(label)),
                    )
                    .on_disabled_hover_text(crate::localization::tr(if !free_edit {
                        "Mirrored geometry requires Free Edit output"
                    } else {
                        "Select mesh elements or Parts to mirror"
                    }))
                    .clicked()
                {
                    actions.push(UiAction::CdmwMeshAction {
                        action: "mirror",
                        label,
                        params: json!({"axis": axis}),
                    });
                }
            }
        });
    }

    fn draw_cdmw_normals_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let selected =
            self.selected_counts().total() > 0 || !self.selected_part_indices().is_empty();
        ui.checkbox(
            &mut self.show_normals,
            crate::localization::tr("Preview normal directions"),
        )
        .on_hover_text(crate::localization::tr(
            "Cyan sampled lines point away from the surface along the current vertex normals.",
        ));
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        // PAM and PAMLOD files store no normals or tangents; the game computes
        // them from the faces, so these tools would change nothing in the file.
        let static_exact = !free_edit && self.cdmw_static_model();
        if static_exact {
            ui.colored_label(
                cdmw_readable(ui, Color32::from_rgb(245, 190, 75)),
                crate::localization::tr("PAM and PAMLOD files store no normals or tangents. The game computes them from the faces."),
            );
        }
        ui.horizontal_wrapped(|ui| {
            for (label, action) in [
                ("Recalculate Normals", "recalculate_normals"),
                ("Generate Tangents", "generate_tangents"),
                ("Flip Normals", "flip_normals"),
                ("Sharpen Normals", "sharpen_normals"),
                ("Soften Normals", "soften_normals"),
                ("Weighted Normals", "weighted_normals"),
                ("Copy Source Normals", "copy_normals"),
            ] {
                // Create New Item's build keeps the template's tangent lanes, so a
                // generated tangent would be silently lost on the way back.
                let tangents_dropped = action == "generate_tangents" && self.cdmw_returns_to_new_item();
                // Flip reverses face winding, which no exact writer can store.
                let flip_blocked = action == "flip_normals"
                    && state_str(&self.cdmw_state, "output_policy") == Some("exact_game_asset");
                let enabled = selected && !tangents_dropped && !flip_blocked && !static_exact;
                let response = ui
                    .add_enabled(enabled, Button::new(crate::localization::tr(label)))
                    .on_hover_text(crate::localization::tr(if action == "copy_normals" {
                        "Copy Source Normals restores the matching original game-mesh normal rows."
                    } else {
                        "Selected elements target their owning Part for Recalculate, Weighted, and Tangents. Flip, Sharpen, Soften, and Copy can use element rows. Normal commands enable the direction preview automatically; tangents are recorded but have no line overlay."
                    }))
                    .on_disabled_hover_text(crate::localization::tr(if static_exact {
                        "PAM and PAMLOD files store no normals or tangents, so this would change nothing in the file. Choose Free Edit to author them in a new package."
                    } else if flip_blocked {
                        "Flip Normals reverses face winding, which Exact output cannot write. Choose Free Edit to flip faces."
                    } else if tangents_dropped {
                        "Create New Item builds tangents from the template, so generated tangents would not be kept."
                    } else {
                        "Select mesh elements or Parts first"
                    }));
                if response.clicked() {
                    if action != "generate_tangents" {
                        self.show_normals = true;
                    }
                    actions.push(UiAction::CdmwMeshAction {
                        action,
                        label,
                        params: json!({}),
                    });
                }
            }
        });
        if let Some(feedback) = &self.cdmw_normals_feedback {
            ui.label(RichText::new(crate::localization::tr(format!("Result: {feedback}"))).small());
        }
    }

    fn draw_cdmw_uv_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let selected =
            self.selected_counts().total() > 0 || !self.selected_part_indices().is_empty();
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        ui.label(RichText::new(crate::localization::tr("UV0 Editing")).strong());
        ui.horizontal_wrapped(|ui| {
            if ui
                .button(crate::localization::tr("Show UV Checker"))
                .on_hover_text(crate::localization::tr(
                    "UV tools move UV0, not the 3D mesh. Use the checker to see the result.",
                ))
                .clicked()
            {
                self.view_mode = ViewMode::UvChecker;
            }
        });
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Move step"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_uv_offset_step)
                    .speed(0.005)
                    .range(0.0001..=10.0),
            );
        });
        let offset = self.cdmw_uv_offset_step;
        ui.horizontal_wrapped(|ui| {
            for (label, uv) in [
                ("U-", [-offset, 0.0]),
                ("U+", [offset, 0.0]),
                ("V-", [0.0, -offset]),
                ("V+", [0.0, offset]),
            ] {
                if ui
                    .add_enabled(selected, Button::new(crate::localization::tr(label)))
                    .clicked()
                {
                    actions.push(UiAction::CdmwMeshAction {
                        action: "uv_transform",
                        label: "Move UV",
                        params: json!({"offset": uv}),
                    });
                }
            }
        });
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Scale factor"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_uv_scale_factor)
                    .speed(0.01)
                    .range(0.001..=100.0),
            );
        });
        let scale = self.cdmw_uv_scale_factor.max(0.001);
        ui.horizontal_wrapped(|ui| {
            for (label, params) in [
                (
                    "Scale UV",
                    json!({"scale": [scale, scale], "pivot": [0.5, 0.5]}),
                ),
                ("Flip U", json!({"flip_u": true, "pivot": [0.5, 0.5]})),
                ("Flip V", json!({"flip_v": true, "pivot": [0.5, 0.5]})),
                ("Rotate 90°", json!({"rotate": 90.0, "pivot": [0.5, 0.5]})),
            ] {
                if ui
                    .add_enabled(selected, Button::new(crate::localization::tr(label)))
                    .clicked()
                {
                    actions.push(UiAction::CdmwMeshAction {
                        action: "uv_transform",
                        label,
                        params,
                    });
                }
            }
        });
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("Island & Layout")).strong());
        ui.horizontal_wrapped(|ui| {
            for (label, params, needs_free_edit) in [
                (
                    "Normalize Island",
                    json!({"uv_island": true, "normalize": true}),
                    false,
                ),
                ("Normalize to 0-1", json!({"normalize": true}), false),
                ("Align U", json!({"align_u": "min"}), false),
                ("Align V", json!({"align_v": "min"}), false),
                (
                    "Planar Project",
                    json!({"projection": "planar", "plane": "xy"}),
                    false,
                ),
                ("Box Project", json!({"projection": "box"}), false),
                (
                    "Cylindrical Project",
                    json!({"projection": "cylindrical", "axis": "z"}),
                    false,
                ),
                (
                    "Auto Unwrap",
                    json!({"auto_uv": true, "allow_topology_change": true}),
                    true,
                ),
                ("Pack Islands", json!({"pack": true}), false),
                ("Snap to Grid", json!({"snap_grid": 0.01}), false),
            ] {
                let enabled = selected && (!needs_free_edit || free_edit);
                if ui
                    .add_enabled(enabled, Button::new(crate::localization::tr(label)))
                    .on_disabled_hover_text(crate::localization::tr(if !selected {
                        "Select mesh elements or Parts first"
                    } else {
                        "Auto Unwrap may split vertices and requires Free Edit output"
                    }))
                    .clicked()
                {
                    actions.push(UiAction::CdmwMeshAction {
                        action: "uv_transform",
                        label,
                        params,
                    });
                }
            }
        });
        ui.horizontal_wrapped(|ui| {
            ui.label(crate::localization::tr("Texture px"));
            ui.label(crate::localization::tr("W"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_uv_pixel_width)
                    .speed(1)
                    .range(1..=32768),
            );
            ui.label(crate::localization::tr("H"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_uv_pixel_height)
                    .speed(1)
                    .range(1..=32768),
            );
            if ui
                .add_enabled(
                    selected,
                    Button::new(crate::localization::tr("Snap Pixels")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwMeshAction {
                    action: "uv_transform",
                    label: "Snap UV to pixels",
                    params: json!({
                        "snap_pixels": true,
                        "texture_size": [
                            self.cdmw_uv_pixel_width,
                            self.cdmw_uv_pixel_height
                        ]
                    }),
                });
            }
        });
        if let Some(feedback) = &self.cdmw_uv_feedback {
            ui.label(RichText::new(crate::localization::tr(format!("Result: {feedback}"))).small());
        }
    }

    fn cdmw_morph_part_names(&self, indices: &[u32]) -> String {
        let parts = self
            .document
            .as_ref()
            .and_then(|doc| doc.lods.get(self.active_lod_index));
        let names: Vec<_> = indices
            .iter()
            .take(8)
            .map(|index| {
                parts
                    .and_then(|lod| lod.submeshes.get(*index as usize))
                    .map(|part| format!("{} · {}", index + 1, part.name))
                    .unwrap_or_else(|| format!("Part {}", index + 1))
            })
            .collect();
        if names.is_empty() {
            "None assigned".to_owned()
        } else {
            names.join(", ")
        }
    }

    fn draw_cdmw_morph_meshes(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        state: &Value,
    ) {
        let blocked = if self.cdmw_morph_comparison_active() {
            "Turn outfit corrections back on to change the loaded meshes."
        } else if state_bool(state, "authoring_baseline_ready") {
            "Save or discard the captured slider before loading meshes."
        } else if state_str(state, "correction_definition_id").is_some_and(|id| !id.is_empty()) {
            "Save or cancel the outfit correction before loading meshes."
        } else if state_bool(state, "unbaked") {
            "Reset or Bake before loading meshes."
        } else if state
            .get("refit")
            .is_some_and(|refit| !value_u32_list(refit, "garment_submesh_indices").is_empty())
        {
            "Clear Refit before loading meshes."
        } else {
            ""
        };
        let body = value_u32_list(state, "driver_submesh_indices");
        let mut assets = self
            .cdmw_state
            .get("archive_refit_assets")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if assets.is_empty() {
            assets.push(json!({
                "path": state_str(&self.cdmw_state, "loaded_mesh").unwrap_or("Current mesh"),
                "part_indices": (0..self.cdmw_state.get("submesh_count")
                    .and_then(Value::as_u64).unwrap_or_else(|| self.document.as_ref()
                        .and_then(|doc| doc.lods.get(self.active_lod_index))
                        .map_or(0, |lod| lod.submeshes.len() as u64))).collect::<Vec<_>>()
            }));
        }
        let bound = value_u32_list(
            state.get("refit").unwrap_or(&Value::Null),
            "garment_submesh_indices",
        );
        let step = cdmw_refit_setup_step(&body, &bound, &self.selected_part_indices());
        let garments = if body.is_empty() {
            Vec::new()
        } else if bound.is_empty() {
            self.document
                .as_ref()
                .and_then(|doc| doc.lods.get(self.active_lod_index))
                .map(|lod| {
                    (0..lod.submeshes.len() as u32)
                        .filter(|part| !body.contains(part))
                        .collect::<Vec<_>>()
                })
                .unwrap_or_default()
        } else {
            bound
        };
        for (number, role, title, load, select, assigned) in [
            (
                1,
                "body",
                "1 · Body",
                "Load body...",
                "Select body",
                body.as_slice(),
            ),
            (
                2,
                "armor",
                "2 · Garments",
                "Load garments...",
                "Select garments",
                garments.as_slice(),
            ),
        ] {
            if role == "armor" {
                ui.separator();
            }
            cdmw_step_heading(ui, title, step > number, step == number);
            if step == 1 && number == 1 {
                ui.weak(crate::localization::tr("Load the body that garments should follow, or choose a loaded mesh under Use loaded parts."));
            }
            ui.horizontal_wrapped(|ui| {
                // The current step highlights Load until there is something to select.
                let load_primary = step == number && blocked.is_empty() && assigned.is_empty();
                if ui.add_enabled(blocked.is_empty(), cdmw_primary_button(ui, crate::localization::tr(load), load_primary))
                    .on_hover_text(crate::localization::tr(if role == "body" {
                        "Choose any archive mesh and assign it as the body that drives shape changes."
                    } else {
                        "Choose armor or clothing to follow the body. If needed, the current mesh is assigned as the body."
                    })).on_disabled_hover_text(crate::localization::tr(blocked)).clicked()
                { actions.push(UiAction::ChooseCdmwRefitMesh { role }); }
                if ui.add_enabled(!assigned.is_empty(), cdmw_primary_button(ui, crate::localization::tr(select),
                    step == number && !assigned.is_empty()))
                    .on_hover_text(crate::localization::tr("Select the loaded Parts for editing. This does not load another file.")).clicked()
                { actions.push(UiAction::SetPartSelection(assigned.to_vec())); }
            });
            for (asset_index, asset) in assets.iter().enumerate() {
                let indices = value_u32_list(asset, "part_indices");
                let shown = indices
                    .iter()
                    .copied()
                    .filter(|part| {
                        if role == "body" {
                            body.contains(part)
                        } else {
                            !body.contains(part)
                        }
                    })
                    .collect::<Vec<_>>();
                if shown.is_empty() {
                    continue;
                }
                let path = state_str(asset, "path").unwrap_or("");
                ui.push_id(("refit-asset", role, asset_index), |ui| {
                    ui.add(
                        egui::Label::new(path.rsplit(['/', '\\']).next().unwrap_or(path))
                            .truncate(),
                    )
                    .on_hover_text(path);
                    ui.horizontal_wrapped(|ui| {
                        // The step heading names the role; the row says how much of the file it covers.
                        let mixed = indices.iter().any(|part| body.contains(part))
                            && indices.iter().any(|part| !body.contains(part));
                        let colour = if role == "body" {
                            REFIT_BODY_COLOUR
                        } else {
                            REFIT_ARMOR_COLOUR
                        };
                        if body.is_empty() {
                            ui.colored_label(
                                cdmw_readable(ui, colour),
                                cdmw_count(
                                    shown.len(),
                                    "1 Part · not assigned yet",
                                    "{} Parts · not assigned yet",
                                ),
                            );
                        } else if mixed {
                            ui.colored_label(
                                cdmw_readable(ui, colour),
                                crate::localization::tr(format!(
                                    "{} of {} Parts",
                                    shown.len(),
                                    indices.len()
                                )),
                            )
                            .on_hover_text(crate::localization::tr(if role == "body" {
                                "This file's other Parts are garment candidates."
                            } else {
                                "This file's other Parts are the body."
                            }));
                        } else {
                            ui.colored_label(
                                cdmw_readable(ui, colour),
                                cdmw_count(shown.len(), "1 Part", "{} Parts"),
                            );
                        }
                        if ui.small_button(crate::localization::tr("Select")).clicked() {
                            actions.push(UiAction::SetPartSelection(shown));
                        }
                    });
                });
            }
            if role == "body" {
                cdmw_section(
                    ui,
                    "refit-use-loaded-body",
                    "Use loaded parts",
                    None,
                    |ui| {
                        for (index, asset) in assets.iter().enumerate() {
                            let indices = value_u32_list(asset, "part_indices");
                            let path = state_str(asset, "path").unwrap_or("");
                            ui.push_id(index, |ui| {
                            ui.add(egui::Label::new(path.rsplit(['/', '\\']).next().unwrap_or(path)).truncate()).on_hover_text(path);
                            if ui.small_button(crate::localization::tr("Select")).clicked() {
                                actions.push(UiAction::SetPartSelection(indices.clone()));
                            }
                            if ui.add_enabled(blocked.is_empty() && !indices.is_empty(), Button::new(crate::localization::tr("Set as body")))
                                .on_hover_text(crate::localization::tr("Assign only this asset's Parts as the body. Other loaded assets become garment candidates."))
                                .on_disabled_hover_text(crate::localization::tr(blocked)).clicked()
                            {
                                actions.push(UiAction::CdmwCommand { command: "refit_set_driver",
                                    arguments: json!({"submesh_indices": indices}), label: "Set refit body" });
                            }
                        });
                        }
                        let selected = self.selected_part_indices();
                        if ui
                            .add_enabled(
                                blocked.is_empty() && !selected.is_empty(),
                                Button::new(crate::localization::tr("Set body from selection")),
                            )
                            .on_disabled_hover_text(crate::localization::tr(
                                if blocked.is_empty() {
                                    "Select one or more body Parts"
                                } else {
                                    blocked
                                },
                            ))
                            .clicked()
                        {
                            actions.push(UiAction::CdmwCommand {
                                command: "refit_set_driver",
                                arguments: json!({"submesh_indices": selected}),
                                label: "Set refit driver",
                            });
                        }
                    },
                );
            }
        }
        if !blocked.is_empty() {
            ui.weak(crate::localization::tr(blocked));
        }
        let selected = self.selected_part_indices();
        cdmw_section(ui, "morph-part-picker", "Choose Parts", None, |ui| {
            ui.weak(cdmw_count(
                selected.len(),
                "1 Part selected",
                "{} Parts selected",
            ));
            if ui
                .button(crate::localization::tr("Open Selection tool"))
                .clicked()
            {
                self.cancel_active_gesture("Open selection for Morph & Refit");
                self.open_cdmw_tool_settings(ui.ctx(), CdmwRailPage::Select);
            }
            let parts = self
                .document
                .as_ref()
                .and_then(|doc| doc.lods.get(self.active_lod_index))
                .map(|lod| {
                    lod.submeshes
                        .iter()
                        .enumerate()
                        .map(|(index, part)| (index as u32, part.name.clone()))
                        .collect::<Vec<_>>()
                })
                .unwrap_or_default();
            let visible = self.cdmw_visible_submeshes();
            ui.scope(|ui| {
                ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Truncate);
                for (index, name) in parts {
                    let mut checked = selected.contains(&index);
                    let row = ui.add_enabled(
                        visible
                            .as_ref()
                            .is_none_or(|visible| visible.contains(&index)),
                        egui::Checkbox::new(
                            &mut checked,
                            self.cdmw_part_name_atoms(
                                index,
                                crate::localization::tr(format!("{} · {name}", index + 1)),
                            ),
                        ),
                    );
                    self.track_cdmw_part_hover(ui, index, &row);
                    if row
                        .on_hover_text(&name)
                        .on_disabled_hover_text(crate::localization::tr(
                            "Show this Part in the Parts inspector before selecting it",
                        ))
                        .changed()
                    {
                        let mut next = selected.clone();
                        next.retain(|item| *item != index);
                        if checked {
                            next.push(index);
                        }
                        actions.push(UiAction::SetPartSelection(next));
                    }
                }
            });
        });
    }

    fn draw_cdmw_refit_roles(&self, ui: &mut egui::Ui, body: &[u32], garments: &[u32]) {
        ui.horizontal_wrapped(|ui| {
            ui.colored_label(
                cdmw_readable(ui, REFIT_BODY_COLOUR),
                cdmw_count(body.len(), "Body · 1 Part", "Body · {} Parts"),
            )
            .on_hover_text(self.cdmw_morph_part_names(body));
            ui.colored_label(
                cdmw_readable(ui, REFIT_ARMOR_COLOUR),
                cdmw_count(garments.len(), "Bound · 1 Part", "Bound · {} Parts"),
            )
            .on_hover_text(crate::localization::tr(format!(
                "Garments: {}",
                self.cdmw_morph_part_names(garments)
            )));
        });
    }

    fn draw_cdmw_refit_setup(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        state: &Value,
    ) -> bool {
        let profile_id = state_str(state, "profile_id").unwrap_or("");
        let selected_parts = self.selected_part_indices();
        let driver_parts = value_u32_list(state, "driver_submesh_indices");
        let bound_garments = value_u32_list(
            state.get("refit").unwrap_or(&Value::Null),
            "garment_submesh_indices",
        );
        let morph_unbaked = state_bool(state, "unbaked");
        let step = cdmw_refit_setup_step(&driver_parts, &bound_garments, &selected_parts);
        cdmw_step_heading(ui, "3 · Bind to body", step > 3, step == 3);
        ui.colored_label(
            cdmw_readable(
                ui,
                if bound_garments.is_empty() {
                    REFIT_ARMOR_COLOUR
                } else {
                    REFIT_READY_COLOUR
                },
            ),
            crate::localization::tr(if driver_parts.is_empty() {
                "Assign a body in step 1 first."
            } else if bound_garments.is_empty() {
                "Select garments, then bind."
            } else {
                "Ready to fit"
            }),
        );
        let has_driver = !driver_parts.is_empty();
        let can_bind = !profile_id.is_empty()
            && !morph_unbaked
            && has_driver
            && !selected_parts.is_empty()
            && selected_parts
                .iter()
                .all(|index| !driver_parts.contains(index));
        if ui
            .add_enabled(
                can_bind,
                cdmw_primary_button(
                    ui,
                    crate::localization::tr("Bind selected garments"),
                    can_bind && step == 3,
                ),
            )
            .on_disabled_hover_text(crate::localization::tr(if profile_id.is_empty() {
                "Activate a Morph profile before binding garments"
            } else if !has_driver {
                "Set the Refit driver Parts first"
            } else if morph_unbaked {
                "Reset or Bake before binding garments"
            } else if selected_parts
                .iter()
                .any(|index| driver_parts.contains(index))
            {
                "Body and garment Parts must be different"
            } else {
                "Select one or more clothing or armor Parts above"
            }))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "refit_bind",
                arguments: json!({"submesh_indices": selected_parts}),
                label: "Bind refit garments",
            });
        }
        let continue_to_fit = ui
            .add_enabled(
                !bound_garments.is_empty(),
                cdmw_primary_button(ui, crate::localization::tr("Continue to Fit"), step == 4),
            )
            .clicked();
        ui.separator();
        if ui
            .add_enabled(
                !profile_id.is_empty(),
                cdmw_danger_button(ui, crate::localization::tr("Clear Refit")),
            )
            .on_disabled_hover_text(crate::localization::tr(
                "Activate a Morph profile before clearing Refit",
            ))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "refit_clear",
                arguments: json!({}),
                label: "Clear refit",
            });
        }
        continue_to_fit
    }

    fn draw_cdmw_refit_section(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        state: &Value,
    ) -> bool {
        let profile_id = state_str(state, "profile_id").unwrap_or("");
        let selected_parts = self.selected_part_indices();
        let refit = state.get("refit").cloned().unwrap_or(Value::Null);
        let bound_garments = value_u32_list(&refit, "garment_submesh_indices");
        let mut go_to_setup = false;
        ui.push_id("morph-refit", |ui| {
            if profile_id.is_empty() || bound_garments.is_empty() {
                self.cdmw_refit_settings_dirty = RefitSettingsEdits::default();
                self.cdmw_refit_hydration_key.clear();
                ui.weak(crate::localization::tr("Bind garments in Setup."));
                go_to_setup = ui.button(crate::localization::tr("Go to Setup")).clicked();
                return;
            }
            let selected_bound_garments = selected_parts.iter().copied()
                .filter(|index| bound_garments.contains(index)).collect::<Vec<_>>();
            let scope_id = egui::Id::new("cdmw-refit-edit-scope");
            let previous = ui.data_mut(|data| data.get_temp::<(String, u8, Vec<u32>)>(scope_id));
            let mut scope = previous.as_ref().filter(|(profile, _, _)| profile == profile_id)
                .map_or(if selected_bound_garments.is_empty() { 0 } else { 1 }, |(_, scope, selected)| {
                    if *scope != 2 && selected != &selected_bound_garments && !selected_bound_garments.is_empty() { 1 } else { *scope }
                });
            let islands = self.selected_refit_islands(&bound_garments);
            ui.strong(crate::localization::tr("Fit the outfit"));
            let enabled_count = bound_garments.iter().filter(|part| {
                refit.get("garment_settings").and_then(Value::as_array).into_iter().flatten()
                    .find(|row| row["submesh_index"].as_u64() == Some(u64::from(**part)))
                    .is_none_or(|row| row["enabled"].as_bool() != Some(false)
                        || row["island_settings"].as_array().into_iter().flatten()
                            .any(|island| island["enabled"].as_bool() == Some(true)))
            }).count();
            let mut review_parts = false;
            ui.horizontal_wrapped(|ui| {
                ui.weak(crate::localization::tr(if bound_garments.len() == 1 { format!("{} enabled / 1 garment", enabled_count) }
                    else { format!("{} enabled / {} garments", enabled_count, bound_garments.len()) }));
                review_parts = ui.button(crate::localization::tr("Review parts")).clicked();
            });
            let can_fit = !self.cdmw_refit_settings_dirty.is_dirty();
            // While a preview is active, Bake in the footer is the next step instead.
            if ui.add_enabled(can_fit, cdmw_primary_button(ui, crate::localization::tr("Fit all enabled garments"),
                can_fit && !state_bool(state, "unbaked"))).on_hover_text(
                crate::localization::tr("Fit a fresh setup at 100% Tightness with at least 0.1% Clearance. Keeps Tightness values you have explicitly chosen, including 0% for loose skirts, drapes and hanging trim. Set modes and protection before fitting. Reset reverts it; Bake keeps it.")
            ).on_disabled_hover_text(crate::localization::tr("Apply pending settings before fitting.")).clicked() {
                // The host uses the authored body and its weights by default; only opting out is sent.
                let mut arguments = json!({});
                if !self.cdmw_refit_use_reference_body { arguments["reference_body"] = json!(false); }
                if !self.cdmw_refit_use_body_weights { arguments["body_weights"] = json!(false); }
                actions.push(UiAction::CdmwCommand { command: "refit_fit_to_body", arguments, label: "Fit to body" });
            }
            ui.checkbox(&mut self.cdmw_refit_use_reference_body, crate::localization::tr("Use the authored body"))
                .on_hover_text(crate::localization::tr("Fit from the body the outfit was made for, found from its skeleton, so authored drapes, layers and rigid pieces carry over. Turn off to fit to the current body only."));
            ui.add_enabled(self.cdmw_refit_use_reference_body, egui::Checkbox::new(
                &mut self.cdmw_refit_use_body_weights, crate::localization::tr("Take weights from the body")))
                .on_hover_text(crate::localization::tr("Cloth near the skin takes this body's skin weights, so it moves with the body instead of the one it was made for. Turn off to keep the outfit's own weights."));
            if let Some(label) = refit["reference_body"]["label"].as_str() {
                let name = label.rsplit('/').next().unwrap_or(label);
                ui.weak(crate::localization::tr(format!("Authored body: {}", name))).on_hover_text(label);
            } else if let Some(reason) = self.cdmw_state.get("refit_reference_reason").and_then(Value::as_str)
                .filter(|reason| !reason.is_empty() && self.cdmw_refit_use_reference_body)
            {
                // A Fit that quietly used only the current body looked like a poor authored-body fit.
                ui.colored_label(cdmw_readable(ui, REFIT_ARMOR_COLOUR),
                    crate::localization::tr(format!("Authored body not used: {}", reason)))
                    .on_hover_text(crate::localization::tr("This Fit used only the current body, so the outfit's authored drapes, layers and rigid pieces were not carried over."));
            }
            self.draw_cdmw_refit_feedback(ui, actions, &bound_garments);
            if state_bool(&refit, "distance_warning") {
                egui::CollapsingHeader::new(RichText::new(crate::localization::tr("Initial binding warning")).color(cdmw_readable(ui, REFIT_ARMOR_COLOUR)))
                    .id_salt("refit-binding-warning").show(ui, |ui| {
                        ui.label(crate::localization::tr("Initial binding: some garment vertices were far from the body. Check alignment and scale."));
                    });
            }
            ui.separator();
            ui.strong(crate::localization::tr("Adjust garments"));
            let scope_label = ui.label(crate::localization::tr("Editing"));
            ComboBox::from_id_salt("refit-editing-scope")
                .width(ui.available_width())
                .truncate()
                .selected_text(crate::localization::tr(match scope {
                    0 => format!("All bound garments · {}", bound_garments.len()),
                    2 => format!("Selected mesh islands · {}", islands.len()),
                    _ => format!("Selected garments · {}", selected_bound_garments.len()),
                }))
                .show_ui(ui, |ui| {
                    ui.selectable_value(&mut scope, 0, crate::localization::tr("All bound garments"));
                    ui.selectable_value(&mut scope, 1, crate::localization::tr("Selected garments"));
                    ui.selectable_value(&mut scope, 2, crate::localization::tr("Selected mesh islands"));
                }).response.labelled_by(scope_label.id);
            ui.data_mut(|data| data.insert_temp(scope_id, (profile_id.to_owned(), scope, selected_bound_garments.clone())));
            let part_targets = if scope == 0 { &bound_garments } else { &selected_bound_garments };
            let island_arguments = islands.iter().map(|(part, faces)| json!({"submesh_index": part, "face_indices": faces})).collect::<Vec<_>>();
            let effective_refit = if scope == 2 {
                let rows = islands.iter().enumerate().map(|(index, (part, faces))| {
                    let parent = refit["garment_settings"].as_array().into_iter().flatten()
                        .find(|row| row["submesh_index"].as_u64() == Some(u64::from(*part)));
                    let setting = parent.and_then(|parent| parent["island_settings"].as_array())
                        .and_then(|rows| rows.iter().find(|row| row["face_indices"] == json!(faces)))
                        .or(parent);
                    let mut values = refit_setting_values(setting);
                    values["submesh_index"] = json!(index);
                    values
                }).collect::<Vec<_>>();
                json!({"garment_settings": rows})
            } else { refit.clone() };
            let island_targets = (0..islands.len() as u32).collect::<Vec<_>>();
            let edit_targets = if scope == 2 { &island_targets } else { part_targets };
            let edit_identity = if scope == 2 { format!("{profile_id}:{islands:?}") } else { profile_id.to_owned() };
            let scope_changed = self.cdmw_refit_settings_dirty.retarget(&edit_identity, edit_targets);
            let mixed_fields = refit_mixed_fields(&effective_refit, edit_targets);
            let hydration_target = edit_targets.first().copied();
            if let Some(target) = hydration_target {
                let setting = effective_refit
                    .get("garment_settings")
                    .and_then(Value::as_array)
                    .and_then(|settings| {
                        settings.iter().find(|setting| {
                            setting.get("submesh_index").and_then(Value::as_u64)
                                == Some(u64::from(target))
                        })
                    });
                let hydration_key = format!(
                    "{}:{target}:{}",
                    state
                        .get("state_revision")
                        .and_then(Value::as_u64)
                        .unwrap_or(0),
                    setting.map_or_else(|| "default".to_owned(), Value::to_string)
                );
                if scope_changed || self.cdmw_refit_hydration_target != Some(target)
                    || self.cdmw_refit_hydration_key != hydration_key
                {
                    self.cdmw_refit_hydration_target = Some(target);
                    // Resident updates refresh untouched fields even while another
                    // control has an unapplied edit. Never turn that refresh into
                    // a change to be copied across the selected Parts.
                    if !self.cdmw_refit_settings_dirty.fields.contains("enabled") {
                        self.cdmw_refit_enabled = setting
                            .and_then(|value| value.get("enabled"))
                            .and_then(Value::as_bool)
                            .unwrap_or(true);
                    }
                    if !self.cdmw_refit_settings_dirty.fields.contains("intensity_percent") {
                        self.cdmw_refit_intensity = setting
                            .and_then(|value| value.get("intensity_percent"))
                            .and_then(Value::as_f64)
                            .unwrap_or(100.0) as f32;
                    }
                    if !self.cdmw_refit_settings_dirty.fields.contains("mode") {
                        self.cdmw_refit_mode = setting
                            .and_then(|value| value.get("mode"))
                            .and_then(Value::as_str)
                            .unwrap_or("surface")
                            .to_owned();
                    }
                    if !self.cdmw_refit_settings_dirty.fields.contains("clearance_percent") {
                        self.cdmw_refit_clearance = setting
                            .and_then(|value| value.get("clearance_percent"))
                            .and_then(Value::as_f64)
                            .unwrap_or(0.0) as f32;
                    }
                    if !self.cdmw_refit_settings_dirty.fields.contains("tightness_percent") {
                        self.cdmw_refit_tightness = refit_setting_values(setting)
                            .get("tightness_percent")
                            .and_then(Value::as_f64)
                            .unwrap_or(0.0) as f32;
                    }
                    if !self.cdmw_refit_settings_dirty.fields.contains("skin_pull_percent") {
                        self.cdmw_refit_skin_pull = setting
                            .and_then(|value| value.get("skin_pull_percent"))
                            .and_then(Value::as_f64)
                            .unwrap_or(0.0) as f32;
                    }
                    self.cdmw_refit_hydration_key = hydration_key;
                }
            }
            if scope == 2 {
                cdmw_section(ui, "refit-mesh-islands", "Choose mesh islands", review_parts.then_some(true), |ui| {
                    self.draw_cdmw_refit_island_parts(ui, actions, state);
                });
            } else {
                cdmw_section(ui, "refit-garment-parts", "Choose garments", review_parts.then_some(true), |ui| {
                    self.draw_cdmw_refit_garment_parts(ui, actions, state);
                });
            }
            ui.add_enabled_ui(!edit_targets.is_empty(), |ui| {
                let enabled_mixed = mixed_fields.contains("enabled")
                    && !self.cdmw_refit_settings_dirty.fields.contains("enabled");
                if enabled_mixed {
                    // An indeterminate checkbox starts by enabling the group.
                    self.cdmw_refit_enabled = false;
                }
                if ui.add(egui::Checkbox::new(&mut self.cdmw_refit_enabled, crate::localization::tr("Refit enabled"))
                    .indeterminate(enabled_mixed))
                    .on_hover_text(crate::localization::tr("Let these garments follow body Shape sliders. Apply to update the current preview."))
                    .changed()
                {
                    self.cdmw_refit_settings_dirty.mark("enabled");
                }
                let mode_mixed = mixed_fields.contains("mode")
                    && !self.cdmw_refit_settings_dirty.fields.contains("mode");
                let mut chose_mode = false;
                let mode_label = ui.label(crate::localization::tr("Fit as"));
                ComboBox::from_id_salt("refit-fitting-mode")
                    .width(ui.available_width())
                    .truncate()
                    .selected_text(crate::localization::tr(if !self.cdmw_refit_enabled && !enabled_mixed { "Skip" }
                    else if mode_mixed { "Mixed" } else { match self.cdmw_refit_mode.as_str() {
                        "rigid" => "Offset follow",
                        "rigid_component" => "Rigid component",
                        _ => "Flexible",
                    }}))
                    .show_ui(ui, |ui| {
                        if ui.selectable_value(
                            &mut self.cdmw_refit_mode,
                            "surface".to_owned(),
                            crate::localization::tr("Flexible"),
                        ).on_hover_text(crate::localization::tr("Follow the body surface. Suitable for cloth and flexible armor.")).clicked() {
                            self.cdmw_refit_settings_dirty.mark("mode");
                            chose_mode = true;
                        }
                        if ui.selectable_value(&mut self.cdmw_refit_mode, "rigid".to_owned(), crate::localization::tr("Offset follow"))
                            .on_hover_text(crate::localization::tr("Preserve each vertex's local offset from the body. This mode can bend a connected piece. Inward tightening requires Surface or Rigid component.")).clicked() {
                            self.cdmw_refit_settings_dirty.mark("mode");
                            chose_mode = true;
                        }
                        if ui.selectable_value(&mut self.cdmw_refit_mode, "rigid_component".to_owned(), crate::localization::tr("Rigid component"))
                            .on_hover_text(crate::localization::tr("Move each connected garment piece with one rotation and translation. Suitable for hard armor plates.")).clicked() {
                            self.cdmw_refit_settings_dirty.mark("mode");
                            chose_mode = true;
                        }
                        if ui.selectable_label(!self.cdmw_refit_enabled && !enabled_mixed, crate::localization::tr("Skip"))
                            .on_hover_text(crate::localization::tr("Leave these Parts out of body following and fitting. Their mode and settings are retained.")).clicked()
                        {
                            self.cdmw_refit_enabled = false;
                            self.cdmw_refit_settings_dirty.mark("enabled");
                        }
                    }).response.labelled_by(mode_label.id);
                if chose_mode && !enabled_mixed && !self.cdmw_refit_enabled {
                    self.cdmw_refit_enabled = true;
                    self.cdmw_refit_settings_dirty.mark("enabled");
                }
                let tightness_enabled = if self.cdmw_refit_settings_dirty.fields.contains("mode") {
                    self.cdmw_refit_mode != "rigid"
                } else {
                    !effective_refit.get("garment_settings").and_then(Value::as_array).into_iter().flatten().any(|row| {
                        row.get("submesh_index").and_then(Value::as_u64).is_some_and(|index| {
                            edit_targets.iter().any(|target| u64::from(*target) == index)
                        }) && row.get("mode").and_then(Value::as_str) == Some("rigid")
                    })
                };
                ui.push_id("refit-tightness", |ui| {
                    if ui.add_enabled(
                        tightness_enabled,
                        crate::cdmw_ui::numeric::slider(&mut self.cdmw_refit_tightness, 0.0..=100.0)
                            .text(crate::localization::tr("Tightness %")),
                    ).on_hover_text(crate::localization::tr("0% preserves loose shape while repairing body intersections. Increase only on Parts, mesh islands or areas intended to fit snugly, such as a waist band or sleeve. Keep skirts, drapes and hanging trim at 0%. Rigid components move without changing size."))
                        .on_disabled_hover_text(crate::localization::tr("Tightness requires Surface or Rigid component mode on every selected garment."))
                        .changed() {
                        self.cdmw_refit_settings_dirty.mark("tightness_percent");
                    }
                    refit_mixed_numeric_choice(ui, "tightness_percent", mixed_fields.contains("tightness_percent"), tightness_enabled, &mut self.cdmw_refit_settings_dirty);
                });
                ui.push_id("refit-clearance", |ui| {
                    if ui.add(
                        crate::cdmw_ui::numeric::slider(&mut self.cdmw_refit_clearance, 0.0..=5.0)
                            .text(crate::localization::tr("Clearance %")),
                    ).on_hover_text(crate::localization::tr("Minimum outward space from the body, as a percentage of body size. Positive clearance also repairs vertices already inside the body.")).changed() {
                        self.cdmw_refit_settings_dirty.mark("clearance_percent");
                    }
                    refit_mixed_numeric_choice(ui, "clearance_percent", mixed_fields.contains("clearance_percent"), true, &mut self.cdmw_refit_settings_dirty);
                });
                // Only the authored-body fit reads it; the bound fitter has Tightness.
                let pull_enabled = self.cdmw_refit_use_reference_body;
                ui.push_id("refit-skin-pull", |ui| {
                    if ui.add_enabled(
                        pull_enabled,
                        crate::cdmw_ui::numeric::slider(&mut self.cdmw_refit_skin_pull, 0.0..=100.0)
                            .text(crate::localization::tr("Pull to skin %")),
                    ).on_hover_text(crate::localization::tr("With the authored body, closes this share of the outfit's own gap to the skin, down to Clearance. Layers on top move in with it. Cloth hanging well clear of the body keeps its drape. 0% keeps the outfit as made."))
                        .on_disabled_hover_text(crate::localization::tr("Pull to skin needs Use the authored body."))
                        .changed() {
                        self.cdmw_refit_settings_dirty.mark("skin_pull_percent");
                    }
                    refit_mixed_numeric_choice(ui, "skin_pull_percent", mixed_fields.contains("skin_pull_percent"), pull_enabled, &mut self.cdmw_refit_settings_dirty);
                });
                let following = if mixed_fields.contains("intensity_percent")
                    && !self.cdmw_refit_settings_dirty.fields.contains("intensity_percent") {
                    crate::localization::tr("Mixed")
                } else { format!("{:.1}%", self.cdmw_refit_intensity) };
                let following_title = format!("{} · {following}", crate::localization::tr("Follow body shape"));
                cdmw_section(ui, "refit-body-following", &following_title, None, |ui| {
                    ui.push_id("refit-intensity", |ui| {
                        if ui.add(
                            crate::cdmw_ui::numeric::slider(&mut self.cdmw_refit_intensity, 0.0..=200.0)
                                .text(crate::localization::tr("Body-shape following %")),
                        ).on_hover_text(crate::localization::tr("How strongly the garment follows body changes. 100% follows fully; 0% stays still.")).changed() {
                            self.cdmw_refit_settings_dirty.mark("intensity_percent");
                        }
                        refit_mixed_numeric_choice(ui, "intensity_percent", mixed_fields.contains("intensity_percent"), true, &mut self.cdmw_refit_settings_dirty);
                    });
                });
                if self.cdmw_refit_settings_dirty.is_dirty() {
                    ui.colored_label(cdmw_readable(ui, REFIT_ARMOR_COLOUR), crate::localization::tr("Changes not applied"));
                }
                let values = json!({
                    "enabled": self.cdmw_refit_enabled,
                    "intensity_percent": self.cdmw_refit_intensity,
                    "mode": self.cdmw_refit_mode,
                    "clearance_percent": self.cdmw_refit_clearance,
                    "tightness_percent": self.cdmw_refit_tightness,
                    "skin_pull_percent": self.cdmw_refit_skin_pull,
                });
                if scope == 2 {
                    let can_apply = !islands.is_empty() && self.cdmw_refit_settings_dirty.is_dirty();
                    if ui.add_enabled(can_apply,
                        cdmw_primary_button(ui, crate::localization::tr("Apply to Selected Islands"), can_apply)).clicked() {
                        let mut arguments = self.cdmw_refit_settings_dirty.arguments(&[], &values);
                        arguments.as_object_mut().unwrap().remove("submesh_indices");
                        arguments["islands"] = json!(island_arguments);
                        actions.push(UiAction::CdmwCommand { command: "refit_island_configure", arguments,
                            label: "Apply island refit settings" });
                    }
                    if ui.add_enabled(!islands.is_empty() && !self.cdmw_refit_settings_dirty.is_dirty(),
                        Button::new(crate::localization::tr("Use Part settings")))
                        .on_hover_text(crate::localization::tr("Remove the selected islands' overrides. They will follow their Part's fitting settings again.")).clicked() {
                        actions.push(UiAction::CdmwCommand { command: "refit_island_configure",
                            arguments: json!({"islands": island_arguments, "inherit": true}), label: "Inherit Part fitting settings" });
                    }
                } else {
                    refit_apply_button(ui, actions, if scope == 0 { "Apply to All Bound Garments" } else { "Apply to Selected Garments" },
                        edit_targets, &values, &self.cdmw_refit_settings_dirty)
                        .on_hover_text(crate::localization::tr("Only changed fields are applied. Mixed numeric fields initially show the first Part's value."));
                }
            });
            ui.separator();
            if scope != 2 { self.draw_cdmw_refit_body_region(ui, actions, state, part_targets); }
            self.draw_cdmw_refit_follow_controls(ui, actions, state);
            cdmw_section(ui, "refit-current-diagnostics", "Check current fit", None, |ui| {
                self.draw_cdmw_refit_diagnostics(ui, actions, state, part_targets);
            });
            // Recovery for an earlier damaged fit, kept apart from the everyday controls.
            ui.separator();
            if ui.add_enabled(!state_bool(state, "unbaked") && !self.cdmw_refit_settings_dirty.is_dirty()
                && if scope == 2 { !islands.is_empty() } else { !selected_bound_garments.is_empty() },
                Button::new(crate::localization::tr("Restore fitting shape…")))
                .on_hover_text(crate::localization::tr("Preview positions from a matching unbaked PAC for the selected Parts or islands. Sculpted positions in that selection will be replaced.")).clicked()
            {
                actions.push(UiAction::ChooseCdmwRefitShape {
                    parts: if scope == 2 { Vec::new() } else { selected_bound_garments.clone() },
                    islands: if scope == 2 { islands.clone() } else { Vec::new() },
                });
            }
        });
        go_to_setup
    }

    fn draw_cdmw_right_panels(&mut self, root_ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let busy = self.cdmw_show_busy_controls();
        let panel_id = egui::Id::new("cdmw_parts_panel_open");
        let tab_id = egui::Id::new("cdmw_parts_panel_islands");
        let mut parts_open = !self.hair.active()
            && root_ui
                .ctx()
                .data_mut(|data| data.get_temp::<bool>(panel_id).unwrap_or(false));
        let columns = cdmw_list_columns(root_ui, "Physics");
        // Collapsed, the Inspector is as wide as its widest header; the Parts
        // list and open sections get its usual width.
        let compact = self.cdmw_inspector_compact_width(root_ui);
        let min_width =
            (columns[1..].iter().sum::<f32>() + root_ui.spacing().item_spacing.x * 3.0 + 140.0)
                .max(260.0)
                .min((root_ui.available_width() - 120.0).max(260.0))
                .max(compact);
        let hair_controls = self.cdmw_state["hair"]["available"]
            .as_bool()
            .unwrap_or(false)
            || self.hair.state.is_some();
        let panel = egui::Panel::right("cdmw_right_panels")
            .default_size(340.0_f32.max(min_width))
            .min_size(min_width)
            .max_size(640.0_f32.max(min_width))
            .resizable(true);
        cdmw_show_fitted_side_panel(
            root_ui,
            panel,
            egui::Id::new("cdmw_right_panels"),
            compact,
            parts_open || hair_controls || self.hair.active(),
            |ui, open| {
                ui.horizontal(|ui| {
                    if cdmw_sidebar_button(
                        ui,
                        "Collapse Inspector",
                        CdmwSidebarIcon::Chevron(true),
                        false,
                        24.0,
                    )
                    .clicked()
                    {
                        set_cdmw_sidebar_expanded(ui.ctx(), CDMW_INSPECTOR_SIDEBAR, false);
                    }
                    if parts_open {
                        if ui
                            .button(crate::localization::tr("Back to Inspector"))
                            .clicked()
                        {
                            parts_open = false;
                            ui.ctx().data_mut(|data| data.insert_temp(panel_id, false));
                        }
                    } else {
                        ui.label(RichText::new(crate::localization::tr("Inspector")).strong());
                    }
                });
                ui.separator();
                // Keep the scrollbar out of the inspector controls' hitboxes.
                ui.spacing_mut().scroll.floating = false;
                if parts_open {
                    let mut islands = ui
                        .ctx()
                        .data_mut(|data| data.get_temp::<bool>(tab_id).unwrap_or(false));
                    ui.horizontal_wrapped(|ui| {
                        ui.selectable_value(&mut islands, false, crate::localization::tr("Parts"));
                        ui.selectable_value(
                            &mut islands,
                            true,
                            crate::localization::tr("Mesh islands"),
                        )
                        .on_hover_text(format!(
                            "{}\n{}",
                            crate::localization::tr(
                                "Select a part, then an island to move, scale or edit it."
                            ),
                            crate::localization::tr(
                                "Coincident seam vertices are grouped without welding the model."
                            )
                        ));
                    });
                    ui.ctx().data_mut(|data| data.insert_temp(tab_id, islands));
                    ui.horizontal_wrapped(|ui| {
                        let mut part_colours = self.view_mode == ViewMode::PartId && !self.cdmw_island_colours;
                        if ui.checkbox(&mut part_colours, crate::localization::tr("Part colors"))
                            .on_hover_text(crate::localization::tr("Give each Part a different color to see overlaps. Display only; fitting and exports stay unchanged."))
                            .changed()
                        {
                            self.set_cdmw_display_mode(if part_colours { ViewMode::PartId }
                                else { self.cdmw_part_colours_previous_mode });
                        }
                        self.draw_cdmw_island_colour_option(ui);
                    });
                    let mut automatic = crate::cdmw_layout::auto_open_parts_on_hover(ui.ctx());
                    if ui.checkbox(&mut automatic, crate::localization::tr("Open Parts on hover"))
                        .on_hover_text(crate::localization::tr("Open the Parts list when hovering a visible surface. Turn off to keep closed panels closed."))
                        .changed()
                    {
                        crate::cdmw_layout::set_auto_open_parts_on_hover(ui.ctx(), automatic);
                    }
                    ui.separator();
                    ui.add_enabled_ui(!busy, |ui| {
                        if islands {
                            self.draw_cdmw_islands(ui, actions);
                        } else {
                            self.draw_cdmw_parts(ui, actions);
                        }
                    });
                    return;
                }
                ScrollArea::vertical()
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        self.draw_hair_controls(ui, actions);
                        *open |= ui
                            .add_enabled_ui(!busy, |ui| self.draw_item_set_references(ui, actions))
                            .inner;
                        if self.hair.active() {
                            crate::localization::collapsing("Parts")
                                .show(ui, |ui| self.draw_hair_parts(ui, actions));
                            crate::localization::collapsing("Action History")
                                .show(ui, |ui| self.draw_cdmw_history(ui, actions));
                            return;
                        }
                        ui.add_enabled_ui(!busy, |ui| {
                            egui::Frame::group(ui.style()).show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                if ui
                                    .add_sized(
                                        [ui.available_width(), ui.spacing().interact_size.y],
                                        Button::new((
                                            crate::localization::tr("Parts"),
                                            egui::Atom::grow(),
                                            "›",
                                        )),
                                    )
                                    .on_hover_text(crate::localization::tr("Parts / Mesh islands"))
                                    .clicked()
                                {
                                    ui.ctx().data_mut(|data| data.insert_temp(panel_id, true));
                                }
                            });
                            if [
                                "translucency",
                                "emission",
                                "shader_controls",
                                "material_colours",
                            ]
                            .iter()
                            .any(|key| self.cdmw_state.get(*key).is_some())
                            {
                                ui.add_space(6.0);
                                ui.push_id("cdmw-materials", |ui| {
                                    egui::Frame::group(ui.style()).show(ui, |ui| {
                                        ui.set_width(ui.available_width());
                                        *open |= self.draw_cdmw_translucency(ui, actions);
                                        *open |= self.draw_cdmw_material_colours(ui, actions);
                                        *open |= self.draw_cdmw_emission(ui, actions);
                                        *open |= self.draw_cdmw_shader_controls(ui, actions);
                                    });
                                });
                            }
                            ui.add_space(6.0);
                            egui::Frame::group(ui.style()).show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                let layers = cdmw_section(
                                    ui,
                                    "cdmw-layers",
                                    "Geometry Layers",
                                    None,
                                    |ui| {
                                        ui.add_enabled_ui(
                                            !self.cdmw_morph_comparison_active(),
                                            |ui| {
                                                self.draw_cdmw_layers(ui, actions);
                                            },
                                        );
                                    },
                                );
                                *open |= layers.openness > 0.0;
                            });
                            ui.add_space(6.0);
                            egui::Frame::group(ui.style()).show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                let pbr = cdmw_section(
                                    ui,
                                    "cdmw-pbr-paint",
                                    "3D PBR Paint (experimental)",
                                    None,
                                    |ui| {
                                        self.draw_cdmw_pbr_paint_section(ui);
                                    },
                                );
                                *open |= pbr.openness > 0.0;
                            });
                            if self.cdmw_tattoos_available() {
                                ui.add_space(6.0);
                                let show = std::mem::take(&mut self.cdmw_tattoo.show_panel);
                                egui::Frame::group(ui.style()).show(ui, |ui| {
                                    ui.set_width(ui.available_width());
                                    let tattoos = cdmw_section(
                                        ui,
                                        "cdmw-tattoos",
                                        "Tattoos (experimental)",
                                        show.then_some(true),
                                        |ui| {
                                            self.draw_cdmw_tattoos_section(ui);
                                        },
                                    );
                                    if show {
                                        tattoos
                                            .header_response
                                            .scroll_to_me(Some(egui::Align::TOP));
                                    }
                                    *open |= tattoos.openness > 0.0;
                                });
                            }
                            ui.add_space(6.0);
                            egui::Frame::group(ui.style()).show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                let history = cdmw_section(
                                    ui,
                                    "cdmw-history",
                                    "Action History",
                                    None,
                                    |ui| {
                                        self.draw_cdmw_history(ui, actions);
                                    },
                                );
                                *open |= history.openness > 0.0;
                            });
                        });
                    });
            },
        );
    }

    /// The Inspector's width with every section collapsed: its widest header,
    /// the Parts button and the reference piece controls, with their frames.
    fn cdmw_inspector_compact_width(&self, ui: &egui::Ui) -> f32 {
        let group = egui::Frame::group(ui.style()).total_margin().sum().x;
        let padding = ui.spacing().button_padding.x * 2.0;
        let parts = group
            + padding
            + cdmw_text_width(
                ui,
                crate::localization::tr("Parts"),
                egui::TextStyle::Button,
            )
            + ui.spacing().icon_spacing * 2.0
            + cdmw_text_width(ui, "\u{203a}".to_owned(), egui::TextStyle::Button);
        let mut rows = vec![cdmw_panel_title_width(ui, "Inspector"), parts];
        for (key, title) in [
            ("translucency", "Translucency (experimental)"),
            ("material_colours", "Material colours"),
            ("emission", "Glow (experimental)"),
            ("shader_controls", "Shader experiments"),
        ] {
            if self.cdmw_state.get(key).is_some() {
                rows.push(group + cdmw_collapsed_header_width(ui, title));
            }
        }
        for title in [
            "Geometry Layers",
            "3D PBR Paint (experimental)",
            "Action History",
        ] {
            rows.push(group + cdmw_collapsed_header_width(ui, title));
        }
        if !self.cdmw_reference_pieces.is_empty() {
            rows.push(cdmw_collapsed_header_width(ui, "Reference pieces"));
            if self
                .cdmw_bridge
                .as_ref()
                .is_some_and(|bridge| !bridge.manifest().item_set_files.is_empty())
            {
                rows.push(
                    padding
                        + cdmw_text_width(
                            ui,
                            crate::localization::tr("Switch editable piece"),
                            egui::TextStyle::Button,
                        ),
                );
            }
        }
        cdmw_side_panel_fit(ui, rows)
    }

    fn draw_cdmw_replacement(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let Some(replacement) = self.cdmw_state.get("replacement").cloned() else {
            return;
        };
        let available = replacement["available"].as_bool().unwrap_or(false);
        let comparison = replacement["comparison"].as_str().unwrap_or("edit");
        let busy = self.cdmw_busy();
        let rows = replacement["parts"].as_array().cloned().unwrap_or_default();
        let selected = self.selected_part_indices();
        let selected_ids: Vec<Value> = rows
            .iter()
            .filter(|row| {
                row["index"]
                    .as_u64()
                    .is_some_and(|index| selected.contains(&(index as u32)))
            })
            .map(|row| row["id"].clone())
            .collect();
        ui.add_enabled_ui(!busy, |ui| {
            if replacement["experimental"].as_bool().unwrap_or(false) {
                ui.colored_label(ui.visuals().warn_fg_color, crate::localization::tr("Experimental"))
                    .on_hover_text(crate::localization::tr("Experimental: positioning, scale or animation may be wrong in game. Compatible glTF/GLB weights are retained on the matching game rig; unskinned imports use weights from the original part. Export reverses the original part's neutral display transform."));
            }
            ui.horizontal_wrapped(|ui| {
                ui.add_enabled_ui(available && comparison == "edit", |ui| {
                    ui.menu_button(crate::localization::tr("Import Replacement…"), |ui| {
                        for (scope, title) in [("entire", "Entire Mesh"), ("selected", "Selected Parts")] {
                            if ui.add_enabled(scope == "entire" || !selected_ids.is_empty(), Button::new(crate::localization::tr(title))).clicked() {
                                actions.push(UiAction::CdmwCommand {
                                    command: "replacement_choose",
                                    arguments: json!({"scope": scope, "part_ids": if scope == "selected" { selected_ids.clone() } else { Vec::new() }}),
                                    label: "Import replacement",
                                });
                                ui.close();
                            }
                        }
                    });
                });
                let rig_export = &replacement["rig_export"];
                let rig_ready = rig_export["available"].as_bool().unwrap_or(false);
                let rig_button = ui.add_enabled(rig_ready, Button::new(crate::localization::tr("Export Rig GLB…")));
                if rig_button.clicked() {
                    actions.push(UiAction::ChooseCdmwRigExport);
                }
                if rig_ready {
                    rig_button.on_hover_text(crate::localization::tr("Save this model with its game skeleton as GLB. Weight your new model to that skeleton in Blender, keep the bones where they are, then choose Import Replacement… and Keep Imported Weights."));
                } else if let Some(reason) = rig_export["reason"].as_str().filter(|reason| !reason.is_empty()) {
                    rig_button.on_disabled_hover_text(crate::localization::tr(reason));
                }
                if replacement["has_import"].as_bool().unwrap_or(false) && comparison == "edit" {
                    for (command, title) in [("replacement_fit", "Fit to Original"), ("replacement_reset", "Reset Placement")] {
                        if ui.button(crate::localization::tr(title)).clicked() {
                            actions.push(UiAction::CdmwCommand {command, arguments: json!({}), label: title});
                        }
                    }
                }
            });
            if !available {
                ui.small(crate::localization::tr(replacement["reason"].as_str().unwrap_or("Replacement is unavailable")));
                if state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild")
                    && replacement["blocked_by"].as_str() != Some("morph_refit")
                {
                    ui.small(crate::localization::tr("For an original PAC, PAM or PAMLOD, choose Exact under Output. For an imported model, open its game target from Archive Browser in Mesh Editor, then import the replacement."));
                }
            }
            if replacement["active"].as_bool().unwrap_or(false) {
                ui.horizontal_wrapped(|ui| {
                    for (mode, title) in [("edit", "Edit"), ("original", "Original"), ("output", "Output Preview")] {
                        if ui.selectable_label(comparison == mode, crate::localization::tr(title)).clicked() && comparison != mode {
                            actions.push(UiAction::CdmwCommand {
                                command: "replacement_compare", arguments: json!({"mode": mode}), label: "Compare replacement output",
                            });
                        }
                    }
                });
            }
            let weight_notes = replacement["weight_notes"].as_array().cloned().unwrap_or_default();
            if !weight_notes.is_empty() && replacement.get("pending").is_none() {
                crate::localization::collapsing("Weights from the last import").id_salt("replacement_weight_notes").show(ui, |ui| {
                    for note in weight_notes.iter().filter_map(Value::as_str) {
                        ui.small(crate::localization::tr(note));
                    }
                    ui.small(crate::localization::tr("Check rigid pieces such as horns, armour plates and weapons in Rig & Weights."));
                });
            }
            if let Some(pending) = replacement.get("pending") {
                ui.group(|ui| {
                    ui.label(pending["source"].as_str().map(str::to_owned)
                        .unwrap_or_else(|| crate::localization::tr("Replacement")));
                    let token = pending["token"].as_str().unwrap_or("");
                    // A retry can reuse the controls, but commands always use the fresh token.
                    let mapping_id = pending["mapping_id"].as_str().unwrap_or(token);
                    let targets = pending["targets"].as_array().cloned().unwrap_or_default();
                    let sources = pending["sources"].as_array().cloned().unwrap_or_default();
                    let replaces_entire_mesh = !rows.is_empty()
                        && targets.len() == rows.len()
                        && targets.iter().all(|target| rows.iter().any(|row| row["id"] == target["id"]));
                    ui.strong(crate::localization::tr(if replaces_entire_mesh {
                        "Replacing entire mesh"
                    } else {
                        "Replacing selected parts"
                    }));
                    ui.small(crate::localization::tr(if replaces_entire_mesh {
                        "Map each imported part below. Original parts without a replacement will be excluded."
                    } else {
                        "Map each imported part below. Unmapped selected parts are excluded; other original parts stay unchanged."
                    }));
                    let (choices, transfer_cloth) = replacement_mapping::draw(
                        ui, mapping_id, &sources, &targets, pending["cloth_required"] == true,
                    );
                    let material_id = egui::Id::new(("replacement_materials", mapping_id));
                    let mode_id = egui::Id::new(("replacement_material_mode", mapping_id));
                    let default_mode = pending["materials"]["default_mode"]
                        .as_str()
                        .filter(|mode| matches!(*mode, "original" | "existing" | "imported"))
                        .unwrap_or("original");
                    let mut selected_mode = ui.ctx()
                        .data_mut(|data| data.get_temp::<String>(mode_id))
                        .unwrap_or_else(|| default_mode.to_owned());
                    let material_error = pending["materials"]["error"].as_str().unwrap_or("").trim().to_owned();
                    let imported_textures = pending["materials"]["textures"].as_u64().unwrap_or(0);
                    let can_apply_existing = pending["materials"]["can_apply_existing"].as_bool().unwrap_or(false);
                    if !material_error.is_empty() && selected_mode == "imported" {
                        selected_mode = if can_apply_existing && default_mode == "existing" {
                            "existing"
                        } else {
                            "original"
                        }.to_owned();
                    }
                    if !can_apply_existing && selected_mode == "existing" {
                        selected_mode = "original".to_owned();
                    }
                    ui.horizontal_wrapped(|ui| {
                        ui.radio_value(&mut selected_mode, "original".to_owned(), crate::localization::tr("Keep Original Materials"));
                        let existing_radio = ui.add_enabled(
                            can_apply_existing,
                            egui::RadioButton::new(selected_mode == "existing", crate::localization::tr("Existing Game Materials")),
                        );
                        if existing_radio.clicked() {
                            selected_mode = "existing".to_owned();
                        }
                        if !can_apply_existing {
                            existing_radio.on_disabled_hover_text(crate::localization::tr("Requires captured .pac_xml sidecar for Existing Game Materials."));
                        }
                        let imported_radio = ui.add_enabled(
                            material_error.is_empty(),
                            egui::RadioButton::new(selected_mode == "imported", crate::localization::tr("Imported Materials & Textures")),
                        );
                        if imported_radio.clicked() {
                            selected_mode = "imported".to_owned();
                        }
                        if !material_error.is_empty() {
                            imported_radio.on_disabled_hover_text(&material_error);
                        }
                        let select_existing_btn = ui.add_enabled(
                            can_apply_existing,
                            Button::new(crate::localization::tr("Select Existing Material...")),
                        );
                        if select_existing_btn.clicked() {
                            actions.push(UiAction::CdmwCommand {
                                command: "replacement_pick_existing_material",
                                arguments: json!({"token": token}),
                                label: "Select existing game material",
                            });
                        }
                    });
                    let imported = selected_mode == "imported";
                    let using_existing = selected_mode == "existing";
                    ui.ctx().data_mut(|data| {
                        data.insert_temp(mode_id, selected_mode.clone());
                        data.insert_temp(material_id, imported);
                    });
                    let existing_parts = pending["materials"]["existing_parts"].as_array().cloned().unwrap_or_default();
                    let mut missing_existing_binding = false;
                    let mut existing_slot_conflicts: Vec<String> = Vec::new();
                    if using_existing {
                        ui.small(crate::localization::tr("Existing Game Materials transplant native .pac_xml shaders and game texture references from CDMW-exported/pulled parts or a chosen game item."));
                        // Different part IDs can write the same game material slot.
                        let slots = &pending["materials"]["target_slots"];
                        let slot_for = |id: &str| slots.get(id).and_then(Value::as_str)
                            .filter(|s| !s.is_empty()).unwrap_or(id).to_owned();
                        let mut donors_by_slot: std::collections::HashMap<String, std::collections::HashSet<(String, String)>> = std::collections::HashMap::new();
                        for (idx, source) in sources.iter().enumerate() {
                            let part_name = source["name"].as_str().unwrap_or("Part");
                            let row = existing_parts.get(idx);
                            let wrapper_name = row.and_then(|r| r["wrapper_name"].as_str()).unwrap_or("");
                            let sidecar_path = row.and_then(|r| r["sidecar_path"].as_str()).unwrap_or("");
                            let donor_label = row.and_then(|r| r["label"].as_str()).filter(|s| !s.is_empty()).unwrap_or("None selected");
                            let dye_status = row.and_then(|r| r["dye_status"].as_str()).unwrap_or("none");
                            let dye_msg = row.and_then(|r| r["dye_message"].as_str()).unwrap_or("");
                            let custom_selected = row.and_then(|r| r["custom_selected"].as_bool()).unwrap_or(false);
                            if wrapper_name.is_empty() {
                                missing_existing_binding = true;
                            } else if let Some(choice) = choices.get(idx).filter(|c| !c.is_empty()) {
                                donors_by_slot
                                    .entry(slot_for(choice))
                                    .or_default()
                                    .insert((sidecar_path.to_lowercase(), wrapper_name.to_lowercase()));
                            }
                            ui.horizontal_wrapped(|ui| {
                                ui.label(format!("{part_name}: {donor_label}"));
                                let badge = match dye_status {
                                    "dyeable" => crate::localization::tr("Dyeable (Ver2)"),
                                    "dye_limited" => crate::localization::tr("Dye limited"),
                                    _ => crate::localization::tr("No donor"),
                                };
                                let badge_resp = ui.small(badge);
                                if !dye_msg.is_empty() {
                                    badge_resp.on_hover_text(dye_msg);
                                }
                                if ui.small_button(crate::localization::tr("Select Material...")).clicked() {
                                    actions.push(UiAction::CdmwCommand {
                                        command: "replacement_pick_existing_material",
                                        arguments: json!({"token": token, "source_index": idx}),
                                        label: "Select existing game material",
                                    });
                                }
                                if ui.add_enabled(custom_selected, Button::new(crate::localization::tr("Reset"))).clicked() {
                                    actions.push(UiAction::CdmwCommand {
                                        command: "replacement_clear_existing_material",
                                        arguments: json!({"token": token, "source_index": idx}),
                                        label: "Reset existing game material",
                                    });
                                }
                            });
                        }
                        for (slot, donors) in &donors_by_slot {
                            if donors.len() > 1 {
                                let t_name = targets.iter()
                                    .find(|row| row["id"].as_str().is_some_and(|id| slot_for(id) == *slot))
                                    .and_then(|row| row["name"].as_str())
                                    .unwrap_or(slot)
                                    .to_owned();
                                if !existing_slot_conflicts.contains(&t_name) {
                                    existing_slot_conflicts.push(t_name);
                                }
                            }
                        }
                        existing_slot_conflicts.sort();
                        if !existing_slot_conflicts.is_empty() {
                            let names = existing_slot_conflicts.join(", ");
                            ui.colored_label(
                                ui.visuals().warn_fg_color,
                                crate::localization::tr(format!(
                                    "{names} has multiple imported parts with different Existing Game Materials. Each game part holds one shader; map them to separate parts or select one shared material."
                                )),
                            );
                        }
                        if missing_existing_binding {
                            ui.colored_label(
                                ui.visuals().warn_fg_color,
                                crate::localization::tr("Choose a donor game material for each imported part before applying Existing Game Materials."),
                            );
                        }
                    }
                    // Imported materials drop the target's layers. Left alone, Apply
                    // gives the import its own roughness/metallic maps or values, or
                    // else the game part's mean surface; the sliders start there.
                    // Only a moved slider is sent, as one uniform surface, so an
                    // untouched import keeps its per-pixel maps.
                    let surface = &pending["materials"]["surface"];
                    let plain_pbr = if imported && choices.iter().enumerate().any(|(index, target)| {
                        surface["plain_pbr_sources"][index].as_bool() == Some(true)
                            && surface["plain_pbr_targets"].as_array().is_some_and(|ids| {
                                ids.iter().any(|id| id.as_str() == Some(target.as_str()))
                            })
                    }) {
                        let id = egui::Id::new(("replacement_plain_pbr", mapping_id));
                        let mut enabled = ui.ctx().data_mut(|data| data.get_temp::<bool>(id)).unwrap_or(true);
                        ui.checkbox(&mut enabled, crate::localization::tr("Plain PBR materials"))
                            .on_hover_text(crate::localization::tr("Plain PBR materials preserve roughness and metallic detail on compatible Standard and Ver2 parts. Uncheck this option to keep the original shaders."));
                        ui.ctx().data_mut(|data| data.insert_temp(id, enabled));
                        Some(enabled)
                    } else {
                        None
                    };
                    // Parts whose shader keeps its own surface (a creature's eye)
                    // only refuse the sliders when every mapped part is one.
                    let unsupported = surface["unsupported"].as_array().cloned().unwrap_or_default();
                    let mut skipped = Vec::new();
                    for choice in choices.iter().filter(|choice| !choice.is_empty()) {
                        if !unsupported.iter().any(|id| id.as_str() == Some(choice.as_str())) {
                            continue;
                        }
                        let name = targets.iter().find(|row| row["id"].as_str() == Some(choice.as_str()))
                            .and_then(|row| row["name"].as_str()).unwrap_or(choice.as_str()).to_owned();
                        if !skipped.contains(&name) {
                            skipped.push(name);
                        }
                    }
                    let all_skipped = choices.iter().any(|choice| !choice.is_empty())
                        && choices.iter().filter(|choice| !choice.is_empty())
                            .all(|choice| unsupported.iter().any(|id| id.as_str() == Some(choice.as_str())));
                    let mut surface_reason = surface["reason"].as_str().unwrap_or("").trim().to_owned();
                    if surface_reason.is_empty() && all_skipped {
                        surface_reason = "Roughness and Metallic are not available for this item's material shader.".to_owned();
                    }
                    let surface_id = egui::Id::new(("replacement_surface", mapping_id));
                    let surface_start = [
                        (surface["roughness"].as_f64().unwrap_or(0.0) * 100.0).round(),
                        (surface["metallic"].as_f64().unwrap_or(0.0) * 100.0).round(),
                    ];
                    let mut surface_values = ui.ctx().data_mut(|data| data.get_temp::<[f64; 2]>(surface_id))
                        .unwrap_or(surface_start);
                    let surface_moved = surface_values.iter().zip(surface_start).any(|(value, start)| (value - start).abs() >= 0.5);
                    let surface_ready = imported && surface.is_object() && surface_reason.is_empty() && surface_moved;
                    if imported && surface.is_object() {
                        let response = ui.add_enabled_ui(surface_reason.is_empty(), |ui| {
                            for (index, title) in [(0, "Roughness"), (1, "Metallic")] {
                                ui.add(
                                    crate::cdmw_ui::numeric::slider(&mut surface_values[index], 0.0..=100.0)
                                        .suffix("%")
                                        .fixed_decimals(0)
                                        .text(crate::localization::tr(title)),
                                );
                            }
                        }).response;
                        if surface_reason.is_empty() {
                            ui.small(crate::localization::tr("Roughness and Metallic start from the imported model's own maps or values, or from the game part's surface. Move one to set a single surface for the whole import."));
                            // An OBJ cannot name a channel, so an export can give one
                            // packed or mask texture as both map_Pr and map_Pm.
                            let shared: Vec<&str> = surface["shared_maps"].as_array()
                                .map(|names| names.iter().filter_map(|name| name.as_str()).collect())
                                .unwrap_or_default();
                            if !shared.is_empty() {
                                let materials = shared.join(", ");
                                ui.colored_label(
                                    ui.visuals().warn_fg_color,
                                    crate::localization::tr(format!("{materials} uses the same texture for roughness and metallic, so both start from its red channel. That is usually a packed or mask texture; set Roughness and Metallic yourself before applying.")),
                                );
                            }
                            if !skipped.is_empty() {
                                let parts = skipped.join(", ");
                                ui.small(crate::localization::tr(format!("Roughness and Metallic do not apply to {parts}, whose material shader keeps its own surface.")));
                            }
                        } else {
                            response.on_disabled_hover_text(crate::localization::tr(&surface_reason));
                        }
                        ui.ctx().data_mut(|data| data.insert_temp(surface_id, surface_values));
                    }
                    // Helper wrappers (a helmet's `_inside`) keep the game's
                    // material, so a part mapped only there has nowhere to go.
                    if imported {
                        let helpers = pending["materials"]["helper_targets"].as_array().cloned().unwrap_or_default();
                        let is_helper = |choice: &str| helpers.iter().any(|id| id.as_str() == Some(choice));
                        // Same rule as Apply: a part is only refused when its
                        // material is not also mapped to a main part.
                        let material_of = |source: &serde_json::Value| {
                            source["material"].as_str().filter(|text| !text.is_empty())
                                .or_else(|| source["name"].as_str()).unwrap_or("").to_lowercase()
                        };
                        let routed: std::collections::HashSet<String> = sources.iter().zip(&choices)
                            .filter(|(_, choice)| !is_helper(choice.as_str()))
                            .map(|(source, _)| material_of(source))
                            .collect();
                        for (source, choice) in sources.iter().zip(&choices) {
                            if !is_helper(choice.as_str()) || routed.contains(&material_of(source)) {
                                continue;
                            }
                            let target = targets.iter().find(|row| row["id"].as_str() == Some(choice.as_str()))
                                .and_then(|row| row["name"].as_str()).unwrap_or(choice.as_str());
                            let part = source["name"].as_str().unwrap_or("");
                            ui.colored_label(
                                ui.visuals().warn_fg_color,
                                crate::localization::tr(format!("{target} is a helper material for the inside of the model and cannot take imported textures. Map {part} to a main part, join it with one before exporting, or choose Keep Original Materials.")),
                            );
                        }
                        // A few parts are drawn by a material with no texture at
                        // all (a ghost accessory, a `mold`). Imported textures take
                        // their format from the textures they replace, so Apply
                        // refuses when no chosen part has one.
                        let untextured = pending["materials"]["untextured_targets"].as_array().cloned().unwrap_or_default();
                        let is_untextured = |choice: &str| untextured.iter().any(|id| id.as_str() == Some(choice));
                        if choices
                            .iter()
                            .all(|choice| is_untextured(choice.as_str()) || is_helper(choice.as_str()))
                            && let Some((source, choice)) = sources
                                .iter()
                                .zip(&choices)
                                .find(|(_, choice)| is_untextured(choice.as_str()))
                        {
                            let target = targets.iter().find(|row| row["id"].as_str() == Some(choice.as_str()))
                                .and_then(|row| row["name"].as_str()).unwrap_or(choice.as_str());
                            let part = source["name"].as_str().unwrap_or("");
                            ui.colored_label(
                                ui.visuals().warn_fg_color,
                                crate::localization::tr(format!("{target} has no textures in the game's material, so it cannot take imported textures. Map {part} to another part, join it with one before exporting, or choose Keep Original Materials.")),
                            );
                        }
                    }
                    let baked_preview_warning = pending["materials"]["baked_preview_warning"].as_str().unwrap_or("").trim().to_owned();
                    if imported && !baked_preview_warning.is_empty() {
                        ui.colored_label(
                            ui.visuals().warn_fg_color,
                            crate::localization::tr(&baked_preview_warning),
                        );
                    }
                    // Keep Original Materials draws the game's textures on the
                    // imported UVs; say so before the result looks mixed up.
                    if !material_error.is_empty() {
                        ui.colored_label(
                            ui.visuals().warn_fg_color,
                            crate::localization::tr("This model's own materials or textures are missing, so only Keep Original Materials is available. The game's textures will be drawn on this model's UVs and will look mixed up unless its UVs match the original layout. Put the model's MTL and textures next to it, then import again."),
                        ).on_hover_text(&material_error);
                    } else if !imported && !using_existing && imported_textures > 0 {
                        ui.small(crate::localization::tr("This model has its own textures. Keep Original Materials draws the game's textures on its UVs instead, which only lines up if its UVs match the original layout. Choose Imported Materials & Textures to use its own."));
                    } else if !imported && !using_existing && pending.get("materials").is_some() {
                        ui.small(crate::localization::tr("Keep Original Materials draws the game's textures on this model's UVs. They only line up if its UVs match the original layout."));
                    }
                    let weights = Self::draw_cdmw_replacement_weights(ui, mapping_id, &pending["weights"]);
                    ui.horizontal_wrapped(|ui| {
                        let ready = choices.iter().all(|value| !value.is_empty())
                            && (!using_existing || (!missing_existing_binding && existing_slot_conflicts.is_empty()))
                            && weights.as_ref().is_none_or(|policy| !policy.is_empty());
                        if ui.add_enabled(ready, Button::new(crate::localization::tr("Apply Replacement"))).clicked() {
                            let mut arguments = json!({"token": token, "targets": choices, "materials": selected_mode});
                            if transfer_cloth {
                                arguments["preserve_cloth"] = json!(true);
                            }
                            if let Some(enabled) = plain_pbr {
                                arguments["plain_pbr"] = json!(enabled);
                            }
                            if surface_ready {
                                arguments["roughness"] = json!(surface_values[0].clamp(0.0, 100.0) / 100.0);
                                arguments["metallic"] = json!(surface_values[1].clamp(0.0, 100.0) / 100.0);
                            }
                            if let Some(policy) = &weights {
                                arguments["weights"] = json!(policy);
                            }
                            actions.push(UiAction::CdmwCommand {
                                command: "replacement_apply", arguments, label: "Apply replacement",
                            });
                        }
                        if ui.button(crate::localization::tr("Cancel Import")).clicked() {
                            actions.push(UiAction::CdmwCommand {command: "replacement_cancel", arguments: json!({}), label: "Cancel replacement import"});
                        }
                    });
                });
            }
        });
        ui.small(crate::localization::tr("View: viewport only · Include: exported mesh"))
            .on_hover_text(crate::localization::tr("Untick Include to remove output. Edit keeps geometry for restoration; Output Preview shows the exported result."));
    }

    fn draw_cdmw_parts(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let selected = self.selected_part_indices();
        let parts = self
            .document
            .as_ref()
            .and_then(|document| document.lods.get(self.active_lod_index))
            .map(|lod| {
                lod.submeshes
                    .iter()
                    .enumerate()
                    .map(|(index, part)| (index as u32, part.name.clone(), part.material.clone()))
                    .collect::<Vec<_>>()
            })
            .unwrap_or_default();
        let visible = self.cdmw_visible_submeshes();
        let available = parts
            .iter()
            .map(|(index, _, _)| *index)
            .filter(|index| {
                visible
                    .as_ref()
                    .is_none_or(|visible| visible.contains(index))
            })
            .collect::<Vec<_>>();
        let busy = self.cdmw_busy();
        ui.horizontal(|ui| {
            ui.weak(crate::localization::tr(format!(
                "{} / {} selected",
                selected.len(),
                parts.len()
            )));
        });
        let editing = self.cdmw_state["replacement"]["comparison"]
            .as_str()
            .is_none_or(|mode| mode == "edit");
        ui.add_enabled_ui(!busy && editing, |ui| {
            ui.horizontal_wrapped(|ui| {
                if ui
                    .add_enabled(
                        !available.is_empty(),
                        Button::new(crate::localization::tr("All")),
                    )
                    .clicked()
                {
                    actions.push(UiAction::SetPartSelection(available.clone()));
                }
                if ui.button(crate::localization::tr("None")).clicked() {
                    actions.push(UiAction::SetPartSelection(Vec::new()));
                }
                if ui
                    .add_enabled(
                        !available.is_empty(),
                        Button::new(crate::localization::tr("Invert")),
                    )
                    .clicked()
                {
                    actions.push(UiAction::SetPartSelection(
                        available
                            .iter()
                            .copied()
                            .filter(|index| !selected.contains(index))
                            .collect(),
                    ));
                }
                ui.menu_button(crate::localization::tr("Visibility"), |ui| {
                    if ui
                        .add_enabled(
                            !selected.is_empty(),
                            Button::new(crate::localization::tr("Hide Selected")),
                        )
                        .clicked()
                    {
                        actions.push(UiAction::SetPartVisibility {
                            indices: selected.clone(),
                            visible: false,
                        });
                        ui.close();
                    }
                    if ui
                        .add_enabled(
                            !self.cdmw_hidden_parts.is_empty(),
                            Button::new(crate::localization::tr("Show All")),
                        )
                        .clicked()
                    {
                        actions.push(UiAction::SetPartVisibility {
                            indices: self.cdmw_hidden_parts.iter().copied().collect(),
                            visible: true,
                        });
                        ui.close();
                    }
                })
                .response
                .on_hover_text(crate::localization::tr(
                    "Viewport visibility only; hidden parts remain in the output",
                ));
            });
        });
        ui.horizontal_wrapped(|ui| {
            ui.add_enabled_ui(!busy && editing, |ui| {
                for (action, title, label) in [("duplicate", "Duplicate", "Duplicate part"), ("delete", "Delete", "Delete part")] {
                    let reason = self.cdmw_part_action_reason(action);
                    let explain_delete = action == "delete" && !selected.is_empty();
                    let button = if action == "delete" { cdmw_danger_button(ui, crate::localization::tr(title)) }
                        else { Button::new(crate::localization::tr(title)) };
                    if ui.add_enabled(reason.is_none() || explain_delete, button)
                        .on_disabled_hover_text(crate::localization::tr(reason.unwrap_or_default())).clicked() {
                        if action == "delete" {
                            if let Some(action) = self.cdmw_part_delete_action() {
                                actions.push(action);
                            }
                            continue;
                        }
                        actions.push(UiAction::CdmwCommand {
                            command: "topology",
                            arguments: json!({
                                "action": action,
                                "selection": {"source_indices": selected,
                                    "vertices_by_submesh": {}, "edges_by_submesh": {}, "faces_by_submesh": {}},
                                "params": if action == "delete" { json!({"delete_parts": true}) } else { json!({}) },
                                "label": label,
                            }),
                            label,
                        });
                    }
                }
            });
            if busy && !self.cdmw_pending_request.as_ref().is_some_and(|request| request.origin == Some(CdmwRequestOrigin::WeaponPlacement)) {
                ui.small(crate::localization::tr("Updating parts…"));
            } else if state_str(&self.cdmw_state, "output_policy") != Some("free_edit_rebuild") && !self.cdmw_has_item_set() {
                ui.add_enabled_ui(!busy, |ui| ui.menu_button(crate::localization::tr("Enable part edits…"), |ui| {
                    self.draw_cdmw_output_policy(ui, actions, true)
                })).inner
                .response
                .on_hover_text(crate::localization::tr("Duplicate and Delete require Free Edit output"));
            } else if !selected.is_empty() && selected.len() >= parts.len() {
                ui.small(crate::localization::tr("Keep at least one part when deleting."));
            }
        });
        ui.separator();
        ScrollArea::vertical().id_salt("cdmw_parts_list")
            .auto_shrink([false, false]).show(ui, |ui| {
                self.draw_cdmw_replacement(ui, actions);
                // The Physics column fits its header or its widest badge (Fredric's report:
                // every badge read "Unknown p..." while Part had room to spare).
                let badges: Vec<String> = parts.iter()
                    .filter_map(|(index, _, _)| self.cdmw_state["physics"]["parts"].as_array()
                        .and_then(|rows| rows.iter().find(|part| part["index"].as_u64() == Some(u64::from(*index))))
                        .filter(|part| crate::cdmw_cloth::physics_badge_shown(part))
                        .map(crate::cdmw_cloth::physics_badge))
                    .collect();
                let widths = cdmw_list_columns_fitting(ui, "Physics", &badges);
                let headers = cdmw_list_header(ui, widths, "Part", "Physics");
                let layer_visible = self.cdmw_layer_visible_submeshes();
                let replacement = self.cdmw_state["replacement"].clone();
                let set_parts = replacement["parts"].as_array().cloned().unwrap_or_default();
                let groups = replacement["groups"].as_array().cloned().unwrap_or_default();
                if let Some(files) = replacement["reference_only"].as_array().filter(|files| !files.is_empty()) {
                    let names = files.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(", ");
                    ui.label(crate::localization::tr(format!("Session limit: these files are references with reduced detail: {names}")));
                }
                let mut parts = parts;
                let group_for = |index: u32| set_parts.iter()
                    .find(|part| part["index"].as_u64() == Some(u64::from(index)))
                    .and_then(|part| groups.iter().position(|group| group["id"] == part["asset_id"]));
                if replacement["item_set"] == true {
                    parts.sort_by_key(|(index, _, _)| (group_for(*index), *index));
                }
                ui.add_enabled_ui(!busy && editing, |ui| {
                    ui.spacing_mut().item_spacing.y = 2.0;
                    let mut previous_group = None;
                    for (index, name, material) in &parts {
                        let group_index = group_for(*index);
                        if group_index != previous_group {
                            previous_group = group_index;
                            if let Some(group) = group_index.and_then(|index| groups.get(index)) {
                                let rows: Vec<_> = set_parts.iter().filter(|row| row["asset_id"] == group["id"]).collect();
                                let indices: Vec<_> = rows.iter().filter_map(|row| row["index"].as_u64().map(|i| i as u32)).collect();
                                let mut shown = indices.iter().all(|index| !self.cdmw_hidden_parts.contains(index));
                                let mut included = rows.iter().all(|row| row["included"] != false);
                                ui.horizontal(|ui| {
                                    let all: Vec<u32> = parts.iter().map(|(part, _, _)| *part).collect();
                                    let any_hidden = !self.cdmw_hidden_parts.is_empty();
                                    cdmw_list_cell(ui, widths[0] + widths[1] + ui.spacing().item_spacing.x, |ui| {
                                        ui.strong(group["name"].as_str().unwrap_or_default())
                                            .interact(egui::Sense::click())
                                            .context_menu(|ui| cdmw_part_visibility_menu(ui, actions, &indices, &all, any_hidden));
                                    });
                                    // Centred in their cells exactly as the part rows' boxes are,
                                    // so every row's checkboxes line up under the headers.
                                    cdmw_list_cell(ui, widths[2], |ui| {
                                        ui.with_layout(egui::Layout::centered_and_justified(egui::Direction::LeftToRight), |ui| {
                                            if ui.add(egui::Checkbox::without_text(&mut shown)).labelled_by(headers[0]).changed() {
                                                actions.push(UiAction::SetPartVisibility { indices: indices.clone(), visible: shown });
                                            }
                                        });
                                    });
                                    cdmw_list_cell(ui, widths[3], |ui| {
                                        ui.with_layout(egui::Layout::centered_and_justified(egui::Direction::LeftToRight), |ui| {
                                        if ui.add(egui::Checkbox::without_text(&mut included)).labelled_by(headers[1]).changed() {
                                            actions.push(UiAction::CdmwCommand { command: "replacement_include",
                                                arguments: json!({"part_ids": rows.iter().map(|row| &row["id"]).collect::<Vec<_>>(), "included": included}),
                                                label: "Change output inclusion" });
                                        }
                                        });
                                    });
                                });
                            }
                        }
                        ui.push_id(index, |ui| ui.horizontal(|ui| {
                            let in_visible_layer = layer_visible.as_ref().is_none_or(|visible| visible.contains(index));
                            let mut shown = !self.cdmw_hidden_parts.contains(index);
                            let active = selected.contains(index);
                            let physics = self.cdmw_state["physics"]["parts"].as_array()
                                .and_then(|rows| rows.iter().find(|part| part["index"].as_u64() == Some(u64::from(*index))));
                            let evidence = physics.map(crate::cdmw_cloth::physics_lines)
                                .unwrap_or_default().join("\n");
                            let badge = physics.filter(|part| crate::cdmw_cloth::physics_badge_shown(part))
                                .map(crate::cdmw_cloth::physics_badge);
                            let mut help = crate::localization::tr(format!("{index}: {name}\nMaterial: {material}"));
                            if !evidence.is_empty() {
                                help.push('\n');
                                help.push_str(&evidence);
                            }
                            cdmw_list_cell(ui, widths[0], |ui| {
                                let row = ui.add_enabled_ui(shown && in_visible_layer, |ui| {
                                    ui.add_sized([ui.available_width(), ui.spacing().interact_size.y],
                                        Button::selectable(active, self.cdmw_part_name_atoms(*index,
                                            (crate::localization::tr(format!("{index}: {name}")), egui::Atom::grow()))).truncate())
                                }).inner;
                                self.track_cdmw_part_hover(ui, *index, &row);
                                let row = row.on_hover_text(&help)
                                    .on_disabled_hover_text(format!("{}\n{}", help, crate::localization::tr("Show this part to select it")));
                                if row.clicked() {
                                    let mut updated = selected.clone();
                                    if active { updated.retain(|value| value != index); }
                                    else { updated.push(*index); }
                                    updated.sort_unstable();
                                    actions.push(UiAction::SetPartSelection(updated));
                                }
                                // P5: the Scene panel's visibility actions, on the editor's own list.
                                // A hidden part's row is disabled and takes no click, so its menu
                                // (where Show All is) gets a click area of its own; a shown row
                                // keeps its own response, so its clicks still select.
                                let all: Vec<u32> = parts.iter().map(|(part, _, _)| *part).collect();
                                let menu_target = if shown && in_visible_layer {
                                    row
                                } else {
                                    ui.interact(row.rect, row.id.with("hidden-part-menu"), egui::Sense::click())
                                };
                                menu_target.context_menu(|ui| {
                                    cdmw_part_visibility_menu(ui, actions, &[*index], &all, !self.cdmw_hidden_parts.is_empty());
                                });
                            });
                            cdmw_list_cell(ui, widths[1], |ui| {
                                if let Some(badge) = &badge {
                                    ui.add(egui::Label::new(RichText::new(badge).small().weak()).truncate())
                                        .on_hover_text(&evidence);
                                }
                            });
                            cdmw_list_cell(ui, widths[2], |ui| {
                                ui.with_layout(egui::Layout::centered_and_justified(egui::Direction::LeftToRight), |ui| {
                                    if ui.add_enabled(in_visible_layer, egui::Checkbox::without_text(&mut shown)).labelled_by(headers[0])
                                        .on_hover_text(crate::localization::tr("Show part in viewport"))
                                        .on_disabled_hover_text(crate::localization::tr("Show this part's Geometry Layer first")).changed() {
                                        actions.push(UiAction::SetPartVisibility { indices: vec![*index], visible: shown });
                                    }
                                });
                            });
                            cdmw_list_cell(ui, widths[3], |ui| {
                                if let Some(replacement) = self.cdmw_state.get("replacement")
                                    && let Some(binding) = replacement.get("parts").and_then(Value::as_array)
                                        .and_then(|rows| rows.iter().find(|row| row["index"].as_u64() == Some(u64::from(*index)))) {
                                    let mut included = binding["included"].as_bool().unwrap_or(true);
                                    let enabled = (replacement["available"].as_bool().unwrap_or(false) || replacement["item_set"] == true)
                                        && replacement["comparison"].as_str().unwrap_or("edit") == "edit";
                                    ui.with_layout(egui::Layout::centered_and_justified(egui::Direction::LeftToRight), |ui| {
                                        if ui.add_enabled(enabled, egui::Checkbox::without_text(&mut included)).labelled_by(headers[1])
                                            .on_disabled_hover_text(crate::localization::tr(replacement["reason"].as_str().unwrap_or_default()))
                                            .on_hover_text(crate::localization::tr("Include in mod · independent of viewport visibility")).changed() {
                                            actions.push(UiAction::CdmwCommand {
                                                command: "replacement_include",
                                                arguments: json!({"part_ids": [binding["id"]], "included": included}),
                                                label: "Change output inclusion",
                                            });
                                        }
                                    });
                                }
                            });
                        }));
                    }
                });
                self.draw_cdmw_physics_detection(ui, &selected, false);
            });
    }

    fn cdmw_part_action_reason(&self, action: &str) -> Option<&'static str> {
        if self.cdmw_busy() {
            return Some("Wait for the selected parts to finish updating");
        }
        if self.cdmw_morph_comparison_active() {
            return Some("Turn outfit corrections back on to continue editing.");
        }
        if !state_bool(&self.cdmw_state, "authoring_enabled") {
            return Some("This session is read-only");
        }
        if state_str(&self.cdmw_state, "output_policy") != Some("free_edit_rebuild")
            && self.cdmw_state["replacement"]["item_set"] != true
        {
            if action == "delete" {
                if self.cdmw_has_archive_refit()
                    || state_str(&self.cdmw_state, "output_policy")
                        == Some("replacement_game_asset")
                {
                    return Some(
                        "Finish Mesh, then choose Continue editing modified mesh before deleting whole parts. Use Include in the new session to remove parts from game output.",
                    );
                }
                return Some(
                    "Deleting whole parts requires Free Edit. To remove a part from the exported PAC, untick Include instead.",
                );
            }
            return Some("Choose Free Edit under Output to change the part structure");
        }
        let selected = self.selected_part_indices();
        if selected.is_empty() {
            return Some("Select one or more parts first");
        }
        let count = self
            .document
            .as_ref()
            .and_then(|document| document.lods.get(self.active_lod_index))
            .map_or(0, |lod| lod.submeshes.len());
        if action == "delete" && selected.len() >= count {
            return Some("Keep at least one part when deleting");
        }
        None
    }

    /// A `set_view_state` from CDMW: the same fields the user changes in the Selection,
    /// brush and Overlay appearance panels and the Parts list's eye buttons.
    pub(super) fn apply_host_view_state(&mut self, change: crate::cdmw_session::ViewStateChange) {
        use crate::viewport::{BrushFalloff, SelectionTool};
        use cdmw_interaction::SelectionOperation;
        match change.reset {
            Some("overlay") => {
                self.overlay_wire_colour = Color32::from_rgb(105, 125, 155);
                self.overlay_vertex_colour = Color32::from_gray(205);
                self.overlay_selection_colour = Color32::from_rgb(255, 145, 35);
                self.overlay_live_selection_colour = Color32::from_rgb(80, 190, 255);
            }
            Some("colours") => {
                self.viewport_background_colour = Color32::from_rgb(6, 8, 10);
                self.viewport_grid_colour = Color32::from_rgb(42, 48, 58);
            }
            Some("look") => self.studio_look = cdmw_render_wgpu::StudioLookSettings::default(),
            _ => {}
        }
        // The View panel's Lighting menu and, under Studio (fixed lights), its Environment,
        // Wetness, Exposure, Light rotation, World Opacity, Blur and Custom HDRI controls.
        if let Some(preset) = change
            .lighting_preset
            .and_then(cdmw_render_wgpu::LightingPreset::from_id)
        {
            self.lighting_preset = preset;
        }
        if let Some(env) = change
            .environment
            .and_then(cdmw_render_wgpu::EnvironmentPreset::from_id)
        {
            self.studio_look.environment = env;
        }
        if let Some(wetness) = change.wetness {
            self.studio_look.wetness = wetness;
        }
        if let Some(exposure) = change.exposure {
            self.studio_look.exposure = exposure;
        }
        if let Some(rotation) = change.light_rotation {
            self.studio_look.env_rotation_degrees = rotation;
        }
        if let Some(opacity) = change.world_opacity {
            self.studio_look.world_opacity = opacity;
        }
        if let Some(blur) = change.world_blur {
            self.studio_look.world_blur = blur;
        }
        if let Some(path) = change.custom_hdri_path {
            if path.is_empty() {
                self.clear_custom_hdri();
            } else {
                self.load_custom_hdri_path(std::path::Path::new(&path));
            }
        }
        if let Some(shape) = change.selection_shape {
            self.selection_tool = match shape {
                "brush" => SelectionTool::Brush,
                "rectangle" => SelectionTool::Rectangle,
                "lasso" => SelectionTool::Lasso,
                _ => SelectionTool::Click,
            };
        }
        if let Some(operation) = change.selection_operation {
            self.selection_operation = match operation {
                "add" => SelectionOperation::Add,
                "subtract" => SelectionOperation::Subtract,
                "toggle" => SelectionOperation::Toggle,
                _ => SelectionOperation::Replace,
            };
        }
        if let Some(xray) = change.selection_xray {
            self.selection_visible_only = !xray;
        }
        if let Some(radius) = change.brush_radius {
            self.brush_radius = radius;
        }
        if let Some(strength) = change.brush_strength {
            self.brush_strength = strength;
        }
        if let Some(falloff) = change.brush_falloff {
            self.brush_falloff = match falloff {
                "linear" => BrushFalloff::Linear,
                "constant" => BrushFalloff::Constant,
                _ => BrushFalloff::Smooth,
            };
        }
        for (name, [r, g, b]) in change.colours {
            let colour = Color32::from_rgb(r, g, b);
            match name {
                "wire" => self.overlay_wire_colour = colour,
                "vertex" => self.overlay_vertex_colour = colour,
                "selection" => self.overlay_selection_colour = colour,
                "live_selection" => self.overlay_live_selection_colour = colour,
                _ => self.viewport_grid_colour = colour,
            }
        }
        if let Some(width) = change.wire_width {
            self.overlay_wire_width = width;
        }
        if let Some(size) = change.vertex_size {
            self.overlay_vertex_size = size;
        }
        // The selection overlay is drawn with these colours and this depth rule.
        self.face_selection_overlay = None;
        let count = self
            .document
            .as_ref()
            .and_then(|document| document.lods.get(self.active_lod_index))
            .map_or(0, |lod| lod.submeshes.len());
        // A number past the parts changes nothing, as for highlight_part.
        let known = |parts: Vec<u32>| -> Vec<u32> {
            parts
                .into_iter()
                .filter(|part| (*part as usize) < count)
                .collect()
        };
        let show = known(change.show_parts);
        if !show.is_empty() {
            self.set_cdmw_part_visibility(show, true);
        }
        let hide = known(change.hide_parts);
        if !hide.is_empty() {
            self.set_cdmw_part_visibility(hide, false);
        }
    }

    /// What `apply_host_view_state` can change, reported in the `view_state` event.
    pub(super) fn view_state_report(&self) -> serde_json::Value {
        use crate::viewport::{BrushFalloff, SelectionTool};
        use cdmw_interaction::SelectionOperation;
        let hex =
            |colour: Color32| crate::view_modes::hex_colour([colour.r(), colour.g(), colour.b()]);
        let mut hidden: Vec<u32> = self.cdmw_hidden_parts.iter().copied().collect();
        hidden.sort_unstable();
        serde_json::json!({
            "selection_shape": match self.selection_tool {
                SelectionTool::Click => "click",
                SelectionTool::Brush => "brush",
                SelectionTool::Rectangle => "rectangle",
                SelectionTool::Lasso => "lasso",
            },
            "selection_operation": match self.selection_operation {
                SelectionOperation::Replace => "replace",
                SelectionOperation::Add => "add",
                SelectionOperation::Subtract => "subtract",
                SelectionOperation::Toggle => "toggle",
            },
            "selection_xray": !self.selection_visible_only,
            "brush_radius": self.brush_radius,
            "brush_strength": self.brush_strength,
            "brush_falloff": match self.brush_falloff {
                BrushFalloff::Smooth => "smooth",
                BrushFalloff::Linear => "linear",
                BrushFalloff::Constant => "constant",
            },
            "colours": {
                "wire": hex(self.overlay_wire_colour),
                "vertex": hex(self.overlay_vertex_colour),
                "selection": hex(self.overlay_selection_colour),
                "live_selection": hex(self.overlay_live_selection_colour),
                "grid": hex(self.viewport_grid_colour),
                "background": hex(self.viewport_background_colour),
            },
            "wire_width": self.overlay_wire_width,
            "vertex_size": self.overlay_vertex_size,
            "hidden_parts": hidden,
            "lighting_preset": self.lighting_preset.id(),
            "environment": self.studio_look.environment.id(),
            "wetness": self.studio_look.wetness,
            "exposure": self.studio_look.exposure,
            "light_rotation": self.studio_look.env_rotation_degrees,
            "world_opacity": self.studio_look.world_opacity,
            "world_blur": self.studio_look.world_blur,
            "custom_hdri_path": self.custom_hdri_path.as_ref().map(|path| path.display().to_string()),
            // The look sliders show, and the view uses them, only under this preset.
            "look_applies": self.lighting_preset == cdmw_render_wgpu::LightingPreset::StudioFixed,
        })
    }

    pub(super) fn set_cdmw_part_visibility(&mut self, indices: Vec<u32>, visible: bool) {
        for index in indices {
            if visible {
                self.cdmw_hidden_parts.remove(&index);
            } else {
                self.cdmw_hidden_parts.insert(index);
            }
        }
        let visible = self.cdmw_visible_submeshes();
        if let (Some(mesh), Some(visible)) = (&mut self.mesh, visible) {
            let handles = mesh.element_handles_for_submeshes(&visible);
            let mut selection = mesh.selection.clone();
            selection
                .vertices
                .retain(|handle| handles.vertices.contains(handle));
            selection
                .edges
                .retain(|handle| handles.edges.contains(handle));
            selection
                .faces
                .retain(|handle| handles.faces.contains(handle));
            selection.submeshes.retain(|index| visible.contains(index));
            if selection != mesh.selection && mesh.set_selection(selection).is_ok() {
                self.submit_cdmw_local_edit(CdmwLocalEdit::Selection(
                    "Hide selected parts".to_owned(),
                ));
            }
        }
        self.publish_mesh_snapshot();
    }

    pub(super) fn cdmw_visible_submeshes(&self) -> Option<HashSet<u32>> {
        if self
            .cdmw_state
            .get("replacement")
            .and_then(|value| value.get("comparison"))
            .and_then(Value::as_str)
            .is_some_and(|mode| mode != "edit")
        {
            return None;
        }
        let layers = self.cdmw_layer_visible_submeshes();
        if self.cdmw_hidden_parts.is_empty() && self.cdmw_hidden_islands.is_empty() {
            return layers;
        }
        let mut visible = layers.unwrap_or_else(|| {
            self.mesh
                .as_ref()
                .map_or_else(HashSet::new, WorkingMesh::submesh_indices)
        });
        visible.retain(|index| !self.cdmw_hidden_parts.contains(index));
        Some(visible)
    }

    pub(super) fn remap_cdmw_hidden_parts(&self, next: &MeshDocument) -> HashSet<u32> {
        let Some(previous) = self
            .document
            .as_ref()
            .and_then(|document| document.lods.get(self.active_lod_index))
        else {
            return HashSet::new();
        };
        let Some(next) = next.lods.get(self.active_lod_index) else {
            return HashSet::new();
        };
        self.cdmw_hidden_parts
            .iter()
            .filter_map(|index| {
                let part = previous.submeshes.get(*index as usize)?;
                let mut matches = next
                    .submeshes
                    .iter()
                    .enumerate()
                    .filter(|(_, next)| same_source_part(part, next));
                let (index, _) = matches.next()?;
                matches.next().is_none().then_some(index as u32)
            })
            .collect()
    }

    fn draw_cdmw_layers(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let layer_state = self
            .cdmw_state
            .get("geometry_layers")
            .cloned()
            .unwrap_or(Value::Null);
        let active_id = state_str(&layer_state, "active_layer_id")
            .unwrap_or("")
            .to_owned();
        let layers = layer_state
            .get("layers")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let authoring = state_bool(&self.cdmw_state, "authoring_enabled");
        let archive_refit = self.cdmw_has_archive_refit();
        let free_edit = state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild");
        // The host decides whether Copy, Paste and Delete have a writer: Free Edit
        // with a folder, or Exact PAC output, which folds copies into their Parts.
        let paste_available = state_bool(&layer_state, "paste_available");
        // Rename starts from the newly active layer's name rather than a stale entry.
        if self.cdmw_layer_name_for != active_id {
            self.cdmw_layer_name_for.clone_from(&active_id);
            if let Some(name) = layers
                .iter()
                .find(|layer| {
                    state_str(layer, "layer_id") == Some(active_id.as_str())
                        && !state_bool(layer, "base")
                })
                .and_then(|layer| state_str(layer, "name"))
            {
                self.cdmw_layer_name = name.to_owned();
            }
        }
        for layer in &layers {
            let id = state_str(layer, "layer_id").unwrap_or("");
            let name = state_str(layer, "name")
                .map(str::to_owned)
                .unwrap_or_else(|| crate::localization::tr("Layer"));
            let visible = state_bool(layer, "visible");
            let base = state_bool(layer, "base");
            ui.horizontal(|ui| {
                let visibility_label = if visible { "Visible" } else { "Hidden" };
                let visibility_width = ui
                    .painter()
                    .layout_no_wrap(
                        crate::localization::tr(visibility_label),
                        egui::TextStyle::Button.resolve(ui.style()),
                        ui.visuals().text_color(),
                    )
                    .size()
                    .x
                    + 2.0 * ui.spacing().button_padding.x;
                let name_width =
                    (ui.available_width() - visibility_width - ui.spacing().item_spacing.x).max(0.0);
                if ui
                    .add_enabled_ui(authoring, |ui| {
                        ui.add_sized(
                            [name_width, ui.spacing().interact_size.y],
                            Button::new(&name).selected(id == active_id).truncate(),
                        )
                    })
                    .inner
                    .on_hover_text(&name)
                    .on_disabled_hover_text(
                        crate::localization::tr("Geometry layers cannot be activated in a read-only session"),
                    )
                    .clicked()
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "layer_activate",
                        arguments: json!({"layer_id": id}),
                        label: "Activate geometry layer",
                    });
                }
                let mut visibility = ui
                    .add_enabled(
                        authoring && !base,
                        Button::new(crate::localization::tr(visibility_label)),
                    )
                    .on_disabled_hover_text(crate::localization::tr(if base {
                        "Base mesh is always visible"
                    } else {
                        "Geometry layer visibility cannot change in a read-only session"
                    }));
                // Free Edit omits hidden layers; Exact output, like Archive Refit, writes them.
                if free_edit {
                    visibility = visibility.on_hover_text(crate::localization::tr(
                        "Hidden layers stay in the draft but are left out of the Free Edit package.",
                    ));
                } else if !archive_refit {
                    visibility = visibility.on_hover_text(crate::localization::tr(
                        "Hiding changes the view only; Exact output still writes this layer. Delete the layer to leave it out.",
                    ));
                }
                if visibility.clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "layer_visibility",
                        arguments: json!({"layer_id": id, "visible": !visible}),
                        label: if visible {
                            "Hide geometry layer"
                        } else {
                            "Show geometry layer"
                        },
                    });
                }
            });
        }
        let active = layers
            .iter()
            .find(|layer| state_str(layer, "layer_id") == Some(active_id.as_str()));
        let active_base = active.is_some_and(|layer| state_bool(layer, "base"));
        let layer_geometry = authoring && !archive_refit && paste_available;
        // Why Copy, Paste and Delete are unavailable when the host has no writer.
        let no_writer = |exact: &'static str| {
            if free_edit {
                "Choose an output folder under Output before adding or removing geometry."
            } else {
                exact
            }
        };
        let selected_elements = self.mesh.as_ref().map_or(0, |mesh| {
            mesh.selection.vertices.len() + mesh.selection.edges.len() + mesh.selection.faces.len()
        });
        let selected_parts = self.selected_part_indices().len();
        let has_selection = selected_elements > 0 || selected_parts > 0;
        if !authoring {
            ui.small(crate::localization::tr(
                "Geometry Layers are read-only in this session.",
            ));
        } else if archive_refit {
            ui.colored_label(cdmw_readable(ui, REFIT_ARMOR_COLOUR), crate::localization::tr("Archive Refit · fixed geometry"))
                .on_hover_text(crate::localization::tr("Layers organise loaded assets. Adding or removing geometry would prevent saving the original game files."));
        } else if !paste_available {
            ui.colored_label(
                cdmw_readable(ui, Color32::from_rgb(245, 190, 75)),
                crate::localization::tr(no_writer(
                    "Adding geometry needs Free Edit: export a new OBJ package to a folder.",
                )),
            );
        } else if has_selection {
            ui.small(crate::localization::tr(format!(
                "Ready to copy · {selected_elements} selected element(s) · {selected_parts} selected Part(s)"
            )));
        } else {
            ui.small(crate::localization::tr(
                "Select mesh elements in the viewport or click one or more Parts above.",
            ));
        }
        if layer_geometry && !free_edit {
            ui.small(crate::localization::tr(
                "Pasted copies are written into the game Part they came from, at full detail only.",
            ));
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    layer_geometry && has_selection,
                    Button::new(crate::localization::tr("Copy Selection")),
                )
                .on_disabled_hover_text(crate::localization::tr(if !authoring {
                    "Geometry Layers are read-only in this session"
                } else if archive_refit {
                    "Archive Refit preserves original geometry. Open a separate mesh for Free Edit."
                } else if !paste_available {
                    no_writer("Choose Free Edit under Output before copying geometry")
                } else {
                    "Select mesh elements or Parts to copy"
                }))
                .clicked()
            {
                let selection = self.mesh.as_ref().map(cdmw_session::selection_payload).transpose().ok().flatten().unwrap_or_else(|| json!({}));
                actions.push(UiAction::CdmwCommand { command: "layer_copy", arguments: json!({"target": format!("{:?}", self.selection_domain).to_ascii_lowercase(), "selection": selection}), label: "Copy geometry selection" });
            }
            if ui
                .add_enabled(
                    layer_geometry && state_bool(&layer_state, "clipboard_ready"),
                    Button::new(crate::localization::tr("Paste New Layer")),
                )
                .on_disabled_hover_text(crate::localization::tr(if !authoring {
                    "Geometry Layers are read-only in this session"
                } else if archive_refit {
                    "Archive Refit preserves original geometry. Open a separate mesh for Free Edit."
                } else if !paste_available {
                    no_writer("Choose Free Edit under Output before creating a geometry layer")
                } else {
                    "Copy a mesh-element or Part selection first"
                }))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand { command: "layer_paste", arguments: json!({}), label: "Paste geometry layer" });
            }
            if ui.add_enabled(authoring && !active_id.is_empty() && !active_base && !self.cdmw_layer_name.trim().is_empty(), Button::new(crate::localization::tr("Rename"))).on_disabled_hover_text(crate::localization::tr("Enter a non-empty name for the active non-base layer")).clicked() {
                actions.push(UiAction::CdmwCommand { command: "layer_rename", arguments: json!({"layer_id": active_id, "name": self.cdmw_layer_name.trim()}), label: "Rename geometry layer" });
            }
            let move_reason = crate::localization::tr(if authoring {
                "Base mesh cannot be reordered"
            } else {
                "Geometry Layers are read-only in this session"
            });
            if ui.add_enabled(authoring && !active_id.is_empty() && !active_base, Button::new(crate::localization::tr("Up"))).on_disabled_hover_text(move_reason.as_str()).clicked() {
                actions.push(UiAction::CdmwCommand { command: "layer_move", arguments: json!({"layer_id": active_id, "direction": -1}), label: "Move geometry layer up" });
            }
            if ui.add_enabled(authoring && !active_id.is_empty() && !active_base, Button::new(crate::localization::tr("Down"))).on_disabled_hover_text(move_reason.as_str()).clicked() {
                actions.push(UiAction::CdmwCommand { command: "layer_move", arguments: json!({"layer_id": active_id, "direction": 1}), label: "Move geometry layer down" });
            }
            let delete_reason = crate::localization::tr(if !authoring {
                "Geometry Layers are read-only in this session"
            } else if active_base {
                "Base mesh cannot be deleted"
            } else if archive_refit {
                "Archive Refit preserves original geometry. Open a separate mesh for Free Edit."
            } else {
                no_writer("Choose Free Edit under Output before deleting a geometry layer")
            });
            if ui.add_enabled(layer_geometry && !active_id.is_empty() && !active_base, cdmw_danger_button(ui, crate::localization::tr("Delete"))).on_disabled_hover_text(delete_reason.as_str()).clicked() {
                actions.push(UiAction::CdmwCommand { command: "layer_delete", arguments: json!({"layer_id": active_id}), label: "Delete geometry layer" });
            }
        });
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Layer name"));
            ui.text_edit_singleline(&mut self.cdmw_layer_name);
        });
    }

    fn draw_cdmw_viewport(&mut self, root_ui: &mut egui::Ui) {
        egui::CentralPanel::no_frame().show(root_ui, |ui| {
            let rectangle = ui.max_rect();
            if cdmw_screen_grid_visible(ui.ctx()) {
                let grid_step = 32.0;
                let grid_stroke = egui::Stroke::new(1.0, self.viewport_grid_colour);
                let mut x = rectangle.left();
                while x <= rectangle.right() {
                    ui.painter().line_segment(
                        [
                            egui::pos2(x, rectangle.top()),
                            egui::pos2(x, rectangle.bottom()),
                        ],
                        grid_stroke,
                    );
                    x += grid_step;
                }
                let mut y = rectangle.top();
                while y <= rectangle.bottom() {
                    ui.painter().line_segment(
                        [
                            egui::pos2(rectangle.left(), y),
                            egui::pos2(rectangle.right(), y),
                        ],
                        grid_stroke,
                    );
                    y += grid_step;
                }
            }
            self.update_viewport_rect(rectangle);
            let response = ui.allocate_rect(rectangle, egui::Sense::click_and_drag());
            self.draw_viewport_shading_hud(ui.ctx(), rectangle);
            let authoring = state_bool(&self.cdmw_state, "authoring_enabled");
            let busy = self.cdmw_busy();
            let edit_allowed = !busy && (self.viewport_tool == ViewportTool::Select || authoring);
            if edit_allowed
                || busy
                || self.cdmw_pbr_paint.is_painting_active()
                || self.cdmw_tattoo.is_active()
            {
                self.handle_viewport_input(ui, rectangle, &response);
            } else {
                self.handle_viewport_camera_only_input(rectangle);
            }
            self.highlight_cdmw_part_names_from_viewport(ui, rectangle, &response);
            self.paint_viewport_overlay(ui, rectangle);
            self.draw_pbr_paint_viewport_overlay(ui, rectangle);
            self.draw_cdmw_tattoo_overlay(ui, rectangle);
            self.paint_rig_overlay(ui, rectangle);
            self.paint_hair_guides(ui, rectangle);
            let mode = if self.cdmw_orbit_mode {
                "Orbit"
            } else {
                self.viewport_tool.label()
            };
            ui.painter().text(
                rectangle.left_top() + egui::vec2(12.0, 12.0),
                egui::Align2::LEFT_TOP,
                crate::localization::tr(format!(
                    "wgpu · D3D12 · {mode} · {}",
                    cdmw_view_mode_label(self.view_mode, self.cdmw_island_colours)
                )),
                egui::TextStyle::Monospace.resolve(ui.style()),
                Color32::from_gray(190),
            );
            if self.cdmw_busy() {
                ui.painter()
                    .rect_filled(rectangle, 0.0, Color32::from_black_alpha(35));
            }
        });
    }

    pub(super) fn draw_viewport_shading_hud(&mut self, ctx: &egui::Context, rectangle: egui::Rect) {
        let custom_label = self
            .custom_hdri_path
            .as_deref()
            .and_then(|path| path.file_name())
            .and_then(|name| name.to_str())
            .map(str::to_owned);
        let custom_preview = self.custom_hdri_preview.as_ref().map(|preview| {
            (
                preview.revision,
                preview.rgba8.as_slice(),
                preview.sphere_size,
            )
        });
        let textured_available = !self.cdmw_mode() || self.cdmw_textured_mode_available;
        let result = self.viewport_shading_hud.draw(
            ctx,
            rectangle,
            viewport_shading::ViewportShadingState {
                view_mode: self.view_mode,
                lighting_preset: &mut self.lighting_preset,
                studio_look: &mut self.studio_look,
                lighting_depth: &mut self.lighting_depth,
                ground_visible: &mut self.ground_visible,
                ground_grid: &mut self.ground_grid,
                textured_available,
                textured_reason: &self.cdmw_textured_mode_reason,
                custom_hdri_label: custom_label.as_deref(),
                custom_hdri_preview: custom_preview,
                custom_hdri_error: self.custom_hdri_error.as_deref(),
            },
        );
        if let Some(mode) = result.new_view_mode {
            if self.cdmw_mode() {
                self.set_cdmw_display_mode(mode);
            } else {
                self.view_mode = mode;
            }
        }
        if result.browse_custom_hdri {
            self.pending_ui_actions.push(UiAction::BrowseCustomHdri);
        }
        if result.clear_custom_hdri {
            self.pending_ui_actions.push(UiAction::ClearCustomHdri);
        }
    }

    fn selected_counts(&self) -> SelectedCounts {
        let Some(mesh) = &self.mesh else {
            self.selected_counts_cache.set(None);
            return SelectedCounts::default();
        };
        let key = (mesh.topology_generation, mesh.selection_revision);
        if let Some((cached_key, counts)) = self.selected_counts_cache.get()
            && cached_key == key
        {
            return counts;
        }
        let counts = SelectedCounts {
            vertices: mesh.selected_vertex_scope().len(),
            edges: mesh.selection.edges.len(),
            faces: mesh.selection.faces.len(),
        };
        self.selected_counts_cache.set(Some((key, counts)));
        counts
    }

    pub(super) fn selected_part_indices(&self) -> Vec<u32> {
        self.mesh.as_ref().map_or_else(Vec::new, |mesh| {
            let mut values = mesh.selection.submeshes.iter().copied().collect::<Vec<_>>();
            values.sort_unstable();
            values
        })
    }
}

#[derive(Debug, Clone, Copy, Default)]
pub(super) struct SelectedCounts {
    vertices: usize,
    edges: usize,
    faces: usize,
}

impl SelectedCounts {
    fn total(self) -> usize {
        self.vertices + self.edges + self.faces
    }
    fn for_domain(self, domain: SelectionDomain) -> usize {
        match domain {
            SelectionDomain::Vertex => self.vertices,
            SelectionDomain::Edge => self.edges,
            SelectionDomain::Face => self.faces,
        }
    }
}

fn colour_row(ui: &mut egui::Ui, label: &str, colour: &mut Color32) {
    ui.horizontal_wrapped(|ui| {
        ui.label(crate::localization::tr(label));
        ui.color_edit_button_srgba(colour);
        numeric::menu(ui, &crate::localization::tr("RGBA"), |ui| {
            let mut channels = colour.to_srgba_unmultiplied();
            let mut changed = false;
            for (channel, label) in channels.iter_mut().zip(["R", "G", "B", "A"]) {
                changed |= ui
                    .add(numeric::value(channel).range(0..=255).text(label))
                    .changed();
            }
            if changed {
                *colour = Color32::from_rgba_unmultiplied(
                    channels[0],
                    channels[1],
                    channels[2],
                    channels[3],
                );
            }
        });
    });
}

pub(super) fn stable_ui_id(prefix: &str, label: &str) -> String {
    use sha2::{Digest, Sha256};

    // Keep established IDs for ordinary labels. The profile store truncates
    // IDs at 80 bytes, so hashing must happen before that boundary. In
    // particular, two different non-Latin names must never share "preset-item".
    let label = label.trim();
    let slug = label.to_ascii_lowercase().replace(' ', "-");
    if !slug.is_empty()
        && prefix.len() + 1 + slug.len() <= 80
        && !slug.contains("--")
        && label.chars().all(|c| c.is_ascii_alphanumeric() || c == ' ')
    {
        return format!("{prefix}-{slug}");
    }
    let digest = format!("{:x}", Sha256::digest(label.as_bytes()));
    format!("{prefix}-_{}", &digest[..24])
}

pub(super) fn value_u32_list(value: &Value, key: &str) -> Vec<u32> {
    value
        .get(key)
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|item| item.as_u64().and_then(|number| u32::try_from(number).ok()))
        .collect()
}

pub(super) fn state_str<'a>(state: &'a Value, key: &str) -> Option<&'a str> {
    state.get(key).and_then(Value::as_str)
}

pub(super) fn state_u64(state: &Value, key: &str) -> u64 {
    state.get(key).and_then(Value::as_u64).unwrap_or(0)
}

pub(super) fn state_bool(state: &Value, key: &str) -> bool {
    state.get(key).and_then(Value::as_bool).unwrap_or(false)
}

fn pair_list(state: &Value, key: &str) -> Vec<(String, String)> {
    state
        .get(key)
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|pair| {
            let values = pair.as_array()?;
            Some((
                values.first()?.as_str()?.to_owned(),
                values.get(1)?.as_str()?.to_owned(),
            ))
        })
        .collect()
}

fn pair_number_list(state: &Value, key: &str) -> Vec<(String, f64)> {
    state
        .get(key)
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|pair| {
            let values = pair.as_array()?;
            Some((
                values.first()?.as_str()?.to_owned(),
                values.get(1)?.as_f64()?,
            ))
        })
        .collect()
}

impl LabApplication {
    /// Draws the Translucency section and says whether it is (still partly) open.
    pub(super) fn draw_cdmw_translucency(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let Some(state) = self.cdmw_state.get("translucency") else {
            return false;
        };
        crate::localization::collapsing("Translucency (experimental)")
            .id_salt("part_translucency").show(ui, |ui| {
                ui.add(egui::Label::new(egui::RichText::new(
                    crate::localization::tr("Transparency limitation: Overlapping transparent surfaces may show visible triangles or other visual glitches in game, even within the same model. Avoid overlapping transparent surfaces where possible."))
                    .color(ui.visuals().warn_fg_color)).wrap());
                let selected = self.selected_part_indices();
                let rows = state["parts"].as_array().into_iter().flatten()
                    .filter(|row| row["index"].as_u64().is_some_and(|index| selected.contains(&(index as u32))))
                    .collect::<Vec<_>>();
                let ids = rows.iter().map(|row| row["id"].clone()).collect::<Vec<_>>();
                let available = state["available"].as_bool().unwrap_or(false);
                if !available {
                    ui.small(crate::localization::tr(state["reason"].as_str().unwrap_or("Translucency is unavailable for this mesh.")));
                } else if ids.is_empty() {
                    ui.small(crate::localization::tr("Open Parts above, select one or more, then choose Back to Inspector."));
                }
                let saved = rows.first().map(|row| &row["translucency"]);
                let saved_surface = rows.first().map(|row| &row["translucency_surface"]);
                let mixed = rows.iter().any(|row| Some(&row["translucency"]) != saved
                    || Some(&row["translucency_surface"]) != saved_surface);
                if mixed { ui.small(crate::localization::tr("Selected parts have different translucency settings.")); }
                let key = egui::Id::new(("translucency_values", ids.iter().map(Value::to_string).collect::<Vec<_>>(),
                                        rows.iter().map(|row| (row["translucency"].to_string(), row["translucency_surface"].to_string())).collect::<Vec<_>>()));
                let mut values = ui.ctx().data_mut(|data| data.get_temp::<[f32; 2]>(key)).unwrap_or_else(|| {
                    // An already-translucent source starts from its own values, not a preset.
                    let start = saved.filter(|v| v.is_array())
                        .or_else(|| rows.first().map(|row| &row["authored_translucency"]).filter(|v| v.is_array()));
                    [start.and_then(|v| v[0].as_f64()).unwrap_or(0.1) as f32,
                     start.and_then(|v| v[1].as_f64()).unwrap_or(0.3) as f32]
                });
                let surface_key = key.with("surface");
                let mut surface = ui.ctx().data_mut(|data| data.get_temp::<[Option<f32>; 2]>(surface_key))
                    .unwrap_or_else(|| [0, 1].map(|index| saved_surface.and_then(|v| v[index].as_f64()).map(|v| v as f32)));
                let editing = self.cdmw_state["authoring_enabled"].as_bool().unwrap_or(false)
                    && self.cdmw_state["replacement"]["comparison"].as_str().unwrap_or("edit") == "edit";
                ui.add_enabled_ui(available && !ids.is_empty() && !self.cdmw_busy() && editing, |ui| {
                    let presets = [("Clear glass", [0.1, 0.0]), ("Light absorption", [0.1, 0.3]),
                        ("Medium absorption", [0.5, 0.6]), ("Dense absorption", [1.0, 1.0])];
                    let label = presets.iter().find(|(_, pair)| *pair == values).map_or("Custom", |(label, _)| *label);
                    egui::ComboBox::from_id_salt("translucency_preset").selected_text(crate::localization::tr(label)).show_ui(ui, |ui| {
                        for (label, pair) in presets {
                            if ui.selectable_label(values == pair, crate::localization::tr(label)).clicked() { values = pair; }
                        }
                    });
                    let mut strength = (values[0] * values[1]).sqrt();
                    ui.horizontal(|ui| {
                        ui.label(crate::localization::tr("Clear glass"));
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            ui.label(crate::localization::tr("Dense"));
                        });
                    });
                    if ui.add(crate::cdmw_ui::numeric::slider(&mut strength, 0.0..=1.0))
                        .on_hover_text(crate::localization::tr("Adjusts thickness and extinction together. This is absorption strength, not an opacity percentage."))
                        .changed() { values = [strength, strength]; }
                    let surface_label = match surface {
                        [None, None] => "Source surface",
                        [Some(0.9), Some(0.0)] => "Low-shine translucent",
                        _ => "Custom surface",
                    };
                    egui::ComboBox::from_id_salt("translucency_surface_preset").selected_text(crate::localization::tr(surface_label)).show_ui(ui, |ui| {
                        if ui.selectable_label(surface == [None, None], crate::localization::tr("Source surface")).clicked() {
                            surface = [None, None];
                        }
                        if ui.selectable_label(surface == [Some(0.9), Some(0.0)], crate::localization::tr("Low-shine translucent")).clicked() {
                            surface = [Some(0.9), Some(0.0)];
                        }
                    });
                    for (index, label) in ["Roughness", "Metallic"].into_iter().enumerate() {
                        ui.vertical(|ui| {
                            let mut enabled = surface[index].is_some();
                            ui.checkbox(&mut enabled, crate::localization::tr(label))
                                .on_hover_text(crate::localization::tr("Override this channel on selected parts. Uncheck to keep the source texture."));
                            let mut value = surface[index].unwrap_or(if index == 0 { 0.9 } else { 0.0 });
                            ui.add_enabled(enabled, crate::cdmw_ui::numeric::slider(&mut value, 0.0..=1.0))
                                .on_hover_text(crate::localization::tr("Higher roughness softens highlights; lower metallic reduces metallic reflections. Some game reflections may remain."));
                            surface[index] = enabled.then_some(value);
                        });
                    }
                    crate::localization::collapsing("Advanced").id_salt("translucency_advanced").show(ui, |ui| {
                        for (name, value) in ["Thickness", "Extinction"].into_iter().zip(values.iter_mut()) {
                            ui.add(crate::cdmw_ui::numeric::slider(value, 0.0..=1.0)
                                .text(crate::localization::tr(name)).fixed_decimals(3));
                        }
                    }).header_response.on_hover_text(crate::localization::tr("Higher values absorb more light. The game does not draw glow on translucent parts. Game refraction may differ from the preview."));
                    ui.horizontal_wrapped(|ui| {
                        if ui.button(crate::localization::tr("Apply translucency")).clicked() {
                            actions.push(UiAction::CdmwCommand {
                                command: "replacement_translucency",
                                arguments: json!({"part_ids": ids, "translucency": values,
                                    "translucency_surface": surface.iter().any(Option::is_some).then_some(surface)}),
                                label: "Edit material translucency",
                            });
                        }
                        if ui.add_enabled(rows.iter().any(|row| !row["translucency"].is_null()),
                                          egui::Button::new(crate::localization::tr("Restore material"))).clicked() {
                            actions.push(UiAction::CdmwCommand {
                                command: "replacement_translucency",
                                arguments: json!({"part_ids": ids, "reset": true}),
                                label: "Restore material translucency",
                            });
                        }
                    });
                });
                ui.ctx().data_mut(|data| data.insert_temp(key, values));
                ui.ctx().data_mut(|data| data.insert_temp(surface_key, surface));
            })
            .openness
            > 0.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_editor_offers_the_one_view_mode_list_every_viewport_shares() {
        // P4 V3: Browse's diagnostics and the editor's geometry modes, one list.
        assert_eq!(
            CDMW_VIEW_MODES.map(|(_, label)| label),
            [
                "Solid (Textured)",
                "Game Outdoor Approx",
                "Base Color",
                "Normals",
                "UV Checker",
                "Alpha",
                "Part colors",
                "Island colors",
                "Material Response",
                "Layer Mask",
                "Faces (No Textures)",
                "Faces + Wire",
                "Wire",
                "Vertices",
                "Wire + Vertices",
                "X-Ray",
            ]
        );
        let mut application = LabApplication::new(None, None);
        application.apply_shared_preview_settings(
            &json!({"view_mode": "wire", "background_color": "#102030"}),
        );
        assert_eq!(application.view_mode, ViewMode::Wireframe);
        assert_eq!(
            application.viewport_background_colour,
            Color32::from_rgb(0x10, 0x20, 0x30)
        );
        let shared = application.current_shared_preview_settings();
        assert_eq!(shared["view_mode"], "wire");
        assert_eq!(shared["background_color"], "#102030");
    }

    #[test]
    fn a_new_editor_draws_with_the_shared_preview_settings_of_its_launch_theme() {
        // Fredric saw Browse and the Mesh Editor lit differently (2026-11-15): the
        // launch theme's shared settings were ignored until a later theme update.
        let root = std::env::temp_dir().join(format!("cdmw-launch-theme-{}", std::process::id()));
        std::fs::create_dir_all(&root).expect("root");
        let mut bridge =
            crate::cdmw_session::CdmwBridge::for_test(root.clone(), "launch-theme", 1, 0);
        let shared = json!({
            "lighting_preset": "showcase", "shadows": false, "ambient_occlusion": false,
            "ground": false, "ground_grid": false, "view_mode": "textured",
            "background_color": "#3B3B3B",
        });
        bridge.set_theme_for_test(json!({"preview_settings": shared.clone()}));
        let mut application = LabApplication::new(None, None);
        assert_ne!(
            application.viewport_background_colour,
            Color32::from_rgb(0x3B, 0x3B, 0x3B)
        );
        application.cdmw_bridge = Some(bridge);
        application.apply_cdmw_theme();
        assert_eq!(application.lighting_preset.id(), "showcase");
        assert!(
            !application.lighting_depth.shadows && !application.lighting_depth.ambient_occlusion
        );
        assert!(!application.ground_visible && !application.ground_grid);
        assert_eq!(
            application.viewport_background_colour,
            Color32::from_rgb(0x3B, 0x3B, 0x3B)
        );
        // What the editor now draws with is exactly what the host sent, so a later
        // change in the editor is published back to the other viewports.
        assert_eq!(application.current_shared_preview_settings(), shared);
        assert_eq!(application.shared_preview_settings, Some(shared));
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn screen_grid_is_explicitly_opt_in() {
        let context = egui::Context::default();
        assert!(!cdmw_screen_grid_visible(&context));
        set_cdmw_screen_grid_visible(&context, true);
        assert!(cdmw_screen_grid_visible(&context));
    }

    #[test]
    fn cdmw_theme_selects_the_explicit_variant_palette_font_scale_and_density() {
        let application = LabApplication::new(None, None);
        application.apply_cdmw_theme_payload(&json!({
            "variant": "light",
            "font_point_size": 12.0,
            "data_font_point_size": 10.0,
            "density": "comfortable",
            "palette": {
                "window": "#f4f6f8",
                "surface": "#ffffff",
                "surface_alt": "#eef2f6",
                "field": "#ffffff",
                "field_alt": "#f7f9fb",
                "border": "#d5dde6",
                "border_strong": "#8e959e",
                "text": "#1f2933",
                "text_muted": "#5d6978",
                "text_strong": "#111827",
                "button": "#eef2f6",
                "button_hover": "#e2e8f0",
                "button_pressed": "#d7dfe8",
                "button_border": "#868c94",
                "accent": "#2563eb",
                "accent_text": "#ffffff",
                "accent_soft": "#dbeafe",
                "warning_text": "#8a5a00",
                "error": "#c0362c"
            }
        }));

        assert_eq!(application.egui_context.theme(), egui::Theme::Light);
        let style = application.egui_context.global_style();
        assert_eq!(style.visuals.panel_fill, Color32::from_rgb(244, 246, 248));
        assert_eq!(style.visuals.window_fill, Color32::WHITE);
        assert_eq!(
            style.visuals.selection.bg_fill,
            Color32::from_rgb(219, 234, 254)
        );
        assert_eq!(
            style.visuals.selection.stroke.color,
            Color32::from_rgb(17, 24, 39)
        );
        // Comfortable density asks for 10,8; the editor keeps Native's tighter 6,4.
        assert_eq!(style.spacing.item_spacing, egui::vec2(6.0, 4.0));
        let body = style
            .text_styles
            .get(&egui::TextStyle::Body)
            .expect("body font");
        // Controls follow the text and its padding (P11), not a fixed height.
        assert!(
            (style.spacing.interact_size.y - (body.size + 2.0 * style.spacing.button_padding.y))
                .abs()
                < 1.0e-3
        );
        let monospace = style
            .text_styles
            .get(&egui::TextStyle::Monospace)
            .expect("data font");
        assert!((body.size - 16.0).abs() < 0.01);
        assert!((monospace.size - 13.333_333).abs() < 0.01);
    }

    #[test]
    fn integrated_textured_mode_requires_a_successful_owned_upload() {
        let mut application = LabApplication::new(None, None);
        application.view_mode = ViewMode::TexturedSolid;
        application.record_cdmw_texture_uploads(1, 0, 0, Some("DDS upload validation failed"));
        assert!(!application.cdmw_textured_mode_available);
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert!(
            application
                .cdmw_textured_mode_reason
                .contains("DDS upload validation failed")
        );

        application.view_mode = ViewMode::BaseColor;
        application.record_cdmw_texture_uploads(1, 0, 0, Some("DDS upload validation failed"));
        assert_eq!(application.view_mode, ViewMode::Solid);

        application.view_mode = ViewMode::TexturedSolid;
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        assert!(application.cdmw_textured_mode_available);
        assert_eq!(application.view_mode, ViewMode::TexturedSolid);
        assert!(application.cdmw_textured_mode_reason.is_empty());

        application.view_mode = ViewMode::BaseColor;
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        assert_eq!(application.view_mode, ViewMode::BaseColor);
    }

    /// An editor in a CDMW session that follows these shared Preview settings, its
    /// session root (removed by the caller) and the messages it sends to the host.
    fn editor_following_shared_view_mode(
        name: &str,
        view_mode: &str,
    ) -> (
        LabApplication,
        std::path::PathBuf,
        crossbeam_channel::Receiver<Value>,
        Value,
    ) {
        let root = std::env::temp_dir().join(format!("cdmw-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&root).expect("root");
        let mut bridge = crate::cdmw_session::CdmwBridge::for_test(root.clone(), name, 1, 0);
        let shared = json!({
            "lighting_preset": "studio_fixed", "shadows": true, "ambient_occlusion": true,
            "ground": true, "ground_grid": true, "view_mode": view_mode,
            "background_color": "#3B3B3B",
        });
        bridge.set_theme_for_test(json!({"preview_settings": shared.clone()}));
        let messages = bridge.capture_messages_for_test();
        let mut application = LabApplication::new(None, None);
        application.cdmw_bridge = Some(bridge);
        application.apply_cdmw_theme();
        (application, root, messages, shared)
    }

    fn shared_view_mode_of(application: &LabApplication) -> String {
        application.current_shared_preview_settings()["view_mode"]
            .as_str()
            .expect("view mode")
            .to_owned()
    }

    fn next_published_view_mode(messages: &crossbeam_channel::Receiver<Value>) -> String {
        loop {
            let message = messages
                .recv_timeout(std::time::Duration::from_secs(5))
                .expect("a published Preview setting");
            if message["event"] == "preview_settings_changed" {
                return message["settings"]["view_mode"]
                    .as_str()
                    .expect("view mode")
                    .to_owned();
            }
        }
    }

    #[test]
    fn a_session_without_textures_draws_faces_without_changing_the_shared_view_mode() {
        // Fredric, 2026-11-22: a draft whose textures did not load made the editor
        // fall back to Faces. The fallback was published as the shared view mode and
        // saved, so Browse Archives and every later editor drew untextured.
        let (mut application, root, messages, shared) =
            editor_following_shared_view_mode("textureless-view", "textured");

        application.record_cdmw_texture_uploads(0, 0, 0, None);
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert!(!application.cdmw_textured_mode_reason.is_empty());
        // What the host holds is still what this editor reports, so nothing is sent.
        assert_eq!(application.current_shared_preview_settings(), shared);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(application.shared_preview_settings, Some(shared.clone()));

        // The Viewport section keeps the fallback as it draws, and keeps it unshared.
        application.follow_cdmw_texture_availability();
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert_eq!(application.current_shared_preview_settings(), shared);

        // Textures arrive (a retry, a later upload): the mode asked for is back.
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        assert_eq!(application.view_mode, ViewMode::TexturedSolid);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(application.shared_preview_settings, Some(shared));

        // The first setting this editor ever publishes is a choice made in it.
        application.set_cdmw_display_mode(ViewMode::Wireframe);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(next_published_view_mode(&messages), "wire");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn a_view_mode_chosen_while_textures_are_missing_is_shared_and_kept() {
        let (mut application, root, messages, _shared) =
            editor_following_shared_view_mode("textureless-choice", "base_color");
        application.record_cdmw_texture_uploads(1, 0, 0, Some("DDS upload validation failed"));
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert_eq!(shared_view_mode_of(&application), "base_color");

        // Faces picked on purpose is a choice: shared, and kept when textures return.
        application.set_cdmw_display_mode(ViewMode::Solid);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(next_published_view_mode(&messages), "faces");
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert_eq!(shared_view_mode_of(&application), "faces");
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn the_hosts_view_mode_replaces_what_a_textureless_session_fell_back_from() {
        let (mut application, root, _messages, _shared) =
            editor_following_shared_view_mode("textureless-host", "textured");
        application.record_cdmw_texture_uploads(0, 0, 0, None);

        // Another viewport picks a textured mode: drawn as Faces here, shared as picked.
        application.apply_shared_preview_settings(&json!({"view_mode": "base_color"}));
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert_eq!(shared_view_mode_of(&application), "base_color");

        // Another viewport picks Faces: that is the preference now, also with textures.
        application.apply_shared_preview_settings(&json!({"view_mode": "faces"}));
        assert_eq!(shared_view_mode_of(&application), "faces");
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        assert_eq!(application.view_mode, ViewMode::Solid);

        application.apply_shared_preview_settings(&json!({"view_mode": "textured"}));
        assert_eq!(application.view_mode, ViewMode::TexturedSolid);
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn part_and_island_colours_go_back_to_the_mode_asked_for_not_to_the_fallback() {
        // Part colors remembered the mode on screen. In a session without textures that
        // is the Faces fallback, so turning the colours off again made it a choice.
        let (mut application, root, messages, _shared) =
            editor_following_shared_view_mode("textureless-colours", "textured");
        application.record_cdmw_texture_uploads(0, 0, 0, None);
        assert_eq!(application.view_mode, ViewMode::Solid);

        application.set_cdmw_display_mode(ViewMode::PartId);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(next_published_view_mode(&messages), "part_colors");
        let before_colours = application.cdmw_part_colours_previous_mode;
        assert_eq!(before_colours, ViewMode::TexturedSolid);
        application.set_cdmw_display_mode(before_colours);
        assert_eq!(application.view_mode, ViewMode::Solid);
        application.publish_shared_preview_settings_if_changed();
        assert_eq!(next_published_view_mode(&messages), "textured");

        // Island colours, with textures arriving while they are shown.
        application.set_cdmw_island_colours(true);
        assert_eq!(application.view_mode, ViewMode::PartId);
        assert_eq!(shared_view_mode_of(&application), "island_colors");
        application.record_cdmw_texture_uploads(1, 1, 1, None);
        application.set_cdmw_island_colours(false);
        assert_eq!(application.view_mode, ViewMode::TexturedSolid);
        assert_eq!(shared_view_mode_of(&application), "textured");

        // And without textures again: off means the mode asked for, drawn as Faces.
        application.record_cdmw_texture_uploads(0, 0, 0, None);
        application.set_cdmw_island_colours(true);
        application.set_cdmw_island_colours(false);
        assert_eq!(application.view_mode, ViewMode::Solid);
        assert_eq!(shared_view_mode_of(&application), "textured");
        let _ = std::fs::remove_dir_all(root);
    }
}
