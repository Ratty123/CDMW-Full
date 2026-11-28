#![forbid(unsafe_code)]

//! Keep 3D PBR Paint layers in the editor session, for CDMW to keep in the draft.
//!
//! Each painted part has one `pbr_paint_edit/edit-<key>.json` (its identity and layer
//! stack) and shares `pbr_paint_edit/tiles/<sha256>.t16`, the sparse tiles strokes
//! allocated. A save runs on a worker after a change settles: new tiles first, then the
//! part's file by an atomic rename, then tiles no part names any more are removed, so a
//! save cut short leaves the previous file whole. CDMW copies the folder into the
//! document's draft and back into the next session's folder when the draft is reopened.
//!
//! The baked mesh maps (AO, Curvature, World Normal, Position) go to
//! `pbr_paint_cache/<key>-<mesh>.bkm`, a local cache CDMW keeps outside the edit:
//! deleting it costs a bake, never paint. The UV G-buffer is rebuilt from the mesh at
//! every session start and is kept nowhere.

use cdmw_bake::BakeConfig;
use cdmw_mesh::DrawSnapshot;
use cdmw_texel::{
    ChannelId, Layer, LayerStackManifest, PersistError, TILE_FILE_EXTENSION, TextureSetStack,
    TileNameMemo, decode_layer_stack, encode_layer_stack,
};
use crossbeam_channel::{Receiver, bounded};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

fn sha256_bytes(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    format!("{:x}", Sha256::digest(bytes))
}

pub(crate) const EDIT_DIR: &str = "pbr_paint_edit";
pub(crate) const TILES_DIR: &str = "tiles";
pub(crate) const CACHE_DIR: &str = "pbr_paint_cache";
pub(crate) const APPLY_DIR: &str = "pbr_paint_apply";
pub(crate) const PART_EDIT_SCHEMA: &str = "cdmw_pbr_paint_part_edit_v1";
pub(crate) const BAKED_CACHE_EXTENSION: &str = "bkm";
/// How long the layers must stay unchanged before they are saved.
pub(crate) const SAVE_DELAY: Duration = Duration::from_millis(600);
const MAX_PART_EDIT_BYTES: u64 = 16 * 1024 * 1024;
pub(crate) const MAX_KEPT_TILES: usize = 65_536;
pub(crate) const MAX_KEPT_PARTS: usize = 256;
pub(crate) const MAX_TILE_FILE_BYTES: u64 = 64 * 1024 + 64;
pub(crate) const MAX_CACHE_FILE_BYTES: u64 = 640 * 1024 * 1024;
pub(crate) const MAX_APPLY_FILES: usize = 4_096;

/// What a part's kept layers were painted on: restored only onto the same.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct PartIdentity {
    pub lod: usize,
    pub part_index: u32,
    pub part_name: String,
    pub material_name: String,
    pub paint_mode: String,
    #[serde(default)]
    pub mask_channel: Option<usize>,
    pub resolution: u32,
    pub v_flip: bool,
    pub uv_layout_sha256: String,
    /// The texture pixels each base channel started from (channel -> SHA-256).
    pub base_sha256: BTreeMap<String, String>,
    /// The game textures the part paints, by role (informative).
    #[serde(default)]
    pub sources: BTreeMap<String, String>,
}

/// One part's kept edit as `edit-<key>.json` holds it.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct PartEdit {
    pub schema: String,
    pub key: String,
    pub identity: PartIdentity,
    pub active_layer_id: String,
    pub layer_counter: u64,
    pub layers: LayerStackManifest,
}

/// The kept edit's identity key for a part and mode, safe as a file name.
#[must_use]
pub(crate) fn part_key(lod: usize, part_index: u32, mode: &str, channel: Option<usize>) -> String {
    match channel {
        Some(channel) => format!("l{lod}-p{part_index}-{mode}-c{channel}"),
        None => format!("l{lod}-p{part_index}-{mode}"),
    }
}

/// Part keys, tile names and cache names CDMW and the editor accept in these folders.
#[must_use]
pub(crate) fn is_part_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= 64
        && key
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
}

