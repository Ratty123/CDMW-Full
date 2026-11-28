#![forbid(unsafe_code)]

use cdmw_evidence::sha256_bytes;
use serde::{Deserialize, Serialize};
use thiserror::Error;

pub const DDS_MAX_DIMENSION: u32 = 16_384;
pub const DDS_MAX_PAYLOAD_BYTES: usize = 512 * 1024 * 1024;
pub const MATERIAL_SIDECAR_MAX_BYTES: usize = 16 * 1024 * 1024;
const DDPF_ALPHA: u32 = 0x0000_0002;
const DDPF_FOURCC: u32 = 0x0000_0004;
const DDPF_ALPHAPIXELS: u32 = 0x0000_0001;
const DDPF_RGB: u32 = 0x0000_0040;
const DDPF_LUMINANCE: u32 = 0x0002_0000;
const DDS_RESOURCE_DIMENSION_TEXTURE2D: u32 = 3;
const DDS_RESOURCE_MISC_TEXTURECUBE: u32 = 0x0000_0004;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TextureRole {
    BaseColor,
    Normal,
    Material,
    Roughness,
    Metalness,
    Occlusion,
    Specular,
    Glossiness,
    Emissive,
    Opacity,
    Height,
    Flow,
    LayerMask,
    SkinDetailMask,
    ShaderMask,
    ShaderNormal,
    SkinDetailNormal,
    SkinDetailMaterial,
    Unknown,
}

