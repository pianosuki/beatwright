//! Depth relative to the eye. Reciprocal depth is affine on a projected
//! triangle, including triangles whose vertices were clipped at the lens.
use super::volume::Vertex;
use super::{Frame, Result};
use std::mem::swap;

pub(super) struct Depth {
    nearest: Vec<f32>,
    focal: f64,
}

impl Depth {
    pub(super) fn new(pixels: usize, focal: f64) -> Self {
        Self {
            nearest: vec![0.; pixels],
            focal,
        }
    }

    pub(super) fn triangle(
        &mut self,
        frame: &mut Frame<'_>,
        [mut a, mut b, mut c]: [Vertex; 3],
        tone: f32,
        bias: f32,
    ) -> Result<()> {
        if a.x.min(b.x).min(c.x) >= frame.width as f64 || a.x.max(b.x).max(c.x) < 0. {
            return Ok(());
        }
        if a.y > b.y {
            swap(&mut a, &mut b)
        }
        if b.y > c.y {
            swap(&mut b, &mut c)
        }
        if a.y > b.y {
            swap(&mut a, &mut b)
        }
        if c.y <= 0. || a.y >= frame.height as f64 || a.y == c.y {
            return Ok(());
        }
        let split = a.toward(c, (b.y - a.y) / (c.y - a.y));
        if (b.x - split.x).abs() < 1e-9 {
            return Ok(());
        }
        let across = (b.z - split.z) / (b.x - split.x);
        for (lo, hi, x0, x1) in [(a, b, a.x, split.x), (b, c, split.x, c.x)] {
            let top = lo.y.ceil() as usize;
            let bottom = frame.height.min(hi.y.ceil() as usize);
            if top >= bottom {
                continue;
            }
            frame.charge(bottom - top)?;
            let inverse = 1. / (hi.y - lo.y);
            let dx = (hi.x - lo.x) * inverse;
            let dz = (hi.z - lo.z) * inverse;
            let other = (x1 - x0) / (hi.y - lo.y);
            for y in top..bottom {
                let dy = y as f64 - lo.y;
                let at = lo.x + dx * dy;
                let z = lo.z + dz * dy;
                let end = x0 + other * dy;
                let left = at.min(end).ceil() as usize;
                let right = frame.width.min(at.max(end).ceil() as usize);
                if left >= right {
                    continue;
                }
                frame.charge(right - left)?;
                let start = (z + (left as f64 - at) * across) as f32;
                let row = y * frame.width;
                let depth = &mut self.nearest[row + left..row + right];
                let ink = &mut frame.ink[row + left..row + right];
                for (i, (old, cell)) in depth.iter_mut().zip(ink).enumerate() {
                    let q = start + across as f32 * i as f32;
                    let test = q + bias * (q * q);
                    if test > *old {
                        *old = test;
                        *cell = tone;
                    }
                }
            }
        }
        Ok(())
    }

    fn visibility(&self, index: usize, q: f64, feather: f64) -> f32 {
        // A narrow transition keeps coplanar railings attached as a
        // silhouette moves by a fraction of a pixel between samples.
        let gap = self.nearest[index] as f64 - q;
        (1.5 - gap / feather).clamp(0., 1.) as f32
    }

    pub(super) fn stroke(
        &self,
        frame: &mut Frame<'_>,
        [mut a, mut b]: [Vertex; 2],
        [mut w, mut k]: [f64; 2],
        ink: f64,
    ) -> Result<()> {
        let margin = 1. + 0.5 * w.max(k);
        if a.x.min(b.x) > frame.width as f64 + margin
            || a.x.max(b.x) < -margin
            || a.y.min(b.y) > frame.height as f64 + margin
            || a.y.max(b.y) < -margin
        {
            return Ok(());
        }
        let steep = (b.x - a.x).abs() < (b.y - a.y).abs();
        let (cols, rows) = if steep {
            swap(&mut a.x, &mut a.y);
            swap(&mut b.x, &mut b.y);
            (frame.height, frame.width)
        } else {
            (frame.width, frame.height)
        };
        if a.x > b.x {
            swap(&mut a, &mut b);
            swap(&mut w, &mut k);
        }
        let first = ((a.x + 0.5) as i32).max(0);
        let last = ((b.x + 0.5) as i32).min(cols as i32 - 1);
        if first > last {
            return Ok(());
        }
        let inverse = 1. / (b.x - a.x).max(0.0001);
        let slope = (b.y - a.y) * inverse;
        let factor = 0.5 * (1. + slope * slope).sqrt();
        frame.charge((last - first + 1) as usize)?;
        for i in first..=last {
            let distance = i as f64 - a.x;
            let u = (distance * inverse).clamp(0., 1.);
            let q = a.z + (b.z - a.z) * u;
            let feather = q * (0.65 / self.focal + 0.16 * q);
            let center = a.y + distance * slope;
            let half = (w + (k - w) * u) * factor;
            if center + half < -0.5 || center - half > rows as f64 {
                continue;
            }
            let low = ((center - half + 0.5) as i32).max(0);
            let high = ((center + half + 0.5) as i32).min(rows as i32 - 1);
            if low > high {
                continue;
            }
            frame.charge((high - low + 1) as usize)?;
            let cap = (2. * half).min(1.);
            for j in low..=high {
                let index = if steep {
                    i as usize * frame.width + j as usize
                } else {
                    j as usize * frame.width + i as usize
                };
                let mut value = (ink * cap.min(half + 0.5 - (center - j as f64).abs())) as f32;
                value *= (1.45 - 0.45 * value) * self.visibility(index, q, feather);
                frame.ink[index] = frame.ink[index].max(value);
            }
        }
        Ok(())
    }

    pub(super) fn spot(
        &self,
        frame: &mut Frame<'_>,
        a: Vertex,
        r: f64,
        ink: f64,
        glow: bool,
    ) -> Result<()> {
        if ink < 0.002 || r <= 0. || (glow && r < 0.3) {
            return Ok(());
        }
        let x0 = (a.x - r - 0.5) as usize;
        let x1 = ((a.x + r + 1.) as i32).min(frame.width as i32 - 1);
        let y0 = (a.y - r - 0.5) as usize;
        let y1 = ((a.y + r + 1.) as i32).min(frame.height as i32 - 1);
        if x1 < 0 || y1 < 0 || x0 > x1 as usize || y0 > y1 as usize {
            return Ok(());
        }
        let feather = a.z * (0.65 / self.focal + 0.22 * a.z);
        let inv = 1. / (r * r);
        for y in y0..=y1 as usize {
            frame.charge(x1 as usize - x0 + 1)?;
            let dy = y as f64 - a.y;
            for x in x0..=x1 as usize {
                let index = y * frame.width + x;
                let mask = self.visibility(index, a.z, feather) as f64;
                if mask <= 0. {
                    continue;
                }
                let dx = x as f64 - a.x;
                let distance = dx * dx + dy * dy;
                let dest = &mut frame.ink[index];
                if glow {
                    let q = (1. - distance * inv).max(0.) as f32;
                    *dest = (*dest as f64
                        + (q * q * q * q) as f64 * ink * mask * (1. - *dest) as f64)
                        as f32;
                } else {
                    let strength =
                        ink * mask * (2. * r).min((0.5 + r - distance.sqrt()).clamp(0., 1.));
                    *dest = dest.max(strength as f32);
                }
            }
        }
        Ok(())
    }
}
