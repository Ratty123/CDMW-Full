#![forbid(unsafe_code)]

//! How a character's skin hangs together. Two places can lie close to each other and still
//! be different parts of the body, such as a forearm in front of a hip: the way from one to
//! the other along the skin tells them apart, and the straight distance does not.

use crate::cdmw_tattoo_bake::{SkinPart, nearest_on_triangle};
use glam::Vec3;
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap, HashSet, VecDeque};

/// Vertices closer than this are one point: the game's files repeat them at every UV seam
/// and where two parts meet.
const WELD: f32 = 1e-4;
/// A way longer than any body, for skin that was not reached. A number, so it can be mixed.
const FAR: f32 = 1e6;
/// A straight way over the triangles' edges is measured a little long, most of all near the
/// place it starts from. This much is always forgiven.
const LEAST_SLACK: f32 = 0.02;

#[derive(Clone, Debug, Default)]
pub(super) struct SkinSurface {
    points: Vec<Vec3>,
    /// The points of every triangle, over all parts in their order.
    triangles: Vec<[u32; 3]>,
    /// Where each point's links begin, and where the last one's end.
    first_link: Vec<u32>,
    /// The points next to each point along the skin, with the way to them.
    links: Vec<(u32, f32)>,
    /// Which connected piece of skin each point belongs to.
    pieces: Vec<u32>,
}

/// Gives the same number to vertices at the same place.
struct Welder {
    cells: HashMap<[i32; 3], Vec<u32>>,
    points: Vec<Vec3>,
}

impl Welder {
    fn cell(point: Vec3) -> [i32; 3] {
        (point / WELD).floor().to_array().map(|value| value as i32)
    }

    fn point(&mut self, position: Vec3) -> u32 {
        let [x, y, z] = Self::cell(position);
        let near = |cell: &[i32; 3]| {
            self.cells.get(cell)?.iter().copied().find(|&point| {
                self.points[point as usize].distance_squared(position) <= WELD * WELD
            })
        };
        // Its own cell first: nearly every repeated vertex is exactly the same.
        let found = near(&[x, y, z]).or_else(|| {
            (0..27).find_map(|n| {
                near(&[
                    x.saturating_add(n % 3 - 1),
                    y.saturating_add(n / 3 % 3 - 1),
                    z.saturating_add(n / 9 - 1),
                ])
            })
        });
        found.unwrap_or_else(|| {
            let point = self.points.len() as u32;
            self.points.push(position);
            self.cells.entry([x, y, z]).or_default().push(point);
            point
        })
    }
}

/// A point waiting in the search, nearest first.
#[derive(PartialEq)]
struct Waiting(f32, u32);

impl Eq for Waiting {}

impl Ord for Waiting {
    fn cmp(&self, other: &Self) -> Ordering {
        other.0.total_cmp(&self.0).then(other.1.cmp(&self.1))
    }
}

impl PartialOrd for Waiting {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl SkinSurface {
    /// `parts` in the order their triangles are counted in. A triangle whose vertices are
    /// missing keeps its number and lies nowhere.
    pub fn build(parts: &[SkinPart]) -> Self {
        let mut welder = Welder {
            cells: HashMap::new(),
            points: Vec::new(),
        };
        let mut triangles = Vec::new();
        for part in parts {
            let of_vertex = part
                .positions
                .iter()
                .map(|position| welder.point(Vec3::from_array(*position)))
                .collect::<Vec<_>>();
            triangles.extend(part.indices.chunks_exact(3).map(|triangle| {
                let corner = |slot: usize| of_vertex.get(triangle[slot] as usize).copied();
                match (corner(0), corner(1), corner(2)) {
                    (Some(a), Some(b), Some(c)) => [a, b, c],
                    _ => [u32::MAX; 3],
                }
            }));
        }
        let mut surface = Self {
            points: welder.points,
            triangles,
            ..Self::default()
        };
        surface.link();
        surface.find_pieces();
        surface
    }

    fn corners(&self, triangle: usize) -> Option<[u32; 3]> {
        self.triangles
            .get(triangle)
            .copied()
            .filter(|corners| corners[0] != u32::MAX)
    }

