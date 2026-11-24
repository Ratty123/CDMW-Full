//! Perspective camera projection and BVH occlusion/backface culling for 3D painting.

use cdmw_bake::MeshBvh;
use glam::{Mat4, Vec3, Vec4};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct PaintCamera {
    pub eye: [f32; 3],
    pub target: [f32; 3],
    pub up: [f32; 3],
    pub fov_y_radians: f32,
    pub near: f32,
    pub far: f32,
    pub viewport_width: u32,
    pub viewport_height: u32,
}

impl PaintCamera {
    #[must_use]
    pub fn screen_to_ray(&self, px: f32, py: f32) -> (Vec3, Vec3) {
        let eye = Vec3::from_array(self.eye);
        let target = Vec3::from_array(self.target);
        let up = Vec3::from_array(self.up).normalize_or_zero();
        let forward = (target - eye).normalize_or_zero();
        let right = forward.cross(up).normalize_or_zero();
        let cam_up = right.cross(forward).normalize_or_zero();

        let w = self.viewport_width.max(1) as f32;
        let h = self.viewport_height.max(1) as f32;
        let aspect = w / h;
        let tan_half_fovy = (self.fov_y_radians * 0.5).tan();
        let ndc_x = (2.0 * px / w) - 1.0;
        let ndc_y = 1.0 - (2.0 * py / h);

        let dir =
            (forward + right * (ndc_x * aspect * tan_half_fovy) + cam_up * (ndc_y * tan_half_fovy))
                .normalize_or_zero();
        (eye, dir)
    }

    #[must_use]
    pub fn project_world_to_screen(&self, point: Vec3) -> Option<[f32; 2]> {
        let eye = Vec3::from_array(self.eye);
        let target = Vec3::from_array(self.target);
        let up = Vec3::from_array(self.up).normalize_or_zero();
        let w = self.viewport_width.max(1) as f32;
        let h = self.viewport_height.max(1) as f32;
        let view = Mat4::look_at_rh(eye, target, up);
        let proj = Mat4::perspective_rh(
            self.fov_y_radians,
            w / h,
            self.near.max(1e-4),
            self.far.max(self.near + 1.0),
        );
        let clip = proj * view * Vec4::new(point.x, point.y, point.z, 1.0);
        if clip.w <= 1e-6 {
            return None;
        }
        let ndc = clip.truncate() / clip.w;
        let px = (ndc.x + 1.0) * 0.5 * w;
        let py = (1.0 - ndc.y) * 0.5 * h;
        Some([px, py])
    }
}

#[must_use]
pub fn is_point_visible_from_camera(
    camera: &PaintCamera,
    bvh: &MeshBvh,
    world_pos: Vec3,
    world_normal: Vec3,
    triangle_index: u32,
    backface_cull: bool,
    occlusion_cull: bool,
) -> bool {
    let eye = Vec3::from_array(camera.eye);
    let to_eye = eye - world_pos;
    let dist = to_eye.length();
    if dist <= 1e-6 {
        return false;
    }
    let dir_to_eye = to_eye / dist;
    if backface_cull && world_normal.dot(dir_to_eye) <= 0.0 {
        return false;
    }
    let eps = (dist * 5e-3).max(1e-3);
    if occlusion_cull && dist > camera.near + eps {
        let dir_from_eye = -dir_to_eye;
        if bvh.occluded_ignoring(
            eye,
            dir_from_eye,
            camera.near.max(1e-4),
            dist - eps,
            Some(triangle_index),
        ) {
            return false;
        }
    }
    true
}
