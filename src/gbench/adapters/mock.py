"""In-process reference engine. **Not a benchmarked platform.**

This exists so the harness itself can be tested. Every other adapter needs live
credentials, which means without this there is no way to check that the runner,
the percentile maths, the abort logic and the report generator actually work --
and "the benchmark harness had a bug" is a much worse failure mode than any
individual platform timing out.

It implements the seven measured read workloads over plain Python dicts by
pattern-matching on the query text. That is deliberately crude: it is a test
fixture, so it only has to be correct, not general. Its timings are meaningless
as a database comparison and it is excluded from the real result set -- `gbench
selftest` writes to its own directory and never touches results/raw/.
"""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from .base import GraphAdapter, LoadResult, Footprint


class MockAdapter(GraphAdapter):
    key = "mock"
    dialect = "cypher (in-process reference implementation)"

    def __init__(self, key: str = "mock", latency_s: float = 0.0):
        self.key = key
        self.latency_s = latency_s  # optional synthetic delay, for abort-path tests
        self.nodes: dict[int, dict] = {}
        self.adj: dict[int, set[int]] = defaultdict(set)
        self.by_institution: dict[str, list[int]] = defaultdict(list)
        self._rel_count = 0
        self._connected = False

    # -- lifecycle ---------------------------------------------------------

    def connect(self) -> None:
        self._connected = True

    def close(self) -> None:
        self._connected = False

    def close_session_only(self) -> None:
        pass

    def new_session(self) -> "MockAdapter":
        # Shares state by design: the concurrency sweep should exercise the
        # runner's threading, and a per-thread copy of the graph would not.
        return self

    # -- schema and ingest -------------------------------------------------

    def reset(self) -> None:
        self.nodes.clear()
        self.adj.clear()
        self.by_institution.clear()
        self._rel_count = 0

    def setup_schema(self) -> list[str]:
        return [
            "-- in-process: dict keyed by id (primary index)",
            "-- in-process: institution -> [id] inverted index",
        ]

    def load(self, nodes: list[dict], edges: list[tuple[int, int]]) -> LoadResult:
        t0 = time.perf_counter()
        for n in nodes:
            self.nodes[n["id"]] = n
            self.by_institution[n["institution"]].append(n["id"])
        t1 = time.perf_counter()
        for a, b in edges:
            self.adj[a].add(b)
            self.adj[b].add(a)
            self._rel_count += 1
        t2 = time.perf_counter()
        return LoadResult(
            nodes_loaded=len(nodes),
            edges_loaded=len(edges),
            node_seconds=max(t1 - t0, 1e-9),
            edge_seconds=max(t2 - t1, 1e-9),
            method="in-process dict insert (test fixture)",
            batch_size=None,
        )

    # -- measured execution ------------------------------------------------

    def _neighbours(self, start: int, depth: int) -> set[int]:
        """Reachable-at-exactly-`depth` under the same conjunctive-join semantics
        the Cypher patterns use: revisits allowed, endpoint set deduplicated."""
        frontier = {start}
        for _ in range(depth):
            nxt: set[int] = set()
            for node in frontier:
                nxt |= self.adj[node]
            frontier = nxt
        return frontier

    def run(self, cypher: str, params: dict | None = None) -> Any:
        if not self._connected:
            raise RuntimeError("not connected")
        if self.latency_s:
            time.sleep(self.latency_s)
        p = params or {}
        q = " ".join(cypher.split())

        if "SET a.last_seen" in q:
            node = self.nodes.get(p["id"])
            if node is not None:
                node["last_seen"] = p["ts"]
            return []

        if "count(r) AS n" in q:
            return [[self._rel_count]]

        if "a.institution AS institution" in q:
            counts = sorted(
                ((k, len(v)) for k, v in self.by_institution.items()),
                key=lambda kv: -kv[1],
            )
            return [list(c) for c in counts]

        if "WHERE a.institution" in q:
            hits = [
                nid for nid in self.by_institution.get(p["institution"], [])
                if self.nodes[nid]["h_index"] >= p["h_min"]
            ]
            return [[nid] for nid in sorted(hits)[:100]]

        if "RETURN count(DISTINCT" in q:
            depth = q.count("-[:COAUTHORED]-")
            return [[len(self._neighbours(p["id"], depth))]]

        if "a.h_index AS h_index" in q:
            n = self.nodes.get(p["id"])
            return [[n["id"], n["name"], n["h_index"]]] if n else []

        raise ValueError(f"mock adapter has no handler for: {q[:120]}")

    # -- observability -----------------------------------------------------

    def footprint(self) -> Footprint:
        return Footprint(
            node_count=len(self.nodes),
            relationship_count=self._rel_count,
            notes={"reason": "in-process fixture; host process memory is not a "
                             "meaningful database footprint"},
        )
