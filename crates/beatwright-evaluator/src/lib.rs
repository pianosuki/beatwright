//! Evaluate prepared exact-time fixtures. The experimental JSON protocol can change.
use num_bigint::BigInt;
use num_rational::BigRational;
use num_traits::{Signed, Zero};
use serde::Deserialize;
use serde_json::{json, Value as Json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};

const MAX_BYTES: usize = 8_388_608;

#[derive(Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Policy {
    max_plan_bytes: usize,
    max_batch_bytes: usize,
    max_instructions: usize,
    max_curves: usize,
    max_clocks: usize,
    max_bindings: usize,
    max_steps: usize,
    max_outputs: usize,
    max_queries: usize,
    max_selected_outputs: usize,
    max_source_frames: usize,
    max_text_bytes: usize,
    max_exact_bits: usize,
    max_intermediate_bits: usize,
    max_result_values: usize,
    max_instruction_evaluations: usize,
    max_result_bytes: usize,
}
impl Policy {
    fn fixed() -> Self {
        Self {
            max_plan_bytes: MAX_BYTES,
            max_batch_bytes: MAX_BYTES,
            max_instructions: 100_000,
            max_curves: 10_000,
            max_clocks: 10_000,
            max_bindings: 10_000,
            max_steps: 100_000,
            max_outputs: 10_000,
            max_queries: 4_096,
            max_selected_outputs: 10_000,
            max_source_frames: 200_000,
            max_text_bytes: 4_096,
            max_exact_bits: 4_096,
            max_intermediate_bits: 16_384,
            max_result_values: 100_000,
            max_instruction_evaluations: 1_000_000,
            max_result_bytes: MAX_BYTES,
        }
    }
}

pub mod alpha_paint;
pub mod backing_grid;
mod device_grid_compositor;
mod ordered_diagnostic;
pub mod path_paint;
pub mod png_source;
pub mod raster_bridge;
pub mod raster_operators;
pub mod raster_owner;
pub mod raster_storage;
pub mod raster_wire;
pub mod rectangle_raster;
pub use ordered_diagnostic::ordered_diagnostic;
mod fitted_image;
mod image_sampler;
mod sampler_session;
pub use image_sampler::{diagnostic_image_sample, diagnostic_image_sample_cancellable};
pub use resources::{SamplerLimits, SamplerUse};
pub use sampler_session::{
    SamplerResult, SamplerSession, SamplerSource, SamplerStorageLease, SamplerWorkLease,
};

mod exact;
use exact::*;

