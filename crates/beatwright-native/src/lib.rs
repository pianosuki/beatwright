//! Experimental owner for the shared Rust evaluator on standard-GIL Python.
mod image_bounds;
mod motion;
mod projection;
mod raster;
mod storyboard;
use beatwright_evaluator::{
    CancellationToken, DecodeLimitsV1, EvaluationError, OwnedKind, OwnedRegistry, ResourceDomain,
    ResourceLimitsV1, ResourceSnapshotV1, SamplerLimits, DECODE_PROFILE_V1,
    RESOURCE_DOMAIN_PROFILE_V1,
};
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyDict, PyInt, PyModule, PyString, PyTuple};
use std::sync::atomic::{AtomicBool, Ordering};
#[cfg(feature = "diagnostic-barrier")]
use std::sync::Condvar;
use std::sync::{Arc, Mutex, Weak};
#[cfg(feature = "diagnostic-barrier")]
use std::time::Duration;

create_exception!(native, RequestError, PyException);
create_exception!(native, CancelledError, PyException);
create_exception!(native, InvalidHandleError, PyException);
create_exception!(native, ClosedError, PyException);

fn request(error: impl ToString) -> PyErr {
    RequestError::new_err(error.to_string())
}
fn evaluation(error: EvaluationError) -> PyErr {
    match error {
        EvaluationError::Cancelled => CancelledError::new_err("Evaluation cancelled"),
        EvaluationError::Request(message) => request(message),
    }
}

fn json_string_bytes(value: &str) -> usize {
    2 + value
        .chars()
        .map(|ch| match ch {
            '"' | '\\' | '\n' | '\r' | '\t' | '\u{0008}' | '\u{000c}' => 2,
            '\u{0000}'..='\u{001f}' => 6,
            _ => ch.len_utf8(),
        })
        .sum::<usize>()
}

fn exact_positive(value: &Bound<'_, PyAny>, name: &str) -> PyResult<usize> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!(
            "{name} requires an exact integer"
        )));
    }
    let number = value.extract::<usize>()?;
    if number == 0 {
        return Err(PyValueError::new_err(format!("{name} must be positive")));
    }
    Ok(number)
}

fn exact_positive_u64(value: &Bound<'_, PyAny>, name: &str) -> PyResult<u64> {
    if !value.is_exact_instance_of::<PyInt>() {
        return Err(PyTypeError::new_err(format!(
            "{name} requires an exact integer"
        )));
    }
    let number = value.extract::<u64>()?;
    if number == 0 {
        return Err(PyValueError::new_err(format!("{name} must be positive")));
    }
    Ok(number)
}

#[pyclass(module = "beatwright_engine.native", name = "ResourceDomain")]
struct PyResourceDomain {
    inner: ResourceDomain,
    decode: Option<DecodeLimitsV1>,
    sampler: Option<SamplerLimits>,
}

fn vector(py: Python<'_>, fields: [(&str, usize); 5]) -> PyResult<Py<PyDict>> {
    let dict = PyDict::new(py);
    for (name, value) in fields {
        dict.set_item(name, value)?;
    }
    Ok(dict.unbind())
}

fn snapshot(py: Python<'_>, value: ResourceSnapshotV1) -> PyResult<Py<PyDict>> {
    let result = PyDict::new(py);
    result.set_item("profile", value.profile)?;
    result.set_item(
        "limits",
        vector(
            py,
            [
                ("plans", value.limits.plans),
                ("selections", value.limits.selections),
                ("results", value.limits.results),
                ("active_calls", value.limits.active_calls),
                ("plan_wire_bytes", value.limits.plan_wire_bytes),
            ],
        )?,
    )?;
    result.set_item(
        "in_use",
        vector(
            py,
            [
                ("plans", value.in_use.plans),
                ("selections", value.in_use.selections),
                ("results", value.in_use.results),
                ("active_calls", value.in_use.active_calls),
                ("plan_wire_bytes", value.in_use.plan_wire_bytes),
            ],
        )?,
    )?;
    Ok(result.unbind())
}

