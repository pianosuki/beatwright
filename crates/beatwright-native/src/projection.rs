//! Author-time projection. The geometry provider owns the camera basis and
//! world paths. Both the sprite and stroke routes use these same clipped edges.

pub(crate) mod beams;
pub(crate) mod wire;
use crate::{CancelledError, PyCancellationToken};
use beatwright_evaluator::CancellationToken;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyList, PyTuple};

const MAX_PATHS: usize = 16_384;
const MAX_POINTS: usize = 65_536;
type Point = (f64, f64, f64);
type Screen = (f64, f64, f64, f64);
type Edge = (usize, usize, Screen, Screen);
type View = (Point, Point, Point, Point, f64, f64, bool);

fn finite(p: Point) -> bool {
    p.0.is_finite() && p.1.is_finite() && p.2.is_finite()
}

fn positive(n: f64) -> bool {
    n.is_finite() && n > 0.
}

fn check(token: &CancellationToken) -> PyResult<()> {
    if token.is_cancelled() {
        return Err(CancelledError::new_err("Projection cancelled"));
    }
    Ok(())
}

struct Camera {
    eye: Point,
    right: Point,
    vertical: Point,
    forward: Point,
    focal: f64,
    near: f64,
    orthographic: bool,
}

impl Camera {
    fn read((eye, right, vertical, forward, focal, near, orthographic): View) -> PyResult<Self> {
        if ![eye, right, vertical, forward].into_iter().all(finite)
            || !positive(focal)
            || !positive(near)
        {
            return Err(PyValueError::new_err(
                "Expected a finite camera and positive focal and near distances",
            ));
        }
        Ok(Self {
            eye,
            right,
            vertical,
            forward,
            focal,
            near,
            orthographic,
        })
    }

    fn view(&self, p: Point) -> PyResult<Point> {
        let x = p.0 - self.eye.0;
        let y = p.1 - self.eye.1;
        let z = p.2 - self.eye.2;
        let dot = |axis: Point| x * axis.0 + y * axis.1 + z * axis.2;
        let result = (dot(self.right), dot(self.vertical), dot(self.forward));
        if !finite(result) {
            return Err(PyValueError::new_err("Camera coordinates must be finite"));
        }
        Ok(result)
    }

    fn screen(&self, (x, y, z): Point) -> PyResult<Screen> {
        let scale = if self.orthographic {
            self.focal
        } else {
            self.focal / z
        };
        let point = (x * scale, y * scale, z, scale);
        if !positive(scale) || !point.0.is_finite() || !point.1.is_finite() {
            return Err(PyValueError::new_err("Projection outside finite range"));
        }
        Ok(point)
    }

    // Use the smaller weight directly, even if the other weight rounds
    // to one. Reversing a stroke must give the same near-plane vertex.
    fn cut(&self, a: Point, b: Point) -> Point {
        let (low, high) = if a.2 < self.near { (a, b) } else { (b, a) };
        let (mut behind, mut ahead) = (self.near - low.2, high.2 - self.near);
        if !(behind + ahead).is_finite() {
            behind = 0.5 * self.near - 0.5 * low.2;
            ahead = 0.5 * high.2 - 0.5 * self.near;
        }
        let u = behind.min(ahead) / (behind + ahead);
        let (p, q) = if behind <= ahead {
            (low, high)
        } else {
            (high, low)
        };
        let v = 1. - u;
        (v * p.0 + u * q.0, v * p.1 + u * q.1, self.near)
    }

    fn intersection(&self, a: Point, b: Point) -> PyResult<Screen> {
        self.screen(self.cut(a, b))
    }