impl TextureRole {
    #[must_use]
    pub fn from_parameter_name(value: &str) -> Self {
        let normalized = value
            .chars()
            .filter(char::is_ascii_alphanumeric)
            .flat_map(char::to_lowercase)
            .collect::<String>();
        if matches!(
            normalized.as_str(),
            "wingflowtex1"
                | "tornpatterntexture"
                | "posterglownoisetex"
                | "dissolvenoisetex"
                | "hairanisotropydetailmasktexture"
        ) {
            Self::ShaderMask
        } else if normalized == "hairanisotropydetailnormaltexture" {
            Self::ShaderNormal
        } else if normalized == "skindetailmasktexture" {
            Self::SkinDetailMask
        } else if normalized == "skindetailnormaltexture" {
            Self::SkinDetailNormal
        } else if normalized == "skindetailmaterialtexture" {
            Self::SkinDetailMaterial
        } else if matches!(
            normalized.as_str(),
            "colorblendingmasktexture" | "detailmasktexture"
        ) {
            Self::LayerMask
        } else if normalized.contains("normal") {
            Self::Normal
        } else if normalized.contains("roughness") {
            Self::Roughness
        } else if normalized.contains("metalness") || normalized.contains("metallic") {
            Self::Metalness
        } else if normalized.contains("ambientocclusion")
            || normalized.contains("occlusion")
            || normalized == "aotexture"
        {
            Self::Occlusion
        } else if normalized.contains("emissive") {
            Self::Emissive
        } else if normalized.contains("opacity") || normalized.contains("alpha") {
            Self::Opacity
        } else if normalized.contains("flow")
            || normalized.contains("ssdm")
            || normalized.contains("direction")
        {
            Self::Flow
        } else if normalized.contains("height") || normalized.contains("displacement") {
            Self::Height
        } else if normalized.contains("specular") {
            Self::Specular
        } else if normalized.contains("gloss") {
            Self::Glossiness
        } else if normalized.contains("materialtexture") || normalized == "sptexture" {
            Self::Material
        } else if normalized.contains("mask")
            || normalized.contains("blend")
            || normalized == "rgbtexture"
        {
            Self::Unknown
        } else if normalized.contains("basecolor")
            || normalized.contains("overlaycolor")
            || normalized.contains("diffuse")
            || normalized.contains("albedo")
            || normalized.ends_with("colortexture")
        {
            Self::BaseColor
        } else {
            Self::Unknown
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ColorSpace {
    Srgb,
    Linear,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DdsAlphaMode {
    #[default]
    Unknown,
    Straight,
    Premultiplied,
    Opaque,
    Custom,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum DdsFormat {
    Bc1Unorm,
    Bc1Srgb,
    Bc2Unorm,
    Bc2Srgb,
    Bc3Unorm,
    Bc3Srgb,
    Bc4Unorm,
    Bc4Snorm,
    Bc5Unorm,
    Bc5Snorm,
    Bc6hUnsignedFloat,
    Bc6hSignedFloat,
    Bc7Unorm,
    Bc7Srgb,
    R8Unorm,
    R8Snorm,
    A8Unorm,
    Rg8Unorm,
    Rg8Snorm,
    Rgba8Unorm,
    Rgba8Snorm,
    Rgba8Srgb,
    Bgra8Unorm,
    Bgra8Srgb,
    Bgrx8Unorm,
    Bgrx8Srgb,
    R16Float,
    Rg16Float,
    Rgba16Float,
    R32Float,
    Rg32Float,
    Rgba32Float,
    Unknown { four_cc: String, dxgi: Option<u32> },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DdsMetadata {
    pub width: u32,
    pub height: u32,
    pub depth: u32,
    pub mip_count: u32,
    pub array_size: u32,
    pub is_cube: bool,
    #[serde(default)]
    pub alpha_mode: DdsAlphaMode,
    #[serde(default = "default_resource_dimension")]
    pub resource_dimension: u32,
    pub format: DdsFormat,
    pub color_space: ColorSpace,
    pub source_sha256: String,
    pub payload_offset: usize,
    pub warnings: Vec<String>,
}

fn default_resource_dimension() -> u32 {
    DDS_RESOURCE_DIMENSION_TEXTURE2D
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdsMipLevel {
    pub level: u32,
    pub width: u32,
    pub height: u32,
    pub byte_offset: usize,
    pub byte_length: usize,
    pub bytes_per_row: u32,
    pub rows_per_image: u32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdsUploadPlan {
    pub metadata: DdsMetadata,
    pub levels: Vec<DdsMipLevel>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecodedRgba8 {
    pub width: u32,
    pub height: u32,
    pub pixels: Vec<u8>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MaterialTextureReference {
    pub wrapper_type: String,
    pub submesh_name: String,
    pub material_name: String,
    pub parameter_name: String,
    pub path: String,
    pub role: TextureRole,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MaterialParameterKind {
    Float,
    Float2,
    Float3,
    Half2,
    Color,
    Byte4,
    BitFlag32,
    UnsignedInteger,
    SignedInteger,
    Boolean,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MaterialParameterConfidence {
    Explicit,
    Incomplete,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MaterialParameter {
    pub wrapper_type: String,
    pub submesh_name: String,
    pub material_name: String,
    pub parameter_type: String,
    pub parameter_name: String,
    pub raw_value: Option<String>,
    pub attributes: Vec<(String, String)>,
    pub kind: MaterialParameterKind,
    pub confidence: MaterialParameterConfidence,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MaterialSidecar {
    pub textures: Vec<MaterialTextureReference>,
    pub parameters: Vec<MaterialParameter>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Error)]
pub enum MaterialSidecarError {
    #[error("material sidecar exceeds the {MATERIAL_SIDECAR_MAX_BYTES}-byte resource limit")]
    ResourceLimit,
    #[error("material sidecar is not valid UTF-8")]
    InvalidEncoding,
}

#[derive(Debug, Error)]
pub enum TextureError {
    #[error("DDS payload exceeds the {DDS_MAX_PAYLOAD_BYTES}-byte resource limit")]
    ResourceLimit,
    #[error("DDS header is missing or truncated")]
    Truncated,
    #[error("DDS magic or header size is invalid")]
    InvalidHeader,
    #[error("DDS dimensions or mip count are invalid")]
    InvalidDimensions,
    #[error("DDS format or resource kind is not supported for direct 2D GPU upload")]
    UnsupportedUpload,
    #[error("DDS mip payload is truncated")]
    TruncatedPayload,
    #[error("DDS format is not supported for CPU material composition")]
    UnsupportedDecode,
    #[error("RGBA8 pixel payload length does not match the requested DDS dimensions")]
    InvalidPixelPayload,
}

pub fn plan_2d_upload(bytes: &[u8], role: TextureRole) -> Result<DdsUploadPlan, TextureError> {
    let metadata = inspect_dds(bytes, role)?;
    plan_inspected_upload(bytes, metadata)
}

/// Reuse a digest verified by the owning reader for these immutable bytes.
/// This still validates the header and every mip range; it does not verify the digest.
pub fn plan_2d_upload_with_verified_sha256(
    bytes: &[u8],
    role: TextureRole,
    sha256: &str,
) -> Result<DdsUploadPlan, TextureError> {
    let metadata = inspect_dds_with_verified_sha256(bytes, role, sha256)?;
    plan_inspected_upload(bytes, metadata)
}

fn plan_inspected_upload(
    bytes: &[u8],
    metadata: DdsMetadata,
) -> Result<DdsUploadPlan, TextureError> {
    if metadata.depth != 1
        || metadata.array_size != 1
        || metadata.is_cube
        || (metadata.resource_dimension != 0
            && metadata.resource_dimension != DDS_RESOURCE_DIMENSION_TEXTURE2D)
    {
        return Err(TextureError::UnsupportedUpload);
    }
    let (block_width, block_height, bytes_per_block) = format_block(&metadata.format)?;
    let mut offset = metadata.payload_offset;
    let mut width = metadata.width;
    let mut height = metadata.height;
    let mut levels = Vec::with_capacity(metadata.mip_count as usize);
    for level in 0..metadata.mip_count {
        let columns = width.div_ceil(block_width);
        let rows = height.div_ceil(block_height);
        let bytes_per_row = columns
            .checked_mul(bytes_per_block)
            .ok_or(TextureError::ResourceLimit)?;
        let byte_length_u32 = bytes_per_row
            .checked_mul(rows)
            .ok_or(TextureError::ResourceLimit)?;
        let byte_length =
            usize::try_from(byte_length_u32).map_err(|_| TextureError::ResourceLimit)?;
        let end = offset
            .checked_add(byte_length)
            .ok_or(TextureError::ResourceLimit)?;
        if end > bytes.len() {
            return Err(TextureError::TruncatedPayload);
        }
        levels.push(DdsMipLevel {
            level,
            width,
            height,
            byte_offset: offset,
            byte_length,
            bytes_per_row,
            rows_per_image: rows,
        });
        offset = end;
        width = (width / 2).max(1);
        height = (height / 2).max(1);
    }
    Ok(DdsUploadPlan { metadata, levels })
}

/// Decode the first DDS mip into tightly packed RGBA8 pixels for material
/// composition. Block decoders always target a 4x4 scratch tile so non-multiple
/// dimensions cannot write beyond the destination image.
pub fn decode_dds_rgba8(bytes: &[u8], role: TextureRole) -> Result<DecodedRgba8, TextureError> {
    let plan = plan_2d_upload(bytes, role)?;
    let level = plan.levels.first().ok_or(TextureError::TruncatedPayload)?;
    decode_planned_mip_with_role(bytes, &plan.metadata, level, role)
}

/// Decode the first DDS mip into RGBA8 for bytes whose SHA-256 was already verified.
pub fn decode_dds_rgba8_with_verified_sha256(
    bytes: &[u8],
    role: TextureRole,
    sha256: &str,
) -> Result<DecodedRgba8, TextureError> {
    let plan = plan_2d_upload_with_verified_sha256(bytes, role, sha256)?;
    let level = plan.levels.first().ok_or(TextureError::TruncatedPayload)?;
    decode_planned_mip_with_role(bytes, &plan.metadata, level, role)
}

/// Alpha-weighted linear luminance, decoding only the first mip at most 64px.
/// Sources without a small authored mip require the CPU composition route.
pub fn dds_mean_luminance(bytes: &[u8]) -> Result<f32, TextureError> {
    let plan = plan_2d_upload(bytes, TextureRole::BaseColor)?;
    mean_luminance_from_plan(bytes, &plan)
}

/// Small-mip luminance for immutable bytes whose digest was already checked.
pub fn dds_mean_luminance_with_verified_sha256(
    bytes: &[u8],
    sha256: &str,
) -> Result<f32, TextureError> {
    let plan = plan_2d_upload_with_verified_sha256(bytes, TextureRole::BaseColor, sha256)?;
    mean_luminance_from_plan(bytes, &plan)
}

/// The same mean for any DDS, such as a live texture edit, which has one mip (B item 6):
/// from its first mip at most 64px when it has one, else from up to 65,536 evenly
/// spread pixels of its first mip.
pub fn dds_mean_luminance_of_any_size(bytes: &[u8]) -> Result<f32, TextureError> {
    let plan = plan_2d_upload(bytes, TextureRole::BaseColor)?;
    if plan
        .levels
        .iter()
        .any(|level| level.width.max(level.height) <= 64)
    {
        return mean_luminance_from_plan(bytes, &plan);
    }
    let level = plan.levels.first().ok_or(TextureError::TruncatedPayload)?;
    let image = decode_planned_mip(bytes, &plan.metadata, level)?;
    let step = (image.pixels.len() / 4).div_ceil(65_536).max(1);
    Ok(mean_luminance_of_pixels(
        image.pixels.chunks_exact(4).step_by(step),
    ))
}

fn mean_luminance_from_plan(bytes: &[u8], plan: &DdsUploadPlan) -> Result<f32, TextureError> {
    let level = plan
        .levels
        .iter()
        .find(|level| level.width.max(level.height) <= 64)
        .ok_or(TextureError::UnsupportedDecode)?;
    let image = decode_planned_mip(bytes, &plan.metadata, level)?;
    Ok(mean_luminance_of_pixels(image.pixels.chunks_exact(4)))
}

fn mean_luminance_of_pixels<'a>(pixels: impl Iterator<Item = &'a [u8]>) -> f32 {
    let mut luminance = 0.0_f64;
    let mut alpha = 0.0_f64;
    for pixel in pixels {
        let linear = |value: u8| {
            let value = f64::from(value) / 255.0;
            if value <= 0.04045 {
                value / 12.92
            } else {
                ((value + 0.055) / 1.055).powf(2.4)
            }
        };
        let weight = f64::from(pixel[3]) / 255.0;
        luminance +=
            (0.2126 * linear(pixel[0]) + 0.7152 * linear(pixel[1]) + 0.0722 * linear(pixel[2]))
                * weight;
        alpha += weight;
    }
    if alpha > 0.0 {
        (luminance / alpha) as f32
    } else {
        1.0
    }
}

fn decode_planned_mip(
    bytes: &[u8],
    metadata: &DdsMetadata,
    level: &DdsMipLevel,
) -> Result<DecodedRgba8, TextureError> {
    decode_planned_mip_with_role(bytes, metadata, level, TextureRole::Unknown)
}

fn reconstruct_normal_z_u8(r: u8, g: u8) -> u8 {
    let nx = (f32::from(r) / 255.0) * 2.0 - 1.0;
    let ny = (f32::from(g) / 255.0) * 2.0 - 1.0;
    let nz = (1.0 - nx * nx - ny * ny).max(0.0).sqrt();
    ((nz * 0.5 + 0.5) * 255.0).round().clamp(0.0, 255.0) as u8
}

fn hdr_float_to_display_u8(value: f32) -> u8 {
    if !value.is_finite() || value <= 0.0 {
        return 0;
    }
    let tm = value / (1.0 + value);
    let srgb = if tm <= 0.003_130_8 {
        tm * 12.92
    } else {
        1.055 * tm.powf(1.0 / 2.4) - 0.055
    };
    (srgb.clamp(0.0, 1.0) * 255.0).round() as u8
}

fn float_component_to_u8(value: f32, hdr_display: bool) -> u8 {
    if hdr_display {
        hdr_float_to_display_u8(value)
    } else {
        float_to_unorm8(value)
    }
}

fn decode_planned_mip_with_role(
    bytes: &[u8],
    metadata: &DdsMetadata,
    level: &DdsMipLevel,
    role: TextureRole,
) -> Result<DecodedRgba8, TextureError> {
    let pixel_count = usize::try_from(level.width)
        .ok()
        .and_then(|width| {
            usize::try_from(level.height)
                .ok()
                .and_then(|height| width.checked_mul(height))
        })
        .ok_or(TextureError::ResourceLimit)?;
    let output_len = pixel_count
        .checked_mul(4)
        .ok_or(TextureError::ResourceLimit)?;
    if output_len > DDS_MAX_PAYLOAD_BYTES {
        return Err(TextureError::ResourceLimit);
    }
    let mut pixels = vec![0_u8; output_len];
    let source = bytes
        .get(level.byte_offset..level.byte_offset.saturating_add(level.byte_length))
        .ok_or(TextureError::TruncatedPayload)?;
    let reconstruct_normal_z = matches!(
        role,
        TextureRole::Normal | TextureRole::ShaderNormal | TextureRole::SkinDetailNormal
    );
    let hdr_display = matches!(
        role,
        TextureRole::BaseColor | TextureRole::Emissive | TextureRole::Unknown
    );
    let opaque_alpha = metadata.alpha_mode == DdsAlphaMode::Opaque;

    match metadata.format {
        DdsFormat::Bc1Unorm | DdsFormat::Bc1Srgb => decode_rgba_blocks(
            source,
            level.width,
            level.height,
            8,
            &mut pixels,
            bcdec_rs::bc1,
        )?,
        DdsFormat::Bc2Unorm | DdsFormat::Bc2Srgb => decode_rgba_blocks(
            source,
            level.width,
            level.height,
            16,
            &mut pixels,
            bcdec_rs::bc2,
        )?,
        DdsFormat::Bc3Unorm | DdsFormat::Bc3Srgb => decode_rgba_blocks(
            source,
            level.width,
            level.height,
            16,
            &mut pixels,
            bcdec_rs::bc3,
        )?,
        DdsFormat::Bc7Unorm | DdsFormat::Bc7Srgb => decode_rgba_blocks(
            source,
            level.width,
            level.height,
            16,
            &mut pixels,
            bcdec_rs::bc7,
        )?,
        DdsFormat::Bc4Unorm | DdsFormat::Bc4Snorm => decode_bc4_blocks(
            source,
            level.width,
            level.height,
            matches!(metadata.format, DdsFormat::Bc4Snorm),
            &mut pixels,
        )?,
        DdsFormat::Bc5Unorm | DdsFormat::Bc5Snorm => decode_bc5_blocks(
            source,
            level.width,
            level.height,
            matches!(metadata.format, DdsFormat::Bc5Snorm),
            reconstruct_normal_z,
            &mut pixels,
        )?,
        DdsFormat::Bc6hUnsignedFloat | DdsFormat::Bc6hSignedFloat => decode_bc6_blocks(
            source,
            level.width,
            level.height,
            matches!(metadata.format, DdsFormat::Bc6hSignedFloat),
            hdr_display,
            &mut pixels,
        )?,
        DdsFormat::R8Unorm => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.iter().copied()) {
                destination.copy_from_slice(&[value, value, value, 255]);
            }
        }
        DdsFormat::R8Snorm => {
            for (destination, &byte) in pixels.chunks_exact_mut(4).zip(source.iter()) {
                let s = ((byte as i8 as f32) / 127.0).clamp(-1.0, 1.0) * 0.5 + 0.5;
                let v = float_to_unorm8(s);
                destination.copy_from_slice(&[v, v, v, 255]);
            }
        }
        DdsFormat::A8Unorm => {
            for (destination, &alpha) in pixels.chunks_exact_mut(4).zip(source.iter()) {
                destination.copy_from_slice(&[255, 255, 255, alpha]);
            }
        }
        DdsFormat::Rg8Unorm => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(2)) {
                let b = if reconstruct_normal_z {
                    reconstruct_normal_z_u8(value[0], value[1])
                } else {
                    0
                };
                destination.copy_from_slice(&[value[0], value[1], b, 255]);
            }
        }
        DdsFormat::Rg8Snorm => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(2)) {
                let r =
                    float_to_unorm8(((value[0] as i8 as f32) / 127.0).clamp(-1.0, 1.0) * 0.5 + 0.5);
                let g =
                    float_to_unorm8(((value[1] as i8 as f32) / 127.0).clamp(-1.0, 1.0) * 0.5 + 0.5);
                let b = if reconstruct_normal_z {
                    reconstruct_normal_z_u8(r, g)
                } else {
                    0
                };
                destination.copy_from_slice(&[r, g, b, 255]);
            }
        }
        DdsFormat::Rgba8Unorm | DdsFormat::Rgba8Srgb => {
            pixels.copy_from_slice(source);
            if opaque_alpha {
                for destination in pixels.chunks_exact_mut(4) {
                    destination[3] = 255;
                }
            }
        }
        DdsFormat::Rgba8Snorm => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(4)) {
                for (out, &byte) in destination.iter_mut().zip(value.iter()) {
                    let s = ((byte as i8 as f32) / 127.0).clamp(-1.0, 1.0) * 0.5 + 0.5;
                    *out = float_to_unorm8(s);
                }
            }
        }
        DdsFormat::Bgra8Unorm | DdsFormat::Bgra8Srgb => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(4)) {
                destination.copy_from_slice(&[
                    value[2],
                    value[1],
                    value[0],
                    if opaque_alpha { 255 } else { value[3] },
                ]);
            }
        }
        DdsFormat::Bgrx8Unorm | DdsFormat::Bgrx8Srgb => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(4)) {
                destination.copy_from_slice(&[value[2], value[1], value[0], 255]);
            }
        }
        DdsFormat::R16Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(2)) {
                let v = half_to_f32(u16::from_le_bytes([value[0], value[1]]));
                let c = float_component_to_u8(v, hdr_display);
                destination.copy_from_slice(&[c, c, c, 255]);
            }
        }
        DdsFormat::Rg16Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(4)) {
                let r = float_component_to_u8(
                    half_to_f32(u16::from_le_bytes([value[0], value[1]])),
                    hdr_display,
                );
                let g = float_component_to_u8(
                    half_to_f32(u16::from_le_bytes([value[2], value[3]])),
                    hdr_display,
                );
                let b = if reconstruct_normal_z {
                    reconstruct_normal_z_u8(r, g)
                } else {
                    0
                };
                destination.copy_from_slice(&[r, g, b, 255]);
            }
        }
        DdsFormat::Rgba16Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(8)) {
                for component in 0..3 {
                    let bits = u16::from_le_bytes([value[component * 2], value[component * 2 + 1]]);
                    destination[component] = float_component_to_u8(half_to_f32(bits), hdr_display);
                }
                let alpha_bits = u16::from_le_bytes([value[6], value[7]]);
                destination[3] = float_to_unorm8(half_to_f32(alpha_bits));
            }
        }
        DdsFormat::R32Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(4)) {
                let v = f32::from_le_bytes([value[0], value[1], value[2], value[3]]);
                let c = float_component_to_u8(v, hdr_display);
                destination.copy_from_slice(&[c, c, c, 255]);
            }
        }
        DdsFormat::Rg32Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(8)) {
                let r = float_component_to_u8(
                    f32::from_le_bytes([value[0], value[1], value[2], value[3]]),
                    hdr_display,
                );
                let g = float_component_to_u8(
                    f32::from_le_bytes([value[4], value[5], value[6], value[7]]),
                    hdr_display,
                );
                let b = if reconstruct_normal_z {
                    reconstruct_normal_z_u8(r, g)
                } else {
                    0
                };
                destination.copy_from_slice(&[r, g, b, 255]);
            }
        }
        DdsFormat::Rgba32Float => {
            for (destination, value) in pixels.chunks_exact_mut(4).zip(source.chunks_exact(16)) {
                for (component, dst) in destination.iter_mut().enumerate().take(3) {
                    let offset = component * 4;
                    *dst = float_component_to_u8(
                        f32::from_le_bytes([
                            value[offset],
                            value[offset + 1],
                            value[offset + 2],
                            value[offset + 3],
                        ]),
                        hdr_display,
                    );
                }
                destination[3] = float_to_unorm8(f32::from_le_bytes([
                    value[12], value[13], value[14], value[15],
                ]));
            }
        }
        DdsFormat::Unknown { .. } => return Err(TextureError::UnsupportedDecode),
    }

    Ok(DecodedRgba8 {
        width: level.width,
        height: level.height,
        pixels,
    })
}

