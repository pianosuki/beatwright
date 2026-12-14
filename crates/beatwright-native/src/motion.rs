//! Bounded linear motion on a nonuniform clock. Each axis has its own error
//! allowance at each sample. A zero-width box pins a musical cue exactly.

pub(crate) mod visits;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Pair = [f64; 2];

#[derive(Clone, Copy, Debug)]
struct Sample {
    time: f64,
    value: Pair,
    limit: Pair,
}

#[derive(Clone, Copy, Debug)]
struct Key {
    index: usize,
    value: Pair,
}

fn original(source: &[Sample], index: usize) -> Key {
    Key {
        index,
        value: source[index].value,
    }
}

fn fraction(source: &[Sample], a: usize, b: usize, i: usize) -> f64 {
    (source[i].time - source[a].time) / (source[b].time - source[a].time)
}

fn gap(a: Key, b: Key, p: Sample, axis: usize, u: f64) -> f64 {
    p.value[axis] - ((1.0 - u) * a.value[axis] + u * b.value[axis])
}

// Repeated splits near one end can make the recursive fit quadratic.
// Keeping the untouched suffix always satisfies the sample bounds.
fn split_by(
    source: &[Sample],
    mut budget: usize,
    error: impl Fn(usize, Key, Key, f64) -> f64,
) -> Vec<Key> {
    let mut result = vec![original(source, 0)];
    let mut pending = vec![source.len() - 1];
    while let Some(end) = pending.pop() {
        let a = *result.last().unwrap();
        let b = original(source, end);
        let Some(remaining) = budget.checked_sub(end - a.index) else {
            result.extend((a.index + 1..source.len()).map(|i| original(source, i)));
            break;
        };
        budget = remaining;
        let mut worst = 1.0;
        let mut cut = None;
        for i in a.index + 1..end {
            let u = fraction(source, a.index, end, i);
            let distance = error(i, a, b, u);
            if distance > worst {
                worst = distance;
                cut = Some(i);
            }
        }
        if let Some(i) = cut {
            pending.extend([end, i]);
        } else {
            result.push(b);
        }
    }
    result
}

// Each crossed sample narrows the slopes that can still reach the next key.
// A fixed endpoint has to land on the source value. A movable interior key
// can land anywhere inside the remaining box.
fn sweep<const FLOAT_KEYS: bool>(
    source: &[Sample],
    best: &mut Vec<Key>,
    reverse: bool,
    movable: bool,
    guard_rounding: bool,
) {
    let last = source.len() - 1;
    let index = |i| if reverse { last - i } else { i };
    let mut path = vec![original(source, index(0))];
    let mut start = 0;
    let mut budget = 64 * source.len();
    while start < last && path.len() + 1 < best.len() {
        let anchor = *path.last().unwrap();
        let mut lo = [f64::NEG_INFINITY; 2];
        let mut hi = [f64::INFINITY; 2];
        let mut stop = start;
        let mut chosen = anchor;
        'extend: for j in start + 1..=last {
            if budget == 0 {
                return;
            }
            budget -= 1;
            let k = index(j);
            let p = source[k];
            let dt = (p.time - source[anchor.index].time).abs();
            let mut next = original(source, k);
            let mut exact = true;
            for axis in 0..2 {
                let d = p.value[axis] - anchor.value[axis];
                exact &= d >= lo[axis] * dt && d <= hi[axis] * dt;
                let r = if j == last { 0.0 } else { p.limit[axis] };
                lo[axis] = lo[axis].max((d - r) / dt);
                hi[axis] = hi[axis].min((d + r) / dt);
                if lo[axis] > hi[axis] {
                    break 'extend;
                }
                if movable && j != last {
                    let value = anchor.value[axis] + (d / dt).clamp(lo[axis], hi[axis]) * dt;
                    // A serialized float key becomes the next anchor. Quantize before
                    // measuring the next corridor so it starts from the stored key.
                    next.value[axis] = if FLOAT_KEYS {
                        value as f32 as f64
                    } else {
                        value
                    };
                }
            }
            if movable || exact {
                stop = j;
                chosen = next;
            }
        }
        if stop == start {
            return;
        }
        start = stop;
        path.push(chosen);
    }
    if start == last {
        if reverse {
            path.reverse();
        }
        // Quantizing an interior key can push a crossed sample out of
        // its corridor even when the unrounded slope was feasible.
        if !guard_rounding || valid::<true>(source, &path) {
            *best = path;
        }
    }
}

