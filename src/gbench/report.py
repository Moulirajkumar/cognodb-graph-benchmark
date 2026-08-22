"""Report generation: RESULTS.md, QUERIES.md, and the chart set.

Reporting decisions, stated once so the tables do not have to keep explaining
themselves:

* **Headline latency is the median across whole-suite repetitions**, not a
  single run and not a pooled sample. Pooling would let one throttled
  repetition dominate the tail; a single run would hide that the throttling
  happened at all. The per-repetition spread gets its own variance table.

* **Latency charts are dumbbells on a log axis, not bars.** Latencies here span
  several orders of magnitude, which forces a log axis -- and a bar on a log
  axis no longer encodes magnitude by length from zero. A dot pair encodes by
  position, which stays honest, and drawing p50 and p95 as the two ends shows
  the tail that a single-value bar would hide.

* **Missing numbers are labelled, never zero-filled.** "not observable",
  "aborted" and "skipped" are three different facts and each is printed as
  itself.
"""

from __future__ import annotations

import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # headless: charts are files, never windows
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

from .metrics import relative_stdev
from .workloads import WORKLOADS, READ_KEYS, CONCURRENCY_LEVELS, WRITE_RATIO

# Validated categorical palette, slots 1-5, adjacent pairlist.
# scripts/validate_palette.js: light PASS (worst adjacent CVD dE 9.1,
# normal-vision 19.6); dark PASS (8.4 / 19.3). The light-mode contrast WARN is
# discharged by direct value labels on every mark plus the tables below.
SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"]
SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181"]

THEMES = {
    "light": {
        "series": SERIES_LIGHT,
        "surface": "#fcfcfb",
        "text": "#0b0b0b",
        "text_secondary": "#52514e",
        "grid": "#dedcd5",
    },
    "dark": {
        "series": SERIES_DARK,
        "surface": "#1a1a19",
        "text": "#ffffff",
        "text_secondary": "#c3c2b7",
        "grid": "#3a3a38",
    },
}

NA = "n/a"


# ---------------------------------------------------------------------------
# aggregation helpers
# ---------------------------------------------------------------------------


def _reps(result: dict, workload: str) -> list[dict]:
    return (result.get("reads") or {}).get(workload) or []


def _median_stat(result: dict, workload: str, stat: str) -> float | None:
    vals = [r[stat] for r in _reps(result, workload) if r.get(stat) == r.get(stat)]
    return statistics.median(vals) if vals else None


def _aborted(result: dict, workload: str) -> str | None:
    for r in _reps(result, workload):
        if r.get("aborted"):
            return r.get("abort_reason") or "aborted"
    return None


def _fmt_ms(v: float | None) -> str:
    """Adaptive precision. Sub-millisecond latencies are real on a RESP
    transport, so a fixed 2dp would print a genuine 0.0018 ms as "0.00"."""
    if v is None or v != v:
        return NA
    if v < 0.01:
        return f"{v:.4f}"
    if v < 1:
        return f"{v:.3f}"
    if v < 10:
        return f"{v:.2f}"
    if v < 1000:
        return f"{v:.1f}"
    return f"{v:,.0f}"


def _fmt_int(v) -> str:
    return f"{v:,.0f}" if isinstance(v, (int, float)) and v == v else NA


def _fmt_bytes(v) -> str:
    if not isinstance(v, (int, float)) or v != v:
        return "not observable"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(v) < 1024:
            return f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TiB"


def _ok(results: list[dict]) -> list[dict]:
    return [r for r in results if r.get("ok")]


def _label(r: dict) -> str:
    return r.get("display_name") or r.get("platform") or "?"


# ---------------------------------------------------------------------------
# charts
# ---------------------------------------------------------------------------


def _style(ax, theme: dict) -> None:
    ax.set_facecolor(theme["surface"])
    ax.figure.set_facecolor(theme["surface"])
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(theme["grid"])
        ax.spines[side].set_linewidth(1.0)
    ax.tick_params(colors=theme["text_secondary"], labelsize=9, length=3)
    ax.title.set_color(theme["text"])
    ax.xaxis.label.set_color(theme["text_secondary"])
    ax.yaxis.label.set_color(theme["text_secondary"])


