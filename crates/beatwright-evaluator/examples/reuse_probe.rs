//! Internal measurement helper for native runs. It defines no engine resource policy.
use beatwright_evaluator::{CancellationToken, PreparedPlan};
use serde_json::{json, Value};
use std::alloc::{GlobalAlloc, Layout, System};
use std::io::Write;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

struct CountingAllocator;
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);
static ALLOCS: AtomicUsize = AtomicUsize::new(0);
static FREES: AtomicUsize = AtomicUsize::new(0);

fn acquired(size: usize) {
    let live = LIVE.fetch_add(size, Ordering::Relaxed) + size;
    PEAK.fetch_max(live, Ordering::Relaxed);
    ALLOCS.fetch_add(1, Ordering::Relaxed);
}

// Instrument requested System allocation sizes. This excludes allocator headers,
// retained allocator pages, stacks and mappings. No allocation occurs in hooks.
unsafe impl GlobalAlloc for CountingAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let ptr = System.alloc(layout);
        if !ptr.is_null() {
            acquired(layout.size());
        }
        ptr
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        let ptr = System.alloc_zeroed(layout);
        if !ptr.is_null() {
            acquired(layout.size());
        }
        ptr
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        System.dealloc(ptr, layout);
        LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        FREES.fetch_add(1, Ordering::Relaxed);
    }
    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        let result = System.realloc(ptr, layout, size);
        if !result.is_null() {
            LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
            FREES.fetch_add(1, Ordering::Relaxed);
            acquired(size);
        }
        result
    }
}

#[global_allocator]
static ALLOCATOR: CountingAllocator = CountingAllocator;

#[derive(Clone, Copy)]
struct Snapshot {
    live: usize,
    peak: usize,
    allocs: usize,
    frees: usize,
}
impl Snapshot {
    fn take() -> Self {
        Self {
            live: LIVE.load(Ordering::Relaxed),
            peak: PEAK.load(Ordering::Relaxed),
            allocs: ALLOCS.load(Ordering::Relaxed),
            frees: FREES.load(Ordering::Relaxed),
        }
    }
    fn start() -> Self {
        PEAK.store(LIVE.load(Ordering::Relaxed), Ordering::Relaxed);
        Self::take()
    }
    fn delta(self, before: Self, nanos: u128) -> Value {
        json!({
            "elapsed_ns":nanos.to_string(),
            "live_requested_bytes":self.live,
            "live_delta_bytes":self.live as i128 - before.live as i128,
            "peak_requested_bytes":self.peak,
            "peak_above_start_bytes":self.peak.saturating_sub(before.live),
            "allocations":self.allocs-before.allocs,
            "deallocations":self.frees-before.frees
        })
    }
}

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 5 {
        return Err("usage: reuse_probe PLAN.json BATCH.json REPEATS REPORT.json".into());
    }
    let repeats: usize = args[3].parse().map_err(|_| "invalid repeat count")?;
    if !(1..=10_000).contains(&repeats) {
        return Err("repeat count must be in [1,10000]".into());
    }
    let plan_bytes = std::fs::read(&args[1]).map_err(|e| e.to_string())?;
    let batch = std::fs::read(&args[2]).map_err(|e| e.to_string())?;
    let batch_value: Value = serde_json::from_slice(&batch).map_err(|e| e.to_string())?;
    let outputs: Vec<String> = batch_value["outputs"]
        .as_array()
        .ok_or("outputs must be an array")?
        .iter()
        .map(|x| x.as_str().map(str::to_string).ok_or("invalid output"))
        .collect::<Result<_, _>>()?;
    drop(batch_value);
    let cancel = CancellationToken::new();
    let mut stdout = std::io::stdout();
    // Force lazy stdio initialization outside measured engine ownership.
    stdout.write_all(b"\n").map_err(|e| e.to_string())?;
    stdout.flush().map_err(|e| e.to_string())?;
    let baseline = Snapshot::start();
    let start = Instant::now();
    let plan = PreparedPlan::from_json(&plan_bytes)?;
    let plan_ns = start.elapsed().as_nanos();
    let loaded = Snapshot::take();
    let selection_before = Snapshot::start();
    let start = Instant::now();
    let selection = plan.select(&outputs)?;
    let selection_ns = start.elapsed().as_nanos();
    let selected = Snapshot::take();
    drop(plan);
    let dropped_plan = Snapshot::take();
    let first_before = Snapshot::start();
    let start = Instant::now();
    let first = selection
        .evaluate_batch_json(&batch, &cancel)
        .map_err(|e| e.to_string())?;
    let first_ns = start.elapsed().as_nanos();
    let first_after = Snapshot::take();
    let retained_len = first.len();
    let retained_capacity = first.capacity();
    let repeat_before = Snapshot::start();
    let start = Instant::now();
    for _ in 0..repeats {
        let next = selection
            .evaluate_batch_json(&batch, &cancel)
            .map_err(|e| e.to_string())?;
        if next != first {
            return Err("repeated result changed".into());
        }
    }
    let repeat_ns = start.elapsed().as_nanos();
    let repeat_after = Snapshot::take();
    drop(selection);
    let dropped_selection = Snapshot::take();
    // Write the still-owned result after dropping every plan/selection reference.
    stdout.write_all(&first).map_err(|e| e.to_string())?;
    drop(first);
    let dropped_result = Snapshot::take();
    let report = json!({
        "schema":"beatwright.native_reuse_probe_v1",
        "scope":"requested allocator bytes in one native process; not RSS, total memory, policy qualification or a performance guarantee",
        "realloc_peak_scope":"logical live requested sizes; excludes transient overlap inside System.realloc",
        "plan_bytes":plan_bytes.len(),"batch_bytes":batch.len(),"repeats":repeats,
        "baseline_requested_bytes":baseline.live,
        "load":loaded.delta(baseline,plan_ns),
        "select":selected.delta(selection_before,selection_ns),
        "after_plan_drop_requested_bytes":dropped_plan.live,
        "first_call":first_after.delta(first_before,first_ns),
        "repeat_calls":repeat_after.delta(repeat_before,repeat_ns),
        "retained_result_len":retained_len,"retained_result_capacity":retained_capacity,
        "after_selection_drop_requested_bytes":dropped_selection.live,
        "after_result_drop_requested_bytes":dropped_result.live,
        "final_live_delta_from_baseline":dropped_result.live as i128-baseline.live as i128,
        "linux_process_status":std::fs::read_to_string("/proc/self/status").ok().map(|s| s.lines().filter(|x|x.starts_with("VmRSS:")||x.starts_with("VmHWM:")).map(str::to_string).collect::<Vec<_>>()),
        "plan_retains_wire_and_decoded_runtime":true,
        "browser_ownership_qualified":false,"resource_profile_qualified":false
    });
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&args[4])
        .map_err(|e| e.to_string())?;
    serde_json::to_writer_pretty(&mut file, &report).map_err(|e| e.to_string())?;
    Ok(())
}
fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
