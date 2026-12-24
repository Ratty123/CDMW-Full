//! The tools and their options: a slim rail of icons at the left, a strip across the
//! top with the options of the active tool, and a panel beside the rail for the few
//! tools whose settings do not fit in a strip.

use super::menu_layout::cdmw_tool_segments;
use super::*;

/// The room between two groups of tools, and between two options in the strip.
const GROUP_GAP: f32 = 8.0;
const OPTION_GAP: f32 = 14.0;
/// The room between a caption, its number and its slider.
const PART_GAP: f32 = 6.0;
const RAIL_MARGIN: f32 = 4.0;
const NUMBER_WIDTH: f32 = 48.0;
const SLIDER_WIDTH: f32 = 84.0;

/// A value in the strip.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum StripNumber {
    Radius,
    Strength,
    MoveStep,
    RotateStep,
    ScaleFactor,
}

/// What a click in the strip does.
#[derive(Debug, Clone, Copy, PartialEq)]
enum StripPick {
    Domain(SelectionDomain),
    Shape(SelectionTool),
    Operation(SelectionOperation),
    VisibleOnly(bool),
    Falloff(BrushFalloff),
    Symmetry(SculptSymmetry),
    Passes(u32),
    Move(Vec3),
    Rotate(Vec3),
    Scale(Vec3),
    ResetBend,
}

struct StripOption {
    label: String,
    pick: StripPick,
    selected: bool,
}

/// One of several values: joined buttons, or a list where those do not fit.
struct StripChoice {
    name: &'static str,
    /// Whether the name stands before the values. The others explain themselves, and
    /// say it when the pointer rests on them.
    named: bool,
    options: Vec<StripOption>,
    list: bool,
    tooltip: Option<String>,
}

enum StripPart {
    Choice(StripChoice),
    Number {
        value: StripNumber,
        slider: f32,
    },
    /// Commands that act at once, side by side.
    Commands {
        rows: Vec<(&'static str, StripPick)>,
        enabled: bool,
        refusal: &'static str,
    },
    /// A sentence, cut short where the window ends.
    Note {
        text: String,
        tooltip: Option<&'static str>,
    },
}

impl StripNumber {
    fn label(self) -> &'static str {
        match self {
            Self::Radius => "Radius px",
            Self::Strength => "Strength",
            Self::MoveStep => "Axis step",
            Self::RotateStep => "Angle °",
            Self::ScaleFactor => "Factor",
        }
    }

    fn part(self) -> StripPart {
        let slider = match self {
            Self::Radius | Self::Strength => SLIDER_WIDTH,
            Self::MoveStep | Self::RotateStep | Self::ScaleFactor => 0.0,
        };
        StripPart::Number {
            value: self,
            slider,
        }
    }
}

fn strip_choice(
    name: &'static str,
    named: bool,
    options: impl IntoIterator<Item = (String, StripPick, bool)>,
) -> StripChoice {
    StripChoice {
        name,
        named,
        options: options
            .into_iter()
            .map(|(label, pick, selected)| StripOption {
                label,
                pick,
                selected,
            })
            .collect(),
        list: false,
        tooltip: None,
    }
}

fn caption_width(ui: &egui::Ui, text: &str) -> f32 {
    cdmw_text_width(ui, crate::localization::tr(text), egui::TextStyle::Body) + PART_GAP
}

impl StripChoice {
    fn rows(&self) -> Vec<CdmwMenuRow<'_>> {
        self.options
            .iter()
            .map(|option| CdmwMenuRow::new(&option.label, true).selected(option.selected))
            .collect()
    }

    /// The width of the closed list: its widest value and the arrow.
    fn list_width(&self, ui: &egui::Ui) -> f32 {
        let widest = self
            .options
            .iter()
            .map(|option| {
                cdmw_text_width(
                    ui,
                    crate::localization::tr(&option.label),
                    egui::TextStyle::Button,
                )
            })
            .fold(0.0, f32::max);
        (widest + ui.spacing().icon_width + ui.spacing().button_padding.x * 3.0 + 4.0).ceil()
    }

    fn width(&self, ui: &egui::Ui) -> f32 {
        let caption = if self.named {
            caption_width(ui, self.name)
        } else {
            0.0
        };
        caption
            + if self.list {
                self.list_width(ui)
            } else {
                self.rows().iter().map(|row| row.natural_width(ui)).sum()
            }
    }
}