#[must_use]
pub(crate) fn is_sha256_name(name: &str) -> bool {
    name.len() == 64
        && name
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// `edit-<key>.json` (or its `.tmp` while it is written).
#[must_use]
pub(crate) fn is_part_edit_file(name: &str) -> bool {
    let name = name.strip_suffix(".tmp").unwrap_or(name);
    name.strip_prefix("edit-")
        .and_then(|rest| rest.strip_suffix(".json"))
        .is_some_and(is_part_key)
}

/// `<sha256>.t16` (or its `.tmp`).
#[must_use]
pub(crate) fn is_tile_file(name: &str) -> bool {
    let name = name.strip_suffix(".tmp").unwrap_or(name);
    name.strip_suffix(".t16").is_some_and(is_sha256_name)
}

/// `<key>-<16 hex>.bkm` (or its `.tmp`).
#[must_use]
pub(crate) fn is_cache_file(name: &str) -> bool {
    let name = name.strip_suffix(".tmp").unwrap_or(name);
    let Some(stem) = name.strip_suffix(".bkm") else {
        return false;
    };
    let Some((key, mesh)) = stem.rsplit_once('-') else {
        return false;
    };
    mesh.len() == 16
        && mesh
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        && is_part_key(key)
}

/// `r<sequence>_<name>.png` as Apply writes them.
#[must_use]
pub(crate) fn is_apply_file(name: &str) -> bool {
    let Some(stem) = name.strip_suffix(".png") else {
        return false;
    };
    let Some((sequence, rest)) = stem.strip_prefix('r').and_then(|s| s.split_once('_')) else {
        return false;
    };
    !sequence.is_empty()
        && sequence.len() <= 12
        && sequence.bytes().all(|b| b.is_ascii_digit())
        && !rest.is_empty()
        && rest.len() <= 64
        && rest
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// The SHA-256 of the part's UV layout as painting reads it.
#[must_use]
pub(crate) fn uv_layout_sha256(snapshot: &DrawSnapshot, resolution: u32, v_flip: bool) -> String {
    let mut bytes = Vec::with_capacity(16 + snapshot.uvs.len() * 8 + snapshot.indices.len() * 4);
    bytes.extend_from_slice(&resolution.to_le_bytes());
    bytes.push(u8::from(v_flip));
    for uv in &snapshot.uvs {
        bytes.extend_from_slice(&uv[0].to_le_bytes());
        bytes.extend_from_slice(&uv[1].to_le_bytes());
    }
    for index in &snapshot.indices {
        bytes.extend_from_slice(&index.to_le_bytes());
    }
    sha256_bytes(&bytes)
}

/// The cache name's mesh part: geometry and bake settings, so a changed mesh bakes anew.
#[must_use]
pub(crate) fn baked_cache_name(key: &str, snapshot: &DrawSnapshot, config: &BakeConfig) -> String {
    let mut bytes = Vec::new();
    for p in &snapshot.positions {
        for value in p {
            bytes.extend_from_slice(&value.to_le_bytes());
        }
    }
    for n in &snapshot.normals {
        for value in n {
            bytes.extend_from_slice(&value.to_le_bytes());
        }
    }
    for uv in &snapshot.uvs {
        bytes.extend_from_slice(&uv[0].to_le_bytes());
        bytes.extend_from_slice(&uv[1].to_le_bytes());
    }
    for index in &snapshot.indices {
        bytes.extend_from_slice(&index.to_le_bytes());
    }
    bytes.extend_from_slice(&config.width.to_le_bytes());
    bytes.extend_from_slice(&config.height.to_le_bytes());
    bytes.extend_from_slice(&config.ao_samples.to_le_bytes());
    bytes.extend_from_slice(&config.ao_max_distance.to_le_bytes());
    bytes.extend_from_slice(&config.dilation_radius.to_le_bytes());
    bytes.push(u8::from(config.v_flip));
    let digest = sha256_bytes(&bytes);
    format!("{key}-{}.{BAKED_CACHE_EXTENSION}", &digest[..16])
}

/// What each base channel's pixels are, so a changed texture is noticed.
#[must_use]
pub(crate) fn base_channel_hashes(stack: &TextureSetStack) -> BTreeMap<String, String> {
    stack
        .base_channels
        .iter()
        .map(|(channel, image)| (channel_name(*channel), image.sha256()))
        .collect()
}

fn channel_name(channel: ChannelId) -> String {
    serde_json::to_value(channel)
        .ok()
        .and_then(|value| value.as_str().map(str::to_owned))
        .unwrap_or_else(|| format!("{channel:?}"))
}

#[must_use]
pub(crate) fn part_edit_path(root: &Path, key: &str) -> PathBuf {
    root.join(EDIT_DIR).join(format!("edit-{key}.json"))
}

fn tile_path(root: &Path, name: &str) -> PathBuf {
    root.join(EDIT_DIR)
        .join(TILES_DIR)
        .join(format!("{name}.{TILE_FILE_EXTENSION}"))
}

/// The part's kept edit in `root`, if there is one.
pub(crate) fn read_part_edit(root: &Path, key: &str) -> Result<Option<PartEdit>, String> {
    let path = part_edit_path(root, key);
    let meta = match fs::metadata(&path) {
        Ok(meta) => meta,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(err) => return Err(format!("could not read {}: {err}", path.display())),
    };
    if !meta.is_file() || meta.len() > MAX_PART_EDIT_BYTES {
        return Err("the kept layer file is not a file or is too large".into());
    }
    let bytes = fs::read(&path).map_err(|err| format!("could not read the kept layers: {err}"))?;
    let edit: PartEdit = serde_json::from_slice(&bytes)
        .map_err(|err| format!("the kept layers could not be read: {err}"))?;
    if edit.schema != PART_EDIT_SCHEMA || edit.key != key {
        return Err(format!(
            "the kept layers are a {:?} file for {:?}",
            edit.schema, edit.key
        ));
    }
    Ok(Some(edit))
}

/// Why a kept edit is not put back on a part.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum RestoreRefusal {
    /// Another part, LOD, paint mode or mask channel.
    OtherPart,
    /// Painted at another size (pixels per side).
    Resolution { kept: u32, now: u32 },
    /// The texture now reads its UVs the other way up.
    FlippedUvs,
    /// The pixels under the layers are not the ones they were painted on.
    BaseChanged,
}

/// Why a kept edit is not put back on this part (None: it is). A changed UV layout
/// alone does not refuse it: the paint is in texture space and is shown with a warning.
#[must_use]
pub(crate) fn restore_refusal(kept: &PartIdentity, now: &PartIdentity) -> Option<RestoreRefusal> {
    if kept.paint_mode != now.paint_mode
        || kept.mask_channel != now.mask_channel
        || kept.part_index != now.part_index
        || kept.lod != now.lod
    {
        return Some(RestoreRefusal::OtherPart);
    }
    if kept.resolution != now.resolution {
        return Some(RestoreRefusal::Resolution {
            kept: kept.resolution,
            now: now.resolution,
        });
    }
    if kept.v_flip != now.v_flip {
        return Some(RestoreRefusal::FlippedUvs);
    }
    if kept.base_sha256 != now.base_sha256 && base_can_hold_paint(&kept.paint_mode) {
        return Some(RestoreRefusal::BaseChanged);
    }
    None
}

/// Whether a mode paints over a texture its own Apply edits (the layer masks), so a
/// changed base may already hold the paint. Full PBR and Cutout Alpha start from the
/// game's textures every time: a change there is a replaced texture or new material
/// colours, and the layers go back over it with a warning.
#[must_use]
pub(crate) fn base_can_hold_paint(paint_mode: &str) -> bool {
    !matches!(paint_mode, "full-pbr" | "cutout-alpha")
}

/// Remove a part's kept edit (Reset Paint) and the tiles no other part names.
pub(crate) fn remove_part_edit(root: &Path, key: &str) -> Result<bool, String> {
    let path = part_edit_path(root, key);
    match fs::remove_file(&path) {
        Ok(()) => {
            prune_unnamed_tiles(root)?;
            Ok(true)
        }
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(err) => Err(format!("could not remove {}: {err}", path.display())),
    }
}

/// The layers of a kept edit, every tile read and checked against its name.
pub(crate) fn decode_part_edit(
    root: &Path,
    edit: &PartEdit,
    width: u32,
    height: u32,
) -> Result<(Vec<Layer>, Option<cdmw_texel::HeightToNormal>), PersistError> {
    let mut load = |name: &str| -> Result<Vec<u8>, PersistError> {
        if !is_sha256_name(name) {
            return Err(PersistError::Invalid(format!("tile name {name:?}")));
        }
        let path = tile_path(root, name);
        match fs::metadata(&path) {
            Ok(meta) if meta.is_file() && meta.len() <= MAX_TILE_FILE_BYTES => {}
            _ => return Err(PersistError::MissingTile(name.to_owned())),
        }
        fs::read(&path).map_err(|_| PersistError::MissingTile(name.to_owned()))
    };
    decode_layer_stack(&edit.layers, width, height, &mut load)
}

fn write_atomically(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let mut temporary = path.as_os_str().to_owned();
    temporary.push(".tmp");
    let temporary = PathBuf::from(temporary);
    fs::write(&temporary, bytes)
        .map_err(|err| format!("could not write {}: {err}", temporary.display()))?;
    fs::rename(&temporary, path).map_err(|err| {
        let _ = fs::remove_file(&temporary);
        format!("could not replace {}: {err}", path.display())
    })
}

/// What one save wrote, as CDMW is told it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct SaveReport {
    pub key: String,
    pub file: String,
    pub layer_count: usize,
    pub tile_count: usize,
    pub new_tiles: usize,
    pub removed_tiles: usize,
    pub needs_baked_maps: bool,
}