/// Encode one tightly packed RGBA8 mip as a DX10 DDS. Authored colour outputs
/// receive an sRGB format marker while technical maps remain linear.
pub fn encode_rgba8_dds(
    width: u32,
    height: u32,
    pixels: &[u8],
    role: TextureRole,
) -> Result<Vec<u8>, TextureError> {
    validate_dimensions(width, height, 1)?;
    let expected = usize::try_from(width)
        .ok()
        .and_then(|value| {
            usize::try_from(height)
                .ok()
                .and_then(|height| value.checked_mul(height))
        })
        .and_then(|value| value.checked_mul(4))
        .ok_or(TextureError::ResourceLimit)?;
    if expected != pixels.len() {
        return Err(TextureError::InvalidPixelPayload);
    }
    let total = 148_usize
        .checked_add(expected)
        .ok_or(TextureError::ResourceLimit)?;
    if total > DDS_MAX_PAYLOAD_BYTES {
        return Err(TextureError::ResourceLimit);
    }
    let mut bytes = vec![0_u8; total];
    bytes[..4].copy_from_slice(b"DDS ");
    write_u32_at(&mut bytes, 4, 124);
    write_u32_at(&mut bytes, 8, 0x0000_100f);
    write_u32_at(&mut bytes, 12, height);
    write_u32_at(&mut bytes, 16, width);
    write_u32_at(
        &mut bytes,
        20,
        width.checked_mul(4).ok_or(TextureError::ResourceLimit)?,
    );
    write_u32_at(&mut bytes, 28, 1);
    write_u32_at(&mut bytes, 76, 32);
    write_u32_at(&mut bytes, 80, DDPF_FOURCC);
    bytes[84..88].copy_from_slice(b"DX10");
    write_u32_at(&mut bytes, 108, 0x0000_1000);
    let dxgi = if matches!(role, TextureRole::BaseColor | TextureRole::Emissive) {
        29
    } else {
        28
    };
    write_u32_at(&mut bytes, 128, dxgi);
    write_u32_at(&mut bytes, 132, 3);
    write_u32_at(&mut bytes, 140, 1);
    bytes[148..].copy_from_slice(pixels);
    Ok(bytes)
}

/// Encode a composed texture with a complete mip chain, retaining level zero
/// exactly. Colour is filtered in linear light with alpha coverage; normal
/// vectors are renormalized and scalar/packed maps stay linear.
pub fn encode_rgba8_mipmapped_dds(
    width: u32,
    height: u32,
    pixels: &[u8],
    role: TextureRole,
) -> Result<Vec<u8>, TextureError> {
    validate_dimensions(width, height, 1)?;
    let mut total = 148_u64;
    let (mut w, mut h) = (width, height);
    let mut mip_count = 0_u32;
    loop {
        total += u64::from(w) * u64::from(h) * 4;
        if total > DDS_MAX_PAYLOAD_BYTES as u64 {
            return Err(TextureError::ResourceLimit);
        }
        mip_count += 1;
        if w == 1 && h == 1 {
            break;
        }
        (w, h) = ((w / 2).max(1), (h / 2).max(1));
    }
    let mut bytes = encode_rgba8_dds(width, height, pixels, role)?;
    bytes.reserve_exact(total as usize - bytes.len());
    let color = matches!(role, TextureRole::BaseColor | TextureRole::Emissive);
    let normal = matches!(role, TextureRole::Normal | TextureRole::SkinDetailNormal);
    let linear: [f32; 256] = std::array::from_fn(|index| {
        let value = index as f32 / 255.0;
        if color && value > 0.04045 {
            ((value + 0.055) / 1.055).powf(2.4)
        } else if color {
            value / 12.92
        } else {
            value
        }
    });
    (w, h) = (width, height);
    let mut offset = 148_usize;
    while w > 1 || h > 1 {
        let (next_w, next_h) = ((w / 2).max(1), (h / 2).max(1));
        let source = &bytes[offset..];
        let mut next = Vec::with_capacity((next_w * next_h * 4) as usize);
        for y in 0..next_h {
            for x in 0..next_w {
                let mut sum = [0.0_f32; 4];
                let mut count = 0.0_f32;
                // Include the last row/column of non-power-of-two images.
                for sy in y * h / next_h..(y + 1) * h / next_h {
                    for sx in x * w / next_w..(x + 1) * w / next_w {
                        let index = ((sy * w + sx) * 4) as usize;
                        let alpha = f32::from(source[index + 3]) / 255.0;
                        for channel in 0..3 {
                            let value = if normal && channel == 2 && source[index + 2] == 0 {
                                let nx = linear[usize::from(source[index])] * 2.0 - 1.0;
                                let ny = linear[usize::from(source[index + 1])] * 2.0 - 1.0;
                                let nz = (1.0 - nx * nx - ny * ny).max(0.0).sqrt();
                                nz * 0.5 + 0.5
                            } else {
                                linear[usize::from(source[index + channel])]
                            };
                            sum[channel] += if color { value * alpha } else { value };
                        }
                        sum[3] += alpha;
                        count += 1.0;
                    }
                }
                let divisor = if color {
                    sum[3].max(f32::EPSILON)
                } else {
                    count
                };
                let mut rgb = [sum[0] / divisor, sum[1] / divisor, sum[2] / divisor];
                if normal {
                    let vector = rgb.map(|value| value * 2.0 - 1.0);
                    let length = vector.iter().map(|value| value * value).sum::<f32>().sqrt();
                    rgb = if length > f32::EPSILON {
                        vector.map(|value| (value / length + 1.0) * 0.5)
                    } else {
                        [0.5, 0.5, 1.0]
                    };
                } else if color {
                    rgb = rgb.map(|value| {
                        if value <= 0.003_130_8 {
                            value * 12.92
                        } else {
                            1.055 * value.powf(1.0 / 2.4) - 0.055
                        }
                    });
                }
                next.extend(rgb.map(|value| (value.clamp(0.0, 1.0) * 255.0).round() as u8));
                next.push((sum[3] / count * 255.0).round() as u8);
            }
        }
        offset = bytes.len();
        bytes.extend_from_slice(&next);
        (w, h) = (next_w, next_h);
    }
    if mip_count > 1 {
        write_u32_at(&mut bytes, 8, 0x0002_100f);
        write_u32_at(&mut bytes, 28, mip_count);
        write_u32_at(&mut bytes, 108, 0x0040_1008);
    }
    Ok(bytes)
}

fn decode_rgba_blocks(
    source: &[u8],
    width: u32,
    height: u32,
    bytes_per_block: usize,
    pixels: &mut [u8],
    decoder: fn(&[u8], &mut [u8], usize),
) -> Result<(), TextureError> {
    let columns = width.div_ceil(4);
    let rows = height.div_ceil(4);
    for block_y in 0..rows {
        for block_x in 0..columns {
            let block_index = usize::try_from(block_y * columns + block_x)
                .map_err(|_| TextureError::ResourceLimit)?;
            let offset = block_index
                .checked_mul(bytes_per_block)
                .ok_or(TextureError::ResourceLimit)?;
            let block = source
                .get(offset..offset.saturating_add(bytes_per_block))
                .ok_or(TextureError::TruncatedPayload)?;
            let mut tile = [0_u8; 4 * 4 * 4];
            decoder(block, &mut tile, 4 * 4);
            copy_rgba_tile(&tile, width, height, block_x, block_y, pixels)?;
        }
    }
    Ok(())
}

fn decode_bc4_blocks(
    source: &[u8],
    width: u32,
    height: u32,
    signed: bool,
    pixels: &mut [u8],
) -> Result<(), TextureError> {
    decode_scalar_blocks(source, width, height, 8, pixels, |block, tile| {
        let mut values = [0.0_f32; 4 * 4];
        bcdec_rs::bc4_float(block, &mut values, 4, signed);
        for (destination, value) in tile.chunks_exact_mut(4).zip(values) {
            let value = if signed {
                value.mul_add(0.5, 0.5)
            } else {
                value
            };
            let byte = float_to_unorm8(value);
            destination.copy_from_slice(&[byte, byte, byte, 255]);
        }
    })
}

fn decode_bc5_blocks(
    source: &[u8],
    width: u32,
    height: u32,
    signed: bool,
    reconstruct_z: bool,
    pixels: &mut [u8],
) -> Result<(), TextureError> {
    decode_scalar_blocks(source, width, height, 16, pixels, |block, tile| {
        let mut values = [0.0_f32; 4 * 4 * 2];
        bcdec_rs::bc5_float(block, &mut values, 4 * 2, signed);
        for (destination, value) in tile.chunks_exact_mut(4).zip(values.chunks_exact(2)) {
            let red = if signed {
                value[0].mul_add(0.5, 0.5)
            } else {
                value[0]
            };
            let green = if signed {
                value[1].mul_add(0.5, 0.5)
            } else {
                value[1]
            };
            let r = float_to_unorm8(red);
            let g = float_to_unorm8(green);
            let b = if reconstruct_z {
                reconstruct_normal_z_u8(r, g)
            } else {
                0
            };
            destination.copy_from_slice(&[r, g, b, 255]);
        }
    })
}

fn decode_bc6_blocks(
    source: &[u8],
    width: u32,
    height: u32,
    signed: bool,
    hdr_display: bool,
    pixels: &mut [u8],
) -> Result<(), TextureError> {
    decode_scalar_blocks(source, width, height, 16, pixels, |block, tile| {
        let mut values = [0.0_f32; 4 * 4 * 3];
        bcdec_rs::bc6h_float(block, &mut values, 4 * 3, signed);
        for (destination, value) in tile.chunks_exact_mut(4).zip(values.chunks_exact(3)) {
            destination.copy_from_slice(&[
                float_component_to_u8(value[0], hdr_display),
                float_component_to_u8(value[1], hdr_display),
                float_component_to_u8(value[2], hdr_display),
                255,
            ]);
        }
    })
}

fn decode_scalar_blocks(
    source: &[u8],
    width: u32,
    height: u32,
    bytes_per_block: usize,
    pixels: &mut [u8],
    mut decoder: impl FnMut(&[u8], &mut [u8]),
) -> Result<(), TextureError> {
    let columns = width.div_ceil(4);
    let rows = height.div_ceil(4);
    for block_y in 0..rows {
        for block_x in 0..columns {
            let block_index = usize::try_from(block_y * columns + block_x)
                .map_err(|_| TextureError::ResourceLimit)?;
            let offset = block_index
                .checked_mul(bytes_per_block)
                .ok_or(TextureError::ResourceLimit)?;
            let block = source
                .get(offset..offset.saturating_add(bytes_per_block))
                .ok_or(TextureError::TruncatedPayload)?;
            let mut tile = [0_u8; 4 * 4 * 4];
            decoder(block, &mut tile);
            copy_rgba_tile(&tile, width, height, block_x, block_y, pixels)?;
        }
    }
    Ok(())
}

fn copy_rgba_tile(
    tile: &[u8; 4 * 4 * 4],
    width: u32,
    height: u32,
    block_x: u32,
    block_y: u32,
    pixels: &mut [u8],
) -> Result<(), TextureError> {
    let copy_width = width.saturating_sub(block_x * 4).min(4);
    let copy_height = height.saturating_sub(block_y * 4).min(4);
    let width_usize = usize::try_from(width).map_err(|_| TextureError::ResourceLimit)?;
    for local_y in 0..copy_height {
        let destination_y = block_y * 4 + local_y;
        for local_x in 0..copy_width {
            let destination_x = block_x * 4 + local_x;
            let destination = (usize::try_from(destination_y)
                .map_err(|_| TextureError::ResourceLimit)?
                * width_usize
                + usize::try_from(destination_x).map_err(|_| TextureError::ResourceLimit)?)
                * 4;
            let source = usize::try_from(local_y * 4 + local_x)
                .map_err(|_| TextureError::ResourceLimit)?
                * 4;
            pixels[destination..destination + 4].copy_from_slice(&tile[source..source + 4]);
        }
    }
    Ok(())
}

fn float_to_unorm8(value: f32) -> u8 {
    if value.is_nan() {
        return 0;
    }
    (value.clamp(0.0, 1.0) * 255.0).round() as u8
}

