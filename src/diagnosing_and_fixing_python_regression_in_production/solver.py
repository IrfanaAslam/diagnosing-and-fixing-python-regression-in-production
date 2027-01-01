"""
Core production Python regression diagnostics, statistical detection,
change-point localization, function-level attribution, and commit bisection.

Zero third-party runtime dependencies: uses only Python 3.12 standard library
primitives (`time.perf_counter_ns`, `time.process_time_ns`, `tracemalloc`,
`cProfile`, `pstats`, `statistics`, `math`) so it can be embedded safely in
production services, canary jobs, and CI regression gates.
"""
from __future__ import annotations

import cProfile
import gc
import math
import pstats
import statistics
import threading
import time
import tracemalloc
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable, Sequence


class RegressionSeverity(str, Enum):
    NONE = "none"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True)
class RegressionThresholds:
    """Guardrail thresholds for flagging latency, CPU, and memory regressions."""

    p95_ratio_warning: float = 1.25
    p95_ratio_critical: float = 1.60
    memory_ratio_warning: float = 1.35
    memory_ratio_critical: float = 2.00
    min_abs_latency_delta_ms: float = 0.05
    min_abs_memory_delta_kb: float = 16.0
    min_cliffs_delta: float = 0.33  # medium effect size


@dataclass(frozen=True)
class FunctionHotspot:
    """Single function-level CPU delta between baseline and candidate builds."""

    function_name: str
    filename: str
    lineno: int
    baseline_cumtime_ms: float
    candidate_cumtime_ms: float
    delta_ms: float
    candidate_calls: int


@dataclass(frozen=True)
class ProfileSnapshot:
    """Measured runtime and memory distribution for a workload."""

    label: str
    iterations: int
    latencies_ms: tuple[float, ...]
    mean_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    stdev_ms: float
    cpu_total_ms: float
    peak_memory_kb: float
    avg_memory_delta_kb: float
    gc_collections_delta: tuple[int, int, int]

    def summary_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "iterations": self.iterations,
            "mean_ms": round(self.mean_ms, 4),
            "p50_ms": round(self.p50_ms, 4),
            "p95_ms": round(self.p95_ms, 4),
            "p99_ms": round(self.p99_ms, 4),
            "stdev_ms": round(self.stdev_ms, 4),
            "cpu_total_ms": round(self.cpu_total_ms, 4),
            "peak_memory_kb": round(self.peak_memory_kb, 2),
            "avg_memory_delta_kb": round(self.avg_memory_delta_kb, 2),
            "gc_collections_delta": list(self.gc_collections_delta),
        }


@dataclass(frozen=True)
class RegressionReport:
    """Structured statistical verdict comparing a candidate against a baseline."""

    baseline_label: str
    candidate_label: str
    regressed: bool
    severity: RegressionSeverity
    p95_ratio: float
    p95_delta_ms: float
    mean_ratio: float
    memory_ratio: float
    memory_delta_kb: float
    welch_t: float
    cliffs_delta: float
    reasons: tuple[str, ...]
    hotspots: tuple[FunctionHotspot, ...] = field(default_factory=tuple)
    recommendations: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_label": self.baseline_label,
            "candidate_label": self.candidate_label,
            "regressed": self.regressed,
            "severity": self.severity.value,
            "p95_ratio": round(self.p95_ratio, 4),
            "p95_delta_ms": round(self.p95_delta_ms, 4),
            "mean_ratio": round(self.mean_ratio, 4),
            "memory_ratio": round(self.memory_ratio, 4),
            "memory_delta_kb": round(self.memory_delta_kb, 2),
            "welch_t": round(self.welch_t, 4),
            "cliffs_delta": round(self.cliffs_delta, 4),
            "reasons": list(self.reasons),
            "hotspots": [asdict(h) for h in self.hotspots],
            "recommendations": list(self.recommendations),
        }


@dataclass(frozen=True)
class ChangePointResult:
    """CUSUM change-point localization over a chronological latency series."""

    detected: bool
    index: int | None
    pre_mean: float
    post_mean: float
    shift_ratio: float
    peak_cusum: float
    threshold: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "index": self.index,
            "pre_mean": round(self.pre_mean, 4),
            "post_mean": round(self.post_mean, 4),
            "shift_ratio": round(self.shift_ratio, 4),
            "peak_cusum": round(self.peak_cusum, 4),
            "threshold": round(self.threshold, 4),
        }


