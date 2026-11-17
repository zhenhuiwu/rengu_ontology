"""Credential activation requires existing user management permission and never returns secrets."""

import asyncio

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, select

from app.common.auth import CurrentUserDep, require_func
from app.core.errors import AppError, NotFound
from app.db.session import SessionDep
from app.modules.admin.login import hash_password
from app.modules.admin.models import AuthCredential, AuthSession, SysUser, UserStatus
from app.modules.admin.repo import insert_audit

router = APIRouter(
    dependencies=[Depends(require_func("users", "manage")), Depends(require_func("roles", "manage"))]
)


class CredentialIn(BaseModel):
    password: SecretStr = Field(min_length=8, max_length=128)


@router.post("/users/{code}:set-password")
async def set_password(
    code: str, body: CredentialIn, session: SessionDep, user: CurrentUserDep, request: Request
):
    target = await session.scalar(select(SysUser).where(SysUser.code == code).with_for_update())
    if target is None or not target.account:
        raise NotFound("用户不存在或尚未设置登录账号")
    if target.code == user.id:
        raise AppError("请通过本人修改密码入口修改当前账号", code="VALIDATION_FAILED", status_code=422)
    if target.status == UserStatus.disabled:
        raise AppError("请先启用该账号，再开通登录", code="USER_DISABLED", status_code=409)
    credential = await session.get(AuthCredential, target.id)
    hashed = await asyncio.to_thread(hash_password, body.password.get_secret_value())
    if credential is None:
        credential = AuthCredential(user_id=target.id, password_hash=hashed)
        session.add(credential)
    credential.password_hash, credential.must_change_password = hashed, True
    target.status = UserStatus.active
    await session.execute(delete(AuthSession).where(AuthSession.user_id == target.id))
    await insert_audit(
        session,
        actor=f"{user.name}（{user.id}）",
        action="开通或重置登录凭据",
        target=target.code,
        ip=request.client.host if request.client else "",
        created_by=user.id,
    )
    return {"userId": target.code, "mustChangePassword": True, "sessionsRevoked": True}