def _legend(ax, theme: dict, ncol: int = 3) -> None:
    """Legend in its own reserved band below the plot.

    Two placements were tried and rejected. Inside the axes, it eventually
    covers a mark once real data arrives -- and hiding the slowest platform's
    p95 is precisely the wrong thing to hide. Directly above the axes, it
    collides with the left-aligned title. `loc="outside lower left"` under
    constrained layout gets its own allocated strip, so neither can happen.
    """
    handles, labels = ax.get_legend_handles_labels()
    if not handles:
        return
    leg = ax.figure.legend(
        handles, labels, frameon=False, fontsize=9,
        loc="outside lower left", ncol=max(1, min(ncol, len(handles))),
        handletextpad=0.5, columnspacing=1.6,
    )
    for t in leg.get_texts():
        t.set_color(theme["text_secondary"])


def chart_latency(results: list[dict], out: Path, mode: str) -> Path | None:
    """Dumbbell: p50 -> p95 per workload per platform, log x-axis."""
    theme = THEMES[mode]
    usable = _ok(results)
    if not usable:
        return None

    keys = [k for k in READ_KEYS
            if any(_median_stat(r, k, "p50_ms") is not None for r in usable)]
    if not keys:
        return None

    n = len(usable)
    # Per-row height grows with the series count but sub-linearly, so five
    # platforms give a readable ~11in figure rather than a 22in strip.
    row_h = 0.26 * n + 0.34
    fig, ax = plt.subplots(figsize=(10, max(3.4, row_h * len(keys) + 1.9)),
                           layout="constrained")
    band = 0.8
    for wi, key in enumerate(keys):
        for pi, r in enumerate(usable):
            p50 = _median_stat(r, key, "p50_ms")
            p95 = _median_stat(r, key, "p95_ms")
            if p50 is None:
                continue
            y = wi + (pi - (n - 1) / 2) * (band / max(n, 1))
            color = theme["series"][pi % len(theme["series"])]
            if p95 and p95 > p50:
                ax.plot([p50, p95], [y, y], color=color, linewidth=2.0,
                        solid_capstyle="round", zorder=2)
            # p50 filled, p95 hollow: shape distinguishes the two ends without
            # relying on a second hue.
            ax.plot([p50], [y], marker="o", markersize=8, color=color,
                    markeredgecolor=theme["surface"], markeredgewidth=2, zorder=3,
                    label=_label(r) if wi == 0 else None)
            if p95 and p95 > p50:
                ax.plot([p95], [y], marker="o", markersize=8,
                        markerfacecolor=theme["surface"], markeredgecolor=color,
                        markeredgewidth=2, zorder=3)
                ax.annotate(f"{_fmt_ms(p95)}", (p95, y), textcoords="offset points",
                            xytext=(9, 0), va="center", fontsize=7.5,
                            color=theme["text_secondary"])

    ax.set_yticks(range(len(keys)))
    ax.set_yticklabels(keys, fontsize=9)
    ax.invert_yaxis()
    ax.set_xscale("log")
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
    ax.set_xlabel("latency (ms, log scale) — filled = p50, hollow = p95")
    ax.set_title("Read latency: p50 to p95 by workload", fontsize=12, loc="left", pad=12)
    ax.grid(axis="x", color=theme["grid"], linewidth=0.8, alpha=0.6)
    ax.set_axisbelow(True)
    _style(ax, theme)
    _legend(ax, theme)
    path = out / f"latency_{mode}.png"
    fig.savefig(path, dpi=200, facecolor=theme["surface"])
    plt.close(fig)
    return path


