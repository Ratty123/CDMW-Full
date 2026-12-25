//! Viewport diagnostics and fit refusal guidance. Never changes a fit.
use super::*;

const REFIT_WARNING_COLOUR: [f32; 4] = [1.0, 0.35, 0.06, 0.45];
const PART_HOVER_COLOUR: [f32; 4] = [0.15, 0.85, 1.0, 0.65];

fn refit_failure_parts(detail: &str, garments: &[u32]) -> Vec<u32> {
    let mut parts = Vec::new();
    for prefix in ["Part ", "Parts "] {
        for tail in detail.split(prefix).skip(1) {
            let numbers: String = tail
                .chars()
                .take_while(|c| {
                    c.is_ascii_digit() || (prefix == "Parts " && matches!(c, ',' | ' '))
                })
                .collect();
            for part in numbers
                .split(|c: char| !c.is_ascii_digit())
                .filter_map(|s| s.parse::<u32>().ok())
            {
                if garments.contains(&part) && !parts.contains(&part) {
                    parts.push(part);
                }
            }
        }
    }
    parts
}

pub(crate) fn cdmw_pose_display_deformation_reference<'a>(
    pose_displayed: bool,
    heatmap_enabled: bool,
    deformation_reference: Option<&'a mut PersistentDeformationReference>,
    part_colours: Option<&Vec<[f32; 4]>>,
    visible_submeshes: Option<&HashSet<u32>>,
    snapshot: Option<&cdmw_mesh::DrawSnapshot>,
) -> Option<&'a [[f32; 3]]> {
    snapshot
        .filter(|_| part_colours.is_none() && !pose_displayed)
        .and_then(|snapshot| {
            deformation_reference_for_snapshot(
                heatmap_enabled,
                deformation_reference,
                visible_submeshes,
                snapshot,
            )
        })
}

impl LabApplication {
    pub(super) fn track_cdmw_part_hover(
        &mut self,
        ui: &egui::Ui,
        part: u32,
        response: &egui::Response,
    ) {
        self.track_cdmw_name_row(ui, part, None, response);
    }

    pub(crate) fn track_cdmw_island_name(
        &mut self,
        ui: &egui::Ui,
        part: u32,
        faces: Vec<u32>,
        response: &egui::Response,
    ) {
        self.track_cdmw_name_row(ui, part, Some(faces), response);
    }

    fn track_cdmw_name_row(
        &mut self,
        ui: &egui::Ui,
        part: u32,
        island_faces: Option<Vec<u32>>,
        response: &egui::Response,
    ) {
        if response.hovered()
            && response
                .ctx
                .input(|input| input.pointer.hover_pos().is_some())
        {
            self.cdmw_hovered_part = Some(PartHoverTarget {
                part,
                island_faces: island_faces.clone(),
            });
        }
        let row = PartNameRow {
            part,
            island_faces,
            response: response.clone(),
            clip_rect: ui.clip_rect(),
            scroll_root: ui
                .stack()
                .iter()
                .find(|entry| entry.kind() == Some(egui::UiKind::ScrollArea))
                .map(|entry| entry.id),
        };
        let pending = self
            .cdmw_part_name_scroll
            .as_ref()
            .filter(|scroll| scroll.part == part && scroll.targets.contains(&response.id))
            .map(|scroll| scroll.viewport_layer);
        if let Some(layer) = pending {
            if self.cdmw_part_scroll_is_current(
                &response.ctx,
                part,
                layer,
                row.island_faces.as_deref(),
            ) {
                self.cdmw_part_name_scroll
                    .as_mut()
                    .unwrap()
                    .targets
                    .remove(&response.id);
                if !row.fully_visible() {
                    // Run inside the row's scroll area, so another pane cannot
                    // consume this request after the viewport is drawn.
                    response.scroll_to_me_animation(None, egui::style::ScrollAnimation::none());
                    response.ctx.request_repaint();
                }
            } else {
                self.cdmw_part_name_scroll = None;
            }
        }
        self.cdmw_part_name_rows.push(row);
    }

    fn cdmw_viewport_part_hover_allowed(&self, context: &egui::Context) -> bool {
        !self.hair.active()
            && self.cdmw_jiggle.preview.scene.is_none()
            && !self.cdmw_morph_comparison_active()
            && self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_none_or(|mode| mode == "edit")
            && !context.input(|input| input.pointer.any_down())
            && !context.any_popup_open()
    }

