"""R2 我的页面写接口 P2、P4–P10（qa-api §4），挂在 qa router 上（router.py 末尾 include）。

单独成文件是为了跟 qa-tuning 流的 router.py 改动不冲突；读接口 P1 / P3 / P11 / P12 仍在 router.py。
权限 [推断]：拥有者可做全部；共享成员「可编辑」可重命名 / 刷新 / 调整卡片 / 改刷新与订阅；
删除和改共享只有拥有者。其他人（含只读成员）对看得到的页面返回 403 NO_PERMISSION，看不到的 404。
"""

import csv
import io
import re
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, or_, select

from app.common.audit import audit
from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.context import ViewContextDep, check_writable
from app.common.ontology import require_ontology_id
from app.common.pagination import PageParams
from app.core import clock
from app.core.errors import AppError, DuplicateKey, EmptyInput, Forbidden, NotFound, VersionConflict
from app.core.schema import ApiModel, _tz, display_time
from app.db.dialects import get_adapter
from app.db.session import SessionDep
from app.modules.admin.models import SysRole, SysRoleMember, SysUser, UserStatus
from app.modules.ontology.models import OntologyMember, OntologyRoleBinding
from app.modules.qa import page_execution as execution
from app.modules.qa import repo as r
from app.modules.qa import service as svc
from app.modules.qa.models import (
    CardViz,
    PageSourceKind,
    PageStatus,
    QaPage,
    QaPageCard,
    QaPageShareMember,
    QaPageSubscription,
    QaSession,
    QaTemplate,
    QaTemplateCard,
    QaTurn,
    ShareMode,
    SharePerm,
    SubChannel,
    SubWhen,
    TurnKind,
    TurnStatus,
)
from app.modules.qa.schemas import PageFullOut, ShareOut, SubOut, WorkshopConfig, WorkshopWidgets, check_workshop_widgets
from app.modules.qa.workshop_config import validate_config, visible_config, workshop_catalog

pages = APIRouter(dependencies=[Depends(require_func("qa-pages", "view"))])

DEFAULT_REFRESH = {"freq": "手动", "time": "--", "onFail": "保留上次结果"}

# ---------------------------------------------------------------- 入参 / 出参


class RefreshPlanIn(ApiModel):
    freq: Literal["每小时", "每天", "每周", "每月", "手动"]
    time: str = Field(max_length=8)
    weekday: Literal["周一", "周二", "周三", "周四", "周五", "周六", "周日"] | None = None
    monthday: int | None = Field(default=None, ge=1, le=31)
    on_fail: Literal["保留上次结果", "标记失败并通知"] = "保留上次结果"

    @model_validator(mode="after")
    def valid_time(self):
        if self.freq not in ("手动", "每小时") and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", self.time):
            raise ValueError("刷新时间须为有效的 HH:MM")
        if self.freq == "每周" and self.weekday is None:
            raise ValueError("每周刷新须选择星期")
        if self.freq == "每月" and self.monthday is None:
            raise ValueError("每月刷新须选择日期")
        return self

    def plan(self) -> dict[str, Any]:
        out: dict[str, Any] = {"freq": self.freq, "time": self.time}
        if self.weekday is not None:
            out["weekday"] = self.weekday
        if self.monthday is not None:
            out["monthday"] = self.monthday
        out["onFail"] = self.on_fail
        return out


class TplRef(ApiModel):
    id: str
    caliber: str = ""
    refresh: RefreshPlanIn | None = None


class PageCreateIn(ApiModel):
    name: str = Field(min_length=1, max_length=30)
    scope: str | None = Field(default=None, max_length=60)
    template: TplRef | None = None
    source_session_id: str | None = Field(default=None, min_length=1, max_length=64)
    page_type: Literal["report", "workshop"] = "report"
    workshop: WorkshopConfig | None = None

    @model_validator(mode="after")
    def compatible_source(self):
        if (self.page_type == "workshop") != (self.workshop is not None):
            raise ValueError("创建操作页时须提供编排配置")
        if self.workshop is not None and (self.template or self.source_session_id):
            raise ValueError("模板、问数报告和操作页编排须选择一种创建来源")
        return self


class WorkshopUpdate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    lock_version: int = Field(ge=1, strict=True)
    workshop: WorkshopConfig


class WorkshopLayoutUpdate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    lock_version: int = Field(ge=1, strict=True)
    widgets: WorkshopWidgets

    @field_validator("widgets")
    @classmethod
    def valid_widgets(cls, widgets):
        check_workshop_widgets(widgets)
        return widgets


class PageRenameIn(ApiModel):
    name: str = Field(min_length=1, max_length=30)


class RefreshOut(ApiModel):
    last_refresh: str | None = None
    data_as_of: str | None = None
    status: str
    status_note: str | None = None


class PinIn(ApiModel):
    turn_id: str
    table_id: str | None = None
    chart_id: str | None = None
    title: str = Field(min_length=1, max_length=60)


class CardsOrderIn(ApiModel):
    order: list[str]


class CardsOut(ApiModel):
    cards: list[dict[str, Any]]
    removed: list[str]


class SubIn(ApiModel):
    on: bool
    channel: Literal["邮件", "企业微信", "站内信"]
    receivers: list[str] = Field(default_factory=list, max_length=200)
    when: Literal["每次刷新后", "每周一 09:00", "每天 09:00"]
    only_changed: bool = False


class ScheduleIn(ApiModel):
    refresh: RefreshPlanIn
    sub: SubIn


class ScheduleOut(ApiModel):
    refresh: dict[str, Any]
    sub: SubOut
    next_run: str
    schedule_timezone: str


class MemberIn(ApiModel):
    user_id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(default="", max_length=64)
    dept: str | None = None
    perm: Literal["可查看", "可编辑"] = "可查看"


class ShareIn(ApiModel):
    mode: Literal["仅自己", "指定成员", "所在部门"]
    members: list[MemberIn] = Field(default_factory=list, max_length=200)
    link: bool = False
    allow_export: bool = True
    lock_version: int = Field(ge=1)


class ShareSaveOut(ShareOut):
    link_url: str | None = None
    new_viewers: list[str] = []
    new_grants: list[str] = []
    lock_version: int


# ---------------------------------------------------------------- 小工具


async def _load(session, user, ctx, pid: str, need: Literal["edit", "owner"]) -> tuple[int, QaPage]:
    check_writable(ctx.ver, ctx.preview_as)
    user = await execution.current_viewer(session, user)
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前本体工作空间为只读权限")
    await get_adapter(session).xact_lock(session, f"qa.page.edit.{pid}")
    pk, u, _ = await svc.effective_viewer(session, user, ctx)
    repo = r.PageRepo(session)
    p = await repo.detail(pid)
    if p is None or not await repo.is_visible(p.id, repo.visible_clause(pk, u.dept, include_shared=True)):
        raise NotFound("页面不存在", details={"id": pid})
    if p.owner_id == pk:
        return pk, p
    if need == "edit" and any(m.user_id == pk and m.perm == SharePerm.edit for m in p.members):
        return pk, p
    raise Forbidden(
        "只有页面拥有者" + ("或可编辑成员" if need == "edit" else "") + "能这样做", details={"id": pid}
    )