@dataclass(frozen=True)
class BisectResult:
    """Result of binary-searching a commit sequence for the first bad release."""

    found: bool
    first_bad_commit: str | None
    commit_index: int | None
    evaluations: int
    total_commits: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return float(sorted_values[lo])
    weight = rank - lo
    return float(sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight)


def _welch_t(a: Sequence[float], b: Sequence[float]) -> float:
    """Positive Welch's t-statistic indicates candidate `b` is slower than `a`."""
    if len(a) < 2 or len(b) < 2:
        return 0.0
    mean_a = statistics.fmean(a)
    mean_b = statistics.fmean(b)
    var_a = statistics.variance(a)
    var_b = statistics.variance(b)
    denom = math.sqrt((var_a / len(a)) + (var_b / len(b)))
    if denom == 0.0:
        if mean_b == mean_a:
            return 0.0
        return math.copysign(999.0, mean_b - mean_a)
    return (mean_b - mean_a) / denom


def _cliffs_delta(baseline: Sequence[float], candidate: Sequence[float]) -> float:
    """
    Non-parametric effect size in [-1.0, +1.0].

    +1.0 means every candidate sample was strictly slower than every baseline
    sample; 0.0 means stochastically identical distributions.
    """
    if not baseline or not candidate:
        return 0.0
    greater = 0
    less = 0
    for c in candidate:
        for b in baseline:
            if c > b:
                greater += 1
            elif c < b:
                less += 1
    total = len(baseline) * len(candidate)
    return (greater - less) / total


def capture_profile(
    fn: Callable[[], Any],
    *,
    label: str,
    iterations: int = 25,
    warmup: int = 3,
    track_memory: bool = True,
) -> ProfileSnapshot:
    """
    Measure real latency, CPU time, heap allocation peak/delta, and GC counts.
    """
    if iterations < 1:
        raise ValueError("iterations must be >= 1")

    for _ in range(max(0, warmup)):
        fn()

    gc.collect()
    gc_before = gc.get_count()

    was_tracing = tracemalloc.is_tracing()
    if track_memory and not was_tracing:
        tracemalloc.start()

    latencies_ms: list[float] = []
    mem_deltas_kb: list[float] = []
    peak_kb = 0.0

    cpu_start_ns = time.process_time_ns()
    try:
        for _ in range(iterations):
            if track_memory:
                tracemalloc.reset_peak()
                mem_before, _ = tracemalloc.get_traced_memory()
            t0 = time.perf_counter_ns()
            fn()
            elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            latencies_ms.append(elapsed_ms)

            if track_memory:
                mem_after, mem_peak = tracemalloc.get_traced_memory()
                peak_kb = max(peak_kb, mem_peak / 1024.0)
                mem_deltas_kb.append(max(0.0, (mem_after - mem_before) / 1024.0))
    finally:
        cpu_total_ms = (time.process_time_ns() - cpu_start_ns) / 1_000_000.0
        if track_memory and not was_tracing:
            tracemalloc.stop()

    gc_after = gc.get_count()
    gc_delta = (
        max(0, gc_after[0] - gc_before[0]),
        max(0, gc_after[1] - gc_before[1]),
        max(0, gc_after[2] - gc_before[2]),
    )

    ordered = sorted(latencies_ms)
    mean_ms = statistics.fmean(ordered)
    stdev_ms = statistics.stdev(ordered) if len(ordered) >= 2 else 0.0
    avg_mem_delta = statistics.fmean(mem_deltas_kb) if mem_deltas_kb else 0.0

    return ProfileSnapshot(
        label=label,
        iterations=iterations,
        latencies_ms=tuple(latencies_ms),
        mean_ms=mean_ms,
        p50_ms=_percentile(ordered, 50.0),
        p95_ms=_percentile(ordered, 95.0),
        p99_ms=_percentile(ordered, 99.0),
        stdev_ms=stdev_ms,
        cpu_total_ms=cpu_total_ms,
        peak_memory_kb=peak_kb,
        avg_memory_delta_kb=avg_mem_delta,
        gc_collections_delta=gc_delta,
    )


_PROFILE_LOCK = threading.Lock()


