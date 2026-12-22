//! Cloth paint: mark which vertices of an imported model swing as cloth, and cloth pins:
//! mark where newly built cloth guides are held.
//!
//! The host owns the values (the per-vertex `cloth_paint` and `cloth_pin` attributes, with
//! Undo). This view only shows them on the shared weight overlay and sends explicit
//! selections. Game models paint pins only; imported models paint both.

use super::*;
use crate::cdmw_ui::{
    CdmwMenuRow, CdmwPanelCard, cdmw_panel_tools, state_bool, state_str, state_u64,
};

/// Viewport brush that paints each finished stroke straight away.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum ClothBrush {
    Paint,
    Erase,
    Pin,
    Unpin,
}

pub(super) struct ClothPaintView {
    /// Cloth amount the brush and Paint selection apply, 0 (bones) to 1 (cloth).
    pub amount: f64,
    pub brush: Option<ClothBrush>,
    pub show: bool,
    pub supported: bool,
    /// Pins can be painted (imported models and game models alike).
    pub pins_supported: bool,
    pub reason: String,
    pub painted: u64,
    pub pinned: u64,
    weights: HashMap<(u32, u32), f32>,
    pins: HashSet<(u32, u32)>,
    state: Value,
    overlay_key: Option<(u64, u64)>,
    visible: Option<HashSet<u32>>,
    pub positions: Vec<[f32; 3]>,
    pub colours: Vec<[f32; 4]>,
    /// The shared overlay currently shows this view's colours.
    pub uploaded: bool,
}

impl Default for ClothPaintView {
    fn default() -> Self {
        Self {
            amount: 1.0,
            brush: None,
            show: true,
            supported: false,
            pins_supported: false,
            reason: String::new(),
            painted: 0,
            pinned: 0,
            weights: HashMap::new(),
            pins: HashSet::new(),
            state: Value::Null,
            overlay_key: None,
            visible: None,
            positions: Vec::new(),
            colours: Vec::new(),
            uploaded: false,
        }
    }
}

impl ClothPaintView {
    pub fn update(&mut self, state: &Value) {
        let paint = state.get("cloth_paint").unwrap_or(&Value::Null);
        if &self.state == paint {
            return;
        }
        self.state = paint.clone();
        self.overlay_key = None;
        self.supported = state_bool(paint, "supported");
        self.reason = state_str(paint, "reason").unwrap_or("").to_owned();
        self.painted = state_u64(paint, "painted_vertex_count");
        self.weights = parse_paint(paint).unwrap_or_default();
        self.pins_supported = state_bool(paint, "pins_supported");
        self.pinned = state_u64(paint, "pinned_vertex_count");
        self.pins = parse_pins(paint).unwrap_or_default();
    }

    pub fn prepare(&mut self, mesh: &WorkingMesh, visible: Option<HashSet<u32>>) {
        let key = (mesh.geometry_revision, mesh.topology_generation);
        if self.overlay_key == Some(key) && self.visible == visible && self.uploaded {
            return;
        }
        self.positions.clear();
        self.colours.clear();
        for (_, face) in mesh.faces() {
            if visible
                .as_ref()
                .is_some_and(|shown| !shown.contains(&face.submesh))
            {
                continue;
            }
            let vertices = face.vertices.map(|handle| mesh.vertex(handle));
            let [Some(a), Some(b), Some(c)] = vertices else {
                continue;
            };
            for vertex in [a, b, c] {
                let (value, pinned) = match vertex.provenance {
                    Provenance::Source { submesh, element } => (
                        self.weights
                            .get(&(submesh, element))
                            .copied()
                            .unwrap_or(0.0),
                        self.pins.contains(&(submesh, element)),
                    ),
                    Provenance::Generated { .. } => (0.0, false),
                };
                self.positions.push(vertex.position);
                self.colours.push(if pinned {
                    PIN_COLOUR
                } else {
                    paint_colour(value)
                });
            }
        }
        self.overlay_key = Some(key);
        self.visible = visible;
        self.uploaded = false;
    }
}

