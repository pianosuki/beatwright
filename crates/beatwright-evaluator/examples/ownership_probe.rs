//! Internal probe for serial native ownership. It measures resource use and defines no policy.
use beatwright_evaluator::{CancellationToken, OwnedKind, OwnedRegistry};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::alloc::{GlobalAlloc, Layout, System};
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
}
#[derive(Clone, Copy, Default)]
struct Phase {
    before: Snapshot,
    after: Snapshot,
    nanos: u128,
    counts: (usize, usize, usize),
}
fn counts(owners: &[OwnedRegistry]) -> (usize, usize, usize) {
    owners.iter().fold((0, 0, 0), |a, o| {
        let b = o.counts();
        (a.0 + b.0, a.1 + b.1, a.2 + b.2)
    })
}
fn phase<F>(owners: &mut Vec<OwnedRegistry>, f: F) -> Result<Phase, String>
where
    F: FnOnce(&mut Vec<OwnedRegistry>) -> Result<(), String>,
{
    let before = Snapshot::start();
    let start = Instant::now();
    f(owners)?;
    let nanos = start.elapsed().as_nanos();
    let after = Snapshot::take();
    Ok(Phase {
        before,
        after,
        nanos,
        counts: counts(owners),
    })
}
fn phase_json(name: &str, p: Phase) -> Value {
    json!({"phase": name, "elapsed_ns": p.nanos.to_string(),
        "live_requested_bytes": p.after.live,
        "live_delta_bytes": p.after.live as i128 - p.before.live as i128,
        "peak_requested_bytes": p.after.peak,
        "peak_above_start_bytes": p.after.peak.saturating_sub(p.before.live),
        "allocations": p.after.allocs - p.before.allocs,
        "deallocations": p.after.frees - p.before.frees,
        "registry_counts_after": {"plans": p.counts.0, "selections": p.counts.1, "results": p.counts.2}})
}
fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() != 6 {
        return Err(
            "usage: ownership_probe PLAN.json BATCH.json OWNERS PLANS_PER_OWNER REPORT.json".into(),
        );
    }
    let owner_count: usize = args[3].parse().map_err(|_| "invalid owner count")?;
    let plans_per_owner: usize = args[4]
        .parse()
        .map_err(|_| "invalid plans-per-owner count")?;
    if !(1..=8).contains(&owner_count) || !(1..=16).contains(&plans_per_owner) {
        return Err("owners must be in [1,8] and plans per owner in [1,16]".into());
    }
    let total = owner_count * plans_per_owner;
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
    let token = CancellationToken::new();
    let mut owners = Vec::with_capacity(owner_count);
    let mut plans = Vec::with_capacity(total);
    let mut selections = Vec::with_capacity(total);
    let mut results = Vec::with_capacity(total);
    let mut copies: Vec<Vec<u8>> = Vec::with_capacity(total);
    let baseline = Snapshot::take();
    let mut observations = [Phase::default(); 10];
    observations[0] = phase(&mut owners, |owners| {
        for _ in 0..owner_count {
            owners.push(OwnedRegistry::new()?);
        }
        Ok(())
    })?;
    observations[1] = phase(&mut owners, |owners| {
        for owner in owners.iter() {
            for _ in 0..plans_per_owner {
                plans.push(owner.load(&plan_bytes)?);
            }
        }
        Ok(())
    })?;
    observations[2] = phase(&mut owners, |owners| {
        for (i, plan) in plans.iter().enumerate() {
            selections.push(owners[i / plans_per_owner].select(plan, &outputs)?);
        }
        Ok(())
    })?;
    observations[3] = phase(&mut owners, |owners| {
        for (i, plan) in plans.drain(..).enumerate() {
            owners[i / plans_per_owner].drop_handle(&plan, OwnedKind::Plan)?;
        }
        Ok(())
    })?;
    observations[4] = phase(&mut owners, |owners| {
        for (i, selection) in selections.iter().enumerate() {
            results.push(
                owners[i / plans_per_owner]
                    .evaluate(selection, &batch, &token)
                    .map_err(|e| e.to_string())?,
            );
        }
        Ok(())
    })?;
    observations[5] = phase(&mut owners, |owners| {
        for (i, result) in results.iter().enumerate() {
            copies.push(owners[i / plans_per_owner].read_result(result)?);
        }
        Ok(())
    })?;
    // All copies are retained and charged above. No hidden reference copy is made.
    if copies.iter().any(|bytes| bytes != &copies[0]) {
        return Err("result copies differ".into());
    }
    let result_len = copies[0].len();
    let result_sha256 = Sha256::digest(&copies[0]);
    observations[6] = phase(&mut owners, |owners| {
        for (i, selection) in selections.drain(..).enumerate() {
            owners[i / plans_per_owner].drop_handle(&selection, OwnedKind::Selection)?;
        }
        Ok(())
    })?;
    observations[7] = phase(&mut owners, |owners| {
        for (i, result) in results.drain(..).enumerate() {
            owners[i / plans_per_owner].drop_handle(&result, OwnedKind::Result)?;
        }
        Ok(())
    })?;
    observations[8] = phase(&mut owners, |owners| {
        owners.clear();
        Ok(())
    })?;
    if copies.iter().any(|bytes| bytes != &copies[0]) || Sha256::digest(&copies[0]) != result_sha256
    {
        return Err("retained copies changed after disposal".into());
    }
    observations[9] = phase(&mut owners, |_| {
        copies.clear();
        Ok(())
    })?;
    let final_snapshot = Snapshot::take();
    // OS status and JSON construction happen after all measured phases.
    let status = std::fs::read_to_string("/proc/self/status").ok().map(|s| {
        s.lines()
            .filter(|x| x.starts_with("VmRSS:") || x.starts_with("VmHWM:"))
            .map(str::to_string)
            .collect::<Vec<_>>()
    });
    let names = [
        "owner_construction",
        "load",
        "select",
        "drop_plans",
        "evaluate",
        "read_copies",
        "drop_selections",
        "drop_results",
        "drop_owners",
        "drop_copies",
    ];
    let phases: Vec<_> = names
        .iter()
        .zip(observations)
        .map(|(name, p)| phase_json(name, p))
        .collect();
    let report = json!({
        "schema": "beatwright.native_ownership_probe_v1",
        "scope": "serial native requested allocator sizes, not RSS, concurrency or a resource policy qualification",
        "limitations": "allocator metadata, retained pages, stacks, mappings and transient overlap inside System.realloc excluded; input, output IDs, token and preallocated handle slots are baseline; handle strings are allocated and dropped in their respective phases; hash and comparison occur between phases; OS status and report allocation occur after measurement; timings are instrumented observations",
        "owners": owner_count, "plans_per_owner": plans_per_owner, "plan_bytes": plan_bytes.len(), "batch_bytes": batch.len(),
        "baseline_requested_bytes": baseline.live,
        "final_live_delta_from_baseline": final_snapshot.live as i128 - baseline.live as i128,
        "result_len": result_len, "result_sha256": result_sha256.iter().map(|byte| format!("{byte:02x}")).collect::<String>(),
        "all_result_copies_equal": true, "copies_verified_after_owner_disposal": true, "phases": phases, "linux_process_status_after_measurement": status
    });
    let file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&args[5])
        .map_err(|e| e.to_string())?;
    serde_json::to_writer_pretty(file, &report).map_err(|e| e.to_string())?;
    Ok(())
}
fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
