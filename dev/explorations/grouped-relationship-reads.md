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

The synthetic fixture starts with 32 people and 372 cars. Of the 32 people, 31 own 12 cars each and
one owns none. One new car goes to the empty parent on a feature branch after the historical
timestamp. The inbound case repeats one parent ID without adding any rows. It does not seed
duplicate edges or distinct vertices with the same UUID.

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

The inbound `PROFILE` reported these total database hits and `NodeIndexSeek` indexes. These are
observed plans for this case, not guarantees about the plans each revision will choose.

| Revision | Canonical index and hits | Grouped index and hits |
| --- | --- | --- |
| Pinned base `9724cfd3f88c1ca630f3f21d232f50a8fcb6c295` | `Relationship(name)`, 32,379 | `Node(uuid)`, 31,667 |
| Post-prerequisite `6744bdaf28465f17dd005d04f2760e6479aee74f` | `Node(uuid)`, 32,473 | `Node(uuid)`, 31,667 |

## GraphQL requests

HTTPX sends in-process POSTs to the real GraphQL ASGI routes with Neo4j in Docker. The timed
request includes parsing, analysis, database-backed permission checks, execution, and JSON
serialization. The probe supplies test auth sessions instead of sending credentials, and no
network server handles the requests. Only the peer read changes between variants.

On both revisions, the unpaged and paged nested requests and both branch dates returned matching
data and HTTP 200 without errors. For the restricted account, the probe's permission-denial handler
returned matching HTTP 403 errors, and GraphQL ran no peer query.

Each case retains four requests per variant after one warm-up each, interleaved with alternating
order. The peer timer includes the driver and probe wrapper, not a direct measure of server CPU.
For the nested page it sums 32 concurrent call durations, not the request's critical path.
Each cell gives median milliseconds from canonical to grouped for the full ASGI request, then
the peer reads, followed by the peer call count per variant.

| Request | Pinned base | Post-prerequisite |
| --- | --- | --- |
| Nested | 143.6 → 153.0; 39.0 → 30.5; 1 | 144.0 → 141.5; 37.4 → 30.6; 1 |
| Nested page | 90.8 → 83.4; 541.3 → 430.9; 32 | 98.5 → 81.7; 550.6 → 454.2; 32 |
| Restricted | 3.7 → 3.7; 0 → 0; 0 | 5.7 → 5.6; 0 → 0; 0 |
| Branch before | 144.8 → 138.3; 40.4 → 31.9; 1 | 137.0 → 130.4; 37.1 → 30.3; 1 |
| Branch after | 149.8 → 156.7; 42.2 → 31.4; 1 | 157.2 → 129.6; 36.5 → 29.1; 1 |

The page and branch timings are small synthetic samples, not production latency estimates. The
two revisions repeat the variant comparison; they do not isolate the effect of the prerequisite.

## Reproduce locally

Use a disposable checkout of each named revision with its own SDK gitlink
(`git submodule update --init python_sdk`). Both revisions contain the component fixtures.
Use local Testcontainers with `INFRAHUB_USE_TEST_CONTAINERS=true` and
`NEO4J_DOCKER_IMAGE=neo4j:2026.05.0-enterprise`. Copy the probe into
`backend/tests/component/graphql/queries/` as `test_grouped_peer_probe.py`, then run from the
checkout root:

```bash
uv run pytest -o addopts= backend/tests/component/graphql/queries/test_grouped_peer_probe.py --tb=short -x -s
```

Both runs reported `1 passed`. Expect six JSON `case` records with `matched_per_parent: true` and
the counts and `flat_order_matched` values above, one inbound profile record, and five `request`
records with `same: true`. Each request record contains `canonical_ms` and `grouped_ms` arrays of
four samples, each with full ASGI milliseconds, summed peer milliseconds, and peer query count.
Compare counts and results, not fixed runtime targets. Remove the temporary test copy afterward.