def attribute_cpu_hotspots(
    baseline_fn: Callable[[], Any],
    candidate_fn: Callable[[], Any],
    *,
    iterations: int = 10,
    top_n: int = 5,
) -> tuple[FunctionHotspot, ...]:
    """
    Diff `cProfile` cumulative timings between baseline and candidate callables
    to isolate the exact functions driving a CPU regression.

    Thread-safe and resilient under environments (such as Streamlit Cloud or
    IDE debuggers) where another profiler is already active: if `cProfile`
    raises `ValueError`, falls back cleanly to direct `perf_counter_ns`
    attribution on the target callable rather than crashing.
    """
    if iterations < 1:
        raise ValueError("iterations must be >= 1")

    def _run_cprofile(fn: Callable[[], Any]) -> dict[tuple[str, int, str], tuple[int, float]]:
        prof = cProfile.Profile()
        prof.enable()
        try:
            for _ in range(iterations):
                fn()
        finally:
            prof.disable()
        stats = pstats.Stats(prof)
        out: dict[tuple[str, int, str], tuple[int, float]] = {}
        for (filename, lineno, func_name), (cc, nc, tt, ct, _) in stats.stats.items():
            out[(filename, lineno, func_name)] = (nc, (ct / iterations) * 1000.0)
        return out

    def _fallback_direct() -> tuple[FunctionHotspot, ...]:
        t0 = time.perf_counter_ns()
        for _ in range(iterations):
            baseline_fn()
        base_ms = ((time.perf_counter_ns() - t0) / 1_000_000.0) / iterations

        t1 = time.perf_counter_ns()
        for _ in range(iterations):
            candidate_fn()
        cand_ms = ((time.perf_counter_ns() - t1) / 1_000_000.0) / iterations

        delta = cand_ms - base_ms
        if delta <= 0.01:
            return ()
        code = getattr(candidate_fn, "__code__", None)
        return (
            FunctionHotspot(
                function_name=getattr(candidate_fn, "__name__", "candidate"),
                filename=code.co_filename if code else "<callable>",
                lineno=code.co_firstlineno if code else 0,
                baseline_cumtime_ms=round(base_ms, 4),
                candidate_cumtime_ms=round(cand_ms, 4),
                delta_ms=round(delta, 4),
                candidate_calls=iterations,
            ),
        )

    try:
        with _PROFILE_LOCK:
            base_stats = _run_cprofile(baseline_fn)
            cand_stats = _run_cprofile(candidate_fn)
    except ValueError:
        return _fallback_direct()

    # Index baseline by function name as fallback when candidate moved lines
    base_by_name: dict[str, float] = {}
    for (_, _, fname), (_, ct_ms) in base_stats.items():
        base_by_name[fname] = max(base_by_name.get(fname, 0.0), ct_ms)

    deltas: list[FunctionHotspot] = []
    for (filename, lineno, func_name), (calls, cand_ms) in cand_stats.items():
        if "<built-in method builtins.exec>" in func_name or "cProfile" in filename:
            continue
        base_ms = base_stats.get((filename, lineno, func_name), (0, base_by_name.get(func_name, 0.0)))[1]
        delta = cand_ms - base_ms
        if delta > 0.01:
            deltas.append(
                FunctionHotspot(
                    function_name=func_name,
                    filename=filename,
                    lineno=lineno,
                    baseline_cumtime_ms=round(base_ms, 4),
                    candidate_cumtime_ms=round(cand_ms, 4),
                    delta_ms=round(delta, 4),
                    candidate_calls=calls,
                )
            )

    deltas.sort(key=lambda h: h.delta_ms, reverse=True)
    return tuple(deltas[:top_n])