fn half_to_f32(bits: u16) -> f32 {
    let sign = u32::from(bits & 0x8000) << 16;
    let exponent = u32::from((bits >> 10) & 0x1f);
    let mantissa = u32::from(bits & 0x03ff);
    let value = match exponent {
        0 if mantissa == 0 => sign,
        0 => {
            let mut normalized = mantissa;
            let mut shift = 0_u32;
            while normalized & 0x0400 == 0 {
                normalized <<= 1;
                shift += 1;
            }
            sign | ((113_u32.saturating_sub(shift)) << 23) | ((normalized & 0x03ff) << 13)
        }
        31 => sign | 0x7f80_0000 | (mantissa << 13),
        _ => sign | ((exponent + 112) << 23) | (mantissa << 13),
    };
    f32::from_bits(value)
}

fn write_u32_at(bytes: &mut [u8], offset: usize, value: u32) {
    if let Some(destination) = bytes.get_mut(offset..offset.saturating_add(4)) {
        destination.copy_from_slice(&value.to_le_bytes());
    }
}

pub fn inspect_dds(bytes: &[u8], role: TextureRole) -> Result<DdsMetadata, TextureError> {
    inspect_dds_internal(bytes, role, None)
}

/// Inspect immutable DDS bytes using their already-verified SHA-256.
/// Callers must obtain the digest from the same bytes, not trust a manifest alone.
pub fn inspect_dds_with_verified_sha256(
    bytes: &[u8],
    role: TextureRole,
    sha256: &str,
) -> Result<DdsMetadata, TextureError> {
    if sha256.len() != 64 || !sha256.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(TextureError::InvalidHeader);
    }
    inspect_dds_internal(bytes, role, Some(sha256))
}

fn inspect_dds_internal(
    bytes: &[u8],
    role: TextureRole,
    verified_sha256: Option<&str>,
) -> Result<DdsMetadata, TextureError> {
    if bytes.len() > DDS_MAX_PAYLOAD_BYTES {
        return Err(TextureError::ResourceLimit);
    }
    if bytes.len() < 128 {
        return Err(TextureError::Truncated);
    }
    if bytes.get(..4) != Some(b"DDS ") || read_u32(bytes, 4)? != 124 || read_u32(bytes, 76)? != 32 {
        return Err(TextureError::InvalidHeader);
    }
    let height = read_u32(bytes, 12)?;
    let width = read_u32(bytes, 16)?;
    let depth = read_u32(bytes, 24)?.max(1);
    let mip_count = read_u32(bytes, 28)?.max(1);
    validate_dimensions(width, height, mip_count)?;
    let caps2 = read_u32(bytes, 112)?;
    let pixel_format_flags = read_u32(bytes, 80)?;
    let four_cc_bytes = bytes.get(84..88).ok_or(TextureError::Truncated)?;
    let four_cc_code = read_u32(bytes, 84)?;
    let four_cc = String::from_utf8_lossy(four_cc_bytes).into_owned();
    let is_dx10 = (pixel_format_flags & DDPF_FOURCC) != 0 && four_cc_bytes == b"DX10";
    let (dxgi, resource_dimension, misc_flag, array_size, alpha_mode, payload_offset) = if is_dx10 {
        if bytes.len() < 148 {
            return Err(TextureError::Truncated);
        }
        let raw_alpha_mode = read_u32(bytes, 144)? & 0x7;
        let alpha_mode = match raw_alpha_mode {
            1 => DdsAlphaMode::Straight,
            2 => DdsAlphaMode::Premultiplied,
            3 => DdsAlphaMode::Opaque,
            4 => DdsAlphaMode::Custom,
            _ => DdsAlphaMode::Unknown,
        };
        (
            Some(read_u32(bytes, 128)?),
            read_u32(bytes, 132)?,
            read_u32(bytes, 136)?,
            read_u32(bytes, 140)?.max(1),
            alpha_mode,
            148,
        )
    } else {
        (
            None,
            DDS_RESOURCE_DIMENSION_TEXTURE2D,
            0,
            1,
            DdsAlphaMode::Unknown,
            128,
        )
    };
    let rgb_bit_count = read_u32(bytes, 88)?;
    let red_mask = read_u32(bytes, 92)?;
    let green_mask = read_u32(bytes, 96)?;
    let blue_mask = read_u32(bytes, 100)?;
    let alpha_mask = read_u32(bytes, 104)?;
    let legacy_l8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & DDPF_LUMINANCE != 0
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 8
        && red_mask == 0x0000_00ff
        && green_mask == 0
        && blue_mask == 0
        && alpha_mask == 0;
    let legacy_a8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & DDPF_ALPHA != 0
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 8
        && alpha_mask == 0x0000_00ff;
    let legacy_rgba8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & (DDPF_RGB | DDPF_ALPHAPIXELS) == DDPF_RGB | DDPF_ALPHAPIXELS
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 32
        && red_mask == 0x0000_00ff
        && green_mask == 0x0000_ff00
        && blue_mask == 0x00ff_0000
        && alpha_mask == 0xff00_0000;
    let legacy_xbgr8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & (DDPF_RGB | DDPF_ALPHAPIXELS) == DDPF_RGB
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 32
        && red_mask == 0x0000_00ff
        && green_mask == 0x0000_ff00
        && blue_mask == 0x00ff_0000;
    let legacy_bgra8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & (DDPF_RGB | DDPF_ALPHAPIXELS) == DDPF_RGB | DDPF_ALPHAPIXELS
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 32
        && red_mask == 0x00ff_0000
        && green_mask == 0x0000_ff00
        && blue_mask == 0x0000_00ff
        && alpha_mask == 0xff00_0000;
    let legacy_xrgb8 = !is_dx10
        && pixel_format_flags & DDPF_FOURCC == 0
        && pixel_format_flags & (DDPF_RGB | DDPF_ALPHAPIXELS) == DDPF_RGB
        && four_cc_bytes == [0, 0, 0, 0]
        && rgb_bit_count == 32
        && red_mask == 0x00ff_0000
        && green_mask == 0x0000_ff00
        && blue_mask == 0x0000_00ff;
    let alpha_mode = if legacy_xbgr8 || legacy_xrgb8 {
        DdsAlphaMode::Opaque
    } else {
        alpha_mode
    };
    let format = if legacy_l8 {
        DdsFormat::R8Unorm
    } else if legacy_a8 {
        DdsFormat::A8Unorm
    } else if legacy_rgba8 || legacy_xbgr8 {
        DdsFormat::Rgba8Unorm
    } else if legacy_bgra8 {
        DdsFormat::Bgra8Unorm
    } else if legacy_xrgb8 {
        DdsFormat::Bgrx8Unorm
    } else {
        map_format(
            &four_cc,
            (pixel_format_flags & DDPF_FOURCC) != 0,
            four_cc_code,
            dxgi,
        )
    };
    let header_is_srgb = matches!(
        format,
        DdsFormat::Bc1Srgb
            | DdsFormat::Bc2Srgb
            | DdsFormat::Bc3Srgb
            | DdsFormat::Bc7Srgb
            | DdsFormat::Rgba8Srgb
            | DdsFormat::Bgra8Srgb
            | DdsFormat::Bgrx8Srgb
    );
    let color_space = match role {
        // Colour slots also carry scalar particle/emissive masks, and shipped
        // materials sometimes bind a two-channel normal map there. Formats with
        // no sRGB view are sampled as stored, as the game does, and the authored
        // material or particle colour stays responsible for the hue.
        TextureRole::BaseColor | TextureRole::Emissive
            if matches!(
                format,
                DdsFormat::Bc4Unorm
                    | DdsFormat::Bc4Snorm
                    | DdsFormat::Bc5Unorm
                    | DdsFormat::Bc5Snorm
                    | DdsFormat::Bc6hUnsignedFloat
                    | DdsFormat::Bc6hSignedFloat
                    | DdsFormat::R8Unorm
                    | DdsFormat::R8Snorm
                    | DdsFormat::A8Unorm
                    | DdsFormat::Rg8Unorm
                    | DdsFormat::Rg8Snorm
                    | DdsFormat::Rgba8Snorm
                    | DdsFormat::R16Float
                    | DdsFormat::Rg16Float
                    | DdsFormat::Rgba16Float
                    | DdsFormat::R32Float
                    | DdsFormat::Rg32Float
                    | DdsFormat::Rgba32Float
            ) =>
        {
            ColorSpace::Linear
        }
        TextureRole::BaseColor | TextureRole::Emissive => ColorSpace::Srgb,
        TextureRole::Normal
        | TextureRole::Material
        | TextureRole::Roughness
        | TextureRole::Metalness
        | TextureRole::Occlusion
        | TextureRole::Specular
        | TextureRole::Glossiness
        | TextureRole::Opacity
        | TextureRole::Height
        | TextureRole::Flow
        | TextureRole::LayerMask
        | TextureRole::ShaderMask
        | TextureRole::ShaderNormal
        | TextureRole::SkinDetailMask
        | TextureRole::SkinDetailNormal
        | TextureRole::SkinDetailMaterial => ColorSpace::Linear,
        TextureRole::Unknown if header_is_srgb => ColorSpace::Srgb,
        TextureRole::Unknown => ColorSpace::Linear,
    };
    let mut warnings = Vec::new();
    if header_is_srgb && color_space == ColorSpace::Linear {
        warnings.push(format!(
            "DDS sRGB header is overridden to linear sampling for the {role:?} texture role"
        ));
    }
    if matches!(format, DdsFormat::Unknown { .. }) {
        warnings.push("DDS metadata is readable, but native decode/upload support is not proven for this format".to_owned());
    }
    Ok(DdsMetadata {
        width,
        height,
        depth,
        mip_count,
        array_size,
        is_cube: (caps2 & 0x0000_fe00 != 0)
            || (is_dx10 && (misc_flag & DDS_RESOURCE_MISC_TEXTURECUBE) != 0),
        alpha_mode,
        resource_dimension,
        format,
        color_space,
        source_sha256: verified_sha256.map_or_else(|| sha256_bytes(bytes), str::to_ascii_lowercase),
        payload_offset,
        warnings,
    })
}