impl StripPart {
    fn width(&self, ui: &egui::Ui) -> f32 {
        match self {
            Self::Choice(choice) => choice.width(ui),
            Self::Number { value, slider } => {
                let slider = if *slider > 0.0 {
                    slider + PART_GAP
                } else {
                    0.0
                };
                caption_width(ui, value.label()) + NUMBER_WIDTH + slider
            }
            Self::Commands { rows, .. } => rows
                .iter()
                .map(|(label, _)| CdmwMenuRow::new(label, true).natural_width(ui))
                .sum(),
            // It takes what is left.
            Self::Note { .. } => 0.0,
        }
    }
}

fn strip_width(ui: &egui::Ui, parts: &[StripPart]) -> f32 {
    let parts = parts.iter().map(|part| part.width(ui));
    OPTION_GAP * (parts.len() - 1) as f32 + parts.sum::<f32>()
}

/// Makes the strip fit on one line: choices become lists, the last one first, and
/// then the sliders go. Where that is not enough the strip wraps, with its sliders.
fn fit_strip(ui: &egui::Ui, parts: &mut [StripPart], available: f32) {
    while strip_width(ui, parts) > available {
        let Some(choice) = parts.iter_mut().rev().find_map(|part| match part {
            StripPart::Choice(choice) if !choice.list => Some(choice),
            _ => None,
        }) else {
            break;
        };
        choice.list = true;
    }
    let sliders: f32 = parts
        .iter()
        .map(|part| match part {
            StripPart::Number { slider, .. } if *slider > 0.0 => slider + PART_GAP,
            _ => 0.0,
        })
        .sum();
    let width = strip_width(ui, parts);
    if width > available && width - sliders <= available {
        for part in parts {
            if let StripPart::Number { slider, .. } = part {
                *slider = 0.0;
            }
        }
    }
}

/// The tools with their settings in a panel beside the rail.
fn has_panel(page: CdmwRailPage) -> bool {
    matches!(
        page,
        CdmwRailPage::Cloth
            | CdmwRailPage::Jiggle
            | CdmwRailPage::RigWeights
            | CdmwRailPage::MorphRefit
    )
}

/// The groups of the rail, in order.
fn rail_groups() -> Vec<&'static [(CdmwRailPage, &'static str, Option<ViewportTool>)]> {
    let mut starts: Vec<usize> = CDMW_RAIL_TOOLS
        .iter()
        .enumerate()
        .filter(|(_, (page, _, _))| CDMW_RAIL_GROUP_STARTS.contains(page))
        .map(|(index, _)| index)
        .collect();
    starts.push(CDMW_RAIL_TOOLS.len());
    starts
        .windows(2)
        .map(|pair| &CDMW_RAIL_TOOLS[pair[0]..pair[1]])
        .collect()
}

/// One tool in the rail: a button in `block` with the tool's icon, and its name when
/// the rail shows names.
fn rail_button(
    ui: &mut egui::Ui,
    block: &mut CdmwToolBlock,
    place: egui::Rect,
    page: CdmwRailPage,
    name: Option<&str>,
    enabled: bool,
    selected: bool,
) -> egui::Response {
    let label = cdmw_rail_page_label(page);
    let ui = &mut cdmw_tool_ui(ui, place, enabled, ("cdmw-tool", label));
    let response = ui.interact(
        place,
        egui::Id::new(("cdmw-sidebar-button", label)),
        egui::Sense::click(),
    );
    response.widget_info(|| {
        let text = crate::localization::tr(label);
        egui::WidgetInfo::selected(egui::WidgetType::Button, enabled, selected, text)
    });
    let colour = block.add(ui, place, &response, selected);
    let icon = |centre: egui::Pos2, side: f32| {
        cdmw_paint_sidebar_icon(
            ui.painter(),
            CdmwSidebarIcon::Page(page),
            centre,
            side * 0.42,
            egui::Stroke::new((side / 12.0).clamp(1.2, 2.0), colour),
        );
    };
    let Some(name) = name else {
        icon(place.center(), place.height() * 0.62);
        return response;
    };
    let side = (place.height() * 0.62).min(cdmw_icon_side(ui) * 1.25);
    let left = place.left() + ui.spacing().button_padding.x;
    icon(egui::pos2(left + side * 0.5, place.center().y), side);
    ui.painter().text(
        egui::pos2(left + side + 8.0, place.center().y),
        egui::Align2::LEFT_CENTER,
        name,
        egui::TextStyle::Button.resolve(ui.style()),
        colour,
    );
    response
}

