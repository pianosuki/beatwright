//! Join projected features across irregular samples. Order visits by their
//! first sample, even if a later short visit closes first.
use super::{Pose, Result};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::collections::{HashMap, VecDeque};

const MAX_LIVE: usize = 32_768;
const MAX_VISITS: u32 = 262_144;
const MAX_ROWS: usize = 32_768;

struct Track {
    id: u32,
    order: u32,
    texture: u32,
    period: f64,
    last: Pose,
    bytes: Vec<u8>,
}

impl Track {
    fn append(&mut self, pose: Pose) -> Result<()> {
        if self.bytes.len() / 32 >= MAX_ROWS {
            return Err("A sprite visit exceeds 32768 samples");
        }
        if self.bytes.len() == self.bytes.capacity() {
            self.bytes
                .reserve_exact((self.bytes.len() / 128).max(4) * 32);
        }
        let v = pose;
        let mut row = [0u8; 32];
        row[..4].copy_from_slice(&pose.at.to_le_bytes());
        let channels = [
            v.center[0],
            v.center[1],
            v.size[0],
            v.size[1],
            v.angle,
            v.opacity,
            v.taper,
        ];
        for (dst, src) in row[4..].as_chunks_mut::<4>().0.iter_mut().zip(channels) {
            dst.copy_from_slice(&(src as f32).to_le_bytes());
        }
        self.bytes.extend_from_slice(&row);
        // Compare consecutive features at the input precision. Rounding
        // just the previous pose can make an unchanged feature appear to move.
        self.last = v;
        Ok(())
    }
}

struct Collector {
    active: HashMap<u32, Track>,
    clock: VecDeque<(i32, Vec<u32>)>,
    previous: i32,
    last_order: u32,
    samples: usize,
    peak: usize,
    budget: usize,
    gap: i32,
    jump: f64,
    turn: f64,
    threshold: f64,
}

fn parse(row: &[u8; 72], at: i32) -> Result<(u32, u32, f64, Pose)> {
    let id = u32::from_le_bytes(row[..4].try_into().unwrap());
    let tex = u32::from_le_bytes(row[4..8].try_into().unwrap());
    let fields: &[[u8; 8]; 8] = row[8..].as_chunks::<8>().0.try_into().unwrap();
    let [period, x, y, width, height, angle, opacity, taper] = fields.map(f64::from_le_bytes);
    if !((1e-6..=1e6).contains(&period)
        && x.abs() <= 1e7
        && y.abs() <= 1e7
        && (1e-20..=1e7).contains(&width)
        && (1e-20..=1e7).contains(&height)
        && angle.abs() <= 1e6
        && (0.0..=1.).contains(&opacity)
        && taper.abs() <= 1.)
    {
        return Err("Projected feature has an invalid period, pose, opacity or taper");
    }
    Ok((
        id,
        tex,
        period,
        Pose {
            at,
            center: [x, y],
            size: [width, height],
            angle,
            opacity,
            taper,
        },
    ))
}

impl Collector {
    fn close(&mut self, id: u32, completed: &mut Vec<Track>) {
        if let Some(track) = self.active.remove(&id) {
            self.samples -= track.bytes.len() / 32;
            completed.push(track);
        }
    }

