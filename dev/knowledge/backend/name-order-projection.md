# Name-order projection

Do not replace canonical name ordering with one current-main key per node. The synthetic projection
kept the same members and current-main order, but changed the order and four of seven sampled pages
in both history and on a fork. It ignores historical and fork renames, and fork-only nodes have no
projected key. Canonical ascending name order breaks ties by UUID and uses a text sentinel for unset
names, not Neo4j null. UUID and creation time are not substitutes for name ordering.

With fresh local Neo4j and refreshed statistics, Bolt `PROFILE` reported about 6.5 times as many DB
hits for canonical name ordering as for the UUID control on the base and 8.6 times as many with the
prerequisite merged. The projected Bolt median was close to the UUID control on both revisions.
Name and UUID samples overlapped in the in-process GraphQL resolver; the projection was not timed
in GraphQL. No name index was tested, and these runs do not establish a GraphQL bottleneck.

Canonical name election adds correlated `Apply`, `Optional`, expansions, `Sort`, and
`EagerAggregation`. All variants use `Top` for final ordering. Base range seeks serve relationship
visibility; membership starts at a kind label scan with the prerequisite merged. `PROFILE` adds
overhead, and repeating parameterized queries does not establish plan-cache reuse.

A future projection would need atomic updates with canonical writes, branch- and time-correct keys
on merge or rebase, and a fallback to canonical name election on rollback or drift.

Run the [probe](../../../backend/tests/component/graphql/ordering/name_order_probe.py) from the
repository root with disposable local Neo4j Testcontainers, never a shared database:

```bash
INFRAHUB_USE_TEST_CONTAINERS=true uv run pytest -q -s backend/tests/component/graphql/ordering/name_order_probe.py --tb=short
```