async def workshop_viewer(session, user, ctx):
    actor = await execution.current_viewer(session, user)
    pk, account, viewer = await svc.effective_viewer(session, actor, ctx)
    check_func(viewer, "qa-pages", "view")
    session.info["governance_user"] = viewer
    return pk, account, viewer


async def visible_workshop_page(session, user, ctx, pid):
    pk, account, viewer = await workshop_viewer(session, user, ctx)
    repo = r.PageRepo(session)
    page = await repo.detail(pid)
    if page is None or page.workshop is None or not await repo.is_visible(
        page.id, repo.visible_clause(pk, account.dept, include_shared=True)
    ):
        raise NotFound("操作页不存在或不可访问")
    return page, viewer


async def _out(session, pid: str, user, ctx) -> PageFullOut:
    session.expire_all()  # 关系集合重新加载（cards / members / subscription）
    p = await r.PageRepo(session).detail(pid)
    assert p is not None
    return await svc.page_view_out(session, p, user, ctx)


async def _check_name(session, owner_pk: int, name: str, exclude_pk: int | None = None) -> None:
    stmt = select(QaPage.id).where(QaPage.owner_id == owner_pk, QaPage.name == name)
    if exclude_pk is not None:
        stmt = stmt.where(QaPage.id != exclude_pk)
    if await session.scalar(stmt):
        raise DuplicateKey(f"已有同名页面「{name}」", details={"field": "name", "value": name})


def _status_of(cards: list[QaPageCard]) -> tuple[PageStatus, str | None]:
    pend = next((c.pending_cr for c in cards if c.pending_cr), None)
    return (PageStatus.caliber_pending, pend) if pend else (PageStatus.ok, None)


_WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def next_run(plan: dict[str, Any], now: datetime | None = None) -> datetime | None:
    """按 now() 算下次刷新 [推断]：手动 → None；时间文字不是 HH:MM（如「整点」）按 00 分。"""
    now = (now or clock.now()).astimezone(_tz())
    freq = plan.get("freq")
    if freq == "手动":
        return None
    if freq == "每小时":
        return now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(plan.get("time") or ""))
    hh, mm = (int(m[1]), int(m[2])) if m else (8, 0)
    at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if freq == "每周":
        wd = _WEEK.index(plan["weekday"]) if plan.get("weekday") in _WEEK else 0
        at += timedelta(days=(wd - now.weekday()) % 7)
        return at if at > now else at + timedelta(days=7)
    if freq == "每月":
        day = int(plan.get("monthday") or 1)
        y, mo = now.year, now.month
        for _ in range(13):
            try:
                cand = at.replace(year=y, month=mo, day=day)
            except ValueError:  # 本月没有这一天，顺延下月
                cand = None
            if cand and cand > now:
                return cand
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        return None
    return at if at > now else at + timedelta(days=1)  # 每天


def _next_code(codes: list[str]) -> str:
    nums = [int(c[1:]) for c in codes if re.fullmatch(r"P\d+", c)]
    return f"P{(max(nums) if nums else 0) + 1:03d}"


# ---------------------------------------------------------------- P2


