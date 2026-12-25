#![forbid(unsafe_code)]

//! Turning placed tattoo designs into the game's tattoo sheet.
//!
//! The game draws one tattoo picture over the whole body (torso, neck and hands) and
//! reads it with the body's second UV set. That sheet cuts the skin along the shoulders
//! and wrists, so a picture drawn straight onto it breaks there. Here a design is placed
//! in 3D instead: each texel of the sheet takes its ink from where it lies on the body,
//! so both sides of a seam get the same picture.
//!
//! Nothing here touches the editor or the renderer.

use super::cdmw_tattoo_surface::{SkinSurface, SkinWays};
use glam::Vec3;
use std::sync::Arc;

/// The first bytes of `tattoo/layout.bin`, which CDMW writes for a body or head.
const LAYOUT_MAGIC: &[u8; 4] = b"CDTA";
const LAYOUT_VERSION: u32 = 1;
const MAX_LAYOUT_PARTS: u32 = 64;
const MAX_LAYOUT_VERTICES: u32 = 4_000_000;

/// The colour of the game's own tattoo sheets, everywhere on the sheet. The barbershop's
/// tattoo colour is applied over it.
pub(super) const GAME_INK_RGB: [u8; 3] = [132, 130, 132];
/// How far ink is continued past the edge of a UV island, on a 2048 sheet.
const BLEED_TEXELS_2048: u32 = 8;
const NO_TEXEL: u32 = u32::MAX;
/// How much longer than on the design itself the way along the skin may be. Over the game's
/// own bodies it is up to 1.4 times as long on the limb or torso a design lies on, and more
/// on any other part it reaches. A wrapped design is measured on a round limb, and a torso
/// is not round.
const LONGEST_WAY: f32 = 1.5;
const LONGEST_WRAPPED_WAY: f32 = 2.5;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum TattooKind {
    Body,
    Face,
}

/// Which parts wear tattoos, and where each of their vertices lies on the tattoo sheet.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct TattooLayout {
    pub kind: TattooKind,
    pub parts: Vec<TattooLayoutPart>,
}

#[derive(Clone, Debug, PartialEq)]
pub(super) struct TattooLayoutPart {
    pub submesh: u32,
    pub sheet_uvs: Vec<[f32; 2]>,
}

struct Reader<'a>(&'a [u8]);

impl Reader<'_> {
    fn word(&mut self) -> Result<[u8; 4], String> {
        let (word, rest) = self
            .0
            .split_first_chunk::<4>()
            .ok_or_else(|| "the tattoo layout is cut short".to_owned())?;
        self.0 = rest;
        Ok(*word)
    }
    fn u32(&mut self) -> Result<u32, String> {
        self.word().map(u32::from_le_bytes)
    }
    fn f32(&mut self) -> Result<f32, String> {
        let value = self.word().map(f32::from_le_bytes)?;
        if value.is_finite() {
            Ok(value)
        } else {
            Err("the tattoo layout holds a UV that is not a number".to_owned())
        }
    }
}

pub(super) fn parse_layout(bytes: &[u8]) -> Result<TattooLayout, String> {
    let mut reader = Reader(bytes);
    if &reader.word()? != LAYOUT_MAGIC || reader.u32()? != LAYOUT_VERSION {
        return Err("the tattoo layout is not one this editor reads".to_owned());
    }
    let kind = match reader.u32()? {
        0 => TattooKind::Body,
        1 => TattooKind::Face,
        _ => return Err("the tattoo layout names an unknown kind".to_owned()),
    };
    let count = reader.u32()?;
    if count == 0 || count > MAX_LAYOUT_PARTS {
        return Err("the tattoo layout has a wrong part count".to_owned());
    }
    let mut parts = Vec::with_capacity(count as usize);
    for _ in 0..count {
        let submesh = reader.u32()?;
        let vertices = reader.u32()?;
        if vertices > MAX_LAYOUT_VERTICES || (vertices as usize) * 8 > reader.0.len() {
            return Err("the tattoo layout is cut short".to_owned());
        }
        let mut sheet_uvs = Vec::with_capacity(vertices as usize);
        for _ in 0..vertices {
            sheet_uvs.push([reader.f32()?, reader.f32()?]);
        }
        parts.push(TattooLayoutPart { submesh, sheet_uvs });
    }
    if reader.0.is_empty() {
        Ok(TattooLayout { kind, parts })
    } else {
        Err("the tattoo layout has bytes after its last part".to_owned())
    }
}

/// One part of the body as it stands in the editor.
#[derive(Clone, Debug, Default, PartialEq)]
pub(super) struct SkinPart {
    pub submesh: u32,
    pub positions: Vec<[f32; 3]>,
    pub normals: Vec<[f32; 3]>,
    /// The part's ordinary UVs, which its skin colour uses.
    pub skin_uvs: Vec<[f32; 2]>,
    /// The UVs the game reads the tattoo sheet with.
    pub sheet_uvs: Vec<[f32; 2]>,
    pub indices: Vec<u32>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) struct SurfaceHit {
    pub position: Vec3,
    pub normal: Vec3,
    pub distance: f32,
}

