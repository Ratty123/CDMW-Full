//! The tool panels are columns of cards. Each says at its heading what is in it,
//! folds away when it is not needed, and is grey while it cannot be used.

use super::side_panel_widths::{LANGUAGES, assert_text_not_clipped, language};
use super::*;

const WHY: &str = "Open one piece on its own for this. A set opened together offers Material colours, Glow, Include, Cloth amount and Jiggle amount.";

/// The panels, and the cards that start closed in each while `one_piece` is open.
const CLOSED: [(&str, &[&str]); 3] = [
    (
        "Rig & Weights",
        &[
            "Vertex weights",
            "Copy weights",
            "Check weights",
            "Pose test",
        ],
    ),
    (
        "Cloth",
        &[
            "Detected physics",
            "Cloth preview settings",
            "Physics profile",
            // Not a card: editing a profile needs its variant.
            "Default variant",
            "Edit profile for mod",
            "Collision and attachment overrides",
            "Cloth pins",
            "Create cloth guides",
            "Weapon colliders",
            "Collision sources",
            "Collision shapes",
        ],
    ),
    ("Jiggle", &["Bone solver settings"]),
];

fn card_ui(theme: &Value) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    // Tall enough for every card at once, so nothing scrolls out of sight.
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1600.0, 7000.0));
    ui.application.apply_cdmw_theme_payload(theme);
    // A card opens at once, so the next one is where it will stay.
    ui.application
        .egui_context
        .all_styles_mut(|style| style.animation_time = 0.0);
    ui.application.source_label = "character/model/character_body.pac".to_owned();
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![0])]);
    ui.application.cdmw_pending_request = None;
    Ok(ui)
}

/// The host's state for one skinned piece with cloth, jiggle and a loaded clip.
fn one_piece(ui: &mut HeadlessUi) {
    let state = &mut ui.application.cdmw_state;
    state["authoring_enabled"] = json!(true);
    state["skeleton"] = json!({
        "available": true, "skinned": true, "weighted_vertex_count": 3,
        "source_weights_available": true, "skeleton_source": "character/rig/character.pab",
        "selected_bone_index": 0,
        "weight_edit_capability": {"enabled": true, "reason": "", "palette_size": 2, "eligible_submesh_indices": [0]},
        "bones": [
            {"index": 0, "name": "Root", "parent_index": -1, "position": [0.0, 0.0, 0.0], "in_palette": true, "palette_slot": 0, "influence_count": 3},
            {"index": 1, "name": "Spine", "parent_index": 0, "position": [0.5, 0.5, 0.0], "in_palette": true, "palette_slot": 1, "influence_count": 0}],
        "parts": [
            {"index": 0, "name": "Body", "vertex_count": 3, "weighted_vertex_count": 3, "skinned": true},
            {"index": 1, "name": "Cape", "vertex_count": 3, "weighted_vertex_count": 3, "skinned": true}],
        "selected_vertex_weights": [{"submesh_index": 0, "vertex_index": 1, "influences": [[0, 0.75], [1, 0.25]],
            "influences_resolved": true, "influence_slots": [[0, 0.75], [1, 0.25]], "influence_labels": [],
            "selected_bone_weight": 0.75, "total_weight": 1.0, "invalid": false, "capacity": 4}]
    });
    state["rig_influence"] = json!({"bone_index": 0, "available": true, "reason": "", "vertex_count": 2,
        "parts": [{"submesh_index": 0, "weights": [[0, 0.25], [1, 1.0]]}]});
    state["rig_diagnostics"] = json!({"available": true, "truncated": false, "kinds": {
        "zero_weight": {"count": 1, "parts": [{"submesh_index": 0, "vertices": [1]}]},
        "unnormalized": {"count": 0, "parts": []}, "over_cap": {"count": 0, "parts": []},
        "cloth_4slot": {"count": 2, "parts": [{"submesh_index": 0, "vertices": [0, 2]}]}}});
    state["rig_pose"] = json!({"available": true, "enabled": false, "selected_rotation": [0.0, 0.0, 0.0],
        "posed_bone_count": 0, "poses": ["Rest", "Arms Down", "Arms Up", "Crouch", "Twist", "Stride"], "active_pose": "",
        "clip": {"loaded": true, "ready": true, "playing": false, "time_seconds": 0.0,
                 "duration_seconds": 2.0, "source": "walk.paa", "blockers": []}});
    let part = json!({"index": 0, "id": "part:0", "name": "Body", "included": true, "rule": null,
        "min_y": 0.0, "max_y": 1.0, "relative_available": true, "lod_vertices": [1200, 800, 500, 200]});
    state["physics"] = json!({"parts": [{"index": 0, "name": "Body", "kind": "cloth", "guide_counts": [3, 2, 1, 1],
        "vertex_counts": [3, 3, 3, 3], "jiggle_counts": [0, 0, 0, 0],
        "guides": {"status": "available", "guide_count": 3, "fixed_count": 1}}]});
    state["cloth"] = json!({"available": true, "lod_count": 4, "parts": [part]});
    state["cloth_guides"] =
        json!({"available": true, "reason": "", "lod_count": 4, "parts": [part]});
    state["weapon_collisions"] = json!({"available": true, "active": false});
    state["cloth_paint"] = json!({"supported": false, "pins_supported": true, "pinned_vertex_count": 2, "pin_parts": []});
    state["collision_volumes"] = json!({"available": true, "reason": "", "active": false, "sources": [
        {"source": "model", "role": "model", "shared": false, "available": true, "reason": "", "sha256": "ab", "edit": null, "rows": [
            {"ordinal": 0, "shape": "capsule", "bone": "Bip01 L Calf", "bone_key": 1, "resizable": true,
             "parameters": [0.1, 0.4], "position": [0.0, 0.5, 0.0], "axis": [0.0, 1.0, 0.0], "flags": 0, "usage": 1}]}]});
    let profile = json!({"path": "lower.xml", "sha256": "ab", "reason": "", "name": "Lower_Leather",
        "authored": {"stretchingstiffness": ".3", "damping": "invalid"},
        "preview": {"gravity": 10.0, "damping": 0.8, "stretch": 0.36, "bend": 0.06,
                    "iterations": 4, "use_vertex_alpha": true, "rotate_guides": false}});
    state["physics_profiles"] = json!({"available": true, "source": "fixture.pac", "sidecar_sha256": "ab",
        "cloth_geometry": {"status": "available", "guide_count": 3, "fixed_count": 1}, "variants": [""],
        "parts": [{"index": 0, "name": "Body", "source_name": "Body", "bindings": [
            {"variant": "", "profile": "Lower_Leather", "path": "lower.xml", "reason": ""}]}],
        "profiles": [profile], "sources": [profile],
        "groups": [{"id": "shared:0", "variant": "", "available": true, "reason": "",
                    "names": ["Body"], "source_profile": "Lower_Leather", "rule": null}]});
    state["jiggle"] = json!({"available": true, "lod_count": 4, "parts": [part], "overlay_parts": [],
        "bone_regions": [{"bone": 1, "name": "Spine", "slots": [1]}],
        "decoded": {"available": true, "cloth": {"available": true, "rotation_available": true,
            "body_collider_source": "pac_model", "body_collider_count": 1, "weapon_collider_count": 1}}});
    show(ui);
}

