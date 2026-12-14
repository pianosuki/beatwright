//! Water shading and highlight bloom for row-major monochrome ink buffers.

use super::Result;
use std::mem::swap;
use std::sync::LazyLock;

#[derive(Clone, Copy)]
pub(super) struct OceanView {
    pub(super) right: [f64; 3],
    pub(super) vertical: [f64; 3],
    pub(super) forward: [f64; 3],
    pub(super) eye: [f64; 3],
    /// Focal length in logical pixels.
    pub(super) focal: f64,
}

#[derive(Clone, Copy)]
pub(super) struct Water {
    /// World-space height of the water plane.
    pub(super) level: f64,
    /// Elapsed seconds in the wave animation.
    pub(super) seconds: f64,
    /// Combined opacity of the water and its layer.
    pub(super) opacity: f64,
}

const WAVE_SAMPLES: usize = 1024;
static SINE: LazyLock<[f32; WAVE_SAMPLES]> = LazyLock::new(|| {
    std::array::from_fn(|i| (std::f64::consts::TAU * i as f64 / WAVE_SAMPLES as f64).sin() as f32)
});

fn wave(samples: &[f32; WAVE_SAMPLES], phase: f32) -> f32 {
    let mut at = phase * (WAVE_SAMPLES as f64 / std::f64::consts::TAU) as f32;
    // Reduce large phases before the integer conversion. The table period is
    // a power of two, so this retains the cell and fraction after f32 rounding.
    if at.abs() >= i32::MAX as f32 {
        at %= WAVE_SAMPLES as f32;
    }
    if !at.is_finite() {
        return 0.;
    }
    let cell = at.floor();
    let index = cell as i32 as usize;
    let a = samples[index & (WAVE_SAMPLES - 1)];
    let b = samples[index.wrapping_add(1) & (WAVE_SAMPLES - 1)];
    a + (b - a) * (at - cell)
}

fn ramp(a: f32, b: f32, value: f32) -> f32 {
    let u = ((value - a) / (b - a)).clamp(0., 1.);
    u * u * (3. - 2. * u)
}

fn reflected_ink(ink: &[f32], (width, height): (usize, usize), x: f32, y: f32) -> f32 {
    // A displaced footprint outside the reflection carries no ink. A
    // one-pixel axis extends its single texel so it can still be sampled.
    let x = if width == 1 { 0. } else { x };
    let y = if height == 1 { 0. } else { y };
    if !(0. <= x && x < (width - 1).max(1) as f32 && 0. <= y && y < (height - 1).max(1) as f32) {
        return 0.;
    }
    let (i, j) = (x as usize, y as usize);
    let right = (i + 1).min(width - 1);
    let bottom = (j + 1).min(height - 1) * width;
    let top = j * width;
    let dx = x - i as f32;
    let a = ink[top + i] + (ink[top + right] - ink[top + i]) * dx;
    let b = ink[bottom + i] + (ink[bottom + right] - ink[bottom + i]) * dx;
    a + (b - a) * (y - j as f32)
}

const HORIZON: f64 = -0.016;