pub fn parse_material_sidecar(bytes: &[u8]) -> Result<MaterialSidecar, MaterialSidecarError> {
    if bytes.len() > MATERIAL_SIDECAR_MAX_BYTES {
        return Err(MaterialSidecarError::ResourceLimit);
    }
    let text = std::str::from_utf8(bytes).map_err(|_| MaterialSidecarError::InvalidEncoding)?;
    let mut textures = Vec::new();
    let mut material_parameters = Vec::new();
    let mut warnings = Vec::new();
    let mut wrappers = Vec::<WrapperContext>::new();
    let mut materials = Vec::<String>::new();
    let mut parameters = Vec::<ParameterContext>::new();
    let mut cursor = 0_usize;

    while let Some(start_offset) = text.get(cursor..).and_then(|rest| rest.find('<')) {
        let start = cursor.saturating_add(start_offset);
        if text
            .get(start..)
            .is_some_and(|remaining| remaining.starts_with("<!--"))
        {
            if let Some(end_offset) = text
                .get(start.saturating_add(4)..)
                .and_then(|remaining| remaining.find("-->"))
            {
                cursor = start
                    .saturating_add(4)
                    .saturating_add(end_offset)
                    .saturating_add(3);
                continue;
            }
            warnings.push("material sidecar ends inside an XML comment".to_owned());
            break;
        }
        let Some(end) = find_xml_tag_end(text, start.saturating_add(1)) else {
            warnings.push("material sidecar ends inside an XML tag".to_owned());
            break;
        };
        cursor = end.saturating_add(1);
        let Some(tag_text) = text.get(start.saturating_add(1)..end) else {
            continue;
        };
        let Some(tag) = parse_xml_tag(tag_text) else {
            continue;
        };
        let lowered = tag.name.to_ascii_lowercase();

        if tag.closing {
            if lowered == "materialparametertexture" {
                if let Some(parameter) = parameters.pop() {
                    finish_parameter(parameter, &mut textures, &mut warnings);
                }
            } else if lowered == "material" {
                let _ = materials.pop();
            } else if lowered.ends_with("materialwrapper") {
                let _ = wrappers.pop();
            }
            continue;
        }

        if lowered.ends_with("materialwrapper") {
            wrappers.push(WrapperContext {
                wrapper_type: tag.name.clone(),
                submesh_name: attribute(&tag.attributes, &["_subMeshName", "subMeshName"])
                    .unwrap_or_default(),
                material_name: attribute(
                    &tag.attributes,
                    &[
                        "_materialName",
                        "materialName",
                        "MaterialName",
                        "TechniqueName",
                    ],
                )
                .unwrap_or_default(),
            });
            if tag.self_closing {
                let _ = wrappers.pop();
            }
            continue;
        }
        if lowered == "material" {
            materials.push(
                attribute(
                    &tag.attributes,
                    &["_materialName", "materialName", "shader", "Shader"],
                )
                .or_else(|| wrappers.last().map(|wrapper| wrapper.material_name.clone()))
                .unwrap_or_default(),
            );
            if tag.self_closing {
                let _ = materials.pop();
            }
            continue;
        }
        if lowered == "materialparametertexture" {
            let wrapper = wrappers.last().cloned().unwrap_or_default();
            let parameter_name =
                attribute(&tag.attributes, &["StringItemID", "_name", "Name", "name"])
                    .unwrap_or_else(|| "(unnamed)".to_owned());
            let parameter = ParameterContext {
                wrapper,
                material_name: active_material_name(&wrappers, &materials),
                parameter_name,
                path: texture_path_attribute(&tag.attributes),
            };
            if tag.self_closing {
                finish_parameter(parameter, &mut textures, &mut warnings);
            } else {
                parameters.push(parameter);
            }
            continue;
        }
        if lowered == "resourcereferencepath_itexture" {
            let path = texture_path_attribute(&tag.attributes);
            if let Some(parameter) = parameters.last_mut() {
                if let Some(path) = path {
                    if parameter
                        .path
                        .as_ref()
                        .is_some_and(|existing| !existing.eq_ignore_ascii_case(&path))
                    {
                        warnings.push(format!(
                            "texture parameter {} contains more than one path; the first path is preserved",
                            parameter.parameter_name
                        ));
                    } else if parameter.path.is_none() {
                        parameter.path = Some(path);
                    }
                }
            } else if let Some(path) = path {
                let wrapper = wrappers.last().cloned().unwrap_or_default();
                textures.push(MaterialTextureReference {
                    wrapper_type: wrapper.wrapper_type,
                    submesh_name: wrapper.submesh_name,
                    material_name: active_material_name(&wrappers, &materials),
                    parameter_name: "(unknown)".to_owned(),
                    path,
                    role: TextureRole::Unknown,
                });
            }
            continue;
        }
        if let Some(kind) = material_parameter_kind(&lowered) {
            material_parameters.push(material_parameter_from_tag(
                &tag,
                kind,
                wrappers.last().cloned().unwrap_or_default(),
                active_material_name(&wrappers, &materials),
            ));
        }
    }

    if !parameters.is_empty() {
        warnings.push(format!(
            "recovered {} unterminated material texture parameter(s)",
            parameters.len()
        ));
    }
    while let Some(parameter) = parameters.pop() {
        finish_parameter(parameter, &mut textures, &mut warnings);
    }
    Ok(MaterialSidecar {
        textures,
        parameters: material_parameters,
        warnings,
    })
}

#[derive(Debug, Clone, Default)]
struct WrapperContext {
    wrapper_type: String,
    submesh_name: String,
    material_name: String,
}

fn active_material_name(wrappers: &[WrapperContext], materials: &[String]) -> String {
    materials
        .last()
        .filter(|value| !value.trim().is_empty())
        .cloned()
        .or_else(|| {
            wrappers
                .last()
                .map(|wrapper| wrapper.material_name.clone())
                .filter(|value| !value.trim().is_empty())
        })
        .unwrap_or_default()
}

#[derive(Debug)]
struct ParameterContext {
    wrapper: WrapperContext,
    material_name: String,
    parameter_name: String,
    path: Option<String>,
}

#[derive(Debug)]
struct XmlTag {
    name: String,
    attributes: Vec<(String, String)>,
    closing: bool,
    self_closing: bool,
}

fn finish_parameter(
    parameter: ParameterContext,
    textures: &mut Vec<MaterialTextureReference>,
    warnings: &mut Vec<String>,
) {
    let Some(path) = parameter.path.filter(|value| !value.trim().is_empty()) else {
        warnings.push(format!(
            "texture parameter {} has no resource path",
            parameter.parameter_name
        ));
        return;
    };
    textures.push(MaterialTextureReference {
        wrapper_type: parameter.wrapper.wrapper_type,
        submesh_name: parameter.wrapper.submesh_name,
        material_name: parameter.material_name,
        role: TextureRole::from_parameter_name(&parameter.parameter_name),
        parameter_name: parameter.parameter_name,
        path,
    });
}

fn material_parameter_kind(lowered_tag: &str) -> Option<MaterialParameterKind> {
    match lowered_tag {
        "materialparameterfloat" => Some(MaterialParameterKind::Float),
        "materialparameterfloat2" => Some(MaterialParameterKind::Float2),
        "materialparameterfloat3" => Some(MaterialParameterKind::Float3),
        "materialparameterhalf2" => Some(MaterialParameterKind::Half2),
        "materialparametercolor" | "representcolor" => Some(MaterialParameterKind::Color),
        "materialparameterbyte4" => Some(MaterialParameterKind::Byte4),
        "materialparameterbitflag32" => Some(MaterialParameterKind::BitFlag32),
        "materialparameteruint" | "materialparameteruint32" => {
            Some(MaterialParameterKind::UnsignedInteger)
        }
        "materialparameterint" | "materialparameterint32" => {
            Some(MaterialParameterKind::SignedInteger)
        }
        "materialparameterbool" => Some(MaterialParameterKind::Boolean),
        value if value.starts_with("materialparameter") => Some(MaterialParameterKind::Unknown),
        _ => None,
    }
}

fn material_parameter_from_tag(
    tag: &XmlTag,
    kind: MaterialParameterKind,
    wrapper: WrapperContext,
    material_name: String,
) -> MaterialParameter {
    let explicit_name = attribute(&tag.attributes, &["StringItemID", "_name", "Name", "name"]);
    let raw_value = material_parameter_value(&tag.attributes);
    let inherent_name = tag.name.eq_ignore_ascii_case("RepresentColor");
    let confidence = if (explicit_name.is_some() || inherent_name) && raw_value.is_some() {
        MaterialParameterConfidence::Explicit
    } else {
        MaterialParameterConfidence::Incomplete
    };
    MaterialParameter {
        wrapper_type: wrapper.wrapper_type,
        submesh_name: wrapper.submesh_name,
        material_name,
        parameter_type: tag.name.clone(),
        parameter_name: explicit_name.unwrap_or_else(|| tag.name.clone()),
        raw_value,
        attributes: tag.attributes.clone(),
        kind,
        confidence,
    }
}

fn material_parameter_value(attributes: &[(String, String)]) -> Option<String> {
    if let Some(value) = attribute(attributes, &["_value", "Value", "DefaultValue"]) {
        return Some(value);
    }
    let components = ["x", "y", "z", "w"]
        .into_iter()
        .filter_map(|name| attribute(attributes, &[name]))
        .collect::<Vec<_>>();
    (!components.is_empty()).then(|| components.join(" "))
}

fn find_xml_tag_end(text: &str, mut cursor: usize) -> Option<usize> {
    let bytes = text.as_bytes();
    let mut quote = None;
    while let Some(value) = bytes.get(cursor).copied() {
        match (quote, value) {
            (Some(active), current) if active == current => quote = None,
            (None, b'\'' | b'"') => quote = Some(value),
            (None, b'>') => return Some(cursor),
            _ => {}
        }
        cursor = cursor.saturating_add(1);
    }
    None
}

fn parse_xml_tag(value: &str) -> Option<XmlTag> {
    let mut trimmed = value.trim();
    if trimmed.is_empty() || trimmed.starts_with('!') || trimmed.starts_with('?') {
        return None;
    }
    let closing = trimmed.starts_with('/');
    if closing {
        trimmed = trimmed.get(1..)?.trim_start();
    }
    let self_closing = !closing && trimmed.ends_with('/');
    if self_closing {
        trimmed = trimmed.get(..trimmed.len().saturating_sub(1))?.trim_end();
    }
    let name_end = trimmed.find(char::is_whitespace).unwrap_or(trimmed.len());
    let name = trimmed.get(..name_end)?.trim();
    if name.is_empty() {
        return None;
    }
    let attributes = if closing {
        Vec::new()
    } else {
        parse_xml_attributes(trimmed.get(name_end..).unwrap_or_default())
    };
    Some(XmlTag {
        name: name.to_owned(),
        attributes,
        closing,
        self_closing,
    })
}

fn parse_xml_attributes(value: &str) -> Vec<(String, String)> {
    let bytes = value.as_bytes();
    let mut attributes = Vec::new();
    let mut cursor = 0_usize;
    while cursor < bytes.len() {
        while bytes.get(cursor).is_some_and(u8::is_ascii_whitespace) {
            cursor = cursor.saturating_add(1);
        }
        let key_start = cursor;
        while bytes
            .get(cursor)
            .is_some_and(|value| !value.is_ascii_whitespace() && *value != b'=')
        {
            cursor = cursor.saturating_add(1);
        }
        let key_end = cursor;
        while bytes.get(cursor).is_some_and(u8::is_ascii_whitespace) {
            cursor = cursor.saturating_add(1);
        }
        if bytes.get(cursor) != Some(&b'=') {
            cursor = cursor.saturating_add(1);
            continue;
        }
        cursor = cursor.saturating_add(1);
        while bytes.get(cursor).is_some_and(u8::is_ascii_whitespace) {
            cursor = cursor.saturating_add(1);
        }
        let quote = bytes.get(cursor).copied();
        let (value_start, value_end) = if matches!(quote, Some(b'\'' | b'"')) {
            cursor = cursor.saturating_add(1);
            let start = cursor;
            while bytes.get(cursor).is_some_and(|value| Some(*value) != quote) {
                cursor = cursor.saturating_add(1);
            }
            let end = cursor;
            cursor = cursor.saturating_add(1);
            (start, end)
        } else {
            let start = cursor;
            while bytes
                .get(cursor)
                .is_some_and(|value| !value.is_ascii_whitespace())
            {
                cursor = cursor.saturating_add(1);
            }
            (start, cursor)
        };
        if let (Some(key), Some(attribute_value)) = (
            value.get(key_start..key_end),
            value.get(value_start..value_end),
        ) && !key.is_empty()
        {
            attributes.push((key.to_owned(), decode_xml_entities(attribute_value)));
        }
    }
    attributes
}

fn decode_xml_entities(value: &str) -> String {
    let mut decoded = String::with_capacity(value.len());
    let mut cursor = 0_usize;
    while let Some(relative_start) = value.get(cursor..).and_then(|rest| rest.find('&')) {
        let start = cursor.saturating_add(relative_start);
        decoded.push_str(value.get(cursor..start).unwrap_or_default());
        let Some(relative_end) = value
            .get(start.saturating_add(1)..)
            .and_then(|rest| rest.find(';'))
            .filter(|offset| *offset <= 12)
        else {
            decoded.push('&');
            cursor = start.saturating_add(1);
            continue;
        };
        let end = start.saturating_add(1).saturating_add(relative_end);
        let entity = value.get(start.saturating_add(1)..end).unwrap_or_default();
        let replacement = match entity {
            "amp" => Some('&'),
            "quot" => Some('"'),
            "apos" => Some('\''),
            "lt" => Some('<'),
            "gt" => Some('>'),
            numeric if numeric.starts_with("#x") => u32::from_str_radix(&numeric[2..], 16)
                .ok()
                .and_then(char::from_u32),
            numeric if numeric.starts_with('#') => {
                numeric[1..].parse().ok().and_then(char::from_u32)
            }
            _ => None,
        };
        if let Some(replacement) = replacement {
            decoded.push(replacement);
        } else {
            decoded.push_str(value.get(start..=end).unwrap_or_default());
        }
        cursor = end.saturating_add(1);
    }
    decoded.push_str(value.get(cursor..).unwrap_or_default());
    decoded
}

fn attribute(attributes: &[(String, String)], names: &[&str]) -> Option<String> {
    names.iter().find_map(|name| {
        attributes
            .iter()
            .find(|(candidate, _)| candidate.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.clone())
    })
}

