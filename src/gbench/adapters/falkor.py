"""FalkorDB adapter.

FalkorDB speaks Cypher but not Bolt -- it is a Redis module, so the transport is
RESP and the client is `falkordb`, not the Neo4j driver. That transport
difference is a real, reportable caveat: RESP round-trips are cheaper than Bolt
ones, so a few hundred microseconds of FalkorDB's point-lookup advantage is
protocol, not engine. The report says so rather than letting the number stand
unqualified.

Two other platform-specific concessions, both outside the measured path:
  * reset uses GRAPH.DELETE (dropping the key) instead of DETACH DELETE
  * footprint comes from Redis INFO, which is unusually transparent compared to
    the Bolt-based managed tiers
"""

from __future__ import annotations

import time
from typing import Any

from falkordb import FalkorDB

from .base import GraphAdapter, LoadResult, Footprint

BATCH_SIZE = 5_000
GRAPH_NAME = "gbench"


class FalkorAdapter(GraphAdapter):
    dialect = "cypher (FalkorDB / RESP transport)"

    def __init__(
        self,
        key: str,
        host: str,
        port: int,
        password: str | None,
        *,
        username: str | None = None,
        tls: bool = False,
    ):
        self.key = key
        self.host = host
        self.port = port
        self.password = password
        self.username = username
        self.tls = tls
        self._db: FalkorDB | None = None
        self._graph = None

    # -- lifecycle ---------------------------------------------------------

    def connect(self) -> None:
        if not self.host:
            raise RuntimeError(
                f"[{self.key}] missing host. Set the env vars listed in .env.example."
            )
        kwargs: dict[str, Any] = {"host": self.host, "port": self.port}
        if self.password:
            kwargs["password"] = self.password
        if self.username:
            kwargs["username"] = self.username
        if self.tls:
            kwargs["ssl"] = True
        self._db = FalkorDB(**kwargs)
        self._db.connection.ping()
        self._graph = self._db.select_graph(GRAPH_NAME)

    def new_session(self) -> "FalkorAdapter":
        """redis-py's pool is thread-safe, so workers share it and take their
        own graph handle -- the same thing a real multi-threaded client does."""
        clone = FalkorAdapter(
            self.key, self.host, self.port, self.password,
            username=self.username, tls=self.tls,
        )
        clone._db = self._db
        clone._graph = self._db.select_graph(GRAPH_NAME)
        return clone

    def close(self) -> None:
        if self._db is not None:
            try:
                self._db.connection.close()
            except Exception:
                pass
            self._db = None
            self._graph = None

    def close_session_only(self) -> None:
        self._graph = None

    # -- schema and ingest -------------------------------------------------

    def reset(self) -> None:
        try:
            self._graph.delete()
        except Exception:
            pass  # graph key did not exist
        self._graph = self._db.select_graph(GRAPH_NAME)

    def setup_schema(self) -> list[str]:
        ddl = [
            "CREATE INDEX FOR (a:Author) ON (a.id)",
            "CREATE INDEX FOR (a:Author) ON (a.institution)",
        ]
        executed = []
        for stmt in ddl:
            try:
                self._graph.query(stmt)
                executed.append(stmt)
            except Exception as exc:
                executed.append(f"{stmt}   -- SKIPPED: {type(exc).__name__}: {exc}")
        return executed

    def load(self, nodes: list[dict], edges: list[tuple[int, int]]) -> LoadResult:
        node_q = (
            "UNWIND $rows AS row "
            "CREATE (a:Author {id: row.id, name: row.name, "
            "institution: row.institution, h_index: row.h_index, "
            "joined_year: row.joined_year})"
        )
        edge_q = (
            "UNWIND $rows AS row "
            "MATCH (a:Author {id: row.src}) "
            "MATCH (b:Author {id: row.dst}) "
            "CREATE (a)-[:COAUTHORED]->(b)"
        )

        t0 = time.perf_counter()
        for i in range(0, len(nodes), BATCH_SIZE):
            self._graph.query(node_q, params={"rows": nodes[i : i + BATCH_SIZE]})
        t1 = time.perf_counter()

        edge_rows = [{"src": s, "dst": d} for s, d in edges]
        for i in range(0, len(edge_rows), BATCH_SIZE):
            self._graph.query(edge_q, params={"rows": edge_rows[i : i + BATCH_SIZE]})
        t2 = time.perf_counter()

        return LoadResult(
            nodes_loaded=len(nodes),
            edges_loaded=len(edges),
            node_seconds=t1 - t0,
            edge_seconds=t2 - t1,
            method=f"falkordb client, UNWIND batches of {BATCH_SIZE}",
            batch_size=BATCH_SIZE,
        )

    # -- measured execution ------------------------------------------------

    def run(self, cypher: str, params: dict | None = None) -> Any:
        res = self._graph.query(cypher, params=params or None)
        return res.result_set  # already fully materialised

    # -- observability -----------------------------------------------------

    def footprint(self) -> Footprint:
        fp = Footprint()
        try:
            fp.node_count = self._graph.query(
                "MATCH (n:Author) RETURN count(n)"
            ).result_set[0][0]
            fp.relationship_count = self._graph.query(
                "MATCH ()-[r:COAUTHORED]->() RETURN count(r)"
            ).result_set[0][0]
        except Exception as exc:
            fp.notes["count_error"] = f"{type(exc).__name__}: {exc}"

        try:
            info = self._db.connection.info("memory")
            fp.memory_bytes = int(info["used_memory"])
            fp.notes["used_memory_human"] = info.get("used_memory_human")
            fp.notes["maxmemory_human"] = info.get("maxmemory_human")
        except Exception as exc:
            fp.notes["redis_info_error"] = f"{type(exc).__name__}: {exc}"

        try:
            raw = self._db.connection.execute_command("GRAPH.MEMORY", "USAGE", GRAPH_NAME)
            fp.notes["graph_memory_usage"] = str(raw)[:400]
        except Exception as exc:
            fp.notes["graph_memory_error"] = f"{type(exc).__name__}"
        return fp