/// Overwrite the water layer using a same-size reflection rendered from the
/// mirrored camera. At or below the water plane the destination is untouched.
///
/// The caller supplies validated dimensions, finite parameters, positive focal
/// length and scale, and width × height ink buffers.
/// Scale is output pixels per logical pixel. The gate is centered on both axes.
/// The callback charges work before each output or sample row. An error can
/// leave the destination partially written.
pub(super) fn surface(
    dst: &mut [f32],
    reflection: &[f32],
    size: (usize, usize),
    scale: f64,
    camera: OceanView,
    params: Water,
    mut row: impl FnMut(usize) -> Result<()>,
) -> Result<()> {
    let (width, height) = size;
    let elevation = camera.eye[1] - params.level;
    if elevation <= 0. {
        return Ok(());
    }

    let inv_focal_px = 1. / (scale * camera.focal);
    let across = camera.right.map(|v| v * inv_focal_px);
    // Map logical pixel centers to output pixel centers, as for the reflection.
    let offset = (scale - 1.) * 0.5;
    let center_x = width as f64 * 0.5 + offset;
    let center_y = height as f64 * 0.5 / scale;
    let scale_px = scale as f32;
    let elevation = elevation as f32;
    let seconds = params.seconds as f32;
    let opacity = params.opacity as f32;

    // Even dimensions need an anchor just beyond the last pixel. Odd
    // dimensions end on an anchor. Keep only two anchor rows live.
    let samples = width / 2 + 1;
    row(2 * samples)?;
    let mut top = vec![0.; samples];
    let mut bottom = vec![0.; samples];
    let sine = &*SINE;
    let wave = |phase| wave(sine, phase);
    let sample = |ray: [f64; 3], x: usize, y: usize| -> f32 {
        if ray[1] >= HORIZON || !ray[1].is_finite() {
            return 0.;
        }
        let depth = -elevation / ray[1] as f32;
        let reach = ramp(0.016, 0.049, -ray[1] as f32);
        if !depth.is_finite() {
            return opacity * reach * 0.055;
        }
        let wx = (camera.eye[0] + ray[0] * f64::from(depth)) as f32;
        let wz = (camera.eye[2] + ray[2] * f64::from(depth)) as f32;
        let near = 76. / (76. + depth);
        let swell = wave(0.074 * wx + 0.39 * wz - 0.83 * seconds);
        let chop = wave(-0.19 * wx + 0.73 * wz - 1.23 * seconds + 0.80 * swell);
        let ripple = wave(0.31 * wx + 2.32 * wz - 1.95 * seconds + 1.48 * chop);
        let breaks = wave(0.44 * wx - 0.28 * wz + 0.45 * seconds + 0.6 * swell);
        let fine = ramp(128., 53., depth);
        let coarse = ramp(440., 156., depth);
        let crest = (0.66 * chop + 0.43 * ripple * fine + 0.34 * breaks - 0.29).max(0.);
        let streak = crest * crest;
        let silver = ((ripple - 0.68) * 3.125).max(0.) * (breaks + 0.12).max(0.);
        let channel = 1. / (1. + 0.00021 * wx * wx);
        let sheen = 0.055
            + 0.029 * near
            + coarse * ((0.008 + 0.012 * channel) * swell + (0.068 + 0.082 * channel) * streak)
            + fine * silver * silver * (0.056 + 0.029 * channel);

        // World-space ripples displace the reflection in output pixel units.
        let dx = scale_px * (1.8 * chop + 2.1 * ripple * fine) * (0.6 + near);
        let dy = scale_px * (2.9 * swell + 3.6 * chop + 4.7 * ripple * fine) * (0.7 + near);
        let (x, y) = (x as f32, y as f32);
        let glint = reflected_ink(reflection, size, x + dx, y + dy);
        let wash = reflected_ink(reflection, size, x + 0.5 * dx, y + dy + 3.2 * scale_px);
        let reflected = (0.24 + 0.38 * streak) * glint + 0.14 * wash;
        opacity * reach * (sheen + reflected)
    };

    let sample_row = |y: usize, out: &mut [f32]| {
        let logical_y = (y as f64 - offset) / scale;
        let up = (center_y - logical_y) / camera.focal;
        let left: [f64; 3] = std::array::from_fn(|k| {
            camera.forward[k] + camera.vertical[k] * up - across[k] * center_x
        });
        if left[1].min(left[1] + across[1] * width as f64) >= HORIZON {
            out.fill(0.);
            return;
        }
        for (i, value) in out.iter_mut().enumerate() {
            let x = 2 * i;
            let ray = std::array::from_fn(|k| left[k] + across[k] * x as f64);
            *value = sample(ray, x, y);
        }
    };

    row(samples)?;
    sample_row(0, &mut top);
    for (y, pixels) in dst.chunks_exact_mut(width).enumerate() {
        if y % 2 == 0 {
            row(width)?;
            for (x, pixel) in pixels.iter_mut().enumerate() {
                let i = x / 2;
                let a = top[i];
                *pixel = if x % 2 == 0 {
                    a
                } else {
                    0.5 * (a + top[i + 1])
                };
            }
        } else {
            row(samples)?;
            sample_row(y + 1, &mut bottom);
            row(width)?;
            for (x, pixel) in pixels.iter_mut().enumerate() {
                let i = x / 2;
                let (a, c) = (top[i], bottom[i]);
                *pixel = if x % 2 == 0 {
                    0.5 * (a + c)
                } else {
                    let (b, d) = (top[i + 1], bottom[i + 1]);
                    0.25 * (a + b + c + d)
                };
            }
            swap(&mut top, &mut bottom);
        }
    }
    Ok(())
}