#[derive(Clone, Deserialize)]
#[serde(tag = "type", deny_unknown_fields)]
enum WireValue {
    #[serde(rename = "scalar")]
    Scalar { bits: String },
    #[serde(rename = "vec2")]
    Vec2 { x: String, y: String },
    #[serde(rename = "angle")]
    Angle { radians: String },
    #[serde(rename = "color")]
    Color {
        r: String,
        g: String,
        b: String,
        a: String,
        space: String,
    },
    #[serde(rename = "point")]
    Point { space: String, x: String, y: String },
    #[serde(rename = "vector")]
    Vector { space: String, x: String, y: String },
    #[serde(rename = "map")]
    Map {
        source: String,
        destination: String,
        a: String,
        b: String,
        c: String,
        d: String,
        tx: String,
        ty: String,
    },
}
#[derive(Clone)]
enum Val {
    Scalar(f64),
    Vec2(f64, f64),
    Angle(f64),
    Color([f64; 4], ColorSpace),
    Point(String, f64, f64),
    Vector(String, f64, f64),
    Map(String, String, [f64; 6]),
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum ColorSpace {
    LinearSrgb,
    EncodedSrgb,
}
impl ColorSpace {
    fn parse(value: &str) -> Result<Self, String> {
        match value {
            "linear_srgb" => Ok(Self::LinearSrgb),
            "encoded_srgb" => Ok(Self::EncodedSrgb),
            _ => Err("invalid color space".into()),
        }
    }
    fn as_str(self) -> &'static str {
        match self {
            Self::LinearSrgb => "linear_srgb",
            Self::EncodedSrgb => "encoded_srgb",
        }
    }
}
impl WireValue {
    fn decode(&self, spaces: &HashSet<String>) -> Result<Val, String> {
        Ok(match self {
            Self::Scalar { bits: b } => Val::Scalar(bits(b)?),
            Self::Vec2 { x, y } => Val::Vec2(bits(x)?, bits(y)?),
            Self::Angle { radians } => Val::Angle(bits(radians)?),
            Self::Color { r, g, b, a, space } => {
                let space = ColorSpace::parse(space)?;
                let channels = [bits(r)?, bits(g)?, bits(b)?, bits(a)?];
                if channels.iter().any(|x| !(0.0..=1.0).contains(x)) {
                    return Err("color channel outside [0,1]".into());
                }
                Val::Color(channels, space)
            }
            Self::Point { space, x, y } => {
                if !spaces.contains(space) {
                    return Err("undeclared point space".into());
                }
                Val::Point(space.clone(), bits(x)?, bits(y)?)
            }
            Self::Vector { space, x, y } => {
                if !spaces.contains(space) {
                    return Err("undeclared vector space".into());
                }
                Val::Vector(space.clone(), bits(x)?, bits(y)?)
            }
            Self::Map {
                source,
                destination,
                a,
                b,
                c,
                d,
                tx,
                ty,
            } => {
                if !spaces.contains(source) || !spaces.contains(destination) {
                    return Err("undeclared map space".into());
                }
                Val::Map(
                    source.clone(),
                    destination.clone(),
                    [bits(a)?, bits(b)?, bits(c)?, bits(d)?, bits(tx)?, bits(ty)?],
                )
            }
        })
    }
}
impl Val {
    fn equal_value(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Scalar(a), Self::Scalar(b)) | (Self::Angle(a), Self::Angle(b)) => a == b,
            (Self::Vec2(ax, ay), Self::Vec2(bx, by)) => ax == bx && ay == by,
            (Self::Color(a, sa), Self::Color(b, sb)) => {
                sa == sb && a.iter().zip(b).all(|(x, y)| x == y)
            }
            _ => false,
        }
    }
    fn wire(&self) -> Result<Json, String> {
        Ok(match self {
            Self::Scalar(x) => json!({"type":"scalar","bits":hex(*x)?}),
            Self::Vec2(x, y) => json!({"type":"vec2","x":hex(*x)?,"y":hex(*y)?}),
            Self::Angle(radians) => json!({"type":"angle","radians":hex(*radians)?}),
            Self::Color(channels, space) => {
                json!({"type":"color","r":hex(channels[0])?,"g":hex(channels[1])?,"b":hex(channels[2])?,"a":hex(channels[3])?,"space":space.as_str()})
            }
            Self::Point(space, x, y) => {
                json!({"type":"point","space":space,"x":hex(*x)?,"y":hex(*y)?})
            }
            Self::Vector(space, x, y) => {
                json!({"type":"vector","space":space,"x":hex(*x)?,"y":hex(*y)?})
            }
            Self::Map(source, destination, m) => {
                json!({"type":"map","source":source,"destination":destination,"a":hex(m[0])?,"b":hex(m[1])?,"c":hex(m[2])?,"d":hex(m[3])?,"tx":hex(m[4])?,"ty":hex(m[5])?})
            }
        })
    }
    fn kind(&self) -> (&'static str, Option<&str>, Option<&str>) {
        match self {
            Self::Scalar(_) => ("scalar", None, None),
            Self::Vec2(..) => ("vec2", None, None),
            Self::Angle(..) => ("angle", None, None),
            Self::Color(..) => ("color", None, None),
            Self::Point(s, ..) => ("point", Some(s), None),
            Self::Vector(s, ..) => ("vector", Some(s), None),
            Self::Map(s, d, ..) => ("map", Some(s), Some(d)),
        }
    }
    fn color_space(&self) -> Option<&str> {
        match self {
            Self::Color(_, space) => Some(space.as_str()),
            _ => None,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Domain {
    id: String,
    unit: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Step {
    start: Rat,
    value: WireValue,
    source: Option<Json>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tween {
    start: Rat,
    end: Rat,
    #[serde(rename = "from")]
    from_value: WireValue,
    to: WireValue,
    ease: String,
    source: Option<Json>,
    ordinal: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Curve {
    id: String,
    domain: String,
    default: WireValue,
    steps: Vec<Step>,
    #[serde(default)]
    tweens: Vec<Tween>,
    context: Vec<Json>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Clock {
    id: String,
    source_domain: String,
    destination_domain: String,
    start_ms: Rat,
    end_ms: Rat,
    duration: Rat,
    source_start: Rat,
    source_rate: Rat,
    source_extent: Rat,
    start_side: String,
    end_side: String,
    context: Vec<Json>,
    unit: Option<String>,
    tempo: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LocalClock {
    id: String,
    source_domain: String,
    destination_domain: String,
    unit: String,
    duration: Rat,
    source_start: Rat,
    source_rate: Rat,
    source_extent: Rat,
    start_side: String,
    end_side: String,
    context: Vec<Json>,
}
#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Tempo {
    id: String,
    tempos: Vec<TempoEvent>,
    meters: Vec<MeterEvent>,
    extrapolate_before: bool,
    extrapolate_after: bool,
    context: Vec<Json>,
}
#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct TempoEvent {
    at_ms: Rat,
    quarter_ms: Rat,
}
#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct MeterEvent {
    at_ms: Rat,
    numerator: String,
    denominator: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Binding {
    id: String,
    curve: String,
    clock: Option<String>,
    kind: Option<String>,
    view: Option<String>,
    context: Vec<Json>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ty {
    kind: String,
    source: Option<String>,
    destination: Option<String>,
    color_space: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct QDomain {
    local_domain: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Operand {
    address: String,
    slot: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Instruction {
    slot: usize,
    id: String,
    ordinal: usize,
    op: String,
    #[serde(rename = "type")]
    ty: Ty,
    query: Option<QDomain>,
    operands: Vec<Operand>,
    context: Vec<Json>,
    constant: Option<WireValue>,
    binding: Option<String>,
    space: Option<String>,
    kind: Option<String>,
    operator: Option<String>,
    source: Option<String>,
    destination: Option<String>,
    minimum_rcond: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Output {
    id: String,
    slot: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    format: String,
    version: u32,
    profile: String,
    numerical_profile: Option<String>,
    clock_profile: Option<String>,
    policy: Policy,
    author_payload: String,
    author_sha256: String,
    spaces: Vec<String>,
    domains: Vec<Domain>,
    curves: Vec<Curve>,
    clocks: Vec<Clock>,
    #[serde(default)]
    local_clocks: Vec<LocalClock>,
    #[serde(default)]
    tempos: Vec<Tempo>,
    bindings: Vec<Binding>,
    instructions: Vec<Instruction>,
    outputs: Vec<Output>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    format: String,
    version: u32,
    outputs: Vec<String>,
    queries: Vec<Query>,
}
#[derive(Deserialize)]
#[serde(tag = "kind", deny_unknown_fields)]
enum Query {
    #[serde(rename = "global")]
    Global { time: Rat, side: Option<String> },
    #[serde(rename = "local")]
    Local {
        domain: String,
        unit: String,
        time: Rat,
        side: Option<String>,
    },
}

fn digest_hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(bytes.len() * 2);
    for &byte in bytes {
        result.push(DIGITS[usize::from(byte >> 4)] as char);
        result.push(DIGITS[usize::from(byte & 15)] as char);
    }
    result
}

fn digest(bytes: &[u8]) -> String {
    digest_hex(&Sha256::digest(bytes))
}
fn unique<'a>(ids: impl Iterator<Item = &'a String>, name: &str) -> Result<(), String> {
    let mut seen = HashSet::new();
    for id in ids {
        identifier(id)?;
        if !seen.insert(id) {
            return Err(format!("duplicate {name} ID"));
        }
    }
    Ok(())
}
fn identifier(id: &str) -> Result<(), String> {
    if id.is_empty() || id.len() > 4096 || id.trim() != id || id.chars().any(|c| c.is_control()) {
        Err("invalid identity text".into())
    } else {
        Ok(())
    }
}
fn path(path: &str) -> Result<(), String> {
    if path.is_empty() || path.len() > 4096 {
        return Err("invalid source path".into());
    }
    for part in path.split('/') {
        if part.is_empty()
            || part == "."
            || part == ".."
            || part.ends_with('.')
            || part.ends_with(' ')
            || part.chars().any(|c| c < ' ' || "<>:\"\\|?*".contains(c))
        {
            return Err("invalid source path".into());
        }
        let stem = part.split('.').next().unwrap_or("").to_uppercase();
        let reserved_port = stem
            .strip_prefix("COM")
            .or_else(|| stem.strip_prefix("LPT"))
            .is_some_and(|suffix| {
                matches!(
                    suffix,
                    "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
                )
            });
        if ["CON", "PRN", "AUX", "NUL"].contains(&stem.as_str()) || reserved_port {
            return Err("reserved source path".into());
        }
    }
    Ok(())
}
fn side(s: &str) -> Result<(), String> {
    if s == "left" || s == "right" {
        Ok(())
    } else {
        Err("invalid side".into())
    }
}

mod author;
mod clocks;
mod decode;
mod owned;
mod resources;
pub use decode::{DecodeLimitsV1, DECODE_PROFILE_V1};
mod runtime;
pub use owned::{OwnedKind, OwnedRegistry};
pub use resources::{
    ResourceDomain, ResourceLimitsV1, ResourceSnapshotV1, ResourceUseV1, RESOURCE_DOMAIN_PROFILE_V1,
};
#[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
mod wasm_owned;
#[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
mod wasm_raster;
mod wire;
pub use runtime::{
    evaluate_json, CancellationToken, EvaluationError, PreparationPhase, PreparedPlan,
    PreparedSelection,
};

#[cfg(test)]
mod tests {
    use super::*;
    const PLAN: &[u8] = include_bytes!("../tests/fixtures/plan.json");
    const BATCH: &[u8] = include_bytes!("../tests/fixtures/batch.json");
    #[test]
    fn exact_boundary_and_atomic_failure_match_independent_fixture() {
        let actual: Json = serde_json::from_slice(&evaluate_json(PLAN, BATCH).unwrap()).unwrap();
        let expected: Json =
            serde_json::from_slice(include_bytes!("../tests/fixtures/expected.json")).unwrap();
        assert_eq!(actual, expected);
    }
    #[test]
    fn rejects_forged_constant_even_with_matching_author_hash() {
        let mut plan: Json = serde_json::from_slice(PLAN).unwrap();
        plan["instructions"][4]["constant"]["a"] = json!("4008000000000000");
        let result = evaluate_json(&serde_json::to_vec(&plan).unwrap(), BATCH);
        assert!(matches!(result,Err(ref e) if e.contains("author constant mismatch")));
    }
    #[test]
    fn rejects_alternate_topological_order_with_same_author_identity() {
        let mut plan: Json = serde_json::from_slice(PLAN).unwrap();
        plan["instructions"].as_array_mut().unwrap().swap(0, 1);
        plan["instructions"][0]["slot"] = json!(0);
        plan["instructions"][1]["slot"] = json!(1);
        plan["instructions"][2]["operands"][0]["slot"] = json!(1);
        plan["instructions"][2]["operands"][1]["slot"] = json!(0);
        let result = evaluate_json(&serde_json::to_vec(&plan).unwrap(), BATCH);
        assert!(matches!(result,Err(ref e) if e.contains("authored DFS order")));
    }
    #[test]
    fn accepts_authored_forward_references_in_canonical_dfs_order() {
        let actual: Json = serde_json::from_slice(
            &evaluate_json(
                include_bytes!("../tests/fixtures/forward-plan.json"),
                include_bytes!("../tests/fixtures/forward-batch.json"),
            )
            .unwrap(),
        )
        .unwrap();
        let expected: Json =
            serde_json::from_slice(include_bytes!("../tests/fixtures/forward-expected.json"))
                .unwrap();
        assert_eq!(actual, expected);
    }
    #[test]
    fn malformed_query_is_request_error_before_any_output() {
        let mut batch: Json = serde_json::from_slice(BATCH).unwrap();
        batch["queries"][1].as_object_mut().unwrap().remove("side");
        assert!(evaluate_json(PLAN, &serde_json::to_vec(&batch).unwrap())
            .unwrap_err()
            .contains("missing or unknown JSON field"));
    }
    #[test]
    fn unicode_source_paths_do_not_panic() {
        assert!(path("éé.py").is_ok());
        assert!(path("🌊.py").is_ok());
        assert!(path("../escape.py").is_err());
        assert!(path("COM¹.txt").is_err());
    }
}