/// The nearest point of the skin along a ray; `back` takes faces seen from behind.
pub(super) fn raycast_skin(
    parts: &[SkinPart],
    origin: Vec3,
    direction: Vec3,
    back: bool,
) -> Option<SurfaceHit> {
    let mut best: Option<SurfaceHit> = None;
    for part in parts {
        for triangle in part.indices.chunks_exact(3) {
            let corner = |slot: usize| -> Option<(Vec3, Vec3)> {
                let index = triangle[slot] as usize;
                Some((
                    Vec3::from_array(*part.positions.get(index)?),
                    Vec3::from_array(*part.normals.get(index)?),
                ))
            };
            let (Some((a, na)), Some((b, nb)), Some((c, nc))) = (corner(0), corner(1), corner(2))
            else {
                continue;
            };
            let (e1, e2) = (b - a, c - a);
            let p = direction.cross(e2);
            let det = e1.dot(p);
            if det.abs() <= 1e-14 {
                continue;
            }
            let inverse = 1.0 / det;
            let to_origin = origin - a;
            let u = to_origin.dot(p) * inverse;
            if !(0.0..=1.0).contains(&u) {
                continue;
            }
            let q = to_origin.cross(e1);
            let v = direction.dot(q) * inverse;
            if v < 0.0 || u + v > 1.0 {
                continue;
            }
            let distance = e2.dot(q) * inverse;
            if distance <= 1e-5 || best.is_some_and(|hit| hit.distance <= distance) {
                continue;
            }
            let normal = (na * (1.0 - u - v) + nb * u + nc * v).normalize_or_zero();
            if normal == Vec3::ZERO || (normal.dot(direction) > 0.0) != back {
                continue;
            }
            best = Some(SurfaceHit {
                position: origin + direction * distance,
                normal,
                distance,
            });
        }
    }
    best
}

/// The point of the skin nearest to `point`, wherever it lies on a face.
pub(super) fn nearest_on_skin(parts: &[SkinPart], point: Vec3) -> Option<SurfaceHit> {
    let mut best: Option<SurfaceHit> = None;
    for part in parts {
        for triangle in part.indices.chunks_exact(3) {
            let corner = |slot: usize| -> Option<(Vec3, Vec3)> {
                let index = triangle[slot] as usize;
                Some((
                    Vec3::from_array(*part.positions.get(index)?),
                    Vec3::from_array(*part.normals.get(index)?),
                ))
            };
            let (Some((a, na)), Some((b, nb)), Some((c, nc))) = (corner(0), corner(1), corner(2))
            else {
                continue;
            };
            let [u, v, w] = nearest_on_triangle(point, a, b, c);
            let position = a * u + b * v + c * w;
            let distance = position.distance(point);
            if !distance.is_finite() || best.is_some_and(|hit| hit.distance <= distance) {
                continue;
            }
            let normal = (na * u + nb * v + nc * w).normalize_or(na.normalize_or(Vec3::Z));
            best = Some(SurfaceHit {
                position,
                normal,
                distance,
            });
        }
    }
    best
}

/// How much of each corner makes up the point of a triangle nearest to `point`.
pub(super) fn nearest_on_triangle(point: Vec3, a: Vec3, b: Vec3, c: Vec3) -> [f32; 3] {
    let along = |from: Vec3, to: Vec3| {
        let edge = to - from;
        let length = edge.length_squared();
        if length <= f32::MIN_POSITIVE {
            0.0
        } else {
            ((point - from).dot(edge) / length).clamp(0.0, 1.0)
        }
    };
    let (ab, ac, ap) = (b - a, c - a, point - a);
    let (d00, d01, d11) = (ab.dot(ab), ab.dot(ac), ac.dot(ac));
    let (d20, d21) = (ap.dot(ab), ap.dot(ac));
    let area = d00 * d11 - d01 * d01;
    if area > f32::MIN_POSITIVE {
        let v = (d11 * d20 - d01 * d21) / area;
        let w = (d00 * d21 - d01 * d20) / area;
        if v >= 0.0 && w >= 0.0 && v + w <= 1.0 {
            return [1.0 - v - w, v, w];
        }
    }
    let (t, s, r) = (along(a, b), along(b, c), along(c, a));
    [[1.0 - t, t, 0.0], [0.0, 1.0 - s, s], [r, 0.0, 1.0 - r]]
        .into_iter()
        .min_by(|first, second| {
            let away = |[u, v, w]: &[f32; 3]| (a * *u + b * *v + c * *w).distance_squared(point);
            away(first).total_cmp(&away(second))
        })
        .unwrap_or([1.0, 0.0, 0.0])
}

/// The skin's facing around a point: the mean of nearby vertex normals that face the
/// same way, so a design placed on a small bump still lies flat on the limb.
pub(super) fn smooth_normal(parts: &[SkinPart], hit: SurfaceHit, radius: f32) -> Vec3 {
    let limit = radius * radius;
    let mut sum = hit.normal * 1e-3;
    for part in parts {
        for (position, normal) in part.positions.iter().zip(&part.normals) {
            let normal = Vec3::from_array(*normal);
            if Vec3::from_array(*position).distance_squared(hit.position) <= limit
                && normal.dot(hit.normal) > 0.3
            {
                sum += normal;
            }
        }
    }
    sum.normalize_or(hit.normal)
}

/// The round limb a wrapped design is laid around.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) struct LimbWrap {
    /// A point on the limb's middle line.
    pub point: Vec3,
    /// The direction the limb runs in.
    pub axis: Vec3,
    pub radius: f32,
}

