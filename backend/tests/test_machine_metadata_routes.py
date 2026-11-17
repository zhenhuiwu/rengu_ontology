"""Read-only machine metadata discovery; isolated test DB, no business reads or execution."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core import clock
from app.modules.admin.models import SysRole, SysUser
from app.modules.functions.models import FnVersion, Function
from app.modules.ontology.models import OntologyWorkspace
from app.modules.static.models import (
    Cardinality,
    ConflictStrategy,
    DefStatus,
    Lifecycle,
    LinkType,
    ObjectStatus,
    ObjectType,
    Property,
)
from app.modules.versioning.models import OntologyRelease
from tests.function_access_support import grant_fixture_roles

BASE = "/api/ontology/v1"
OWNER = {"X-Demo-As": "U010001", "X-Ontology-Id": "1"}


def test_current_metadata_declares_scope_and_definition_metadata_map_is_get_only():
    from app.modules.admin.api_keys import route_api_scopes, token_page
    from app.modules.ontology.router import router as workspaces
    from app.modules.versioning.router import router as releases

    routes = {route.path: route for router in (workspaces, releases) for route in router.routes}
    for path in ("/workspaces/current", "/releases/current"):
        assert "meta:read" in route_api_scopes(routes[path])
    for path, page in (
        ("/link-types", "link-types"),
        ("/link-types/{id}", "link-types"),
        ("/functions", "functions"),
        ("/functions/{code}", "functions"),
        ("/functions/{code}/versions", "functions"),
    ):
        assert token_page("GET", BASE + path) == page
        assert token_page("POST", BASE + path) is None


@pytest.fixture
async def metadata(users):
    await grant_fixture_roles(users, {"U010001": "R-01"})
    for code in ("MetaA", "MetaB"):
        obj = ObjectType(
            code=code,
            api_name=code,
            display_name=code,
            obj_group="test",
            status=ObjectStatus.published,
            owner="U010001",
            pk_property="key",
            conflict_strategy=ConflictStrategy.latest_source_ts,
            lifecycle=Lifecycle.active,
        )
        obj.properties = [
            Property(
                api_name=field,
                display_name=field,
                data_type="string",
                prop_group="test",
                source_column=field,
                is_pk=field == "key",
                visibility="hidden" if field == "hidden" else "normal",
            )
            for field in ("key", "hidden")
        ]
        users.add(obj)
    for code, field in (("MetaLink", "key"), ("HiddenLink", "hidden")):
        users.add(
            LinkType(
                code=code,
                api_name=code,
                display_name=code,
                from_code="MetaA",
                to_code="MetaB",
                cardinality=Cardinality.one_to_many,
                key_expr=f"MetaA.{field}=MetaB.key",
                from_prop=field,
                to_prop="key",
                join_sql=f"MetaA.{field}=MetaB.key",
                reverse_name="reverse",
                nullable=True,
                description="definition",
                status=DefStatus.published,
                owner="U010001",
                usage=[{"private": "PRIVATE_RUNTIME_MARKER"}],
                history=[{"private": "PRIVATE_HISTORY_MARKER"}],
            )
        )
    owner = await users.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
    users.add(
        OntologyRelease(
            ver="v2026.11.1",
            scope="working",
            published_by_id=owner,
            published_at=clock.now(),
            snapshot={"private": "PRIVATE_RELEASE_SNAPSHOT_MARKER"},
            snapshot_sha256="0" * 64,
        )
    )
    function = Function(
        code="MetaFn",
        name="meta_fn",
        title="Metadata function",
        runtime="Python",
        status="published",
        owner_id=owner,
        timeout_s=1,
        description="pure definition",
        code_text="def meta_fn(value: int) -> int:\n    return value",
        sample_in={"private": "PRIVATE_SAMPLE_MARKER"},
        sample_out="PRIVATE_SAMPLE_MARKER",
    )
    users.add(function)
    await users.flush()
    users.add(
        FnVersion(
            function_id=function.id,
            ver="v1.0.0",
            at=clock.now(),
            author_id=owner,
            note="definition",
            snapshot={"name": function.name, "code": function.code_text, "timeoutS": 1},
        )
    )
    await users.flush()
    other = OntologyWorkspace(code="metadata-other", name="Other metadata workspace")
    users.add(other)
    await users.flush()
    return SimpleNamespace(session=users, other_id=other.id)


async def key(client, *, scopes=None, **extra):
    response = await client.post(
        "/api/admin/v1/api-keys",
        headers=OWNER,
        json={
            "name": "meta-" + uuid4().hex[:12],
            "env": "测试",
            "scopes": scopes or ["meta:read"],
            "binding": {"kind": "用户", "userId": "U010001"},
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['secret']}", "X-Ontology-Id": "1"}


async def test_meta_key_reads_current_workspace_and_release_without_management(client, metadata):
    auth = await key(client)
    workspace = await client.get(f"{BASE}/workspaces/current", headers=auth)
    assert workspace.status_code == 200, workspace.text
    assert workspace.json()["id"] == 1 and "workersPaused" in workspace.json()
    release = await client.get(f"{BASE}/releases/current", headers=auth)
    assert release.status_code == 200 and "lockVersion" in release.json(), release.text
    assert release.json()["current"] == "v2026.11.1" and release.json()["formalCurrent"] is None
    assert "PRIVATE_" not in release.text
    for method, path in (
        ("GET", "/workspaces"),
        ("GET", "/releases"),
        ("GET", "/releases/v1/snapshot"),
        ("POST", "/workspaces/1:resume-workers"),
    ):
        result = await client.request(method, BASE + path, headers=auth)
        assert result.status_code == 403, (path, result.text)
    foreign = await client.get(
        f"{BASE}/workspaces/current", headers={**auth, "X-Ontology-Id": str(metadata.other_id)}
    )
    assert foreign.status_code == 403
    no_meta = await key(client, scopes=["objects:read"])
    for path in ("/workspaces/current", "/releases/current", "/link-types", "/functions"):
        assert (await client.get(BASE + path, headers=no_meta)).status_code == 403
    assert (await client.get(f"{BASE}/workspaces/current?previewAs=U010001", headers=auth)).status_code == 403


async def test_meta_relationship_reads_hide_runtime_and_hidden_endpoint_fields(client, metadata):
    auth = await key(client)
    listing = await client.get(f"{BASE}/link-types", headers=auth)
    assert listing.status_code == 200, listing.text
    assert [row["id"] for row in listing.json()["items"]] == ["MetaLink"]
    assert listing.json()["total"] == 1
    detail = await client.get(f"{BASE}/link-types/MetaLink", headers=auth)
    assert detail.status_code == 200 and detail.json()["fromProp"] == "key", detail.text
    assert not ({"quality", "usage", "history", "join", "key", "via"} & detail.json().keys())
    assert "PRIVATE_" not in listing.text and "PRIVATE_" not in detail.text
    hidden = await client.get(f"{BASE}/link-types/HiddenLink", headers=auth)
    assert hidden.status_code == 404
    for suffix in ("quality", "usage", "history"):
        assert (await client.get(f"{BASE}/link-types/MetaLink/{suffix}", headers=auth)).status_code == 403


async def test_function_metadata_inventory_is_sanitized_and_allowlists_still_deny_execution(client, metadata):
    auth = await key(client, scopes=["meta:read", "functions:invoke"], functionTypes=[])
    listing = await client.get(f"{BASE}/functions", headers=auth)
    assert listing.status_code == 200 and listing.json()["items"][0]["id"] == "MetaFn", listing.text
    assert "PRIVATE_" not in listing.text
    assert "def meta_fn" not in listing.text
    for path in ("/functions/MetaFn", "/functions/MetaFn/versions"):
        assert (await client.get(BASE + path, headers=auth)).status_code == 403
    execution = await client.post(
        f"{BASE}/machine/functions/MetaFn:invoke", headers=auth, json={"input": {"value": 1}}
    )
    assert execution.status_code == 403
    allowed = await key(client, scopes=["meta:read", "functions:invoke"], functionTypes=["MetaFn"])
    detail = await client.get(f"{BASE}/functions/MetaFn", headers=allowed)
    assert detail.status_code == 200 and detail.json()["version"] == "v1.0.0", detail.text
    assert not (
        {"code", "sampleIn", "sampleOut", "pending", "remote", "avgMs", "calls7d", "usedBy"}
        & detail.json().keys()
    )
    versions = await client.get(f"{BASE}/functions/MetaFn/versions", headers=allowed)
    assert versions.status_code == 200 and versions.json()["items"][0]["ver"] == "v1.0.0", versions.text


async def test_metadata_key_keeps_current_page_permissions_and_function_scope(client, metadata):
    auth = await key(client)
    assert (await client.get(f"{BASE}/functions", headers=auth)).status_code == 200
    execution = await client.post(
        f"{BASE}/machine/functions/MetaFn:invoke", headers=auth, json={"input": {"value": 1}}
    )
    assert execution.status_code == 403
    role = await metadata.session.scalar(select(SysRole).where(SysRole.code == "R-01"))
    role.func = {**role.func, "link-types": "none", "functions": "none"}
    await metadata.session.flush()
    for path in ("/link-types", "/functions"):
        result = await client.get(BASE + path, headers=auth)
        assert result.status_code == 403, result.text


async def test_relationship_metadata_respects_actual_property_purpose_policy(client, metadata):
    from app.modules.governance.models import GovernancePolicy
    from app.modules.static.lineage import identity

    auth = await key(client)
    metadata.session.add(
        GovernancePolicy(
            definition={
                "purposes": [{"code": "private", "name": "Private metadata"}],
                "resources": [
                    {
                        "resource": identity("property", "MetaA", "key"),
                        "purposes": ["private"],
                        "dependencies_complete": True,
                        "reason": "isolated metadata test",
                    }
                ],
            }
        )
    )
    await metadata.session.flush()
    listing = await client.get(f"{BASE}/link-types", headers=auth)
    assert listing.status_code == 200 and listing.json()["total"] == 0, listing.text
    assert (await client.get(f"{BASE}/link-types/MetaLink", headers=auth)).status_code == 404


async def test_human_definition_views_keep_original_editor_shape(client, metadata):
    result = await client.get(f"{BASE}/functions/MetaFn", headers=OWNER)
    assert result.status_code == 200 and result.json()["sampleIn"]["private"] == "PRIVATE_SAMPLE_MARKER"
    relation = await client.get(f"{BASE}/link-types/MetaLink", headers=OWNER)
    assert relation.status_code == 200 and relation.json()["join"] == "MetaA.key=MetaB.key"
