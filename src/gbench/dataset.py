"""Dataset acquisition and canonicalisation.

The benchmark's central fairness claim is that every platform ingests a
byte-identical dataset. We guarantee that by never letting an adapter touch the
raw SNAP file: instead we canonicalise once into two CSVs and record their
SHA-256 in a manifest. Adapters read only those CSVs, and the manifest hash is
reprinted in the report so a reader can verify that all platforms saw the same
bytes.

Source: SNAP ca-AstroPh, the Arxiv Astro-Physics collaboration network.
  https://snap.stanford.edu/data/ca-AstroPh.html
  Published stats: 18,772 nodes / 198,110 undirected edges.

The raw file lists each undirected collaboration twice, (u,v) and (v,u), i.e.
396,160 rows. Deduplicating to unordered pairs reproduces SNAP's published
18,772 / 198,110 exactly -- a figure a reviewer can check against the dataset
page without running our code.

That exact match required one non-obvious decision. The file contains 60
self-loops (396,160 = 2 x 198,050 + 60), and one node participates in nothing
else. Dropping self-loops as coauthorship artifacts yields 18,771 / 198,050 and
silently diverges from every published description of this dataset, so we
**retain them**: verifiability against the source beats tidiness, and a
self-loop is identical on all five platforms anyway. Its only visible effect is
that `hop1` from those 60 nodes includes the start node itself.

Node properties
---------------
ca-AstroPh ships topology only, but the assignment requires an indexed/filtered
lookup and a group-by aggregation, both of which need properties. We therefore
synthesise four, and we are explicit that they are synthetic:

  name         "author_<id>"                      -- unique string
  institution  drawn from INSTITUTIONS            -- low-cardinality, for GROUP BY
  h_index      derived from the node's real degree -- structural, not random
  joined_year  1993..2010                          -- for range filters

Everything is generated from a fixed seed over node ids in sorted order, so the
output is deterministic and identical on every machine and every run. h_index is
deliberately a function of real degree rather than noise, so the filtered lookup
touches a realistically skewed distribution instead of a uniform one.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import random
import urllib.request
from dataclasses import dataclass, asdict
from pathlib import Path

SNAP_URL = "https://snap.stanford.edu/data/ca-AstroPh.txt.gz"
SNAP_SHA256 = "51bf1e2cace269b884481a8502474efa67c0fd01d998ff7f5a154d7d3e527f27"

# Published SNAP figures, asserted after canonicalisation as a self-check.
EXPECTED_NODES = 18_772
EXPECTED_EDGES = 198_110

SEED = 20260822

INSTITUTIONS = [
    "MIT", "Caltech", "Princeton", "Cambridge", "MPA Garching",
    "CfA Harvard", "IAS", "Berkeley", "ESO", "Tokyo", "Leiden", "CITA",
]

NODE_FIELDS = ["id", "name", "institution", "h_index", "joined_year"]
EDGE_FIELDS = ["src", "dst"]


@dataclass
class Manifest:
    """Provenance record for one canonicalisation run."""

    source_url: str
    source_sha256: str
    seed: int
    node_count: int
    edge_count: int
    nodes_csv_sha256: str
    edges_csv_sha256: str
    institutions: int
    directed: bool
    relationship_type: str
    node_label: str

    def write(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=2) + "\n")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(raw_path: Path) -> Path:
    """Fetch the SNAP archive unless a byte-correct copy is already present."""
    if raw_path.exists() and _sha256(raw_path) == SNAP_SHA256:
        return raw_path
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(SNAP_URL, raw_path)
    actual = _sha256(raw_path)
    if actual != SNAP_SHA256:
        raise RuntimeError(
            f"SNAP archive hash mismatch.\n  expected {SNAP_SHA256}\n  got      {actual}\n"
            "The upstream file changed; update SNAP_SHA256 after verifying the new copy."
        )
    return raw_path


def _read_edges(raw_path: Path) -> tuple[list[tuple[int, int]], list[int]]:
    """Parse the SNAP edge list into deduplicated unordered pairs."""
    pairs: set[tuple[int, int]] = set()
    nodes: set[int] = set()
    with gzip.open(raw_path, "rt") as fh:
        for line in fh:
            if line.startswith("#"):
                continue
            a_str, b_str = line.split()
            a, b = int(a_str), int(b_str)
            # Self-loops are retained on purpose -- see the module docstring.
            nodes.add(a)
            nodes.add(b)
            pairs.add((a, b) if a < b else (b, a))
    return sorted(pairs), sorted(nodes)


def canonicalise(data_dir: Path) -> Manifest:
    """Produce nodes.csv, edges.csv and manifest.json. Idempotent."""
    raw = download(data_dir / "ca-AstroPh.txt.gz")
    edges, node_ids = _read_edges(raw)

    if len(node_ids) != EXPECTED_NODES or len(edges) != EXPECTED_EDGES:
        raise RuntimeError(
            f"Canonicalisation produced {len(node_ids)} nodes / {len(edges)} edges, "
            f"expected {EXPECTED_NODES} / {EXPECTED_EDGES} per SNAP. Refusing to continue: "
            "a silent dataset change would invalidate every cross-platform comparison."
        )

    degree: dict[int, int] = {n: 0 for n in node_ids}
    for a, b in edges:
        degree[a] += 1
        degree[b] += 1

    rng = random.Random(SEED)
    nodes_path = data_dir / "nodes.csv"
    with nodes_path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(NODE_FIELDS)
        for nid in node_ids:  # sorted -> deterministic rng consumption order
            inst = INSTITUTIONS[rng.randrange(len(INSTITUTIONS))]
            # Bounded, degree-driven h-index: keeps the real skew of the graph.
            h_index = min(120, int(degree[nid] ** 0.75) + rng.randrange(0, 6))
            joined_year = 1993 + rng.randrange(0, 18)
            writer.writerow([nid, f"author_{nid}", inst, h_index, joined_year])

    edges_path = data_dir / "edges.csv"
    with edges_path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(EDGE_FIELDS)
        writer.writerows(edges)

    manifest = Manifest(
        source_url=SNAP_URL,
        source_sha256=SNAP_SHA256,
        seed=SEED,
        node_count=len(node_ids),
        edge_count=len(edges),
        nodes_csv_sha256=_sha256(nodes_path),
        edges_csv_sha256=_sha256(edges_path),
        institutions=len(INSTITUTIONS),
        directed=False,
        relationship_type="COAUTHORED",
        node_label="Author",
    )
    manifest.write(data_dir / "manifest.json")
    return manifest


def load_manifest(data_dir: Path) -> Manifest:
    payload = json.loads((data_dir / "manifest.json").read_text())
    return Manifest(**payload)


def read_nodes(data_dir: Path) -> list[dict]:
    with (data_dir / "nodes.csv").open() as fh:
        return [
            {
                "id": int(r["id"]),
                "name": r["name"],
                "institution": r["institution"],
                "h_index": int(r["h_index"]),
                "joined_year": int(r["joined_year"]),
            }
            for r in csv.DictReader(fh)
        ]


def read_edges(data_dir: Path) -> list[tuple[int, int]]:
    with (data_dir / "edges.csv").open() as fh:
        return [(int(r["src"]), int(r["dst"])) for r in csv.DictReader(fh)]