impl LabApplication {
    fn close_cdmw_tool(&mut self) {
        self.cdmw_rail_page = None;
        self.cancel_active_gesture("Tool closed");
        self.cdmw_orbit_mode = true;
    }

    pub(super) fn draw_cdmw_tool_rail(&mut self, root_ui: &mut egui::Ui) {
        let names = crate::cdmw_layout::tool_names(root_ui.ctx());
        let count = CDMW_RAIL_TOOLS.len() as f32;
        let groups = rail_groups();
        let interact = root_ui.spacing().interact_size.y;
        let header = interact.max(24.0);
        // The buttons shrink before the rail has to scroll.
        let room = root_ui.available_height()
            - header
            - GROUP_GAP * groups.len() as f32
            - RAIL_MARGIN * 2.0;
        let side = (room / count)
            .floor()
            .clamp(interact, interact + if names { 2.0 } else { 8.0 });
        let texts: Vec<String> = CDMW_RAIL_TOOLS
            .iter()
            .map(|(page, label, _)| {
                let name = crate::localization::tr(label);
                if self.cdmw_tool_groups.refusal(*page).is_some() {
                    format!("{name} ({})", crate::localization::tr("Preparing"))
                } else {
                    name
                }
            })
            .collect();
        let width = if names {
            let widest = texts
                .iter()
                .map(|text| cdmw_text_width(root_ui, text.clone(), egui::TextStyle::Button))
                .fold(0.0, f32::max);
            let padding = root_ui.spacing().button_padding.x * 2.0;
            (widest + cdmw_icon_side(root_ui) * 1.25 + 10.0 + padding).ceil()
        } else {
            side.max(header)
        };
        egui::Panel::left("cdmw_tool_icons")
            .exact_size(width + (RAIL_MARGIN + look::GAP) * 2.0)
            .resizable(false)
            .show_separator_line(false)
            .frame(
                look::panel(root_ui)
                    .inner_margin(RAIL_MARGIN)
                    .outer_margin(egui::Margin {
                        left: look::GAP as i8,
                        right: look::GAP as i8,
                        ..egui::Margin::ZERO
                    }),
            )
            .show(root_ui, |ui| {
                let toggle = if names {
                    "Hide tool names"
                } else {
                    "Show tool names"
                };
                ui.horizontal(|ui| {
                    ui.add_space(((side - header) * 0.5).max(0.0));
                    if cdmw_sidebar_button(
                        ui,
                        toggle,
                        CdmwSidebarIcon::Chevron(!names),
                        false,
                        24.0,
                    )
                    .clicked()
                    {
                        crate::cdmw_layout::set_tool_names(ui.ctx(), !names);
                    }
                });
                ScrollArea::vertical()
                    .id_salt("cdmw-tool-scroll")
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        ui.spacing_mut().item_spacing.y = 0.0;
                        let mut index = 0;
                        for group in groups {
                            ui.add_space(GROUP_GAP * 0.5);
                            let mut block = CdmwToolBlock::quiet();
                            for &(page, _, tool) in group {
                                let size = egui::vec2(width, side);
                                let place = ui.allocate_space(size).1;
                                let name = names.then_some(texts[index].as_str());
                                index += 1;
                                self.draw_cdmw_rail_tool(ui, &mut block, place, page, tool, name);
                            }
                            block.finish(ui);
                            ui.add_space(GROUP_GAP * 0.5);
                        }
                    });
            });
    }

    fn draw_cdmw_rail_tool(
        &mut self,
        ui: &mut egui::Ui,
        block: &mut CdmwToolBlock,
        place: egui::Rect,
        page: CdmwRailPage,
        tool: Option<ViewportTool>,
        name: Option<&str>,
    ) {
        // 3D Paint and Tattoos take the mouse from the tool, until it is picked again.
        let active = self.cdmw_rail_page == Some(page) && !self.cdmw_drawing_active();
        let refusal = self.rail_page_refusal(page);
        // Visible and focusable while its back end prepares (P4 V4): using it says why.
        let preparing = self.cdmw_tool_groups.refusal(page).is_some();
        let enabled = preparing || refusal.is_none();
        let response = rail_button(ui, block, place, page, name, enabled, active);
        if let Some(reason) = refusal {
            let reason = crate::localization::tr(&reason);
            if !preparing {
                response.on_disabled_hover_text(reason);
            } else if response.on_hover_text(&reason).clicked() {
                self.status = reason;
            }
            return;
        }
        let tooltip =
            self.shortcut_named(cdmw_rail_page_label(page), keyboard::rail_page_action(page));
        if response.on_hover_text(tooltip).clicked() {
            if active {
                self.close_cdmw_tool();
            } else {
                self.activate_cdmw_rail_page(page, tool);
            }
        }
    }

    /// The panel beside the rail, for a tool with more settings than the strip holds.
    pub(super) fn draw_cdmw_tool_panel(
        &mut self,
        root_ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let Some(page) = self.cdmw_rail_page.filter(|page| has_panel(*page)) else {
            return;
        };
        let label = cdmw_rail_page_label(page);
        let close = format!("Close {label} settings");
        let least = cdmw_side_panel_fit(root_ui, [cdmw_panel_title_width(root_ui, label)]);
        // The view keeps some room in a small window.
        let most = (root_ui.available_width() - 160.0).clamp(least, 480.0_f32.max(least));
        egui::Panel::left("cdmw_tool_rail")
            .default_size(280.0_f32.clamp(least, most))
            .min_size(230.0_f32.clamp(least, most))
            .max_size(most)
            .resizable(true)
            .show_separator_line(false)
            .frame(look::bare_panel(
                root_ui,
                egui::Margin {
                    right: look::GAP as i8,
                    ..egui::Margin::ZERO
                },
            ))
            .show(root_ui, |ui| {
                let row = egui::vec2(ui.available_width(), ui.spacing().interact_size.y.max(24.0));
                let layout = egui::Layout::right_to_left(egui::Align::Center);
                ui.allocate_ui_with_layout(row, layout, |ui| {
                    if cdmw_sidebar_button(ui, &close, CdmwSidebarIcon::Close, false, 24.0)
                        .clicked()
                    {
                        self.close_cdmw_tool();
                    }
                    ui.with_layout(egui::Layout::left_to_right(egui::Align::Center), |ui| {
                        // Over the text of the cards, not over their edge.
                        ui.add_space(look::GAP);
                        let title = look::title(ui, crate::localization::tr(label));
                        ui.add(egui::Label::new(title).truncate().selectable(false));
                    });
                });
                let morph = page == CdmwRailPage::MorphRefit;
                let footer = if morph {
                    self.cdmw_morph_footer_height(ui)
                } else {
                    0.0
                };
                ScrollArea::vertical()
                    .max_height((ui.available_height() - footer).max(1.0))
                    .auto_shrink([false, false])
                    .id_salt(("cdmw-settings-scroll", label))
                    .show(ui, |ui| {
                        // The scroll bar lies over the contents, beside the cards.
                        ui.set_max_width(ui.available_width() - 6.0);
                        self.draw_cdmw_tool_page(ui, page, actions);
                    });
                if morph {
                    self.draw_cdmw_morph_footer(ui, actions);
                }
            });
    }

    fn draw_cdmw_tool_page(
        &mut self,
        ui: &mut egui::Ui,
        page: CdmwRailPage,
        actions: &mut Vec<UiAction>,
    ) {
        let enabled = self.rail_page_refusal(page).is_none();
        ui.push_id(("cdmw-settings-page", cdmw_rail_page_label(page)), |ui| {
            ui.spacing_mut().combo_width = (ui.available_width() * 0.45).clamp(64.0, 112.0);
            ui.add_enabled_ui(enabled, |ui| match page {
                CdmwRailPage::Cloth => self.draw_cdmw_cloth_page(ui, actions),
                CdmwRailPage::Jiggle => self.draw_cdmw_jiggle_page(ui, actions),
                CdmwRailPage::RigWeights => self.draw_cdmw_rig_weights_page(ui, actions),
                CdmwRailPage::MorphRefit => self.draw_cdmw_morph_page(ui, actions),
                _ => {}
            });
        });
    }

    /// The strip under the top bar: the active tool and its options. It is there for
    /// every tool, so the view keeps its size when the tool changes.
    pub(super) fn draw_cdmw_tool_strip(
        &mut self,
        root_ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let page = self.cdmw_rail_page.filter(|_| !self.cdmw_drawing_active());
        let refused = page.is_some_and(|page| self.rail_page_refusal(page).is_some());
        let (title, mut parts) = self.cdmw_strip_contents();
        let mut picks = Vec::new();
        egui::Panel::top("cdmw_tool_strip")
            .resizable(false)
            .show_separator_line(false)
            .frame(
                look::panel(root_ui)
                    .inner_margin(egui::Margin::symmetric(look::GAP as i8, 4))
                    .outer_margin(egui::Margin {
                        left: look::GAP as i8,
                        right: 0,
                        top: 0,
                        bottom: look::GAP as i8,
                    }),
            )
            .show(root_ui, |ui| {
                ui.set_min_width(ui.available_width());
                let height = cdmw_tool_height(ui);
                ui.spacing_mut().interact_size.y = height;
                ui.spacing_mut().item_spacing = egui::vec2(OPTION_GAP, 4.0);
                ui.horizontal_wrapped(|ui| {
                    let side = cdmw_icon_side(ui) * 1.15;
                    let name = crate::localization::tr(title);
                    let font = egui::TextStyle::Heading.resolve(ui.style());
                    let colour = ui.visuals().strong_text_color();
                    let galley = ui.painter().layout_no_wrap(name, font, colour);
                    // Wide enough for the short names, so the options stay in place.
                    let width = (side + 8.0 + galley.size().x).max(72.0);
                    let (rect, response) =
                        ui.allocate_exact_size(egui::vec2(width, height), egui::Sense::hover());
                    response.widget_info(|| {
                        egui::WidgetInfo::labeled(egui::WidgetType::Label, true, galley.text())
                    });
                    let centre = egui::pos2(rect.left() + side * 0.5, rect.center().y);
                    match page {
                        Some(page) => cdmw_paint_sidebar_icon(
                            ui.painter(),
                            CdmwSidebarIcon::Page(page),
                            centre,
                            side * 0.42,
                            egui::Stroke::new((side / 12.0).clamp(1.2, 2.0), colour),
                        ),
                        None => {
                            let place =
                                egui::Rect::from_center_size(centre, egui::Vec2::splat(side));
                            let icon = if self.cdmw_tattoo.is_active() {
                                CdmwIcon::Tattoo
                            } else if self.cdmw_drawing_active() {
                                CdmwIcon::Brush
                            } else {
                                CdmwIcon::Orbit
                            };
                            icon.paint(ui.painter(), place, side, colour);
                        }
                    }
                    let text = egui::pos2(
                        rect.left() + side + 8.0,
                        rect.center().y - galley.size().y * 0.5,
                    );
                    ui.painter().galley(text, galley, colour);
                    let available = ui.available_size_before_wrap().x;
                    fit_strip(ui, &mut parts, available);
                    if refused {
                        ui.disable();
                    }
                    for part in &parts {
                        if part.width(ui) > ui.available_size_before_wrap().x {
                            ui.end_row();
                        }
                        self.draw_cdmw_strip_part(ui, part, &mut picks);
                    }
                });
            });
        for pick in picks {
            self.apply_cdmw_strip_pick(pick, actions);
        }
    }

    /// The name in the strip and the options after it.
    fn cdmw_strip_contents(&self) -> (&'static str, Vec<StripPart>) {
        let note = |text: &str| StripPart::Note {
            text: crate::localization::tr(text),
            tooltip: None,
        };
        if self.cdmw_tattoo.is_active() {
            return (
                "Tattoos",
                vec![note("Its settings are in the Tattoos tab on the right.")],
            );
        }
        if self.cdmw_pbr_paint.is_painting_active() {
            return (
                "3D PBR Paint",
                vec![note("Its settings are in the Paint tab on the right.")],
            );
        }
        let Some(page) = self.cdmw_rail_page else {
            return (
                "Orbit",
                vec![note(
                    "Drag in the view to turn the model. Pick a tool on the left to edit it.",
                )],
            );
        };
        if let Some(reason) = self.cdmw_tool_groups.refusal(page) {
            return (cdmw_rail_page_label(page), vec![note(reason)]);
        }
        let parts = match page {
            CdmwRailPage::Select => self.cdmw_selection_options(true),
            CdmwRailPage::Move | CdmwRailPage::Rotate | CdmwRailPage::Scale => {
                self.cdmw_transform_options(page)
            }
            CdmwRailPage::Grab
            | CdmwRailPage::Smooth
            | CdmwRailPage::Inflate
            | CdmwRailPage::Pinch => self.cdmw_brush_options(page),
            CdmwRailPage::Bend => self.cdmw_bend_options(),
            // These read the selection, so what a drag in the view selects belongs here
            // while no brush of theirs takes the drag. The rig works on vertices only.
            CdmwRailPage::Cloth | CdmwRailPage::Jiggle | CdmwRailPage::RigWeights
                if self.viewport_tool == ViewportTool::Select
                    && !self.cdmw_orbit_mode
                    && self.cdmw_rig.brush.is_none()
                    && self.cdmw_cloth_paint.brush.is_none() =>
            {
                self.cdmw_selection_options(page != CdmwRailPage::RigWeights)
            }
            _ => vec![note("Its settings are in the panel on the left.")],
        };
        (cdmw_rail_page_label(page), parts)
    }

    fn cdmw_selection_options(&self, domains: bool) -> Vec<StripPart> {
        let mut parts = Vec::new();
        if domains {
            parts.push(StripPart::Choice(strip_choice(
                "Selection",
                false,
                [
                    ("Vertex", SelectionDomain::Vertex),
                    ("Edge", SelectionDomain::Edge),
                    ("Face", SelectionDomain::Face),
                ]
                .map(|(label, domain)| {
                    let selected = self.selection_domain == domain;
                    (label.to_owned(), StripPick::Domain(domain), selected)
                }),
            )));
        }
        parts.push(StripPart::Choice(strip_choice(
            "Shape",
            false,
            [
                SelectionTool::Click,
                SelectionTool::Brush,
                SelectionTool::Rectangle,
                SelectionTool::Lasso,
            ]
            .map(|tool| {
                let selected = self.selection_tool == tool;
                (tool.label().to_owned(), StripPick::Shape(tool), selected)
            }),
        )));
        parts.push(StripPart::Choice(strip_choice(
            "Operation",
            false,
            [
                SelectionOperation::Replace,
                SelectionOperation::Add,
                SelectionOperation::Subtract,
                SelectionOperation::Toggle,
            ]
            .map(|operation| {
                let selected = self.selection_operation == operation;
                let label = format!("{operation:?}");
                (label, StripPick::Operation(operation), selected)
            }),
        )));
        parts.push(StripPart::Choice(strip_choice(
            "Depth",
            false,
            [("Visible", true), ("X-Ray", false)].map(|(label, visible)| {
                let selected = self.selection_visible_only == visible;
                (label.to_owned(), StripPick::VisibleOnly(visible), selected)
            }),
        )));
        if self.selection_tool == SelectionTool::Brush {
            parts.push(StripNumber::Radius.part());
        }
        parts
    }

    fn cdmw_transform_options(&self, page: CdmwRailPage) -> Vec<StripPart> {
        let (number, rows) = match page {
            CdmwRailPage::Rotate => (
                StripNumber::RotateStep,
                vec![
                    ("Rotate X", StripPick::Rotate(Vec3::X)),
                    ("Rotate Y", StripPick::Rotate(Vec3::Y)),
                    ("Rotate Z", StripPick::Rotate(Vec3::Z)),
                ],
            ),
            CdmwRailPage::Scale => {
                let factor = self.transform_scale_factor.max(0.001);
                let along = |axis: Vec3| StripPick::Scale(Vec3::ONE + axis * (factor - 1.0));
                (
                    StripNumber::ScaleFactor,
                    vec![
                        ("Scale X", along(Vec3::X)),
                        ("Scale Y", along(Vec3::Y)),
                        ("Scale Z", along(Vec3::Z)),
                        ("Scale Uniform", StripPick::Scale(Vec3::splat(factor))),
                    ],
                )
            }
            _ => (
                StripNumber::MoveStep,
                vec![
                    ("-X", StripPick::Move(Vec3::NEG_X)),
                    ("+X", StripPick::Move(Vec3::X)),
                    ("-Y", StripPick::Move(Vec3::NEG_Y)),
                    ("+Y", StripPick::Move(Vec3::Y)),
                    ("-Z", StripPick::Move(Vec3::NEG_Z)),
                    ("+Z", StripPick::Move(Vec3::Z)),
                ],
            ),
        };
        let selected = self.selected_counts().total() > 0;
        let refusal = "Select vertices, edges, faces, or parts before transforming.";
        let mut parts = vec![
            number.part(),
            StripPart::Commands {
                rows,
                enabled: selected,
                refusal,
            },
        ];
        if !selected {
            parts.push(StripPart::Note {
                text: crate::localization::tr(refusal),
                tooltip: None,
            });
        }
        parts
    }

    fn cdmw_brush_options(&self, page: CdmwRailPage) -> Vec<StripPart> {
        let mut parts = vec![StripNumber::Radius.part()];
        if page != CdmwRailPage::Grab {
            parts.push(StripNumber::Strength.part());
        }
        parts.push(StripPart::Choice(strip_choice(
            "Falloff",
            true,
            [
                BrushFalloff::Smooth,
                BrushFalloff::Linear,
                BrushFalloff::Constant,
            ]
            .map(|falloff| {
                let selected = self.brush_falloff == falloff;
                (
                    falloff.label().to_owned(),
                    StripPick::Falloff(falloff),
                    selected,
                )
            }),
        )));
        let mut symmetry = strip_choice(
            "Symmetry",
            true,
            [
                SculptSymmetry::Off,
                SculptSymmetry::X,
                SculptSymmetry::Y,
                SculptSymmetry::Z,
            ]
            .map(|symmetry| {
                let selected = self.sculpt_symmetry == symmetry;
                (
                    symmetry.label().to_owned(),
                    StripPick::Symmetry(symmetry),
                    selected,
                )
            }),
        );
        symmetry.tooltip = Some(crate::localization::tr(format!(
            "{} mirrors in object space; unmatched vertices stay untouched.",
            self.sculpt_symmetry.label()
        )));
        parts.push(StripPart::Choice(symmetry));
        if page == CdmwRailPage::Smooth {
            let mut passes = strip_choice(
                "Passes",
                true,
                (1..=8).map(|passes| {
                    let selected = self.smooth_iterations == passes;
                    (
                        format_pass_count(passes),
                        StripPick::Passes(passes),
                        selected,
                    )
                }),
            );
            passes.list = true;
            parts.push(StripPart::Choice(passes));
        }
        parts
    }

    fn cdmw_bend_options(&self) -> Vec<StripPart> {
        vec![
            StripPart::Commands {
                rows: vec![("Reset anchor", StripPick::ResetBend)],
                enabled: self.bend_anchor_valid() && self.edit_gesture.is_none(),
                refusal: "",
            },
            StripPart::Note {
                text: crate::localization::tr(self.bend_next_step()),
                tooltip: Some(crate::cdmw_bend::BEND_HELP),
            },
        ]
    }

    fn draw_cdmw_strip_part(
        &mut self,
        ui: &mut egui::Ui,
        part: &StripPart,
        picks: &mut Vec<StripPick>,
    ) {
        match part {
            StripPart::Choice(choice) => {
                strip_group(ui, part, |ui| draw_strip_choice(ui, choice, picks))
            }
            StripPart::Number { value, slider } => strip_group(ui, part, |ui| {
                self.draw_cdmw_strip_number(ui, *value, *slider);
            }),
            StripPart::Commands {
                rows,
                enabled,
                refusal,
            } => strip_group(ui, part, |ui| {
                let buttons = rows
                    .iter()
                    .map(|(label, _)| CdmwMenuRow::new(label, *enabled))
                    .collect();
                for (response, (_, pick)) in cdmw_tool_segments(ui, buttons).into_iter().zip(rows) {
                    if response.clicked() {
                        picks.push(*pick);
                    }
                    if !refusal.is_empty() {
                        response.on_disabled_hover_text(crate::localization::tr(refusal));
                    }
                }
            }),
            StripPart::Note { text, tooltip } => {
                let room = ui.available_size_before_wrap().x;
                let needed = cdmw_text_width(ui, text.clone(), egui::TextStyle::Body) + 2.0;
                // The disabled commands say the same where there is no room for it.
                if room < needed.min(120.0) {
                    return;
                }
                let size = egui::vec2(needed.min(room), ui.spacing().interact_size.y);
                let label = egui::Label::new(RichText::new(text).weak())
                    .truncate()
                    .halign(egui::Align::Min)
                    .selectable(false);
                let response = ui.add_sized(size, label);
                if let Some(tooltip) = tooltip {
                    response.on_hover_text(crate::localization::tr(tooltip));
                }
            }
        }
    }

    fn draw_cdmw_strip_number(&mut self, ui: &mut egui::Ui, number: StripNumber, width: f32) {
        use crate::cdmw_ui::numeric::{slider, value};
        let gizmo = "Drag a gizmo axis, ring, or center handle in the viewport.";
        let no_selection = self.selected_counts().total() == 0;
        let brush = self.cdmw_rail_page != Some(CdmwRailPage::Select);
        let (tooltip, control) = match number {
            StripNumber::Radius => (
                match (brush, no_selection) {
                    (false, _) => "",
                    (true, true) => {
                        "No selection: the brush affects vertices under its painted area."
                    }
                    (true, false) => {
                        "Selected: the painted brush area is clipped to the explicit selection."
                    }
                },
                slider(&mut self.brush_radius, 4.0..=240.0),
            ),
            StripNumber::Strength => {
                let inflate = self.cdmw_rail_page == Some(CdmwRailPage::Inflate);
                let least = if inflate { -1.0 } else { 0.01 };
                (
                    if inflate {
                        "Positive inflates; negative deflates along the surface normals."
                    } else {
                        ""
                    },
                    slider(&mut self.brush_strength, least..=1.0),
                )
            }
            StripNumber::MoveStep => (
                gizmo,
                value(&mut self.transform_translate_step).speed(0.001),
            ),
            StripNumber::RotateStep => (
                gizmo,
                value(&mut self.transform_rotate_step)
                    .speed(0.5)
                    .range(-360.0..=360.0),
            ),
            StripNumber::ScaleFactor => (
                gizmo,
                value(&mut self.transform_scale_factor)
                    .speed(0.01)
                    .range(0.001..=100.0),
            ),
        };
        let caption = strip_caption(ui, number.label());
        ui.push_id(number.label(), |ui| {
            ui.add(control.quiet().compact_width(NUMBER_WIDTH).on_line(width))
        });
        if !tooltip.is_empty() {
            caption.on_hover_text(crate::localization::tr(tooltip));
        }
    }

    fn apply_cdmw_strip_pick(&mut self, pick: StripPick, actions: &mut Vec<UiAction>) {
        match pick {
            StripPick::Domain(domain) => self.selection_domain = domain,
            StripPick::Shape(tool) => self.selection_tool = tool,
            StripPick::Operation(operation) => self.selection_operation = operation,
            StripPick::VisibleOnly(visible) => self.selection_visible_only = visible,
            StripPick::Falloff(falloff) => self.brush_falloff = falloff,
            StripPick::Symmetry(symmetry) => self.sculpt_symmetry = symmetry,
            StripPick::Passes(passes) => self.smooth_iterations = passes,
            StripPick::Move(direction) => {
                actions.push(UiAction::Nudge(direction * self.transform_translate_step));
            }
            StripPick::Rotate(axis) => actions.push(UiAction::RotateStep {
                axis,
                degrees: self.transform_rotate_step,
            }),
            StripPick::Scale(scale) => actions.push(UiAction::ScaleStep(scale)),
            StripPick::ResetBend => self.bend_anchor = None,
        }
    }
}

