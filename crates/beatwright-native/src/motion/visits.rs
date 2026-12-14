//! Fit the four channels of a single projected sprite visit. The caller owns
//! the score, feature selection and texture. Only this bounded visit is live.
use super::{relax, split_by, sweep, Key, Pair, Sample};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

pub(crate) mod collect;
mod encode;

type Result<T> = std::result::Result<T, &'static str>;

#[derive(Clone, Copy)]
struct Pose {
    at: i32,
    center: Pair,
    size: Pair,
    angle: f64,
    opacity: f64,
    taper: f64,
}

fn samples(data: &[u8]) -> Result<Vec<Pose>> {
    let (rows, tail) = data.as_chunks::<32>();
    if !tail.is_empty() || rows.is_empty() || rows.len() > 32_768 {
        return Err("Use 1 to 32768 complete sprite samples");
    }
    let mut result = Vec::with_capacity(rows.len());
    let mut previous = -1;
    for row in rows {
        let fields: &[[u8; 4]; 8] = row.as_chunks::<4>().0.try_into().unwrap();
        let time = i32::from_le_bytes(fields[0]);
        let [_, x, y, w, h, a, o, taper] = fields.map(|b| f32::from_le_bytes(b) as f64);
        if time <= previous
            || !(x.abs() <= 1e7
                && y.abs() <= 1e7
                && 0. < w
                && w <= 1e7
                && 0. < h
                && h <= 1e7
                && a.abs() <= 1e6
                && (0.0..=1.).contains(&o)
                && taper.abs() <= 1.)
        {
            return Err("Invalid sprite pose or timestamps outside strictly increasing nonnegative i32 milliseconds");
        }
        previous = time;
        result.push(Pose {
            at: time,
            center: [x, y],
            size: [w, h],
            angle: a,
            opacity: o,
            taper,
        });
    }
    Ok(result)
}

type Summary = (i32, i32, f64, f64, f64, f64, f64);

fn summary(p: &[Pose]) -> Summary {
    let mut peak = 0.0_f64;
    let mut area = 0.0_f64;
    let (mut mean, mut alpha, mut weight, mut taper) = (0., 0., 0., 0.);
    for v in p {
        peak = peak.max(v.opacity);
        let [w, h] = v.size;
        let z = (w as f32 * v.opacity as f32) as f64;
        area = area.max((w as f32 * h as f32 * v.opacity as f32) as f64);
        mean += w;
        alpha += v.opacity;
        taper += v.taper * z;
        weight += z;
    }
    let n = p.len() as f64;
    (
        p[0].at,
        p[p.len() - 1].at,
        mean / n,
        alpha / n,
        peak,
        area,
        if weight > 0. { taper / weight } else { 0. },
    )
}

#[pyfunction]
pub(crate) fn _summarize_visit(py: Python<'_>, data: &[u8]) -> PyResult<Summary> {
    py.detach(|| samples(data).map(|p| summary(&p)))
        .map_err(PyValueError::new_err)
}

#[derive(FromPyObject)]
pub(crate) struct Tolerance {
    pixels: f64,
    opacity: f64,
    width: (f64, f64),
    height: (f64, f64),
    coverage: Option<(f64, f64)>,
    ellipse: bool,
    tighten: bool,
    tighten_fade: bool,
    movable: bool,
    guard_rounding: bool,
    smooth: bool,
    smooth_height: bool,
}

#[derive(FromPyObject)]
pub(crate) struct Output {
    canvas: (u32, u32),
    texture: (u32, u32),
    padding: (f64, f64),
    compact: bool,
    shorten: bool,
    trim: bool,
}

type Interval = (i32, i32, f64);

fn bounded(q: f64) -> bool {
    (1e-8..=1e7).contains(&q)
}

