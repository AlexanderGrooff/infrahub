from __future__ import annotations

import json
from statistics import median
from time import perf_counter
from typing import TYPE_CHECKING, Any

import pytest

from infrahub.core.constants import NULL_VALUE
from infrahub.core.initialization import create_branch
from infrahub.core.manager import NodeManager
from infrahub.core.node import Node
from infrahub.core.order import OrderModel
from infrahub.core.query.node import NodeGetListQuery
from infrahub.core.registry import registry
from infrahub.core.schema import SchemaRoot
from infrahub.core.timestamp import Timestamp
from infrahub.database.validation import verify_graph
from tests.helpers.constants import INFRAHUB_USE_TEST_CONTAINERS
from tests.helpers.graphql import graphql_query
from tests.helpers.planner_statistics import refresh_planner_statistics

if TYPE_CHECKING:
    from infrahub.core.branch import Branch
    from infrahub.core.query import RenderedQuery
    from infrahub.core.schema.schema_branch import SchemaBranch
    from infrahub.database import InfrahubDatabase

if not INFRAHUB_USE_TEST_CONTAINERS:
    raise pytest.UsageError(
        "Name-order probe requires disposable Testcontainers; set INFRAHUB_USE_TEST_CONTAINERS=true"
    )

KIND = "BenchmarkNameSort"
ROWS = 512
PAGE = 7
ROUNDS = 9
ORDER = {"by": [{"field": "name__value", "direction": "ASC"}]}
CONTROL = {"disable": True}
GRAPHQL = """
query ($order: OrderInput!, $limit: Int!, $offset: Int!) {
  BenchmarkNameSort(order: $order, limit: $limit, offset: $offset) {
    edges { node { id name { value } } }
  }
}
"""


