//! Deterministic 3D triangle BVH for raycasting, occlusion, and AO baking.

use crate::BakeError;
use cdmw_mesh::DrawSnapshot;
use glam::{Vec2, Vec3};

const LEAF_MAX_TRIS: usize = 4;

#[derive(Debug, Clone)]
pub struct MeshTriangle {
    pub index: u32,
    pub v: [Vec3; 3],
    pub n: [Vec3; 3],
    pub uv: [Vec2; 3],
    pub material: u32,
    pub face_normal: Vec3,
    pub bounds_min: Vec3,
    pub bounds_max: Vec3,
    pub centroid: Vec3,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RayHit {
    pub t: f32,
    pub triangle_index: u32,
    pub barycentric: [f32; 3],
    pub position: Vec3,
    pub normal: Vec3,
    pub uv: Vec2,
}

#[derive(Debug, Clone)]
enum BvhNodeKind {
    Leaf { first: usize, count: usize },
    Internal { left: usize, right: usize },
}

#[derive(Debug, Clone)]
struct BvhNode {
    bounds_min: Vec3,
    bounds_max: Vec3,
    kind: BvhNodeKind,
}

#[derive(Debug, Clone)]
pub struct MeshBvh {
    triangles: Vec<MeshTriangle>,
    tri_order: Vec<usize>,
    nodes: Vec<BvhNode>,
    bounds_min: Vec3,
    bounds_max: Vec3,
}

impl MeshBvh {
    pub fn build(snapshot: &DrawSnapshot) -> Result<Self, BakeError> {
        if snapshot.indices.is_empty() || !snapshot.indices.len().is_multiple_of(3) {
            return Err(BakeError::InvalidMesh(
                "mesh indices must be a non-empty multiple of 3".to_owned(),
            ));
        }
        let vertex_count = snapshot.positions.len();
        if snapshot.normals.len() != vertex_count || snapshot.uvs.len() != vertex_count {
            return Err(BakeError::InvalidMesh(
                "mesh positions, normals, and uvs must have matching lengths".to_owned(),
            ));
        }

        let tri_count = snapshot.indices.len() / 3;
        let mut triangles = Vec::with_capacity(tri_count);
        let mut mesh_min = Vec3::splat(f32::INFINITY);
        let mut mesh_max = Vec3::splat(f32::NEG_INFINITY);

        for (tri_idx, chunk) in snapshot.indices.chunks_exact(3).enumerate() {
            let i0 = chunk[0] as usize;
            let i1 = chunk[1] as usize;
            let i2 = chunk[2] as usize;
            if i0 >= vertex_count || i1 >= vertex_count || i2 >= vertex_count {
                return Err(BakeError::InvalidMesh(format!(
                    "triangle {tri_idx} references out-of-range vertex"
                )));
            }
            let v0 = Vec3::from_array(snapshot.positions[i0]);
            let v1 = Vec3::from_array(snapshot.positions[i1]);
            let v2 = Vec3::from_array(snapshot.positions[i2]);
            let n0 = Vec3::from_array(snapshot.normals[i0]).normalize_or_zero();
            let n1 = Vec3::from_array(snapshot.normals[i1]).normalize_or_zero();
            let n2 = Vec3::from_array(snapshot.normals[i2]).normalize_or_zero();
            let uv0 = Vec2::from_array(snapshot.uvs[i0]);
            let uv1 = Vec2::from_array(snapshot.uvs[i1]);
            let uv2 = Vec2::from_array(snapshot.uvs[i2]);
            let face_normal = (v1 - v0).cross(v2 - v0).normalize_or_zero();
            let bmin = v0.min(v1).min(v2);
            let bmax = v0.max(v1).max(v2);
            mesh_min = mesh_min.min(bmin);
            mesh_max = mesh_max.max(bmax);
            let material = snapshot
                .triangle_materials
                .get(tri_idx)
                .copied()
                .unwrap_or(0);
            triangles.push(MeshTriangle {
                index: tri_idx as u32,
                v: [v0, v1, v2],
                n: [n0, n1, n2],
                uv: [uv0, uv1, uv2],
                material,
                face_normal,
                bounds_min: bmin,
                bounds_max: bmax,
                centroid: (v0 + v1 + v2) / 3.0,
            });
        }

        let mut tri_order: Vec<usize> = (0..triangles.len()).collect();
        let mut nodes = Vec::with_capacity(triangles.len() * 2);
        Self::build_node(&triangles, &mut tri_order, 0, triangles.len(), &mut nodes);

        Ok(Self {
            triangles,
            tri_order,
            nodes,
            bounds_min: mesh_min,
            bounds_max: mesh_max,
        })
    }

