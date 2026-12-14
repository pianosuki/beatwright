//! Private experimental Python owner of the shared raster wire.
use super::{request, CancelledError, ClosedError, PyCancellationToken, PyResourceDomain};
#[cfg(feature = "diagnostic-barrier")]
use super::{GateInner, PyDiagnosticGate};
use beatwright_evaluator::raster_wire::{RasterError, RasterWireOwner};
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyInt, PyString};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

fn raster_error(error: RasterError) -> PyErr {
    match error {
        RasterError::Cancelled => CancelledError::new_err("Raster operation cancelled"),
        RasterError::Request(message) => request(message),
    }
}

fn dimension(value: &Bound<'_, PyAny>, name: &str) -> PyResult<u32> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!(
            "{name} requires an exact integer"
        )));
    }
    value.extract::<u32>()
}

enum PublicationState {
    Unused,
    Running,
    AbortRequested,
    Pending(Vec<u8>),
    Done,
}

struct PublicationInner {
    owner: Arc<RasterWireOwner>,
    closed: Arc<AtomicBool>,
    state: Mutex<PublicationState>,
}
impl PublicationInner {
    fn begin(&self) -> Result<(), String> {
        let mut state = self.state.lock().unwrap();
        if !matches!(*state, PublicationState::Unused) {
            return Err("raster publication is single use".into());
        }
        *state = PublicationState::Running;
        Ok(())
    }

    /// Called inside the detached ingress closure, before GIL reattachment can
    /// deliver a Python signal or exception to the caller.
    fn finish<E>(&self, result: Result<Vec<u8>, E>) -> Result<(), E> {
        let mut state = self.state.lock().unwrap();
        match result {
            Ok(reply) => {
                if matches!(*state, PublicationState::AbortRequested) {
                    *state = PublicationState::Done;
                    drop(state);
                    let _ = self.owner.retire_unpublished_reply(&reply);
                } else {
                    *state = PublicationState::Pending(reply);
                }
                Ok(())
            }
            Err(error) => {
                *state = PublicationState::Done;
                Err(error)
            }
        }
    }

    fn reply(&self) -> Result<Vec<u8>, String> {
        let state = self.state.lock().unwrap();
        match &*state {
            PublicationState::Pending(reply) => Ok(reply.clone()),
            _ => Err("raster publication has no reply".into()),
        }
    }

    fn abort(&self) {
        let mut state = self.state.lock().unwrap();
        let old = std::mem::replace(&mut *state, PublicationState::Done);
        match old {
            PublicationState::Running => *state = PublicationState::AbortRequested,
            PublicationState::Pending(reply) => {
                drop(state);
                let _ = self.owner.retire_unpublished_reply(&reply);
            }
            PublicationState::AbortRequested => *state = PublicationState::AbortRequested,
            PublicationState::Unused | PublicationState::Done => {}
        }
    }
}

/// A single native reply retained before any interruptible return to Python.
/// The Python bound resource keeps this object for the handle's full lifetime.
#[pyclass(module = "beatwright_engine.native", name = "_RasterPublication")]
pub(crate) struct PyRasterPublication {
    inner: Arc<PublicationInner>,
}
impl Drop for PyRasterPublication {
    fn drop(&mut self) {
        self.inner.abort();
    }
}
impl PyRasterPublication {
    fn ingress<'py>(
        &self,
        py: Python<'py>,
        operation: impl FnOnce(&RasterWireOwner) -> Result<Vec<u8>, RasterError> + Send,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if self.inner.closed.load(Ordering::Acquire) {
            return Err(ClosedError::new_err("RasterOwner is closed"));
        }
        self.inner.begin().map_err(request)?;
        let inner = self.inner.clone();
        let result = py.detach(|| inner.finish(operation(&inner.owner)));
        if self.inner.closed.load(Ordering::Acquire) {
            self.inner.abort();
            return Err(ClosedError::new_err(
                "RasterOwner closed during native call",
            ));
        }
        result.map_err(raster_error)?;
        let reply = self.inner.reply().map_err(request)?;
        match PyBytes::new_with(py, reply.len(), |out| {
            out.copy_from_slice(&reply);
            Ok(())
        }) {
            Ok(value) => Ok(value),
            Err(error) => {
                self.inner.abort();
                Err(error)
            }
        }
    }
}

