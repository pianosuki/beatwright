//! Evaluate the sanctuary's ordered stone and pendant lines in world space.

use std::hint::black_box;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

type Point = (f64, f64, f64);
type Line = (Point, Point);
type Windows = Vec<Vec<Point>>;
type Source = (
    Point,
    Point,
    Point,
    Point,
    f64,
    f64,
    f64,
    i32,
    f64,
    f64,
    bool,
    f64,
);
type Overrides = Vec<(usize, f64)>;
type Reflection = (f64, f64, f64);
type Light = (f64, f64, f64, f64, Reflection, Reflection);

const MAX_EDGES: usize = 32_768;
const MAX_WINDOWS: usize = 32;
const MAX_PLANES: usize = 64;
const MAX_NUMBER: f64 = 1e7;
const CLIP_EPSILON: f64 = 1e-8;
const RECORD_SIZE: usize = 8 * size_of::<f64>();

struct Edge {
    a: Point,
    b: Point,
    normal: Point,
    mid: Point,
    width: f64,
    light: f64,
    reflection: f64,
    bay: Option<usize>,
    lighting: (f64, f64),
    rim: bool,
    wake: f64,
}

struct View {
    eye: Point,
    forward: Point,
    windows: Windows,
}

struct Frame {
    view: View,
    reflected: Option<(Point, Windows)>,
    floor: Option<Overrides>,
    phase: f64,
    light: Light,
}

/// Store stone and pendant geometry and emit ordered <8d line records on each call.
#[pyclass(frozen, module = "wake_rails")]
pub(crate) struct Masonry {
    stone: Vec<Edge>,
    pendant: Vec<Edge>,
    water: f64,
    radius: f64,
    width_scale: f64,
}

#[pymethods]
impl Masonry {
    #[new]
    fn new(
        stone: &Bound<'_, PyTuple>,
        pendant: &Bound<'_, PyTuple>,
        water: f64,
        radius: f64,
        width_scale: f64,
    ) -> PyResult<Self> {
        if stone.len() + pendant.len() > MAX_EDGES
            || !bounded(water)
            || !(0.0 < radius && radius <= MAX_NUMBER)
            || !(0.0 < width_scale && width_scale <= 8.0)
        {
            return Err(PyValueError::new_err(
                "Invalid masonry size or pool dimensions",
            ));
        }

        Ok(Self {
            stone: edges(stone)?,
            pendant: edges(pendant)?,
            water,
            radius,
            width_scale,
        })
    }

    /// Paint walls, their reflection, the pendant reflection and the pendant.
    ///
    /// floor is None outside the carry, or an ordered tuple of (edge index,
    /// gain) overrides during it. reflected contains the mirrored eye and its
    /// window planes when either reflection is visible.
    #[pyo3(signature = (eye, forward, windows, reflected, floor, light, phase))]
    #[allow(clippy::too_many_arguments)]
    fn records<'py>(
        &self,
        py: Python<'py>,
        eye: Point,
        forward: Point,
        windows: &Bound<'py, PyTuple>,
        reflected: Option<(Point, Bound<'py, PyTuple>)>,
        floor: Option<&Bound<'py, PyTuple>>,
        light: Light,
        phase: f64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let (alpha, visibility, lamp_power, walls, stone, pendant) = light;
        if !point_bounded(eye)
            || !point_bounded(forward)
            || !bounded(phase)
            || ![
                alpha, lamp_power, walls, stone.0, stone.1, stone.2, pendant.0, pendant.1,
                pendant.2,
            ]
            .into_iter()
            .all(unit)
            || !(0.0..=2.0).contains(&visibility)
        {
            return Err(PyValueError::new_err(
                "Invalid masonry pose, exposure or phase",
            ));
        }

        let windows = planes(windows)?;
        self.check_bays(&self.stone, &windows)?;
        let reflected = if let Some((eye, windows)) = reflected {
            if !point_bounded(eye) {
                return Err(PyValueError::new_err("Invalid reflected eye"));
            }
            let windows = planes(&windows)?;
            if stone.0 >= 0.004 {
                self.check_bays(&self.stone, &windows)?;
            }
            if pendant.0 >= 0.004 {
                self.check_bays(&self.pendant, &windows)?;
            }
            Some((eye, windows))
        } else if stone.0 >= 0.004 || pendant.0 >= 0.004 {
            return Err(PyValueError::new_err("Missing reflection window planes"));
        } else {
            None
        };
        let floor = floor
            .map(|gains| overrides(gains, self.stone.len()))
            .transpose()?;

        let frame = Frame {
            view: View {
                eye,
                forward,
                windows,
            },
            reflected,
            floor,
            phase,
            light,
        };
        let output = py.detach(move || self.paint(&frame));
        Ok(PyBytes::new(py, &output))
    }
}

