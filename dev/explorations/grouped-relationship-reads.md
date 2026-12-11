# UUID-anchored grouped relationship reads

Do not replace the flat peer query with this grouped variant. Peer reads took measurable time in
the nested GraphQL request, but grouping changed global row order and the unpaged nested request
medians did not establish a repeatable gain.

## Comparison

The [probe](grouped_relationship_probe.py) compares the generated `RelationshipGetPeerQuery` with
a variant that moves the `Node(uuid)` condition ahead of the edge match using `WITH DISTINCT`.
Both use the same parent IDs, filters, timestamp, metadata selection, row-level election, ordering
clauses, and limits. The variant packs rows by parent after the ordinary page boundary, retains
graph entities, and unpacks the rows before the existing consumer sees them.

The fixture starts with 31 people who own 12 cars each and one who owns none. A feature branch adds
a car for that parent after the historical timestamp. The inbound case repeats a parent ID, but
the fixture has no duplicate edges or distinct vertices with the same UUID.

## Direct results

Per-parent row content, order, and multiplicity matched in all six cases on both revisions. The
comparison includes created and updated timestamps, not every metadata option. After unpacking,
global flat order matched only in the outbound and direct page cases. This fixture does not
establish equivalence for arbitrary global order or pagination.

| Case | Canonical rows | Grouped records | Unpacked rows | Global order matched |
| --- | ---: | ---: | ---: | --- |
| Inbound | 372 | 31 | 372 | No |
| Outbound | 24 | 24 | 24 | Yes |
| Bidirectional | 372 | 31 | 372 | No |
| Page, offset 2 and limit 4 | 4 | 4 | 4 | Yes |
| Branch before | 372 | 31 | 372 | No |
| Branch after | 373 | 32 | 373 | No |

The inbound `PROFILE` showed fewer database hits for the grouped variant in both runs. Neo4j can
choose a different index on the same revision, so these `NodeIndexSeek` entries describe observed
plans, not a change to the canonical peer query between revisions.

| Revision | Canonical index and hits | Grouped index and hits | Change in hits |
| --- | --- | --- | ---: |
| Pinned base `9724cfd3f88c1ca630f3f21d232f50a8fcb6c295` | `Relationship(name)`, 32,379 | `Node(uuid)`, 31,667 | -2.2% |
| Post-prerequisite `6744bdaf28465f17dd005d04f2760e6479aee74f` | `Node(uuid)`, 32,473 | `Node(uuid)`, 31,667 | -2.5% |

## GraphQL requests

HTTPX sends in-process POSTs to the GraphQL ASGI routes with Neo4j in Docker. The timer includes
parsing, analysis, database-backed permission checks, execution, and JSON serialization. The
probe supplies test auth sessions and skips the HTTP server. Only the peer read changes.

On both revisions, nested and branch requests returned matching data and HTTP 200 without errors.
For the restricted account, the probe's handler returned matching HTTP 403 errors without peer reads.

Each case retains four requests per variant after one warm-up each, interleaved with alternating
order. The peer timer includes the driver and probe wrapper, not a direct measure of server CPU.
For the nested page it sums 32 concurrent call durations, not the request's critical path.
The table compares grouped median times with canonical median times. Negative percentages mean
less time. The peer call count is the same for both variants and revisions.

| Request | Pinned base: request / peer | Post-prerequisite: request / peer | Peer calls |
| --- | --- | --- | ---: |
| Nested | +6.6% / -21.9% | -1.7% / -18.2% | 1 |
| Nested page | -8.2% / -20.4% | -17.1% / -17.5% | 32 |
| Restricted | -1.4% / not applicable | -1.4% / not applicable | 0 |
| Branch before | -4.5% / -21.1% | -4.8% / -18.5% | 1 |
| Branch after | +4.6% / -25.6% | -17.6% / -20.3% | 1 |

The page and branch timings are small synthetic samples, not production latency estimates. The
two revisions repeat the variant comparison; they do not isolate the effect of the prerequisite.

## Reproduce locally

Use a local Docker daemon and run from a disposable checkout of each revision in the profile table.
Point `probe` to the same [probe file](grouped_relationship_probe.py) for both runs.

```bash
git submodule update --init python_sdk
probe=/absolute/path/to/grouped_relationship_probe.py
target=backend/tests/component/graphql/queries/test_grouped_peer_probe.py
export INFRAHUB_USE_TEST_CONTAINERS=true
export NEO4J_DOCKER_IMAGE=neo4j:2026.05.0-enterprise
test ! -e "$target" && cp "$probe" "$target" &&
  uv run pytest -o addopts= "$target" --tb=short -x -s
```

Expect `1 passed`, one inbound profile record, and five `request` records with `"same": true`.
Each request has four samples per variant: ASGI milliseconds, summed peer milliseconds, and call
count. The probe reports rather than asserts direct parity. Check all six `case` records for
`"matched_per_parent": true` and compare `flat_order_matched` and the counts with the direct
results table. Do not expect fixed runtimes. Remove the temporary test copy afterward.