    fn receive(&mut self, t: i32, data: &[u8]) -> Result<Vec<Track>> {
        if t <= self.previous {
            return Err("Sprite frame times must be strictly increasing and nonnegative");
        }
        self.previous = t;
        let (rows, tail) = data.as_chunks::<72>();
        if !tail.is_empty() || rows.len() > MAX_LIVE {
            return Err("A sprite frame needs at most 32768 complete feature rows");
        }
        let mut completed = Vec::new();
        while self
            .clock
            .front()
            .is_some_and(|(old, _)| t - old > self.gap)
        {
            let (old, keys) = self.clock.pop_front().unwrap();
            for key in keys {
                if self
                    .active
                    .get(&key)
                    .is_some_and(|prior| prior.last.at == old)
                {
                    self.close(key, &mut completed);
                }
            }
        }
        let mut keys = Vec::with_capacity(rows.len());
        for row in rows {
            let (id, texture, period, mut v) = parse(row, t)?;
            if let Some(prev) = self.active.get(&id) {
                let p = prev.last;
                if p.at == t {
                    return Err("Duplicate sprite feature in a single frame");
                }
                let mut split = prev.texture != texture || period != prev.period;
                if !split {
                    let da = v.angle - p.angle;
                    let turn = da - period * (da / period).round();
                    let angle = p.angle + turn;
                    if angle.abs() > 1e6 {
                        // The new visit can start with the supplied wrapped angle.
                        split = true;
                    } else {
                        v.angle = angle;
                        split = libm::hypot(p.center[0] - v.center[0], p.center[1] - v.center[1])
                            > self.jump
                            || (turn.abs() > self.turn
                                && v.size[0].max(v.size[1]) > self.threshold);
                    }
                }
                if split {
                    self.close(id, &mut completed);
                }
            }
            if self.samples >= self.budget {
                return Err("Sprite collector exceeds the live sample budget");
            }
            if self.active.len() >= MAX_LIVE && !self.active.contains_key(&id) {
                return Err("Too many live sprite visits");
            }
            let track = self.active.entry(id).or_insert_with(|| {
                self.last_order += 1;
                Track {
                    id,
                    order: self.last_order,
                    texture,
                    period,
                    last: v,
                    bytes: Vec::new(),
                }
            });
            if self.last_order > MAX_VISITS {
                return Err("Too many sprite visits");
            }
            track.append(v)?;
            self.samples += 1;
            self.peak = self.peak.max(self.samples);
            keys.push(id);
        }
        if !keys.is_empty() {
            self.clock.push_back((t, keys));
        }
        // Track splits can leave entries behind in the expiry queue. A
        // timestamp gap bound alone does not bound its number of keys.
        if self.clock.len() > 128 {
            return Err("Too many sample times in the visibility interval");
        }
        completed.sort_unstable_by_key(|v| v.order);
        Ok(completed)
    }
}

type Rows<'py> = Vec<(u32, u32, u32, Bound<'py, PyBytes>)>;
fn python_rows(py: Python<'_>, tracks: Vec<Track>) -> Rows<'_> {
    tracks
        .into_iter()
        .map(|tr| (tr.order, tr.id, tr.texture, PyBytes::new(py, &tr.bytes)))
        .collect()
}

#[pyclass(module = "beatwright_engine.native", name = "_VisitCollector")]
pub(crate) struct VisitCollector {
    owner: Option<Collector>,
    peak: usize,
}

#[pymethods]
impl VisitCollector {
    #[new]
    fn new(gap: i32, jump: f64, turn: f64, threshold: f64, budget: usize) -> PyResult<Self> {
        if !(1..=127).contains(&gap)
            || !(1..=8_388_608).contains(&budget)
            || !(0.0..=1e8).contains(&jump)
            || !(0.0..=1e6).contains(&turn)
            || !(0.0..=1e7).contains(&threshold)
        {
            return Err(PyValueError::new_err(
                "Invalid sprite continuity or sample budget",
            ));
        }
        Ok(Self {
            peak: 0,
            owner: Some(Collector {
                active: HashMap::new(),
                clock: VecDeque::new(),
                previous: -1,
                last_order: 0,
                samples: 0,
                peak: 0,
                budget,
                gap,
                jump,
                turn,
                threshold,
            }),
        })
    }

    fn accept<'py>(&mut self, py: Python<'py>, time: i32, rows: &[u8]) -> PyResult<Rows<'py>> {
        let mut collector = self
            .owner
            .take()
            .ok_or_else(|| PyValueError::new_err("Sprite collector is closed"))?;
        let completed = py
            .detach(|| collector.receive(time, rows))
            .map_err(PyValueError::new_err)?;
        self.peak = collector.peak;
        self.owner = Some(collector);
        Ok(python_rows(py, completed))
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Rows<'py>> {
        let collector = self
            .owner
            .take()
            .ok_or_else(|| PyValueError::new_err("Sprite collector is closed"))?;
        let mut tracks = collector.active.into_values().collect::<Vec<_>>();
        tracks.sort_unstable_by_key(|tr| tr.order);
        Ok(python_rows(py, tracks))
    }

    #[getter]
    fn peak_samples(&self) -> usize {
        self.peak
    }
}