    fn cdmw_part_scroll_is_current(
        &self,
        context: &egui::Context,
        part: u32,
        layer: egui::LayerId,
        island_faces: Option<&[u32]>,
    ) -> bool {
        let Some(point) = context
            .pointer_hover_pos()
            .filter(|_| self.cdmw_viewport_part_hover_allowed(context))
        else {
            return false;
        };
        let Some(rectangle) = self.viewport_rect.filter(|rect| rect.contains(point)) else {
            return false;
        };
        if context.layer_id_at(point) != Some(layer) {
            return false;
        }
        let visible = self.cdmw_visible_submeshes();
        self.mesh
            .as_ref()
            .zip(self.projection.as_ref())
            .is_some_and(|(mesh, projection)| {
                let current = visible.as_ref().map_or_else(
                    || projection.matches(mesh, &self.camera, rectangle, self.viewport_revision),
                    |parts| {
                        projection.matches_for_submeshes(
                            mesh,
                            &self.camera,
                            rectangle,
                            self.viewport_revision,
                            parts,
                        )
                    },
                );
                if !current {
                    return false;
                }
                let point = Vec2::new(point.x, point.y);
                match island_faces {
                    None => projection.part_at(point) == Some(part),
                    Some(faces) => projection.face_at(point).is_some_and(|(hit_part, handle)| {
                        hit_part == part
                            && mesh.face(handle).is_some_and(|face| {
                                matches!(face.provenance, Provenance::Source { submesh, element }
                            if submesh == part && faces.contains(&element))
                            })
                    }),
                }
            })
    }

    fn queue_cdmw_part_name_scroll(
        &mut self,
        part: u32,
        source_face: Option<u32>,
        layer: egui::LayerId,
    ) {
        let island = self
            .cdmw_part_name_rows
            .iter()
            .find(|row| row.island_faces.is_some() && row.matches(part, source_face))
            .map(|row| row.response.id);
        if self.cdmw_part_name_scroll.as_ref().is_some_and(|scroll| {
            scroll.part == part
                && scroll.island == island
                && scroll.viewport_revision == self.viewport_revision
        }) {
            return;
        }
        // Prefer the exact island in each open list. A visible parent Part
        // heading must not keep its matching island offscreen.
        let island_roots: HashSet<_> = self
            .cdmw_part_name_rows
            .iter()
            .filter(|row| {
                row.island_faces.is_some()
                    && row.matches(part, source_face)
                    && row.clip_rect.is_positive()
            })
            .filter_map(|row| row.scroll_root)
            .collect();
        // One name per scroll area: keep an already visible match, otherwise
        // reveal the closest match when the same Part occurs in several sections.
        let mut roots = HashMap::<egui::Id, (bool, f32, egui::Id)>::new();
        for row in self
            .cdmw_part_name_rows
            .iter()
            .filter(|row| row.matches(part, source_face) && row.clip_rect.is_positive())
        {
            let Some(root) = row.scroll_root else {
                continue;
            };
            if row.island_faces.is_none() && island_roots.contains(&root) {
                continue;
            }
            let distance = (row.response.rect.top() - row.clip_rect.bottom())
                .max(row.clip_rect.top() - row.response.rect.bottom())
                .max(0.0);
            roots
                .entry(root)
                .and_modify(|entry| {
                    entry.0 |= row.fully_visible();
                    if distance < entry.1 {
                        entry.1 = distance;
                        entry.2 = row.response.id;
                    }
                })
                .or_insert((row.fully_visible(), distance, row.response.id));
        }
        let targets: HashSet<_> = roots
            .values()
            .filter(|entry| !entry.0)
            .map(|entry| entry.2)
            .collect();
        if !targets.is_empty() {
            self.egui_context.request_repaint();
        }
        self.cdmw_part_name_scroll = Some(PartNameScroll {
            part,
            island,
            targets,
            viewport_layer: layer,
            viewport_revision: self.viewport_revision,
        });
    }