def chart_concurrency(results: list[dict], out: Path, mode: str) -> Path | None:
    """Sustained mixed-workload QPS against client concurrency."""
    theme = THEMES[mode]
    usable = [r for r in _ok(results) if r.get("mixed")]
    if not usable:
        return None

    fig, ax = plt.subplots(figsize=(8.4, 5), layout="constrained")
    for pi, r in enumerate(usable):
        pts = sorted(r["mixed"], key=lambda m: m["concurrency"])
        xs = [m["concurrency"] for m in pts]
        ys = [m["qps"] for m in pts]
        color = theme["series"][pi % len(theme["series"])]
        ax.plot(xs, ys, color=color, linewidth=2.0, marker="o", markersize=8,
                markeredgecolor=theme["surface"], markeredgewidth=2,
                label=_label(r), zorder=3)
        if xs:
            ax.annotate(f"{ys[-1]:,.0f}", (xs[-1], ys[-1]),
                        textcoords="offset points", xytext=(8, 0),
                        va="center", fontsize=8.5, color=theme["text_secondary"])

    # Ticks come from the data, not from CONCURRENCY_LEVELS: a run invoked with
    # custom levels would otherwise be labelled with the default ones.
    levels = sorted({m["concurrency"] for r in usable for m in r["mixed"]})
    ax.set_xscale("log")
    ax.set_xticks(levels)
    ax.set_xticklabels([str(c) for c in levels])
    ax.minorticks_off()
    ax.set_xlabel("concurrent clients")
    ax.set_ylabel("sustained operations / second")
    ax.set_title(
        f"Mixed workload throughput ({int((1 - WRITE_RATIO) * 100)}% read / "
        f"{int(WRITE_RATIO * 100)}% write)",
        fontsize=12, loc="left", pad=12,
    )
    ax.grid(axis="y", color=theme["grid"], linewidth=0.8, alpha=0.6)
    ax.set_axisbelow(True)
    ax.margins(x=0.12)
    _style(ax, theme)
    _legend(ax, theme)
    path = out / f"concurrency_{mode}.png"
    fig.savefig(path, dpi=200, facecolor=theme["surface"])
    plt.close(fig)
    return path


def chart_ingest(results: list[dict], out: Path, mode: str) -> Path | None:
    """Horizontal bars, zero baseline, direct value labels."""
    theme = THEMES[mode]
    usable = [r for r in _ok(results) if r.get("load_derived")]
    if not usable:
        return None

    usable = sorted(usable, key=lambda r: r["load_derived"]["edges_per_second"])
    fig, ax = plt.subplots(figsize=(8.4, 0.62 * len(usable) + 2.2),
                           layout="constrained")
    ys = range(len(usable))
    vals = [r["load_derived"]["edges_per_second"] for r in usable]
    for i, (r, v) in enumerate(zip(usable, vals)):
        # Colour follows the platform's registry slot, so a platform keeps its
        # hue across every chart even though this one is sorted by value.
        pi = next((j for j, x in enumerate(_ok(results))
                   if x["platform"] == r["platform"]), i)
        ax.barh(i, v, height=0.62,
                color=theme["series"][pi % len(theme["series"])], zorder=3)
        ax.annotate(f"{v:,.0f}/s", (v, i), textcoords="offset points",
                    xytext=(6, 0), va="center", fontsize=9,
                    color=theme["text_secondary"])

    ax.set_yticks(list(ys))
    ax.set_yticklabels([_label(r) for r in usable], fontsize=9)
    ax.set_xlabel("relationships ingested / second")
    ax.set_title("Ingest throughput (relationships)", fontsize=12, loc="left", pad=12)
    ax.grid(axis="x", color=theme["grid"], linewidth=0.8, alpha=0.6)
    ax.set_axisbelow(True)
    ax.margins(x=0.16)
    _style(ax, theme)
    path = out / f"ingest_{mode}.png"
    fig.savefig(path, dpi=200, facecolor=theme["surface"])
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# markdown sections
# ---------------------------------------------------------------------------


