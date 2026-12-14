//! Native measurement probe. It defines no admission or resource policy.
use beatwright_evaluator::{CancellationToken, PreparedPlan, PreparedSelection};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

struct CountingAllocator;
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static ALLOCS: AtomicUsize = AtomicUsize::new(0);
static FREES: AtomicUsize = AtomicUsize::new(0);
fn acquired(size: usize) {
    let live = LIVE.fetch_add(size, Ordering::SeqCst) + size;
    PEAK.fetch_max(live, Ordering::SeqCst);
    ALLOCS.fetch_add(1, Ordering::SeqCst);
}
unsafe impl GlobalAlloc for CountingAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc(layout);
        if !p.is_null() {
            acquired(layout.size());
        }
        p
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc_zeroed(layout);
        if !p.is_null() {
            acquired(layout.size());
        }
        p
    }
    unsafe fn dealloc(&self, p: *mut u8, layout: Layout) {
        System.dealloc(p, layout);
        LIVE.fetch_sub(layout.size(), Ordering::SeqCst);
        FREES.fetch_add(1, Ordering::SeqCst);
    }
    unsafe fn realloc(&self, p: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        let q = System.realloc(p, layout, size);
        if !q.is_null() {
            if size >= layout.size() {
                let delta = size - layout.size();
                let live = LIVE.fetch_add(delta, Ordering::SeqCst) + delta;
                PEAK.fetch_max(live, Ordering::SeqCst);
            } else {
                LIVE.fetch_sub(layout.size() - size, Ordering::SeqCst);
            }
            FREES.fetch_add(1, Ordering::SeqCst);
            ALLOCS.fetch_add(1, Ordering::SeqCst);
        }
        q
    }
}
#[global_allocator]
static ALLOCATOR: CountingAllocator = CountingAllocator;

