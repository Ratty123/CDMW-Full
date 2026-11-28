//! View-only set pieces never enter WorkingMesh, selection or outgoing documents.
use crate::cdmw_session::LoadedReferencePiece;
use crate::{DrawSnapshot, LabApplication, MeshDocument, UiAction, WindowRenderer};

pub(crate) fn material_offset(document: Option<&MeshDocument>) -> u32 {
    document.map_or(0, |document| {
        document
            .lods
            .iter()
            .map(|lod| lod.submeshes.len() as u32)
            .max()
            .unwrap_or(0)
    })
}

pub(crate) fn upload_materials(
    renderer: &mut WindowRenderer,
    pieces: &[LoadedReferencePiece],
    document: Option<&MeshDocument>,
) -> anyhow::Result<()> {
    let lod_count = document.map_or(1, |document| document.lods.len());
    let mut offset = material_offset(document);
    for piece in pieces {
        for texture in &piece.textures {
            let ownership = texture
                .material_indices_by_lod
                .first()
                .cloned()
                .unwrap_or_default()
                .into_iter()
                .map(|index| index + offset)
                .collect::<Vec<_>>();
            renderer.add_verified_dds_texture(
                &texture.bytes,
                texture.role,
                &vec![ownership; lod_count],
                &texture.metadata.source_sha256,
            )?;
        }
        for presentation in piece
            .material_presentations
            .iter()
            .filter(|row| row.lod_index == 0)
        {
            renderer.add_material_factors(
                crate::cdmw_material_preview_factors(presentation),
                &vec![vec![presentation.material_index + offset]; lod_count],
            )?;
        }
        for layer in piece.layers.iter().filter(|layer| layer.lod_index == 0) {
            for lod_index in 0..lod_count {
                let mut shifted = layer.clone();
                shifted.lod_index = lod_index;
                shifted.material_index += offset;
                renderer.add_material_layers(&shifted)?;
            }
        }
        offset += piece.part_count;
    }
    Ok(())
}

/// Append only draw data. Editable handles, provenance and selection remain intact.
pub(crate) fn append_to_snapshot(
    snapshot: &mut DrawSnapshot,
    pieces: &[LoadedReferencePiece],
    mut offset: u32,
) -> Vec<u32> {
    let mut roles = vec![1; snapshot.positions.len()];
    for piece in pieces {
        if piece.visible {
            let base = snapshot.positions.len() as u32;
            let reference = &piece.snapshot;
            // One tangent per position, or none: a side without authored tangents is
            // padded with zeros, which the renderer derives from the UVs.
            if !snapshot.tangents.is_empty() || !reference.tangents.is_empty() {
                snapshot.tangents.resize(base as usize, [0.0; 4]);
                if reference.tangents.len() == reference.positions.len() {
                    snapshot.tangents.extend_from_slice(&reference.tangents);
                } else {
                    snapshot
                        .tangents
                        .resize(base as usize + reference.positions.len(), [0.0; 4]);
                }
            }
            snapshot.positions.extend_from_slice(&reference.positions);
            snapshot.normals.extend_from_slice(&reference.normals);
            snapshot.uvs.extend_from_slice(&reference.uvs);
            snapshot
                .shader_masks
                .extend_from_slice(&reference.shader_masks);
            snapshot
                .indices
                .extend(reference.indices.iter().map(|index| index + base));
            snapshot.triangle_materials.extend(
                reference
                    .triangle_materials
                    .iter()
                    .map(|index| index + offset),
            );
            roles.resize(snapshot.positions.len(), 0);
            // A visibility change must invalidate the renderer's cached draw data.
            snapshot.fingerprint.push_str(&format!(
                ":reference:{}:{}",
                piece.index, reference.fingerprint
            ));
            snapshot.draw_revision = snapshot
                .draw_revision
                .wrapping_add(reference.draw_revision + piece.index as u64);
            snapshot.topology_generation = snapshot
                .topology_generation
                .wrapping_add(piece.index as u64);
        }
        offset += piece.part_count;
    }
    roles
}

pub(crate) fn upload_scene(
    renderer: &mut WindowRenderer,
    snapshot: &DrawSnapshot,
    pieces: &[LoadedReferencePiece],
    offset: u32,
    colours: Option<&[[f32; 4]]>,
    deformation: Option<&[[f32; 3]]>,
    interactive: bool,
) -> Result<(), cdmw_render_wgpu::RenderError> {
    if pieces.is_empty() {
        return if let Some(colours) = colours {
            renderer.set_snapshot_with_vertex_colours(snapshot, colours)
        } else if interactive {
            renderer.set_snapshot_with_deformation_interactive(snapshot, deformation)
        } else {
            renderer.set_snapshot_with_deformation(snapshot, deformation)
        };
    }
    let mut scene = snapshot.clone();
    let roles = append_to_snapshot(&mut scene, pieces, offset);
    let colours = colours.map(|colours| {
        let mut colours = colours.to_vec();
        colours.resize(scene.positions.len(), [0.55, 0.55, 0.55, 1.0]);
        colours
    });
    let deformation = deformation.map(|positions| {
        let mut positions = positions.to_vec();
        positions.extend_from_slice(&scene.positions[snapshot.positions.len()..]);
        positions
    });
    renderer.set_editor_scene(
        &scene,
        &roles,
        colours.as_deref(),
        deformation.as_deref(),
        interactive,
    )
}