#[pymethods]
impl PyResourceDomain {
    #[new]
    #[pyo3(signature = (plans, selections, results, active_calls, plan_wire_bytes, *, decoded_values=None, decoded_text_bytes=None, sampler_bytes=None, sampler_work=None))]
    fn new(
        plans: &Bound<'_, PyAny>,
        selections: &Bound<'_, PyAny>,
        results: &Bound<'_, PyAny>,
        active_calls: &Bound<'_, PyAny>,
        plan_wire_bytes: &Bound<'_, PyAny>,
        decoded_values: Option<&Bound<'_, PyAny>>,
        decoded_text_bytes: Option<&Bound<'_, PyAny>>,
        sampler_bytes: Option<&Bound<'_, PyAny>>,
        sampler_work: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        let limits = ResourceLimitsV1 {
            plans: exact_positive(plans, "plans")?,
            selections: exact_positive(selections, "selections")?,
            results: exact_positive(results, "results")?,
            active_calls: exact_positive(active_calls, "active_calls")?,
            plan_wire_bytes: exact_positive(plan_wire_bytes, "plan_wire_bytes")?,
        };
        let decode = match (decoded_values, decoded_text_bytes) {
            (None, None) => None,
            (Some(values), Some(text_bytes)) => Some(DecodeLimitsV1 {
                values: exact_positive(values, "decoded_values")?,
                text_bytes: exact_positive(text_bytes, "decoded_text_bytes")?,
            }),
            _ => {
                return Err(PyValueError::new_err(
                    "decoded_values and decoded_text_bytes must be provided together",
                ))
            }
        };
        let sampler = match (sampler_bytes, sampler_work) {
            (None, None) => None,
            (Some(bytes), Some(work)) => Some(SamplerLimits {
                bytes: exact_positive_u64(bytes, "sampler_bytes")?,
                work: exact_positive_u64(work, "sampler_work")?,
            }),
            _ => {
                return Err(PyValueError::new_err(
                    "sampler_bytes and sampler_work must be provided together",
                ))
            }
        };
        let inner = match (decode, sampler) {
            (None, None) => ResourceDomain::new(limits),
            (Some(decode), None) => ResourceDomain::with_decode_limits(limits, decode),
            (None, Some(sampler)) => ResourceDomain::with_sampler_limits(limits, sampler),
            (Some(decode), Some(sampler)) => {
                ResourceDomain::with_decode_and_sampler_limits(limits, decode, sampler)
            }
        }
        .map_err(PyValueError::new_err)?;
        Ok(Self {
            inner,
            decode,
            sampler,
        })
    }

    fn snapshot(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        snapshot(py, self.inner.snapshot())
    }

    fn sampler_policy(&self, py: Python<'_>) -> PyResult<Option<Py<PyDict>>> {
        let Some(sampler) = self.sampler else {
            return Ok(None);
        };
        let result = PyDict::new(py);
        result.set_item("bytes", sampler.bytes)?;
        result.set_item("work", sampler.work)?;
        Ok(Some(result.unbind()))
    }

    fn sampler_snapshot(&self, py: Python<'_>) -> PyResult<Option<Py<PyDict>>> {
        let Some(usage) = self.inner.sampler_snapshot() else {
            return Ok(None);
        };
        let result = PyDict::new(py);
        result.set_item("bytes", usage.bytes)?;
        result.set_item("work", usage.work)?;
        Ok(Some(result.unbind()))
    }

    fn decode_policy(&self, py: Python<'_>) -> PyResult<Option<Py<PyDict>>> {
        let Some(decode) = self.decode else {
            return Ok(None);
        };
        let result = PyDict::new(py);
        result.set_item("profile", DECODE_PROFILE_V1)?;
        result.set_item("values", decode.values)?;
        result.set_item("text_bytes", decode.text_bytes)?;
        Ok(Some(result.unbind()))
    }
}

#[pyclass(module = "beatwright_engine.native", name = "CancellationToken")]
struct PyCancellationToken {
    inner: CancellationToken,
}

#[pymethods]
impl PyCancellationToken {
    #[new]
    fn new() -> Self {
        Self {
            inner: CancellationToken::new(),
        }
    }
    fn cancel(&self) {
        self.inner.cancel();
    }
    fn is_cancelled(&self) -> bool {
        self.inner.is_cancelled()
    }
}

struct OwnerState {
    registry: Mutex<Option<Arc<OwnedRegistry>>>,
    #[cfg(feature = "diagnostic-barrier")]
    gate: Mutex<Option<Arc<GateInner>>>,
}

#[cfg(feature = "diagnostic-barrier")]
struct GateInner {
    state: Mutex<(bool, bool)>,
    changed: Condvar,
}

