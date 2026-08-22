# Graph database cloud benchmarking — CognoDB vs. managed Cypher platforms

A reproducible benchmark comparing **CognoDB Cloud** against other managed graph
database platforms on one identical dataset and one identical set of workloads.

The goal is not to crown a winner. It is to produce numbers a sceptical reader
can re-derive, and to be explicit about every place the comparison is imperfect.
Where the methodology has a weakness, it is written down in
[Caveats](#8-known-caveats-and-limitations) rather than smoothed over.

```bash
make setup      # venv + pinned dependencies
cp .env.example .env && $EDITOR .env
make doctor     # which platforms are reachable
make bench      # dataset -> load -> measure -> RESULTS.md + charts
```

> **Status: harness complete and self-verified; live platform numbers pending
> credentials.** Every metric the brief requires is implemented and tested
> end-to-end against an in-process reference engine (`make selftest`, 9/9
> checks). [`results/RESULTS.md`](results/RESULTS.md) is generated, not
> hand-written, and will populate the moment credentials are in `.env`. No
> placeholder or estimated measurement appears anywhere in this repo.

---

## 1. What gets measured

Every metric below is measured on every platform, from the same client, against
the same bytes.

| Category | Metric | Reported as |
|---|---|---|
| Data loading | Ingest throughput | nodes/s, relationships/s, total wall-clock |
| Traversals | 1-, 2-, 3-hop neighbourhood | p50 / p95 / p99 per depth, random start nodes |
| Lookups | Point lookup + indexed filtered lookup | p50 / p95 / p99; indexes listed per platform |
| Aggregations | `GROUP BY` over a label, global relationship count | p50 / p95 / p99 |
| Mixed workload | Concurrent read/write | sustained ops/s at 1 / 10 / 40 clients, 90/10 mix |
| Footprint | Whatever the platform exposes | stored size, memory, counts — or "not observable" |
| *Extra* | Cold start | first-touch latency, reported separately |
| *Extra* | Run-to-run variance | coefficient of variation across whole-suite repeats |

Defaults: **120 measured iterations** per read workload after **20 discarded
warm-up iterations**, and the whole suite runs **3 times** to quantify drift.

---

## 2. Platforms

All five speak **Cypher**, which is a deliberate choice. CognoDB is
Bolt/Cypher-compatible and takes the official Neo4j driver unchanged, so an
all-Cypher field means the client code path is *identical* everywhere and a
latency gap is attributable to the server rather than to driver maturity or a
hand-translated query. The cost of that choice is that we do not test a
Gremlin- or AQL-based engine; that trade is recorded in the caveats.

| Platform | Engine shape | Transport | Why it earns a slot |
|---|---|---|---|
| **CognoDB Cloud** | subject under test | `bolt+s` | The platform being evaluated. Free `c0` tier. |
| **Neo4j AuraDB Free** | reference Cypher implementation | `neo4j+s` | Same protocol family, same driver, same query text — the most directly informative comparison available. |
| **Memgraph** | in-memory-first | `bolt+s` | Tests a specific hypothesis: an in-memory design should win the reads it can fit and degrade hardest when it cannot. |
| **FalkorDB Cloud** | sparse-matrix / GraphBLAS on Redis | RESP+TLS | Radically different execution model, and the most likely to thrive in 256 MB. |
| *fifth slot* | **to be assigned** | — | See below. |

### The fifth slot, and why Kuzu was dropped

Kuzu was the original fifth pick and is **not** in the comparison. Two
independent reasons, both recorded rather than quietly worked around:

1. **It is not tier-comparable.** Kuzu is an embedded library with no managed
   offering, so there is no instance to hold to 0.5 vCPU / 256 MB. Running it
   in-process on the 12-core / 24 GB client while the other four answer over a
   network would remove both the network hop *and* the memory ceiling — the
   precise unequal-resources error this benchmark is supposed to avoid.
2. **It does not install here.** No Python 3.14 wheel is published and the
   source build fails on this host.

An embedded engine could still earn a place as an explicitly-labelled *local
floor reference* — useful for showing how much of each managed platform's
latency is network and tier throttling rather than query execution. That is a
separate table, not a fifth column in the head-to-head, and it is not currently
included.

To add the fifth platform: fill its block in `config/platforms.yaml`, set
`enabled: true`, add its credentials to `.env`. No code change is required for
any Bolt/Cypher endpoint.

---

## 3. Fairness: the part that matters most

The brief is blunt that comparing a free tier against a paid tier is a
methodology error. Everything here is built around that.

**The reference tier is CognoDB free (`c0`): burstable 0.5 vCPU, 256 MB RAM,
1 GB disk.** It is the smallest tier in the field, so it sets the ceiling for
everyone else. Every other platform runs on its free or entry tier, and the
dataset is sized to fit inside 256 MB / 1 GB.

Concretely enforced:

- **Identical bytes.** The dataset is canonicalised *once* into `nodes.csv` and
  `edges.csv`, and their SHA-256 hashes are printed in the report. Adapters never
  touch the raw source file. If two platforms ingested different data, the
  hashes would differ.
- **Identical parameters.** Start nodes, filter values and the write key
  sequence are drawn once from a fixed seed and replayed in the same order on
  every platform. Nobody gets an easier set of start nodes.
- **Identical query text.** All measured queries live in one file,
  [`src/gbench/workloads.py`](src/gbench/workloads.py), and are regenerated into
  [`queries/QUERIES.md`](queries/QUERIES.md) for side-by-side reading. Dialect
  variation is permitted only for index DDL and footprint introspection, both of
  which are *outside* the measured path and both of which are printed verbatim in
  the report.
- **Identical client.** One machine, one process, recorded in the report rather
  than merely asserted.
- **Constant batch size.** Ingest uses 5,000-row `UNWIND` batches everywhere,
  because batch size materially changes throughput and varying it per platform
  would make the load column meaningless.

**What fairness we cannot achieve.** Managed free tiers mostly do not publish
vCPU and RAM figures, and a client cannot measure its own allocation. Where a
vendor publishes nothing, the report says *"not published"* — it never
substitutes an estimate. This is the single biggest limitation of the whole
exercise and it is stated in the results, not buried here.

---

## 4. Dataset

**SNAP `ca-AstroPh`** — the Arxiv Astro-Physics collaboration network.

| | |
|---|---|
| Source | <https://snap.stanford.edu/data/ca-AstroPh.html> |
| Nodes | **18,772** (`:Author`) |
| Relationships | **198,110** (`:COAUTHORED`) |
| Size on disk | ~1.4 MB gzipped |

198k relationships sits mid-range in the brief's suggested 100k–500k band and
fits the 256 MB reference tier without sampling — so the counts match SNAP's
*published* figures exactly and a reviewer can verify them against the dataset
page without running anything.

Two decisions worth stating:

- **Self-loops are retained.** The file contains 60 of them
  (396,160 rows = 2 × 198,050 + 60). Discarding them as coauthorship artifacts
  yields 18,771 / 198,050 and silently diverges from every published description
  of this dataset. Verifiability beat tidiness. The only visible effect is that
  `hop1` from those 60 nodes includes the start node.
- **Properties are synthetic, and labelled as such.** `ca-AstroPh` ships
  topology only, but the required indexed-lookup and group-by metrics need
  properties. Four are generated from a fixed seed (`20260822`): `name`,
  `institution` (12 values, for `GROUP BY`), `h_index`, `joined_year`.
  `h_index` is derived from each node's *real* degree rather than from noise, so
  the filtered lookup hits a realistically skewed distribution. The generator is
  ~20 lines in [`src/gbench/dataset.py`](src/gbench/dataset.py) and is
  deterministic — same seed, same bytes, same hash, every machine.

---

## 5. Methodology

**Hops are explicit pattern joins, not variable-length paths.**
`-[:COAUTHORED*3]-` is tidier but its semantics are not portable: Neo4j and
Memgraph apply trail semantics, other engines differ, and some optimise `*n`
down a specialised path that others lack. Writing `(a)-[]-(b)-[]-(c)-[]-(d)` is
unambiguous conjunctive matching that every engine here evaluates identically,
so a latency gap reflects the engine and not a semantic mismatch.

**Cold start is measured before warm-up and never folded into the percentiles.**
On a burstable tier the first query after connect can be orders of magnitude
slower than steady state; mixing it in would be indistinguishable from a
genuinely slow engine. It gets its own table.

**Warm-up is a fixed iteration count, not a fixed duration.** Equal wall-clock
warm-up would hand the already-faster engine more warm-up *work*.

**Repetitions are whole-suite, not per-workload.** Hammering one workload 100
times measures within-burst jitter. Re-running the entire suite captures what
actually dominates on shared free tiers: throttle windows, credit exhaustion,
noisy neighbours. The resulting coefficient of variation is reported, and it is
the number that tells you how much to trust everything else — a double-digit CV
means small gaps between platforms are noise, and the analysis says so.

**The mixed workload is closed-loop.** Each of N clients issues its next
operation as soon as the previous returns, sweeping 1 → 10 → 40 clients at a
90/10 read/write mix. Closed-loop because we are looking for the tier's
saturation point; an open-loop harness aimed at a 0.5 vCPU instance would just
queue. The write is an in-place property update, not an insert — deliberately,
so the mixed phase cannot grow the dataset and invalidate the footprint numbers.
The trade-off is that we do not stress insert-heavy paths.

**Percentiles are nearest-rank inclusive, no interpolation** — so every reported
percentile is a latency that was actually observed. Raw per-iteration arrays are
kept in `results/raw/*.json`, so a reader who prefers a different definition can
recompute it.

**Workloads abort rather than hang.** After 5 queries exceed the 30 s budget or
error, the workload stops, is marked `aborted`, and keeps its partial samples.
An aborted workload is reported as aborted — never as a fast one with a small
`n`. Caveats are collected automatically from the run records, so a failure
cannot be omitted by forgetting to write it up.

---

## 6. Reproducing this

**Prerequisites:** Python 3.11+, and a free-tier account on each platform.

```bash
git clone <this-repo> && cd cognodb-graph-benchmark
make setup
```

**Credentials.** Copy `.env.example` to `.env` and fill it in. `.env` is
git-ignored; no credential is ever read from a tracked file.

- **CognoDB** — sign up at <https://console.cognodb.com/signup> (no card),
  create the free `c0` instance, pick a region. The generated password for user
  `cognodb` is **shown exactly once** — copy it immediately.
- **The others** — create a free-tier instance on each, and pick the region
  closest to the one you gave CognoDB. Record each tier's advertised vCPU / RAM /
  disk in `config/platforms.yaml` along with the URL and date you read it from.

**Verify, then run.**

```bash
make selftest   # harness correctness, no credentials needed
make doctor     # per-platform connectivity
make bench      # the full pipeline
```

`make bench` is idempotent and resumable: each platform writes its own
`results/raw/<key>.json`, so one platform dying mid-suite — entirely possible at
256 MB — does not cost you the ones that already finished. Re-run a single
platform with `python -m gbench run --platform cognodb`.

Cheap smoke run: `python -m gbench run --iterations 20 --repetitions 1`.

### Layout

```
config/platforms.yaml     platform registry: adapters, env var names, advertised specs
src/gbench/
  dataset.py              download, canonicalise, hash, synthesise properties
  workloads.py            every measured query + the shared parameter plan
  metrics.py              percentiles, variance
  runner.py               cold start, warm-up, repetitions, concurrency sweep
  report.py               RESULTS.md + charts
  adapters/
    base.py               the adapter contract
    bolt.py               CognoDB / Neo4j Aura / Memgraph
    falkor.py             FalkorDB
    mock.py               in-process reference engine (test fixture only)
queries/QUERIES.md        generated: the exact query text used everywhere
results/RESULTS.md        generated: the full results matrix
results/raw/*.json        generated: raw latencies, for recomputation
```

### Extending it

Adding a Bolt/Cypher platform needs **no code**: add a block to
`config/platforms.yaml` and its credentials to `.env`. A genuinely different
protocol needs one `GraphAdapter` subclass — implement `connect`, `reset`,
`setup_schema`, `load`, `run`, and optionally `footprint`; the runner, metrics
and report pick it up unchanged. `adapters/falkor.py` is a ~180-line worked
example of a non-Bolt engine.

---

## 7. Results

See **[`results/RESULTS.md`](results/RESULTS.md)** for the full generated
matrix: tier parity, ingest, p50/p95 per workload, cold start, the concurrency
sweep, footprint, variance, the exact indexes created, and auto-collected
caveats. Charts are in `results/charts/` (light and dark variants; GitHub picks
by your theme).

Analysis will be written against the measured numbers once the runs complete. It
is deliberately not drafted in advance — writing the narrative before seeing the
data is how benchmarks end up arguing for a conclusion they picked first.

---

## 8. Known caveats and limitations

Structural limitations of this design, stated up front. Run-specific caveats
(errors, aborts, throttling) are collected automatically into
`results/RESULTS.md` §10 from the run records.

1. **Tier parity is documented, not verified.** Most managed free tiers publish
   no vCPU/RAM figure and no client can measure its own allocation. "Same
   resources everywhere" is therefore a best effort against advertised specs, and
   any platform whose specs are unpublished is marked as such. This is the
   weakest link in the comparison.
2. **All-Cypher field.** Buys an identical client code path; costs coverage of
   Gremlin/AQL engines and of the query-translation problem.
3. **Synthetic node properties.** Topology is real; the four properties driving
   the filtered lookup and aggregation are seeded and deterministic, not real
   metadata.
4. **Transport is not held constant.** FalkorDB uses RESP, the others Bolt. RESP
   round-trips are cheaper, so part of any FalkorDB point-lookup advantage is
   protocol rather than engine. Flagged wherever the number appears.
5. **Network variance is unmeasured.** Client and instances are in different
   locations; the region is recorded but RTT is not separated from query time.
   The cold-start and variance tables are the best available proxies.
6. **The mixed workload writes in place.** No insert-heavy or
   transaction-conflict scenario is covered.
7. **Free tiers throttle.** Burst-credit exhaustion is invisible from the client
   and can silently degrade a late repetition. This is exactly what the
   whole-suite variance table exists to surface.
8. **Hub start nodes are not excluded.** `ca-AstroPh` has a max degree around
   500, so a 3-hop from a hub is genuinely expensive and may abort on a small
   tier. Aborts are reported as aborts; they are findings, not omissions.

---

## 9. License

MIT — see [LICENSE](LICENSE).
