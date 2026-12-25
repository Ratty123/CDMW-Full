#![forbid(unsafe_code)]

//! Tattoos: designs placed on a character's body in 3D and baked into the one tattoo
//! sheet the game reads. A placed design stays an object: it can be moved, turned,
//! resized or removed at any time, and the sheet is drawn again from the list.
//!
//! The baking itself is `cdmw_tattoo_bake`; the project file is `cdmw_tattoo_project`.

use super::*;
use crate::cdmw_pbr_paint::{decode_png_rgba8, resize_rgba8_bilinear};
use crate::cdmw_tattoo_bake::{
    DesignImage, LimbWrap, Placement, SheetMap, SkinMap, SkinPart, SurfaceHit, TattooKind,
    TattooLayout, find_limb, laid_over_curve, nearest_on_skin, nearest_on_triangle, parse_layout,
    raycast_skin, sheet_from_rgba8, sheet_to_rgba8, skin_parts, smooth_normal, stays_there,
};
use crate::cdmw_tattoo_surface::SkinSurface;
use cdmw_render_wgpu::tile_upload::DirtyTilePixelRect;
use cdmw_texture::{TextureRole, decode_dds_rgba8};
use std::path::Path;
use std::time::Duration;

/// The folder this tool owns in the session folder. CDMW writes `layout.bin` there; the
/// editor writes the kept project and the sheets it hands to CDMW.
pub(super) const TATTOO_DIR: &str = "tattoo";
pub(super) const LAYOUT_FILE: &str = "layout.bin";
pub(super) const KEPT_PROJECT_FILE: &str = "project.json";
/// The size every game body sheet we know has at most.
const SHEET_SIZE: u32 = 2048;
/// Drawn while a design is being dragged, so the view follows the pointer.
const DRAG_SIZE: u32 = 1024;
const DRAG_SYNC_INTERVAL: Duration = Duration::from_millis(40);
/// How long after the last change the view is drawn at the sheet's full size.
const SETTLE_DELAY: Duration = Duration::from_millis(220);
/// How the game's tattoo colour is shown in the view. The barbershop's colour decides it
/// in game.
const SHOWN_INK_RGB: [u8; 3] = [34, 32, 38];
/// The barbershop's picture of a tattoo: pale ink on nothing, with room around it.
const ICON_SIZE: u32 = 256;
const ICON_ROOM: f32 = 0.68;
const ICON_INK_RGB: [u8; 3] = [216, 217, 218];
const DEFAULT_WIDTH: f32 = 0.12;
const MIN_WIDTH: f32 = 0.005;
const MAX_WIDTH: f32 = 1.5;
const MAX_DESIGNS: usize = 64;
const MAX_TATTOOS: usize = 256;
const MAX_UNDO: usize = 200;

/// The files this tool writes in its folder.
pub(crate) fn is_tattoo_file(name: &str) -> bool {
    name == LAYOUT_FILE
        || name == KEPT_PROJECT_FILE
        || name == "project.json.tmp"
        || name
            .strip_prefix("sheet-")
            .or_else(|| name.strip_prefix("icon-"))
            .or_else(|| name.strip_prefix("design-"))
            .and_then(|rest| rest.strip_suffix(".png"))
            .is_some_and(|number| {
                !number.is_empty()
                    && number.len() <= 9
                    && number.bytes().all(|b| b.is_ascii_digit())
            })
}

/// A picture the user can place, kept as the PNG it is saved with.
#[derive(Clone)]
pub(super) struct TattooDesign {
    pub id: u64,
    pub name: String,
    pub png: Arc<Vec<u8>>,
    /// Light pixels are see-through: a drawing on white paper.
    pub paper: bool,
    pub image: Arc<DesignImage>,
    pub thumbnail: Option<egui::TextureHandle>,
    /// Taken off the list. Its picture stays for the tattoos Undo can bring back.
    pub removed: bool,
}

impl TattooDesign {
    pub fn new(id: u64, name: String, png: Vec<u8>, paper: Option<bool>) -> Result<Self, String> {
        let (width, height, rgba) = decode_png_rgba8(&png)?;
        let opaque = DesignImage::is_opaque(&rgba);
        let paper = paper.unwrap_or(opaque);
        Ok(Self {
            id,
            name,
            image: Arc::new(DesignImage::new(width, height, &rgba, paper)?),
            png: Arc::new(png),
            paper,
            thumbnail: None,
            removed: false,
        })
    }
}

/// One design placed on the body.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct Tattoo {
    pub id: u64,
    pub design: u64,
    pub placement: Placement,
    /// Also drawn mirrored on the other side of the body.
    pub mirror: bool,
    pub visible: bool,
}

/// A finished sheet the user starts from, under everything placed.
#[derive(Clone)]
pub(super) struct BaseSheet {
    pub name: String,
    pub png: Arc<Vec<u8>>,
    pub width: u32,
    pub height: u32,
    pub rgba: Arc<Vec<u8>>,
}

/// The body as it stands, with the maps for one drawing size.
struct DetailMaps {
    size: u32,
    sheet: SheetMap,
    skins: Vec<(SkinMap, Vec<u8>)>,
    base: Option<Vec<[f32; 4]>>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum DragKind {
    Move { grab: [f32; 2] },
    Resize { distance: f32, width: f32 },
    Turn { bearing: f32, angle: f32 },
}

#[derive(Clone, Debug)]
struct TattooDrag {
    kind: DragKind,
    /// The mirrored copy was grabbed: the pointer moves the other side.
    mirrored: bool,
    before: Vec<Tattoo>,
}

/// Settings a newly placed design gets, which are the last ones used.
#[derive(Clone, Copy, Debug, PartialEq)]
struct NewTattoo {
    width: f32,
    opacity: f32,
    mirror: bool,
    wrap: bool,
}

pub(super) struct TattooView {
    layout: Option<Arc<TattooLayout>>,
    layout_checked: bool,
    /// Set while the tool is on: the body the designs lie on.
    skin: Option<Arc<Vec<SkinPart>>>,
    /// Set while both arms are left out of the view.
    arms: Option<arms::HiddenArms>,
    /// The pointer places and moves designs.
    active: bool,
    pub browsing_saved_active: bool,
    placing: bool,
    pub designs: Vec<TattooDesign>,
    pub tattoos: Vec<Tattoo>,
    pub base: Option<BaseSheet>,
    pub keep_colours: bool,
    picked: Option<u64>,
    selected: Option<u64>,
    fresh: NewTattoo,
    next_id: u64,
    undo: Vec<Vec<Tattoo>>,
    redo: Vec<Vec<Tattoo>>,
    /// The slider being dragged, so one drag is one undo step.
    change_key: Option<(u64, &'static str)>,
    drag: Option<TattooDrag>,
    coarse: Option<DetailMaps>,
    fine: Option<DetailMaps>,
    slots: HashMap<u32, (usize, u32)>,
    /// The sheet as the tab shows it.
    picture: Option<picture::SheetPicture>,
    preview_dirty: bool,
    settle_at: Option<Instant>,
    last_sync: Option<Instant>,
    /// Counts every change; compared with the saved ones below.
    revision: u64,
    kept_revision: u64,
    saved_revision: u64,
    reported: Option<(usize, bool)>,
    sheets_written: u32,
    message: String,
}

impl Default for TattooView {
    fn default() -> Self {
        Self {
            layout: None,
            layout_checked: false,
            skin: None,
            arms: None,
            active: false,
            browsing_saved_active: false,
            placing: false,
            designs: Vec::new(),
            tattoos: Vec::new(),
            base: None,
            keep_colours: false,
            picked: None,
            selected: None,
            fresh: NewTattoo {
                width: DEFAULT_WIDTH,
                opacity: 1.0,
                mirror: false,
                wrap: false,
            },
            next_id: 1,
            undo: Vec::new(),
            redo: Vec::new(),
            change_key: None,
            drag: None,
            coarse: None,
            fine: None,
            slots: HashMap::new(),
            picture: None,
            preview_dirty: false,
            settle_at: None,
            last_sync: None,
            revision: 0,
            kept_revision: 0,
            saved_revision: 0,
            reported: None,
            sheets_written: 0,
            message: String::new(),
        }
    }
}

/// Where a design's top points on skin that faces `normal`: up, or `level_up` where the skin
/// lies level.
fn level_or_up(normal: Vec3, level_up: Vec3) -> Vec3 {
    if normal.y.abs() > 0.85 {
        level_up
    } else {
        Vec3::Y
    }
}

impl TattooView {
    /// Whether this session's mesh is a body or head the game draws tattoos on, once
    /// `cdmw_tattoo_layout` has looked.
    pub fn fits_this_mesh(&self) -> bool {
        self.layout.is_some()
    }