impl LabApplication {
    pub(crate) fn frame_item_set(&mut self) {
        if let Some(mesh) = &self.mesh {
            let positions = mesh
                .vertices()
                .map(|(_, vertex)| glam::Vec3::from_array(vertex.position))
                .chain(
                    self.cdmw_reference_pieces
                        .iter()
                        .filter(|piece| piece.visible)
                        .flat_map(|piece| {
                            piece
                                .snapshot
                                .positions
                                .iter()
                                .copied()
                                .map(glam::Vec3::from_array)
                        }),
                );
            if let Some(rectangle) = self.viewport_rect {
                self.camera
                    .frame_positions_in_viewport(positions, rectangle);
            } else {
                self.camera.frame_positions(positions);
            }
        }
    }

    /// Draws the reference piece controls and says whether their list is (still partly) open.
    pub(crate) fn draw_item_set_references(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        if self.cdmw_reference_pieces.is_empty() {
            return false;
        }
        let set_files = self
            .cdmw_bridge
            .as_ref()
            .is_some_and(|bridge| !bridge.manifest().item_set_files.is_empty());
        // Companions of a single file (eyes, teeth) are references too, but
        // there is no other set file to switch to.
        if set_files {
            ui.menu_button(crate::localization::tr("Switch editable piece"), |ui| {
                if let Some(bridge) = &self.cdmw_bridge {
                    for (index, name) in bridge.manifest().item_set_files.iter().enumerate() {
                        if ui.add_enabled(index > 0, egui::Button::new(name)).clicked() {
                            actions.push(UiAction::SwitchItemPiece(index));
                            ui.close();
                        }
                    }
                }
            });
        }
        let mut changed = false;
        let pieces = crate::localization::collapsing("Reference pieces").show(ui, |ui| {
            for piece in &mut self.cdmw_reference_pieces {
                ui.horizontal(|ui| {
                    changed |= ui
                        .checkbox(&mut piece.visible, crate::localization::tr("View"))
                        .changed();
                    ui.label(&piece.name)
                        .on_hover_text(crate::localization::tr("Reference (read-only)"));
                });
            }
        });
        if changed {
            self.refresh_cdmw_mesh_display();
        }
        ui.separator();
        pieces.openness > 0.0
    }
}

#[cfg(test)]
mod tangent_tests {
    use super::*;
    use crate::cdmw_session::LoadedReferencePiece;

    fn triangle(tangents: Vec<[f32; 4]>) -> DrawSnapshot {
        let document = cdmw_formats::decode_mesh(
            &cdmw_formats::synthetic::triangle_pam("test.dds"),
            cdmw_formats::MeshFormat::Pam,
        )
        .expect("triangle");
        let mut snapshot = cdmw_mesh::WorkingMesh::from_document(&document)
            .expect("mesh")
            .draw_snapshot();
        assert_eq!(snapshot.positions.len(), 3);
        snapshot.tangents = tangents;
        snapshot
    }

    fn piece(snapshot: DrawSnapshot) -> LoadedReferencePiece {
        LoadedReferencePiece {
            index: 1,
            name: "piece".into(),
            visible: true,
            snapshot,
            part_count: 1,
            textures: Vec::new(),
            layers: Vec::new(),
            material_presentations: Vec::new(),
        }
    }

    #[test]
    fn reference_pieces_keep_one_tangent_per_position() {
        // Editable document with authored tangents, piece without: the piece is padded.
        let mut snapshot = triangle(vec![[1.0, 0.0, 0.0, 1.0]; 3]);
        append_to_snapshot(&mut snapshot, &[piece(triangle(Vec::new()))], 1);
        assert_eq!(snapshot.tangents.len(), snapshot.positions.len());
        assert_eq!(snapshot.tangents[3], [0.0; 4]);
        // The other way round: the document is padded, the piece keeps its own.
        let mut snapshot = triangle(Vec::new());
        append_to_snapshot(
            &mut snapshot,
            &[piece(triangle(vec![[0.0, 1.0, 0.0, -1.0]; 3]))],
            1,
        );
        assert_eq!(snapshot.tangents.len(), 6);
        assert_eq!(snapshot.tangents[0], [0.0; 4]);
        assert_eq!(snapshot.tangents[5], [0.0, 1.0, 0.0, -1.0]);
        // Neither has any: none are made up.
        let mut snapshot = triangle(Vec::new());
        append_to_snapshot(&mut snapshot, &[piece(triangle(Vec::new()))], 1);
        assert!(snapshot.tangents.is_empty());
    }
}