const BLOOM_CELL: f32 = 8.;
const MAX_BLOOM_CELLS_PER_AXIS: usize = 256;
const BLOOM_KERNEL: [f32; 7] = [1., 2., 3., 4., 3., 2., 1.];

fn blur(
    src: &[f32],
    dst: &mut [f32],
    (cols, rows): (usize, usize),
    horizontal: bool,
    row: &mut impl FnMut(usize) -> Result<()>,
) -> Result<()> {
    let stride = if horizontal { 1 } else { cols };
    let last = if horizontal { cols - 1 } else { rows - 1 };
    for (j, pixels) in dst.chunks_exact_mut(cols).enumerate() {
        row(cols * BLOOM_KERNEL.len())?;
        for (i, pixel) in pixels.iter_mut().enumerate() {
            let (axis, base) = if horizontal { (i, j * cols) } else { (j, i) };
            let mut sum = 0.;
            for (tap, weight) in BLOOM_KERNEL.into_iter().enumerate() {
                let at = axis.saturating_add_signed(tap as isize - 3).min(last);
                sum += weight * src[base + at * stride];
            }
            *pixel = sum / 16.;
        }
    }
    Ok(())
}

fn bloom_position(pixel: usize, span: usize, cells: usize) -> (usize, f32) {
    let span = span as f32;
    let center = (pixel as f32 - 0.5 * (span - 1.)) / span;
    // On axes with at least two cells, the upper clamp gives the penultimate
    // cell a small weight. A singleton axis always samples its only cell.
    let at = center.clamp(0., (cells as f32 - 1.001).max(0.));
    let lower = at as usize;
    (lower, at - lower as f32)
}

fn mix(a: f32, b: f32, u: f32) -> f32 {
    // Subtract in f32, then round once after the weighted addition.
    (f64::from(a) + f64::from(b - a) * f64::from(u)) as f32
}

