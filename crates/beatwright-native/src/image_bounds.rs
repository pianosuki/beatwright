//! The image case of render/svg_bounds.py. Keep outward binary64 rounding
//! between binary32 operations. A failed proof always selects the full clamp.

use pyo3::prelude::*;
use std::ops::{Add, Mul, Sub};

type Matrix = [Interval; 6];
type Edges = [f64; 4];

#[derive(Clone, Copy)]
struct Interval {
    lo: f64,
    hi: f64,
}

fn point(x: f64) -> Interval {
    Interval { lo: x, hi: x }
}

impl Interval {
    fn outward(lo: f64, hi: f64) -> Self {
        Self {
            lo: lo.next_down(),
            hi: hi.next_up(),
        }
    }

    fn rounded(self) -> Option<Self> {
        let lo = f64::from(self.lo as f32);
        let hi = f64::from(self.hi as f32);
        (lo.is_finite() && hi.is_finite()).then_some(Self { lo, hi })
    }

    fn min_abs(self) -> f64 {
        if self.lo <= 0. && self.hi >= 0. {
            0.
        } else {
            self.lo.abs().min(self.hi.abs())
        }
    }

    fn magnitude(self) -> f64 {
        self.lo.abs().max(self.hi.abs())
    }
}

impl Add for Interval {
    type Output = Self;

    fn add(self, other: Self) -> Self {
        Self::outward(self.lo + other.lo, self.hi + other.hi)
    }
}

impl Sub for Interval {
    type Output = Self;

    fn sub(self, other: Self) -> Self {
        Self::outward(self.lo - other.hi, self.hi - other.lo)
    }
}

impl Mul for Interval {
    type Output = Self;

    fn mul(self, other: Self) -> Self {
        let products = [
            self.lo * other.lo,
            self.lo * other.hi,
            self.hi * other.lo,
            self.hi * other.hi,
        ];
        Self::outward(minimum(products), maximum(products))
    }
}

fn minimum(x: Edges) -> f64 {
    x.into_iter().fold(f64::INFINITY, f64::min)
}

fn maximum(x: Edges) -> f64 {
    x.into_iter().fold(f64::NEG_INFINITY, f64::max)
}

fn rounded([a, b, c, d, x, y]: Matrix) -> Option<Matrix> {
    Some([
        a.rounded()?,
        b.rounded()?,
        c.rounded()?,
        d.rounded()?,
        x.rounded()?,
        y.rounded()?,
    ])
}

fn compose([a, b, c, d, x, y]: Matrix, [e, f, g, h, u, v]: Matrix) -> Option<Matrix> {
    rounded([
        a * e + c * f,
        b * e + d * f,
        a * g + c * h,
        b * g + d * h,
        a * u + c * v + x,
        b * u + d * v + y,
    ])
}

// Reconstruct the far edge from a parsed start and extent, as usvg does.
fn endpoints(half: f64) -> Option<[Interval; 2]> {
    let start = point(-half).rounded()?;
    let extent = (point(half) - point(-half)).rounded()?;
    let end = (start + extent).rounded()?;
    (extent.lo > 0. && end.lo > start.hi).then_some([start, end])
}

struct Extent {
    edges: Edges,
    span: f64,
}

fn transform(
    [a, b, c, d, tx, ty]: Matrix,
    [x0, x1]: [Interval; 2],
    [y0, y1]: [Interval; 2],
) -> Option<Extent> {
    let axis = |p: Interval, q: Interval, t: Interval| {
        let at = |x: Interval, y: Interval| {
            (((p * x).rounded()? + (q * y).rounded()?).rounded()? + t).rounded()
        };
        let values = [at(x0, y0)?, at(x0, y1)?, at(x1, y0)?, at(x1, y1)?];
        let lo = values.map(|v| v.lo);
        let hi = values.map(|v| v.hi);
        Some((minimum(lo), maximum(hi), maximum(lo) - minimum(hi)))
    };
    let (left, right, width) = axis(a, c, tx)?;
    let (top, bottom, height) = axis(b, d, ty)?;
    Some(Extent {
        edges: [left, top, right, bottom],
        span: width.min(height),
    })
}

const RANGE: f64 = (1_u128 << 100) as f64;

fn magnitudes(m: Matrix) -> (f64, f64) {
    let [a, b, c, d, x, y] = m.map(Interval::magnitude);
    (maximum([a, b, c, d]).max(1.), x.max(y))
}

// Same operation count and ULP reserve as _rounding_guard. Parent surfaces
// can shift the origin only after the logical box has been fitted.
fn guard(edges: Edges, m: Matrix, local: f64, depth: u8, shift: f64) -> Option<Edges> {
    let (coefficient, offset) = magnitudes(m);
    let size = maximum(edges.map(f64::abs))
        .max(4. * local * coefficient)
        .max(offset);
    let magnitude = (size + shift) * 4.;
    if !magnitude.is_finite() || magnitude > RANGE {
        return None;
    }
    let exponent = libm::frexp(magnitude).1;
    let error = (64. + 16. * f64::from(depth)) * libm::ldexp(1., exponent - 24);
    let [left, top, right, bottom] = edges;
    Some([
        (left - error).next_down(),
        (top - error).next_down(),
        (right + error).next_up(),
        (bottom + error).next_up(),
    ])
}

#[pyfunction]
pub(crate) fn _image_bounds(
    map: [f64; 6],
    dimensions: [f64; 4],
    sizes: [u16; 4],
    depth: u8,
) -> Option<(f64, f64, f64, f64)> {
    let [width, height, pw, ph] = dimensions;
    if depth > 64
        || sizes.iter().any(|n| !(1..=16384).contains(n))
        || !(width > 0. && height > 0. && pw > 0. && ph > 0.)
    {
        return None;
    }
    let [cw, ch, ow, oh] = sizes.map(f64::from);
    let (hx, hy) = (pw * 0.5, ph * 0.5);
    let xs = endpoints(hx)?;
    let ys = endpoints(hy)?;
    let local = hx.max(hy).max(1.);
    let original = rounded(map.map(point))?;
    let [a, b, c, d, _, _] = original;
    if (a * d - b * c).min_abs() == 0. {
        return None;
    }
    let scale = rounded([width / pw, 0., 0., height / ph, 0., 0.].map(point))?;
    if scale[0].lo <= 0. || scale[3].lo <= 0. {
        return None;
    }
    let m = compose(original, scale)?;
    // A collapsed child may give its parent a default unit rectangle.
    for i in [0, 1] {
        if m[i].min_abs().max(m[i + 2].min_abs()) <= 2. * f64::from(f32::EPSILON) {
            return None;
        }
    }
    let (coefficient, offset) = magnitudes(m);
    if (local * coefficient).max(offset) > RANGE {
        return None;
    }
    let logical = transform(m, [point(-hx), point(hx)], [point(-hy), point(hy)])?;
    let guarded = guard(logical.edges, m, local, 0, 0.)?;
    let errors = std::array::from_fn(|i| (guarded[i] - logical.edges[i]).abs());
    if logical.span <= 2. * maximum(errors) {
        return None;
    }
    let fit = (ow / cw).min(oh / ch);
    let viewport =
        rounded([fit, 0., 0., fit, (ow - cw * fit) / 2., (oh - ch * fit) / 2.].map(point))?;
    let fitted = compose(viewport, m)?;
    let shift = 6. * (f64::from(depth) + 1.) * ow.max(oh);
    let [l, t, r, b] = guard(
        transform(fitted, xs, ys)?.edges,
        fitted,
        local,
        depth,
        shift,
    )?;
    Some((l, t, r, b))
}
