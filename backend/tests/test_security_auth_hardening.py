"""Wave 0B security & permission hardening regression tests (P-01, P-02, S-02, P-03, D-07, S-04, A-06, BE-2, A-05)."""

from __future__ import annotations

import os
import socket
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, event, select

from app.common.auth import (
    CurrentUser,
    ONTOLOGY_OWNER_PAGES,
    ontology_permissions,
    workspace_role_permissions,
)
from app.common.row_filter import DENY_ALL
from app.core.config import Settings
from app.core.errors import AppError, Forbidden
from app.modules.admin import api_keys, login, model_settings, permissions
from app.modules.admin.models import (
    ApiKey,
    ApiKeyCall,
    AuthCredential,
    AuthLoginThrottle,
    PlatformSetting,
    SysRole,
    SysRoleMember,
    SysUser,
    UserStatus,
)
from app.modules.agent import router as agent_router_mod
from app.modules.agent import service as agent_service
from app.modules.governance import policy, query_guard
from app.modules.ontology.models import OntologyMember, OntologyWorkspace
from app.modules.versioning.models import OntologyRelease

ADMIN = {"X-Demo-As": "U010245", "X-Ontology-Id": "1"}


# ---------------------------------------------------------------------------
# [P-01] Prod-safe governance & row-level defaults
# ---------------------------------------------------------------------------


def test_p01_governance_enabled_defaults_by_env_and_fallback():
    assert policy.governance_enabled(Settings(env="prod", governance_policy_enabled=None)) is True
    assert policy.governance_enabled(Settings(env="prod", governance_policy_enabled=False)) is False
    assert policy.governance_enabled(Settings(env="dev", governance_policy_enabled=None)) is False
    assert policy.governance_enabled(Settings(env="dev", governance_policy_enabled=True)) is True
    assert policy.governance_enabled(Settings(env="test", governance_policy_enabled=None)) is False
    assert policy.governance_enabled(Settings(env="test", governance_policy_enabled=True)) is True
    # Fallback when a mock settings object lacks effective_governance_enabled.
    assert policy.governance_enabled(SimpleNamespace(governance_policy_enabled=True)) is True
    assert policy.governance_enabled(SimpleNamespace(governance_policy_enabled=False)) is False
    assert policy.governance_enabled(SimpleNamespace(governance_policy_enabled=None)) is False


async def test_p01_governance_enforce_and_access_definition_follow_prod_default(monkeypatch):
    member = CurrentUser(
        id="U_MEM",
        name="成员",
        ontology_id=9,
        ontology_role="editor",
        func={"object-search": "view"},
        platform_func={"object-search": "view"},
    )
    session = SimpleNamespace(info={"ontology_id": 9})
    restricted_def = {"resources": [{"resource": "object:Asset"}], "levels": [], "grants": []}
    monkeypatch.setattr(policy, "load_definition", AsyncMock(return_value=restricted_def))
    monkeypatch.setattr(policy, "policy_states", AsyncMock(return_value={}))
    monkeypatch.setattr(policy, "policy_roles", AsyncMock(return_value=set()))

    # In prod with default (None), governance MUST enforce and deny!
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="prod", governance_policy_enabled=None),
    )
    assert await policy.access_definition(session, member) == restricted_def
    with pytest.raises(Forbidden) as exc_info:
        await policy.enforce(session, member, "object:Asset")
    assert exc_info.value.code == "GOVERNANCE_DENIED"
    monkeypatch.setattr(policy, "policy_graph", AsyncMock(return_value={"referenceResources": {}}))
    assert await policy.plain_reference(session, member, "Asset") is False

    # Explicit False override in prod disables governance.
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="prod", governance_policy_enabled=False),
    )
    assert (await policy.access_definition(session, member))["resources"] == []
    res = await policy.enforce(session, member, "object:Asset")
    assert res["object:Asset"]["allowed"] is True
    assert await policy.plain_reference(session, member, "Asset") is True


def test_p01_row_level_default_deny_helper_and_fallback():
    assert permissions.row_level_default_deny_enabled(Settings(env="prod", row_level_default_deny=None)) is True
    assert permissions.row_level_default_deny_enabled(Settings(env="prod", row_level_default_deny=False)) is False
    assert permissions.row_level_default_deny_enabled(Settings(env="dev", row_level_default_deny=None)) is False
    assert permissions.row_level_default_deny_enabled(Settings(env="dev", row_level_default_deny=True)) is True
    assert permissions.row_level_default_deny_enabled(Settings(env="test", row_level_default_deny=None)) is False
    assert permissions.row_level_default_deny_enabled(SimpleNamespace(row_level_default_deny=True)) is True
    assert permissions.row_level_default_deny_enabled(SimpleNamespace(row_level_default_deny=False)) is False


async def test_p01_object_row_access_denies_by_default_in_prod(monkeypatch):
    member = SimpleNamespace(role="editor", ontology_id=9, user_id=7)

    def make_session():
        return SimpleNamespace(
            info={"ontology_id": 9},
            execute=AsyncMock(return_value=[]),
            scalars=AsyncMock(return_value=["Asset"]),
        )

    # Prod default (None) -> deny by default when member has no explicit roles.
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="prod", row_level_default_deny=None),
    )
    assert await permissions.object_row_access(make_session(), 7, member=member) == {}

    # Prod explicit False -> allow published objects when member has no roles.
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="prod", row_level_default_deny=False),
    )
    assert await permissions.object_row_access(make_session(), 7, member=member) == {"Asset": None}

    # Dev default (None) -> compatible open fallback when member has no roles.
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="dev", row_level_default_deny=None),
    )
    assert await permissions.object_row_access(make_session(), 7, member=member) == {"Asset": None}