    /// Join the points along every edge, and across every two triangles that share one: with
    /// the edges alone a way over the skin would be measured in zigzags.
    fn link(&mut self) {
        let mut pairs = HashSet::new();
        let mut opposite: HashMap<(u32, u32), u32> = HashMap::new();
        for [a, b, c] in self.triangles.iter().filter(|t| t[0] != u32::MAX) {
            for (from, to, other) in [(*a, *b, *c), (*b, *c, *a), (*c, *a, *b)] {
                if from == to {
                    continue;
                }
                let edge = (from.min(to), from.max(to));
                pairs.insert(edge);
                if let Some(across) = opposite.insert(edge, other)
                    && across != other
                {
                    pairs.insert((across.min(other), across.max(other)));
                }
            }
        }
        let mut count = vec![0_u32; self.points.len() + 1];
        for (from, to) in &pairs {
            count[*from as usize + 1] += 1;
            count[*to as usize + 1] += 1;
        }
        for index in 1..count.len() {
            count[index] += count[index - 1];
        }
        let mut next = count.clone();
        self.links = vec![(0, 0.0); pairs.len() * 2];
        for (from, to) in pairs {
            let length = self.points[from as usize].distance(self.points[to as usize]);
            for (from, to) in [(from, to), (to, from)] {
                self.links[next[from as usize] as usize] = (to, length);
                next[from as usize] += 1;
            }
        }
        self.first_link = count;
    }

    fn links_of(&self, point: u32) -> &[(u32, f32)] {
        let range = self.first_link[point as usize]..self.first_link[point as usize + 1];
        &self.links[range.start as usize..range.end as usize]
    }

    fn find_pieces(&mut self) {
        let mut pieces = vec![u32::MAX; self.points.len()];
        let mut waiting = Vec::new();
        for start in 0..self.points.len() as u32 {
            if pieces[start as usize] != u32::MAX {
                continue;
            }
            pieces[start as usize] = start;
            waiting.push(start);
            while let Some(point) = waiting.pop() {
                for (next, _) in self.links_of(point) {
                    if pieces[*next as usize] == u32::MAX {
                        pieces[*next as usize] = start;
                        waiting.push(*next);
                    }
                }
            }
        }
        self.pieces = pieces;
    }

    /// The triangle a point of the skin lies on, or the one nearest to it.
    pub fn triangle_at(&self, point: Vec3) -> Option<u32> {
        let mut best: Option<(u32, f32)> = None;
        for index in 0..self.triangles.len() {
            let Some(corners) = self.corners(index) else {
                continue;
            };
            let [a, b, c] = corners.map(|corner| self.points[corner as usize]);
            // Further off than the best one even at its nearest corner.
            let size = a.distance(b).max(a.distance(c));
            if best.is_some_and(|(_, distance)| a.distance(point) - size > distance) {
                continue;
            }
            let [u, v, w] = nearest_on_triangle(point, a, b, c);
            let distance = (a * u + b * v + c * w).distance(point);
            if distance.is_finite() && best.is_none_or(|(_, least)| distance < least) {
                best = Some((index as u32, distance));
            }
        }
        best.map(|(index, _)| index)
    }

    /// The way along the skin from `start` to everything up to `limit` from it.
    pub fn ways_from(&self, start: Vec3, limit: f32) -> Option<SkinWays<'_>> {
        let corners = self.corners(self.triangle_at(start)? as usize)?;
        let [a, b, c] = corners.map(|corner| self.points[corner as usize]);
        let longest = a.distance(b).max(b.distance(c)).max(c.distance(a));
        // In the middle of an even triangle every corner is 0.58 of a side away.
        let slack = LEAST_SLACK.max(longest * 0.8);
        let limit = limit + slack * 2.0;
        let mut lengths = vec![FAR; self.points.len()];
        let mut waiting = BinaryHeap::new();
        for corner in corners {
            let length = self.points[corner as usize].distance(start);
            if length < lengths[corner as usize] {
                lengths[corner as usize] = length;
                waiting.push(Waiting(length, corner));
            }
        }
        while let Some(Waiting(length, point)) = waiting.pop() {
            if length > lengths[point as usize] {
                continue;
            }
            for (next, step) in self.links_of(point) {
                let way = length + step;
                if way < lengths[*next as usize] && way <= limit {
                    lengths[*next as usize] = way;
                    waiting.push(Waiting(way, *next));
                }
            }
        }
        Some(SkinWays {
            surface: self,
            piece: self.pieces[corners[0] as usize],
            slack,
            lengths,
        })
    }

