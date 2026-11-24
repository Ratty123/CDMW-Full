//! Sparse dirty-tile GPU texture uploads for live Texture Editor compositing.

use super::*;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DirtyTileUploadStats {
    pub tiles_uploaded: u64,
    pub bytes_uploaded: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DirtyTilePixelRect {
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
    pub rgba8: Vec<u8>,
}

impl DirtyTilePixelRect {
    pub fn validate_for_surface(
        &self,
        surface_width: u32,
        surface_height: u32,
    ) -> Result<(), RenderError> {
        if self.width == 0
            || self.height == 0
            || self
                .x
                .checked_add(self.width)
                .is_none_or(|end| end > surface_width)
            || self
                .y
                .checked_add(self.height)
                .is_none_or(|end| end > surface_height)
        {
            return Err(RenderError::Texture(format!(
                "dirty tile rect ({}, {}, {}x{}) out of bounds for {}x{}",
                self.x, self.y, self.width, self.height, surface_width, surface_height
            )));
        }
        let expected = usize::try_from(self.width)
            .ok()
            .and_then(|w| {
                usize::try_from(self.height)
                    .ok()
                    .and_then(|h| w.checked_mul(h))
            })
            .and_then(|px| px.checked_mul(4))
            .ok_or(RenderError::ResourceLimit)?;
        if self.rgba8.len() != expected {
            return Err(RenderError::Texture(format!(
                "dirty tile byte length mismatch: expected {expected}, got {}",
                self.rgba8.len()
            )));
        }
        Ok(())
    }
}

pub struct DirtyTileGpuTexture {
    texture: Arc<wgpu::Texture>,
    width: u32,
    height: u32,
    format: wgpu::TextureFormat,
    stats: DirtyTileUploadStats,
}

impl DirtyTileGpuTexture {
    pub fn new(
        device: &wgpu::Device,
        width: u32,
        height: u32,
        srgb: bool,
    ) -> Result<Self, RenderError> {
        if width == 0 || height == 0 || width > 16_384 || height > 16_384 {
            return Err(RenderError::Texture(format!(
                "invalid dirty-tile GPU texture dimensions {width}x{height}"
            )));
        }
        let format = if srgb {
            wgpu::TextureFormat::Rgba8UnormSrgb
        } else {
            wgpu::TextureFormat::Rgba8Unorm
        };
        let texture = Arc::new(device.create_texture(&wgpu::TextureDescriptor {
            label: Some("CDMW dirty-tile texture"),
            size: wgpu::Extent3d {
                width,
                height,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format,
            usage: wgpu::TextureUsages::TEXTURE_BINDING
                | wgpu::TextureUsages::COPY_DST
                | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        }));
        Ok(Self {
            texture,
            width,
            height,
            format,
            stats: DirtyTileUploadStats::default(),
        })
    }

    #[must_use]
    pub fn width(&self) -> u32 {
        self.width
    }

    #[must_use]
    pub fn height(&self) -> u32 {
        self.height
    }

    #[must_use]
    pub fn format(&self) -> wgpu::TextureFormat {
        self.format
    }

    #[must_use]
    pub fn stats(&self) -> DirtyTileUploadStats {
        self.stats
    }

    #[must_use]
    pub fn texture(&self) -> &Arc<wgpu::Texture> {
        &self.texture
    }

    pub fn upload_full(&mut self, queue: &wgpu::Queue, rgba8: &[u8]) -> Result<(), RenderError> {
        let full = DirtyTilePixelRect {
            x: 0,
            y: 0,
            width: self.width,
            height: self.height,
            rgba8: rgba8.to_vec(),
        };
        self.upload_dirty_tiles(queue, &[full])
    }

    pub fn upload_dirty_tiles(
        &mut self,
        queue: &wgpu::Queue,
        tiles: &[DirtyTilePixelRect],
    ) -> Result<(), RenderError> {
        for tile in tiles {
            tile.validate_for_surface(self.width, self.height)?;
        }
        for tile in tiles {
            let bytes_per_row = tile
                .width
                .checked_mul(4)
                .ok_or(RenderError::ResourceLimit)?;
            queue.write_texture(
                wgpu::TexelCopyTextureInfo {
                    texture: &self.texture,
                    mip_level: 0,
                    origin: wgpu::Origin3d {
                        x: tile.x,
                        y: tile.y,
                        z: 0,
                    },
                    aspect: wgpu::TextureAspect::All,
                },
                &tile.rgba8,
                wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(bytes_per_row),
                    rows_per_image: Some(tile.height),
                },
                wgpu::Extent3d {
                    width: tile.width,
                    height: tile.height,
                    depth_or_array_layers: 1,
                },
            );
            self.stats.tiles_uploaded += 1;
            self.stats.bytes_uploaded += tile.rgba8.len() as u64;
        }
        Ok(())
    }

    pub fn readback_rgba8(
        &self,
        device: &wgpu::Device,
        queue: &wgpu::Queue,
    ) -> Result<Vec<u8>, RenderError> {
        readback_wgpu_texture_rgba8(device, queue, &self.texture, self.width, self.height)
    }
}

pub(super) fn readback_wgpu_texture_rgba8(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    texture: &wgpu::Texture,
    width: u32,
    height: u32,
) -> Result<Vec<u8>, RenderError> {
    let pitch = padded_headless_bytes_per_row(width);
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("CDMW dirty-tile readback"),
        size: u64::from(pitch) * u64::from(height),
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    let mut encoder = device.create_command_encoder(&Default::default());
    encoder.copy_texture_to_buffer(
        wgpu::TexelCopyTextureInfo {
            texture,
            mip_level: 0,
            origin: wgpu::Origin3d::ZERO,
            aspect: wgpu::TextureAspect::All,
        },
        wgpu::TexelCopyBufferInfo {
            buffer: &readback,
            layout: wgpu::TexelCopyBufferLayout {
                offset: 0,
                bytes_per_row: Some(pitch),
                rows_per_image: Some(height),
            },
        },
        wgpu::Extent3d {
            width,
            height,
            depth_or_array_layers: 1,
        },
    );
    queue.submit([encoder.finish()]);
    read_headless_pixels(device, &readback, width, height)
}

async fn create_headless_dx12_device(
    label: &str,
) -> Result<(wgpu::Device, wgpu::Queue), RenderError> {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = wgpu::Backends::DX12;
    let instance = wgpu::Instance::new(descriptor);
    let adapter = instance
        .request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: None,
            force_fallback_adapter: false,
            apply_limit_buckets: false,
        })
        .await
        .map_err(|_| RenderError::NoAdapter)?;
    adapter
        .request_device(&wgpu::DeviceDescriptor {
            label: Some(label),
            required_features: requested_renderer_features(adapter.features()),
            required_limits: wgpu::Limits::default(),
            experimental_features: wgpu::ExperimentalFeatures::disabled(),
            memory_hints: wgpu::MemoryHints::MemoryUsage,
            trace: wgpu::Trace::Off,
        })
        .await
        .map_err(|error| RenderError::Device(error.to_string()))
}

