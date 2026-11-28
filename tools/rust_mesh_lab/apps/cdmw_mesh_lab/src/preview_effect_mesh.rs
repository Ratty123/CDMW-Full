//! Prepare immutable particle geometry alongside the cancellable scene load.
use crate::preview_effect_lightning::LightningMaterial;
use cdmw_render_wgpu::{EffectLightningMaterial, EffectMeshAsset, EffectMeshVertex};
use glam::Vec3;
use serde_json::Value;

#[derive(Debug, Default)]
pub(crate) struct EffectMeshes(pub Vec<Option<EffectMeshAsset>>);

impl EffectMeshes {
    pub fn read(scene: &Value, cancelled: &dyn Fn() -> bool) -> Result<Self, String> {
        let mut result = Self::default();
        if let Some(emitters) = scene["effects_overlay"]["emitters"].as_array() {
            for emitter in emitters.iter().take(2048) {
                if cancelled() {
                    return Err("Preview load cancelled".into());
                }
                result.0.push(read_asset(emitter, cancelled)?);
            }
        }
        Ok(result)
    }
}

fn vector<const N: usize>(value: &Value) -> Option<[f32; N]> {
    let values = value.as_array()?;
    if values.len() < N {
        return None;
    }
    let mut result = [0.; N];
    for (out, value) in result.iter_mut().zip(values) {
        *out = value.as_f64()? as f32;
        if !out.is_finite() {
            return None;
        }
    }
    Some(result)
}

fn compute_smooth_normals(positions: &[[f32; 3]], indices: &[u32]) -> Vec<[f32; 3]> {
    let mut accum = vec![Vec3::ZERO; positions.len()];
    for tri in indices.chunks_exact(3) {
        let a = Vec3::from_array(positions[tri[0] as usize]);
        let b = Vec3::from_array(positions[tri[1] as usize]);
        let c = Vec3::from_array(positions[tri[2] as usize]);
        let cross = (b - a).cross(c - a);
        for &idx in tri {
            accum[idx as usize] += cross;
        }
    }
    accum
        .into_iter()
        .map(|n| n.normalize_or(Vec3::Y).to_array())
        .collect()
}