    /// Every triangle that hangs together with `start` through triangles `keep` agrees to.
    /// It is asked with the middle of each.
    pub fn spread(&self, start: u32, keep: impl Fn(Vec3) -> bool) -> Vec<u32> {
        let mut around: HashMap<u32, Vec<u32>> = HashMap::new();
        for index in 0..self.triangles.len() {
            for corner in self.corners(index).into_iter().flatten() {
                around.entry(corner).or_default().push(index as u32);
            }
        }
        let mut seen = HashSet::from([start]);
        let mut waiting = VecDeque::from([start]);
        while let Some(triangle) = waiting.pop_front() {
            for corner in self.corners(triangle as usize).into_iter().flatten() {
                for next in &around[&corner] {
                    if !seen.contains(next) && self.middle(*next).is_some_and(&keep) {
                        seen.insert(*next);
                        waiting.push_back(*next);
                    }
                }
            }
        }
        let mut found = seen.into_iter().collect::<Vec<_>>();
        found.sort_unstable();
        found
    }

    /// The same triangles with a smoother edge: a triangle that sticks out of them, or into
    /// them, changes sides where that shortens the edge. `may` says which ones can, by their
    /// middle.
    pub fn even_edge(&self, found: Vec<u32>, may: impl Fn(Vec3) -> bool) -> Vec<u32> {
        let mut across: HashMap<(u32, u32), Vec<u32>> = HashMap::new();
        let sides =
            |[a, b, c]: [u32; 3]| [(a, b), (b, c), (c, a)].map(|(a, b)| (a.min(b), a.max(b)));
        for index in 0..self.triangles.len() {
            for side in self.corners(index).into_iter().flat_map(sides) {
                across.entry(side).or_default().push(index as u32);
            }
        }
        let mut found = found.into_iter().collect::<HashSet<_>>();
        let mut waiting = found.iter().copied().collect::<VecDeque<_>>();
        waiting
            .extend((0..self.triangles.len() as u32).filter(|triangle| !found.contains(triangle)));
        while let Some(triangle) = waiting.pop_front() {
            let Some(corners) = self.corners(triangle as usize) else {
                continue;
            };
            let within = found.contains(&triangle);
            let mut gained = 0.0;
            let mut next = Vec::new();
            for side in sides(corners) {
                let length = self.points[side.0 as usize].distance(self.points[side.1 as usize]);
                for other in across[&side].iter().filter(|other| **other != triangle) {
                    let together = found.contains(other) == within;
                    gained += if together { -length } else { length };
                    next.push(*other);
                }
            }
            // Every change makes the edge shorter, so this ends.
            if gained > 1.0e-6 && self.middle(triangle).is_some_and(&may) {
                if within {
                    found.remove(&triangle);
                } else {
                    found.insert(triangle);
                }
                waiting.extend(next);
            }
        }
        let mut found = found.into_iter().collect::<Vec<_>>();
        found.sort_unstable();
        found
    }

    pub fn middle(&self, triangle: u32) -> Option<Vec3> {
        let [a, b, c] = self
            .corners(triangle as usize)?
            .map(|corner| self.points[corner as usize]);
        Some((a + b + c) / 3.0)
    }
}

/// How far everything lies from one place, measured along the skin.
pub(super) struct SkinWays<'a> {
    surface: &'a SkinSurface,
    piece: u32,
    /// How much longer than the skin itself the measured ways may be.
    pub slack: f32,
    lengths: Vec<f32>,
}