    fn build_node(
        triangles: &[MeshTriangle],
        tri_order: &mut [usize],
        start: usize,
        end: usize,
        nodes: &mut Vec<BvhNode>,
    ) -> usize {
        let mut bmin = Vec3::splat(f32::INFINITY);
        let mut bmax = Vec3::splat(f32::NEG_INFINITY);
        let mut cmin = Vec3::splat(f32::INFINITY);
        let mut cmax = Vec3::splat(f32::NEG_INFINITY);
        for &ti in &tri_order[start..end] {
            let tri = &triangles[ti];
            bmin = bmin.min(tri.bounds_min);
            bmax = bmax.max(tri.bounds_max);
            cmin = cmin.min(tri.centroid);
            cmax = cmax.max(tri.centroid);
        }

        let count = end - start;
        let node_idx = nodes.len();
        nodes.push(BvhNode {
            bounds_min: bmin,
            bounds_max: bmax,
            kind: BvhNodeKind::Leaf {
                first: start,
                count,
            },
        });

        if count <= LEAF_MAX_TRIS {
            return node_idx;
        }

        let extent = cmax - cmin;
        let axis = if extent.x >= extent.y && extent.x >= extent.z {
            0
        } else if extent.y >= extent.z {
            1
        } else {
            2
        };
        if extent[axis] <= 1e-6 {
            return node_idx;
        }

        tri_order[start..end]
            .sort_by(|&a, &b| triangles[a].centroid[axis].total_cmp(&triangles[b].centroid[axis]));
        let mid = start + count / 2;
        let left = Self::build_node(triangles, tri_order, start, mid, nodes);
        let right = Self::build_node(triangles, tri_order, mid, end, nodes);
        nodes[node_idx].kind = BvhNodeKind::Internal { left, right };
        node_idx
    }

    #[must_use]
    pub fn triangles(&self) -> &[MeshTriangle] {
        &self.triangles
    }

    #[must_use]
    pub fn bounds(&self) -> (Vec3, Vec3) {
        (self.bounds_min, self.bounds_max)
    }

    #[must_use]
    pub fn raycast(&self, origin: Vec3, dir: Vec3, t_min: f32, t_max: f32) -> Option<RayHit> {
        self.raycast_ignoring(origin, dir, t_min, t_max, None)
    }

    #[must_use]
    pub fn raycast_ignoring(
        &self,
        origin: Vec3,
        dir: Vec3,
        t_min: f32,
        t_max: f32,
        ignore_triangle: Option<u32>,
    ) -> Option<RayHit> {
        if self.nodes.is_empty() {
            return None;
        }
        let inv_dir = Vec3::new(1.0 / dir.x, 1.0 / dir.y, 1.0 / dir.z);
        let mut closest_t = t_max;
        let mut best: Option<RayHit> = None;
        let mut stack = Vec::with_capacity(64);
        stack.push(0_usize);

        while let Some(node_idx) = stack.pop() {
            let node = &self.nodes[node_idx];
            if !ray_intersects_aabb(
                origin,
                inv_dir,
                node.bounds_min,
                node.bounds_max,
                t_min,
                closest_t,
            ) {
                continue;
            }
            match node.kind {
                BvhNodeKind::Leaf { first, count } => {
                    for &ti in &self.tri_order[first..first + count] {
                        let tri = &self.triangles[ti];
                        if ignore_triangle == Some(tri.index) {
                            continue;
                        }
                        if let Some((t, u, v)) = moller_trumbore(
                            origin, dir, tri.v[0], tri.v[1], tri.v[2], t_min, closest_t,
                        ) {
                            closest_t = t;
                            let w = 1.0 - u - v;
                            let mut normal = tri.n[0] * w + tri.n[1] * u + tri.n[2] * v;
                            if normal.length_squared() <= 1e-12 {
                                normal = tri.face_normal;
                            } else {
                                normal = normal.normalize();
                            }
                            best = Some(RayHit {
                                t,
                                triangle_index: tri.index,
                                barycentric: [w, u, v],
                                position: origin + dir * t,
                                normal,
                                uv: tri.uv[0] * w + tri.uv[1] * u + tri.uv[2] * v,
                            });
                        }
                    }
                }
                BvhNodeKind::Internal { left, right } => {
                    stack.push(left);
                    stack.push(right);
                }
            }
        }
        best
    }