    fn visit(
        &self,
        paths: &[Path],
        token: &CancellationToken,
        mut emit: impl FnMut(Edge, bool) -> PyResult<()>,
    ) -> PyResult<()> {
        for (i, path) in paths.iter().enumerate() {
            check(token)?;
            if path.points.len() < 2 {
                continue;
            }
            let mut a = self.view(path.points[0])?;
            let mut start = (a.2 >= self.near).then(|| self.screen(a)).transpose()?;
            for j in 0..path.edges() {
                if j % 256 == 0 {
                    check(token)?;
                }
                let b = self.view(path.points[(j + 1) % path.points.len()])?;
                let end = (b.2 >= self.near).then(|| self.screen(b)).transpose()?;
                match (start, end) {
                    (Some(p), Some(q)) => emit((i, j, p, q), false)?,
                    (None, Some(q)) => emit((i, j, self.intersection(a, b)?, q), true)?,
                    (Some(p), None) => emit((i, j, p, self.intersection(a, b)?), false)?,
                    (None, None) => {}
                }
                // A clipped endpoint belongs only to its own edge.
                a = b;
                start = end;
            }
        }
        check(token)
    }
}

struct Path {
    points: Vec<Point>,
    closed: bool,
}

impl Path {
    fn edges(&self) -> usize {
        self.points.len().saturating_sub(1) + usize::from(self.closed && self.points.len() > 2)
    }
}

// During conversion a cancelling Python thread also needs time with the GIL.
fn checkpoint(py: Python<'_>, index: usize, token: &CancellationToken) -> PyResult<()> {
    if index % 2048 == 2047 {
        py.detach(|| check(token))?;
    }
    Ok(())
}