#[derive(Clone, Copy, Default)]
struct Snapshot {
    live: usize,
    peak: usize,
    allocs: usize,
    frees: usize,
}
impl Snapshot {
    fn take() -> Self {
        Self {
            live: LIVE.load(Ordering::SeqCst),
            peak: PEAK.load(Ordering::SeqCst),
            allocs: ALLOCS.load(Ordering::SeqCst),
            frees: FREES.load(Ordering::SeqCst),
        }
    }
    // Only call while all other threads are parked and allocation-free.
    fn start() -> Self {
        PEAK.store(LIVE.load(Ordering::SeqCst), Ordering::SeqCst);
        Self::take()
    }
    fn report(self, before: Self) -> Value {
        json!({"live_requested_bytes":self.live,"live_delta_bytes":self.live as i128-before.live as i128,"peak_requested_bytes":self.peak,"peak_above_start_bytes":self.peak.saturating_sub(before.live),"allocations":self.allocs-before.allocs,"deallocations":self.frees-before.frees})
    }
}
#[derive(Clone, Copy, Default)]
struct Phase {
    before: Snapshot,
    after: Snapshot,
}
fn phase<F: FnOnce() -> Result<(), String>>(f: F) -> Result<Phase, String> {
    let before = Snapshot::start();
    f()?;
    Ok(Phase {
        before,
        after: Snapshot::take(),
    })
}
struct Worker {
    state: AtomicUsize, // 0 starting, 1 parked, 2 result parked
    result: Mutex<Option<Result<Vec<u8>, String>>>,
}
fn wait_for(label: &str, mut condition: impl FnMut() -> bool) -> Result<(), String> {
    let deadline = Instant::now() + Duration::from_secs(30);
    while !condition() {
        if Instant::now() >= deadline {
            return Err(format!("timeout waiting for {label}"));
        }
        std::thread::sleep(Duration::from_millis(1));
    }
    Ok(())
}
fn run() -> Result<(), String> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 8 {
        return Err(
            "usage: shared_plan_probe PLAN BATCH THREADS SELECTIONS REPEATS RAW_OUTPUT REPORT.json"
                .into(),
        );
    }
    let threads: usize = args[3].parse().map_err(|_| "invalid threads")?;
    let count: usize = args[4].parse().map_err(|_| "invalid selections")?;
    let repeats: usize = args[5].parse().map_err(|_| "invalid repeats")?;
    if !(1..=4).contains(&threads) || !(1..=16).contains(&count) || !(1..=8).contains(&repeats) {
        return Err("threads must be 1..4, selections 1..16, repeats 1..8".into());
    }
    // Refuse overwrite before starting the workload.
    let mut raw = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&args[6])
        .map_err(|e| e.to_string())?;
    let report_file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&args[7])
        .map_err(|e| e.to_string())?;
    let plan_bytes = std::fs::read(&args[1]).map_err(|e| e.to_string())?;
    let batch = Arc::new(std::fs::read(&args[2]).map_err(|e| e.to_string())?);
    let v: Value = serde_json::from_slice(&batch).map_err(|e| e.to_string())?;
    let outputs: Vec<String> = v["outputs"]
        .as_array()
        .ok_or("outputs must be array")?
        .iter()
        .map(|v| v.as_str().map(str::to_owned).ok_or("invalid output"))
        .collect::<Result<_, _>>()?;
    drop(v);
    let mut selections: Vec<PreparedSelection> = Vec::with_capacity(count);
    let mut clones: Vec<PreparedSelection> = Vec::with_capacity(threads);
    let mut plan = None;
    let mut phases = [Phase::default(); 7];
    let baseline = Snapshot::take();
    phases[0] = phase(|| {
        plan = Some(PreparedPlan::from_json(&plan_bytes)?);
        Ok(())
    })?;
    phases[1] = phase(|| {
        for _ in 0..count {
            selections.push(plan.as_ref().unwrap().select(&outputs)?);
        }
        Ok(())
    })?;
    phases[2] = phase(|| {
        for i in 0..threads {
            clones.push(selections[i % count].clone());
        }
        Ok(())
    })?;
    phases[3] = phase(|| {
        drop(plan.take());
        Ok(())
    })?;
    phases[4] = phase(|| {
        selections.clear();
        Ok(())
    })?;
    phases[5] = phase(|| {
        for _ in 0..repeats {
            let p = PreparedPlan::from_json(&plan_bytes)?;
            let s = p.select(&outputs)?;
            drop(p);
            drop(s);
        }
        Ok(())
    })?;
    let gate = Arc::new(AtomicUsize::new(0));
    let workers: Vec<_> = (0..threads)
        .map(|_| {
            Arc::new(Worker {
                state: AtomicUsize::new(0),
                result: Mutex::new(None),
            })
        })
        .collect();
    let mut handles = Vec::with_capacity(threads);
    let startup_before = Snapshot::start();
    for (selection, worker) in clones.drain(..).zip(&workers) {
        let worker = Arc::clone(worker);
        let gate = Arc::clone(&gate);
        let batch = Arc::clone(&batch);
        handles.push(std::thread::spawn(move || {
            let token = CancellationToken::new();
            worker.state.store(1, Ordering::SeqCst);
            while gate.load(Ordering::SeqCst) == 0 {
                std::thread::yield_now();
            }
            if gate.load(Ordering::SeqCst) == 1 {
                let result = selection
                    .evaluate_batch_json(&batch, &token)
                    .map_err(|e| e.to_string());
                *worker.result.lock().unwrap() = Some(result);
            }
            drop(selection);
            worker.state.store(2, Ordering::SeqCst);
            while gate.load(Ordering::SeqCst) == 1 {
                std::thread::yield_now();
            }
        }));
    }
    wait_for("worker startup", || {
        workers.iter().all(|w| w.state.load(Ordering::SeqCst) == 1)
    })?;
    let parked = Snapshot::take();
    let concurrent_before = Snapshot::start();
    gate.store(1, Ordering::SeqCst);
    wait_for("worker evaluations", || {
        workers.iter().all(|w| w.state.load(Ordering::SeqCst) == 2)
    })?;
    let concurrent_after = Snapshot::take();
    gate.store(2, Ordering::SeqCst);
    wait_for("worker teardown", || {
        handles.iter().all(|h| h.is_finished())
    })?;
    for h in handles {
        h.join().map_err(|_| "worker panic")?;
    }
    let after_join = Snapshot::take();
    let mut results = Vec::with_capacity(threads);
    for worker in &workers {
        results.push(
            worker
                .result
                .lock()
                .map_err(|_| "worker lock poisoned")?
                .take()
                .ok_or("missing worker result")??,
        );
    }
    if results.iter().any(|r| r != &results[0]) {
        return Err("results differ".into());
    }
    let hash = Sha256::digest(&results[0]);
    let result_len = results[0].len();
    let retained_result_capacity_bytes: usize = results.iter().map(Vec::capacity).sum();
    // Each retained result belongs to the caller. The process holds no copy of the reference output.
    use std::io::Write;
    raw.write_all(&results[0]).map_err(|e| e.to_string())?;
    phases[6] = phase(|| {
        results.clear();
        Ok(())
    })?;
    drop(results);
    drop(workers);
    drop(gate);
    let final_snapshot = Snapshot::take();
    // Process lifetime status, sampled after the requested-size measurements.
    let status = std::fs::read_to_string("/proc/self/status").ok().map(|s| {
        s.lines()
            .filter(|x| x.starts_with("VmRSS:") || x.starts_with("VmHWM:"))
            .map(str::to_owned)
            .collect::<Vec<_>>()
    });
    let names = [
        "load",
        "independent_selections",
        "clone_selections",
        "drop_plan",
        "drop_original_selections",
        "reload_select_drop",
        "drop_results",
    ];
    let phase_values: Vec<_> = names
        .iter()
        .zip(phases)
        .map(|(name, p)| json!({"phase":name,"measurement":p.after.report(p.before)}))
        .collect();
    let report = json!({"schema":"beatwright.shared_plan_probe_v1","scope":"native caller-owned PreparedSelection snapshots; no OwnedRegistry admission or resource policy qualification","limitations":"logical requested-size event trace at System call boundaries, not physical simultaneity; excludes allocator metadata, pages, thread stacks and mappings, and realloc internal overlap; peak is process-wide; simultaneous release does not prove kernel overlap; startup and parked baselines are separate; final delta may include retained thread runtime overhead; Linux RSS and HWM are process lifetime observations, not per-phase measurements, and include thread stacks and instrumentation; no total resource bound is established; timing and scheduling are observational","threads":threads,"selections":count,"reload_repeats":repeats,"baseline_requested_bytes":baseline.live,"final_requested_bytes":final_snapshot.live,"final_live_delta_from_baseline":final_snapshot.live as i128-baseline.live as i128,"phases":phase_values,"thread_startup":parked.report(startup_before),"parked_requested_bytes":parked.live,"concurrent_interval":concurrent_after.report(concurrent_before),"after_join_requested_bytes":after_join.live,"post_join_live_delta_from_concurrent_end_bytes":after_join.live as i128-concurrent_after.live as i128,"clones_share_selection_arrays":true,"result_len":result_len,"retained_result_capacity_bytes":retained_result_capacity_bytes,"result_sha256":hash.iter().map(|byte| format!("{byte:02x}")).collect::<String>(),"all_results_equal_after_plan_and_selection_drop":true,"raw_output_written":true,"linux_process_status_after_measurement":status});
    serde_json::to_writer_pretty(report_file, &report).map_err(|e| e.to_string())?;
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1);
    }
}