/// Write a part's kept edit: tiles it does not hold yet, then its file, then remove
/// the tiles no part's file names any more.
#[cfg_attr(not(test), allow(dead_code))]
pub(crate) fn write_part_edit(
    root: &Path,
    edit: &PartEdit,
    new_tiles: &BTreeMap<String, Vec<u8>>,
) -> Result<SaveReport, String> {
    write_part_edit_cancellable(root, edit, new_tiles, None)
}

pub(crate) fn write_part_edit_cancellable(
    root: &Path,
    edit: &PartEdit,
    new_tiles: &BTreeMap<String, Vec<u8>>,
    cancel: Option<&AtomicBool>,
) -> Result<SaveReport, String> {
    if cancel.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
        return Err("save cancelled".into());
    }
    if !is_part_key(&edit.key) {
        return Err(format!("invalid part key {:?}", edit.key));
    }
    let tiles_dir = root.join(EDIT_DIR).join(TILES_DIR);
    fs::create_dir_all(&tiles_dir)
        .map_err(|err| format!("could not create {}: {err}", tiles_dir.display()))?;
    let names = edit.layers.tile_names();
    if names.len() > MAX_KEPT_TILES {
        return Err("the layers hold too many tiles to keep".into());
    }
    let mut written = 0;
    for (name, bytes) in new_tiles {
        if cancel.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
            return Err("save cancelled".into());
        }
        let path = tile_path(root, name);
        if path.is_file() {
            continue;
        }
        write_atomically(&path, bytes)?;
        written += 1;
    }
    if cancel.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
        return Err("save cancelled".into());
    }
    // Every tile the file names is on disk before the file says so.
    for name in &names {
        if !tile_path(root, name).is_file() {
            return Err(format!("tile {name} was not written"));
        }
    }
    let json = serde_json::to_vec_pretty(edit).map_err(|err| err.to_string())?;
    if cancel.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
        return Err("save cancelled".into());
    }
    write_atomically(&part_edit_path(root, &edit.key), &json)?;
    let removed = prune_unnamed_tiles(root)?;
    Ok(SaveReport {
        key: edit.key.clone(),
        file: format!("{EDIT_DIR}/edit-{}.json", edit.key),
        layer_count: edit.layers.layers.len(),
        tile_count: names.len(),
        new_tiles: written,
        removed_tiles: removed,
        needs_baked_maps: edit.layers.needs_baked_maps(),
    })
}

