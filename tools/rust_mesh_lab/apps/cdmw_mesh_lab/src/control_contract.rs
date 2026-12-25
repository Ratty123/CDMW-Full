#![forbid(unsafe_code)]

use anyhow::{Context, Result, ensure};
use serde::Serialize;
use serde_json::{Map, Value, json};
use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

const RUST_SCHEMA: &str = "cdmw_rust_mesh_editor_control_contract_v2";

#[derive(Debug, Clone, Serialize)]
struct ContractRow<'a> {
    key: &'a str,
    surface: &'a str,
    disposition: &'a str,
    availability: &'a str,
    host_owned: bool,
    reason: &'a str,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RuntimeRouteKind {
    LocalTool,
    LocalPage,
    LocalState,
    /// One of the Preview settings every viewport shares (P4 V3).
    SharedSetting,
    UiAction,
    ShadowCommand,
    ShadowTopology,
    HostAction,
    PointerGesture,
    ReadOnlyState,
    /// A control kept visible but disabled on purpose. No row uses it since
    /// Material colours became editable; the contract keeps the check for one.
    #[allow(dead_code)]
    Unavailable,
    Unregistered,
}

impl RuntimeRouteKind {
    const fn label(self) -> &'static str {
        match self {
            Self::LocalTool => "local_tool",
            Self::LocalPage => "local_page",
            Self::LocalState => "local_state",
            Self::SharedSetting => "shared_preview_setting",
            Self::UiAction => "ui_action",
            Self::ShadowCommand => "typed_shadow_command",
            Self::ShadowTopology => "typed_shadow_topology",
            Self::HostAction => "host_action",
            Self::PointerGesture => "pointer_gesture",
            Self::ReadOnlyState => "read_only_state",
            Self::Unavailable => "deliberately_unavailable",
            Self::Unregistered => "unregistered",
        }
    }

    const fn dispatches(self) -> bool {
        !matches!(
            self,
            Self::ReadOnlyState | Self::Unavailable | Self::Unregistered
        )
    }
}

#[derive(Debug, Clone, Copy)]
struct RuntimeRoute {
    kind: RuntimeRouteKind,
    target: &'static str,
}

impl RuntimeRoute {
    const fn new(kind: RuntimeRouteKind, target: &'static str) -> Self {
        Self { kind, target }
    }

    fn source_binding_verified(self) -> bool {
        match self.kind {
            RuntimeRouteKind::LocalTool => {
                all_anchors_present(CDMW_UI_SOURCE, self.target)
                    && all_anchors_present(MAIN_SOURCE, self.target)
            }
            RuntimeRouteKind::LocalPage => {
                all_anchors_present(CDMW_UI_SOURCE, self.target)
                    && MAIN_SOURCE.contains("enum CdmwRailPage")
            }
            RuntimeRouteKind::SharedSetting => {
                CDMW_UI_SOURCE.contains(&format!("self.{}", self.target))
                    && CDMW_UI_SOURCE.contains("fn current_shared_preview_settings")
            }
            RuntimeRouteKind::LocalState => self.target.split('+').all(|target| {
                CDMW_UI_SOURCE.contains(&format!("self.{target}"))
                    || CDMW_UI_SOURCE.contains(&format!("&mut self.{target}"))
            }),
            RuntimeRouteKind::UiAction | RuntimeRouteKind::HostAction => {
                all_anchors_present(CDMW_UI_SOURCE, self.target)
                    && all_anchors_present(MAIN_SOURCE, self.target)
            }
            RuntimeRouteKind::ShadowCommand => {
                self.target
                    .split('+')
                    .all(|command| CDMW_UI_SOURCE.contains(&format!("command: \"{command}\"")))
                    && MAIN_SOURCE.contains("UiAction::CdmwCommand")
                    && MAIN_SOURCE.contains("submit_cdmw_command(command, arguments, label)")
            }
            RuntimeRouteKind::ShadowTopology => {
                self.target
                    .split('+')
                    .all(|action| CDMW_UI_SOURCE.contains(&format!("\"{action}\"")))
                    && MAIN_SOURCE.contains("UiAction::CdmwTopology")
                    && MAIN_SOURCE.contains("submit_cdmw_topology(action, label, params)")
            }
            RuntimeRouteKind::PointerGesture => {
                all_anchors_present(MAIN_SOURCE, self.target)
                    && CDMW_UI_SOURCE.contains("draw_cdmw_viewport(root_ui, Some(behind))")
            }
            RuntimeRouteKind::ReadOnlyState => all_anchors_present(CDMW_UI_SOURCE, self.target),
            RuntimeRouteKind::Unavailable => disabled_button_present(CDMW_UI_SOURCE, self.target),
            RuntimeRouteKind::Unregistered => false,
        }
    }
}

fn disabled_button_present(source: &str, label: &str) -> bool {
    let button = format!("Button::new(crate::localization::tr({label:?}))");
    source.match_indices(&button).any(|(offset, _)| {
        let prefix = source[..offset].trim_end();
        let Some(prefix) = prefix.strip_suffix(',') else {
            return false;
        };
        let Some(prefix) = prefix.trim_end().strip_suffix("false") else {
            return false;
        };
        prefix.trim_end().ends_with("add_enabled(")
    })
}

fn all_anchors_present(source: &str, anchors: &str) -> bool {
    anchors
        .split('+')
        .all(|anchor| !anchor.is_empty() && source.contains(anchor))
}

// These are the actual integrated UI and action-dispatch sources compiled into this
// executable. A contract route is not accepted merely because it was listed below:
// its concrete control/action/command anchor must also exist in the runtime source.
const CDMW_UI_SOURCE: &str = concat!(
    include_str!("cdmw_ui.rs"),
    "\n",
    include_str!("cdmw_ui/morph_authoring.rs"),
    "\n",
    include_str!("cdmw_ui/morph_body_controls.rs"),
    "\n",
    include_str!("cdmw_ui/morph_outfit_workflows.rs"),
    "\n",
    include_str!("cdmw_ui/morph_workflow.rs"),
    "\n",
    include_str!("cdmw_ui/blender_bridge.rs"),
    "\n",
    include_str!("cdmw_ui/top_menus.rs"),
    "\n",
    include_str!("cdmw_ui/inspector.rs"),
    "\n",
    include_str!("cdmw_ui/tool_strip.rs"),
    "\n",
    include_str!("cdmw_ui/morph_refit_extensions.rs"),
    "\n",
    include_str!("cdmw_ui/viewport_shading.rs"),
    "\n",
    include_str!("cdmw_history.rs"),
    "\n",
    include_str!("cdmw_islands.rs"),
    "\n",
    include_str!("cdmw_rig.rs"),
    "\n",
    include_str!("cdmw_cloth.rs"),
    "\n",
    include_str!("cdmw_jiggle.rs"),
    "\n",
    include_str!("cdmw_vertex_inspector.rs"),
    "\n",
    include_str!("cdmw_hair.rs"),
    "
",
    include_str!("cdmw_material_colours.rs"),
    "
",
    include_str!("cdmw_hair_host.rs"),
    "
",
    include_str!("cdmw_islands_host.rs"),
    "
",
    include_str!("cdmw_document_host.rs"),
    "
",
    include_str!("cdmw_overlays_host.rs"),
    "
",
    include_str!("cdmw_host_controls.rs")
);
const MAIN_SOURCE: &str = concat!(
    include_str!("main.rs"),
    include_str!("cdmw_islands.rs"),
    "\n",
    include_str!("cdmw_hair.rs"),
    "\n",
    include_str!("cdmw_hair_input.rs"),
    "\n",
    include_str!("cdmw_hair_geometry.rs"),
    "\n",
    include_str!("cdmw_hair_motion.rs"),
    "\n",
    include_str!("cdmw_jiggle.rs"),
    "
",
    include_str!("cdmw_host_controls.rs")
);

