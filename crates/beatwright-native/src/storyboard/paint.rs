//! Offline preview of a sampled Background,Centre draw list.
//! The caller owns file validation, PNG decoding, and texture names.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};

const MAX_PIXELS: usize = 16 * 1024 * 1024;
const MAX_TEXTURES: usize = 1024;
const MAX_ROWS: usize = 8 * 1024 * 1024;
const MAX_FRAGMENTS: usize = 128 * 1024 * 1024;
type Draw = (usize, [f64; 9]);

#[pyclass(module = "beatwright_engine.native", name = "_SpriteAtlas")]
#[derive(Default)]
pub(crate) struct Atlas {
    textures: Vec<Texture>,
    pixels: usize,
}

#[pymethods]
impl Atlas {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn add(&mut self, width: usize, height: usize, rgba: &[u8]) -> PyResult<usize> {
        self.upload(width, height, rgba)
            .map_err(PyValueError::new_err)
    }

    fn draw<'py>(
        &self,
        py: Python<'py>,
        width: usize,
        rows: &Bound<'py, PyList>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if rows.len() > super::MAX_SPRITES {
            return Err(PyValueError::new_err("Too many sprites in one preview"));
        }
        let list: Vec<Draw> = rows.extract()?;
        let data = py
            .detach(|| self.render(width, &list))
            .map_err(PyValueError::new_err)?;
        Ok(PyBytes::new(py, &data))
    }
}

impl Atlas {
    fn upload(&mut self, width: usize, height: usize, rgba: &[u8]) -> Result<usize, &'static str> {
        if self.textures.len() >= MAX_TEXTURES
            || !(1..=4096).contains(&width)
            || !(1..=4096).contains(&height)
        {
            return Err("Use at most 1024 textures, each 1 to 4096 pixels per side");
        }
        let pixels = width * height;
        if pixels + self.pixels > MAX_PIXELS || rgba.len() != pixels * 4 {
            return Err("Invalid RGBA length or texture atlas over 16 megapixels");
        }
        // Premultiply once, so even fully transparent texels with bright
        // hidden RGB cannot add a fringe to a rotated line.
        let texels: Vec<[u8; 4]> = rgba
            .as_chunks::<4>()
            .0
            .iter()
            .map(|pixel| {
                let alpha = u16::from(pixel[3]);
                let channel = |i: usize| ((u16::from(pixel[i]) * alpha + 127) / 255) as u8;
                [channel(0), channel(1), channel(2), pixel[3]]
            })
            .collect();
        let index = self.textures.len();
        self.textures.push(Texture {
            width,
            height,
            white_mask: texels.iter().all(|&p| p == [p[3]; 4]),
            solid_white: texels.iter().all(|&p| p == [255; 4]),
            texels,
        });
        self.pixels += pixels;
        Ok(index)
    }

    fn render(&self, width: usize, rows: &[Draw]) -> Result<Vec<u8>, &'static str> {
        if !(16..=3840).contains(&width) || !width.is_multiple_of(16) {
            return Err("Use a multiple of 16 between 16 and 3840 pixels");
        }
        let height = width / 16 * 9;
        let mut rgb = vec![0; width * height * 3];
        let mut work = Budget {
            rows: MAX_ROWS,
            fragments: MAX_FRAGMENTS,
        };
        for &(index, row) in rows {
            let texture = self.textures.get(index).ok_or("Unknown sprite texture")?;
            texture.paint(&mut rgb, width, height, row, &mut work)?;
        }
        Ok(rgb)
    }
}

struct Texture {
    width: usize,
    height: usize,
    texels: Vec<[u8; 4]>,
    white_mask: bool,
    solid_white: bool,
}

struct Budget {
    rows: usize,
    fragments: usize,
}

impl Budget {
    fn charge(&mut self, pixels: usize) -> Result<(), &'static str> {
        self.fragments = self
            .fragments
            .checked_sub(pixels)
            .ok_or("Sprite preview exceeds pixel budget")?;
        Ok(())
    }
}

// Intersect the scanline with opposite sides of the transformed rectangle
// to limit the pixels visited on that row.
fn intersect(interval: &mut [f64; 2], offset: f64, slope: f64, radius: f64) {
    if slope == 0.0 {
        if offset.abs() > radius {
            *interval = [1., 0.];
        }
        return;
    }
    let left = (-radius - offset) / slope;
    let right = (radius - offset) / slope;
    interval[0] = interval[0].max(left.min(right));
    interval[1] = interval[1].min(left.max(right));
}