    #[must_use]
    pub fn occluded(&self, origin: Vec3, dir: Vec3, t_min: f32, t_max: f32) -> bool {
        self.occluded_ignoring(origin, dir, t_min, t_max, None)
    }

    #[must_use]
    pub fn occluded_ignoring(
        &self,
        origin: Vec3,
        dir: Vec3,
        t_min: f32,
        t_max: f32,
        ignore_triangle: Option<u32>,
    ) -> bool {
        if self.nodes.is_empty() {
            return false;
        }
        let inv_dir = Vec3::new(1.0 / dir.x, 1.0 / dir.y, 1.0 / dir.z);
        let mut stack = Vec::with_capacity(64);
        stack.push(0_usize);
        while let Some(node_idx) = stack.pop() {
            let node = &self.nodes[node_idx];
            if !ray_intersects_aabb(
                origin,
                inv_dir,
                node.bounds_min,
                node.bounds_max,
                t_min,
                t_max,
            ) {
                continue;
            }
            match node.kind {
                BvhNodeKind::Leaf { first, count } => {
                    for &ti in &self.tri_order[first..first + count] {
                        let tri = &self.triangles[ti];
                        if ignore_triangle == Some(tri.index) {
                            continue;
                        }
                        if moller_trumbore(origin, dir, tri.v[0], tri.v[1], tri.v[2], t_min, t_max)
                            .is_some()
                        {
                            return true;
                        }
                    }
                }
                BvhNodeKind::Internal { left, right } => {
                    stack.push(left);
                    stack.push(right);
                }
            }
        }
        false
    }
}

#[inline]
fn ray_intersects_aabb(
    origin: Vec3,
    inv_dir: Vec3,
    bmin: Vec3,
    bmax: Vec3,
    t_min: f32,
    t_max: f32,
) -> bool {
    let mut lo = t_min;
    let mut hi = t_max;
    for axis in 0..3 {
        let t0 = (bmin[axis] - origin[axis]) * inv_dir[axis];
        let t1 = (bmax[axis] - origin[axis]) * inv_dir[axis];
        let (near, far) = if t0 <= t1 { (t0, t1) } else { (t1, t0) };
        lo = lo.max(near);
        hi = hi.min(far);
        if hi < lo {
            return false;
        }
    }
    true
}

#[inline]
fn moller_trumbore(
    origin: Vec3,
    dir: Vec3,
    v0: Vec3,
    v1: Vec3,
    v2: Vec3,
    t_min: f32,
    t_max: f32,
) -> Option<(f32, f32, f32)> {
    let e1 = v1 - v0;
    let e2 = v2 - v0;
    let pvec = dir.cross(e2);
    let det = e1.dot(pvec);
    if det.abs() <= 1e-9 {
        return None;
    }
    let inv_det = 1.0 / det;
    let tvec = origin - v0;
    let u = tvec.dot(pvec) * inv_det;
    if !(0.0..=1.0).contains(&u) {
        return None;
    }
    let qvec = tvec.cross(e1);
    let v = dir.dot(qvec) * inv_det;
    if v < 0.0 || u + v > 1.0 {
        return None;
    }
    let t = e2.dot(qvec) * inv_det;
    if t >= t_min && t <= t_max {
        Some((t, u, v))
    } else {
        None
    }
}
