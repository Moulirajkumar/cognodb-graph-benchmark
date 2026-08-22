"""Latency statistics.

Percentile definition matters when you report p95 off ~100 samples, and
benchmarks that omit it are not reproducible. We use the **nearest-rank
(inclusive) method on the sorted sample**: p95 of n samples is the element at
index `ceil(0.95 * n) - 1`. No interpolation. That choice means every reported
percentile is an actually-observed latency rather than a synthetic average of
two neighbours, which is what you want when arguing about tail behaviour.

We keep every raw sample on disk. Percentiles are a lossy summary, and a
reviewer who disagrees with our definition can recompute theirs from the raw
arrays in results/raw/.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field, asdict


def percentile(sorted_samples: list[float], q: float) -> float:
    """Nearest-rank inclusive percentile. `q` in [0, 1]. Input must be sorted."""
    if not sorted_samples:
        return float("nan")
    rank = math.ceil(q * len(sorted_samples))
    idx = min(max(rank - 1, 0), len(sorted_samples) - 1)
    return sorted_samples[idx]


@dataclass
class LatencySummary:
    """Summary of one workload's measured latencies, in milliseconds."""

    workload: str
    n: int
    errors: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    min_ms: float
    max_ms: float
    mean_ms: float
    stdev_ms: float
    #: Distinct error strings seen, truncated. Empty when the run was clean.
    error_samples: list[str] = field(default_factory=list)
    #: True when the workload was cut short (e.g. repeated timeouts).
    aborted: bool = False
    abort_reason: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def summarise(
    workload: str,
    latencies_ms: list[float],
    errors: list[str],
    *,
    aborted: bool = False,
    abort_reason: str | None = None,
) -> LatencySummary:
    ordered = sorted(latencies_ms)
    n = len(ordered)
    uniq: list[str] = []
    for e in errors:
        trimmed = e[:200]
        if trimmed not in uniq:
            uniq.append(trimmed)
    return LatencySummary(
        workload=workload,
        n=n,
        errors=len(errors),
        p50_ms=percentile(ordered, 0.50),
        p95_ms=percentile(ordered, 0.95),
        p99_ms=percentile(ordered, 0.99),
        min_ms=ordered[0] if n else float("nan"),
        max_ms=ordered[-1] if n else float("nan"),
        mean_ms=statistics.fmean(ordered) if n else float("nan"),
        stdev_ms=statistics.stdev(ordered) if n > 1 else 0.0,
        error_samples=uniq[:5],
        aborted=aborted,
        abort_reason=abort_reason,
    )


@dataclass
class ThroughputSummary:
    """One point on the mixed read/write concurrency sweep."""

    concurrency: int
    duration_s: float
    operations: int
    reads: int
    writes: int
    errors: int
    qps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    error_samples: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def summarise_throughput(
    concurrency: int,
    duration_s: float,
    latencies_ms: list[float],
    reads: int,
    writes: int,
    errors: list[str],
) -> ThroughputSummary:
    ordered = sorted(latencies_ms)
    ops = reads + writes
    uniq: list[str] = []
    for e in errors:
        trimmed = e[:200]
        if trimmed not in uniq:
            uniq.append(trimmed)
    return ThroughputSummary(
        concurrency=concurrency,
        duration_s=duration_s,
        operations=ops,
        reads=reads,
        writes=writes,
        errors=len(errors),
        # Successful operations per wall-clock second of the measurement window.
        qps=ops / duration_s if duration_s else 0.0,
        p50_ms=percentile(ordered, 0.50),
        p95_ms=percentile(ordered, 0.95),
        p99_ms=percentile(ordered, 0.99),
        error_samples=uniq[:5],
    )


def relative_stdev(values: list[float]) -> float:
    """Coefficient of variation as a percentage.

    Used for the run-to-run variance table: we repeat the whole suite R times
    and report CV of the per-run p50. A single-run benchmark on a burstable
    free tier is close to meaningless, and this is the number that shows it.
    """
    clean = [v for v in values if v == v]  # drop NaN
    if len(clean) < 2:
        return 0.0
    mean = statistics.fmean(clean)
    return (statistics.stdev(clean) / mean * 100.0) if mean else 0.0
