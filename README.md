# Diagnosing and Fixing Python Regression in Production

A zero-dependency Python 3.12 toolkit for **detecting, attributing, bisecting, and verifying production performance and memory regressions** in live Python services, canary pipelines, and CI gates.

> **Provenance:** Built from GapIntel verified technology gap `python:regression` (82 corroborated engineering reports across 4 independent sources; Phase 5 `new_technology` strategy, `opportunity_score = 0.7193`).

---

## Why This Exists

Production Python regressions rarely crash with a traceback. Instead, p95 latency creeps up 3x–100x, heap allocations trigger Gen-2 GC pauses, or a subtle loop change turns an `O(n)` endpoint into `O(n²)`. Static alert thresholds either spam on-call engineers with noise or miss regressions until customers complain.

This toolkit combines five deterministic, stdlib-only primitives:

1. **Production Profiler (`capture_profile`):** Captures real wall-clock percentiles (`p50`, `p95`, `p99`), CPU time (`process_time_ns`), peak & delta traced heap (`tracemalloc`), and GC collection deltas (`gc.get_count`).
2. **Low-Noise Statistical Gate (`detect_regression`):** Requires **both** practical ratio/absolute impact AND statistical significance (**Welch's t-test** + non-parametric **Cliff's delta** effect size) before raising `warning` or `critical`.
3. **CUSUM + MLE Change-Point Localizer (`detect_changepoint`):** Detects sustained upward shifts in deployment telemetry and pinpoints the exact release index where degradation began.
4. **`cProfile` Root-Cause Attributor (`attribute_cpu_hotspots`):** Diffs cumulative function timings between baseline and candidate builds to surface the exact culprit function and line number.
5. **Logarithmic Commit Bisector & Fix Verifier (`bisect_commits`, `evaluate_fix`):** Isolates the first bad commit in $\lceil \log_2 N \rceil + 1$ probes and verifies that a candidate patch actually restores baseline latency and heap usage.

---

## Project Layout

```text
diagnosing-and-fixing-python-regression-in-production/
├── src/diagnosing_and_fixing_python_regression_in_production/
│   ├── __init__.py       # Public exports
│   └── solver.py         # Profiler, statistical detector, CUSUM, cProfile diff, bisect, fix verifier
├── tests/
│   └── test_solver.py    # 12 automated pytest tests covering edge cases & real workloads
├── outputs/
│   ├── results.json      # Structured real benchmark & attribution outputs
│   └── summary.txt       # Executive table of measured results
├── run_demo.py           # Live 3-scenario regression & fix benchmark runner
├── README.md             # You are here
├── RESULTS.md            # Embedded real captured outputs and test report
└── POST.md               # Publish-ready technical deep-dive article
```

---

## Quickstart

Requires **Python 3.12+** (zero third-party runtime dependencies; `pytest` for tests).

```bash
# 1. Run the live 3-scenario benchmark and generate real outputs under outputs/
python run_demo.py

# 2. Run the full automated test suite
python -m pytest -q
```

---

## Minimal Usage Example

```python
from diagnosing_and_fixing_python_regression_in_production import (
    attribute_cpu_hotspots,
    capture_profile,
    detect_regression,
    evaluate_fix,
)

base = capture_profile(baseline_handler, label="v2.3.9", iterations=25)
cand = capture_profile(candidate_handler, label="v2.4.0", iterations=25)
hotspots = attribute_cpu_hotspots(baseline_handler, candidate_handler, iterations=5)

report = detect_regression(base, cand, hotspots=hotspots)
if report.regressed:
    print(report.severity.value, report.reasons)
    for h in report.hotspots[:3]:
        print(f"  suspect: {h.function_name} (+{h.delta_ms:.3f} ms/call)")

# Verify your patch before shipping
fixed = capture_profile(patched_handler, label="v2.4.1", iterations=25)
print(evaluate_fix(base, cand, fixed))
```

---

## Verified Benchmark Snapshot

See [`RESULTS.md`](RESULTS.md) and [`outputs/results.json`](outputs/results.json) for full captured logs and metrics.

| Scenario | Baseline p95 | Regressed p95 | Fixed p95 | Speedup | Peak Heap (Regr → Fix) | Commit Bisect |
|---|---:|---:|---:|---:|---:|---|
| Algorithmic CPU (`O(n)` → `O(n*m)` → `frozenset`) | `0.229 ms` | `21.061 ms` | `0.142 ms` | **148.24x** | `1.77 → 2.05 KB` | `c11-rel-2027.11` (`5/16`) |
| Memory & GC (streaming → eager copy → generator) | `0.180 ms` | `10.633 ms` | `0.178 ms` | **59.62x** | `2,467.6 → 2.07 KB` (**-99.92%**) | `c08-rel-2027.8` (`5/16`) |
| Regex Hot Path (compiled → per-line compile → compiled) | `2.812 ms` | `8.227 ms` | `2.811 ms` | **2.93x** | `137.8 → 2.63 KB` (**-98.09%**) | `c13-rel-2027.13` (`5/16`) |