fn read_asset(e: &Value, cancelled: &dyn Fn() -> bool) -> Result<Option<EffectMeshAsset>, String> {
    if e["kind"] != "mesh" {
        return Ok(None);
    }
    let is_lightning_material = e["material"]["name"]
        .as_str()
        .is_some_and(|n| n.to_ascii_lowercase().contains("lightning"));
    let is_lightning = e["blend"] == "additive"
        && e["texture"].as_str().is_none_or(str::is_empty)
        && LightningMaterial::read(e).is_some();
    let lightning_mat = if is_lightning {
        LightningMaterial::read(e)
            .expect("lightning material checked above")
            .gpu()
    } else {
        let mut standard = EffectLightningMaterial {
            parameters: [[0.0; 4]; 11],
            curves: [[0.0; 128]; 13],
        };
        standard.parameters[10][2] = 1.0;
        standard
    };
    let Some(positions_json) = e["particle_vertices"]
        .as_array()
        .filter(|v| !v.is_empty() && v.len() <= 65536)
    else {
        return Ok(None);
    };
    let Some(faces) = e["particle_faces"]
        .as_array()
        .filter(|v| !v.is_empty() && v.len() <= 131072)
    else {
        return Ok(None);
    };
    let mut positions = Vec::with_capacity(positions_json.len());
    for (i, pos_val) in positions_json.iter().enumerate() {
        if i % 256 == 0 && cancelled() {
            return Err("Preview load cancelled".into());
        }
        let Some(pos) = vector::<3>(pos_val) else {
            return Ok(None);
        };
        positions.push(pos);
    }
    let mut indices = Vec::with_capacity(faces.len() * 3);
    for (i, face) in faces.iter().enumerate() {
        if i % 256 == 0 && cancelled() {
            return Err("Preview load cancelled".into());
        }
        let Some(face) = face.as_array().filter(|v| v.len() == 3) else {
            return Ok(None);
        };
        for index in face {
            let Some(index) = index.as_u64().filter(|idx| *idx < positions.len() as u64) else {
                return Ok(None);
            };
            indices.push(index as u32);
        }
    }
    let fallback_normals = if !is_lightning {
        Some(compute_smooth_normals(&positions, &indices))
    } else {
        None
    };
    let mut vertices = Vec::with_capacity(positions.len());
    for (i, position) in positions.into_iter().enumerate() {
        let normal = match vector::<3>(&e["particle_normals"][i]) {
            Some(n) if is_lightning || Vec3::from_array(n).length_squared() > 1.0e-6 => n,
            _ => {
                if is_lightning {
                    return Ok(None);
                }
                fallback_normals.as_ref().unwrap()[i]
            }
        };
        let uv = match vector::<2>(&e["particle_uvs"][i]) {
            Some(uv) => uv,
            None if is_lightning => return Ok(None),
            None => [0.0, 0.0],
        };
        let controls = if !is_lightning && is_lightning_material {
            [1.0, 1.0, 1.0, 1.0]
        } else {
            match vector::<3>(&e["particle_colors"][i]) {
                Some(c) => [c[0], c[1], c[2], 1.0],
                None if is_lightning => return Ok(None),
                None => [1.0, 1.0, 1.0, 1.0],
            }
        };
        vertices.push(EffectMeshVertex {
            position,
            normal,
            uv,
            controls,
        });
    }
    Ok(Some(EffectMeshAsset {
        vertices,
        indices,
        lightning: lightning_mat,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn only_complete_supported_meshes_enter_the_cached_gpu_path() {
        let mut e = json!({"kind":"mesh", "blend":"additive", "texture":"",
            "material":{"name":"EffectTest_Lightning","values":{"_materialFlags":16384}},
            "particle_vertices":[[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]],
            "particle_normals":[]});
        e["particle_normals"] = json!([[0., 0., 1.], [0., 0., 1.], [0., 0., 1.]]);
        e["particle_colors"] = json!([[1., 1., 1.], [1., 1., 1.], [1., 1., 1.]]);
        e["particle_uvs"] = json!([[0., 0.], [1., 0.], [0., 1.]]);
        e["particle_faces"] = json!([[0, 1, 2]]);
        let asset = read_asset(&e, &|| false).unwrap().unwrap();
        assert_eq!(asset.indices, [0, 1, 2]);
        assert_eq!(asset.vertices.len(), 3);
        assert_eq!(asset.lightning.parameters[10][2], 0.0);
        assert!(read_asset(&e, &|| true).is_err());
        e["particle_faces"] = json!([[0, 1, 3]]);
        assert!(read_asset(&e, &|| false).unwrap().is_none());
        // Textured / alpha general mesh enters the standard instanced GPU mesh path cleanly.
        e["particle_faces"] = json!([[0, 1, 2]]);
        e["texture"] = json!("textured-mesh.dds");
        e["blend"] = json!("alpha");
        let standard = read_asset(&e, &|| false).unwrap().unwrap();
        assert_eq!(standard.lightning.parameters[10][2], 1.0);
        // Even without authored normals/colors, smooth normals and white tint are synthesized.
        let bare = json!({"kind":"mesh", "blend":"alpha", "texture":"mesh.dds",
            "particle_vertices":[[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]],
            "particle_faces":[[0,1,2]]});
        let bare_asset = read_asset(&bare, &|| false).unwrap().unwrap();
        assert_eq!(bare_asset.lightning.parameters[10][2], 1.0);
        assert_eq!(bare_asset.vertices[0].controls, [1.0, 1.0, 1.0, 1.0]);
        assert!((bare_asset.vertices[0].normal[2] - 1.0).abs() < 1e-4);
    }
}