/// Remove tiles no kept part names (and `.tmp` files a cut-short save left).
fn prune_unnamed_tiles(root: &Path) -> Result<usize, String> {
    let edit_dir = root.join(EDIT_DIR);
    let mut named = BTreeSet::new();
    let entries = fs::read_dir(&edit_dir).map_err(|err| err.to_string())?;
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if !is_part_edit_file(&name) || name.ends_with(".tmp") {
            continue;
        }
        let Ok(bytes) = fs::read(entry.path()) else {
            return Ok(0); // cannot tell what is named: remove nothing
        };
        let Ok(edit) = serde_json::from_slice::<PartEdit>(&bytes) else {
            return Ok(0);
        };
        named.extend(edit.layers.tile_names());
    }
    let mut removed = 0;
    let Ok(tiles) = fs::read_dir(edit_dir.join(TILES_DIR)) else {
        return Ok(0);
    };
    for entry in tiles.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let keep = name
            .strip_suffix(".t16")
            .is_some_and(|stem| named.contains(stem));
        if !keep && is_tile_file(&name) && fs::remove_file(entry.path()).is_ok() {
            removed += 1;
        }
    }
    Ok(removed)
}

/// Write the baked maps cache and remove the part's older ones.
pub(crate) fn write_baked_cache(root: &Path, name: &str, bytes: &[u8]) -> Result<String, String> {
    if !is_cache_file(name) {
        return Err(format!("invalid cache name {name:?}"));
    }
    let dir = root.join(CACHE_DIR);
    fs::create_dir_all(&dir).map_err(|err| err.to_string())?;
    write_atomically(&dir.join(name), bytes)?;
    let prefix = name.rsplit_once('-').map_or("", |(key, _)| key);
    if let Ok(entries) = fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let other = entry.file_name().to_string_lossy().into_owned();
            if other != name
                && is_cache_file(&other)
                && other.rsplit_once('-').is_some_and(|(key, _)| key == prefix)
            {
                let _ = fs::remove_file(entry.path());
            }
        }
    }
    Ok(format!("{CACHE_DIR}/{name}"))
}

