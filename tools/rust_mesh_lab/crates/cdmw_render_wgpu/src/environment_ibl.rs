//! Physically prefiltered HDRI environment arrays, L2 SH irradiance, and sphere previews.
use crate::{RenderError, ViewMode, hdr_loader};
use bytemuck::{Pod, Zeroable};
use glam::{Vec2, Vec3};
use std::f32::consts::PI;
use std::sync::OnceLock;
use wgpu::util::DeviceExt;

pub(super) const ENV_WIDTH: u32 = 256;
pub(super) const ENV_HEIGHT: u32 = 128;
pub(super) const ENV_MIP_COUNT: u32 = 7;
pub(super) const BUILTIN_ENV_LAYERS: u32 = 6;
pub(super) const CUSTOM_ENV_LAYER: u32 = 6;
pub(super) const ENV_LAYERS: u32 = 7;
const PREFILTER_SAMPLES: u32 = 32;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum EnvironmentPreset {
    #[default]
    Studio,
    Daylight,
    Sunset,
    Overcast,
    Night,
    Torchlit,
    Custom,
}

impl EnvironmentPreset {
    pub const BUILTIN: [Self; 6] = [
        Self::Studio,
        Self::Daylight,
        Self::Sunset,
        Self::Overcast,
        Self::Night,
        Self::Torchlit,
    ];

    pub const ALL: [Self; 7] = [
        Self::Studio,
        Self::Daylight,
        Self::Sunset,
        Self::Overcast,
        Self::Night,
        Self::Torchlit,
        Self::Custom,
    ];

