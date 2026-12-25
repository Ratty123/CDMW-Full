#![forbid(unsafe_code)]

//! The tattoo project file (`.cdmwtattoo`): JSON with the designs' own pictures in it,
//! so one file is all a project needs.

use crate::cdmw_pbr_paint::decode_png_rgba8;
use crate::cdmw_tattoo::{BaseSheet, Tattoo, TattooDesign, TattooView};
use crate::cdmw_tattoo_bake::{LimbWrap, Placement};
use glam::Vec3;
use serde::{Deserialize, Serialize};
use std::sync::Arc;

const SCHEMA: &str = "cdmw_tattoo_project_v1";

fn base64_letter(value: u8) -> char {
    char::from(match value {
        0..=25 => b'A' + value,
        26..=51 => b'a' + value - 26,
        52..=61 => b'0' + value - 52,
        62 => b'+',
        _ => b'/',
    })
}

fn to_base64(bytes: &[u8]) -> String {
    let mut text = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let group = u32::from(chunk[0]) << 16
            | u32::from(chunk.get(1).copied().unwrap_or(0)) << 8
            | u32::from(chunk.get(2).copied().unwrap_or(0));
        for slot in 0..4 {
            text.push(if slot <= chunk.len() {
                base64_letter((group >> (18 - 6 * slot) & 63) as u8)
            } else {
                '='
            });
        }
    }
    text
}

fn from_base64(text: &str) -> Result<Vec<u8>, String> {
    let mut bytes = Vec::with_capacity(text.len() / 4 * 3);
    let (mut group, mut bits) = (0_u32, 0_u32);
    for letter in text.trim_end_matches('=').bytes() {
        let value = match letter {
            b'A'..=b'Z' => letter - b'A',
            b'a'..=b'z' => letter - b'a' + 26,
            b'0'..=b'9' => letter - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return Err("a picture in the project is damaged".to_owned()),
        };
        group = (group << 6 | u32::from(value)) & 0xFF_FFFF;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            bytes.push((group >> bits & 0xFF) as u8);
        }
    }
    Ok(bytes)
}

#[derive(Serialize, Deserialize)]
struct ProjectFile {
    schema: String,
    #[serde(default)]
    keep_colours: bool,
    #[serde(default)]
    base: Option<PictureEntry>,
    designs: Vec<DesignEntry>,
    tattoos: Vec<TattooEntry>,
}

#[derive(Serialize, Deserialize)]
struct PictureEntry {
    name: String,
    png: String,
}

#[derive(Serialize, Deserialize)]
struct DesignEntry {
    id: u64,
    name: String,
    paper: bool,
    png: String,
}

#[derive(Serialize, Deserialize)]
struct TattooEntry {
    id: u64,
    design: u64,
    center: [f32; 3],
    normal: [f32; 3],
    up: [f32; 3],
    width: f32,
    angle: f32,
    opacity: f32,
    depth: f32,
    flip: bool,
    mirror: bool,
    visible: bool,
    wrap: Option<WrapEntry>,
    /// Projects from before this setting let a design reach whatever lay close by.
    #[serde(default = "yes")]
    stay_on_part: bool,
}

fn yes() -> bool {
    true
}

#[derive(Serialize, Deserialize)]
struct WrapEntry {
    point: [f32; 3],
    axis: [f32; 3],
    radius: f32,
}

fn direction(value: [f32; 3]) -> Result<Vec3, String> {
    Vec3::from_array(value)
        .try_normalize()
        .ok_or_else(|| "a tattoo in the project has no direction".to_owned())
}

impl TattooEntry {
    fn read(self) -> Result<Tattoo, String> {
        let numbers = [self.width, self.angle, self.opacity, self.depth];
        if numbers.iter().chain(&self.center).any(|n| !n.is_finite()) {
            return Err("a tattoo in the project has a value that is not a number".to_owned());
        }
        let wrap = self
            .wrap
            .map(|wrap| {
                (wrap.radius.is_finite() && wrap.radius > 1e-4)
                    .then_some(())
                    .ok_or("a tattoo in the project wraps around nothing")?;
                Ok::<_, String>(LimbWrap {
                    point: Vec3::from_array(wrap.point),
                    axis: direction(wrap.axis)?,
                    radius: wrap.radius,
                })
            })
            .transpose()?;
        Ok(Tattoo {
            id: self.id,
            design: self.design,
            placement: Placement {
                center: Vec3::from_array(self.center),
                normal: direction(self.normal)?,
                up: direction(self.up)?,
                width: self.width.clamp(0.001, 5.0),
                angle: self.angle,
                opacity: self.opacity.clamp(0.0, 1.0),
                flip: self.flip,
                wrap,
                depth: self.depth.clamp(0.05, 4.0),
                stay_on_part: self.stay_on_part,
            },
            mirror: self.mirror,
            visible: self.visible,
        })
    }
}