async def test_p01_role_row_access_uses_effective_row_level_default_deny(monkeypatch):
    role = SimpleNamespace(id=1, objs=[], default_deny=False)
    obj = SimpleNamespace(id=10, code="asset", api_name="Asset", display_name="资产")
    session = SimpleNamespace(
        info={"ontology_id": 9},
        execute=AsyncMock(return_value=[obj]),
    )

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="prod", row_level_default_deny=None),
    )
    prod_res = await permissions.role_row_access(session, [role], scopes={1: []})
    assert prod_res["asset"] == dict(DENY_ALL)

    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: Settings(env="dev", row_level_default_deny=None),
    )
    dev_res = await permissions.role_row_access(session, [role], scopes={1: []})
    assert dev_res["asset"] is None


# ---------------------------------------------------------------------------
# [P-02] Unified workspace role permissions single source of truth
# ---------------------------------------------------------------------------


def test_p02_workspace_role_permissions_single_source_of_truth():
    base = {"metrics": "view", "api-keys": "manage"}
    owner_perms = workspace_role_permissions("owner", base)
    assert all(owner_perms[p] == "manage" for p in ONTOLOGY_OWNER_PAGES)
    assert owner_perms["api-keys"] == "manage"
    # Editor and viewer must NOT be auto-expanded beyond explicit grants.
    assert workspace_role_permissions("editor", base) == base
    assert workspace_role_permissions("viewer", base) == base
    assert workspace_role_permissions(None, base) == base

    for role in ("editor", "viewer"):
        u = CurrentUser(id="U1", name="U", ontology_id=1, ontology_role=role, func=base, platform_func=base)
        assert ontology_permissions(u) == base


async def _create_scoped_user(session, *, code: str, role_func: dict[str, str], ws_role: str):
    from app.core import clock
    from app.modules.ontology.models import OntologyRoleBinding

    user = SysUser(
        code=code,
        name=f"用户-{code}",
        account=f"{code.lower()}@test.local",
        status=UserStatus.active,
        role="自定义测试角色",
    )
    session.add(user)
    await session.flush()

    role = SysRole(
        code=f"R-{code}",
        name=f"角色-{code}",
        description="安全回归测试角色",
        func=role_func,
        objs=[],
        changed_at=clock.now(),
        changed_by="test",
    )
    session.add(role)
    await session.flush()
    session.add(SysRoleMember(role_id=role.id, user_id=user.id, seq=0))
    session.add(OntologyRoleBinding(ontology_id=1, role_id=role.id))
    session.add(OntologyMember(ontology_id=1, user_id=user.id, role=ws_role))
    await session.flush()
    return user, role


async def test_p02_editor_and_viewer_api_keys_cannot_exceed_browser_permissions(client, seeded):
    editor, _ = await _create_scoped_user(
        seeded,
        code="U990001",
        role_func={"api-keys": "manage", "metrics": "view"},
        ws_role="editor",
    )
    ed_hdr = {"X-Demo-As": editor.code, "X-Ontology-Id": "1"}

    # 1. /api-keys/meta must NOT advertise scopes the editor does not hold in browser.
    meta = (await client.get("/api/admin/v1/api-keys/meta", headers=ed_hdr)).json()
    assert meta["scopes"] == ["meta:read"]
    assert "actions:execute" not in meta["scopes"]
    assert "ontology:build" not in meta["scopes"]
    assert "objects:read" not in meta["scopes"]
    assert meta["allowedPages"] == ["metrics"]

    # 2. Minting scopes outside explicit role grants MUST fail with 403.
    for forbidden_scope in ("actions:execute", "ontology:build", "objects:read", "dynamic:read"):
        res = await client.post(
            "/api/admin/v1/api-keys",
            headers=ed_hdr,
            json={
                "name": f"ed-esc-{uuid4().hex[:8]}",
                "env": "测试",
                "scopes": [forbidden_scope],
                "binding": {"kind": "用户", "userId": editor.code},
            },
        )
        assert res.status_code == 403, (forbidden_scope, res.text)

    # 3. Minting meta:read succeeds with ONLY {"metrics": "view"} in func_snapshot.
    ok_res = await client.post(
        "/api/admin/v1/api-keys",
        headers=ed_hdr,
        json={
            "name": f"ed-meta-{uuid4().hex[:8]}",
            "env": "测试",
            "scopes": ["meta:read"],
            "binding": {"kind": "用户", "userId": editor.code},
        },
    )
    assert ok_res.status_code == 201, ok_res.text
    token = ok_res.json()["secret"]
    key_row = await seeded.scalar(select(ApiKey).where(ApiKey.code == ok_res.json()["id"]))
    assert key_row.func_snapshot == {"metrics": "view"}

    # 4. Token can read metrics (granted) but NOT functions (not granted).
    tok_hdr = {"Authorization": f"Bearer {token}", "X-Ontology-Id": "1"}
    assert (await client.get("/api/ontology/v1/metrics", headers=tok_hdr)).status_code == 200
    assert (await client.get("/api/ontology/v1/functions", headers=tok_hdr)).status_code == 403

    # 5. Even if func_snapshot in DB were widened, runtime evaluation still clamps via ontology_permissions.
    key_row.func_snapshot = {"metrics": "view", "functions": "view", "object-types": "view"}
    await seeded.flush()
    assert (await client.get("/api/ontology/v1/functions", headers=tok_hdr)).status_code == 403
    assert (await client.get("/api/ontology/v1/object-types", headers=tok_hdr)).status_code == 403

    # 6. Workspace owner WITHOUT extra platform pages CAN still mint ontology:build & meta:read.
    owner_user, _ = await _create_scoped_user(
        seeded,
        code="U990002",
        role_func={"api-keys": "manage"},
        ws_role="owner",
    )
    ow_hdr = {"X-Demo-As": owner_user.code, "X-Ontology-Id": "1"}
    ow_res = await client.post(
        "/api/admin/v1/api-keys",
        headers=ow_hdr,
        json={
            "name": f"ow-build-{uuid4().hex[:8]}",
            "env": "测试",
            "scopes": ["meta:read", "ontology:build"],
            "binding": {"kind": "用户", "userId": owner_user.code},
        },
    )
    assert ow_res.status_code == 201, ow_res.text