/// Keeps a caption and its control together when the strip wraps.
fn strip_group(ui: &mut egui::Ui, part: &StripPart, body: impl FnOnce(&mut egui::Ui)) {
    let size = egui::vec2(part.width(ui).ceil(), ui.spacing().interact_size.y);
    ui.allocate_ui_with_layout(
        size,
        egui::Layout::left_to_right(egui::Align::Center),
        |ui| {
            ui.spacing_mut().item_spacing.x = PART_GAP;
            body(ui);
        },
    );
}

fn strip_caption(ui: &mut egui::Ui, text: &str) -> egui::Response {
    ui.add(
        egui::Label::new(RichText::new(crate::localization::tr(text)).weak())
            .extend()
            .selectable(false)
            .sense(egui::Sense::hover()),
    )
}

fn draw_strip_choice(ui: &mut egui::Ui, choice: &StripChoice, picks: &mut Vec<StripPick>) {
    if choice.named {
        let caption = strip_caption(ui, choice.name);
        if let Some(tooltip) = &choice.tooltip {
            caption.on_hover_text(tooltip);
        }
    }
    if !choice.list {
        let responses = cdmw_tool_segments(ui, choice.rows());
        for (response, option) in responses.into_iter().zip(&choice.options) {
            if response.clicked() {
                picks.push(option.pick);
            }
            if !choice.named {
                response.on_hover_text(crate::localization::tr(choice.name));
            }
        }
        return;
    }
    let current = choice
        .options
        .iter()
        .find(|option| option.selected)
        .map_or_else(String::new, |option| crate::localization::tr(&option.label));
    let list = crate::look::DropDown::new(("cdmw-strip", choice.name))
        .width(choice.list_width(ui))
        .selected_text(current)
        .show_ui(ui, |ui| {
            for option in &choice.options {
                let label = crate::localization::tr(&option.label);
                if ui.selectable_label(option.selected, label).clicked() {
                    picks.push(option.pick);
                }
            }
        })
        .response;
    if !choice.named {
        list.on_hover_text(crate::localization::tr(choice.name));
    }
}