impl Texture {
    fn paint(
        &self,
        rgb: &mut [u8],
        width: usize,
        height: usize,
        row: [f64; 9],
        work: &mut Budget,
    ) -> Result<(), &'static str> {
        if self.white_mask {
            self.paint_texture::<true>(rgb, width, height, row, work)
        } else {
            self.paint_texture::<false>(rgb, width, height, row, work)
        }
    }

    fn paint_texture<const MASK: bool>(
        &self,
        rgb: &mut [u8],
        width: usize,
        height: usize,
        row: [f64; 9],
        work: &mut Budget,
    ) -> Result<(), &'static str> {
        if !row.iter().all(|v| v.is_finite() && v.abs() <= 1e12) {
            return Err("Non-finite or out-of-range sprite transform");
        }
        let [x, y, sx, sy, angle, opacity, red, green, blue] = row;
        if sx == 0.0 || sy == 0.0 || opacity <= 0.0 {
            return Ok(());
        }
        let scale = height as f64 / 480.0;
        let (cx, cy) = ((x - 320.0) * scale + width as f64 * 0.5, y * scale);
        let (sin, cos) = angle.sin_cos();
        let (dx, dy) = (sx * scale, sy * scale);
        let (hw, hh) = (self.width as f64 * 0.5, self.height as f64 * 0.5);
        let (rx, ry) = (hw * dx.abs(), hh * dy.abs());
        let outer = sin.abs() * rx + cos.abs() * ry;
        let first = ((cy - outer - 0.5).ceil() as usize).min(height);
        let last = ((cy + outer + 0.5).floor() as usize).min(height);
        work.rows = work
            .rows
            .checked_sub(last.saturating_sub(first))
            .ok_or("Sprite preview exceeds scanline budget")?;
        let alpha = opacity.min(1.0) as f32;
        let tint = [red, green, blue].map(|c| c.clamp(0.0, 255.0) as f32 * (alpha / 255.0));
        // A single white pixel often supplies the backdrop. Fill it in
        // one pass if its axis-aligned quad covers every pixel center.
        if self.solid_white
            && alpha == 1.0
            && angle == 0.0
            && tint[0] == tint[1]
            && tint[1] == tint[2]
            && (cx - width as f64 * 0.5).abs() + width as f64 * 0.5 <= rx
            && (cy - height as f64 * 0.5).abs() + height as f64 * 0.5 <= ry
        {
            work.charge(width * height)?;
            rgb.fill((255.0 * tint[0] + 0.5) as u8);
            return Ok(());
        }
        for y in first..last {
            let h = y as f64 + 0.5 - cy;
            let mut span = [-cx, width as f64 - cx];
            intersect(&mut span, h * sin, cos, rx);
            intersect(&mut span, h * cos, -sin, ry);
            if span[0] > span[1] {
                continue;
            }
            let start = ((span[0] + cx - 0.5).ceil() as usize).min(width);
            let end = ((span[1] + cx + 0.5).floor() as usize).min(width);
            work.charge(end.saturating_sub(start))?;
            for x in start..end {
                let d = x as f64 + 0.5 - cx;
                let u = (d * cos + h * sin) / dx + hw;
                let v = (h * cos - d * sin) / dy + hh;
                if !(0.0..2.0 * hw).contains(&u) || !(0.0..2.0 * hh).contains(&v) {
                    continue;
                }
                let sample = self.bilinear::<MASK>(u - 0.5, v - 0.5);
                if sample[3] == 0.0 {
                    continue;
                }
                let back = 1.0 - sample[3] * (alpha / 255.0);
                let base = (y * width + x) * 3;
                for channel in 0..3 {
                    let pixel = &mut rgb[base + channel];
                    *pixel = (*pixel as f32 * back + sample[channel] * tint[channel] + 0.5) as u8;
                }
            }
        }
        Ok(())
    }

    #[inline]
    fn bilinear<const MASK: bool>(&self, x: f64, y: f64) -> [f32; 4] {
        let x = x.clamp(0., (self.width - 1) as f64);
        let y = y.clamp(0., (self.height - 1) as f64);
        let (i, j) = (x as usize, y as usize);
        let (s, t) = ((x - i as f64) as f32, (y - j as f64) as f32);
        let right = (i + 1).min(self.width - 1);
        let top = j * self.width;
        let bottom = (j + 1).min(self.height - 1) * self.width;
        let (a, b) = (self.texels[top + i], self.texels[top + right]);
        let (c, d) = (self.texels[bottom + i], self.texels[bottom + right]);
        let interpolate = |k: usize| {
            let p = a[k] as f32 * (1. - s) + b[k] as f32 * s;
            let q = c[k] as f32 * (1. - s) + d[k] as f32 * s;
            p * (1. - t) + q * t
        };
        if MASK {
            [interpolate(3); 4]
        } else {
            std::array::from_fn(interpolate)
        }
    }
}

#[cfg(test)]
mod tests;