/// The host's state for a set opened together: how much cloth and jiggle to keep can be
/// edited, and everything that needs one file on its own cannot.
fn a_set(ui: &mut HeadlessUi) {
    one_piece(ui);
    let state = &mut ui.application.cdmw_state;
    let refused = json!({"available": false, "reason": WHY, "parts": [], "sources": []});
    for key in [
        "cloth_guides",
        "weapon_collisions",
        "collision_volumes",
        "physics_profiles",
        "rig_pose",
    ] {
        state[key] = refused.clone();
    }
    state["cloth"]["one_piece_reason"] = json!(WHY);
    state["cloth_paint"] = json!({"supported": false, "pins_supported": false, "reason": WHY});
    state["jiggle"]["one_piece_reason"] = json!(WHY);
    state["jiggle"]["bone_regions"] = json!([]);
    state["jiggle"]["decoded"] = refused.clone();
    state["jiggle"]["decoded"]["cloth"] = refused;
    state["jiggle"]["decoded"]["cloth"]["weapon_collider_reason"] = json!(WHY);
    show(ui);
}

fn show(ui: &mut HeadlessUi) {
    let state = ui.application.cdmw_state.clone();
    ui.application.cdmw_cloth_paint.update(&state);
    ui.application.refresh_cdmw_skeleton_overlay();
    ui.settle_layout();
}

/// How often `text` is written inside `area`.
fn times_written(ui: &HeadlessUi, text: &str, area: Rect) -> usize {
    ui.output
        .shapes
        .iter()
        .filter(|clipped| {
            matches!(&clipped.shape, egui::Shape::Text(shape)
                if shape.galley.job.text == text
                    && area.contains_rect(shape.visual_bounding_rect()))
        })
        .count()
}