fn validate(profile: &Tolerance, encoding: &Output, overrides: &[u8]) -> Result<Vec<Interval>> {
    let scale_ok = |(a, b): (f64, f64)| bounded(a) && (0.0..=1e6).contains(&b);
    if !bounded(profile.pixels)
        || !(1e-8..=1.).contains(&profile.opacity)
        || !scale_ok(profile.width)
        || !scale_ok(profile.height)
        || profile
            .coverage
            .is_some_and(|(a, b)| !bounded(a) || !bounded(b))
    {
        return Err("Invalid sprite fitting tolerance");
    }
    let Output {
        canvas: (w, h),
        texture: (tw, th),
        padding: (x, y),
        ..
    } = *encoding;
    if [w, h, tw, th].iter().any(|n| !(1..=65536).contains(n))
        || !(1e-4..=1e4).contains(&x)
        || !(1e-4..=1e4).contains(&y)
    {
        return Err("Invalid canvas, texture or padding for sprite output");
    }
    let (rows, tail) = overrides.as_chunks::<16>();
    if !tail.is_empty() || rows.len() > 64 {
        return Err("Use up to 64 complete sprite tolerance windows");
    }
    let mut windows = Vec::with_capacity(rows.len());
    let mut prev = 0;
    for row in rows {
        let a = i32::from_le_bytes(row[0..4].try_into().unwrap());
        let b = i32::from_le_bytes(row[4..8].try_into().unwrap());
        let q = f64::from_le_bytes(row[8..16].try_into().unwrap());
        if a < prev || a >= b || !bounded(q) {
            return Err(
                "Tolerance windows need ordered, disjoint intervals and positive pixel bounds",
            );
        }
        windows.push((a, b, q));
        prev = b;
    }
    Ok(windows)
}

impl Tolerance {
    fn limit(&self, v: Pose, windows: &[Interval]) -> f64 {
        let i = windows.partition_point(|&(_, b, _)| b <= v.at);
        let pixels = match windows.get(i) {
            Some(&(a, _, q)) if a <= v.at => q,
            _ => self.pixels,
        };
        if let Some((floor, budget)) = self.coverage {
            let area = (v.size[0] * v.size[1] * v.opacity).max(1.);
            pixels.min(floor.max(budget / area.sqrt()))
        } else {
            pixels
        }
    }

    fn diameter(&self, v: Pose) -> f64 {
        let [w, h] = v.size;
        if self.ellipse {
            (w as f32 - h as f32).abs() as f64
        } else {
            w.max(h)
        }
    }
}

#[derive(Copy, Clone, PartialEq)]
enum Property {
    Move,
    Size,
    Turn,
    Fade,
}
use Property::*;

impl Property {
    fn sample(self, v: Pose, q: f64, tolerance: &Tolerance) -> Sample {
        let (value, limit) = match self {
            Move => (v.center, [q, q]),
            Size => (
                v.size,
                [
                    tolerance.width.0 * q + v.size[0] * tolerance.width.1,
                    tolerance.height.0 * q + v.size[1] * tolerance.height.1,
                ],
            ),
            Turn => (
                [v.angle, 0.],
                [2. * q / tolerance.diameter(v).max(1e-9), 1.],
            ),
            Fade => ([v.opacity, 0.], [tolerance.opacity, 1.]),
        };
        Sample {
            time: v.at as f64,
            value,
            limit,
        }
    }

    fn fit(self, poses: &[Pose], limits: &[f64], t: &Tolerance) -> Vec<Key> {
        let mut source: Vec<Sample> = poses
            .iter()
            .zip(limits)
            .map(|(&v, &q)| self.sample(v, q, t))
            .collect();
        let mut keys = split_by(&source, 256 * source.len(), |i, a, b, u| {
            let p = source[i];
            let gap = |axis: usize| {
                (p.value[axis] - (a.value[axis] + (b.value[axis] - a.value[axis]) * u)).abs()
            };
            match self {
                Turn => gap(0) * t.diameter(poses[i]) / (2. * limits[i]),
                Fade => gap(0) / p.limit[0],
                _ => (gap(0) / p.limit[0]).max(gap(1) / p.limit[1]),
            }
        });
        let tighten = if self == Fade {
            t.tighten_fade
        } else {
            t.tighten
        };
        if tighten && keys.len() > 3 {
            for reverse in [false, true] {
                sweep::<true>(&source, &mut keys, reverse, false, false);
            }
        }
        if t.movable && self != Fade && keys.len() > 2 {
            for s in &mut source {
                match self {
                    Turn => s.limit[0] = s.limit[0].min(0.09),
                    Size => {
                        for i in 0..2 {
                            s.limit[i] = s.limit[i].min(0.30 * s.value[i]);
                        }
                    }
                    _ => {}
                }
            }
            for reverse in [false, true] {
                sweep::<true>(&source, &mut keys, reverse, true, t.guard_rounding);
            }
        }
        if t.smooth && self != Fade && keys.len() > 2 {
            // Refinement measures displacement from the original samples.
            // The narrower corridor only governed the endpoint search.
            for (i, s) in source.iter_mut().enumerate() {
                *s = self.sample(poses[i], limits[i], t);
                if self == Size {
                    for axis in 0..2 {
                        s.limit[axis] = s.limit[axis].min(0.25 * s.value[axis]);
                    }
                }
            }
            relax::<true>(&source, &mut keys, 0);
            if self == Move || (self == Size && t.smooth_height) {
                relax::<true>(&source, &mut keys, 1);
            }
            for k in &mut keys {
                k.value = k.value.map(|v| v as f32 as f64);
            }
        }
        keys
    }
}

