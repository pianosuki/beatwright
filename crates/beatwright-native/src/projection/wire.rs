//! Pack a moving wireframe in path order. Adaptive probes need the source
//! indices and half extents. Only a retained view needs individual poses.
use super::{check, checkpoint, paths, positive, Camera, View};
use crate::PyCancellationToken;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

const MAX_IMAGES: usize = 16_384;
type Settings = ((f64, f64), f64, usize, f64);
type Rows = (Py<PyBytes>, Py<PyBytes>, Py<PyBytes>);

fn append(out: &mut Vec<u8>, row: [f64; 5]) {
    for value in row {
        out.extend_from_slice(&value.to_le_bytes());
    }
}

#[pyfunction]
#[pyo3(signature=(view, data, settings, token=None))]
pub(crate) fn _project_wire(
    py: Python<'_>,
    view: View,
    data: &Bound<'_, PyTuple>,
    settings: Settings,
    token: Option<PyRef<'_, PyCancellationToken>>,
) -> PyResult<Rows> {
    let ((cx, cy), width, pieces, pixel) = settings;
    if !cx.is_finite()
        || !cy.is_finite()
        || !positive(width)
        || !positive(pixel)
        || !(1..=MAX_IMAGES).contains(&pieces)
    {
        return Err(PyValueError::new_err("Invalid wireframe settings"));
    }
    let token = token.map(|t| t.inner.clone()).unwrap_or_default();
    let camera = Camera::read(view)?;
    let paths = paths(data, &token)?;
    let edges = py.detach(|| -> PyResult<_> {
        let mut edges = Vec::with_capacity(paths.iter().map(super::Path::edges).sum());
        camera.visit(&paths, &token, |edge, _| {
            edges.push(edge);
            Ok(())
        })?;
        Ok(edges)
    })?;

    // Preserve the author's exact binary64 results. A one-ulp change in
    // length can move a sample across a fitting threshold.
    let math = py.import("math")?;
    let hypot = math.getattr("hypot")?;
    let atan2 = math.getattr("atan2")?;
    let capacity = (edges.len() * pieces).min(MAX_IMAGES);
    let mut keys = Vec::with_capacity(capacity * 12);
    let mut poses = Vec::with_capacity(capacity * 40);
    let mut probes = Vec::with_capacity(capacity * 40);
    let mut count = 0;
    for (i, (path, edge, (ax, ay, _, sa), (bx, by, _, sb))) in edges.into_iter().enumerate() {
        checkpoint(py, i, &token)?;
        let (dx, dy) = (bx - ax, ay - by);
        let length: f64 = hypot.call1((dx, dy))?.extract()?;
        if length == 0.0 {
            continue;
        }
        let angle: f64 = atan2.call1((dy, dx))?.extract()?;
        if count + pieces > MAX_IMAGES {
            return Err(PyValueError::new_err("wireframe exceeds 16384 images"));
        }
        let w = length / (pieces as f64 * pixel);
        for piece in 0..pieces {
            checkpoint(py, count, &token)?;
            let u = (piece as f64 + 0.5) / pieces as f64;
            let x = cx + ax + u * dx;
            let y = cy - ay + u * dy;
            let h = width * ((1.0 - u) * sa + u * sb) / pixel;
            if !x.is_finite()
                || !y.is_finite()
                || !positive(w)
                || !positive(h)
                || !angle.is_finite()
            {
                return Err(PyValueError::new_err(
                    "wireframe projected pose exceeds floating-point range",
                ));
            }
            for index in [path, edge, piece] {
                keys.extend_from_slice(&(index as u32).to_le_bytes());
            }
            append(&mut poses, [x, y, w, h, angle]);
            append(&mut probes, [x, y, pixel / 2.0 * w, pixel / 2.0 * h, angle]);
            count += 1;
        }
    }
    check(&token)?;
    Ok((
        PyBytes::new(py, &keys).unbind(),
        PyBytes::new(py, &poses).unbind(),
        PyBytes::new(py, &probes).unbind(),
    ))
}