impl SkinWays<'_> {
    /// The way to a point on a triangle. `None` when no skin leads there, as to a loose piece
    /// on a face: its distance along the skin says nothing.
    pub fn length(&self, triangle: u32, position: Vec3) -> Option<f32> {
        let corners = self.surface.corners(triangle as usize)?;
        if self.surface.pieces[corners[0] as usize] != self.piece {
            return None;
        }
        let [a, b, c] = corners.map(|corner| self.surface.points[corner as usize]);
        let weights = nearest_on_triangle(position, a, b, c);
        Some(
            corners
                .into_iter()
                .zip(weights)
                .map(|(corner, weight)| self.lengths[corner as usize] * weight)
                .sum(),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A strip of skin along X from 0 to 1, folded back over itself at x = 1, 5 cm higher.
    fn folded() -> Vec<SkinPart> {
        let rows = (0..=20)
            .map(|n| [n as f32 / 20.0, 0.0])
            .chain((0..=20).rev().map(|n| [n as f32 / 20.0, 0.05]));
        // Each half is its own part, so the fold is a seam.
        let mut parts = Vec::new();
        for half in rows.collect::<Vec<_>>().chunks(21) {
            let mut part = SkinPart::default();
            for [x, y] in half {
                for z in [0.0, 0.05] {
                    part.positions.push([*x, *y, z]);
                }
            }
            for n in 0..20_u32 {
                let a = n * 2;
                part.indices.extend([a, a + 1, a + 2, a + 1, a + 3, a + 2]);
            }
            parts.push(part);
        }
        // The fold itself.
        parts.push(SkinPart {
            positions: vec![
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.05],
                [1.0, 0.05, 0.0],
                [1.0, 0.05, 0.05],
            ],
            indices: vec![0, 1, 2, 1, 3, 2],
            ..SkinPart::default()
        });
        parts
    }

    #[test]
    fn a_way_over_the_skin_goes_around_the_fold_and_through_the_seams() {
        let surface = SkinSurface::build(&folded());
        let start = Vec3::new(0.5, 0.0, 0.025);
        let ways = surface.ways_from(start, 5.0).unwrap();
        let way = |point: Vec3| {
            ways.length(surface.triangle_at(point).unwrap(), point)
                .unwrap()
        };
        let along = way(Vec3::new(0.8, 0.0, 0.025));
        assert!((0.3..0.36).contains(&along), "{along}");
        // Straight above it: half a metre out, over the fold and back.
        let above = way(Vec3::new(0.5, 0.05, 0.025));
        assert!((1.05..1.25).contains(&above), "{above}");
        // Not measured further than asked.
        let near = surface.ways_from(start, 0.2).unwrap();
        let point = Vec3::new(0.5, 0.05, 0.025);
        let length = near.length(surface.triangle_at(point).unwrap(), point);
        assert!(length.unwrap() > 1e5);
    }

    #[test]
    fn a_cut_follows_the_mesh_without_teeth() {
        // Ten by ten squares of two triangles each.
        let mut part = SkinPart::default();
        for y in 0..=10 {
            for x in 0..=10 {
                part.positions.push([x as f32 * 0.1, y as f32 * 0.1, 0.0]);
            }
        }
        for y in 0..10_u32 {
            for x in 0..10_u32 {
                let a = y * 11 + x;
                part.indices
                    .extend([a, a + 1, a + 11, a + 1, a + 12, a + 11]);
            }
        }
        let surface = SkinSurface::build(&[part]);
        // The cut goes through the middle of the fourth row of squares.
        let raw = surface.spread(0, |middle| middle.x < 0.35);
        assert_eq!(
            raw.len(),
            70,
            "one triangle of every square there sticks out"
        );
        let even = surface.even_edge(raw.clone(), |_| true);
        assert!(even.len() == 60 || even.len() == 80, "{}", even.len());
        assert_eq!(surface.even_edge(raw.clone(), |_| false), raw);
        assert_eq!(surface.even_edge(even.clone(), |_| true), even);
    }

    #[test]
    fn a_place_in_the_middle_of_a_large_triangle_is_not_far_from_itself() {
        let part = SkinPart {
            positions: vec![[0.0, 0.0, 0.0], [0.1, 0.0, 0.0], [0.05, 0.0866, 0.0]],
            indices: vec![0, 1, 2],
            ..SkinPart::default()
        };
        let surface = SkinSurface::build(&[part]);
        let middle = surface.middle(0).unwrap();
        let ways = surface.ways_from(middle, 0.1).unwrap();
        assert!(ways.length(0, middle).unwrap() < ways.slack * 0.9);
    }

    #[test]
    fn skin_that_hangs_on_nothing_has_no_way_to_it() {
        let mut parts = folded();
        parts.push(SkinPart {
            positions: vec![[0.5, 0.2, 0.0], [0.6, 0.2, 0.0], [0.5, 0.2, 0.1]],
            // The second triangle names a vertex that is not there.
            indices: vec![0, 1, 2, 0, 1, 9],
            ..SkinPart::default()
        });
        let surface = SkinSurface::build(&parts);
        let ways = surface.ways_from(Vec3::ZERO, 5.0).unwrap();
        let point = Vec3::new(0.52, 0.2, 0.02);
        let triangle = surface.triangle_at(point).unwrap();
        assert_eq!(ways.length(triangle, point), None);
        assert_eq!(ways.length(triangle + 1, point), None);
        assert!(SkinSurface::build(&[]).ways_from(point, 1.0).is_none());
    }

    #[test]
    fn spreading_stops_where_it_is_told_to() {
        let surface = SkinSurface::build(&folded());
        let start = surface.triangle_at(Vec3::new(0.1, 0.0, 0.02)).unwrap();
        let near = surface.spread(start, |middle| middle.x < 0.5);
        // The other half lies above it and hangs on the fold only.
        assert_eq!(near.len(), 20);
        assert!(near.iter().all(|triangle| *triangle < 40));
        assert_eq!(surface.spread(start, |_| true).len(), 82);
    }
}
