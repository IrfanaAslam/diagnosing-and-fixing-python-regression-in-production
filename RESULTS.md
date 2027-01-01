# Real Execution Results & Verification Report

All numbers below were captured directly from running `python run_demo.py` and `python -m pytest -v` on **Python 3.12.10** (`Windows-11-10.0.26300-SP0`) at `2027-01-01T05:02:09Z`. Raw structured outputs live in [`outputs/results.json`](outputs/results.json) and [`outputs/summary.txt`](outputs/summary.txt).

---

## 1. Captured `outputs/summary.txt`

```text
Diagnosing and Fixing Python Regression in Production — Real Benchmark Summary
Generated: 2027-01-01T05:02:09.603942+00:00
Python: 3.12.10 | Platform: Windows-11-10.0.26300-SP0
------------------------------------------------------------------------------------------------
Scenario                         |  Base p95 |  Regr p95 |   Fix p95 | Speedup |   Peak Mem |         Bisect
------------------------------------------------------------------------------------------------
algorithmic_cpu_regression       |   0.229ms |  21.061ms |   0.142ms | 148.24x |    2->  2KB | c11-rel-2027.11 (5/16)
memory_allocation_regression     |   0.180ms |  10.633ms |   0.178ms |  59.62x | 2468->  2KB | c08-rel-2027.8 (5/16)
regex_hotpath_regression         |   2.812ms |   8.227ms |   2.811ms |   2.93x |  138->  3KB | c13-rel-2027.13 (5/16)
------------------------------------------------------------------------------------------------
VERDICT: detected=True | bisected=True | fixes_verified=True
```

---

## 2. Detailed Scenario Breakdown (from `outputs/results.json`)

### Scenario 1 — Algorithmic CPU Regression (`O(n)` → `O(n*m)` → `frozenset`)
- **Detection Verdict:** `critical` (`p95_ratio = 91.91x`, `+20.832 ms`, Welch `t = 684.84`, Cliff's `δ = 1.00`)
- **`cProfile` Top Suspect:** `_s1_regressed` (`run_demo.py:51`, `+20.102 ms/call` across 5 calls)
- **CUSUM Change-Point:** Detected exact deployment onset at index `8` (`pre_mean = 0.161 ms` → `post_mean = 20.842 ms`, `shift_ratio = 129.52x`)
- **Commit Bisection:** Isolated exact culprit **`c11-rel-2027.11`** in **5 / 16** evaluations
- **Fix Verification:** `fix_verified = true`, `post_fix_severity = none`, **`148.24x` p95 speedup** (`21.061 ms` → `0.142 ms`)

### Scenario 2 — Memory Allocation & GC Regression (Streaming → Eager Materialization → Generator)
- **Detection Verdict:** `critical`
  - Latency: `59.10x` p95 slowdown (`+10.453 ms`, Welch `t = 171.63`, Cliff's `δ = 1.00`)
  - Memory: **`1,191.90x` peak heap spike** (`2.07 KB` → `2,467.60 KB`, `+2,465.5 KB`)
  - GC Pressure: Gen-2 collections jumped from `0` to **`5`**
- **`cProfile` Top Suspects:** `_s2_regressed` (`+1.811 ms/call`) and `<method 'join' of 'str' objects>` (`+0.140 ms/call`)
- **CUSUM Change-Point:** Detected exact deployment onset at index `8` (`pre_mean = 0.164 ms` → `post_mean = 10.264 ms`, `shift_ratio = 62.74x`)
- **Commit Bisection:** Isolated exact culprit **`c08-rel-2027.8`** in **5 / 16** evaluations
- **Fix Verification:** `fix_verified = true`, **`59.62x` p95 speedup** (`10.633 ms` → `0.178 ms`), **`99.92%` peak heap reduction** (`2,467.6 KB` → `2.07 KB`)

### Scenario 3 — Regex Recompilation in Hot Loop (`re.compile` → per-line `re.search` → `re.compile`)
- **Detection Verdict:** `critical`
  - Latency: `2.93x` p95 slowdown (`+5.415 ms`, Welch `t = 91.59`, Cliff's `δ = 1.00`)
  - Memory: **`52.38x` peak heap spike** (`2.63 KB` → `137.80 KB`, `+135.2 KB`)
- **`cProfile` Top Suspects:**
  - `_s3_regressed` (`+2.938 ms/call`)
  - `re.search` (`+2.311 ms/call`, `2,250` calls)
  - `re._compile` (`+1.646 ms/call`, `2,250` calls)
- **CUSUM Change-Point:** Detected exact deployment onset at index `8` (`pre_mean = 2.715 ms` → `post_mean = 7.950 ms`, `shift_ratio = 2.93x`)
- **Commit Bisection:** Isolated exact culprit **`c13-rel-2027.13`** in **5 / 16** evaluations
- **Fix Verification:** `fix_verified = true`, **`2.93x` p95 speedup** (`8.227 ms` → `2.811 ms`), **`98.09%` peak heap reduction** (`137.80 KB` → `2.63 KB`)

---

## 3. Automated Test Suite Results (`python -m pytest -v`)

```text
tests/test_solver.py::TestRegressionDetection::test_identical_workloads_produce_no_false_positive PASSED [  8%]
tests/test_solver.py::TestRegressionDetection::test_critical_latency_regression_flagged_with_statistics PASSED [ 16%]
tests/test_solver.py::TestRegressionDetection::test_warning_latency_regression_between_thresholds PASSED [ 25%]
tests/test_solver.py::TestRegressionDetection::test_memory_regression_detected_independently_of_latency PASSED [ 33%]
tests/test_solver.py::TestRegressionDetection::test_tiny_sub_threshold_jitter_ignored PASSED [ 41%]
tests/test_solver.py::TestRealProfilingAndAttribution::test_capture_profile_and_hotspot_attribution_on_real_code PASSED [ 50%]
tests/test_solver.py::TestRealProfilingAndAttribution::test_evaluate_fix_confirms_recovery PASSED [ 58%]
tests/test_solver.py::TestChangePointAndBisection::test_cusum_detects_exact_deployment_shift PASSED [ 66%]
tests/test_solver.py::TestChangePointAndBisection::test_cusum_returns_not_detected_for_stable_series PASSED [ 75%]
tests/test_solver.py::TestChangePointAndBisection::test_bisect_commits_isolates_culprit_in_logarithmic_probes PASSED [ 83%]
tests/test_solver.py::TestChangePointAndBisection::test_bisect_commits_edge_cases PASSED [ 91%]
tests/test_solver.py::TestDemoArtifactContract::test_run_demo_produces_valid_outputs PASSED [100%]

12 passed in 3.26s
```