fn texture_path_attribute(attributes: &[(String, String)]) -> Option<String> {
    attribute(
        attributes,
        &["_path", "path", "Path", "_value", "value", "Value"],
    )
}

fn validate_dimensions(width: u32, height: u32, mip_count: u32) -> Result<(), TextureError> {
    if width == 0 || height == 0 || width > DDS_MAX_DIMENSION || height > DDS_MAX_DIMENSION {
        return Err(TextureError::InvalidDimensions);
    }
    let maximum_mips = 32_u32.saturating_sub(width.max(height).leading_zeros());
    if mip_count == 0 || mip_count > maximum_mips {
        return Err(TextureError::InvalidDimensions);
    }
    Ok(())
}

fn map_format(four_cc: &str, has_four_cc: bool, four_cc_code: u32, dxgi: Option<u32>) -> DdsFormat {
    if let Some(value) = dxgi {
        return match value {
            2 => DdsFormat::Rgba32Float,
            10 => DdsFormat::Rgba16Float,
            16 => DdsFormat::Rg32Float,
            28 => DdsFormat::Rgba8Unorm,
            29 => DdsFormat::Rgba8Srgb,
            31 => DdsFormat::Rgba8Snorm,
            34 => DdsFormat::Rg16Float,
            41 => DdsFormat::R32Float,
            49 => DdsFormat::Rg8Unorm,
            51 => DdsFormat::Rg8Snorm,
            54 => DdsFormat::R16Float,
            61 => DdsFormat::R8Unorm,
            63 => DdsFormat::R8Snorm,
            65 => DdsFormat::A8Unorm,
            71 => DdsFormat::Bc1Unorm,
            72 => DdsFormat::Bc1Srgb,
            74 => DdsFormat::Bc2Unorm,
            75 => DdsFormat::Bc2Srgb,
            77 => DdsFormat::Bc3Unorm,
            78 => DdsFormat::Bc3Srgb,
            80 => DdsFormat::Bc4Unorm,
            81 => DdsFormat::Bc4Snorm,
            83 => DdsFormat::Bc5Unorm,
            84 => DdsFormat::Bc5Snorm,
            87 => DdsFormat::Bgra8Unorm,
            88 => DdsFormat::Bgrx8Unorm,
            91 => DdsFormat::Bgra8Srgb,
            93 => DdsFormat::Bgrx8Srgb,
            95 => DdsFormat::Bc6hUnsignedFloat,
            96 => DdsFormat::Bc6hSignedFloat,
            98 => DdsFormat::Bc7Unorm,
            99 => DdsFormat::Bc7Srgb,
            _ => DdsFormat::Unknown {
                four_cc: four_cc.to_owned(),
                dxgi: Some(value),
            },
        };
    }
    if has_four_cc {
        match four_cc_code {
            111 => return DdsFormat::R16Float,
            112 => return DdsFormat::Rg16Float,
            113 => return DdsFormat::Rgba16Float,
            114 => return DdsFormat::R32Float,
            115 => return DdsFormat::Rg32Float,
            116 => return DdsFormat::Rgba32Float,
            _ => {}
        }
    }
    match four_cc.trim_end_matches('\0') {
        "DXT1" => DdsFormat::Bc1Unorm,
        "DXT2" | "DXT3" => DdsFormat::Bc2Unorm,
        "DXT4" | "DXT5" => DdsFormat::Bc3Unorm,
        "ATI1" | "BC4U" => DdsFormat::Bc4Unorm,
        "BC4S" => DdsFormat::Bc4Snorm,
        "ATI2" | "BC5U" => DdsFormat::Bc5Unorm,
        "BC5S" => DdsFormat::Bc5Snorm,
        _ => DdsFormat::Unknown {
            four_cc: four_cc.to_owned(),
            dxgi: None,
        },
    }
}

fn format_block(format: &DdsFormat) -> Result<(u32, u32, u32), TextureError> {
    match format {
        DdsFormat::Bc1Unorm | DdsFormat::Bc1Srgb | DdsFormat::Bc4Unorm | DdsFormat::Bc4Snorm => {
            Ok((4, 4, 8))
        }
        DdsFormat::Bc2Unorm
        | DdsFormat::Bc2Srgb
        | DdsFormat::Bc3Unorm
        | DdsFormat::Bc3Srgb
        | DdsFormat::Bc5Unorm
        | DdsFormat::Bc5Snorm
        | DdsFormat::Bc6hUnsignedFloat
        | DdsFormat::Bc6hSignedFloat
        | DdsFormat::Bc7Unorm
        | DdsFormat::Bc7Srgb => Ok((4, 4, 16)),
        DdsFormat::R8Unorm | DdsFormat::R8Snorm | DdsFormat::A8Unorm => Ok((1, 1, 1)),
        DdsFormat::Rg8Unorm | DdsFormat::Rg8Snorm | DdsFormat::R16Float => Ok((1, 1, 2)),
        DdsFormat::Rgba8Unorm
        | DdsFormat::Rgba8Snorm
        | DdsFormat::Rgba8Srgb
        | DdsFormat::Bgra8Unorm
        | DdsFormat::Bgra8Srgb
        | DdsFormat::Bgrx8Unorm
        | DdsFormat::Bgrx8Srgb
        | DdsFormat::Rg16Float
        | DdsFormat::R32Float => Ok((1, 1, 4)),
        DdsFormat::Rgba16Float | DdsFormat::Rg32Float => Ok((1, 1, 8)),
        DdsFormat::Rgba32Float => Ok((1, 1, 16)),
        DdsFormat::Unknown { .. } => Err(TextureError::UnsupportedUpload),
    }
}

fn read_u32(bytes: &[u8], offset: usize) -> Result<u32, TextureError> {
    let source = bytes
        .get(offset..offset.saturating_add(4))
        .ok_or(TextureError::Truncated)?;
    let array: [u8; 4] = source.try_into().map_err(|_| TextureError::Truncated)?;
    Ok(u32::from_le_bytes(array))
}

pub mod synthetic {
    #[must_use]
    pub fn rgba8_checker_dds() -> Vec<u8> {
        let mut bytes = vec![0_u8; 148 + 16];
        write_text(&mut bytes, 0, b"DDS ");
        write_u32(&mut bytes, 4, 124);
        write_u32(&mut bytes, 12, 2);
        write_u32(&mut bytes, 16, 2);
        write_u32(&mut bytes, 28, 1);
        write_u32(&mut bytes, 76, 32);
        write_u32(&mut bytes, 80, 4);
        write_text(&mut bytes, 84, b"DX10");
        write_u32(&mut bytes, 128, 28);
        write_u32(&mut bytes, 132, 3);
        write_u32(&mut bytes, 140, 1);
        let pixels: [u8; 16] = [
            230, 70, 70, 255, 60, 180, 230, 255, 60, 180, 230, 255, 230, 70, 70, 255,
        ];
        write_text(&mut bytes, 148, &pixels);
        bytes
    }

    fn write_u32(bytes: &mut [u8], offset: usize, value: u32) {
        if let Some(destination) = bytes.get_mut(offset..offset.saturating_add(4)) {
            destination.copy_from_slice(&value.to_le_bytes());
        }
    }

    fn write_text(bytes: &mut [u8], offset: usize, value: &[u8]) {
        if let Some(destination) = bytes.get_mut(offset..offset.saturating_add(value.len())) {
            destination.copy_from_slice(value);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verified_digest_keeps_header_and_mip_validation() -> Result<(), TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &[127, 80, 20, 255], TextureRole::BaseColor)?;
        let original = plan_2d_upload(&bytes, TextureRole::BaseColor)?;
        let digest = original.metadata.source_sha256.to_ascii_uppercase();
        assert_eq!(
            plan_2d_upload_with_verified_sha256(&bytes, TextureRole::BaseColor, &digest)?,
            original
        );
        assert_eq!(
            dds_mean_luminance_with_verified_sha256(&bytes, &digest)?,
            dds_mean_luminance(&bytes)?
        );
        assert!(
            plan_2d_upload_with_verified_sha256(
                &bytes[..bytes.len() - 1],
                TextureRole::BaseColor,
                &digest
            )
            .is_err()
        );
        assert!(
            inspect_dds_with_verified_sha256(&bytes, TextureRole::BaseColor, "not a digest")
                .is_err()
        );
        Ok(())
    }

    #[test]
    fn layer_mean_uses_small_mip_and_alpha_weighted_linear_colour() -> Result<(), TextureError> {
        let mut bytes =
            encode_rgba8_mipmapped_dds(128, 64, &vec![255; 128 * 64 * 4], TextureRole::BaseColor)?;
        let plan = plan_2d_upload(&bytes, TextureRole::BaseColor)?;
        let first = &plan.levels[0];
        bytes[first.byte_offset..first.byte_offset + first.byte_length].fill(0);
        assert!(
            (dds_mean_luminance(&bytes)? - 1.0).abs() < 1e-6,
            "must not decode level zero"
        );
        let bytes = encode_rgba8_dds(
            2,
            1,
            &[255, 0, 0, 255, 0, 0, 255, 0],
            TextureRole::BaseColor,
        )?;
        assert!((dds_mean_luminance(&bytes)? - 0.2126).abs() < 1e-6);
        let bytes = encode_rgba8_dds(1, 1, &[0, 0, 0, 0], TextureRole::BaseColor)?;
        assert_eq!(dds_mean_luminance(&bytes)?, 1.0);
        Ok(())
    }

    #[test]
    fn a_single_mip_edit_larger_than_64_pixels_still_has_a_mean() -> Result<(), TextureError> {
        // A live texture edit is one uncompressed mip (B item 6).
        let mut pixels = vec![0_u8; 128 * 128 * 4];
        for pixel in pixels.chunks_exact_mut(4).step_by(2) {
            pixel.copy_from_slice(&[255, 255, 255, 255]);
        }
        for pixel in pixels.chunks_exact_mut(4).skip(1).step_by(2) {
            pixel.copy_from_slice(&[0, 0, 0, 255]);
        }
        let bytes = encode_rgba8_dds(128, 128, &pixels, TextureRole::BaseColor)?;
        assert!(
            dds_mean_luminance(&bytes).is_err(),
            "no mip of 64px or less"
        );
        assert!((dds_mean_luminance_of_any_size(&bytes)? - 0.5).abs() < 1e-3);
        // A texture with a small mip keeps the existing mean.
        let bytes =
            encode_rgba8_mipmapped_dds(128, 64, &vec![255; 128 * 64 * 4], TextureRole::BaseColor)?;
        assert_eq!(
            dds_mean_luminance_of_any_size(&bytes)?,
            dds_mean_luminance(&bytes)?
        );
        Ok(())
    }

    fn dds_dx10(dxgi: u32) -> Vec<u8> {
        let mut bytes = vec![0_u8; 148];
        if let Some(slot) = bytes.get_mut(..4) {
            slot.copy_from_slice(b"DDS ");
        }
        write(&mut bytes, 4, 124);
        write(&mut bytes, 12, 4);
        write(&mut bytes, 16, 4);
        write(&mut bytes, 28, 1);
        write(&mut bytes, 76, 32);
        write(&mut bytes, 80, DDPF_FOURCC);
        if let Some(slot) = bytes.get_mut(84..88) {
            slot.copy_from_slice(b"DX10");
        }
        write(&mut bytes, 128, dxgi);
        write(&mut bytes, 132, 3);
        write(&mut bytes, 140, 1);
        bytes
    }

    fn dds_legacy_l8() -> Vec<u8> {
        let mut bytes = vec![0_u8; 128 + 16 + 4 + 1];
        if let Some(slot) = bytes.get_mut(..4) {
            slot.copy_from_slice(b"DDS ");
        }
        write(&mut bytes, 4, 124);
        write(&mut bytes, 12, 4);
        write(&mut bytes, 16, 4);
        write(&mut bytes, 28, 3);
        write(&mut bytes, 76, 32);
        write(&mut bytes, 80, DDPF_LUMINANCE);
        write(&mut bytes, 88, 8);
        write(&mut bytes, 92, 0x0000_00ff);
        bytes.get_mut(128..).expect("legacy L8 payload").fill(0x49);
        bytes
    }