struct Fit {
    data: Vec<u8>,
    counts: [usize; 4],
    errors: [f64; 6],
}

fn fit(poses: &[Pose], t: &Tolerance, output: &Output, windows: &[Interval]) -> Result<Fit> {
    if poses.len() < 2 {
        return Err("A sprite visit requires at least two samples");
    }
    let limits: Vec<_> = poses.iter().map(|&v| t.limit(v, windows)).collect();
    let mut adjusted = poses.to_vec();
    let mut series = [Move, Size, Turn, Fade].map(|c| c.fit(poses, &limits, t));
    for (c, keys) in [Move, Size, Turn, Fade].into_iter().zip(&series) {
        for k in keys {
            let v = &mut adjusted[k.index];
            match c {
                Move => v.center = k.value,
                Size => v.size = k.value,
                Turn => v.angle = k.value[0],
                Fade => v.opacity = k.value[0],
            }
        }
    }
    if series[2].len() == 2
        && poses[0].angle.abs() <= 0.0001
        && poses.last().unwrap().angle.abs() <= 0.0001
        && poses
            .iter()
            .zip(&limits)
            .all(|(&v, &limit)| v.angle.abs() * t.diameter(v) <= 2. * limit)
    {
        series[2].clear();
    }
    encode::commands(poses, &adjusted, &series, t, output, windows)
}

type Encoded<'py> = (Bound<'py, PyBytes>, [usize; 4], [f64; 6]);

#[pyfunction]
pub(crate) fn _fit_visit<'py>(
    py: Python<'py>,
    data: &[u8],
    tolerance: Tolerance,
    output: Output,
    overrides: &[u8],
) -> PyResult<Encoded<'py>> {
    let result = py
        .detach(|| {
            let windows = validate(&tolerance, &output, overrides)?;
            fit(&samples(data)?, &tolerance, &output, &windows)
        })
        .map_err(PyValueError::new_err)?;
    Ok((PyBytes::new(py, &result.data), result.counts, result.errors))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn malformed_samples_never_reach_the_search() {
        assert!(samples(&[]).is_err());
        assert!(samples(&[0; 31]).is_err());
        let mut row = [0; 32];
        row[12..16].copy_from_slice(&1_f32.to_le_bytes());
        row[16..20].copy_from_slice(&1_f32.to_le_bytes());
        assert!(samples(&row).is_ok());
        assert!(samples(&row.repeat(2)).is_err());
        row[20..24].copy_from_slice(&f32::NAN.to_le_bytes());
        assert!(samples(&row).is_err());
    }

    #[test]
    fn a_hidden_wide_line_cannot_change_the_taper() {
        let a = Pose {
            at: 2,
            center: [0., 0.],
            size: [1., 2.],
            angle: 0.,
            opacity: 0.75,
            taper: 0.5,
        };
        let b = Pose {
            at: 4,
            size: [100., 500.],
            opacity: 0.,
            taper: -1.,
            ..a
        };
        assert_eq!(summary(&[a, b]), (2, 4, 50.5, 0.375, 0.75, 1.5, 0.5));
    }
}