const PRODUCT_ROW_FIELDS: [&str; 14] = [
    "key",
    "surface",
    "owner",
    "route",
    "disposition",
    "availability",
    "reason",
    "evidence_category",
    "host_owned",
    "control_type",
    "control_name",
    "control_text",
    "currently_visible",
    "currently_enabled",
];

pub fn write_control_contract(path: &Path) -> Result<()> {
    let parent = path
        .parent()
        .context("control contract output has no parent directory")?;
    fs::create_dir_all(parent)?;
    let product_core_rows = parse_product_core_rows()?;
    let required_surfaces = [
        "session",
        "selection",
        "tools",
        "topology",
        "parts_layers",
        "morph_refit",
        "material_colour",
        "camera_display",
        "import_output_export",
        "exact_free_edit",
    ];
    let invalid_disabled_rows = product_core_rows
        .iter()
        .filter(|row| row.disposition == "deliberately_disabled" && row.reason.trim().is_empty())
        .map(|row| row.key)
        .collect::<Vec<_>>();
    let runtime_routes = product_core_rows
        .iter()
        .map(|row| runtime_route(row.key))
        .collect::<Vec<_>>();
    let missing_runtime_routes = product_core_rows
        .iter()
        .zip(&runtime_routes)
        .filter(|(_, route)| route.kind == RuntimeRouteKind::Unregistered)
        .map(|(row, _)| row.key)
        .collect::<Vec<_>>();
    let unverified_runtime_routes = product_core_rows
        .iter()
        .zip(&runtime_routes)
        .filter(|(_, route)| !route.source_binding_verified())
        .map(|(row, _)| row.key)
        .collect::<Vec<_>>();
    let compiled_anchor_rows = product_compiled_anchor_rows()?;
    let invalid_product_anchor_rows = compiled_anchor_rows
        .iter()
        .filter(|row| row.get("source_binding_verified").and_then(Value::as_bool) != Some(true))
        .filter_map(|row| row.get("key").and_then(Value::as_str))
        .collect::<Vec<_>>();
    let mut rows = product_core_report_rows(&product_core_rows, &runtime_routes);
    rows.extend(compiled_anchor_rows.iter().cloned());
    let keys = rows
        .iter()
        .filter_map(|row| row.get("key").and_then(Value::as_str))
        .collect::<BTreeSet<_>>();
    let surfaces = rows
        .iter()
        .filter_map(|row| row.get("surface").and_then(Value::as_str))
        .collect::<BTreeSet<_>>();
    let runtime_control_ids = rows
        .iter()
        .filter_map(|row| row.get("rust_control_id").and_then(Value::as_str))
        .collect::<BTreeSet<_>>();
    let missing_surfaces = required_surfaces
        .iter()
        .filter(|surface| !surfaces.contains(**surface))
        .copied()
        .collect::<Vec<_>>();
    let preview_contract = crate::cdmw_preview::control_contract();
    let preview_ok = preview_contract.get("ok").and_then(Value::as_bool) == Some(true);
    let ok = keys.len() == rows.len()
        && runtime_control_ids.len() == rows.len()
        && missing_surfaces.is_empty()
        && invalid_disabled_rows.is_empty()
        && missing_runtime_routes.is_empty()
        && unverified_runtime_routes.is_empty()
        && invalid_product_anchor_rows.is_empty()
        && preview_ok;
    let report = json!({
        "schema": RUST_SCHEMA,
        "renderer": "wgpu_d3d12_rust",
        "edit_backend": "cdmw_rust_mesh_0.1",
        "proof_class": "headless_rust_control_manifest",
        "visual_proof": false,
        "ok": ok,
        "row_count": rows.len(),
        "required_surfaces": required_surfaces,
        "missing_surfaces": missing_surfaces,
        "duplicate_keys": if keys.len() == rows.len() { Vec::<&str>::new() } else { vec!["duplicate"] },
        "duplicate_runtime_control_ids": if runtime_control_ids.len() == rows.len() { Vec::<&str>::new() } else { vec!["duplicate"] },
        "invalid_disabled_rows": invalid_disabled_rows,
        "missing_runtime_routes": missing_runtime_routes,
        "unverified_runtime_routes": unverified_runtime_routes,
        "invalid_product_anchor_rows": invalid_product_anchor_rows,
        "runtime_route_registry": "compiled_rust_integrated_ui_v2",
        "preview_contract": preview_contract,
        "new_item_ui": crate::new_item_ui::control_contract(),
        "rows": rows,
        "product_contract": {
            "fields": PRODUCT_ROW_FIELDS,
            "source": "compiled Rust UI and dispatch anchors",
            "require_unique_row_set": true
        }
    });
    fs::write(path, serde_json::to_vec_pretty(&report)?)?;
    Ok(())
}

fn product_compiled_anchor_rows() -> Result<Vec<Value>> {
    PRODUCT_COMPILED_ANCHOR_ROWS
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| {
            let mut values = line.splitn(4, '|');
            let key = values.next().unwrap_or_default();
            let surface = values.next().unwrap_or_default();
            let ui_anchor = values.next().unwrap_or_default();
            let main_anchor = values.next().unwrap_or_default();
            ensure!(
                !key.is_empty()
                    && !surface.is_empty()
                    && !ui_anchor.is_empty()
                    && !main_anchor.is_empty(),
                "invalid Rust product control row"
            );
            let verified = CDMW_UI_SOURCE.contains(ui_anchor) && MAIN_SOURCE.contains(main_anchor);
            Ok(json!({
                "key": key,
                "surface": surface,
                "owner": "rust",
                "route": format!("compiled_anchor:{main_anchor}"),
                "disposition": "executable",
                "availability": "session",
                "reason": "",
                "evidence_category": "compiled_rust_control_contract",
                "host_owned": false,
                "control_type": "RustIntegratedControl",
                "control_name": key,
                "control_text": "",
                "currently_visible": true,
                "currently_enabled": true,
                "rust_control_id": format!("rust.integrated.anchor.{key}"),
                "rust_route": format!("compiled_anchor:{main_anchor}"),
                "rust_route_kind": "compiled_anchor",
                "rust_route_target": main_anchor,
                "rust_runtime_dispatch": true,
                "source_binding_verified": verified,
                "rust_source_binding_verified": verified,
                "rust_implementation_basis": "compiled_runtime_binding_registry_v2",
                "rust_implemented": verified,
                "rust_state_feedback": ["enabled", "disabled", "selected", "hover", "pressed", "failure_reason"],
                "ui_anchor": ui_anchor,
                "dispatch_anchor": main_anchor,
            }))
        })
        .collect()
}