/// Add bloom in place to a validated width × height ink buffer. Scale is
/// output pixels per logical pixel. Intensity is the strength of the overlay.
///
/// Eight logical pixels form a cell, rounded to a whole output pixel. At
/// extreme scales the cell size grows to cap the grid at 256 × 256. The
/// callback charges gathering, blur and output work. An error during output
/// can leave the destination partially written.
pub(super) fn bloom(
    dst: &mut [f32],
    (width, height): (usize, usize),
    scale: f64,
    intensity: f64,
    mut row: impl FnMut(usize) -> Result<()>,
) -> Result<()> {
    let intensity = intensity as f32;
    if intensity == 0. {
        return Ok(());
    }
    let span = ((f64::from(BLOOM_CELL) * scale).round() as usize)
        .max(width.max(height).div_ceil(MAX_BLOOM_CELLS_PER_AXIS));
    let (cols, rows) = (width.div_ceil(span), height.div_ceil(span));
    let cells = cols * rows;
    row(2 * cells)?;
    let mut highlights = vec![0.; cells];
    let mut scratch = vec![0.; cells];

    // Accumulate one scanline at a time in very large cells. Summing up to
    // a full frame of faint contributions in f32 can accumulate rounding error.
    let sum_scanlines = span > 64;
    for (y, pixels) in dst.chunks_exact(width).enumerate() {
        row(width)?;
        let j = y / span;
        let tile_height = span.min(height - j * span);
        for (i, tile) in pixels.chunks(span).enumerate() {
            // Normalize by the actual area of partial cells at the edges.
            let gain = (0.21 * BLOOM_CELL * BLOOM_CELL) / (tile.len() * tile_height) as f32;
            let cell = &mut highlights[j * cols + i];
            let start = if sum_scanlines { 0. } else { *cell };
            let sum = tile.iter().fold(start, |sum, &ink| {
                let q = (ink - 0.39).max(0.);
                sum + q * q * gain
            });
            *cell = if sum_scanlines { *cell + sum } else { sum };
        }
    }

    for _ in 0..2 {
        blur(&highlights, &mut scratch, (cols, rows), true, &mut row)?;
        blur(&scratch, &mut highlights, (cols, rows), false, &mut row)?;
    }

    row(width)?;
    let columns: Vec<_> = (0..width).map(|x| bloom_position(x, span, cols)).collect();
    // bloom_position leaves room for the neighbor on every non-singleton axis.
    let column_step = usize::from(cols > 1);
    let row_step = usize::from(rows > 1);
    for (y, pixels) in dst.chunks_exact_mut(width).enumerate() {
        row(width)?;
        let (top_row, v) = bloom_position(y, span, rows);
        let top = &highlights[top_row * cols..][..cols];
        let bottom = &highlights[(top_row + row_step) * cols..][..cols];
        for (&(left, u), ink) in columns.iter().zip(pixels) {
            let right = left + column_step;
            let a = mix(top[left], top[right], u);
            let b = mix(bottom[left], bottom[right], u);
            let q = mix(a, b, v);
            *ink += (1. - *ink) * intensity * q / (0.77 + q);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::EvaluationError;
    use super::*;

    const CAMERA: OceanView = OceanView {
        right: [1., 0., 0.],
        vertical: [0., 0.6, 0.8],
        forward: [0., -0.8, 0.6],
        eye: [-3., 3., 5.],
        focal: 32.,
    };
    const WATER: Water = Water {
        level: 0.,
        seconds: -0.25,
        opacity: 0.8,
    };

    #[test]
    fn water_accepts_single_pixels_and_preserves_submerged_destination() {
        let mut dark = [0.125];
        let mut mirrored = dark;
        surface(&mut dark, &[0.], (1, 1), 0.5, CAMERA, WATER, |_| Ok(())).unwrap();
        surface(&mut mirrored, &[1.], (1, 1), 0.5, CAMERA, WATER, |_| Ok(())).unwrap();
        assert!(dark[0] > 0. && mirrored[0] > dark[0]);

        let mut submerged = [0.125];
        let params = Water {
            level: CAMERA.eye[1],
            ..WATER
        };
        surface(&mut submerged, &[1.], (1, 1), 1., CAMERA, params, |_| {
            panic!("submerged camera has no water surface")
        })
        .unwrap();
        assert_eq!(submerged, [0.125]);
    }

    #[test]
    fn water_odd_gate_interpolates_the_last_pairs_in_both_axes() {
        let size = (5, 3);
        let reflection = [
            0.05, 0.9, 0., 0.2, 0.3, 1., 0.7, 0.8, 0.2, 0.3, 0.4, 0.3, 0., 1., 1.,
        ];
        let mut dst = [-1.; 15];
        surface(
            &mut dst,
            &reflection,
            size,
            0.875,
            CAMERA,
            WATER,
            |_| Ok(()),
        )
        .unwrap();
        assert!(dst.iter().all(|&value| value > 0. && value < 1.));
        assert_ne!(dst[2], dst[4]);
        assert_ne!(dst[4], dst[14]);
        assert_eq!(dst[3], 0.5 * (dst[2] + dst[4]));
        assert_eq!(dst[9], 0.5 * (dst[4] + dst[14]));
        assert_eq!(dst[8], 0.25 * (dst[2] + dst[4] + dst[12] + dst[14]));
    }

    #[test]
    fn water_can_cancel_before_sampling_the_next_anchor_row() {
        let mut dst = [0.125; 15];
        let mut charges = Vec::new();
        let err = surface(&mut dst, &[1.; 15], (5, 3), 1., CAMERA, WATER, |work| {
            charges.push(work);
            if charges.len() == 4 {
                Err(EvaluationError::Cancelled)
            } else {
                Ok(())
            }
        });
        assert!(matches!(err, Err(EvaluationError::Cancelled)));
        assert_eq!(charges, [6, 3, 5, 3]);
        assert_ne!(dst[..5], [0.125; 5]);
        assert_eq!(dst[5..], [0.125; 10]);
    }

    #[test]
    fn oversized_wave_phases_wrap_without_an_integer_overflow() {
        let phase = 1e9f32;
        let reduced = phase * (1024. / std::f64::consts::TAU) as f32 % 1024.;
        assert_eq!(wave(&SINE, phase), SINE[reduced as usize]);
        assert_eq!(
            wave(&SINE, -phase),
            SINE[(-(reduced as i32) & 1023) as usize]
        );
        assert_eq!(wave(&SINE, f32::MAX), 0.);
    }

    #[test]
    fn bloom_ignores_subthreshold_ink_and_spreads_a_bright_point() {
        let size = (41, 1);
        let mut dst = [0.2; 41];
        bloom(&mut dst, size, 0.25, 0.7, |_| Ok(())).unwrap();
        assert_eq!(dst, [0.2; 41]);

        dst[20] = 1.;
        bloom(&mut dst, size, 0.25, 0.7, |_| Ok(())).unwrap();
        assert!(dst[19] > 0.2 && dst[21] > 0.2);
        assert_eq!(dst[20], 1.);
        assert_eq!(dst[0], 0.2);
        assert_eq!(dst[40], 0.2);
    }

    #[test]
    fn bloom_has_consistent_gain_on_singleton_and_partial_cells() {
        let mut one = [0.75];
        bloom(&mut one, (1, 1), 16_384., 0.6, |_| Ok(())).unwrap();
        assert!(one[0] > 0.75 && one[0] < 1.);
        for (width, height, scale) in [
            (15, 17, 0.9),
            (1, 16_384, 1. / 16_384.),
            (301, 319, 16_384.),
        ] {
            let mut dst = vec![0.75; width * height];
            let mut work = 0;
            bloom(&mut dst, (width, height), scale, 0.6, |amount| {
                work += amount;
                Ok(())
            })
            .unwrap();
            assert!(dst.iter().all(|&value| (value - one[0]).abs() < 1e-6));
            assert!(work <= 2 * width * height + width + 30 * MAX_BLOOM_CELLS_PER_AXIS.pow(2));
        }
    }

    #[test]
    fn bloom_polls_during_blur_and_before_each_output_row() {
        let size = (17, 9);
        let initial = [0.8; 17 * 9];
        for (cancel_at, written) in [(11, 0), (21, 17)] {
            let mut dst = initial;
            let mut calls = 0;
            let err = bloom(&mut dst, size, 1., 0.75, |_| {
                calls += 1;
                if calls == cancel_at {
                    Err(EvaluationError::Cancelled)
                } else {
                    Ok(())
                }
            });
            assert!(matches!(err, Err(EvaluationError::Cancelled)));
            assert!(dst[..written].iter().all(|&value| value > 0.8));
            assert_eq!(dst[written..], initial[written..]);
        }
    }
}
