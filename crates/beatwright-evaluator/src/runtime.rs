use crate::author::{validate, validate_with_budget, ClockPreparation};
use crate::wire::{
    framing, framing_batch, framing_plan_with_token, strict_json, strict_json_with_budget,
    text_budget, text_budget_with_token,
};
use crate::*;
use num_traits::ToPrimitive;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

/// A one-way signal that may be set from another thread while an evaluation runs.
#[derive(Clone, Default)]
pub struct CancellationToken {
    flag: Arc<AtomicBool>,
    #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
    host_poll: bool,
    #[cfg(test)]
    poll_hook: Arc<std::sync::Mutex<Option<PollHook>>>,
}
/// Stable preparation checkpoints shared by native callers and the owned Wasm import.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PreparationPhase {
    Decode,
    DerivedValidation,
    AuthorValidation,
    ClockAndIndex,
    Selection,
}
impl PreparationPhase {
    pub const fn import_code(self) -> i32 {
        match self {
            Self::Decode => -2,
            Self::DerivedValidation => -3,
            Self::AuthorValidation => -4,
            Self::ClockAndIndex => -5,
            Self::Selection => -6,
        }
    }
}
#[cfg(test)]
struct PollHook {
    boundary: TestBoundary,
    remaining: usize,
    reached: std::sync::mpsc::Sender<usize>,
    resume: std::sync::mpsc::Receiver<()>,
}
#[cfg(test)]
#[derive(Clone, Copy)]
enum TestBoundary {
    BeforeQuery(usize),
    Preparation(PreparationPhase),
}
impl CancellationToken {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn cancel(&self) {
        self.flag.store(true, Ordering::Release);
    }
    pub fn is_cancelled(&self) -> bool {
        if self.flag.load(Ordering::Acquire) {
            return true;
        }
        #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
        if self.host_poll {
            return unsafe { bw_cancel_poll(-1) != 0 };
        }
        false
    }
    pub fn checkpoint(&self, phase: PreparationPhase) -> Result<(), EvaluationError> {
        #[cfg(not(any(test, all(target_arch = "wasm32", feature = "owned-bridge"))))]
        let _ = phase;
        #[cfg(test)]
        self.preparation_checkpoint(phase);
        if self.flag.load(Ordering::Acquire) {
            return Err(EvaluationError::Cancelled);
        }
        #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
        if self.host_poll && unsafe { bw_cancel_poll(phase.import_code()) != 0 } {
            return Err(EvaluationError::Cancelled);
        }
        Ok(())
    }
    #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
    fn is_cancelled_at(&self, query_index: usize) -> bool {
        self.flag.load(Ordering::Acquire)
            || (self.host_poll && unsafe { bw_cancel_poll(query_index as i32) != 0 })
    }
    #[cfg(not(all(target_arch = "wasm32", feature = "owned-bridge")))]
    fn is_cancelled_at(&self, _query_index: usize) -> bool {
        self.is_cancelled()
    }
    #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
    pub(crate) fn with_host_poll() -> Self {
        Self {
            host_poll: true,
            ..Self::new()
        }
    }
    #[cfg(test)]
    fn preparation_checkpoint(&self, phase: PreparationPhase) {
        let hook = {
            let mut slot = self.poll_hook.lock().unwrap();
            match slot.as_mut() {
                Some(h) if matches!(h.boundary, TestBoundary::Preparation(p) if p == phase) => {
                    if h.remaining == 0 {
                        slot.take()
                    } else {
                        h.remaining -= 1;
                        None
                    }
                }
                _ => None,
            }
        };
        if let Some(hook) = hook {
            hook.reached.send(0).unwrap();
            hook.resume
                .recv_timeout(std::time::Duration::from_secs(5))
                .unwrap();
        }
    }
    #[cfg(test)]
    fn before_query(&self, query_index: usize) {
        let hook = {
            let mut slot = self.poll_hook.lock().unwrap();
            if slot.as_ref().is_some_and(
                |h| matches!(h.boundary, TestBoundary::BeforeQuery(i) if i == query_index),
            ) {
                slot.take()
            } else {
                None
            }
        };
        if let Some(hook) = hook {
            hook.reached.send(query_index).unwrap();
            hook.resume
                .recv_timeout(std::time::Duration::from_secs(5))
                .unwrap();
        }
    }
}

#[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
#[link(wasm_import_module = "env")]
extern "C" {
    fn bw_cancel_poll(query_index: i32) -> i32;
}

#[derive(Debug, PartialEq, Eq)]
pub enum EvaluationError {
    Request(String),
    Cancelled,
}
impl std::fmt::Display for EvaluationError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Request(e) => f.write_str(e),
            Self::Cancelled => f.write_str("cancelled"),
        }
    }
}
impl std::error::Error for EvaluationError {}
impl From<String> for EvaluationError {
    fn from(value: String) -> Self {
        Self::Request(value)
    }
}

struct PreparedInner {
    plan: Plan,
    runtime: Runtime,
    plan_sha256: String,
    binding_index: HashMap<String, usize>,
    placement_index: HashMap<String, usize>,
    local_view_index: HashMap<String, usize>,
    domains: HashMap<String, String>,
}
impl PreparedInner {
    fn new(plan: Plan, runtime: Runtime, plan_sha256: String) -> Result<Self, String> {
        Self::new_with_token(plan, runtime, plan_sha256, &CancellationToken::new())
            .map_err(|e| e.to_string())
    }
    fn new_with_token(
        plan: Plan,
        runtime: Runtime,
        plan_sha256: String,
        token: &CancellationToken,
    ) -> Result<Self, EvaluationError> {
        let mut binding_index = HashMap::new();
        for (i, x) in plan.bindings.iter().enumerate() {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            binding_index.insert(x.id.clone(), i);
        }
        let mut placement_index = HashMap::new();
        for (i, x) in plan.clocks.iter().enumerate() {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            placement_index.insert(x.id.clone(), i);
        }
        let mut local_view_index = HashMap::new();
        for (i, x) in plan.local_clocks.iter().enumerate() {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            local_view_index.insert(x.id.clone(), i);
        }
        let mut domains = HashMap::new();
        for x in &plan.domains {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            domains.insert(x.id.clone(), x.unit.clone());
        }
        Ok(Self {
            plan,
            runtime,
            plan_sha256,
            binding_index,
            placement_index,
            local_view_index,
            domains,
        })
    }
}

/// Validated author and derived records, plus reusable curve and clock indexes.
#[derive(Clone)]
pub struct PreparedPlan(Arc<PreparedInner>);
impl PreparedPlan {
    pub fn from_json(bytes: &[u8]) -> Result<Self, String> {
        Self::from_json_with_token(bytes, &CancellationToken::new()).map_err(|e| e.to_string())
    }
    pub fn from_json_with_token(
        bytes: &[u8],
        token: &CancellationToken,
    ) -> Result<Self, EvaluationError> {
        Self::from_json_with_decode_limits(bytes, token, None)
    }
    pub(crate) fn from_json_with_decode_limits(
        bytes: &[u8],
        token: &CancellationToken,
        limits: Option<DecodeLimitsV1>,
    ) -> Result<Self, EvaluationError> {
        let budget = limits.map(crate::decode::DecodeBudget::new);
        token.checkpoint(PreparationPhase::Decode)?;
        let value = strict_json_with_budget(
            bytes,
            Some((token, PreparationPhase::Decode)),
            budget.as_ref(),
        )?;
        token.checkpoint(PreparationPhase::Decode)?;
        text_budget_with_token(&value, true, Some((token, PreparationPhase::Decode)))?;
        token.checkpoint(PreparationPhase::Decode)?;
        framing_plan_with_token(&value, Some((token, PreparationPhase::Decode)))?;
        token.checkpoint(PreparationPhase::Decode)?;
        let plan: Plan = serde_json::from_value(value).map_err(|e| format!("plan decode: {e}"))?;
        token.checkpoint(PreparationPhase::Decode)?;
        Self::from_validated_with_token(plan, bytes, token, budget.as_ref())
    }
    fn from_validated_with_token(
        plan: Plan,
        bytes: &[u8],
        token: &CancellationToken,
        budget: Option<&crate::decode::DecodeBudget>,
    ) -> Result<Self, EvaluationError> {
        let prepared = validate_with_budget(&plan, token, budget)?;
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        let runtime = Runtime::new_with_token(&plan, prepared, token)?;
        let result = Self(Arc::new(PreparedInner::new_with_token(
            plan,
            runtime,
            digest(bytes),
            token,
        )?));
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        Ok(result)
    }
    pub fn author_sha256(&self) -> &str {
        &self.0.plan.author_sha256
    }
    pub fn plan_sha256(&self) -> &str {
        &self.0.plan_sha256
    }
    pub fn select(&self, outputs: &[String]) -> Result<PreparedSelection, String> {
        self.select_with_token(outputs, &CancellationToken::new())
            .map_err(|e| e.to_string())
    }
    pub fn select_with_token(
        &self,
        outputs: &[String],
        token: &CancellationToken,
    ) -> Result<PreparedSelection, EvaluationError> {
        token.checkpoint(PreparationPhase::Selection)?;
        let plan = &self.0.plan;
        if outputs.len() > plan.policy.max_selected_outputs {
            return Err("resource_limit: batch dimensions".into());
        }
        unique(outputs.iter(), "selected output")?;
        let mut ids = HashMap::with_capacity(plan.instructions.len());
        for x in &plan.instructions {
            token.checkpoint(PreparationPhase::Selection)?;
            ids.insert(x.id.as_str(), x.slot);
        }
        let selected: Vec<usize> = outputs
            .iter()
            .map(|x| {
                token.checkpoint(PreparationPhase::Selection)?;
                ids.get(x.as_str())
                    .copied()
                    .ok_or_else(|| EvaluationError::Request(format!("unknown selected output {x}")))
            })
            .collect::<Result<_, _>>()?;
        let mut affected: Vec<Option<usize>> = vec![None; plan.instructions.len()];
        for (index, &slot) in selected.iter().enumerate() {
            affected[slot] = Some(index);
        }
        for i in (0..plan.instructions.len()).rev() {
            token.checkpoint(PreparationPhase::Selection)?;
            if let Some(root) = affected[i] {
                for op in &plan.instructions[i].operands {
                    affected[op.slot] = Some(affected[op.slot].map_or(root, |old| old.min(root)));
                }
            }
        }
        let mut active_slots = Vec::new();
        for (i, x) in affected.iter().enumerate() {
            token.checkpoint(PreparationPhase::Selection)?;
            if x.is_some() {
                active_slots.push(i);
            }
        }
        let result = PreparedSelection {
            inner: self.0.clone(),
            outputs: outputs.to_vec().into(),
            selected: selected.into(),
            affected: affected.into(),
            active_slots: active_slots.into(),
        };
        token.checkpoint(PreparationPhase::Selection)?;
        Ok(result)
    }
}