fn paths(data: &Bound<'_, PyTuple>, token: &CancellationToken) -> PyResult<Vec<Path>> {
    if data.len() > MAX_PATHS {
        return Err(PyValueError::new_err("Projection exceeds 16384 paths"));
    }
    let mut remaining = MAX_POINTS;
    let mut paths = Vec::with_capacity(data.len());
    for (i, row) in data.iter().enumerate() {
        checkpoint(data.py(), i, token)?;
        check(token)?;
        let (points, closed): (Bound<'_, PyTuple>, bool) = row.extract()?;
        remaining = remaining
            .checked_sub(points.len())
            .ok_or_else(|| PyValueError::new_err("Projection exceeds 65536 world vertices"))?;
        let mut source = Vec::with_capacity(points.len());
        for (j, p) in points.iter().enumerate() {
            checkpoint(data.py(), MAX_POINTS - remaining - points.len() + j, token)?;
            let point: Point = p.extract()?;
            if !finite(point) {
                return Err(PyValueError::new_err(format!(
                    "Nonfinite world point at path {i}, vertex {j}"
                )));
            }
            source.push(point);
        }
        paths.push(Path {
            points: source,
            closed,
        });
    }
    Ok(paths)
}

#[pyfunction]
#[pyo3(signature=(view, data, token=None))]
pub fn _project_edges(
    py: Python<'_>,
    view: View,
    data: &Bound<'_, PyTuple>,
    token: Option<PyRef<'_, PyCancellationToken>>,
) -> PyResult<Py<PyList>> {
    let token = token.map(|t| t.inner.clone()).unwrap_or_default();
    let camera = Camera::read(view)?;
    let paths = paths(data, &token)?;
    let edges = py.detach(|| -> PyResult<_> {
        let mut edges = Vec::with_capacity(paths.iter().map(Path::edges).sum());
        camera.visit(&paths, &token, |e, _| {
            edges.push(e);
            Ok(())
        })?;
        Ok(edges)
    })?;
    let output = PyList::empty(py);
    for (i, edge) in edges.into_iter().enumerate() {
        checkpoint(py, i, &token)?;
        output.append(edge)?;
    }
    check(&token)?;
    Ok(output.unbind())
}

struct Style {
    width: f64,
    opacity: Vec<Option<f64>>,
}

fn alpha(value: &Bound<'_, PyAny>) -> PyResult<f64> {
    let v = value.extract::<f64>()?;
    if value.is_instance_of::<PyBool>() || !(0.0..=1.0).contains(&v) {
        return Err(PyValueError::new_err(
            "Edge opacity must be between zero and one",
        ));
    }
    Ok(v)
}

fn styles(
    data: &Bound<'_, PyTuple>,
    paths: &[Path],
    token: &CancellationToken,
) -> PyResult<Vec<Style>> {
    if data.len() != paths.len() {
        return Err(PyValueError::new_err("Expected one style per path"));
    }
    let mut styles = Vec::with_capacity(data.len());
    let mut index = 0;
    for (i, (row, path)) in data.iter().zip(paths).enumerate() {
        checkpoint(data.py(), i, token)?;
        check(token)?;
        let (width, weights, gain): (f64, Bound<'_, PyAny>, f64) = if row.len()? == 3 {
            row.extract()?
        } else {
            let (w, alpha) = row.extract()?;
            (w, alpha, 1.)
        };
        if !(0.0..=1.6).contains(&gain) {
            return Err(PyValueError::new_err(
                "Stroke gain must be between zero and 1.6",
            ));
        }
        if !positive(width) {
            return Err(PyValueError::new_err(
                "World width must be positive and finite",
            ));
        }
        let opacity = if let Ok(items) = weights.cast::<PyTuple>() {
            if items.len() != path.edges() {
                return Err(PyValueError::new_err(format!(
                    "Path {i} expects {} edge opacities",
                    path.edges()
                )));
            }
            items
                .iter()
                .map(|a| {
                    checkpoint(data.py(), index, token)?;
                    index += 1;
                    if a.is_none() {
                        Ok(None)
                    } else {
                        alpha(&a).map(|v| Some(v * gain))
                    }
                })
                .collect::<PyResult<_>>()?
        } else {
            vec![Some(alpha(&weights)? * gain); path.edges()]
        };
        styles.push(Style { width, opacity });
    }
    Ok(styles)
}

struct Run {
    path: usize,
    count: usize,
    bytes: Vec<u8>,
}

struct Canvas {
    center: (f64, f64),
    scale: f64,
    reference: f64,
    clamp: (f64, f64),
}

type Settings = ((f64, f64), f64, f64, Option<(f64, f64)>);

impl Canvas {
    fn read((center, scale, reference, bounds): Settings) -> PyResult<Self> {
        let clamp = bounds.unwrap_or((0., f64::MAX));
        if !center.0.is_finite()
            || !center.1.is_finite()
            || !positive(scale)
            || !positive(reference)
            || !(0.0..=clamp.1).contains(&clamp.0)
            || !positive(clamp.1)
        {
            return Err(PyValueError::new_err(
                "Invalid projection scale, reference scale or width bounds",
            ));
        }
        Ok(Self {
            center,
            scale,
            reference,
            clamp,
        })
    }

    fn append(&self, run: &mut Run, p: Screen, width: f64) -> PyResult<()> {
        let x = self.center.0 + self.scale * p.0;
        let y = self.center.1 - self.scale * p.1;
        let factor = (p.3 / self.reference).clamp(self.clamp.0, self.clamp.1);
        let size = self.scale * width * factor;
        if !(-1e7..=1e7).contains(&x)
            || !(-1e7..=1e7).contains(&y)
            || !(0.0..=16_384.).contains(&size)
        {
            return Err(PyValueError::new_err(format!(
                "Projected coordinates or width outside path limits at path {}",
                run.path
            )));
        }
        for n in [x, y, size] {
            run.bytes.extend(n.to_le_bytes());
        }
        run.count += 1;
        Ok(())
    }
}

fn strokes(
    camera: Camera,
    paths: &[Path],
    styles: &[Style],
    canvas: Canvas,
    (mut vertices, max_runs): (usize, usize),
    token: &CancellationToken,
) -> PyResult<Vec<Run>> {
    vertices = vertices.min(MAX_POINTS);
    let mut runs = Vec::new();
    let mut previous = None;
    camera.visit(paths, token, |(i, j, a, b), clipped_start| {
        let style = &styles[i];
        let Some(opacity) = style.opacity[j] else {
            return Ok(());
        };
        // Two cuts can have identical coordinates even though the vertex
        // between them was behind the lens.
        let new = clipped_start || previous != Some((i, j));
        vertices = vertices.checked_sub(1 + usize::from(new)).ok_or_else(|| {
            PyValueError::new_err(format!("Path frame vertex limit exceeded at path {i}"))
        })?;
        if new {
            if runs.len() >= max_runs.min(MAX_PATHS) {
                return Err(PyValueError::new_err("Path frame run limit exceeded"));
            }
            let mut run = Run {
                path: i,
                count: 0,
                bytes: Vec::new(),
            };
            canvas.append(&mut run, a, style.width)?;
            runs.push(run);
        }
        let run = runs
            .last_mut()
            .expect("a connected run already has a start");
        canvas.append(run, b, style.width)?;
        run.bytes.extend(opacity.to_le_bytes());
        previous = Some((i, j + 1));
        Ok(())
    })?;
    Ok(runs)
}

#[pyfunction]
#[pyo3(signature=(view,data,paint,settings,limits,token=None))]
pub fn _project_strokes(
    py: Python<'_>,
    view: View,
    data: &Bound<'_, PyTuple>,
    paint: &Bound<'_, PyTuple>,
    settings: Settings,
    limits: (usize, usize),
    token: Option<PyRef<'_, PyCancellationToken>>,
) -> PyResult<Py<PyList>> {
    let token = token.map(|t| t.inner.clone()).unwrap_or_default();
    let camera = Camera::read(view)?;
    let canvas = Canvas::read(settings)?;
    let paths = paths(data, &token)?;
    let styles = styles(paint, &paths, &token)?;
    let runs = py.detach(|| strokes(camera, &paths, &styles, canvas, limits, &token))?;
    let output = PyList::empty(py);
    for (i, run) in runs.into_iter().enumerate() {
        checkpoint(py, i, &token)?;
        output.append((run.path, run.count, PyBytes::new(py, &run.bytes)))?;
    }
    check(&token)?;
    Ok(output.unbind())
}

// Each author record holds eight little-endian f64 values. The engine
// checks all bounds and adds the private path operation tags.
#[pyfunction]
#[pyo3(signature = (records, token=None))]
pub fn _world_segments<'py>(
    py: Python<'py>,
    records: &Bound<'py, PyBytes>,
    token: Option<PyRef<'_, PyCancellationToken>>,
) -> PyResult<Bound<'py, PyBytes>> {
    let token = token.map(|t| t.inner.clone()).unwrap_or_default();
    let (lines, tail) = records.as_bytes().as_chunks::<64>();
    if !tail.is_empty() || lines.len() > MAX_POINTS {
        return Err(PyValueError::new_err(
            "Expected at most 65536 complete segments",
        ));
    }
    let result = py.detach(|| -> PyResult<Vec<u8>> {
        let mut out = Vec::with_capacity(lines.len() * 65);
        for (i, line) in lines.iter().enumerate() {
            if i % 256 == 0 {
                check(&token)?;
            }
            let [x, y, z, u, v, w, width, opacity] = line
                .as_chunks::<8>()
                .0
                .first_chunk::<8>()
                .unwrap()
                .map(f64::from_le_bytes);
            if ![x, y, z, u, v, w]
                .iter()
                .all(|value| (-1e7..=1e7).contains(value))
                || !(0.0..=16384.).contains(&width)
                || !(0.0..=1.).contains(&opacity)
            {
                return Err(PyValueError::new_err(format!(
                    "Invalid position, width or opacity at segment {i}"
                )));
            }
            out.push(1);
            out.extend(line);
        }
        check(&token)?;
        Ok(out)
    })?;
    Ok(PyBytes::new(py, &result))
}