/// Finds the limb under a point: how thick it is there, and which way it runs.
pub(super) fn find_limb(parts: &[SkinPart], center: Vec3, normal: Vec3) -> Option<LimbWrap> {
    let far_side = raycast_skin(parts, center - normal * 1e-3, -normal, true)?;
    let thickness = far_side.distance.clamp(0.01, 0.6);
    let middle = center - normal * thickness * 0.5;
    let reach = thickness * 0.85;
    let mut spread = [[0.0_f32; 3]; 3];
    for part in parts {
        for (position, item) in part.positions.iter().zip(&part.normals) {
            let offset = Vec3::from_array(*position) - middle;
            // Only the limb's own skin faces away from its middle.
            if offset.length_squared() > reach * reach || Vec3::from_array(*item).dot(offset) <= 0.0
            {
                continue;
            }
            for (row, values) in spread.iter_mut().enumerate() {
                for (column, value) in values.iter_mut().enumerate() {
                    *value += item[row] * item[column];
                }
            }
        }
    }
    let trace = spread[0][0] + spread[1][1] + spread[2][2];
    if trace <= 0.0 {
        return None;
    }
    // The limb runs where its normals point least: the smallest eigenvector, found by
    // power iteration on `trace * identity - spread`.
    let turn = |v: Vec3| {
        let row = |r: usize| Vec3::from_array(spread[r]).dot(v);
        v * trace - Vec3::new(row(0), row(1), row(2))
    };
    let mut axis = Vec3::new(0.31, 0.93, 0.19).normalize();
    for _ in 0..96 {
        axis = turn(axis).normalize_or(axis);
    }
    // Keep it across the surface facing, so the design's middle stays where it was put.
    axis = (axis - normal * axis.dot(normal)).normalize_or_zero();
    if axis == Vec3::ZERO {
        return None;
    }
    Some(LimbWrap {
        point: middle,
        axis,
        radius: thickness * 0.5,
    })
}

impl LimbWrap {
    /// The width at which a design goes around once and its ends meet.
    pub fn once_around(&self) -> f32 {
        self.radius * std::f32::consts::TAU
    }
}

/// Straight-alpha design pixels with smaller copies for drawing it small.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct DesignImage {
    pub width: u32,
    pub height: u32,
    /// Premultiplied RGBA from the full size down to one pixel.
    levels: Vec<(u32, u32, Vec<[f32; 4]>)>,
}

impl DesignImage {
    /// `paper_to_clear` turns light pixels see-through, for a drawing on white paper.
    pub fn new(width: u32, height: u32, rgba: &[u8], paper_to_clear: bool) -> Result<Self, String> {
        if width == 0
            || height == 0
            || width > 8192
            || height > 8192
            || rgba.len() != width as usize * height as usize * 4
        {
            return Err("the picture must be between 1 and 8192 pixels on each side".to_owned());
        }
        let first = rgba
            .chunks_exact(4)
            .map(|pixel| {
                let [r, g, b, a] =
                    [pixel[0], pixel[1], pixel[2], pixel[3]].map(|v| v as f32 / 255.0);
                let alpha = if paper_to_clear {
                    // Darkest channel, so a coloured line keeps its strength.
                    a * (1.0 - r.min(g).min(b))
                } else {
                    a
                };
                [r * alpha, g * alpha, b * alpha, alpha]
            })
            .collect::<Vec<_>>();
        let mut levels = vec![(width, height, first)];
        while let Some((w, h, pixels)) = levels.last().filter(|(w, h, _)| *w > 1 || *h > 1) {
            let (next_w, next_h) = ((w / 2).max(1), (h / 2).max(1));
            let mut next = Vec::with_capacity(next_w as usize * next_h as usize);
            for y in 0..next_h {
                for x in 0..next_w {
                    let mut sum = [0.0_f32; 4];
                    for (dx, dy) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
                        let sx = (x * 2 + dx).min(w - 1);
                        let sy = (y * 2 + dy).min(h - 1);
                        let pixel = pixels[(sy * w + sx) as usize];
                        for (slot, value) in sum.iter_mut().zip(pixel) {
                            *slot += value * 0.25;
                        }
                    }
                    next.push(sum);
                }
            }
            levels.push((next_w, next_h, next));
        }
        Ok(Self {
            width,
            height,
            levels,
        })
    }

    /// The picture's ink as it goes on the skin, with straight alpha.
    pub fn rgba8(&self) -> Vec<u8> {
        let to_u8 = |value: f32| (value.clamp(0.0, 1.0) * 255.0).round() as u8;
        self.levels[0]
            .2
            .iter()
            .flat_map(|[r, g, b, a]| {
                let straight = if *a > 0.0 { 1.0 / a } else { 0.0 };
                [r * straight, g * straight, b * straight, *a].map(to_u8)
            })
            .collect()
    }

    /// Whether every pixel is solid, as a scan or a drawing on paper is.
    pub fn is_opaque(rgba: &[u8]) -> bool {
        rgba.chunks_exact(4).all(|pixel| pixel[3] >= 250)
    }

    pub fn height_for(&self, width: f32) -> f32 {
        width * self.height as f32 / self.width as f32
    }

    fn at_level(&self, level: usize, u: f32, v: f32) -> [f32; 4] {
        let (w, h, pixels) = &self.levels[level];
        let x = u * *w as f32 - 0.5;
        let y = v * *h as f32 - 0.5;
        let (x0, y0) = (x.floor(), y.floor());
        let (fx, fy) = (x - x0, y - y0);
        let mut out = [0.0_f32; 4];
        for (dx, dy, weight) in [
            (0_i64, 0_i64, (1.0 - fx) * (1.0 - fy)),
            (1, 0, fx * (1.0 - fy)),
            (0, 1, (1.0 - fx) * fy),
            (1, 1, fx * fy),
        ] {
            let (px, py) = (x0 as i64 + dx, y0 as i64 + dy);
            // Past its edge the design is empty, so its border fades by one pixel.
            if px < 0 || py < 0 || px >= i64::from(*w) || py >= i64::from(*h) {
                continue;
            }
            let pixel = pixels[py as usize * *w as usize + px as usize];
            for (slot, value) in out.iter_mut().zip(pixel) {
                *slot += value * weight;
            }
        }
        out
    }

    /// Premultiplied colour at `u`, `v` (0 to 1, from the top left), averaged over about
    /// `pixels_per_texel` design pixels.
    pub fn sample(&self, u: f32, v: f32, pixels_per_texel: f32) -> [f32; 4] {
        let level = pixels_per_texel
            .max(1.0)
            .log2()
            .min((self.levels.len() - 1) as f32);
        let low = level.floor() as usize;
        let blend = level - low as f32;
        let fine = self.at_level(low, u, v);
        if blend < 1e-3 || low + 1 >= self.levels.len() {
            return fine;
        }
        let coarse = self.at_level(low + 1, u, v);
        std::array::from_fn(|slot| fine[slot] * (1.0 - blend) + coarse[slot] * blend)
    }
}