    pub fn is_active(&self) -> bool {
        self.active && self.skin.is_some()
    }

    pub fn is_on(&self) -> bool {
        self.skin.is_some()
    }

    pub fn gesture_active(&self) -> bool {
        self.drag.is_some()
    }

    /// The history Undo works on while the pointer places tattoos.
    pub fn active_history_counts(&self) -> Option<(u64, u64)> {
        self.is_active()
            .then_some((self.undo.len() as u64, self.redo.len() as u64))
    }

    pub fn kind(&self) -> Option<TattooKind> {
        self.layout.as_ref().map(|layout| layout.kind)
    }

    pub fn deadline(&self) -> Option<Instant> {
        self.settle_at
    }

    fn take_id(&mut self) -> u64 {
        let id = self.next_id;
        self.next_id += 1;
        id
    }

    fn design(&self, id: u64) -> Option<&TattooDesign> {
        self.designs.iter().find(|design| design.id == id)
    }

    fn selected_index(&self) -> Option<usize> {
        let id = self.selected?;
        self.tattoos.iter().position(|tattoo| tattoo.id == id)
    }

    fn touched(&mut self) {
        self.revision += 1;
        self.preview_dirty = true;
    }

    fn push_undo(&mut self, before: Vec<Tattoo>) {
        self.undo.push(before);
        if self.undo.len() > MAX_UNDO {
            self.undo.remove(0);
        }
        self.redo.clear();
    }

    /// Change the list of placed designs as one undo step. Changes under the same `key`
    /// join the step before, until the pointer is released.
    fn change(&mut self, key: Option<(u64, &'static str)>, edit: impl FnOnce(&mut Vec<Tattoo>)) {
        let before = self.tattoos.clone();
        edit(&mut self.tattoos);
        if before == self.tattoos {
            return;
        }
        // Working on with what Undo brought back keeps its design.
        for design in &mut self.designs {
            design.removed &= before.iter().all(|tattoo| tattoo.design != design.id);
        }
        if key.is_none() || self.change_key != key {
            self.push_undo(before);
        } else {
            self.redo.clear();
        }
        self.change_key = key;
        self.touched();
    }

    fn step_history(&mut self, forward: bool) -> bool {
        let (from, to) = if forward {
            (&mut self.redo, &mut self.undo)
        } else {
            (&mut self.undo, &mut self.redo)
        };
        let Some(tattoos) = from.pop() else {
            return false;
        };
        to.push(std::mem::replace(&mut self.tattoos, tattoos));
        self.change_key = None;
        self.touched();
        true
    }

    fn add_design(
        &mut self,
        name: String,
        png: Vec<u8>,
        paper: Option<bool>,
    ) -> Result<u64, String> {
        if self.listed_designs().count() >= MAX_DESIGNS {
            return Err(format!("A project holds at most {MAX_DESIGNS} designs."));
        }
        let id = self.take_id();
        self.designs.push(TattooDesign::new(id, name, png, paper)?);
        self.picked = Some(id);
        self.revision += 1;
        Ok(id)
    }

    fn set_paper(&mut self, id: u64, paper: bool) {
        if let Some(design) = self.designs.iter_mut().find(|design| design.id == id)
            && design.paper != paper
            && let Ok(mut changed) = TattooDesign::new(
                id,
                design.name.clone(),
                design.png.as_ref().clone(),
                Some(paper),
            )
        {
            changed.thumbnail = None;
            *design = changed;
            self.touched();
        }
    }

    /// The designs the user has: a removed one is back while Undo shows tattoos made with it.
    pub(super) fn listed_designs(&self) -> impl Iterator<Item = &TattooDesign> {
        self.designs.iter().filter(|design| {
            !design.removed || self.tattoos.iter().any(|tattoo| tattoo.design == design.id)
        })
    }

    fn remove_design(&mut self, id: u64) {
        self.change(None, |tattoos| tattoos.retain(|tattoo| tattoo.design != id));
        // Undo can bring the placed copies back, so the picture itself stays for them.
        if let Some(design) = self.designs.iter_mut().find(|design| design.id == id) {
            design.removed = true;
        }
        if !self
            .undo
            .iter()
            .chain(&self.redo)
            .flatten()
            .any(|tattoo| tattoo.design == id)
        {
            self.designs.retain(|design| design.id != id);
            self.revision += 1;
        }
        if self.picked == Some(id) {
            self.picked = None;
            self.placing = false;
        }
    }

    fn sources<'a>(
        designs: &'a [TattooDesign],
        tattoos: &'a [Tattoo],
    ) -> Vec<(&'a Placement, &'a DesignImage, bool)> {
        tattoos
            .iter()
            .filter(|tattoo| tattoo.visible)
            .filter_map(|tattoo| {
                let design = designs.iter().find(|design| design.id == tattoo.design)?;
                Some((&tattoo.placement, design.image.as_ref(), tattoo.mirror))
            })
            .collect()
    }

    /// The whole sheet, as the picture the game file holds.
    fn sheet_rgba8(&self, size: u32) -> Option<Vec<u8>> {
        let skin = self.skin.as_ref()?;
        let kept = self.fine.as_ref().filter(|maps| maps.size == size);
        let built;
        let map = match kept {
            Some(maps) => &maps.sheet,
            None => {
                built = SheetMap::build(skin, size);
                &built
            }
        };
        let base = self
            .base
            .as_ref()
            .map(|base| sheet_from_rgba8(&base.rgba, base.width, base.height, size));
        let sheet = map.draw(
            &Self::sources(&self.designs, &self.tattoos),
            base.as_deref(),
        );
        Some(sheet_to_rgba8(&sheet, self.keep_colours))
    }

    fn placement_at(&self, hit: SurfaceHit, width: f32, wrap: bool, level_up: Vec3) -> Placement {
        let skin = self.skin.as_deref().map_or(&[][..], Vec::as_slice);
        let normal = smooth_normal(skin, hit, (width * 0.25).clamp(0.01, 0.06));
        let up = level_or_up(normal, level_up);
        Placement {
            center: hit.position,
            normal,
            up,
            width,
            angle: 0.0,
            opacity: 1.0,
            flip: false,
            wrap: wrap
                .then(|| find_limb(skin, hit.position, normal))
                .flatten(),
            depth: 1.0,
            stay_on_part: true,
        }
    }

