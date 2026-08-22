"""Measurement orchestration: cold start, warm-up, read workloads, and the
mixed read/write concurrency sweep.

The measurement discipline here is the part of the submission that matters most,
so the reasoning is spelled out inline:

* **Cold start is captured before warm-up and reported separately.** On a
  burstable free tier the first query after connect can be one to two orders of
  magnitude slower than the steady state. Folding that into p95 would be
  indistinguishable from a genuinely slow engine.

* **Warm-up is a fixed iteration count, not a fixed duration.** Equal wall-clock
  warm-up gives a fast engine more warm-up *work* than a slow one, which biases
  in favour of the engine that was already winning.

* **Repetitions are whole-suite, not per-workload.** Running workload X a
  hundred times back-to-back and calling the spread "variance" only measures
  within-burst jitter. Re-running the entire suite R times captures the drift
  that actually dominates on shared free tiers: throttle windows, credit
  exhaustion, and noisy neighbours.

* **Workloads abort rather than hang.** If a workload exceeds its per-query
  budget too many times, we stop issuing, mark it aborted, and keep the samples
  we have. An aborted workload is reported as aborted -- never as a fast one
  with a small n.
"""

from __future__ import annotations

import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .adapters.base import GraphAdapter, LoadResult, Footprint
from .metrics import (
    LatencySummary,
    ThroughputSummary,
    summarise,
    summarise_throughput,
)
from .workloads import (
    CONCURRENCY_LEVELS,
    READ_KEYS,
    WORKLOADS,
    WRITE_RATIO,
    WorkloadPlan,
)


@dataclass
class RunConfig:
    iterations: int = 120          # measured samples per read workload (>=100 per brief)
    warmup: int = 20               # discarded iterations before measuring
    repetitions: int = 3           # whole-suite repeats, for the variance table
    mixed_duration_s: float = 20.0 # per concurrency level
    concurrency_levels: tuple[int, ...] = CONCURRENCY_LEVELS
    query_budget_s: float = 30.0   # single-query budget before counting a strike
    max_strikes: int = 5           # strikes before aborting a workload
    seed: int = 4242


@dataclass
class PlatformRun:
    """Everything measured for one platform in one invocation."""

    platform: str
    ok: bool
    schema_ddl: list[str] = field(default_factory=list)
    load: LoadResult | None = None
    cold_start_ms: dict[str, float] = field(default_factory=dict)
    #: workload key -> per-repetition summaries
    reads: dict[str, list[LatencySummary]] = field(default_factory=dict)
    mixed: list[ThroughputSummary] = field(default_factory=list)
    footprint: Footprint | None = None
    error: str | None = None
    raw_latencies: dict[str, list[float]] = field(default_factory=dict)


def measure_cold_start(adapter: GraphAdapter, plan: WorkloadPlan) -> dict[str, float]:
    """First-touch latency for a representative read of each shape.

    Run immediately after connect and before any warm-up, so page cache, query
    plan cache and JIT are all cold. Reported in its own table.
    """
    out: dict[str, float] = {}
    for key in ("point_lookup", "hop1", "hop2", "agg_group_by"):
        wl = WORKLOADS[key]
        params = plan.params_for(key, 0)
        t0 = time.perf_counter()
        try:
            adapter.run(adapter.query_for(key, wl.cypher), params)
            out[key] = (time.perf_counter() - t0) * 1000.0
        except Exception:
            out[key] = float("nan")
    return out


def run_read_workload(
    adapter: GraphAdapter,
    key: str,
    plan: WorkloadPlan,
    cfg: RunConfig,
) -> tuple[LatencySummary, list[float]]:
    wl = WORKLOADS[key]
    cypher = adapter.query_for(key, wl.cypher)

    for i in range(cfg.warmup):
        try:
            adapter.run(cypher, plan.params_for(key, i))
        except Exception:
            pass  # warm-up failures are not measurements; the real run records them

    latencies: list[float] = []
    errors: list[str] = []
    strikes = 0
    aborted = False
    abort_reason = None

    for i in range(cfg.iterations):
        params = plan.params_for(key, i + cfg.warmup)
        t0 = time.perf_counter()
        try:
            adapter.run(cypher, params)
            elapsed = time.perf_counter() - t0
            latencies.append(elapsed * 1000.0)
            if elapsed > cfg.query_budget_s:
                strikes += 1
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            strikes += 1
        if strikes >= cfg.max_strikes:
            aborted = True
            abort_reason = (
                f"{strikes} queries exceeded the {cfg.query_budget_s:g}s budget or "
                f"errored, after {i + 1}/{cfg.iterations} iterations"
            )
            break

    return (
        summarise(key, latencies, errors, aborted=aborted, abort_reason=abort_reason),
        latencies,
    )


