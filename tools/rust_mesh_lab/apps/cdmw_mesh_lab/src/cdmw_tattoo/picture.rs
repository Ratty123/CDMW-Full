//! The small pictures in the Tattoos tab: each design, and the whole flat sheet.
use super::*;
use egui::{ColorImage, Rect, Sense, TextureHandle, TextureOptions};

/// The edge of the sheet's picture; `DRAG_SIZE` and `SHEET_SIZE` are multiples of it.
const SIDE: u32 = 512;

/// The flat sheet as it is saved, in two layers the tab colours with its theme.
pub(super) struct SheetPicture {
    skin: TextureHandle,
    ink: TextureHandle,
}

impl SheetPicture {
    /// The places on the sheet that are skin, with no ink yet.
    pub fn new(context: &egui::Context, map: &SheetMap) -> Self {
        let side = [SIDE as usize; 2];
        let skin = map
            .skin_shares(SIDE)
            .into_iter()
            .map(|share| Color32::from_white_alpha((share * 255.0).round() as u8))
            .collect();
        let load = |name: &str, image| context.load_texture(name, image, TextureOptions::LINEAR);
        Self {
            skin: load("cdmw-tattoo-sheet-skin", ColorImage::new(side, skin)),
            ink: load(
                "cdmw-tattoo-sheet-ink",
                ColorImage::filled(side, Color32::TRANSPARENT),
            ),
        }
    }

    pub fn set_ink(&mut self, ink: ColorImage) {
        self.ink.set(ink, TextureOptions::LINEAR);
    }

    /// Draw it `side` wide: dark ink on a middle tone, both from the theme, or the ink in
    /// its own colours.
    pub fn show(&self, ui: &mut egui::Ui, side: f32, own_colours: bool) -> egui::Response {
        let visuals = ui.visuals();
        let ink = if own_colours {
            Color32::WHITE
        } else if visuals.dark_mode {
            visuals.panel_fill
        } else {
            visuals.strong_text_color()
        };
        let skin = visuals.weak_text_color();
        let (place, response) = ui.allocate_exact_size(egui::Vec2::splat(side), Sense::hover());
        let whole = Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0));
        ui.painter().image(self.skin.id(), place, whole, skin);
        ui.painter().image(self.ink.id(), place, whole, ink);
        response
    }
}

/// The ink on a sheet `size` wide, made small: in its own colours, or white to be tinted.
/// The sheet is premultiplied, and so is this.
pub(super) fn small_ink(sheet: &[[f32; 4]], size: u32, own_colours: bool) -> ColorImage {
    let (side, size) = (SIDE as usize, size as usize);
    let step = size / side;
    let share = 255.0 / (step * step) as f32;
    let pixels = (0..side * side)
        .map(|pixel| {
            let (left, top) = (pixel % side * step, pixel / side * step);
            let mut sum = [0.0_f32; 4];
            for row in top..top + step {
                for texel in &sheet[row * size + left..][..step] {
                    for (sum, value) in sum.iter_mut().zip(texel) {
                        *sum += value;
                    }
                }
            }
            let [red, green, blue, alpha] = sum.map(|value| (value * share).round() as u8);
            if own_colours {
                Color32::from_rgba_premultiplied(red, green, blue, alpha)
            } else {
                Color32::from_white_alpha(alpha)
            }
        })
        .collect();
    ColorImage::new([side, side], pixels)
}

/// The design as ink on a light skin tone, so dark and clear parts both read.
pub(super) fn thumbnail(
    context: &egui::Context,
    id: u64,
    png: &[u8],
    paper: bool,
) -> TextureHandle {
    const SIDE: u32 = 104;
    const SKIN: f32 = 214.0;
    let image = decode_png_rgba8(png).map_or_else(
        |_| ColorImage::filled([1, 1], Color32::GRAY),
        |(width, height, rgba)| {
            let scale = SIDE as f32 / width.max(height) as f32;
            let size = |side: u32| ((side as f32 * scale).round() as u32).max(1);
            let (w, h) = (size(width), size(height));
            let mut small = resize_rgba8_bilinear(&rgba, width, height, w, h);
            for pixel in small.chunks_exact_mut(4) {
                let mut alpha = pixel[3] as f32 / 255.0;
                if paper {
                    alpha *= 1.0 - pixel[..3].iter().copied().min().unwrap_or(0) as f32 / 255.0;
                }
                for value in &mut pixel[..3] {
                    *value = (*value as f32 * alpha + SKIN * (1.0 - alpha)) as u8;
                }
                pixel[3] = 255;
            }
            ColorImage::from_rgba_unmultiplied([w as usize, h as usize], &small)
        },
    );
    context.load_texture(
        format!("cdmw-tattoo-design-{id}"),
        image,
        TextureOptions::LINEAR,
    )
}