@pages.post(
    "/pages",
    status_code=201,
    response_model=PageFullOut,
    response_model_exclude_none=True,
    summary="P2 新建页面",
)
async def create_page(body: PageCreateIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    return await _create_page(body, session, user, ctx)


async def create_workshop_page(session, user, ctx, name, workshop, source_ref=None):
    body = PageCreateIn(name=name, page_type="workshop", workshop=workshop)
    return await _create_page(body, session, user, ctx, source_ref=source_ref)


async def _create_page(body, session, user, ctx, *, source_ref=None, definition_only=False):
    check_writable(ctx.ver, ctx.preview_as)
    user = await execution.current_viewer(session, user)
    if user.ontology_role not in ("owner", "editor"):
        raise Forbidden("当前本体工作空间为只读权限")
    if body.scope not in (None, "", "当前数据权限"):
        raise execution.unavailable("页面不能以范围名称替换原卡片查询条件")
    pk, _ = await svc.effective_user(session, user, ctx)
    name = body.name.strip()
    if not name:
        raise EmptyInput("页面名称不能为空", details={"field": "name"})
    await get_adapter(session).xact_lock(session, "qa.page.code")
    await _check_name(session, pk, name)
    code = _next_code(list((await session.scalars(select(QaPage.code))).all()))
    now = clock.now()
    p = QaPage(
        code=code,
        owner_id=pk,
        name=name,
        scope="原卡片条件 · 当前数据权限",
        source_kind=PageSourceKind.manual,
        source_ref="手动新建",
        status=PageStatus.ok,
        refresh=dict(DEFAULT_REFRESH),
        last_refresh=None,
        data_as_of=None,
        share_mode=ShareMode.private,
        share_link=False,
        allow_export=True,
        views=0,
    )
    if body.workshop is not None:
        validate_config(body.workshop, await workshop_catalog(session, user, launch=False))
        p.workshop = body.workshop.model_dump(by_alias=True, mode="json", exclude_none=True)
        if source_ref:
            p.source_kind, p.source_ref = PageSourceKind.workbench, source_ref[:200]
    if body.template is not None:
        if body.source_session_id:
            raise execution.unavailable("不能同时从模板和会话创建页面")
        repo = r.TemplateRepo(session)
        t = (
            await session.scalars(repo.list_query(None, None).where(QaTemplate.code == body.template.id))
        ).first()
        if t is None:
            raise NotFound(repo.not_found_message, details={"id": body.template.id})
        if body.template.caliber or (body.template.refresh and body.template.refresh.freq != "手动"):
            raise execution.unavailable("模板须保留原卡片条件与口径，仅支持手动刷新")
        if body.scope not in (None, "", "当前数据权限"):
            raise execution.unavailable("模板不能用范围名称替换原查询条件")
        if t.workshop is not None:
            p.workshop = deepcopy(t.workshop)
            caches, permission = [{} for _ in t.cards], None
        else:
            caches, as_of = await execution.execute_cards(session, user, t.cards)
            permission = await execution.fingerprint(session, user)
            p.last_refresh, p.data_as_of = now, as_of
        p.source_kind, p.source_ref = PageSourceKind.template, f"模板「{t.name}」"
        p.cards = [
            QaPageCard(
                card_key=f"{code}-C{i}",
                sort_order=i,
                title=card.title,
                viz=card.viz,
                metric_name=card.metric_name,
                metric_code=card.metric_code,
                metric_version=card.metric_version,
                sem_plan=deepcopy(card.sem_plan),
                result_cache=cache,
                perm_fingerprint=permission,
            )
            for i, (card, cache) in enumerate(zip(t.cards, caches, strict=True), start=1)
        ]
        t.uses += 1
    if body.source_session_id:
        source = await session.scalar(
            select(QaSession).where(QaSession.code == body.source_session_id, QaSession.owner_id == pk)
        )
        if source is None:
            raise NotFound("会话不存在")
        turns = list(
            await session.scalars(
                select(QaTurn)
                .where(
                    QaTurn.session_id == source.id,
                    QaTurn.kind.in_((TurnKind.answer, TurnKind.empty)),
                    QaTurn.status == TurnStatus.done,
                    QaTurn.is_seed.is_(False),
                    or_(
                        (
                            (QaTurn.sql_text.is_not(None) | QaTurn.snapshot["answer"]["table"]["metricDrill"].is_not(None))
                            & QaTurn.release_id.is_not(None)
                            & QaTurn.answered_ver.is_not(None)
                        ),
                        QaTurn.snapshot["answer"]["vizBlocks"].is_not(None),
                    ),
                )
                .order_by(QaTurn.seq.desc())
                .limit(execution.MAX_CARDS)
            )
        )
        if not turns:
            raise execution.unavailable("会话没有真实成功查询，请先提问")
        turns.reverse()
        cards = []
        release = await execution.ReleaseRepo(session).latest()
        skipped = 0
        for turn in turns:
            try:
                options = await card_execution_from_turn(session, turn, release)
            except AppError as error:
                if error.code != "PAGE_EXECUTION_UNAVAILABLE":
                    raise
                skipped += 1
                continue
            i = len(cards) + 1
            cards.append(
                QaPageCard(
                    card_key=f"{code}-C{i}",
                    sort_order=i,
                    title=(turn.question or source.title)[:60],
                    source_turn_id=turn.id,
                    result_cache={},
                    **options,
                )
            )
        if not cards:
            raise execution.unavailable("会话没有与当前对象定义一致的真实查询，请重新提问")
        caches, as_of = await execution.execute_cards(session, user, cards)
        permission = await execution.fingerprint(session, user)
        for card, cache in zip(cards, caches, strict=True):
            card.result_cache, card.perm_fingerprint = cache, permission
        p.cards, p.source_kind, p.source_ref = cards, PageSourceKind.workbench, f"会话「{source.title}」" + (f" · 跳过 {skipped} 条版本不兼容回答" if skipped else "")
        p.last_refresh, p.data_as_of = now, as_of
    p.next_run = next_run(p.refresh, now)
    p.subscription = QaPageSubscription(
        enabled=False,
        channel=SubChannel.email,
        recipients=[],
        send_when=SubWhen.after_refresh,
        only_changed=False,
    )
    session.add(p)
    await session.flush()
    await audit(
        session,
        user,
        action="qa.page.create",
        target=code,
        detail={"name": name, "template": body.template and body.template.id},
    )
    return code if definition_only else await _out(session, code, user, ctx)


@pages.get("/workshop/catalog")
async def workshop_resources(request: Request, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    _, _, viewer = await workshop_viewer(session, user, ctx)
    catalog = await workshop_catalog(session, viewer, request, launch=not ctx.read_only)
    if ctx.read_only:
        catalog["actions"] = [{**action, "canExecute": False} for action in catalog["actions"]]
    return catalog


@pages.put("/pages/{pid}/workshop", response_model=PageFullOut, response_model_exclude_none=True)
async def save_workshop(pid: str, body: WorkshopUpdate | WorkshopLayoutUpdate,
                        session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    await store_workshop(pid, body, session, user, ctx)
    return await _out(session, pid, user, ctx)


async def store_workshop(pid, body, session, user, ctx):
    pk, page = await _load(session, user, ctx, pid, "edit")
    if body.lock_version != page.lock_version:
        raise VersionConflict(details={"expected": body.lock_version, "actual": page.lock_version})
    if isinstance(body, WorkshopLayoutUpdate):
        if page.workshop is None:
            raise NotFound("操作页不存在", details={"id": pid})
        page.workshop = {**page.workshop, "widgets": body.widgets}
    else:
        catalog = await workshop_catalog(session, user, launch=False)
        if page.workshop is not None:
            owns_scope = page.owner_id == pk and page.source_kind != PageSourceKind.template
            _, hidden = await visible_config(session, user, page.workshop, owner=owns_scope, catalog=catalog)
            if hidden:
                raise Forbidden("当前账号只能调整页面组件，无法替换受限的页面配置")
        validate_config(body.workshop, catalog)
        page.workshop = body.workshop.model_dump(by_alias=True, mode="json", exclude_none=True)
    await session.flush()
    await audit(session, user, action="qa.page.workshop", target=pid, detail={"widgets": page.workshop["widgets"]})
    return page


# ---------------------------------------------------------------- P4 / P5 / P6


@pages.patch(
    "/pages/{pid}", response_model=PageFullOut, response_model_exclude_none=True, summary="P4 重命名页面"
)
async def rename_page(
    pid: str, body: PageRenameIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    _, p = await _load(session, user, ctx, pid, "edit")
    name = body.name.strip()
    if not name:
        raise EmptyInput("页面名称不能为空", details={"field": "name"})
    if name != p.name:
        await _check_name(session, p.owner_id, name, exclude_pk=p.id)
        old, p.name = p.name, name
        await session.flush()
        await audit(session, user, action="qa.page.rename", target=pid, detail={"from": old, "to": name})
    return await _out(session, pid, user, ctx)


@pages.delete("/pages/{pid}", status_code=204, summary="P5 删除页面")
async def delete_page(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    _, p = await _load(session, user, ctx, pid, "owner")
    name = p.name
    await session.delete(p)  # 卡片 / 成员 / 订阅级联；定时刷新随页面消失；会话原始回答不动
    await session.flush()
    await audit(session, user, action="qa.page.delete", target=pid, detail={"name": name})
    return Response(status_code=204)


@pages.post(
    "/pages/{pid}:refresh",
    response_model=PageFullOut,
    response_model_exclude_none=True,
    summary="P6 立即刷新",
)
async def refresh_page(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.qa.page_schedule import _card_values, emit_refresh_subscription
    from app.modules.notifications.service import dispatch_page_subscription

    _, p = await _load(session, user, ctx, pid, "edit")
    actor = await execution.current_viewer(session, user)
    before, at = _card_values(p), clock.now()
    ok = False
    try:
        successes, failures = await execution.refresh_compatible_cards(session, actor, p.cards)
        if not successes:
            raise execution.unavailable(failures[0][1] if failures else "没有可刷新的卡片")
    except AppError as error:
        p.status, p.status_note = PageStatus.refresh_failed, error.message
    else:
        p.status, p.status_note = _status_of(p.cards) if not failures else (PageStatus.refresh_failed, f"{len(failures)} 张卡片未刷新：{failures[0][1]}")
        p.last_refresh, p.data_as_of = at, min(row[3] for row in successes)
        ok = not failures
    delivery = await emit_refresh_subscription(session, p, actor, at, before=before, ok=ok)
    dispatched = await dispatch_page_subscription(session, pid, defer_paused=True) if delivery is not None else None
    await session.flush()
    await audit(
        session,
        user,
        action="qa.page.refresh",
        target=pid,
        detail={"status": p.status.value, "cards": len(p.cards)},
    )
    result = await _out(session, pid, actor, ctx)
    result.subscription_dispatch = dispatched
    return result


@pages.post("/pages/{pid}/subscription:dispatch", summary="重试本页站内订阅通知")
async def dispatch_subscription(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.modules.notifications.service import dispatch_page_subscription

    await _load(session, user, ctx, pid, "owner")
    result = await dispatch_page_subscription(session, pid)
    await audit(session, user, action="qa.page.subscription.dispatch", target=pid,
                detail={key: result[key] for key in ("processed", "delivered", "deferred")})
    return result


# ---------------------------------------------------------------- P7 固定到页面


_VER = re.compile(r"^(.*?)\s*v(\d+)$")


def _metric_of(label: str | None) -> tuple[str, int | None]:
    m = _VER.match((label or "").strip())
    return (m[1], int(m[2])) if m else ((label or "").strip(), None)


_VIZ_BLOCK_TO_CARD_VIZ = {
    "metric_tree": CardViz.metric_tree,
    "metric_network": CardViz.metric_network,
    "metric_container_map": CardViz.metric_container_map,
    "timeseries": CardViz.timeseries,
}


def _select_turn_viz_block(ans: dict[str, Any], table_id: str | None = None) -> dict[str, Any] | None:
    blocks = ans.get("vizBlocks")
    if not isinstance(blocks, list) or not blocks:
        return None
    pinnable = [
        b for b in blocks
        if isinstance(b, dict) and b.get("kind") in _VIZ_BLOCK_TO_CARD_VIZ and isinstance(b.get("query"), dict)
    ]
    if not pinnable:
        return None
    if table_id:
        if table_id.startswith("viz:"):
            idx_str = table_id[4:]
            if idx_str.isdigit() and 0 <= int(idx_str) < len(blocks):
                cand = blocks[int(idx_str)]
                if isinstance(cand, dict) and cand.get("kind") in _VIZ_BLOCK_TO_CARD_VIZ and isinstance(cand.get("query"), dict):
                    return cand
        for b in pinnable:
            if b.get("kind") == table_id:
                return b
        return None
    return pinnable[0]


def card_from_turn(t: QaTurn, title: str, *, table_id: str | None = None) -> dict[str, Any]:
    """把回答中持久化的结果表或可视化块冻结为卡片。"""
    ans = (t.snapshot or {}).get("answer") or {}
    card = ans.get("card")
    plan = {
        "question": t.question,
        "basis": ans.get("basis"),
        "period": ans.get("period"),
        "region": ans.get("region"),
    }
    viz_block = _select_turn_viz_block(ans, table_id=table_id)
    if viz_block is not None and (table_id or not ans.get("table")):
        return {
            "viz": _VIZ_BLOCK_TO_CARD_VIZ[viz_block["kind"]],
            "metric_name": None,
            "metric_code": None,
            "metric_version": None,
            "sem_plan": plan,
            "result_cache": {},
        }
    if card in {"main", "store"} and not ans.get("table"):
        raise AppError(
            "这一轮未保存真实结果表，请重新提问后固定",
            code="TURN_NOT_PINNABLE",
            status_code=422,
            details={"turnId": t.code},
        )
    res = svc.turn_result(t)
    if res is None:
        if viz_block is not None:
            return {
                "viz": _VIZ_BLOCK_TO_CARD_VIZ[viz_block["kind"]],
                "metric_name": None,
                "metric_code": None,
                "metric_version": None,
                "sem_plan": plan,
                "result_cache": {},
            }
        raise AppError(
            "这一轮回答没有可固定的结果",
            code="TURN_NOT_PINNABLE",
            status_code=422,
            details={"turnId": t.code},
        )
    cols, rows, _ = res
    name, ver = _metric_of(ans.get("metric") or (ans.get("basis") or {}).get("指标"))
    keys = [c["key"] for c in cols]
    vkey = next((c["key"] for c in cols if c.get("align") == "right"), keys[1] if len(keys) > 1 else None)
    top = [[str(x.get(keys[0], "")), str(x.get(vkey, ""))] for x in rows[:5]] if keys and vkey else []
    return {
        "viz": CardViz.table,
        "metric_name": name or None,
        "metric_code": None,
        "metric_version": ver,
        "sem_plan": plan,
        "result_cache": {"rows": top},
    }


async def card_execution_from_turn(session, turn, release, *, table_id=None):
    ans = (turn.snapshot or {}).get("answer") or {}
    viz_block = _select_turn_viz_block(ans, table_id=table_id)
    if viz_block is not None and (table_id or not ans.get("table")):
        kind = viz_block["kind"]
        card_viz = _VIZ_BLOCK_TO_CARD_VIZ[kind]
        if kind in ("metric_tree", "metric_network", "metric_container_map"):
            exec_plan = {
                "kind": execution.METRIC_SYSTEM_PLAN_KIND,
                "query": deepcopy(viz_block["query"]),
                **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
            }
            execution.metric_system_query(exec_plan)
            return {"viz": card_viz, "sem_plan": {"execution": exec_plan}}
        exec_plan = {
            "kind": execution.TIMESERIES_PLAN_KIND,
            "query": deepcopy(viz_block["query"]),
            **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
        }
        execution.timeseries_query(exec_plan)
        return {"viz": card_viz, "sem_plan": {"execution": exec_plan}}

    original = await execution.ReleaseRepo(session).by_ver(turn.answered_ver) if turn.answered_ver else None
    table = ans.get("table") or {}
    metric_plan = execution.metric_plan_from_turn(turn, original, table_id=table_id)
    if metric_plan is not None:
        metric_id, query = execution.metric_query(metric_plan)
        version = int(query.metric_version[1:])
        scalar = query.snapshot and not query.group_by and len(table.get("items") or []) == 1
        return {"viz": CardViz.kpi if scalar else CardViz.table, "metric_code": metric_id,
                "metric_version": version if version <= 2**31 - 1 else None,
                "sem_plan": {"execution": deepcopy(metric_plan)}}
    sql_plan = await execution.turn_plan(session, turn, release)
    proofs = table.get("metricDrill") or {}
    anchors = {key: value for key, value in proofs.items()
               if isinstance(value, dict) and value.get("sourceColumns") and not value.get("executionId")}
    return {"viz": CardViz.table, "sem_plan": {
        "execution": deepcopy(sql_plan), **({"metricColumns": deepcopy(anchors)} if anchors else {})}}


async def add_page_card(session, page, user, **fields):
    if len(page.cards) >= execution.MAX_CARDS:
        raise execution.unavailable(f"一个页面最多{execution.MAX_CARDS}张卡片")
    pid = page.code
    nums = [int(match[1]) for card in page.cards if (match := re.fullmatch(rf"{re.escape(pid)}-C(\d+)", card.card_key))]
    key = f"{pid}-C{(max(nums) if nums else 0) + 1}"
    order = max((card.sort_order for card in page.cards), default=0) + 1
    card = QaPageCard(card_key=key, sort_order=order, **fields)
    actor = await execution.current_viewer(session, user)
    caches, as_of = await execution.execute_cards(session, actor, [card])
    card.result_cache = caches[0]
    card.perm_fingerprint = await execution.fingerprint(session, actor)
    page.cards.append(card)
    page.scope = "原卡片条件 · 当前数据权限"
    page.last_refresh, page.data_as_of = clock.now(), as_of
    if page.status != PageStatus.refresh_failed:
        page.status, page.status_note = _status_of(page.cards)
    await session.flush()
    return key


@pages.post(
    "/pages/{pid}/cards",
    status_code=201,
    response_model=PageFullOut,
    response_model_exclude_none=True,
    summary="P7 固定到页面",
)
async def pin_card(pid: str, body: PinIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    if not body.title.strip():
        raise EmptyInput("卡片标题不能为空", details={"field": "title"})
    await get_adapter(session).xact_lock(session, f"qa.page.cards.{pid}")
    pk, p = await _load(session, user, ctx, pid, "edit")
    t = await session.scalar(
        select(QaTurn)
        .join(QaSession, QaTurn.session_id == QaSession.id)
        .where(QaTurn.code == body.turn_id, QaSession.owner_id == pk)
    )
    if t is None:
        raise NotFound("轮次不存在", details={"id": body.turn_id})
    f = card_from_turn(t, body.title, table_id=body.table_id)
    release = await execution.ReleaseRepo(session).latest()
    f.update(await card_execution_from_turn(session, t, release, table_id=body.table_id))
    key = await add_page_card(session, p, user, title=body.title.strip(), source_turn_id=t.id, **f)
    await audit(session, user, action="qa.page.pin", target=pid, detail={"turn": body.turn_id, "card": key})
    return await _out(session, pid, user, ctx)


_CARD_VIZ_ALIASES: dict[str, CardViz] = {
    "指标卡": CardViz.kpi,
    "单值卡": CardViz.kpi,
    "kpi": CardViz.kpi,
    "折线图": CardViz.line,
    "line": CardViz.line,
    "柱状图": CardViz.bar,
    "bar": CardViz.bar,
    "表格": CardViz.table,
    "table": CardViz.table,
    "指标树": CardViz.metric_tree,
    "metric_tree": CardViz.metric_tree,
    "指标网络": CardViz.metric_network,
    "metric_network": CardViz.metric_network,
    "指标容器图": CardViz.metric_container_map,
    "metric_container_map": CardViz.metric_container_map,
    "时序图": CardViz.timeseries,
    "timeseries": CardViz.timeseries,
}

_ALL_VIZ_LITERAL = Literal[
    "指标卡", "单值卡", "表格", "折线图", "柱状图",
    "kpi", "table", "line", "bar",
    "指标树", "指标网络", "指标容器图", "时序图",
    "metric_tree", "metric_network", "metric_container_map", "timeseries",
]


def _resolve_card_viz(raw: str | None, *, default: CardViz) -> CardViz:
    if raw is None:
        return default
    hit = _CARD_VIZ_ALIASES.get(str(raw).strip())
    if hit is None:
        raise AppError("不支持的卡片可视化形态", code="VALIDATION_FAILED", status_code=422)
    return hit


class PinVizCardIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=60)
    viz: _ALL_VIZ_LITERAL
    query: dict[str, Any] = Field(default_factory=dict)


@pages.post(
    "/pages/{pid}/viz-cards",
    status_code=201,
    response_model=PageFullOut,
    response_model_exclude_none=True,
    summary="固定指标体系、时序图或指标可视化卡片到页面",
)
async def pin_viz_card(
    pid: str, body: PinVizCardIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    from app.modules.static.metric_execution_contract import resolve_metric_revision

    title = body.title.strip()
    if not title:
        raise EmptyInput("卡片标题不能为空", details={"field": "title"})
    await get_adapter(session).xact_lock(session, f"qa.page.cards.{pid}")
    _, page = await _load(session, user, ctx, pid, "edit")
    release = await execution.ReleaseRepo(session).latest()
    viz_enum = _resolve_card_viz(body.viz, default=CardViz.metric_tree)
    query_copy = deepcopy(body.query)
    extra_fields: dict[str, Any] = {}
    if viz_enum.value in execution.METRIC_SYSTEM_VIZ:
        query_copy.setdefault("mode", execution.VIZ_TO_SYSTEM_MODE[viz_enum.value])
        plan = {
            "kind": execution.METRIC_SYSTEM_PLAN_KIND,
            "query": query_copy,
            **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
        }
        execution.metric_system_query(plan)
    elif viz_enum == CardViz.timeseries:
        plan = {
            "kind": execution.TIMESERIES_PLAN_KIND,
            "query": query_copy,
            **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
        }
        execution.timeseries_query(plan)
    else:
        if release is None:
            raise execution.unavailable("当前本体没有可执行版本")
        metric_id = str(query_copy.get("metricId") or query_copy.get("metric_id") or "").strip()
        metric_version = str(query_copy.get("metricVersion") or query_copy.get("metric_version") or "").strip()
        if not metric_id or not metric_version or not re.fullmatch(r"v[1-9][0-9]{0,14}", metric_version):
            raise AppError("标准指标可视化卡片须提供有效的 metricId 和 metricVersion", code="VALIDATION_FAILED", status_code=422)
        metric = await resolve_metric_revision(session, user, metric_id, metric_version)
        period = str(query_copy.get("period") or ("day" if viz_enum in (CardViz.line, CardViz.bar) else "none"))
        snapshot = bool(query_copy["snapshot"]) if "snapshot" in query_copy else (period == "none")
        m_query: dict[str, Any] = {
            "metricVersion": metric_version,
            "snapshot": snapshot,
            "period": period if period in ("none", "day", "week", "month") else "day",
            "groupBy": list(query_copy.get("groupBy") or []),
        }
        if isinstance(query_copy.get("filters"), dict) and query_copy["filters"]:
            m_query["filters"] = deepcopy(query_copy["filters"])
        if not snapshot:
            m_query["days"] = int(query_copy.get("days") or 90)
        plan = {
            "kind": execution.METRIC_PLAN_KIND,
            "metricId": metric["id"],
            "query": m_query,
            "releaseId": release.id,
            "releaseVer": release.ver,
        }
        number = int(metric_version[1:])
        name = metric.get("name") or metric["id"]
        extra_fields.update(
            metric_name=name[:64],
            metric_code=metric["id"],
            metric_version=number if number <= 2**31 - 1 else None,
        )
    key = await add_page_card(
        session,
        page,
        user,
        title=title,
        viz=viz_enum,
        sem_plan={"execution": plan},
        result_cache={},
        **extra_fields,
    )
    await audit(session, user, action="qa.page.pin_viz", target=pid, detail={"viz": viz_enum.value, "card": key})
    return await _out(session, pid, user, ctx)


class PinMetricIn(ApiModel):
    model_config = ConfigDict(extra="forbid")
    viz: _ALL_VIZ_LITERAL | None = None
    title: str | None = Field(default=None, max_length=60)
    metric_id: str | None = Field(default=None, min_length=1, max_length=64)
    metric_version: str | None = Field(default=None, pattern=r"^v[1-9][0-9]{0,14}$")
    period: Literal["none", "day", "week", "month"] = "none"
    root_metric_code: str | None = Field(default=None, max_length=64)
    container_codes: list[str] | None = Field(default=None, max_length=32)
    timeseries_spec: dict[str, Any] | None = None


@pages.post("/pages/{pid}/metric-cards", status_code=201, response_model=PageFullOut,
            response_model_exclude_none=True)
async def pin_metric_card(pid: str, body: PinMetricIn, session: SessionDep, user: CurrentUserDep,
                          ctx: ViewContextDep):
    from app.modules.static.metric_execution_contract import resolve_metric_revision

    await get_adapter(session).xact_lock(session, f"qa.page.cards.{pid}")
    _, page = await _load(session, user, ctx, pid, "edit")
    release = await execution.ReleaseRepo(session).latest()
    snapshot = body.period == "none"
    viz_enum = _resolve_card_viz(body.viz, default=CardViz.kpi if snapshot else CardViz.table)

    if viz_enum.value in execution.METRIC_SYSTEM_VIZ:
        query_copy: dict[str, Any] = {
            "mode": execution.VIZ_TO_SYSTEM_MODE[viz_enum.value],
        }
        if body.root_metric_code or body.metric_id:
            query_copy["rootMetricCode"] = body.root_metric_code or body.metric_id
        if body.container_codes:
            query_copy["containerCodes"] = list(body.container_codes)
        if body.period != "none":
            query_copy["period"] = body.period
        plan = {
            "kind": execution.METRIC_SYSTEM_PLAN_KIND,
            "query": query_copy,
            **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
        }
        execution.metric_system_query(plan)
        card_title = (body.title or "").strip()[:60] or viz_enum.value
        key = await add_page_card(
            session,
            page,
            user,
            title=card_title,
            viz=viz_enum,
            sem_plan={"execution": plan},
            result_cache={},
        )
        await audit(session, user, action="qa.page.pin_viz", target=pid, detail={"viz": viz_enum.value, "card": key})
        return await _out(session, pid, user, ctx)

    if viz_enum == CardViz.timeseries:
        if not isinstance(body.timeseries_spec, dict) or not body.timeseries_spec:
            raise AppError("时序图卡片须提供 timeseriesSpec 配置", code="VALIDATION_FAILED", status_code=422)
        plan = {
            "kind": execution.TIMESERIES_PLAN_KIND,
            "query": deepcopy(body.timeseries_spec),
            **({"releaseId": release.id, "releaseVer": release.ver} if release is not None else {}),
        }
        execution.timeseries_query(plan)
        card_title = (body.title or "").strip()[:60] or str(body.timeseries_spec.get("pathOrTable") or "时序图")[:60]
        key = await add_page_card(
            session,
            page,
            user,
            title=card_title,
            viz=viz_enum,
            sem_plan={"execution": plan},
            result_cache={},
        )
        await audit(session, user, action="qa.page.pin_viz", target=pid, detail={"viz": viz_enum.value, "card": key})
        return await _out(session, pid, user, ctx)

    if not body.metric_id or not body.metric_version:
        raise AppError("固定指标卡片须提供 metricId 和 metricVersion", code="VALIDATION_FAILED", status_code=422)
    if release is None:
        raise execution.unavailable("当前本体没有可执行版本")
    metric = await resolve_metric_revision(session, user, body.metric_id, body.metric_version)
    query: dict[str, Any] = {"metricVersion": body.metric_version, "snapshot": snapshot, "period": body.period, "groupBy": []}
    if not snapshot:
        query["days"] = 90
    plan = {"kind": execution.METRIC_PLAN_KIND, "metricId": metric["id"], "query": query,
            "releaseId": release.id, "releaseVer": release.ver}
    number = int(body.metric_version[1:])
    name = metric.get("name") or metric["id"]
    card_title = (body.title or "").strip()[:60] or name[:60]
    key = await add_page_card(session, page, user, title=card_title, metric_name=name[:64], metric_code=metric["id"],
                              metric_version=number if number <= 2**31 - 1 else None, viz=viz_enum,
                              sem_plan={"execution": plan}, result_cache={})
    await audit(session, user, action="qa.page.pin_metric", target=pid, detail={"metricId": metric["id"], "viz": viz_enum.value, "card": key})
    return await _out(session, pid, user, ctx)


# ---------------------------------------------------------------- P8 / P9 / P10


@pages.put(
    "/pages/{pid}/cards", response_model=CardsOut, response_model_exclude_none=True, summary="P8 调整卡片"
)
async def reorder_cards(
    pid: str, body: CardsOrderIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    _, p = await _load(session, user, ctx, pid, "edit")
    have = {c.card_key: c for c in p.cards}
    unknown = [k for k in body.order if k not in have]
    if unknown or len(set(body.order)) != len(body.order):
        raise AppError(
            "卡片顺序有误", code="VALIDATION_FAILED", status_code=422, details={"unknown": unknown}
        )
    removed = [k for k in have if k not in body.order]
    for k in removed:
        p.cards.remove(have[k])
    for i, k in enumerate(body.order, start=1):
        have[k].sort_order = i
    if p.status != PageStatus.refresh_failed:
        p.status, p.status_note = _status_of([have[k] for k in body.order])
    await session.flush()
    if removed:
        await audit(session, user, action="qa.page.cards", target=pid, detail={"removed": removed})
    out = await _out(session, pid, user, ctx)
    return CardsOut(cards=out.cards, removed=removed)


@pages.put("/pages/{pid}/schedule", response_model=ScheduleOut, summary="P9 刷新与订阅")
async def put_schedule(
    pid: str, body: ScheduleIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    from app.core.config import get_settings

    _, p = await _load(session, user, ctx, pid, "owner")
    if body.refresh.on_fail != "保留上次结果":
        raise execution.unavailable("刷新失败通知尚未配置，请选择保留上次结果")
    if body.refresh.freq != "手动":
        available, reason = await execution.template_capability(session, p)
        if not available:
            raise execution.unavailable(reason or "页面没有可执行卡片，不能开启自动刷新")
    if body.sub.on:
        if body.sub.channel != "站内信":
            raise execution.unavailable("当前仅支持站内信订阅")
        allowed_ids = {p.owner_id, *(member.user_id for member in p.members)}
        candidates = (
            await session.execute(_share_candidates(session).where(SysUser.id.in_(allowed_ids)))
        ).all()
        names: dict[str, set[int]] = {}
        for candidate in candidates:
            names.setdefault(candidate.name, set()).add(candidate.id)
        if any(len(names.get(name, set())) != 1 for name in body.sub.receivers):
            raise execution.unavailable("接收人须为当前有效的页面拥有者或共享成员，姓名必须唯一")
    p.refresh = body.refresh.plan()
    p.next_run = next_run(p.refresh)
    sub = p.subscription or QaPageSubscription(page_id=p.id)
    sub.enabled = body.sub.on
    sub.channel = SubChannel(body.sub.channel)
    sub.recipients = list(dict.fromkeys(body.sub.receivers))  # 人名软引用（同 seed）
    sub.send_when = SubWhen(body.sub.when)
    sub.only_changed = body.sub.only_changed
    if p.subscription is None:
        p.subscription = sub
    await session.flush()
    await audit(
        session,
        user,
        action="qa.page.schedule",
        target=pid,
        detail={"refresh": p.refresh, "sub": body.sub.on},
    )
    return ScheduleOut(
        refresh=p.refresh,
        sub=SubOut(
            on=sub.enabled,
            channel=sub.channel.value,
            receivers=list(sub.recipients),
            when=sub.send_when.value,
            only_changed=sub.only_changed,
        ),
        next_run=svc.fmt_min(p.next_run) or "不自动刷新",
        schedule_timezone=get_settings().display_tz,
    )


@pages.put(
    "/pages/{pid}/share", response_model=ShareSaveOut, response_model_exclude_none=True, summary="P10 共享"
)
async def put_share(pid: str, body: ShareIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    _, p = await _load(session, user, ctx, pid, "owner")
    if p.lock_version != body.lock_version:
        raise VersionConflict(details={"expected": body.lock_version, "actual": p.lock_version})
    mode = ShareMode(body.mode)
    if mode == ShareMode.members and not body.members:
        raise EmptyInput("指定成员共享时至少添加一位成员", details={"field": "members"})
    candidates = list(await session.execute(_share_candidates(session)))
    chosen = []
    for member in body.members if mode == ShareMode.members else []:
        matches = (
            [candidate for candidate in candidates if candidate.code == member.user_id]
            if member.user_id
            else [candidate for candidate in candidates if candidate.name == member.name]
        )
        if len(matches) != 1:
            raise AppError(
                "共享成员不存在、未授权或姓名不唯一，请重新选择", code="USER_NOT_FOUND", status_code=422
            )
        candidate = matches[0]
        if candidate.id == p.owner_id or any(item[0].id == candidate.id for item in chosen):
            raise AppError("共享成员不能包含本人或重复用户", code="VALIDATION_FAILED", status_code=422)
        if member.perm == "可编辑" and candidate.role == "viewer":
            raise Forbidden("所选成员在当前本体只有查看权限")
        chosen.append((candidate, member))
    if mode == ShareMode.dept and not p.owner.dept:
        raise execution.unavailable("页面拥有者未登记部门，不能按部门共享")
    old_mode, old_link, old_export = p.share_mode, p.share_link, p.allow_export
    old_members = {m.user.code for m in p.members}
    new_viewers: list[str] = []
    if mode == ShareMode.dept and old_mode != ShareMode.dept:
        new_viewers.append(f"{p.owner.dept or '所在部门'} 全体")
    if mode == ShareMode.members:
        new_viewers += [
            f"{candidate.name}（{member.perm}）"
            for candidate, member in chosen
            if old_mode != ShareMode.members or candidate.code not in old_members
        ]
    link = body.link and mode != ShareMode.private
    grants: list[str] = []
    if mode != ShareMode.private and link and not (old_mode != ShareMode.private and old_link):
        grants.append("开启页面链接：仍须是已授权共享成员或同部门用户")
    if mode != ShareMode.private and body.allow_export and not (old_mode != ShareMode.private and old_export):
        grants.append("允许导出：可见人能下载卡片明细")
    p.share_mode, p.share_link, p.allow_export = mode, link, body.allow_export
    p.updated_at = clock.now()  # Member-only edits must advance the optimistic version as well.
    p.members.clear()
    await session.flush()
    for candidate, member in chosen:
        p.members.append(
            QaPageShareMember(user_id=candidate.id, perm=SharePerm(member.perm), dept=candidate.dept)
        )
    await session.flush()
    await audit(
        session,
        user,
        action="qa.page.share",
        target=pid,
        detail={"mode": body.mode, "newViewers": new_viewers, "newGrants": grants},
    )
    out = await _out(session, pid, user, ctx)
    return ShareSaveOut(
        **out.share.model_dump(),
        link_url=f"/use/qa/pages?ontology={require_ontology_id(session)}&page_id={pid}" if link else None,
        new_viewers=new_viewers,
        new_grants=grants,
        lock_version=out.lock_version,
    )


def _share_candidates(session):
    return (
        select(SysUser.id, SysUser.code, SysUser.name, SysUser.dept, OntologyMember.role)
        .join(OntologyMember, OntologyMember.user_id == SysUser.id)
        .join(SysRoleMember, SysRoleMember.user_id == SysUser.id)
        .join(SysRole, SysRole.id == SysRoleMember.role_id)
        .join(OntologyRoleBinding, OntologyRoleBinding.role_id == SysRole.id)
        .where(
            SysUser.status == UserStatus.active,
            OntologyMember.ontology_id == require_ontology_id(session),
            OntologyRoleBinding.ontology_id == require_ontology_id(session),
            OntologyMember.role.in_(("owner", "editor", "viewer")),
            SysRole.func["qa-pages"].as_string().in_(("view", "manage")),
        )
        .distinct()
        .order_by(SysUser.code)
    )


@pages.get("/pages/{pid}/share-options")
async def share_options(
    pid: str,
    session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=100),
    kw: str = Query("", max_length=128),
):
    viewer = await execution.current_viewer(session, user)
    p = await r.PageRepo(session).detail(pid)
    if p is None or p.owner.code != viewer.id:
        raise NotFound("页面不存在")
    query = _share_candidates(session).where(SysUser.id != p.owner_id)
    if kw.strip():
        query = query.where(
            or_(
                func.strpos(SysUser.code, kw.strip()) > 0,
                func.strpos(SysUser.name, kw.strip()) > 0,
                func.strpos(SysUser.dept, kw.strip()) > 0,
            )
        )
    total = int(await session.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
    params = PageParams(page=page, size=size).clamp(total)
    rows = await session.execute(query.offset(params.offset).limit(params.size))
    return {
        "items": [
            {
                "userId": row.code,
                "name": row.name,
                "dept": row.dept,
                "canEdit": row.role in ("owner", "editor"),
            }
            for row in rows
        ],
        "total": total,
        "page": params.page,
        "size": params.size,
    }


class SaveTemplateIn(ApiModel):
    name: str = Field(min_length=1, max_length=60)
    scene: str = Field(default="我的模板", min_length=1, max_length=32)


@pages.post("/pages/{pid}:template", status_code=201)
async def save_as_template(
    pid: str, body: SaveTemplateIn, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep
):
    _, p = await _load(session, user, ctx, pid, "owner")
    can_create, reason = await execution.template_capability(session, p, include_workshop=True)
    if not can_create:
        raise execution.unavailable(reason)
    name, scene = body.name.strip(), body.scene.strip()
    if not name or not scene:
        raise EmptyInput("模板名称和场景不能为空")
    await get_adapter(session).xact_lock(session, "qa.template.code")
    if await session.scalar(select(QaTemplate.id).where(QaTemplate.name == name)):
        raise DuplicateKey("已有同名模板")
    template = QaTemplate(
        code=f"TPL-{uuid4().hex[:16]}",
        name=name,
        scene=scene,
        provider=user.name,
        official=False,
        uses=0,
        workshop=deepcopy(p.workshop),
        created_by=user.id,
        cards=[
            QaTemplateCard(
                card_key=f"C{i}",
                sort_order=i,
                title=card.title,
                viz=card.viz,
                sem_plan=deepcopy(card.sem_plan),
                metric_name=card.metric_name,
                metric_code=card.metric_code,
                metric_version=card.metric_version,
                result_cache={},
            )
            for i, card in enumerate(p.cards, start=1)
        ],
    )
    session.add(template)
    await session.flush()
    await audit(
        session, user, action="qa.page.template", target=template.code, detail={"page": pid, "name": name}
    )
    return {"id": template.code, "name": template.name}


@pages.get("/pages/{pid}/export")
async def export_page(pid: str, session: SessionDep, user: CurrentUserDep, ctx: ViewContextDep):
    from app.common.sql_guard import _real_tables, assert_single_select, governed_tables, normalize_read_identifiers
    from app.modules.governance.query_guard import check_sql
    from app.modules.qa.object_source import can_export_object

    pk, account, viewer = await svc.effective_viewer(session, user, ctx)
    viewer = await execution.current_viewer(session, viewer)
    repo = r.PageRepo(session)
    p = await repo.detail(pid)
    if p is None or not await repo.is_visible(
        p.id, repo.visible_clause(pk, account.dept, include_shared=True)
    ):
        raise NotFound("页面不存在")
    if ctx.read_only or (p.owner_id != pk and not p.allow_export):
        raise Forbidden("当前页面不允许导出")
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    governed = governed_tables(require_ontology_id(session), session)
    release = await execution.ReleaseRepo(session).latest()
    for card in p.cards:
        plan = await execution.validate_plan(card, release, session)
        if plan.get("kind") == execution.METRIC_PLAN_KIND:
            await execution.authorize_metric_export(session, viewer, plan)
            continue
        if plan.get("kind") == execution.METRIC_SYSTEM_PLAN_KIND:
            await execution.authorize_metric_system_export(session, viewer, plan)
            continue
        if plan.get("kind") == execution.TIMESERIES_PLAN_KIND:
            await execution.authorize_timeseries_access(session, viewer, plan, operation="export")
            continue
        tree = assert_single_select(plan["sql"])
        normalize_read_identifiers(tree, governed)
        await check_sql(session, viewer, tree, governed, output_operation="export")
        for table in _real_tables(tree):
            binding = governed.get(table.name)
            if binding is None or not await can_export_object(session, viewer, binding.object_type):
                raise Forbidden("没有卡片涉及对象的导出权限")
    cards = await execution.projected_cards(session, viewer, p, ctx, temporary=True)
    if not cards or any(card.get("denied") for card in cards):
        raise Forbidden("当前权限无法安全导出页面结果")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    from app.modules.admin.exports import csv_cell

    for card in cards:
        writer.writerow([csv_cell(card["title"])])
        writer.writerow(
            [
                "当前权限下的有界结果",
                f"最多{execution.ROW_LIMIT}行",
                "已截断" if card.get("truncated") else "未截断",
            ]
        )
        writer.writerow([csv_cell(column["title"]) for column in card.get("columns", [])])
        for row in card.get("items", []):
            writer.writerow([csv_cell(str(display_time(row.get(column["key"], ""), column.get("dataType"))))
                for column in card.get("columns", [])])
        writer.writerow([])
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="page-{p.id}.csv"',
            "Cache-Control": "no-store",
        },
    )


__all__ = ["card_from_turn", "next_run", "pages"]


class TemplateCardEdit(ApiModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=60)


TemplateId = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[^\x00]+$")]


class TemplateEdit(ApiModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    scene: str = Field(min_length=1, max_length=32)
    desc: str = Field(max_length=5000)
    lock_version: int = Field(ge=1, strict=True)
    cards: list[TemplateCardEdit] | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def valid_content(self):
        from app.modules.static.schemas import ItemIn

        self.name, self.scene = self.name.strip(), self.scene.strip()
        if not self.name or not self.scene:
            raise ValueError("模板名称和场景不能为空")
        if self.cards is not None:
            if len({card.key for card in self.cards}) != len(self.cards):
                raise ValueError("模板卡片不能重复")
            for card in self.cards:
                card.title = card.title.strip()
                if not card.title:
                    raise ValueError("卡片标题不能为空")
        ItemIn.jsonb_text(self.model_dump())
        return self


async def editable_template(session, user, tid, version):
    from app.core.errors import Conflict

    await get_adapter(session).xact_lock(session, "qa.template.code")
    row = (await session.scalars(r.TemplateRepo(session).list_query(None, None).where(
        QaTemplate.code == tid
    ).with_for_update().execution_options(populate_existing=True))).first()
    if row is None:
        raise NotFound("模板不存在")
    if not svc.can_manage_template(user, row):
        raise Forbidden("仅模板创建者或本体所有者可维护此模板")
    if row.lock_version != version:
        raise Conflict("模板已修改，请刷新后重新编辑", code="VERSION_CONFLICT")
    return row


@pages.put("/templates/{tid}")
async def update_template(
    tid: TemplateId, body: TemplateEdit, session: SessionDep, user: CurrentUserDep, request: Request
):
    from app.modules.admin.repo import insert_audit

    row = await editable_template(session, user, tid, body.lock_version)
    if await session.scalar(
        select(QaTemplate.id).where(QaTemplate.name == body.name, QaTemplate.id != row.id)
    ):
        raise DuplicateKey("已有同名模板")
    if body.cards is not None:
        existing = {card.card_key: card for card in row.cards}
        if any(card.key not in existing for card in body.cards):
            raise NotFound("模板卡片已变化，请刷新后编辑")
        cards = []
        for order, card in enumerate(body.cards):
            saved = existing[card.key]
            saved.title, saved.sort_order = card.title, order
            cards.append(saved)
        row.cards = cards
        # Card-only changes also advance the parent version.
        row.lock_version += 1
    row.name, row.scene, row.description = body.name, body.scene, body.desc
    await session.flush()
    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="编辑页面模板", target=tid,
                       ip=request.client.host if request.client else "", created_by=user.id)
    can_create, reason = await execution.template_capability(session, row, include_workshop=True)
    from app.modules.qa.schemas import TemplateOut

    return TemplateOut.model_validate({**svc.template_out(row), "can_manage": True,
                                      "can_create": can_create, "unavailable_reason": reason})


@pages.delete("/templates/{tid}", status_code=204)
async def delete_template(tid: TemplateId, session: SessionDep, user: CurrentUserDep, request: Request,
                          lock_version: int = Query(alias="lockVersion", ge=1)):
    from app.modules.admin.repo import insert_audit

    row = await editable_template(session, user, tid, lock_version)
    await session.delete(row)
    await session.flush()
    await insert_audit(session, actor=f"{user.name}（{user.id}）", action="删除页面模板", target=tid,
                       ip=request.client.host if request.client else "", created_by=user.id)
    return Response(status_code=204)