    #[must_use]
    pub const fn id(self) -> &'static str {
        match self {
            Self::Studio => "studio",
            Self::Daylight => "daylight",
            Self::Sunset => "sunset",
            Self::Overcast => "overcast",
            Self::Night => "night",
            Self::Torchlit => "torchlit",
            Self::Custom => "custom",
        }
    }

    #[must_use]
    pub fn from_id(id: &str) -> Option<Self> {
        match id.trim().to_ascii_lowercase().as_str() {
            "studio" => Some(Self::Studio),
            "daylight" | "outdoor" | "game_outdoor" => Some(Self::Daylight),
            "sunset" | "pywel_sunset" => Some(Self::Sunset),
            "overcast" | "forest" => Some(Self::Overcast),
            "night" | "moonlit" | "moonlit_night" => Some(Self::Night),
            "torchlit" | "torch" | "interior" => Some(Self::Torchlit),
            "custom" => Some(Self::Custom),
            _ => None,
        }
    }

    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::Studio => "Studio",
            Self::Daylight => "Pywel Daylight",
            Self::Sunset => "Pywel Sunset",
            Self::Overcast => "Overcast Forest",
            Self::Night => "Moonlit Night",
            Self::Torchlit => "Torchlit Interior",
            Self::Custom => "Custom HDRI",
        }
    }

    #[must_use]
    pub const fn layer_index(self) -> u32 {
        match self {
            Self::Studio => 0,
            Self::Daylight => 1,
            Self::Sunset => 2,
            Self::Overcast => 3,
            Self::Night => 4,
            Self::Torchlit => 5,
            Self::Custom => CUSTOM_ENV_LAYER,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StudioLookSettings {
    pub environment: EnvironmentPreset,
    pub wetness: f32,
    pub exposure: f32,
    pub env_rotation_degrees: f32,
    pub world_opacity: f32,
    pub world_blur: f32,
}

impl Default for StudioLookSettings {
    fn default() -> Self {
        Self {
            environment: EnvironmentPreset::Studio,
            wetness: 0.0,
            exposure: 1.0,
            env_rotation_degrees: 0.0,
            world_opacity: 0.0,
            world_blur: 0.5,
        }
    }
}

impl StudioLookSettings {
    #[must_use]
    pub fn sanitized_wetness(self) -> f32 {
        if self.wetness.is_finite() {
            self.wetness.clamp(0.0, 1.0)
        } else {
            0.0
        }
    }

    #[must_use]
    pub fn sanitized_exposure(self) -> f32 {
        if self.exposure.is_finite() {
            self.exposure.clamp(0.4, 2.5)
        } else {
            1.0
        }
    }

    #[must_use]
    pub fn sanitized_rotation_degrees(self) -> f32 {
        if self.env_rotation_degrees.is_finite() {
            self.env_rotation_degrees.clamp(-180.0, 180.0)
        } else {
            0.0
        }
    }

    #[must_use]
    pub fn sanitized_world_opacity(self) -> f32 {
        if self.world_opacity.is_finite() {
            self.world_opacity.clamp(0.0, 1.0)
        } else {
            0.0
        }
    }

    #[must_use]
    pub fn sanitized_world_blur(self) -> f32 {
        if self.world_blur.is_finite() {
            self.world_blur.clamp(0.0, 1.0)
        } else {
            0.5
        }
    }

    pub(super) fn look_uniform(self) -> [f32; 4] {
        let radians = self.sanitized_rotation_degrees().to_radians();
        [
            self.sanitized_wetness(),
            self.sanitized_exposure(),
            radians.sin(),
            radians.cos(),
        ]
    }

    pub(super) fn rotate_world_direction(self, direction: Vec3) -> Vec3 {
        let (s, c) = self.sanitized_rotation_degrees().to_radians().sin_cos();
        Vec3::new(
            direction.x * c + direction.z * s,
            direction.y,
            -direction.x * s + direction.z * c,
        )
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct CustomHdriPreview {
    pub width: u32,
    pub height: u32,
    pub sphere_size: u32,
    pub rgba8: Vec<u8>,
    pub revision: u64,
}

#[derive(Debug, Clone, Copy)]
pub(super) struct EnvironmentRig {
    pub key_dir: Vec3,
    pub key_color: Vec3,
    pub fill_dir: Vec3,
    pub fill_color: Vec3,
    pub rim_dir: Vec3,
    pub rim_color: Vec3,
    pub env_diff_gain: f32,
    pub env_spec_gain: f32,
}

impl EnvironmentRig {
    fn for_builtin(preset: EnvironmentPreset) -> Self {
        match preset {
            EnvironmentPreset::Studio | EnvironmentPreset::Custom => Self {
                key_dir: Vec3::new(-0.45, 0.8, -0.55).normalize(),
                key_color: Vec3::new(1.00, 0.95, 0.88) * 2.85,
                fill_dir: Vec3::new(0.70, 0.26, 0.44).normalize(),
                fill_color: Vec3::new(0.64, 0.76, 0.94) * 0.78,
                rim_dir: Vec3::new(0.22, 0.60, 0.76).normalize(),
                rim_color: Vec3::new(0.96, 0.85, 0.74) * 0.62,
                env_diff_gain: 0.84,
                env_spec_gain: 0.88,
            },
            EnvironmentPreset::Daylight => Self {
                key_dir: Vec3::new(-0.45, 0.8, -0.55).normalize(),
                key_color: Vec3::new(1.00, 0.94, 0.84) * 3.45,
                fill_dir: Vec3::new(0.70, 0.26, 0.44).normalize(),
                fill_color: Vec3::new(0.54, 0.70, 0.96) * 0.68,
                rim_dir: Vec3::new(0.22, 0.60, 0.76).normalize(),
                rim_color: Vec3::new(0.84, 0.88, 0.94) * 0.42,
                env_diff_gain: 0.92,
                env_spec_gain: 0.94,
            },
            EnvironmentPreset::Sunset => Self {
                key_dir: Vec3::new(-0.84, 0.24, -0.49).normalize(),
                key_color: Vec3::new(1.00, 0.56, 0.28) * 3.10,
                fill_dir: Vec3::new(0.72, 0.42, 0.55).normalize(),
                fill_color: Vec3::new(0.42, 0.48, 0.82) * 0.86,
                rim_dir: Vec3::new(0.32, 0.28, 0.90).normalize(),
                rim_color: Vec3::new(0.98, 0.68, 0.46) * 0.54,
                env_diff_gain: 0.88,
                env_spec_gain: 0.92,
            },
            EnvironmentPreset::Overcast => Self {
                key_dir: Vec3::new(-0.22, 0.92, -0.32).normalize(),
                key_color: Vec3::new(0.88, 0.92, 0.96) * 1.65,
                fill_dir: Vec3::new(0.68, 0.35, 0.56).normalize(),
                fill_color: Vec3::new(0.68, 0.76, 0.82) * 0.78,
                rim_dir: Vec3::new(0.18, 0.54, 0.82).normalize(),
                rim_color: Vec3::new(0.72, 0.80, 0.74) * 0.48,
                env_diff_gain: 1.05,
                env_spec_gain: 0.95,
            },
            EnvironmentPreset::Night => Self {
                key_dir: Vec3::new(0.42, 0.64, -0.64).normalize(),
                key_color: Vec3::new(0.58, 0.74, 1.00) * 1.45,
                fill_dir: Vec3::new(-0.66, 0.30, 0.52).normalize(),
                fill_color: Vec3::new(0.24, 0.34, 0.58) * 0.56,
                rim_dir: Vec3::new(-0.24, 0.50, -0.83).normalize(),
                rim_color: Vec3::new(0.44, 0.58, 0.88) * 0.44,
                env_diff_gain: 0.72,
                env_spec_gain: 0.82,
            },
            EnvironmentPreset::Torchlit => Self {
                key_dir: Vec3::new(-0.62, 0.34, -0.70).normalize(),
                key_color: Vec3::new(1.00, 0.54, 0.18) * 2.55,
                fill_dir: Vec3::new(0.74, 0.52, 0.42).normalize(),
                fill_color: Vec3::new(0.36, 0.48, 0.72) * 0.64,
                rim_dir: Vec3::new(0.46, 0.22, -0.86).normalize(),
                rim_color: Vec3::new(1.00, 0.62, 0.24) * 1.05,
                env_diff_gain: 0.78,
                env_spec_gain: 0.86,
            },
        }
    }
}

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable)]
pub(super) struct StudioEnvUniform {
    pub sh: [[f32; 4]; 9],
    pub key_dir_layer: [f32; 4],
    pub key_color_diff: [f32; 4],
    pub fill_dir_spec: [f32; 4],
    pub fill_color: [f32; 4],
    pub rim_dir: [f32; 4],
    pub rim_color: [f32; 4],
    pub look: [f32; 4],
}

impl StudioEnvUniform {
    pub(super) fn from_env(
        sh: [[f32; 4]; 9],
        rig: EnvironmentRig,
        layer: u32,
        look: StudioLookSettings,
    ) -> Self {
        Self {
            sh,
            key_dir_layer: [rig.key_dir.x, rig.key_dir.y, rig.key_dir.z, layer as f32],
            key_color_diff: [
                rig.key_color.x,
                rig.key_color.y,
                rig.key_color.z,
                rig.env_diff_gain,
            ],
            fill_dir_spec: [
                rig.fill_dir.x,
                rig.fill_dir.y,
                rig.fill_dir.z,
                rig.env_spec_gain,
            ],
            fill_color: [rig.fill_color.x, rig.fill_color.y, rig.fill_color.z, 0.0],
            rim_dir: [rig.rim_dir.x, rig.rim_dir.y, rig.rim_dir.z, 0.0],
            rim_color: [rig.rim_color.x, rig.rim_color.y, rig.rim_color.z, 0.0],
            look: look.look_uniform(),
        }
    }
}

pub(super) struct BuiltinEnvLayer {
    pub base: Vec<Vec3>,
    pub mips_f16: [Vec<u16>; ENV_MIP_COUNT as usize],
    pub sh: [[f32; 4]; 9],
    pub rig: EnvironmentRig,
}

pub(super) struct PrefilteredEnvData {
    pub builtins: [BuiltinEnvLayer; BUILTIN_ENV_LAYERS as usize],
}

static ENV_DATA: OnceLock<PrefilteredEnvData> = OnceLock::new();
static BUILTIN_SPHERES_64: OnceLock<[Vec<u8>; BUILTIN_ENV_LAYERS as usize]> = OnceLock::new();

pub(super) fn cached_env_data() -> &'static PrefilteredEnvData {
    ENV_DATA.get_or_init(build_prefiltered_env_data)
}

#[must_use]
pub(super) fn effective_environment(mode: ViewMode, look: StudioLookSettings) -> EnvironmentPreset {
    if mode == ViewMode::GameOutdoor && look.environment == EnvironmentPreset::Studio {
        EnvironmentPreset::Daylight
    } else {
        look.environment
    }
}

pub(super) struct CustomEnvState {
    pub sh: [[f32; 4]; 9],
    pub rig: EnvironmentRig,
    pub revision: u64,
}

pub(super) struct GpuEnvironmentIbl {
    texture: wgpu::Texture,
    pub view: wgpu::TextureView,
    pub sampler: wgpu::Sampler,
    custom: Option<CustomEnvState>,
    custom_revision_counter: u64,
}

impl GpuEnvironmentIbl {
    pub(super) fn new(device: &wgpu::Device, queue: &wgpu::Queue) -> Self {
        let data = cached_env_data();
        let texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("CDMW prefiltered HDRI environment array"),
            size: wgpu::Extent3d {
                width: ENV_WIDTH,
                height: ENV_HEIGHT,
                depth_or_array_layers: ENV_LAYERS,
            },
            mip_level_count: ENV_MIP_COUNT,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba16Float,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        for (layer_idx, builtin) in data.builtins.iter().enumerate() {
            write_layer_mips(queue, &texture, layer_idx as u32, &builtin.mips_f16);
        }
        // Seed custom layer 6 with Studio so sampling Custom before loading an .hdr is always valid.
        write_layer_mips(
            queue,
            &texture,
            CUSTOM_ENV_LAYER,
            &data.builtins[0].mips_f16,
        );
        let view = texture.create_view(&wgpu::TextureViewDescriptor {
            dimension: Some(wgpu::TextureViewDimension::D2Array),
            ..Default::default()
        });
        let sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("CDMW prefiltered HDRI sampler"),
            address_mode_u: wgpu::AddressMode::Repeat,
            address_mode_v: wgpu::AddressMode::ClampToEdge,
            address_mode_w: wgpu::AddressMode::ClampToEdge,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            mipmap_filter: wgpu::MipmapFilterMode::Linear,
            ..Default::default()
        });
        Self {
            texture,
            view,
            sampler,
            custom: None,
            custom_revision_counter: 0,
        }
    }

    pub(super) fn create_uniform_buffer(
        device: &wgpu::Device,
        look: StudioLookSettings,
    ) -> wgpu::Buffer {
        let data = cached_env_data();
        let studio = &data.builtins[0];
        let uniform = StudioEnvUniform::from_env(studio.sh, studio.rig, 0, look);
        device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("CDMW studio environment SH & look uniform"),
            contents: bytemuck::bytes_of(&uniform),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        })
    }

    pub(super) fn custom_revision(&self) -> u64 {
        self.custom.as_ref().map_or(0, |c| c.revision)
    }

    pub(super) fn active_env_state(
        &self,
        preset: EnvironmentPreset,
    ) -> (&[[f32; 4]; 9], EnvironmentRig, u32) {
        if preset == EnvironmentPreset::Custom
            && let Some(custom) = &self.custom
        {
            return (&custom.sh, custom.rig, CUSTOM_ENV_LAYER);
        }
        let fallback = if preset == EnvironmentPreset::Custom {
            EnvironmentPreset::Studio
        } else {
            preset
        };
        let layer = fallback.layer_index();
        let entry = &cached_env_data().builtins[layer as usize];
        (&entry.sh, entry.rig, layer)
    }

    pub(super) fn upload_custom_hdri(
        &mut self,
        queue: &wgpu::Queue,
        bytes: &[u8],
    ) -> Result<CustomHdriPreview, RenderError> {
        let decoded = hdr_loader::decode_hdr_bytes(bytes).map_err(RenderError::InvalidSnapshot)?;
        let (mips_f16, sh) = build_mips_and_sh_from_base(&decoded.texels);
        let rig = extract_custom_rig(&decoded.texels);
        write_layer_mips(queue, &self.texture, CUSTOM_ENV_LAYER, &mips_f16);
        self.custom_revision_counter = self.custom_revision_counter.saturating_add(1);
        let revision = self.custom_revision_counter;
        self.custom = Some(CustomEnvState { sh, rig, revision });
        let sphere_size = 64_u32;
        let rgba8 = render_environment_sphere_rgba8(&decoded.texels, sphere_size);
        Ok(CustomHdriPreview {
            width: decoded.source_width,
            height: decoded.source_height,
            sphere_size,
            rgba8,
            revision,
        })
    }

    pub(super) fn clear_custom_hdri(&mut self, queue: &wgpu::Queue) {
        if self.custom.take().is_some() {
            let studio = &cached_env_data().builtins[0];
            write_layer_mips(queue, &self.texture, CUSTOM_ENV_LAYER, &studio.mips_f16);
        }
    }
}