#[cfg(feature = "diagnostic-barrier")]
impl GateInner {
    fn after_native_success(&self) -> Result<(), EvaluationError> {
        let mut state = self.state.lock().unwrap();
        state.0 = true;
        self.changed.notify_all();
        let (state, _) = self
            .changed
            .wait_timeout_while(state, Duration::from_secs(10), |state| !state.1)
            .unwrap();
        if state.1 {
            Ok(())
        } else {
            Err(EvaluationError::Request(
                "Diagnostic publication barrier timed out".into(),
            ))
        }
    }
}

#[cfg(feature = "diagnostic-barrier")]
#[pyclass(module = "beatwright_engine.native", name = "DiagnosticGate")]
struct PyDiagnosticGate {
    inner: Arc<GateInner>,
}

#[cfg(feature = "diagnostic-barrier")]
#[pymethods]
impl PyDiagnosticGate {
    #[new]
    fn new() -> Self {
        Self {
            inner: Arc::new(GateInner {
                state: Mutex::new((false, false)),
                changed: Condvar::new(),
            }),
        }
    }
    fn wait_reached(&self, py: Python<'_>) -> bool {
        py.detach(|| {
            let state = self.inner.state.lock().unwrap();
            let (state, _) = self
                .inner
                .changed
                .wait_timeout_while(state, Duration::from_secs(10), |state| !state.0)
                .unwrap();
            state.0
        })
    }
    fn release(&self) {
        let mut state = self.inner.state.lock().unwrap();
        state.1 = true;
        self.inner.changed.notify_all();
    }
}

struct HandleCore {
    owner: Weak<OwnerState>,
    id: String,
    kind: OwnedKind,
    alive: AtomicBool,
}

impl Drop for HandleCore {
    fn drop(&mut self) {
        if !self.alive.swap(false, Ordering::AcqRel) {
            return;
        }
        if let Some(owner) = self.owner.upgrade() {
            let registry = owner.registry.lock().unwrap().clone();
            if let Some(registry) = registry {
                let _ = registry.drop_handle(&self.id, self.kind);
            }
        }
    }
}

#[pyclass(module = "beatwright_engine.native", name = "PlanHandle")]
struct PlanHandle {
    core: HandleCore,
}
#[pyclass(module = "beatwright_engine.native", name = "SelectionHandle")]
struct SelectionHandle {
    core: HandleCore,
}
#[pyclass(module = "beatwright_engine.native", name = "ResultHandle")]
struct ResultHandle {
    core: HandleCore,
}

#[pyclass(module = "beatwright_engine.native", name = "Evaluator")]
struct PyEvaluator {
    owner: Arc<OwnerState>,
}

impl Drop for PyEvaluator {
    fn drop(&mut self) {
        self.owner.registry.lock().unwrap().take();
    }
}

impl PyEvaluator {
    fn registry(&self) -> PyResult<Arc<OwnedRegistry>> {
        self.owner
            .registry
            .lock()
            .unwrap()
            .clone()
            .ok_or_else(|| ClosedError::new_err("Evaluator is closed"))
    }

    fn checked(&self, handle: &HandleCore, kind: OwnedKind) -> PyResult<Arc<OwnedRegistry>> {
        if !handle.owner.ptr_eq(&Arc::downgrade(&self.owner))
            || handle.kind != kind
            || !handle.alive.load(Ordering::Acquire)
        {
            return Err(InvalidHandleError::new_err(
                "Foreign, wrong-kind or stale handle",
            ));
        }
        self.registry()
    }

    fn published(
        &self,
        registry: &Arc<OwnedRegistry>,
        id: String,
        kind: OwnedKind,
    ) -> PyResult<HandleCore> {
        let open = self.owner.registry.lock().unwrap();
        if open
            .as_ref()
            .is_none_or(|current| !Arc::ptr_eq(current, registry))
        {
            drop(open);
            let _ = registry.drop_handle(&id, kind);
            return Err(ClosedError::new_err("Evaluator closed during native call"));
        }
        Ok(HandleCore {
            owner: Arc::downgrade(&self.owner),
            id,
            kind,
            alive: AtomicBool::new(true),
        })
    }

    fn token(token: Option<PyRef<'_, PyCancellationToken>>) -> CancellationToken {
        token.map(|value| value.inner.clone()).unwrap_or_default()
    }

