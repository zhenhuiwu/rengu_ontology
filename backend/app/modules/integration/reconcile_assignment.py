"""Human ownership of an uncertain external write. Automatic receipt polling stays independent."""
from sqlalchemy import func, or_, select

from app.common.auth import check_func, resolve_user
from app.common.ontology import require_ontology_id
from app.common.pagination import Page
from app.core import clock
from app.core.errors import Conflict, Forbidden
from app.modules.admin.models import SysRole, SysRoleMember, SysUser, UserStatus
from app.modules.dynamic.models import ActionStatus
from app.modules.integration.execution import CLAIMED, QUEUED
from app.modules.integration.models import CallKind, ReconcileTask, WritebackCall
from app.modules.integration.reconcile import DatabaseReconcileScheduler, lock_run
from app.modules.ontology.models import OntologyMember


def human(user):
    return not user.is_service_account and user.api_scopes is None and not user.api_key_prefix


async def owners(session, user, page, keyword):
    if not human(user) or user.ontology_role not in ("owner", "editor"):
        raise Forbidden("请使用当前本体成员会话选择对账负责人")
    if user.func.get("qa-tuning") != "manage":
        check_func(user, "action-center", "manage")
    granted = select(SysRoleMember.id).join(SysRole, SysRole.id == SysRoleMember.role_id).where(
        SysRoleMember.user_id == SysUser.id, SysRole.func["action-center"].as_string() == "manage").exists()
    stmt = select(SysUser.code, SysUser.name).join(OntologyMember, OntologyMember.user_id == SysUser.id).where(
        OntologyMember.ontology_id == require_ontology_id(session), SysUser.status == UserStatus.active,
        OntologyMember.role.in_(("owner", "editor")), or_(OntologyMember.role == "owner", granted))
    if keyword:
        stmt = stmt.where(or_(SysUser.code.icontains(keyword, autoescape=True), SysUser.name.icontains(keyword, autoescape=True)))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    p = page.clamp(total)
    rows = await session.execute(stmt.order_by(SysUser.name, SysUser.code).offset(p.offset).limit(p.size))
    return Page.of([{"id": code, "name": name} for code, name in rows], total, p)


async def locked_unknown(svc, code):
    await svc.get(code)
    run = await lock_run(svc.session, code)
    await svc._operation_access(run)
    if run.status != ActionStatus.unknown:
        raise Conflict("只有结果未知的动作可办理对账", code="STATE_INVALID")
    pending = await svc.session.scalar(select(WritebackCall.id).outerjoin(
        ReconcileTask, ReconcileTask.action_run_id == WritebackCall.action_run_id).where(
        WritebackCall.action_run_id == run.id, WritebackCall.kind == CallKind.write,
        WritebackCall.msg.in_((QUEUED, CLAIMED)),
        or_(WritebackCall.msg == QUEUED, ReconcileTask.manual.is_not(True))).limit(1))
    if pending:
        raise Conflict("动作尚在排队或调用外部系统，请等待结果", code="ACTION_STILL_QUEUED")
    return run


async def assign(svc, code, body):
    if not human(svc.user):
        raise Forbidden("认领与移交需要真实成员会话")
    run = await locked_unknown(svc, code)
    if run.is_seed or not run.sys_code:
        raise Conflict("仅真实外部动作需要对账负责人", code="STATE_INVALID")
    task = await DatabaseReconcileScheduler(svc.session).ensure(run)
    desired = body.to or svc.user.id
    if task.assignee_code == desired:
        return run
    if task.assignee_code != body.expected_owner:
        raise Conflict("负责人已变化，请刷新后重试", code="RECONCILE_OWNER_CHANGED")
    if task.assignee_code not in (None, svc.user.id) and svc.user.ontology_role != "owner":
        raise Forbidden("只有当前对账负责人或本体所有者可以移交")
    if desired != svc.user.id:
        target = await resolve_user(svc.session, desired)
        if target.ontology_role not in ("owner", "editor"):
            raise Forbidden("该成员没有对账办理权限")
        check_func(target, "action-center", "manage")
        as_target = type(svc)(svc.session, target, svc.catalog, svc.ports)
        await as_target.get(code)
        await as_target._operation_access(run)
    previous = task.assignee_code
    task.assignee_code, task.assigned_at = desired, clock.now()
    await svc._log(run, f"移交对账：{previous or '未认领'} → {desired}" if previous or desired != svc.user.id else "认领对账",
                   svc.user.id)
    await svc.session.flush()
    return run


async def accept_manual_work(svc, run):
    if run.is_seed or not run.sys_code:
        return
    task = await DatabaseReconcileScheduler(svc.session).ensure(run)
    if task.assignee_code and (not human(svc.user) or task.assignee_code != svc.user.id):
        raise Conflict("该动作已由其他成员认领，请先移交对账", code="RECONCILE_ASSIGNED")
    if not task.assignee_code and human(svc.user):
        task.assignee_code, task.assigned_at = svc.user.id, clock.now()
        await svc._log(run, "接手对账", svc.user.id)
    return task