    pub(super) fn highlight_cdmw_part_names_from_viewport(
        &mut self,
        ui: &egui::Ui,
        rectangle: egui::Rect,
        response: &egui::Response,
    ) {
        if !response.hovered() || !self.cdmw_viewport_part_hover_allowed(ui.ctx()) {
            self.cdmw_part_name_scroll = None;
            return;
        }
        let Some(point) = ui
            .input(|input| input.pointer.hover_pos())
            .filter(|point| rectangle.contains(*point))
        else {
            self.cdmw_part_name_scroll = None;
            return;
        };
        if !self.ensure_projection(rectangle) {
            self.cdmw_part_name_scroll = None;
            return;
        }
        let hit = self
            .projection
            .as_ref()
            .and_then(|projection| projection.face_at(Vec2::new(point.x, point.y)));
        self.cdmw_viewport_hovered_part = hit.map(|(part, _)| part);
        let Some((part, handle)) = hit else {
            self.cdmw_part_name_scroll = None;
            return;
        };
        let source_face = self
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.face(handle))
            .and_then(|face| match face.provenance {
                Provenance::Source { submesh, element } if submesh == part => Some(element),
                _ => None,
            });
        let parts_closed = !cdmw_sidebar_visible(ui.ctx(), CDMW_INSPECTOR_SIDEBAR);
        if parts_closed && crate::cdmw_layout::auto_open_parts_on_hover(ui.ctx()) {
            set_cdmw_sidebar_expanded(ui.ctx(), CDMW_INSPECTOR_SIDEBAR, true);
            // The Inspector is drawn before the viewport. Plan scrolling once
            // its newly opened Parts rows exist on the next frame.
            self.cdmw_part_name_scroll = None;
        } else {
            self.queue_cdmw_part_name_scroll(part, source_face, response.layer_id);
        }
        let [r, g, b, _] = PART_HOVER_COLOUR;
        let colour = Color32::from(egui::Rgba::from_rgb(r, g, b));
        // Paint an identification cue on this frame's clipped name rows. Their
        // checkbox/button state and the retained viewport selection stay intact.
        for row in self.cdmw_part_name_rows.iter().filter(|row| {
            row.matches(part, source_face) && row.response.interact_rect.is_positive()
        }) {
            let rect = row.response.interact_rect;
            ui.ctx()
                .layer_painter(row.response.layer_id)
                .with_clip_rect(rect)
                .rect_stroke(
                    rect.shrink(0.5),
                    3.0,
                    Stroke::new(2.0, colour),
                    egui::StrokeKind::Inside,
                );
        }
    }

    pub(crate) fn invalidate_cdmw_part_hover_overlay(&mut self) {
        if self.cdmw_part_hover_overlay.take().is_some()
            && let Some(renderer) = &mut self.renderer
        {
            let _ = renderer.set_part_hover(&[], PART_HOVER_COLOUR);
        }
    }

    pub(crate) fn refresh_cdmw_part_hover_overlay(&mut self) {
        // A row under the pointer here comes first; else the part CDMW's Textures
        // panel is pointing at.
        let host_target = self.cdmw_host_highlight_part.map(|part| PartHoverTarget {
            part,
            island_faces: None,
        });
        let target = self
            .cdmw_hovered_part
            .as_ref()
            .or(host_target.as_ref())
            .filter(|_| {
                (self.cdmw_mode() || self.cdmw_hovered_part.is_some())
                    && !self.hair.active()
                    && self.cdmw_jiggle.preview.scene.is_none()
                    && !self.cdmw_morph_comparison_active()
                    && self.cdmw_state["replacement"]["comparison"]
                        .as_str()
                        .is_none_or(|mode| mode == "edit")
            });
        let Some((target, mesh)) = target.zip(self.mesh.as_ref()) else {
            self.invalidate_cdmw_part_hover_overlay();
            return;
        };
        let visible = self.cdmw_visible_submeshes();
        if self
            .cdmw_part_hover_overlay
            .as_ref()
            .is_none_or(|(cached_target, overlay)| {
                cached_target != target || !overlay.matches(mesh, &visible, PART_HOVER_COLOUR)
            })
        {
            let overlay = match &target.island_faces {
                Some(faces) => FaceSelectionOverlay::build_for_island(
                    mesh,
                    visible,
                    PART_HOVER_COLOUR,
                    target.part,
                    faces,
                ),
                None => FaceSelectionOverlay::build_for_parts(
                    mesh,
                    visible,
                    PART_HOVER_COLOUR,
                    &[target.part],
                ),
            };
            self.cdmw_part_hover_overlay = Some((target.clone(), overlay));
        }
        if let (Some(renderer), Some((_, overlay))) =
            (&mut self.renderer, &mut self.cdmw_part_hover_overlay)
            && !overlay.uploaded
        {
            match renderer.set_part_hover(&overlay.positions, PART_HOVER_COLOUR) {
                Ok(()) => overlay.uploaded = true,
                Err(error) => self.status = format!("Part highlight failed: {error}"),
            }
        }
    }

    /// The colour of a part in the view, while the view shows those.
    pub(crate) fn cdmw_part_swatch(&self, part: u32) -> Option<Color32> {
        self.cdmw_part_colours_active()
            .then(|| {
                let [red, green, blue, _] = viewport::part_colour(part);
                Color32::from(egui::Rgba::from_rgb(red, green, blue))
            })
    }

    pub(crate) fn cdmw_part_name_atoms<'a>(
        &self,
        part: u32,
        label: impl egui::IntoAtoms<'a>,
    ) -> egui::Atoms<'a> {
        cdmw_colour_name_atoms(
            label,
            self.cdmw_part_colours_active()
                .then(|| viewport::part_colour(part)),
        )
    }

    pub(crate) fn refresh_cdmw_mesh_display(&mut self) {
        let visible_submeshes = self.cdmw_visible_submeshes();
        let snapshot = self.mesh.as_ref().map(|mesh| {
            visible_submeshes.as_ref().map_or_else(
                || mesh.draw_snapshot(),
                |visible| mesh.draw_snapshot_for_submeshes(visible),
            )
        });
        // The Rig page's live pose preview draws posed positions; the mesh keeps the bind pose.
        let snapshot = snapshot
            .map(|snapshot| self.cdmw_rig_posed_snapshot(snapshot, visible_submeshes.as_ref()));
        let part_colours = if self.cdmw_identity_colours_active() {
            self.mesh
                .as_ref()
                .zip(snapshot.as_ref())
                .map(|(mesh, snapshot)| {
                    crate::cdmw_islands::identity_colour_snapshot(
                        mesh,
                        visible_submeshes.as_ref(),
                        snapshot,
                        self.cdmw_island_colours
                            .then_some(&self.cdmw_state["mesh_islands"]["color_faces"]),
                    )
                })
        } else {
            None
        };
        self.cdmw_part_colours_applied = self.cdmw_identity_colours_active();
        let deformation_reference = cdmw_pose_display_deformation_reference(
            self.cdmw_rig.pose_displayed,
            self.deformation_heatmap_enabled,
            self.deformation_reference.as_mut(),
            part_colours.as_ref(),
            visible_submeshes.as_ref(),
            snapshot.as_ref(),
        );
        if let (Some(renderer), Some(snapshot)) = (&mut self.renderer, snapshot)
            && let Err(error) = crate::cdmw_references::upload_scene(
                renderer,
                &snapshot,
                &self.cdmw_reference_pieces,
                crate::cdmw_references::material_offset(self.document.as_deref()),
                self.cdmw_jiggle
                    .region_colours
                    .as_deref()
                    .or(part_colours.as_deref()),
                deformation_reference,
                self.edit_gesture.is_some(),
            )
        {
            self.status = format!("GPU update failed: {error}");
        }
    }

    pub(crate) fn cdmw_part_colours_active(&self) -> bool {
        !self.cdmw_island_colours && self.cdmw_identity_colours_active()
    }

    pub(crate) fn cdmw_identity_colours_active(&self) -> bool {
        self.cdmw_mode()
            && self.view_mode == ViewMode::PartId
            && !self.hair.active()
            && self.cdmw_jiggle.region_colours.is_none()
            && self.cdmw_jiggle.preview.scene.is_none()
            && (!self.cdmw_island_colours
                || (!self.cdmw_morph_comparison_active()
                    && self.cdmw_state["replacement"]["comparison"]
                        .as_str()
                        .is_none_or(|mode| mode == "edit")))
    }

    pub(super) fn set_cdmw_display_mode(&mut self, mode: ViewMode) {
        let was_coloured = self.view_mode == ViewMode::PartId;
        let was_islands = self.cdmw_island_colours;
        if mode == ViewMode::PartId && !was_coloured {
            // The mode asked for, not the Faces a session without textures draws for
            // it: turning the colours off again must not turn that fallback into a choice.
            self.cdmw_part_colours_previous_mode = self.cdmw_preferred_view_mode();
        }
        // A mode chosen here replaces whatever a session without textures fell back from.
        self.cdmw_textured_view_mode_wanted = None;
        self.view_mode = mode;
        self.cdmw_island_colours = false;
        if self.cdmw_mode() {
            self.follow_cdmw_texture_availability();
        }
        if was_coloured != (mode == ViewMode::PartId) || was_islands {
            self.refresh_cdmw_mesh_display();
        }
    }

    fn cdmw_refit_preview_revision(&self) -> (Option<u64>, Option<u64>, usize) {
        (
            self.cdmw_state["base_revision"].as_u64(),
            self.cdmw_state
                .pointer("/morph_refit/state_revision")
                .and_then(Value::as_u64),
            self.active_lod_index,
        )
    }

    pub(crate) fn cdmw_refit_feedback_is_current(&self) -> bool {
        self.cdmw_refit_feedback
            .as_ref()
            .is_some_and(|feedback| feedback.preview_revision == self.cdmw_refit_preview_revision())
    }

    pub(crate) fn record_cdmw_refit_feedback(
        &mut self,
        label: &str,
        ok: bool,
        error: &str,
        retain_for_selection: bool,
    ) {
        let fitting = matches!(
            label,
            "Fit to body"
                | "Apply garment refit settings"
                | "Apply island refit settings"
                | "Inherit Part fitting settings"
        );
        if !ok
            && (error.contains("Fit to body:")
                || error.contains("clearance displacement solve did not converge"))
        {
            self.cdmw_refit_feedback = Some(RefitFeedback {
                detail: error.trim().to_owned(),
                reveal: true,
                preview_revision: self.cdmw_refit_preview_revision(),
                highlight: true,
                overlay: None,
            });
        } else if fitting || (ok && matches!(label, "Reset morph" | "Bake morph" | "Clear refit")) {
            self.cdmw_refit_feedback = None;
        } else if ok && retain_for_selection {
            let current = self.cdmw_refit_preview_revision();
            if let Some(feedback) = &mut self.cdmw_refit_feedback
                && feedback.preview_revision.2 == current.2
            {
                // A validated selection advances both protocol and morph snapshot
                // watermarks without changing the retained fit.
                feedback.preview_revision = current;
            }
        }
    }

    pub(crate) fn invalidate_cdmw_refit_overlay(&mut self) {
        if let Some(feedback) = &mut self.cdmw_refit_feedback {
            feedback.overlay = None;
        }
        if let Some(renderer) = &mut self.renderer {
            let _ = renderer.set_refit_warning(&[], REFIT_WARNING_COLOUR);
        }
    }

    pub(crate) fn cdmw_refit_highlight_parts(&self) -> Vec<u32> {
        let active = self.cdmw_refit_feedback.as_ref().is_some_and(|feedback| {
            feedback.highlight && feedback.preview_revision == self.cdmw_refit_preview_revision()
        }) && !self.hair.active()
            && !self.cdmw_morph_comparison_active()
            && self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_none_or(|mode| mode == "edit");
        if !active || self.mesh.is_none() {
            return Vec::new();
        }
        let garments = value_u32_list(
            &self.cdmw_state["morph_refit"]["refit"],
            "garment_submesh_indices",
        );
        refit_failure_parts(
            &self.cdmw_refit_feedback.as_ref().unwrap().detail,
            &garments,
        )
    }

    pub(crate) fn refresh_cdmw_refit_overlay(&mut self) {
        let parts = self.cdmw_refit_highlight_parts();
        let Some(mesh) = self.mesh.as_ref().filter(|_| !parts.is_empty()) else {
            self.invalidate_cdmw_refit_overlay();
            return;
        };
        let visible = self.cdmw_visible_submeshes();
        let feedback = self.cdmw_refit_feedback.as_mut().unwrap();
        if feedback
            .overlay
            .as_ref()
            .is_none_or(|overlay| !overlay.matches(mesh, &visible, REFIT_WARNING_COLOUR))
        {
            feedback.overlay = Some(FaceSelectionOverlay::build_for_parts(
                mesh,
                visible,
                REFIT_WARNING_COLOUR,
                &parts,
            ));
        }
        if let (Some(renderer), Some(overlay)) = (&mut self.renderer, &mut feedback.overlay)
            && !overlay.uploaded
        {
            match renderer.set_refit_warning(&overlay.positions, REFIT_WARNING_COLOUR) {
                Ok(()) => overlay.uploaded = true,
                Err(error) => self.status = format!("Fit highlight failed: {error}"),
            }
        }
    }

    fn select_cdmw_refit_feedback_parts(actions: &mut Vec<UiAction>, parts: Vec<u32>) {
        actions.push(UiAction::SetPartVisibility {
            indices: parts.clone(),
            visible: true,
        });
        actions.push(UiAction::SetPartSelection(parts));
    }

    pub(super) fn draw_cdmw_refit_feedback(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        garments: &[u32],
    ) {
        if self
            .cdmw_refit_feedback
            .as_ref()
            .is_some_and(|feedback| feedback.preview_revision != self.cdmw_refit_preview_revision())
        {
            self.cdmw_refit_feedback = None;
        }
        let Some(feedback) = self.cdmw_refit_feedback.as_mut() else {
            return;
        };
        let reveal = std::mem::take(&mut feedback.reveal);
        let detail = feedback.detail.clone();
        let mut highlight = feedback.highlight;
        let parts = refit_failure_parts(&detail, garments);
        let refit = &self.cdmw_state["morph_refit"]["refit"];
        let settings = refit["garment_settings"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|row| {
                row["submesh_index"].as_u64().is_some_and(|part| {
                    parts.is_empty() || parts.iter().any(|index| u64::from(*index) == part)
                })
            })
            .collect::<Vec<_>>();
        let zero_clearance = settings.iter().any(|row| {
            row["clearance_percent"].as_f64() == Some(0.0)
                || row["island_settings"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .any(|island| island["clearance_percent"].as_f64() == Some(0.0))
        });
        let protected = settings
            .iter()
            .any(|row| row["has_vertex_mask"].as_bool() == Some(true));
        let (reason, hint) = if protected && detail.contains("protection mask") {
            (
                "Garment intersects the body.",
                "Reduce local protection or adjust the garment position, then retry.",
            )
        } else if detail.contains("rigid assembly") || detail.contains("rigid component") {
            (
                "Rigid pieces cannot move clear.",
                "Check the garment size and position, then retry.",
            )
        } else if detail.contains("triangle") && !detail.contains("beneath its triangles")
            || detail.contains("crosses its own surface")
        {
            (
                "Fitting would fold or damage the mesh.",
                "Lower Tightness, then Apply. Keep loose trim at 0%.",
            )
        } else {
            let reason = if detail.contains("Part ")
                && (detail.contains("cannot clear Part ")
                    || detail.contains("still intersects Part ")
                    || detail.contains("layer separation"))
            {
                "Garment layers overlap."
            } else if detail.contains("body") && detail.contains("cannot clear") {
                "Garment intersects the body."
            } else {
                "Fit could not find a safe shape."
            };
            (
                reason,
                if zero_clearance {
                    "Try 0.1% Clearance or lower Tightness, then Apply."
                } else {
                    "Increase Clearance or lower Tightness, then Apply."
                },
            )
        };
        let response = egui::Frame::group(ui.style()).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.colored_label(cdmw_readable(ui, REFIT_ARMOR_COLOUR), crate::localization::tr("Fit blocked · preview kept"));
            if !parts.is_empty() {
                let selected_parts = self.selected_part_indices();
                let can_select = !self.cdmw_busy();
                ui.horizontal_wrapped(|ui| {
                    for part in &parts {
                        let row = ui.add_enabled(can_select, Button::new(self.cdmw_part_name_atoms(*part, self.cdmw_morph_part_names(&[*part]))).small()
                            .selected(selected_parts.contains(part)));
                        self.track_cdmw_part_hover(ui, *part, &row);
                        if row
                            .on_hover_text(crate::localization::tr("Select these Parts to adjust their fitting. Hidden Parts are shown."))
                            .clicked()
                        {
                            Self::select_cdmw_refit_feedback_parts(actions, vec![*part]);
                        }
                    }
                });
                crate::look::checkbox(ui, &mut highlight, crate::localization::tr("Highlight in viewport"))
                    .on_hover_text(crate::localization::tr("Highlights the affected garments on the retained preview, including obscured areas."));
                if ui.add_enabled(can_select, Button::new(crate::localization::tr("Select affected parts")))
                    .on_hover_text(crate::localization::tr("Select these Parts to adjust their fitting. Hidden Parts are shown."))
                    .clicked()
                {
                    Self::select_cdmw_refit_feedback_parts(actions, parts.clone());
                }
            }
            ui.add(egui::Label::new(crate::localization::tr(reason)).wrap());
            ui.add(egui::Label::new(crate::localization::tr(hint)).wrap());
            crate::localization::collapsing("Fit details").id_salt("refit-failure-details").show(ui, |ui| {
                ui.add(egui::Label::new(&detail).wrap().selectable(true));
            });
        }).response;
        if let Some(feedback) = &mut self.cdmw_refit_feedback {
            feedback.highlight = highlight;
        }
        if reveal {
            response.scroll_to_me(Some(egui::Align::Center));
        }
    }
}

