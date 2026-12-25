//! Places on the skin by name. Every playable body reads the same tattoo sheet, so a place
//! has the same spot on the sheet whoever wears it; the sheet's UVs lead back to the skin.
use super::*;

/// Places on a body, with their spots on the body's tattoo sheet. Left and right are the
/// character's own.
const BODY_SPOTS: [(&str, [f32; 2]); 52] = [
    ("throat", [0.2793, 0.7729]),
    ("nape", [0.1465, 0.8164]),
    ("middle_chest", [0.5005, 0.6501]),
    ("stomach", [0.5005, 0.7966]),
    ("upper_back", [0.5005, 0.4015]),
    ("lower_back", [0.5005, 0.1936]),
    ("left_neck", [0.0697, 0.8059]),
    ("right_neck", [0.2232, 0.8059]),
    ("left_collarbone", [0.0536, 0.8293]),
    ("right_collarbone", [0.2393, 0.8293]),
    ("left_chest", [0.5674, 0.6492]),
    ("right_chest", [0.4332, 0.6492]),
    ("left_shoulder", [0.6272, 0.5111]),
    ("right_shoulder", [0.3733, 0.5111]),
    ("left_shoulder_blade", [0.5907, 0.3883]),
    ("right_shoulder_blade", [0.4101, 0.3883]),
    ("left_ribs", [0.6693, 0.7372]),
    ("right_ribs", [0.3312, 0.7372]),
    ("left_hip", [0.6536, 0.8833]),
    ("right_hip", [0.3469, 0.8833]),
    ("left_upper_arm", [0.7221, 0.5033]),
    ("right_upper_arm", [0.2784, 0.5033]),
    ("left_inner_upper_arm", [0.7309, 0.3774]),
    ("right_inner_upper_arm", [0.2697, 0.3774]),
    ("left_elbow", [0.8195, 0.4556]),
    ("right_elbow", [0.1810, 0.4552]),
    ("left_forearm", [0.8938, 0.4930]),
    ("right_forearm", [0.1068, 0.4930]),
    ("left_inner_forearm", [0.8960, 0.4045]),
    ("right_inner_forearm", [0.1043, 0.4046]),
    ("left_wrist", [0.9723, 0.4885]),
    ("right_wrist", [0.0281, 0.4885]),
    ("left_back_of_hand", [0.8092, 0.8811]),
    ("right_back_of_hand", [0.9120, 0.8811]),
    ("left_palm", [0.7883, 0.6549]),
    ("right_palm", [0.9328, 0.6549]),
    ("left_thigh", [0.7986, 0.0615]),
    ("right_thigh", [0.2019, 0.0615]),
    ("left_outer_thigh", [0.8689, 0.0457]),
    ("right_outer_thigh", [0.1316, 0.0457]),
    ("left_back_of_thigh", [0.9141, 0.0599]),
    ("right_back_of_thigh", [0.0867, 0.0599]),
    ("left_knee", [0.8240, 0.1674]),
    ("right_knee", [0.1766, 0.1674]),
    ("left_shin", [0.8342, 0.2569]),
    ("right_shin", [0.1663, 0.2569]),
    ("left_calf", [0.9145, 0.2296]),
    ("right_calf", [0.0860, 0.2296]),
    ("left_ankle", [0.8893, 0.3677]),
    ("right_ankle", [0.1115, 0.3677]),
    ("left_foot", [0.6646, 0.1214]),
    ("right_foot", [0.3359, 0.1214]),
];

/// Places on a face, with their spots on the face's tattoo sheet.
const FACE_SPOTS: [(&str, [f32; 2]); 16] = [
    ("forehead", [0.4998, 0.1360]),
    ("between_brows", [0.4998, 0.3052]),
    ("nose", [0.4998, 0.4403]),
    ("chin", [0.4998, 0.8110]),
    ("left_eyebrow", [0.6416, 0.2600]),
    ("right_eyebrow", [0.3592, 0.2599]),
    ("left_temple", [0.8066, 0.3051]),
    ("right_temple", [0.1947, 0.3053]),
    ("left_under_eye", [0.6479, 0.4482]),
    ("right_under_eye", [0.3526, 0.4479]),
    ("left_cheekbone", [0.7536, 0.4917]),
    ("right_cheekbone", [0.2493, 0.4905]),
    ("left_cheek", [0.6986, 0.5877]),
    ("right_cheek", [0.2994, 0.5860]),
    ("left_jaw", [0.7397, 0.7829]),
    ("right_jaw", [0.2572, 0.7811]),
];