# ---------------------------------------------------------------------------
# [S-02, P-03, D-07] API Key ownership, isolation & service account revoke
# ---------------------------------------------------------------------------


async def test_s02_p03_d07_api_key_isolation_rotation_and_sa_revoke(client, seeded):
    # Admin (U010245) has both api-keys:manage and roles:manage.
    # Non-role-admin user B has api-keys:manage + metrics:view ONLY (no roles:manage).
    user_b, _ = await _create_scoped_user(
        seeded,
        code="U990010",
        role_func={"api-keys": "manage", "metrics": "view"},
        ws_role="editor",
    )
    b_hdr = {"X-Demo-As": user_b.code, "X-Ontology-Id": "1"}

    # Create a service account + service key (by admin), an admin user key, and user B's key.
    sa_res = await client.post(
        "/api/admin/v1/service-accounts",
        headers=ADMIN,
        json={"name": f"sa-iso-{uuid4().hex[:6]}", "roleId": "R-02", "description": "isolation"},
    )
    assert sa_res.status_code == 201, sa_res.text
    sa_id = sa_res.json()["id"]

    sa_key_res = await client.post(
        "/api/admin/v1/api-keys",
        headers=ADMIN,
        json={
            "name": f"k-sa-{uuid4().hex[:8]}",
            "env": "测试",
            "scopes": ["meta:read"],
            "binding": {"kind": "服务账号", "serviceAccountId": sa_id},
        },
    )
    assert sa_key_res.status_code == 201, sa_key_res.text
    sa_key = sa_key_res.json()

    admin_key_res = await client.post(
        "/api/admin/v1/api-keys",
        headers=ADMIN,
        json={
            "name": f"k-adm-{uuid4().hex[:8]}",
            "env": "测试",
            "scopes": ["meta:read"],
            "binding": {"kind": "用户", "userId": "U010245"},
        },
    )
    assert admin_key_res.status_code == 201, admin_key_res.text
    admin_key = admin_key_res.json()

    b_key_res = await client.post(
        "/api/admin/v1/api-keys",
        headers=b_hdr,
        json={
            "name": f"k-b-{uuid4().hex[:8]}",
            "env": "测试",
            "scopes": ["meta:read"],
            "binding": {"kind": "用户", "userId": user_b.code},
        },
    )
    assert b_key_res.status_code == 201, b_key_res.text
    b_key = b_key_res.json()

    # Seed a call record on admin_key to verify calls isolation.
    admin_key_row = await seeded.scalar(select(ApiKey).where(ApiKey.code == admin_key["id"]))
    seeded.add(
        ApiKeyCall(
            key_id=admin_key_row.id,
            api="/api/ontology/v1/metrics",
            ip="127.0.0.1",
            status_code=200,
            duration_ms=5,
        )
    )
    await seeded.flush()

    # --- P-03: Non-roles:manage caller sees ONLY own user keys ---
    b_list = (await client.get("/api/admin/v1/api-keys", headers=b_hdr)).json()
    assert b_list["total"] == 1
    assert [item["id"] for item in b_list["items"]] == [b_key["id"]]
    assert sum(b_list["counts"].values()) == 1

    # Admin with roles:manage sees all 3 keys.
    a_list = (await client.get("/api/admin/v1/api-keys", headers=ADMIN)).json()
    a_ids = {item["id"] for item in a_list["items"]}
    assert {sa_key["id"], admin_key["id"], b_key["id"]} <= a_ids

    # User B cannot view detail, calls, patch, or revoke admin's key or service key.
    for target_id in (admin_key["id"], sa_key["id"]):
        assert (await client.get(f"/api/admin/v1/api-keys/{target_id}", headers=b_hdr)).status_code == 403
        assert (await client.get(f"/api/admin/v1/api-keys/{target_id}/calls", headers=b_hdr)).status_code == 403
        assert (
            await client.patch(f"/api/admin/v1/api-keys/{target_id}", headers=b_hdr, json={"note": "x"})
        ).status_code == 403
        assert (await client.post(f"/api/admin/v1/api-keys/{target_id}:revoke", headers=b_hdr)).status_code == 403

    # User B CAN inspect and patch their own key.
    assert (await client.get(f"/api/admin/v1/api-keys/{b_key['id']}", headers=b_hdr)).status_code == 200
    assert (await client.get(f"/api/admin/v1/api-keys/{b_key['id']}/calls", headers=b_hdr)).status_code == 200
    patch_own = await client.patch(
        f"/api/admin/v1/api-keys/{b_key['id']}", headers=b_hdr, json={"note": "own-note"}
    )
    assert patch_own.status_code == 200 and patch_own.json()["note"] == "own-note"
    b_version = patch_own.json()["version"]

    # --- S-02: Rotate ownership & service-key permission ---
    # Even a platform admin (with roles:manage) CANNOT rotate another user's key!
    admin_rotate_b = await client.post(
        f"/api/admin/v1/api-keys/{b_key['id']}:rotate",
        headers=ADMIN,
        json={"version": b_version},
    )
    assert admin_rotate_b.status_code == 403
    assert "用户密钥只能由密钥所属本人轮换" in admin_rotate_b.json()["message"]

    # User B cannot rotate admin's key or service key.
    assert (
        await client.post(
            f"/api/admin/v1/api-keys/{admin_key['id']}:rotate",
            headers=b_hdr,
            json={"version": admin_key["version"]},
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/api/admin/v1/api-keys/{sa_key['id']}:rotate",
            headers=b_hdr,
            json={"version": sa_key["version"]},
        )
    ).status_code == 403

    # User B CAN rotate their own key; old secret stops working and new secret works.
    old_secret = b_key["secret"]
    rotated_b = await client.post(
        f"/api/admin/v1/api-keys/{b_key['id']}:rotate",
        headers=b_hdr,
        json={"version": b_version},
    )
    assert rotated_b.status_code == 200, rotated_b.text
    new_secret = rotated_b.json()["secret"]
    assert new_secret != old_secret
    assert (
        await client.get("/api/ontology/v1/metrics", headers={"Authorization": f"Bearer {old_secret}", "X-Ontology-Id": "1"})
    ).status_code == 401
    assert (
        await client.get("/api/ontology/v1/metrics", headers={"Authorization": f"Bearer {new_secret}", "X-Ontology-Id": "1"})
    ).status_code == 200

    # Admin with api-keys:manage + roles:manage CAN rotate a service account key.
    rotated_sa = await client.post(
        f"/api/admin/v1/api-keys/{sa_key['id']}:rotate",
        headers=ADMIN,
        json={"version": sa_key["version"]},
    )
    assert rotated_sa.status_code == 200, rotated_sa.text

    # Admin with roles:manage CAN revoke another user's key (remediation path).
    revoked_b = await client.post(f"/api/admin/v1/api-keys/{b_key['id']}:revoke", headers=ADMIN)
    assert revoked_b.status_code == 200 and revoked_b.json()["status"] == "已吊销"

    # --- D-07: revoke_service_account requires roles:manage ---
    denied_sa_revoke = await client.post(f"/api/admin/v1/service-accounts/{sa_id}:revoke", headers=b_hdr)
    assert denied_sa_revoke.status_code == 403
    ok_sa_revoke = await client.post(f"/api/admin/v1/service-accounts/{sa_id}:revoke", headers=ADMIN)
    assert ok_sa_revoke.status_code == 200 and ok_sa_revoke.json()["status"] == "已吊销"