impl TattooView {
    pub(super) fn project_json(&self) -> Result<String, String> {
        let file = ProjectFile {
            schema: SCHEMA.to_owned(),
            keep_colours: self.keep_colours,
            base: self.base.as_ref().map(|base| PictureEntry {
                name: base.name.clone(),
                png: to_base64(&base.png),
            }),
            designs: self
                .designs
                .iter()
                .map(|design| DesignEntry {
                    id: design.id,
                    name: design.name.clone(),
                    paper: design.paper,
                    png: to_base64(&design.png),
                })
                .collect(),
            tattoos: self
                .tattoos
                .iter()
                .map(|tattoo| TattooEntry {
                    id: tattoo.id,
                    design: tattoo.design,
                    center: tattoo.placement.center.to_array(),
                    normal: tattoo.placement.normal.to_array(),
                    up: tattoo.placement.up.to_array(),
                    width: tattoo.placement.width,
                    angle: tattoo.placement.angle,
                    opacity: tattoo.placement.opacity,
                    depth: tattoo.placement.depth,
                    flip: tattoo.placement.flip,
                    mirror: tattoo.mirror,
                    visible: tattoo.visible,
                    wrap: tattoo.placement.wrap.map(|wrap| WrapEntry {
                        point: wrap.point.to_array(),
                        axis: wrap.axis.to_array(),
                        radius: wrap.radius,
                    }),
                    stay_on_part: tattoo.placement.stay_on_part,
                })
                .collect(),
        };
        serde_json::to_string(&file).map_err(|error| error.to_string())
    }

    /// Replace everything with what a project file holds. Nothing changes when the file
    /// is refused.
    pub(super) fn read_project(&mut self, text: &str) -> Result<(), String> {
        let file: ProjectFile =
            serde_json::from_str(text).map_err(|_| "it is not a tattoo project".to_owned())?;
        if file.schema != SCHEMA {
            return Err("it is not a tattoo project this version reads".to_owned());
        }
        if file.designs.len() > 64 || file.tattoos.len() > 256 {
            return Err("it holds more tattoos than a project may".to_owned());
        }
        let designs = file
            .designs
            .into_iter()
            .map(|entry| {
                TattooDesign::new(
                    entry.id,
                    entry.name,
                    from_base64(&entry.png)?,
                    Some(entry.paper),
                )
            })
            .collect::<Result<Vec<_>, String>>()?;
        let tattoos = file
            .tattoos
            .into_iter()
            .map(TattooEntry::read)
            .collect::<Result<Vec<_>, String>>()?;
        if tattoos
            .iter()
            .any(|tattoo| designs.iter().all(|design| design.id != tattoo.design))
        {
            return Err("a tattoo in it has no design".to_owned());
        }
        let base = file
            .base
            .map(|entry| {
                let png = from_base64(&entry.png)?;
                let (width, height, rgba) = decode_png_rgba8(&png)?;
                Ok::<_, String>(BaseSheet {
                    name: entry.name,
                    png: Arc::new(png),
                    width,
                    height,
                    rgba: Arc::new(rgba),
                })
            })
            .transpose()?;
        self.install_project(designs, tattoos, base, file.keep_colours);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_brings_every_length_back() {
        for length in 0..70_usize {
            let bytes = (0..length).map(|i| (i * 83 + 7) as u8).collect::<Vec<_>>();
            assert_eq!(from_base64(&to_base64(&bytes)).as_ref(), Ok(&bytes));
        }
        assert_eq!(to_base64(b"tattoo"), "dGF0dG9v");
        assert!(from_base64("a*b=").is_err());
    }
}