// An interior sample depends on exactly two adjacent keys, so the normal
// equations for least-squares displacement have only three diagonals.
fn relax<const FLOAT_KEYS: bool>(source: &[Sample], keys: &mut [Key], axis: usize) {
    let n = keys.len();
    let mut diagonal = vec![0.0; n];
    let mut off = vec![0.0; n];
    let mut delta = vec![0.0; n];
    let mut factor = vec![1.0_f64; n];
    let visit = |f: &mut dyn FnMut(usize, f64, f64, f64, f64)| {
        for (j, pair) in keys.windows(2).enumerate() {
            let (a, b) = (pair[0], pair[1]);
            let inverse = 1. / (source[b.index].time - source[a.index].time);
            for i in a.index..b.index {
                let (u, error) = if FLOAT_KEYS {
                    let u = (source[i].time - source[a.index].time) * inverse;
                    let value = a.value[axis] + (b.value[axis] - a.value[axis]) * u;
                    (u, source[i].value[axis] - value)
                } else {
                    let u = fraction(source, a.index, b.index, i);
                    (u, gap(a, b, source[i], axis, u))
                };
                f(j, 1.0 - u, u, error, source[i].limit[axis]);
            }
        }
    };
    visit(&mut |j, a, b, error, _| {
        diagonal[j] += a * a;
        diagonal[j + 1] += b * b;
        off[j] += a * b;
        delta[j] += error * a;
        delta[j + 1] += error * b;
    });
    for i in 2..n - 1 {
        let ratio = off[i - 1] / diagonal[i - 1];
        diagonal[i] -= off[i - 1] * ratio;
        delta[i] -= delta[i - 1] * ratio;
    }
    delta[0] = 0.0;
    delta[n - 1] = 0.0;
    for i in (1..n - 1).rev() {
        delta[i] = (delta[i] - off[i] * delta[i + 1]) / diagonal[i];
    }
    // Limit each direction independently. A neighbouring key might exhaust
    // its slack at another sample and lose its compensating displacement.
    visit(&mut |j, a, b, error, limit| {
        for sign in [-1.0, 1.0] {
            let left = (sign * a * delta[j]).max(0.0);
            let right = (sign * b * delta[j + 1]).max(0.0);
            let room = (limit + sign * error).max(0.0);
            if left + right > room {
                let amount = room / (left + right);
                if left > 0.0 {
                    factor[j] = factor[j].min(amount);
                }
                if right > 0.0 {
                    factor[j + 1] = factor[j + 1].min(amount);
                }
            }
        }
    });
    for i in 1..n - 1 {
        let value = keys[i].value[axis] + factor[i] * delta[i];
        keys[i].value[axis] = if FLOAT_KEYS {
            value as f32 as f64
        } else {
            value
        };
    }
}

fn valid<const FLOAT_KEYS: bool>(source: &[Sample], keys: &[Key]) -> bool {
    keys.windows(2).all(|pair| {
        let (a, b) = (pair[0], pair[1]);
        (a.index..b.index).all(|i| {
            let u = fraction(source, a.index, b.index, i);
            (0..2).all(|axis| {
                let error = if FLOAT_KEYS {
                    source[i].value[axis] - (a.value[axis] + (b.value[axis] - a.value[axis]) * u)
                } else {
                    gap(a, b, source[i], axis, u)
                };
                error.abs() <= source[i].limit[axis]
            })
        })
    })
}

