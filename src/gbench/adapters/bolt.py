"""Bolt + Cypher adapter.

Covers every platform in this benchmark that speaks Bolt: CognoDB Cloud, Neo4j
AuraDB, and Memgraph. CognoDB is Bolt/Cypher-compatible and takes the official
Neo4j driver unchanged, which is precisely why an all-Cypher comparison set is
defensible here -- the client code path is identical, so measured differences
come from the server rather than from driver maturity.

Only two things vary by flavour, and both are non-measured setup:
  * index/constraint DDL syntax
  * the vendor-specific introspection call used for the footprint metric

Measured queries are byte-identical across all three.
"""

from __future__ import annotations

import time
from typing import Any

from neo4j import GraphDatabase, Driver

from .base import GraphAdapter, LoadResult, Footprint

#: Nodes/edges per UNWIND batch. Held constant across platforms: batch size
#: materially affects ingest throughput, so varying it per platform would make
#: the load numbers incomparable.
BATCH_SIZE = 5_000


class BoltAdapter(GraphAdapter):
    dialect = "cypher"

    def __init__(
        self,
        key: str,
        uri: str,
        user: str,
        password: str,
        *,
        flavor: str = "neo4j",
        database: str | None = None,
    ):
        self.key = key
        self.uri = uri
        self.user = user
        self.password = password
        self.flavor = flavor  # "neo4j" | "memgraph"
        self.database = database
        self._driver: Driver | None = None
        self._session = None

    # -- lifecycle ---------------------------------------------------------

    def connect(self) -> None:
        if not self.uri or not self.password:
            raise RuntimeError(
                f"[{self.key}] missing URI or password. Set the env vars listed in "
                ".env.example; credentials are never read from the repo."
            )
        self._driver = GraphDatabase.driver(self.uri, auth=(self.user, self.password))
        self._driver.verify_connectivity()
        self._session = self._open_session()

    def _open_session(self):
        # Memgraph has no multi-database concept; passing `database=` errors.
        if self.flavor == "memgraph" or not self.database:
            return self._driver.session()
        return self._driver.session(database=self.database)

    def new_session(self) -> "BoltAdapter":
        """Independent client for the concurrency sweep.

        Reuses the driver's connection pool (that is what a real application
        does) but takes its own session, so we are not serialising our own
        requests and calling the result server contention.
        """
        clone = BoltAdapter(
            self.key, self.uri, self.user, self.password,
            flavor=self.flavor, database=self.database,
        )
        clone._driver = self._driver
        clone._session = clone._open_session()
        return clone

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None
        if self._driver is not None:
            self._driver.close()
            self._driver = None

    def close_session_only(self) -> None:
        """Used by cloned concurrency workers, which must not close the shared driver."""
        if self._session is not None:
            self._session.close()
            self._session = None

    # -- schema and ingest -------------------------------------------------

    def reset(self) -> None:
        # Chunked delete: a single DETACH DELETE over ~200k relationships
        # exhausts the transaction memory of a 256 MB tier.
        while True:
            summary = self._session.run(
                "MATCH (n) WITH n LIMIT 10000 DETACH DELETE n RETURN count(*) AS c"
            ).single()
            if not summary or summary["c"] == 0:
                break

    def setup_schema(self) -> list[str]:
        if self.flavor == "memgraph":
            ddl = [
                "CREATE INDEX ON :Author(id)",
                "CREATE INDEX ON :Author(institution)",
            ]
        else:
            ddl = [
                "CREATE CONSTRAINT author_id_unique IF NOT EXISTS "
                "FOR (a:Author) REQUIRE a.id IS UNIQUE",
                "CREATE INDEX author_institution IF NOT EXISTS "
                "FOR (a:Author) ON (a.institution)",
            ]
        executed = []
        for stmt in ddl:
            try:
                self._session.run(stmt).consume()
                executed.append(stmt)
            except Exception as exc:  # already exists, or unsupported on this tier
                executed.append(f"{stmt}   -- SKIPPED: {type(exc).__name__}: {exc}")
        # Neo4j-family indexes populate asynchronously; measuring before they are
        # online would flatter the engine on the first workload.
        if self.flavor != "memgraph":
            try:
                self._session.run("CALL db.awaitIndexes(300)").consume()
            except Exception:
                pass
        return executed

    def load(self, nodes: list[dict], edges: list[tuple[int, int]]) -> LoadResult:
        node_q = (
            "UNWIND $rows AS row "
            "CREATE (a:Author {id: row.id, name: row.name, "
            "institution: row.institution, h_index: row.h_index, "
            "joined_year: row.joined_year})"
        )
        # MATCH-both-ends then CREATE: the index makes this the standard
        # driver-batching idiom. MERGE would be slower and is not needed --
        # edges.csv is already deduplicated.
        edge_q = (
            "UNWIND $rows AS row "
            "MATCH (a:Author {id: row.src}) "
            "MATCH (b:Author {id: row.dst}) "
            "CREATE (a)-[:COAUTHORED]->(b)"
        )

        t0 = time.perf_counter()
        for i in range(0, len(nodes), BATCH_SIZE):
            self._session.run(node_q, rows=nodes[i : i + BATCH_SIZE]).consume()
        t1 = time.perf_counter()

        edge_rows = [{"src": s, "dst": d} for s, d in edges]
        for i in range(0, len(edge_rows), BATCH_SIZE):
            self._session.run(edge_q, rows=edge_rows[i : i + BATCH_SIZE]).consume()
        t2 = time.perf_counter()

        return LoadResult(
            nodes_loaded=len(nodes),
            edges_loaded=len(edges),
            node_seconds=t1 - t0,
            edge_seconds=t2 - t1,
            method=f"official neo4j driver, UNWIND batches of {BATCH_SIZE}",
            batch_size=BATCH_SIZE,
        )

    # -- measured execution ------------------------------------------------

    def run(self, cypher: str, params: dict | None = None) -> Any:
        # Auto-commit with a full drain. Auto-commit is what a normal client
        # does and adds the least measurement overhead; the drain guarantees we
        # time query completion rather than statement submission.
        result = self._session.run(cypher, **(params or {}))
        return result.values()

    # -- observability -----------------------------------------------------

    def footprint(self) -> Footprint:
        fp = Footprint()
        try:
            row = self._session.run(
                "MATCH (n:Author) RETURN count(n) AS n"
            ).single()
            fp.node_count = row["n"] if row else None
            row = self._session.run(
                "MATCH ()-[r:COAUTHORED]->() RETURN count(r) AS r"
            ).single()
            fp.relationship_count = row["r"] if row else None
        except Exception as exc:
            fp.notes["count_error"] = f"{type(exc).__name__}: {exc}"

        if self.flavor == "memgraph":
            try:
                rows = self._session.run("SHOW STORAGE INFO").values()
                info = {str(k): v for k, v in (r[:2] for r in rows if len(r) >= 2)}
                fp.notes["storage_info"] = info
                for mem_key in ("memory_res", "memory_usage", "memory_tracked"):
                    if mem_key in info:
                        try:
                            fp.memory_bytes = int(info[mem_key])
                            break
                        except (TypeError, ValueError):
                            pass
                if "disk_usage" in info:
                    try:
                        fp.stored_bytes = int(info["disk_usage"])
                    except (TypeError, ValueError):
                        pass
            except Exception as exc:
                fp.notes["storage_info_error"] = f"{type(exc).__name__}: {exc}"
        else:
            # Managed Neo4j-family free tiers block dbms.* JMX and rarely ship
            # APOC. We try, and record the refusal rather than guessing.
            for stmt, label in (
                ("CALL apoc.monitor.store()", "apoc_store"),
                ("CALL db.stats.retrieve('GRAPH COUNTS')", "db_stats"),
            ):
                try:
                    fp.notes[label] = str(self._session.run(stmt).values())[:800]
                    break
                except Exception as exc:
                    fp.notes[f"{label}_error"] = f"{type(exc).__name__}"
            fp.notes.setdefault(
                "reason",
                "managed tier does not expose store size or process memory to the client",
            )
        return fp
