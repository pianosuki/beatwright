//! Command measurements and exact comparisons operate on the files alone.
//! Keep these readers independent of converter limits and asset resolution.
mod paint;
pub(super) use paint::Atlas;
mod profile;
mod save;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
use std::fs::File;
use std::io::{self, BufReader};
use std::path::{Path, PathBuf};

const MAX_BYTES: u64 = 256 * 1024 * 1024;
const MAX_LINE: u64 = 256 * 1024;
const MAX_SPRITES: usize = 262_144;
const MAX_COMMANDS: usize = 8_388_608;
const MAX_TIME: u32 = i32::MAX as u32;

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.into())
}

fn open(path: &Path) -> io::Result<BufReader<File>> {
    let metadata = path.metadata()?;
    if !metadata.is_file() || metadata.len() > MAX_BYTES {
        return Err(invalid("Expected a regular storyboard file up to 256 MiB"));
    }
    Ok(BufReader::new(File::open(path)?))
}

#[pyfunction]
pub(super) fn _profile_storyboard(py: Python<'_>, path: PathBuf) -> PyResult<Py<PyDict>> {
    let result = py.detach(move || profile::scan(open(&path)?))?;
    Ok(result.into_pyobject(py)?.unbind())
}

impl<'py> IntoPyObject<'py> for save::Property {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let name = match self {
            Self::F => "F",
            Self::R => "R",
            Self::M => "M",
            Self::V => "V",
            Self::C => "C",
        };
        Ok(PyString::new(py, name))
    }
}

impl<'py> IntoPyObject<'py> for save::WitnessKind {
    type Target = PyString;
    type Output = Bound<'py, PyString>;
    type Error = std::convert::Infallible;

    fn into_pyobject(self, py: Python<'py>) -> Result<Self::Output, Self::Error> {
        let name = match self {
            Self::SpriteHeader => "sprite_header",
            Self::SpriteAdded => "sprite_added",
            Self::SpriteRemoved => "sprite_removed",
            Self::CommandChanged => "command_changed",
            Self::CommandAdded => "command_added",
            Self::CommandRemoved => "command_removed",
            Self::HeaderNumericFormatting => "header_numeric_formatting",
            Self::CommandNumericFormatting => "command_numeric_formatting",
        };
        Ok(PyString::new(py, name))
    }
}

fn compare_files(before: &Path, after: &Path) -> io::Result<save::SaveComparison> {
    let left = open(before).map_err(|e| io::Error::new(e.kind(), format!("Before: {e}")))?;
    let right = open(after).map_err(|e| io::Error::new(e.kind(), format!("After: {e}")))?;
    save::compare(left, right).map_err(|e| {
        let kind = match &e.kind {
            save::ErrorKind::Io(cause) => cause.kind(),
            save::ErrorKind::Invalid(_) => io::ErrorKind::InvalidData,
        };
        io::Error::new(kind, e)
    })
}

#[pyfunction]
pub(super) fn _compare_storyboard_save(
    py: Python<'_>,
    before: PathBuf,
    after: PathBuf,
) -> PyResult<Py<PyDict>> {
    let result = py.detach(move || compare_files(&before, &after))?;
    let equivalent = result.is_equivalent();
    let report = result.into_pyobject(py)?;
    report.set_item("equivalent", equivalent)?;
    Ok(report.unbind())
}
type SampleValues = (f64, f64, f64, f64, f64, f64, f64, f64, f64);
type SampleRow = (usize, String, SampleValues);
type SampleFrames = Vec<(i32, Vec<SampleRow>)>;
type SampleWire = (u64, String, SampleFrames);

#[pyfunction]
pub(super) fn _sample_storyboard(
    py: Python<'_>,
    path: PathBuf,
    times: &Bound<'_, pyo3::types::PyTuple>,
) -> PyResult<SampleWire> {
    use pyo3::exceptions::PyValueError;
    use pyo3::types::PyInt;
    use save::sample::{sample, validate_times, SampleError, MAX_SAMPLE_TIMES};

    if times.len() > MAX_SAMPLE_TIMES {
        return Err(PyValueError::new_err(format!(
            "Expected at most {MAX_SAMPLE_TIMES} sample times"
        )));
    }
    let times: Vec<i32> = times
        .iter()
        .map(|value| {
            if !value.is_exact_instance_of::<PyInt>() {
                return Err(pyo3::exceptions::PyTypeError::new_err(
                    "Sample times must be signed 32-bit integers",
                ));
            }
            value.extract()
        })
        .collect::<PyResult<_>>()?;
    validate_times(&times).map_err(|error| PyValueError::new_err(error.to_string()))?;
    let report = py
        .detach(move || open(&path).map(|input| sample(input, &times)))?
        .map_err(|error| match error {
            SampleError::Io { line, source } => {
                io::Error::new(source.kind(), format!("line {line}: {source}")).into()
            }
            _ => PyValueError::new_err(error.to_string()),
        })?;
    let frames = report
        .frames
        .into_iter()
        .map(|frame| {
            let rows = frame
                .sprites
                .into_iter()
                .map(|sprite| {
                    (
                        sprite.line,
                        sprite.name.to_string(),
                        (
                            sprite.x,
                            sprite.y,
                            sprite.w_scale,
                            sprite.h_scale,
                            sprite.angle,
                            sprite.opacity,
                            sprite.red,
                            sprite.green,
                            sprite.blue,
                        ),
                    )
                })
                .collect();
            (frame.time_ms, rows)
        })
        .collect();
    Ok((report.source_bytes, report.sha256, frames))
}

#[pyfunction]
pub(super) fn _estimate_storyboard_save(py: Python<'_>, path: PathBuf) -> PyResult<Py<PyDict>> {
    use save::estimate::{project, Issue};
    let result = py
        .detach(move || open(&path).map(project))?
        .map_err(|error| match &error.issue {
            Issue::Io(source) => PyErr::from(io::Error::new(source.kind(), error)),
            _ => pyo3::exceptions::PyValueError::new_err(error.to_string()),
        })?;
    Ok(result.into_pyobject(py)?.unbind())
}

#[pyfunction]
pub(super) fn _reduce_storyboard(
    py: Python<'_>,
    source: PathBuf,
    destination: PathBuf,
    tolerance: u32,
    round: bool,
    locked: Vec<bool>,
    windows: Vec<(u32, u32)>,
) -> PyResult<Py<PyDict>> {
    let result = py.detach(move || {
        let input = open(&source)?;
        let copy = open(&source)?;
        let file = File::create_new(destination)?;
        save::reduce::reduce(
            input,
            copy,
            io::BufWriter::new(file),
            tolerance,
            round,
            &locked,
            &windows,
        )
    })?;
    Ok(result.into_pyobject(py)?.unbind())
}