    /// The barbershop picture for this project: its largest design, in the game's icon look.
    fn icon_rgba8(&self) -> Option<Vec<u8>> {
        let largest = self
            .tattoos
            .iter()
            .filter(|tattoo| tattoo.visible)
            .max_by(|a, b| a.placement.width.total_cmp(&b.placement.width))?;
        let image = &self.design(largest.design)?.image;
        let longest = image.width.max(image.height) as f32;
        let fit = ICON_SIZE as f32 * ICON_ROOM / longest;
        let mut pixels = Vec::with_capacity((ICON_SIZE * ICON_SIZE * 4) as usize);
        for y in 0..ICON_SIZE {
            for x in 0..ICON_SIZE {
                let from_middle = |at: u32, length: u32| {
                    (at as f32 + 0.5 - ICON_SIZE as f32 * 0.5) / (length as f32 * fit) + 0.5
                };
                let (u, v) = (from_middle(x, image.width), from_middle(y, image.height));
                let inside = (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v);
                let ink = if inside {
                    image.sample(u, v, 1.0 / fit)[3]
                } else {
                    0.0
                };
                pixels.extend(ICON_INK_RGB);
                pixels.push((ink.clamp(0.0, 1.0) * 255.0).round() as u8);
            }
        }
        Some(pixels)
    }

    /// Put a placed design's middle on another point, turned with the skin.
    fn move_placement(&self, placement: &mut Placement, hit: SurfaceHit) {
        let skin = self.skin.as_deref().map_or(&[][..], Vec::as_slice);
        let normal = smooth_normal(skin, hit, (placement.width * 0.25).clamp(0.01, 0.06));
        let turn = glam::Quat::from_rotation_arc(placement.normal, normal);
        placement.up = (turn * placement.up).normalize_or(placement.up);
        placement.normal = normal;
        placement.center = hit.position;
        if placement.wrap.is_some() {
            placement.wrap = find_limb(skin, hit.position, normal);
        }
    }

    /// The skin point nearest to `point`, for a place given by numbers.
    fn nearest_skin(&self, point: Vec3) -> Option<SurfaceHit> {
        nearest_on_skin(self.skin.as_deref()?, point)
    }

    /// How the skin hangs together, from the maps when there are any.
    fn surface(&self) -> Arc<SkinSurface> {
        self.fine
            .as_ref()
            .or(self.coarse.as_ref())
            .map(|maps| maps.sheet.surface.clone())
            .unwrap_or_else(|| {
                Arc::new(SkinSurface::build(
                    self.skin.as_deref().map_or(&[][..], Vec::as_slice),
                ))
            })
    }

    /// The topmost placed design under a point of the skin, and whether it is its
    /// mirrored copy.
    fn tattoo_at(&self, hit: SurfaceHit) -> Option<(u64, bool)> {
        let surface = self.surface();
        self.tattoos
            .iter()
            .rev()
            .filter(|t| t.visible)
            .find_map(|tattoo| {
                let design = self.design(tattoo.design)?;
                [false, true]
                    .into_iter()
                    .filter(|mirrored| !mirrored || tattoo.mirror)
                    .find(|&mirrored| {
                        let point = mirror_hit(hit, mirrored);
                        covers(&tattoo.placement, &design.image, point)
                            && stays_there(
                                &surface,
                                &tattoo.placement,
                                &design.image,
                                mirrored,
                                hit,
                            )
                    })
                    .map(|mirrored| (tattoo.id, mirrored))
            })
    }

    /// Take the lists a project file holds, laid onto this body.
    pub(super) fn install_project(
        &mut self,
        designs: Vec<TattooDesign>,
        mut tattoos: Vec<Tattoo>,
        base: Option<BaseSheet>,
        keep_colours: bool,
    ) {
        for tattoo in &mut tattoos {
            // A project made on another character lands on this one's skin.
            if let Some(hit) = self.nearest_skin(tattoo.placement.center)
                && hit.distance > 0.012
            {
                self.move_placement(&mut tattoo.placement, hit);
            }
        }
        self.next_id = designs
            .iter()
            .map(|design| design.id)
            .chain(tattoos.iter().map(|tattoo| tattoo.id))
            .max()
            .unwrap_or(0)
            + 1;
        self.picked = designs.first().map(|design| design.id);
        self.designs = designs;
        self.tattoos = tattoos;
        self.base = base;
        self.keep_colours = keep_colours;
        self.selected = None;
        self.placing = false;
        self.undo.clear();
        self.redo.clear();
        self.change_key = None;
        self.drop_base_maps();
        self.touched();
    }