#[test]
fn an_opened_set_says_why_once_and_greys_the_cards_it_closes() -> TestResult {
    let mut ui = card_ui(&json!({"font_point_size": 9.0}))?;
    a_set(&mut ui);
    for (tool, said, closed) in [
        (
            "Cloth",
            1,
            &[
                "Motion preview",
                "Physics profile",
                "Cloth pins",
                "Create cloth guides",
                "Weapon colliders",
                "Collision sources",
                "Collision shapes",
            ][..],
        ),
        ("Jiggle", 1, &["Motion preview"][..]),
        // Weights can be edited in a set. Only the pose test needs one piece.
        ("Rig & Weights", 0, &["Pose test"][..]),
    ] {
        ui.click_tool_button(tool)?;
        let panel = ui.tool_panel_rect().ok_or(tool)?;
        assert_eq!(times_written(&ui, WHY, panel), said, "{tool}");
        for title in closed {
            ui.hover_text(title)?;
            assert_eq!(
                times_written(&ui, WHY, Rect::EVERYTHING),
                said + 1,
                "{tool}: {title} does not say why it is closed"
            );
            let before = ui.reveal(title)?;
            let height = ui.tool_panel_rect().ok_or(tool)?.height();
            ui.click(title)?;
            assert_eq!(ui.reveal(title)?, before, "{tool}: {title} moved");
            assert_eq!(ui.tool_panel_rect().ok_or(tool)?.height(), height);
        }
    }
    assert!(ui.label_rect("Pose preview").is_none());
    Ok(())
}

#[test]
fn an_opened_set_can_still_change_how_much_cloth_and_jiggle_its_parts_keep() -> TestResult {
    let mut ui = card_ui(&json!({"font_point_size": 9.0}))?;
    a_set(&mut ui);
    for (tool, button, sent) in [
        ("Cloth", "Disable cloth", "replacement_cloth"),
        ("Jiggle", "Disable jiggle", "replacement_jiggle"),
    ] {
        ui.click_tool_button(tool)?;
        let actions = ui.actions_from_click(button)?;
        assert!(
            actions.iter().any(|action| matches!(action,
                UiAction::CdmwCommand { command, arguments, .. }
                    if *command == sent && arguments["part_ids"] == json!(["part:0"]))),
            "{tool}"
        );
    }
    Ok(())
}

/// Opens every card in every panel, and looks for text that is cut off or a panel
/// that takes more room than the others.
fn assert_open_cards_fit(cases: &[(&str, f32)]) -> TestResult {
    for &(code, size) in cases {
        let theme = language(code, size)?;
        let translations = &theme["translations"];
        let mut ui = card_ui(&theme)?;
        one_piece(&mut ui);
        for (tool, titles) in CLOSED {
            let case = format!("{code} {size} pt {tool}");
            ui.click_tool_button(tool)?;
            for title in titles {
                let title = translations[*title].as_str().unwrap_or(title);
                let left = ui.application.viewport_rect.ok_or("viewport")?.left();
                ui.click_where(title, |rect| rect.right() < left)
                    .map_err(|error| format!("{case}: {error}"))?;
            }
            for _ in 0..4 {
                ui.frame(Vec::new());
            }
            let panel = ui.tool_panel_rect().ok_or(tool)?;
            assert!(panel.width() <= 281.0, "{case}: {panel:?}");
            assert_text_not_clipped(&ui, panel, &case);
        }
    }
    Ok(())
}

#[test]
fn every_open_card_fits_the_panel_at_large_text_sizes() -> TestResult {
    let (first, _) = LANGUAGES.split_at(6);
    let cases = first.iter().map(|code| (*code, 12.0));
    assert_open_cards_fit(&[("en", 15.0)].into_iter().chain(cases).collect::<Vec<_>>())
}

#[test]
fn every_open_card_fits_the_panel_in_the_other_languages() -> TestResult {
    let (_, others) = LANGUAGES.split_at(6);
    let cases = others.iter().map(|code| (*code, 12.0));
    assert_open_cards_fit(&cases.collect::<Vec<_>>())
}

#[test]
fn a_card_folds_from_its_heading_and_stays_as_it_was_left() -> TestResult {
    let mut ui = card_ui(&json!({"font_point_size": 9.0}))?;
    one_piece(&mut ui);
    ui.click_tool_button("Cloth")?;
    assert!(ui.label_rect("Apply cloth settings").is_some());
    ui.click("Motion preview")?;
    assert!(ui.label_rect("Play preview").is_none());
    ui.click("Collision shapes")?;
    assert!(ui.label_rect("Scale all sizes").is_some());
    ui.click_tool_button("Rig & Weights")?;
    ui.click_tool_button("Cloth")?;
    assert!(ui.label_rect("Play preview").is_none());
    assert!(ui.label_rect("Scale all sizes").is_some());
    Ok(())
}
