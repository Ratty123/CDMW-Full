#![forbid(unsafe_code)]

//! Helper utilities for single-channel mask packing, Apply-to-Mesh PNG staging,
//! and `pbr_paint_apply` protocol payloads inside `cdmw_mesh_lab`.

use serde_json::{Value, json};
use std::path::Path;

pub(super) struct PbrPaintDirectFileSpec<'a> {
    pub role: &'a str,
    pub source_sha256: &'a str,
    pub pixels: &'a [u8],
}

pub(super) struct BakedPbrApplyInputs<'a> {
    pub part_index: u32,
    pub part_name: &'a str,
    pub material_name: &'a str,
    pub width: u32,
    pub height: u32,
    pub normal_y_inverted: bool,
    pub open_build_mod: bool,
    pub auto_sync: bool,
    pub albedo_rgba8: &'a [u8],
    pub material_rgba8: &'a [u8],
    pub normal_rgba8: Option<&'a [u8]>,
    pub emissive_rgba8: Option<&'a [u8]>,
}

pub(super) fn extract_channel_preview_rgba8(src_rgba8: &[u8], channel_index: usize) -> Vec<u8> {
    let ch = channel_index.min(3);
    let mut out = Vec::with_capacity(src_rgba8.len());
    for px in src_rgba8.chunks_exact(4) {
        let v = px[ch];
        out.extend_from_slice(&[v, v, v, 255]);
    }
    out
}

pub(super) fn pack_single_channel_into_rgba8(
    orig_rgba8: &[u8],
    channel_index: usize,
    scalar_rgba8: &[u8],
) -> Result<Vec<u8>, String> {
    if channel_index >= 4 {
        return Err(format!("invalid RGBA channel index {channel_index}"));
    }
    if orig_rgba8.len() != scalar_rgba8.len() || !orig_rgba8.len().is_multiple_of(4) {
        return Err(format!(
            "mask buffer length mismatch: orig={} scalar={}",
            orig_rgba8.len(),
            scalar_rgba8.len()
        ));
    }
    let mut out = orig_rgba8.to_vec();
    for (dst, src) in out.chunks_exact_mut(4).zip(scalar_rgba8.chunks_exact(4)) {
        dst[channel_index] = src[0];
    }
    Ok(out)
}

#[must_use]
pub(super) fn has_non_opaque_alpha(rgba8: &[u8]) -> bool {
    rgba8.chunks_exact(4).any(|px| px[3] < 252)
}

#[must_use]
pub(super) fn has_non_black_emissive(rgba8: &[u8]) -> bool {
    rgba8.chunks_exact(4).any(|px| (px[0] | px[1] | px[2]) != 0)
}

fn prune_old_apply_pngs(dir: &Path, current_sequence: u64) {
    let cutoff = current_sequence.saturating_sub(8);
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if !name.ends_with(".png") {
            continue;
        }
        let Some(seq) = name
            .strip_prefix('r')
            .and_then(|rest| rest.split_once('_'))
            .and_then(|(digits, _)| digits.parse::<u64>().ok())
        else {
            continue;
        };
        if seq < cutoff {
            let _ = std::fs::remove_file(entry.path());
        }
    }
}

fn write_apply_png(
    session_root: &Path,
    rel_name: &str,
    width: u32,
    height: u32,
    pixels: &[u8],
) -> Result<String, String> {
    let dir = session_root.join("pbr_paint_apply");
    std::fs::create_dir_all(&dir)
        .map_err(|err| format!("failed creating {}: {err}", dir.display()))?;
    let target = dir.join(rel_name);
    let file = std::fs::File::create(&target)
        .map_err(|err| format!("failed creating {}: {err}", target.display()))?;
    let mut encoder = png::Encoder::new(file, width, height);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder
        .write_header()
        .map_err(|err| err.to_string())?
        .write_image_data(pixels)
        .map_err(|err| err.to_string())?;
    Ok(format!("pbr_paint_apply/{rel_name}"))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn build_direct_textures_apply_payload(
    session_root: &Path,
    sequence: u64,
    part_index: u32,
    part_name: &str,
    material_name: &str,
    label: &str,
    width: u32,
    height: u32,
    open_build_mod: bool,
    auto_sync: bool,
    specs: &[PbrPaintDirectFileSpec<'_>],
) -> Result<Value, String> {
    let mut textures = Vec::with_capacity(specs.len());
    for (idx, spec) in specs.iter().enumerate() {
        let filename = format!("r{sequence}_{idx}_{}.png", spec.role);
        let rel = write_apply_png(session_root, &filename, width, height, spec.pixels)?;
        textures.push(json!({
            "role": spec.role,
            "source_sha256": spec.source_sha256.to_ascii_lowercase(),
            "file": rel,
            "width": width,
            "height": height,
        }));
    }
    prune_old_apply_pngs(&session_root.join("pbr_paint_apply"), sequence);
    Ok(json!({
        "apply_mode": "direct_textures",
        "part_index": part_index,
        "part_name": part_name,
        "material_name": material_name,
        "label": label,
        "open_build_mod": open_build_mod,
        "auto_sync": auto_sync,
        "textures": textures,
    }))
}

pub(super) fn build_baked_pbr_apply_payload(
    session_root: &Path,
    sequence: u64,
    inputs: &BakedPbrApplyInputs<'_>,
) -> Result<Value, String> {
    let base_rel = write_apply_png(
        session_root,
        &format!("r{sequence}_base_color.png"),
        inputs.width,
        inputs.height,
        inputs.albedo_rgba8,
    )?;
    let mat_rel = write_apply_png(
        session_root,
        &format!("r{sequence}_material.png"),
        inputs.width,
        inputs.height,
        inputs.material_rgba8,
    )?;
    let mut files = serde_json::Map::new();
    files.insert("base_color".to_owned(), Value::String(base_rel));
    files.insert("material".to_owned(), Value::String(mat_rel));

    if let Some(normal) = inputs.normal_rgba8 {
        let norm_rel = write_apply_png(
            session_root,
            &format!("r{sequence}_normal.png"),
            inputs.width,
            inputs.height,
            normal,
        )?;
        files.insert("normal".to_owned(), Value::String(norm_rel));
    }
    if let Some(emissive) = inputs
        .emissive_rgba8
        .filter(|px| has_non_black_emissive(px))
    {
        let em_rel = write_apply_png(
            session_root,
            &format!("r{sequence}_emissive.png"),
            inputs.width,
            inputs.height,
            emissive,
        )?;
        files.insert("emissive".to_owned(), Value::String(em_rel));
    }
    prune_old_apply_pngs(&session_root.join("pbr_paint_apply"), sequence);

    Ok(json!({
        "apply_mode": "baked_plain_pbr",
        "part_index": inputs.part_index,
        "part_name": inputs.part_name,
        "material_name": inputs.material_name,
        "resolution": inputs.width,
        "width": inputs.width,
        "height": inputs.height,
        "has_cutout_alpha": has_non_opaque_alpha(inputs.albedo_rgba8),
        "normal_y_inverted": inputs.normal_y_inverted,
        "open_build_mod": inputs.open_build_mod,
        "auto_sync": inputs.auto_sync,
        "files": Value::Object(files),
    }))
}