    fn drop_base_maps(&mut self) {
        let base = self.base.clone();
        for maps in [&mut self.coarse, &mut self.fine].into_iter().flatten() {
            maps.base = base
                .as_ref()
                .map(|base| sheet_from_rgba8(&base.rgba, base.width, base.height, maps.size));
        }
    }
}

/// The hit as the other side of the body has it.
fn mirror_hit(hit: SurfaceHit, mirrored: bool) -> SurfaceHit {
    if !mirrored {
        return hit;
    }
    let across = |v: Vec3| Vec3::new(-v.x, v.y, v.z);
    SurfaceHit {
        position: across(hit.position),
        normal: across(hit.normal),
        distance: hit.distance,
    }
}

/// Where a point of the skin lies on a design, from -1 to 1 across and up.
fn local_point(placement: &Placement, image: &DesignImage, position: Vec3) -> Option<[f32; 2]> {
    let (right, up) = placement.frame();
    let offset = position - placement.center;
    let half_width = placement.width * 0.5;
    let half_height = image.height_for(half_width);
    let flat = if let Some(limb) = placement.wrap {
        let from_axis = position - limb.point;
        let along = from_axis.dot(limb.axis);
        let radial = from_axis - limb.axis * along;
        if radial.length() > limb.radius * 2.2 {
            return None;
        }
        let side = limb.axis.cross(placement.normal);
        side * radial.dot(side).atan2(radial.dot(placement.normal)) * limb.radius
            + limb.axis * along
    } else {
        if offset.dot(placement.normal).abs() > half_width.max(half_height) * placement.depth {
            return None;
        }
        laid_over_curve(offset, placement.normal)
    };
    Some([flat.dot(right) / half_width, flat.dot(up) / half_height])
}

fn covers(placement: &Placement, image: &DesignImage, hit: SurfaceHit) -> bool {
    (placement.wrap.is_some() || hit.normal.dot(placement.normal) > 0.0)
        && local_point(placement, image, hit.position)
            .is_some_and(|[x, y]| x.abs() <= 1.0 && y.abs() <= 1.0)
}

/// The design's border in 3D, just off the skin, for its outline in the view.
fn border_points(placement: &Placement, image: &DesignImage, mirrored: bool) -> Vec<Vec3> {
    const STEPS: usize = 12;
    let (right, up) = placement.frame();
    let half_width = placement.width * 0.5;
    let half_height = image.height_for(half_width);
    let around = [
        [-1.0, 1.0],
        [1.0, 1.0],
        [1.0, -1.0],
        [-1.0, -1.0],
        [-1.0, 1.0_f32],
    ];
    let mut points = Vec::with_capacity(STEPS * 4 + 1);
    for side in around.windows(2) {
        for step in 0..STEPS {
            let part = step as f32 / STEPS as f32;
            let x = side[0][0] + (side[1][0] - side[0][0]) * part;
            let y = side[0][1] + (side[1][1] - side[0][1]) * part;
            let flat = right * x * half_width + up * y * half_height;
            let point = if let Some(LimbWrap {
                point,
                axis,
                radius,
            }) = placement.wrap
            {
                let side = axis.cross(placement.normal);
                let (sin, cos) = (flat.dot(side) / radius)
                    .clamp(-std::f32::consts::PI, std::f32::consts::PI)
                    .sin_cos();
                let along = (placement.center - point).dot(axis) + flat.dot(axis);
                point + axis * along + (placement.normal * cos + side * sin) * radius * 1.05
            } else {
                placement.center + flat + placement.normal * 0.004
            };
            points.push(if mirrored {
                Vec3::new(-point.x, point.y, point.z)
            } else {
                point
            });
        }
    }
    if let Some(first) = points.first().copied() {
        points.push(first);
    }
    points
}

pub(super) fn encode_png_rgba8(width: u32, height: u32, rgba: &[u8]) -> Result<Vec<u8>, String> {
    let mut bytes = Vec::new();
    let mut encoder = png::Encoder::new(&mut bytes, width, height);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(png::Compression::Fast);
    encoder
        .write_header()
        .and_then(|mut writer| writer.write_image_data(rgba))
        .map_err(|error| error.to_string())?;
    Ok(bytes)
}

/// A PNG, or a game DDS turned into one.
fn read_picture(path: &Path) -> Result<Vec<u8>, String> {
    let size = fs::metadata(path).map_err(|error| error.to_string())?.len();
    if size > 256 * 1024 * 1024 {
        return Err("the file is too large for a picture".to_owned());
    }
    let bytes = fs::read(path).map_err(|error| error.to_string())?;
    if bytes.starts_with(b"DDS ") {
        let decoded =
            decode_dds_rgba8(&bytes, TextureRole::BaseColor).map_err(|error| error.to_string())?;
        return encode_png_rgba8(decoded.width, decoded.height, &decoded.pixels);
    }
    Ok(bytes)
}

fn file_name(path: &Path) -> String {
    path.file_name()
        .map_or_else(String::new, |name| name.to_string_lossy().into_owned())
}

/// The part's skin colour at `size`: its texture, or what its layers combine to.
fn skin_colour(app: &LabApplication, submesh: u32, size: u32) -> (Vec<u8>, bool) {
    let lod = app.active_lod_index;
    let direct = super::cdmw_pbr_paint::find_texture_for_role(
        &app.cdmw_texture_resources,
        TextureRole::BaseColor,
        lod,
        submesh,
    )
    .and_then(|texture| decode_dds_rgba8(&texture.bytes, TextureRole::BaseColor).ok())
    .map(|texture| {
        resize_rgba8_bilinear(&texture.pixels, texture.width, texture.height, size, size)
    });
    let layers = app
        .cdmw_material_layers
        .iter()
        .find(|set| set.lod_index == lod && set.material_index == submesh);
    let colour = match layers {
        Some(set) => {
            super::cdmw_pbr_paint_layers::bake_material_layer_set_to_pbr(
                set,
                direct.as_deref(),
                None,
                None,
                size,
                size,
                false,
            )
            .albedo_rgba
        }
        None => {
            direct.unwrap_or_else(|| [196, 160, 140, 255].repeat(size as usize * size as usize))
        }
    };
    (colour, layers.is_some())
}

impl LabApplication {
    /// The tattoo layout CDMW wrote for this session, read once.
    pub(super) fn cdmw_tattoo_layout(&mut self) -> Option<Arc<TattooLayout>> {
        if !self.cdmw_tattoo.layout_checked {
            self.cdmw_tattoo.layout_checked = true;
            let root = self
                .cdmw_bridge
                .as_ref()
                .map(|bridge| bridge.session_root().to_path_buf());
            if let Some(root) = root
                && let Ok(bytes) = fs::read(root.join(TATTOO_DIR).join(LAYOUT_FILE))
            {
                match parse_layout(&bytes) {
                    Ok(layout) => self.cdmw_tattoo.layout = Some(Arc::new(layout)),
                    Err(error) => {
                        self.cdmw_tattoo.message =
                            format!("Tattoos are off: {}", crate::localization::tr(error));
                    }
                }
            }
        }
        self.cdmw_tattoo.layout.clone()
    }

    fn current_skin(&mut self) -> Result<Arc<Vec<SkinPart>>, String> {
        let layout = self
            .cdmw_tattoo_layout()
            .ok_or_else(|| "Open a character's body or head to use Tattoos.".to_owned())?;
        if self.active_lod_index != 0 {
            return Err("Switch to LOD 0 to place tattoos.".to_owned());
        }
        self.document
            .as_ref()
            .and_then(|document| document.lods.first())
            .and_then(|lod| skin_parts(&layout, &lod.submeshes))
            .ok_or_else(|| {
                "This body's vertices were added or removed, so the game's tattoo layout no longer fits it. Undo that edit to place tattoos."
                    .to_owned()
            })
    }

    /// Turn Tattoos on, or point the mouse at it again.
    pub(super) fn start_cdmw_tattoos(&mut self) -> Result<(), String> {
        if self.cdmw_pbr_paint.session.is_some() {
            return Err("End 3D PBR Paint before you use Tattoos.".to_owned());
        }
        if !self.cdmw_tattoo.is_on() {
            let skin = self.current_skin()?;
            self.cdmw_tattoo.skin = Some(skin);
            self.cdmw_tattoo.preview_dirty = true;
            self.show_body_as_the_game_does();
            self.show_ink();
            self.restore_kept_tattoos();
        }
        self.cancel_active_gesture("Tattoos opened");
        self.cdmw_tattoo.active = true;
        self.say_next_tattoo_step();
        Ok(())
    }

    /// What the mouse does now, or what is missing before it can place something.
    fn say_next_tattoo_step(&mut self) {
        self.tattoo_say(if self.cdmw_tattoo.listed_designs().next().is_none() {
            "Tattoos are on. Add a design to start."
        } else if self.cdmw_tattoo.placing {
            "Tattoos are on. Click the body to place the chosen design."
        } else {
            "Tattoos are on. Choose a design to place it."
        });
    }

    /// Take a design off the list, and the tattoos placed with it off the body.
    fn remove_tattoo_design(&mut self, id: u64) {
        let Some(name) = self.cdmw_tattoo.design(id).map(|found| found.name.clone()) else {
            return;
        };
        let before = self.cdmw_tattoo.tattoos.len();
        self.cdmw_tattoo.remove_design(id);
        match before - self.cdmw_tattoo.tattoos.len() {
            0 => self.say_next_tattoo_step(),
            1 => self.tattoo_say(format!(
                "Removed {name} and the tattoo placed with it. Undo brings both back."
            )),
            placed => self.tattoo_say(format!(
                "Removed {name} and the {placed} tattoos placed with it. Undo brings them back."
            )),
        }
    }

    /// The game shows its models mirrored from how their files read. While Tattoos is on
    /// this view does too, so writing on the skin reads the way it will in the game.
    fn show_body_as_the_game_does(&mut self) {
        self.camera.set_mirrored(self.cdmw_tattoo.is_on());
    }

    /// Ink is part of the skin's texture, so a view without textures would show nothing of it.
    fn show_ink(&mut self) {
        let shows_ink = matches!(
            self.view_mode,
            ViewMode::TexturedSolid | ViewMode::GameOutdoor | ViewMode::BaseColor
        );
        if !shows_ink && self.cdmw_textured_mode_available {
            self.view_mode = ViewMode::TexturedSolid;
        }
    }