/// The baked maps cache for this part and mesh, if it was kept.
pub(crate) fn read_baked_cache(root: &Path, name: &str) -> Option<Vec<u8>> {
    let path = root.join(CACHE_DIR).join(name);
    let meta = fs::metadata(&path).ok()?;
    (meta.is_file() && meta.len() <= MAX_CACHE_FILE_BYTES)
        .then(|| fs::read(&path).ok())
        .flatten()
}

pub(crate) type SaveOutcome = (Result<SaveReport, String>, TileNameMemo);
pub(crate) type PaintCacheRx = (u64, String, Receiver<Result<String, String>>);

/// The kept-edit state of the paint session.
#[derive(Default)]
pub(crate) struct PbrPaintPersist {
    pub key: Option<String>,
    pub identity: Option<PartIdentity>,
    /// The session revision the folder holds.
    pub saved_revision: u64,
    /// The revision seen changing, and when; a save starts once it settles.
    pub changed: Option<(u64, Instant)>,
    pub memo: Option<TileNameMemo>,
    pub cancel_save: Option<Arc<AtomicBool>>,
    pub save_rx: Option<Receiver<SaveOutcome>>,
    pub cache_rx: Option<PaintCacheRx>,
    /// The cache name of the session's mesh and bake settings.
    pub cache_name: Option<String>,
    /// Why the kept layers were not put back (shown until the user paints).
    pub restore_note: Option<String>,
    pub restored_layers: usize,
    pub last_report: Option<SaveReport>,
}

impl PbrPaintPersist {
    pub fn cancel_pending_save(&mut self) {
        if let Some(flag) = self.cancel_save.take() {
            flag.store(true, Ordering::Relaxed);
        }
        self.save_rx = None;
    }

    pub fn cancel_and_take_save_rx(&mut self) -> Option<Receiver<SaveOutcome>> {
        if let Some(flag) = self.cancel_save.take() {
            flag.store(true, Ordering::Relaxed);
        }
        self.save_rx.take()
    }

    /// Forget the part (its save, if one runs, is cancelled before replacing the edit file).
    pub fn forget_part(&mut self) {
        self.cancel_pending_save();
        self.key = None;
        self.identity = None;
        self.changed = None;
        self.cache_name = None;
        self.cache_rx = None;
        self.restore_note = None;
        self.restored_layers = 0;
    }

    #[must_use]
    pub fn saving(&self) -> bool {
        self.save_rx.is_some() || self.cache_rx.is_some()
    }

    /// When the loop must wake to save or collect a save.
    #[must_use]
    pub fn deadline(&self) -> Option<Instant> {
        if self.saving() {
            return Some(Instant::now() + Duration::from_millis(100));
        }
        self.changed.map(|(_, at)| at + SAVE_DELAY)
    }