/// An ordered output set with its shared dependency closure and failure ownership.
#[derive(Clone)]
pub struct PreparedSelection {
    inner: Arc<PreparedInner>,
    outputs: Arc<[String]>,
    selected: Arc<[usize]>,
    affected: Arc<[Option<usize>]>,
    active_slots: Arc<[usize]>,
}
impl PreparedSelection {
    pub fn selected_count(&self) -> usize {
        self.selected.len()
    }
    pub fn active_instruction_count(&self) -> usize {
        self.active_slots.len()
    }
    pub fn outputs(&self) -> &[String] {
        &self.outputs
    }
    pub fn evaluate_batch_json(
        &self,
        bytes: &[u8],
        token: &CancellationToken,
    ) -> Result<Vec<u8>, EvaluationError> {
        self.evaluate_batch_json_with_decode_limits(bytes, token, None)
    }
    pub(crate) fn evaluate_batch_json_with_decode_limits(
        &self,
        bytes: &[u8],
        token: &CancellationToken,
        limits: Option<DecodeLimitsV1>,
    ) -> Result<Vec<u8>, EvaluationError> {
        if token.is_cancelled() {
            return Err(EvaluationError::Cancelled);
        }
        let budget = limits.map(crate::decode::DecodeBudget::new);
        let value = strict_json_with_budget(bytes, None, budget.as_ref())?;
        text_budget(&value, false)?;
        framing_batch(&value)?;
        let batch: Batch =
            serde_json::from_value(value).map_err(|e| format!("batch decode: {e}"))?;
        if batch.outputs.as_slice() != self.outputs.as_ref() {
            return Err(EvaluationError::Request(
                "batch outputs differ from prepared selection".into(),
            ));
        }
        self.evaluate_batch(&batch, token)
    }
}

#[cfg(test)]
mod prepared_cancellation_tests {
    use super::*;

    #[test]
    fn preparation_phases_cancel_without_publishing_and_allow_retry() {
        let bytes = include_bytes!("../tests/fixtures/plan.json");
        for phase in [
            PreparationPhase::Decode,
            PreparationPhase::DerivedValidation,
            PreparationPhase::AuthorValidation,
            PreparationPhase::ClockAndIndex,
        ] {
            let token = CancellationToken::new();
            let (reached_tx, reached_rx) = std::sync::mpsc::channel();
            let (resume_tx, resume_rx) = std::sync::mpsc::channel();
            *token.poll_hook.lock().unwrap() = Some(PollHook {
                boundary: TestBoundary::Preparation(phase),
                remaining: 1,
                reached: reached_tx,
                resume: resume_rx,
            });
            let worker_token = token.clone();
            let worker = std::thread::spawn(move || {
                PreparedPlan::from_json_with_token(bytes, &worker_token)
            });
            assert_eq!(
                reached_rx.recv_timeout(std::time::Duration::from_secs(5)),
                Ok(0)
            );
            token.cancel();
            resume_tx.send(()).unwrap();
            assert!(matches!(
                worker.join().unwrap(),
                Err(EvaluationError::Cancelled)
            ));
            assert!(PreparedPlan::from_json(bytes).is_ok());
        }
        let plan = PreparedPlan::from_json(bytes).unwrap();
        let batch: Json =
            serde_json::from_slice(include_bytes!("../tests/fixtures/batch.json")).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        let token = CancellationToken::new();
        let (reached_tx, reached_rx) = std::sync::mpsc::channel();
        let (resume_tx, resume_rx) = std::sync::mpsc::channel();
        *token.poll_hook.lock().unwrap() = Some(PollHook {
            boundary: TestBoundary::Preparation(PreparationPhase::Selection),
            remaining: 1,
            reached: reached_tx,
            resume: resume_rx,
        });
        let worker_token = token.clone();
        let worker_plan = plan.clone();
        let worker_outputs = outputs.clone();
        let worker = std::thread::spawn(move || {
            worker_plan.select_with_token(&worker_outputs, &worker_token)
        });
        assert_eq!(
            reached_rx.recv_timeout(std::time::Duration::from_secs(5)),
            Ok(0)
        );
        token.cancel();
        resume_tx.send(()).unwrap();
        assert!(matches!(
            worker.join().unwrap(),
            Err(EvaluationError::Cancelled)
        ));
        assert!(plan.select(&outputs).is_ok());
    }

    #[test]
    fn cancellation_delivered_from_another_thread_drops_entire_result() {
        let plan = PreparedPlan::from_json(include_bytes!("../tests/fixtures/plan.json")).unwrap();
        let batch_bytes = include_bytes!("../tests/fixtures/batch.json");
        let batch: Json = serde_json::from_slice(batch_bytes).unwrap();
        let outputs: Vec<String> = serde_json::from_value(batch["outputs"].clone()).unwrap();
        let selection = plan.select(&outputs).unwrap();
        let baseline = selection
            .evaluate_batch_json(batch_bytes, &CancellationToken::new())
            .unwrap();
        let token = CancellationToken::new();
        let (reached_tx, reached_rx) = std::sync::mpsc::channel();
        let (resume_tx, resume_rx) = std::sync::mpsc::channel();
        // Pause at the second query after the first success has been assembled.
        *token.poll_hook.lock().unwrap() = Some(PollHook {
            boundary: TestBoundary::BeforeQuery(1),
            remaining: 0,
            reached: reached_tx,
            resume: resume_rx,
        });
        let worker_token = token.clone();
        let worker_selection = selection.clone();
        let worker = std::thread::spawn(move || {
            worker_selection.evaluate_batch_json(batch_bytes, &worker_token)
        });
        assert_eq!(
            reached_rx.recv_timeout(std::time::Duration::from_secs(5)),
            Ok(1)
        );
        drop(plan);
        token.cancel();
        resume_tx.send(()).unwrap();
        assert_eq!(worker.join().unwrap(), Err(EvaluationError::Cancelled));
        assert_eq!(
            selection
                .evaluate_batch_json(batch_bytes, &CancellationToken::new())
                .unwrap(),
            baseline
        );
    }
}

impl From<&str> for EvaluationError {
    fn from(value: &str) -> Self {
        Self::Request(value.into())
    }
}