fn product_core_report_rows(
    rows: &[ContractRow<'static>],
    runtime_routes: &[RuntimeRoute],
) -> Vec<Value> {
    rows.iter()
        .zip(runtime_routes)
        .map(|(row, route)| {
            let mut value = json!({
                "key": row.key,
                "surface": row.surface,
                "owner": "rust",
                "route": format!("{}:{}", route.kind.label(), route.target),
                "disposition": row.disposition,
                "availability": row.availability,
                "reason": row.reason,
                "evidence_category": "compiled_rust_control_contract",
                "host_owned": row.host_owned,
                "control_type": "RustIntegratedControl",
                "control_name": row.key,
                "control_text": "",
                "currently_visible": true,
                "currently_enabled": row.disposition == "executable"
            })
            .as_object()
            .cloned()
            .expect("fallback row object");
            add_rust_proof(&mut value, row.key, *route);
            Value::Object(value)
        })
        .collect()
}

fn add_rust_proof(row: &mut Map<String, Value>, key: &str, route: RuntimeRoute) {
    let verified = route.source_binding_verified();
    row.insert(
        "rust_control_id".to_owned(),
        json!(format!("rust.integrated.{key}")),
    );
    row.insert(
        "rust_route".to_owned(),
        json!(format!("{}:{}", route.kind.label(), route.target)),
    );
    row.insert("rust_route_kind".to_owned(), json!(route.kind.label()));
    row.insert("rust_route_target".to_owned(), json!(route.target));
    row.insert(
        "rust_runtime_dispatch".to_owned(),
        json!(route.kind.dispatches()),
    );
    row.insert("rust_source_binding_verified".to_owned(), json!(verified));
    row.insert(
        "rust_implementation_basis".to_owned(),
        json!("compiled_runtime_binding_registry_v2"),
    );
    row.insert("rust_implemented".to_owned(), json!(verified));
    row.insert(
        "rust_state_feedback".to_owned(),
        json!([
            "enabled",
            "disabled",
            "selected",
            "hover",
            "pressed",
            "failure_reason"
        ]),
    );
}

fn runtime_route(key: &str) -> RuntimeRoute {
    use RuntimeRouteKind as Kind;

    let (kind, target) = match key {
        "tool.select" => (Kind::LocalTool, "ViewportTool::Select"),
        "tool.move" => (Kind::LocalTool, "ViewportTool::Move"),
        "tool.grab" => (Kind::LocalTool, "ViewportTool::Grab"),
        "tool.bend" => (Kind::LocalTool, "ViewportTool::Bend"),
        "tool.smooth" => (Kind::LocalTool, "ViewportTool::Smooth"),
        "tool.inflate" => (Kind::LocalTool, "ViewportTool::Inflate"),
        "tool.pinch" => (Kind::LocalTool, "ViewportTool::Pinch"),
        "page.topology" => (Kind::LocalPage, "CdmwRailPage::Topology"),
        "page.morph_refit" => (Kind::LocalPage, "CdmwRailPage::MorphRefit"),
        "session.clear_selection" => (Kind::UiAction, "UiAction::ClearSelection"),
        "session.select_all" => (
            Kind::UiAction,
            "UiAction::SelectAllVertices+UiAction::SelectAllEdges+UiAction::SelectAllFaces",
        ),
        "vertex.open" | "vertex.stage" => (Kind::LocalState, "vertex_inspector"),
        "vertex.inspect" => (Kind::ReadOnlyState, "draw_vertex_parameters_body"),
        "vertex.apply" => (Kind::ShadowCommand, "vertex_edit"),
        "session.invert" => (Kind::UiAction, "UiAction::InvertSelection"),
        "session.undo" => (Kind::UiAction, "UiAction::Undo"),
        "session.redo" => (Kind::UiAction, "UiAction::Redo"),
        "output.configure_free_edit" => (Kind::ShadowCommand, "configure_output_policy"),
        "output.export_free_edit" => (Kind::ShadowCommand, "export_free_edit"),
        "output.export_mesh" => (Kind::HostAction, "UiAction::ChooseCdmwExport"),
        "session.finish" => (Kind::HostAction, "UiAction::FinishCdmw"),
        "selection.target" => (Kind::LocalState, "selection_domain"),
        "selection.shape" => (Kind::LocalState, "selection_tool"),
        "selection.operation" => (Kind::LocalState, "selection_operation"),
        "selection.xray" => (Kind::LocalState, "selection_visible_only"),
        "selection.grow" => (Kind::UiAction, "UiAction::GrowSelection"),
        "selection.shrink" => (Kind::UiAction, "UiAction::ShrinkSelection"),
        "selection.create_part" => (Kind::ShadowTopology, "separate"),
        "transform.translate_step" => (Kind::LocalState, "transform_translate_step"),
        "transform.grab_radius" => (Kind::LocalState, "brush_radius"),
        "transform.nudge.-x" | "transform.nudge.+x" | "transform.nudge.-y"
        | "transform.nudge.+y" | "transform.nudge.-z" | "transform.nudge.+z" => {
            (Kind::UiAction, "UiAction::Nudge")
        }
        "brush.radius" => (Kind::LocalState, "brush_radius"),
        "brush.strength" => (Kind::LocalState, "brush_strength"),
        "brush.falloff" => (Kind::LocalState, "brush_falloff"),
        "topology.delete_selection" => (Kind::ShadowTopology, "delete"),
        "topology.duplicate_selection" => (Kind::ShadowTopology, "duplicate"),
        "topology.subdivide" => (Kind::ShadowTopology, "subdivide"),
        "topology.refine_smooth" => (Kind::ShadowTopology, "refine_smooth"),
        "topology.bridge" => (Kind::ShadowTopology, "bridge"),
        "topology.edge_split" => (Kind::ShadowTopology, "edge_split"),
        "topology.extrude" => (Kind::ShadowTopology, "extrude"),
        "topology.fill" => (Kind::ShadowTopology, "fill"),
        "topology.inset" => (Kind::ShadowTopology, "inset"),
        "topology.loop_cut" => (Kind::ShadowTopology, "loop_cut"),
        "topology.merge" => (Kind::ShadowTopology, "merge"),
        "topology.split" => (Kind::ShadowTopology, "split"),
        "topology.dissolve" => (Kind::ShadowTopology, "dissolve"),
        "topology.separate" => (Kind::ShadowTopology, "separate"),
        "topology.weld" => (Kind::ShadowTopology, "weld"),
        "parts.selection" | "parts.select_all" | "parts.select_none" | "parts.invert" => {
            (Kind::UiAction, "UiAction::SetPartSelection")
        }
        "parts.visibility" => (Kind::UiAction, "UiAction::SetPartVisibility"),
        "parts.duplicate" | "parts.delete" => (Kind::ShadowCommand, "topology"),
        "layers.list" => (Kind::ShadowCommand, "layer_activate"),
        "layers.copy" => (Kind::ShadowCommand, "layer_copy"),
        "layers.paste" => (Kind::ShadowCommand, "layer_paste"),
        "layers.rename" => (Kind::ShadowCommand, "layer_rename"),
        "layers.move_up" | "layers.move_down" => (Kind::ShadowCommand, "layer_move"),
        "layers.delete" => (Kind::ShadowCommand, "layer_delete"),
        "history.timeline" => (Kind::ReadOnlyState, "history_entries+history_cursor"),
        "morph.collapse" => (Kind::LocalPage, "CdmwRailPage::MorphRefit"),
        "morph.profile" => (Kind::ShadowCommand, "morph_activate"),
        "morph.create_profile" => (Kind::ShadowCommand, "morph_create"),
        "morph.edit_slider" => (Kind::LocalState, "cdmw_morph_definition_edit_id"),
        "morph.replace_slider_scope" => (Kind::LocalState, "cdmw_morph_replace_selection_on_edit"),
        "morph.update_slider" => (Kind::ShadowCommand, "morph_create"),
        "morph.delete_slider" => (Kind::ShadowCommand, "morph_delete_definition"),
        "morph.save_profile" => (Kind::ShadowCommand, "morph_save_profile"),
        "morph.delete_profile" => (Kind::ShadowCommand, "morph_delete_profile"),
        "morph.preset" => (Kind::ShadowCommand, "morph_apply_preset"),
        "morph.save_preset" => (Kind::ShadowCommand, "morph_save_preset"),
        "morph.delete_preset" => (Kind::ShadowCommand, "morph_delete_preset"),
        "refit.set_driver" => (Kind::ShadowCommand, "refit_set_driver"),
        "refit.use_loaded_body" => (Kind::ShadowCommand, "refit_set_driver"),
        "refit.bind_garment" => (Kind::ShadowCommand, "refit_bind"),
        "refit.clear" => (Kind::ShadowCommand, "refit_clear"),
        "refit.enabled" => (Kind::LocalState, "cdmw_refit_enabled"),
        "refit.mode" => (Kind::LocalState, "cdmw_refit_mode"),
        "refit.intensity" => (Kind::LocalState, "cdmw_refit_intensity"),
        "refit.clearance" => (Kind::LocalState, "cdmw_refit_clearance"),
        "refit.tightness" => (Kind::LocalState, "cdmw_refit_tightness"),
        "refit.skin_pull" => (Kind::LocalState, "cdmw_refit_skin_pull"),
        "refit.apply" => (Kind::ShadowCommand, "refit_configure"),
        "refit.apply_all" => (Kind::ShadowCommand, "refit_configure"),
        "refit.island_apply" | "refit.island_inherit" => {
            (Kind::ShadowCommand, "refit_island_configure")
        }
        "refit.fit_to_body" => (Kind::ShadowCommand, "refit_fit_to_body"),
        "refit.reference_body" => (Kind::LocalState, "cdmw_refit_use_reference_body"),
        "refit.body_weights" => (Kind::LocalState, "cdmw_refit_use_body_weights"),
        "refit.restore_shape_apply" => (Kind::ShadowCommand, "refit_restore_shape_apply"),
        "refit.restore_shape_cancel" => (Kind::ShadowCommand, "refit_restore_shape_cancel"),
        "morph.reset" => (Kind::ShadowCommand, "morph_reset"),
        "morph.bake" => (Kind::ShadowCommand, "morph_bake"),
        "display.mode" => (Kind::SharedSetting, "view_mode"),
        "display.overlay.wire_colour" => (Kind::LocalState, "overlay_wire_colour"),
        "display.overlay.vertex_colour" => (Kind::LocalState, "overlay_vertex_colour"),
        "display.overlay.selection_colour" => (Kind::LocalState, "overlay_selection_colour"),
        "display.overlay.live_selection_colour" => {
            (Kind::LocalState, "overlay_live_selection_colour")
        }
        "display.overlay.reset" => (
            Kind::LocalState,
            "overlay_wire_colour+overlay_vertex_colour+overlay_selection_colour+overlay_live_selection_colour",
        ),
        "display.overlay.wire_width" => (Kind::LocalState, "overlay_wire_width"),
        "display.overlay.vertex_size" => (Kind::LocalState, "overlay_vertex_size"),
        "display.background_colour" => (Kind::SharedSetting, "viewport_background_colour"),
        "display.grid_colour" => (Kind::LocalState, "viewport_grid_colour"),
        "display.colours.reset" => (
            Kind::LocalState,
            "viewport_background_colour+viewport_grid_colour",
        ),
        "display.lighting" => (Kind::SharedSetting, "lighting_preset"),
        "display.studio_look.environment" => (Kind::LocalState, "studio_look.environment"),
        "display.studio_look.wetness" => (Kind::LocalState, "studio_look.wetness"),
        "display.studio_look.exposure" => (Kind::LocalState, "studio_look.exposure"),
        "display.studio_look.light_rotation" => {
            (Kind::LocalState, "studio_look.env_rotation_degrees")
        }
        "display.studio_look.world_opacity" => (Kind::LocalState, "studio_look.world_opacity"),
        "display.studio_look.world_blur" => (Kind::LocalState, "studio_look.world_blur"),
        "display.studio_look.custom_hdri" => (Kind::LocalState, "custom_hdri_preview"),
        "display.studio_look.reset" => (Kind::LocalState, "studio_look"),
        "viewport.shading_popover" => (Kind::LocalState, "viewport_shading_hud"),
        "camera.front" | "camera.back" | "camera.top" | "camera.left" | "camera.right"
        | "camera.bottom" => (Kind::UiAction, "UiAction::StandardView"),
        "camera.yaw_minus_15" | "camera.yaw_plus_15" => (Kind::UiAction, "UiAction::OrbitYaw"),
        "camera.fit" => (Kind::UiAction, "UiAction::FrameAll"),
        "camera.orbit" => (Kind::UiAction, "UiAction::OrbitMode"),
        "viewport.pointer_surface" => (
            Kind::PointerGesture,
            "ViewportPointerEvent+capture_viewport_pointer_event",
        ),
        "material_colour.edit" => (Kind::ShadowCommand, "replacement_material_colours"),
        "import.open_package" => (Kind::HostAction, "UiAction::ChooseCdmwImportPackage"),
        "policy.exact_free_edit" => (Kind::ShadowCommand, "configure_output_policy"),
        _ => (Kind::Unregistered, ""),
    };
    RuntimeRoute::new(kind, target)
}

fn parse_product_core_rows() -> Result<Vec<ContractRow<'static>>> {
    PRODUCT_CORE_ROWS
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| {
            let mut values = line.splitn(6, '|');
            let key = values.next().unwrap_or_default();
            let surface = values.next().unwrap_or_default();
            let disposition = values.next().unwrap_or_default();
            let availability = values.next().unwrap_or_default();
            let host_owned = values.next().unwrap_or_default() == "true";
            let reason = values.next().unwrap_or_default();
            ensure!(
                !key.is_empty() && !surface.is_empty(),
                "invalid control contract row"
            );
            Ok(ContractRow {
                key,
                surface,
                disposition,
                availability,
                host_owned,
                reason,
            })
        })
        .collect()
}