/// One design where it lies on the body.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Placement {
    pub center: Vec3,
    pub normal: Vec3,
    pub up: Vec3,
    /// The design's width on the skin, in the mesh's units (metres).
    pub width: f32,
    /// Counter-clockwise turn as seen from outside, in radians.
    pub angle: f32,
    pub opacity: f32,
    pub flip: bool,
    pub wrap: Option<LimbWrap>,
    /// How far above and below the placed point skin still takes ink, times the size.
    pub depth: f32,
    /// Leave other parts of the body clear, however close they lie to this one.
    pub stay_on_part: bool,
}

impl Placement {
    /// The design's right and up directions on the skin, as the game shows them. The game
    /// shows its models mirrored from how their files read, so right is right in the game,
    /// and in this view while Tattoos is on.
    pub fn frame(&self) -> (Vec3, Vec3) {
        // A wrapped design stands along its limb, so its two ends meet at the back.
        let up = match self.wrap {
            Some(limb) if limb.axis.dot(self.up) < 0.0 => -limb.axis,
            Some(limb) => limb.axis,
            None => self.up,
        };
        let up = (up - self.normal * up.dot(self.normal))
            .normalize_or(self.normal.any_orthonormal_vector());
        let right = self.normal.cross(up).normalize_or_zero();
        let (sin, cos) = self.angle.sin_cos();
        (right * cos + up * sin, up * cos - right * sin)
    }
}

/// How far a point of the skin lies from a design's middle across its plane, measured along
/// the straight line to it. Seen from above, skin that falls away on a shoulder or a hand
/// would take less of the design than it has room for, and stretch what it takes.
pub(super) fn laid_over_curve(offset: Vec3, normal: Vec3) -> Vec3 {
    let across = offset - normal * offset.dot(normal);
    let length = across.length();
    if length <= 1e-6 {
        return across;
    }
    across * (offset.length() / length)
}

/// A placement made ready to test texels against, its mirror image included.
struct Projector<'a> {
    design: &'a DesignImage,
    center: Vec3,
    normal: Vec3,
    right: Vec3,
    up: Vec3,
    half_width: f32,
    half_height: f32,
    depth: f32,
    opacity: f32,
    wrap: Option<(LimbWrap, Vec3)>,
    /// The design goes around its limb exactly once, straight: its two ends touch.
    joined: bool,
    reach: f32,
    /// The way along the skin from the design's middle, for one that stays on its part.
    ways: Option<SkinWays<'a>>,
}

impl<'a> Projector<'a> {
    fn new(
        placement: &Placement,
        design: &'a DesignImage,
        mirrored: bool,
        surface: &'a SkinSurface,
    ) -> Self {
        let across = |v: Vec3| {
            if mirrored {
                Vec3::new(-v.x, v.y, v.z)
            } else {
                v
            }
        };
        let (right, up) = placement.frame();
        let right = if placement.flip { -right } else { right };
        let half_width = placement.width.max(1e-4) * 0.5;
        let half_height = design.height_for(half_width);
        let half = half_width.max(half_height);
        let diagonal = half_width.hypot(half_height);
        let normal = across(placement.normal);
        let wrap = placement.wrap.map(|limb| {
            let limb = LimbWrap {
                point: across(limb.point),
                axis: across(limb.axis),
                radius: limb.radius,
            };
            (limb, limb.axis.cross(normal).normalize_or_zero())
        });
        let reach = match &wrap {
            Some((limb, _)) => diagonal.max(limb.radius * 2.5) + limb.radius * 2.5,
            None => diagonal + half * placement.depth,
        };
        let center = across(placement.center);
        let ways = placement
            .stay_on_part
            .then(|| surface.ways_from(center, diagonal * longest_way(wrap.is_some())))
            .flatten();
        Self {
            design,
            center,
            normal,
            right: across(right),
            up: across(up),
            half_width,
            half_height,
            depth: half * placement.depth,
            opacity: placement.opacity.clamp(0.0, 1.0),
            joined: wrap.as_ref().is_some_and(|(limb, side)| {
                (half_width * 2.0 / limb.once_around() - 1.0).abs() < 1e-3
                    && side.dot(across(right)).abs() > 0.9999
            }),
            wrap,
            reach,
            ways,
        }
    }

