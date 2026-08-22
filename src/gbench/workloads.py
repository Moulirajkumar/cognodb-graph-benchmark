"""Canonical workload definitions -- the single source of truth for every
measured query in this benchmark.

Two deliberate choices are worth defending, because they are the difference
between a fair comparison and a flattering one.

1. **Hops are written as explicit pattern joins, not variable-length paths.**
   `-[:COAUTHORED*3]-` looks tidier, but its semantics are not portable: Neo4j
   and Memgraph apply *trail* semantics (no relationship repeated within a
   path), Kuzu's recursive patterns differ again, and some engines optimise
   `*n` down a specialised code path that others lack. Spelling the join out as
   `(a)-[]-(b)-[]-(c)-[]-(d)` is unambiguous conjunctive matching that every
   engine here evaluates identically, so a latency gap reflects the engine
   rather than a semantic mismatch.

2. **Start nodes are drawn once, from a fixed seed, and reused everywhere.**
   Every platform traverses from the *same* node ids in the *same* order. Hubs
   are not excluded: ca-AstroPh has a max degree of ~500, so a 3-hop from a hub
   is genuinely expensive, and an engine that times out there has told us
   something real. Timeouts are recorded, never silently dropped.

Aggregations and the filtered lookup deliberately hit a full label scan and a
low-cardinality property respectively, so index quality shows up as a gap
between `point_lookup` (indexed, selective) and `filtered_lookup` (indexed,
non-selective).
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum


class Kind(str, Enum):
    TRAVERSAL = "traversal"
    LOOKUP = "lookup"
    AGGREGATION = "aggregation"
    WRITE = "write"


@dataclass(frozen=True)
class Workload:
    key: str
    kind: Kind
    cypher: str
    description: str
    #: Names of the per-iteration parameters this query needs.
    params: tuple[str, ...] = ()


NODE_LABEL = "Author"
REL_TYPE = "COAUTHORED"

WORKLOADS: dict[str, Workload] = {
    "point_lookup": Workload(
        key="point_lookup",
        kind=Kind.LOOKUP,
        params=("id",),
        description="Single-node fetch on the indexed primary key.",
        cypher=(
            "MATCH (a:Author {id: $id}) "
            "RETURN a.id AS id, a.name AS name, a.h_index AS h_index"
        ),
    ),
    "filtered_lookup": Workload(
        key="filtered_lookup",
        kind=Kind.LOOKUP,
        params=("institution", "h_min"),
        description=(
            "Indexed-but-non-selective predicate plus a range filter. Exercises "
            "index scan + post-filter rather than a single seek."
        ),
        cypher=(
            "MATCH (a:Author) "
            "WHERE a.institution = $institution AND a.h_index >= $h_min "
            "RETURN a.id AS id ORDER BY a.id LIMIT 100"
        ),
    ),
    "hop1": Workload(
        key="hop1",
        kind=Kind.TRAVERSAL,
        params=("id",),
        description="1-hop neighbourhood cardinality.",
        cypher=(
            "MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author) "
            "RETURN count(DISTINCT b) AS reached"
        ),
    ),
    "hop2": Workload(
        key="hop2",
        kind=Kind.TRAVERSAL,
        params=("id",),
        description="2-hop neighbourhood cardinality, explicit join.",
        cypher=(
            "MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author)"
            "-[:COAUTHORED]-(c:Author) "
            "RETURN count(DISTINCT c) AS reached"
        ),
    ),
    "hop3": Workload(
        key="hop3",
        kind=Kind.TRAVERSAL,
        params=("id",),
        description="3-hop neighbourhood cardinality, explicit join. The heaviest read.",
        cypher=(
            "MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author)"
            "-[:COAUTHORED]-(c:Author)-[:COAUTHORED]-(d:Author) "
            "RETURN count(DISTINCT d) AS reached"
        ),
    ),
    "agg_group_by": Workload(
        key="agg_group_by",
        kind=Kind.AGGREGATION,
        params=(),
        description="Full-label scan grouped by a 12-value property.",
        cypher=(
            "MATCH (a:Author) "
            "RETURN a.institution AS institution, count(*) AS n "
            "ORDER BY n DESC"
        ),
    ),
    "agg_rel_count": Workload(
        key="agg_rel_count",
        kind=Kind.AGGREGATION,
        params=(),
        description="Global relationship-type count; tests metadata vs. scan paths.",
        cypher="MATCH ()-[r:COAUTHORED]->() RETURN count(r) AS n",
    ),
    "write_touch": Workload(
        key="write_touch",
        kind=Kind.WRITE,
        params=("id", "ts"),
        description=(
            "Update-in-place of a single property on an indexed node. Used only "
            "in the mixed workload. Caveat: this measures the update/commit path, "
            "not insert-heavy ingest -- deliberately, so the mixed phase cannot "
            "grow the dataset and invalidate the footprint numbers."
        ),
        cypher="MATCH (a:Author {id: $id}) SET a.last_seen = $ts",
    ),
}

#: Read workloads measured for p50/p95, in report order.
READ_KEYS = (
    "point_lookup",
    "filtered_lookup",
    "hop1",
    "hop2",
    "hop3",
    "agg_group_by",
    "agg_rel_count",
)

#: Concurrency levels for the mixed read/write sweep.
CONCURRENCY_LEVELS = (1, 10, 40)
#: Fraction of mixed-workload operations that are writes.
WRITE_RATIO = 0.10

SAMPLE_SEED = 913_1977


@dataclass(frozen=True)
class WorkloadPlan:
    """The exact parameter values every platform will be given, in order."""

    start_nodes: tuple[int, ...]
    institutions: tuple[str, ...]
    h_mins: tuple[int, ...]
    mixed_nodes: tuple[int, ...]

    def params_for(self, key: str, i: int) -> dict:
        wl = WORKLOADS[key]
        out: dict = {}
        if "id" in wl.params:
            out["id"] = self.start_nodes[i % len(self.start_nodes)]
        if "institution" in wl.params:
            out["institution"] = self.institutions[i % len(self.institutions)]
        if "h_min" in wl.params:
            out["h_min"] = self.h_mins[i % len(self.h_mins)]
        if "ts" in wl.params:
            # Derived from the iteration index, not the clock, so a replay of the
            # same plan issues byte-identical writes.
            out["ts"] = 1_700_000_000 + i
        return out


def build_plan(node_ids: list[int], institutions: list[str], iterations: int) -> WorkloadPlan:
    """Draw the shared parameter set once. Same seed -> same plan, always."""
    rng = random.Random(SAMPLE_SEED)
    starts = tuple(rng.choice(node_ids) for _ in range(iterations))
    insts = tuple(rng.choice(institutions) for _ in range(iterations))
    # Spread across the h_index distribution so selectivity varies.
    h_mins = tuple(rng.choice([0, 5, 10, 20, 40]) for _ in range(iterations))
    mixed = tuple(rng.choice(node_ids) for _ in range(max(iterations, 4096)))
    return WorkloadPlan(starts, insts, h_mins, mixed)