    fn dds_legacy_rgba8() -> Vec<u8> {
        let mut bytes = vec![0_u8; 128 + (4 * 4 * 4) + (2 * 2 * 4) + 4];
        if let Some(slot) = bytes.get_mut(..4) {
            slot.copy_from_slice(b"DDS ");
        }
        write(&mut bytes, 4, 124);
        write(&mut bytes, 12, 4);
        write(&mut bytes, 16, 4);
        write(&mut bytes, 28, 3);
        write(&mut bytes, 76, 32);
        write(&mut bytes, 80, DDPF_RGB | DDPF_ALPHAPIXELS);
        write(&mut bytes, 88, 32);
        write(&mut bytes, 92, 0x0000_00ff);
        write(&mut bytes, 96, 0x0000_ff00);
        write(&mut bytes, 100, 0x00ff_0000);
        write(&mut bytes, 104, 0xff00_0000);
        bytes
            .get_mut(128..)
            .expect("legacy RGBA8 payload")
            .fill(0x7f);
        bytes
    }

    fn dds_legacy_bgra8() -> Vec<u8> {
        let mut bytes = dds_legacy_rgba8();
        write(&mut bytes, 92, 0x00ff_0000);
        write(&mut bytes, 96, 0x0000_ff00);
        write(&mut bytes, 100, 0x0000_00ff);
        let payload = bytes.get_mut(128..).expect("legacy BGRA8 payload");
        for pixel in payload.chunks_exact_mut(4) {
            pixel.copy_from_slice(&[0x12, 0x34, 0x56, 0x78]);
        }
        bytes
    }

    fn write(bytes: &mut [u8], offset: usize, value: u32) {
        if let Some(slot) = bytes.get_mut(offset..offset.saturating_add(4)) {
            slot.copy_from_slice(&value.to_le_bytes());
        }
    }

    #[test]
    fn dx10_bc7_srgb_is_color_data() -> Result<(), TextureError> {
        let metadata = inspect_dds(&dds_dx10(99), TextureRole::BaseColor)?;
        assert_eq!(metadata.format, DdsFormat::Bc7Srgb);
        assert_eq!(metadata.color_space, ColorSpace::Srgb);
        Ok(())
    }

    #[test]
    fn normal_role_is_linear_even_for_unknown_legacy_format() -> Result<(), TextureError> {
        let metadata = inspect_dds(&dds_dx10(83), TextureRole::Normal)?;
        assert_eq!(metadata.format, DdsFormat::Bc5Unorm);
        assert_eq!(metadata.color_space, ColorSpace::Linear);
        Ok(())
    }

    #[test]
    fn technical_role_overrides_an_srgb_dds_header() -> Result<(), TextureError> {
        let metadata = inspect_dds(&dds_dx10(99), TextureRole::Normal)?;
        assert_eq!(metadata.format, DdsFormat::Bc7Srgb);
        assert_eq!(metadata.color_space, ColorSpace::Linear);
        assert!(
            metadata
                .warnings
                .iter()
                .any(|warning| warning.contains("overridden to linear"))
        );
        Ok(())
    }

    #[test]
    fn single_channel_colour_slots_are_linear_intensity_data() -> Result<(), TextureError> {
        for role in [TextureRole::BaseColor, TextureRole::Emissive] {
            // BC4, R8, and the BC5 normal map a DLC jacket binds as base colour.
            for dxgi in [80, 81, 61, 83, 84, 95] {
                let metadata = inspect_dds(&dds_dx10(dxgi), role)?;
                assert_eq!(metadata.color_space, ColorSpace::Linear);
            }
            let metadata = inspect_dds(&dds_dx10(99), role)?;
            assert_eq!(metadata.color_space, ColorSpace::Srgb);
        }
        Ok(())
    }

    #[test]
    fn unknown_role_honors_an_srgb_dds_header() -> Result<(), TextureError> {
        let metadata = inspect_dds(&dds_dx10(99), TextureRole::Unknown)?;
        assert_eq!(metadata.color_space, ColorSpace::Srgb);
        assert!(metadata.warnings.is_empty());
        Ok(())
    }

    #[test]
    fn legacy_l8_scalar_uses_r8_with_complete_mip_layout() -> Result<(), TextureError> {
        let bytes = dds_legacy_l8();
        let plan = plan_2d_upload(&bytes, TextureRole::Roughness)?;
        assert_eq!(plan.metadata.format, DdsFormat::R8Unorm);
        assert_eq!(plan.metadata.color_space, ColorSpace::Linear);
        assert_eq!(plan.metadata.payload_offset, 128);
        assert_eq!(plan.levels.len(), 3);
        assert_eq!(plan.levels[0].byte_offset, 128);
        assert_eq!(plan.levels[0].byte_length, 16);
        assert_eq!(plan.levels[0].bytes_per_row, 4);
        assert_eq!(plan.levels[1].byte_offset, 144);
        assert_eq!(plan.levels[1].byte_length, 4);
        assert_eq!(plan.levels[2].byte_offset, 148);
        assert_eq!(plan.levels[2].byte_length, 1);
        Ok(())
    }

    #[test]
    fn legacy_luminance_requires_the_exact_l8_masks() -> Result<(), TextureError> {
        let mut bytes = dds_legacy_l8();
        write(&mut bytes, 92, 0x0000_000f);
        let metadata = inspect_dds(&bytes, TextureRole::Roughness)?;
        assert!(matches!(metadata.format, DdsFormat::Unknown { .. }));
        assert!(matches!(
            plan_2d_upload(&bytes, TextureRole::Roughness),
            Err(TextureError::UnsupportedUpload)
        ));
        Ok(())
    }

    #[test]
    fn legacy_rgba8_supports_direct_mip_upload() -> Result<(), TextureError> {
        let bytes = dds_legacy_rgba8();
        let plan = plan_2d_upload(&bytes, TextureRole::Specular)?;
        assert_eq!(plan.metadata.format, DdsFormat::Rgba8Unorm);
        assert_eq!(plan.metadata.color_space, ColorSpace::Linear);
        assert_eq!(plan.metadata.payload_offset, 128);
        assert_eq!(plan.levels.len(), 3);
        assert_eq!(plan.levels[0].byte_length, 4 * 4 * 4);
        assert_eq!(plan.levels[1].byte_length, 2 * 2 * 4);
        assert_eq!(plan.levels[2].byte_length, 4);
        Ok(())
    }

    #[test]
    fn legacy_bgra8_supports_direct_mip_upload_and_rgba_decode() -> Result<(), TextureError> {
        let bytes = dds_legacy_bgra8();
        let plan = plan_2d_upload(&bytes, TextureRole::Material)?;
        assert_eq!(plan.metadata.format, DdsFormat::Bgra8Unorm);
        assert_eq!(plan.metadata.color_space, ColorSpace::Linear);
        assert_eq!(plan.metadata.payload_offset, 128);
        assert_eq!(plan.levels.len(), 3);
        assert_eq!(plan.levels[0].byte_length, 4 * 4 * 4);
        assert_eq!(plan.levels[1].byte_length, 2 * 2 * 4);
        assert_eq!(plan.levels[2].byte_length, 4);
        let decoded = decode_dds_rgba8(&bytes, TextureRole::Material)?;
        assert_eq!(
            decoded.pixels.get(..4),
            Some([0x56, 0x34, 0x12, 0x78].as_slice())
        );
        Ok(())
    }

    #[test]
    fn rgba8_material_composition_roundtrips_losslessly() -> Result<(), TextureError> {
        let pixels = vec![0, 17, 255, 255, 64, 128, 192, 32, 255, 96, 4, 180];
        let bytes = encode_rgba8_dds(3, 1, &pixels, TextureRole::BaseColor)?;
        let decoded = decode_dds_rgba8(&bytes, TextureRole::BaseColor)?;
        assert_eq!(decoded.width, 3);
        assert_eq!(decoded.height, 1);
        assert_eq!(decoded.pixels, pixels);
        assert_eq!(
            inspect_dds(&bytes, TextureRole::BaseColor)?.format,
            DdsFormat::Rgba8Srgb
        );
        Ok(())
    }

    #[test]
    fn composed_mips_preserve_source_and_filter_color_in_linear_light() -> Result<(), TextureError>
    {
        let pixels = [0, 0, 0, 255, 255, 255, 255, 255];
        let bytes = encode_rgba8_mipmapped_dds(2, 1, &pixels, TextureRole::BaseColor)?;
        assert_eq!(
            decode_dds_rgba8(&bytes, TextureRole::BaseColor)?.pixels,
            pixels
        );
        assert_eq!(inspect_dds(&bytes, TextureRole::BaseColor)?.mip_count, 2);
        assert_eq!(&bytes[bytes.len() - 4..], &[188, 188, 188, 255]);
        let transparent = [255, 0, 0, 255, 0, 0, 255, 0];
        let bytes = encode_rgba8_mipmapped_dds(2, 1, &transparent, TextureRole::BaseColor)?;
        assert_eq!(&bytes[bytes.len() - 4..], &[255, 0, 0, 128]);
        Ok(())
    }

    #[test]
    fn composed_mips_include_odd_edges_and_keep_packed_maps_linear() -> Result<(), TextureError> {
        let pixels = [0, 30, 60, 255, 90, 120, 150, 255, 180, 210, 240, 255];
        let bytes = encode_rgba8_mipmapped_dds(3, 1, &pixels, TextureRole::Material)?;
        assert_eq!(&bytes[bytes.len() - 4..], &[90, 120, 150, 255]);
        let pixels = [32, 64, 128, 255].repeat(8 * 4);
        let bytes = encode_rgba8_mipmapped_dds(8, 4, &pixels, TextureRole::Material)?;
        assert_eq!(inspect_dds(&bytes, TextureRole::Material)?.mip_count, 4);
        assert_eq!(bytes.len(), 148 + (32 + 8 + 2 + 1) * 4);
        assert_eq!(&bytes[bytes.len() - 4..], &[32, 64, 128, 255]);
        Ok(())
    }

    #[test]
    fn composed_normal_mips_are_unit_vectors() -> Result<(), TextureError> {
        let pixels = [255, 128, 128, 255, 128, 255, 128, 255];
        let bytes = encode_rgba8_mipmapped_dds(2, 1, &pixels, TextureRole::Normal)?;
        let last = &bytes[bytes.len() - 4..];
        let length = last[..3]
            .iter()
            .map(|value| (f32::from(*value) / 255.0 * 2.0 - 1.0).powi(2))
            .sum::<f32>()
            .sqrt();
        assert!((length - 1.0).abs() < 0.01);
        assert_eq!(last[3], 255);
        Ok(())
    }

    #[test]
    fn odd_sized_bc1_decode_uses_a_bounded_block_scratch_tile() -> Result<(), TextureError> {
        let mut bytes = dds_dx10(71);
        write(&mut bytes, 12, 2);
        write(&mut bytes, 16, 3);
        bytes.resize(148 + 8, 0);
        bytes[148..150].copy_from_slice(&0xf800_u16.to_le_bytes());
        bytes[150..152].copy_from_slice(&0x07e0_u16.to_le_bytes());
        let decoded = decode_dds_rgba8(&bytes, TextureRole::BaseColor)?;
        assert_eq!((decoded.width, decoded.height), (3, 2));
        assert_eq!(decoded.pixels.len(), 3 * 2 * 4);
        for pixel in decoded.pixels.chunks_exact(4) {
            assert_eq!(pixel, [255, 0, 0, 255]);
        }
        Ok(())
    }

    #[test]
    fn bc7_upload_plan_bounds_each_mip() -> Result<(), TextureError> {
        let mut bytes = dds_dx10(98);
        bytes.resize(148 + 16, 0x5a);
        let plan = plan_2d_upload(&bytes, TextureRole::BaseColor)?;
        assert_eq!(plan.levels.len(), 1);
        assert_eq!(plan.levels[0].byte_offset, 148);
        assert_eq!(plan.levels[0].byte_length, 16);
        assert_eq!(plan.levels[0].bytes_per_row, 16);
        Ok(())
    }