async def read_graphql(
    db: InfrahubDatabase, branch: Branch, at: Timestamp, order: dict[str, Any], limit: int, offset: int
) -> list[tuple[str, str | None]]:
    result = await graphql_query(
        query=GRAPHQL, db=db, branch=branch, at=at, variables={"order": order, "limit": limit, "offset": offset}
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return [(edge["node"]["id"], (edge["node"]["name"] or {}).get("value")) for edge in result.data[KIND]["edges"]]


def expected_ids(names: dict[str, str | None]) -> list[str]:
    return sorted(names, key=lambda uuid: (stored_name(names[uuid]), uuid))


def stored_name(name: str | None) -> str:
    return NULL_VALUE if name is None else name


def projected(query: NodeGetListQuery) -> NodeGetListQuery:
    # Keep the canonical membership and pagination; replace only name election.
    lines = query.query_lines
    match = next(i for i, line in enumerate(lines) if line.startswith("OPTIONAL MATCH path = "))
    end = lines.index("}", match)
    assert lines[match - 1] == "CALL (n) {"
    assert query.order_by is not None
    assert len(query.order_by) == 2
    assert query.order_by[1] == "n.uuid"
    name_alias = query.order_by[0].split()[0]
    lines[match - 1 : end + 2] = [f"WITH n, rb, n.benchmark_name AS {name_alias}"]
    return query


async def list_query(
    db: InfrahubDatabase, branch: Branch, at: Timestamp, order: dict[str, Any] = ORDER
) -> NodeGetListQuery:
    return await NodeGetListQuery.init(
        db=db, branch=branch, at=at, schema=db.schema.get_node_schema(KIND, branch=branch), order=OrderModel(**order)
    )


async def read_db(
    db: InfrahubDatabase, query: RenderedQuery, profile: bool = False
) -> tuple[list[str], dict[str, Any] | None, float]:
    started = perf_counter()
    async with db.start_session(read_only=True) as connection:
        session = await connection.session()
        result = await session.run(("PROFILE\n" if profile else "") + query.text, query.params)
        ids = [record["n.uuid"] async for record in result]
        summary = await result.consume()
    return ids, summary.profile, (perf_counter() - started) * 1_000


def plan_rows(operator: dict[str, Any]) -> list[dict[str, Any]]:
    row = {
        field: operator.get(field) for field in ("operatorType", "rows", "dbHits", "pageCacheHits", "pageCacheMisses")
    }
    return [row, *(child_row for child in operator.get("children", []) for child_row in plan_rows(child))]


async def test_name_order_probe(
    db: InfrahubDatabase, default_branch: Branch, register_core_models_schema: SchemaBranch
) -> None:
    registry.schema.register_schema(
        schema=SchemaRoot(
            nodes=[
                {
                    "namespace": "Benchmark",
                    "name": "NameSort",
                    "attributes": [{"name": "name", "kind": "Text", "optional": True}],
                }
            ]
        ),
        branch=default_branch.name,
    )
    names: dict[str, str | None] = {}
    for i in range(ROWS):
        node = await Node.init(db=db, schema=KIND, branch=default_branch)
        name = None if i % 11 == 0 else f"name-{i % 23:02}"
        await node.new(db=db, name=name)
        await node.save(db=db)
        names[node.id] = name

    before = Timestamp()
    fork = await create_branch(db=db, branch_name="name-sort-fork")
    renamed, deleted = [uuid for uuid in expected_ids(names) if names[uuid] is not None][:2]
    for branch, name in [(default_branch, "zz-main"), (fork, "ab-fork-rename")]:
        node = await NodeManager.get_one(db=db, branch=branch, id=renamed)
        assert node is not None
        node.name.value = name
        await node.save(db=db)
    node = await NodeManager.get_one(db=db, branch=fork, id=deleted)
    assert node is not None
    await node.delete(db=db)
    added = await Node.init(db=db, branch=fork, schema=KIND)
    await added.new(db=db, name="aa-fork-only")
    await added.save(db=db)
    head = Timestamp()
    await verify_graph(db=db, kinds=[KIND])
    main_names = names | {renamed: "zz-main"}
    fork_names = names | {renamed: "ab-fork-rename", added.id: "aa-fork-only"}
    del fork_names[deleted]

    # Deliberately model a single current-main value per node, with no added index.
    await db.execute_query(
        query="UNWIND $rows AS row MATCH (n:Node:BenchmarkNameSort {uuid: row.id}) SET n.benchmark_name = row.name",
        params={"rows": [{"id": uuid, "name": stored_name(name)} for uuid, name in main_names.items()]},
        name="set_fixture_name_projection",
    )
    await refresh_planner_statistics(db=db)

    for label, branch, at, visible in (
        ("main", default_branch, head, main_names),
        ("history", default_branch, before, names),
        ("fork", fork, head, fork_names),
    ):
        ids = expected_ids(visible)
        canonical = await list_query(db, branch, at)
        proposal = projected(await list_query(db, branch, at))
        full, _, _ = await read_db(db, canonical.render())
        assert full == ids, (
            label,
            [(uuid, visible.get(uuid)) for uuid in full[:12]],
            [(uuid, visible[uuid]) for uuid in ids[:12]],
            canonical.render(),
        )
        null_end = sum(name is None for name in visible.values())
        matches = []
        for offset in sorted({0, PAGE, null_end - 2, null_end, null_end + PAGE, len(ids) - 2, len(ids)}):
            page = ids[offset : offset + PAGE]
            assert await read_graphql(db, branch, at, ORDER, PAGE, offset) == [(uuid, visible[uuid]) for uuid in page]
            assert (await read_db(db, canonical.render(limit=PAGE, offset=offset)))[0] == page
            alternative, _, _ = await read_db(db, proposal.render(limit=PAGE, offset=offset))
            matches.append((offset, alternative == page))
        candidate_ids, _, _ = await read_db(db, proposal.render())
        assert sorted(candidate_ids) == sorted(ids)
        assert (candidate_ids == ids) == (label == "main")
        assert all(same for _, same in matches) == (label == "main")
        print("PARITY", label, json.dumps(matches), flush=True)

    size = ROWS
    variants = {
        "name": (await list_query(db, default_branch, head)).render(limit=size, offset=0),
        "uuid-control": (await list_query(db, default_branch, head, CONTROL)).render(limit=size, offset=0),
        "projected-main": projected(await list_query(db, default_branch, head)).render(limit=size, offset=0),
    }
    assert list(main_names) != expected_ids(main_names) != sorted(main_names)
    gql_orders = {"name": ORDER, "uuid-control": CONTROL}
    db_samples: dict[str, list[float]] = {key: [] for key in variants}
    gql_samples: dict[str, list[float]] = {key: [] for key in gql_orders}
    for i in range(ROUNDS + 1):
        for keys, samples in ((list(variants), db_samples), (list(gql_orders), gql_samples)):
            for key in keys[i % len(keys) :] + keys[: i % len(keys)]:
                order_ids = sorted(main_names) if key == "uuid-control" else expected_ids(main_names)
                if samples is db_samples:
                    ids, _, elapsed = await read_db(db, variants[key])
                else:
                    started = perf_counter()
                    rows = await read_graphql(db, default_branch, head, gql_orders[key], size, 0)
                    elapsed = (perf_counter() - started) * 1_000
                    ids = [uuid for uuid, _ in rows]
                    assert rows == [(uuid, main_names[uuid]) for uuid in order_ids]
                assert ids == order_ids
                if i:
                    samples[key].append(elapsed)
    for label, samples in (("GRAPHQL", gql_samples), ("BOLT", db_samples)):
        for key, times in samples.items():
            print(label, key, json.dumps({"median_ms": median(times), "samples_ms": times}), flush=True)
    for key, query in variants.items():
        ids, profile, elapsed = await read_db(db, query, profile=True)
        assert len(ids) == size
        assert profile
        print("PROFILE", key, json.dumps({"ms": elapsed, "operators": plan_rows(profile)}), flush=True)