    #[cfg(feature = "diagnostic-barrier")]
    fn take_gate(&self) -> Option<Arc<GateInner>> {
        self.owner.gate.lock().unwrap().take()
    }
}

#[pymethods]
impl PyEvaluator {
    #[new]
    fn new(domain: PyRef<'_, PyResourceDomain>) -> PyResult<Self> {
        let registry = OwnedRegistry::in_domain(domain.inner.clone()).map_err(request)?;
        Ok(Self {
            owner: Arc::new(OwnerState {
                registry: Mutex::new(Some(Arc::new(registry))),
                #[cfg(feature = "diagnostic-barrier")]
                gate: Mutex::new(None),
            }),
        })
    }

    #[cfg(feature = "diagnostic-barrier")]
    fn _install_diagnostic_gate(&self, gate: PyRef<'_, PyDiagnosticGate>) -> PyResult<()> {
        let mut slot = self.owner.gate.lock().unwrap();
        if slot.is_some() {
            return Err(PyValueError::new_err("Diagnostic gate already installed"));
        }
        *slot = Some(gate.inner.clone());
        Ok(())
    }

    #[pyo3(signature = (data, token=None))]
    fn load(
        &self,
        py: Python<'_>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<PlanHandle> {
        let registry = self.registry()?;
        let token = Self::token(token);
        // Bound<PyBytes> keeps immutable storage alive while the GIL is detached.
        let input = data.as_bytes();
        #[cfg(feature = "diagnostic-barrier")]
        let gate = self.take_gate();
        let id = py
            .detach(|| {
                let id = registry.load_with_token(input, &token)?;
                #[cfg(feature = "diagnostic-barrier")]
                if let Some(gate) = gate {
                    if let Err(error) = gate.after_native_success() {
                        let _ = registry.drop_handle(&id, OwnedKind::Plan);
                        return Err(error);
                    }
                }
                Ok(id)
            })
            .map_err(evaluation)?;
        Ok(PlanHandle {
            core: self.published(&registry, id, OwnedKind::Plan)?,
        })
    }

    #[pyo3(signature = (plan, outputs, token=None))]
    fn select(
        &self,
        py: Python<'_>,
        plan: PyRef<'_, PlanHandle>,
        outputs: &Bound<'_, PyTuple>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<SelectionHandle> {
        let registry = self.checked(&plan.core, OwnedKind::Plan)?;
        if !outputs.is_exact_instance_of::<PyTuple>() || outputs.len() > 10_000 {
            return Err(PyTypeError::new_err(
                "outputs requires an exact tuple of at most 10000 strings",
            ));
        }
        let mut upper_bound = 128usize;
        for item in outputs.iter() {
            if !item.is_exact_instance_of::<PyString>() {
                return Err(PyTypeError::new_err("outputs requires exact strings"));
            }
            let string = item.cast::<PyString>()?;
            if string.code_point_len()? > 4096 {
                return Err(request("Output ID exceeds 4096 code points"));
            }
            let text = string.to_str()?;
            if text.len() > 4096 {
                return Err(request("Output ID exceeds 4096 UTF-8 bytes"));
            }
            upper_bound = upper_bound
                .checked_add(json_string_bytes(text) + 1)
                .filter(|size| *size <= 8 * 1024 * 1024)
                .ok_or_else(|| request("Output selection exceeds 8 MiB control bound"))?;
        }
        let mut selected_outputs = Vec::with_capacity(outputs.len());
        for item in outputs.iter() {
            selected_outputs.push(item.cast::<PyString>()?.to_str()?.to_owned());
        }
        let id = plan.core.id.clone();
        drop(plan);
        let token = Self::token(token);
        let call_registry = registry.clone();
        let selected = py
            .detach(move || call_registry.select_with_token(&id, &selected_outputs, &token))
            .map_err(evaluation)?;
        Ok(SelectionHandle {
            core: self.published(&registry, selected, OwnedKind::Selection)?,
        })
    }

