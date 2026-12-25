//! Small line icons for the editor's commands. Each is drawn in the text colour of
//! the control it sits on, so it follows every theme and scales with the font.

use super::*;
use Ink::{Arc, Dim, Dot, Fill, Line, Ring, Solid};

/// A point on a 16 by 16 grid with its middle at zero and y pointing down.
type Point = (i8, i8);

/// One stroke or shape of an icon.
enum Ink {
    Line(&'static [Point]),
    /// The part of a drawing that is only there for reference.
    Dim(&'static [Point]),
    /// A convex shape in a tint of the colour, without an outline.
    Fill(&'static [Point]),
    Solid(&'static [Point]),
    Dot(Point),
    Ring(Point, i8),
    /// Centre, radius, and the angles it runs between, clockwise from the right.
    Arc(Point, i8, i16, i16),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub(crate) enum CdmwIcon {
    SelectAll,
    SelectNone,
    SelectInvert,
    SelectLinked,
    SelectMore,
    SelectLess,
    Separate,
    Duplicate,
    Extrude,
    Inset,
    Bridge,
    FillFace,
    Split,
    EdgeSplit,
    Dissolve,
    Delete,
    Subdivide,
    RefineSmooth,
    LoopCut,
    Merge,
    Weld,
    RemoveDoubles,
    DeleteLoose,
    CompactOrphans,
    RepairWinding,
    FillHoles,
    Mirror,
    NormalsRecalculate,
    NormalsFlip,
    NormalsSharpen,
    NormalsSoften,
    NormalsWeighted,
    NormalsCopy,
    Tangents,
    UvScale,
    UvFlipU,
    UvFlipV,
    UvRotate,
    UvNormalizeIsland,
    UvNormalize,
    UvAlignU,
    UvAlignV,
    UvPack,
    UvUnwrap,
    ProjectPlanar,
    ProjectBox,
    ProjectCylinder,
    SnapGrid,
    SnapPixels,
    Checker,
    Fit,
    FrameSelected,
    Orbit,
    LookFront,
    LookBack,
    LookTop,
    LookBottom,
    LookLeft,
    LookRight,
    TurnLeft,
    TurnRight,
    Reset,
    Keyboard,
    Shading,
    Info,
    Warning,
    File,
    Import,
    Export,
    Bone,
    WeightColours,
    PickPoint,
    Brush,
    Eraser,
    BrushAdd,
    BrushSubtract,
    BrushSet,
    BrushSmooth,
    Plus,
    Minus,
    Flood,
    Smooth,
    Normalize,
    Prune,
    MirrorRight,
    MirrorLeft,
    Play,
    Pause,
    Apply,
    Off,
    Pin,
    Unpin,
    Capsule,
    Tattoo,
    Hide,
    AddPicture,
    PlaceOnSkin,
    WrapAround,
    Forward,
    Backward,
    Build,
    Close,
}

const FRAME: &[Point] = &[(-6, -6), (6, -6), (6, 6), (-6, 6), (-6, -6)];
const LIGHT_FRAME: Ink = Dim(FRAME);
const CORNERS: [Ink; 4] = [
    Line(&[(-7, -4), (-7, -7), (-4, -7)]),
    Line(&[(4, -7), (7, -7), (7, -4)]),
    Line(&[(7, 4), (7, 7), (4, 7)]),
    Line(&[(-4, 7), (-7, 7), (-7, 4)]),
];

impl CdmwIcon {
    /// The icon of a menu command, by the command's English name.
    pub(super) fn for_command(label: &str) -> Option<Self> {
        Some(match label {
            "Select All" => Self::SelectAll,
            "Clear Selection" => Self::SelectNone,
            "Invert" => Self::SelectInvert,
            "Linked" => Self::SelectLinked,
            "Grow" => Self::SelectMore,
            "Shrink" => Self::SelectLess,
            "Create Part" | "Separate" => Self::Separate,
            "Duplicate" | "Duplicate Selection" => Self::Duplicate,
            "Extrude Faces" | "Extrude Edges" => Self::Extrude,
            "Inset" => Self::Inset,
            "Bridge" => Self::Bridge,
            "Fill" => Self::FillFace,
            "Split" => Self::Split,
            "Edge Split" => Self::EdgeSplit,
            "Dissolve" => Self::Dissolve,
            "Delete" | "Delete Selection" | "Delete Tattoo" | "Remove Design"
            | "Remove All Tattoos" | "Remove Sheet" => Self::Delete,
            "Subdivide" => Self::Subdivide,
            "Refine Smooth" => Self::RefineSmooth,
            "Loop Cut" => Self::LoopCut,
            "Merge" | "Combine…" => Self::Merge,
            "Weld" => Self::Weld,
            "Remove Doubles" => Self::RemoveDoubles,
            "Delete Loose Vertices" => Self::DeleteLoose,
            "Compact Orphans" => Self::CompactOrphans,
            "Repair Winding" => Self::RepairWinding,
            "Fill Holes" => Self::FillHoles,
            "X" | "Y" | "Z" => Self::Mirror,
            "Recalculate Normals" => Self::NormalsRecalculate,
            "Flip Normals" => Self::NormalsFlip,
            "Sharpen Normals" => Self::NormalsSharpen,
            "Soften Normals" => Self::NormalsSoften,
            "Weighted Normals" => Self::NormalsWeighted,
            "Copy Source Normals" => Self::NormalsCopy,
            "Generate Tangents" => Self::Tangents,
            "Scale UV" => Self::UvScale,
            "Flip U" => Self::UvFlipU,
            "Flip V" => Self::UvFlipV,
            "Rotate 90°" => Self::UvRotate,
            "Normalize Island" => Self::UvNormalizeIsland,
            "Normalize to 0-1" => Self::UvNormalize,
            "Align U" => Self::UvAlignU,
            "Align V" => Self::UvAlignV,
            "Pack Islands" => Self::UvPack,
            "Auto Unwrap" => Self::UvUnwrap,
            "Planar Project" => Self::ProjectPlanar,
            "Box Project" => Self::ProjectBox,
            "Cylindrical Project" => Self::ProjectCylinder,
            "Snap to Grid" => Self::SnapGrid,
            "Snap Pixels" => Self::SnapPixels,
            "Show UV Checker" => Self::Checker,
            "Fit" => Self::Fit,
            "Frame Selected" => Self::FrameSelected,
            "Orbit" => Self::Orbit,
            "Front" => Self::LookFront,
            "Back" => Self::LookBack,
            "Top" => Self::LookTop,
            "Bottom" => Self::LookBottom,
            "Left" => Self::LookLeft,
            "Right" => Self::LookRight,
            "Yaw -15°" => Self::TurnLeft,
            "Yaw +15°" => Self::TurnRight,
            "Reset appearance" => Self::Reset,
            "Keyboard Shortcuts..." => Self::Keyboard,
            "Viewport Shading" => Self::Shading,
            "Import Replacement…"
            | "Open Package in CDMW..."
            | "Install / Update Bridge in Blender"
            | "Review Blender's return"
            | "Open Tattoo Project…"
            | "Start From a Sheet…" => Self::Import,
            "Export Rig GLB…"
            | "Edit in Blender"
            | "Save Sheet as PNG…"
            | "Paint Weights in Blender (Experimental)..." => Self::Export,
            "Frame bone" => Self::FrameSelected,
            "Frame influence" => Self::Fit,
            "Select influenced vertices" => Self::SelectLinked,
            "Skeleton" => Self::Bone,
            "Weight colours" => Self::WeightColours,
            "Pick bones in viewport" => Self::PickPoint,
            "Add weight" => Self::BrushAdd,
            "Subtract weight" => Self::BrushSubtract,
            "Set weight" => Self::BrushSet,
            "Smooth weights" => Self::BrushSmooth,
            "Weight +" => Self::Plus,
            "Weight -" => Self::Minus,
            "Set / Flood" | "Paint whole model" | "Paint selection" => Self::Flood,
            "Smooth Selected" => Self::Smooth,
            "Normalize Weights" => Self::Normalize,
            "Prune Tiny" => Self::Prune,
            "Mirror L → R" => Self::MirrorRight,
            "Mirror R → L" => Self::MirrorLeft,
            "Transfer from Reference" | "Copy shape" => Self::Duplicate,
            "Donor PAC from Game Archives..." | "From Game Archives..." => Self::Import,
            "Donor PAC File..."
            | "Save Tattoo Project…"
            | "Load .paa clip..."
            | "Choose body PABV…"
            | "Choose head PABV…"
            | "Choose weapon PAC…" => Self::File,
            "Paint cloth" => Self::Brush,
            "Erase cloth" => Self::Eraser,
            "Pin brush" | "Pin selection" => Self::Pin,
            "Unpin brush" | "Unpin selection" => Self::Unpin,
            "Clear all pins"
            | "Clear whole model"
            | "Clear selection"
            | "Clear clip"
            | "Clear collision inputs"
            | "Remove shape"
            | "Delete copy" => Self::Delete,
            "Play" | "Play preview" | "Resume preview" | "Preparing preview" => Self::Play,
            "Pause" | "Pause preview" => Self::Pause,
            "Apply cloth settings"
            | "Apply contribution"
            | "Apply profile edit"
            | "Apply shape edits"
            | "Use profile in preview"
            | "Create / update guides" => Self::Apply,
            "Disable cloth" | "Disable jiggle" => Self::Off,
            "Scale all sizes" => Self::UvScale,
            "Create weapon colliders" => Self::Capsule,
            "Transfer from Original"
            | "Reset bone"
            | "Reset all poses"
            | "Reset preview"
            | "Reset bone settings"
            | "Reset cloth preview settings"
            | "Restore cloth"
            | "Restore original jiggle"
            | "Use whole-part contribution"
            | "Restore source guides"
            | "Restore source colliders"
            | "Restore source shapes"
            | "Restore profile assignment"
            | "Restore manual preview settings"
            | "Keep shape" => Self::Reset,
            "Start Tattoos" | "Edit Tattoos" => Self::Tattoo,
            "Hide Tattoos" | "Hide Arms" => Self::Hide,
            "Add Design…" => Self::AddPicture,
            "Place on Body" => Self::PlaceOnSkin,
            "Fit Once Around" => Self::WrapAround,
            "Bring Forward" => Self::Forward,
            "Send Back" => Self::Backward,
            "Build Tattoo Mod…" => Self::Build,
            "Apply Replacement" | "Add to Part" | "Add New Part" | "Keep Imported Weights" => Self::Apply,
            "Cancel Import" => Self::Close,
            "Choose for All Parts…" => Self::SelectAll,
            "Choose per Part…" => Self::Separate,
            "Reduce to Six Influences" => Self::Prune,
            "Move to Parent Bones" => Self::Bone,
            "Add Bones to Model (Experimental)" => Self::Plus,
            _ => return None,
        })
    }

    fn ink(self) -> &'static [Ink] {
        match self {
            Self::SelectAll => &[Line(FRAME), Solid(&[(-3, -3), (3, -3), (3, 3), (-3, 3)])],
            Self::SelectNone => &[Line(FRAME)],
            Self::SelectInvert => &[Line(FRAME), Solid(&[(6, -6), (6, 6), (-6, 6)])],
            Self::SelectLinked => &[
                Ring((-4, 4), 3),
                Ring((4, -4), 3),
                Line(&[(-2, 2), (2, -2)]),
            ],
            Self::SelectMore => &[
                Solid(&[(-2, -2), (2, -2), (2, 2), (-2, 2)]),
                Line(&[(-2, -5), (0, -7), (2, -5)]),
                Line(&[(-2, 5), (0, 7), (2, 5)]),
                Line(&[(-5, -2), (-7, 0), (-5, 2)]),
                Line(&[(5, -2), (7, 0), (5, 2)]),
            ],
            Self::SelectLess => &[
                Solid(&[(-2, -2), (2, -2), (2, 2), (-2, 2)]),
                Line(&[(-2, -7), (0, -5), (2, -7)]),
                Line(&[(-2, 7), (0, 5), (2, 7)]),
                Line(&[(-7, -2), (-5, 0), (-7, 2)]),
                Line(&[(7, -2), (5, 0), (7, 2)]),
            ],
            Self::Separate => &[
                Dim(&[(-1, -3), (-7, -3), (-7, 7), (3, 7), (3, 1)]),
                Fill(&[(1, -7), (7, -7), (7, -1), (1, -1)]),
                Line(&[(1, -7), (7, -7), (7, -1), (1, -1), (1, -7)]),
            ],
            Self::Duplicate => &[
                Dim(&[(-3, 3), (-6, 3), (-6, -6), (3, -6), (3, -3)]),
                Fill(&[(-3, -3), (6, -3), (6, 6), (-3, 6)]),
                Line(&[(-3, -3), (6, -3), (6, 6), (-3, 6), (-3, -3)]),
            ],
            Self::Extrude => &[
                Dim(&[(-6, 1), (-6, 6), (6, 6), (6, 1)]),
                Line(&[(-6, 1), (6, 1)]),
                Line(&[(0, 1), (0, -7)]),
                Line(&[(-3, -4), (0, -7), (3, -4)]),
            ],
            Self::Inset => &[
                Line(FRAME),
                Fill(&[(-3, -3), (3, -3), (3, 3), (-3, 3)]),
                Line(&[(-3, -3), (3, -3), (3, 3), (-3, 3), (-3, -3)]),
                Dim(&[(-6, -6), (-3, -3)]),
                Dim(&[(6, -6), (3, -3)]),
                Dim(&[(6, 6), (3, 3)]),
                Dim(&[(-6, 6), (-3, 3)]),
            ],
            Self::Bridge => &[
                Fill(&[(-5, -4), (5, -4), (5, 4), (-5, 4)]),
                Dim(&[(-5, -4), (5, -4)]),
                Dim(&[(-5, 4), (5, 4)]),
                Line(&[(-5, -7), (-5, 7)]),
                Line(&[(5, -7), (5, 7)]),
            ],
            Self::FillFace => &[
                Fill(&[(-6, 5), (-3, -6), (6, -3), (4, 6)]),
                Line(&[(-6, 5), (-3, -6), (6, -3), (4, 6), (-6, 5)]),
                Dot((-6, 5)),
                Dot((-3, -6)),
                Dot((6, -3)),
                Dot((4, 6)),
            ],
            Self::Split => &[
                Line(&[(-7, -5), (-7, 7), (5, 7), (-7, -5)]),
                Line(&[(-5, -7), (7, -7), (7, 5), (-5, -7)]),
            ],
            Self::EdgeSplit => &[
                Dim(&[(-2, -6), (-7, -6), (-7, 6), (-2, 6)]),
                Dim(&[(2, -6), (7, -6), (7, 6), (2, 6)]),
                Line(&[(-2, -6), (-2, 6)]),
                Line(&[(2, -6), (2, 6)]),
            ],
            Self::Dissolve => &[
                Line(FRAME),
                Dim(&[(0, -6), (0, -4)]),
                Dim(&[(0, -1), (0, 1)]),
                Dim(&[(0, 4), (0, 6)]),
            ],
            Self::Delete => &[
                Line(&[(-6, -4), (6, -4)]),
                Line(&[(-2, -4), (-2, -7), (2, -7), (2, -4)]),
                Line(&[(-5, -4), (-4, 7), (4, 7), (5, -4)]),
                Dim(&[(-1, -1), (-1, 4)]),
                Dim(&[(2, -1), (2, 4)]),
            ],
            Self::Subdivide => &[
                Line(FRAME),
                Line(&[(0, -6), (0, 6)]),
                Line(&[(-6, 0), (6, 0)]),
            ],
            Self::RefineSmooth => &[
                Dim(&[(-7, 5), (0, -7), (7, 5)]),
                Line(&[(-7, 5), (-5, 1), (-3, -2), (0, -3), (3, -2), (5, 1), (7, 5)]),
            ],
            Self::LoopCut => &[
                LIGHT_FRAME,
                Line(&[(0, -7), (0, 7)]),
                Dot((0, -6)),
                Dot((0, 6)),
            ],
            Self::Merge => &[
                Dot((0, 0)),
                Line(&[(-7, 0), (-3, 0)]),
                Line(&[(7, 0), (3, 0)]),
                Line(&[(-5, -3), (-2, 0), (-5, 3)]),
                Line(&[(5, -3), (2, 0), (5, 3)]),
            ],
            Self::Weld => &[
                Dim(&[(-6, -5), (4, 0)]),
                Dim(&[(-6, 5), (4, 0)]),
                Ring((-6, -5), 1),
                Ring((-6, 5), 1),
                Dot((4, 0)),
                Ring((4, 0), 3),
            ],
            Self::RemoveDoubles => &[Dim(&[(0, -3), (0, 3)]), Ring((-2, 0), 5), Ring((2, 0), 5)],
            Self::DeleteLoose => &[
                Dot((-5, -5)),
                Dot((3, -6)),
                Dot((-6, 4)),
                Line(&[(0, 0), (6, 6)]),
                Line(&[(6, 0), (0, 6)]),
            ],
            Self::CompactOrphans => &[
                Line(&[(-6, 0), (6, 0)]),
                Line(&[(0, -7), (0, -3)]),
                Line(&[(-2, -5), (0, -3), (2, -5)]),
                Line(&[(0, 7), (0, 3)]),
                Line(&[(-2, 5), (0, 3), (2, 5)]),
            ],
            Self::RepairWinding => &[
                Dot((0, 0)),
                Arc((0, 0), 6, -40, 230),
                Line(&[(1, -5), (5, -4), (6, -8)]),
            ],
            Self::FillHoles => &[
                Line(FRAME),
                Solid(&[(-2, -3), (2, -3), (3, 0), (2, 3), (-2, 3), (-3, 0)]),
            ],
            Self::Mirror => &[
                Dim(&[(0, -7), (0, -4)]),
                Dim(&[(0, -1), (0, 1)]),
                Dim(&[(0, 4), (0, 7)]),
                Line(&[(-2, -5), (-2, 5), (-7, 5), (-2, -5)]),
                Solid(&[(2, -5), (7, 5), (2, 5)]),
            ],
            Self::NormalsRecalculate => &[
                Line(&[(-7, 6), (7, 6)]),
                Line(&[(-4, 6), (-4, -5)]),
                Line(&[(-6, -3), (-4, -5), (-2, -3)]),
                Line(&[(4, 6), (4, -5)]),
                Line(&[(2, -3), (4, -5), (6, -3)]),
            ],
            Self::NormalsFlip => &[
                Line(&[(-7, 0), (7, 0)]),
                Dim(&[(-4, 0), (-4, -7)]),
                Dim(&[(-6, -5), (-4, -7), (-2, -5)]),
                Line(&[(4, 0), (4, 7)]),
                Line(&[(2, 5), (4, 7), (6, 5)]),
            ],
            Self::NormalsSharpen => &[
                Line(&[(-7, 6), (0, -1), (7, 6)]),
                Dim(&[(-4, 3), (-7, 0)]),
                Dim(&[(-1, 0), (-5, -4)]),
                Dim(&[(4, 3), (7, 0)]),
                Dim(&[(1, 0), (5, -4)]),
            ],
            Self::NormalsSoften => &[
                Arc((0, 6), 6, 180, 360),
                Dim(&[(0, -1), (0, -7)]),
                Dim(&[(-5, 2), (-7, -3)]),
                Dim(&[(5, 2), (7, -3)]),
            ],
            Self::NormalsWeighted => &[
                Line(&[(-7, 6), (7, 6)]),
                Dim(&[(-5, 6), (-5, 1)]),
                Line(&[(2, 6), (2, -7)]),
                Line(&[(-1, -4), (2, -7), (5, -4)]),
            ],
            Self::NormalsCopy => &[
                Dim(&[(-6, -6), (-6, 6)]),
                Dim(&[(-6, -6), (-3, -6)]),
                Dim(&[(-6, 6), (-3, 6)]),
                Line(&[(-1, 6), (7, 6)]),
                Line(&[(3, 6), (3, -6)]),
                Line(&[(0, -3), (3, -6), (6, -3)]),
            ],
            Self::Tangents => &[
                Arc((0, 8), 8, 205, 335),
                Dim(&[(0, 0), (0, -7)]),
                Line(&[(0, 0), (7, 0)]),
                Line(&[(5, -2), (7, 0), (5, 2)]),
            ],
            Self::UvScale => &[
                Line(&[(-6, 1), (-1, 1), (-1, 6), (-6, 6), (-6, 1)]),
                Line(&[(0, 0), (6, -6)]),
                Line(&[(2, -6), (6, -6), (6, -2)]),
            ],
            Self::UvFlipU => &[
                Line(&[(-7, 0), (7, 0)]),
                Line(&[(-4, -3), (-7, 0), (-4, 3)]),
                Line(&[(4, -3), (7, 0), (4, 3)]),
                Dim(&[(0, -7), (0, 7)]),
            ],
            Self::UvFlipV => &[
                Line(&[(0, -7), (0, 7)]),
                Line(&[(-3, -4), (0, -7), (3, -4)]),
                Line(&[(-3, 4), (0, 7), (3, 4)]),
                Dim(&[(-7, 0), (7, 0)]),
            ],
            Self::UvRotate => &[
                Line(&[(-6, 0), (-6, 6), (0, 6)]),
                Arc((-1, 1), 6, -90, 0),
                Line(&[(2, -1), (5, 2), (8, -1)]),
            ],
            Self::UvNormalizeIsland => &[
                LIGHT_FRAME,
                Fill(&[(-5, 1), (-1, -5), (5, -2), (3, 5)]),
                Line(&[(-5, 1), (-1, -5), (5, -2), (3, 5), (-5, 1)]),
            ],
            Self::UvNormalize => &[Line(FRAME), Dot((-6, 6)), Dot((6, -6))],
            Self::UvAlignU => &[
                Line(&[(-6, -7), (-6, 7)]),
                Line(&[(-3, -5), (6, -5), (6, -1), (-3, -1), (-3, -5)]),
                Line(&[(-3, 2), (2, 2), (2, 6), (-3, 6), (-3, 2)]),
            ],
            Self::UvAlignV => &[
                Line(&[(-7, 6), (7, 6)]),
                Line(&[(-6, 3), (-6, -6), (-2, -6), (-2, 3), (-6, 3)]),
                Line(&[(1, 3), (1, -2), (5, -2), (5, 3), (1, 3)]),
            ],
            Self::UvPack => &[
                LIGHT_FRAME,
                Solid(&[(-4, -4), (-1, -4), (-1, 4), (-4, 4)]),
                Solid(&[(1, -4), (4, -4), (4, -1), (1, -1)]),
                Solid(&[(1, 1), (4, 1), (4, 4), (1, 4)]),
            ],
            Self::UvUnwrap => &[
                Line(&[(-7, -2), (7, -2), (7, 2), (-7, 2), (-7, -2)]),
                Line(&[(-3, -2), (-3, -6), (1, -6), (1, 6), (-3, 6), (-3, -2)]),
                Line(&[(4, -2), (4, 2)]),
            ],
            Self::ProjectPlanar => &[
                Line(&[(-7, 6), (7, 6)]),
                Dim(&[(-5, -7), (-5, 2)]),
                Line(&[(0, -7), (0, 2)]),
                Line(&[(-2, 0), (0, 2), (2, 0)]),
                Dim(&[(5, -7), (5, 2)]),
            ],
            Self::ProjectBox => &[
                Line(&[(0, -7), (6, -4), (6, 4), (0, 7), (-6, 4), (-6, -4), (0, -7)]),
                Line(&[(-6, -4), (0, -1), (6, -4)]),
                Line(&[(0, -1), (0, 7)]),
            ],
            Self::ProjectCylinder => &[
                Line(&[
                    (-5, -5),
                    (-3, -7),
                    (3, -7),
                    (5, -5),
                    (3, -3),
                    (-3, -3),
                    (-5, -5),
                ]),
                Line(&[(-5, -5), (-5, 5), (-3, 7), (3, 7), (5, 5), (5, -5)]),
            ],
            Self::SnapGrid => &[
                Dim(&[(-7, -3), (7, -3)]),
                Dim(&[(-7, 3), (7, 3)]),
                Dim(&[(-3, -7), (-3, 7)]),
                Dim(&[(3, -7), (3, 7)]),
                Dot((3, -3)),
                Ring((3, -3), 3),
            ],
            Self::SnapPixels => &[
                LIGHT_FRAME,
                Dim(&[(-2, -6), (-2, 6)]),
                Dim(&[(2, -6), (2, 6)]),
                Dim(&[(-6, -2), (6, -2)]),
                Dim(&[(-6, 2), (6, 2)]),
                Solid(&[(-2, -2), (2, -2), (2, 2), (-2, 2)]),
            ],
            Self::Checker => &[
                Line(FRAME),
                Solid(&[(-6, -6), (0, -6), (0, 0), (-6, 0)]),
                Solid(&[(0, 0), (6, 0), (6, 6), (0, 6)]),
            ],
            Self::Fit => &CORNERS,
            Self::FrameSelected => {
                const INK: [Ink; 5] = [
                    Line(&[(-7, -4), (-7, -7), (-4, -7)]),
                    Line(&[(4, -7), (7, -7), (7, -4)]),
                    Line(&[(7, 4), (7, 7), (4, 7)]),
                    Line(&[(-4, 7), (-7, 7), (-7, 4)]),
                    Solid(&[(-3, -3), (3, -3), (3, 3), (-3, 3)]),
                ];
                &INK
            }
            Self::Orbit => &[
                Dot((0, 0)),
                Arc((0, 0), 6, 200, 520),
                Line(&[(-8, -5), (-6, -2), (-2, -4)]),
            ],
            Self::LookFront => &[LIGHT_FRAME, Solid(&[(-4, -4), (4, -4), (4, 4), (-4, 4)])],
            Self::LookBack => &[
                LIGHT_FRAME,
                Line(&[(-3, -3), (3, -3), (3, 3), (-3, 3), (-3, -3)]),
            ],
            Self::LookTop => &[LIGHT_FRAME, Solid(&[(-6, -6), (6, -6), (6, -3), (-6, -3)])],
            Self::LookBottom => &[LIGHT_FRAME, Solid(&[(-6, 3), (6, 3), (6, 6), (-6, 6)])],
            Self::LookLeft => &[LIGHT_FRAME, Solid(&[(-6, -6), (-3, -6), (-3, 6), (-6, 6)])],
            Self::LookRight => &[LIGHT_FRAME, Solid(&[(3, -6), (6, -6), (6, 6), (3, 6)])],
            Self::TurnLeft => &[
                Arc((0, 1), 6, 180, 360),
                Line(&[(-9, -2), (-6, 1), (-3, -2)]),
            ],
            Self::TurnRight => &[Arc((0, 1), 6, 180, 360), Line(&[(3, -2), (6, 1), (9, -2)])],
            Self::Reset => &[
                Arc((0, 0), 6, -130, 140),
                Line(&[(-4, -8), (-4, -4), (0, -4)]),
            ],
            Self::Keyboard => &[
                Line(&[(-8, -5), (8, -5), (8, 5), (-8, 5), (-8, -5)]),
                Dot((-5, -2)),
                Dot((0, -2)),
                Dot((5, -2)),
                Line(&[(-4, 2), (4, 2)]),
            ],
            Self::Shading => &[
                Ring((0, 0), 6),
                Solid(&[(0, -6), (3, -5), (5, -3), (6, 0), (5, 3), (3, 5), (0, 6)]),
            ],
            Self::Info => &[Ring((0, 0), 6), Dot((0, -3)), Line(&[(0, 0), (0, 3)])],
            Self::Warning => &[
                Line(&[(0, -6), (7, 6), (-7, 6), (0, -6)]),
                Line(&[(0, -2), (0, 2)]),
                Dot((0, 4)),
            ],
            Self::Import => &[
                Dim(&[(-6, 2), (-6, 6), (6, 6), (6, 2)]),
                Line(&[(0, -7), (0, 3)]),
                Line(&[(-3, 0), (0, 3), (3, 0)]),
            ],
            Self::Export => &[
                Dim(&[(-6, 2), (-6, 6), (6, 6), (6, 2)]),
                Line(&[(0, 3), (0, -7)]),
                Line(&[(-3, -4), (0, -7), (3, -4)]),
            ],
            Self::Tattoo => &[
                Line(&[
                    (0, -7),
                    (4, -1),
                    (5, 2),
                    (3, 6),
                    (0, 7),
                    (-3, 6),
                    (-5, 2),
                    (-4, -1),
                    (0, -7),
                ]),
                Dim(&[(-2, 2), (-1, 4), (1, 5)]),
            ],
            Self::Hide => &[
                Dim(&[
                    (-7, 0),
                    (-4, -3),
                    (0, -4),
                    (4, -3),
                    (7, 0),
                    (4, 3),
                    (0, 4),
                    (-4, 3),
                    (-7, 0),
                ]),
                Ring((0, 0), 2),
                Line(&[(-6, 6), (6, -6)]),
            ],
            Self::AddPicture => &[
                Line(&[(1, -5), (-7, -5), (-7, 6), (6, 6), (6, 1)]),
                Dim(&[(-7, 4), (-3, 0), (0, 3), (2, 1), (6, 5)]),
                Line(&[(5, -8), (5, -2)]),
                Line(&[(2, -5), (8, -5)]),
            ],
            Self::PlaceOnSkin => &[
                Line(&[
                    (0, 5),
                    (-4, -1),
                    (-4, -4),
                    (-2, -7),
                    (2, -7),
                    (4, -4),
                    (4, -1),
                    (0, 5),
                ]),
                Dot((0, -3)),
                Dim(&[(-3, 5), (-7, 7), (7, 7), (3, 5)]),
            ],
            Self::WrapAround => &[
                Dim(&[(-3, -7), (-3, 7)]),
                Dim(&[(3, -7), (3, 7)]),
                Arc((0, -2), 6, 20, 160),
                Line(&[(-8, 2), (-6, 0), (-3, 1)]),
                Line(&[(8, 2), (6, 0), (3, 1)]),
            ],
            Self::Forward => &[
                Dim(&[(-3, 3), (-6, 3), (-6, -6), (3, -6), (3, -3)]),
                Solid(&[(-3, -3), (6, -3), (6, 6), (-3, 6)]),
            ],
            Self::Backward => &[
                Solid(&[(-6, -6), (3, -6), (3, -3), (-6, -3)]),
                Solid(&[(-6, -3), (-3, -3), (-3, 3), (-6, 3)]),
                Line(&[(-3, -3), (6, -3), (6, 6), (-3, 6), (-3, -3)]),
            ],
            Self::Build => &[
                Line(&[(0, -7), (6, -4), (6, 4), (0, 7), (-6, 4), (-6, -4), (0, -7)]),
                Dim(&[(-6, -4), (0, -1), (6, -4)]),
                Dim(&[(0, -1), (0, 7)]),
                Line(&[(-3, -6), (3, -3), (3, 0)]),
            ],
            Self::File => &[
                Fill(&[(-5, -7), (1, -7), (5, -3), (5, 7), (-5, 7)]),
                Line(&[(-5, -7), (1, -7), (5, -3), (5, 7), (-5, 7), (-5, -7)]),
                Line(&[(1, -7), (1, -3), (5, -3)]),
            ],
            Self::Bone => &[
                Fill(&[(-6, 6), (-4, -1), (6, -6), (1, 4)]),
                Line(&[(-6, 6), (-4, -1), (6, -6), (1, 4), (-6, 6)]),
                Line(&[(-4, -1), (1, 4)]),
            ],
            Self::WeightColours => &[
                Line(FRAME),
                Fill(&[(-2, -6), (2, -6), (2, 6), (-2, 6)]),
                Solid(&[(2, -6), (6, -6), (6, 6), (2, 6)]),
            ],
            Self::PickPoint => &[
                Dot((0, 0)),
                Ring((0, 0), 4),
                Line(&[(0, -7), (0, -4)]),
                Line(&[(0, 4), (0, 7)]),
                Line(&[(-7, 0), (-4, 0)]),
                Line(&[(4, 0), (7, 0)]),
            ],
            Self::Brush => &[
                Line(&[(6, -7), (-1, 1)]),
                Solid(&[(-3, 0), (1, 3), (-1, 6), (-7, 7), (-5, 3)]),
            ],
            Self::Eraser => &[
                Fill(&[(-7, 3), (-3, -1), (2, 4), (-1, 7), (-3, 7)]),
                Line(&[(-7, 3), (2, -6), (7, -1), (-1, 7), (-3, 7), (-7, 3)]),
                Line(&[(-3, -1), (2, 4)]),
            ],
            Self::BrushAdd => &[
                Ring((0, 0), 7),
                Line(&[(-3, 0), (3, 0)]),
                Line(&[(0, -3), (0, 3)]),
            ],
            Self::BrushSubtract => &[Ring((0, 0), 7), Line(&[(-3, 0), (3, 0)])],
            Self::BrushSet => &[
                Ring((0, 0), 7),
                Line(&[(-3, -2), (3, -2)]),
                Line(&[(-3, 2), (3, 2)]),
            ],
            Self::BrushSmooth => &[
                Ring((0, 0), 7),
                Line(&[(-4, 1), (-2, -1), (0, 0), (2, 1), (4, -1)]),
            ],
            Self::Plus => &[Line(&[(-5, 0), (5, 0)]), Line(&[(0, -5), (0, 5)])],
            Self::Minus => &[Line(&[(-5, 0), (5, 0)])],
            Self::Flood => &[
                Solid(&[(-4, 2), (4, 2), (3, 5), (0, 7), (-3, 5)]),
                Line(&[
                    (0, -7),
                    (3, -2),
                    (4, 2),
                    (3, 5),
                    (0, 7),
                    (-3, 5),
                    (-4, 2),
                    (-3, -2),
                    (0, -7),
                ]),
            ],
            Self::Smooth => &[
                Dim(&[(-7, 5), (-3, -6), (1, 5), (5, -6)]),
                Line(&[
                    (-7, 2),
                    (-5, -1),
                    (-3, -2),
                    (-1, 0),
                    (1, 2),
                    (3, 1),
                    (7, -3),
                ]),
            ],
            Self::Normalize => &[
                Line(&[(-7, -7), (7, -7)]),
                Line(&[(-7, 7), (7, 7)]),
                Solid(&[(-5, -7), (-1, -7), (-1, 7), (-5, 7)]),
                Solid(&[(1, -7), (5, -7), (5, 7), (1, 7)]),
            ],
            Self::Prune => &[
                Solid(&[(-7, -7), (-3, -7), (-3, 7), (-7, 7)]),
                Dim(&[(1, 5), (5, 5)]),
                Line(&[(0, -6), (6, 0)]),
                Line(&[(6, -6), (0, 0)]),
            ],
            Self::MirrorRight => &[
                Dim(&[(0, -7), (0, 7)]),
                Line(&[(-7, 0), (7, 0)]),
                Line(&[(4, -3), (7, 0), (4, 3)]),
            ],
            Self::MirrorLeft => &[
                Dim(&[(0, -7), (0, 7)]),
                Line(&[(-7, 0), (7, 0)]),
                Line(&[(-4, -3), (-7, 0), (-4, 3)]),
            ],
            Self::Play => &[Solid(&[(-4, -6), (6, 0), (-4, 6)])],
            Self::Pause => &[
                Solid(&[(-5, -6), (-1, -6), (-1, 6), (-5, 6)]),
                Solid(&[(1, -6), (5, -6), (5, 6), (1, 6)]),
            ],
            Self::Close => &[Line(&[(-5, -5), (5, 5)]), Line(&[(-5, 5), (5, -5)])],
            Self::Apply => &[Line(&[(-6, 1), (-2, 5), (6, -5)])],
            Self::Off => &[Ring((0, 0), 6), Line(&[(-4, 4), (4, -4)])],
            Self::Pin => &[
                Solid(&[(-3, -7), (3, -7), (5, 0), (-5, 0)]),
                Line(&[(0, 0), (0, 7)]),
            ],
            Self::Unpin => &[
                Dim(&[(-3, -7), (3, -7), (5, 0), (-5, 0), (-3, -7)]),
                Dim(&[(0, 0), (0, 7)]),
                Line(&[(-6, 6), (6, -6)]),
            ],
            Self::Capsule => &[
                Arc((0, -3), 4, 180, 360),
                Arc((0, 3), 4, 0, 180),
                Line(&[(-4, -3), (-4, 3)]),
                Line(&[(4, -3), (4, 3)]),
                Dim(&[(-4, -3), (4, -3)]),
                Dim(&[(-4, 3), (4, 3)]),
            ],
        }
    }

    /// Draws the icon in the middle of `rect`, `side` wide.
    pub(super) fn paint(
        self,
        painter: &egui::Painter,
        rect: egui::Rect,
        side: f32,
        colour: Color32,
    ) {
        let unit = side / 16.0;
        let centre = rect.center();
        let at = |(x, y): Point| centre + egui::vec2(f32::from(x), f32::from(y)) * unit;
        let points = |row: &[Point]| row.iter().copied().map(at).collect::<Vec<_>>();
        let width = (side / 12.0).clamp(1.0, 2.0);
        let stroke = egui::Stroke::new(width, colour);
        let filled = |row: &[Point], colour| {
            egui::Shape::convex_polygon(points(row), colour, egui::Stroke::NONE)
        };
        for ink in self.ink() {
            painter.add(match *ink {
                Line(row) => egui::Shape::line(points(row), stroke),
                Dim(row) => egui::Shape::line(points(row), (width, colour.gamma_multiply(0.5))),
                Fill(row) => filled(row, colour.gamma_multiply(0.25)),
                Solid(row) => filled(row, colour),
                Dot(point) => egui::Shape::circle_filled(at(point), width * 1.15, colour),
                Ring(point, radius) => {
                    egui::Shape::circle_stroke(at(point), f32::from(radius) * unit, stroke)
                }
                Arc(point, radius, from, to) => egui::Shape::line(
                    (0..=16)
                        .map(|step| {
                            let turn = f32::from(step as i16) / 16.0;
                            let angle = f32::from(from) + f32::from(to - from) * turn;
                            let (sin, cos) = angle.to_radians().sin_cos();
                            at(point) + egui::vec2(cos, sin) * f32::from(radius) * unit
                        })
                        .collect(),
                    stroke,
                ),
            });
        }
    }
}
