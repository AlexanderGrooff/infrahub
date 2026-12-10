# ruff: noqa: ANN401, INP001, PLR2004, RUF029, S101
"""Opt-in synthetic measurement; place beside the GraphQL query component tests."""

import json
from collections import defaultdict
from time import perf_counter
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from neo4j import Record
from neo4j.graph import Entity
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from infrahub.auth.session import AccountSession
from infrahub.auth.types import AuthType
from infrahub.core.branch import Branch
from infrahub.core.constants import MetadataOptions
from infrahub.core.initialization import create_branch
from infrahub.core.node import Node
from infrahub.core.query import RenderedQuery
from infrahub.core.query.relationship import RelationshipGetPeerQuery
from infrahub.core.relationship import Relationship
from infrahub.core.schema.schema_branch import SchemaBranch
from infrahub.core.timestamp import Timestamp
from infrahub.database import InfrahubDatabase
from infrahub.exceptions import PermissionDeniedError
from infrahub.graphql.api.endpoints import router


def grouped(text: str) -> tuple[str, list[str]]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("MATCH (source_node:Node)"))
    match, where = lines[start : start + 2]
    assert where == "WHERE source_node.uuid IN $source_ids"
    lines[start : start + 2] = [
        "MATCH (source_node:Node)",
        where,
        "WITH DISTINCT source_node",
        match.replace("(source_node:Node)", "(source_node)", 1),
    ]
    projection = next(i for i, line in enumerate(lines) if line.startswith("RETURN rl,peer,rels,source_node"))
    fields = lines[projection].removeprefix("RETURN ").split(",")
    peers = ", ".join(field for field in fields if field != "source_node")
    lines[projection] = "WITH *"
    lines.append(f"RETURN source_node, collect([{peers}]) AS peer_rows")
    return "\n".join(lines), fields


def normalize(value: Any) -> Any:
    if isinstance(value, Entity):
        return type(value).__name__, value.element_id, dict(value)
    if isinstance(value, (list, tuple)):
        return tuple(map(normalize, value))
    return value


def by_parent(rows: list[Record], ids: list[str]) -> dict[str, list[tuple[Any, ...]]]:
    result: dict[str, list[tuple[Any, ...]]] = {parent: [] for parent in ids}
    for row in rows:
        result[row["source_node"]["uuid"]].append(normalize(row))
    return result


def unpack(rows: list[Record], fields: list[str]) -> list[Record]:
    return [
        Record(zip(fields, [*values[:3], group["source_node"], *values[3:]], strict=True))
        for group in rows
        for values in group["peer_rows"]
    ]


def operators(plan: dict[str, Any]) -> list[tuple[str, str, int]]:
    return [(plan["operatorType"], plan["args"].get("Details", ""), plan["dbHits"])] + [
        item for child in plan.get("children", ()) for item in operators(child)
    ]


async def profile(db: InfrahubDatabase, query: RenderedQuery, text: str) -> dict[str, Any]:
    result = await db.run_query("PROFILE\n" + text, query.params, timeout_seconds=30)
    summary = await result.consume()
    assert summary.profile is not None
    ops = operators(summary.profile)
    return {"hits": sum(hits for _, _, hits in ops), "index": [item for item in ops if "Index" in item[0]]}


