//! Both arms out of the way while designs are placed. A body stands with its arms beside it,
//! so they cover its ribs and hips from the side. Only the view changes: the arms stay in the
//! mesh, and what lies on them stays in the tattoo sheet.
use super::spots::skin_at_sheet_uv;
use super::*;

/// For the left arm, which is at +X, and the right one: where the tattoo sheet has the upper
/// arm just below the armpit and where it has the forearm. Every body reads the sheet with
/// the same layout.
const ARMS: [(f32, [[f32; 2]; 2]); 2] = [
    (1.0, [[0.70, 0.5], [0.80, 0.5]]),
    (-1.0, [[0.30, 0.5], [0.20, 0.5]]),
];

/// How far from the straight cut its edge may move to follow the mesh.
const CUT_SLACK: f32 = 0.05;

pub(super) struct HiddenArms {
    /// The triangles left out of the view, by part.
    pub faces: Vec<(u32, Vec<u32>)>,
    /// The skin that is still in view, for the pointer.
    pub rest: Vec<SkinPart>,
}

/// The triangles of one arm with its hand, counted over all parts: everything beyond a cut
/// straight across the upper arm.
fn arm(
    parts: &[SkinPart],
    surface: &SkinSurface,
    side: f32,
    [cut, forearm]: [[f32; 2]; 2],
) -> Option<Vec<u32>> {
    let on_sheet = |uv| skin_at_sheet_uv(parts, uv).filter(|hit| hit.distance < 0.02);
    let (cut, forearm) = (on_sheet(cut)?, on_sheet(forearm)?);
    let limb = find_limb(parts, cut.position, cut.normal)?;
    let beyond = |point: Vec3| (point - limb.point).dot(limb.axis);
    let way = beyond(forearm.position).signum();
    let found = surface.spread(surface.triangle_at(forearm.position)?, |middle| {
        beyond(middle) * way > 0.0
    });
    let found = surface.even_edge(found, |middle| beyond(middle).abs() < CUT_SLACK);
    // An arm never crosses the body's middle: then the cut did not go through it.
    found
        .iter()
        .filter_map(|triangle| surface.middle(*triangle))
        .all(|middle| middle.x * side > 0.0)
        .then_some(found)
}

pub(super) fn find_arms(parts: &[SkinPart], surface: &SkinSurface) -> Option<HiddenArms> {
    let mut hidden = HashSet::new();
    for (side, places) in ARMS {
        hidden.extend(arm(parts, surface, side, places)?);
    }
    let mut count = 0_u32;
    let mut arms = HiddenArms {
        faces: Vec::new(),
        rest: Vec::new(),
    };
    for part in parts {
        let mut faces = Vec::new();
        let mut rest = part.clone();
        rest.indices.clear();
        for (face, triangle) in part.indices.chunks_exact(3).enumerate() {
            if hidden.contains(&count) {
                faces.push(face as u32);
            } else {
                rest.indices.extend(triangle);
            }
            count += 1;
        }
        arms.faces.push((part.submesh, faces));
        arms.rest.push(rest);
    }
    Some(arms)
}

impl TattooView {
    pub fn arms_hidden(&self) -> bool {
        self.arms.is_some()
    }

    /// The triangles left out of the view, by part.
    pub fn hidden_faces(&self) -> &[(u32, Vec<u32>)] {
        self.arms.as_ref().map_or(&[], |arms| &arms.faces)
    }

    /// The skin the pointer can reach.
    pub(super) fn skin_in_view(&self) -> Option<&[SkinPart]> {
        match &self.arms {
            Some(arms) => Some(&arms.rest),
            None => self.skin.as_deref().map(Vec::as_slice),
        }
    }

    /// Whether the skin at a place on the body is in view: a frame around ink on a hidden arm
    /// would hang in the air.
    pub(super) fn skin_shown_at(&self, point: Vec3) -> bool {
        self.arms.as_ref().is_none_or(|arms| {
            nearest_on_skin(&arms.rest, point).is_some_and(|hit| hit.distance < 0.01)
        })
    }

    fn arms_of_this_body(&self) -> Option<HiddenArms> {
        find_arms(self.skin.as_deref()?, &self.surface())
    }
}

impl LabApplication {
    /// Take both arms out of the view, or bring them back.
    pub(super) fn show_tattoo_arms(&mut self, shown: bool) -> Result<(), String> {
        if shown != self.cdmw_tattoo.arms_hidden() {
            return Ok(());
        }
        let arms = if shown {
            None
        } else if self.cdmw_tattoo.kind() == Some(TattooKind::Face) {
            return Err("A face has no arms to hide.".to_owned());
        } else if self.cdmw_busy() {
            // What is selected on the arms is let go, which is an edit of its own.
            return Err("Wait for the edit to finish.".to_owned());
        } else {
            let found = self.cdmw_tattoo.arms_of_this_body();
            Some(found.ok_or("The arms of this body could not be found.")?)
        };
        self.cdmw_tattoo.arms = arms;
        self.sync_island_visibility();
        // Also leaves the arms out of what the other tools have selected.
        self.set_cdmw_part_visibility(Vec::new(), true);
        Ok(())
    }

    /// The body changed under hidden arms: find them on it again.
    pub(super) fn refresh_tattoo_arms(&mut self) {
        if self.cdmw_tattoo.arms_hidden() {
            self.cdmw_tattoo.arms = self.cdmw_tattoo.arms_of_this_body();
            self.publish_mesh_snapshot();
        }
    }
}
