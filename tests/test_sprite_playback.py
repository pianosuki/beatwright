"""Validate matched, missing and interrupted client runs for sprite experiments."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from beatwright.targets.osu.playback import playback_evidence

if TYPE_CHECKING:
    from beatwright.model import JsonObject


BASELINE = "a" * 64
CANDIDATE = "b" * 64


def _run(sha256: str, **fields: object) -> dict[str, object]:
    return {
        "client": "stable",
        "set_sha256": sha256,
        "build": "b20261201",
        "machine": "lab-1, Win11 24H2, i7-12700K, RTX 3060, driver 580.88, balanced",
        "render_settings": "DX11, 1920x1080, fullscreen, 240 Hz, 240 fps cap, default skin",
        "protocol": "timing-v1, fresh process with cold file cache, opens set to ready",
        "window_ms": [-2_000, 0, 10_000],
        "cold_load": {"count": 5, "median_ms": 500, "p95_ms": 650},
        "frame_intervals": {"count": 2_200, "median_ms": 4.1, "p95_ms": 4.8},
        **fields,
    }


def _evidence(
    records: object, *, clients: tuple[str, ...] = ("stable",), candidate_sha256: str = CANDIDATE
) -> JsonObject:
    return playback_evidence(
        records, baseline_sha256=BASELINE, candidate_sha256=candidate_sha256, clients=clients
    )


def test_omitted_measurements_are_unknown() -> None:
    result = _evidence([], clients=("stable", "lazer"))
    assert result["complete"] is False
    assert list(result["clients"]) == ["stable", "lazer"]
    assert (
        result["clients"]["stable"]
        == result["clients"]["lazer"]
        == {
            "baseline": None,
            "candidate": None,
            "condition_differences": [],
            "cold_load_status": "unknown",
            "frame_intervals_status": "unknown",
            "cold_load_delta": None,
            "frame_intervals_delta": None,
        }
    )
    assert _evidence([], clients=()) == {
        "schema_version": 1,
        "baseline_sha256": BASELINE,
        "candidate_sha256": CANDIDATE,
        "same_delivery": False,
        "complete": True,
        "clients": {},
    }


def test_matches_by_client_and_whole_delivery_digest() -> None:
    stable_baseline = _run(BASELINE)
    stable_candidate = _run(
        CANDIDATE, frame_intervals={"count": 2_300, "median_ms": 4.0, "p95_ms": 4.6}
    )
    lazer_baseline = _run(BASELINE, client="lazer", build="2026.1210.0")
    lazer_candidate = _run(CANDIDATE, client="lazer", build="2026.1210.0")
    records = [lazer_candidate, stable_baseline, lazer_baseline, stable_candidate]
    result = _evidence(records, clients=("stable", "lazer"))
    assert result["complete"] is True
    assert result["same_delivery"] is False
    assert result["clients"]["stable"] == {
        "baseline": stable_baseline,
        "candidate": stable_candidate,
        "condition_differences": [],
        "cold_load_status": "comparable",
        "frame_intervals_status": "comparable",
        "cold_load_delta": {
            "median_ms": {"baseline": 500, "candidate": 500, "delta": 0},
            "p95_ms": {"baseline": 650, "candidate": 650, "delta": 0},
        },
        "frame_intervals_delta": {
            "median_ms": {"baseline": 4.1, "candidate": 4.0, "delta": 4.0 - 4.1},
            "p95_ms": {"baseline": 4.8, "candidate": 4.6, "delta": 4.6 - 4.8},
        },
    }
    assert result["clients"]["lazer"]["baseline"] == lazer_baseline
    assert result["clients"]["lazer"]["candidate"] == lazer_candidate
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_missing_client_keeps_experiment_incomplete() -> None:
    result = _evidence([_run(BASELINE), _run(CANDIDATE)], clients=("stable", "lazer"))
    assert result["complete"] is False
    assert result["clients"]["stable"]["frame_intervals_status"] == "comparable"
    assert result["clients"]["lazer"]["frame_intervals_status"] == "unknown"


@pytest.mark.parametrize(("missing", "present"), [("baseline", CANDIDATE), ("candidate", BASELINE)])
def test_missing_delivery_keeps_available_run(missing: str, present: str) -> None:
    row = _run(present)
    result = _evidence([row])
    report = result["clients"]["stable"]
    assert result["complete"] is False
    assert report[missing] is None
    assert row in (report["baseline"], report["candidate"])
    assert report["cold_load_status"] == report["frame_intervals_status"] == "unknown"


@pytest.mark.parametrize("absence", [None, "interrupted"])
@pytest.mark.parametrize("phase", ["cold_load", "frame_intervals"])
def test_unknown_phase_keeps_other_phase_comparable(absence: object, phase: str) -> None:
    candidate = _run(CANDIDATE, **{phase: absence})
    result = _evidence([_run(BASELINE), candidate])
    report = result["clients"]["stable"]
    assert result["complete"] is False
    assert report["candidate"] == candidate
    expected = {"cold_load": "comparable", "frame_intervals": "comparable", phase: "unknown"}
    assert report["cold_load_status"] == expected["cold_load"]
    assert report["frame_intervals_status"] == expected["frame_intervals"]


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("build", "b20261202"),
        ("machine", "lab-2"),
        ("render_settings", "Vulkan"),
        ("protocol", "timing-v2"),
        ("window_ms", [-1_999, 0, 10_000]),
        ("window_ms", [-2_000, 1, 10_000]),
        ("window_ms", [-2_000, 0, 10_001]),
    ],
)
def test_condition_difference_prevents_comparability(field: str, changed: object) -> None:
    result = _evidence([_run(BASELINE), _run(CANDIDATE, **{field: changed})])
    report = result["clients"]["stable"]
    assert result["complete"] is False
    assert report["condition_differences"] == [field]
    assert report["cold_load_status"] == report["frame_intervals_status"] == "conditions_differ"


def test_interrupted_phase_remains_unknown_when_conditions_differ() -> None:
    result = _evidence(
        [_run(BASELINE), _run(CANDIDATE, cold_load="interrupted", machine="lab-2", build="next")]
    )
    report = result["clients"]["stable"]
    assert result["complete"] is False
    assert report["condition_differences"] == ["build", "machine"]
    assert report["cold_load_status"] == "unknown"
    assert report["frame_intervals_status"] == "conditions_differ"


def test_equal_digests_share_one_run() -> None:
    row = _run(BASELINE)
    result = _evidence([row], candidate_sha256=BASELINE)
    assert result["same_delivery"] is True
    assert result["complete"] is True
    report = result["clients"]["stable"]
    assert report["baseline"] == report["candidate"] == row
    assert report["cold_load_status"] == report["frame_intervals_status"] == "comparable"
    assert _evidence([row, _run(BASELINE)], candidate_sha256=BASELINE) == result
    assert _evidence([], candidate_sha256=BASELINE)["complete"] is False
    interrupted = _evidence([_run(BASELINE, cold_load="interrupted")], candidate_sha256=BASELINE)
    assert interrupted["complete"] is False
    assert interrupted["clients"]["stable"]["cold_load_status"] == "unknown"


@pytest.mark.parametrize("candidate_sha256", [BASELINE, CANDIDATE])
def test_conflicting_rows_are_rejected(candidate_sha256: str) -> None:
    with pytest.raises(ValueError, match=r"records\[1\] conflicts"):
        _evidence([_run(BASELINE), _run(BASELINE, build="next")], candidate_sha256=candidate_sha256)


def test_integer_and_count_bounds_are_inclusive() -> None:
    row = _run(
        BASELINE,
        window_ms=[-86_400_000, 0, 86_400_000],
        cold_load={"count": 1_000, "median_ms": 1, "p95_ms": 86_400_000},
        frame_intervals={"count": 1_000_000, "median_ms": 0.01, "p95_ms": 1.5},
    )
    assert _evidence([row], candidate_sha256=BASELINE)["complete"] is True
    row["cold_load"] = {"count": 1, "median_ms": 2.5, "p95_ms": 2.5}
    assert _evidence([row], candidate_sha256=BASELINE)["complete"] is True


def test_accepts_maximum_client_and_record_counts() -> None:
    clients = tuple(f"client-{index}" for index in range(32))
    rows = [_run(sha256, client=client) for client in clients for sha256 in (BASELINE, CANDIDATE)]
    assert _evidence(rows, clients=clients)["complete"] is True


@pytest.mark.parametrize("records", [None, {}, (), "[]", [None] * 65])
def test_records_must_be_bounded_json_list(records: object) -> None:
    with pytest.raises(ValueError, match=r"^records must be a JSON list of at most 64"):
        _evidence(records)


@pytest.mark.parametrize("clients", [("stable", "stable"), ("",), (" lazer",), ("x" * 65,)])
def test_invalid_client_labels_are_rejected(clients: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match=r"^clients"):
        _evidence([], clients=clients)


def test_excess_clients_are_rejected() -> None:
    with pytest.raises(ValueError, match="at most 32"):
        _evidence([], clients=tuple(str(index) for index in range(33)))


@pytest.mark.parametrize("bad", ["a" * 63, "C" * 64, "z" * 64, ("a" * 64) + "\n"])
def test_input_digests_must_have_canonical_format(bad: str) -> None:
    with pytest.raises(ValueError, match=r"^baseline_sha256"):
        playback_evidence([], baseline_sha256=bad, candidate_sha256=CANDIDATE, clients=())
    with pytest.raises(ValueError, match=r"^candidate_sha256"):
        _evidence([], candidate_sha256=bad)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"release": "next"}, "unknown field 'release'"),
        ({"client": "Stable"}, "client is not requested"),
        ({"set_sha256": "c" * 64}, "set_sha256 does not match"),
        ({"set_sha256": "A" * 64}, "set_sha256 must be a lowercase SHA-256"),
        ({"build": "x" * 129}, "build must be"),
        ({"machine": "lab\n1"}, "machine must be"),
        ({"render_settings": " "}, "render_settings must be"),
        ({"protocol": 1}, "protocol must be"),
        ({"window_ms": [0, 1]}, r"window_ms must be"),
        ({"window_ms": [0, True, 2]}, r"window_ms\[1\] must be an integer"),
        ({"window_ms": [0, 0.0, 2]}, r"window_ms\[1\] must be an integer"),
        ({"window_ms": [0, 1, 86_400_001]}, r"window_ms\[2\] must be an integer"),
        ({"window_ms": [1, 0, 2]}, "window_ms requires"),
        ({"window_ms": [0, 1, 1]}, "window_ms requires"),
        ({"cold_load": "interupted"}, "cold_load must be an object"),
        ({"frame_intervals": []}, "frame_intervals must be an object"),
        ({"cold_load": {"count": 1, "median_ms": 1, "p99_ms": 1}}, "unknown field 'p99_ms'"),
        ({"cold_load": {"count": 1, "median_ms": 1}}, "missing fields: p95_ms"),
        ({"cold_load": {"count": 2, "median_ms": 2, "p95_ms": 1}}, "p95_ms >= median_ms"),
        ({"cold_load": {"count": 1, "median_ms": 1, "p95_ms": 2}}, "equality for one sample"),
    ],
)
def test_invalid_row_fields_are_rejected(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=r"records\[0\].*" + message):
        _evidence([_run(BASELINE, **fields)])


def test_missing_row_field_is_rejected() -> None:
    row = _run(BASELINE)
    del row["frame_intervals"]
    with pytest.raises(ValueError, match=r"records\[0\] is missing fields: frame_intervals"):
        _evidence([row])


def test_rows_require_objects_and_requested_clients() -> None:
    with pytest.raises(ValueError, match=r"records\[0\] must be an object"):
        _evidence([None])
    with pytest.raises(ValueError, match="client is not requested"):
        _evidence([_run(BASELINE)], clients=())


@pytest.mark.parametrize("count", [True, 2.0, 0, -1, 1_001, "2"])
def test_cold_load_count_must_be_bounded_integer(count: object) -> None:
    row = _run(BASELINE, cold_load={"count": count, "median_ms": 1, "p95_ms": 1})
    with pytest.raises(ValueError, match=r"cold_load.count must be an integer from 1 to 1000"):
        _evidence([row])


def test_frame_interval_count_is_bounded() -> None:
    row = _run(BASELINE, frame_intervals={"count": 1_000_001, "median_ms": 1, "p95_ms": 1})
    with pytest.raises(
        ValueError, match=r"frame_intervals.count must be an integer from 1 to 1000000"
    ):
        _evidence([row])


@pytest.mark.parametrize(
    "invalid", [False, "1", 0, -1, 86_400_001, 10**400, float("nan"), float("inf"), -float("inf")]
)
@pytest.mark.parametrize("statistic", ["median_ms", "p95_ms"])
def test_durations_must_be_finite_positive_numbers(invalid: object, statistic: str) -> None:
    values = {"count": 2, "median_ms": 1, "p95_ms": 1, statistic: invalid}
    row = _run(BASELINE, cold_load=values)
    with pytest.raises(ValueError, match=rf"cold_load\.{statistic} must be a finite number"):
        _evidence([row])