    /// Where a point of the skin lies on the design, as a way from its middle, and how
    /// squarely the skin there faces it.
    fn laid(&self, position: Vec3, normal: Vec3) -> Option<(Vec3, f32)> {
        let offset = position - self.center;
        if offset.length_squared() > self.reach * self.reach {
            return None;
        }
        if let Some((limb, side)) = &self.wrap {
            // Unroll the limb: the way around it becomes a straight distance.
            let from_axis = position - limb.point;
            let along = from_axis.dot(limb.axis);
            let radial = from_axis - limb.axis * along;
            let distance = radial.length();
            if distance < limb.radius * 0.15 || distance > limb.radius * (1.0 + self.wrap_depth()) {
                return None;
            }
            let outward = radial / distance;
            let around = outward.dot(*side).atan2(outward.dot(self.normal)) * limb.radius;
            Some((*side * around + limb.axis * along, normal.dot(outward)))
        } else {
            (offset.dot(self.normal).abs() <= self.depth).then(|| {
                (
                    laid_over_curve(offset, self.normal),
                    normal.dot(self.normal),
                )
            })
        }
    }

    /// How much of its ink the design keeps at a point of the skin: all of it on the part it
    /// lies on, none on another part that is only close by, such as the hip behind a forearm.
    fn kept(&self, flat: Vec3, triangle: u32, position: Vec3) -> f32 {
        let Some(ways) = &self.ways else {
            return 1.0;
        };
        let Some(way) = ways.length(triangle, position) else {
            return 1.0;
        };
        let longest = flat.length() * longest_way(self.wrap.is_some()) + ways.slack;
        // The last tenth fades, so no hard edge shows where a part ends.
        ((longest - way) / (longest * 0.1)).clamp(0.0, 1.0)
    }

    /// Premultiplied ink on a point of the skin, or `None` where the design does not lie.
    fn ink(&self, position: Vec3, normal: Vec3, texel: f32, triangle: u32) -> Option<[f32; 4]> {
        let (flat, facing) = self.laid(position, normal)?;
        let x = flat.dot(self.right) / self.half_width;
        let y = flat.dot(self.up) / self.half_height;
        // One texel of room lets the design's edge fade out instead of ending hard.
        let room = 1.0 + texel / self.half_width.min(self.half_height);
        if x.abs() > room || y.abs() > room {
            return None;
        }
        // Skin that turns away from the design fades out: past here it only smears.
        let fade = ((facing - 0.05) / 0.2).clamp(0.0, 1.0);
        let strength = fade * self.opacity;
        if strength <= 0.0 {
            return None;
        }
        let per_texel = texel * self.design.width as f32 / (self.half_width * 2.0);
        let mut ink = self.design.sample(x * 0.5 + 0.5, 0.5 - y * 0.5, per_texel);
        if self.joined {
            // Each end fades over its last pixel; together they fill the joint.
            let other =
                self.design
                    .sample((x - 2.0 * x.signum()) * 0.5 + 0.5, 0.5 - y * 0.5, per_texel);
            for (value, other) in ink.iter_mut().zip(other) {
                *value = (*value + other).min(1.0);
            }
        }
        if ink[3] * strength <= 1e-4 {
            return None;
        }
        // Last, because it takes the longest to find out.
        let strength = strength * self.kept(flat, triangle, position);
        let ink = ink.map(|value| value * strength);
        (ink[3] > 1e-4).then_some(ink)
    }

    fn wrap_depth(&self) -> f32 {
        1.2
    }
}

fn longest_way(wrapped: bool) -> f32 {
    if wrapped {
        LONGEST_WRAPPED_WAY
    } else {
        LONGEST_WAY
    }
}

/// Whether a design puts ink on this point of the skin as far as its part of the body goes.
/// Its picture is not looked at.
pub(super) fn stays_there(
    surface: &SkinSurface,
    placement: &Placement,
    design: &DesignImage,
    mirrored: bool,
    hit: SurfaceHit,
) -> bool {
    let projector = Projector::new(placement, design, mirrored, surface);
    match (
        projector.laid(hit.position, hit.normal),
        surface.triangle_at(hit.position),
    ) {
        (Some((flat, _)), Some(triangle)) => projector.kept(flat, triangle, hit.position) > 0.0,
        _ => true,
    }
}

/// Where each covered texel of a sheet lies on the body.
#[derive(Clone, Debug, Default)]
pub(super) struct SheetMap {
    pub size: u32,
    texels: Vec<u32>,
    positions: Vec<Vec3>,
    normals: Vec<Vec3>,
    /// A texel's edge on the skin.
    spans: Vec<f32>,
    /// The triangle each texel lies on, counted over all parts.
    triangles: Vec<u32>,
    pub surface: Arc<SkinSurface>,
    /// Empty texels near an island, each with the covered texel whose ink it repeats.
    bleed: Vec<(u32, u32)>,
    /// Texels two triangles claim: ink there shows in two places.
    pub shared_texels: usize,
}

