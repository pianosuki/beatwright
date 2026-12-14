# Exact-time evaluator JSON v1

Plans without `clock_profile` use the original millisecond-only subset. The
[conditional extension](#conditional-local-and-musical-clock-extension) defines
local bindings, domains, tempo tables and queries for plans with that profile.

The evaluator consumes disposable prepared fixtures. Author files have their own
format, and the fixture transport ABI can change. The native CLI reads one plan
JSON file and one batch JSON file and prints one result JSON object. Wasm
exposes the same byte-to-byte operation. The reader rejects duplicate or unknown
keys in any JSON object.

The reader caps plan and batch bytes at 8 MiB each. It accepts up to 100,000
instructions, 10,000 each of curves, bindings and clocks, and 100,000 steps in
total. The remaining caps are 10,000 outputs, 4,096 queries, 10,000 selected
outputs and 200,000 source frames. Text fields have a limit of 4,096 UTF-8
bytes. Exact integer components are limited to 4,096 bits, and intermediate
rational components to 16,384 bits. These limits are part of `policy` and plan
identity. Version 1 accepts only the fixed policy given here.

The plan root has `format: "beatwright.exact_fixture"`, `version: 1`,
`profile: "beatwright.signals_v1"`, `policy`, `author_payload` (the complete
author JSON as a UTF-8 string), `author_sha256` (lowercase hex SHA-256 of those
exact UTF-8 bytes), `numerical_profile` when required, `spaces` (ordered IDs),
`domains` (ordered `{id,unit}` objects, only `milliseconds` in v1), `curves`,
`clocks`, `bindings`, `instructions`, `outputs`. The author payload must parse
as the matching `beatwright.evaluation_program` v1/profile, and its table IDs,
operations, source contexts, references, constants, and output order must agree
with the derived fields. The reader rejects unsupported author operations and
curve segments even when unused. `numerical_profile` is required exactly as
`beatwright.libm_0_2_16_v1` if any instruction is `affine_components_v1`,
including an unused instruction, and must be absent otherwise. Component
rotation uses pinned libm 0.2.16 cosine and sine. Native and Wasm use the same
Rust numerical implementation. A difference in the last bit of a host Python
transcendental result can change a boundary status. Python comparisons of these
component graphs apply only within a separately declared geometry envelope.

`policy` is
`{ "max_plan_bytes":8388608, "max_batch_bytes":8388608, "max_instructions":100000, "max_curves":10000, "max_clocks":10000, "max_bindings":10000, "max_steps":100000, "max_outputs":10000, "max_queries":4096, "max_selected_outputs":10000, "max_source_frames":200000, "max_text_bytes":4096, "max_exact_bits":4096, "max_intermediate_bits":16384, "max_result_values":100000, "max_instruction_evaluations":1000000, "max_result_bytes":8388608 }`.

Every exact rational is
`{ "numerator":"signed decimal", "denominator":"positive decimal" }`, reduced
with positive denominator and canonical decimal spelling (`0/1`). No JSON
numeric timestamp is accepted. Every geometry f64 is a finite 16-digit lowercase
hexadecimal IEEE-754 bit string. This encoding preserves negative zero. Each
value object has one of these forms.

- `{type:"scalar",bits}`
- `{type:"vec2",x,y}`
- `{type:"angle",radians}`
- `{type:"color",r,g,b,a,space}`
- `{type:"point",space,x,y}`
- `{type:"vector",space,x,y}`
- `{type:"map",source,destination,a,b,c,d,tx,ty}`

Coordinate and coefficient fields are bit strings. Angle radians are unwrapped.
Color `space` is exactly `linear_srgb` or `encoded_srgb`, with every channel in
[0,1].

`curves` contains `{id,domain,default,steps,context}` in author order, with
optional `tweens`. Existing step-only plans may omit `tweens`. Each step is
`{start,value,source}` in ascending exact time order. Each tween is
`{start,end,from,to,ease,source,ordinal}` in ascending exact start order.
`ordinal` is its zero-based position in the authored `segments` array. The
reader compares every segment with the complete author payload, then merges
steps and tweens into one exact-time index. Each writer needs a distinct start
time. A tween cannot overlap the next writer, and its end may equal a step
start. The fixed `max_steps` policy counts steps and tweens together. The
millisecond-only subset accepts scalar, Vec2, Angle and Color curves and
`linear_v1`, `out_quad_v1`, `in_quint_v1`, `out_quint_v1`, and `in_out_sine_v1`
easing. All values in a curve must have the same type and, for Color, the same
explicit space. The evaluator mixes encoded channels without conversion.

`clocks` contains
`{id,source_domain,destination_domain,start_ms,end_ms,duration,source_start,source_rate,source_extent,start_side,end_side,context}`.
Each record is the complete resolved millisecond affine clock for a placed
binding. The required relations are `start_ms <= t <= end_ms`,
`duration = end_ms-start_ms > 0` and
`source = source_start + (t-start_ms)*source_rate`. The source range must lie
within `[0,source_extent]` and the rate must be nonzero. Both endpoint sides are
`left|right`. `bindings` contains `{id,curve,clock,context}` in author order and
accepts only placed bindings in v1. Local bindings and quarter-note clocks
require the conditional extension.

`instructions` is an array of
`{slot,id,ordinal,op,type,query,operands,context,...}` objects. Each operation
requires its specified fields. The reader rejects all others. `slot` is the
zero-based topological index. `ordinal` is the author signal index. `type` is
`{kind,source,destination,color_space}` with nulls for inapplicable fields.
`query` is null for query-independent instructions, including constant-only
chains, or `{local_domain:null}` for global query-dependent instructions. A
declared global query may lift a constant. Local query annotations require the
conditional extension, including in unused records. `operands` is an ordered
array of `{address,slot}`. The supported operations use these fields and ordered
operand addresses.

- `constant_v1` (`constant`)
- `binding_read_v1` (`binding`)
- `scalar_math_v1` (`operator:add|subtract|multiply|divide`, `left,right`)
- `pack_vec2_v1` (`x,y`)
- `radians_v1` (`value`)
- `spatial_v1` (`value`, `space`, `kind:point|vector`)
- `affine_components_v1` (`source,destination`,
  `position,pivot,angle,shear,scale`)
- `affine_coefficients_v1` (`source,destination`, `a,b,c,d,tx,ty`)
- `affine_compose_v1` (`parent,child`)
- `affine_mix_v1` (`first,second,progress`)
- `affine_apply_v1` (`transform,value`)
- `affine_inverse_v1` (`transform`, `minimum_rcond` as a finite IEEE-bit string
  in `[0,1)`)

All operands point to earlier slots. To preserve first-failure attribution, slot
order must match the author program's iterative DFS postorder. Visit signals in
author order and each operation's operands in declared address order. `outputs`
is an ordered array of `{id,slot}`. IDs, ordinals, operation tags, operand
addresses and source context must match the author payload. Source contexts are
the author codec's arrays of `{label,source:{path,line,column}}` frames, with
positive canonical integer strings for line and optional column. Every frame
requires a source span.

Scalar arithmetic follows ordinary binary64 operand order, preserves signed
zero, and refuses nonfinite results. `radians_v1` changes the value tag without
normalization. Spatial vectors and points carry distinct tags and spaces. A map
translates only points. Affine coefficients are `[a,b,c,d,tx,ty]` for column
vectors. Composition is parent times child, and each product and sum is checked
in authored operation order without fused multiply-add or reassociation.
Components compose translation, pivot translation, clockwise screen-coordinate
rotation, x-then-y shear, scale, and negative pivot translation in that order.
Coefficient mixing branches on coefficient signs and progress half, as in the
Python reference. Component animation is a separate operation. Inverse
normalizes the linear block, applies its conservative reciprocal-condition
lower-bound guard, then computes each checked coefficient and translation. The
reader validates every instruction, including unused ones. A query evaluates
only the selected-output closure and reports its first authored DFS failure
atomically.

The batch root is
`{ "format":"beatwright.exact_batch", "version":1, "outputs":[signal IDs in requested order], "queries":[...] }`.
Any signal, including an intermediate, may be selected. A global query is
`{kind:"global",time,side}`. A local query is
`{kind:"local",domain,unit:"milliseconds",time,side}`. `side` is
`null|"left"|"right"`. Malformed framing, tags, rational spelling and fields
reject the entire request before evaluation. A syntactically valid unknown local
domain is a per-query `query_domain` failure, including for empty output
selections. A known local domain succeeds when all selected outputs are
query-independent. Selecting a global-query-dependent output fails the query.
Selected outputs must be unique. Their count times the query count must be at
most 100,000.

The result root is
`{format:"beatwright.exact_result",version:1,author_sha256,plan_sha256,results:[...]}`.
`plan_sha256` is the lowercase SHA-256 of exact plan JSON bytes, so it includes
effective policy and lowered configuration. Each result is
`{query_index,status:"success",values:[{output,value}]}` or
`{query_index,status:"failure",failure:{category,output,output_index,signal_id,slot,op,context,cause}}`.
Values use the same typed IEEE-bit objects as plan constants. A domain failure
uses null output/node fields. A failing instruction uses the first topological
failure in the union of selected roots and the first requested affected root. A
query publishes all selected outputs together or returns no values. Later
queries run independently. `cause` is an ordered array of
`{category,detail,author_id,context}` objects, outermost first. Tween arithmetic
failures use `curve_arithmetic` and append curve and segment cause frames after
signal, binding, and placement. The segment frame adds `ordinal` and `source` to
identify the authored writer. Exact-resource failures within a selected tween
use `resource_limit` with the same curve and segment frames. Time-domain
sampling uses `time_domain`, scalar division by zero uses `division_by_zero`,
scalar nonfinite results and checked affine overflow use `nonfinite_result`,
affine inversion uses `structural_singular`, `numerical_singular`, or
`ill_conditioned` when applicable, mix progress outside [0,1] uses
`value_domain`, other exact arithmetic budget overflow uses `resource_limit`,
other signal failures use `signal_evaluation`, and an unknown or contradictory
local domain uses `query_domain`. Easing operates on exact rational progress
until f64 geometry, with correctly rounded exact fifth powers, f64
multiplication for squares, and pinned `libm` 0.2.16 for sine. Endpoints and
equal-valued tweens return their stored values directly.

The experimental raw Wasm exports that use linear-memory byte buffers are
`bw_alloc(len)`, `bw_free(ptr,len)`,
`bw_evaluate(plan_ptr,plan_len,batch_ptr,batch_len)`, `bw_result_len()`, and
`bw_result_free(ptr,len)`. Each pointer and exact length must match a live
allocation from this module. Invalid pointers or lengths return null or are
ignored without accessing memory. `bw_evaluate` returns a new owned UTF-8 result
buffer, or an owned `{"error":"..."}` JSON buffer for request/plan rejection. At
most eight buffers and 24 MiB of live buffers are admitted. The call is
synchronous. The caller owns each buffer until it frees it. The module ignores
invalid or repeated frees. `bw_evaluate` returns null with `bw_result_len()==0`
for invalid ownership or exhausted live-buffer allowance. Request or plan
rejection returns an owned error JSON buffer and ends the call. A query failure
allows later queries to run. The native Rust function returns
`Result<Vec<u8>, String>` and the CLI exits 1 with stderr on fatal rejection.
This wrapper is temporary and its ABI can change. The millisecond-only subset of
`beatwright.signals_v1` excludes local bindings, local query-dependent
instructions and quarter-note clocks.

## Reusable Rust core

The experimental safe Rust API exposes `PreparedPlan::from_json`, `select` and
`PreparedSelection::evaluate_batch_json`. A plan validates all records and owns
its typed runtime and indexes. A selection owns the immutable plan, ordered
roots, canonical dependency closure and first-affected-root attribution. Clones
share retained prepared data. Each call owns its registers and result bytes.
Dropping the original plan does not invalidate a selection or owned result.
Requests must repeat the selection's exact ordered output IDs. The original
one-shot function retains its combined framing/validation precedence.

`CancellationToken` is a one-way atomic signal. `EvaluationError::Cancelled` is
fatal for the request and returns no completed prefix. After a semantic query
failure, later queries still run. Cancellation is cooperative, with the final
successful check defining completion. No interruption bound is promised for
individual arithmetic, decoding of one string/token, typed conversion, bulk
allocation/sorting, hashing or serialization. Token-aware plan loading and
selection preparation are described below. The owned registry adds handles and
resource admission around this API.

## Experimental owned registry and worker bridge

`OwnedRegistry` assigns canonical `owner:kind:sequence` references. Owner and
sequence counters never wrap or reuse IDs, including failed construction. Plan,
selection and result kinds are checked before lookup. Published entries plus
in-flight reservations count toward staging ceilings of 64 plans, 256 selections
and 1,024 results per registry. These ceilings count admitted objects. Aggregate
memory use is outside their scope. Construction and evaluation run outside the
registry lock. Admitted selection snapshots survive disposal of input handles.
Failed or cancelled work rolls back its reservation. Result bytes stay owned
until result disposal. Opaque references are registry IDs independent of
pointers and authored identities.

The `owned-bridge` feature adds Wasm exports `bw_owned_alloc`, `bw_owned_ptr`,
`bw_owned_len`, `bw_owned_drop_buffer` and `bw_owned_dispatch`. Buffer IDs are
nonzero monotonic u32 values, distinct from byte addresses, and exhaustion
refuses before wrap. Empty live buffers are supported. Each buffer is at most 8
MiB. The module admits at most 256 buffers and 32 MiB of buffer bytes. Pointer
and length access is valid only while the caller owns that ID. The old raw
compatibility wrapper remains available. The owned exports can change.

Dispatch accepts strict UTF-8 control JSON in an owned buffer. Commands reject
duplicates and unknown fields. Payload plan/batch bytes travel in separate
buffers, preserving their exact identity. Commands are `load` with `bytes`,
`select` with `plan,outputs`, `evaluate` with `selection,bytes`, `read` with
`handle`, `drop` with `handle,kind`, and `stats` with no extra fields. Buffer
IDs are canonical decimal strings. A successful load/select/evaluate response
has `status:ok,handle,kind`. Evaluate returns an owned result handle. Read
returns `status:ok,buffer`, a new owned byte copy. Drop returns `status:ok` and
stats returns `status:ok,stats`. Errors use `status:error,error`. Cancellation
uses `status:cancelled` with no prefix. If a diagnostic cannot fit its byte
allowance, the response explicitly marks `diagnostic_truncated:true`. Callers
own command, payload, response and read-copy buffers independently and must
dispose them.

The feature imports `env.bw_cancel_poll(i32)->i32` for owned loading, selection
and evaluation. Argument -1 denotes a routine poll. A nonnegative argument
identifies the next query before evaluation, after the preceding result row is
complete. Preparation phase codes are -2 decode, -3 derived validation, -4
author validation, -5 clock/index construction and -6 selection. Repeated codes
report progress. Their instruction offsets and poll counts can change. Nonzero
return requests cancellation. The host must not throw or reenter Wasm. The
default build remains import-free. Preparation polls at named boundaries and
within record and graph loops. A single decoding token, arithmetic operation,
bulk library operation, hash or serialization finishes before the next poll. The
dedicated worker prototype supplies the import through a fresh per-call
SharedArrayBuffer and JS Atomics, using unshared Wasm linear memory. Browser
handles must also be branded by worker/instance because Rust counters restart in
a new Wasm instance.

## Opt-in logical resource domain

The Rust API adds `ResourceDomain::new(ResourceLimitsV1)` and
`OwnedRegistry::in_domain(domain.clone())`. Profile
`beatwright.resource_domain_v1` requires explicit positive limits on plans,
selections, results, active calls and plan wire bytes. These are logical
admission units. Requested heap sizes and process memory are outside this
accounting. The release supplies no defaults. `OwnedRegistry::new()` bypasses
this domain, and the exported Wasm and worker commands still use that path.
Tests cover the opt-in path natively.

The same domain can serve several registries. A load reserves one plan and its
exact input byte length, a selection reserves one selection, and evaluation
reserves one result. Each also reserves one shared active-call slot before
construction. All requested dimensions are checked and acquired atomically under
the domain lock, using checked integer addition. Failure priority is plans,
selections, results, active calls, then plan wire bytes. A refusal uses
`resource domain limit: <dimension>`. No partial vector is retained on refusal.

Owner identity, kind, liveness, lookup capacity and sequence admission precede
the domain reservation. A domain refusal consumes that sequence and rolls back
the owner's pending slot. Domain reservation precedes preparation/evaluation
cancellation polling. Malformed or cancelled work releases its reservations.
Active-call credit lasts through publication or failure cleanup. Successful
objects keep their retained credit until their final owning reference is gone.

Several selections of one plan share its plan charge. Independent loads of
identical bytes charge independently. An admitted selection/evaluation snapshot
keeps its plan/selection charges after lookup disposal. Payload storage is
destroyed before its charge is returned. Result bytes own their result slot. The
ledger excludes independent read copies made by the caller. Read, disposal and
snapshot operations do not consume active load/select/evaluate slots, allowing
cleanup while the domain is full.

`snapshot()` returns the profile, effective limits and a coherent domain-only
usage vector without allocating. Each in-use count combines admitted pending
work and retained objects, including published lookups, within that domain.
Process memory is outside the count. This profile does not change author/plan
identity, numerical or clock profiles, old one-shot framing, per-query failure
semantics or the frozen per-plan policy.

Exact-number growth, decoded structures, source maps, result capacities, caller
copies, transport queues and allocator retention still require their separate
resource work. This policy covers bounded logical lifecycle admission. Aggregate
resource and ownership work, native Python integration, Windows installation and
release acceptance are separate.

## Conditional local and musical clock extension

`clock_profile` is exactly `beatwright.exact_clocks_v1`, required iff the author
contains any tempo definition, quarter-note domain, local binding or declared
local query. It is absent otherwise. Unknown, missing, inapplicable and explicit
null profiles fail admission. The existing policy fields and all old plan bytes
remain unchanged. The profile adds aggregate bounds of 10,000 author views,
10,000 tempo definitions, 100,000 ordered view operations, 100,000 combined
tempo/meter events and 100,000 ordered placement offsets. Tempo source contexts
count toward `max_source_frames`. New clock arithmetic checks actual integer
products, cross-products and sums before rational normalization against the
16,384-bit intermediate ceiling. Reduction cannot conceal an oversized
intermediate. Plans without the profile keep the original arithmetic checks.

Root `tempos` is present iff the author tempo table is nonempty, and exactly
mirrors its ordered records, event values, contexts and explicit extrapolation
flags. Each row has
`id,tempos,meters,extrapolate_before,extrapolate_after,context`. Each tempo
event has `at_ms,quarter_ms` as canonical rational objects. Each meter event has
`at_ms` and canonical positive decimal strings `numerator,denominator`. The
tempo stream is nonempty with positive quarter durations. Each event stream is
strictly increasing without duplicate anchors. Constructor sorting occurs before
author serialization. The reader validates canonical wire order.

Domains admit `milliseconds` and `quarters`. Written pulses are valid only as
placement offsets. Root `local_clocks` is present iff any local binding exists.
It includes every author view in author order, with fields
`id,source_domain,destination_domain,unit,duration,source_start,source_rate,source_extent,start_side,end_side,context`.
All resolved fields must independently match the author's base and ordered view
history. A local binding uses `{id,kind:"local_v1",curve,view,context}`. Placed
bindings retain their earlier shape. A quarter-duration placed clock adds
`unit:"quarters",tempo:<tempo ID>`. Millisecond clocks omit these fields even
when resolving their anchors required musical offsets. Unknown, extra, reordered
and forged records fail, including unused definitions. Empty or null conditional
tables are invalid. Omit a conditional table when it is inapplicable.

Tempo axes use exact prefix coordinates and right-hand knot ownership. Quarter
rate is `1/quarter_ms`. Written-pulse rate evaluates
`(meter.denominator/4)/quarter_ms` in that order, with checked exact division at
each step, at the union of tempo and meter knots. Meter state persists. The
numerator has no effect on bar definitions or coordinate resets. Ordered
mixed-unit offsets start at the preceding result, including negative or zero
distances. Musical offsets require their explicit axis and check both starting
and resulting coverage. Millisecond offsets do not require musical coverage.
Missing meter is an error for even a zero pulse offset. Before/after
extrapolation is never implicit.

A local binding samples its destination coordinate directly through its view. A
quarter placement maps elapsed global milliseconds through its tempo axis before
applying the same view transform and curve sampler. Both admit terminal point
samples without establishing endpoint visibility. Defined endpoint sides and
reversed interior limits retain their earlier semantics.

Instruction `query` remains null for query-independent values, or
`{local_domain:null}` for global constraints, and admits
`{local_domain:<declared domain ID>}` for local constraints. Any declared domain
may constrain a constant, including a source-only domain. Operand signatures and
explicit declarations must agree. A selected mixed-domain request fails
atomically before evaluating instructions. A valid unknown or contradictory
local domain fails per query even for an empty selection. Later queries
continue. The batch reader accepts local units `milliseconds` and `quarters`
with any plan. A semantic domain disagreement fails only its query. Local query
IDs must be nonempty UTF-8 text, have no C0 (U+0000..001F) or C1 (U+007F..009F)
controls anywhere, and have no surrounding Python `str.strip` whitespace,
matching the program's `QueryDomain` and IR identifier rule. That whitespace set
is U+0009..000D, U+001C..0020, U+0085, U+00A0, U+1680, U+2000..200A,
U+2028..2029, U+202F, U+205F and U+3000. Internal noncontrol whitespace remains
valid, as do U+200B and U+FEFF. An undeclared ID containing them still fails its
query for an unknown domain. Unsupported unit tokens and invalid ID spelling
refuse the whole batch before any query runs.

Query failures keep null output/node fields. A selected global constraint uses
`Selected output requires global milliseconds`. A local constraint uses
`Selected output requires local domain: <id>`, choosing the first mismatching
selected output. Local binding failures use `local_v1` and the owner cause frame
`{category:"view",detail:"clock_view_v1",author_id,context}`. Existing placed
cause frames and curve/tween source chains remain unchanged. Preparation errors
must retain view operation ordinal/source within view context and placement
offset ordinal/unit within placement context. The current author codec supplies
no per-offset source span, so the error omits it.

Rotation comparisons use the pinned Rust numerical profile. Host Python
transcendental results are separate evidence. A tolerance cannot hide a changed
status, source, ownership, type or signed zero. These clock contracts do not
qualify reusable handles, renderer integration, whole-song performance,
packaging or release.

## Cooperative preparation cancellation

`PreparedPlan::from_json_with_token` and `select_with_token`, and matching
`OwnedRegistry::load_with_token` and `select_with_token`, return typed
`EvaluationError::Cancelled` separately from `Request(String)`. Existing methods
without a token retain ordinary String errors and use a fresh token without a
host import. The legacy one-shot combined plan/batch framing order is preserved.
For a load to succeed, every author and derived record must pass validation,
including unused records.

Registry handle/kind/liveness/capacity admission precedes preparation polling.
An admitted cancelled load or selection consumes its never-reused sequence and
releases its pending reservation without publishing a handle. A final successful
checkpoint after construction defines completion. A later cancellation can still
return a successful object. An admitted immutable plan snapshot remains valid if
another native caller disposes its lookup while selection is being prepared. A
surviving caller-owned result is independent of cancelled preparation.

The JS prototype accepts `{signal}` for load/select/evaluate and rejects an
already-aborted signal after owner/handle admission, before inspecting payloads.
Each dispatched cancellable operation has a fresh token, bound only for that
synchronous worker call and cleared in `finally`. Diagnostic preparation probes
use `{pauseAtPhase, occurrence, onCheckpoint}` with the phase names `decode`,
`derived_validation`, `author_validation`, `clocks_and_indexes`, `selection`.
They pause only test workers at a real import while the Wasm stack is live.
Production callers cannot supply author callbacks to preparation. The count and
buffer ceilings remain staging policy, separate from aggregate memory admission.

## Opt-in decode and transport admission

`ResourceDomain::with_decode_limits(lifecycle, DecodeLimitsV1 { values, text_bytes })`
adds immutable per-operation limits under `beatwright.decode_v1`. Both fields
must be positive. `decode_limits()` exposes this policy separately from the
unchanged lifecycle snapshot. `new()` keeps the legacy policy, as do raw Wasm
and the standalone prepared and one-shot APIs.

One admitted load counts the outer envelope and embedded author JSON together.
Values include each scalar and container. Text counts decoded UTF-8 string and
object-key bytes, including the outer author string and the inner parsed
strings. Object keys count only toward the text budget. Each evaluation starts
fresh counters. Crossing a limit refuses the operation, returns its pending
lifecycle credits and does not publish a handle. Decode budgets do not change
valid value semantics or the legacy path's framing/refusal precedence. Each
active call has its own counters. Domain-wide retained bytes, Serde scratch
storage, derived indexes and exact arithmetic are outside this accounting.

All result writes, including framing and punctuation, pass through a bounded
sink. Growth uses fallible exact reservations with a capped geometric request.
Successful result vectors have capacity at most the fixed 8 MiB result ceiling.
The sink refuses publication if the allocator provides excess capacity.
Transient overlap between allocations can exceed the cap. The final handle
removal releases an empty registry lookup table's backing storage without
reviving IDs or invalidating snapshots.

The JS `TransportCreditPool` has profile
`beatwright.owned_transport_credits_v1`. Clients explicitly share a pool through
`OwnedEvaluator.open({transportCredits})`. Otherwise each client has private 16
MiB inbound and 16 MiB outbound credits. Each read reserves the full 8 MiB
possible reply before dispatch, with at most two default in-flight reads.
Credits return once on delivery, send failure, transport failure or close.
`pendingReplyBytes` is separate from inbound `pendingBytes`. Stats and drop
count only toward request limits. Inbound bytes and selection control estimates
are reserved before copying or retaining their payloads. Reply arrays must own
exact-sized, nonshared buffers.

These credits cover participating clients' in-flight bulk messages and control
estimates. They exclude metadata/diagnostic envelopes, caller-retained returned
arrays, kernel result storage and JS/Wasm/process memory. Unrelated pools have
separate limits. No browser command enables the native decode/domain policy yet.
