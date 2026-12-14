//! Optional water and masonry painters for Edge of the World.
mod masonry;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;

type Point = (f64, f64, f64);
type Rail = (Vec<Point>, Vec<f64>);

fn surface(seconds: f64, start: f64, gain: f64, offsets: &[(f64, f64, bool)]) -> Vec<Rail> {
    let mut result = Vec::with_capacity(offsets.len());
    for &(u, flare, major) in offsets {
        let mut points = Vec::with_capacity(106);
        let mut alpha = Vec::with_capacity(105);
        for k in 0..=105 {
            let z = start + k as f64 * 0.5;
            let a = (0.52 * z - seconds * 1.67 + u * 3.1).sin();
            let b = (0.27 * z + seconds * 0.81 + u * 4.5).sin();
            points.push((
                3.3 * (0.11 * z).sin() + u * (6.5 + 1.8 * b),
                -0.68 + 0.49 * a + 0.27 * b + flare * (2.1 + 3.0 * a + 1.6 * b),
                z,
            ));
            if k < 105 {
                let shine = 0.31 + 0.3 * (z * 0.41 - seconds + u * 4.).sin();
                let value = if major { 0.88 } else { 0.28 + shine * 0.6 };
                let q = (((z - start) - 53.) / -33.).clamp(0., 1.);
                alpha.push(gain * (value * (q * q * (3. - 2. * q))));
            }
        }
        result.push((points, alpha));
    }
    result
}

/// Return one (world points, edge opacities) tuple per requested rail.
#[pyfunction]
fn batch<'py>(
    py: Python<'py>,
    seconds: f64,
    start: f64,
    gain: f64,
    offsets: &Bound<'py, PyTuple>,
) -> PyResult<Bound<'py, PyTuple>> {
    if offsets.len() > 35
        || seconds.abs() > 1e6
        || start.abs() > 1e6
        || !seconds.is_finite()
        || !start.is_finite()
        || !(0.0..=1.0).contains(&gain)
    {
        return Err(PyValueError::new_err(
            "Expected up to 35 rails, finite phase and gain in [0, 1]",
        ));
    }
    let profiles: Vec<(f64, f64, bool)> = offsets.extract()?;
    if profiles
        .iter()
        .any(|(u, flare, _)| !(-1.0..=1.0).contains(u) || !(0.0..=1.0).contains(flare))
    {
        return Err(PyValueError::new_err("Invalid rail offset or flare"));
    }
    let result = py.detach(|| surface(seconds, start, gain, &profiles));
    let pairs = result
        .into_iter()
        .map(|(points, opacity)| Ok((PyTuple::new(py, points)?, PyTuple::new(py, opacity)?)))
        .collect::<PyResult<Vec<_>>>()?;
    PyTuple::new(py, pairs)
}

#[pymodule]
fn wake_rails(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("MASONRY_VERSION", 1)?;
    module.add("BATCH_VERSION", 1)?;
    module.add_function(wrap_pyfunction!(batch, module)?)?;
    module.add_class::<masonry::Masonry>()
}
