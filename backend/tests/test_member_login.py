from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.modules.admin import login
from app.modules.admin.models import AuthCredential, SysUser
from app.modules.qa import task_service
from tests.test_office_hardening import add_staff
from tests.test_office_plan_auto import office  # noqa: F401


async def test_member_real_login_rotation_permissions_and_revocation(office, monkeypatch):  # noqa: F811
    staff, _ = await add_staff(office.oid)
    code = staff[0]["id"]
    async with task_service.sessions(office.oid) as session:
        member = await session.scalar(select(SysUser).where(SysUser.code == code))
        member.role = "维修人员"
        account = member.account
        admin = await session.scalar(select(SysUser).where(SysUser.code == "U010001"))
        credential = await session.get(AuthCredential, admin.id)
        credential.password_hash = login.hash_password("Session-fixture-admin-42")
    monkeypatch.setattr(login, "fixture_identity_enabled", lambda: False)
    headers = {"Origin": "http://test", "X-Ontology-Id": str(office.oid)}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers=headers) as admin_client, \
            AsyncClient(transport=transport, base_url="http://test", headers=headers) as member_client:
        response = await admin_client.post("/api/auth/v1/login", json={"username":"admin", "password":"Session-fixture-admin-42"})
        assert response.status_code == 200, response.text
        response = await admin_client.post(f"/api/admin/v1/users/{code}:set-password", json={"password":"Initial-member-42"})
        assert response.status_code == 200 and "password" not in response.text
        signed = await member_client.post("/api/auth/v1/login", json={"username":account, "password":"Initial-member-42"})
        assert signed.status_code == 200 and signed.json()["user"]["mustChangePassword"] is True, signed.text
        locked = await member_client.get("/api/qa/v1/office/status")
        assert locked.status_code == 403 and locked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"
        assert (await member_client.get("/api/auth/v1/session")).status_code == 200
        changed = await member_client.post("/api/auth/v1/password", json={"currentPassword":"Initial-member-42", "newPassword":"Private-member-42"})
        assert changed.status_code == 200 and changed.json()["user"]["mustChangePassword"] is False
        assert (await member_client.get("/api/qa/v1/office/status")).status_code == 200
        forbidden = await member_client.post("/api/admin/v1/users/U010001:set-password", json={"password":"Not-authorized-42"})
        assert forbidden.status_code == 403
        reset = await admin_client.post(f"/api/admin/v1/users/{code}:set-password", json={"password":"Another-initial-42"})
        assert reset.status_code == 200
        assert (await member_client.get("/api/auth/v1/session")).status_code == 401
        assert (await member_client.post("/api/auth/v1/login", json={"username":account, "password":"Another-initial-42"})).status_code == 200
        disabled = await admin_client.post(f"/api/admin/v1/users/{code}:disable", json={})
        assert disabled.status_code == 200, disabled.text
        assert (await member_client.get("/api/auth/v1/session")).status_code == 401