/// Upload an initial image plus sparse dirty tiles onto a headless D3D12 `DirtyTileGpuTexture`
/// and return the GPU readback alongside the delta upload counters.
pub async fn run_headless_dirty_tile_upload_on_image(
    width: u32,
    height: u32,
    initial_rgba8: &[u8],
    tiles: &[DirtyTilePixelRect],
) -> Result<(Vec<u8>, DirtyTileUploadStats), RenderError> {
    let (device, queue) = create_headless_dx12_device("CDMW dirty-tile upload helper").await?;

    let scope = device.push_error_scope(wgpu::ErrorFilter::Validation);
    let mut texture = DirtyTileGpuTexture::new(&device, width, height, false)?;
    texture.upload_full(&queue, initial_rgba8)?;
    let before = texture.stats();
    texture.upload_dirty_tiles(&queue, tiles)?;
    let after = texture.stats();
    queue.submit([]);
    let readback = texture.readback_rgba8(&device, &queue)?;
    if let Some(error) = scope.pop().await {
        return Err(RenderError::Texture(error.to_string()));
    }
    let delta = DirtyTileUploadStats {
        tiles_uploaded: after.tiles_uploaded - before.tiles_uploaded,
        bytes_uploaded: after.bytes_uploaded - before.bytes_uploaded,
    };
    Ok((readback, delta))
}

