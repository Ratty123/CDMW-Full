#![forbid(unsafe_code)]

pub mod brush;
pub mod camera;
pub mod decal;
pub mod protocol;
pub mod session;

pub use brush::{
    MOUSE_PRESSURE, PaintBrush, PenPressureCurve, StrokeOutcome, apply_2d_uv_stroke,
    apply_3d_stroke, normalize_pen_pressure,
};
pub use camera::{PaintCamera, is_point_visible_from_camera};
pub use decal::{
    DecalFrame, DecalImage, DecalMode, DecalPlacement, MAX_DECAL_DIMENSION, apply_3d_decal,
};
pub use protocol::{MaskGeneratorSpec, PAINT_PROTOCOL_VERSION, PaintCommand, PaintResponse};
pub use session::{PackedExportMaps, PaintSession};

use cdmw_bake::BakeError;
use cdmw_texel::TexelError;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum PaintError {
    #[error("bake error: {0}")]
    Bake(#[from] BakeError),
    #[error("texel error: {0}")]
    Texel(#[from] TexelError),
    #[error("invalid brush configuration: {0}")]
    InvalidBrush(String),
    #[error("invalid layer: {0}")]
    InvalidLayer(String),
    #[error("nothing to undo")]
    NothingToUndo,
    #[error("nothing to redo")]
    NothingToRedo,
}