# ---------------------------------------------------------------------------
# [S-04] Login/password rate limiting + no FOR UPDATE lock during PBKDF2
# ---------------------------------------------------------------------------


def _fake_request(host: str) -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={}, cookies={})


async def test_s04_login_rate_limit_db_fallback_and_env_gating(monkeypatch, engine):
    from sqlalchemy.exc import OperationalError

    # 1. Default in env="test" without RENGU_FORCE_LOGIN_RATE_LIMIT skips throttling.
    monkeypatch.delenv("RENGU_FORCE_LOGIN_RATE_LIMIT", raising=False)
    monkeypatch.setattr(
        login,
        "get_settings",
        lambda: Settings(env="test", login_rate_limit_enabled=True, login_rate_limit_ip_max=1, login_rate_limit_account_max=1),
    )
    for _ in range(5):
        await login.consume_login_attempt(_fake_request("198.51.100.1"), account="test-skip")

    # 2. With RENGU_FORCE_LOGIN_RATE_LIMIT=1, real auth_login_throttle enforces IP & account limits.
    tag = uuid4().hex[:10]
    ip_a = f"198.51.100.{tag[:2]}"
    ip_b = f"198.51.101.{tag[:2]}"
    ip_c = f"198.51.102.{tag[:2]}"
    acct = f"victim-{tag}@test.local"
    monkeypatch.setenv("RENGU_FORCE_LOGIN_RATE_LIMIT", "1")
    monkeypatch.setattr(
        login,
        "get_settings",
        lambda: Settings(
            env="test",
            login_rate_limit_enabled=True,
            login_rate_limit_window_s=900,
            login_rate_limit_ip_max=3,
            login_rate_limit_account_max=2,
        ),
    )
    used_buckets = [
        login.token_hash("ip:" + ip_a),
        login.token_hash("ip:" + ip_b),
        login.token_hash("ip:" + ip_c),
        login.token_hash("acct:" + acct),
        login.token_hash(f"acct:u1-{tag}"),
        login.token_hash(f"acct:u2-{tag}"),
        login.token_hash(f"acct:u3-{tag}"),
        login.token_hash(f"acct:u4-{tag}"),
    ]
    try:
        # Per-account max = 2 (across distinct IPs so IP limit doesn't trip first).
        await login.consume_login_attempt(_fake_request(ip_a), account=acct)
        await login.consume_login_attempt(_fake_request(ip_b), account=acct)
        with pytest.raises(AppError) as caught:
            await login.consume_login_attempt(_fake_request(ip_c), account=acct)
        assert caught.value.status_code == 429 and caught.value.code == "LOGIN_RATE_LIMITED"

        # Per-IP max = 3 (across distinct accounts from ip_a, which already has 1 attempt).
        await login.consume_login_attempt(_fake_request(ip_a), account=f"u1-{tag}")
        await login.consume_login_attempt(_fake_request(ip_a), account=f"u2-{tag}")
        with pytest.raises(AppError) as caught_ip:
            await login.consume_login_attempt(_fake_request(ip_a), account=f"u3-{tag}")
        assert caught_ip.value.status_code == 429 and caught_ip.value.code == "LOGIN_RATE_LIMITED"
    finally:
        async with login.get_sessionmaker()() as cleanup, cleanup.begin():
            await cleanup.execute(
                delete(AuthLoginThrottle).where(AuthLoginThrottle.bucket.in_(used_buckets))
            )

    # 3. Fallback when DB table unavailable STILL throttles (never fails open).
    login.clear_login_throttle_fallback()
    monkeypatch.setattr(
        login,
        "get_settings",
        lambda: Settings(
            env="prod",
            login_rate_limit_enabled=True,
            login_rate_limit_window_s=900,
            login_rate_limit_ip_max=2,
            login_rate_limit_account_max=5,
        ),
    )

    class _BrokenSessionMaker:
        def __call__(self):
            raise OperationalError("SELECT 1", {}, Exception("table missing"))

    monkeypatch.setattr(login, "get_sessionmaker", lambda: _BrokenSessionMaker())
    try:
        await login.consume_login_attempt(_fake_request("203.0.113.9"), account="fallback-u1")
        await login.consume_login_attempt(_fake_request("203.0.113.9"), account="fallback-u2")
        with pytest.raises(AppError) as fb_err:
            await login.consume_login_attempt(_fake_request("203.0.113.9"), account="fallback-u3")
        assert fb_err.value.status_code == 429 and fb_err.value.code == "LOGIN_RATE_LIMITED"
    finally:
        login.clear_login_throttle_fallback()

    # 4. login_rate_limit_enabled=False disables throttling.
    monkeypatch.setattr(
        login,
        "get_settings",
        lambda: Settings(env="prod", login_rate_limit_enabled=False, login_rate_limit_ip_max=1),
    )
    for _ in range(3):
        await login.consume_login_attempt(_fake_request("203.0.113.10"), account="disabled")