/// Offscreen D3D12 proof comparing sparse 64x64 dirty-tile uploads against a full-frame upload.
pub async fn run_headless_dirty_tile_proof() -> Result<DirtyTileUploadStats, RenderError> {
    let (device, queue) = create_headless_dx12_device("CDMW dirty-tile proof").await?;

    let scope = device.push_error_scope(wgpu::ErrorFilter::Validation);
    let width = 256_u32;
    let height = 256_u32;
    let mut initial = vec![0_u8; (width * height * 4) as usize];
    for y in 0..height {
        for x in 0..width {
            let off = ((y * width + x) * 4) as usize;
            initial[off] = x as u8;
            initial[off + 1] = y as u8;
            initial[off + 2] = ((x ^ y) & 0xff) as u8;
            initial[off + 3] = 255;
        }
    }

    let mut tex_dirty = DirtyTileGpuTexture::new(&device, width, height, false)?;
    let mut tex_full = DirtyTileGpuTexture::new(&device, width, height, false)?;
    tex_dirty.upload_full(&queue, &initial)?;

    let patch_a = DirtyTilePixelRect {
        x: 64,
        y: 0,
        width: 64,
        height: 64,
        rgba8: [240_u8, 64, 32, 255].repeat(64 * 64),
    };
    let patch_b = DirtyTilePixelRect {
        x: 192,
        y: 128,
        width: 64,
        height: 64,
        rgba8: [16_u8, 220, 180, 255].repeat(64 * 64),
    };

    let mut full_after = initial;
    for patch in [&patch_a, &patch_b] {
        for row in 0..patch.height {
            let sy = (patch.y + row) as usize;
            for col in 0..patch.width {
                let sx = (patch.x + col) as usize;
                let dst_off = (sy * width as usize + sx) * 4;
                let src_off = ((row * patch.width + col) * 4) as usize;
                full_after[dst_off..dst_off + 4]
                    .copy_from_slice(&patch.rgba8[src_off..src_off + 4]);
            }
        }
    }

    let before_stats = tex_dirty.stats();
    tex_dirty.upload_dirty_tiles(&queue, &[patch_a, patch_b])?;
    let after_stats = tex_dirty.stats();
    let delta_stats = DirtyTileUploadStats {
        tiles_uploaded: after_stats.tiles_uploaded - before_stats.tiles_uploaded,
        bytes_uploaded: after_stats.bytes_uploaded - before_stats.bytes_uploaded,
    };

    tex_full.upload_full(&queue, &full_after)?;
    queue.submit([]);

    let read_dirty = tex_dirty.readback_rgba8(&device, &queue)?;
    let read_full = tex_full.readback_rgba8(&device, &queue)?;
    if read_dirty != read_full || read_dirty != full_after {
        return Err(RenderError::Texture(
            "dirty-tile GPU upload differed from full-frame upload".to_owned(),
        ));
    }
    if delta_stats.tiles_uploaded != 2 || delta_stats.bytes_uploaded != 2 * 64 * 64 * 4 {
        return Err(RenderError::Texture(format!(
            "unexpected dirty-tile upload stats: {delta_stats:?}"
        )));
    }
    if let Some(error) = scope.pop().await {
        return Err(RenderError::Texture(error.to_string()));
    }
    Ok(delta_stats)
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use std::future::Future;
    use std::pin::pin;
    use std::task::{Context, Poll, Wake, Waker};

    struct ThreadWaker(std::thread::Thread);

    impl Wake for ThreadWaker {
        fn wake(self: Arc<Self>) {
            self.0.unpark();
        }
    }

    pub(crate) fn block_on_safe<F: Future>(fut: F) -> F::Output {
        let mut fut = pin!(fut);
        let waker = Waker::from(Arc::new(ThreadWaker(std::thread::current())));
        let mut cx = Context::from_waker(&waker);
        loop {
            match fut.as_mut().poll(&mut cx) {
                Poll::Ready(out) => return out,
                Poll::Pending => std::thread::park(),
            }
        }
    }

    #[test]
    fn dirty_tile_rect_validation_rejects_invalid_bounds_and_lengths() {
        let oob = DirtyTilePixelRect {
            x: 200,
            y: 0,
            width: 64,
            height: 64,
            rgba8: vec![0; 64 * 64 * 4],
        };
        assert!(oob.validate_for_surface(256, 256).is_err());

        let short = DirtyTilePixelRect {
            x: 0,
            y: 0,
            width: 64,
            height: 64,
            rgba8: vec![0; 16],
        };
        assert!(short.validate_for_surface(256, 256).is_err());

        let valid = DirtyTilePixelRect {
            x: 192,
            y: 192,
            width: 64,
            height: 64,
            rgba8: vec![0; 64 * 64 * 4],
        };
        assert!(valid.validate_for_surface(256, 256).is_ok());
    }

    #[test]
    fn headless_d3d12_dirty_tile_upload_matches_full_upload() -> Result<(), RenderError> {
        let stats = block_on_safe(run_headless_dirty_tile_proof())?;
        assert_eq!(stats.tiles_uploaded, 2);
        assert_eq!(stats.bytes_uploaded, 2 * 64 * 64 * 4);
        assert!(stats.bytes_uploaded < 256 * 256 * 4);
        Ok(())
    }
}