impl Masonry {
    fn check_bays(&self, edges: &[Edge], windows: &Windows) -> PyResult<()> {
        if edges
            .iter()
            .filter_map(|e| e.bay)
            .any(|bay| bay >= windows.len())
        {
            return Err(PyValueError::new_err("Missing window bay"));
        }
        Ok(())
    }

    fn paint(&self, frame: &Frame) -> Vec<u8> {
        let (alpha, visibility, power, walls, stone, pendant) = frame.light;
        let view = &frame.view;
        let mut lines = Vec::with_capacity((self.stone.len() + self.pendant.len()) * RECORD_SIZE);
        let carrying = frame.floor.is_some();
        let mut floor = frame.floor.as_deref().unwrap_or_default().iter().peekable();
        for (i, edge) in self.stone.iter().enumerate() {
            let gain = match floor.peek() {
                Some(&&(index, gain)) if index == i => {
                    floor.next();
                    gain
                }
                _ => visibility,
            };
            if dot(edge.normal, add(view.eye, edge.mid, -1.0)) < 0.0 || (carrying && edge.rim) {
                continue;
            }
            let (a, b, mid, (grazing, pool)) = if let Some(bay) = edge.bay {
                let Some((a, b)) = through(&view.windows[bay], view.eye, edge.a, edge.b) else {
                    continue;
                };
                let mid = midpoint(a, b);
                (a, b, mid, lighting(mid))
            } else {
                (edge.a, edge.b, edge.mid, edge.lighting)
            };
            let z = dot(add(mid, view.eye, -1.0), view.forward);
            let light = edge.light * fog(z) * gain * (grazing + power * pool);
            line(
                &mut lines,
                a,
                b,
                edge.width * self.width_scale,
                alpha * light.min(1.0),
            );
        }
        self.reflect(&mut lines, frame, &self.stone, stone);
        self.reflect(&mut lines, frame, &self.pendant, pendant);
        for edge in &self.pendant {
            let z = dot(add(edge.mid, view.eye, -1.0), view.forward);
            let opacity = walls * edge.light * fog(z) * (0.54 + 0.40 * power);
            line(&mut lines, edge.a, edge.b, edge.width, alpha * opacity);
        }
        lines
    }

    fn reflect(&self, lines: &mut Vec<u8>, frame: &Frame, edges: &[Edge], params: Reflection) {
        let (power, movement, tone) = params;
        let Some((reflected_eye, windows)) = &frame.reflected else {
            return;
        };
        if power < 0.004 {
            return;
        }
        let (eye, forward) = (frame.view.eye, frame.view.forward);
        for edge in edges {
            let (mut a, mut b) = (edge.a, edge.b);
            if edge.reflection == 0.0 || a.1 <= self.water || b.1 <= self.water {
                continue;
            }
            if let Some(bay) = edge.bay {
                let Some(ends) = through(&windows[bay], *reflected_eye, a, b) else {
                    continue;
                };
                (a, b) = ends;
            }
            a = wet(self.mirror(a), frame.phase, movement);
            b = wet(self.mirror(b), frame.phase, movement);
            let z = dot(add(midpoint(a, b), eye, -1.0), forward);
            if z < 0.16 {
                continue;
            }
            if let Some((a, b)) = self.in_pool(eye, a, b) {
                let wake = tone * edge.wake;
                let opacity = edge.light * edge.reflection * fog(z) * power * (0.58 + 0.54 * wake);
                let width = edge.width * (0.82 + 0.14 * wake);
                line(lines, a, b, width, frame.light.0 * opacity);
            }
        }
    }

