"""
Production Python Regression Diagnostics & Root-Cause Attribution Toolkit.

Built from GapIntel verified gap `python:regression` (82 corroborated
observations across 4 independent sources).
"""
from .solver import (
    BisectResult,
    ChangePointResult,
    FunctionHotspot,
    ProfileSnapshot,
    RegressionReport,
    RegressionSeverity,
    RegressionThresholds,
    attribute_cpu_hotspots,
    bisect_commits,
    capture_profile,
    detect_changepoint,
    detect_regression,
    evaluate_fix,
)

__all__ = [
    "BisectResult",
    "ChangePointResult",
    "FunctionHotspot",
    "ProfileSnapshot",
    "RegressionReport",
    "RegressionSeverity",
    "RegressionThresholds",
    "attribute_cpu_hotspots",
    "bisect_commits",
    "capture_profile",
    "detect_changepoint",
    "detect_regression",
    "evaluate_fix",
]