impl TattooView {
    pub(super) fn spots(&self) -> &'static [(&'static str, [f32; 2])] {
        match self.kind() {
            Some(TattooKind::Face) => &FACE_SPOTS,
            _ => &BODY_SPOTS,
        }
    }

    /// The skin at a named place, or `None` for a name this body or face does not have.
    pub(super) fn spot(&self, name: &str) -> Option<SurfaceHit> {
        let (_, uv) = self.spots().iter().find(|(spot, _)| *spot == name)?;
        skin_at_sheet_uv(self.skin.as_deref()?, *uv)
    }
}

/// The skin that wears a point of the tattoo sheet, or the skin whose UVs come nearest.
pub(super) fn skin_at_sheet_uv(parts: &[SkinPart], uv: [f32; 2]) -> Option<SurfaceHit> {
    let flat = |uv: [f32; 2]| Vec3::new(uv[0], uv[1], 0.0);
    let mut best: Option<SurfaceHit> = None;
    for part in parts {
        for triangle in part.indices.chunks_exact(3) {
            let [a, b, c] = [0, 1, 2].map(|slot| triangle[slot] as usize);
            let corner = |index: usize| {
                Some((
                    flat(*part.sheet_uvs.get(index)?),
                    Vec3::from_array(*part.positions.get(index)?),
                    Vec3::from_array(*part.normals.get(index)?),
                ))
            };
            let (Some(a), Some(b), Some(c)) = (corner(a), corner(b), corner(c)) else {
                continue;
            };
            let [u, v, w] = nearest_on_triangle(flat(uv), a.0, b.0, c.0);
            let distance = (a.0 * u + b.0 * v + c.0 * w).distance(flat(uv));
            if !distance.is_finite() || best.is_some_and(|hit| hit.distance <= distance) {
                continue;
            }
            best = Some(SurfaceHit {
                position: a.1 * u + b.1 * v + c.1 * w,
                normal: (a.2 * u + b.2 * v + c.2 * w).normalize_or(Vec3::Z),
                distance,
            });
        }
    }
    best
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_place_lies_on_the_sheet_and_every_left_has_its_right() {
        for spots in [&BODY_SPOTS[..], &FACE_SPOTS[..]] {
            for (name, uv) in spots {
                assert!(uv.iter().all(|value| (0.0..1.0).contains(value)), "{name}");
                assert_eq!(spots.iter().filter(|(other, _)| other == name).count(), 1);
                let Some(rest) = name.strip_prefix("left_") else {
                    continue;
                };
                let other = format!("right_{rest}");
                let (_, right) = spots.iter().find(|(name, _)| *name == other).unwrap();
                // Both halves of the sheet are laid out alike, reflected.
                assert!((right[1] - uv[1]).abs() < 0.003, "{name}");
            }
        }
    }

    #[test]
    fn a_point_of_the_sheet_leads_back_to_the_skin_that_wears_it() {
        let part = SkinPart {
            submesh: 0,
            positions: vec![[1.0, 0.0, 0.0], [3.0, 0.0, 0.0], [1.0, 2.0, 0.0]],
            normals: vec![[0.0, 0.0, 1.0]; 3],
            skin_uvs: vec![[0.0, 0.0]; 3],
            sheet_uvs: vec![[0.5, 0.5], [0.7, 0.5], [0.5, 0.7]],
            indices: vec![0, 1, 2],
        };
        let hit = skin_at_sheet_uv(&[part], [0.55, 0.6]).unwrap();
        assert!(hit.position.abs_diff_eq(Vec3::new(1.5, 1.0, 0.0), 1e-5));
        assert!(hit.distance < 1e-6 && hit.normal == Vec3::Z);
        assert!(skin_at_sheet_uv(&[], [0.5, 0.5]).is_none());
    }
}