// Rust-owned product controls. No external renderer contract is loaded to
// generate, compare, or validate this inventory.
const PRODUCT_CORE_ROWS: &str = r#"
vertex.open|vertex_parameters|executable|session|false|
vertex.stage|vertex_parameters|executable|session|false|
vertex.inspect|vertex_parameters|executable|session|true|
vertex.apply|vertex_parameters|executable|session|true|
tool.select|tools|executable|session|false|
tool.move|tools|executable|session|false|
tool.grab|tools|executable|session|false|
tool.bend|tools|executable|session|false|
tool.smooth|tools|executable|session|false|
tool.inflate|tools|executable|session|false|
tool.pinch|tools|executable|session|false|
page.topology|topology|executable|session|false|
page.morph_refit|morph_refit|executable|session|false|
session.clear_selection|session|executable|session|false|
session.select_all|session|executable|session|false|
session.invert|session|executable|session|false|
session.undo|session|executable|history|false|
session.redo|session|executable|history|false|
output.configure_free_edit|import_output_export|executable|session|false|
output.export_mesh|import_output_export|executable|session|true|
output.export_free_edit|import_output_export|deliberately_disabled|free_edit_only|false|Export is enabled only after a Free Edit OBJ destination is proven.
session.finish|session|executable|host_owned|true|
selection.target|selection|executable|session|false|
selection.shape|selection|executable|session|false|
selection.operation|selection|executable|session|false|
selection.xray|selection|executable|session|false|
selection.grow|selection|executable|session|false|
selection.shrink|selection|executable|session|false|
selection.create_part|selection|deliberately_disabled|free_edit_faces_only|false|Create Part is unavailable because the exact PAC writer cannot add a protected submesh record.
transform.translate_step|tools|executable|session|false|
transform.grab_radius|tools|executable|session|false|
transform.nudge.-x|tools|executable|session|false|
transform.nudge.+x|tools|executable|session|false|
transform.nudge.-y|tools|executable|session|false|
transform.nudge.+y|tools|executable|session|false|
transform.nudge.-z|tools|executable|session|false|
transform.nudge.+z|tools|executable|session|false|
brush.radius|tools|executable|session|false|
brush.strength|tools|executable|session|false|
brush.falloff|tools|executable|session|false|
topology.delete_selection|topology|executable|session|false|
topology.duplicate_selection|topology|deliberately_disabled|free_edit_only|false|Duplicate Selection is unavailable because the exact PAC writer cannot add protected geometry records.
topology.subdivide|topology|deliberately_disabled|free_edit_only|false|Subdivide is unavailable because derived PAC vertices cannot preserve protected bytes.
topology.refine_smooth|topology|deliberately_disabled|free_edit_only|false|Refine Smooth is unavailable because derived PAC vertices cannot preserve protected bytes.
topology.bridge|topology|deliberately_disabled|free_edit_only|false|Bridge has no exact protected-record writeback route.
topology.edge_split|topology|deliberately_disabled|free_edit_only|false|Edge Split has no exact protected-record writeback route.
topology.extrude|topology|deliberately_disabled|free_edit_only|false|Extrude has no exact protected-record writeback route.
topology.fill|topology|deliberately_disabled|free_edit_only|false|Fill has no exact protected-record writeback route.
topology.inset|topology|deliberately_disabled|free_edit_only|false|Inset has no exact protected-record writeback route.
topology.loop_cut|topology|deliberately_disabled|free_edit_only|false|Loop Cut derives vertices whose protected bytes cannot be derived.
topology.merge|topology|deliberately_disabled|free_edit_only|false|Merge has no exact protected-record writeback route.
topology.split|topology|deliberately_disabled|free_edit_only|false|Split has no exact protected-record writeback route.
topology.dissolve|topology|deliberately_disabled|free_edit_only|false|Dissolve has no exact protected-record writeback route.
topology.separate|topology|deliberately_disabled|free_edit_only|false|Separate has no exact protected-record writeback route.
topology.weld|topology|deliberately_disabled|free_edit_only|false|Weld has no exact protected-record writeback route.
parts.selection|parts_layers|executable|session|false|
parts.select_all|parts_layers|executable|session|false|
parts.select_none|parts_layers|executable|session|false|
parts.invert|parts_layers|executable|session|false|
parts.visibility|parts_layers|executable|viewport_only|false|
parts.duplicate|parts_layers|deliberately_disabled|free_edit_only|false|Duplicate Part is unavailable because the exact PAC writer cannot add a protected submesh record.
parts.delete|parts_layers|deliberately_disabled|free_edit_only|false|Delete Part is unavailable because the exact PAC writer cannot remove a protected submesh record.
layers.list|parts_layers|executable|session|false|
layers.copy|parts_layers|deliberately_disabled|free_edit_only|false|Copy is unavailable because copied geometry has no exact PAC writeback route.
layers.paste|parts_layers|deliberately_disabled|free_edit_only|false|Paste is unavailable because copied geometry has no exact PAC writeback route.
layers.rename|parts_layers|executable|non_base_layer|false|
layers.move_up|parts_layers|executable|non_base_layer|false|
layers.move_down|parts_layers|executable|non_base_layer|false|
layers.delete|parts_layers|deliberately_disabled|free_edit_non_base_layer|false|Layer Delete is unavailable because changed topology has no exact PAC writeback route.
history.timeline|session|executable|read_only_view|false|
morph.collapse|morph_refit|executable|session|false|
morph.profile|morph_refit|executable|session|false|
morph.create_profile|morph_refit|executable|session|false|
morph.edit_slider|morph_refit|executable|baked_active_profile|false|
morph.replace_slider_scope|morph_refit|executable|editing_slider_and_selection|false|
morph.update_slider|morph_refit|executable|editing_slider_baked|false|
morph.delete_slider|morph_refit|executable|baked_active_profile|false|
morph.save_profile|morph_refit|executable|active_profile|false|
morph.delete_profile|morph_refit|executable|active_profile|false|
morph.preset|morph_refit|executable|session|false|
morph.save_preset|morph_refit|executable|active_profile|false|
morph.delete_preset|morph_refit|executable|active_preset|false|
refit.set_driver|morph_refit|executable|part_selection|false|
refit.use_loaded_body|morph_refit|executable|baked_unbound_mesh|false|
refit.bind_garment|morph_refit|executable|driver_and_part_selection|false|
refit.clear|morph_refit|executable|session|false|
refit.enabled|morph_refit|executable|bound_garment|false|
refit.mode|morph_refit|executable|bound_garment|false|
refit.intensity|morph_refit|executable|bound_garment|false|
refit.clearance|morph_refit|executable|bound_garment|false|
refit.tightness|morph_refit|executable|bound_garment|false|
refit.skin_pull|morph_refit|executable|bound_garment|false|
refit.apply|morph_refit|executable|bound_garment|false|
refit.apply_all|morph_refit|executable|bound_garment|false|
refit.island_apply|morph_refit|executable|bound_garment|false|
refit.island_inherit|morph_refit|executable|bound_garment|false|
refit.fit_to_body|morph_refit|executable|bound_garment|false|
refit.reference_body|morph_refit|executable|bound_garment|false|
refit.body_weights|morph_refit|executable|bound_garment|false|
morph.reset|morph_refit|executable|active_profile|false|
morph.bake|morph_refit|executable|unbaked_change|false|
display.mode|camera_display|executable|session|false|
display.overlay.wire_colour|camera_display|executable|session|false|
display.overlay.vertex_colour|camera_display|executable|session|false|
display.overlay.selection_colour|camera_display|executable|session|false|
display.overlay.live_selection_colour|camera_display|executable|session|false|
display.overlay.reset|camera_display|executable|session|false|
display.overlay.wire_width|camera_display|executable|session|false|
display.overlay.vertex_size|camera_display|executable|session|false|
display.background_colour|camera_display|executable|session|false|
display.grid_colour|camera_display|executable|session|false|
display.colours.reset|camera_display|executable|session|false|
display.lighting|camera_display|executable|session|false|
display.studio_look.environment|camera_display|executable|session|false|
display.studio_look.wetness|camera_display|executable|session|false|
display.studio_look.exposure|camera_display|executable|session|false|
display.studio_look.light_rotation|camera_display|executable|session|false|
display.studio_look.world_opacity|camera_display|executable|session|false|
display.studio_look.world_blur|camera_display|executable|session|false|
display.studio_look.custom_hdri|camera_display|executable|session|false|
display.studio_look.reset|camera_display|executable|session|false|
viewport.shading_popover|camera_display|executable|session|false|
camera.front|camera_display|executable|session|false|
camera.back|camera_display|executable|session|false|
camera.top|camera_display|executable|session|false|
camera.left|camera_display|executable|session|false|
camera.right|camera_display|executable|session|false|
camera.bottom|camera_display|executable|session|false|
camera.yaw_minus_15|camera_display|executable|session|false|
camera.yaw_plus_15|camera_display|executable|session|false|
camera.fit|camera_display|executable|session|false|
camera.orbit|camera_display|executable|session|false|
viewport.pointer_surface|camera_display|executable|session|false|
material_colour.edit|material_colour|executable|session|false|
import.open_package|import_output_export|executable|host_owned|true|
policy.exact_free_edit|exact_free_edit|executable|session_policy|true|
"#;