fn diagnostic_number(value: Option<&Value>) -> String {
    value
        .and_then(Value::as_f64)
        .filter(|number| number.is_finite())
        .map_or_else(
            || crate::localization::tr("Unavailable"),
            |number| format!("{number:.6}"),
        )
}

fn diagnostic_count(value: Option<&Value>) -> String {
    value
        .and_then(Value::as_u64)
        .map_or_else(|| "?".to_owned(), |number| number.to_string())
}

fn diagnostic_indices(value: Option<&Value>) -> Option<Vec<u32>> {
    let mut indices = value?
        .as_array()?
        .iter()
        .map(|index| u32::try_from(index.as_u64()?).ok())
        .collect::<Option<Vec<_>>>()?;
    indices.sort_unstable();
    indices.dedup();
    Some(indices)
}

fn diagnostic_report_current(
    report: &Value,
    state: &Value,
    shadow_revision: Option<u64>,
    targets: &[u32],
) -> bool {
    let host_morph_revision = state.get("state_revision").and_then(Value::as_u64);
    let mut expected_targets = targets.to_vec();
    expected_targets.sort_unstable();
    expected_targets.dedup();
    host_morph_revision.is_some()
        && shadow_revision.is_some()
        // The host's Morph & Refit watermark can differ from the native
        // solver revision retained in report.state_revision.
        && report.get("host_morph_revision").and_then(Value::as_u64) == host_morph_revision
        && report.get("shadow_revision").and_then(Value::as_u64) == shadow_revision
        && diagnostic_indices(report.get("requested_submesh_indices")) == Some(expected_targets)
}