def run_mixed(
    adapter: GraphAdapter,
    plan: WorkloadPlan,
    cfg: RunConfig,
    concurrency: int,
) -> ThroughputSummary:
    """Closed-loop mixed read/write for a fixed duration at fixed concurrency.

    Closed-loop (each worker issues its next op as soon as the previous returns)
    rather than open-loop at a target rate: we are looking for the tier's
    saturation point, and an open-loop harness against a 0.5 vCPU instance would
    simply queue without telling us anything the closed-loop run does not.
    """
    read_wl = WORKLOADS["hop1"]
    write_wl = WORKLOADS["write_touch"]
    read_q = adapter.query_for("hop1", read_wl.cypher)
    write_q = adapter.query_for("write_touch", write_wl.cypher)

    stop_at = time.perf_counter() + cfg.mixed_duration_s
    workers = [adapter.new_session() for _ in range(concurrency)]

    def worker(widx: int) -> tuple[list[float], int, int, list[str]]:
        rng = random.Random(cfg.seed + widx)
        handle = workers[widx]
        lat: list[float] = []
        errs: list[str] = []
        reads = writes = 0
        n = 0
        while time.perf_counter() < stop_at:
            node = plan.mixed_nodes[(widx * 7919 + n) % len(plan.mixed_nodes)]
            is_write = rng.random() < WRITE_RATIO
            t0 = time.perf_counter()
            try:
                if is_write:
                    handle.run(write_q, {"id": node, "ts": 1_700_000_000 + n})
                    writes += 1
                else:
                    handle.run(read_q, {"id": node})
                    reads += 1
                lat.append((time.perf_counter() - t0) * 1000.0)
            except Exception as exc:
                errs.append(f"{type(exc).__name__}: {exc}")
            n += 1
        return lat, reads, writes, errs

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(worker, range(concurrency)))
    duration = time.perf_counter() - t0

    for w in workers:
        closer = getattr(w, "close_session_only", None)
        if closer and w is not adapter:
            closer()

    all_lat = [x for r in results for x in r[0]]
    reads = sum(r[1] for r in results)
    writes = sum(r[2] for r in results)
    errs = [e for r in results for e in r[3]]
    return summarise_throughput(concurrency, duration, all_lat, reads, writes, errs)


def benchmark_platform(
    adapter: GraphAdapter,
    nodes: list[dict],
    edges: list[tuple[int, int]],
    plan: WorkloadPlan,
    cfg: RunConfig,
    *,
    skip_load: bool = False,
) -> PlatformRun:
    run = PlatformRun(platform=adapter.key, ok=False)
    try:
        adapter.connect()
    except Exception as exc:
        run.error = f"connect failed: {type(exc).__name__}: {exc}"
        return run

    try:
        if not skip_load:
            adapter.reset()
            run.schema_ddl = adapter.setup_schema()
            run.load = adapter.load(nodes, edges)
        else:
            run.schema_ddl = ["(load skipped: --skip-load, reusing existing data)"]

        run.cold_start_ms = measure_cold_start(adapter, plan)

        for rep in range(cfg.repetitions):
            for key in READ_KEYS:
                summary, raw = run_read_workload(adapter, key, plan, cfg)
                run.reads.setdefault(key, []).append(summary)
                if rep == 0:
                    run.raw_latencies[key] = raw

        for level in cfg.concurrency_levels:
            run.mixed.append(run_mixed(adapter, plan, cfg, level))

        run.footprint = adapter.footprint()
        run.ok = True
    except Exception as exc:
        run.error = f"{type(exc).__name__}: {exc}"
    finally:
        adapter.close()
    return run