async def test_s04_login_and_password_change_release_for_update_before_pbkdf2(client, seeded, monkeypatch):
    # Prepare an active user with a known password.
    user = SysUser(
        code="U990020",
        name="锁测试用户",
        account="locktest@test.local",
        status=UserStatus.active,
        role="成员",
    )
    seeded.add(user)
    await seeded.flush()
    seeded.add(
        AuthCredential(
            user_id=user.id,
            password_hash=login.hash_password("Initial-Pass-123"),
            must_change_password=False,
        )
    )
    await seeded.flush()

    monkeypatch.setattr(login, "fixture_identity_enabled", lambda: False)
    sync_engine = seeded.get_bind().engine
    events_log: list[str] = []

    def before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "FOR UPDATE" in statement.upper():
            events_log.append("FOR_UPDATE")

    orig_verify = login.verify_password
    orig_hash = login.hash_password

    def tracked_verify(password: str, encoded: str) -> bool:
        events_log.append("VERIFY")
        return orig_verify(password, encoded)

    def tracked_hash(password: str) -> str:
        events_log.append("HASH")
        return orig_hash(password)

    monkeypatch.setattr(login, "verify_password", tracked_verify)
    monkeypatch.setattr(login, "hash_password", tracked_hash)
    event.listen(sync_engine, "before_cursor_execute", before_cursor_execute)
    headers = {"Origin": "http://test", "X-Ontology-Id": "1"}
    try:
        # 1. Failed login MUST NOT issue any FOR UPDATE query at all.
        events_log.clear()
        bad = await client.post(
            "/api/auth/v1/login",
            json={"username": "locktest@test.local", "password": "Wrong-Password-999"},
            headers=headers,
        )
        assert bad.status_code == 401
        assert "VERIFY" in events_log
        assert "FOR_UPDATE" not in events_log

        # 2. Successful login MUST run VERIFY strictly BEFORE any FOR UPDATE.
        events_log.clear()
        good = await client.post(
            "/api/auth/v1/login",
            json={"username": "locktest@test.local", "password": "Initial-Pass-123"},
            headers=headers,
        )
        assert good.status_code == 200, good.text
        assert "VERIFY" in events_log and "FOR_UPDATE" in events_log
        assert events_log.index("VERIFY") < events_log.index("FOR_UPDATE")

        # 3. Failed password change MUST NOT issue any FOR UPDATE query.
        events_log.clear()
        bad_pw = await client.post(
            "/api/auth/v1/password",
            json={"currentPassword": "Wrong-Password-999", "newPassword": "New-Password-456"},
            headers=headers,
        )
        assert bad_pw.status_code == 401
        assert "VERIFY" in events_log
        assert "FOR_UPDATE" not in events_log

        # 4. Successful password change MUST run BOTH VERIFY and HASH strictly BEFORE FOR UPDATE.
        events_log.clear()
        good_pw = await client.post(
            "/api/auth/v1/password",
            json={"currentPassword": "Initial-Pass-123", "newPassword": "New-Password-456"},
            headers=headers,
        )
        assert good_pw.status_code == 200, good_pw.text
        assert "VERIFY" in events_log and "HASH" in events_log and "FOR_UPDATE" in events_log
        first_lock = events_log.index("FOR_UPDATE")
        assert events_log.index("VERIFY") < first_lock
        assert events_log.index("HASH") < first_lock
    finally:
        event.remove(sync_engine, "before_cursor_execute", before_cursor_execute)