fn diagnostic_reason(ui: &mut egui::Ui, report: &Value) {
    if let Some(reason) = report
        .get("reason")
        .and_then(Value::as_str)
        .filter(|reason| !reason.trim().is_empty())
    {
        ui.weak(reason);
    }
}

fn diagnostic_sample_label(sample: &Value) -> String {
    let part = diagnostic_count(sample.get("submesh_index"));
    let vertices = diagnostic_indices(sample.get("vertex_indices")).unwrap_or_default();
    if vertices.is_empty() {
        return format!("{} {part}", crate::localization::tr("Part"));
    }
    let label = crate::localization::tr(if vertices.len() == 1 {
        "vertex"
    } else {
        "vertices"
    });
    format!(
        "{} {part}, {label} {}",
        crate::localization::tr("Part"),
        vertices
            .iter()
            .take(3)
            .map(u32::to_string)
            .collect::<Vec<_>>()
            .join(", ")
    )
}

impl LabApplication {
    pub(super) fn draw_cdmw_refit_diagnostics(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        state: &Value,
        targets: &[u32],
    ) {
        ui.separator();
        ui.strong(crate::localization::tr("Current fit diagnostics"));
        let mut scope = targets.to_vec();
        scope.sort_unstable();
        scope.dedup();
        if ui.add_enabled(!self.cdmw_busy() && !scope.is_empty(),
            Button::new(crate::localization::tr("Analyze current fit")))
            .on_hover_text(crate::localization::tr("Inspect the selected bound garments, or all bound garments when none are selected. Uses the current preview without applying pending settings."))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "refit_diagnostics",
                arguments: json!({"submesh_indices": scope, "sample_limit": 2048, "detail_limit": 24}),
                label: "Analyze current fit",
            });
        }
        let Some(report) = self.cdmw_refit_diagnostics.as_ref() else {
            ui.weak(crate::localization::tr(
                "Analyze the current preview to measure body clearance and garment layer spacing.",
            ));
            return;
        };
        if !diagnostic_report_current(
            report,
            state,
            self.cdmw_state.get("base_revision").and_then(Value::as_u64),
            targets,
        ) {
            ui.weak(crate::localization::tr(
                "Fit analysis is out of date for this preview or selection. Analyze again.",
            ));
            return;
        }

        ui.weak(crate::localization::tr("Sampled geometry in model units. These measurements do not prove the whole mesh is collision-free."));
        ui.label(format!(
            "{} {} / {}",
            crate::localization::tr("Samples:"),
            diagnostic_count(report.get("planned_sample_count")),
            diagnostic_count(report.get("candidate_sample_count"))
        ));
        match report.get("status").and_then(Value::as_str) {
            Some("partial") => {
                ui.weak(crate::localization::tr("Partial analysis"));
            }
            Some("unavailable") => {
                ui.weak(crate::localization::tr("Analysis unavailable"));
            }
            _ => {}
        }
        diagnostic_reason(ui, report);

        let body = &report["body_clearance"];
        if body.get("available").and_then(Value::as_bool) == Some(true) {
            ui.label(format!(
                "{} {}",
                crate::localization::tr("Minimum body distance:"),
                diagnostic_number(body.get("minimum_distance"))
            ));
            ui.label(format!(
                "{} {}",
                crate::localization::tr("Local normal offset:"),
                diagnostic_number(body.get("minimum_normal_offset"))
            ));
            ui.weak(crate::localization::tr("Normal offset uses the nearest face orientation. It does not determine whether a point is inside the body."));
            ui.weak(format!(
                "{} {}",
                crate::localization::tr("Body samples evaluated:"),
                diagnostic_count(body.get("evaluated_sample_count"))
            ));
        } else {
            ui.weak(crate::localization::tr("Body clearance unavailable"));
            diagnostic_reason(ui, body);
        }

        let layers = &report["layer_spacing"];
        if layers.get("available").and_then(Value::as_bool) == Some(true) {
            ui.label(format!(
                "{} {}",
                crate::localization::tr("Minimum layer gap:"),
                diagnostic_number(layers.get("minimum_current_gap"))
            ));
            let retained = layers
                .get("minimum_retained_ratio")
                .and_then(Value::as_f64)
                .filter(|ratio| ratio.is_finite())
                .map_or_else(
                    || crate::localization::tr("Unavailable"),
                    |ratio| format!("{:.1}%", ratio * 100.0),
                );
            ui.label(format!(
                "{} {retained}",
                crate::localization::tr("Minimum authored gap retained:")
            ));
            ui.weak(format!(
                "{} {}",
                crate::localization::tr("Layer samples evaluated:"),
                diagnostic_count(layers.get("evaluated_sample_count"))
            ));
        } else {
            ui.weak(crate::localization::tr("Layer spacing unavailable"));
        }
        diagnostic_reason(ui, layers);
        if let Some(ambiguous) = layers
            .get("ambiguous_candidate_count")
            .and_then(Value::as_u64)
            .filter(|count| *count > 0)
        {
            ui.weak(format!(
                "{} {ambiguous}",
                crate::localization::tr("Ambiguous layer candidates omitted:")
            ));
        }

        let mut parts = report
            .get("parts")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter(|part| {
                part.get("minimum_distance")
                    .and_then(Value::as_f64)
                    .is_some_and(f64::is_finite)
            })
            .collect::<Vec<_>>();
        parts.sort_by(|a, b| {
            a["minimum_distance"]
                .as_f64()
                .unwrap()
                .total_cmp(&b["minimum_distance"].as_f64().unwrap())
        });
        let mut details = layers
            .get("details")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter(|detail| {
                detail
                    .get("retained_ratio")
                    .and_then(Value::as_f64)
                    .is_some_and(f64::is_finite)
            })
            .collect::<Vec<_>>();
        details.sort_by(|a, b| {
            a["retained_ratio"]
                .as_f64()
                .unwrap()
                .total_cmp(&b["retained_ratio"].as_f64().unwrap())
        });
        if !parts.is_empty() || !details.is_empty() {
            crate::localization::collapsing("Lowest sampled gaps")
                .id_salt("refit-diagnostic-locations")
                .show(ui, |ui| {
                    for part in parts.iter().take(3) {
                        let sample = part.get("minimum_distance_sample").unwrap_or(part);
                        ui.label(format!(
                            "{}: {} {}",
                            diagnostic_sample_label(sample),
                            crate::localization::tr("body distance"),
                            diagnostic_number(part.get("minimum_distance"))
                        ));
                        if part.get("has_influence_mask").and_then(Value::as_bool) == Some(true) {
                            ui.weak(crate::localization::tr(
                                "An influence mask is configured for this Part.",
                            ));
                        }
                    }
                    for detail in details.iter().take(3) {
                        ui.label(format!(
                            "{} → {} {}: {} {}",
                            diagnostic_sample_label(&detail["sample"]),
                            crate::localization::tr("Part"),
                            diagnostic_count(detail.get("target_submesh_index")),
                            crate::localization::tr("layer gap"),
                            diagnostic_number(detail.get("current_gap"))
                        ));
                    }
                    if parts.len() > 3
                        || details.len() > 3
                        || layers.get("details_truncated").and_then(Value::as_bool) == Some(true)
                    {
                        ui.weak(crate::localization::tr(
                            "Additional sample locations omitted.",
                        ));
                    }
                });
        }
    }
}
