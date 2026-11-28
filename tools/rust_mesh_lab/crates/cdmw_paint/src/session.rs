//! Stateful 3D/2D painting session with CoW history, dirty-tile composition, and JSONL dispatch.

use crate::PaintError;
use crate::brush::{
    PaintBrush, StrokeOutcome, apply_2d_uv_stroke, apply_3d_stroke, step_live_2d_stroke,
    step_live_3d_stroke,
};
use crate::camera::PaintCamera;
use crate::protocol::{PAINT_PROTOCOL_VERSION, PaintCommand, PaintResponse};
use cdmw_bake::{BakeConfig, MeshBvh, UvGBuffer, bake_mesh_maps};
use cdmw_evidence::sha256_bytes;
use cdmw_mesh::DrawSnapshot;
use cdmw_texel::{
    BakedMeshMaps, BlendMode, ChannelId, DirtyTileRect, DirtyTileRgba8, Layer, LayerKind,
    MaskGenerator, NoiseParams, ProjectionMode, Rgba16TileImage, TILE_SIZE, TexelHistory,
    TextureSetStack, dilate_rgba16, pack_crimson_desert_material_rgba8, u16_to_f32, u16_to_u8,
};
use glam::{Vec2, Vec3};
use std::collections::{BTreeMap, BTreeSet, HashMap};

const DEFAULT_MAX_HISTORY: usize = 64;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PackedExportMaps {
    pub width: u32,
    pub height: u32,
    pub albedo_rgba8: Option<Vec<u8>>,
    pub normal_rgba8: Option<Vec<u8>>,
    pub material_rgba8: Option<Vec<u8>>,
    pub emissive_rgba8: Option<Vec<u8>>,
    pub opacity_rgba8: Option<Vec<u8>>,
}

struct LiveStrokeState {
    pre_stroke_stack: TextureSetStack,
    last_world_point: Option<Vec3>,
    last_uv_px: Option<Vec2>,
    spacing_remainder: f32,
    stroke_coverage: HashMap<u32, f32>,
    touched_any: bool,
}

pub struct PaintSession {
    snapshot: DrawSnapshot,
    uv_gbuffer: UvGBuffer,
    bvh: MeshBvh,
    baked: Option<BakedMeshMaps>,
    stack: TextureSetStack,
    history: TexelHistory,
    cached_composite: BTreeMap<ChannelId, Rgba16TileImage>,
    revision: u64,
    live_stroke: Option<LiveStrokeState>,
    pending_dirty_tiles: Option<BTreeSet<(u32, u32)>>,
}

impl PaintSession {
    pub fn new(
        snapshot: DrawSnapshot,
        stack: TextureSetStack,
        v_flip: bool,
    ) -> Result<Self, PaintError> {
        let bvh = MeshBvh::build(&snapshot)?;
        let uv_gbuffer = UvGBuffer::build(&bvh, stack.width, stack.height, v_flip)?;
        let cached_composite = stack.compose_all(None)?;
        let history = TexelHistory::new(stack.clone(), DEFAULT_MAX_HISTORY);
        Ok(Self {
            snapshot,
            uv_gbuffer,
            bvh,
            baked: None,
            stack,
            history,
            cached_composite,
            revision: 1,
            live_stroke: None,
            pending_dirty_tiles: None,
        })
    }

    #[must_use]
    pub fn snapshot(&self) -> &DrawSnapshot {
        &self.snapshot
    }

    #[must_use]
    pub fn stack(&self) -> &TextureSetStack {
        &self.stack
    }

    #[must_use]
    pub fn history(&self) -> &TexelHistory {
        &self.history
    }

    #[must_use]
    pub fn baked(&self) -> Option<&BakedMeshMaps> {
        self.baked.as_ref()
    }

    #[must_use]
    pub fn uv_gbuffer(&self) -> &UvGBuffer {
        &self.uv_gbuffer
    }

    #[must_use]
    pub fn bvh(&self) -> &MeshBvh {
        &self.bvh
    }

    #[must_use]
    pub fn cached_composite(&self) -> &BTreeMap<ChannelId, Rgba16TileImage> {
        &self.cached_composite
    }

    #[must_use]
    pub fn revision(&self) -> u64 {
        self.revision
    }

    pub fn bake_maps(&mut self, config: BakeConfig) -> Result<(), PaintError> {
        let mut effective = config;
        effective.width = self.stack.width;
        effective.height = self.stack.height;
        effective.v_flip = self.uv_gbuffer.v_flip;
        let (gbuffer, bvh, maps) = bake_mesh_maps(&self.snapshot, &effective)?;
        self.install_baked_maps(gbuffer, bvh, maps)
    }

    pub fn install_baked_maps(
        &mut self,
        gbuffer: UvGBuffer,
        bvh: MeshBvh,
        maps: BakedMeshMaps,
    ) -> Result<(), PaintError> {
        self.uv_gbuffer = gbuffer;
        self.bvh = bvh;
        self.baked = Some(maps);
        self.cached_composite = self.stack.compose_all(self.baked.as_ref())?;
        self.revision += 1;
        self.mark_full_dirty();
        Ok(())
    }

    pub fn add_fill_layer(
        &mut self,
        id: String,
        name: String,
        values: BTreeMap<ChannelId, [f32; 4]>,
        projection: ProjectionMode,
        noise: Option<NoiseParams>,
        channel_blends: BTreeMap<ChannelId, BlendMode>,
        opacity: f32,
        mask: Option<MaskGenerator>,
    ) -> Result<(), PaintError> {
        if self.stack.layers.iter().any(|layer| layer.id == id) {
            return Err(PaintError::InvalidLayer(format!(
                "duplicate layer id '{id}'"
            )));
        }
        let mut next = self.stack.clone();
        next.layers.push(Layer {
            id,
            name,
            visible: true,
            opacity: opacity.clamp(0.0, 1.0),
            kind: LayerKind::Fill {
                values,
                projection,
                noise,
            },
            channel_blends,
            mask,
            mask_enabled: true,
        });
        self.commit_stack(next, None)
    }