# ---------------------------------------------------------------------------
# [A-06 + BE-2] Model settings SSRF protection + 30s TTL cache
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/v1",
        "http://100.100.100.200/latest/meta-data",
        "http://[fd00:ec2::254]/v1",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://metadata.goog/v1",
        "http://[fe80::1]/v1",
        "http://224.0.0.1/v1",
        "http://0.0.0.0:8000/v1",
        "http://[::]:8000/v1",
        "http://[::ffff:169.254.169.254]/v1",
        "http://[::ffff:100.100.100.200]/v1",
        "http://2852039166/v1",
        "http://0xa9fea9fe/v1",
        "http://127.1/v1",
    ],
)
def test_a06_static_ssrf_blocks_forbidden_targets(bad_url):
    with pytest.raises(ValidationError):
        model_settings.ModelValue(
            provider="openai",
            model="qwen-plus",
            base_url=bad_url,
            timeout_sec=30.0,
            enabled=True,
        )


def test_a06_prod_loopback_and_https_policy(monkeypatch):
    # Prod without allowlist
    monkeypatch.setattr(
        model_settings,
        "get_settings",
        lambda: Settings(env="prod", llm_allowed_hosts=None),
    )
    # OpenAI loopback blocked (even with https).
    for url in ("http://127.0.0.1:8080/v1", "https://127.0.0.1:8080/v1", "http://localhost:8080/v1"):
        with pytest.raises(ValidationError):
            model_settings.ModelValue(
                provider="openai", model="qwen-plus", base_url=url, timeout_sec=30.0, enabled=True
            )
    # OpenAI plaintext HTTP blocked in prod.
    with pytest.raises(ValidationError):
        model_settings.ModelValue(
            provider="openai", model="qwen-plus", base_url="http://api.example.com/v1", timeout_sec=30.0, enabled=True
        )
    # OpenAI HTTPS allowed in prod.
    ok_https = model_settings.ModelValue(
        provider="openai", model="qwen-plus", base_url="https://api.example.com/v1", timeout_sec=30.0, enabled=True
    )
    assert ok_https.base_url == "https://api.example.com/v1"
    # Loopback Ollama HTTP allowed in prod.
    ok_ollama = model_settings.ModelValue(
        provider="ollama", model="qwen3:8b", base_url="http://localhost:11434/v1", timeout_sec=30.0, enabled=True, auth_mode="none"
    )
    assert ok_ollama.base_url == "http://localhost:11434/v1"
    # Non-loopback Ollama HTTP blocked in prod unless in allowlist.
    with pytest.raises(ValidationError):
        model_settings.ModelValue(
            provider="ollama", model="qwen3:8b", base_url="http://ollama.corp.local:11434/v1", timeout_sec=30.0, enabled=True, auth_mode="none"
        )

    # Prod WITH allowlist permits listed HTTP & loopback hosts.
    monkeypatch.setattr(
        model_settings,
        "get_settings",
        lambda: Settings(env="prod", llm_allowed_hosts="127.0.0.1,llm.internal"),
    )
    assert (
        model_settings.ModelValue(
            provider="openai", model="qwen-plus", base_url="http://127.0.0.1:8000/v1", timeout_sec=30.0, enabled=True
        ).base_url
        == "http://127.0.0.1:8000/v1"
    )
    assert (
        model_settings.ModelValue(
            provider="openai", model="qwen-plus", base_url="http://llm.internal:8000/v1", timeout_sec=30.0, enabled=True
        ).base_url
        == "http://llm.internal:8000/v1"
    )

    # Dev allows loopback & HTTP for non-metadata hosts.
    monkeypatch.setattr(
        model_settings,
        "get_settings",
        lambda: Settings(env="dev", llm_allowed_hosts=None),
    )
    assert (
        model_settings.ModelValue(
            provider="openai", model="qwen-plus", base_url="http://127.0.0.1:8000/v1", timeout_sec=30.0, enabled=True
        ).base_url
        == "http://127.0.0.1:8000/v1"
    )


