//! Grade coverage before quantization. Chroma is the mean of the four
//! unrounded tint contributions in each 2 by 2 video sample.
use super::{invalid, poll, Frame, Result};

#[derive(Clone, Copy)]
pub struct Tint {
    pub yuv: (f64, f64, f64),
    pub opacity: f64,
    pub gain: f64,
    pub ring: Option<(f64, f64, f64)>,
}

impl Tint {
    fn strength(self, distance: f64) -> f64 {
        if let Some((radius, width, base)) = self.ring {
            let q = (distance - radius) / width;
            self.opacity * (base + (1. - base) * (-q * q).exp())
        } else {
            self.opacity
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Output {
    Gray8,
    Yuv420p,
    Rgb24,
}

#[derive(Clone, Copy)]
pub struct Exposure {
    pub dark: u8,
    pub light: u8,
    pub wipe: Option<(f64, f64)>,
    pub block: usize,
    pub fade: Option<(u8, f64)>,
    pub cross_glow: Option<(f64, f64, f64)>,
    pub tint: Option<Tint>,
    pub output: Output,
}

impl Default for Exposure {
    fn default() -> Self {
        Self {
            dark: 0,
            light: 255,
            wipe: None,
            block: 1,
            fade: None,
            cross_glow: None,
            tint: None,
            output: Output::Gray8,
        }
    }
}

impl Exposure {
    pub(super) fn validate(self, width: usize, height: usize) -> Result<()> {
        if self.output != Output::Gray8 && (!width.is_multiple_of(2) || !height.is_multiple_of(2)) {
            return Err(invalid("yuv420p and rgb24 need even output dimensions"));
        }
        let valid_span = |(radius, feather): (f64, f64)| {
            (-1e7..=1e7).contains(&radius) && (1e-6..=1e7).contains(&feather)
        };
        if !matches!(self.block, 1 | 2) || self.wipe.is_some_and(|w| !valid_span(w)) {
            return Err(invalid("invalid radial wipe"));
        }
        if let Some(tint) = self.tint {
            let (y, u, v) = tint.yuv;
            if [y, u, v].iter().any(|x| !(0.0..=255.).contains(x))
                || !(0.0..=1.).contains(&tint.opacity)
                || !(0.0..=64.).contains(&tint.gain)
                || tint
                    .ring
                    .is_some_and(|(r, w, base)| !valid_span((r, w)) || !(0.0..=1.).contains(&base))
            {
                return Err(invalid("invalid highlight tint"));
            }
        }
        if self
            .fade
            .is_some_and(|(_, amount)| !(0.0..=1.).contains(&amount))
        {
            return Err(invalid("invalid fade"));
        }
        if self.cross_glow.is_some_and(|(power, near, far)| {
            !(0.0..=1.).contains(&power)
                || !(1e-6..=16_384.).contains(&near)
                || !(near..=16_384.).contains(&far)
        }) {
            return Err(invalid("invalid cross glow"));
        }
        Ok(())
    }

    fn endpoints(self) -> (f64, f64) {
        let (target, amount) = self.fade.unwrap_or((0, 0.));
        let remaining = 1. - amount;
        let start = target as f64 + (self.dark as f64 - target as f64) * remaining;
        let step = (self.light as f64 - self.dark as f64) * remaining;
        (start, step)
    }
}

impl Frame<'_> {
    // The first pass is symmetric. The second reads only its result so a
    // bright pixel cannot feed back into the next row.
    fn cross_glow(&mut self, (power, near, far): (f64, f64, f64), divisor: f64) -> Result<()> {
        let scale = |r: f64| (r / divisor).round().max(1.) as usize;
        let (near, far) = (scale(near), scale(far));
        let w = self.width;
        if power == 0. || self.height <= 2 * near {
            return Ok(());
        }
        self.charge(8 * self.ink.len())?;
        let mut first = Vec::with_capacity(self.ink.len());
        for row in self.ink.chunks(w) {
            poll(self.token)?;
            if w <= 2 * far {
                first.extend_from_slice(row);
                continue;
            }
            first.extend_from_slice(&row[..far]);
            for i in far..w - far {
                let a = row[i - near].max(row[i + near]);
                let b = row[i - far].max(row[i + far]);
                first.push(0.27 * b + 0.51 * a + 0.42 * row[i]);
            }
            first.extend_from_slice(&row[w - far..]);
        }
        let gap = w * near;
        for y in near..self.height - near {
            poll(self.token)?;
            for i in y * w..(y + 1) * w {
                let l = first[i] + 0.57 * first[i - gap].max(first[i + gap]);
                let a = &mut self.ink[i];
                *a = (*a + (power as f32) * (1. - *a) * l * l).min(1.);
            }
        }
        Ok(())
    }

    pub(super) fn expose(mut self, levels: Exposure, divisor: f64) -> Result<Vec<u8>> {
        if levels.output != Output::Rgb24 {
            return self.planes(levels, divisor);
        }
        // Each output pixel takes U and V from its enclosing 2 by 2 video block.
        let (w, n, token) = (self.width, self.ink.len(), self.token);
        self.charge(n)?;
        let yuv = self.planes(levels, divisor)?;
        let mut rgb = Vec::with_capacity(n * 3);
        for (j, row) in yuv[..n].chunks(w).enumerate() {
            poll(token)?;
            for (i, code) in row.iter().enumerate() {
                let index = n + (j / 2) * (w / 2) + i / 2;
                let y = (*code as f64 - 16.) * 1.164;
                let u = yuv[index] as f64 - 128.;
                let v = yuv[index + n / 4] as f64 - 128.;
                rgb.push((y + 1.596 * v) as u8);
                rgb.push((y - 0.392 * u - 0.813 * v) as u8);
                rgb.push((y + 2.017 * u) as u8);
            }
        }
        Ok(rgb)
    }

    fn planes(mut self, levels: Exposure, divisor: f64) -> Result<Vec<u8>> {
        if let Some(glow) = levels.cross_glow {
            self.cross_glow(glow, divisor)?;
        }
        let n = self.ink.len();
        let bytes = if levels.output != Output::Gray8 {
            n + n / 2
        } else {
            n
        };
        let mut output = Vec::with_capacity(bytes);
        let (black, step) = levels.endpoints();
        if levels.wipe.is_none() && levels.tint.is_none() {
            let from = black as f32 + 0.5;
            let slope = step as f32;
            for row in self.ink.chunks(self.width) {
                poll(self.token)?;
                output.extend(row.iter().map(|v| (from + v.min(1.) * slope) as u8));
            }
            output.resize(bytes, 128);
            return Ok(output);
        }
        let block = levels.block;
        let center = |n: usize| (n as f64 - block as f64) * 0.5;
        output.resize(bytes, 128);
        // Sample each radial effect once per block. Group four output pixels
        // for chroma even when the author chose an individual wipe per pixel.
        for j in (0..self.height).step_by(2) {
            poll(self.token)?;
            for i in (0..self.width).step_by(2) {
                let mut amount = 0.;
                let mut progress = 1.;
                let mut strength = 0.;
                for y in j..(j + 2).min(self.height) {
                    for x in i..(i + 2).min(self.width) {
                        if block == 1 || (y == j && x == i) {
                            let dx = x as f64 - center(self.width);
                            let dy = y as f64 - center(self.height);
                            let distance = (dx * dx + dy * dy).sqrt() * divisor;
                            if let Some((radius, feather)) = levels.wipe {
                                let q = ((radius - distance) / feather).clamp(0., 1.);
                                progress = q * q * (3. - 2. * q);
                            }
                            if let Some(tint) = levels.tint {
                                strength = tint.strength(distance);
                            }
                        }
                        let index = y * self.width + x;
                        let v = self.ink[index].min(1.) as f64;
                        let value = v + (1. - 2. * v) * (1. - progress);
                        let mut luma = black + step * value;
                        if let Some(tint) = levels.tint {
                            let weight = strength * (v * tint.gain).min(1.);
                            amount += weight;
                            luma += (tint.yuv.0 - luma) * weight;
                        }
                        output[index] = (0.5 + luma) as u8;
                    }
                }
                if let (true, Some(tint)) = (levels.output != Output::Gray8, levels.tint) {
                    let offset = n + (j / 2) * (self.width / 2) + i / 2;
                    output[offset] = (128.5 + (tint.yuv.1 - 128.) * 0.25 * amount) as u8;
                    output[offset + n / 4] = (128.5 + (tint.yuv.2 - 128.) * 0.25 * amount) as u8;
                }
            }
        }
        Ok(output)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::CancellationToken;

    #[test]
    fn yuv_averages_the_unrounded_signal() {
        let token = CancellationToken::new();
        let f = Frame {
            ink: vec![0., 1., 0., 0.],
            width: 2,
            height: 2,
            remaining: 0,
            token: &token,
        };
        let levels = Exposure {
            dark: 24,
            light: 227,
            tint: Some(Tint {
                yuv: (91., 98., 220.),
                opacity: 1.,
                gain: 1.8,
                ring: None,
            }),
            output: Output::Yuv420p,
            ..Exposure::default()
        };
        assert_eq!(f.expose(levels, 1.).unwrap(), [24, 91, 24, 24, 121, 151]);
        assert!(levels.validate(3, 2).is_err());
        for bad in [
            Exposure {
                fade: Some((235, f64::NAN)),
                ..levels
            },
            Exposure {
                cross_glow: Some((1., 3., 2.)),
                ..levels
            },
            Exposure {
                tint: Some(Tint {
                    gain: 100.,
                    ..levels.tint.unwrap()
                }),
                ..levels
            },
            Exposure {
                tint: Some(Tint {
                    ring: Some((2., 0., 1.)),
                    ..levels.tint.unwrap()
                }),
                ..levels
            },
        ] {
            assert!(bad.validate(2, 2).is_err());
        }
    }
}