fn fit_span(source: &[Sample]) -> Vec<Key> {
    // Fit with tighter sample limits to leave room for rounding error.
    // Verify the interpolant against the original limits.
    let mut inner = source.to_vec();
    for p in &mut inner {
        p.limit = p.limit.map(|limit| limit * (1.0 - 1e-10));
    }
    let mut keys = split_by(&inner, 64 * inner.len(), |i, a, b, u| {
        let p = inner[i];
        let mut error = 0.0_f64;
        for axis in 0..2 {
            let distance = gap(a, b, p, axis, u).abs();
            if distance > p.limit[axis] {
                error = error.max(distance / p.limit[axis]);
            }
        }
        error
    });
    if keys.len() > 2 {
        for movable in [false, true] {
            for reverse in [false, true] {
                sweep::<false>(&inner, &mut keys, reverse, movable, false);
            }
        }
        for axis in 0..2 {
            relax::<false>(&inner, &mut keys, axis);
        }
    }
    if !valid::<false>(source, &keys) {
        return (0..source.len()).map(|i| original(source, i)).collect();
    }
    keys
}

type KeyRow = (usize, f64, f64);

fn fit(data: &[u8]) -> Result<Vec<KeyRow>, &'static str> {
    let (rows, rest) = data.as_chunks::<40>();
    if rows.is_empty() || rows.len() > 16385 || !rest.is_empty() {
        return Err("motion requires 1 to 16385 complete samples");
    }
    let mut source = Vec::with_capacity(rows.len());
    let mut previous = f64::NEG_INFINITY;
    for row in rows {
        let fields: &[[u8; 8]; 5] = row.as_chunks::<8>().0.try_into().unwrap();
        let [time, x, y, dx, dy] = fields.map(f64::from_le_bytes);
        if ![time, x, y, dx, dy].iter().all(|v| v.is_finite())
            || dx < 0.0
            || dy < 0.0
            || time <= previous
        {
            return Err("motion needs finite values, increasing times and nonnegative limits");
        }
        source.push(Sample {
            time,
            value: [x, y],
            limit: [dx, dy],
        });
        previous = time;
    }
    if !(previous - source[0].time).is_finite() {
        return Err("motion duration exceeds floating-point range");
    }
    let mut keys = vec![(0, source[0].value[0], source[0].value[1])];
    let mut start = 0;
    for i in 1..source.len() {
        if i == source.len() - 1 || source[i].limit == [0.0, 0.0] {
            for key in fit_span(&source[start..=i]).into_iter().skip(1) {
                keys.push((key.index + start, key.value[0], key.value[1]));
            }
            start = i;
        }
    }
    Ok(keys)
}

/// Each row holds a relative clock tick, x, y and two limits in little-endian
/// binary64. Indices address the author's exact clock, including beat offsets.
#[pyfunction]
pub(crate) fn _fit_motion(py: Python<'_>, data: &[u8]) -> PyResult<Vec<KeyRow>> {
    py.detach(|| fit(data)).map_err(PyValueError::new_err)
}