    fn mirror(&self, (x, y, z): Point) -> Point {
        (x, 2.0 * self.water - y, z)
    }

    fn cone(&self, eye: Point, v: Point) -> Point {
        let (h, d) = (eye.1 - self.water, self.water - v.1);
        (
            h * v.0 + d * eye.0,
            self.radius * (h + d),
            h * v.2 + d * eye.2,
        )
    }

    fn in_pool(&self, eye: Point, a: Point, b: Point) -> Option<Line> {
        let (u, v) = (self.cone(eye, a), self.cone(eye, b));
        let (qa, qb) = (quadratic(u, u), quadratic(v, v));
        if qa <= 0.0 && qb <= 0.0 {
            return Some((a, b));
        }
        let delta = add(v, u, -1.0);
        let (aa, ab) = (quadratic(delta, delta), quadratic(u, delta));
        let disc = ab * ab - aa * qa;
        if disc <= 0.0 {
            return None;
        }
        if aa.abs() < CLIP_EPSILON {
            if (qa > 0.0) == (qb > 0.0) {
                return None;
            }
            let hit = mix(a, b, (-qa / (2.0 * ab)).clamp(0.0, 1.0));
            return Some(if qa > 0.0 { (hit, b) } else { (a, hit) });
        }
        if qa > 0.0 && qb > 0.0 && aa < 0.0 {
            return None;
        }
        let end = disc.sqrt();
        let (x, y) = ((-ab - end) / aa, (-ab + end) / aa);
        let (enter, exit) = if aa > 0.0 {
            (x, y)
        } else {
            (x.max(y), x.min(y))
        };
        let lo = if qa > 0.0 { 0.0_f64.max(enter) } else { 0.0 };
        let hi = if qb > 0.0 { 1.0_f64.min(exit) } else { 1.0 };
        (hi > lo).then(|| (mix(a, b, lo), mix(a, b, hi)))
    }
}

fn bounded(value: f64) -> bool {
    value.abs() <= MAX_NUMBER
}

fn unit(value: f64) -> bool {
    (0.0..=1.0).contains(&value)
}

fn point_bounded((x, y, z): Point) -> bool {
    bounded(x) && bounded(y) && bounded(z)
}

fn edges(source: &Bound<'_, PyTuple>) -> PyResult<Vec<Edge>> {
    source.iter().map(|object| {
        let (a, b, normal, mid, width, light, reflection, bay, grazing, pool, rim, wake): Source =
            object.extract()?;
        if ![a, b, normal, mid].into_iter().all(point_bounded)
            || ![light, reflection, wake].into_iter().all(unit)
            || !(0.0..=2_048.0).contains(&width)
            || !(0.0..=2.0).contains(&grazing)
            || !unit(pool)
            || !(-1..MAX_WINDOWS as i32).contains(&bay)
        {
            return Err(PyValueError::new_err("Invalid masonry edge"));
        }
        Ok(Edge {
            a, b, normal, mid, width, light, reflection,
            bay: usize::try_from(bay).ok(),
            lighting: (grazing, pool), rim, wake,
        })
    }).collect()
}