async def test_grouped_peer_probe(  # noqa: PLR0913, PLR0914, PLR0915, PLR0917
    db: InfrahubDatabase,
    default_branch: Branch,
    car_person_schema: SchemaBranch,
    default_permission_backend: None,  # noqa: ARG001
    create_test_admin: Node,
    session_first_account: AccountSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def create(kind: str, **data: Any) -> str:
        node = await Node.init(db=db, schema=car_person_schema.get_node(name=kind), branch=default_branch)
        await node.new(db=db, **data)
        await node.save(db=db)
        return node.id

    parents = [await create("TestPerson", name=f"Person {i}") for i in range(32)]
    cars = [
        await create("TestCar", name=f"Car {i:03}", owner=parents[i % 31], driver=parents[(i + 1) % 31])
        for i in range(31 * 12)
    ]
    at = Timestamp()
    feature = await create_branch(db=db, branch_name="peer-probe")
    before = Timestamp()
    moved = await Node.init(db=db, schema=car_person_schema.get_node(name="TestCar"), branch=feature)
    await moved.new(db=db, name="Branch car", owner=parents[-1])
    await moved.save(db=db)
    after = Timestamp()

    for label, branch, timestamp, kind, relationship, ids, page in [
        ("inbound", default_branch, at, "TestPerson", "cars", [*parents, parents[0]], None),
        ("outbound", default_branch, at, "TestCar", "owner", cars[:24], None),
        ("bidirectional", default_branch, at, "TestPerson", "cars_driven", parents, None),
        ("page", default_branch, at, "TestPerson", "cars", parents, 4),
        ("branch-before", feature, before, "TestPerson", "cars", parents, None),
        ("branch-after", feature, after, "TestPerson", "cars", parents, None),
    ]:
        peer = await RelationshipGetPeerQuery.init(
            db=db,
            branch=branch,
            at=timestamp,
            source_ids=ids,
            source_kind=kind,
            schema=car_person_schema.get_node(name=kind).get_relationship(relationship),
            rel=Relationship,
            include_metadata=MetadataOptions.CREATED_AT | MetadataOptions.UPDATED_AT,
            offset=2 if page else None,
            limit=page,
        )
        canonical = peer.render()
        text, fields = grouped(canonical.text)
        async with db.start_session(read_only=True) as session:
            flat = await session.execute_query(canonical.text, canonical.params)
            buckets = await session.execute_query(text, canonical.params)
            packed = unpack(buckets, fields)
            match = by_parent(flat, ids) == by_parent(packed, ids)
            print(
                json.dumps(
                    {
                        "case": label,
                        "matched_per_parent": match,
                        "flat_order_matched": normalize(flat) == normalize(packed),
                        "canonical_rows": len(flat),
                        "grouped_records": len(buckets),
                        "unpacked_rows": len(packed),
                    }
                )
            )
            assert flat
            if label == "inbound":
                assert len(flat) == len(cars)
                assert not by_parent(flat, ids)[parents[-1]]
                print(
                    json.dumps(
                        {
                            "canonical": await profile(session, canonical, canonical.text),
                            "grouped": await profile(session, canonical, text),
                        }
                    )
                )
            if label == "branch-before":
                assert not by_parent(flat, ids)[parents[-1]]
            if label == "branch-after":
                assert len(by_parent(flat, ids)[parents[-1]]) == 1

    original = InfrahubDatabase.execute_query
    timings: list[float] = []

    async def execute(
        self: InfrahubDatabase, query: str, params: dict | None = None, name: str = "undefined", **kwargs: Any
    ) -> list[Record]:
        if name != RelationshipGetPeerQuery.name:
            return await original(self, query, params, name, **kwargs)
        start = perf_counter()
        if use_grouped:
            text, fields = grouped(query)
            rows = unpack(await original(self, text, params, name, **kwargs), fields)
        else:
            rows = await original(self, query, params, name, **kwargs)
        timings.append((perf_counter() - start) * 1000)
        return rows

    monkeypatch.setattr(InfrahubDatabase, "execute_query", execute)

    async def denied(_request: Request, error: PermissionDeniedError) -> JSONResponse:
        return JSONResponse({"errors": [error.message]}, status_code=403)

    app = Starlette(routes=router.routes, exception_handlers={PermissionDeniedError: denied})
    app.state.db = db
    app.state.service = None

    async def authenticate(db: InfrahubDatabase, connection: Request) -> AccountSession:  # noqa: ARG001
        return active_account

    monkeypatch.setattr("infrahub.graphql.app.authenticate_connection", authenticate)
    admin = AccountSession(account_id=create_test_admin.id, auth_type=AuthType.API)
    for label, branch, timestamp, account, page in [
        ("nested", default_branch, at, admin, ""),
        ("nested-page", default_branch, at, admin, "(offset: 2, limit: 4)"),
        ("restricted-session", default_branch, at, session_first_account, ""),
        ("branch-before", feature, before, admin, ""),
        ("branch-after", feature, after, admin, ""),
    ]:
        active_account = account
        request = (
            "{TestPerson {edges {node {id cars"
            + page
            + " {edges {node {id name {value}} relationship_metadata {created_at updated_at}}}}}}}"
        )
        samples: dict[bool, list[list[float]]] = defaultdict(list)
        expected = None
        same = True
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://probe") as client:
            for i, use_grouped in enumerate((False, True, True, False, False, True, True, False, False, True)):
                timings.clear()
                start = perf_counter()
                response = await client.post(
                    f"/graphql/{branch.name}", params={"at": timestamp.to_string()}, json={"query": request}
                )
                elapsed = (perf_counter() - start) * 1000
                if label == "restricted-session":
                    assert response.status_code == 403, response.text
                    assert not timings, response.text
                else:
                    assert response.status_code == 200, response.text
                    assert "errors" not in response.json(), response.text
                    assert timings
                if expected is None:
                    expected = response.json()
                same = same and expected == response.json()
                if i >= 2:
                    samples[use_grouped].append([elapsed, sum(timings), len(timings)])
        print(json.dumps({"request": label, "same": same, "canonical_ms": samples[False], "grouped_ms": samples[True]}))
        assert same
