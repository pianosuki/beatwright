"""Validate manual osu! client measurements for a delivery experiment."""

from __future__ import annotations

import re
from reprlib import repr as short_repr
from typing import TYPE_CHECKING, Literal, TypedDict

if TYPE_CHECKING:
    from beatwright.model import JsonObject


_MAX_CLIENTS = 32
_MAX_CANDIDATES = 32
_MAX_COLD_LOADS = 1_000
_MAX_FRAME_INTERVALS = 1_000_000
_DAY_MS = 86_400_000
_SHA256 = re.compile(r"[0-9a-f]{64}")

type _ConditionField = Literal["build", "machine", "render_settings", "protocol", "window_ms"]
_CONDITION_FIELDS: tuple[_ConditionField, ...] = (
    "build",
    "machine",
    "render_settings",
    "protocol",
    "window_ms",
)
_RUN_FIELDS = frozenset(
    (*_CONDITION_FIELDS, "client", "set_sha256", "cold_load", "frame_intervals")
)
_MEASUREMENT_FIELDS = frozenset(("count", "median_ms", "p95_ms"))


class _Measurement(TypedDict):
    count: int
    median_ms: float
    p95_ms: float


type _Metric = _Measurement | Literal["interrupted"] | None
type _Status = Literal["comparable", "conditions_differ", "unknown"]


class _Run(TypedDict):
    client: str
    set_sha256: str
    build: str
    machine: str
    render_settings: str
    protocol: str
    window_ms: list[int]
    cold_load: _Metric
    frame_intervals: _Metric


class _ClientReport(TypedDict):
    baseline: _Run | None
    candidate: _Run | None
    condition_differences: list[_ConditionField]
    cold_load_status: _Status
    frame_intervals_status: _Status
    cold_load_delta: JsonObject | None
    frame_intervals_delta: JsonObject | None