    pub fn add_paint_layer(
        &mut self,
        id: String,
        name: String,
        channel_blends: BTreeMap<ChannelId, BlendMode>,
        opacity: f32,
    ) -> Result<(), PaintError> {
        if self.stack.layers.iter().any(|layer| layer.id == id) {
            return Err(PaintError::InvalidLayer(format!(
                "duplicate layer id '{id}'"
            )));
        }
        let mut next = self.stack.clone();
        next.layers.push(Layer {
            id,
            name,
            visible: true,
            opacity: opacity.clamp(0.0, 1.0),
            kind: LayerKind::Paint {
                channels: BTreeMap::new(),
            },
            channel_blends,
            mask: None,
            mask_enabled: true,
        });
        self.commit_stack(next, None)
    }

    pub fn set_layer_visibility(
        &mut self,
        layer_id: &str,
        visible: bool,
    ) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == layer_id)
            .ok_or_else(|| PaintError::InvalidLayer(format!("unknown layer '{layer_id}'")))?;
        target.visible = visible;
        self.commit_stack(next, None)
    }

    pub fn remove_layer(&mut self, layer_id: &str) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        let before = next.layers.len();
        next.layers.retain(|layer| layer.id != layer_id);
        if next.layers.len() == before {
            return Err(PaintError::InvalidLayer(format!(
                "unknown layer '{layer_id}'"
            )));
        }
        self.commit_stack(next, None)
    }

    pub fn move_layer(&mut self, layer_id: &str, delta: isize) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        let Some(index) = next.layers.iter().position(|layer| layer.id == layer_id) else {
            return Err(PaintError::InvalidLayer(format!(
                "unknown layer '{layer_id}'"
            )));
        };
        let target_index =
            (index as isize + delta).clamp(0, (next.layers.len() - 1) as isize) as usize;
        if target_index != index {
            let layer = next.layers.remove(index);
            next.layers.insert(target_index, layer);
            self.commit_stack(next, None)?;
        }
        Ok(())
    }

    pub fn set_layer_opacity(&mut self, layer_id: &str, opacity: f32) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == layer_id)
            .ok_or_else(|| PaintError::InvalidLayer(format!("unknown layer '{layer_id}'")))?;
        target.opacity = opacity.clamp(0.0, 1.0);
        self.commit_stack(next, None)
    }

    pub fn set_layer_blend(
        &mut self,
        layer_id: &str,
        channel: ChannelId,
        blend: BlendMode,
    ) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == layer_id)
            .ok_or_else(|| PaintError::InvalidLayer(format!("unknown layer '{layer_id}'")))?;
        target.channel_blends.insert(channel, blend);
        self.commit_stack(next, None)
    }

    pub fn begin_live_stroke(&mut self) {
        if self.live_stroke.is_some() {
            let _ = self.cancel_live_stroke();
        }
        self.live_stroke = Some(LiveStrokeState {
            pre_stroke_stack: self.stack.clone(),
            last_world_point: None,
            last_uv_px: None,
            spacing_remainder: 0.0,
            stroke_coverage: HashMap::new(),
            touched_any: false,
        });
    }

    pub fn continue_live_stroke_3d(
        &mut self,
        camera: &PaintCamera,
        brush: &PaintBrush,
        screen_point: [f32; 2],
    ) -> Result<StrokeOutcome, PaintError> {
        if self.live_stroke.is_none() {
            self.begin_live_stroke();
        }
        let outcome = {
            let Some(live) = self.live_stroke.as_mut() else {
                unreachable!();
            };
            let pre_layer = live
                .pre_stroke_stack
                .layers
                .iter()
                .find(|layer| layer.id == brush.target_layer_id)
                .ok_or_else(|| {
                    PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
                })?;
            let target = self
                .stack
                .layers
                .iter_mut()
                .find(|layer| layer.id == brush.target_layer_id)
                .ok_or_else(|| {
                    PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
                })?;
            let out = step_live_3d_stroke(
                camera,
                &self.bvh,
                &self.uv_gbuffer,
                pre_layer,
                target,
                brush,
                &mut live.last_world_point,
                &mut live.spacing_remainder,
                &mut live.stroke_coverage,
                screen_point,
            )?;
            if out.texels_touched > 0 {
                live.touched_any = true;
            }
            out
        };
        if outcome.texels_touched > 0 {
            let channels = self.stack.active_channels();
            self.stack.compose_dirty_into(
                &mut self.cached_composite,
                &channels,
                &outcome.dirty_tiles,
                self.baked.as_ref(),
            )?;
            self.mark_dirty_rects(&outcome.dirty_tiles);
            self.revision += 1;
        }
        Ok(outcome)
    }

    pub fn continue_live_stroke_2d(
        &mut self,
        brush: &PaintBrush,
        uv_point: [f32; 2],
    ) -> Result<StrokeOutcome, PaintError> {
        if self.live_stroke.is_none() {
            self.begin_live_stroke();
        }
        let width = self.stack.width;
        let height = self.stack.height;
        let v_flip = self.uv_gbuffer.v_flip;
        let outcome = {
            let Some(live) = self.live_stroke.as_mut() else {
                unreachable!();
            };
            let pre_layer = live
                .pre_stroke_stack
                .layers
                .iter()
                .find(|layer| layer.id == brush.target_layer_id)
                .ok_or_else(|| {
                    PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
                })?;
            let target = self
                .stack
                .layers
                .iter_mut()
                .find(|layer| layer.id == brush.target_layer_id)
                .ok_or_else(|| {
                    PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
                })?;
            let out = step_live_2d_stroke(
                width,
                height,
                v_flip,
                pre_layer,
                target,
                brush,
                &mut live.last_uv_px,
                &mut live.spacing_remainder,
                &mut live.stroke_coverage,
                uv_point,
            )?;
            if out.texels_touched > 0 {
                live.touched_any = true;
            }
            out
        };
        if outcome.texels_touched > 0 {
            let channels = self.stack.active_channels();
            self.stack.compose_dirty_into(
                &mut self.cached_composite,
                &channels,
                &outcome.dirty_tiles,
                self.baked.as_ref(),
            )?;
            self.mark_dirty_rects(&outcome.dirty_tiles);
            self.revision += 1;
        }
        Ok(outcome)
    }

    pub fn end_live_stroke(&mut self) -> bool {
        let Some(live) = self.live_stroke.take() else {
            return false;
        };
        if !live.touched_any {
            self.stack = live.pre_stroke_stack;
            return false;
        }
        self.history.push(self.stack.clone());
        self.revision += 1;
        true
    }

    pub fn cancel_live_stroke(&mut self) -> Result<bool, PaintError> {
        let Some(live) = self.live_stroke.take() else {
            return Ok(false);
        };
        self.stack = live.pre_stroke_stack;
        self.cached_composite = self.stack.compose_all(self.baked.as_ref())?;
        self.mark_full_dirty();
        self.revision += 1;
        Ok(true)
    }

    pub fn stroke_3d(
        &mut self,
        camera: &PaintCamera,
        brush: &PaintBrush,
        screen_points: &[[f32; 2]],
    ) -> Result<StrokeOutcome, PaintError> {
        let mut next = self.stack.clone();
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == brush.target_layer_id)
            .ok_or_else(|| {
                PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
            })?;
        let outcome = apply_3d_stroke(
            camera,
            &self.bvh,
            &self.uv_gbuffer,
            target,
            brush,
            screen_points,
        )?;
        if outcome.texels_touched > 0 {
            self.commit_stack(next, Some(&outcome.dirty_tiles))?;
        }
        Ok(outcome)
    }

    /// Stamp a PNG decal or stencil where the ray through `screen_point` meets the mesh,
    /// as one undoable step.
    pub fn stamp_decal_3d(
        &mut self,
        camera: &PaintCamera,
        brush: &PaintBrush,
        decal: &crate::decal::DecalImage,
        placement: &crate::decal::DecalPlacement,
        screen_point: [f32; 2],
    ) -> Result<StrokeOutcome, PaintError> {
        let mut next = self.stack.clone();
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == brush.target_layer_id)
            .ok_or_else(|| {
                PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
            })?;
        let outcome = crate::decal::apply_3d_decal(
            camera,
            &self.bvh,
            &self.uv_gbuffer,
            target,
            brush,
            decal,
            placement,
            screen_point,
        )?;
        if outcome.texels_touched > 0 {
            self.commit_stack(next, Some(&outcome.dirty_tiles))?;
        }
        Ok(outcome)
    }

    pub fn stroke_2d(
        &mut self,
        brush: &PaintBrush,
        uv_points: &[[f32; 2]],
    ) -> Result<StrokeOutcome, PaintError> {
        let mut next = self.stack.clone();
        let width = next.width;
        let height = next.height;
        let target = next
            .layers
            .iter_mut()
            .find(|layer| layer.id == brush.target_layer_id)
            .ok_or_else(|| {
                PaintError::InvalidLayer(format!("unknown layer '{}'", brush.target_layer_id))
            })?;
        let outcome = apply_2d_uv_stroke(
            width,
            height,
            self.uv_gbuffer.v_flip,
            target,
            brush,
            uv_points,
        )?;
        if outcome.texels_touched > 0 {
            self.commit_stack(next, Some(&outcome.dirty_tiles))?;
        }
        Ok(outcome)
    }

    pub fn undo(&mut self) -> Result<Vec<DirtyTileRect>, PaintError> {
        if self.live_stroke.is_some() {
            let _ = self.cancel_live_stroke();
        }
        let prev = self.stack.clone();
        let target = self
            .history
            .undo()
            .ok_or(PaintError::NothingToUndo)?
            .clone();
        let dirty = self.apply_restored_stack(&prev, target)?;
        self.mark_full_dirty();
        Ok(dirty)
    }

    pub fn redo(&mut self) -> Result<Vec<DirtyTileRect>, PaintError> {
        if self.live_stroke.is_some() {
            let _ = self.cancel_live_stroke();
        }
        let prev = self.stack.clone();
        let target = self
            .history
            .redo()
            .ok_or(PaintError::NothingToRedo)?
            .clone();
        let dirty = self.apply_restored_stack(&prev, target)?;
        self.mark_full_dirty();
        Ok(dirty)
    }

    pub fn refresh_geometry_preserving_stack(
        &mut self,
        snapshot: DrawSnapshot,
    ) -> Result<(), PaintError> {
        let bvh = MeshBvh::build(&snapshot)?;
        let v_flip = self.uv_gbuffer.v_flip;
        let uv_gbuffer = UvGBuffer::build(&bvh, self.stack.width, self.stack.height, v_flip)?;
        if self.live_stroke.is_some() {
            let _ = self.cancel_live_stroke();
        }
        self.snapshot = snapshot;
        self.bvh = bvh;
        self.uv_gbuffer = uv_gbuffer;
        self.baked = None;
        self.cached_composite = self.stack.compose_all(None)?;
        self.mark_full_dirty();
        self.revision += 1;
        Ok(())
    }

    pub fn compose_dirty(
        &mut self,
        dirty_tiles: Option<&[DirtyTileRect]>,
    ) -> Result<Vec<DirtyTileRect>, PaintError> {
        let channels = self.stack.active_channels();
        match dirty_tiles {
            Some(rects) => {
                self.stack.compose_dirty_into(
                    &mut self.cached_composite,
                    &channels,
                    rects,
                    self.baked.as_ref(),
                )?;
                Ok(rects.to_vec())
            }
            None => {
                let next_comp = self.stack.compose_all(self.baked.as_ref())?;
                let mut dirty_set = BTreeSet::new();
                for (ch, img) in &next_comp {
                    let diff = match self.cached_composite.get(ch) {
                        Some(old) => old.diff_dirty_tiles(img),
                        None => img
                            .all_tile_coords()
                            .into_iter()
                            .map(|(tx, ty)| img.tile_rect(tx, ty))
                            .collect(),
                    };
                    for rect in diff {
                        dirty_set.insert((rect.tx, rect.ty, rect));
                    }
                }
                self.cached_composite = next_comp;
                Ok(dirty_set.into_iter().map(|(_, _, rect)| rect).collect())
            }
        }
    }

    #[must_use]
    pub fn extract_dirty_tile_pixels(
        &self,
        channel: ChannelId,
        tiles: &[DirtyTileRect],
    ) -> Vec<DirtyTileRgba8> {
        let Some(img) = self.cached_composite.get(&channel) else {
            return Vec::new();
        };
        tiles
            .iter()
            .map(|rect| img.extract_tile_rgba8(rect.tx, rect.ty))
            .collect()
    }

    fn mark_dirty_rects(&mut self, rects: &[DirtyTileRect]) {
        // Height-to-normal also changes the normals one texel into neighbouring tiles.
        let widened = self.stack.widen_dirty_tiles(rects);
        if let Some(set) = &mut self.pending_dirty_tiles {
            for r in &widened {
                set.insert((r.tx, r.ty));
            }
        }
    }

    /// Turn painted height into DirectX normal detail over the Normal channel, or stop.
    /// The choice belongs to the session, not to one history step: undo keeps it.
    /// Returns whether the composite changed; with no height painted yet the setting
    /// is only stored, so starting a session does not recompose or re-upload anything.
    pub fn set_height_to_normal(
        &mut self,
        params: Option<cdmw_texel::HeightToNormal>,
    ) -> Result<bool, PaintError> {
        if self.stack.height_to_normal == params {
            return Ok(false);
        }
        self.stack.height_to_normal = params;
        if !self.stack.paints_height() {
            return Ok(false);
        }
        self.cached_composite = self.stack.compose_all(self.baked.as_ref())?;
        self.mark_full_dirty();
        self.revision += 1;
        Ok(true)
    }

    #[must_use]
    pub fn height_to_normal(&self) -> Option<cdmw_texel::HeightToNormal> {
        self.stack.height_to_normal
    }

    /// Put back layers kept from an earlier session over this session's base textures.
    /// The restored stack starts the history (there is nothing to undo past it) and
    /// every tile is recomposed and uploaded.
    pub fn restore_layers(
        &mut self,
        layers: Vec<Layer>,
        height_to_normal: Option<cdmw_texel::HeightToNormal>,
    ) -> Result<(), PaintError> {
        let mut next = self.stack.clone();
        next.layers = layers;
        next.height_to_normal = height_to_normal;
        self.stack = next;
        self.history = TexelHistory::new(self.stack.clone(), DEFAULT_MAX_HISTORY);
        self.live_stroke = None;
        self.cached_composite = self.stack.compose_all(self.baked.as_ref())?;
        self.revision += 1;
        self.mark_full_dirty();
        Ok(())
    }

    /// Install baked mesh maps read from the local cache: the UV G-buffer and BVH this
    /// session built from the same mesh stay, only the maps arrive.
    pub fn install_cached_baked_maps(&mut self, maps: BakedMeshMaps) -> Result<(), PaintError> {
        if maps.width != self.stack.width
            || maps.height != self.stack.height
            || maps.coverage_mask.len() != (maps.width as usize) * (maps.height as usize)
        {
            return Err(PaintError::InvalidLayer(
                "cached mesh maps do not match this session's size".into(),
            ));
        }
        let gbuffer = self.uv_gbuffer.clone();
        let bvh = self.bvh.clone();
        self.install_baked_maps(gbuffer, bvh, maps)
    }

    fn mark_full_dirty(&mut self) {
        self.pending_dirty_tiles = None;
    }

    pub fn mark_all_dirty(&mut self) {
        self.pending_dirty_tiles = None;
    }

    pub fn take_dirty_tiles(&mut self) -> Option<Vec<DirtyTileRect>> {
        let taken = self.pending_dirty_tiles.replace(BTreeSet::new())?;
        let w = self.stack.width;
        let h = self.stack.height;
        Some(
            taken
                .into_iter()
                .map(|(tx, ty)| {
                    let x = tx * TILE_SIZE;
                    let y = ty * TILE_SIZE;
                    DirtyTileRect {
                        tx,
                        ty,
                        x,
                        y,
                        width: w.saturating_sub(x).min(TILE_SIZE),
                        height: h.saturating_sub(y).min(TILE_SIZE),
                    }
                })
                .collect(),
        )
    }

    #[must_use]
    pub fn sample_3d_channels(
        &self,
        camera: &PaintCamera,
        screen_point: [f32; 2],
    ) -> Option<BTreeMap<ChannelId, [f32; 4]>> {
        let (origin, dir) = camera.screen_to_ray(screen_point[0], screen_point[1]);
        if dir.length_squared() <= 1e-12 {
            return None;
        }
        let hit = self
            .bvh
            .raycast(origin, dir, camera.near.max(1e-4), camera.far)?;
        let u = hit.uv.x.rem_euclid(1.0);
        let raw_v = if self.uv_gbuffer.v_flip {
            1.0 - hit.uv.y
        } else {
            hit.uv.y
        };
        let v = raw_v.rem_euclid(1.0);
        let w = self.stack.width;
        let h = self.stack.height;
        let px = ((u * w as f32).floor() as u32).min(w.saturating_sub(1));
        let py = ((v * h as f32).floor() as u32).min(h.saturating_sub(1));
        Some(
            self.cached_composite
                .iter()
                .map(|(&ch, img)| (ch, img.get_pixel(px, py).map(u16_to_f32)))
                .collect(),
        )
    }

    #[must_use]
    pub fn extract_dirty_rgba8_tiles(
        &self,
        channel: ChannelId,
        rects: &[DirtyTileRect],
    ) -> Vec<DirtyTileRgba8> {
        if let Some(img) = self.cached_composite.get(&channel) {
            return rects
                .iter()
                .map(|rect| img.extract_tile_rgba8(rect.tx, rect.ty))
                .collect();
        }
        let def = channel.default_pixel_u16().map(u16_to_u8);
        rects
            .iter()
            .map(|rect| {
                let count = (rect.width as usize) * (rect.height as usize);
                let mut pixels = Vec::with_capacity(count * 4);
                for _ in 0..count {
                    pixels.extend_from_slice(&def);
                }
                DirtyTileRgba8 {
                    rect: *rect,
                    pixels,
                }
            })
            .collect()
    }

    #[must_use]
    pub fn extract_dirty_packed_material_tiles(
        &self,
        rects: &[DirtyTileRect],
    ) -> Vec<DirtyTileRgba8> {
        let w = self.stack.width as usize;
        let rough = self.cached_composite.get(&ChannelId::Roughness);
        let metal = self.cached_composite.get(&ChannelId::Metalness);
        let def_r = ChannelId::Roughness.default_pixel_u16()[0];
        let def_m = ChannelId::Metalness.default_pixel_u16()[0];
        let base_mat = self.stack.source_material_rgba8.as_deref();

        rects
            .iter()
            .map(|rect| {
                let mut pixels = Vec::with_capacity((rect.width * rect.height * 4) as usize);
                let tile_r = rough.and_then(|img| img.tile_arc(rect.tx, rect.ty));
                let tile_m = metal.and_then(|img| img.tile_arc(rect.tx, rect.ty));
                for row in 0..rect.height {
                    let gy = (rect.y + row) as usize;
                    let r_base = (row as usize) * (TILE_SIZE as usize);
                    for col in 0..rect.width {
                        let gx = (rect.x + col) as usize;
                        let tidx = r_base + (col as usize);
                        let rv = tile_r.as_ref().map_or(def_r, |t| t[tidx][0]);
                        let mv = tile_m.as_ref().map_or(def_m, |t| t[tidx][0]);
                        let goff = (gy * w + gx) * 4;
                        let (r_byte, a_byte) = match base_mat {
                            Some(src) if goff + 3 < src.len() => (src[goff], src[goff + 3]),
                            _ => (255, 255),
                        };
                        pixels.push(r_byte);
                        pixels.push(u16_to_u8(rv));
                        pixels.push(u16_to_u8(mv));
                        pixels.push(a_byte);
                    }
                }
                DirtyTileRgba8 {
                    rect: *rect,
                    pixels,
                }
            })
            .collect()
    }

    pub fn export_packed_maps(&self, dilation_radius: u32) -> Result<PackedExportMaps, PaintError> {
        let w = self.stack.width;
        let h = self.stack.height;
        let mask = &self.uv_gbuffer.coverage_mask;

        let opacity_rgba8 = match self.cached_composite.get(&ChannelId::Opacity) {
            Some(img) => {
                let dilated = dilate_rgba16(img, mask, dilation_radius, false)?;
                Some(dilated.to_rgba8())
            }
            None => None,
        };

        let mut albedo_rgba8 = match self.cached_composite.get(&ChannelId::BaseColor) {
            Some(img) => {
                let dilated = dilate_rgba16(img, mask, dilation_radius, true)?;
                Some(dilated.to_rgba8())
            }
            None => None,
        };
        if let (Some(albedo), Some(opacity)) = (&mut albedo_rgba8, &opacity_rgba8) {
            for (apx, opx) in albedo.chunks_exact_mut(4).zip(opacity.chunks_exact(4)) {
                apx[3] = ((u16::from(apx[3]) * u16::from(opx[0]) + 127) / 255) as u8;
            }
        }

        let normal_rgba8 = match self.cached_composite.get(&ChannelId::Normal) {
            Some(img) => {
                let dilated = cdmw_texel::tile::dilate_normal_rgba16(img, mask, dilation_radius)?;
                Some(dilated.to_rgba8())
            }
            None => None,
        };

        let emissive_rgba8 = match self.cached_composite.get(&ChannelId::Emissive) {
            Some(img) => {
                let dilated = dilate_rgba16(img, mask, dilation_radius, false)?;
                Some(dilated.to_rgba8())
            }
            None => None,
        };

        let material_rgba8 = if self.stack.source_material_rgba8.is_some()
            || self.cached_composite.contains_key(&ChannelId::Roughness)
            || self.cached_composite.contains_key(&ChannelId::Metalness)
        {
            let default_r =
                Rgba16TileImage::new_filled(w, h, ChannelId::Roughness.default_pixel_u16())?;
            let default_m =
                Rgba16TileImage::new_filled(w, h, ChannelId::Metalness.default_pixel_u16())?;
            let rough = self
                .cached_composite
                .get(&ChannelId::Roughness)
                .unwrap_or(&default_r);
            let metal = self
                .cached_composite
                .get(&ChannelId::Metalness)
                .unwrap_or(&default_m);
            let dilated_r = dilate_rgba16(rough, mask, dilation_radius, false)?;
            let dilated_m = dilate_rgba16(metal, mask, dilation_radius, false)?;
            Some(pack_crimson_desert_material_rgba8(
                w,
                h,
                &dilated_r,
                &dilated_m,
                self.stack.source_material_rgba8.as_deref(),
            )?)
        } else {
            None
        };

        Ok(PackedExportMaps {
            width: w,
            height: h,
            albedo_rgba8,
            normal_rgba8,
            material_rgba8,
            emissive_rgba8,
            opacity_rgba8,
        })
    }

    pub fn handle_jsonl_line(&mut self, line: &str) -> String {
        let parsed: Result<PaintCommand, _> = serde_json::from_str(line);
        let response = match parsed {
            Ok(cmd) => self.dispatch_command(cmd),
            Err(err) => self.error_response(err.to_string()),
        };
        serde_json::to_string(&response).unwrap_or_else(|err| {
            format!(
                "{{\"protocol\":\"{PAINT_PROTOCOL_VERSION}\",\"ok\":false,\"error\":\"serialization failed: {err}\"}}"
            )
        })
    }

    fn dispatch_command(&mut self, cmd: PaintCommand) -> PaintResponse {
        match cmd {
            PaintCommand::GetState => self.ok_response(0, 0, Vec::new(), None),
            PaintCommand::BakeMaps { config } => match self.bake_maps(config.unwrap_or_default()) {
                Ok(()) => self.ok_response(0, 0, Vec::new(), None),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::AddFillLayer {
                id,
                name,
                values,
                projection,
                noise,
                channel_blends,
                opacity,
                mask,
            } => match self.add_fill_layer(
                id,
                name,
                values,
                projection,
                noise,
                channel_blends,
                opacity,
                mask.map(Into::into),
            ) {
                Ok(()) => self.ok_response(0, 0, Vec::new(), None),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::AddPaintLayer {
                id,
                name,
                channel_blends,
                opacity,
            } => match self.add_paint_layer(id, name, channel_blends, opacity) {
                Ok(()) => self.ok_response(0, 0, Vec::new(), None),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::SetLayerVisibility { layer_id, visible } => {
                match self.set_layer_visibility(&layer_id, visible) {
                    Ok(()) => self.ok_response(0, 0, Vec::new(), None),
                    Err(err) => self.error_response(err.to_string()),
                }
            }
            PaintCommand::Stroke3d {
                camera,
                brush,
                screen_points,
            } => match self.stroke_3d(&camera, &brush, &screen_points) {
                Ok(out) => self.ok_response(
                    out.stamps_applied,
                    out.texels_touched,
                    out.dirty_tiles,
                    None,
                ),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::Stroke2d { brush, uv_points } => {
                match self.stroke_2d(&brush, &uv_points) {
                    Ok(out) => self.ok_response(
                        out.stamps_applied,
                        out.texels_touched,
                        out.dirty_tiles,
                        None,
                    ),
                    Err(err) => self.error_response(err.to_string()),
                }
            }
            PaintCommand::Undo => match self.undo() {
                Ok(dirty) => self.ok_response(0, 0, dirty, None),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::Redo => match self.redo() {
                Ok(dirty) => self.ok_response(0, 0, dirty, None),
                Err(err) => self.error_response(err.to_string()),
            },
            PaintCommand::ComposeDirty { dirty_tiles } => {
                match self.compose_dirty(dirty_tiles.as_deref()) {
                    Ok(dirty) => self.ok_response(0, 0, dirty, None),
                    Err(err) => self.error_response(err.to_string()),
                }
            }
            PaintCommand::ExportPackedMaps { dilation_radius } => {
                match self.export_packed_maps(dilation_radius) {
                    Ok(packed) => {
                        let mat_hash = packed.material_rgba8.as_deref().map(sha256_bytes);
                        self.ok_response(0, 0, Vec::new(), mat_hash)
                    }
                    Err(err) => self.error_response(err.to_string()),
                }
            }
        }
    }

    fn commit_stack(
        &mut self,
        next: TextureSetStack,
        dirty_tiles: Option<&[DirtyTileRect]>,
    ) -> Result<(), PaintError> {
        let channels = next.active_channels();
        let mut marked: Option<&[DirtyTileRect]> = None;
        match dirty_tiles {
            Some(rects) if !rects.is_empty() => {
                next.compose_dirty_into(
                    &mut self.cached_composite,
                    &channels,
                    rects,
                    self.baked.as_ref(),
                )?;
                marked = Some(rects);
            }
            _ => {
                self.cached_composite = next.compose_all(self.baked.as_ref())?;
                self.mark_full_dirty();
            }
        }
        self.stack = next.clone();
        // Marked against the new stack: its first height stroke widens the upload too.
        if let Some(rects) = marked {
            self.mark_dirty_rects(rects);
        }
        self.history.push(next);
        self.revision += 1;
        Ok(())
    }

    fn apply_restored_stack(
        &mut self,
        prev: &TextureSetStack,
        mut target: TextureSetStack,
    ) -> Result<Vec<DirtyTileRect>, PaintError> {
        target.height_to_normal = self.stack.height_to_normal;
        // A channel the restored stack no longer paints (the first stroke created it) is
        // recomposed too, back to its default, instead of keeping the undone pixels.
        let target_active = target.active_channels();
        let mut channels = target_active.clone();
        for ch in prev.active_channels() {
            if !channels.contains(&ch) {
                channels.push(ch);
            }
        }
        let keep_restored_channel = |ch: &ChannelId| {
            target_active.contains(ch)
                || matches!(
                    ch,
                    ChannelId::BaseColor | ChannelId::Roughness | ChannelId::Metalness
                )
        };
        if let Some(mut dirty) = diff_single_paint_layer_tiles(prev, &target) {
            if prev.synthesizes_normal() {
                dirty = prev.widen_dirty_tiles(&dirty);
            } else if target.synthesizes_normal() {
                dirty = target.widen_dirty_tiles(&dirty);
            }
            if !dirty.is_empty() {
                target.compose_dirty_into(
                    &mut self.cached_composite,
                    &channels,
                    &dirty,
                    self.baked.as_ref(),
                )?;
            }
            self.cached_composite
                .retain(|ch, _| keep_restored_channel(ch));
            self.stack = target;
            self.revision += 1;
            return Ok(dirty);
        }
        let mut next_comp = target.compose_tiles(&channels, None, self.baked.as_ref())?;
        let mut dirty_set = BTreeSet::new();
        for (ch, img) in &next_comp {
            let diff = match self.cached_composite.get(ch) {
                Some(old) => old.diff_dirty_tiles(img),
                None => img
                    .all_tile_coords()
                    .into_iter()
                    .map(|(tx, ty)| img.tile_rect(tx, ty))
                    .collect(),
            };
            for rect in diff {
                dirty_set.insert((rect.tx, rect.ty, rect));
            }
        }
        next_comp.retain(|ch, _| keep_restored_channel(ch));
        self.cached_composite = next_comp;
        self.stack = target;
        self.revision += 1;
        Ok(dirty_set.into_iter().map(|(_, _, rect)| rect).collect())
    }

    fn channel_fingerprints(&self) -> BTreeMap<ChannelId, String> {
        self.cached_composite
            .iter()
            .map(|(&ch, img)| (ch, img.sha256()))
            .collect()
    }

    fn ok_response(
        &self,
        stamps_applied: usize,
        texels_touched: usize,
        dirty_tiles: Vec<DirtyTileRect>,
        packed_material_sha256: Option<String>,
    ) -> PaintResponse {
        PaintResponse {
            protocol: PAINT_PROTOCOL_VERSION.to_owned(),
            ok: true,
            revision: self.revision,
            history_index: self.history.index(),
            history_len: self.history.len(),
            baked: self.baked.is_some(),
            stamps_applied,
            texels_touched,
            dirty_tiles,
            channel_fingerprints: self.channel_fingerprints(),
            packed_material_sha256,
            error: None,
        }
    }

    fn error_response(&self, message: String) -> PaintResponse {
        PaintResponse {
            protocol: PAINT_PROTOCOL_VERSION.to_owned(),
            ok: false,
            revision: self.revision,
            history_index: self.history.index(),
            history_len: self.history.len(),
            baked: self.baked.is_some(),
            stamps_applied: 0,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
            channel_fingerprints: self.channel_fingerprints(),
            packed_material_sha256: None,
            error: Some(message),
        }
    }
}

fn diff_single_paint_layer_tiles(
    prev: &TextureSetStack,
    next: &TextureSetStack,
) -> Option<Vec<DirtyTileRect>> {
    if prev.layers.len() != next.layers.len() {
        return None;
    }
    let mut changed_idx: Option<usize> = None;
    for (idx, (a, b)) in prev.layers.iter().zip(next.layers.iter()).enumerate() {
        if a == b {
            continue;
        }
        if changed_idx.is_some() {
            return None;
        }
        changed_idx = Some(idx);
    }
    let idx = changed_idx?;
    let layer_a = &prev.layers[idx];
    let layer_b = &next.layers[idx];
    if layer_a.visible != layer_b.visible
        || (layer_a.opacity - layer_b.opacity).abs() > f32::EPSILON
        || layer_a.channel_blends != layer_b.channel_blends
        || layer_a.mask_enabled != layer_b.mask_enabled
        || layer_a.mask != layer_b.mask
    {
        return None;
    }
    let (LayerKind::Paint { channels: ch_a }, LayerKind::Paint { channels: ch_b }) =
        (&layer_a.kind, &layer_b.kind)
    else {
        return None;
    };

    let mut dirty = BTreeMap::new();
    for ch in ch_a.keys().chain(ch_b.keys()) {
        match (ch_a.get(ch), ch_b.get(ch)) {
            (Some(ia), Some(ib)) => {
                for rect in ia.diff_dirty_tiles(ib) {
                    dirty.insert((rect.tx, rect.ty), rect);
                }
            }
            (Some(only), None) | (None, Some(only)) => {
                for (tx, ty) in only.all_tile_coords() {
                    if only.tile_arc(tx, ty).is_some() {
                        let rect = only.tile_rect(tx, ty);
                        dirty.insert((rect.tx, rect.ty), rect);
                    }
                }
            }
            (None, None) => {}
        }
    }
    Some(dirty.into_values().collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use cdmw_bake::BakeConfig;
    use cdmw_mesh::DrawSnapshot;

    fn unit_quad_snapshot() -> DrawSnapshot {
        DrawSnapshot {
            mesh_identity: 1,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [-1.0, -1.0, 0.0],
                [1.0, -1.0, 0.0],
                [1.0, 1.0, 0.0],
                [-1.0, 1.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 4],
            uvs: vec![[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3],
            triangle_materials: vec![0, 0],
            selected_vertices: Vec::new(),
            fingerprint: "unit-quad".to_owned(),
        }
    }

    fn make_brush(channels: BTreeMap<ChannelId, [f32; 4]>) -> PaintBrush {
        PaintBrush {
            world_radius: 0.5,
            uv_radius_px: 4.0,
            hardness: 1.0,
            opacity: 1.0,
            flow: 1.0,
            spacing: 0.25,
            backface_cull: false,
            occlusion_cull: false,
            channels,
            target_layer_id: "paint_1".to_owned(),
            paint_mask: false,
            erase: false,
            symmetry_x: false,
        }
    }

    fn flat_session() -> PaintSession {
        let albedo = vec![128u8; 16 * 16 * 4];
        let stack = TextureSetStack::from_crimson_desert_maps(16, 16, Some(&albedo), None, None)
            .expect("stack");
        let mut session = PaintSession::new(unit_quad_snapshot(), stack, false).expect("session");
        session
            .add_paint_layer(
                "paint_1".to_owned(),
                "Paint 1".to_owned(),
                BTreeMap::new(),
                1.0,
            )
            .expect("paint layer");
        session
    }

    #[test]
    fn cancel_live_stroke_restores_layer_without_pushing_history_or_mutating_composite() {
        let mut session = flat_session();
        let before = session
            .cached_composite()
            .get(&ChannelId::BaseColor)
            .unwrap()
            .to_rgba8();
        let history_before = session.history.index();

        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::BaseColor, [1.0, 0.0, 0.0, 1.0]);
        let brush = make_brush(channels);

        session.begin_live_stroke();
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("continue");
        let mid = session
            .cached_composite()
            .get(&ChannelId::BaseColor)
            .unwrap()
            .to_rgba8();
        assert_ne!(before, mid);

        assert!(session.cancel_live_stroke().expect("cancel"));
        assert_eq!(session.history.index(), history_before);
        let after = session
            .cached_composite()
            .get(&ChannelId::BaseColor)
            .unwrap()
            .to_rgba8();
        assert_eq!(before, after);

        // Calling undo while a live stroke is active cancels it (and then undoes any committed layer step).
        session.begin_live_stroke();
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("continue 2");
        let _ = session
            .undo()
            .expect("cancel live stroke and undo paint_1 creation");
        assert!(matches!(session.undo(), Err(PaintError::NothingToUndo)));
        let after_undo = session
            .cached_composite()
            .get(&ChannelId::BaseColor)
            .unwrap()
            .to_rgba8();
        assert_eq!(before, after_undo);
    }

    #[test]
    fn continuous_live_2d_stroke_respects_opacity_cap_instead_of_restamping() {
        let mut session = flat_session();
        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::BaseColor, [1.0, 0.0, 0.0, 1.0]);
        let mut brush = make_brush(channels);
        brush.opacity = 0.25;
        brush.flow = 0.5;

        session.begin_live_stroke();
        for i in 0..8 {
            let u = 0.2 + (i as f32) * 0.04;
            session
                .continue_live_stroke_2d(&brush, [u, 0.5])
                .expect("step");
        }
        assert!(session.end_live_stroke());

        let layer = session
            .stack()
            .layers
            .iter()
            .find(|l| l.id == "paint_1")
            .expect("layer");
        let ch = match &layer.kind {
            LayerKind::Paint { channels } => channels.get(&ChannelId::BaseColor).expect("base"),
            _ => unreachable!(),
        };
        let mut max_alpha = 0_u16;
        for px in ch.to_rgba8().chunks_exact(4) {
            max_alpha = max_alpha.max(u16::from(px[3]));
        }
        // Opacity = 0.25 => max alpha ~ 64/255 (never saturates to 255 despite overlapping steps).
        assert!(max_alpha > 10 && max_alpha <= 72, "max_alpha={max_alpha}");
    }

    #[test]
    fn undo_after_disabling_height_to_normal_prunes_stale_synthesized_normal() {
        let mut session = flat_session();
        session
            .set_height_to_normal(Some(cdmw_texel::HeightToNormal::default()))
            .expect("h2n on");
        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::Height, [1.0, 1.0, 1.0, 1.0]);
        let brush = make_brush(channels);

        session.begin_live_stroke();
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("dab");
        assert!(session.end_live_stroke());
        assert!(session.cached_composite().contains_key(&ChannelId::Normal));

        session.undo().expect("undo");
        assert!(
            !session.cached_composite().contains_key(&ChannelId::Normal),
            "synthesized normal must be pruned after undoing only height layer"
        );
        let _ = BakeConfig::default();
    }

    #[test]
    fn refresh_geometry_preserving_stack_updates_snapshot_and_keeps_layers() {
        let mut session = flat_session();
        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::BaseColor, [0.05, 0.8, 0.1, 1.0]);
        let brush = make_brush(channels);
        session.begin_live_stroke();
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("dab");
        assert!(session.end_live_stroke());

        let mut moved = unit_quad_snapshot();
        moved.positions[0][2] = 0.5;
        moved.draw_revision = 2;
        moved.topology_generation = 2;
        session
            .refresh_geometry_preserving_stack(moved)
            .expect("refresh");
        assert_eq!(session.snapshot().draw_revision, 2);
        assert!(session.stack().layers.iter().any(|l| l.id == "paint_1"));
    }

    #[test]
    fn decreasing_opacity_mid_stroke_does_not_thin_painted_coverage() {
        let mut session = flat_session();
        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::BaseColor, [1.0, 0.0, 0.0, 1.0]);
        let mut brush = make_brush(channels);
        brush.uv_radius_px = 4.0;
        brush.opacity = 0.9;
        brush.flow = 1.0;
        session.begin_live_stroke();
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("step1");
        brush.opacity = 0.2;
        session
            .continue_live_stroke_2d(&brush, [0.5, 0.5])
            .expect("step2");
        assert!(session.end_live_stroke());
        let layer = session
            .stack()
            .layers
            .iter()
            .find(|l| l.id == "paint_1")
            .expect("layer");
        let ch = match &layer.kind {
            LayerKind::Paint { channels } => channels.get(&ChannelId::BaseColor).expect("base"),
            _ => unreachable!(),
        };
        let max_alpha = ch
            .to_rgba8()
            .chunks_exact(4)
            .map(|px| px[3])
            .max()
            .unwrap_or(0);
        assert!(
            max_alpha >= 210,
            "expected >=210 alpha preserved, got {max_alpha}"
        );
    }

    #[test]
    fn live_3d_first_click_uses_single_texel_fallback_and_keeps_decreasing_opacity() {
        let mut session = flat_session();
        let camera = PaintCamera {
            eye: [0.0, 0.0, 2.0],
            target: [0.0, 0.0, 0.0],
            up: [0.0, 1.0, 0.0],
            fov_y_radians: std::f32::consts::FRAC_PI_4,
            near: 0.1,
            far: 100.0,
            viewport_width: 256,
            viewport_height: 256,
        };
        let mut channels = BTreeMap::new();
        channels.insert(ChannelId::BaseColor, [0.0, 1.0, 0.0, 1.0]);
        let mut brush = make_brush(channels);
        brush.world_radius = 0.0001;
        brush.opacity = 0.9;
        brush.flow = 1.0;

        session.begin_live_stroke();
        let first = session
            .continue_live_stroke_3d(&camera, &brush, [128.0, 128.0])
            .expect("first click");
        assert!(
            first.texels_touched >= 1,
            "single-texel fallback must hit on click"
        );
        brush.opacity = 0.2;
        session
            .continue_live_stroke_3d(&camera, &brush, [128.0, 128.0])
            .expect("lower pressure step");
        assert!(session.end_live_stroke());
        let layer = session
            .stack()
            .layers
            .iter()
            .find(|l| l.id == "paint_1")
            .expect("layer");
        let ch = match &layer.kind {
            LayerKind::Paint { channels } => channels.get(&ChannelId::BaseColor).expect("base"),
            _ => unreachable!(),
        };
        let max_alpha = ch
            .to_rgba8()
            .chunks_exact(4)
            .map(|px| px[3])
            .max()
            .unwrap_or(0);
        assert!(
            max_alpha >= 210,
            "expected >=210 alpha preserved, got {max_alpha}"
        );
    }

    #[test]
    fn refresh_geometry_preserving_stack_is_atomic_on_error_and_rebuilds_composite() {
        let mut session = flat_session();
        let mut bad = unit_quad_snapshot();
        bad.indices.clear();
        session.begin_live_stroke();
        assert!(session.refresh_geometry_preserving_stack(bad).is_err());
        assert!(session.live_stroke.is_some());
        assert_eq!(session.snapshot().draw_revision, 1);

        let before_rev = session.revision();
        let mut moved = unit_quad_snapshot();
        moved.positions[0][2] = 0.25;
        moved.draw_revision = 5;
        session
            .refresh_geometry_preserving_stack(moved)
            .expect("valid refresh");
        assert!(session.revision() > before_rev);
        assert!(session.live_stroke.is_none());
    }

    #[test]
    fn undo_prunes_newly_created_non_normal_channels_from_cached_composite() {
        let mut session = flat_session();
        assert!(
            !session
                .cached_composite()
                .contains_key(&ChannelId::Emissive)
        );
        let mut em_img =
            Rgba16TileImage::new_filled(16, 16, ChannelId::Emissive.default_pixel_u16())
                .expect("emissive image");
        em_img.set_pixel(4, 4, [65_535, 0, 0, 65_535]);
        let next_stack = {
            let mut s = session.stack().clone();
            s.layers.push(cdmw_texel::Layer {
                id: "paint_em".to_owned(),
                name: "Emissive".to_owned(),
                visible: true,
                opacity: 1.0,
                kind: LayerKind::Paint {
                    channels: BTreeMap::from([(ChannelId::Emissive, em_img)]),
                },
                channel_blends: BTreeMap::new(),
                mask: None,
                mask_enabled: true,
            });
            s
        };
        session.commit_stack(next_stack, None).expect("commit");
        assert!(
            session
                .cached_composite()
                .contains_key(&ChannelId::Emissive)
        );
        session.undo().expect("undo");
        assert!(
            !session
                .cached_composite()
                .contains_key(&ChannelId::Emissive),
            "undone Emissive channel must be pruned from cached_composite"
        );
    }
}