    #[pyo3(signature = (selection, data, token=None))]
    fn evaluate(
        &self,
        py: Python<'_>,
        selection: PyRef<'_, SelectionHandle>,
        data: &Bound<'_, PyBytes>,
        token: Option<PyRef<'_, PyCancellationToken>>,
    ) -> PyResult<ResultHandle> {
        let registry = self.checked(&selection.core, OwnedKind::Selection)?;
        let id = selection.core.id.clone();
        drop(selection);
        let token = Self::token(token);
        let input = data.as_bytes();
        #[cfg(feature = "diagnostic-barrier")]
        let gate = self.take_gate();
        let result = py
            .detach(|| {
                let result = registry.evaluate(&id, input, &token)?;
                #[cfg(feature = "diagnostic-barrier")]
                if let Some(gate) = gate {
                    if let Err(error) = gate.after_native_success() {
                        let _ = registry.drop_handle(&result, OwnedKind::Result);
                        return Err(error);
                    }
                }
                Ok(result)
            })
            .map_err(evaluation)?;
        Ok(ResultHandle {
            core: self.published(&registry, result, OwnedKind::Result)?,
        })
    }

    fn read<'py>(
        &self,
        py: Python<'py>,
        result: PyRef<'_, ResultHandle>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let registry = self.checked(&result.core, OwnedKind::Result)?;
        let id = result.core.id.clone();
        drop(result);
        let data = py
            .detach(move || registry.read_result(&id))
            .map_err(request)?;
        PyBytes::new_with(py, data.len(), |destination| {
            destination.copy_from_slice(&data);
            Ok(())
        })
    }

    fn drop(&self, handle: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Ok(handle) = handle.extract::<PyRef<'_, PlanHandle>>() {
            return self.drop_core(&handle.core);
        }
        if let Ok(handle) = handle.extract::<PyRef<'_, SelectionHandle>>() {
            return self.drop_core(&handle.core);
        }
        if let Ok(handle) = handle.extract::<PyRef<'_, ResultHandle>>() {
            return self.drop_core(&handle.core);
        }
        Err(PyTypeError::new_err("Expected an evaluator handle"))
    }

    fn close(&self) {
        self.owner.registry.lock().unwrap().take();
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }
    fn __exit__(
        &self,
        _error_type: Option<&Bound<'_, PyAny>>,
        _error: Option<&Bound<'_, PyAny>>,
        _traceback: Option<&Bound<'_, PyAny>>,
    ) {
        self.close();
    }
}

impl PyEvaluator {
    fn drop_core(&self, handle: &HandleCore) -> PyResult<()> {
        let registry = self.checked(handle, handle.kind)?;
        if handle
            .alive
            .compare_exchange(true, false, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return Err(InvalidHandleError::new_err("Stale handle"));
        }
        registry
            .drop_handle(&handle.id, handle.kind)
            .map_err(|_| InvalidHandleError::new_err("Stale handle"))?;
        Ok(())
    }
}

#[pyfunction]
fn identity(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let result = PyDict::new(py);
    result.set_item("provider", "beatwright.native_provider_experimental_v1")?;
    result.set_item("resource_domain", RESOURCE_DOMAIN_PROFILE_V1)?;
    result.set_item("decode", DECODE_PROFILE_V1)?;
    result.set_item("fixture", "beatwright.exact_fixture_v1")?;
    result.set_item("result", "beatwright.exact_result_v1")?;
    result.set_item("diagnostic_barrier", cfg!(feature = "diagnostic-barrier"))?;
    Ok(result.unbind())
}

#[pyfunction]
fn _diagnostic_image_sample(
    py: Python<'_>,
    descriptor: &[u8],
    source: &[u8],
) -> PyResult<Py<PyBytes>> {
    let output = beatwright_evaluator::diagnostic_image_sample(descriptor, source)
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &output).unbind())
}

#[pyfunction]
fn _diagnostic_ordered_composition(
    py: Python<'_>,
    descriptor: &[u8],
    source: &[u8],
) -> PyResult<Py<PyBytes>> {
    let output = beatwright_evaluator::ordered_diagnostic(descriptor, source)
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &output).unbind())
}

type Levels = (u8, u8, Option<(f64, f64)>, usize);
type Triple = (f64, f64, f64);
type Highlight = (Triple, f64, f64, Option<Triple>);
type Effects = (Option<(u8, f64)>, Option<Triple>, Option<Highlight>, bool);