#[pymethods]
impl PyRasterPublication {
    #[pyo3(signature = (width, height, data, token=None))]
    fn ingest_alpha<'py>(
        &self,
        py: Python<'py>,
        width: &Bound<'_, PyAny>,
        height: &Bound<'_, PyAny>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let width = dimension(width, "width")?;
        let height = dimension(height, "height")?;
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let token = token.map(|value| value.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        self.ingress(py, |owner| {
            owner.ingest_alpha(width, height, input, Some(&token))
        })
    }

    #[pyo3(signature = (data, token=None))]
    fn ingest_png<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let token = token.map(|value| value.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        self.ingress(py, |owner| owner.ingest_png(input, Some(&token)))
    }

    #[pyo3(signature = (data, token=None))]
    fn command<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let token = token.map(|value| value.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        self.ingress(py, |owner| owner.command(input, Some(&token)))
    }

    fn abort(&self, py: Python<'_>) {
        let inner = self.inner.clone();
        py.detach(|| inner.abort());
    }
}

#[pyclass(module = "beatwright_engine.native", name = "RasterOwner")]
pub(crate) struct PyRasterOwner {
    owner: Arc<RasterWireOwner>,
    closed: Arc<AtomicBool>,
    #[cfg(feature = "diagnostic-barrier")]
    gate: Mutex<Option<Arc<GateInner>>>,
}

impl PyRasterOwner {
    fn owner(&self) -> PyResult<Arc<RasterWireOwner>> {
        if self.closed.load(Ordering::Acquire) {
            return Err(ClosedError::new_err("RasterOwner is closed"));
        }
        Ok(self.owner.clone())
    }

