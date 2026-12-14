//! Turn tapered world strokes into packed frame features in paint order.
use super::{finite, Camera, Point, View};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};

type Stroke = (u32, Point, Point, f64, f64);

#[derive(FromPyObject)]
pub(crate) struct Style {
    texture: u32,
    canvas: (u32, u32),
    reference_scale: f64,
    weights: (f64, f64),
    overscan: f64,
    margin: f64,
    minimum: (f64, f64),
    overlap: (f64, f64),
    attenuation: f64,
    opacity_cutoff: f64,
    max_dimension: f64,
}

fn positive(q: f64) -> bool {
    (1e-9..=1e7).contains(&q)
}
fn point(p: Point) -> bool {
    p.0.abs() <= 1e7 && p.1.abs() <= 1e7 && p.2.abs() <= 1e7
}

/// Intersect in centered screen coordinates along the longer axis. Clipping
/// fractions alone cannot distinguish two sides of the canvas when a line
/// projects many quadrillions of pixels past it.
struct Span {
    center: (f64, f64),
    length: f64,
    depth_weights: [(f64, f64); 2],
}

fn clip(a: Point, b: Point, extent: (f64, f64)) -> Option<Span> {
    let steep = (b.0 - a.0).abs() < (b.1 - a.1).abs();
    let reorder = |x, y| if steep { (y, x) } else { (x, y) };
    let (u, v) = reorder(a.0, a.1);
    let (s, t) = reorder(b.0, b.1);
    let (bound, height) = reorder(extent.0, extent.1);
    let delta = s - u;
    let mut low = u.min(s).max(-bound);
    let mut high = u.max(s).min(bound);
    if high <= low || v.min(t) > height || v.max(t) < -height {
        return None;
    }
    let slope = (t - v) / delta;
    // Compensate for the rounded product when the endpoints are very far
    // from the origin and their cross products nearly cancel.
    let product = t * u;
    let intercept = (v.mul_add(s, -product) - t.mul_add(u, -product)) / delta;
    if slope != 0. {
        let bottom = (-height - intercept) / slope;
        let top = (height - intercept) / slope;
        low = low.max(bottom.min(top));
        high = high.min(bottom.max(top));
        if high <= low {
            return None;
        }
    }
    let mid = (low + high) * 0.5;
    let (first, last) = if delta > 0. { (low, high) } else { (high, low) };
    let weights = |x| ((s - x) / delta, (x - u) / delta);
    Some(Span {
        center: reorder(mid, slope.mul_add(mid, intercept)),
        length: (high - low) * libm::hypot(1., slope),
        depth_weights: [weights(first), weights(last)],
    })
}

impl Style {
    fn check(&self) -> bool {
        let size = |(w, h)| positive(w) && positive(h);
        (1..=65536).contains(&self.canvas.0)
            && (1..=65536).contains(&self.canvas.1)
            && positive(self.reference_scale)
            && size(self.weights)
            && self.weights.0 <= self.weights.1
            && [self.overscan, self.margin, self.overlap.0, self.overlap.1]
                .iter()
                .all(|n| (0.0..=1e7).contains(n))
            && size(self.minimum)
            && (0.0..=16.0).contains(&self.attenuation)
            && (0.0..=1.0).contains(&self.opacity_cutoff)
            && positive(self.max_dimension)
    }

    fn append(&self, cam: &Camera, stroke: Stroke, gain: f64, out: &mut Vec<u8>) -> PyResult<()> {
        let (key, start, end, width, alpha) = stroke;
        if !point(start) || !point(end) || !positive(width) || !(0.0..=1e7).contains(&alpha) {
            return Err(PyValueError::new_err(
                "Invalid world stroke endpoints, width or opacity",
            ));
        }
        if alpha * gain < self.opacity_cutoff || alpha * gain == 0. {
            return Ok(());
        }
        let mut a = cam.view(start)?;
        let mut b = cam.view(end)?;
        if a.2.max(b.2) < cam.near {
            return Ok(());
        }
        if a.2 < cam.near {
            a = cam.cut(a, b);
        }
        if b.2 < cam.near {
            b = cam.cut(a, b);
        }
        let cx = f64::from(self.canvas.0) * 0.5;
        let cy = f64::from(self.canvas.1) * 0.5;
        let project = |(x, y, z): Point| {
            let d = if cam.orthographic { 1.0 } else { z };
            (x * cam.focal / d, -y * cam.focal / d, d)
        };
        let (a, b) = (project(a), project(b));
        if !finite(a) || !finite(b) || a.2 <= 0. || b.2 <= 0. {
            return Err(PyValueError::new_err(
                "Cannot project stroke at this near distance",
            ));
        }
        let dx = b.0 - a.0;
        let dy = b.1 - a.1;
        let Some(visible) = clip(a, b, (cx + self.overscan, cy + self.overscan)) else {
            return Ok(());
        };
        let length = visible.length;
        if length < self.minimum.0 {
            return Ok(());
        }
        let (x, y) = (cx + visible.center.0, cy + visible.center.1);
        // Interpolate reciprocal depth with both endpoint weights. Even
        // the smaller can contribute when a line comes close to the eye.
        let [left, right] = visible.depth_weights.map(|(u, v)| {
            let inv_depth = u / a.2 + v / b.2;
            width
                * (cam.focal / self.reference_scale * inv_depth)
                    .clamp(self.weights.0, self.weights.1)
        });
        let mean = (left + right) * 0.5;
        let fade = if mean < self.minimum.1 {
            (mean / self.minimum.1).powf(self.attenuation)
        } else {
            1.
        };
        let opacity = alpha * fade * gain;
        let w = length + self.overlap.0.min(mean * self.overlap.1);
        let h = mean.max(self.minimum.1);
        if w.max(h) > self.max_dimension || opacity < self.opacity_cutoff || opacity == 0. {
            return Ok(());
        }
        let angle = dy.atan2(dx);
        let (c, s) = (angle.cos().abs(), angle.sin().abs());
        if (x - cx).abs() > cx + self.margin + 0.5 * (c * w + s * h)
            || (y - cy).abs() > cy + self.margin + 0.5 * (s * w + c * h)
        {
            return Ok(());
        }
        let taper = (left - right) / (left + right);
        out.extend_from_slice(&key.to_le_bytes());
        out.extend_from_slice(&self.texture.to_le_bytes());
        for n in [
            std::f64::consts::TAU,
            x,
            y,
            w,
            h,
            angle,
            opacity.min(1.),
            taper,
        ] {
            out.extend_from_slice(&n.to_le_bytes());
        }
        Ok(())
    }
}

#[pyfunction]
pub(crate) fn _project_beams<'py>(
    py: Python<'py>,
    view: View,
    style: Style,
    strokes: &Bound<'_, PyList>,
    gain: f64,
) -> PyResult<Bound<'py, PyBytes>> {
    let camera = Camera::read(view)?;
    if strokes.len() > 32768
        || !style.check()
        || !(0.0..=1e7).contains(&gain)
        || !positive(camera.focal)
        || !positive(camera.near)
        || ![camera.eye, camera.right, camera.vertical, camera.forward]
            .into_iter()
            .all(point)
    {
        return Err(PyValueError::new_err(
            "Use a bounded camera, valid beam style and at most 32768 strokes",
        ));
    }
    let data: Vec<Stroke> = strokes.extract()?;
    let bytes = py.detach(|| -> PyResult<_> {
        let mut result = Vec::with_capacity(data.len() * 72);
        for stroke in data {
            style.append(&camera, stroke, gain, &mut result)?;
        }
        Ok(result)
    })?;
    Ok(PyBytes::new(py, &bytes))
}