// Each projected line is a rectangle. Centre error alone misses rotations
// and perspective changes that move the two tips in opposite directions.
fn deviates(frames: [&[u8]; 3], u: f64, limit: f64) -> Result<bool, &'static str> {
    if frames
        .iter()
        .any(|f| f.len() != frames[0].len() || f.len() % 40 != 0)
        || !(0.0..=1.0).contains(&u)
        || !limit.is_finite()
        || limit < 0.0
    {
        return Err("invalid motion probe");
    }
    let [a, b, probe] = frames.map(|f| f.as_chunks::<40>().0);
    for i in 0..a.len() {
        let [start, end, actual] = [a[i], b[i], probe[i]].map(|row| {
            let fields: &[[u8; 8]; 5] = row.as_chunks::<8>().0.try_into().unwrap();
            fields.map(f64::from_le_bytes)
        });
        let mut pose = start;
        for k in 0..4 {
            pose[k] += u * (end[k] - start[k]);
        }
        let turn = std::f64::consts::TAU;
        let angle = end[4] - start[4];
        pose[4] += u * (angle - turn * (angle / turn).round_ties_even());
        let (sin, cos) = pose[4].sin_cos();
        let (s, c) = actual[4].sin_cos();
        let dx = pose[0] - actual[0];
        let dy = pose[1] - actual[1];
        let ax = cos * pose[2] - c * actual[2];
        let ay = sin * pose[2] - s * actual[2];
        let bx = s * actual[3] - sin * pose[3];
        let by = cos * pose[3] - c * actual[3];
        for x in [-1.0, 1.0] {
            for y in [-1.0, 1.0] {
                // libm::hypot scales extreme inputs and avoids the GLIBC_2.35
                // symbol that f64::hypot can require on newer Linux hosts.
                let distance = libm::hypot(dx + x * ax + y * bx, dy + x * ay + y * by);
                if !distance.is_finite() || distance > limit {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

/// Rows are centre x/y, half-length, half-width and angle in radians.
#[pyfunction]
pub(crate) fn _motion_deviates(
    py: Python<'_>,
    start: &[u8],
    end: &[u8],
    probe: &[u8],
    u: f64,
    limit: f64,
) -> PyResult<bool> {
    py.detach(|| deviates([start, end, probe], u, limit))
        .map_err(PyValueError::new_err)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pack(rows: &[[f64; 5]]) -> Vec<u8> {
        rows.iter()
            .flatten()
            .flat_map(|v| v.to_le_bytes())
            .collect()
    }

    #[test]
    fn rejects_incomplete_and_invalid_tracks() {
        for data in [
            vec![],
            vec![0; 39],
            vec![0; 80],
            pack(&[[0., 0., 1., -1., 1.]]),
            pack(&[[0., f64::NAN, 0., 0., 0.]]),
            vec![0; 16386 * 40],
        ] {
            assert!(fit(&data).is_err());
        }
    }

    #[test]
    fn pinned_keys_survive_linear_motion() {
        let mut rows: Vec<_> = (0..20).map(|i| [i as f64, i as f64, 2., 1., 1.]).collect();
        rows[7] = [7., 7., 2., 0., 0.];
        assert_eq!(
            fit(&pack(&rows)).unwrap(),
            [(0, 0., 2.), (7, 7., 2.), (19, 19., 2.)]
        );
        assert_eq!(fit(&pack(&rows[7..8])).unwrap(), [(0, 7., 2.)]);
    }

    #[test]
    fn irregular_clock_respects_each_sample_box() {
        let mut clock = 0.;
        let rows: Vec<_> = (0..300)
            .map(|i| {
                clock += (7 + i * 19 % 23) as f64;
                [
                    clock,
                    50. * (clock * 0.002).cos(),
                    22. * (clock * 0.004).sin(),
                    0.4 + (i % 7) as f64 * 0.12,
                    0.3 + (i % 5) as f64 * 0.1,
                ]
            })
            .collect();
        let keys = fit(&pack(&rows)).unwrap();
        assert!(keys.len() < 60);
        for pair in keys.windows(2) {
            let [(a, x, y), (b, w, h)] = [pair[0], pair[1]];
            for p in &rows[a..=b] {
                let u = (p[0] - rows[a][0]) / (rows[b][0] - rows[a][0]);
                assert!((x + u * (w - x) - p[1]).abs() <= p[3]);
                assert!((y + u * (h - y) - p[2]).abs() <= p[4]);
            }
        }
    }

    #[test]
    fn probe_includes_the_exact_limit_and_scales_extreme_offsets() {
        let still = pack(&[[0.; 5]]);
        let offset = |x, y| pack(&[[x, y, 0., 0., 0.]]);
        for scale in [1.0, 2.0_f64.powi(800), 2.0_f64.powi(-800)] {
            let probe = offset(3. * scale, 4. * scale);
            let limit = 5. * scale;
            assert!(!deviates([&still, &still, &probe], 0.5, limit).unwrap());
            assert!(deviates([&still, &still, &probe], 0.5, limit.next_down()).unwrap());
        }
    }

    #[test]
    fn rotation_moves_tips_across_the_angle_seam() {
        let pose = |theta| pack(&[[10., 5., 100., 1., theta]]);
        let (a, b) = (pose(3.), pose(-3.));
        let middle = pose(std::f64::consts::PI);
        assert!(!deviates([&a, &b, &middle], 0.5, 0.01).unwrap());
        assert!(deviates([&a, &b, &a], 0.5, 1.).unwrap());
        assert!(deviates([&a, &b, &[]], 0.5, 1.).is_err());
    }
}