def _object(value: object, fields: frozenset[str], path: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    if value.keys() != fields:
        for key in value:
            if key not in fields:
                raise ValueError(f"{path} has unknown field {short_repr(key)}")
        missing = ", ".join(sorted(fields.difference(value)))
        raise ValueError(f"{path} is missing fields: {missing}")
    return value


def _text(value: object, path: str, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or not value.isprintable()
        or value != value.strip()
    ):
        raise ValueError(
            f"{path} must be 1 to {limit} printable characters with no outer whitespace"
        )
    return value


def _digest(value: object, path: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{path} must be a lowercase SHA-256 digest")
    return value


def _window(value: object, path: str) -> list[int]:
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{path} must be [warmup_start, start, end] in map milliseconds")
    times: list[int] = []
    for index, time in enumerate(value):
        if type(time) is not int or not -_DAY_MS <= time <= _DAY_MS:
            raise ValueError(f"{path}[{index}] must be an integer from {-_DAY_MS} to {_DAY_MS}")
        times.append(time)
    warmup_start, start, end = times
    if not warmup_start <= start < end:
        raise ValueError(f"{path} requires warmup_start <= start < end")
    return times


def _duration(value: object, path: str) -> float:
    if (type(value) is not int and type(value) is not float) or not 0 < value <= _DAY_MS:
        raise ValueError(f"{path} must be a finite number greater than 0 and at most {_DAY_MS}")
    return float(value)


def _metric(value: object, path: str, max_count: int) -> _Metric:
    if value is None:
        return None
    if value == "interrupted":
        return "interrupted"
    obj = _object(value, _MEASUREMENT_FIELDS, path)
    count = obj["count"]
    if type(count) is not int or not 1 <= count <= max_count:
        raise ValueError(f"{path}.count must be an integer from 1 to {max_count}")
    median = _duration(obj["median_ms"], f"{path}.median_ms")
    p95 = _duration(obj["p95_ms"], f"{path}.p95_ms")
    if p95 < median or (count == 1 and p95 != median):
        raise ValueError(f"{path} requires p95_ms >= median_ms and equality for one sample")
    return {"count": count, "median_ms": median, "p95_ms": p95}


def _run(value: object, path: str) -> _Run:
    obj = _object(value, _RUN_FIELDS, path)
    return {
        "client": _text(obj["client"], f"{path}.client", 64),
        "set_sha256": _digest(obj["set_sha256"], f"{path}.set_sha256"),
        "build": _text(obj["build"], f"{path}.build", 128),
        "machine": _text(obj["machine"], f"{path}.machine", 512),
        "render_settings": _text(obj["render_settings"], f"{path}.render_settings", 512),
        "protocol": _text(obj["protocol"], f"{path}.protocol", 512),
        "window_ms": _window(obj["window_ms"], f"{path}.window_ms"),
        "cold_load": _metric(obj["cold_load"], f"{path}.cold_load", _MAX_COLD_LOADS),
        "frame_intervals": _metric(
            obj["frame_intervals"], f"{path}.frame_intervals", _MAX_FRAME_INTERVALS
        ),
    }


def _compare_metric(
    baseline: _Metric, candidate: _Metric, *, matching_conditions: bool
) -> tuple[_Status, JsonObject | None]:
    if not isinstance(baseline, dict) or not isinstance(candidate, dict):
        return "unknown", None
    if not matching_conditions:
        return "conditions_differ", None
    return "comparable", {
        statistic: {
            "baseline": baseline[statistic],
            "candidate": candidate[statistic],
            "delta": candidate[statistic] - baseline[statistic],
        }
        for statistic in ("median_ms", "p95_ms")
    }


def _client_report(baseline: _Run | None, candidate: _Run | None) -> _ClientReport:
    report: _ClientReport = {
        "baseline": baseline,
        "candidate": candidate,
        "condition_differences": [],
        "cold_load_status": "unknown",
        "frame_intervals_status": "unknown",
        "cold_load_delta": None,
        "frame_intervals_delta": None,
    }
    if baseline is not None and candidate is not None:
        differences = [field for field in _CONDITION_FIELDS if baseline[field] != candidate[field]]
        report["condition_differences"] = differences
        report["cold_load_status"], report["cold_load_delta"] = _compare_metric(
            baseline["cold_load"], candidate["cold_load"], matching_conditions=not differences
        )
        report["frame_intervals_status"], report["frame_intervals_delta"] = _compare_metric(
            baseline["frame_intervals"],
            candidate["frame_intervals"],
            matching_conditions=not differences,
        )
    return report


def _validated_runs(
    records: object, *, digests: set[str], clients: tuple[str, ...]
) -> dict[tuple[str, str], _Run]:
    if not isinstance(clients, tuple) or len(clients) > _MAX_CLIENTS:
        raise ValueError(f"clients must be a tuple of at most {_MAX_CLIENTS} labels")
    labels = {_text(label, f"clients[{index}]", 64) for index, label in enumerate(clients)}
    if len(labels) != len(clients):
        raise ValueError("clients must have unique labels")
    max_records = max(2, len(digests)) * _MAX_CLIENTS
    if not isinstance(records, list) or len(records) > max_records:
        raise ValueError(f"records must be a JSON list of at most {max_records} rows")

    runs: dict[tuple[str, str], _Run] = {}
    for index, value in enumerate(records):
        path = f"records[{index}]"
        run = _run(value, path)
        client, digest = run["client"], run["set_sha256"]
        if client not in labels:
            raise ValueError(f"{path}.client is not requested ({client!r})")
        if digest not in digests:
            allowed = "either staged delivery" if len(digests) <= 2 else "any staged delivery"
            raise ValueError(f"{path}.set_sha256 does not match {allowed}")
        if runs.setdefault((client, digest), run) != run:
            raise ValueError(f"{path} conflicts with an earlier row for this client and set_sha256")

    return runs


def _evidence(
    runs: dict[tuple[str, str], _Run],
    *,
    baseline_sha256: str,
    candidate_sha256: str,
    clients: tuple[str, ...],
) -> JsonObject:
    reports = {
        client: _client_report(
            runs.get((client, baseline_sha256)), runs.get((client, candidate_sha256))
        )
        for client in clients
    }
    return {
        "schema_version": 1,
        "baseline_sha256": baseline_sha256,
        "candidate_sha256": candidate_sha256,
        "same_delivery": baseline_sha256 == candidate_sha256,
        "complete": all(
            report["cold_load_status"] == report["frame_intervals_status"] == "comparable"
            for report in reports.values()
        ),
        "clients": reports,
    }


def playback_evidence(
    records: object, *, baseline_sha256: str, candidate_sha256: str, clients: tuple[str, ...]
) -> JsonObject:
    """Summarize version 1 measurements against two whole-delivery content digests.

    Args:
        records: Parsed list of measurement rows. Use an empty list when omitted.
        baseline_sha256: Lowercase SHA-256 of the staged baseline delivery.
        candidate_sha256: Lowercase SHA-256 of the staged candidate delivery.
        clients: Unique, case-sensitive client labels from the experiment brief.

    Returns:
        The validated runs and comparability for each client and phase, with
        candidate-minus-baseline deltas in milliseconds for comparable phases.
        Equal digests share evidence. Complete means both phases are comparable
        for every requested client. An empty client list is complete.

    Raises:
        ValueError: An argument or row is invalid, or rows for one client and
            content digest have conflicting evidence.
    """
    baseline_sha256 = _digest(baseline_sha256, "baseline_sha256")
    candidate_sha256 = _digest(candidate_sha256, "candidate_sha256")
    runs = _validated_runs(records, digests={baseline_sha256, candidate_sha256}, clients=clients)
    return _evidence(
        runs, baseline_sha256=baseline_sha256, candidate_sha256=candidate_sha256, clients=clients
    )


def playback_comparisons(
    records: object,
    *,
    baseline_sha256: str,
    candidate_sha256s: tuple[str, ...],
    clients: tuple[str, ...],
) -> dict[str, JsonObject]:
    """Validate a pool of version 1 rows and return playback evidence per candidate.

    Accepts up to 32 candidate digest entries. Repeated digests share one report.
    The row limit is 32 times the number of distinct allowed digests, with a
    minimum limit of 64 rows. All rows are validated, even with no candidates.
    """
    baseline_sha256 = _digest(baseline_sha256, "baseline_sha256")
    if not isinstance(candidate_sha256s, tuple) or len(candidate_sha256s) > _MAX_CANDIDATES:
        raise ValueError(f"candidate_sha256s must be a tuple of at most {_MAX_CANDIDATES} digests")
    candidates = dict.fromkeys(
        _digest(digest, f"candidate_sha256s[{index}]")
        for index, digest in enumerate(candidate_sha256s)
    )
    runs = _validated_runs(records, digests={baseline_sha256, *candidates}, clients=clients)
    return {
        candidate_sha256: _evidence(
            runs,
            baseline_sha256=baseline_sha256,
            candidate_sha256=candidate_sha256,
            clients=clients,
        )
        for candidate_sha256 in candidates
    }


def partial_records(
    records: object, *, completed: set[str], clients: tuple[str, ...], pending: int
) -> tuple[list[object], list[str]]:
    """Validate all rows but set unmatched digests aside on a partial search."""
    if not isinstance(records, list) or len(records) > _MAX_CLIENTS * (len(completed) + pending):
        raise ValueError("Use a bounded list of measurements for a partial search")
    digests = [_run(row, f"records[{i}]")["set_sha256"] for i, row in enumerate(records)]
    _validated_runs(records, digests=completed.union(digests), clients=clients)
    return [row for row, d in zip(records, digests, strict=True) if d in completed], sorted(
        set(digests) - completed
    )
