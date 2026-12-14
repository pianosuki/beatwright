//! An equal-area cylindrical band around the eye, filtered in texture space.
//! Only rotation matters. The eye may move arbitrarily far from the origin.
use super::{invalid, Frame, Packet, Result};

#[derive(Clone, Copy)]
pub struct Panorama<'a> {
    pub width: usize,
    pub height: usize,
    pub pixels: &'a [u8],
}

impl Panorama<'_> {
    pub(super) fn validate(self) -> Result<()> {
        if !(2..=16_384).contains(&self.width)
            || !(2..=16_384).contains(&self.height)
            || self.pixels.len() > super::MAX_PIXELS
            || self.pixels.len() != self.width * self.height
        {
            return Err(invalid("invalid panorama dimensions or byte length"));
        }
        Ok(())
    }

    fn sample(self, x: f32, y: f32) -> f32 {
        if y < 0. || y >= self.height as f32 {
            return 0.;
        }
        let x = x + self.width as f32;
        let (i, j) = (x as usize, y as usize);
        let (a, b) = (x - i as f32, y - j as f32);
        let left = i % self.width;
        let right = (left + 1) % self.width;
        // Round each horizontal and vertical interpolation once. A second
        // f32 rounding can move a faint texel across an output level.
        let mix = |l: f32, r: f32, t: f32| (l as f64 + (r - l) as f64 * t as f64) as f32;
        let row = |j| {
            let start = j * self.width;
            let l = self.pixels[start + left] as f32;
            mix(l, self.pixels[start + right] as f32, a)
        };
        let top = row(j);
        mix(top, row((j + 1).min(self.height - 1)), b)
    }
}

type V = [f64; 3];

fn dot(a: V, b: V) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn cross(a: V, b: V) -> V {
    [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]
}

fn axis(src: &mut Packet<'_>) -> Result<V> {
    let v = [
        src.number(-1.01, 1.01)?,
        src.number(-1.01, 1.01)?,
        src.number(-1.01, 1.01)?,
    ];
    if (dot(v, v) - 1.).abs() > 1e-6 {
        return Err(invalid("expected a unit panorama axis"));
    }
    Ok(v)
}

impl Frame<'_> {
    pub(super) fn panorama(
        &mut self,
        src: &mut Packet<'_>,
        divisor: f64,
        texture: Panorama<'_>,
        step: Option<usize>,
    ) -> Result<()> {
        let right = axis(src)?;
        let up = axis(src)?;
        let forward = axis(src)?;
        let north = axis(src)?;
        let across = axis(src)?;
        if dot(right, up)
            .abs()
            .max(dot(right, forward).abs())
            .max(dot(up, forward).abs())
            .max(dot(north, across).abs())
            > 1e-6
        {
            return Err(invalid("panorama axes must be perpendicular"));
        }
        let mid = cross(across, north);
        let lens = src.number(1e-6, 1e7)?;
        let scale = divisor.recip();
        let offset = (scale - 1.) * 0.5;
        let spin = src.number(-std::f64::consts::PI, std::f64::consts::PI)?;
        let band = src.number(1e-6, 1e6)?;
        let gain = src.number(0., 1.)? / 255.;
        if gain == 0. {
            return Ok(());
        }
        let period = texture.width as f64;
        // Keep the angular error small at short focal lengths. Split the
        // final strip even when the output width is odd.
        let stride = step.unwrap_or_else(|| ((lens * scale / 32.) as usize).clamp(1, 16));
        if !(1..=16).contains(&stride) {
            return Err(invalid("invalid panorama sample spacing"));
        }
        for j in 0..self.height {
            self.charge(self.width)?;
            let dy = self.height as f64 * 0.5 / scale - (j as f64 - offset) / scale;
            let base: V = std::array::from_fn(|i| forward[i] * lens + up[i] * dy);
            let uv = |i: usize| {
                let dx = (i as f64 - offset) / scale - self.width as f64 * 0.5 / scale;
                let ray: V = std::array::from_fn(|k| base[k] + right[k] * dx);
                let lat = dot(ray, north) / dot(ray, ray).sqrt();
                let lon = dot(ray, across).atan2(dot(ray, mid));
                (
                    period * (0.5 + (lon + spin) / std::f64::consts::TAU),
                    texture.height as f64 * (0.5 - lat * band),
                )
            };
            let mut from = uv(0);
            for i in (0..self.width).step_by(stride) {
                let n = stride.min(self.width - i);
                let to = uv(i + n);
                let mut dx = to.0 - from.0;
                if dx.abs() > period * 0.5 {
                    dx -= period.copysign(dx);
                }
                if from.1.max(to.1) >= 0. && from.1.min(to.1) < texture.height as f64 {
                    for k in 0..n {
                        let q = k as f64 / n as f64;
                        let x = (from.0 + dx * q) as f32;
                        let y = (from.1 + (to.1 - from.1) * q) as f32;
                        let pixel = &mut self.ink[j * self.width + i + k];
                        *pixel = pixel.max((texture.sample(x, y) as f64 * gain) as f32);
                    }
                }
                from = to;
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn faint_bilinear_sample_rounds_once_per_axis() {
        let sky = Panorama {
            width: 2,
            height: 2,
            pixels: &[31, 12, 14, 13],
        };
        let value = sky.sample(825. / 2048., 2897. / 16384.);
        let luminance = (value as f64 * (0.61 / 255.)) as f32;
        assert_eq!((24.5 + 203. * luminance) as u8, 35);
    }

    #[test]
    fn sample_wraps_at_either_seam_and_clamps_the_last_row() {
        let sky = Panorama {
            width: 3,
            height: 2,
            pixels: &[0, 0, 0, 40, 20, 80],
        };
        for x in [-0.25, 2.75, 5.75] {
            assert_eq!(sky.sample(x, 1.5), 50.);
        }
        assert_eq!(sky.sample(0.5, 2.), 0.);
        assert_eq!(sky.sample(0.5, -0.01), 0.);
    }
}
