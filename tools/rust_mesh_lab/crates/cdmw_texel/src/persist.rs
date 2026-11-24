//! Keep a layer stack as a compact manifest plus sparse, content-addressed tiles.
//!
//! Only what cannot be made again is kept: the layers' own settings and the tiles a
//! stroke allocated (a tile no stroke touched is the image's default pixel and is not
//! written). The base textures come back from the game files, the baked mesh maps from
//! the mesh, and the UV G-buffer is rebuilt at every session start; none of them is part
//! of the kept edit. Each tile is a file named by the SHA-256 of its pixels, so a save
//! writes only tiles it has not written before and identical tiles are kept once.

use crate::height_normal::HeightToNormal;
use crate::stack::{
    BakedMeshMaps, BlendMode, ChannelId, Layer, LayerKind, MaskGenerator, NoiseParams,
    ProjectionMode, TextureSetStack,
};
use crate::tile::{TILE_PIXELS, TILE_SIZE, TileImage};
use cdmw_evidence::sha256_bytes;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};
use std::sync::Arc;
use thiserror::Error;

/// The `schema` of one part's kept layer stack.
pub const LAYER_STACK_SCHEMA: &str = "cdmw_pbr_paint_layers_v1";
/// The extension of a kept tile (`<sha256>.t16`).
pub const TILE_FILE_EXTENSION: &str = "t16";
const TILE_MAGIC: &[u8; 8] = b"CDMWT16\x01";
const BAKED_MAGIC: &[u8; 8] = b"CDMWBKM\x01";
/// More layers than the panel ever makes; a manifest past it is refused.
pub const MAX_KEPT_LAYERS: usize = 256;

#[derive(Debug, Error)]
pub enum PersistError {
    #[error("unsupported kept layer stack schema {0:?}")]
    Schema(String),
    #[error("kept layers are {kept_w}x{kept_h}, the session is {width}x{height}")]
    Dimensions {
        kept_w: u32,
        kept_h: u32,
        width: u32,
        height: u32,
    },
    #[error("kept layer stack is invalid: {0}")]
    Invalid(String),
    #[error("kept tile {0} is missing")]
    MissingTile(String),
    #[error("kept tile {sha} is damaged: {reason}")]
    DamagedTile { sha: String, reason: String },
    #[error("baked map cache is invalid: {0}")]
    BakedCache(String),
}