    /// Give the pointer back to the other tools; the tattoos stay in view.
    pub(super) fn disarm_cdmw_tattoos(&mut self) {
        self.cancel_tattoo_drag();
        self.cdmw_tattoo.active = false;
        self.cdmw_tattoo.placing = false;
    }

    /// Turn Tattoos off and show the body's own skin again. What was placed is kept.
    pub(super) fn end_cdmw_tattoos(&mut self) {
        if !self.cdmw_tattoo.is_on() {
            return;
        }
        self.disarm_cdmw_tattoos();
        self.keep_tattoos();
        let _ = self.show_tattoo_arms(true);
        self.cdmw_tattoo.skin = None;
        self.show_body_as_the_game_does();
        self.cdmw_tattoo.coarse = None;
        self.cdmw_tattoo.fine = None;
        self.cdmw_tattoo.slots.clear();
        self.cdmw_tattoo.picture = None;
        self.cdmw_tattoo.settle_at = None;
        self.cdmw_tattoo.preview_dirty = false;
        self.cdmw_configured_materials_sig = None;
        if let Some(mut renderer) = self.renderer.take() {
            let _ = renderer.clear_material_layers_bypass();
            let _ = self.configure_renderer_scene(&mut renderer);
            self.renderer = Some(renderer);
        }
        self.tattoo_say("Tattoos are off. Everything you placed is kept.");
    }