    #[test]
    fn texture_parameter_roles_are_conservative() {
        assert_eq!(
            TextureRole::from_parameter_name("_baseColorTexture"),
            TextureRole::BaseColor
        );
        assert_eq!(
            TextureRole::from_parameter_name("_overlayColorTexture"),
            TextureRole::BaseColor
        );
        assert_eq!(
            TextureRole::from_parameter_name("_normalTexture"),
            TextureRole::Normal
        );
        assert_eq!(
            TextureRole::from_parameter_name("_materialTexture"),
            TextureRole::Material
        );
        assert_eq!(
            TextureRole::from_parameter_name("_roughnessTexture"),
            TextureRole::Roughness
        );
        assert_eq!(
            TextureRole::from_parameter_name("_metalnessTexture"),
            TextureRole::Metalness
        );
        assert_eq!(
            TextureRole::from_parameter_name("_ambientOcclusionTexture"),
            TextureRole::Occlusion
        );
        assert_eq!(
            TextureRole::from_parameter_name("_specularTexture"),
            TextureRole::Specular
        );
        assert_eq!(
            TextureRole::from_parameter_name("_glossinessTexture"),
            TextureRole::Glossiness
        );
        assert_eq!(
            TextureRole::from_parameter_name("_emissiveIntensityTexture"),
            TextureRole::Emissive
        );
        assert_eq!(
            TextureRole::from_parameter_name("_opacityTexture"),
            TextureRole::Opacity
        );
        assert_eq!(
            TextureRole::from_parameter_name("_flowTexture"),
            TextureRole::Flow
        );
        assert_eq!(
            TextureRole::from_parameter_name("_ssdmDirectionTexture"),
            TextureRole::Flow
        );
        assert_eq!(
            TextureRole::from_parameter_name("_displacementDirectionTexture"),
            TextureRole::Flow
        );
        assert_eq!(
            TextureRole::from_parameter_name("_colorBlendingMaskTexture"),
            TextureRole::LayerMask
        );
        assert_eq!(
            TextureRole::from_parameter_name("_detailMaskTexture"),
            TextureRole::LayerMask
        );
        assert_eq!(
            TextureRole::from_parameter_name("_skinDetailMaskTexture"),
            TextureRole::SkinDetailMask
        );
        assert_eq!(
            TextureRole::from_parameter_name("_skinDetailNormalTexture"),
            TextureRole::SkinDetailNormal
        );
        assert_eq!(
            TextureRole::from_parameter_name("_skinDetailMaterialTexture"),
            TextureRole::SkinDetailMaterial
        );
        assert_eq!(
            TextureRole::from_parameter_name("_detailMaterialMaskR"),
            TextureRole::Unknown
        );
        assert_eq!(
            TextureRole::from_parameter_name("_rgbTexture"),
            TextureRole::Unknown
        );
    }

    #[test]
    fn material_sidecar_preserves_wrapper_shader_parameter_and_path()
    -> Result<(), MaterialSidecarError> {
        let sidecar = parse_material_sidecar(
            br#"<Root>
                <SkinnedMeshMaterialWrapper _subMeshName="Body &amp; Cloth">
                  <Material _materialName="SkinnedMeshStandard_Ver2">
                    <MaterialParameterTexture StringItemID="_baseColorTexture" _name="ignored">
                      <ResourceReferencePath_ITexture _path="character/texture/body&amp;skin.dds"/>
                    </MaterialParameterTexture>
                    <MaterialParameterTexture Name="_normalTexture" Value="character/texture/body_n.dds"/>
                  </Material>
                </SkinnedMeshMaterialWrapper>
              </Root>"#,
        )?;
        assert!(sidecar.warnings.is_empty());
        assert_eq!(sidecar.textures.len(), 2);
        assert_eq!(
            sidecar.textures[0].wrapper_type,
            "SkinnedMeshMaterialWrapper"
        );
        assert_eq!(sidecar.textures[0].submesh_name, "Body & Cloth");
        assert_eq!(
            sidecar.textures[0].material_name,
            "SkinnedMeshStandard_Ver2"
        );
        assert_eq!(sidecar.textures[0].parameter_name, "_baseColorTexture");
        assert_eq!(sidecar.textures[0].path, "character/texture/body&skin.dds");
        assert_eq!(sidecar.textures[0].role, TextureRole::BaseColor);
        assert_eq!(sidecar.textures[1].role, TextureRole::Normal);
        Ok(())
    }

    #[test]
    fn material_sidecar_preserves_wrapper_level_shader_family() -> Result<(), MaterialSidecarError>
    {
        let sidecar = parse_material_sidecar(
            br#"<SkinnedMeshMaterialWrapper _subMeshName="Hair" _materialName="SkinnedMeshHair">
                  <MaterialParameterTexture _name="_flowTexture" Value="character/texture/hair_f.dds"/>
                </SkinnedMeshMaterialWrapper>"#,
        )?;
        assert!(sidecar.warnings.is_empty());
        assert_eq!(sidecar.textures.len(), 1);
        assert_eq!(sidecar.textures[0].material_name, "SkinnedMeshHair");
        assert_eq!(sidecar.textures[0].role, TextureRole::Flow);
        Ok(())
    }

    #[test]
    fn material_sidecar_recovers_an_unterminated_texture_parameter()
    -> Result<(), MaterialSidecarError> {
        let sidecar = parse_material_sidecar(
            br#"<CDMaterialWrapper _subMeshName="Body"><MaterialParameterTexture _name="_baseColorTexture"><ResourceReferencePath_ITexture value="body.dds"/>"#,
        )?;
        assert_eq!(sidecar.textures.len(), 1);
        assert_eq!(sidecar.textures[0].wrapper_type, "CDMaterialWrapper");
        assert_eq!(sidecar.textures[0].role, TextureRole::BaseColor);
        assert!(
            sidecar
                .warnings
                .iter()
                .any(|warning| warning.contains("unterminated"))
        );
        Ok(())
    }

    #[test]
    fn material_sidecar_preserves_typed_vector_and_unknown_parameters()
    -> Result<(), MaterialSidecarError> {
        let sidecar = parse_material_sidecar(
            br##"<SkinnedMeshMaterialWrapper _subMeshName="Body">
                <Material _materialName="SkinnedMeshEmissive">
                  <MaterialParameterColor StringItemID="_emissiveColor" _value="#05ff9fff" Index="3"/>
                  <MaterialParameterFloat _name="_emissiveIntensity" Value="1.25"/>
                  <MaterialParameterFloat3 Name="_windDirection" Value="1.0 0.0 0.5"/>
                  <MaterialParameterHalf2 Name="_layerOffset" x="0.25" y="0.75"/>
                  <MaterialParameterFuture _name="_future" _value="opaque" FutureFlag="yes"/>
                  <MaterialParameterFloat _name="_missing"/>
                </Material>
              </SkinnedMeshMaterialWrapper>"##,
        )?;
        assert_eq!(sidecar.parameters.len(), 6);
        let color = &sidecar.parameters[0];
        assert_eq!(color.wrapper_type, "SkinnedMeshMaterialWrapper");
        assert_eq!(color.submesh_name, "Body");
        assert_eq!(color.material_name, "SkinnedMeshEmissive");
        assert_eq!(color.parameter_type, "MaterialParameterColor");
        assert_eq!(color.parameter_name, "_emissiveColor");
        assert_eq!(color.raw_value.as_deref(), Some("#05ff9fff"));
        assert_eq!(color.kind, MaterialParameterKind::Color);
        assert_eq!(color.confidence, MaterialParameterConfidence::Explicit);
        assert!(
            color
                .attributes
                .iter()
                .any(|(name, value)| name == "Index" && value == "3")
        );
        assert_eq!(sidecar.parameters[1].kind, MaterialParameterKind::Float);
        assert_eq!(sidecar.parameters[2].kind, MaterialParameterKind::Float3);
        assert_eq!(
            sidecar.parameters[2].raw_value.as_deref(),
            Some("1.0 0.0 0.5")
        );
        assert_eq!(sidecar.parameters[3].kind, MaterialParameterKind::Half2);
        assert_eq!(
            sidecar.parameters[3].raw_value.as_deref(),
            Some("0.25 0.75")
        );
        assert_eq!(sidecar.parameters[4].kind, MaterialParameterKind::Unknown);
        assert_eq!(
            sidecar.parameters[4].parameter_type,
            "MaterialParameterFuture"
        );
        assert!(
            sidecar.parameters[4]
                .attributes
                .iter()
                .any(|(name, value)| name == "FutureFlag" && value == "yes")
        );
        assert_eq!(
            sidecar.parameters[5].confidence,
            MaterialParameterConfidence::Incomplete
        );
        assert_eq!(sidecar.parameters[5].raw_value, None);
        Ok(())
    }

    #[test]
    fn bc5_and_rg8_reconstruct_tangent_z_for_normal_roles_only() -> Result<(), TextureError> {
        let mut rg8 = dds_dx10(49); // R8G8_UNORM 4x4
        write(&mut rg8, 12, 2);
        write(&mut rg8, 16, 2);
        rg8.resize(148 + 8, 0);
        rg8[148..156].copy_from_slice(&[128, 128, 191, 128, 128, 128, 128, 128]);
        let decoded_norm = decode_dds_rgba8(&rg8, TextureRole::Normal)?;
        assert_eq!(&decoded_norm.pixels[..4], &[128, 128, 255, 255]);
        assert!(
            decoded_norm.pixels[6] > 220 && decoded_norm.pixels[6] < 250,
            "tilted RG8 normal must reconstruct unit Z, got {}",
            decoded_norm.pixels[6]
        );
        let decoded_unk = decode_dds_rgba8(&rg8, TextureRole::Unknown)?;
        assert_eq!(decoded_unk.pixels[2], 0);
        Ok(())
    }

    #[test]
    fn dx10_misc_flags_alpha_mode_and_extended_formats_are_parsed() -> Result<(), TextureError> {
        let mut cube = dds_dx10(71);
        write(&mut cube, 136, 0x4); // DDS_RESOURCE_MISC_TEXTURECUBE
        write(&mut cube, 144, 0x2); // Premultiplied
        let meta = inspect_dds(&cube, TextureRole::BaseColor)?;
        assert!(meta.is_cube);
        assert_eq!(meta.alpha_mode, DdsAlphaMode::Premultiplied);
        assert!(matches!(
            plan_2d_upload(&cube, TextureRole::BaseColor),
            Err(TextureError::UnsupportedUpload)
        ));

        let mut tex3d = dds_dx10(28);
        write(&mut tex3d, 132, 4); // TEXTURE3D
        assert!(matches!(
            plan_2d_upload(&tex3d, TextureRole::BaseColor),
            Err(TextureError::UnsupportedUpload)
        ));

        let mut bgrx = dds_dx10(88);
        write(&mut bgrx, 12, 1);
        write(&mut bgrx, 16, 1);
        bgrx.resize(148 + 4, 0);
        bgrx[148..152].copy_from_slice(&[10, 20, 30, 0]);
        let dec_bgrx = decode_dds_rgba8(&bgrx, TextureRole::Unknown)?;
        assert_eq!(dec_bgrx.pixels, vec![30, 20, 10, 255]);

        let mut hdr = dds_dx10(2); // R32G32B32A32_FLOAT
        write(&mut hdr, 12, 1);
        write(&mut hdr, 16, 1);
        hdr.resize(148 + 16, 0);
        for (i, val) in [2.0_f32, 2.0, 2.0, 1.0].into_iter().enumerate() {
            hdr[148 + i * 4..148 + (i + 1) * 4].copy_from_slice(&val.to_le_bytes());
        }
        let dec_hdr = decode_dds_rgba8(&hdr, TextureRole::BaseColor)?;
        // HDR 2.0 -> Reinhard 2/3 -> sRGB (~213)
        assert!(
            dec_hdr.pixels[0] > 200 && dec_hdr.pixels[0] < 225,
            "hdr={}",
            dec_hdr.pixels[0]
        );
        Ok(())
    }

    #[test]
    fn material_sidecar_rejects_oversized_and_non_utf8_inputs() {
        assert!(matches!(
            parse_material_sidecar(&vec![0_u8; MATERIAL_SIDECAR_MAX_BYTES + 1]),
            Err(MaterialSidecarError::ResourceLimit)
        ));
        assert!(matches!(
            parse_material_sidecar(&[0xff]),
            Err(MaterialSidecarError::InvalidEncoding)
        ));
    }
}
