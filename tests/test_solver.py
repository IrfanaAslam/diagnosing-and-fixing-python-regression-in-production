"""Automated pytest suite for Production Python Regression Diagnostics."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from diagnosing_and_fixing_python_regression_in_production import (
    ProfileSnapshot,
    RegressionSeverity,
    RegressionThresholds,
    attribute_cpu_hotspots,
    bisect_commits,
    capture_profile,
    detect_changepoint,
    detect_regression,
    evaluate_fix,
)


def _make_snapshot(
    label: str,
    latencies: list[float],
    peak_kb: float = 50.0,
) -> ProfileSnapshot:
    ordered = sorted(latencies)
    n = len(ordered)
    mean = sum(ordered) / n
    return ProfileSnapshot(
        label=label,
        iterations=n,
        latencies_ms=tuple(latencies),
        mean_ms=mean,
        p50_ms=ordered[n // 2],
        p95_ms=ordered[int(0.95 * (n - 1))],
        p99_ms=ordered[-1],
        stdev_ms=0.1,
        cpu_total_ms=sum(ordered),
        peak_memory_kb=peak_kb,
        avg_memory_delta_kb=0.0,
        gc_collections_delta=(0, 0, 0),
    )


class TestRegressionDetection:
    def test_identical_workloads_produce_no_false_positive(self):
        base = _make_snapshot("base", [10.0, 10.2, 9.9, 10.1, 10.3, 10.0, 9.8, 10.2])
        cand = _make_snapshot("cand", [10.1, 10.0, 10.2, 9.9, 10.1, 10.3, 10.0, 10.1])
        report = detect_regression(base, cand)
        assert report.regressed is False
        assert report.severity is RegressionSeverity.NONE
        assert report.reasons == ()

    def test_critical_latency_regression_flagged_with_statistics(self):
        base = _make_snapshot("base", [4.0, 4.1, 4.2, 3.9, 4.0, 4.1, 4.2, 4.0])
        cand = _make_snapshot("cand", [9.2, 9.4, 9.1, 9.5, 9.3, 9.2, 9.6, 9.4])
        report = detect_regression(base, cand)
        assert report.regressed is True
        assert report.severity is RegressionSeverity.CRITICAL
        assert report.p95_ratio > 2.0
        assert report.welch_t > 10.0
        assert report.cliffs_delta == pytest.approx(1.0)
        assert len(report.recommendations) >= 1

    def test_warning_latency_regression_between_thresholds(self):
        base = _make_snapshot("base", [10.0, 10.1, 9.9, 10.0, 10.2, 9.8, 10.1, 10.0])
        cand = _make_snapshot("cand", [13.5, 13.7, 13.6, 13.8, 13.5, 13.9, 13.6, 13.7])
        report = detect_regression(base, cand)
        assert report.regressed is True
        assert report.severity is RegressionSeverity.WARNING
        assert 1.25 <= report.p95_ratio < 1.60

    def test_memory_regression_detected_independently_of_latency(self):
        base = _make_snapshot("base", [2.0] * 8, peak_kb=40.0)
        cand = _make_snapshot("cand", [2.0] * 8, peak_kb=280.0)
        report = detect_regression(base, cand)
        assert report.regressed is True
        assert report.severity is RegressionSeverity.CRITICAL
        assert report.memory_ratio == pytest.approx(7.0)
        assert any("memory" in r.lower() for r in report.reasons)

    def test_tiny_sub_threshold_jitter_ignored(self):
        base = _make_snapshot("base", [0.005] * 8, peak_kb=10.0)
        cand = _make_snapshot("cand", [0.015] * 8, peak_kb=14.0)
        report = detect_regression(
            base,
            cand,
            thresholds=RegressionThresholds(
                min_abs_latency_delta_ms=0.05, min_abs_memory_delta_kb=16.0
            ),
        )
        assert report.regressed is False


class TestRealProfilingAndAttribution:
    def test_capture_profile_and_hotspot_attribution_on_real_code(self):
        haystack_list = list(range(1200))
        haystack_set = frozenset(haystack_list)
        needles = list(range(0, 1200, 2))

        def fast_lookup() -> int:
            return sum(1 for n in needles if n in haystack_set)

        def slow_scan() -> int:
            hits = 0
            for n in needles:
                if n in haystack_list:
                    hits += 1
            return hits

        base = capture_profile(fast_lookup, label="fast", iterations=10, warmup=2)
        cand = capture_profile(slow_scan, label="slow", iterations=10, warmup=2)
        hotspots = attribute_cpu_hotspots(fast_lookup, slow_scan, iterations=4, top_n=3)
        report = detect_regression(base, cand, hotspots=hotspots)

        assert base.iterations == 10
        assert cand.p95_ms > base.p95_ms
        assert report.regressed is True
        assert any(h.function_name == "slow_scan" for h in hotspots)

    def test_attribute_cpu_hotspots_handles_already_active_profiler(self, monkeypatch):
        import cProfile

        def _boom(self):
            raise ValueError("Another profiling tool is already active")

        monkeypatch.setattr(cProfile.Profile, "enable", _boom)

        items = list(range(800))
        s = frozenset(items)
        fast = lambda: sum(1 for x in items if x in s)  # noqa: E731
        slow = lambda: sum(1 for x in items if x in items)  # noqa: E731

        spots = attribute_cpu_hotspots(fast, slow, iterations=3, top_n=2)
        assert len(spots) == 1
        assert spots[0].delta_ms > 0.0

    def test_evaluate_fix_confirms_recovery(self):
        items = [f"k-{i}" for i in range(1200)]
        haystack_list = items[::2]
        haystack_set = frozenset(haystack_list)

        def baseline():
            return sum(1 for x in items if x in haystack_set)

        def regressed():
            return sum(1 for x in items if x in haystack_list)

        base = capture_profile(baseline, label="base", iterations=10, warmup=2)
        regr = capture_profile(regressed, label="regr", iterations=8, warmup=1)
        fixed = capture_profile(baseline, label="fixed", iterations=10, warmup=2)

        verdict = evaluate_fix(
            base,
            regr,
            fixed,
            thresholds=RegressionThresholds(
                p95_ratio_warning=1.50,
                min_abs_latency_delta_ms=1.0,
            ),
        )
        assert verdict["fix_verified"] is True
        assert verdict["p95_speedup_vs_regressed"] > 10.0


class TestChangePointAndBisection:
    def test_cusum_detects_exact_deployment_shift(self):
        # 8 healthy releases around 10ms, then sustained jump to 22ms at index 8
        series = [10.0, 10.2, 9.8, 10.1, 9.9, 10.0, 10.3, 9.9, 22.1, 21.8, 22.4, 22.0]
        cp = detect_changepoint(series, warmup_points=6)
        assert cp.detected is True
        assert cp.index == 8
        assert cp.shift_ratio > 2.0

    def test_cusum_returns_not_detected_for_stable_series(self):
        series = [10.0, 10.1, 9.9, 10.2, 9.8, 10.0, 10.1, 9.9, 10.0, 10.2]
        cp = detect_changepoint(series, warmup_points=5)
        assert cp.detected is False
        assert cp.index is None

    def test_bisect_commits_isolates_culprit_in_logarithmic_probes(self):
        commits = [f"sha-{i:02d}" for i in range(32)]
        res = bisect_commits(commits, lambda c: int(c.split("-")[1]) >= 19)
        assert res.found is True
        assert res.first_bad_commit == "sha-19"
        assert res.commit_index == 19
        assert res.evaluations <= 7  # 1 tail check + ceil(log2(32)) + 1

    def test_bisect_commits_edge_cases(self):
        assert bisect_commits([], lambda _: True).found is False
        assert bisect_commits(["a", "b", "c"], lambda _: False).found is False
        first_bad = bisect_commits(["a", "b", "c"], lambda _: True)
        assert first_bad.found is True
        assert first_bad.first_bad_commit == "a"
        assert first_bad.commit_index == 0


class TestDemoArtifactContract:
    def test_run_demo_produces_valid_outputs(self):
        import run_demo

        rc = run_demo.main()
        assert rc == 0

        root = Path(__file__).resolve().parents[1]
        results_file = root / "outputs" / "results.json"
        summary_file = root / "outputs" / "summary.txt"
        dashboard_file = root / "outputs" / "dashboard.html"
        assert results_file.exists() and results_file.stat().st_size > 0
        assert summary_file.exists() and summary_file.stat().st_size > 0
        assert dashboard_file.exists() and dashboard_file.stat().st_size > 0

        data = json.loads(results_file.read_text(encoding="utf-8"))
        assert data["overall"]["all_regressions_detected"] is True
        assert data["overall"]["all_culprit_commits_isolated"] is True
        assert data["overall"]["all_fixes_verified"] is True
        assert len(data["scenarios"]) == 3