/// One part's layer stack as it is kept: settings only, tiles by name.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LayerStackManifest {
    pub schema: String,
    pub width: u32,
    pub height: u32,
    pub tile_size: u32,
    #[serde(default)]
    pub height_to_normal: Option<HeightToNormal>,
    pub layers: Vec<LayerRecord>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LayerRecord {
    pub id: String,
    pub name: String,
    pub visible: bool,
    pub opacity: f32,
    #[serde(default)]
    pub channel_blends: BTreeMap<ChannelId, BlendMode>,
    #[serde(default)]
    pub mask_enabled: bool,
    #[serde(default)]
    pub mask: Option<MaskRecord>,
    pub content: LayerContent,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum LayerContent {
    Fill {
        values: BTreeMap<ChannelId, [f32; 4]>,
        projection: ProjectionMode,
        #[serde(default)]
        noise: Option<NoiseParams>,
    },
    Paint {
        channels: BTreeMap<ChannelId, SparseImageRecord>,
    },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum MaskRecord {
    CurvatureEdgeWear {
        intensity: f32,
        contrast: f32,
        invert: bool,
    },
    AmbientOcclusionCavity {
        intensity: f32,
        threshold: f32,
        invert: bool,
    },
    WorldNormalDirection {
        axis: [f32; 3],
        sharpness: f32,
        bias: f32,
    },
    PaintMask {
        image: SparseImageRecord,
    },
}

impl MaskRecord {
    /// Whether the mask reads the baked mesh maps (and so needs a bake to show).
    #[must_use]
    pub fn needs_baked_maps(&self) -> bool {
        !matches!(self, Self::PaintMask { .. })
    }
}

/// A tile image's default pixel and the tiles that differ from it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SparseImageRecord {
    pub components: u8,
    pub default_pixel: Vec<u16>,
    pub tiles: Vec<TileRecord>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TileRecord {
    pub tx: u32,
    pub ty: u32,
    pub sha256: String,
}

impl LayerStackManifest {
    /// Every tile the manifest names, once each.
    #[must_use]
    pub fn tile_names(&self) -> Vec<String> {
        let mut names: Vec<String> = self
            .images()
            .flat_map(|image| image.tiles.iter().map(|tile| tile.sha256.clone()))
            .collect();
        names.sort();
        names.dedup();
        names
    }

    /// Whether a layer's mask reads the baked mesh maps.
    #[must_use]
    pub fn needs_baked_maps(&self) -> bool {
        self.layers.iter().any(|layer| {
            layer
                .mask
                .as_ref()
                .is_some_and(MaskRecord::needs_baked_maps)
        })
    }

    fn images(&self) -> impl Iterator<Item = &SparseImageRecord> {
        self.layers.iter().flat_map(|layer| {
            let paint: Vec<&SparseImageRecord> = match &layer.content {
                LayerContent::Paint { channels } => channels.values().collect(),
                LayerContent::Fill { .. } => Vec::new(),
            };
            let mask = match &layer.mask {
                Some(MaskRecord::PaintMask { image }) => Some(image),
                _ => None,
            };
            paint.into_iter().chain(mask)
        })
    }
}

/// A stack's manifest and the bytes of every tile it names (name -> file bytes).
#[derive(Debug, Clone, Default)]
pub struct EncodedLayerStack {
    pub manifest: Option<LayerStackManifest>,
    pub tiles: BTreeMap<String, Vec<u8>>,
}

/// Tiles already named, by their shared buffer's address (the `Arc` keeps it alive).
type NamedTiles<const N: usize> = HashMap<usize, (Arc<Vec<[u16; N]>>, String)>;

/// Remembers the name of each tile already hashed, by the tile's shared buffer, so a
/// save after one stroke hashes and compresses only the tiles that stroke changed.
#[derive(Debug, Default)]
pub struct TileNameMemo {
    one: NamedTiles<1>,
    four: NamedTiles<4>,
}

impl TileNameMemo {
    #[must_use]
    pub fn len(&self) -> usize {
        self.one.len() + self.four.len()
    }

    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

trait MemoSlot<const N: usize> {
    fn slot(memo: &mut TileNameMemo) -> &mut NamedTiles<N>;
}

struct Slot;

impl MemoSlot<1> for Slot {
    fn slot(memo: &mut TileNameMemo) -> &mut NamedTiles<1> {
        &mut memo.one
    }
}

impl MemoSlot<4> for Slot {
    fn slot(memo: &mut TileNameMemo) -> &mut NamedTiles<4> {
        &mut memo.four
    }
}

fn tile_raw_le<const N: usize>(tile: &[[u16; N]]) -> Vec<u8> {
    let mut raw = Vec::with_capacity(tile.len() * N * 2);
    for px in tile {
        for value in px {
            raw.extend_from_slice(&value.to_le_bytes());
        }
    }
    raw
}

/// A tile's name: the SHA-256 of its component count and little-endian pixels.
#[must_use]
pub fn tile_name<const N: usize>(tile: &[[u16; N]]) -> String {
    let mut bytes = Vec::with_capacity(1 + tile.len() * N * 2);
    bytes.push(N as u8);
    bytes.extend_from_slice(&tile_raw_le(tile));
    sha256_bytes(&bytes)
}

/// A tile file: magic, component count, tile size, then the LZ4-compressed pixels.
#[must_use]
pub fn encode_tile_file<const N: usize>(tile: &[[u16; N]]) -> Vec<u8> {
    let compressed = lz4_flex::compress_prepend_size(&tile_raw_le(tile));
    let mut out = Vec::with_capacity(16 + compressed.len());
    out.extend_from_slice(TILE_MAGIC);
    out.push(N as u8);
    out.extend_from_slice(&[0, 0, 0]);
    out.extend_from_slice(&TILE_SIZE.to_le_bytes());
    out.extend_from_slice(&compressed);
    out
}

/// Read a tile file and check that its pixels are the ones its name promises.
pub fn decode_tile_file<const N: usize>(
    sha: &str,
    bytes: &[u8],
) -> Result<Vec<[u16; N]>, PersistError> {
    let damaged = |reason: &str| PersistError::DamagedTile {
        sha: sha.to_owned(),
        reason: reason.to_owned(),
    };
    if bytes.len() < 16 || &bytes[..8] != TILE_MAGIC {
        return Err(damaged("not a CDMW tile"));
    }
    if usize::from(bytes[8]) != N {
        return Err(damaged("wrong channel count"));
    }
    let size = u32::from_le_bytes([bytes[12], bytes[13], bytes[14], bytes[15]]);
    if size != TILE_SIZE {
        return Err(damaged("wrong tile size"));
    }
    let raw = lz4_flex::decompress_size_prepended(&bytes[16..])
        .map_err(|err| damaged(&err.to_string()))?;
    if raw.len() != TILE_PIXELS * N * 2 {
        return Err(damaged("wrong pixel count"));
    }
    let mut tile = vec![[0_u16; N]; TILE_PIXELS];
    for (index, chunk) in raw.chunks_exact(2).enumerate() {
        tile[index / N][index % N] = u16::from_le_bytes([chunk[0], chunk[1]]);
    }
    if tile_name(&tile) != sha {
        return Err(damaged("contents do not match the name"));
    }
    Ok(tile)
}

struct EncodeState<'a> {
    memo: &'a mut TileNameMemo,
    seen: Vec<usize>,
    /// The files of tiles the folder does not hold yet, by name.
    tiles: BTreeMap<String, Vec<u8>>,
    have_tile: &'a dyn Fn(&str) -> bool,
}

fn encode_image<const N: usize>(
    image: &TileImage<N>,
    state: &mut EncodeState<'_>,
) -> SparseImageRecord
where
    Slot: MemoSlot<N>,
{
    let mut records = Vec::new();
    for (tx, ty) in image.all_tile_coords() {
        let Some(arc) = image.tile_arc(tx, ty) else {
            continue;
        };
        let key = Arc::as_ptr(arc) as usize;
        state.seen.push(key);
        let slot = <Slot as MemoSlot<N>>::slot(state.memo);
        let name = match slot.get(&key) {
            Some((_, name)) => name.clone(),
            None => {
                let name = tile_name(arc);
                slot.insert(key, (Arc::clone(arc), name.clone()));
                name
            }
        };
        if !state.tiles.contains_key(&name) && !(state.have_tile)(&name) {
            state.tiles.insert(name.clone(), encode_tile_file(arc));
        }
        records.push(TileRecord {
            tx,
            ty,
            sha256: name,
        });
    }
    SparseImageRecord {
        components: N as u8,
        default_pixel: image.default_pixel().to_vec(),
        tiles: records,
    }
}

fn mask_record(mask: &MaskGenerator, state: &mut EncodeState<'_>) -> MaskRecord {
    match mask {
        MaskGenerator::CurvatureEdgeWear {
            intensity,
            contrast,
            invert,
        } => MaskRecord::CurvatureEdgeWear {
            intensity: *intensity,
            contrast: *contrast,
            invert: *invert,
        },
        MaskGenerator::AmbientOcclusionCavity {
            intensity,
            threshold,
            invert,
        } => MaskRecord::AmbientOcclusionCavity {
            intensity: *intensity,
            threshold: *threshold,
            invert: *invert,
        },
        MaskGenerator::WorldNormalDirection {
            axis,
            sharpness,
            bias,
        } => MaskRecord::WorldNormalDirection {
            axis: *axis,
            sharpness: *sharpness,
            bias: *bias,
        },
        MaskGenerator::PaintMask(image) => MaskRecord::PaintMask {
            image: encode_image(image, state),
        },
    }
}

/// The manifest of `stack`'s layers and the names of the tiles they hold.
///
/// Tile files are made only for names `have_tile` does not already know, so a save
/// writes the new tiles alone. The memo is pruned to the tiles this stack still holds.
pub fn encode_layer_stack(
    stack: &TextureSetStack,
    memo: &mut TileNameMemo,
    have_tile: impl Fn(&str) -> bool,
) -> EncodedLayerStack {
    let mut state = EncodeState {
        memo,
        seen: Vec::new(),
        tiles: BTreeMap::new(),
        have_tile: &have_tile,
    };
    let mut layers = Vec::with_capacity(stack.layers.len());
    for layer in &stack.layers {
        let content = match &layer.kind {
            LayerKind::Fill {
                values,
                projection,
                noise,
            } => LayerContent::Fill {
                values: values.clone(),
                projection: *projection,
                noise: *noise,
            },
            LayerKind::Paint { channels } => LayerContent::Paint {
                channels: channels
                    .iter()
                    .map(|(channel, image)| (*channel, encode_image(image, &mut state)))
                    .collect(),
            },
        };
        let mask = layer
            .mask
            .as_ref()
            .map(|mask| mask_record(mask, &mut state));
        layers.push(LayerRecord {
            id: layer.id.clone(),
            name: layer.name.clone(),
            visible: layer.visible,
            opacity: layer.opacity,
            channel_blends: layer.channel_blends.clone(),
            mask_enabled: layer.mask_enabled,
            mask,
            content,
        });
    }
    let EncodeState {
        memo,
        mut seen,
        tiles,
        ..
    } = state;
    seen.sort_unstable();
    memo.one.retain(|key, _| seen.binary_search(key).is_ok());
    memo.four.retain(|key, _| seen.binary_search(key).is_ok());
    EncodedLayerStack {
        manifest: Some(LayerStackManifest {
            schema: LAYER_STACK_SCHEMA.to_owned(),
            width: stack.width,
            height: stack.height,
            tile_size: TILE_SIZE,
            height_to_normal: stack.height_to_normal,
            layers,
        }),
        tiles,
    }
}

fn check_record_shape(record: &SparseImageRecord, n: usize) -> Result<(), PersistError> {
    if usize::from(record.components) != n || record.default_pixel.len() != n {
        return Err(PersistError::Invalid("tile image channel count".into()));
    }
    Ok(())
}

fn decode_image<const N: usize>(
    record: &SparseImageRecord,
    width: u32,
    height: u32,
    load_tile: &mut dyn FnMut(&str) -> Result<Vec<u8>, PersistError>,
    loaded: &mut HashMap<String, Arc<Vec<[u16; N]>>>,
) -> Result<TileImage<N>, PersistError> {
    check_record_shape(record, N)?;
    let mut default_pixel = [0_u16; N];
    default_pixel.copy_from_slice(&record.default_pixel);
    let mut image = TileImage::<N>::new_filled(width, height, default_pixel)
        .map_err(|err| PersistError::Invalid(err.to_string()))?;
    for tile in &record.tiles {
        if tile.tx >= image.tiles_x() || tile.ty >= image.tiles_y() {
            return Err(PersistError::Invalid(format!(
                "tile {},{} is outside the image",
                tile.tx, tile.ty
            )));
        }
        let arc = match loaded.get(&tile.sha256) {
            Some(arc) => Arc::clone(arc),
            None => {
                let bytes = load_tile(&tile.sha256)?;
                let arc = Arc::new(decode_tile_file::<N>(&tile.sha256, &bytes)?);
                loaded.insert(tile.sha256.clone(), Arc::clone(&arc));
                arc
            }
        };
        image.set_tile_arc(tile.tx, tile.ty, Some(arc));
    }
    Ok(image)
}

fn checked_unit(value: f32, what: &str) -> Result<f32, PersistError> {
    if value.is_finite() {
        Ok(value)
    } else {
        Err(PersistError::Invalid(format!("{what} is not a number")))
    }
}

/// The layers and height-to-normal setting a manifest keeps, with their tiles read
/// through `load_tile` (name -> file bytes) and each checked against its name.
pub fn decode_layer_stack(
    manifest: &LayerStackManifest,
    width: u32,
    height: u32,
    load_tile: &mut dyn FnMut(&str) -> Result<Vec<u8>, PersistError>,
) -> Result<(Vec<Layer>, Option<HeightToNormal>), PersistError> {
    if manifest.schema != LAYER_STACK_SCHEMA {
        return Err(PersistError::Schema(manifest.schema.clone()));
    }
    if manifest.tile_size != TILE_SIZE {
        return Err(PersistError::Invalid("tile size".into()));
    }
    if manifest.width != width || manifest.height != height {
        return Err(PersistError::Dimensions {
            kept_w: manifest.width,
            kept_h: manifest.height,
            width,
            height,
        });
    }
    if manifest.layers.len() > MAX_KEPT_LAYERS {
        return Err(PersistError::Invalid("too many layers".into()));
    }
    let mut one: HashMap<String, Arc<Vec<[u16; 1]>>> = HashMap::new();
    let mut four: HashMap<String, Arc<Vec<[u16; 4]>>> = HashMap::new();
    let mut layers = Vec::with_capacity(manifest.layers.len());
    let mut ids = std::collections::BTreeSet::new();
    for record in &manifest.layers {
        if record.id.is_empty() || !ids.insert(record.id.clone()) {
            return Err(PersistError::Invalid(format!(
                "layer id {:?} is empty or repeated",
                record.id
            )));
        }
        let kind = match &record.content {
            LayerContent::Fill {
                values,
                projection,
                noise,
            } => LayerKind::Fill {
                values: values.clone(),
                projection: *projection,
                noise: *noise,
            },
            LayerContent::Paint { channels } => {
                let mut images = BTreeMap::new();
                for (channel, image) in channels {
                    images.insert(
                        *channel,
                        decode_image::<4>(image, width, height, load_tile, &mut four)?,
                    );
                }
                LayerKind::Paint { channels: images }
            }
        };
        let mask = match &record.mask {
            None => None,
            Some(MaskRecord::CurvatureEdgeWear {
                intensity,
                contrast,
                invert,
            }) => Some(MaskGenerator::CurvatureEdgeWear {
                intensity: checked_unit(*intensity, "mask intensity")?,
                contrast: checked_unit(*contrast, "mask contrast")?,
                invert: *invert,
            }),
            Some(MaskRecord::AmbientOcclusionCavity {
                intensity,
                threshold,
                invert,
            }) => Some(MaskGenerator::AmbientOcclusionCavity {
                intensity: checked_unit(*intensity, "mask intensity")?,
                threshold: checked_unit(*threshold, "mask threshold")?,
                invert: *invert,
            }),
            Some(MaskRecord::WorldNormalDirection {
                axis,
                sharpness,
                bias,
            }) => Some(MaskGenerator::WorldNormalDirection {
                axis: *axis,
                sharpness: checked_unit(*sharpness, "mask sharpness")?,
                bias: checked_unit(*bias, "mask bias")?,
            }),
            Some(MaskRecord::PaintMask { image }) => Some(MaskGenerator::PaintMask(
                decode_image::<1>(image, width, height, load_tile, &mut one)?,
            )),
        };
        layers.push(Layer {
            id: record.id.clone(),
            name: record.name.clone(),
            visible: record.visible,
            opacity: checked_unit(record.opacity, "layer opacity")?.clamp(0.0, 1.0),
            kind,
            channel_blends: record.channel_blends.clone(),
            mask,
            mask_enabled: record.mask_enabled,
        });
    }
    Ok((layers, manifest.height_to_normal))
}

fn image_dense_le<const N: usize>(image: &TileImage<N>, out: &mut Vec<u8>) {
    for y in 0..image.height() {
        for x in 0..image.width() {
            for value in image.get_pixel(x, y) {
                out.extend_from_slice(&value.to_le_bytes());
            }
        }
    }
}

fn image_from_dense_le<const N: usize>(
    width: u32,
    height: u32,
    raw: &[u8],
    offset: &mut usize,
) -> Result<TileImage<N>, PersistError> {
    let need = (width as usize) * (height as usize) * N * 2;
    let end = offset
        .checked_add(need)
        .filter(|end| *end <= raw.len())
        .ok_or_else(|| PersistError::BakedCache("short pixel data".into()))?;
    let mut image = TileImage::<N>::new_filled(width, height, [0; N])
        .map_err(|err| PersistError::BakedCache(err.to_string()))?;
    let mut cursor = *offset;
    for y in 0..height {
        for x in 0..width {
            let mut px = [0_u16; N];
            for value in &mut px {
                *value = u16::from_le_bytes([raw[cursor], raw[cursor + 1]]);
                cursor += 2;
            }
            image.set_pixel(x, y, px);
        }
    }
    *offset = end;
    Ok(image)
}

/// The baked mesh maps as one local cache file, tagged with the key of the mesh and
/// settings they were baked from. The cache is regenerable and never part of an edit.
#[must_use]
pub fn encode_baked_maps_cache(maps: &BakedMeshMaps, key: &str) -> Vec<u8> {
    let mut raw = Vec::new();
    image_dense_le(&maps.ao, &mut raw);
    image_dense_le(&maps.curvature, &mut raw);
    image_dense_le(&maps.world_normal, &mut raw);
    image_dense_le(&maps.position, &mut raw);
    raw.extend(maps.coverage_mask.iter().map(|covered| u8::from(*covered)));
    let compressed = lz4_flex::compress_prepend_size(&raw);
    let mut out = Vec::with_capacity(64 + key.len() + compressed.len());
    out.extend_from_slice(BAKED_MAGIC);
    out.extend_from_slice(&(key.len() as u32).to_le_bytes());
    out.extend_from_slice(key.as_bytes());
    out.extend_from_slice(&maps.width.to_le_bytes());
    out.extend_from_slice(&maps.height.to_le_bytes());
    for value in maps.bounds_min.iter().chain(maps.bounds_max.iter()) {
        out.extend_from_slice(&value.to_le_bytes());
    }
    out.extend_from_slice(&compressed);
    out
}

/// Read a baked map cache file; refused unless it was baked for `key`.
pub fn decode_baked_maps_cache(bytes: &[u8], key: &str) -> Result<BakedMeshMaps, PersistError> {
    let bad = |reason: &str| PersistError::BakedCache(reason.to_owned());
    if bytes.len() < 12 || &bytes[..8] != BAKED_MAGIC {
        return Err(bad("not a CDMW baked map cache"));
    }
    let key_len = u32::from_le_bytes([bytes[8], bytes[9], bytes[10], bytes[11]]) as usize;
    let header_end = 12 + key_len + 8 + 24;
    if bytes.len() < header_end {
        return Err(bad("short header"));
    }
    if &bytes[12..12 + key_len] != key.as_bytes() {
        return Err(bad("baked for another mesh or setting"));
    }
    let mut at = 12 + key_len;
    let word = |at: usize| [bytes[at], bytes[at + 1], bytes[at + 2], bytes[at + 3]];
    let width = u32::from_le_bytes(word(at));
    let height = u32::from_le_bytes(word(at + 4));
    at += 8;
    let mut bounds = [0.0_f32; 6];
    for value in &mut bounds {
        *value = f32::from_le_bytes(word(at));
        at += 4;
    }
    let raw =
        lz4_flex::decompress_size_prepended(&bytes[at..]).map_err(|err| bad(&err.to_string()))?;
    let mut offset = 0;
    let ao = image_from_dense_le::<1>(width, height, &raw, &mut offset)?;
    let curvature = image_from_dense_le::<1>(width, height, &raw, &mut offset)?;
    let world_normal = image_from_dense_le::<4>(width, height, &raw, &mut offset)?;
    let position = image_from_dense_le::<4>(width, height, &raw, &mut offset)?;
    let texels = (width as usize) * (height as usize);
    if raw.len() != offset + texels {
        return Err(bad("wrong coverage length"));
    }
    let coverage_mask = raw[offset..].iter().map(|byte| *byte != 0).collect();
    Ok(BakedMeshMaps {
        width,
        height,
        ao,
        curvature,
        world_normal,
        position,
        bounds_min: [bounds[0], bounds[1], bounds[2]],
        bounds_max: [bounds[3], bounds[4], bounds[5]],
        coverage_mask,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tile::{Mask16TileImage, Rgba16TileImage};

    fn painted_stack() -> TextureSetStack {
        let mut stack = TextureSetStack::new(130, 70).unwrap();
        let mut paint = Rgba16TileImage::new_empty(130, 70).unwrap();
        paint.set_pixel(3, 4, [10, 20, 30, 40]);
        paint.set_pixel(129, 69, [1, 2, 3, 4]);
        let mut mask = Mask16TileImage::new_filled(130, 70, [65_535]).unwrap();
        mask.set_pixel(70, 5, [7]);
        stack.layers.push(Layer {
            id: "paint_1".into(),
            name: "Paint 1".into(),
            visible: true,
            opacity: 0.75,
            kind: LayerKind::Paint {
                channels: BTreeMap::from([(ChannelId::BaseColor, paint)]),
            },
            channel_blends: BTreeMap::from([(ChannelId::BaseColor, BlendMode::Multiply)]),
            mask: Some(MaskGenerator::PaintMask(mask)),
            mask_enabled: true,
        });
        stack.layers.push(Layer {
            id: "fill_2".into(),
            name: "Rust".into(),
            visible: false,
            opacity: 1.0,
            kind: LayerKind::Fill {
                values: BTreeMap::from([(ChannelId::Roughness, [0.9, 0.9, 0.9, 1.0])]),
                projection: ProjectionMode::Triplanar {
                    scale: 2.0,
                    sharpness: 4.0,
                },
                noise: Some(NoiseParams {
                    scale: 3.0,
                    octaves: 4,
                    amplitude: 0.5,
                    seed: 9,
                }),
            },
            channel_blends: BTreeMap::new(),
            mask: Some(MaskGenerator::CurvatureEdgeWear {
                intensity: 1.0,
                contrast: 2.0,
                invert: false,
            }),
            mask_enabled: true,
        });
        stack.height_to_normal = Some(HeightToNormal {
            strength: 6.0,
            invert_green: true,
        });
        stack
    }

    fn files(encoded: &EncodedLayerStack) -> BTreeMap<String, Vec<u8>> {
        encoded.tiles.clone()
    }

    #[test]
    fn a_stack_round_trips_through_its_manifest_and_sparse_tiles() {
        let stack = painted_stack();
        let mut memo = TileNameMemo::default();
        let encoded = encode_layer_stack(&stack, &mut memo, |_| false);
        let manifest = encoded.manifest.clone().unwrap();
        // Three tiles hold paint (two colour, one mask); every other tile is default.
        assert_eq!(manifest.tile_names().len(), 3);
        assert_eq!(encoded.tiles.len(), 3);
        assert!(manifest.needs_baked_maps());
        let json = serde_json::to_string(&manifest).unwrap();
        let reread: LayerStackManifest = serde_json::from_str(&json).unwrap();
        assert_eq!(reread, manifest);

        let store = files(&encoded);
        let mut load = |name: &str| {
            store
                .get(name)
                .cloned()
                .ok_or_else(|| PersistError::MissingTile(name.to_owned()))
        };
        let (layers, h2n) = decode_layer_stack(&reread, 130, 70, &mut load).unwrap();
        assert_eq!(layers, stack.layers);
        assert_eq!(h2n, stack.height_to_normal);
    }

    #[test]
    fn a_second_save_writes_only_the_tiles_a_stroke_changed() {
        let mut stack = painted_stack();
        let mut memo = TileNameMemo::default();
        let first = encode_layer_stack(&stack, &mut memo, |_| false);
        let known = first.tiles.clone();
        if let LayerKind::Paint { channels } = &mut stack.layers[0].kind {
            channels
                .get_mut(&ChannelId::BaseColor)
                .unwrap()
                .set_pixel(5, 4, [9, 9, 9, 9]);
        }
        let second = encode_layer_stack(&stack, &mut memo, |name| known.contains_key(name));
        assert_eq!(second.tiles.len(), 1, "only the changed tile is new");
        assert_eq!(second.manifest.unwrap().tile_names().len(), 3);
    }

    #[test]
    fn a_damaged_missing_or_resized_edit_is_refused() {
        let stack = painted_stack();
        let encoded = encode_layer_stack(&stack, &mut TileNameMemo::default(), |_| false);
        let manifest = encoded.manifest.clone().unwrap();
        let mut none = |name: &str| Err(PersistError::MissingTile(name.to_owned()));
        assert!(matches!(
            decode_layer_stack(&manifest, 130, 70, &mut none),
            Err(PersistError::MissingTile(_))
        ));
        let mut store = encoded.tiles.clone();
        let first = store.keys().next().unwrap().clone();
        let damaged = store.get_mut(&first).unwrap();
        let last = damaged.len() - 1;
        damaged[last] ^= 0x5a;
        let mut load = |name: &str| Ok(store.get(name).cloned().unwrap());
        assert!(matches!(
            decode_layer_stack(&manifest, 130, 70, &mut load),
            Err(PersistError::DamagedTile { .. })
        ));
        let mut ok = |name: &str| Ok(encoded.tiles.get(name).cloned().unwrap());
        assert!(matches!(
            decode_layer_stack(&manifest, 256, 256, &mut ok),
            Err(PersistError::Dimensions { .. })
        ));
        let mut wrong = manifest.clone();
        wrong.schema = "something_else".into();
        assert!(matches!(
            decode_layer_stack(&wrong, 130, 70, &mut ok),
            Err(PersistError::Schema(_))
        ));
    }

    #[test]
    fn baked_maps_cache_round_trips_and_refuses_another_key() {
        let mut ao = Mask16TileImage::new_filled(70, 66, [65_535]).unwrap();
        ao.set_pixel(1, 1, [123]);
        let mut wn = Rgba16TileImage::new_filled(70, 66, [1, 2, 3, 4]).unwrap();
        wn.set_pixel(69, 65, [5, 6, 7, 8]);
        let maps = BakedMeshMaps {
            width: 70,
            height: 66,
            ao: ao.clone(),
            curvature: Mask16TileImage::new_filled(70, 66, [32_768]).unwrap(),
            world_normal: wn.clone(),
            position: Rgba16TileImage::new_filled(70, 66, [0, 0, 0, 65_535]).unwrap(),
            bounds_min: [-1.0, -2.0, -3.0],
            bounds_max: [1.0, 2.0, 3.0],
            coverage_mask: (0..70 * 66).map(|i| i % 3 == 0).collect(),
        };
        let bytes = encode_baked_maps_cache(&maps, "mesh-key");
        let back = decode_baked_maps_cache(&bytes, "mesh-key").unwrap();
        assert_eq!(back.ao.get_pixel(1, 1), [123]);
        assert_eq!(back.world_normal.get_pixel(69, 65), [5, 6, 7, 8]);
        assert_eq!(back.coverage_mask, maps.coverage_mask);
        assert_eq!(back.bounds_max, maps.bounds_max);
        assert!(decode_baked_maps_cache(&bytes, "other").is_err());
    }
}