def detect_regression(
    baseline: ProfileSnapshot,
    candidate: ProfileSnapshot,
    *,
    thresholds: RegressionThresholds | None = None,
    hotspots: Sequence[FunctionHotspot] = (),
) -> RegressionReport:
    """
    Combine robust ratio gates, Welch's t-test, and Cliff's delta effect size
    to issue an honest, low-false-positive regression verdict.
    """
    cfg = thresholds or RegressionThresholds()

    base_p95 = max(baseline.p95_ms, 1e-6)
    base_mean = max(baseline.mean_ms, 1e-6)
    base_mem = max(baseline.peak_memory_kb, 1e-6)

    p95_ratio = candidate.p95_ms / base_p95
    p95_delta_ms = candidate.p95_ms - baseline.p95_ms
    mean_ratio = candidate.mean_ms / base_mean
    memory_ratio = candidate.peak_memory_kb / base_mem
    memory_delta_kb = candidate.peak_memory_kb - baseline.peak_memory_kb

    welch_t = _welch_t(baseline.latencies_ms, candidate.latencies_ms)
    cliffs = _cliffs_delta(baseline.latencies_ms, candidate.latencies_ms)

    severity = RegressionSeverity.NONE
    reasons: list[str] = []
    recommendations: list[str] = []

    statistically_significant = welch_t >= 2.0 and cliffs >= cfg.min_cliffs_delta

    if p95_delta_ms >= cfg.min_abs_latency_delta_ms and statistically_significant:
        if p95_ratio >= cfg.p95_ratio_critical:
            severity = RegressionSeverity.CRITICAL
            reasons.append(
                f"Critical p95 latency regression: {p95_ratio:.2f}x "
                f"(+{p95_delta_ms:.3f} ms, Welch t={welch_t:.2f}, Cliff's delta={cliffs:.2f})."
            )
        elif p95_ratio >= cfg.p95_ratio_warning:
            severity = RegressionSeverity.WARNING
            reasons.append(
                f"Warning p95 latency regression: {p95_ratio:.2f}x "
                f"(+{p95_delta_ms:.3f} ms, Welch t={welch_t:.2f}, Cliff's delta={cliffs:.2f})."
            )

    if memory_delta_kb >= cfg.min_abs_memory_delta_kb:
        if memory_ratio >= cfg.memory_ratio_critical:
            severity = RegressionSeverity.CRITICAL
            reasons.append(
                f"Critical peak memory regression: {memory_ratio:.2f}x "
                f"(+{memory_delta_kb:.1f} KB traced heap)."
            )
        elif memory_ratio >= cfg.memory_ratio_warning:
            if severity is RegressionSeverity.NONE:
                severity = RegressionSeverity.WARNING
            reasons.append(
                f"Warning peak memory regression: {memory_ratio:.2f}x "
                f"(+{memory_delta_kb:.1f} KB traced heap)."
            )

    if severity is not RegressionSeverity.NONE:
        if p95_ratio >= cfg.p95_ratio_warning:
            recommendations.append(
                "Inspect top cProfile delta hotspots for O(n^2) scans, "
                "uncompiled regexes in loops, or redundant serialization."
            )
        if memory_ratio >= cfg.memory_ratio_warning:
            recommendations.append(
                "Replace eager full-collection copies with generators/streaming "
                "iterators and bound in-memory caches (e.g., functools.lru_cache)."
            )
        if hotspots:
            top = hotspots[0]
            recommendations.append(
                f"Primary CPU suspect: `{top.function_name}` "
                f"(+{top.delta_ms:.3f} ms/call across {top.candidate_calls} calls)."
            )

    return RegressionReport(
        baseline_label=baseline.label,
        candidate_label=candidate.label,
        regressed=severity is not RegressionSeverity.NONE,
        severity=severity,
        p95_ratio=p95_ratio,
        p95_delta_ms=p95_delta_ms,
        mean_ratio=mean_ratio,
        memory_ratio=memory_ratio,
        memory_delta_kb=memory_delta_kb,
        welch_t=welch_t,
        cliffs_delta=cliffs,
        reasons=tuple(reasons),
        hotspots=tuple(hotspots),
        recommendations=tuple(recommendations),
    )