fn query_parts(q: &Query) -> Result<(R, Option<&str>, Option<&str>), String> {
    match q {
        Query::Global { time, side: s } => {
            if let Some(s) = s {
                side(s)?;
            }
            Ok((time.parse()?, s.as_deref(), None))
        }
        Query::Local {
            domain,
            unit,
            time,
            side: s,
        } => {
            if !matches!(unit.as_str(), "milliseconds" | "quarters") {
                return Err("invalid local query unit".into());
            }
            if domain.is_empty()
                || domain.chars().next().is_some_and(python_strip_space)
                || domain.chars().last().is_some_and(python_strip_space)
                || domain
                    .chars()
                    .any(|c| (c as u32) < 32 || (127..=159).contains(&(c as u32)))
            {
                return Err("invalid local domain identity".into());
            }
            if let Some(s) = s {
                side(s)?;
            }
            Ok((time.parse()?, s.as_deref(), Some(domain)))
        }
    }
}
fn python_strip_space(c: char) -> bool {
    matches!(c, '\u{0009}'..='\u{000d}' | '\u{001c}'..='\u{0020}' | '\u{0085}' | '\u{00a0}' | '\u{1680}' | '\u{2000}'..='\u{200a}' | '\u{2028}' | '\u{2029}' | '\u{202f}' | '\u{205f}' | '\u{3000}')
}
struct PreparedCurve {
    default: Val,
    segments: Vec<PreparedSegment>,
}
enum PreparedSegment {
    Step {
        start: R,
        value: Val,
    },
    Tween {
        start: R,
        end: R,
        endpoints: Box<(Val, Val)>,
        ease: Ease,
        ordinal: usize,
        source: Option<Json>,
    },
}
#[derive(Clone, Copy)]
pub(crate) enum Ease {
    Linear,
    OutQuad,
    InQuint,
    OutQuint,
    InOutSine,
}
impl Ease {
    pub(crate) fn parse(s: &str) -> Result<Self, String> {
        Ok(match s {
            "linear_v1" => Self::Linear,
            "out_quad_v1" => Self::OutQuad,
            "in_quint_v1" => Self::InQuint,
            "out_quint_v1" => Self::OutQuint,
            "in_out_sine_v1" => Self::InOutSine,
            _ => return Err("unsupported easing".into()),
        })
    }
}
impl PreparedSegment {
    fn start(&self) -> &R {
        match self {
            Self::Step { start, .. } | Self::Tween { start, .. } => start,
        }
    }
}
struct PreparedClock {
    coordinate: ClockCoordinate,
    view: usize,
}
struct PreparedView {
    duration: R,
    source_start: R,
    source_rate: R,
    start_side: SampleSide,
    end_side: SampleSide,
}
#[derive(Clone, Copy)]
enum SampleSide {
    Left,
    Right,
}
impl SampleSide {
    fn parse(s: &str) -> Result<Self, String> {
        match s {
            "left" => Ok(Self::Left),
            "right" => Ok(Self::Right),
            _ => Err("invalid side".into()),
        }
    }
    fn as_str(self) -> &'static str {
        match self {
            Self::Left => "left",
            Self::Right => "right",
        }
    }
}
enum ClockCoordinate {
    Local,
    PlacedMillis { start: R, end: R },
    PlacedQuarters { start: R, end: R, tempo: usize },
}
enum PreparedOp {
    Constant(Val),
    BindingRead(usize),
    ScalarMath {
        left: usize,
        right: usize,
        operator: ScalarOperator,
    },
    ColorMultiply {
        left: usize,
        right: usize,
    },
    PackVec2 {
        x: usize,
        y: usize,
    },
    Radians(usize),
    Spatial {
        pair: usize,
        space: String,
        vector: bool,
    },
    Components {
        slots: [usize; 5],
        source: String,
        destination: String,
    },
    Coefficients {
        slots: [usize; 6],
        source: String,
        destination: String,
    },
    Compose {
        parent: usize,
        child: usize,
    },
    Mix {
        first: usize,
        second: usize,
        progress: usize,
    },
    Apply {
        map: usize,
        value: usize,
    },
    Inverse {
        map: usize,
        minimum_rcond: f64,
    },
}
enum ScalarOperator {
    Add,
    Subtract,
    Multiply,
    Divide,
}
struct Runtime {
    curves: Vec<PreparedCurve>,
    views: Vec<PreparedView>,
    clocks: Vec<PreparedClock>,
    tempos: Vec<crate::clocks::TempoAxis>,
    strict_clock: bool,
    bindings: Vec<(usize, usize)>,
    ops: Vec<PreparedOp>,
}
impl Runtime {
    fn new(plan: &Plan, prepared: ClockPreparation) -> Result<Self, String> {
        Self::new_with_token(plan, prepared, &CancellationToken::new()).map_err(|e| e.to_string())
    }
    fn new_with_token(
        plan: &Plan,
        prepared: ClockPreparation,
        token: &CancellationToken,
    ) -> Result<Self, EvaluationError> {
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        let spaces: HashSet<_> = plan.spaces.iter().cloned().collect();
        let curves = plan
            .curves
            .iter()
            .map(|c| {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                let mut segments: Vec<PreparedSegment> = c
                    .steps
                    .iter()
                    .map(|s| {
                        token.checkpoint(PreparationPhase::ClockAndIndex)?;
                        Ok(PreparedSegment::Step {
                            start: s.start.parse()?,
                            value: s.value.decode(&spaces)?,
                        })
                    })
                    .collect::<Result<_, EvaluationError>>()?;
                for x in &c.tweens {
                    token.checkpoint(PreparationPhase::ClockAndIndex)?;
                    let from = x.from_value.decode(&spaces)?;
                    let to = x.to.decode(&spaces)?;
                    segments.push(PreparedSegment::Tween {
                        start: x.start.parse()?,
                        end: x.end.parse()?,
                        endpoints: Box::new((from, to)),
                        ease: Ease::parse(&x.ease)?,
                        ordinal: x.ordinal,
                        source: x.source.clone(),
                    });
                }
                segments.sort_by(|a, b| a.start().cmp(b.start()));
                Ok(PreparedCurve {
                    default: c.default.decode(&spaces)?,
                    segments,
                })
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        let views = prepared
            .views
            .iter()
            .map(|v| {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                Ok(PreparedView {
                    duration: v.duration.clone(),
                    source_start: v.pos.clone(),
                    source_rate: v.rate.clone(),
                    start_side: SampleSide::parse(&v.start_side)?,
                    end_side: SampleSide::parse(&v.end_side)?,
                })
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        let tempo_ids: HashMap<_, _> = plan
            .tempos
            .iter()
            .enumerate()
            .map(|(i, t)| (t.id.as_str(), i))
            .collect();
        let mut clocks = plan
            .clocks
            .iter()
            .enumerate()
            .map(|(i, c)| {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                Ok(PreparedClock {
                    coordinate: if let Some(id) = &c.tempo {
                        ClockCoordinate::PlacedQuarters {
                            start: c.start_ms.parse()?,
                            end: c.end_ms.parse()?,
                            tempo: *tempo_ids.get(id.as_str()).ok_or("unknown clock tempo")?,
                        }
                    } else {
                        ClockCoordinate::PlacedMillis {
                            start: c.start_ms.parse()?,
                            end: c.end_ms.parse()?,
                        }
                    },
                    view: prepared.placement_views[i],
                })
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        for (i, _) in plan.local_clocks.iter().enumerate() {
            token.checkpoint(PreparationPhase::ClockAndIndex)?;
            clocks.push(PreparedClock {
                coordinate: ClockCoordinate::Local,
                view: i,
            });
        }
        let curve_ids: HashMap<_, _> = plan
            .curves
            .iter()
            .enumerate()
            .map(|(i, x)| (x.id.as_str(), i))
            .collect();
        let clock_ids: HashMap<_, _> = plan
            .clocks
            .iter()
            .enumerate()
            .map(|(i, x)| (x.id.as_str(), i))
            .collect();
        let view_ids: HashMap<_, _> = plan
            .local_clocks
            .iter()
            .enumerate()
            .map(|(i, c)| (c.id.as_str(), plan.clocks.len() + i))
            .collect();
        let bindings = plan
            .bindings
            .iter()
            .map(|b| {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                Ok((
                    *curve_ids.get(b.curve.as_str()).ok_or("unknown curve")?,
                    if b.kind.as_deref() == Some("local_v1") {
                        *view_ids
                            .get(b.view.as_deref().ok_or("missing local view")?)
                            .ok_or("unknown local clock")?
                    } else {
                        *clock_ids
                            .get(b.clock.as_deref().ok_or("missing clock")?)
                            .ok_or("unknown clock")?
                    },
                ))
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        let binding_ids: HashMap<_, _> = plan
            .bindings
            .iter()
            .enumerate()
            .map(|(i, x)| (x.id.as_str(), i))
            .collect();
        let ops = plan
            .instructions
            .iter()
            .map(|x| {
                token.checkpoint(PreparationPhase::ClockAndIndex)?;
                Ok(match x.op.as_str() {
                    "constant_v1" => PreparedOp::Constant(
                        x.constant
                            .as_ref()
                            .ok_or("missing constant")?
                            .decode(&spaces)?,
                    ),
                    "binding_read_v1" => PreparedOp::BindingRead(
                        *binding_ids
                            .get(x.binding.as_deref().ok_or("missing binding")?)
                            .ok_or("unknown binding")?,
                    ),
                    "scalar_math_v1" => PreparedOp::ScalarMath {
                        left: x.operands[0].slot,
                        right: x.operands[1].slot,
                        operator: match x.operator.as_deref() {
                            Some("add") => ScalarOperator::Add,
                            Some("subtract") => ScalarOperator::Subtract,
                            Some("multiply") => ScalarOperator::Multiply,
                            Some("divide") => ScalarOperator::Divide,
                            _ => return Err("invalid scalar operator".into()),
                        },
                    },
                    "color_multiply_v1" => PreparedOp::ColorMultiply {
                        left: x.operands[0].slot,
                        right: x.operands[1].slot,
                    },
                    "pack_vec2_v1" => PreparedOp::PackVec2 {
                        x: x.operands[0].slot,
                        y: x.operands[1].slot,
                    },
                    "radians_v1" => PreparedOp::Radians(x.operands[0].slot),
                    "spatial_v1" => PreparedOp::Spatial {
                        pair: x.operands[0].slot,
                        space: x.space.clone().ok_or("missing space")?,
                        vector: x.kind.as_deref() == Some("vector"),
                    },
                    "affine_components_v1" => PreparedOp::Components {
                        slots: std::array::from_fn(|i| x.operands[i].slot),
                        source: x.source.clone().ok_or("missing source")?,
                        destination: x.destination.clone().ok_or("missing destination")?,
                    },
                    "affine_coefficients_v1" => PreparedOp::Coefficients {
                        slots: std::array::from_fn(|i| x.operands[i].slot),
                        source: x.source.clone().ok_or("missing source")?,
                        destination: x.destination.clone().ok_or("missing destination")?,
                    },
                    "affine_compose_v1" => PreparedOp::Compose {
                        parent: x.operands[0].slot,
                        child: x.operands[1].slot,
                    },
                    "affine_mix_v1" => PreparedOp::Mix {
                        first: x.operands[0].slot,
                        second: x.operands[1].slot,
                        progress: x.operands[2].slot,
                    },
                    "affine_apply_v1" => PreparedOp::Apply {
                        map: x.operands[0].slot,
                        value: x.operands[1].slot,
                    },
                    "affine_inverse_v1" => PreparedOp::Inverse {
                        map: x.operands[0].slot,
                        minimum_rcond: bits(
                            x.minimum_rcond.as_deref().ok_or("missing minimum_rcond")?,
                        )?,
                    },
                    _ => {
                        return Err(EvaluationError::Request(
                            "unsupported operation".to_string(),
                        ))
                    }
                })
            })
            .collect::<Result<Vec<_>, EvaluationError>>()?;
        token.checkpoint(PreparationPhase::ClockAndIndex)?;
        Ok(Self {
            curves,
            views,
            clocks,
            tempos: prepared.tempos,
            strict_clock: plan.clock_profile.is_some(),
            bindings,
            ops,
        })
    }
}
#[derive(Debug)]
enum EvalError {
    TimeDomain,
    LocalTimeDomain,
    Nonfinite {
        operation: String,
        detail: &'static str,
    },
    DivisionByZero,
    ScalarNonfinite,
    ValueDomain(&'static str),
    Affine {
        code: &'static str,
        operation: String,
        detail: &'static str,
    },
    Resource(String),
    CurveArithmetic {
        detail: &'static str,
        curve: usize,
        ordinal: usize,
        source: Option<Json>,
    },
    CurveResource {
        detail: String,
        curve: usize,
        ordinal: usize,
        source: Option<Json>,
    },
    Internal(&'static str),
}
impl EvalError {
    fn category(&self) -> &'static str {
        match self {
            Self::TimeDomain | Self::LocalTimeDomain => "time_domain",
            Self::Nonfinite { .. } => "nonfinite_result",
            Self::DivisionByZero => "division_by_zero",
            Self::ScalarNonfinite => "nonfinite_result",
            Self::ValueDomain(_) => "value_domain",
            Self::Affine { code, .. } => code,
            Self::Resource(_) => "resource_limit",
            Self::CurveArithmetic { .. } => "curve_arithmetic",
            Self::CurveResource { .. } => "resource_limit",
            Self::Internal(_) => "signal_evaluation",
        }
    }
    fn detail(&self) -> String {
        match self {
            Self::TimeDomain => {
                "Global sample is outside the placed clip and terminal endpoint".into()
            }
            Self::LocalTimeDomain => {
                "Clock sample is outside the clip, including its terminal endpoint".into()
            }
            Self::Nonfinite { operation, detail } => format!("{operation}: {detail}"),
            Self::DivisionByZero => "float division by zero".into(),
            Self::ScalarNonfinite => "Scalar operation produced a nonfinite f64".into(),
            Self::ValueDomain(detail) => detail.to_string(),
            Self::Affine {
                operation, detail, ..
            } => format!("{operation}: {detail}"),
            Self::Resource(x) => x.clone(),
            Self::CurveArithmetic { detail, .. } => detail.to_string(),
            Self::CurveResource { detail, .. } => detail.clone(),
            Self::Internal(x) => x.to_string(),
        }
    }
}
struct LimitedWriter<'a> {
    bytes: &'a mut Vec<u8>,
    limit: usize,
}
impl std::io::Write for LimitedWriter<'_> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        bounded_append(self.bytes, buf, self.limit).map_err(std::io::Error::other)?;
        Ok(buf.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}
fn bounded_append(out: &mut Vec<u8>, bytes: &[u8], limit: usize) -> Result<(), String> {
    let required = out
        .len()
        .checked_add(bytes.len())
        .filter(|n| *n <= limit)
        .ok_or("resource_limit: result bytes")?;
    if required > out.capacity() {
        // Request bounded geometric growth explicitly to control Vec capacity.
        let target = required
            .max(out.capacity().saturating_mul(2).max(64))
            .min(limit);
        out.try_reserve_exact(target - out.len())
            .map_err(|_| "resource_limit: result allocation")?;
        // An allocator may provide more capacity than requested. Do not publish it.
        if out.capacity() > limit {
            return Err("resource_limit: result capacity".into());
        }
    }
    out.extend_from_slice(bytes);
    Ok(())
}
fn bounded_write(out: &mut Vec<u8>, value: &Json, limit: usize) -> Result<(), String> {
    serde_json::to_writer(LimitedWriter { bytes: out, limit }, value).map_err(|e| e.to_string())
}
fn append_result(
    out: &mut Vec<u8>,
    value: &Json,
    query_index: usize,
    limit: usize,
) -> Result<(), String> {
    if query_index > 0 {
        bounded_append(out, b",", limit)?;
    }
    bounded_write(out, value, limit)
}

#[cfg(test)]
mod result_sink_tests {
    use super::*;

    #[test]
    fn split_framing_and_multibyte_payload_share_the_same_ceiling() {
        let expected = serde_json::to_vec(&json!({"text":"言葉の海"})).unwrap();
        for split in 0..=expected.len() {
            let mut out = Vec::new();
            bounded_append(&mut out, &expected[..split], expected.len()).unwrap();
            bounded_append(&mut out, &expected[split..], expected.len()).unwrap();
            assert_eq!(out, expected);
            assert!(out.capacity() <= expected.len());
            assert!(bounded_append(&mut out, b",", expected.len()).is_err());
            assert_eq!(out, expected);
        }
    }

    #[test]
    fn tiny_rows_cannot_bypass_the_sink_and_oversize_write_does_not_grow() {
        let mut out = Vec::new();
        bounded_append(&mut out, b"[", 128).unwrap();
        for i in 0..42 {
            append_result(&mut out, &json!({}), i, 127).unwrap();
        }
        bounded_append(&mut out, b"]", 128).unwrap();
        assert_eq!(out.len(), 127);
        assert!(out.capacity() <= 128);
        let capacity = out.capacity();
        assert!(bounded_append(&mut out, b"xx", 128).is_err());
        assert_eq!(out.capacity(), capacity);
        assert_eq!(out.len(), 127);
        let mut fresh = Vec::new();
        assert!(bounded_append(&mut fresh, b"large", 4).is_err());
        assert_eq!(fresh.capacity(), 0);
    }
}
fn fifth(x: f64) -> Result<f64, EvalError> {
    // A finite unit f64 has at most 53 significand bits and 1074 binary
    // denominator bits. Its exact fifth power stays below the exact budget.
    let r = R::from_float(x).ok_or(EvalError::Internal("invalid easing input"))?;
    R::new(r.numer().pow(5), r.denom().pow(5))
        .to_f64()
        .ok_or(EvalError::Internal("exact fifth conversion failed"))
}
fn eval_binding(
    runtime: &Runtime,
    binding: usize,
    t: &R,
    requested_side: Option<&str>,
) -> Result<Val, EvalError> {
    let (curve_index, clock_index) = runtime.bindings[binding];
    let clock = &runtime.clocks[clock_index];
    let view = &runtime.views[clock.view];
    let curve = &runtime.curves[curve_index];
    let local = match &clock.coordinate {
        ClockCoordinate::Local => {
            if t < &R::zero() || t > &view.duration {
                return Err(EvalError::LocalTimeDomain);
            }
            t.clone()
        }
        ClockCoordinate::PlacedMillis { start, end } => {
            if t < start || t > end {
                return Err(EvalError::TimeDomain);
            }
            if runtime.strict_clock {
                crate::clocks::sub(t.clone(), start.clone())
            } else {
                checked(t.clone() - start.clone())
            }
            .map_err(EvalError::Resource)?
        }
        ClockCoordinate::PlacedQuarters { start, end, tempo } => {
            if t < start || t > end {
                return Err(EvalError::TimeDomain);
            }
            runtime.tempos[*tempo]
                .between(start, t)
                .map_err(EvalError::Resource)?
        }
    };
    let source = if runtime.strict_clock {
        crate::clocks::add(
            view.source_start.clone(),
            crate::clocks::mul(local.clone(), view.source_rate.clone())
                .map_err(EvalError::Resource)?,
        )
    } else {
        checked(
            view.source_start.clone()
                + checked(local.clone() * view.source_rate.clone()).map_err(EvalError::Resource)?,
        )
    }
    .map_err(EvalError::Resource)?;
    let mut mapped = requested_side.unwrap_or("right");
    if view.source_rate.is_negative() {
        mapped = if mapped == "right" { "left" } else { "right" };
    }
    if requested_side.is_none() {
        if local.is_zero() {
            mapped = view.start_side.as_str();
        } else if local == view.duration {
            mapped = view.end_side.as_str();
        }
    }
    let i = curve.segments.partition_point(|seg| {
        seg.start() < &source || (seg.start() == &source && mapped == "right")
    });
    if i == 0 {
        return Ok(curve.default.clone());
    }
    match &curve.segments[i - 1] {
        PreparedSegment::Step { value, .. } => Ok(value.clone()),
        PreparedSegment::Tween {
            start,
            end,
            endpoints,
            ease,
            ordinal,
            source: span,
        } => {
            let (from, to) = endpoints.as_ref();
            if source >= *end {
                return Ok(to.clone());
            }
            if source == *start {
                return Ok(from.clone());
            }
            if from.equal_value(to) {
                return Ok(from.clone());
            }
            let fail = |detail| EvalError::CurveArithmetic {
                detail,
                curve: curve_index,
                ordinal: *ordinal,
                source: span.clone(),
            };
            let resource = |detail| EvalError::CurveResource {
                detail,
                curve: curve_index,
                ordinal: *ordinal,
                source: span.clone(),
            };
            let elapsed = checked(source - start.clone()).map_err(resource)?;
            let duration = checked(end.clone() - start.clone()).map_err(resource)?;
            let progress = checked(elapsed / duration).map_err(resource)?;
            let complement =
                checked(R::from_integer(1.into()) - progress.clone()).map_err(resource)?;
            let p = progress
                .to_f64()
                .ok_or(EvalError::Internal("exact progress conversion failed"))?;
            let q = complement
                .to_f64()
                .ok_or(EvalError::Internal("exact complement conversion failed"))?;
            let out_quint = |x: f64, complement: f64| -> Result<f64, EvalError> {
                Ok(if x <= 0.5 {
                    x * (5.0 + x * (-10.0 + x * (10.0 + x * (-5.0 + x))))
                } else {
                    1.0 - fifth(complement)?
                })
            };
            let (left, right) = match ease {
                Ease::Linear => (q, p),
                Ease::OutQuad => (q * q, p * (1.0 + q)),
                Ease::InQuint => (out_quint(q, p)?, fifth(p)?),
                Ease::OutQuint => (fifth(q)?, out_quint(p, q)?),
                Ease::InOutSine => {
                    let a = libm::sin(std::f64::consts::PI * q / 2.0);
                    let b = libm::sin(std::f64::consts::PI * p / 2.0);
                    (a * a, b * b)
                }
            };
            if !left.is_finite() || !right.is_finite() || left > 1.0 || right > 1.0 {
                return Err(fail(
                    "Interior easing evaluation exceeded the finite f64 unit range",
                ));
            }
            if left <= 0.0 || right <= 0.0 {
                return Err(fail("Interior easing progress or weight underflowed f64"));
            }
            let mix = |a: f64, b: f64| -> Result<f64, EvalError> {
                let result = if (a >= 0.0 && b >= 0.0) || (a <= 0.0 && b <= 0.0) {
                    if right <= left {
                        a + (b - a) * right
                    } else {
                        b + (a - b) * left
                    }
                } else {
                    a * left + b * right
                };
                if !result.is_finite() {
                    return Err(fail("Curve interpolation produced a nonfinite f64"));
                }
                Ok(result)
            };
            match (from, to) {
                (Val::Scalar(a), Val::Scalar(b)) => Ok(Val::Scalar(mix(*a, *b)?)),
                (Val::Vec2(ax, ay), Val::Vec2(bx, by)) => {
                    Ok(Val::Vec2(mix(*ax, *bx)?, mix(*ay, *by)?))
                }
                (Val::Angle(a), Val::Angle(b)) => Ok(Val::Angle(mix(*a, *b)?)),
                (Val::Color(a, space), Val::Color(b, _)) => {
                    let channels = [
                        mix(a[0], b[0])?,
                        mix(a[1], b[1])?,
                        mix(a[2], b[2])?,
                        mix(a[3], b[3])?,
                    ];
                    if channels.iter().any(|x| !(0.0..=1.0).contains(x)) {
                        return Err(fail(
                            "Curve interpolation produced a color channel outside [0,1]",
                        ));
                    }
                    Ok(Val::Color(channels, *space))
                }
                _ => Err(EvalError::Internal("prepared tween type mismatch")),
            }
        }
    }
}
fn finite(value: f64, operation: &str, detail: &'static str) -> Result<f64, EvalError> {
    if value.is_finite() {
        Ok(value)
    } else {
        Err(EvalError::Nonfinite {
            operation: operation.into(),
            detail,
        })
    }
}
fn dot(a: f64, x: f64, b: f64, y: f64, operation: &str) -> Result<f64, EvalError> {
    let first = finite(a * x, operation, "first product overflowed")?;
    let second = finite(b * y, operation, "second product overflowed")?;
    finite(first + second, operation, "sum overflowed")
}
fn compose(p: [f64; 6], c: [f64; 6]) -> Result<[f64; 6], EvalError> {
    Ok([
        dot(p[0], c[0], p[2], c[1], "compose.a")?,
        dot(p[1], c[0], p[3], c[1], "compose.b")?,
        dot(p[0], c[2], p[2], c[3], "compose.c")?,
        dot(p[1], c[2], p[3], c[3], "compose.d")?,
        finite(
            dot(p[0], c[4], p[2], c[5], "compose.tx")? + p[4],
            "compose.tx",
            "translation overflowed",
        )?,
        finite(
            dot(p[1], c[4], p[3], c[5], "compose.ty")? + p[5],
            "compose.ty",
            "translation overflowed",
        )?,
    ])
}
fn components(
    position: (f64, f64),
    pivot: (f64, f64),
    angle: f64,
    shear: (f64, f64),
    scale: (f64, f64),
) -> Result<[f64; 6], EvalError> {
    let (px, py) = position;
    let (ox, oy) = pivot;
    let (hx, hy) = shear;
    let (sx, sy) = scale;
    let cosine = libm::cos(angle);
    let sine = libm::sin(angle);
    let mut m = [1.0, 0.0, 0.0, 1.0, px, py];
    m = compose(m, [1.0, 0.0, 0.0, 1.0, ox, oy])?;
    m = compose(m, [cosine, sine, -sine, cosine, 0.0, 0.0])?;
    let shear_d = finite(
        1.0 + finite(hy * hx, "shear", "product overflowed")?,
        "shear",
        "sum overflowed",
    )?;
    m = compose(m, [1.0, hy, hx, shear_d, 0.0, 0.0])?;
    m = compose(m, [sx, 0.0, 0.0, sy, 0.0, 0.0])?;
    compose(m, [1.0, 0.0, 0.0, 1.0, -ox, -oy])
}
fn mix(a: [f64; 6], b: [f64; 6], progress: f64) -> Result<[f64; 6], EvalError> {
    if !(0.0..=1.0).contains(&progress) {
        return Err(EvalError::ValueDomain("mix progress must be in [0,1]"));
    }
    if progress == 0.0 {
        return Ok(a);
    }
    if progress == 1.0 {
        return Ok(b);
    }
    let mut result = [0.0; 6];
    for (i, label) in ["a", "b", "c", "d", "tx", "ty"].iter().enumerate() {
        let value = if (a[i] >= 0.0 && b[i] >= 0.0) || (a[i] <= 0.0 && b[i] <= 0.0) {
            if progress <= 0.5 {
                a[i] + (b[i] - a[i]) * progress
            } else {
                b[i] + (a[i] - b[i]) * (1.0 - progress)
            }
        } else {
            a[i] * (1.0 - progress) + b[i] * progress
        };
        result[i] = finite(
            value,
            "mix",
            match *label {
                "a" => "a overflowed",
                "b" => "b overflowed",
                "c" => "c overflowed",
                "d" => "d overflowed",
                "tx" => "tx overflowed",
                _ => "ty overflowed",
            },
        )?;
    }
    Ok(result)
}
fn inverse(m: [f64; 6], minimum_rcond: f64) -> Result<[f64; 6], EvalError> {
    let max = m[..4].iter().fold(0.0_f64, |a, &b| a.max(b.abs()));
    let singular = |code, detail| EvalError::Affine {
        code,
        operation: "inverse".into(),
        detail,
    };
    if max == 0.0 {
        return Err(singular("structural_singular", "zero linear block"));
    }
    let a = m[0] / max;
    let b = m[1] / max;
    let c = m[2] / max;
    let d = m[3] / max;
    let positive = a * d;
    let negative = b * c;
    let determinant = positive - negative;
    if determinant == 0.0 {
        return Err(singular(
            "numerical_singular",
            "normalized determinant rounded to zero",
        ));
    }
    let norm = (a.abs() + b.abs()).max(c.abs() + d.abs());
    let adj_norm = (d.abs() + b.abs()).max(c.abs() + a.abs());
    let epsilon = f64::EPSILON;
    let uncertainty = 8.0 * epsilon * (positive.abs() + negative.abs()) + 8.0 * f64::from_bits(1);
    let lower = (determinant.abs() - uncertainty) / (norm * adj_norm * (1.0 + 8.0 * epsilon));
    if lower <= minimum_rcond {
        return Err(singular(
            "ill_conditioned",
            "rcond lower bound does not exceed minimum_rcond",
        ));
    }
    let entry =
        |cofactor: f64, label: &'static str, coefficient: &'static str| -> Result<f64, EvalError> {
            let q = finite(cofactor / determinant, "inverse", label)?;
            finite(q / max, "inverse", coefficient)
        };
    let ia = entry(d, "a quotient overflowed", "a coefficient overflowed")?;
    let ib = entry(-b, "b quotient overflowed", "b coefficient overflowed")?;
    let ic = entry(-c, "c quotient overflowed", "c coefficient overflowed")?;
    let id = entry(a, "d quotient overflowed", "d coefficient overflowed")?;
    let tx = finite(
        -dot(ia, m[4], ic, m[5], "inverse.tx")?,
        "inverse.tx",
        "negation overflowed",
    )?;
    let ty = finite(
        -dot(ib, m[4], id, m[5], "inverse.ty")?,
        "inverse.ty",
        "negation overflowed",
    )?;
    Ok([ia, ib, ic, id, tx, ty])
}
fn eval_instruction(
    runtime: &Runtime,
    ins: &Instruction,
    registers: &[Option<Val>],
    t: &R,
    side: Option<&str>,
) -> Result<Val, EvalError> {
    let get = |slot: usize| -> Result<&Val, EvalError> {
        registers
            .get(slot)
            .and_then(Option::as_ref)
            .ok_or(EvalError::Internal("missing operand"))
    };
    let v = match &runtime.ops[ins.slot] {
        PreparedOp::Constant(v) => v.clone(),
        PreparedOp::BindingRead(binding) => eval_binding(runtime, *binding, t, side)?,
        PreparedOp::ScalarMath {
            left,
            right,
            operator,
        } => match (get(*left)?, get(*right)?) {
            (Val::Scalar(a), Val::Scalar(b)) => {
                if matches!(operator, ScalarOperator::Divide) && *b == 0.0 {
                    return Err(EvalError::DivisionByZero);
                }
                let value = match operator {
                    ScalarOperator::Add => a + b,
                    ScalarOperator::Subtract => a - b,
                    ScalarOperator::Multiply => a * b,
                    ScalarOperator::Divide => a / b,
                };
                if !value.is_finite() {
                    return Err(EvalError::ScalarNonfinite);
                }
                Val::Scalar(value)
            }
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
        PreparedOp::ColorMultiply { left, right } => match (get(*left)?, get(*right)?) {
            (Val::Color(a, space), Val::Color(b, right_space)) if space == right_space => {
                let channels = [a[0] * b[0], a[1] * b[1], a[2] * b[2], a[3] * b[3]];
                if channels
                    .iter()
                    .any(|x| !x.is_finite() || !(0.0..=1.0).contains(x))
                {
                    return Err(EvalError::Internal("color multiply result outside [0,1]"));
                }
                Val::Color(channels, *space)
            }
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
        PreparedOp::PackVec2 { x, y } => match (get(*x)?, get(*y)?) {
            (Val::Scalar(x), Val::Scalar(y)) => Val::Vec2(*x, *y),
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
        PreparedOp::Radians(slot) => match get(*slot)? {
            Val::Scalar(value) => Val::Angle(*value),
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
        PreparedOp::Spatial {
            pair,
            space,
            vector,
        } => match get(*pair)? {
            Val::Vec2(x, y) => {
                if *vector {
                    Val::Vector(space.clone(), *x, *y)
                } else {
                    Val::Point(space.clone(), *x, *y)
                }
            }
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
        PreparedOp::Components {
            slots,
            source,
            destination,
        } => {
            let pair = |slot| match get(slot)? {
                Val::Vec2(x, y) => Ok((*x, *y)),
                _ => Err(EvalError::Internal("operand type mismatch")),
            };
            let position = pair(slots[0])?;
            let pivot = pair(slots[1])?;
            let angle = match get(slots[2])? {
                Val::Angle(v) => *v,
                _ => return Err(EvalError::Internal("operand type mismatch")),
            };
            let shear = pair(slots[3])?;
            let scale = pair(slots[4])?;
            Val::Map(
                source.clone(),
                destination.clone(),
                components(position, pivot, angle, shear, scale)?,
            )
        }
        PreparedOp::Coefficients {
            slots,
            source,
            destination,
        } => {
            let mut m = [0.0; 6];
            for i in 0..6 {
                m[i] = match get(slots[i])? {
                    Val::Scalar(v) => *v,
                    _ => return Err(EvalError::Internal("operand type mismatch")),
                };
            }
            Val::Map(source.clone(), destination.clone(), m)
        }
        PreparedOp::Compose { parent, child } => match (get(*parent)?, get(*child)?) {
            (Val::Map(ps, pd, pm), Val::Map(cs, cd, cm)) if cd == ps => {
                Val::Map(cs.clone(), pd.clone(), compose(*pm, *cm)?)
            }
            _ => return Err(EvalError::Internal("operand type or space mismatch")),
        },
        PreparedOp::Mix {
            first,
            second,
            progress,
        } => match (get(*first)?, get(*second)?, get(*progress)?) {
            (Val::Map(s, d, a), Val::Map(s2, d2, b), Val::Scalar(p)) if s == s2 && d == d2 => {
                Val::Map(s.clone(), d.clone(), mix(*a, *b, *p)?)
            }
            _ => return Err(EvalError::Internal("operand type or space mismatch")),
        },
        PreparedOp::Apply { map, value } => match (get(*map)?, get(*value)?) {
            (Val::Map(source, destination, m), Val::Point(space, x, y)) if source == space => {
                let a = finite(
                    dot(m[0], *x, m[2], *y, "apply_point.x")? + m[4],
                    "apply_point.x",
                    "translation overflowed",
                )?;
                let b = finite(
                    dot(m[1], *x, m[3], *y, "apply_point.y")? + m[5],
                    "apply_point.y",
                    "translation overflowed",
                )?;
                Val::Point(destination.clone(), a, b)
            }
            (Val::Map(source, destination, m), Val::Vector(space, x, y)) if source == space => {
                let a = dot(m[0], *x, m[2], *y, "apply_vector.x")?;
                let b = dot(m[1], *x, m[3], *y, "apply_vector.y")?;
                Val::Vector(destination.clone(), a, b)
            }
            _ => return Err(EvalError::Internal("operand type or space mismatch")),
        },
        PreparedOp::Inverse { map, minimum_rcond } => match get(*map)? {
            Val::Map(s, d, m) => Val::Map(d.clone(), s.clone(), inverse(*m, *minimum_rcond)?),
            _ => return Err(EvalError::Internal("operand type mismatch")),
        },
    };
    let (kind, source, destination) = v.kind();
    if kind != ins.ty.kind
        || source != ins.ty.source.as_deref()
        || destination != ins.ty.destination.as_deref()
        || v.color_space() != ins.ty.color_space.as_deref()
    {
        return Err(EvalError::Internal("declared result type mismatch"));
    }
    Ok(v)
}

pub fn evaluate_json(plan_bytes: &[u8], batch_bytes: &[u8]) -> Result<Vec<u8>, String> {
    let plan_value = strict_json(plan_bytes)?;
    let batch_value = strict_json(batch_bytes)?;
    text_budget(&plan_value, true)?;
    text_budget(&batch_value, false)?;
    framing(&plan_value, &batch_value)?;
    let plan: Plan = serde_json::from_value(plan_value).map_err(|e| format!("plan decode: {e}"))?;
    let prepared = validate(&plan)?;
    let batch: Batch =
        serde_json::from_value(batch_value).map_err(|e| format!("batch decode: {e}"))?;
    if batch.format != "beatwright.exact_batch" || batch.version != 1 {
        return Err("unsupported batch format".into());
    }
    if batch.outputs.len() > plan.policy.max_selected_outputs
        || batch.queries.len() > plan.policy.max_queries
        || batch.outputs.len().saturating_mul(batch.queries.len()) > plan.policy.max_result_values
    {
        return Err("resource_limit: batch dimensions".into());
    }
    unique(batch.outputs.iter(), "selected output")?;
    let runtime = Runtime::new(&plan, prepared)?;
    let inner = PreparedPlan(Arc::new(PreparedInner::new(
        plan,
        runtime,
        digest(plan_bytes),
    )?));
    let selection = inner.select(&batch.outputs)?;
    selection
        .evaluate_batch(&batch, &CancellationToken::new())
        .map_err(|e| e.to_string())
}

impl PreparedSelection {
    fn evaluate_batch(
        &self,
        batch: &Batch,
        token: &CancellationToken,
    ) -> Result<Vec<u8>, EvaluationError> {
        if token.is_cancelled() {
            return Err(EvaluationError::Cancelled);
        }
        let plan = &self.inner.plan;
        if batch.format != "beatwright.exact_batch" || batch.version != 1 {
            return Err(EvaluationError::Request("unsupported batch format".into()));
        }
        if batch.outputs.len() > plan.policy.max_selected_outputs
            || batch.queries.len() > plan.policy.max_queries
            || batch.outputs.len().saturating_mul(batch.queries.len())
                > plan.policy.max_result_values
        {
            return Err(EvaluationError::Request(
                "resource_limit: batch dimensions".into(),
            ));
        }
        if self.active_slots.len().saturating_mul(batch.queries.len())
            > plan.policy.max_instruction_evaluations
        {
            return Err(EvaluationError::Request(
                "resource_limit: instruction evaluations".into(),
            ));
        }
        let mut parsed = Vec::with_capacity(batch.queries.len());
        for q in &batch.queries {
            if token.is_cancelled() {
                return Err(EvaluationError::Cancelled);
            }
            parsed.push(query_parts(q)?);
        }
        let binding_index = &self.inner.binding_index;
        let placement_index = &self.inner.placement_index;
        let local_view_index = &self.inner.local_view_index;
        let domains = &self.inner.domains;
        if token.is_cancelled() {
            return Err(EvaluationError::Cancelled);
        }
        let mut out = Vec::new();
        bounded_write(
            &mut out,
            &json!({"format":"beatwright.exact_result","version":1,"author_sha256":plan.author_sha256,"plan_sha256":self.inner.plan_sha256}),
            plan.policy.max_result_bytes,
        )?;
        if out.pop() != Some(b'}') {
            return Err("internal result framing".into());
        }
        bounded_append(
            &mut out,
            b",\"results\":[",
            plan.policy.max_result_bytes - 2,
        )?;
        let mut registers = vec![None; plan.instructions.len()];
        for (qi, (t, s, domain)) in parsed.iter().enumerate() {
            #[cfg(test)]
            token.before_query(qi);
            if token.is_cancelled_at(qi) {
                return Err(EvaluationError::Cancelled);
            }
            let fail = |category: &str, detail: String, ins: Option<&Instruction>| {
                let root = ins.and_then(|node| self.affected[node.slot]);
                let mut cause = Vec::new();
                if let Some(node) = ins {
                    cause.push(json!({"category":"signal_evaluation","detail":node.op,"author_id":node.id,"context":node.context}));
                    if node.op == "binding_read_v1" {
                        if let Some(b) = node
                            .binding
                            .as_ref()
                            .and_then(|id| binding_index.get(id.as_str()))
                            .map(|&i| &plan.bindings[i])
                        {
                            let local = b.kind.as_deref() == Some("local_v1");
                            cause.push(json!({"category":"binding","detail":if local {"local_v1"} else {"placed_v1"},"author_id":b.id,"context":b.context}));
                            if local {
                                if let Some(clock) = b
                                    .view
                                    .as_ref()
                                    .and_then(|id| local_view_index.get(id.as_str()))
                                    .map(|&i| &plan.local_clocks[i])
                                {
                                    cause.push(json!({"category":"view","detail":"clock_view_v1","author_id":clock.id,"context":clock.context}));
                                }
                            } else if let Some(clock) = b
                                .clock
                                .as_ref()
                                .and_then(|id| placement_index.get(id.as_str()))
                                .map(|&i| &plan.clocks[i])
                            {
                                cause.push(json!({"category":"placement","detail":"placed_clock_v1","author_id":clock.id,"context":clock.context}));
                            }
                        }
                    }
                }
                cause.push(
                    json!({"category":category,"detail":detail,"author_id":null,"context":[]}),
                );
                json!({"query_index":qi,"status":"failure","failure":{"category":category,"output":root.map(|i|self.outputs[i].clone()),"output_index":root,"signal_id":ins.map(|x|x.id.clone()),"slot":ins.map(|x|x.slot),"op":ins.map(|x|x.op.clone()),"context":ins.map(|x|x.context.clone()).unwrap_or_default(),"cause":cause}})
            };
            if let Some(domain) = domain {
                let unit = match &batch.queries[qi] {
                    Query::Local { unit, .. } => unit.as_str(),
                    _ => unreachable!(),
                };
                if domains.get(*domain).map(String::as_str) != Some(unit) {
                    append_result(
                        &mut out,
                        &fail(
                            "query_domain",
                            "Unknown or contradictory local domain".into(),
                            None,
                        ),
                        qi,
                        plan.policy.max_result_bytes - 2,
                    )?;
                    continue;
                }
            }
            let requested = domain.map(|x| x.to_string());
            let mismatch = self.selected.iter().find_map(|&i| {
                plan.instructions[i]
                    .query
                    .as_ref()
                    .and_then(|q| (q.local_domain != requested).then_some(q))
            });
            if let Some(expected) = mismatch {
                append_result(
                    &mut out,
                    &fail(
                        "query_domain",
                        expected.local_domain.as_ref().map_or_else(
                            || "Selected output requires global milliseconds".to_string(),
                            |d| format!("Selected output requires local domain: {d}"),
                        ),
                        None,
                    ),
                    qi,
                    plan.policy.max_result_bytes - 2,
                )?;
                continue;
            }
            for &slot in self.active_slots.iter() {
                registers[slot] = None;
            }
            let mut error = None;
            for &i in self.active_slots.iter() {
                if token.is_cancelled() {
                    return Err(EvaluationError::Cancelled);
                }
                let ins = &plan.instructions[i];
                match eval_instruction(&self.inner.runtime, ins, &registers, t, *s) {
                    Ok(v) => registers[i] = Some(v),
                    Err(e) => {
                        error = Some((ins, e));
                        break;
                    }
                }
            }
            if let Some((ins, e)) = error {
                let mut failure = fail(e.category(), e.detail(), Some(ins));
                if let EvalError::CurveArithmetic {
                    curve,
                    ordinal,
                    source,
                    ..
                }
                | EvalError::CurveResource {
                    curve,
                    ordinal,
                    source,
                    ..
                } = &e
                {
                    let cause = failure["failure"]["cause"]
                        .as_array_mut()
                        .ok_or("internal cause")?;
                    let terminal = cause.pop().ok_or("internal terminal cause")?;
                    let c = &plan.curves[*curve];
                    cause.push(json!({"category":"curve","detail":"curve_v1","author_id":c.id,"context":c.context}));
                    cause.push(json!({"category":"segment","detail":"tween_v1","author_id":null,"context":[],"ordinal":ordinal,"source":source}));
                    cause.push(terminal);
                }
                append_result(&mut out, &failure, qi, plan.policy.max_result_bytes - 2)?;
                continue;
            }
            if qi > 0 {
                bounded_append(&mut out, b",", plan.policy.max_result_bytes - 2)?;
            }
            let mut header = serde_json::to_vec(&json!({"query_index":qi,"status":"success"}))
                .map_err(|e| e.to_string())?;
            header.pop();
            bounded_append(&mut out, &header, plan.policy.max_result_bytes - 2)?;
            bounded_append(&mut out, b",\"values\":[", plan.policy.max_result_bytes - 2)?;
            for (index, (&slot, id)) in self.selected.iter().zip(self.outputs.iter()).enumerate() {
                if index > 0 {
                    bounded_append(&mut out, b",", plan.policy.max_result_bytes - 2)?;
                }
                let value = json!({"output":id,"value":registers[slot].as_ref().ok_or("missing selected value")?.wire()?});
                bounded_write(&mut out, &value, plan.policy.max_result_bytes - 2)?;
            }
            bounded_append(&mut out, b"]}", plan.policy.max_result_bytes - 2)?;
        }
        bounded_append(&mut out, b"]}", plan.policy.max_result_bytes)?;
        if token.is_cancelled() {
            return Err(EvaluationError::Cancelled);
        }
        if out.len() > plan.policy.max_result_bytes {
            return Err(EvaluationError::Request(
                "resource_limit: result bytes".into(),
            ));
        }
        Ok(out)
    }
}

#[cfg(test)]
mod signal_op_tests {
    use super::*;

    #[test]
    fn color_multiply_uses_straight_channels_and_retains_signed_zero() {
        let mut runtime = super::tween_tests::fixture(false);
        runtime.ops = vec![
            PreparedOp::Constant(Val::Color([-0.0, 0.5, 1.0, 0.25], ColorSpace::LinearSrgb)),
            PreparedOp::Constant(Val::Color([1.0, 0.25, 0.5, 0.5], ColorSpace::LinearSrgb)),
            PreparedOp::ColorMultiply { left: 0, right: 1 },
        ];
        let ins: Instruction = serde_json::from_value(serde_json::json!({
            "slot": 2,
            "id": "product",
            "ordinal": 2,
            "op": "color_multiply_v1",
            "type": {"kind": "color", "source": null, "destination": null, "color_space": "linear_srgb"},
            "query": null,
            "operands": [{"address": "left", "slot": 0}, {"address": "right", "slot": 1}],
            "context": []
        }))
        .unwrap();
        let registers = [
            Some(Val::Color([-0.0, 0.5, 1.0, 0.25], ColorSpace::LinearSrgb)),
            Some(Val::Color([1.0, 0.25, 0.5, 0.5], ColorSpace::LinearSrgb)),
        ];
        match eval_instruction(&runtime, &ins, &registers, &super::tween_tests::r(0), None).unwrap()
        {
            Val::Color(channels, space) => {
                assert!(space == ColorSpace::LinearSrgb);
                assert_eq!(channels[0].to_bits(), (-0.0f64).to_bits());
                assert_eq!(channels[1..], [0.125, 0.5, 0.125]);
            }
            _ => panic!("expected color"),
        }
    }

    #[test]
    fn affine_products_refuse_overflow_before_cancellation() {
        let m = [f64::MAX, 0.0, -f64::MAX, 1.0, 0.0, 0.0];
        let error = dot(m[0], 2.0, m[2], 2.0, "apply_vector.x").unwrap_err();
        assert_eq!(error.category(), "nonfinite_result");
        assert_eq!(error.detail(), "apply_vector.x: first product overflowed");
    }

    #[test]
    fn inverse_checks_singular_and_retains_space_independent_coefficients() {
        let zero = inverse([0.0; 6], 0.0).unwrap_err();
        assert_eq!(zero.category(), "structural_singular");
        let identity = inverse([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], 1e-12).unwrap();
        assert_eq!(identity[..4], [1.0, -0.0, -0.0, 1.0]);
        let near = inverse([1.0, 0.0, 0.0, 1e-15, 0.0, 0.0], 1e-12).unwrap_err();
        assert_eq!(near.category(), "ill_conditioned");
    }

    #[test]
    fn matrix_mix_returns_stored_endpoints_and_rejects_progress() {
        let first = [-0.0; 6];
        let second = [1.0; 6];
        assert_eq!(
            mix(first, second, 0.0).unwrap()[0].to_bits(),
            (-0.0f64).to_bits()
        );
        assert_eq!(mix(first, second, 1.0).unwrap(), second);
        assert_eq!(
            mix(first, second, -0.1).unwrap_err().category(),
            "value_domain"
        );
    }
}

#[cfg(test)]
mod tween_tests {
    use super::*;
    pub(super) fn r(n: i64) -> R {
        R::from_integer(n.into())
    }
    fn scalar(v: Val) -> f64 {
        match v {
            Val::Scalar(x) => x,
            _ => panic!("expected scalar"),
        }
    }
    pub(super) fn fixture(reverse: bool) -> Runtime {
        Runtime {
            tempos: vec![],
            strict_clock: false,
            curves: vec![PreparedCurve {
                default: Val::Scalar(-0.0),
                segments: vec![
                    PreparedSegment::Step {
                        start: r(2),
                        value: Val::Scalar(90.0),
                    },
                    PreparedSegment::Tween {
                        start: r(3),
                        end: r(5),
                        endpoints: Box::new((Val::Scalar(10.0), Val::Scalar(30.0))),
                        ease: Ease::Linear,
                        ordinal: 2,
                        source: None,
                    },
                    PreparedSegment::Step {
                        start: r(5),
                        value: Val::Scalar(99.0),
                    },
                ],
            }],
            views: vec![PreparedView {
                duration: r(10),
                source_start: if reverse { r(10) } else { r(0) },
                source_rate: if reverse { r(-1) } else { r(1) },
                start_side: SampleSide::Right,
                end_side: SampleSide::Left,
            }],
            clocks: vec![PreparedClock {
                coordinate: ClockCoordinate::PlacedMillis {
                    start: r(0),
                    end: r(10),
                },
                view: 0,
            }],
            bindings: vec![(0, 0)],
            ops: vec![],
        }
    }
    #[test]
    fn local_out_of_range_uses_local_clock_diagnostic() {
        let mut x = fixture(false);
        x.clocks[0].coordinate = ClockCoordinate::Local;
        let error = match eval_binding(&x, 0, &r(11), None) {
            Err(e) => e,
            Ok(_) => panic!("expected out-of-range failure"),
        };
        assert_eq!(error.category(), "time_domain");
        assert_eq!(
            error.detail(),
            "Clock sample is outside the clip, including its terminal endpoint"
        );
    }
    #[test]
    fn unsupported_local_unit_refuses_request_framing() {
        let query = Query::Local {
            domain: "destination".into(),
            unit: "pulses".into(),
            time: Rat {
                numerator: "0".into(),
                denominator: "1".into(),
            },
            side: None,
        };
        assert_eq!(query_parts(&query).unwrap_err(), "invalid local query unit");
    }
    #[test]
    fn local_domain_spelling_matches_python_strip_boundary() {
        let spaces: Vec<char> = (0x9..=0xd)
            .chain(0x1c..=0x20)
            .chain([0x85, 0xa0, 0x1680])
            .chain(0x2000..=0x200a)
            .chain([0x2028, 0x2029, 0x202f, 0x205f, 0x3000])
            .map(|n| char::from_u32(n).unwrap())
            .collect();
        assert_eq!(spaces.len(), 29);
        for space in spaces {
            for domain in [format!("{space}valid"), format!("valid{space}")] {
                let query = Query::Local {
                    domain,
                    unit: "milliseconds".into(),
                    time: Rat {
                        numerator: "0".into(),
                        denominator: "1".into(),
                    },
                    side: None,
                };
                assert_eq!(
                    query_parts(&query).unwrap_err(),
                    "invalid local domain identity"
                );
            }
            let query = Query::Local {
                domain: format!("a{space}b"),
                unit: "milliseconds".into(),
                time: Rat {
                    numerator: "0".into(),
                    denominator: "1".into(),
                },
                side: None,
            };
            if (space as u32) < 32 || (127..=159).contains(&(space as u32)) {
                assert_eq!(
                    query_parts(&query).unwrap_err(),
                    "invalid local domain identity"
                );
            } else {
                assert!(query_parts(&query).is_ok());
            }
        }
        for c in ['\u{200b}', '\u{feff}'] {
            let query = Query::Local {
                domain: format!("{c}id"),
                unit: "milliseconds".into(),
                time: Rat {
                    numerator: "0".into(),
                    denominator: "1".into(),
                },
                side: None,
            };
            assert!(query_parts(&query).is_ok());
        }
        for n in (0..32).chain(127..=159) {
            let c = char::from_u32(n).unwrap();
            let query = Query::Local {
                domain: format!("a{c}b"),
                unit: "milliseconds".into(),
                time: Rat {
                    numerator: "0".into(),
                    denominator: "1".into(),
                },
                side: None,
            };
            assert_eq!(
                query_parts(&query).unwrap_err(),
                "invalid local domain identity"
            );
        }
    }
    #[test]
    fn tween_start_and_step_at_end_have_distinct_limits() {
        let x = fixture(false);
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(3), Some("left")).unwrap()),
            90.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(3), Some("right")).unwrap()),
            10.0
        );
        assert_eq!(scalar(eval_binding(&x, 0, &r(4), None).unwrap()), 20.0);
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(5), Some("left")).unwrap()),
            30.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(5), Some("right")).unwrap()),
            99.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(1), None).unwrap()).to_bits(),
            (-0.0f64).to_bits()
        );
    }
    #[test]
    fn reverse_maps_directional_limits_exactly() {
        let x = fixture(true);
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(5), Some("left")).unwrap()),
            99.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(5), Some("right")).unwrap()),
            30.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(7), Some("left")).unwrap()),
            10.0
        );
        assert_eq!(
            scalar(eval_binding(&x, 0, &r(7), Some("right")).unwrap()),
            90.0
        );
    }
    #[test]
    fn interior_progress_underflow_keeps_tween_identity() {
        let mut x = fixture(false);
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(0),
            end: r(1),
            endpoints: Box::new((Val::Scalar(0.0), Val::Scalar(1.0))),
            ease: Ease::InQuint,
            ordinal: 7,
            source: Some(json!({"path":"a.py","line":"4","column":null})),
        }];
        let tiny = R::new(1.into(), BigInt::from(2).pow(1100));
        match eval_binding(&x, 0, &tiny, None) {
            Err(EvalError::CurveArithmetic {
                ordinal, detail, ..
            }) => {
                assert_eq!(ordinal, 7);
                assert_eq!(detail, "Interior easing progress or weight underflowed f64");
            }
            _ => panic!("expected authored tween arithmetic failure"),
        }
    }
    #[test]
    fn intermediate_progress_budget_keeps_tween_source() {
        let mut x = fixture(false);
        let source = R::new(1.into(), BigInt::from(2).pow(16_382) + 1);
        let start = R::new((-1).into(), BigInt::from(2).pow(4_095) + 1);
        x.views[0].source_start = source;
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start,
            end: r(1),
            endpoints: Box::new((Val::Scalar(0.0), Val::Scalar(1.0))),
            ease: Ease::Linear,
            ordinal: 17,
            source: Some(json!({"path":"curves/例.py","line":"19","column":null})),
        }];
        match eval_binding(&x, 0, &r(0), None) {
            Err(EvalError::CurveResource {
                ordinal,
                source,
                detail,
                ..
            }) => {
                assert_eq!(ordinal, 17);
                assert_eq!(source.unwrap()["path"], "curves/例.py");
                assert!(detail.contains("16384 bits"));
            }
            _ => panic!("expected attributed intermediate resource failure"),
        }
    }
    #[test]
    fn fifth_power_rounds_exact_binary_input() {
        for (input, expected) in [
            (0x3f93920c4173dd9d, 0x3e25e71ddd028d8f),
            (0x3fa6b22815273fa4, 0x3e86f8d72773ce87),
            (0x3faa7e51246b657e, 0x3e98e53ec91febf3),
            (0x3fb89718edd7907a, 0x3ee1262e7caf555b),
        ] {
            assert_eq!(fifth(f64::from_bits(input)).unwrap().to_bits(), expected);
        }
    }
    #[test]
    fn sine_weight_underflow_boundary_refuses_only_zero() {
        let mut x = fixture(false);
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(0),
            end: r(1),
            endpoints: Box::new((Val::Scalar(0.0), Val::Scalar(1.0))),
            ease: Ease::InOutSine,
            ordinal: 3,
            source: None,
        }];
        for bits in [0x1e4ccf6429be6621, 0x1e4ccf6429be6622, 0x1e4ccf6429be6623] {
            let p = f64::from_bits(bits);
            x.views[0].source_start = R::from_float(p).unwrap();
            let result = eval_binding(&x, 0, &r(0), None);
            if bits == 0x1e4ccf6429be6621 {
                assert!(matches!(
                    result,
                    Err(EvalError::CurveArithmetic {
                        detail: "Interior easing progress or weight underflowed f64",
                        ..
                    })
                ));
            } else {
                assert!(
                    result.is_ok(),
                    "sine weight should be nonzero at {bits:016x}"
                );
            }
        }
    }
    #[test]
    fn typed_tweens_share_weights_and_preserve_endpoint_bits() {
        let mut x = fixture(false);
        x.curves[0].default = Val::Vec2(-0.0, 4.0);
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(3),
            end: r(5),
            endpoints: Box::new((Val::Vec2(-0.0, 1.0), Val::Vec2(-0.0, 3.0))),
            ease: Ease::Linear,
            ordinal: 0,
            source: None,
        }];
        match eval_binding(&x, 0, &r(4), None).unwrap() {
            Val::Vec2(a, b) => {
                assert_eq!(a.to_bits(), 0.0f64.to_bits());
                assert_eq!(b, 2.0);
            }
            _ => panic!("expected vec2"),
        }
        match eval_binding(&x, 0, &r(3), None).unwrap() {
            Val::Vec2(a, _) => assert_eq!(a.to_bits(), (-0.0f64).to_bits()),
            _ => panic!("expected vec2"),
        }
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(3),
            end: r(5),
            endpoints: Box::new((Val::Angle(7.0), Val::Angle(11.0))),
            ease: Ease::Linear,
            ordinal: 0,
            source: None,
        }];
        assert!(matches!(
            eval_binding(&x, 0, &r(4), None).unwrap(),
            Val::Angle(9.0)
        ));
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(3),
            end: r(5),
            endpoints: Box::new((
                Val::Color([0.0, 0.2, 0.4, 0.6], ColorSpace::EncodedSrgb),
                Val::Color([1.0, 0.4, 0.6, 0.8], ColorSpace::EncodedSrgb),
            )),
            ease: Ease::Linear,
            ordinal: 0,
            source: None,
        }];
        match eval_binding(&x, 0, &r(4), None).unwrap() {
            Val::Color(channels, space) => {
                assert_eq!(space.as_str(), "encoded_srgb");
                assert_eq!(channels[0], 0.5);
            }
            _ => panic!("expected color"),
        }
    }
    #[test]
    fn equal_typed_endpoints_return_first_stored_value() {
        let mut x = fixture(false);
        x.curves[0].segments = vec![PreparedSegment::Tween {
            start: r(3),
            end: r(5),
            endpoints: Box::new((Val::Vec2(-0.0, 1.0), Val::Vec2(0.0, 1.0))),
            ease: Ease::Linear,
            ordinal: 0,
            source: None,
        }];
        match eval_binding(&x, 0, &r(4), None).unwrap() {
            Val::Vec2(a, _) => assert_eq!(a.to_bits(), (-0.0f64).to_bits()),
            _ => panic!("expected vec2"),
        }
    }
}