// Product controls whose Rust UI and dispatcher anchors are verified directly.
// Create/Edit setup is owned by the shared Qt Hair Tools dialog; it is no
// longer a pair of controls in the Rust panel.
const PRODUCT_COMPILED_ANCHOR_ROWS: &str = r#"
hair.physics|hair|"Physics"|HairTool::Physics
hair.groom|hair|"Comb"|hair::groom
hair.bind|hair|"Prepare existing hair sections"|locks::prepare_existing
hair.root|hair|"Set root / group selected sections"|HairTool::Root
hair.rebind|hair|"Rebind to changed head"|Preparation::Rebind
hair.appearance|hair|"Apply to selected locks"|HairAction::Settings
hair.texture|hair|"Apply edited DDS…"|"hair_texture"
hair.motion|hair|"Motion"|sim.advance_test
hair.settle|hair|"Use settled shape"|.settled_state
hair.convert|hair|"Convert to ordinary mesh"|HairAction::Convert
hair.registration|hair|"Apply name"|HairAction::Registration
hair.host_control|hair|fn hair_host_control|HostEvent::EditorControl
tool.rotate|transform|CdmwRailPage::Rotate|ViewportTool::Rotate
tool.scale|transform|CdmwRailPage::Scale|ViewportTool::Scale
transform.numeric_rotate|transform|UiAction::RotateStep|UiAction::RotateStep
transform.numeric_scale|transform|UiAction::ScaleStep|UiAction::ScaleStep
sculpt.inflate_deflate|tools|-1.0..=1.0|SculptTool::Inflate
display.deformation_heatmap|camera_display|Persistent edit colours|deformation_heatmap_enabled
topology.extrude_axis|topology|cdmw_extrude_axis|cdmw_extrude_axis
page.cleanup|cleanup|CdmwRailPage::Cleanup|Cleanup,
cleanup.remove_doubles|cleanup|"remove_doubles"|UiAction::CdmwMeshAction
cleanup.delete_loose|cleanup|"delete_loose_vertices"|UiAction::CdmwMeshAction
cleanup.compact_orphans|cleanup|"compact_orphans"|UiAction::CdmwMeshAction
cleanup.fix_winding|cleanup|"fix_winding"|UiAction::CdmwMeshAction
cleanup.fill_holes|cleanup|"fill_holes"|UiAction::CdmwMeshAction
cleanup.mirror|cleanup|"mirror"|UiAction::CdmwMeshAction
page.normals|normals|CdmwRailPage::Normals|Normals,
normals.recalculate|normals|"recalculate_normals"|UiAction::CdmwMeshAction
normals.tangents|normals|"generate_tangents"|UiAction::CdmwMeshAction
normals.flip|normals|"flip_normals"|UiAction::CdmwMeshAction
normals.sharpen|normals|"sharpen_normals"|UiAction::CdmwMeshAction
normals.soften|normals|"soften_normals"|UiAction::CdmwMeshAction
normals.weighted|normals|"weighted_normals"|UiAction::CdmwMeshAction
normals.copy_source|normals|"copy_normals"|UiAction::CdmwMeshAction
page.uv|uv|CdmwRailPage::Uv|Uv,
page.cloth|cloth|CdmwRailPage::Cloth|Cloth,
cloth.apply|cloth|"Apply cloth settings"|UiAction::CdmwCommand
cloth.disable|cloth|"Disable cloth"|UiAction::CdmwCommand
cloth.restore|cloth|"Restore cloth"|UiAction::CdmwCommand
page.jiggle|jiggle|CdmwRailPage::Jiggle|Jiggle,
jiggle.regions|jiggle|"Show jiggle regions"|refresh_jiggle_regions
jiggle.disable|jiggle|"Disable jiggle"|UiAction::CdmwCommand
jiggle.restore|jiggle|"Restore original jiggle"|UiAction::CdmwCommand
jiggle.preview.play|jiggle|"Play preview"|start_jiggle_preview
jiggle.preview.pause|jiggle|"Pause preview"|preview.playing = false
jiggle.preview.resume|jiggle|"Resume preview"|preview.playing = true
jiggle.preview.reset|jiggle|"Reset preview"|publish_mesh_snapshot
jiggle.preview.motion|jiggle|"Up / down"|advance_jiggle_preview
jiggle.preview.compare|jiggle|"Current flags"|Comparison::
jiggle.preview.softness|jiggle|"Preview softness"|settings.softness
jiggle.preview.damping|jiggle|"Preview damping"|settings.damping
uv.transform|uv|"uv_transform"|UiAction::CdmwMeshAction
uv.auto_unwrap|uv|"auto_uv"|UiAction::CdmwMeshAction
uv.pixel_snap|uv|"snap_pixels"|UiAction::CdmwMeshAction
morph.generate_body_controls|morph_refit|command: "morph_generate_body_controls"|UiAction::CdmwCommand
morph.set_macro|morph_refit|command: "morph_set_macro"|UiAction::CdmwCommand
morph.reset_macros|morph_refit|command: "morph_reset_macros"|UiAction::CdmwCommand
morph.set_symmetry|morph_refit|command: "morph_set_symmetry"|UiAction::CdmwCommand
morph.set_side_value|morph_refit|command: "morph_set_side_value"|UiAction::CdmwCommand
morph.capture_baseline|morph_refit|command: "morph_capture_baseline"|UiAction::CdmwCommand
morph.cancel_baseline|morph_refit|command: "morph_cancel_baseline"|UiAction::CdmwCommand
morph.capture_authored|morph_refit|command: "morph_capture_authored"|UiAction::CdmwCommand
morph.begin_correction|morph_refit|command: "morph_begin_correction"|UiAction::CdmwCommand
morph.save_correction|morph_refit|command: "morph_save_correction"|UiAction::CdmwCommand
morph.cancel_correction|morph_refit|command: "morph_cancel_correction"|UiAction::CdmwCommand
morph.compare_corrections|morph_refit|command: "morph_set_corrections_enabled"|UiAction::CdmwCommand
morph.reset_correction|morph_refit|command: "morph_reset_correction"|UiAction::CdmwCommand
refit.save_setup|morph_refit|command: "morph_save_setup"|UiAction::CdmwCommand
refit.apply_setup|morph_refit|command: "morph_apply_setup"|UiAction::CdmwCommand
refit.vertex_influence|morph_refit|command: "morph_set_influence"|UiAction::CdmwCommand
refit.clear_influence|morph_refit|command: "morph_clear_influence"|UiAction::CdmwCommand
refit.driver_region|morph_refit|command: "morph_set_driver_region"|UiAction::CdmwCommand
refit.clear_driver_region|morph_refit|command: "morph_clear_driver_region"|UiAction::CdmwCommand
refit.rigid_component|morph_refit|"rigid_component"|cdmw_refit_mode
refit.load_recipe|morph_refit|ChooseCdmwRefitRecipe|morph_import_recipe
refit.save_recipe|morph_refit|ChooseCdmwRefitRecipe|morph_export_recipe
refit.restore_shape|morph_refit|ChooseCdmwRefitShape|refit_restore_shape_preview
refit.restore_shape_apply|morph_refit|command: "refit_restore_shape_apply"|UiAction::CdmwCommand
refit.restore_shape_cancel|morph_refit|command: "refit_restore_shape_cancel"|UiAction::CdmwCommand
morph.load_preset|morph_refit|ChooseCdmwMorphPreset|morph_import_preset
morph.export_preset|morph_refit|ChooseCdmwMorphPreset|morph_export_preset
refit.load_mesh|morph_refit|ChooseCdmwRefitMesh|refit_choose_archive
page.rig_weights|rig_weights|CdmwRailPage::RigWeights|RigWeights,
rig.select_bone|rig_weights|"rig_select_bone"|UiAction::CdmwCommand
rig.frame_bone|rig_weights|"Frame bone"|UiAction::FrameRigBone
rig.frame_influence|rig_weights|"Frame influence"|UiAction::FrameRigInfluence
rig.select_influence|rig_weights|"Select influenced vertices"|UiAction::SelectRigInfluence
rig.weight_colours|rig_weights|"Weight colours"|cdmw_rig::RigView
rig.search_bones|rig_weights|"Search bones"|cdmw_rig::RigView
rig.loaded_parts|rig_weights|"rig_loaded_parts"|UiAction::SetPartSelection
rig.adjust_weight|rig_weights|"rig_adjust_weight"|UiAction::CdmwCommand
rig.normalize_weights|rig_weights|"rig_normalize_weights"|UiAction::CdmwCommand
rig.transfer_weights|rig_weights|"rig_transfer_weights"|UiAction::CdmwCommand
rig.bone_filter|rig_weights|"Editable (In PAC Palette)"|cdmw_rig::RigView
rig.pick_bone|rig_weights|"Pick bones in viewport"|handle_rig_pick_pointer
rig.diagnostics|rig_weights|UiAction::SelectRigDiagnostic|UiAction::SelectRigDiagnostic
rig.weight_table|rig_weights|"rig_vertex_weight_table"|"rig_set_weight"
rig.set_weight|rig_weights|command: "rig_set_weight"|UiAction::CdmwCommand
rig.pose_preview|rig_weights|command: "rig_pose_preview"|UiAction::CdmwCommand
rig.pose_rotate|rig_weights|command: "rig_pose_set_rotation"|UiAction::CdmwCommand
rig.pose_reset|rig_weights|command: "rig_pose_reset"|UiAction::CdmwCommand
rig.pose_presets|rig_weights|command: "rig_pose_apply_preset"|UiAction::CdmwCommand
rig.pose_display|rig_weights|fn cdmw_rig_posed_snapshot|refresh_cdmw_rig_pose
rig.clip_load|rig_weights|UiAction::ChooseCdmwRigClip|choose_cdmw_rig_clip
rig.clip_from_archive|rig_weights|"Load clip from game archives"|"rig_clip_load"
rig.live_link_bind_pose|rig_weights|pose_off_pending|"rig_pose_preview"
rig.clip_playback|rig_weights|command: "rig_clip_playback"|UiAction::CdmwCommand
rig.clip_scrub|rig_weights|command: "rig_clip_scrub"|UiAction::CdmwCommand
rig.clip_step|rig_weights|"rig_clip_step"|UiAction::CdmwCommand
rig.clip_clear|rig_weights|command: "rig_clip_clear"|UiAction::CdmwCommand
rig.touch_up_brush|rig_weights|fn rig_brush_stroke|submit_rig_brush_stroke
rig.smooth_selected|rig_weights|"rig_smooth_weights"|UiAction::CdmwCommand
rig.flood|rig_weights|"Set / Flood"|"rig_set_weight"
rig.prune_tiny|rig_weights|"rig_prune_weights"|UiAction::CdmwCommand
rig.mirror|rig_weights|"rig_mirror_weights"|UiAction::CdmwCommand
rig.reference_transfer|rig_weights|command: "rig_transfer_reference_weights"|UiAction::CdmwCommand
rig.donor_from_archive|rig_weights|"Donor PAC from Game Archives..."|"Transfer weights from donor PAC"
rig.donor_file|rig_weights|UiAction::ChooseCdmwRigDonor|choose_cdmw_rig_donor
rig.paint_in_blender|rig_weights|"Paint Weights in Blender (Experimental)..."|UiAction::CdmwCommand
refit.pose_test_in_rig|morph_refit|UiAction::OpenRigPoseTest|UiAction::OpenRigPoseTest
topology.loop_cut_parameters|topology|cdmw_loop_cut_count|cdmw_loop_cut_count
topology.refine_parameters|topology|cdmw_refine_strength|cdmw_refine_strength
topology.weld_distance|topology|cdmw_weld_distance|cdmw_weld_distance
output.host_handoff|import_output_export|self.cdmw_finish_label()|UiAction::FinishCdmw
replacement.import|import_output_export|"replacement_choose"|UiAction::CdmwCommand
replacement.mapping|import_output_export|"replacement_apply"|UiAction::CdmwCommand
replacement.weights|import_output_export|"Transfer from Original"|UiAction::CdmwCommand
replacement.export_rig|import_output_export|ChooseCdmwRigExport|choose_cdmw_rig_export
replacement.inclusion|parts|"replacement_include"|UiAction::CdmwCommand
replacement.add_to_part|import_output_export|"add_to_part"|UiAction::CdmwCommand
replacement.new_parts|import_output_export|"new_parts"|UiAction::CdmwCommand
replacement.combine|parts|"replacement_combine"|UiAction::CdmwCommand
islands.selection|parts|"Mesh islands"|UiAction::SelectIsland
islands.visibility|parts|"View"|UiAction::SetIslandVisibility
islands.isolate|parts|"Isolate"|UiAction::IsolateIsland
islands.show_all|parts|"Show all islands"|UiAction::ShowAllIslands
islands.inclusion|parts|"replacement_islands"|UiAction::CdmwCommand
islands.host_control|parts|fn islands_host_control|HostEvent::EditorControl
history.host_control|session|fn document_host_control|HostEvent::EditorControl
display.host_overlays|camera_display|fn overlays_host_control|HostEvent::EditorControl
display.host_capture|camera_display|fn capture_host_control|HostEvent::EditorControl
replacement.fit|transform|"replacement_fit"|UiAction::CdmwCommand
replacement.reset|transform|"replacement_reset"|UiAction::CdmwCommand
replacement.preview|camera_display|"replacement_compare"|UiAction::CdmwCommand
blender_bridge.edit|import_output_export|"blender_bridge_edit"|UiAction::CdmwCommand
blender_bridge.install|import_output_export|"blender_bridge_install"|UiAction::CdmwCommand
blender_bridge.review|import_output_export|"blender_bridge_review"|UiAction::CdmwCommand
blender_bridge.apply|import_output_export|"blender_bridge_apply"|UiAction::CdmwCommand
blender_bridge.fast_apply|import_output_export|"blender_bridge_fast_apply"|UiAction::CdmwCommand
blender_bridge.state|import_output_export|fn apply_cdmw_blender_bridge_state|HostEvent::BlenderBridge
refit.cross_body_port|morph_refit|"Cross-Body Port…"|UiAction::CdmwCommand
refit.port_strict|morph_refit|"Refuse bones the body's skeleton lacks (recommended)"|UiAction::CdmwCommand
refit.port_clear|morph_refit|"Stop porting"|UiAction::CdmwCommand
refit.jiggle_transfer|morph_refit|"Apply jiggle transfer"|UiAction::CdmwCommand
refit.jiggle_history|morph_refit|("undo", "Undo", state_bool(jiggle, "can_undo"))|UiAction::CdmwCommand
refit.jiggle_preview|morph_refit|"Refresh preview"|UiAction::CdmwCommand
refit.body_hiding_tags|morph_refit|"Load shipped shrink tags"|UiAction::CdmwCommand
refit.body_hiding|morph_refit|"refit-shrink-tag"|UiAction::CdmwCommand
refit.body_hiding_custom|morph_refit|"Use custom rule"|UiAction::CdmwCommand
refit.body_hiding_clear|morph_refit|"Clear body hiding"|UiAction::CdmwCommand
refit.batch_add|morph_refit|"Add outfit…"|UiAction::CdmwCommand
refit.batch_start|morph_refit|"Start batch"|UiAction::CdmwCommand
refit.batch_cancel|morph_refit|"Cancel batch"|UiAction::CdmwCommand
refit.batch_show_flagged|morph_refit|"show_flagged"|UiAction::CdmwCommand
refit.batch_state|morph_refit|fn draw_cdmw_refit_batch|HostEvent::RefitBatch
jiggle.refit_transfer|jiggle|fn draw_refit_jiggle_transfer_view|approximate_only
"#;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn disabled_control_binding_ignores_layout_but_requires_false_and_the_label() {
        let inline =
            "ui.add_enabled(false, Button::new(crate::localization::tr(\"Material Colour\")))";
        let formatted = "ui.add_enabled(\n false,\n Button::new(crate::localization::tr(\"Material Colour\")),\n)";
        assert!(disabled_button_present(inline, "Material Colour"));
        assert!(disabled_button_present(formatted, "Material Colour"));
        assert!(!disabled_button_present(
            &formatted.replace("false", "true"),
            "Material Colour"
        ));
        assert!(!disabled_button_present(formatted, "Other control"));
    }

    #[test]
    fn rust_product_core_has_unique_rows_and_required_disabled_reasons() {
        let rows = parse_product_core_rows().expect("rows");
        assert!(rows.len() >= 100);
        assert_eq!(
            rows.iter()
                .map(|row| row.key)
                .collect::<BTreeSet<_>>()
                .len(),
            rows.len()
        );
        assert!(
            rows.iter()
                .filter(|row| row.disposition == "deliberately_disabled")
                .all(|row| !row.reason.is_empty())
        );
    }

    #[test]
    fn every_live_row_has_a_source_backed_concrete_runtime_route() {
        let rows = parse_product_core_rows().expect("rows");
        for row in rows {
            let route = runtime_route(row.key);
            assert_ne!(
                route.kind,
                RuntimeRouteKind::Unregistered,
                "{} has no runtime route",
                row.key
            );
            assert!(!route.target.is_empty(), "{} has an empty route", row.key);
            assert!(
                route.source_binding_verified(),
                "{} route {}:{} is not bound in the compiled integrated UI/dispatcher",
                row.key,
                route.kind.label(),
                route.target
            );
            if row.disposition == "executable" {
                assert_ne!(
                    route.kind,
                    RuntimeRouteKind::Unavailable,
                    "{} is executable but unavailable in Rust",
                    row.key
                );
            }
        }
    }

    #[test]
    fn only_permanently_unavailable_rows_lack_a_runtime_dispatch() {
        let rows = parse_product_core_rows().expect("rows");
        let unavailable = rows
            .iter()
            .filter(|row| runtime_route(row.key).kind == RuntimeRouteKind::Unavailable)
            .map(|row| row.key)
            .collect::<BTreeSet<_>>();
        assert!(unavailable.is_empty(), "{unavailable:?}");

        for row in rows {
            let route = runtime_route(row.key);
            if !unavailable.contains(row.key) && route.kind != RuntimeRouteKind::ReadOnlyState {
                assert!(route.kind.dispatches(), "{} must dispatch", row.key);
            }
        }
    }

    #[test]
    fn product_compiled_anchor_rows_are_source_bound() {
        let rows = product_compiled_anchor_rows().expect("Rust product anchor rows");
        assert!(rows.len() >= 30);
        let keys = rows
            .iter()
            .filter_map(|row| row.get("key").and_then(Value::as_str))
            .collect::<BTreeSet<_>>();
        assert_eq!(keys.len(), rows.len());
        assert!(keys.contains("tool.rotate"));
        assert!(keys.contains("cleanup.remove_doubles"));
        assert!(keys.contains("normals.weighted"));
        assert!(keys.contains("uv.auto_unwrap"));
        assert!(keys.contains("rig.transfer_weights"));
        assert!(keys.contains("morph.generate_body_controls"));
        assert!(keys.contains("morph.set_macro"));
        assert!(keys.contains("morph.reset_macros"));
        assert!(keys.contains("morph.set_symmetry"));
        assert!(keys.contains("morph.set_side_value"));
        assert!(keys.contains("morph.compare_corrections"));
        assert!(keys.contains("morph.reset_correction"));
        assert!(keys.contains("refit.save_setup"));
        assert!(keys.contains("refit.apply_setup"));
        assert!(keys.contains("hair.host_control"));
        assert!(keys.contains("islands.host_control"));
        assert!(keys.contains("history.host_control"));
        assert!(keys.contains("display.host_overlays"));
        assert!(keys.contains("display.host_capture"));
        assert!(rows.iter().all(|row| {
            row.get("source_binding_verified").and_then(Value::as_bool) == Some(true)
        }));
    }
}