fn write_layer_mips(
    queue: &wgpu::Queue,
    texture: &wgpu::Texture,
    layer: u32,
    mips_f16: &[Vec<u16>; ENV_MIP_COUNT as usize],
) {
    for mip in 0..ENV_MIP_COUNT {
        let mip_w = (ENV_WIDTH >> mip).max(1);
        let mip_h = (ENV_HEIGHT >> mip).max(1);
        let bytes: &[u8] = bytemuck::cast_slice(&mips_f16[mip as usize]);
        queue.write_texture(
            wgpu::TexelCopyTextureInfo {
                texture,
                mip_level: mip,
                origin: wgpu::Origin3d {
                    x: 0,
                    y: 0,
                    z: layer,
                },
                aspect: wgpu::TextureAspect::All,
            },
            bytes,
            wgpu::TexelCopyBufferLayout {
                offset: 0,
                bytes_per_row: Some(mip_w * 8),
                rows_per_image: Some(mip_h),
            },
            wgpu::Extent3d {
                width: mip_w,
                height: mip_h,
                depth_or_array_layers: 1,
            },
        );
    }
}

pub(super) fn active_rig_for_preset(
    ibl: Option<&GpuEnvironmentIbl>,
    preset: EnvironmentPreset,
) -> EnvironmentRig {
    if let Some(ibl) = ibl {
        return ibl.active_env_state(preset).1;
    }
    EnvironmentRig::for_builtin(preset)
}

#[inline]
fn f32_to_f16(value: f32) -> u16 {
    if !value.is_finite() || value <= 0.0 {
        return 0;
    }
    let clamped = value.min(65504.0);
    let bits = clamped.to_bits();
    let exp = ((bits >> 23) & 0xff) as i32 - 127 + 15;
    let frac = bits & 0x007f_ffff;
    if exp <= 0 {
        if exp < -10 {
            return 0;
        }
        let mant = (frac | 0x0080_0000) >> (1 - exp + 13);
        return mant as u16;
    }
    if exp >= 31 {
        return 0x7bff;
    }
    ((exp as u16) << 10) | ((frac >> 13) as u16)
}

#[cfg(test)]
#[inline]
fn f16_to_f32(bits: u16) -> f32 {
    let sign = u32::from(bits & 0x8000) << 16;
    let exp = u32::from((bits >> 10) & 0x1f);
    let frac = u32::from(bits & 0x03ff);
    let fbits = match exp {
        0 if frac == 0 => sign,
        0 => {
            let mut m = frac;
            let mut shift = 0_u32;
            while (m & 0x0400) == 0 {
                m <<= 1;
                shift += 1;
            }
            m &= 0x03ff;
            let new_exp = 127 - 15 - shift;
            sign | ((new_exp + 1) << 23) | (m << 13)
        }
        31 => sign | 0x7f80_0000 | (frac << 13),
        _ => sign | ((exp + 127 - 15) << 23) | (frac << 13),
    };
    f32::from_bits(fbits)
}

