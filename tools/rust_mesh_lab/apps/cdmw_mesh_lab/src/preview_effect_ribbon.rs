//! Connected cubic B-spline ribbons (`_geometryType == 4`) and beams (`_geometryType == 6`).
use cdmw_render_wgpu::{EffectBillboardInstance, EffectBlendMode, EffectParticleMaterial};
use glam::{Mat4, Vec3};

#[derive(Debug, Clone, Copy)]
pub(crate) struct RibbonNode {
    pub position: Vec3,
    pub radius: f32,
    pub colour: [f32; 4],
    pub spawn_group: u32,
    pub age: f32,
    pub material: EffectParticleMaterial,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct RibbonGeometryParams {
    pub texture_index: usize,
    pub texture_channel: i32,
    pub blend: EffectBlendMode,
    pub uv_rect: [f32; 4],
    pub sequence_info: [f32; 4],
    pub fourpack_quad: bool,
    pub triangle_flipbook: bool,
    pub frame_blend: f32,
    pub gpu_rendering_flags: u64,
    pub segment_count: usize,
    pub average_distance: Vec3,
    pub camera_forward: Vec3,
    pub camera_right: Vec3,
    pub camera_up: Vec3,
    pub model_matrix: Mat4,
    pub max_instances: usize,
    pub flipbook_vertical: bool,
}

fn eval_cubic_bspline(p0: Vec3, p1: Vec3, p2: Vec3, p3: Vec3, t: f32) -> Vec3 {
    let t2 = t * t;
    let t3 = t2 * t;
    let w0 = (1.0 - t).powi(3) / 6.0;
    let w1 = (3.0 * t3 - 6.0 * t2 + 4.0) / 6.0;
    let w2 = (-3.0 * t3 + 3.0 * t2 + 3.0 * t + 1.0) / 6.0;
    let w3 = t3 / 6.0;
    p0 * w0 + p1 * w1 + p2 * w2 + p3 * w3
}

fn lerp_colour(a: [f32; 4], b: [f32; 4], t: f32) -> [f32; 4] {
    [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
        a[3] + (b[3] - a[3]) * t,
    ]
}

fn push_quad_as_triangles(
    out: &mut Vec<EffectBillboardInstance>,
    p00: Vec3,
    p01: Vec3,
    p10: Vec3,
    p11: Vec3,
    uv00: [f32; 2],
    uv01: [f32; 2],
    uv10: [f32; 2],
    uv11: [f32; 2],
    colour: [f32; 4],
    params: RibbonGeometryParams,
    material: EffectParticleMaterial,
) {
    let push_tri = |dst: &mut Vec<EffectBillboardInstance>,
                    a: Vec3,
                    b: Vec3,
                    c: Vec3,
                    uva: [f32; 2],
                    uvb: [f32; 2],
                    uvc: [f32; 2]| {
        if dst.len() >= params.max_instances {
            return;
        }
        let ab = b - a;
        let ac = c - a;
        if ab.cross(ac).length_squared() <= 1.0e-12 {
            return;
        }
        let map_uv = |u: [f32; 2]| -> [f32; 2] {
            if params.triangle_flipbook {
                u
            } else {
                [
                    params.uv_rect[0] + params.uv_rect[2] * u[0],
                    params.uv_rect[1] + params.uv_rect[3] * u[1],
                ]
            }
        };
        let mua = map_uv(uva);
        let mub = map_uv(uvb);
        let muc = map_uv(uvc);
        dst.push(EffectBillboardInstance {
            center: a.to_array(),
            axis_right: ab.to_array(),
            axis_up: ac.to_array(),
            colour,
            uv_rect: params.uv_rect,
            texture_channel: params.texture_channel,
            frame_blend: params.frame_blend,
            triangle_uvs: Some([mua, mub, muc]),
            texture_index: params.texture_index,
            blend: params.blend,
            depth: 0.0,
            material,
            sequence_info: params.sequence_info,
            fourpack_quad: params.fourpack_quad,
            triangle_flipbook: params.triangle_flipbook,
        });
    };
    push_tri(out, p00, p10, p01, uv00, uv10, uv01);
    push_tri(out, p10, p11, p01, uv10, uv11, uv01);
}

/// Emit connected cubic B-spline ribbons from ordered nodes (oldest -> newest).
pub(crate) fn append_ribbons(
    out: &mut Vec<EffectBillboardInstance>,
    nodes: &[RibbonNode],
    params: RibbonGeometryParams,
) {
    if nodes.is_empty() || out.len() >= params.max_instances {
        return;
    }
    let split_by_group = (params.gpu_rendering_flags & 0x80) != 0;
    let axis_aligned = (params.gpu_rendering_flags & 0x40) != 0;
    let subdivisions = params.segment_count.clamp(1, 8);

    // Group contiguous nodes when 0x80 separates distinct bursts / spawn strands.
    let mut strands: Vec<Vec<RibbonNode>> = Vec::new();
    for node in nodes {
        if let Some(last) = strands.last_mut() {
            if !split_by_group || last[0].spawn_group == node.spawn_group {
                last.push(*node);
            } else {
                strands.push(vec![*node]);
            }
        } else {
            strands.push(vec![*node]);
        }
    }

    for mut strand in strands {
        if out.len() >= params.max_instances {
            break;
        }
        strand.sort_by(|a, b| b.age.total_cmp(&a.age));
        // If all vertices sit on the origin (infinite-life stationary flame chain), expand along average_distance per segment.
        if strand.len() >= 2 {
            let span = (strand.last().unwrap().position - strand[0].position).length();
            if span <= 1.0e-4 && params.average_distance.length_squared() > 1.0e-6 {
                let step = params.model_matrix.transform_vector3(params.average_distance);
                for (i, item) in strand.iter_mut().enumerate() {
                    item.position += step * (i as f32);
                }
            }
        } else if strand.len() == 1 && params.average_distance.length_squared() > 1.0e-6 {
            let mut end = strand[0];
            end.position += params.model_matrix.transform_vector3(params.average_distance);
            strand.push(end);
        }
        if strand.len() < 2 {
            continue;
        }

        // Uniform cubic B-spline subdivision across control nodes with clamped endpoints.
        let mut spine: Vec<(Vec3, f32, [f32; 4], EffectParticleMaterial)> = Vec::new();
        let n = strand.len();
        let at = |idx: isize| -> &RibbonNode {
            let clamped = idx.clamp(0, n as isize - 1) as usize;
            &strand[clamped]
        };
        let spans = n - 1;
        for span_idx in 0..spans {
            let p0 = at(span_idx as isize - 1);
            let p1 = at(span_idx as isize);
            let p2 = at(span_idx as isize + 1);
            let p3 = at(span_idx as isize + 2);
            let steps = if span_idx + 1 == spans {
                subdivisions + 1
            } else {
                subdivisions
            };
            for step in 0..steps {
                let t = step as f32 / subdivisions as f32;
                let pos = eval_cubic_bspline(p0.position, p1.position, p2.position, p3.position, t);
                let rad = (p1.radius + (p2.radius - p1.radius) * t).max(0.001);
                let col = lerp_colour(p1.colour, p2.colour, t);
                spine.push((pos, rad, col, p1.material));
            }
        }
        if spine.len() < 2 {
            continue;
        }

        let total = (spine.len() - 1) as f32;
        let compute_side = |idx: usize| -> Vec3 {
            let prev = if idx == 0 { spine[0].0 } else { spine[idx - 1].0 };
            let next = if idx + 1 >= spine.len() {
                spine[spine.len() - 1].0
            } else {
                spine[idx + 1].0
            };
            let tangent = (next - prev).normalize_or(Vec3::Y);
            let _ = (axis_aligned, params.camera_up);
            tangent
                .cross(params.camera_forward)
                .normalize_or(params.camera_right)
        };

        let mut prev_pos = spine[0].0;
        let mut prev_side = compute_side(0) * (spine[0].1 * 0.5);
        for (idx, &(cur_pos, cur_rad, cur_col, mat)) in spine.iter().enumerate().skip(1) {
            let cur_side = compute_side(idx) * (cur_rad * 0.5);
            let u0 = (idx - 1) as f32 / total;
            let u1 = idx as f32 / total;
            let (uv00, uv01, uv10, uv11) = if params.flipbook_vertical {
                (
                    [0.0, 1.0 - u0],
                    [1.0, 1.0 - u0],
                    [0.0, 1.0 - u1],
                    [1.0, 1.0 - u1],
                )
            } else {
                ([u0, 0.0], [u0, 1.0], [u1, 0.0], [u1, 1.0])
            };
            push_quad_as_triangles(
                out,
                prev_pos - prev_side,
                prev_pos + prev_side,
                cur_pos - cur_side,
                cur_pos + cur_side,
                uv00,
                uv01,
                uv10,
                uv11,
                cur_col,
                params,
                mat,
            );
            prev_pos = cur_pos;
            prev_side = cur_side;
        }
    }
}

/// Emit continuous crossed-card geometry for `_geometryType == 6` beam emitters.
pub(crate) fn append_continuous_beam(
    out: &mut Vec<EffectBillboardInstance>,
    origin: Vec3,
    beam_delta: Vec3,
    width: f32,
    jitter: f32,
    seed: f32,
    colour: [f32; 4],
    material: EffectParticleMaterial,
    params: RibbonGeometryParams,
) {
    append_arched_beam(
        out,
        origin,
        beam_delta,
        Vec3::ZERO,
        1.0,
        width,
        jitter,
        seed,
        colour,
        material,
        params,
    );
}

/// Emit continuous crossed-card geometry with an optional `ParticleSimulationBeamExtension` curve arch.
#[allow(clippy::too_many_arguments)]
pub(crate) fn append_arched_beam(
    out: &mut Vec<EffectBillboardInstance>,
    origin: Vec3,
    beam_delta: Vec3,
    arch: Vec3,
    curve_power: f32,
    width: f32,
    jitter: f32,
    seed: f32,
    colour: [f32; 4],
    material: EffectParticleMaterial,
    params: RibbonGeometryParams,
) {
    let segments = params.segment_count.clamp(6, 24);
    let world_len = beam_delta.length().max(0.05);
    let forward_dir = beam_delta.normalize_or(Vec3::Y);
    let side_a = forward_dir
        .cross(params.camera_forward)
        .normalize_or(params.camera_right);
    let side_b = forward_dir.cross(side_a).normalize_or(params.camera_up);
    let has_arch = arch.length_squared() > 1.0e-8;
    let power = curve_power.clamp(0.1, 4.0);

    let mut nodes_pos = Vec::with_capacity(segments + 1);
    for s in 0..=segments {
        let frac = s as f32 / segments as f32;
        let hash = ((seed + s as f32 * 5.19).sin() * 43_758.547).fract() * 2.0 - 1.0;
        let sin_arc = (std::f32::consts::PI * frac).sin().max(0.0);
        let arch_weight = if has_arch { sin_arc.powf(power) } else { 0.0 };
        let p = origin
            + beam_delta * frac
            + arch * arch_weight
            + side_a * hash * world_len * jitter * sin_arc;
        let taper = 0.25 + 0.85 * sin_arc.powf(0.5);
        nodes_pos.push((p, width * taper * 0.5, frac));
    }

    let mut node_axes = Vec::with_capacity(segments + 1);
    for s in 0..=segments {
        let prev = nodes_pos[s.saturating_sub(1)].0;
        let next = nodes_pos[(s + 1).min(segments)].0;
        let seg_dir = (next - prev).normalize_or(forward_dir);
        let seg_side_a = seg_dir.cross(params.camera_forward).normalize_or(side_a);
        let seg_side_b = seg_dir.cross(seg_side_a).normalize_or(side_b);
        node_axes.push([seg_side_a, seg_side_b]);
    }

    for card_idx in 0..2 {
        for s in 0..segments {
            if out.len() >= params.max_instances {
                break;
            }
            let (p0, r0, u0) = nodes_pos[s];
            let (p1, r1, u1) = nodes_pos[s + 1];
            let card0 = node_axes[s][card_idx];
            let card1 = node_axes[s + 1][card_idx];
            let (uv00, uv01, uv10, uv11) = if params.flipbook_vertical {
                (
                    [0.0, 1.0 - u0],
                    [1.0, 1.0 - u0],
                    [0.0, 1.0 - u1],
                    [1.0, 1.0 - u1],
                )
            } else {
                ([u0, 0.0], [u0, 1.0], [u1, 0.0], [u1, 1.0])
            };
            push_quad_as_triangles(
                out,
                p0 - card0 * r0,
                p0 + card0 * r0,
                p1 - card1 * r1,
                p1 + card1 * r1,
                uv00,
                uv01,
                uv10,
                uv11,
                colour,
                params,
                material,
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_params(flags: u64, segment_count: usize) -> RibbonGeometryParams {
        RibbonGeometryParams {
            texture_index: 0,
            texture_channel: -1,
            blend: EffectBlendMode::Additive,
            uv_rect: [0.0, 0.0, 1.0, 1.0],
            sequence_info: [0.0; 4],
            fourpack_quad: false,
            triangle_flipbook: false,
            frame_blend: 0.0,
            gpu_rendering_flags: flags,
            segment_count,
            average_distance: Vec3::ZERO,
            camera_forward: Vec3::NEG_Z,
            camera_right: Vec3::X,
            camera_up: Vec3::Y,
            model_matrix: Mat4::IDENTITY,
            max_instances: 512,
            flipbook_vertical: false,
        }
    }

    #[test]
    fn bspline_ribbon_generates_continuous_triangles_and_monotonic_uvs() {
        let mut out = Vec::new();
        let nodes: Vec<RibbonNode> = (0..4)
            .map(|i| RibbonNode {
                position: Vec3::new(i as f32, (i as f32 * 0.7).sin(), 0.0),
                radius: 0.25,
                colour: [1.0, 0.5, 0.2, 1.0],
                spawn_group: 0,
                age: (3 - i) as f32 * 0.2,
                material: EffectParticleMaterial::default(),
            })
            .collect();
        append_ribbons(&mut out, &nodes, test_params(0, 3));
        // 3 spans * 3 subdivisions * 2 triangles = 18 triangles.
        assert_eq!(out.len(), 18);
        assert!(out[0].triangle_uvs.is_some());
        let first_u = out[0].triangle_uvs.unwrap()[0][0];
        let last_u = out.last().unwrap().triangle_uvs.unwrap()[1][0];
        assert!(last_u > first_u);
    }

    #[test]
    fn spawn_group_flag_separates_independent_strands() {
        let mut out = Vec::new();
        let nodes = vec![
            RibbonNode {
                position: Vec3::new(0.0, 0.0, 0.0),
                radius: 0.2,
                colour: [1.0; 4],
                spawn_group: 1,
                age: 0.4,
                material: EffectParticleMaterial::default(),
            },
            RibbonNode {
                position: Vec3::new(1.0, 0.0, 0.0),
                radius: 0.2,
                colour: [1.0; 4],
                spawn_group: 1,
                age: 0.2,
                material: EffectParticleMaterial::default(),
            },
            RibbonNode {
                position: Vec3::new(5.0, 5.0, 0.0),
                radius: 0.2,
                colour: [1.0; 4],
                spawn_group: 2,
                age: 0.4,
                material: EffectParticleMaterial::default(),
            },
            RibbonNode {
                position: Vec3::new(6.0, 5.0, 0.0),
                radius: 0.2,
                colour: [1.0; 4],
                spawn_group: 2,
                age: 0.2,
                material: EffectParticleMaterial::default(),
            },
        ];
        append_ribbons(&mut out, &nodes, test_params(0x80, 1));
        // Two separate 1-span strands -> 2 * 2 = 4 triangles (no bridge across x=1 -> x=5!).
        assert_eq!(out.len(), 4);
        assert!(out.iter().all(|tri| tri.axis_right[0].abs() < 2.0));
    }

    #[test]
    fn continuous_beam_emits_crossed_quads() {
        let mut out = Vec::new();
        append_continuous_beam(
            &mut out,
            Vec3::ZERO,
            Vec3::Y * 2.0,
            0.2,
            0.1,
            1.0,
            [0.8, 0.9, 1.0, 1.0],
            EffectParticleMaterial::default(),
            test_params(0, 6),
        );
        // 2 orthogonal cards * 6 segments * 2 triangles = 24 triangles.
        assert_eq!(out.len(), 24);
    }

    #[test]
    fn continuous_beam_flipbook_preserves_unremapped_vertical_uvs() {
        let mut out = Vec::new();
        let mut params = test_params(0, 6);
        params.uv_rect = [0.125, 0.0, 0.125, 1.0];
        params.sequence_info = [8.0, 1.0, 1.0, 2.0];
        params.triangle_flipbook = true;
        params.flipbook_vertical = true;
        append_continuous_beam(
            &mut out,
            Vec3::ZERO,
            Vec3::Y * 2.0,
            0.2,
            0.0,
            1.0,
            [0.8, 0.9, 1.0, 1.0],
            EffectParticleMaterial::default(),
            params,
        );
        assert_eq!(out.len(), 24);
        assert!(out.iter().all(|tri| tri.triangle_flipbook));
        let first_uvs = out[0].triangle_uvs.expect("beam triangle UVs");
        // Width spans U in [0, 1] without pre-dividing by uv_rect, while length runs V: 1 -> 0.
        assert!((first_uvs[0][0] - 0.0).abs() < 1e-5);
        assert!((first_uvs[2][0] - 1.0).abs() < 1e-5);
        assert!((first_uvs[0][1] - 1.0).abs() < 1e-5);
        assert!(first_uvs[1][1] < first_uvs[0][1]);
        let last_uvs = out[out.len() / 2 - 1]
            .triangle_uvs
            .expect("end triangle UVs");
        assert!((last_uvs[0][1] - 0.0).abs() < 1e-5 || (last_uvs[1][1] - 0.0).abs() < 1e-5);
    }

    #[test]
    fn arched_beam_bows_midpoint_along_arch_and_anchors_endpoints() {
        let mut out = Vec::new();
        let mut params = test_params(1, 6);
        params.uv_rect = [0.125, 0.0, 0.125, 1.0];
        params.sequence_info = [8.0, 1.0, 1.0, 2.0];
        params.triangle_flipbook = true;
        params.flipbook_vertical = true;
        append_arched_beam(
            &mut out,
            Vec3::new(-1.0, 0.0, 0.0),
            Vec3::new(2.0, 0.0, 0.0),
            Vec3::new(0.0, 0.8, 0.0),
            0.5,
            0.4,
            0.0,
            1.0,
            [0.8, 0.9, 1.0, 1.0],
            EffectParticleMaterial::default(),
            params,
        );
        assert_eq!(out.len(), 24);
        assert!(out.iter().all(|tri| tri.triangle_flipbook));
        // Mid-segment triangles bow upward along +Y toward the arch height (0.8 m).
        let mid_tri = &out[6];
        assert!(mid_tri.center[1] > 0.5, "mid-segment should bow upward: {:?}", mid_tri.center);
        // Start vertex stays anchored near y = 0.0.
        let start_center = Vec3::from_array(out[0].center);
        assert!(start_center.x < -0.5);
        assert!(start_center.y.abs() < 0.25, "start endpoint stays near y=0: {start_center:?}");
    }
}