async def test_a06_connection_test_dns_ssrf_and_httpx_trust_env_false(monkeypatch):
    # 1. DNS resolving to metadata / link-local / loopback (in prod) MUST block BEFORE opening httpx.
    monkeypatch.setattr(
        model_settings,
        "get_settings",
        lambda: Settings(env="prod", llm_allowed_hosts=None),
    )
    for resolved_ip in ("169.254.169.254", "100.100.100.200", "fe80::1", "::ffff:169.254.169.254", "127.0.0.1"):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda _h, _p, type=None, ip=resolved_ip: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))],
        )
        body = model_settings.ModelConnectionIn(
            provider="openai",
            model="qwen-plus",
            base_url="https://rebind.example.com/v1",
            timeout_sec=10.0,
            enabled=True,
            auth_mode="none",
        )
        with patch.object(model_settings.httpx, "AsyncClient") as client_cls:
            with pytest.raises(AppError) as exc_info:
                await model_settings.model_connection("qa", body, SimpleNamespace(), SimpleNamespace())
            assert exc_info.value.status_code == 422 and exc_info.value.code == "MODEL_URL_BLOCKED"
            client_cls.assert_not_called()

    # 2. Safe public IP passes SSRF check and calls httpx.AsyncClient with trust_env=False, follow_redirects=False.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda _h, _p, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    captured_kwargs: dict = {}

    class _FakeResp:
        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield b'{"data":[{"id":"qwen-plus"}]}'

    class _FakeStreamCtx:
        async def __aenter__(self):
            return _FakeResp()

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None):
            return _FakeStreamCtx()

    monkeypatch.setattr(model_settings.httpx, "AsyncClient", _FakeClient)
    body = model_settings.ModelConnectionIn(
        provider="openai",
        model="qwen-plus",
        base_url="https://api.example.com/v1",
        timeout_sec=15.0,
        enabled=True,
        auth_mode="none",
    )
    res = await model_settings.model_connection("qa", body, SimpleNamespace(), SimpleNamespace())
    assert res["ok"] is True and res["selectedModelAvailable"] is True
    assert captured_kwargs["trust_env"] is False
    assert captured_kwargs["follow_redirects"] is False


async def test_be2_load_model_runtime_30s_ttl_cache_and_invalidation(client, seeded, monkeypatch):
    model_settings.clear_model_runtime_cache()
    now = [1000.0]
    monkeypatch.setattr(model_settings.time, "monotonic", lambda: now[0])

    fake_session = SimpleNamespace(scalar=AsyncMock(return_value=None))
    try:
        r1 = await model_settings.load_model_runtime(fake_session, "qa")
        r2 = await model_settings.load_model_runtime(fake_session, "qa")
        assert r1 == r2
        assert fake_session.scalar.await_count == 1  # second call served from 30s TTL cache

        # Distinct usage caches independently.
        await model_settings.load_model_runtime(fake_session, "ontology")
        assert fake_session.scalar.await_count == 2

        # Clearing only "qa" keeps "ontology" cached.
        model_settings.clear_model_runtime_cache("qa")
        await model_settings.load_model_runtime(fake_session, "ontology")
        assert fake_session.scalar.await_count == 2
        await model_settings.load_model_runtime(fake_session, "qa")
        assert fake_session.scalar.await_count == 3

        # Advancing monotonic clock past 30s expires the entry.
        now[0] += 30.5
        await model_settings.load_model_runtime(fake_session, "qa")
        assert fake_session.scalar.await_count == 4

        # Saving model settings via PUT invalidates the process cache immediately.
        model_settings.clear_model_runtime_cache()
        before = await model_settings.load_model_runtime(seeded, "qa", decrypt_key=True)
        put_res = await client.put(
            "/api/admin/v1/settings/models/qa",
            headers=ADMIN,
            json={
                "provider": "openai",
                "model": "qwen-max",
                "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "timeoutSec": 45.0,
                "enabled": True,
                "authMode": "none",
                "lockVersion": before.lock_version,
            },
        )
        assert put_res.status_code == 200, put_res.text
        after = await model_settings.load_model_runtime(seeded, "qa", decrypt_key=True)
        assert after.value.model == "qwen-max"
        assert after.source == "database"
    finally:
        model_settings.clear_model_runtime_cache()


# ---------------------------------------------------------------------------
# [A-05] Public embedded agent rate limiting & governance binding
# ---------------------------------------------------------------------------