struct TriangleTexels {
    x: std::ops::RangeInclusive<u32>,
    y: std::ops::RangeInclusive<u32>,
    corners: [[f32; 2]; 3],
    inverse_area: f32,
}

fn triangle_texels(uvs: [[f32; 2]; 3], size: u32) -> Option<TriangleTexels> {
    // A whole-number UV offset names the same texels.
    let low = |axis: usize| uvs.iter().map(|uv| uv[axis]).fold(f32::INFINITY, f32::min);
    let middle = |axis: usize| uvs.iter().map(|uv| uv[axis]).sum::<f32>() / 3.0;
    let shift = [middle(0).floor(), middle(1).floor()];
    if !low(0).is_finite() || !low(1).is_finite() {
        return None;
    }
    let corners = uvs.map(|uv| {
        [
            (uv[0] - shift[0]) * size as f32 - 0.5,
            (uv[1] - shift[1]) * size as f32 - 0.5,
        ]
    });
    let area = (corners[1][0] - corners[0][0]) * (corners[2][1] - corners[0][1])
        - (corners[2][0] - corners[0][0]) * (corners[1][1] - corners[0][1]);
    if area.abs() < 1e-9 {
        return None;
    }
    let range = |axis: usize| {
        let low = corners
            .iter()
            .map(|c| c[axis])
            .fold(f32::INFINITY, f32::min);
        let high = corners
            .iter()
            .map(|c| c[axis])
            .fold(f32::NEG_INFINITY, f32::max);
        let last = size as f32 - 1.0;
        (high >= 0.0 && low <= last)
            .then(|| (low.ceil().max(0.0) as u32)..=(high.floor().clamp(0.0, last) as u32))
    };
    Some(TriangleTexels {
        x: range(0)?,
        y: range(1)?,
        corners,
        inverse_area: 1.0 / area,
    })
}

impl TriangleTexels {
    /// Every texel centre in the triangle with its corner weights.
    fn visit(&self, mut take: impl FnMut(u32, u32, [f32; 3])) {
        let [a, b, c] = self.corners;
        for y in self.y.clone() {
            for x in self.x.clone() {
                let (px, py) = (x as f32, y as f32);
                let edge = |p: [f32; 2], q: [f32; 2]| {
                    ((q[0] - p[0]) * (py - p[1]) - (q[1] - p[1]) * (px - p[0])) * self.inverse_area
                };
                let weights = [edge(b, c), edge(c, a), edge(a, b)];
                if weights.iter().all(|weight| *weight >= -1e-4) {
                    take(x, y, weights);
                }
            }
        }
    }
}

fn corners<T: Copy>(values: &[T], triangle: &[u32]) -> Option<[T; 3]> {
    Some([
        *values.get(triangle[0] as usize)?,
        *values.get(triangle[1] as usize)?,
        *values.get(triangle[2] as usize)?,
    ])
}

fn mix3(values: [[f32; 3]; 3], weights: [f32; 3]) -> Vec3 {
    Vec3::from_array(values[0]) * weights[0]
        + Vec3::from_array(values[1]) * weights[1]
        + Vec3::from_array(values[2]) * weights[2]
}

/// The covered texel nearest to each empty one, up to `rings` texels away.
fn spread_owners(owner: &mut [u32], size: u32, rings: u32, wrap: bool) -> Vec<(u32, u32)> {
    let mut filled = Vec::new();
    let mut edge = (0..owner.len() as u32)
        .filter(|&texel| owner[texel as usize] != NO_TEXEL)
        .collect::<Vec<_>>();
    for _ in 0..rings {
        let mut next = Vec::new();
        for &texel in &edge {
            let (x, y) = (i64::from(texel % size), i64::from(texel / size));
            for (dx, dy) in [
                (1, 0),
                (-1, 0),
                (0, 1),
                (0, -1),
                (1, 1),
                (-1, 1),
                (1, -1),
                (-1, -1),
            ] {
                let (mut nx, mut ny) = (x + dx, y + dy);
                if wrap {
                    nx = nx.rem_euclid(i64::from(size));
                    ny = ny.rem_euclid(i64::from(size));
                } else if nx < 0 || ny < 0 || nx >= i64::from(size) || ny >= i64::from(size) {
                    continue;
                }
                let neighbour = (ny as u32) * size + nx as u32;
                if owner[neighbour as usize] == NO_TEXEL {
                    owner[neighbour as usize] = owner[texel as usize];
                    filled.push((neighbour, owner[texel as usize]));
                    next.push(neighbour);
                }
            }
        }
        edge = next;
    }
    filled
}

