# Name-order projection

Do not replace the canonical name sort with a single current-main key per node. The projection
returned the same members but put them in a different order in history and on a fork. The
in-process GraphQL name and UUID control samples overlapped on both revisions.

The probe seeds 512 synthetic rows with repeated lowercase names and unset optional names. It renames a node on main and differently on the fork, then deletes one node and adds another on the fork. The projection keeps canonical branch and time visibility, sorting by ascending name with UUID as the tie-breaker. The probe checks IDs and GraphQL values against fixture expectations. Unset names sort as a stored text sentinel before the fixture names, not as Neo4j null. Fork-only nodes have no current-main key.

The projection matched the full order and all seven sampled pages on current main. In both the pre-rename historical view and the fork, the full order differed. Seven-row pages differed at offsets 45, 47, 54, and 510 and matched at 0, 7, and 512. These pages include unset and named ties, the partial tail, and the empty page. The UUID control disables attribute ordering; neither UUID nor creation time substitutes for sorting by name.

Each revision used a fresh local Neo4j Enterprise 2026.05.0 container and Python 3.14.3. The probe refreshed planner statistics after seeding, checked parity, then timed 512-row current-main reads. Each variant had one excluded warm-up and nine samples with rotating order. Bolt times the rendered list query; GraphQL runs the real root resolver. A separate `PROFILE` per Bolt variant adds profiling overhead. Reusing parameterized query text does not establish plan-cache reuse.

| Revision | Order | GraphQL median ms (range) | Bolt median ms | PROFILE ms | Reported DB hits | Reported page cache hits / misses |
| --- | --- | --- | --- | --- | --- | --- |
| `9724cfd3f88c1ca630f3f21d232f50a8fcb6c295` (base) | Name | 126.51 (122.06 to 215.41) | 17.51 | 179.48 | 36,409 | 6,249 / 0 |
| Base | UUID | 124.42 (113.57 to 211.06) | 12.14 | 38.34 | 5,638 | 1,489 / 0 |
| Base | Projected | Not run | 11.79 | 42.52 | 6,662 | 1,489 / 0 |
| `6744bdaf28465f17dd005d04f2760e6479aee74f` (prerequisite merged) | Name | 77.28 (70.35 to 95.15) | 14.08 | 154.18 | 35,387 | 5,769 / 0 |
| Prerequisite merged | UUID | 78.22 (68.31 to 150.68) | 9.27 | 28.42 | 4,104 | 1,281 / 0 |
| Prerequisite merged | Projected | Not run | 9.57 | 29.14 | 4,616 | 1,281 / 0 |

Canonical name election uses correlated `Apply`, `Optional`, expansions, `Sort`, and `EagerAggregation`. All variants use `Top` for the final sort. The base range seeks serve relationship visibility; with the prerequisite merged, membership starts at a kind label scan. The probe adds no name index. Counter totals include only reported operator counters. These independent runs do not isolate the effect of the prerequisite or demonstrate a GraphQL bottleneck.

A future projection would need to update its keys atomically with canonical name writes, keep fork and historical keys in sync on merge or rebase, and fall back to canonical name election on rollback or drift.

Run the [probe](../../../backend/tests/component/graphql/ordering/name_order_probe.py) from the repository root with disposable local Testcontainers, never a shared database:
`INFRAHUB_USE_TEST_CONTAINERS=true uv run pytest -q -s backend/tests/component/graphql/ordering/name_order_probe.py --tb=short`.