    fn check_open(&self) -> PyResult<()> {
        if self.closed.load(Ordering::Acquire) {
            return Err(ClosedError::new_err(
                "RasterOwner closed during native call",
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod publication_tests {
    use super::*;
    use beatwright_evaluator::{ResourceDomain, ResourceLimitsV1, SamplerLimits};

    fn owner() -> Arc<RasterWireOwner> {
        let domain = ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes: 1024 * 1024,
                work: 1024 * 1024,
            },
        )
        .unwrap();
        Arc::new(RasterWireOwner::new(domain).unwrap())
    }

    fn bytes(owner: &RasterWireOwner) -> u64 {
        let snapshot = owner
            .command(br#"{"op":"snapshot","version":1}"#, None)
            .unwrap();
        let text = std::str::from_utf8(&snapshot).unwrap();
        text.split("\"bytes\":")
            .nth(1)
            .unwrap()
            .split(',')
            .next()
            .unwrap()
            .parse()
            .unwrap()
    }

    #[test]
    fn detached_reply_is_retired_on_guard_drop_and_unrelated_handle_survives() {
        let owner = owner();
        let retained = owner.ingest_alpha(1, 1, &[7], None).unwrap();
        let before = bytes(&owner);
        let guard = PyRasterPublication {
            inner: Arc::new(PublicationInner {
                owner: owner.clone(),
                closed: Arc::new(AtomicBool::new(false)),
                state: Mutex::new(PublicationState::Unused),
            }),
        };
        guard.inner.begin().unwrap();
        guard
            .inner
            .finish(owner.ingest_alpha(2, 1, &[1, 2], None))
            .unwrap();
        assert!(bytes(&owner) > before);
        assert!(guard.inner.begin().is_err());
        drop(guard);
        assert_eq!(bytes(&owner), before);
        owner.retire_unpublished_reply(&retained).unwrap();
        assert_eq!(bytes(&owner), 0);
    }

    #[test]
    fn abort_during_detached_operation_retires_on_finish() {
        let owner = owner();
        let guard = PyRasterPublication {
            inner: Arc::new(PublicationInner {
                owner: owner.clone(),
                closed: Arc::new(AtomicBool::new(false)),
                state: Mutex::new(PublicationState::Unused),
            }),
        };
        guard.inner.begin().unwrap();
        guard.inner.abort();
        guard
            .inner
            .finish(owner.ingest_alpha(1, 1, &[9], None))
            .unwrap();
        assert_eq!(bytes(&owner), 0);
        guard.inner.abort();
    }

    #[test]
    fn shared_close_flag_retires_pending_reply_without_touching_other_handles() {
        let owner = owner();
        let retained = owner.ingest_alpha(1, 1, &[7], None).unwrap();
        let before = bytes(&owner);
        let closed = Arc::new(AtomicBool::new(false));
        let guard = PyRasterPublication {
            inner: Arc::new(PublicationInner {
                owner: owner.clone(),
                closed: closed.clone(),
                state: Mutex::new(PublicationState::Unused),
            }),
        };
        guard.inner.begin().unwrap();
        guard
            .inner
            .finish(owner.ingest_alpha(2, 1, &[1, 2], None))
            .unwrap();
        closed.store(true, Ordering::Release);
        assert!(guard.inner.closed.load(Ordering::Acquire));
        guard.inner.abort();
        assert_eq!(bytes(&owner), before);
        owner.retire_unpublished_reply(&retained).unwrap();
        assert_eq!(bytes(&owner), 0);
    }
}

impl Drop for PyRasterOwner {
    fn drop(&mut self) {
        self.closed.store(true, Ordering::Release);
        self.owner.close();
    }
}

#[pymethods]
impl PyRasterOwner {
    #[new]
    fn new(domain: PyRef<'_, PyResourceDomain>) -> PyResult<Self> {
        Ok(Self {
            #[cfg(feature = "diagnostic-barrier")]
            gate: Mutex::new(None),
            owner: Arc::new(RasterWireOwner::new(domain.inner.clone()).map_err(raster_error)?),
            closed: Arc::new(AtomicBool::new(false)),
        })
    }

    fn _publication(&self) -> PyResult<PyRasterPublication> {
        Ok(PyRasterPublication {
            inner: Arc::new(PublicationInner {
                owner: self.owner()?,
                closed: self.closed.clone(),
                state: Mutex::new(PublicationState::Unused),
            }),
        })
    }

    #[cfg(feature = "diagnostic-barrier")]
    fn _install_diagnostic_gate(&self, gate: PyRef<'_, PyDiagnosticGate>) -> PyResult<()> {
        let mut slot = self.gate.lock().unwrap();
        if slot.is_some() {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "Diagnostic gate already installed",
            ));
        }
        *slot = Some(gate.inner.clone());
        Ok(())
    }

    #[pyo3(signature = (data, token=None))]
    fn command<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let owner = self.owner()?;
        let token = token.map(|v| v.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        let result = py.detach(|| owner.command(input, Some(&token)));
        self.check_open()?;
        let result = result.map_err(raster_error)?;
        match PyBytes::new_with(py, result.len(), |destination| {
            destination.copy_from_slice(&result);
            Ok(())
        }) {
            Ok(reply) => Ok(reply),
            Err(error) => {
                let _ = py.detach(|| owner.retire_unpublished_reply(&result));
                Err(error)
            }
        }
    }

    #[pyo3(signature = (width, height, data, token=None))]
    fn ingest_rgba<'py>(
        &self,
        py: Python<'py>,
        width: &Bound<'_, PyAny>,
        height: &Bound<'_, PyAny>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyString>> {
        let width = dimension(width, "width")?;
        let height = dimension(height, "height")?;
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let owner = self.owner()?;
        let token = token.map(|v| v.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        #[cfg(feature = "diagnostic-barrier")]
        let gate = self.gate.lock().unwrap().take();
        let outcome = py.detach(|| {
            let result = owner.ingest_rgba(width, height, input, Some(&token));
            #[cfg(feature = "diagnostic-barrier")]
            if result.is_ok() {
                if let Some(gate) = gate {
                    if let Err(error) = gate.after_native_success() {
                        owner.close();
                        return Err(error.to_string());
                    }
                }
            }
            result
        });
        self.check_open()?;
        let handle = outcome.map_err(raster_error)?;
        match PyString::from_bytes(py, handle.as_bytes()) {
            Ok(reply) => Ok(reply),
            Err(error) => {
                let _ = py.detach(|| owner.retire_unpublished_handle(&handle));
                Err(error)
            }
        }
    }

    #[pyo3(signature = (data, token=None))]
    fn ingest_png<'py>(
        &self,
        py: Python<'py>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let owner = self.owner()?;
        let token = token.map(|value| value.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        let outcome = py.detach(|| owner.ingest_png(input, Some(&token)));
        self.check_open()?;
        let reply = outcome.map_err(raster_error)?;
        match PyBytes::new_with(py, reply.len(), |destination| {
            destination.copy_from_slice(&reply);
            Ok(())
        }) {
            Ok(value) => Ok(value),
            Err(error) => {
                let _ = py.detach(|| owner.retire_unpublished_reply(&reply));
                Err(error)
            }
        }
    }

    #[pyo3(signature = (width, height, data, token=None))]
    fn ingest_alpha<'py>(
        &self,
        py: Python<'py>,
        width: &Bound<'_, PyAny>,
        height: &Bound<'_, PyAny>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let width = dimension(width, "width")?;
        let height = dimension(height, "height")?;
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let owner = self.owner()?;
        let token = token.map(|value| value.inner.clone()).unwrap_or_default();
        let input = data.as_bytes();
        let outcome = py.detach(|| owner.ingest_alpha(width, height, input, Some(&token)));
        self.check_open()?;
        let reply = outcome.map_err(raster_error)?;
        match PyBytes::new_with(py, reply.len(), |destination| {
            destination.copy_from_slice(&reply);
            Ok(())
        }) {
            Ok(value) => Ok(value),
            Err(error) => {
                let _ = py.detach(|| owner.retire_unpublished_reply(&reply));
                Err(error)
            }
        }
    }

    /// Internal provisional-reply cleanup, independent of Python JSON parsing.
    fn _retire_unpublished_reply(&self, py: Python<'_>, data: &Bound<'_, PyBytes>) -> PyResult<()> {
        if !data.is_exact_instance_of::<PyBytes>() {
            return Err(PyTypeError::new_err("data requires exact bytes"));
        }
        let owner = self.owner.clone();
        let input = data.as_bytes();
        let result = py.detach(|| owner.retire_unpublished_reply(input));
        if self.closed.load(Ordering::Acquire) {
            // Close drains the table itself, including any unpublished source.
            Ok(())
        } else {
            result.map_err(raster_error)
        }
    }

    fn read<'py>(
        &self,
        py: Python<'py>,
        handle: &Bound<'_, PyString>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if !handle.is_exact_instance_of::<PyString>() {
            return Err(PyTypeError::new_err("handle requires an exact string"));
        }
        let owner = self.owner()?;
        let handle = handle.to_str()?;
        let view = py.detach(|| owner.view(handle));
        self.check_open()?;
        let view = view.map_err(raster_error)?;
        // This is an independent Python-owned copy, outside the Rust lease.
        PyBytes::new_with(py, view.bytes().len(), |destination| {
            destination.copy_from_slice(view.bytes());
            Ok(())
        })
    }

    fn close(&self, py: Python<'_>) {
        self.closed.store(true, Ordering::Release);
        let owner = self.owner.clone();
        py.detach(|| owner.close());
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyResult<PyRef<'_, Self>> {
        slf.owner()?;
        Ok(slf)
    }

    fn __exit__(
        &self,
        py: Python<'_>,
        _ty: &Bound<'_, PyAny>,
        _value: &Bound<'_, PyAny>,
        _traceback: &Bound<'_, PyAny>,
    ) {
        self.close(py);
    }
}