impl SheetMap {
    pub fn build(parts: &[SkinPart], size: u32) -> Self {
        let mut map = Self {
            size,
            surface: Arc::new(SkinSurface::build(parts)),
            ..Self::default()
        };
        let mut owner = vec![NO_TEXEL; size as usize * size as usize];
        let mut claimed_inside = vec![false; owner.len()];
        let mut count = 0_u32;
        for part in parts {
            for triangle in part.indices.chunks_exact(3) {
                let number = count;
                count += 1;
                let (Some(uvs), Some(positions), Some(normals)) = (
                    corners(&part.sheet_uvs, triangle),
                    corners(&part.positions, triangle),
                    corners(&part.normals, triangle),
                ) else {
                    continue;
                };
                let Some(texels) = triangle_texels(uvs, size) else {
                    continue;
                };
                let [a, b, c] = positions.map(Vec3::from_array);
                let span = ((b - a).cross(c - a).length() * texels.inverse_area.abs()).sqrt();
                texels.visit(|x, y, weights| {
                    let texel = (y * size + x) as usize;
                    let inside = weights.iter().all(|weight| *weight > 0.01);
                    if owner[texel] != NO_TEXEL {
                        map.shared_texels += usize::from(inside && claimed_inside[texel]);
                        return;
                    }
                    claimed_inside[texel] = inside;
                    owner[texel] = map.texels.len() as u32;
                    map.texels.push(texel as u32);
                    map.positions.push(mix3(positions, weights));
                    map.normals.push(mix3(normals, weights).normalize_or_zero());
                    map.spans.push(span);
                    map.triangles.push(number);
                });
            }
        }
        let rings = (BLEED_TEXELS_2048 * size).div_ceil(2048).max(2);
        map.bleed = spread_owners(&mut owner, size, rings, false);
        map
    }

    /// How much of each pixel is skin when the sheet is shown `side` pixels wide.
    pub fn skin_shares(&self, side: u32) -> Vec<f32> {
        let step = self.size / side;
        let share = 1.0 / (step * step) as f32;
        let mut shares = vec![0.0_f32; side as usize * side as usize];
        for texel in &self.texels {
            let (x, y) = (texel % self.size / step, texel / self.size / step);
            shares[(y * side + x) as usize] += share;
        }
        shares
    }

    #[cfg(test)]
    pub fn covered_texels(&self) -> usize {
        self.texels.len()
    }

    /// Lay the placed designs over `base` (premultiplied), in order. The answer is the
    /// whole sheet, premultiplied.
    pub fn draw(
        &self,
        stamps: &[(&Placement, &DesignImage, bool)],
        base: Option<&[[f32; 4]]>,
    ) -> Vec<[f32; 4]> {
        let mut sheet = base.map_or_else(
            || vec![[0.0; 4]; self.size as usize * self.size as usize],
            <[[f32; 4]]>::to_vec,
        );
        let sides = stamps
            .iter()
            .flat_map(|(placement, design, mirrored)| {
                std::iter::once((*placement, *design, false))
                    .chain(mirrored.then_some((*placement, *design, true)))
            })
            .collect::<Vec<_>>();
        if sides.is_empty() || self.texels.is_empty() {
            return sheet;
        }
        let threads = std::thread::available_parallelism().map_or(4, |count| count.get());
        // Each one measures its own way over the skin first.
        let projectors = std::thread::scope(|scope| {
            let workers = sides
                .chunks(sides.len().div_ceil(threads))
                .map(|sides| {
                    scope.spawn(|| {
                        sides
                            .iter()
                            .map(|(placement, design, mirrored)| {
                                Projector::new(placement, design, *mirrored, &self.surface)
                            })
                            .collect::<Vec<_>>()
                    })
                })
                .collect::<Vec<_>>();
            workers
                .into_iter()
                .flat_map(|worker| worker.join().unwrap_or_default())
                .collect::<Vec<_>>()
        });
        let chunk = self.texels.len().div_ceil(threads);
        let sheet_now = &sheet;
        let inked = std::thread::scope(|scope| {
            let workers = (0..self.texels.len())
                .step_by(chunk)
                .map(|start| {
                    let projectors = &projectors;
                    scope.spawn(move || {
                        let end = (start + chunk).min(self.texels.len());
                        let mut out = Vec::new();
                        for index in start..end {
                            let mut colour = sheet_now[self.texels[index] as usize];
                            let mut touched = false;
                            for projector in projectors {
                                if let Some(ink) = projector.ink(
                                    self.positions[index],
                                    self.normals[index],
                                    self.spans[index],
                                    self.triangles[index],
                                ) {
                                    colour = over(ink, colour);
                                    touched = true;
                                }
                            }
                            if touched {
                                out.push((self.texels[index], colour));
                            }
                        }
                        out
                    })
                })
                .collect::<Vec<_>>();
            workers
                .into_iter()
                .flat_map(|worker| worker.join().unwrap_or_default())
                .collect::<Vec<_>>()
        });
        for (texel, colour) in inked {
            sheet[texel as usize] = colour;
        }
        for (empty, source) in &self.bleed {
            sheet[*empty as usize] = sheet[self.texels[*source as usize] as usize];
        }
        sheet
    }
}

fn over(top: [f32; 4], under: [f32; 4]) -> [f32; 4] {
    std::array::from_fn(|slot| top[slot] + under[slot] * (1.0 - top[3]))
}

/// The sheet as the RGBA picture the game's DDS holds. With `keep_colours` off it has
/// the game's own one ink colour, and only the shape comes from the designs.
pub(super) fn sheet_to_rgba8(sheet: &[[f32; 4]], keep_colours: bool) -> Vec<u8> {
    sheet
        .iter()
        .flat_map(|pixel| {
            let alpha = pixel[3].clamp(0.0, 1.0);
            let rgb = if keep_colours && alpha > 1.0 / 512.0 {
                [0, 1, 2].map(|slot| (pixel[slot] / alpha * 255.0).round().clamp(0.0, 255.0) as u8)
            } else {
                GAME_INK_RGB
            };
            [rgb[0], rgb[1], rgb[2], (alpha * 255.0).round() as u8]
        })
        .collect()
}