fn planes(source: &Bound<'_, PyTuple>) -> PyResult<Windows> {
    if source.len() > MAX_WINDOWS {
        return Err(PyValueError::new_err("Too many masonry windows"));
    }
    source
        .iter()
        .map(|window| {
            let window = window.cast::<PyTuple>()?;
            if window.len() > MAX_PLANES {
                return Err(PyValueError::new_err("Too many masonry window planes"));
            }
            let planes: Vec<Point> = window.extract()?;
            if !planes.iter().copied().all(point_bounded) {
                return Err(PyValueError::new_err("Invalid masonry window plane"));
            }
            Ok(planes)
        })
        .collect()
}

fn overrides(source: &Bound<'_, PyTuple>, count: usize) -> PyResult<Overrides> {
    if source.len() > count {
        return Err(PyValueError::new_err("Too many masonry floor gains"));
    }
    let result: Overrides = source.extract()?;
    if result
        .iter()
        .any(|&(index, gain)| index >= count || !(0.0..=2.0).contains(&gain))
        || result.windows(2).any(|pair| pair[0].0 >= pair[1].0)
    {
        return Err(PyValueError::new_err(
            "Invalid or unordered masonry floor gains",
        ));
    }
    Ok(result)
}

fn line(lines: &mut Vec<u8>, a: Point, b: Point, width: f64, opacity: f64) {
    if opacity >= 0.002 {
        for value in [a.0, a.1, a.2, b.0, b.1, b.2, width, opacity] {
            lines.extend_from_slice(&value.to_le_bytes());
        }
    }
}

fn add(a: Point, b: Point, scale: f64) -> Point {
    (a.0 + scale * b.0, a.1 + scale * b.1, a.2 + scale * b.2)
}

fn mix(a: Point, b: Point, u: f64) -> Point {
    add(a, add(b, a, -1.0), u)
}

fn midpoint(a: Point, b: Point) -> Point {
    ((a.0 + b.0) * 0.5, (a.1 + b.1) * 0.5, (a.2 + b.2) * 0.5)
}

fn dot(a: Point, b: Point) -> f64 {
    a.0 * b.0 + a.1 * b.1 + a.2 * b.2
}

fn quadratic(a: Point, b: Point) -> f64 {
    a.0 * b.0 + a.2 * b.2 - a.1 * b.1
}

fn through(planes: &[Point], eye: Point, a: Point, b: Point) -> Option<Line> {
    if planes.is_empty() {
        return None;
    }
    let (mut lo, mut hi) = (0.0_f64, 1.0_f64);
    let (u, v) = (add(a, eye, -1.0), add(b, eye, -1.0));
    for &plane in planes {
        let (start, end) = (dot(plane, u), dot(plane, v));
        if start < -CLIP_EPSILON {
            if end < -CLIP_EPSILON {
                return None;
            }
            lo = lo.max(start / (start - end));
        } else if end < -CLIP_EPSILON {
            hi = hi.min(start / (start - end));
        }
        if lo >= hi {
            return None;
        }
    }
    Some((mix(a, b, lo), mix(a, b, hi)))
}

fn wet((x, y, z): Point, phase: f64, movement: f64) -> Point {
    (
        x + (1.39 * x + 0.54 * y + phase * 1.1).sin() * 0.031 * movement,
        y,
        z + (1.8 * z - 0.71 * y + phase * 0.96).sin() * 0.040 * movement,
    )
}

fn fog(z: f64) -> f64 {
    let z = 0.0_f64.max(z - 3.0);
    0.19 + 0.81 * (-0.00105 * z * z).exp()
}

fn lighting(mid: Point) -> (f64, f64) {
    let radial = mid.0 * mid.0 + mid.2 * mid.2;
    // Match CPython's float ** 2 rounding with libm pow.
    let height_squared = (mid.1 - 4.3).powf(black_box(2.0));
    (
        (if mid.1 > 10.7 { 1.04 } else { 0.81 }) + 0.33 * (-radial * 0.018).exp(),
        0.28 * (-0.055 * radial - 0.046 * height_squared).exp(),
    )
}