    /// Start saving `stack` (on a worker) as the part's kept edit.
    pub fn start_save(
        &mut self,
        root: PathBuf,
        stack: TextureSetStack,
        revision: u64,
        active_layer_id: String,
        layer_counter: u64,
    ) -> bool {
        let (Some(key), Some(identity)) = (self.key.clone(), self.identity.clone()) else {
            return false;
        };
        if self.save_rx.is_some() {
            return false;
        }
        let mut memo = self.memo.take().unwrap_or_default();
        let cancel = Arc::new(AtomicBool::new(false));
        let worker_cancel = cancel.clone();
        self.cancel_save = Some(cancel);
        let (tx, rx) = bounded(1);
        self.save_rx = Some(rx);
        self.saved_revision = revision;
        self.changed = None;
        std::thread::spawn(move || {
            let tiles_dir = root.join(EDIT_DIR).join(TILES_DIR);
            let encoded = encode_layer_stack(&stack, &mut memo, |name| {
                tiles_dir
                    .join(format!("{name}.{TILE_FILE_EXTENSION}"))
                    .is_file()
            });
            let outcome = match encoded.manifest {
                Some(layers) => {
                    let edit = PartEdit {
                        schema: PART_EDIT_SCHEMA.to_owned(),
                        key,
                        identity,
                        active_layer_id,
                        layer_counter,
                        layers,
                    };
                    write_part_edit_cancellable(&root, &edit, &encoded.tiles, Some(&worker_cancel))
                }
                None => Err("nothing to keep".into()),
            };
            let _ = tx.send((outcome, memo));
        });
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use cdmw_texel::{LayerKind, Rgba16TileImage};
    use std::path::Path;

    fn identity() -> PartIdentity {
        PartIdentity {
            lod: 0,
            part_index: 2,
            part_name: "Body".into(),
            material_name: "mat".into(),
            paint_mode: "full-pbr".into(),
            mask_channel: None,
            resolution: 128,
            v_flip: false,
            uv_layout_sha256: "a".repeat(64),
            base_sha256: BTreeMap::from([("base_color".into(), "b".repeat(64))]),
            sources: BTreeMap::new(),
        }
    }

    fn painted(stack: &mut TextureSetStack, x: u32, value: u16) {
        let mut image = Rgba16TileImage::new_empty(stack.width, stack.height).unwrap();
        image.set_pixel(x, 1, [value; 4]);
        stack.layers = vec![Layer {
            id: "paint_1".into(),
            name: "Paint 1".into(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Paint {
                channels: BTreeMap::from([(ChannelId::BaseColor, image)]),
            },
            channel_blends: BTreeMap::new(),
            mask: None,
            mask_enabled: false,
        }];
    }

    fn save(root: &Path, stack: &TextureSetStack, memo: &mut TileNameMemo) -> SaveReport {
        let tiles_dir = root.join(EDIT_DIR).join(TILES_DIR);
        let encoded = encode_layer_stack(stack, memo, |name| {
            tiles_dir.join(format!("{name}.t16")).is_file()
        });
        let edit = PartEdit {
            schema: PART_EDIT_SCHEMA.into(),
            key: "l0-p2-full-pbr".into(),
            identity: identity(),
            active_layer_id: "paint_1".into(),
            layer_counter: 1,
            layers: encoded.manifest.unwrap(),
        };
        write_part_edit(root, &edit, &encoded.tiles).unwrap()
    }

    /// The kept edit CDMW's Python side reads in `tests/test_mesh_pbr_paint_edit.py`.
    fn fixture_root() -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../../tests/fixtures/pbr_paint_edit_session")
    }

    fn fixture_stack() -> TextureSetStack {
        use cdmw_texel::{BlendMode, Mask16TileImage, MaskGenerator, ProjectionMode};
        let mut stack = TextureSetStack::new(128, 128).unwrap();
        let mut paint = Rgba16TileImage::new_empty(128, 128).unwrap();
        for x in 10..20 {
            paint.set_pixel(x, 12, [40_000, 9_000, 2_000, 65_535]);
            paint.set_pixel(x + 64, 70, [1_000, 50_000, 2_000, 30_000]);
        }
        let mut mask = Mask16TileImage::new_filled(128, 128, [65_535]).unwrap();
        mask.set_pixel(5, 5, [0]);
        stack.layers.push(Layer {
            id: "paint_1".into(),
            name: "Paint 1".into(),
            visible: true,
            opacity: 0.8,
            kind: LayerKind::Paint {
                channels: BTreeMap::from([(ChannelId::BaseColor, paint)]),
            },
            channel_blends: BTreeMap::from([(ChannelId::BaseColor, BlendMode::Normal)]),
            mask: Some(MaskGenerator::PaintMask(mask)),
            mask_enabled: true,
        });
        stack.layers.push(Layer {
            id: "fill_2".into(),
            name: "Edge Wear".into(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Fill {
                values: BTreeMap::from([(ChannelId::Roughness, [0.2, 0.2, 0.2, 1.0])]),
                projection: ProjectionMode::Uv,
                noise: None,
            },
            channel_blends: BTreeMap::new(),
            mask: Some(MaskGenerator::CurvatureEdgeWear {
                intensity: 1.0,
                contrast: 1.5,
                invert: false,
            }),
            mask_enabled: true,
        });
        stack
    }

    fn fixture_edit(layers: LayerStackManifest) -> PartEdit {
        PartEdit {
            schema: PART_EDIT_SCHEMA.into(),
            key: "l0-p1-full-pbr".into(),
            identity: PartIdentity {
                lod: 0,
                part_index: 1,
                part_name: "Gauntlet".into(),
                material_name: "cd_gauntlet_01".into(),
                paint_mode: "full-pbr".into(),
                mask_channel: None,
                resolution: 128,
                v_flip: false,
                uv_layout_sha256: "a".repeat(64),
                base_sha256: BTreeMap::from([("base_color".into(), "b".repeat(64))]),
                sources: BTreeMap::new(),
            },
            active_layer_id: "fill_2".into(),
            layer_counter: 2,
            layers,
        }
    }

    /// Regenerate the committed fixture: `cargo test -p cdmw_mesh_lab write_pbr_paint_edit_fixture -- --ignored`.
    #[test]
    #[ignore = "writes tests/fixtures/pbr_paint_edit_session"]
    fn write_pbr_paint_edit_fixture() {
        let root = fixture_root();
        let _ = fs::remove_dir_all(&root);
        let encoded = encode_layer_stack(&fixture_stack(), &mut TileNameMemo::default(), |_| false);
        write_part_edit(
            &root,
            &fixture_edit(encoded.manifest.unwrap()),
            &encoded.tiles,
        )
        .unwrap();
    }

    #[test]
    fn the_committed_fixture_still_decodes_to_its_layers() {
        let root = fixture_root();
        let kept = read_part_edit(&root, "l0-p1-full-pbr")
            .expect("readable")
            .expect("the fixture is committed");
        let (layers, _) = decode_part_edit(&root, &kept, 128, 128).expect("decodes");
        assert_eq!(layers, fixture_stack().layers);
        assert!(
            crate::cdmw_session::validate_pbr_paint_directory(EDIT_DIR, &root.join(EDIT_DIR))
                .unwrap()
        );
    }

    #[test]
    fn names_are_checked_as_both_sides_accept_them() {
        assert_eq!(
            part_key(0, 3, "detail-mask", Some(1)),
            "l0-p3-detail-mask-c1"
        );
        assert!(is_part_edit_file("edit-l0-p3-full-pbr.json"));
        assert!(is_part_edit_file("edit-l0-p3-full-pbr.json.tmp"));
        assert!(!is_part_edit_file("edit-../x.json"));
        assert!(!is_part_edit_file("edit-L0.json"));
        assert!(is_tile_file(&format!("{}.t16", "0".repeat(64))));
        assert!(!is_tile_file(&format!("{}.t16", "G".repeat(64))));
        assert!(is_cache_file("l0-p3-full-pbr-0123456789abcdef.bkm"));
        assert!(!is_cache_file("l0-p3-full-pbr-0123.bkm"));
        assert!(is_apply_file("r1_0_base_color.png"));
        assert!(is_apply_file("r12_material.png"));
        assert!(!is_apply_file("r_material.png"));
        assert!(!is_apply_file("x1_material.png"));
    }

    #[test]
    fn a_kept_edit_round_trips_and_drops_tiles_it_no_longer_names() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let mut stack = TextureSetStack::new(128, 128).unwrap();
        let mut memo = TileNameMemo::default();
        painted(&mut stack, 1, 100);
        let first = save(root, &stack, &mut memo);
        assert_eq!(
            (first.tile_count, first.new_tiles, first.removed_tiles),
            (1, 1, 0)
        );
        // The stroke moves to another tile: the old one is no longer named and goes.
        painted(&mut stack, 100, 200);
        let second = save(root, &stack, &mut memo);
        assert_eq!(
            (second.tile_count, second.new_tiles, second.removed_tiles),
            (1, 1, 1)
        );
        let kept_tiles = || {
            fs::read_dir(root.join(EDIT_DIR).join(TILES_DIR))
                .unwrap()
                .count()
        };
        assert_eq!(kept_tiles(), 1);
        let kept = read_part_edit(root, "l0-p2-full-pbr").unwrap().unwrap();
        let (layers, _) = decode_part_edit(root, &kept, 128, 128).unwrap();
        assert_eq!(layers, stack.layers);
        assert!(read_part_edit(root, "l0-p9-full-pbr").unwrap().is_none());
        // Reset Paint: the part and its tiles go; removing it again is not an error.
        assert!(remove_part_edit(root, "l0-p2-full-pbr").unwrap());
        assert!(read_part_edit(root, "l0-p2-full-pbr").unwrap().is_none());
        assert_eq!(kept_tiles(), 0);
        assert!(!remove_part_edit(root, "l0-p2-full-pbr").unwrap());
    }

    #[test]
    fn a_save_cut_short_leaves_the_previous_edit_whole() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let mut stack = TextureSetStack::new(128, 128).unwrap();
        painted(&mut stack, 1, 100);
        save(root, &stack, &mut TileNameMemo::default());
        // A torn save: a new tile and a half-written file, never renamed into place.
        let edit_file = part_edit_path(root, "l0-p2-full-pbr");
        fs::write(
            root.join(EDIT_DIR)
                .join(TILES_DIR)
                .join(format!("{}.t16.tmp", "c".repeat(64))),
            b"partial",
        )
        .unwrap();
        let mut torn = edit_file.as_os_str().to_owned();
        torn.push(".tmp");
        fs::write(PathBuf::from(torn), b"{\"schema\": \"cdmw_pbr_pa").unwrap();
        let kept = read_part_edit(root, "l0-p2-full-pbr").unwrap().unwrap();
        let (layers, _) = decode_part_edit(root, &kept, 128, 128).unwrap();
        assert_eq!(layers, stack.layers);
    }

