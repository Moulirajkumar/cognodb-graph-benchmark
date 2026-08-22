# Measured queries

Generated from `src/gbench/workloads.py`, the single source of truth. Do not edit by hand.

Every platform executes the text below verbatim. Where a platform needed a dialect variant it is noted in its own subsection; where a subsection is absent, the canonical text ran unchanged.

### `point_lookup` — lookup

Single-node fetch on the indexed primary key.

Parameters: `$id`

```cypher
MATCH (a:Author {id: $id}) RETURN a.id AS id, a.name AS name, a.h_index AS h_index
```

### `filtered_lookup` — lookup

Indexed-but-non-selective predicate plus a range filter. Exercises index scan + post-filter rather than a single seek.

Parameters: `$institution`, `$h_min`

```cypher
MATCH (a:Author) WHERE a.institution = $institution AND a.h_index >= $h_min RETURN a.id AS id ORDER BY a.id LIMIT 100
```

### `hop1` — traversal

1-hop neighbourhood cardinality.

Parameters: `$id`

```cypher
MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author) RETURN count(DISTINCT b) AS reached
```

### `hop2` — traversal

2-hop neighbourhood cardinality, explicit join.

Parameters: `$id`

```cypher
MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author)-[:COAUTHORED]-(c:Author) RETURN count(DISTINCT c) AS reached
```

### `hop3` — traversal

3-hop neighbourhood cardinality, explicit join. The heaviest read.

Parameters: `$id`

```cypher
MATCH (a:Author {id: $id})-[:COAUTHORED]-(b:Author)-[:COAUTHORED]-(c:Author)-[:COAUTHORED]-(d:Author) RETURN count(DISTINCT d) AS reached
```

### `agg_group_by` — aggregation

Full-label scan grouped by a 12-value property.

Parameters: _none_

```cypher
MATCH (a:Author) RETURN a.institution AS institution, count(*) AS n ORDER BY n DESC
```

### `agg_rel_count` — aggregation

Global relationship-type count; tests metadata vs. scan paths.

Parameters: _none_

```cypher
MATCH ()-[r:COAUTHORED]->() RETURN count(r) AS n
```

### `write_touch` — write

Update-in-place of a single property on an indexed node. Used only in the mixed workload. Caveat: this measures the update/commit path, not insert-heavy ingest -- deliberately, so the mixed phase cannot grow the dataset and invalidate the footprint numbers.

Parameters: `$id`, `$ts`

```cypher
MATCH (a:Author {id: $id}) SET a.last_seen = $ts
```
