"""Check the measured differences in pairwise and pooled playback comparisons."""

from __future__ import annotations

import json

import pytest

from beatwright.targets.osu.playback import playback_comparisons, playback_evidence

BASELINE = "a" * 64
CANDIDATE = "b" * 64
OTHER_CANDIDATE = "c" * 64
CLIENTS = ("stable", "lazer")


def _row(digest: str, **fields: object) -> dict[str, object]:
    return {
        "client": "stable",
        "set_sha256": digest,
        "build": "b20261201",
        "machine": "lab-1",
        "render_settings": "DX11, 240 Hz",
        "protocol": "cold start and frame capture",
        "window_ms": [-2_000, 0, 10_000],
        "cold_load": {"count": 5, "median_ms": 500, "p95_ms": 650},
        "frame_intervals": {"count": 2_200, "median_ms": 4.25, "p95_ms": 4.75},
        **fields,
    }


def test_deltas_report_both_values_in_milliseconds_per_client() -> None:
    baseline = _row(BASELINE)
    candidate = _row(
        CANDIDATE,
        cold_load={"count": 6, "median_ms": 450, "p95_ms": 700},
        frame_intervals={"count": 2_300, "median_ms": 4.125, "p95_ms": 4.75},
    )
    result = playback_evidence(
        [baseline, candidate, _row(BASELINE, client="lazer"), _row(CANDIDATE, client="lazer")],
        baseline_sha256=BASELINE,
        candidate_sha256=CANDIDATE,
        clients=CLIENTS,
    )
    assert result["complete"] is True
    assert result["clients"]["stable"] == {
        "baseline": baseline,
        "candidate": candidate,
        "condition_differences": [],
        "cold_load_status": "comparable",
        "frame_intervals_status": "comparable",
        "cold_load_delta": {
            "median_ms": {"baseline": 500, "candidate": 450, "delta": -50},
            "p95_ms": {"baseline": 650, "candidate": 700, "delta": 50},
        },
        "frame_intervals_delta": {
            "median_ms": {"baseline": 4.25, "candidate": 4.125, "delta": -0.125},
            "p95_ms": {"baseline": 4.75, "candidate": 4.75, "delta": 0},
        },
    }
    assert result["clients"]["lazer"]["cold_load_delta"]["median_ms"]["delta"] == 0
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.mark.parametrize(
    ("records", "cold_status", "frame_status"),
    [
        ([], "unknown", "unknown"),
        ([_row(BASELINE)], "unknown", "unknown"),
        ([_row(CANDIDATE)], "unknown", "unknown"),
        ([_row(BASELINE), _row(CANDIDATE, cold_load="interrupted")], "unknown", "comparable"),
        ([_row(BASELINE, frame_intervals=None), _row(CANDIDATE)], "comparable", "unknown"),
        (
            [_row(BASELINE), _row(CANDIDATE, window_ms=[-2_000, 0, 9_999])],
            "conditions_differ",
            "conditions_differ",
        ),
    ],
)
def test_deltas_require_comparable_phases(
    records: object, cold_status: str, frame_status: str
) -> None:
    result = playback_evidence(
        records, baseline_sha256=BASELINE, candidate_sha256=CANDIDATE, clients=CLIENTS
    )
    assert result["complete"] is False
    report = result["clients"]["stable"]
    assert report["cold_load_status"] == cold_status
    assert report["frame_intervals_status"] == frame_status
    assert (report["cold_load_delta"] is None) == (cold_status != "comparable")
    assert (report["frame_intervals_delta"] is None) == (frame_status != "comparable")


def test_pooled_reports_match_separate_pairs_with_duplicate_candidates() -> None:
    baseline = _row(BASELINE)
    candidate = _row(CANDIDATE, frame_intervals="interrupted")
    other = _row(OTHER_CANDIDATE, client="lazer")
    pairs = {
        CANDIDATE: [baseline, candidate],
        BASELINE: [baseline],
        OTHER_CANDIDATE: [baseline, other],
    }
    comparisons = playback_comparisons(
        [other, baseline, candidate, baseline.copy()],
        baseline_sha256=BASELINE,
        candidate_sha256s=(CANDIDATE, BASELINE, OTHER_CANDIDATE, CANDIDATE),
        clients=CLIENTS,
    )
    assert tuple(comparisons) == tuple(pairs)
    for digest, rows in pairs.items():
        assert comparisons[digest] == playback_evidence(
            rows, baseline_sha256=BASELINE, candidate_sha256=digest, clients=CLIENTS
        )
    same = comparisons[BASELINE]["clients"]["stable"]
    assert same["frame_intervals_delta"]["median_ms"]["delta"] == 0
    assert comparisons[BASELINE]["clients"]["lazer"]["frame_intervals_delta"] is None


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (_row("d" * 64), "set_sha256 does not match"),
        (_row(OTHER_CANDIDATE, client="Stable"), "client is not requested"),
        (_row(OTHER_CANDIDATE, frame_intervals="unsupported"), "frame_intervals must be an object"),
        (_row(CANDIDATE, build="changed"), "conflicts with an earlier row"),
    ],
)
def test_invalid_pool_rows_fail_closed(row: object, message: str) -> None:
    with pytest.raises(ValueError, match=rf"records\[1\].*{message}"):
        playback_comparisons(
            [_row(CANDIDATE), row],
            baseline_sha256=BASELINE,
            candidate_sha256s=(CANDIDATE, OTHER_CANDIDATE),
            clients=CLIENTS,
        )


def test_pool_is_validated_with_no_candidates() -> None:
    assert (
        playback_comparisons(
            [_row(BASELINE)], baseline_sha256=BASELINE, candidate_sha256s=(), clients=CLIENTS
        )
        == {}
    )
    with pytest.raises(ValueError, match="set_sha256 does not match"):
        playback_comparisons(
            [_row(CANDIDATE)], baseline_sha256=BASELINE, candidate_sha256s=(), clients=CLIENTS
        )


def test_pool_accepts_full_bound_and_rejects_excess_rows_or_candidates() -> None:
    candidates = tuple(f"{index:064x}" for index in range(32))
    clients = tuple(f"client-{index}" for index in range(32))
    rows = [_row(digest, client=client) for digest in (BASELINE, *candidates) for client in clients]
    reports = playback_comparisons(
        rows, baseline_sha256=BASELINE, candidate_sha256s=candidates, clients=clients
    )
    assert tuple(reports) == candidates
    assert all(report["complete"] for report in reports.values())
    with pytest.raises(ValueError, match="list of at most 1056 rows"):
        playback_comparisons(
            [*rows, rows[0]],
            baseline_sha256=BASELINE,
            candidate_sha256s=candidates,
            clients=clients,
        )
    with pytest.raises(ValueError, match="tuple of at most 32 digests"):
        playback_comparisons(
            [], baseline_sha256=BASELINE, candidate_sha256s=(CANDIDATE,) * 33, clients=clients
        )


def test_pool_requires_canonical_candidate_digests() -> None:
    with pytest.raises(ValueError, match=r"candidate_sha256s\[1\] must be a lowercase SHA-256"):
        playback_comparisons(
            [], baseline_sha256=BASELINE, candidate_sha256s=(CANDIDATE, "C" * 64), clients=CLIENTS
        )