/// Painted rows only: `{"parts": [{"submesh_index", "values": [[vertex, value]]}]}`.
fn parse_paint(value: &Value) -> Option<HashMap<(u32, u32), f32>> {
    let count = usize::try_from(value["painted_vertex_count"].as_u64()?).ok()?;
    if count > 262_144 {
        return None;
    }
    let mut result = HashMap::with_capacity(count);
    for part in value["parts"].as_array()? {
        let submesh = u32::try_from(part["submesh_index"].as_u64()?).ok()?;
        for row in part["values"].as_array()? {
            let row = row.as_array()?;
            if row.len() != 2 {
                return None;
            }
            let vertex = u32::try_from(row[0].as_u64()?).ok()?;
            let amount = row[1].as_f64()? as f32;
            if !amount.is_finite()
                || amount <= 0.0
                || amount > 1.0
                || result.insert((submesh, vertex), amount).is_some()
            {
                return None;
            }
        }
    }
    (result.len() == count).then_some(result)
}

/// Pinned vertices: `{"pin_parts": [{"submesh_index", "vertices": [vertex]}]}`.
fn parse_pins(value: &Value) -> Option<HashSet<(u32, u32)>> {
    let count = usize::try_from(value["pinned_vertex_count"].as_u64().unwrap_or(0)).ok()?;
    if count > 262_144 {
        return None;
    }
    let mut result = HashSet::with_capacity(count);
    for part in value["pin_parts"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or(&[])
    {
        let submesh = u32::try_from(part["submesh_index"].as_u64()?).ok()?;
        for vertex in part["vertices"].as_array()? {
            let vertex = u32::try_from(vertex.as_u64()?).ok()?;
            if !result.insert((submesh, vertex)) {
                return None;
            }
        }
    }
    (result.len() == count).then_some(result)
}

/// Pins stand out from every paint value.
const PIN_COLOUR: [f32; 4] = [0.93, 0.22, 0.62, 0.92];

/// Unpainted vertices stay dark; cloth shows from teal to warm gold.
fn paint_colour(value: f32) -> [f32; 4] {
    let stops = [[0.10, 0.16, 0.24], [0.10, 0.68, 0.76], [1.0, 0.72, 0.18]];
    let t = value.clamp(0.0, 1.0) * 2.0;
    let start = usize::from(t > 1.0);
    let fraction = t - start as f32;
    let rgb: [f32; 3] = std::array::from_fn(|i| {
        stops[start][i] * (1.0 - fraction) + stops[start + 1][i] * fraction
    });
    [rgb[0], rgb[1], rgb[2], 0.86]
}

impl LabApplication {
    /// True while the Cloth page shows paint on the shared weight overlay.
    pub(super) fn cloth_paint_overlay_active(&self) -> bool {
        self.cdmw_rail_page == Some(CdmwRailPage::Cloth)
            && (self.cdmw_cloth_paint.supported
                || (self.cdmw_cloth_paint.pins_supported
                    && (self.cdmw_cloth_paint.pinned > 0 || self.cdmw_cloth_paint.brush.is_some())))
            && self.cdmw_cloth_paint.show
    }

    fn cloth_brush_ready(&self) -> bool {
        self.cdmw_rail_page == Some(CdmwRailPage::Cloth)
            && self.viewport_tool == ViewportTool::Select
            && self.selection_tool == SelectionTool::Brush
    }

    /// The value a finished brush stroke paints, while the cloth brush is in use.
    pub(super) fn cloth_brush_value(&self) -> Option<f64> {
        let value = match self.cdmw_cloth_paint.brush? {
            ClothBrush::Paint => self.cdmw_cloth_paint.amount,
            ClothBrush::Erase => 0.0,
            ClothBrush::Pin | ClothBrush::Unpin => return None,
        };
        (self.cdmw_cloth_paint.supported && self.cloth_brush_ready()).then_some(value)
    }

    /// Whether a finished pin-brush stroke pins (true) or unpins (false).
    pub(super) fn cloth_pin_brush_value(&self) -> Option<bool> {
        let pinned = match self.cdmw_cloth_paint.brush? {
            ClothBrush::Pin => true,
            ClothBrush::Unpin => false,
            ClothBrush::Paint | ClothBrush::Erase => return None,
        };
        (self.cdmw_cloth_paint.pins_supported && self.cloth_brush_ready()).then_some(pinned)
    }

    pub(super) fn submit_cloth_pin_stroke(&mut self, pinned: bool) {
        let label = if pinned { "Pin cloth" } else { "Unpin cloth" };
        self.submit_cdmw_command("cloth_pin_set", json!({"value": pinned}), label);
    }

    /// Paint the vertices of the stroke just committed (the current selection).
    pub(super) fn submit_cloth_brush_stroke(&mut self, value: f64) {
        let label = if value > 0.0 {
            "Paint cloth"
        } else {
            "Erase cloth"
        };
        self.submit_cdmw_command("cloth_paint_set", json!({"value": value}), label);
    }

    pub(super) fn set_cloth_brush(&mut self, brush: Option<ClothBrush>) {
        self.cdmw_cloth_paint.brush = brush;
        if brush.is_some() {
            self.disarm_cdmw_pbr_paint();
            self.cancel_active_gesture("Cloth brush selected");
            self.viewport_tool = ViewportTool::Select;
            self.selection_tool = SelectionTool::Brush;
            self.selection_domain = SelectionDomain::Vertex;
            self.cdmw_orbit_mode = false;
            self.cdmw_cloth_paint.show = true;
        }
    }

    pub(super) fn draw_cdmw_cloth_paint(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let view = &self.cdmw_cloth_paint;
        if !view.supported && !view.pins_supported {
            // An open set: pins hold guides, and those are made in one file on its own.
            if !view.reason.is_empty() {
                CdmwPanelCard::new("Cloth pins")
                    .closed()
                    .refused(Some(crate::localization::tr(&view.reason)))
                    .show(ui, |_| {});
            }
            return;
        }
        // Another tool, or another selection mode, ends the cloth brush.
        let brushing = self.viewport_tool == ViewportTool::Select
            && self.selection_tool == SelectionTool::Brush;
        let paints = matches!(view.brush, Some(ClothBrush::Paint | ClothBrush::Erase));
        if !brushing || (paints && !view.supported) {
            self.cdmw_cloth_paint.brush = None;
        }
        let can_paint = !self.cdmw_busy() && state_bool(&self.cdmw_state, "authoring_enabled");
        if self.cdmw_cloth_paint.supported {
            let painted = self.cdmw_cloth_paint.painted;
            CdmwPanelCard::new("Cloth paint")
                .tag((painted > 0).then(|| painted.to_string()))
                .hint(crate::localization::tr("Cloth paint (experimental)"))
                .hint(crate::localization::tr(format!(
                    "{painted} painted vertices"
                )))
                .show(ui, |ui| {
                    self.draw_cloth_paint_controls(ui, actions, can_paint)
                });
        }
        // Without paint, pins are for Create cloth guides.
        let (tip, open) = if self.cdmw_cloth_paint.supported {
            (
                "Pins hold the cloth guides Create New Item builds from this paint. Painted areas also hang from where they meet unpainted vertices.",
                true,
            )
        } else {
            (
                "Pins hold the guides Create cloth guides builds: pinned guides follow the bones and the rest swing from them.",
                false,
            )
        };
        let pinned = self.cdmw_cloth_paint.pinned;
        let card = CdmwPanelCard::new("Cloth pins")
            .tag((pinned > 0).then(|| pinned.to_string()))
            .hint(crate::localization::tr(tip))
            .hint(crate::localization::tr(format!("{pinned} pinned vertices")));
        let card = if open { card } else { card.closed() };
        card.show(ui, |ui| {
            self.draw_cloth_pin_controls(ui, actions, can_paint)
        });
    }

    /// Two brushes side by side, and their size while one of them is on.
    fn draw_cloth_brushes(
        &mut self,
        ui: &mut egui::Ui,
        can_paint: bool,
        brushes: [(ClothBrush, &str, &str); 2],
    ) {
        let current = self.cdmw_cloth_paint.brush;
        let rows = brushes
            .iter()
            .map(|(kind, label, _)| {
                CdmwMenuRow::new(label, can_paint).selected(current == Some(*kind))
            })
            .collect();
        let responses = cdmw_panel_tools(ui, brushes[0].1, |ui, tools| tools.line(ui, rows));
        for (response, (kind, _, tip)) in responses.into_iter().zip(brushes) {
            if response
                .on_hover_text(crate::localization::tr(tip))
                .clicked()
            {
                self.set_cloth_brush((current != Some(kind)).then_some(kind));
            }
        }
        if brushes
            .iter()
            .any(|(kind, ..)| self.cdmw_cloth_paint.brush == Some(*kind))
        {
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                    .text(crate::localization::tr("Brush size px")),
            );
        }
    }

    fn draw_cloth_paint_controls(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        can_paint: bool,
    ) {
        self.draw_cloth_brushes(
            ui,
            can_paint,
            [
                (
                    ClothBrush::Paint,
                    "Paint cloth",
                    "Paint cloth by dragging over the model. Painted areas swing with the template's cloth.",
                ),
                (
                    ClothBrush::Erase,
                    "Erase cloth",
                    "Drag over the model to return painted areas to the bones.",
                ),
            ],
        );
        ui.add(
            crate::cdmw_ui::numeric::slider(&mut self.cdmw_cloth_paint.amount, 0.0..=1.0)
                .text(crate::localization::tr("Cloth amount")),
        )
        .on_hover_text(crate::localization::tr(
            "0 follows the bones only, 1 swings fully with the cloth. Use lower values near seams and waistbands.",
        ));
        // Paint what is already selected (vertices, or whole Parts from the Parts list).
        let selected = self.selected_counts().vertices > 0;
        let amount = self.cdmw_cloth_paint.amount;
        let painted = self.cdmw_cloth_paint.painted > 0;
        let mut rows = vec![
            (
                "Paint whole model",
                can_paint,
                "Paint every vertex with the cloth amount above, for a garment that moves as cloth all over.",
                json!({"value": amount, "whole_model": true}),
                "Paint cloth",
            ),
            (
                "Clear whole model",
                can_paint && painted,
                "Return every vertex to the bones.",
                json!({"value": 0.0, "whole_model": true}),
                "Clear cloth paint",
            ),
        ];
        if self.cdmw_cloth_paint.brush.is_none() && selected {
            rows.extend([
                (
                    "Paint selection",
                    can_paint,
                    "",
                    json!({"value": amount}),
                    "Paint cloth",
                ),
                (
                    "Clear selection",
                    can_paint,
                    "Return the selected vertices to the bones.",
                    json!({"value": 0.0}),
                    "Clear cloth paint",
                ),
            ]);
        }
        cdmw_panel_tools(ui, "cloth-paint", |ui, tools| {
            for (name, enabled, tip, arguments, label) in rows {
                let mut response = tools.row(ui, CdmwMenuRow::new(name, enabled));
                if !tip.is_empty() {
                    response = response.on_hover_text(crate::localization::tr(tip));
                }
                if response.clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "cloth_paint_set",
                        arguments,
                        label,
                    });
                }
            }
        });
        ui.checkbox(
            &mut self.cdmw_cloth_paint.show,
            crate::localization::tr("Show cloth paint"),
        );
        if !self.cdmw_cloth_paint.reason.is_empty() {
            ui.small(crate::localization::tr(&self.cdmw_cloth_paint.reason));
        }
    }

    fn draw_cloth_pin_controls(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        can_paint: bool,
    ) {
        self.draw_cloth_brushes(
            ui,
            can_paint,
            [
                (
                    ClothBrush::Pin,
                    "Pin brush",
                    "Drag over the model to pin cloth where it attaches.",
                ),
                (
                    ClothBrush::Unpin,
                    "Unpin brush",
                    "Drag over the model to remove pins.",
                ),
            ],
        );
        let selected = self
            .mesh
            .as_ref()
            .is_some_and(|mesh| !mesh.selection.vertices.is_empty());
        cdmw_panel_tools(ui, "cloth-pins", |ui, tools| {
            if self.cdmw_cloth_paint.brush.is_none() && selected {
                let choices = [
                    ("Pin selection", true, "Pin cloth"),
                    ("Unpin selection", false, "Unpin cloth"),
                ];
                let rows = choices
                    .iter()
                    .map(|(name, ..)| CdmwMenuRow::new(name, can_paint))
                    .collect();
                for (response, (_, value, label)) in tools.line(ui, rows).into_iter().zip(choices) {
                    if response.clicked() {
                        actions.push(UiAction::CdmwCommand {
                            command: "cloth_pin_set",
                            arguments: json!({"value": value}),
                            label,
                        });
                    }
                }
            }
            let clear = CdmwMenuRow::new(
                "Clear all pins",
                can_paint && self.cdmw_cloth_paint.pinned > 0,
            );
            if tools.row(ui, clear).clicked() {
                actions.push(UiAction::CdmwCommand {
                    command: "cloth_pin_set",
                    arguments: json!({"value": false, "whole_model": true}),
                    label: "Clear cloth pins",
                });
            }
        });
        if !self.cdmw_cloth_paint.supported {
            ui.checkbox(
                &mut self.cdmw_cloth_paint.show,
                crate::localization::tr("Show cloth pins"),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paint_rows_reject_duplicates_out_of_range_and_wrong_counts() {
        let good = json!({"painted_vertex_count": 2, "parts": [
            {"submesh_index": 0, "values": [[1, 0.5], [3, 1.0]]}]});
        assert_eq!(parse_paint(&good).unwrap().len(), 2);
        let mut duplicate = good.clone();
        duplicate["parts"][0]["values"][1][0] = json!(1);
        assert!(parse_paint(&duplicate).is_none());
        let mut over = good.clone();
        over["parts"][0]["values"][0][1] = json!(1.5);
        assert!(parse_paint(&over).is_none());
        let mut count = good.clone();
        count["painted_vertex_count"] = json!(3);
        assert!(parse_paint(&count).is_none());
    }

    #[test]
    fn pin_rows_reject_duplicates_and_wrong_counts() {
        let good = json!({"pinned_vertex_count": 2, "pin_parts": [{"submesh_index": 1, "vertices": [4, 7]}]});
        assert_eq!(parse_pins(&good).unwrap(), HashSet::from([(1, 4), (1, 7)]));
        let mut duplicate = good.clone();
        duplicate["pin_parts"][0]["vertices"][1] = json!(4);
        assert!(parse_pins(&duplicate).is_none());
        let mut count = good.clone();
        count["pinned_vertex_count"] = json!(1);
        assert!(parse_pins(&count).is_none());
        assert_eq!(parse_pins(&json!({})).unwrap().len(), 0);
    }

    #[test]
    fn update_follows_support_and_resets_on_new_state() {
        let mut view = ClothPaintView::default();
        view.update(
            &json!({"cloth_paint": {"supported": true, "painted_vertex_count": 1,
            "parts": [{"submesh_index": 2, "values": [[0, 1.0]]}]}}),
        );
        assert!(view.supported && view.painted == 1 && view.weights.len() == 1);
        view.update(&json!({"cloth_paint": {"supported": false, "reason": "Game model"}}));
        assert!(!view.supported && view.weights.is_empty() && view.reason == "Game model");
    }
}