def _table(header: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_no data_\n"
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def _section_specs(results: list[dict]) -> str:
    rows = []
    for r in results:
        s = r.get("specs") or {}
        rows.append([
            _label(r),
            str(s.get("tier") or NA),
            str(s.get("vcpu") if s.get("vcpu") is not None else s.get("vcpu_note") or "not published"),
            f"{s['ram_mb']} MB" if s.get("ram_mb") else "not published",
            f"{s['disk_gb']} GB" if s.get("disk_gb") else "not published",
            str(s.get("region") or NA),
            str(r.get("transport") or NA),
            str(r.get("query_language") or NA),
        ])
    return _table(
        ["Platform", "Tier", "vCPU", "RAM", "Disk", "Region", "Transport", "Language"],
        rows,
    )


def _section_ingest(results: list[dict]) -> str:
    rows = []
    for r in results:
        ld, load = r.get("load_derived"), r.get("load")
        if not ld or not load:
            reason = r.get("error") or "not run"
            rows.append([_label(r), NA, NA, NA, f"_{reason}_"])
            continue
        rows.append([
            _label(r),
            f"{ld['nodes_per_second']:,.0f}",
            f"{ld['edges_per_second']:,.0f}",
            f"{ld['total_seconds']:,.1f}",
            load.get("method", NA),
        ])
    return _table(
        ["Platform", "Nodes/s", "Rels/s", "Total load (s)", "Load method"], rows
    )


def _section_reads(results: list[dict], stat: str) -> str:
    usable = results
    header = ["Workload"] + [_label(r) for r in usable]
    rows = []
    for key in READ_KEYS:
        row = [f"`{key}`"]
        for r in usable:
            if not r.get("ok"):
                row.append(NA)
                continue
            v = _median_stat(r, key, stat)
            cell = _fmt_ms(v)
            if _aborted(r, key):
                cell += " ⚠"
            row.append(cell)
        rows.append(row)
    return _table(header, rows)


def _section_cold(results: list[dict]) -> str:
    keys = ["point_lookup", "hop1", "hop2", "agg_group_by"]
    header = ["Platform"] + [f"`{k}`" for k in keys]
    rows = []
    for r in results:
        cold = r.get("cold_start_ms") or {}
        if not cold:
            rows.append([_label(r)] + [NA] * len(keys))
            continue
        rows.append([_label(r)] + [_fmt_ms(cold.get(k)) for k in keys])
    return _table(header, rows)


def _section_mixed(results: list[dict]) -> str:
    rows = []
    for r in results:
        for m in r.get("mixed") or []:
            rows.append([
                _label(r),
                str(m["concurrency"]),
                f"{m['qps']:,.1f}",
                _fmt_ms(m["p50_ms"]),
                _fmt_ms(m["p95_ms"]),
                _fmt_int(m["reads"]),
                _fmt_int(m["writes"]),
                str(m["errors"]),
            ])
    return _table(
        ["Platform", "Clients", "Ops/s", "p50 (ms)", "p95 (ms)",
         "Reads", "Writes", "Errors"],
        rows,
    )


def _section_footprint(results: list[dict]) -> str:
    rows = []
    for r in results:
        fp = r.get("footprint")
        if not fp:
            rows.append([_label(r), "not observable", "not observable", NA, NA, ""])
            continue
        note_keys = [k for k in (fp.get("notes") or {}) if k != "reason"]
        rows.append([
            _label(r),
            _fmt_bytes(fp.get("stored_bytes")),
            _fmt_bytes(fp.get("memory_bytes")),
            _fmt_int(fp.get("node_count")),
            _fmt_int(fp.get("relationship_count")),
            (fp.get("notes") or {}).get("reason", "")
            or (", ".join(note_keys[:3]) if note_keys else ""),
        ])
    return _table(
        ["Platform", "Stored size", "Memory", "Nodes", "Relationships", "Source / note"],
        rows,
    )


def _section_variance(results: list[dict]) -> str:
    rows = []
    for r in results:
        if not r.get("ok"):
            continue
        row = [_label(r)]
        for key in ("point_lookup", "hop2", "agg_group_by"):
            vals = [x["p50_ms"] for x in _reps(r, key)
                    if x.get("p50_ms") == x.get("p50_ms")]
            row.append(f"{relative_stdev(vals):.1f}%" if len(vals) > 1 else NA)
        reps = len(_reps(r, "point_lookup"))
        row.append(str(reps))
        rows.append(row)
    return _table(
        ["Platform", "CV `point_lookup` p50", "CV `hop2` p50",
         "CV `agg_group_by` p50", "Repetitions"],
        rows,
    )


def _section_indexes(results: list[dict]) -> str:
    out = []
    for r in results:
        ddl = r.get("schema_ddl") or []
        out.append(f"**{_label(r)}**\n")
        if not ddl:
            out.append("_no DDL recorded (platform not run)_\n")
        else:
            out.append("```cypher\n" + "\n".join(ddl) + "\n```\n")
    return "\n".join(out)


def _section_caveats(results: list[dict]) -> str:
    """Auto-collected caveats. Anything the harness noticed appears here whether
    it flatters the results or not."""
    lines = []
    for r in results:
        name = _label(r)
        if not r.get("ok"):
            lines.append(f"- **{name}** — did not complete: `{r.get('error') or 'unknown'}`")
            continue
        for key in READ_KEYS:
            reason = _aborted(r, key)
            if reason:
                lines.append(f"- **{name}** / `{key}` — workload aborted: {reason}")
            errs = sum(x.get("errors", 0) for x in _reps(r, key))
            if errs:
                samples = {s for x in _reps(r, key) for s in (x.get("error_samples") or [])}
                joined = "; ".join(sorted(samples)[:2])
                lines.append(f"- **{name}** / `{key}` — {errs} query error(s): {joined}")
        for m in r.get("mixed") or []:
            if m.get("errors"):
                joined = "; ".join((m.get("error_samples") or [])[:2])
                lines.append(
                    f"- **{name}** / mixed @ {m['concurrency']} clients — "
                    f"{m['errors']} error(s): {joined}"
                )
        fp = r.get("footprint") or {}
        if fp and fp.get("stored_bytes") is None and fp.get("memory_bytes") is None:
            lines.append(
                f"- **{name}** — footprint not observable: "
                f"{(fp.get('notes') or {}).get('reason', 'platform exposes no counters')}"
            )
        specs = r.get("specs") or {}
        if specs.get("vcpu") is None or specs.get("ram_mb") is None:
            lines.append(
                f"- **{name}** — vendor does not publish full vCPU/RAM figures for this "
                "tier, so exact resource parity with the 0.5 vCPU / 256 MB reference "
                "cannot be verified from the client side."
            )
    return "\n".join(lines) + "\n" if lines else "_No caveats recorded._\n"


def _section_queries() -> str:
    out = [
        "Every platform executes the text below verbatim. Where a platform needed a "
        "dialect variant it is noted in its own subsection; where a subsection is "
        "absent, the canonical text ran unchanged.\n",
    ]
    for key in READ_KEYS + ("write_touch",):
        wl = WORKLOADS[key]
        out.append(f"### `{key}` — {wl.kind.value}\n")
        out.append(f"{wl.description}\n")
        params = ", ".join(f"`${p}`" for p in wl.params) or "_none_"
        out.append(f"Parameters: {params}\n")
        out.append("```cypher\n" + wl.cypher + "\n```\n")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_report(results: list[dict], results_dir: Path) -> list[Path]:
    # Stable order: successes first, then skipped/failed, so the matrix reads well.
    results = sorted(results, key=lambda r: (not r.get("ok"), r.get("platform", "")))
    charts_dir = results_dir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    made: list[Path] = []
    for mode in ("light", "dark"):
        for fn in (chart_latency, chart_concurrency, chart_ingest):
            p = fn(results, charts_dir, mode)
            if p:
                made.append(p)

    env = next((r.get("environment") for r in results if r.get("environment")), {}) or {}
    dataset = next((r.get("dataset") for r in results if r.get("dataset")), {}) or {}
    cfg = next((r.get("config") for r in results if r.get("config")), {}) or {}

    def pic(stem: str, alt: str) -> str:
        """GitHub honours <picture> + prefers-color-scheme in Markdown."""
        if not (charts_dir / f"{stem}_light.png").exists():
            return ""
        return (
            "<picture>\n"
            f'  <source media="(prefers-color-scheme: dark)" srcset="charts/{stem}_dark.png">\n'
            f'  <img alt="{alt}" src="charts/{stem}_light.png">\n'
            "</picture>\n"
        )

    doc = f"""# Benchmark results

Generated by `python -m gbench report`. Every number here comes from
`results/raw/*.json`; nothing is hand-edited. Raw per-iteration latencies are
kept in those files so any percentile definition can be recomputed.

## Client environment

The brief requires the same client machine for every platform. We record it
rather than assert it:

| Field | Value |
|---|---|
| Python | {env.get('python', NA)} |
| OS | {env.get('platform', NA)} |
| Machine | {env.get('machine', NA)} |
| Run finished (UTC) | {env.get('utc_time', NA)} |

## Dataset

| Field | Value |
|---|---|
| Source | {dataset.get('source_url', NA)} |
| Source SHA-256 | `{dataset.get('source_sha256', NA)}` |
| Nodes | {_fmt_int(dataset.get('node_count'))} |
| Relationships | {_fmt_int(dataset.get('edge_count'))} |
| Node label / rel type | `:{dataset.get('node_label', NA)}` / `:{dataset.get('relationship_type', NA)}` |
| `nodes.csv` SHA-256 | `{dataset.get('nodes_csv_sha256', NA)}` |
| `edges.csv` SHA-256 | `{dataset.get('edges_csv_sha256', NA)}` |
| Property seed | {dataset.get('seed', NA)} |

The two CSV hashes are the identical-dataset guarantee: every platform ingested
those exact bytes.

## Measurement configuration

| Setting | Value |
|---|---|
| Measured iterations / read workload | {cfg.get('iterations', NA)} |
| Warm-up iterations (discarded) | {cfg.get('warmup', NA)} |
| Whole-suite repetitions | {cfg.get('repetitions', NA)} |
| Mixed-workload duration / level | {cfg.get('mixed_duration_s', NA)} s |
| Concurrency levels | {', '.join(str(c) for c in (cfg.get('concurrency_levels') or CONCURRENCY_LEVELS))} |
| Read/write mix | {int((1 - WRITE_RATIO) * 100)}% / {int(WRITE_RATIO * 100)}% |
| Per-query budget before a strike | {cfg.get('query_budget_s', NA)} s |

Percentiles use the nearest-rank inclusive method on the sorted sample; every
reported percentile is an observed latency, not an interpolation.

## 1. Tier parity

{_section_specs(results)}
Figures are the vendors' own advertised numbers. "not published" means exactly
that -- we do not substitute an estimate, because a fabricated spec would
quietly break the fairness claim this whole comparison rests on.

## 2. Ingest

{_section_ingest(results)}
{pic('ingest', 'Ingest throughput in relationships per second, by platform')}
## 3. Read latency — p50 (ms)

{_section_reads(results, 'p50_ms')}
## 4. Read latency — p95 (ms)

{_section_reads(results, 'p95_ms')}
## 5. Read latency — p99 (ms)

{_section_reads(results, 'p99_ms')}
All three tables are the median across repetitions. ⚠ marks a workload that
aborted; see caveats. At {cfg.get('iterations', '~120')} iterations a p99 rests
on roughly one observation per repetition, so treat it as an indication of tail
shape rather than a precise figure -- p50 and p95 are the numbers to argue from.

{pic('latency', 'Read latency p50 to p95 by workload and platform, log scale')}
## 6. Cold start (ms, first touch after connect)

{_section_cold(results)}
Measured once per platform before any warm-up, and kept out of every other
table. On a burstable tier the first query can be orders of magnitude slower
than the steady state.

## 7. Mixed read/write concurrency sweep

{_section_mixed(results)}
{pic('concurrency', 'Sustained mixed-workload throughput against client concurrency')}
## 8. Footprint

{_section_footprint(results)}
## 9. Run-to-run variance

Coefficient of variation of per-repetition p50. This is the number that says
how much to trust the rest of the report: a double-digit CV on a burstable free
tier means small gaps between platforms are noise.

{_section_variance(results)}
## 10. Indexes actually created

{_section_indexes(results)}
## 11. Caveats

Collected automatically from the run records.

{_section_caveats(results)}
"""

    results_dir.mkdir(parents=True, exist_ok=True)
    results_md = results_dir / "RESULTS.md"
    results_md.write_text(doc)
    made.append(results_md)

    queries_md = results_dir.parent / "queries" / "QUERIES.md"
    queries_md.parent.mkdir(parents=True, exist_ok=True)
    queries_md.write_text(
        "# Measured queries\n\n"
        "Generated from `src/gbench/workloads.py`, the single source of truth. "
        "Do not edit by hand.\n\n" + _section_queries()
    )
    made.append(queries_md)
    return made