#[inline]
fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t = ((x - edge0) / (edge1 - edge0)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

#[inline]
fn hash21(ix: i32, iy: i32) -> f32 {
    let mut n = (ix as u32)
        .wrapping_mul(374_761_393)
        .wrapping_add((iy as u32).wrapping_mul(668_265_263));
    n = (n ^ (n >> 13)).wrapping_mul(1_274_126_177);
    ((n ^ (n >> 16)) & 0x00ff_ffff) as f32 / 16_777_216.0
}

fn value_noise_2d(p: Vec2) -> f32 {
    let ix = p.x.floor() as i32;
    let iy = p.y.floor() as i32;
    let fx = p.x - ix as f32;
    let fy = p.y - iy as f32;
    let ux = fx * fx * (3.0 - 2.0 * fx);
    let uy = fy * fy * (3.0 - 2.0 * fy);
    let a = hash21(ix, iy);
    let b = hash21(ix + 1, iy);
    let c = hash21(ix, iy + 1);
    let d = hash21(ix + 1, iy + 1);
    let x0 = a + (b - a) * ux;
    let x1 = c + (d - c) * ux;
    x0 + (x1 - x0) * uy
}

fn fbm_clouds(p: Vec2) -> f32 {
    let mut sum = 0.0;
    let mut amp = 0.52;
    let mut freq = 1.0;
    for _ in 0..4 {
        sum += value_noise_2d(p * freq) * amp;
        freq *= 2.07;
        amp *= 0.48;
    }
    sum
}

/// Rectangular studio softbox emission with physically diffused edge falloff and subtle internal gradient.
fn softbox_panel(dir: Vec3, axis: Vec3, half_tan: Vec2, radiance: Vec3) -> Vec3 {
    let axis = axis.normalize();
    let d = dir.dot(axis);
    if d <= 0.05 {
        return Vec3::ZERO;
    }
    let ref_up = if axis.y.abs() < 0.94 {
        Vec3::Y
    } else {
        Vec3::Z
    };
    let right = ref_up.cross(axis).normalize();
    let up = axis.cross(right).normalize();
    let plane = dir / d;
    let px = plane.dot(right);
    let py = plane.dot(up);
    let edge_x = 1.0 - smoothstep(half_tan.x * 0.62, half_tan.x * 1.18, px.abs());
    let edge_y = 1.0 - smoothstep(half_tan.y * 0.62, half_tan.y * 1.18, py.abs());
    let falloff = (edge_x * edge_y) * smoothstep(0.05, 0.35, d);
    let rx = (px / half_tan.x).clamp(-1.0, 1.0);
    let ry = (py / half_tan.y).clamp(-1.0, 1.0);
    let diffuser = 1.0 - 0.24 * (rx * rx + ry * ry).min(1.0);
    radiance * falloff * diffuser
}

fn studio_panorama(dir: Vec3) -> Vec3 {
    let up = (dir.y * 0.5 + 0.5).clamp(0.0, 1.0);
    let floor_col = Vec3::new(0.115, 0.110, 0.106);
    let wall_col = Vec3::new(0.245, 0.252, 0.275);
    let ceiling_col = Vec3::new(0.39, 0.43, 0.50);
    let mut env = floor_col.lerp(ceiling_col, smoothstep(0.16, 0.86, up));
    let horizon_band = (-dir.y.abs() * 6.5).exp();
    env = env.lerp(wall_col * 1.25, horizon_band * 0.48);

    let flag_a = (1.0 - (dir.x * 1.5 - dir.z * 0.65).abs())
        .clamp(0.0, 1.0)
        .powf(2.6)
        * (1.0 - dir.y.abs() * 1.05).clamp(0.0, 1.0);
    let flag_b = (1.0 - (dir.x * 0.65 + dir.z * 1.45).abs())
        .clamp(0.0, 1.0)
        .powf(2.6)
        * (0.65 - dir.y).clamp(0.0, 1.0);
    let flag_mask = (flag_a + flag_b * 0.72).clamp(0.0, 1.0);
    env *= 1.0 - flag_mask * 0.76;

    env += softbox_panel(
        dir,
        Vec3::new(-0.45, 0.80, -0.55),
        Vec2::new(0.36, 0.26),
        Vec3::new(4.65, 4.42, 4.02),
    );
    env += softbox_panel(
        dir,
        Vec3::new(-0.06, 0.98, -0.18),
        Vec2::new(0.62, 0.16),
        Vec3::new(2.10, 2.15, 2.26),
    );
    env += softbox_panel(
        dir,
        Vec3::new(0.70, 0.26, 0.44),
        Vec2::new(0.45, 0.34),
        Vec3::new(1.12, 1.28, 1.58),
    );
    env += softbox_panel(
        dir,
        Vec3::new(0.22, 0.60, 0.76),
        Vec2::new(0.32, 0.20),
        Vec3::new(1.42, 1.26, 1.06),
    );
    env += softbox_panel(
        dir,
        Vec3::new(-0.35, -0.70, -0.52),
        Vec2::new(0.85, 0.55),
        Vec3::new(0.26, 0.23, 0.20),
    );
    env.max(Vec3::splat(0.02))
}

fn outdoor_panorama(dir: Vec3) -> Vec3 {
    let sun_dir = Vec3::new(-0.45, 0.80, -0.55).normalize();
    let azimuth = dir.z.atan2(dir.x);
    let ridge = 0.015
        + 0.032 * (azimuth * 3.0 + 0.6).sin().abs()
        + 0.016 * (azimuth * 7.0 - 1.1).cos()
        + 0.008 * (azimuth * 13.0 + 2.3).sin();

    let soil_var = fbm_clouds(Vec2::new(azimuth * 2.5, dir.y * 6.0));
    let ground_base =
        Vec3::new(0.18, 0.145, 0.11).lerp(Vec3::new(0.26, 0.21, 0.155), soil_var * 0.65);
    let mountain_haze = Vec3::new(0.42, 0.45, 0.50);
    let ridge_blend = smoothstep(ridge - 0.015, ridge + 0.015, dir.y);

    let sky_t = smoothstep(0.0, 0.78, dir.y.max(0.0));
    let zenith = Vec3::new(0.16, 0.36, 0.76);
    let horizon = Vec3::new(0.86, 0.80, 0.72);
    let mut sky = horizon.lerp(zenith, sky_t.powf(0.68));
    let sun_cos = dir.dot(sun_dir).clamp(-1.0, 1.0);
    let mie_glow = ((sun_cos * 0.5 + 0.5).powf(4.0)) * 0.42 + (sun_cos.max(0.0)).powf(24.0) * 1.15;
    sky += Vec3::new(1.0, 0.88, 0.70) * mie_glow;

    if dir.y > 0.04 {
        let proj = Vec2::new(dir.x, dir.z) / (dir.y + 0.18);
        let density = smoothstep(0.46, 0.82, fbm_clouds(proj * 1.35 + Vec2::new(1.7, -0.9)));
        let horizon_fade = smoothstep(0.04, 0.24, dir.y);
        let sun_lit = (sun_cos * 0.5 + 0.5).clamp(0.2, 1.0);
        let cloud_col = Vec3::new(0.58, 0.64, 0.74).lerp(Vec3::new(1.42, 1.34, 1.22), sun_lit);
        sky = sky.lerp(cloud_col, density * horizon_fade * 0.72);
    }

    let mountain_band = smoothstep(-0.08, ridge - 0.01, dir.y) * (1.0 - ridge_blend);
    let terrain = ground_base.lerp(mountain_haze, mountain_band * 0.75);
    let mut env = terrain.lerp(sky, ridge_blend);

    let sun_angle = (1.0 - sun_cos.max(0.0)).max(0.0);
    let sun_disk = (-sun_angle * 1600.0).exp();
    let sun_aureole = (-sun_angle * 45.0).exp();
    env += Vec3::new(15.0, 13.4, 10.8) * sun_disk + Vec3::new(1.85, 1.55, 1.18) * sun_aureole;
    env.max(Vec3::splat(0.02))
}

fn sunset_panorama(dir: Vec3) -> Vec3 {
    let sun_dir = Vec3::new(-0.84, 0.24, -0.49).normalize();
    let azimuth = dir.z.atan2(dir.x);
    let ridge =
        0.012 + 0.036 * (azimuth * 2.5 - 0.4).sin().abs() + 0.014 * (azimuth * 8.0 + 0.9).cos();
    let ridge_blend = smoothstep(ridge - 0.015, ridge + 0.015, dir.y);

    let ground = Vec3::new(0.11, 0.08, 0.07).lerp(
        Vec3::new(0.22, 0.13, 0.09),
        (dir.dot(sun_dir) * 0.5 + 0.5).clamp(0.0, 1.0),
    );
    let haze = Vec3::new(0.45, 0.25, 0.24);
    let mountain_band = smoothstep(-0.08, ridge - 0.01, dir.y) * (1.0 - ridge_blend);
    let terrain = ground.lerp(haze, mountain_band * 0.72);

    let sky_t = smoothstep(0.0, 0.75, dir.y.max(0.0));
    let horizon = Vec3::new(1.15, 0.46, 0.22);
    let mid_sky = Vec3::new(0.46, 0.24, 0.44);
    let zenith = Vec3::new(0.09, 0.13, 0.34);
    let mut sky = if sky_t < 0.35 {
        horizon.lerp(mid_sky, sky_t / 0.35)
    } else {
        mid_sky.lerp(zenith, (sky_t - 0.35) / 0.65)
    };

    let sun_cos = dir.dot(sun_dir).clamp(-1.0, 1.0);
    let forward = (sun_cos.max(0.0)).powf(3.0);
    sky += Vec3::new(1.35, 0.58, 0.18) * forward * 0.85;

    if dir.y > 0.03 {
        let proj = Vec2::new(dir.x, dir.z) / (dir.y + 0.16);
        let density = smoothstep(0.44, 0.82, fbm_clouds(proj * 1.45 + Vec2::new(-1.1, 2.3)));
        let fade = smoothstep(0.03, 0.22, dir.y);
        let cloud_col = Vec3::new(0.32, 0.20, 0.32)
            .lerp(Vec3::new(1.75, 0.78, 0.34), (sun_cos * 0.5 + 0.5).powf(2.0));
        sky = sky.lerp(cloud_col, density * fade * 0.75);
    }

    let mut env = terrain.lerp(sky, ridge_blend);
    let sun_angle = (1.0 - sun_cos.max(0.0)).max(0.0);
    let sun_disk = (-sun_angle * 1400.0).exp();
    let sun_aureole = (-sun_angle * 35.0).exp();
    env += Vec3::new(16.0, 7.6, 2.8) * sun_disk + Vec3::new(2.2, 0.95, 0.36) * sun_aureole;
    env.max(Vec3::splat(0.02))
}

fn overcast_panorama(dir: Vec3) -> Vec3 {
    let azimuth = dir.z.atan2(dir.x);
    let canopy = 0.04
        + 0.05 * (azimuth * 5.0 + 1.2).sin().abs()
        + 0.025 * fbm_clouds(Vec2::new(azimuth * 4.0, 1.5));
    let canopy_blend = smoothstep(canopy - 0.03, canopy + 0.03, dir.y);

    let moss = Vec3::new(0.11, 0.13, 0.09);
    let soil = Vec3::new(0.15, 0.14, 0.11);
    let forest_mist = Vec3::new(0.24, 0.28, 0.25);
    let ground_n = fbm_clouds(Vec2::new(azimuth * 2.0, dir.y * 5.0));
    let ground = moss.lerp(soil, ground_n);
    let terrain = ground.lerp(forest_mist, smoothstep(-0.10, canopy, dir.y) * 0.85);

    let sky_t = smoothstep(0.0, 0.85, dir.y.max(0.0));
    let horizon = Vec3::new(0.56, 0.62, 0.65);
    let zenith = Vec3::new(0.42, 0.49, 0.56);
    let mut sky = horizon.lerp(zenith, sky_t.powf(0.75));
    if dir.y > 0.02 {
        let proj = Vec2::new(dir.x, dir.z) / (dir.y + 0.22);
        let cloud = fbm_clouds(proj * 1.1 + Vec2::new(3.1, -2.2));
        let overcast_mod = 0.82 + 0.32 * cloud;
        sky *= overcast_mod;
    }
    let sky_bright = softbox_panel(
        dir,
        Vec3::new(-0.22, 0.92, -0.32),
        Vec2::new(0.85, 0.65),
        Vec3::new(0.55, 0.60, 0.66),
    );
    sky += sky_bright;

    terrain.lerp(sky, canopy_blend).max(Vec3::splat(0.02))
}

fn night_panorama(dir: Vec3) -> Vec3 {
    let moon_dir = Vec3::new(0.42, 0.64, -0.64).normalize();
    let azimuth = dir.z.atan2(dir.x);
    let ridge = 0.01 + 0.03 * (azimuth * 3.5 + 1.1).cos().abs();
    let ridge_blend = smoothstep(ridge - 0.015, ridge + 0.015, dir.y);

    let ground = Vec3::new(0.03, 0.04, 0.07);
    let sky_t = smoothstep(0.0, 0.8, dir.y.max(0.0));
    let horizon = Vec3::new(0.07, 0.11, 0.21);
    let zenith = Vec3::new(0.015, 0.025, 0.065);
    let mut sky = horizon.lerp(zenith, sky_t.powf(0.7));

    if dir.y > 0.06 {
        let star_cell = Vec2::new(azimuth * 48.0, dir.y * 48.0);
        let star_val = hash21(star_cell.x.floor() as i32, star_cell.y.floor() as i32);
        if star_val > 0.985 {
            let twinkle = (star_val - 0.985) / 0.015;
            sky += Vec3::new(0.75, 0.85, 1.05) * twinkle * 1.4 * smoothstep(0.06, 0.25, dir.y);
        }
    }

    let moon_cos = dir.dot(moon_dir).clamp(-1.0, 1.0);
    let moon_angle = (1.0 - moon_cos.max(0.0)).max(0.0);
    let moon_disk = (-moon_angle * 1900.0).exp();
    let moon_halo = (-moon_angle * 28.0).exp();
    sky += Vec3::new(4.8, 5.6, 7.2) * moon_disk + Vec3::new(0.24, 0.34, 0.56) * moon_halo;

    ground.lerp(sky, ridge_blend).max(Vec3::splat(0.015))
}

fn torchlit_panorama(dir: Vec3) -> Vec3 {
    let up = (dir.y * 0.5 + 0.5).clamp(0.0, 1.0);
    let stone_floor = Vec3::new(0.06, 0.05, 0.045);
    let stone_wall = Vec3::new(0.09, 0.075, 0.07);
    let stone_vault = Vec3::new(0.05, 0.055, 0.075);
    let mut env = stone_floor.lerp(stone_vault, smoothstep(0.2, 0.85, up));
    let wall_band = (-dir.y.abs() * 4.5).exp();
    env = env.lerp(stone_wall, wall_band * 0.65);

    // Primary hearth / brazier light
    env += softbox_panel(
        dir,
        Vec3::new(-0.62, 0.34, -0.70),
        Vec2::new(0.32, 0.42),
        Vec3::new(5.8, 2.75, 0.72),
    );
    // Secondary wall sconce rim
    env += softbox_panel(
        dir,
        Vec3::new(0.46, 0.22, -0.86),
        Vec2::new(0.24, 0.30),
        Vec3::new(3.4, 1.75, 0.48),
    );
    // Cool moonlight high stone window opposite
    env += softbox_panel(
        dir,
        Vec3::new(0.74, 0.52, 0.42),
        Vec2::new(0.26, 0.34),
        Vec3::new(0.56, 0.78, 1.25),
    );
    // Warm floor bounce near hearth
    env += softbox_panel(
        dir,
        Vec3::new(-0.45, -0.72, -0.52),
        Vec2::new(0.90, 0.60),
        Vec3::new(0.45, 0.22, 0.08),
    );
    env.max(Vec3::splat(0.015))
}

fn builtin_generator(preset: EnvironmentPreset) -> fn(Vec3) -> Vec3 {
    match preset {
        EnvironmentPreset::Studio | EnvironmentPreset::Custom => studio_panorama,
        EnvironmentPreset::Daylight => outdoor_panorama,
        EnvironmentPreset::Sunset => sunset_panorama,
        EnvironmentPreset::Overcast => overcast_panorama,
        EnvironmentPreset::Night => night_panorama,
        EnvironmentPreset::Torchlit => torchlit_panorama,
    }
}

pub(super) fn extract_custom_rig(base: &[Vec3]) -> EnvironmentRig {
    let mut best_luma = -1.0_f32;
    let mut best_dir = Vec3::new(-0.45, 0.80, -0.55).normalize();
    let mut best_col = Vec3::ONE;
    let mut total_col = Vec3::ZERO;
    let mut total_w = 0.0_f32;
    let d_phi = (2.0 * PI) / ENV_WIDTH as f32;
    let d_theta = PI / ENV_HEIGHT as f32;

    for y in 0..ENV_HEIGHT {
        let v = (y as f32 + 0.5) / ENV_HEIGHT as f32;
        let theta = v * PI;
        let weight = d_phi * d_theta * theta.sin();
        for x in 0..ENV_WIDTH {
            let u = (x as f32 + 0.5) / ENV_WIDTH as f32;
            let dir = texel_direction(u, v);
            let col = base[(y * ENV_WIDTH + x) as usize];
            let luma = col.x * 0.2126 + col.y * 0.7152 + col.z * 0.0722;
            if luma > best_luma {
                best_luma = luma;
                best_dir = dir;
                best_col = col;
            }
            total_col += col * weight;
            total_w += weight;
        }
    }

    let avg = if total_w > 1e-5 {
        total_col / total_w
    } else {
        Vec3::splat(0.25)
    };
    let avg_luma = (avg.x * 0.2126 + avg.y * 0.7152 + avg.z * 0.0722).max(0.05);
    let key_luma = best_luma.max(0.1);
    let key_norm = best_col / key_luma;
    let key_gain = ((key_luma / avg_luma).sqrt() * 1.45).clamp(1.2, 3.6);

    let fill_dir = Vec3::new(
        -best_dir.x,
        (best_dir.y * 0.4 + 0.3).clamp(0.1, 0.8),
        -best_dir.z,
    )
    .normalize_or(Vec3::new(0.70, 0.26, 0.44).normalize());
    let rim_dir = best_dir
        .cross(Vec3::Y)
        .normalize_or(Vec3::X)
        .lerp(Vec3::Y, 0.35)
        .normalize();

    let fill_tint = (avg / avg_luma).clamp(Vec3::splat(0.4), Vec3::splat(1.6));
    EnvironmentRig {
        key_dir: best_dir.normalize_or(Vec3::Y),
        key_color: key_norm * key_gain,
        fill_dir,
        fill_color: fill_tint * 0.65,
        rim_dir,
        rim_color: fill_tint.lerp(Vec3::ONE, 0.5) * 0.48,
        env_diff_gain: 0.90,
        env_spec_gain: 0.92,
    }
}

#[inline]
fn texel_direction(u: f32, v: f32) -> Vec3 {
    let phi = (u - 0.5) * (2.0 * PI);
    let theta = v * PI;
    let sin_theta = theta.sin();
    Vec3::new(sin_theta * phi.cos(), theta.cos(), sin_theta * phi.sin())
}

#[inline]
fn sample_equirect_bilinear(base: &[Vec3], dir: Vec3) -> Vec3 {
    let u = (dir.z.atan2(dir.x) / (2.0 * PI) + 0.5).rem_euclid(1.0);
    let v = (dir.y.clamp(-1.0, 1.0).acos() / PI).clamp(0.0, 1.0);
    let fx = u * ENV_WIDTH as f32 - 0.5;
    let fy = (v * ENV_HEIGHT as f32 - 0.5).clamp(0.0, (ENV_HEIGHT - 1) as f32);
    let x0 = (fx.floor() as i32).rem_euclid(ENV_WIDTH as i32) as usize;
    let x1 = (x0 + 1) % ENV_WIDTH as usize;
    let y0 = (fy.floor() as usize).min(ENV_HEIGHT as usize - 1);
    let y1 = (y0 + 1).min(ENV_HEIGHT as usize - 1);
    let tx = fx - fx.floor();
    let ty = fy - fy.floor();
    let w = ENV_WIDTH as usize;
    let c00 = base[y0 * w + x0];
    let c10 = base[y0 * w + x1];
    let c01 = base[y1 * w + x0];
    let c11 = base[y1 * w + x1];
    let c0 = c00.lerp(c10, tx);
    let c1 = c01.lerp(c11, tx);
    c0.lerp(c1, ty)
}

#[inline]
fn radical_inverse_vdc(mut bits: u32) -> f32 {
    bits = bits.rotate_right(16);
    bits = ((bits & 0x5555_5555) << 1) | ((bits & 0xAAAA_AAAA) >> 1);
    bits = ((bits & 0x3333_3333) << 2) | ((bits & 0xCCCC_CCCC) >> 2);
    bits = ((bits & 0x0F0F_0F0F) << 4) | ((bits & 0xF0F0_F0F0) >> 4);
    bits = ((bits & 0x00FF_00FF) << 8) | ((bits & 0xFF00_FF00) >> 8);
    bits as f32 * 2.328_306_4e-10
}

fn importance_sample_ggx(xi: Vec2, n: Vec3, roughness: f32) -> Vec3 {
    let a = roughness * roughness;
    let phi = 2.0 * PI * xi.x;
    let cos_theta = ((1.0 - xi.y) / (1.0 + (a * a - 1.0) * xi.y).max(1e-6))
        .clamp(0.0, 1.0)
        .sqrt();
    let sin_theta = (1.0 - cos_theta * cos_theta).max(0.0).sqrt();
    let h_tangent = Vec3::new(phi.cos() * sin_theta, phi.sin() * sin_theta, cos_theta);
    let up = if n.y.abs() < 0.999 { Vec3::Y } else { Vec3::X };
    let tangent = up.cross(n).normalize();
    let bitangent = n.cross(tangent);
    (tangent * h_tangent.x + bitangent * h_tangent.y + n * h_tangent.z).normalize()
}

fn sh_basis(n: Vec3) -> [f32; 9] {
    [
        0.28209479,
        0.48860251 * n.y,
        0.48860251 * n.z,
        0.48860251 * n.x,
        1.092_548_5 * n.x * n.y,
        1.092_548_5 * n.y * n.z,
        0.31539157 * (3.0 * n.z * n.z - 1.0),
        1.092_548_5 * n.x * n.z,
        0.54627422 * (n.x * n.x - n.y * n.y),
    ]
}

fn integrate_irradiance_sh(base: &[Vec3]) -> [[f32; 4]; 9] {
    const KERNEL: [f32; 9] = [
        1.0,
        2.0 / 3.0,
        2.0 / 3.0,
        2.0 / 3.0,
        0.25,
        0.25,
        0.25,
        0.25,
        0.25,
    ];
    let mut accum = [Vec3::ZERO; 9];
    let d_phi = (2.0 * PI) / ENV_WIDTH as f32;
    let d_theta = PI / ENV_HEIGHT as f32;
    for y in 0..ENV_HEIGHT {
        let v = (y as f32 + 0.5) / ENV_HEIGHT as f32;
        let theta = v * PI;
        let weight = d_phi * d_theta * theta.sin();
        for x in 0..ENV_WIDTH {
            let u = (x as f32 + 0.5) / ENV_WIDTH as f32;
            let dir = texel_direction(u, v);
            let col = base[(y * ENV_WIDTH + x) as usize] * weight;
            let basis = sh_basis(dir);
            for (slot, b) in accum.iter_mut().zip(basis) {
                *slot += col * b;
            }
        }
    }
    let mut out = [[0.0_f32; 4]; 9];
    for i in 0..9 {
        let scaled = accum[i] * KERNEL[i];
        out[i] = [scaled.x, scaled.y, scaled.z, 0.0];
    }
    out
}

fn pack_rgba16f(texels: &[Vec3]) -> Vec<u16> {
    let mut packed = Vec::with_capacity(texels.len() * 4);
    for col in texels {
        packed.push(f32_to_f16(col.x));
        packed.push(f32_to_f16(col.y));
        packed.push(f32_to_f16(col.z));
        packed.push(0x3C00); // 1.0 in f16
    }
    packed
}

fn build_mips_and_sh_from_base(
    base: &[Vec3],
) -> ([Vec<u16>; ENV_MIP_COUNT as usize], [[f32; 4]; 9]) {
    let sh = integrate_irradiance_sh(base);
    let mut mips: [Vec<u16>; ENV_MIP_COUNT as usize] = std::array::from_fn(|_| Vec::new());
    mips[0] = pack_rgba16f(base);

    for mip in 1..ENV_MIP_COUNT {
        let mip_w = (ENV_WIDTH >> mip).max(1);
        let mip_h = (ENV_HEIGHT >> mip).max(1);
        let roughness = (mip as f32 / (ENV_MIP_COUNT - 1) as f32).clamp(0.05, 1.0);
        let mut level = Vec::with_capacity((mip_w * mip_h) as usize);
        for y in 0..mip_h {
            let v = (y as f32 + 0.5) / mip_h as f32;
            for x in 0..mip_w {
                let u = (x as f32 + 0.5) / mip_w as f32;
                let n = texel_direction(u, v);
                let r = n;
                let view = r;
                let mut total_col = Vec3::ZERO;
                let mut total_w = 0.0_f32;
                for s in 0..PREFILTER_SAMPLES {
                    let xi = Vec2::new(s as f32 / PREFILTER_SAMPLES as f32, radical_inverse_vdc(s));
                    let h = importance_sample_ggx(xi, n, roughness);
                    let l = (2.0 * view.dot(h) * h - view).normalize();
                    let ndotl = n.dot(l).max(0.0);
                    if ndotl > 0.0 {
                        total_col += sample_equirect_bilinear(base, l) * ndotl;
                        total_w += ndotl;
                    }
                }
                let filtered = if total_w > 1e-5 {
                    total_col / total_w
                } else {
                    sample_equirect_bilinear(base, r)
                };
                level.push(filtered);
            }
        }
        mips[mip as usize] = pack_rgba16f(&level);
    }
    (mips, sh)
}

fn build_builtin_layer(preset: EnvironmentPreset) -> BuiltinEnvLayer {
    let generator = builtin_generator(preset);
    let mut base = Vec::with_capacity((ENV_WIDTH * ENV_HEIGHT) as usize);
    for y in 0..ENV_HEIGHT {
        let v = (y as f32 + 0.5) / ENV_HEIGHT as f32;
        for x in 0..ENV_WIDTH {
            let u = (x as f32 + 0.5) / ENV_WIDTH as f32;
            base.push(generator(texel_direction(u, v)));
        }
    }
    let (mips_f16, sh) = build_mips_and_sh_from_base(&base);
    BuiltinEnvLayer {
        base,
        mips_f16,
        sh,
        rig: EnvironmentRig::for_builtin(preset),
    }
}

fn build_prefiltered_env_data() -> PrefilteredEnvData {
    let builtins = [
        build_builtin_layer(EnvironmentPreset::Studio),
        build_builtin_layer(EnvironmentPreset::Daylight),
        build_builtin_layer(EnvironmentPreset::Sunset),
        build_builtin_layer(EnvironmentPreset::Overcast),
        build_builtin_layer(EnvironmentPreset::Night),
        build_builtin_layer(EnvironmentPreset::Torchlit),
    ];
    PrefilteredEnvData { builtins }
}

#[inline]
fn agx_tonemap_srgb(linear_hdr: Vec3) -> [u8; 3] {
    let exposed = linear_hdr.max(Vec3::ZERO) * 0.85;
    let r = exposed.x.max(1e-10);
    let g = exposed.y.max(1e-10);
    let b = exposed.z.max(1e-10);
    let ir = 0.842_479_06 * r + 0.078_433_6 * g + 0.079_223_75 * b;
    let ig = 0.042_328_24 * r + 0.878_468_63 * g + 0.079_166_13 * b;
    let ib = 0.042_375_65 * r + 0.078_433_6 * g + 0.879_143 * b;
    let min_ev = -12.47393_f32;
    let max_ev = 4.026069_f32;
    let map_c = |v: f32| -> f32 {
        let x = ((v.max(1e-10).log2() - min_ev) / (max_ev - min_ev)).clamp(0.0, 1.0);
        let x2 = x * x;
        let x4 = x2 * x2;
        15.5 * x4 * x2 - 40.14 * x4 * x + 31.96 * x4 - 6.868 * x2 * x + 0.4298 * x2 + 0.1191 * x
            - 0.00232
    };
    let cr = map_c(ir);
    let cg = map_c(ig);
    let cb = map_c(ib);
    let or = (1.196_879 * cr - 0.098_020_88 * cg - 0.099_029_74 * cb).clamp(0.0, 1.0);
    let og = (-0.052_896_85 * cr + 1.151_903_1 * cg - 0.098_961_18 * cb).clamp(0.0, 1.0);
    let ob = (-0.052_971_64 * cr - 0.098_043_45 * cg + 1.151_073_7 * cb).clamp(0.0, 1.0);
    [
        (or * 255.0).round() as u8,
        (og * 255.0).round() as u8,
        (ob * 255.0).round() as u8,
    ]
}

#[must_use]
pub fn render_environment_sphere_rgba8(base: &[Vec3], size: u32) -> Vec<u8> {
    let size = size.max(4);
    let mut out = vec![0_u8; (size * size * 4) as usize];
    let inv = 2.0 / size as f32;
    let edge_aa = inv * 1.5;
    for y in 0..size {
        let ny = 1.0 - (y as f32 + 0.5) * inv;
        for x in 0..size {
            let nx = (x as f32 + 0.5) * inv - 1.0;
            let r2 = nx * nx + ny * ny;
            let dist = r2.sqrt();
            if dist >= 1.0 {
                continue;
            }
            let alpha = smoothstep(1.0, (1.0 - edge_aa).max(0.0), dist);
            let nz = (1.0 - r2).max(0.0).sqrt();
            let normal = Vec3::new(nx, ny, nz).normalize();
            let reflect_dir = (2.0 * nz * normal - Vec3::Z).normalize();
            let sample = sample_equirect_bilinear(base, reflect_dir);
            let mut rgb = agx_tonemap_srgb(sample);
            // Subtle dark rim around the chrome sphere like Blender's LookDev preview ball.
            let rim = smoothstep(0.92, 0.99, dist);
            if rim > 0.0 {
                let keep = 1.0 - rim * 0.55;
                rgb = [
                    (f32::from(rgb[0]) * keep) as u8,
                    (f32::from(rgb[1]) * keep) as u8,
                    (f32::from(rgb[2]) * keep) as u8,
                ];
            }
            let idx = ((y * size + x) * 4) as usize;
            out[idx] = rgb[0];
            out[idx + 1] = rgb[1];
            out[idx + 2] = rgb[2];
            out[idx + 3] = (alpha * 255.0).round().clamp(0.0, 255.0) as u8;
        }
    }
    out
}

#[must_use]
pub fn builtin_environment_sphere_rgba8(preset: EnvironmentPreset, size: u32) -> Vec<u8> {
    let layer = if preset == EnvironmentPreset::Custom {
        0
    } else {
        preset.layer_index() as usize
    };
    if size == 64 {
        let cached = BUILTIN_SPHERES_64.get_or_init(|| {
            let data = cached_env_data();
            std::array::from_fn(|idx| render_environment_sphere_rgba8(&data.builtins[idx].base, 64))
        });
        return cached[layer].clone();
    }
    let data = cached_env_data();
    render_environment_sphere_rgba8(&data.builtins[layer].base, size)
}

#[cfg(test)]
pub(super) fn evaluate_sh_irradiance(sh: &[[f32; 4]; 9], normal: Vec3) -> Vec3 {
    let basis = sh_basis(normal.normalize());
    let mut sum = Vec3::ZERO;
    for i in 0..9 {
        sum += Vec3::new(sh[i][0], sh[i][1], sh[i][2]) * basis[i];
    }
    sum.max(Vec3::ZERO)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn f16_roundtrip_is_finite_and_bounded() {
        assert_eq!(f32_to_f16(-1.0), 0);
        assert_eq!(f32_to_f16(f32::NAN), 0);
        let one = f16_to_f32(f32_to_f16(1.0));
        assert!((one - 1.0).abs() < 1e-3);
        let bright = f16_to_f32(f32_to_f16(16.5));
        assert!((bright - 16.5).abs() < 0.05);
    }

    #[test]
    fn prefiltered_hdri_and_sh_are_finite_and_energy_consistent() {
        let data = cached_env_data();
        assert_eq!(data.builtins.len(), BUILTIN_ENV_LAYERS as usize);
        for builtin in &data.builtins {
            for mip in 0..ENV_MIP_COUNT as usize {
                let expected_len =
                    ((ENV_WIDTH >> mip).max(1) * (ENV_HEIGHT >> mip).max(1) * 4) as usize;
                assert_eq!(builtin.mips_f16[mip].len(), expected_len);
                assert!(
                    builtin.mips_f16[mip]
                        .iter()
                        .all(|bits| f16_to_f32(*bits).is_finite())
                );
            }
            for dir in [Vec3::Y, -Vec3::Y, Vec3::X, -Vec3::Z] {
                let irr = evaluate_sh_irradiance(&builtin.sh, dir);
                assert!(irr.is_finite() && irr.min_element() >= 0.01 && irr.max_element() < 4.0);
            }
        }
        let sky_irr = evaluate_sh_irradiance(&data.builtins[1].sh, Vec3::Y);
        let ground_irr = evaluate_sh_irradiance(&data.builtins[1].sh, -Vec3::Y);
        assert!(sky_irr.y > ground_irr.y, "outdoor sky brighter than ground");
        assert!(sky_irr.z > ground_irr.z, "outdoor sky bluer than ground");

        let sunset_irr = evaluate_sh_irradiance(&data.builtins[2].sh, Vec3::new(-1.0, 0.2, -0.5));
        assert!(sunset_irr.x > sunset_irr.z, "sunset warm towards sun");

        let night_irr = evaluate_sh_irradiance(&data.builtins[4].sh, Vec3::Y);
        assert!(night_irr.z >= night_irr.x, "night sky cool");
        assert!(night_irr.y < sky_irr.y, "night dimmer than daylight");
    }

    #[test]
    fn rotation_preserves_zero_and_rotates_around_y() {
        let look = StudioLookSettings::default();
        assert_eq!(look.look_uniform(), [0.0, 1.0, 0.0, 1.0]);
        let key = Vec3::new(-0.45, 0.80, -0.55).normalize();
        assert!(look.rotate_world_direction(key).abs_diff_eq(key, 1e-6));
        let quarter = StudioLookSettings {
            env_rotation_degrees: 90.0,
            ..Default::default()
        };
        let rotated = quarter.rotate_world_direction(Vec3::Z);
        assert!(rotated.abs_diff_eq(Vec3::X, 1e-5));
    }

    #[test]
    fn builtin_sphere_thumbnails_render_masked_chrome_balls() {
        for preset in EnvironmentPreset::BUILTIN {
            let rgba = builtin_environment_sphere_rgba8(preset, 64);
            assert_eq!(rgba.len(), 64 * 64 * 4);
            // Corner pixel is outside the sphere -> transparent.
            assert_eq!(rgba[3], 0);
            // Center pixel is inside the sphere -> opaque.
            let center_idx = ((32 * 64 + 32) * 4) as usize;
            assert_eq!(rgba[center_idx + 3], 255);
        }
    }

    #[test]
    fn extract_custom_rig_finds_brightest_cluster() {
        let mut base = vec![Vec3::splat(0.1); (ENV_WIDTH * ENV_HEIGHT) as usize];
        // Bright hotspot at u=0.75, v=0.25 -> phi=pi/2, theta=pi/4 -> +Z, +Y
        let hx = (ENV_WIDTH as f32 * 0.75) as usize;
        let hy = (ENV_HEIGHT as f32 * 0.25) as usize;
        base[hy * ENV_WIDTH as usize + hx] = Vec3::new(20.0, 15.0, 10.0);
        let rig = extract_custom_rig(&base);
        assert!(rig.key_dir.y > 0.4 && rig.key_dir.z > 0.4);
        assert!(rig.key_color.x > rig.key_color.z);
    }
}
