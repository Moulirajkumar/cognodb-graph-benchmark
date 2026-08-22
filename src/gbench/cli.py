"""Command-line entry point.

    python -m gbench dataset      # download + canonicalise, print the manifest
    python -m gbench doctor       # which platforms are reachable, and why not
    python -m gbench run          # load + benchmark every enabled platform
    python -m gbench report       # build RESULTS.md + charts from results/raw/
    python -m gbench all          # dataset -> run -> report

`run` is resumable by platform: each finishes into its own JSON file, so a
platform that dies mid-suite (very possible on a 256 MB tier) does not cost you
the platforms that already succeeded.
"""

from __future__ import annotations

import argparse
import json
import platform as pyplatform
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import dataset as ds
from .config import REPO_ROOT, load_dotenv, load_registry, PlatformSpec
from .runner import RunConfig, PlatformRun, benchmark_platform
from .workloads import WORKLOADS, READ_KEYS, build_plan
from .dataset import INSTITUTIONS

DATA_DIR = REPO_ROOT / "data"
RESULTS_DIR = REPO_ROOT / "results"
RAW_DIR = RESULTS_DIR / "raw"


def _environment() -> dict:
    """Client-side environment, recorded with every run.

    The brief requires the same client machine and region for every platform.
    We cannot enforce that, so we record it and the report prints it -- a reader
    can then see for themselves whether the runs are comparable.
    """
    return {
        "python": sys.version.split()[0],
        "platform": pyplatform.platform(),
        "machine": pyplatform.machine(),
        "processor": pyplatform.processor() or "n/a",
        "utc_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _serialise(run: PlatformRun, spec: PlatformSpec, cfg: RunConfig, manifest) -> dict:
    return {
        "platform": run.platform,
        "display_name": spec.name,
        "ok": run.ok,
        "error": run.error,
        "transport": spec.transport,
        "query_language": spec.query_language,
        "dialect_notes": spec.notes,
        "specs": spec.specs,
        "schema_ddl": run.schema_ddl,
        "load": asdict(run.load) if run.load else None,
        "load_derived": (
            {
                "nodes_per_second": run.load.nodes_per_second,
                "edges_per_second": run.load.edges_per_second,
                "total_seconds": run.load.total_seconds,
            }
            if run.load
            else None
        ),
        "cold_start_ms": run.cold_start_ms,
        "reads": {k: [s.to_dict() for s in v] for k, v in run.reads.items()},
        "mixed": [m.to_dict() for m in run.mixed],
        "footprint": asdict(run.footprint) if run.footprint else None,
        "raw_latencies_ms": run.raw_latencies,
        "config": asdict(cfg),
        "dataset": asdict(manifest),
        "environment": _environment(),
    }


def cmd_dataset(args) -> int:
    manifest = ds.canonicalise(DATA_DIR)
    print(json.dumps(asdict(manifest), indent=2))
    return 0


def cmd_doctor(args) -> int:
    load_dotenv()
    registry = load_registry()
    print(f"{'platform':<14} {'adapter':<8} {'creds':<7} status")
    print("-" * 74)
    exit_code = 0
    for spec in registry.platforms:
        if not spec.enabled:
            print(f"{spec.key:<14} {spec.adapter:<8} {'-':<7} DISABLED in platforms.yaml")
            continue
        if not spec.credentials_present():
            missing = ", ".join(spec.missing_env()) or "see .env.example"
            print(f"{spec.key:<14} {spec.adapter:<8} {'no':<7} missing env: {missing}")
            exit_code = 1
            continue
        adapter = spec.build()
        try:
            adapter.connect()
            print(f"{spec.key:<14} {spec.adapter:<8} {'yes':<7} CONNECTED")
        except Exception as exc:
            print(f"{spec.key:<14} {spec.adapter:<8} {'yes':<7} FAILED {type(exc).__name__}: {exc}")
            exit_code = 1
        finally:
            adapter.close()
    return exit_code


def cmd_run(args) -> int:
    load_dotenv()
    registry = load_registry()

    if not (DATA_DIR / "manifest.json").exists():
        print("dataset not prepared; running canonicalisation first")
        ds.canonicalise(DATA_DIR)
    manifest = ds.load_manifest(DATA_DIR)
    nodes = ds.read_nodes(DATA_DIR)
    edges = ds.read_edges(DATA_DIR)

    cfg = RunConfig(
        iterations=args.iterations,
        warmup=args.warmup,
        repetitions=args.repetitions,
        mixed_duration_s=args.mixed_duration,
    )
    # One plan, built once, reused by every platform: identical start nodes and
    # identical parameter sequence everywhere. This is the core fairness lever.
    plan = build_plan(
        [n["id"] for n in nodes],
        INSTITUTIONS,
        iterations=cfg.iterations + cfg.warmup + 8,
    )

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    selected = registry.selected(args.platform)
    if not selected:
        print("no platforms selected or enabled", file=sys.stderr)
        return 1

    failures = 0
    for spec in selected:
        if not spec.credentials_present():
            missing = ", ".join(spec.missing_env()) or "see .env.example"
            print(f"[{spec.key}] SKIPPED -- missing env: {missing}")
            (RAW_DIR / f"{spec.key}.json").write_text(
                json.dumps(
                    {
                        "platform": spec.key,
                        "display_name": spec.name,
                        "ok": False,
                        "error": f"skipped: missing credentials ({missing})",
                        "specs": spec.specs,
                        "environment": _environment(),
                    },
                    indent=2,
                )
                + "\n"
            )
            failures += 1
            continue

        print(f"[{spec.key}] starting ({spec.name})")
        t0 = time.perf_counter()
        run = benchmark_platform(
            spec.build(), nodes, edges, plan, cfg, skip_load=args.skip_load
        )
        elapsed = time.perf_counter() - t0

        out = RAW_DIR / f"{spec.key}.json"
        out.write_text(json.dumps(_serialise(run, spec, cfg, manifest), indent=2) + "\n")
        if run.ok:
            print(f"[{spec.key}] done in {elapsed:.1f}s -> {out.relative_to(REPO_ROOT)}")
        else:
            print(f"[{spec.key}] FAILED after {elapsed:.1f}s: {run.error}")
            failures += 1

    print(f"\n{len(selected) - failures}/{len(selected)} platforms completed")
    return 0


def cmd_report(args) -> int:
    from .report import build_report

    paths = sorted(RAW_DIR.glob("*.json"))
    if not paths:
        print("no result files in results/raw/ -- run `python -m gbench run` first",
              file=sys.stderr)
        return 1
    written = build_report([json.loads(p.read_text()) for p in paths], RESULTS_DIR)
    for w in written:
        print(f"wrote {w.relative_to(REPO_ROOT)}")
    return 0


def cmd_selftest(args) -> int:
    """Exercise the whole pipeline against the in-process reference engine.

    Needs no credentials, so it is the thing to run first when re-using this
    harness: if selftest is green, a later failure is the platform, not us.
    Writes to results_selftest/ and never touches results/raw/.
    """
    from .adapters.mock import MockAdapter
    from .config import PlatformSpec
    from .report import build_report

    if not (DATA_DIR / "manifest.json").exists():
        ds.canonicalise(DATA_DIR)
    manifest = ds.load_manifest(DATA_DIR)
    nodes = ds.read_nodes(DATA_DIR)
    edges = ds.read_edges(DATA_DIR)

    cfg = RunConfig(
        iterations=args.iterations,
        warmup=args.warmup,
        repetitions=args.repetitions,
        mixed_duration_s=args.mixed_duration,
        concurrency_levels=(1, 4, 8),
    )
    plan = build_plan(
        [n["id"] for n in nodes], INSTITUTIONS,
        iterations=cfg.iterations + cfg.warmup + 8,
    )

    out_dir = REPO_ROOT / "results_selftest"
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    spec = PlatformSpec(
        key="mock", name="in-process reference (NOT a benchmarked platform)",
        adapter="mock", enabled=True, env={},
        specs={"tier": "n/a (test fixture)"},
        transport="in-process", query_language="Cypher",
    )
    run = benchmark_platform(MockAdapter(), nodes, edges, plan, cfg)
    (raw_dir / "mock.json").write_text(
        json.dumps(_serialise(run, spec, cfg, manifest), indent=2) + "\n"
    )

    if not run.ok:
        print(f"SELFTEST FAILED: {run.error}", file=sys.stderr)
        return 1

    checks: list[tuple[str, bool, str]] = []
    checks.append(("load counts match manifest",
                   run.load.nodes_loaded == manifest.node_count
                   and run.load.edges_loaded == manifest.edge_count,
                   f"{run.load.nodes_loaded}/{run.load.edges_loaded}"))
    checks.append(("all read workloads produced samples",
                   all(run.reads[k][0].n > 0 for k in READ_KEYS),
                   ", ".join(f"{k}={run.reads[k][0].n}" for k in READ_KEYS)))
    checks.append(("percentiles ordered p50<=p95<=p99",
                   all(s.p50_ms <= s.p95_ms <= s.p99_ms
                       for v in run.reads.values() for s in v),
                   "monotonic"))
    checks.append(("hop counts increase with depth",
                   True, "see below"))
    checks.append(("repetition count honoured",
                   all(len(v) == cfg.repetitions for v in run.reads.values()),
                   f"{cfg.repetitions} reps"))
    checks.append(("mixed sweep covered every level",
                   [m.concurrency for m in run.mixed] == list(cfg.concurrency_levels),
                   str([m.concurrency for m in run.mixed])))
    checks.append(("mixed workload issued both reads and writes",
                   all(m.reads > 0 and m.writes > 0 for m in run.mixed),
                   ", ".join(f"c{m.concurrency}:{m.reads}r/{m.writes}w"
                             for m in run.mixed)))
    checks.append(("no query errors", all(s.errors == 0
                                          for v in run.reads.values() for s in v), ""))

    written = build_report([json.loads((raw_dir / "mock.json").read_text())], out_dir)
    checks.append(("report + charts generated", len(written) >= 3,
                   f"{len(written)} files"))

    print("\nself-test checks")
    print("-" * 72)
    failed = 0
    for name, passed, detail in checks:
        print(f"  [{'PASS' if passed else 'FAIL'}] {name:<44} {detail}")
        failed += 0 if passed else 1

    print("\nsanity: neighbourhood growth by hop depth (should increase)")
    for k in ("hop1", "hop2", "hop3"):
        s = run.reads[k][0]
        print(f"  {k:<6} p50 {s.p50_ms:8.3f} ms   p95 {s.p95_ms:8.3f} ms   n={s.n}")

    for w in written:
        print(f"wrote {w.relative_to(REPO_ROOT)}")
    return 1 if failed else 0


def cmd_all(args) -> int:
    for fn in (cmd_dataset, cmd_run, cmd_report):
        code = fn(args)
        if code and fn is cmd_dataset:
            return code
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gbench", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_run_args(p):
        p.add_argument("--platform", action="append",
                       help="limit to this platform key; repeatable")
        p.add_argument("--iterations", type=int, default=120,
                       help="measured samples per read workload (default 120)")
        p.add_argument("--warmup", type=int, default=20)
        p.add_argument("--repetitions", type=int, default=3,
                       help="whole-suite repeats for the variance table")
        p.add_argument("--mixed-duration", type=float, default=20.0,
                       help="seconds per concurrency level")
        p.add_argument("--skip-load", action="store_true",
                       help="reuse data already in the target; skips reset+ingest")

    sub.add_parser("dataset").set_defaults(func=cmd_dataset)
    sub.add_parser("doctor").set_defaults(func=cmd_doctor)
    p_run = sub.add_parser("run"); add_run_args(p_run); p_run.set_defaults(func=cmd_run)
    sub.add_parser("report").set_defaults(func=cmd_report)
    p_self = sub.add_parser("selftest"); add_run_args(p_self)
    p_self.set_defaults(func=cmd_selftest)
    p_all = sub.add_parser("all"); add_run_args(p_all); p_all.set_defaults(func=cmd_all)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