async def test_a05_public_agent_rate_limits_max_turns_and_route_deps(monkeypatch):
    # Ensure routes retain zero FastAPI Depends (required by agent/check.py).
    assert all(not route.dependant.dependencies for route in agent_router_mod.router.routes)

    agent_router_mod.clear_public_rate_limits()
    now = [5000.0]
    monkeypatch.setattr(agent_router_mod.time, "monotonic", lambda: now[0])

    # Bounded LRU eviction check on limiter directly.
    bounded = agent_router_mod._SlidingWindowLimiter(max_buckets=3)
    for i in range(10):
        bounded.check(("create", f"10.0.0.{i}", 1), limit=10, now=now[0])
    assert len(bounded._buckets) <= 3

    created_rows = []
    fake_session = SimpleNamespace(add=created_rows.append, flush=AsyncMock())
    fake_owner = SimpleNamespace(id=7)

    @asynccontextmanager
    async def fake_public_db(oid):
        yield fake_session, None, None

    monkeypatch.setattr(agent_service, "public_db", fake_public_db)
    monkeypatch.setattr(agent_service, "owner", AsyncMock(return_value=fake_owner))
    monkeypatch.setattr(agent_service.qa_service, "variant_index", AsyncMock(return_value={}))
    monkeypatch.setattr(agent_router_mod, "get_adapter", lambda _s: SimpleNamespace(xact_lock=AsyncMock()))

    req_ip1 = _fake_request("198.51.100.55")
    req_ip2 = _fake_request("198.51.100.56")
    try:
        # 1. Create rate limit: max 10/min per (client_ip, ontology_id).
        for _ in range(agent_router_mod.PUBLIC_CREATE_PER_MIN):
            res = await agent_router_mod.create(agent_router_mod.CreateIn(ontology_id=16), request=req_ip1)
            assert res["ontologyId"] == 16
        with pytest.raises(AppError) as create_limited:
            await agent_router_mod.create(agent_router_mod.CreateIn(ontology_id=16), request=req_ip1)
        assert create_limited.value.status_code == 429 and create_limited.value.code == "RATE_LIMITED"

        # Different IP or different ontology_id is independent.
        await agent_router_mod.create(agent_router_mod.CreateIn(ontology_id=16), request=req_ip2)
        await agent_router_mod.create(agent_router_mod.CreateIn(ontology_id=17), request=req_ip1)

        # Sliding window expires after 60s.
        now[0] += 61.0
        await agent_router_mod.create(agent_router_mod.CreateIn(ontology_id=16), request=req_ip1)

        # 2. Ask rate limit: max 20/min per (client_ip, ontology_id).
        sid = "P_" + "a" * 43
        row = SimpleNamespace(code=sid, ontology_id=16, owner_id=7, created_by=agent_service.MARKER, turns=[])
        monkeypatch.setattr(agent_service, "own_session", AsyncMock(return_value=row))
        monkeypatch.setattr(agent_service, "ask", AsyncMock(return_value={"turnId": "T1", "turn": {}}))
        ask_body = agent_router_mod.AskIn(ontology_id=16, question="设备总数")
        for _ in range(agent_router_mod.PUBLIC_ASK_PER_MIN):
            await agent_router_mod.ask(sid, ask_body, request=req_ip1)
        with pytest.raises(AppError) as ask_limited:
            await agent_router_mod.ask(sid, ask_body, request=req_ip1)
        assert ask_limited.value.status_code == 429 and ask_limited.value.code == "RATE_LIMITED"

        # 3. Max 30 turns per public session (checked in router AND service.ask).
        now[0] += 61.0
        row.turns = [SimpleNamespace() for _ in range(agent_router_mod.PUBLIC_MAX_TURNS_PER_SESSION)]
        with pytest.raises(AppError) as turns_limited:
            await agent_router_mod.ask(sid, ask_body, request=req_ip1)
        assert turns_limited.value.status_code == 429 and turns_limited.value.code == "RATE_LIMITED"
    finally:
        agent_router_mod.clear_public_rate_limits()


async def test_a05_service_ask_enforces_max_turns():
    full_row = SimpleNamespace(
        code="P_" + "b" * 43,
        owner_id=7,
        turns=[SimpleNamespace() for _ in range(agent_service.PUBLIC_MAX_TURNS_PER_SESSION)],
    )
    from app.modules.qa.schemas import AskIn as QaAskIn

    with pytest.raises(AppError) as svc_limited:
        await agent_service.ask(SimpleNamespace(), 16, full_row, QaAskIn(question="再问一轮"))
    assert svc_limited.value.status_code == 429 and svc_limited.value.code == "RATE_LIMITED"


async def test_a05_public_db_binds_governance_user_and_data_purpose(monkeypatch):
    # Use a fake session matching PolicySession's contract so we verify bindings offline without mutating DB.
    fake_sync = SimpleNamespace()
    fake_session = SimpleNamespace(
        sync_session=fake_sync,
        info={},
        scalar=AsyncMock(return_value=SimpleNamespace(id=16, name="公开演示本体")),
        scalars=AsyncMock(return_value=["Device", "MetricObj"]),
    )

    class _FakeBegin:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    class _FakeSessionCtx:
        async def __aenter__(self):
            return fake_session

        async def __aexit__(self, *args):
            return False

    fake_session.begin = lambda: _FakeBegin()

    monkeypatch.setattr(agent_service, "get_settings", lambda: SimpleNamespace(agent_public_ontology_ids=[16]))
    monkeypatch.setattr(agent_service, "get_sessionmaker", lambda: (lambda: _FakeSessionCtx()))
    monkeypatch.setattr(agent_service.event, "listen", lambda *_a, **_kw: None)
    monkeypatch.setattr(agent_service.event, "remove", lambda *_a, **_kw: None)

    async def fake_set_scope(s, oid):
        s.info["ontology_id"] = oid

    monkeypatch.setattr(agent_service, "set_ontology_scope", fake_set_scope)
    monkeypatch.setattr(
        agent_service,
        "ReleaseRepo",
        lambda _s: SimpleNamespace(latest=AsyncMock(return_value=SimpleNamespace(ver="v1", snapshot={}))),
    )

    assert query_guard.request_session.get() is None
    async with agent_service.public_db(16) as (s, ws, rel):
        assert s is fake_session and ws.id == 16 and rel.ver == "v1"
        assert s.info["data_purpose"] == "public_qa"
        gov_user = s.info["governance_user"]
        assert isinstance(gov_user, CurrentUser)
        assert gov_user.id == agent_service.OWNER_CODE
        assert gov_user.ontology_id == 16
        assert gov_user.ontology_role == "viewer"
        assert gov_user.row_filters == {"Device": None, "MetricObj": None}
        ctx = query_guard.request_session.get()
        assert ctx is not None and ctx["session"] is fake_session and ctx["active"] is True
    # ContextVar cleanly reset after exiting public_db.
    assert query_guard.request_session.get() is None