    fn tattoo_say(&mut self, message: impl Into<String>) {
        self.cdmw_tattoo.message = message.into();
        self.status = self.cdmw_tattoo.message.clone();
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    /// The body or its textures were loaded again: fit the maps to them.
    pub(super) fn refresh_cdmw_tattoos(&mut self, textures_changed: bool) {
        if !self.cdmw_tattoo.is_on() {
            return;
        }
        match self.current_skin() {
            Ok(skin) => {
                let same = self.cdmw_tattoo.skin.as_deref() == Some(skin.as_ref());
                if same && !textures_changed {
                    return;
                }
                self.cdmw_tattoo.skin = Some(skin);
                self.cdmw_tattoo.picture = None;
                self.cdmw_tattoo.coarse = None;
                self.cdmw_tattoo.fine = None;
                self.cdmw_tattoo.slots.clear();
                self.cdmw_tattoo.preview_dirty = true;
                self.refresh_tattoo_arms();
            }
            Err(message) => {
                self.end_cdmw_tattoos();
                self.tattoo_say(message);
            }
        }
    }

    /// A new renderer holds none of the tattooed skin textures.
    pub(super) fn forget_cdmw_tattoo_slots(&mut self) {
        self.cdmw_tattoo.slots.clear();
        self.cdmw_tattoo.preview_dirty |= self.cdmw_tattoo.is_on();
    }

    fn build_tattoo_maps(&mut self, size: u32) -> Option<DetailMaps> {
        let skin = self.cdmw_tattoo.skin.clone()?;
        let lod = self.active_lod_index;
        let mut skins = Vec::with_capacity(skin.len());
        for part in skin.iter() {
            let flip_v = self
                .renderer
                .as_ref()
                .is_some_and(|renderer| renderer.material_flips_v(lod, part.submesh));
            let (colour, layered) = skin_colour(self, part.submesh, size);
            if layered && let Some(renderer) = &mut self.renderer {
                let _ = renderer.set_material_layers_bypass(lod, part.submesh, true);
            }
            skins.push((SkinMap::build(part, size, flip_v), colour));
        }
        let base = self
            .cdmw_tattoo
            .base
            .as_ref()
            .map(|base| sheet_from_rgba8(&base.rgba, base.width, base.height, size));
        Some(DetailMaps {
            size,
            sheet: SheetMap::build(&skin, size),
            skins,
            base,
        })
    }

    /// Draw the tattooed skin into the 3D view.
    fn sync_tattoo_preview(&mut self, fine: bool) {
        self.cdmw_tattoo.preview_dirty = false;
        self.cdmw_tattoo.last_sync = Some(Instant::now());
        self.cdmw_tattoo.settle_at = (!fine).then(|| Instant::now() + SETTLE_DELAY);
        let kept = if fine {
            self.cdmw_tattoo.fine.take()
        } else {
            self.cdmw_tattoo.coarse.take()
        };
        let size = if fine { SHEET_SIZE } else { DRAG_SIZE };
        let Some(maps) = kept.or_else(|| self.build_tattoo_maps(size)) else {
            return;
        };
        let tattoos = &self.cdmw_tattoo;
        let sheet = maps.sheet.draw(
            &TattooView::sources(&tattoos.designs, &tattoos.tattoos),
            maps.base.as_deref(),
        );
        let ink = (!tattoos.keep_colours).then_some(SHOWN_INK_RGB);
        let sheet = &sheet;
        let (tinted, picture) = std::thread::scope(|scope| {
            let picture = scope.spawn(|| picture::small_ink(sheet, size, ink.is_none()));
            let workers = maps
                .skins
                .iter()
                .map(|(skin, colour)| {
                    scope.spawn(move || (skin.submesh, skin.tint_skin(colour, sheet, size, ink)))
                })
                .collect::<Vec<_>>();
            let tinted = workers
                .into_iter()
                .filter_map(|worker| worker.join().ok())
                .collect::<Vec<_>>();
            (tinted, picture.join().ok())
        });
        if let Some(picture) = picture {
            self.cdmw_tattoo
                .picture
                .get_or_insert_with(|| picture::SheetPicture::new(&self.egui_context, &maps.sheet))
                .set_ink(picture);
        }
        for (submesh, rgba8) in tinted {
            if let Err(error) = self.show_tattooed_skin(submesh, size, rgba8) {
                self.cdmw_tattoo.message =
                    format!("The 3D view could not show the tattoos: {error}");
            }
        }
        if fine {
            self.cdmw_tattoo.fine = Some(maps);
        } else {
            self.cdmw_tattoo.coarse = Some(maps);
        }
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    fn show_tattooed_skin(
        &mut self,
        submesh: u32,
        size: u32,
        rgba8: Vec<u8>,
    ) -> Result<(), String> {
        let lod = self.active_lod_index;
        let lod_count = self
            .document
            .as_ref()
            .map_or(1, |document| document.lods.len().max(1));
        let Some(renderer) = &mut self.renderer else {
            return Ok(());
        };
        if let Some((slot, held)) = self.cdmw_tattoo.slots.get(&submesh)
            && *held == size
        {
            let whole = DirtyTilePixelRect {
                x: 0,
                y: 0,
                width: size,
                height: size,
                rgba8,
            };
            return renderer
                .upload_material_texture_tiles(*slot, &[whole])
                .map(|_| ())
                .map_err(|error| error.to_string());
        }
        let slot = renderer
            .ensure_writable_rgba8_material_slot(
                lod,
                submesh,
                lod_count,
                TextureRole::BaseColor,
                size,
                size,
                &rgba8,
            )
            .map_err(|error| error.to_string())?;
        super::cdmw_pbr_paint::record_slot_sha(
            &mut self.cdmw_texture_sources,
            slot,
            format!("tattoo:{lod}:{submesh}"),
        );
        self.cdmw_tattoo.slots.insert(submesh, (slot, size));
        Ok(())
    }

    /// Draw what is still waiting to be drawn, at the sheet's full size.
    fn finish_tattoo_preview(&mut self) {
        if self.cdmw_tattoo.preview_dirty || self.cdmw_tattoo.settle_at.is_some() {
            self.sync_tattoo_preview(true);
        }
    }

    /// Draw what changed, and tell CDMW when there is unsaved work.
    pub(super) fn poll_cdmw_tattoos(&mut self) -> bool {
        self.show_body_as_the_game_does();
        if self.cdmw_tattoo.is_on() {
            let dragging = self.cdmw_tattoo.drag.is_some() || self.cdmw_tattoo.change_key.is_some();
            let now = Instant::now();
            if self.cdmw_tattoo.preview_dirty {
                let waited = self
                    .cdmw_tattoo
                    .last_sync
                    .is_none_or(|last| now.duration_since(last) >= DRAG_SYNC_INTERVAL);
                if waited {
                    self.sync_tattoo_preview(false);
                    return true;
                }
                self.cdmw_tattoo.settle_at = Some(now + DRAG_SYNC_INTERVAL);
            } else if self.cdmw_tattoo.settle_at.is_some_and(|at| at <= now) {
                if dragging {
                    self.cdmw_tattoo.settle_at = Some(now + SETTLE_DELAY);
                } else {
                    self.sync_tattoo_preview(true);
                    self.keep_tattoos();
                    return true;
                }
            }
        }
        self.report_tattoo_work();
        false
    }

    fn report_tattoo_work(&mut self) {
        let tattoos = &self.cdmw_tattoo;
        let now = (
            tattoos.tattoos.len(),
            tattoos.revision != tattoos.saved_revision && !tattoos.tattoos.is_empty(),
        );
        if tattoos.reported == Some(now) || (tattoos.reported.is_none() && now == (0, false)) {
            return;
        }
        self.cdmw_tattoo.reported = Some(now);
        if let Some(bridge) = &self.cdmw_bridge {
            let _ = bridge
                .publish_tattoo_event("tattoo_state", json!({"count": now.0, "unsaved": now.1}));
        }
    }

    fn tattoo_folder(&self) -> Option<PathBuf> {
        let folder = self.cdmw_bridge.as_ref()?.session_root().join(TATTOO_DIR);
        fs::create_dir_all(&folder).ok()?;
        Some(folder)
    }

    /// Keep the project in the session folder, for an editor that is started again.
    fn keep_tattoos(&mut self) {
        if self.cdmw_tattoo.kept_revision == self.cdmw_tattoo.revision {
            return;
        }
        let Some(folder) = self.tattoo_folder() else {
            return;
        };
        let written = self.cdmw_tattoo.project_json().and_then(|text| {
            let temporary = folder.join("project.json.tmp");
            fs::write(&temporary, text)
                .and_then(|()| fs::rename(&temporary, folder.join(KEPT_PROJECT_FILE)))
                .map_err(|error| error.to_string())
        });
        if written.is_ok() {
            self.cdmw_tattoo.kept_revision = self.cdmw_tattoo.revision;
        }
    }

    fn restore_kept_tattoos(&mut self) {
        if !self.cdmw_tattoo.designs.is_empty() || self.cdmw_tattoo.revision != 0 {
            return;
        }
        let Some(folder) = self.tattoo_folder() else {
            return;
        };
        if let Ok(text) = fs::read_to_string(folder.join(KEPT_PROJECT_FILE)) {
            let _ = self.cdmw_tattoo.read_project(&text);
        }
    }

    // ----- the pointer --------------------------------------------------------------

    fn skin_under(&self, rectangle: egui::Rect, point: Vec2) -> Option<SurfaceHit> {
        let (origin, direction, _) = self.camera.screen_ray(point, rectangle)?;
        raycast_skin(self.cdmw_tattoo.skin_in_view()?, origin, direction, false)
    }

    fn tattoo_on_screen(&self, rectangle: egui::Rect, center: Vec3) -> Option<[f32; 2]> {
        self.camera
            .project(center, rectangle)
            .map(|point| point.screen.to_array())
    }

    fn cancel_tattoo_drag(&mut self) -> bool {
        let Some(drag) = self.cdmw_tattoo.drag.take() else {
            return false;
        };
        self.cdmw_tattoo.tattoos = drag.before;
        self.cdmw_tattoo.touched();
        true
    }

    /// Escape and other tools: drop the drag, or stop placing.
    pub(super) fn cancel_cdmw_tattoo_gesture(&mut self) -> bool {
        self.cancel_tattoo_drag()
    }

    pub(super) fn handle_cdmw_tattoo_pointer(
        &mut self,
        event: &ViewportPointerEvent,
        rectangle: egui::Rect,
    ) -> bool {
        if !self.cdmw_tattoo.is_active()
            || self.cdmw_browsing()
            || self.cdmw_morph_comparison_active()
        {
            return false;
        }
        match event {
            ViewportPointerEvent::Orbit(_) | ViewportPointerEvent::Pan(_) => {
                self.finish_tattoo_drag();
                false
            }
            ViewportPointerEvent::PrimaryPressed(point) => {
                self.press_tattoo(rectangle, *point);
                true
            }
            ViewportPointerEvent::PrimaryMoved(point) => {
                self.drag_tattoo(rectangle, *point);
                true
            }
            ViewportPointerEvent::PrimaryReleased(point) => {
                self.drag_tattoo(rectangle, *point);
                self.finish_tattoo_drag();
                true
            }
        }
    }

    fn press_tattoo(&mut self, rectangle: egui::Rect, point: Vec2) {
        let Some(hit) = self.skin_under(rectangle, point) else {
            self.cdmw_tattoo.selected = None;
            self.tattoo_say("Click the skin to place or choose a tattoo.");
            return;
        };
        if self.cdmw_tattoo.placing {
            let design = self.cdmw_tattoo.picked;
            if let Err(message) = self.place_tattoo(design, hit, self.camera.up()) {
                self.tattoo_say(message);
                return;
            }
            // Another click places another copy only with Shift held.
            self.cdmw_tattoo.placing = self.egui_context.input(|input| input.modifiers.shift);
        } else {
            let Some((id, mirrored)) = self.cdmw_tattoo.tattoo_at(hit) else {
                self.cdmw_tattoo.selected = None;
                self.tattoo_say("No tattoo there. Choose a design and press Place on Body.");
                return;
            };
            self.cdmw_tattoo.selected = Some(id);
            self.begin_tattoo_drag(rectangle, point, mirrored);
            return;
        }
        self.begin_tattoo_drag(rectangle, point, false);
    }

    /// `level_up` is where the design's top points on skin that lies level, such as the top
    /// of a shoulder. Everywhere else a new design stands upright.
    fn place_tattoo(
        &mut self,
        design: Option<u64>,
        hit: SurfaceHit,
        level_up: Vec3,
    ) -> Result<u64, String> {
        let design = design
            .filter(|id| self.cdmw_tattoo.design(*id).is_some())
            .ok_or_else(|| "Add a design and choose it first.".to_owned())?;
        if self.cdmw_tattoo.tattoos.len() >= MAX_TATTOOS {
            return Err(format!(
                "A project holds at most {MAX_TATTOOS} placed tattoos."
            ));
        }
        let fresh = self.cdmw_tattoo.fresh;
        let mut placement = self
            .cdmw_tattoo
            .placement_at(hit, fresh.width, fresh.wrap, level_up);
        placement.opacity = fresh.opacity;
        let id = self.cdmw_tattoo.take_id();
        self.cdmw_tattoo.change(None, |tattoos| {
            tattoos.push(Tattoo {
                id,
                design,
                placement,
                mirror: fresh.mirror,
                visible: true,
            });
        });
        self.cdmw_tattoo.selected = Some(id);
        self.tattoo_say("Tattoo placed. Drag it to move it.");
        Ok(id)
    }

    fn begin_tattoo_drag(&mut self, rectangle: egui::Rect, point: Vec2, mirrored: bool) {
        let Some(index) = self.cdmw_tattoo.selected_index() else {
            return;
        };
        let placement = &self.cdmw_tattoo.tattoos[index].placement;
        let center = if mirrored {
            Vec3::new(-placement.center.x, placement.center.y, placement.center.z)
        } else {
            placement.center
        };
        let Some(screen) = self.tattoo_on_screen(rectangle, center) else {
            return;
        };
        let offset = [point.x - screen[0], point.y - screen[1]];
        let modifiers = self.egui_context.input(|input| input.modifiers);
        let kind = if modifiers.command {
            DragKind::Resize {
                distance: offset[0].hypot(offset[1]).max(12.0),
                width: placement.width,
            }
        } else if modifiers.shift {
            DragKind::Turn {
                bearing: (-offset[1]).atan2(offset[0]),
                angle: placement.angle,
            }
        } else {
            DragKind::Move { grab: offset }
        };
        self.cdmw_tattoo.drag = Some(TattooDrag {
            kind,
            mirrored,
            before: self.cdmw_tattoo.tattoos.clone(),
        });
    }

    fn drag_tattoo(&mut self, rectangle: egui::Rect, point: Vec2) {
        let (Some(drag), Some(index)) = (
            self.cdmw_tattoo.drag.clone(),
            self.cdmw_tattoo.selected_index(),
        ) else {
            return;
        };
        let mut placement = self.cdmw_tattoo.tattoos[index].placement.clone();
        match drag.kind {
            DragKind::Move { grab } => {
                let target = Vec2::new(point.x - grab[0], point.y - grab[1]);
                let Some(hit) = self.skin_under(rectangle, target) else {
                    return;
                };
                let hit = mirror_hit(hit, drag.mirrored);
                // A click without a drag leaves the tattoo exactly where it was.
                if hit.position.distance(placement.center) < 2e-4 {
                    return;
                }
                self.cdmw_tattoo.move_placement(&mut placement, hit);
            }
            DragKind::Resize { distance, width } => {
                if let Some([x, y]) = self.tattoo_drag_center(rectangle, &placement, drag.mirrored)
                {
                    let now = (point.x - x).hypot(point.y - y).max(1.0);
                    placement.width = (width * now / distance).clamp(MIN_WIDTH, MAX_WIDTH);
                }
            }
            DragKind::Turn { bearing, angle } => {
                if let Some([x, y]) = self.tattoo_drag_center(rectangle, &placement, drag.mirrored)
                {
                    let turned = (y - point.y).atan2(point.x - x) - bearing;
                    placement.angle = angle + if drag.mirrored { -turned } else { turned };
                }
            }
        }
        if self.cdmw_tattoo.tattoos[index].placement != placement {
            self.cdmw_tattoo.tattoos[index].placement = placement;
            self.cdmw_tattoo.touched();
        }
    }

    fn tattoo_drag_center(
        &self,
        rectangle: egui::Rect,
        placement: &Placement,
        mirrored: bool,
    ) -> Option<[f32; 2]> {
        let mut center = placement.center;
        if mirrored {
            center.x = -center.x;
        }
        self.tattoo_on_screen(rectangle, center)
    }

    fn finish_tattoo_drag(&mut self) {
        let Some(drag) = self.cdmw_tattoo.drag.take() else {
            return;
        };
        if drag.before == self.cdmw_tattoo.tattoos {
            return;
        }
        if let Some(index) = self.cdmw_tattoo.selected_index() {
            self.cdmw_tattoo.fresh.width = self.cdmw_tattoo.tattoos[index].placement.width;
        }
        self.cdmw_tattoo.push_undo(drag.before);
        self.cdmw_tattoo.touched();
    }

    /// Undo or redo the last tattoo change.
    pub(super) fn step_cdmw_tattoo_history(&mut self, forward: bool) {
        if self.cdmw_tattoo.step_history(forward) {
            self.tattoo_say(if forward {
                "Tattoo change redone."
            } else {
                "Tattoo change undone."
            });
        }
    }

    pub(super) fn draw_cdmw_tattoo_overlay(&self, ui: &egui::Ui, rectangle: egui::Rect) {
        if !self.cdmw_tattoo.is_active()
            || self.cdmw_browsing()
            || self.cdmw_morph_comparison_active()
        {
            return;
        }
        let painter = ui.painter().with_clip_rect(rectangle);
        // Under the view's own first line: the view buttons take the right corner.
        let corner = rectangle.left_top() + egui::vec2(12.0, 36.0);
        painter.text(
            corner,
            egui::Align2::LEFT_TOP,
            crate::localization::tr(if self.cdmw_tattoo.placing {
                "Tattoos · Click the skin to place · Shift keeps placing · RMB Orbit"
            } else {
                "Tattoos · Drag moves · Ctrl+Drag resizes · Shift+Drag turns · RMB Orbit"
            }),
            egui::TextStyle::Monospace.resolve(ui.style()),
            Color32::from_rgb(255, 210, 120),
        );
        let outline =
            |placement: &Placement, image: &DesignImage, mirrored: bool, colour: Color32| {
                let points = border_points(placement, image, mirrored)
                    .into_iter()
                    .filter_map(|point| self.tattoo_on_screen(rectangle, point))
                    .map(egui::Pos2::from)
                    .collect::<Vec<_>>();
                painter.add(egui::Shape::line(points, egui::Stroke::new(1.5, colour)));
            };
        if let Some(index) = self.cdmw_tattoo.selected_index() {
            let tattoo = &self.cdmw_tattoo.tattoos[index];
            if let Some(design) = self.cdmw_tattoo.design(tattoo.design) {
                let colour = Color32::from_rgb(130, 220, 255);
                let center = tattoo.placement.center;
                if self.cdmw_tattoo.skin_shown_at(center) {
                    outline(&tattoo.placement, &design.image, false, colour);
                }
                if tattoo.mirror
                    && self
                        .cdmw_tattoo
                        .skin_shown_at(Vec3::new(-center.x, center.y, center.z))
                {
                    outline(
                        &tattoo.placement,
                        &design.image,
                        true,
                        colour.gamma_multiply(0.55),
                    );
                }
            }
        }
        if self.cdmw_tattoo.placing
            && self.cdmw_tattoo.drag.is_none()
            && !ui.ctx().any_popup_open()
            && let Some(pointer) = ui.ctx().pointer_hover_pos()
            && rectangle.contains(pointer)
            && let Some(design) = self
                .cdmw_tattoo
                .picked
                .and_then(|id| self.cdmw_tattoo.design(id))
            && let Some(hit) = self.skin_under(rectangle, Vec2::new(pointer.x, pointer.y))
        {
            let fresh = self.cdmw_tattoo.fresh;
            let placement =
                self.cdmw_tattoo
                    .placement_at(hit, fresh.width, fresh.wrap, self.camera.up());
            outline(
                &placement,
                &design.image,
                false,
                Color32::from_rgb(255, 220, 130),
            );
        }
    }

    // ----- files --------------------------------------------------------------------

    fn add_tattoo_design_files(&mut self) {
        let Some(paths) = rfd::FileDialog::new()
            .add_filter(crate::localization::tr("Picture"), &["png", "dds"])
            .pick_files()
        else {
            return;
        };
        for path in paths {
            let name = file_name(&path);
            match self.add_tattoo_design(&path, None, None) {
                Ok(_) => self.tattoo_say(format!("Added the design {name}")),
                Err(error) => {
                    self.tattoo_say(format!(
                        "Could not add {name}: {}",
                        crate::localization::tr(error)
                    ));
                    return;
                }
            }
        }
        self.cdmw_tattoo.placing = true;
        self.cdmw_tattoo.active = true;
    }

    fn add_tattoo_design(
        &mut self,
        path: &Path,
        name: Option<String>,
        paper: Option<bool>,
    ) -> Result<u64, String> {
        let png = read_picture(path)?;
        let name = name.unwrap_or_else(|| file_name(path));
        self.cdmw_tattoo.add_design(name, png, paper)
    }

    fn load_tattoo_base(&mut self, path: &Path) -> Result<(), String> {
        let png = read_picture(path)?;
        let (width, height, rgba) = decode_png_rgba8(&png)?;
        if DesignImage::is_opaque(&rgba) {
            return Err("it has no see-through parts, so it would cover the whole body".to_owned());
        }
        self.cdmw_tattoo.base = Some(BaseSheet {
            name: file_name(path),
            png: Arc::new(png),
            width,
            height,
            rgba: Arc::new(rgba),
        });
        self.cdmw_tattoo.drop_base_maps();
        self.cdmw_tattoo.touched();
        Ok(())
    }

    fn choose_tattoo_base(&mut self) {
        if let Some(path) = rfd::FileDialog::new()
            .add_filter(crate::localization::tr("Tattoo sheet"), &["png", "dds"])
            .pick_file()
        {
            let name = file_name(&path);
            match self.load_tattoo_base(&path) {
                Ok(()) => self.tattoo_say(format!("{name} is now under your tattoos")),
                Err(error) => self.tattoo_say(format!(
                    "Could not use {name}: {}",
                    crate::localization::tr(error)
                )),
            }
        }
    }

    fn save_tattoo_project(&mut self, path: &Path) -> Result<(), String> {
        let text = self.cdmw_tattoo.project_json()?;
        fs::write(path, text).map_err(|error| error.to_string())?;
        self.cdmw_tattoo.saved_revision = self.cdmw_tattoo.revision;
        Ok(())
    }

    fn open_tattoo_project(&mut self, path: &Path) -> Result<(), String> {
        if fs::metadata(path).map_err(|error| error.to_string())?.len() > 512 * 1024 * 1024 {
            return Err("the file is too large for a tattoo project".to_owned());
        }
        let text = fs::read_to_string(path).map_err(|error| error.to_string())?;
        self.cdmw_tattoo.read_project(&text)?;
        self.cdmw_tattoo.saved_revision = self.cdmw_tattoo.revision;
        Ok(())
    }

    fn choose_tattoo_project(&mut self, save: bool) {
        let dialog = rfd::FileDialog::new()
            .add_filter(crate::localization::tr("Tattoo project"), &["cdmwtattoo"]);
        let path = if save {
            dialog.set_file_name("tattoos.cdmwtattoo").save_file()
        } else {
            dialog.pick_file()
        };
        let Some(path) = path else {
            return;
        };
        let name = file_name(&path);
        let result = if save {
            self.save_tattoo_project(&path)
        } else {
            self.open_tattoo_project(&path)
        };
        self.tattoo_say(match (result, save) {
            (Ok(()), true) => format!("Saved the tattoo project {name}"),
            (Ok(()), false) => format!("Opened the tattoo project {name}"),
            (Err(error), true) => {
                format!("Could not save {name}: {}", crate::localization::tr(error))
            }
            (Err(error), false) => {
                format!("Could not open {name}: {}", crate::localization::tr(error))
            }
        });
    }

    fn save_tattoo_sheet(&mut self, path: &Path) -> Result<(), String> {
        let rgba = self
            .cdmw_tattoo
            .sheet_rgba8(SHEET_SIZE)
            .ok_or("Turn Tattoos on first.")?;
        fs::write(path, encode_png_rgba8(SHEET_SIZE, SHEET_SIZE, &rgba)?)
            .map_err(|error| error.to_string())
    }

    fn choose_tattoo_sheet_file(&mut self) {
        if let Some(path) = rfd::FileDialog::new()
            .add_filter(crate::localization::tr("PNG image"), &["png"])
            .set_file_name("tattoo-sheet.png")
            .save_file()
        {
            let name = file_name(&path);
            match self.save_tattoo_sheet(&path) {
                Ok(()) => self.tattoo_say(format!("Saved the tattoo sheet {name}")),
                Err(error) => self.tattoo_say(format!(
                    "Could not save {name}: {}",
                    crate::localization::tr(error)
                )),
            }
        }
    }

    /// Draw the sheet at full size into the session folder, and return what CDMW needs
    /// to build the mod from it.
    fn write_tattoo_sheet(&mut self) -> Result<Value, String> {
        if self
            .cdmw_tattoo
            .tattoos
            .iter()
            .all(|tattoo| !tattoo.visible)
            && self.cdmw_tattoo.base.is_none()
        {
            return Err("Place a tattoo first.".to_owned());
        }
        let folder = self
            .tattoo_folder()
            .ok_or("This editor has no CDMW session to write the tattoo sheet into.")?;
        let number = self.cdmw_tattoo.sheets_written % 1_000_000 + 1;
        let name = format!("sheet-{number}.png");
        self.save_tattoo_sheet(&folder.join(&name))?;
        self.cdmw_tattoo.sheets_written = number;
        self.keep_tattoos();
        let icon = self
            .cdmw_tattoo
            .icon_rgba8()
            .map(|pixels| -> Result<String, String> {
                let name = format!("icon-{number}.png");
                let png = encode_png_rgba8(ICON_SIZE, ICON_SIZE, &pixels)?;
                fs::write(folder.join(&name), png).map_err(|error| error.to_string())?;
                Ok(format!("{TATTOO_DIR}/{name}"))
            })
            .transpose()?;
        Ok(json!({
            "file": format!("{TATTOO_DIR}/{name}"),
            "icon": icon,
            "size": SHEET_SIZE,
            "kind": self.tattoo_kind_name(),
            "count": self.cdmw_tattoo.tattoos.len(),
            "keep_colours": self.cdmw_tattoo.keep_colours,
        }))
    }

    fn tattoo_kind_name(&self) -> &'static str {
        match self.cdmw_tattoo.kind() {
            Some(TattooKind::Face) => "face",
            _ => "body",
        }
    }

    fn build_tattoo_mod(&mut self) {
        let sent = self.write_tattoo_sheet().and_then(|payload| {
            self.cdmw_bridge
                .as_ref()
                .ok_or_else(|| "CDMW is not connected.".to_owned())?
                .publish_tattoo_event("tattoo_export", payload)
                .map_err(|error| error.to_string())
        });
        match sent {
            Ok(()) => self.tattoo_say("Choose in CDMW which game tattoo to replace."),
            Err(message) => self.tattoo_say(message),
        }
    }
}

mod arms;
mod panel;
mod picture;

/// Places on the skin by name.
mod spots;

/// What an AI connection may do here by name (`editor_control` "tattoo").
mod host;

#[cfg(test)]
pub(crate) mod tests;
