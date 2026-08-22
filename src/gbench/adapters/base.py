"""The adapter contract.

Design rule: **schema and connection setup are platform-specific; measured
queries are not.** Index DDL, bulk-load mechanics and connection handling
legitimately differ between engines, so each adapter owns those. But every
adapter executes the *same logical query* from `workloads.py`, and the only
permitted variation is dialect syntax that a reviewer can read side by side in
the generated QUERIES.md.

Consequence: if you find yourself wanting to give one platform a cleverer
version of a measured query, that belongs in the caveats section of the report,
not in the adapter.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass
class LoadResult:
    """Outcome of a full dataset ingest."""

    nodes_loaded: int
    edges_loaded: int
    node_seconds: float
    edge_seconds: float
    method: str  # human-readable: "driver UNWIND batches of 5000", "COPY FROM csv", ...
    batch_size: int | None = None

    @property
    def total_seconds(self) -> float:
        return self.node_seconds + self.edge_seconds

    @property
    def nodes_per_second(self) -> float:
        return self.nodes_loaded / self.node_seconds if self.node_seconds else 0.0

    @property
    def edges_per_second(self) -> float:
        return self.edges_loaded / self.edge_seconds if self.edge_seconds else 0.0


@dataclass
class Footprint:
    """Whatever the platform actually exposes about its own resource use.

    Fields left as None are rendered "not observable" in the report. Managed
    tiers hide most of this, and saying so is more honest than substituting a
    client-side estimate.
    """

    stored_bytes: int | None = None
    memory_bytes: int | None = None
    node_count: int | None = None
    relationship_count: int | None = None
    notes: dict[str, Any] = field(default_factory=dict)


class GraphAdapter(abc.ABC):
    """One managed platform (or one local engine) under test."""

    #: Short key used in result files and report tables.
    key: str = "unset"
    #: Dialect label, surfaced in QUERIES.md so query differences are auditable.
    dialect: str = "cypher"

    # -- lifecycle ---------------------------------------------------------

    @abc.abstractmethod
    def connect(self) -> None:
        """Open the connection. Must raise if credentials are absent."""

    @abc.abstractmethod
    def close(self) -> None: ...

    def new_session(self) -> "GraphAdapter":
        """Return a handle safe to use from another thread.

        The concurrency sweep needs genuinely independent client connections;
        sharing one session would measure our own lock contention rather than
        the server's. Adapters whose driver is already thread-safe per-session
        may return `self`, but must say so.
        """
        return self

    # -- schema and ingest -------------------------------------------------

    @abc.abstractmethod
    def reset(self) -> None:
        """Drop all data so a load starts from empty. Must be idempotent."""

    @abc.abstractmethod
    def setup_schema(self) -> list[str]:
        """Create labels/indexes. Returns the DDL actually executed, verbatim,
        so the report can state exactly which properties were indexed where."""

    @abc.abstractmethod
    def load(self, nodes: list[dict], edges: list[tuple[int, int]]) -> LoadResult: ...

    # -- measured execution ------------------------------------------------

    @abc.abstractmethod
    def run(self, cypher: str, params: dict | None = None) -> Any:
        """Execute one query and fully drain its result.

        Draining matters: an engine that streams lazily would otherwise appear
        artificially fast because we would be timing statement submission
        rather than query completion.
        """

    # -- observability -----------------------------------------------------

    def footprint(self) -> Footprint:
        return Footprint(notes={"reason": "adapter does not expose footprint data"})

    def query_for(self, workload_key: str, default: str) -> str:
        """Hook for dialect overrides. Default: use the canonical Cypher."""
        return default
