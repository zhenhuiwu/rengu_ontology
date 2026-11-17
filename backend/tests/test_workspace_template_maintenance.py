"""Workspace/template maintenance through normal HTTP routes in an isolated test DB."""

import pytest
from sqlalchemy import select, update

from app.modules.admin.models import AuditLog, SysUser, UserStatus
from app.modules.ontology.models import OntologyMember
from app.modules.qa.models import CardViz, QaTemplate, QaTemplateCard
from tests.function_access_support import grant_fixture_roles

BASE = "/api/ontology/v1"
QA = "/api/qa/v1"
OWNER = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}
OTHER = {"X-Demo-As": "MAINT-OTHER", "X-Ontology-Id": "1"}


@pytest.fixture
async def maintenance(users, client):
    users.add(SysUser(code="MAINT-OTHER", name="Other maintainer", status=UserStatus.active))
    await users.flush()
    await grant_fixture_roles(users, {"U010001": "R-01", "MAINT-OTHER": "R-01"})
    await users.execute(
        update(OntologyMember)
        .where(OntologyMember.user_id.in_(select(SysUser.id).where(SysUser.code == "MAINT-OTHER")))
        .values(role="editor")
    )
    row = QaTemplate(
        code="MAINT-TPL",
        name="Maintenance template",
        scene="Inspection",
        provider="owner",
        official=False,
        created_by="U010001",
        cards=[
            QaTemplateCard(
                card_key=key,
                sort_order=index,
                title=key,
                viz=CardViz.table,
                sem_plan={"preserved": key},
                result_cache={},
            )
            for index, key in enumerate(("C1", "C2"))
        ],
    )
    users.add(row)
    await users.flush()
    return users, client


async def test_workspace_update_version_owner_and_immutable_code(maintenance):
    session, client = maintenance
    created = await client.post(
        BASE + "/workspaces", headers=OWNER, json={"code": "maintenance-space", "name": "Before"}
    )
    assert created.status_code == 201, created.text
    row = created.json()
    path = BASE + f"/workspaces/{row['id']}"
    body = {
        "name": " After ",
        "description": "Updated description",
        "domain": "Data quality",
        "lockVersion": row["lockVersion"],
    }
    assert (await client.put(path, headers=OTHER, json=body)).status_code == 403
    assert (await client.put(path, headers=OWNER, json={**body, "code": "other"})).status_code == 422
    assert (await client.put(path, headers=OWNER, json={**body, "name": "  "})).status_code == 422
    changed = await client.put(path, headers=OWNER, json=body)
    assert changed.status_code == 200, changed.text
    assert changed.json()["name"] == "After" and changed.json()["code"] == row["code"]
    assert changed.json()["lockVersion"] > row["lockVersion"]
    entry = await session.scalar(select(AuditLog).where(AuditLog.action == "编辑本体资料"))
    assert entry and entry.created_by == "U010001" and str(row["id"]) in entry.target
    assert (await client.put(path, headers=OWNER, json=body)).status_code == 409


async def test_template_edit_delete_authorization_and_card_contract(maintenance):
    session, client = maintenance
    path = QA + "/templates/MAINT-TPL"
    original = (await client.get(path, headers=OWNER)).json()
    assert original["canManage"] is True
    assert (await client.get(path, headers=OTHER)).json()["canManage"] is False
    body = {
        "name": original["name"],
        "scene": original["scene"],
        "desc": original["desc"],
        "lockVersion": original["lockVersion"],
        "cards": [{"key": "C2", "title": "Second first"}, {"key": "C1", "title": "First second"}],
    }
    assert (await client.put(path, headers=OTHER, json=body)).status_code == 403
    assert (
        await client.delete(path, headers=OTHER, params={"lockVersion": body["lockVersion"]})
    ).status_code == 403
    assert (
        await client.put(path, headers=OWNER, json={**body, "cards": [{"key": "MISSING", "title": "x"}]})
    ).status_code == 404
    changed = await client.put(path, headers=OWNER, json=body)
    assert changed.status_code == 200, changed.text
    assert changed.json()["lockVersion"] > body["lockVersion"]
    assert [card["key"] for card in changed.json()["cards"]] == ["C2", "C1"]
    stored = await session.scalar(
        select(QaTemplateCard)
        .join(QaTemplate)
        .where(QaTemplate.code == "MAINT-TPL", QaTemplateCard.card_key == "C2")
    )
    assert stored.sem_plan == {"preserved": "C2"}
    assert await session.scalar(select(AuditLog).where(
        AuditLog.action == "编辑页面模板", AuditLog.target == "MAINT-TPL"
    )) is not None
    assert (await client.put(path, headers=OWNER, json=body)).status_code == 409
    assert (
        await client.delete(path, headers=OWNER, params={"lockVersion": body["lockVersion"]})
    ).status_code == 409
    removed = await client.delete(path, headers=OWNER, params={"lockVersion": changed.json()["lockVersion"]})
    assert removed.status_code == 204, removed.text
    assert (await client.get(path, headers=OWNER)).status_code == 404
    assert await session.scalar(select(AuditLog).where(
        AuditLog.action == "删除页面模板", AuditLog.target == "MAINT-TPL"
    )) is not None


@pytest.mark.parametrize("template_id", ["%00", "X" * 65])
async def test_template_invalid_identifier_is_rejected_before_database_access(maintenance, template_id):
    _, client = maintenance
    response = await client.delete(QA + "/templates/" + template_id, headers=OWNER, params={"lockVersion": 1})
    assert response.status_code == 422, response.text
