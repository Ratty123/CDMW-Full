#![forbid(unsafe_code)]

use crate::camera::{OrbitCamera, StandardView};
use egui::{Color32, Rect, Stroke};
use glam::{Vec2, Vec3};

#[derive(Debug, Clone, Copy)]
pub(crate) struct CameraNavigatorArm {
    pub(crate) screen: Vec2,
    pub(crate) depth: f32,
    pub(crate) color: Color32,
    pub(crate) label: Option<&'static str>,
    pub(crate) view: StandardView,
    pub(crate) positive: bool,
}

#[must_use]
pub(crate) fn center(rectangle: Rect) -> Option<Vec2> {
    if rectangle.width() < 220.0 || rectangle.height() < 160.0 {
        return None;
    }
    Some(Vec2::new(rectangle.right() - 56.0, rectangle.top() + 92.0))
}

#[must_use]
pub(crate) fn hit(point: Vec2, rectangle: Rect) -> bool {
    point.is_finite() && center(rectangle).is_some_and(|origin| point.distance(origin) <= 44.0)
}

#[must_use]
pub(crate) fn arms(camera: &OrbitCamera, rectangle: Rect) -> Vec<CameraNavigatorArm> {
    let Some(origin) = center(rectangle) else {
        return Vec::new();
    };
    let right = camera.right();
    let up = camera.up();
    let forward = camera.forward();
    let arm_length = 28.0;
    let axes = [
        (
            Vec3::X,
            StandardView::Right,
            Some("X"),
            Color32::from_rgb(235, 72, 72),
            true,
        ),
        (
            -Vec3::X,
            StandardView::Left,
            None,
            Color32::from_rgb(138, 48, 48),
            false,
        ),
        (
            Vec3::Y,
            StandardView::Top,
            Some("Y"),
            Color32::from_rgb(92, 210, 92),
            true,
        ),
        (
            -Vec3::Y,
            StandardView::Bottom,
            None,
            Color32::from_rgb(48, 122, 48),
            false,
        ),
        (
            Vec3::Z,
            StandardView::Back,
            Some("Z"),
            Color32::from_rgb(75, 135, 245),
            true,
        ),
        (
            -Vec3::Z,
            StandardView::Front,
            None,
            Color32::from_rgb(44, 78, 148),
            false,
        ),
    ];
    let mut projected = axes
        .into_iter()
        .map(|(axis, view, label, color, positive)| CameraNavigatorArm {
            screen: origin + Vec2::new(axis.dot(right) * arm_length, -axis.dot(up) * arm_length),
            depth: -axis.dot(forward),
            color,
            label,
            view,
            positive,
        })
        .collect::<Vec<_>>();
    projected.sort_by(|first, second| first.depth.total_cmp(&second.depth));
    projected
}

#[must_use]
pub(crate) fn view_at(
    camera: &OrbitCamera,
    point: Vec2,
    rectangle: Rect,
) -> Option<StandardView> {
    if !point.is_finite() {
        return None;
    }
    let mut best: Option<(f32, f32, StandardView)> = None;
    for arm in arms(camera, rectangle) {
        let distance = arm.screen.distance(point);
        if distance <= 13.0
            && best.as_ref().is_none_or(|(best_dist, best_depth, _)| {
                distance + 1.0 < *best_dist
                    || ((distance - *best_dist).abs() <= 1.0 && arm.depth > *best_depth)
            })
        {
            best = Some((distance, arm.depth, arm.view));
        }
    }
    best.map(|(_, _, view)| view)
}

pub(crate) fn paint(
    painter: &egui::Painter,
    camera: &OrbitCamera,
    rectangle: Rect,
    hover_pos: Option<Vec2>,
    active_drag: bool,
) {
    let Some(origin) = center(rectangle) else {
        return;
    };
    let center_pos = egui::pos2(origin.x, origin.y);
    let hovered = active_drag || hover_pos.is_some_and(|point| point.distance(origin) <= 44.0);
    if hovered {
        painter.circle(
            center_pos,
            42.0,
            Color32::from_rgba_unmultiplied(18, 22, 28, 128),
            Stroke::new(1.0, Color32::from_rgba_unmultiplied(195, 205, 220, 145)),
        );
    } else {
        painter.circle_stroke(
            center_pos,
            42.0,
            Stroke::new(1.0, Color32::from_rgba_unmultiplied(165, 175, 190, 72)),
        );
    }
    let hovered_view = hover_pos.and_then(|point| view_at(camera, point, rectangle));
    for arm in arms(camera, rectangle) {
        let end_pos = egui::pos2(arm.screen.x, arm.screen.y);
        let line_width = if arm.positive { 2.0 } else { 1.25 };
        painter.line_segment([center_pos, end_pos], Stroke::new(line_width, arm.color));
        let is_hovered = hovered_view == Some(arm.view);
        if arm.positive {
            let radius = if is_hovered { 8.5 } else { 7.5 };
            painter.circle_filled(end_pos, radius, arm.color);
            if is_hovered {
                painter.circle_stroke(end_pos, radius, Stroke::new(1.5, Color32::WHITE));
            }
            if let Some(letter) = arm.label {
                painter.text(
                    end_pos,
                    egui::Align2::CENTER_CENTER,
                    letter,
                    egui::FontId::proportional(10.0),
                    Color32::from_rgb(16, 18, 22),
                );
            }
        } else {
            let radius = if is_hovered { 6.5 } else { 5.5 };
            let ring_colour = if is_hovered { Color32::WHITE } else { arm.color };
            painter.circle(
                end_pos,
                radius,
                Color32::from_rgba_unmultiplied(24, 28, 34, 220),
                Stroke::new(1.4, ring_colour),
            );
        }
    }
}