#[pyfunction]
#[pyo3(signature = (packet, canvas, width, work, token=None, panorama=None, exposure=None, effects=None, rgb=false))]
#[allow(clippy::too_many_arguments)]
fn _paint_paths(
    py: Python<'_>,
    packet: &[u8],
    canvas: (usize, usize),
    width: usize,
    work: usize,
    token: Option<PyRef<'_, PyCancellationToken>>,
    panorama: Option<(usize, usize, &[u8])>,
    exposure: Option<Levels>,
    effects: Option<Effects>,
    rgb: bool,
) -> PyResult<Py<PyBytes>> {
    let cancel = token.map(|t| t.inner.clone()).unwrap_or_default();
    use beatwright_evaluator::path_paint::{render_with, Exposure, Output, Panorama, Tint};
    let texture = panorama.map(|(width, height, pixels)| Panorama {
        width,
        height,
        pixels,
    });
    let mut levels = exposure
        .map(|(dark, light, wipe, block)| Exposure {
            dark,
            light,
            wipe,
            block,
            ..Exposure::default()
        })
        .unwrap_or_default();
    if let Some((fade, cross_glow, tint, video)) = effects {
        levels.fade = fade;
        levels.cross_glow = cross_glow;
        levels.tint = tint.map(|(yuv, opacity, gain, ring)| Tint {
            yuv,
            opacity,
            gain,
            ring,
        });
        if video {
            levels.output = Output::Yuv420p;
        }
    }
    if rgb {
        levels.output = Output::Rgb24;
    }
    let pixels = py
        .detach(|| render_with(packet, canvas, width, work, &cancel, texture, levels))
        .map_err(|err| match err {
            EvaluationError::Request(message) => PyValueError::new_err(message),
            EvaluationError::Cancelled => CancelledError::new_err("Path rendering cancelled"),
        })?;
    Ok(PyBytes::new(py, &pixels).unbind())
}

#[pymodule]
fn native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.gil_used(true)?;
    module.add_class::<PyResourceDomain>()?;
    module.add_class::<PyCancellationToken>()?;
    module.add_class::<PyEvaluator>()?;
    module.add_class::<raster::PyRasterOwner>()?;
    module.add_class::<raster::PyRasterPublication>()?;
    module.add_class::<PlanHandle>()?;
    module.add_class::<SelectionHandle>()?;
    module.add_class::<ResultHandle>()?;
    module.add_function(wrap_pyfunction!(identity, module)?)?;
    module.add_function(wrap_pyfunction!(image_bounds::_image_bounds, module)?)?;
    module.add_function(wrap_pyfunction!(_paint_paths, module)?)?;
    module.add_function(wrap_pyfunction!(projection::_project_edges, module)?)?;
    module.add_function(wrap_pyfunction!(projection::wire::_project_wire, module)?)?;
    module.add_function(wrap_pyfunction!(projection::_project_strokes, module)?)?;
    module.add_function(wrap_pyfunction!(projection::beams::_project_beams, module)?)?;
    module.add_function(wrap_pyfunction!(projection::_world_segments, module)?)?;
    module.add_function(wrap_pyfunction!(motion::_fit_motion, module)?)?;
    module.add_function(wrap_pyfunction!(motion::visits::_summarize_visit, module)?)?;
    module.add_function(wrap_pyfunction!(motion::visits::_fit_visit, module)?)?;
    module.add_class::<motion::visits::collect::VisitCollector>()?;
    module.add_function(wrap_pyfunction!(motion::_motion_deviates, module)?)?;
    module.add_function(wrap_pyfunction!(storyboard::_reduce_storyboard, module)?)?;
    module.add_function(wrap_pyfunction!(storyboard::_profile_storyboard, module)?)?;
    module.add_function(wrap_pyfunction!(
        storyboard::_estimate_storyboard_save,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(storyboard::_sample_storyboard, module)?)?;
    module.add_class::<storyboard::Atlas>()?;
    module.add_function(wrap_pyfunction!(
        storyboard::_compare_storyboard_save,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(_diagnostic_image_sample, module)?)?;
    module.add_function(wrap_pyfunction!(_diagnostic_ordered_composition, module)?)?;
    #[cfg(feature = "diagnostic-barrier")]
    module.add_class::<PyDiagnosticGate>()?;
    module.add("RequestError", module.py().get_type::<RequestError>())?;
    module.add("CancelledError", module.py().get_type::<CancelledError>())?;
    module.add(
        "InvalidHandleError",
        module.py().get_type::<InvalidHandleError>(),
    )?;
    module.add("ClosedError", module.py().get_type::<ClosedError>())?;
    Ok(())
}
