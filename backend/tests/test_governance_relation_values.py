"""Unexecuted regressions for target-row visibility in relation permission candidates."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import Column, Integer, MetaData, String, Table
from sqlalchemy.sql.elements import False_

from app.common.auth import CurrentUser
from app.common.row_filter import DENY_ALL, LinkPath, apply_row_filter
from app.modules.governance import query_guard, relation_scopes
from app.modules.static.lineage import identity


async def test_candidate_values_filter_root_and_each_target_alias(monkeypatch):
    metadata = MetaData()
    root = Table("root", metadata, Column("id", Integer), Column("team_id", Integer), Column("ontology_id", Integer))
    team = Table("team", metadata, Column("id", Integer), Column("name", String), Column("ontology_id", Integer))
    link = LinkPath("team_link", root.c.team_id, team, team.c.id, {"name": team.c.name},
                    ontology_id=7, target_object="Team")
    mappings = {
        "Root": SimpleNamespace(object_type="Root", table=root, columns=dict(root.c.items()), links={"team_link": link}),
        "Team": SimpleNamespace(object_type="Team", table=team, columns=dict(team.c.items()), links={}),
    }
    monkeypatch.setattr(relation_scopes, "source_mapping", AsyncMock(side_effect=lambda _, code: mappings[code]))
    properties = {
        ("Root", "team_id"): {identity("property", "Root", "teamId")},
        ("Team", "id"): {identity("property", "Team", "id")},
    }
    monkeypatch.setattr(query_guard, "property_resources", AsyncMock(return_value=properties))
    enforce = AsyncMock()
    monkeypatch.setattr(relation_scopes, "enforce", enforce)
    filtered = []

    async def apply(statement, user, code, columns, links):
        filtered.append((code, columns))
        return await apply_row_filter(statement, user, code, columns, links)

    monkeypatch.setattr(relation_scopes, "apply_row_filter", apply)
    session = SimpleNamespace(scalars=AsyncMock(return_value=[]))
    user = CurrentUser(id="U-one", name="reader", ontology_id=7, row_filters={"Root": None, "Team": DENY_ALL})
    assert await relation_scopes.values(session, user, "Root", "team_link.name") == []
    assert [code for code, _ in filtered] == ["Root", "Team"]
    assert filtered[1][1]["id"].table.name == "scope_h0"
    resources = enforce.await_args.args[2]
    assert properties[("Root", "team_id")] | properties[("Team", "id")] <= resources
    assert identity("property", "Team", "name") in resources
    assert enforce.await_args.args[3] == "filter" and enforce.await_args.kwargs["unmasked"]
    statement = session.scalars.await_args.args[0]
    assert any(isinstance(clause, False_) for clause in statement._where_criteria)