/// A straight-alpha picture as a premultiplied sheet of `size`, to draw over.
pub(super) fn sheet_from_rgba8(rgba: &[u8], width: u32, height: u32, size: u32) -> Vec<[f32; 4]> {
    let pixels = super::cdmw_pbr_paint::resize_rgba8_bilinear(rgba, width, height, size, size);
    pixels
        .chunks_exact(4)
        .map(|pixel| {
            let alpha = pixel[3] as f32 / 255.0;
            [
                pixel[0] as f32 / 255.0 * alpha,
                pixel[1] as f32 / 255.0 * alpha,
                pixel[2] as f32 / 255.0 * alpha,
                alpha,
            ]
        })
        .collect()
}

/// For one part, where each texel of its skin texture reads the tattoo sheet.
#[derive(Clone, Debug)]
pub(super) struct SkinMap {
    pub submesh: u32,
    texels: Vec<u32>,
    sheet_uvs: Vec<[f32; 2]>,
}

impl SkinMap {
    pub fn build(part: &SkinPart, size: u32, flip_v: bool) -> Self {
        let mut owner = vec![NO_TEXEL; size as usize * size as usize];
        let mut texels = Vec::new();
        let mut sheet_uvs = Vec::new();
        for triangle in part.indices.chunks_exact(3) {
            let (Some(skin), Some(sheet)) = (
                corners(&part.skin_uvs, triangle),
                corners(&part.sheet_uvs, triangle),
            ) else {
                continue;
            };
            let skin = skin.map(|uv| [uv[0], if flip_v { 1.0 - uv[1] } else { uv[1] }]);
            let Some(covered) = triangle_texels(skin, size) else {
                continue;
            };
            covered.visit(|x, y, weights| {
                let texel = (y * size + x) as usize;
                if owner[texel] == NO_TEXEL {
                    owner[texel] = texels.len() as u32;
                    texels.push(texel as u32);
                    sheet_uvs.push(std::array::from_fn(|axis| {
                        (0..3).map(|slot| sheet[slot][axis] * weights[slot]).sum()
                    }));
                }
            });
        }
        for (empty, source) in spread_owners(&mut owner, size, 3, true) {
            texels.push(empty);
            sheet_uvs.push(sheet_uvs[source as usize]);
        }
        Self {
            submesh: part.submesh,
            texels,
            sheet_uvs,
        }
    }

    /// The part's skin with the sheet's ink over it, for the 3D view. `ink` replaces the
    /// sheet's colour, as the game's own tattoo colour does.
    pub fn tint_skin(
        &self,
        skin: &[u8],
        sheet: &[[f32; 4]],
        sheet_size: u32,
        ink: Option<[u8; 3]>,
    ) -> Vec<u8> {
        let mut out = skin.to_vec();
        let size = sheet_size as i64;
        for (texel, uv) in self.texels.iter().zip(&self.sheet_uvs) {
            let x = uv[0] * sheet_size as f32 - 0.5;
            let y = uv[1] * sheet_size as f32 - 0.5;
            let (x0, y0) = (x.floor(), y.floor());
            let (fx, fy) = (x - x0, y - y0);
            let mut colour = [0.0_f32; 4];
            for (dx, dy, weight) in [
                (0_i64, 0_i64, (1.0 - fx) * (1.0 - fy)),
                (1, 0, fx * (1.0 - fy)),
                (0, 1, (1.0 - fx) * fy),
                (1, 1, fx * fy),
            ] {
                let px = (x0 as i64 + dx).rem_euclid(size) as usize;
                let py = (y0 as i64 + dy).rem_euclid(size) as usize;
                let pixel = sheet[py * sheet_size as usize + px];
                for (slot, value) in colour.iter_mut().zip(pixel) {
                    *slot += value * weight;
                }
            }
            if colour[3] <= 0.0 {
                continue;
            }
            let at = *texel as usize * 4;
            for slot in 0..3 {
                let ink = ink.map_or(colour[slot] * 255.0, |rgb| rgb[slot] as f32 * colour[3]);
                out[at + slot] = (ink + out[at + slot] as f32 * (1.0 - colour[3]))
                    .round()
                    .clamp(0.0, 255.0) as u8;
            }
        }
        out
    }
}

/// The parts of a mesh the layout covers. `None` when the mesh no longer has the
/// vertices the game's file has: the tattoo UVs then name nothing.
pub(super) fn skin_parts(
    layout: &TattooLayout,
    submeshes: &[cdmw_formats::Submesh],
) -> Option<Arc<Vec<SkinPart>>> {
    layout
        .parts
        .iter()
        .map(|part| {
            let source = submeshes.get(part.submesh as usize)?;
            let count = part.sheet_uvs.len();
            (source.positions.len() == count
                && source.normals.len() == count
                && source.uvs.len() == count)
                .then(|| SkinPart {
                    submesh: part.submesh,
                    positions: source.positions.clone(),
                    normals: source.normals.clone(),
                    skin_uvs: source.uvs.clone(),
                    sheet_uvs: part.sheet_uvs.clone(),
                    indices: source.indices.clone(),
                })
        })
        .collect::<Option<Vec<_>>>()
        .map(Arc::new)
}