    #[test]
    fn a_changed_base_resolution_or_part_refuses_the_kept_layers() {
        let kept = identity();
        assert_eq!(restore_refusal(&kept, &kept.clone()), None);
        let mut uv_moved = kept.clone();
        uv_moved.uv_layout_sha256 = "d".repeat(64);
        assert_eq!(
            restore_refusal(&kept, &uv_moved),
            None,
            "UV changes only warn"
        );
        let mut base = kept.clone();
        base.base_sha256.insert("base_color".into(), "e".repeat(64));
        assert_eq!(
            restore_refusal(&kept, &base),
            None,
            "Full PBR restores over new textures"
        );
        let mut mask_kept = kept.clone();
        mask_kept.paint_mode = "detail-mask".into();
        let mut mask_now = base.clone();
        mask_now.paint_mode = "detail-mask".into();
        assert_eq!(
            restore_refusal(&mask_kept, &mask_now),
            Some(RestoreRefusal::BaseChanged)
        );
        let mut size = kept.clone();
        size.resolution = 256;
        assert_eq!(
            restore_refusal(&kept, &size),
            Some(RestoreRefusal::Resolution {
                kept: 128,
                now: 256
            })
        );
        let mut flipped = kept.clone();
        flipped.v_flip = true;
        assert_eq!(
            restore_refusal(&kept, &flipped),
            Some(RestoreRefusal::FlippedUvs)
        );
        let mut mode = kept;
        mode.paint_mode = "cutout-alpha".into();
        assert_eq!(
            restore_refusal(&identity(), &mode),
            Some(RestoreRefusal::OtherPart)
        );
    }

    #[test]
    fn the_baked_cache_replaces_the_parts_older_bake_only() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let old = "l0-p2-full-pbr-0000000000000000.bkm";
        let other = "l0-p3-full-pbr-0000000000000000.bkm";
        write_baked_cache(root, old, b"old").unwrap();
        write_baked_cache(root, other, b"other").unwrap();
        let new = "l0-p2-full-pbr-1111111111111111.bkm";
        assert_eq!(
            write_baked_cache(root, new, b"new").unwrap(),
            format!("{CACHE_DIR}/{new}")
        );
        assert!(read_baked_cache(root, old).is_none());
        assert_eq!(read_baked_cache(root, new).as_deref(), Some(&b"new"[..]));
        assert_eq!(
            read_baked_cache(root, other).as_deref(),
            Some(&b"other"[..])
        );
    }
}
