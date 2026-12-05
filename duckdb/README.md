# DuckDB (DuckPGQ)

This section describes how to run the LDBC SNB Interactive complex queries on [DuckDB](https://duckdb.org/) using SQL/PGQ via the [DuckPGQ](https://duckdb.org/community_extensions/extensions/duckpgq.html) community extension.

## Setup

DuckDB is an embedded database — no server setup is required. The project pins DuckDB to `2.0.1`; run `uv sync --frozen` from the repository root to install the benchmark dependencies.

The first connection installs the `duckpgq` community extension into `duckdb/.extensions/` and enables its parser via `SET active_grammar_extensions = ['duckpgq']`.

## Build graph

`build_graph.py` ingests the LDBC SNB SF1 CSV files from `../csv` into `ldbc_snb_sf1.duckdb` and creates the `snb` property graph (including a unified `Message` vertex table and message-level edge tables for queries that match both posts and comments):

```sh
uv run build_graph.py
```

## Execute queries

`query.py` holds the LDBC SNB Interactive complex queries IC1–IC14 written with `GRAPH_TABLE` (SQL/PGQ) over the `snb` property graph. Run them all once and print the results:

```sh
uv run query.py
```

### Alternative 1–2 hop syntax

The benchmark uses DuckPGQ's native quantified path pattern (`ANY SHORTEST ... -[k:knows]-{1,2}`) for `FRIENDS_1_2` in IC3, IC5, IC6, IC9 and IC11. Because DuckPGQ rebuilds a CSR for quantified paths on each query, rewriting `FRIENDS_1_2` as the union of a one-hop and a two-hop fixed-length `MATCH` returns the same friends (passing all golden-answer checks) and runs faster on those five queries. It isn't used in the saved results, which keep every engine on its native variable-length path syntax where supported.

```sql
SELECT friendId FROM GRAPH_TABLE (snb
    MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)
    COLUMNS (friend.id AS friendId))
UNION
SELECT friendId FROM GRAPH_TABLE (snb
    MATCH (person:Person WHERE person.id = $personId)-[k1:knows]-(:Person)-[k2:knows]-(friend:Person)
    WHERE friend.id <> person.id
    COLUMNS (friend.id AS friendId))
```

### Run benchmark

To run the benchmark suite with the standard settings from `../run_benchmarks.sh`:

```sh
uv run --frozen pytest benchmark_query.py -p no:faulthandler \
  --benchmark-min-rounds=5 \
  --benchmark-min-time=0.000005 \
  --benchmark-max-time=1.0 \
  --benchmark-timer=time.perf_counter \
  --benchmark-calibration-precision=10 \
  --benchmark-warmup=off \
  --benchmark-warmup-iterations=5 \
  --benchmark-disable-gc \
  --benchmark-sort=fullname
```

Each test checks its result against the golden answer in `../expected/`.