def detect_changepoint(
    series: Sequence[float],
    *,
    warmup_points: int = 5,
    slack_sigma: float = 0.5,
    threshold_sigma: float = 4.0,
) -> ChangePointResult:
    """
    One-sided upper CUSUM change-point detector for production telemetry.

    Identifies the earliest deployment index where a sustained upward latency
    shift began without requiring manual static threshold tuning.
    """
    if len(series) < warmup_points + 2:
        mean_val = statistics.fmean(series) if series else 0.0
        return ChangePointResult(
            detected=False,
            index=None,
            pre_mean=mean_val,
            post_mean=mean_val,
            shift_ratio=1.0,
            peak_cusum=0.0,
            threshold=0.0,
        )

    baseline_slice = series[:warmup_points]
    mu0 = statistics.fmean(baseline_slice)
    sigma0 = (
        statistics.stdev(baseline_slice)
        if len(baseline_slice) >= 2
        else max(mu0 * 0.05, 1e-6)
    )
    sigma0 = max(sigma0, max(mu0 * 0.02, 1e-6))

    k = slack_sigma * sigma0
    h = threshold_sigma * sigma0

    cusum = 0.0
    peak_cusum = 0.0
    triggered = False

    for idx, val in enumerate(series):
        if idx < warmup_points:
            continue
        cusum = max(0.0, cusum + (val - mu0 - k))
        if cusum < 1e-9:
            cusum = 0.0
        if cusum > peak_cusum:
            peak_cusum = cusum
        if cusum > h:
            triggered = True

    if not triggered:
        mean_all = statistics.fmean(series)
        return ChangePointResult(
            detected=False,
            index=None,
            pre_mean=mu0,
            post_mean=mean_all,
            shift_ratio=mean_all / max(mu0, 1e-6),
            peak_cusum=peak_cusum,
            threshold=h,
        )

    # Once CUSUM confirms a sustained shift, pinpoint the exact change-point
    # index via minimum two-segment sum of squared errors (exact MLE for mean shift).
    best_idx = warmup_points
    best_sse = float("inf")
    for split in range(warmup_points, len(series)):
        left = series[:split]
        right = series[split:]
        l_mean = statistics.fmean(left)
        r_mean = statistics.fmean(right)
        sse = sum((x - l_mean) ** 2 for x in left) + sum(
            (x - r_mean) ** 2 for x in right
        )
        if sse < best_sse:
            best_sse = sse
            best_idx = split

    pre_mean = statistics.fmean(series[:best_idx])
    post_mean = statistics.fmean(series[best_idx:])
    return ChangePointResult(
        detected=True,
        index=best_idx,
        pre_mean=pre_mean,
        post_mean=post_mean,
        shift_ratio=post_mean / max(pre_mean, 1e-6),
        peak_cusum=peak_cusum,
        threshold=h,
    )


def bisect_commits(
    commits: Sequence[str],
    is_regressed: Callable[[str], bool],
) -> BisectResult:
    """
    Deterministic binary search over a chronological commit list `[good ... bad]`
    to isolate the first commit introducing a regression in O(log2 N) probes.
    """
    n = len(commits)
    if n == 0:
        return BisectResult(
            found=False,
            first_bad_commit=None,
            commit_index=None,
            evaluations=0,
            total_commits=0,
        )

    evals = 0

    def probe(i: int) -> bool:
        nonlocal evals
        evals += 1
        return bool(is_regressed(commits[i]))

    # Fast check: if latest commit is not regressed, nothing to bisect.
    if not probe(n - 1):
        return BisectResult(
            found=False,
            first_bad_commit=None,
            commit_index=None,
            evaluations=evals,
            total_commits=n,
        )

    if n == 1:
        return BisectResult(
            found=True,
            first_bad_commit=commits[0],
            commit_index=0,
            evaluations=evals,
            total_commits=n,
        )

    lo = 0
    hi = n - 1  # invariant: commits[hi] is known regressed
    while lo < hi:
        mid = (lo + hi) // 2
        if probe(mid):
            hi = mid
        else:
            lo = mid + 1

    return BisectResult(
        found=True,
        first_bad_commit=commits[lo],
        commit_index=lo,
        evaluations=evals,
        total_commits=n,
    )


def evaluate_fix(
    baseline: ProfileSnapshot,
    regressed: ProfileSnapshot,
    fixed: ProfileSnapshot,
    *,
    thresholds: RegressionThresholds | None = None,
) -> dict[str, Any]:
    """
    Verify that a candidate fix eliminates the regression relative to the
    original baseline and quantify exact latency & memory recovery.
    """
    vs_baseline = detect_regression(baseline, fixed, thresholds=thresholds)
    speedup_vs_regressed = regressed.p95_ms / max(fixed.p95_ms, 1e-6)
    mem_reduction_pct = (
        ((regressed.peak_memory_kb - fixed.peak_memory_kb) / regressed.peak_memory_kb)
        * 100.0
        if regressed.peak_memory_kb > 0
        else 0.0
    )
    return {
        "fix_verified": not vs_baseline.regressed,
        "post_fix_severity": vs_baseline.severity.value,
        "p95_speedup_vs_regressed": round(speedup_vs_regressed, 2),
        "p95_ratio_vs_baseline": round(vs_baseline.p95_ratio, 4),
        "peak_memory_reduction_pct": round(mem_reduction_pct, 2),
        "baseline_p95_ms": round(baseline.p95_ms, 4),
        "regressed_p95_ms": round(regressed.p95_ms, 4),
        "fixed_p95_ms": round(fixed.p95_ms, 4),
        "baseline_peak_kb": round(baseline.peak_memory_kb, 2),
        "regressed_peak_kb": round(regressed.peak_memory_kb, 2),
        "fixed_peak_kb": round(fixed.peak_memory_kb, 2),
    }
