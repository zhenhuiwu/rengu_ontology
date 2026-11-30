"""问数只读服务：ORM → 前端 mock 形状（字段、时间格式按 qa-api §9.3）。"""

import csv
import io
import zipfile
from datetime import datetime, time, timedelta
from typing import Any
from xml.sax.saxutils import escape

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.common.auth import CurrentUser, check_func, resolve_user, row_filter
from app.common.context import ViewContext
from app.common.ontology import require_ontology_id
from app.common.pagination import Page, PageParams
from app.core import clock
from app.core.errors import AppError, NotFound
from app.core.schema import _tz, display_time
from app.db.dialects import get_adapter
from app.modules.admin.models import SysUser
from app.modules.qa import catalog
from app.modules.qa.eval.contracts import describe as describe_evaluation
from app.modules.qa import repo as r
from app.modules.qa.safe_values import safe_values
from app.modules.qa.models import (
    QaCert,
    QaEvalQuestion,
    QaEvalRun,
    QaFeedback,
    QaFreqQuestion,
    QaPage,
    QaSession,
    QaSynonymLink,
    QaTemplate,
    QaTurn,
    RunStatus,
)
from app.modules.qa.schemas import (
    CaliberTagOut,
    CertOut,
    EvalQOut,
    EvalRunDetailOut,
    EvalRunOut,
    FailCaseOut,
    FavoriteOut,
    FeedbackDetailOut,
    FeedbackOut,
    FixOut,
    FreqOut,
    KindStatOut,
    PageBriefOut,
    PageFullOut,
    SessionDetailOut,
    SessionOut,
    ShareMemberOut,
    ShareOut,
    SubOut,
)


async def read_session(session: AsyncSession, sid: str, *, settled: bool = False) -> QaSession | None:
    """settled reads wait for the same session generation transaction and discard cached history."""
    if not settled:
        return await r.SessionRepo(session).detail(sid)
    await get_adapter(session).xact_lock(session, f"qa.session.ask.{sid}")
    statement = (
        r.SessionRepo(session).base_query().where(QaSession.code == sid)
        .options(selectinload(QaSession.turns)).execution_options(populate_existing=True)
    )
    return (await session.scalars(statement)).unique().one_or_none()


# ---------------------------------------------------------------- 时间格式（§9.3）


def _local(v: datetime) -> datetime:
    return (v if v.tzinfo else v.replace(tzinfo=_tz())).astimezone(_tz())


def fmt_min(v: datetime | None) -> str | None:
    return display_time(v) if v else None


def fmt_date(v: datetime | None) -> str | None:
    return _local(v).strftime("%Y-%m-%d") if v else None


def fmt_md(v: datetime | None) -> str | None:
    return _local(v).strftime("%m-%d") if v else None


def fmt_hm(v: datetime | None) -> str | None:
    return _local(v).strftime("%H:%M") if v else None


def day_start(days_ago: int) -> datetime:
    return datetime.combine(clock.today() - timedelta(days=days_ago), time(), tzinfo=_tz())


def _ver(n: int | None) -> str:
    return f"v{n}" if n is not None else ""


# ---------------------------------------------------------------- 身份


async def effective_viewer(
    session: AsyncSession, user: CurrentUser, ctx: ViewContext
) -> tuple[int, SysUser, CurrentUser]:
    """数据身份：预览时是被预览人（?previewAs=用户编号），否则是当前用户。

    返回 (代理 id, SysUser, 查看人 CurrentUser)。

    预览需要「角色与权限 · 管理」，被预览人还须是当前本体的有效成员。
    """
    if ctx.preview_as:
        check_func(user, "roles", "manage")
    code = ctx.preview_as or user.id
    viewer = await resolve_user(session, code) if ctx.preview_as else user  # 不存在 / 停用 → 401
    u = await r.SysUserRepo(session).get_by_code(code)
    if u is None:
        raise NotFound("用户不存在", details={"id": code})
    return u.id, u, viewer


async def effective_user(session: AsyncSession, user: CurrentUser, ctx: ViewContext) -> tuple[int, SysUser]:
    pk, u, _ = await effective_viewer(session, user, ctx)
    return pk, u


# ---------------------------------------------------------------- 工作台


TAX_CALIBERS = {"不含税": "ex", "含税": "in"}  # 旧口径（W9 ex/in 同义），静态没有对应变体时按这个走


async def variant_index(session: AsyncSession, ver: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """兼容QA调用方；同版本已发布的显式指标变体由静态公开查询维护。"""
    from app.modules.static.explorer import metric_variant_index

    return await metric_variant_index(session, ver)


def check_caliber(label: str | None, idx: dict[str, list[dict[str, Any]]]) -> str | None:
    """静态有变体时只收认识的标签（旧的 不含税 / 含税 总是收）；静态没有变体时不校验。"""
    if label is None or not idx or label in idx or label in TAX_CALIBERS:
        return label
    raise AppError(
        "口径不在指标口径变体里",
        code="VALIDATION_FAILED",
        status_code=422,
        details={"fields": [{"field": "caliber", "message": f"可选：{'、'.join(sorted(idx))}"}]},
    )


def caliber_lines(label: str | None, idx: dict[str, list[dict[str, Any]]]) -> list[str]:
    """会话口径 → 提示词里的一段：命中静态变体就点名每个指标该用哪个变体；否则按旧的含税 / 不含税。"""
    if not label:
        return []
    if label in idx:
        out = [f"- 用户选定口径「{label}」：下列指标只用这个变体，同名的其他口径变体不要用"]
        out += [
            f"- {v['name']}：`{v['api']}`（{v['code']} {v['version'] or ''}）".rstrip() for v in idx[label]
        ]
        return out
    if label in TAX_CALIBERS:
        return [f"- 用户选定口径「{label}」：金额类指标（销售额 / 客单价等）按{label}口径计算 [推断]"]
    return [f"- 用户选定口径「{label}」（静态指标里没有这个变体，仅供参考）"]


_AUTO_PROP_TOKENS: dict[str, str] = {
    "po": "采购单",
    "so": "销售单",
    "pr": "请购单",
    "wo": "工单",
    "asn": "发货通知",
    "grn": "收货单",
    "sku": "商品编码",
    "order": "订单",
    "line": "行",
    "item": "明细",
    "id": "编号",
    "code": "编码",
    "no": "单号",
    "num": "编号",
    "seq": "序号",
    "name": "名称",
    "title": "标题",
    "label": "标签",
    "status": "状态",
    "state": "状态",
    "phase": "阶段",
    "type": "类型",
    "kind": "类别",
    "category": "分类",
    "group": "分组",
    "level": "等级",
    "severity": "严重度",
    "priority": "优先级",
    "qty": "数量",
    "quantity": "数量",
    "count": "数量",
    "ordered": "订购",
    "received": "已收",
    "delivered": "已交",
    "open": "未结",
    "pending": "待处理",
    "overdue": "逾期",
    "delay": "延期",
    "days": "天数",
    "amount": "金额",
    "price": "单价",
    "cost": "成本",
    "tax": "税额",
    "rate": "比率",
    "score": "评分",
    "total": "合计",
    "unit": "单位",
    "currency": "币种",
    "date": "日期",
    "time": "时间",
    "at": "时间",
    "promised": "承诺交期",
    "due": "到期",
    "expected": "预计",
    "actual": "实际",
    "created": "创建",
    "updated": "更新",
    "closed": "关闭",
    "submitted": "提交",
    "approved": "审批",
    "supplier": "供应商",
    "vendor": "供应商",
    "customer": "客户",
    "material": "物料",
    "product": "商品",
    "part": "物料",
    "warehouse": "仓库",
    "store": "门店",
    "plant": "工厂",
    "region": "区域",
    "city": "城市",
    "dept": "部门",
    "buyer": "采购员",
    "owner": "负责人",
    "manager": "负责人",
    "assignee": "处理人",
    "creator": "创建人",
    "operator": "操作人",
    "contact": "联系人",
    "phone": "电话",
    "mobile": "手机",
    "email": "邮箱",
    "address": "地址",
    "followup": "跟进",
    "expedite": "催办",
    "ticket": "工单",
    "alert": "告警",
    "memo": "备忘",
    "note": "备注",
    "remark": "备注",
    "reason": "原因",
    "content": "内容",
    "summary": "摘要",
    "desc": "说明",
    "description": "说明",
    "source": "来源",
    "target": "目标",
    "ref": "关联单号",
    "idem": "幂等",
    "key": "键",
    "submit": "提交",
    "retry": "重试",
    "version": "版本",
    "active": "启用",
    "is": "是否",
}


def humanize_prop_label(api_name: str | None, display_name: str | None) -> str:
    """将无注释导入产生的英文 Title-Case 列名（如 Po Line Id）自动转为自然中文，已有中文保持不变。"""
    raw = (display_name or "").strip()
    api = (api_name or "").strip()
    if raw and any("\u4e00" <= ch <= "\u9fff" for ch in raw):
        return raw
    parts = [p.lower() for p in api.replace("-", "_").split("_") if p]
    if not parts:
        return raw or api
    default_en = " ".join(p.capitalize() for p in parts)
    if raw and raw.lower() not in (default_en.lower(), api.lower()):
        return raw
    if not all(p in _AUTO_PROP_TOKENS for p in parts):
        return raw or api
    # Special natural compound pairs
    joined = "_".join(parts)
    compounds = {
        "promised_date": "承诺交货日期",
        "due_date": "到期日期",
        "created_at": "创建时间",
        "updated_at": "更新时间",
        "closed_at": "关闭时间",
        "po_line_id": "采购订单行号",
        "po_no": "采购订单号",
        "idem_key": "幂等键",
        "submit_count": "提交次数",
        "retry_count": "重试次数",
    }
    if joined in compounds:
        return compounds[joined]
    return "".join(_AUTO_PROP_TOKENS[p] for p in parts)


def derive_session_title(text: str | None, max_len: int = 24) -> str:
    """从首轮用户消息提取简洁会话标题（去除换行与首尾标点）。"""
    if not text:
        return "新对话"
    cleaned = " ".join(str(text).splitlines()).strip()
    cleaned = cleaned.strip(" \t\r\n，,。！？!?；;：:、·—-")
    if not cleaned:
        return "新对话"
    return cleaned if len(cleaned) <= max_len else f"{cleaned[:max_len].rstrip()}…"


def session_out(s: QaSession) -> SessionOut:
    return SessionOut(id=s.code, title=s.title, date=fmt_date(s.last_at) or "")


def forward_correction_context(body: Any) -> dict[str, Any] | None:
    """Extract validated optional correctionContext from an AskIn/DispatchIn payload."""
    ctx = getattr(body, "correction_context", None)
    if isinstance(ctx, dict) and ctx:
        return dict(ctx)
    return None


def turn_trace(
    t: QaTurn,
    projected: dict[str, Any] | None = None,
    events: list[Any] | None = None,
) -> dict[str, Any]:
    """Return persisted AgentTrace v1 for a turn, falling back to queryExecution.steps or QaTurnEvent rows."""
    from app.modules.qa.trace_formatter import redact_trace_text

    snap = projected if isinstance(projected, dict) else (t.snapshot or {})
    ans = snap.get("answer") if isinstance(snap.get("answer"), dict) else {}
    raw_trace = ans.get("agentTrace") or snap.get("agentTrace")
    if isinstance(raw_trace, dict) and (raw_trace.get("steps") or raw_trace.get("summary")):
        elapsed = raw_trace.get("totalDurationMs", t.elapsed_ms)
        return safe_values(
            {
                "schemaVersion": int(raw_trace.get("schemaVersion") or 1),
                "channel": str(raw_trace.get("channel") or "qa"),
                "status": str(raw_trace.get("status") or "completed"),
                **({"totalDurationMs": int(elapsed)} if elapsed is not None else {}),
                **({"modelDurationMs": raw_trace["modelDurationMs"]} if "modelDurationMs" in raw_trace else {}),
                "summary": redact_trace_text(str(raw_trace.get("summary") or ""), max_len=400),
                "steps": list(raw_trace.get("steps") or []),
            }
        )

    plan = t.sem_plan if isinstance(t.sem_plan, dict) else {}
    qexec = ans.get("queryExecution") if isinstance(ans.get("queryExecution"), dict) else (
        plan.get("queryExecution") if isinstance(plan.get("queryExecution"), dict) else None
    )
    exec_steps = qexec.get("steps") if isinstance(qexec, dict) and isinstance(qexec.get("steps"), list) else []
    steps: list[dict[str, Any]] = []
    if exec_steps:
        for idx, step in enumerate(exec_steps, start=1):
            if not isinstance(step, dict):
                continue
            row_count = step.get("rows")
            elapsed = step.get("elapsedMs")
            title = redact_trace_text(str(step.get("name") or step.get("object") or f"查询步骤 {idx}"), max_len=160)
            entry: dict[str, Any] = {
                "id": str(step.get("id") or f"exec-{idx}"),
                "index": idx,
                "kind": "tool_call",
                "title": title,
                "status": "ok",
            }
            if isinstance(elapsed, (int, float)):
                entry["durationMs"] = max(0, int(elapsed))
            if isinstance(row_count, int):
                entry["summary"] = f"返回 {row_count} 条记录"
                entry["observation"] = {"rowCount": row_count}
            steps.append(entry)
    elif events:
        idx = 0
        for ev in events:
            name = getattr(ev, "event_name", None)
            payload = getattr(ev, "payload", None)
            if not isinstance(payload, dict):
                continue
            if name == "status":
                idx += 1
                stage = str(payload.get("stage") or "")
                text_val = redact_trace_text(str(payload.get("text") or stage or f"阶段 {idx}"), max_len=160)
                kind = "grounding" if stage in ("linking", "subgraph") else (
                    "tool_call" if stage in ("executing", "querying") else "thinking"
                )
                steps.append(
                    {
                        "id": f"event-{getattr(ev, 'seq', idx)}",
                        "index": idx,
                        "kind": kind,
                        "title": text_val,
                        "status": "ok",
                        "summary": text_val,
                    }
                )
            elif name == "done" and not steps:
                idx += 1
                steps.append(
                    {
                        "id": f"event-{getattr(ev, 'seq', idx)}",
                        "index": idx,
                        "kind": "verification",
                        "title": "完成回答",
                        "status": "ok",
                        "durationMs": int(payload.get("elapsedMs") or t.elapsed_ms or 0),
                    }
                )

    total_ms = t.elapsed_ms
    summary = f"已记录 {len(steps)} 个步骤" if steps else "已完成回答"
    return safe_values(
        {
            "schemaVersion": 1,
            "channel": "qa",
            "status": "completed" if getattr(t.status, "value", t.status) == "done" else str(getattr(t.status, "value", t.status)),
            **({"totalDurationMs": total_ms} if total_ms is not None else {}),
            "summary": summary,
            "steps": steps,
        }
    )


def turn_out(t: QaTurn, applied: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"id": t.code, "kind": t.kind.value}
    if getattr(t, "elapsed_ms", None) is not None:
        out["elapsedMs"] = t.elapsed_ms
    if t.asked_at:
        out["time"] = display_time(t.asked_at)
    if t.question is not None:
        out["question"] = t.question
    out.update(t.snapshot or {})
    plan = t.sem_plan if isinstance(t.sem_plan, dict) else {}
    if isinstance(plan.get("querySkills"), list):
        out["querySkills"] = plan["querySkills"]
    memory = {}
    trace = plan.get("memoryTrace")
    if isinstance(trace, dict):
        memory["summary"] = {key: trace[key] for key in
            ("decision", "reason", "throughTurnId", "throughSeq", "noteCount") if key in trace}
    recall = plan.get("memoryRecall")
    if isinstance(recall, dict):
        memory["recall"] = {key: recall[key] for key in ("sourceIds", "truncated", "lookups") if key in recall}
    if memory:
        out["memory"] = memory
    if t.caliber_variant and isinstance(out.get("answer"), dict):
        out["answer"] = {**out["answer"], "caliber": t.caliber_variant}  # W9 选过的澄清项，刷新后保留
    if t.vote:
        out["vote"] = t.vote  # W12 赞踩，刷新后保留
    if applied:
        out["applied"] = True  # [推断] 越权轮次已提交过待审批的申请（W16）→「已申请 · 待审批」
    answer = out["answer"] if isinstance(out.get("answer"), dict) else {}
    has_pinnable_viz = any(
        isinstance(b, dict)
        and b.get("kind") in ("metric_tree", "metric_network", "metric_container_map", "timeseries")
        and isinstance(b.get("query"), dict)
        for b in (answer.get("vizBlocks") or [])
    )
    out["pinnable"] = bool(
        not t.is_seed
        and t.kind.value == "answer"
        and t.status.value == "done"
        and (
            has_pinnable_viz
            or (t.sql_text and t.release_id and t.answered_ver)
        )
    )
    reads = answer.get("discoveryReads") or []
    if not t.is_seed and t.status.value == "done" and t.kind.value in ("answer", "empty"):
        from app.modules.qa.workshop_query_source import legacy_source_candidate
        action = answer["action"] if isinstance(answer.get("action"), dict) else {}
        idx = answer.get("workshopReadIndex")
        if type(idx) is int and 0 <= idx < len(reads):
            reads = [reads[idx]]
        if (any(isinstance(read, dict) and isinstance(read.get("arguments"), dict)
                and not read["arguments"].get("asOf") and read.get("tool") in ("query_objects", "query_object_set", "query_relation")
                for read in reads) or (action.get("stage") or {}).get("objKind") or action.get("runId")
                or legacy_source_candidate(t)):
            out["workshopAvailable"] = True
    return safe_values(out)


def session_detail_out(s: QaSession, applied: set[int] | frozenset[int] = frozenset()) -> SessionDetailOut:
    title = s.title
    if (not title or title == "新对话") and s.turns:
        first_q = next((t.question for t in s.turns if t.question and t.question.strip()), None)
        if first_q:
            title = derive_session_title(first_q)
    return SessionDetailOut(
        id=s.code,
        title=title,
        date=fmt_date(s.last_at) or "",
        scope=s.scope,
        caliber=s.caliber,
        owner_id=s.owner.code,
        turns=[turn_out(t, t.id in applied) for t in s.turns],
    )


def favorite_out(f) -> FavoriteOut:
    return FavoriteOut(id=f.code, question=f.question, uses=f.uses, last_used=fmt_md(f.last_used))


# ---------------------------------------------------------------- 页面与模板


def card_out(c) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": c.card_key,
        "title": c.title,
        "viz": c.viz.value,
        "metric": c.metric_name or "",
        "version": _ver(c.metric_version),
    }
    out.update(c.result_cache or {})
    if c.pending_cr:
        out["pending"] = c.pending_cr
    return out


# 无权限卡片只留卡片框（标题、图形、口径），数值字段一律不出：
# 形状按 qa-api P3「范围外的卡片返回 {denied:true}，显示“无权限”」；前端 PageCard（mock/qa-pages.ts:12-20）
# 的数据字段是 value/unit/sub/series/labels/rows，文案见 PageDrawer.vue:128/283。
_CARD_FRAME_KEYS = ("key", "title", "viz", "metric", "version", "pending")

# [推断] 卡片判权用的对象类型：页面卡片按大区 / 门店范围取数，先按门店判；row_filter 现在是桩，不看对象类型。
CARD_SCOPE_OBJECT = "store"


def denied_card(card: dict[str, Any]) -> dict[str, Any]:
    out = {k: card[k] for k in _CARD_FRAME_KEYS if k in card}
    out["denied"] = True
    return out


async def cards_denied_for(viewer: CurrentUser, viewer_pk: int, page: QaPage) -> bool:
    """非拥有者（被共享人 / 预览他人看到共享页）且行级范围不是「不限制」→ 整页卡片标无权限。

    EXTENSION POINT (qa) [推断]：现在存的是拥有者权限下算出的卡片值，没法按查看人裁剪，所以只要
    `auth.row_filter` 不是 None 就整页标「无权限」（宁可看不到，不能看多；桩实现：本体管理员 None，
    其他人 DENY_ALL）。row_filter 接入真实范围后改成按查看人的范围逐张重算卡片（qa-api P3）。
    """
    if page.owner_id == viewer_pk:
        return False
    return await row_filter(viewer, CARD_SCOPE_OBJECT) is not None


def calibers_of(cards: list[dict[str, Any]]) -> list[CaliberTagOut]:
    """同 PageDrawer.vue：按「指标名 版本」去重，后出现的卡片覆盖 pending。"""
    m: dict[str, str | None] = {}
    for c in cards:
        m[f"{c['metric']} {c['version']}"] = c.get("pending")
    return [CaliberTagOut(label=k, pending=v) for k, v in m.items()]


def page_brief_out(p: QaPage) -> PageBriefOut:
    return PageBriefOut(
        id=p.code,
        name=p.name,
        page_type="workshop" if getattr(p, "workshop", None) else None,
        cards=len(p.cards),
        updated_at=fmt_md(p.updated_at) or "",
        shared=p.share_mode.name != "private",
    )


def page_full_out(p: QaPage, *, deny_cards: bool = False) -> PageFullOut:
    cards = [card_out(c) for c in p.cards]
    if deny_cards:
        cards = [denied_card(c) for c in cards]
    sub = p.subscription
    workshop = getattr(p, "workshop", None)
    widgets = workshop.get("widgets", []) if workshop else []
    return PageFullOut(
        id=p.code,
        name=p.name,
        page_type="workshop" if workshop else "report",
        workshop_widgets=widgets if workshop else None,
        workshop_component_count=(
            sum(widget != "report_cards" for widget in widgets) + (len(cards) if "report_cards" in widgets else 0)
            if workshop else None
        ),
        workshop_reads_on_open="object_table" in widgets if workshop else None,
        owner=p.owner.name,
        owner_id=p.owner.code,
        owner_dept=p.owner.dept,
        scope=p.scope,
        source=p.source_ref,
        source_kind=p.source_kind.value,
        cards=cards,
        data_as_of=fmt_min(p.data_as_of),
        last_refresh=fmt_min(p.last_refresh),
        updated_at=fmt_min(p.updated_at) or "",
        refresh=p.refresh,
        sub=SubOut(
            on=sub.enabled,
            channel=sub.channel.value,
            receivers=list(sub.recipients or []),
            when=sub.send_when.value,
            only_changed=sub.only_changed,
        )
        if sub
        else None,
        share=ShareOut(
            mode=p.share_mode.value,
            members=[
                ShareMemberOut(user_id=m.user.code, name=m.user.name, dept=m.dept, perm=m.perm.value)
                for m in p.members
            ],
            link=p.share_link,
            allow_export=p.allow_export,
        ),
        status=p.status.value,
        status_note=p.status_note,
        views=p.views,
        calibers=calibers_of(cards),
    )


def template_out(t: QaTemplate) -> dict[str, Any]:
    return {
        "id": t.code,
        "name": t.name,
        "scene": t.scene,
        "page_type": "workshop" if getattr(t, "workshop", None) else "report",
        "cards": [
            {key: value for key, value in card_out(c).items() if key in _CARD_FRAME_KEYS} for c in t.cards
        ],
        "provider": t.provider,
        "uses": t.uses,
        "updated_at": fmt_date(t.updated_at) or "",
        "official": t.official,
        "desc": t.description,
        "lock_version": t.lock_version,
    }


def can_manage_template(user, template: QaTemplate) -> bool:
    if user.ontology_role not in ("owner", "editor"):
        return False
    return (not template.official and template.created_by == user.id) or (
        user.ontology_role == "owner" and user.func.get("qa-pages") == "manage"
    )


async def page_view_out(session, page, user, ctx, *, temporary=False, metadata_only=False):
    from app.core.config import get_settings
    from app.modules.qa.models import SharePerm
    from app.modules.qa.page_execution import projected_cards, template_capability

    cards = (
        [denied_card(card_out(card)) for card in page.cards]
        if metadata_only
        else await projected_cards(session, user, page, ctx, temporary=temporary)
    )
    owner = page.owner.code == user.id
    member_edit = any(
        member.user.code == user.id and member.perm == SharePerm.edit for member in page.members
    )
    writable = not ctx.read_only and user.ontology_role in ("owner", "editor")
    can_refresh, refresh_reason = await template_capability(session, page)
    config, hidden = None, False
    if getattr(page, "workshop", None) and not metadata_only:
        from app.modules.qa.workshop_config import visible_config
        config, hidden = await visible_config(session, user, page.workshop, owner=owner and page.source_kind.name != "template")
    return page_full_out(page, deny_cards=True).model_copy(
        update={
            "cards": cards,
            "calibers": calibers_of(cards),
            "lock_version": page.lock_version,
            "can_edit": writable and (owner or member_edit),
            "workshop": config,
            "workshop_scope_hidden": True if hidden else None,
            "can_share": writable and owner,
            "can_refresh": writable and (owner or member_edit) and can_refresh,
            "refresh_unavailable_reason": refresh_reason,
            "schedule_active": bool(page.next_run and (page.refresh or {}).get("freq") != "手动"),
            "subscription_active": bool(page.subscription and page.subscription.enabled),
            "can_schedule": writable and owner,
            "next_run": fmt_min(page.next_run),
            "schedule_timezone": get_settings().display_tz,
        }
    )


# ---------------------------------------------------------------- 调优


def cert_out(c: QaCert, metrics: catalog.Metrics) -> CertOut:
    return CertOut(
        id=c.code,
        question=c.question,
        variants=[v.question for v in c.variants],
        plan=c.sem_plan,
        plan_text=catalog.plan_text(c.sem_plan, metrics),
        status=c.status.value,
        cr=c.cr_code,
        certifier=c.certifier,
        certified_at=fmt_min(c.certified_at),
        hits=c.hits,
        source=c.source,
        note=c.note,
    )


def run_fields(x: QaEvalRun, fail_count: int) -> dict[str, Any]:
    return {
        "id": x.code,
        "time": fmt_min(x.run_at) if x.run_at else (x.time_label or ""),
        "trigger": x.trigger_label,
        "version": x.version_label,
        "scope": x.scope,
        "total": x.total,
        "passed": x.passed,
        "pass_rate": (x.passed / x.total) if x.total else 0,
        "fail_count": fail_count,
        "awaiting_execution": x.queue_job_id is not None and x.status == RunStatus.queued,
        "status": x.status.value,
        "operator": x.operator,
        "cr": x.cr_code,
        "crs": list(x.crs) if x.crs else None,
        "note": x.note,
        "evaluation_summary": (x.execution_context or {}).get("evaluationSummary"),
    }


def run_out(x: QaEvalRun, fail_count: int) -> EvalRunOut:
    return EvalRunOut(**run_fields(x, fail_count))


def eval_q_out(q: QaEvalQuestion, metrics: catalog.Metrics) -> EvalQOut:
    return EvalQOut(
        id=q.code,
        question=q.question,
        group=q.group_name,
        expect=q.expect,
        expect_text=describe_evaluation(q.expect, metrics),
        last=q.last_result.value if q.last_result else None,
        cr=q.cr_code,
        evaluation=(q.meta or {}).get("evaluation"),
    )


async def run_detail(
    session: AsyncSession, x: QaEvalRun, page: PageParams, ver: str | None = None
) -> EvalRunDetailOut:
    metrics, _ = await catalog.directory(session, ver, include_dims=False)
    rr = r.EvalRunRepo(session)
    evaluated = (x.execution_context or {}).get("evaluationResults") or {}
    rows, total = await rr.list_page(rr.fails_query(x.id), page)
    # Failure text has no retained per-result actor, authorization or source proof.
    fails = Page[FailCaseOut].of(
        [
            FailCaseOut(
                qid=f.question.code,
                question=f.question.question,
                expect=(evaluated.get(f.question.code) or {}).get("expectText")
                       or describe_evaluation(f.question.expect, metrics),
                actual="历史实际结果缺少可核验的授权与来源证明，已隐藏",
                kind="不可判定" if f.actual.startswith("[不可判定] ") else f.kind.value,
                expected_digest=(evaluated.get(f.question.code) or {}).get("expectedDigest"),
            )
            for f in rows
        ],
        total,
        page,
    )
    summary = (x.execution_context or {}).get("evaluationSummary") or {}
    unknown_kinds = summary.get("unknownKinds") or {}
    stats = [KindStatOut(kind=k.value, n=n - unknown_kinds.get(k.value, 0))
             for k, n in await rr.kind_stats(x.id) if n > unknown_kinds.get(k.value, 0)]
    if summary.get("unknown"):
        stats.append(KindStatOut(kind="不可判定", n=summary["unknown"]))
    replay: list[EvalQOut] = []
    hints: dict[str, str] = {}
    if x.status == RunStatus.queued:
        crs = list(x.crs or ([x.cr_code] if x.cr_code else []))
        replay = [eval_q_out(q, metrics) for q in await r.EvalQuestionRepo(session).by_crs(crs)]
        # 没有持久化回放说明，不能把写死的示例 CR 文案当作真实执行信息。
    return EvalRunDetailOut(
        **run_fields(x, total), fails=fails, kind_stats=stats, replay_questions=replay, replay_hints=hints
    )


def feedback_fields(f: QaFeedback, user_code: str | None) -> dict[str, Any]:
    return {
        "id": f.code,
        "time": fmt_min(f.fed_back_at) or "",
        "user": f.user_name,
        "user_id": user_code,
        "dept": f.dept,
        "question": f.question,
        "answer": f.answer,
        "reason": f.reason,
        "fix": FixOut(kind=f.fix_kind.value, text=f.fix_text, target=f.fix_target),
        "status": f.status.value,
        "resolved_by": f.resolved_by,
        "handler": f.handler,
    }


def feedback_out(f: QaFeedback, user_code: str | None) -> FeedbackOut:
    return FeedbackOut(**feedback_fields(f, user_code))


async def cr_status(session: AsyncSession, code: str | None) -> str | None:
    """变更单状态（中文）；静态的 change_request 里没有这张单 → None。"""
    if not code:
        return None
    from app.modules.static.repo import change_request_statuses

    return (await change_request_statuses(session, [code])).get(code)


async def feedback_plan(session: AsyncSession, f: QaFeedback) -> tuple[Any, dict | None]:
    """同 FeedbackTab.vue existing / planFor：(已有认证问答, 语义计划)。"""
    existing = await r.CertRepo(session).by_question(f.fix_text)
    if existing is not None:
        return existing, existing.sem_plan
    fq = await r.FreqRepo(session).by_question(f.fix_text)
    eq = await r.EvalQuestionRepo(session).by_question(f.fix_text) if fq is None else None
    return None, (fq.sem_plan if fq else None) or (eq.expect if eq else None)


async def feedback_details(
    session: AsyncSession,
    rows: list[QaFeedback],
    user_codes: dict[int, str | None],
    metrics: catalog.Metrics | None = None,
    *, user: CurrentUser | None = None,
) -> list[FeedbackDetailOut]:
    """固定批次查询，反馈条数增加不增加计划/同义词/CR/评测数查询次数。"""
    from app.modules.static.repo import change_request_statuses

    if not rows:
        return []
    from app.modules.governance.policy import access_definition
    from app.modules.qa.retained import REASON, authorize_turn

    user = user or session.info.get("governance_user")
    protected = bool((await access_definition(session, user))["resources"])
    source_ids = {f.turn_id for f in rows if f.turn_id is not None}
    sources = {
        turn.id: turn
        for turn in await session.scalars(select(QaTurn).where(QaTurn.id.in_(source_ids)))
    } if source_ids else {}
    if metrics is None:
        metrics, _ = await catalog.directory(session, include_dims=False)
    texts = {f.fix_text for f in rows}
    certs = {
        x.question: x
        for x in await session.execute(
            select(QaCert.question, QaCert.code, QaCert.status, QaCert.sem_plan).where(
                QaCert.question.in_(texts)
            )
        )
    }
    freqs = {
        question: plan
        for question, plan in await session.execute(
            select(QaFreqQuestion.question, QaFreqQuestion.sem_plan).where(QaFreqQuestion.question.in_(texts))
        )
    }
    evals = {
        question: plan
        for question, plan in await session.execute(
            select(QaEvalQuestion.question, QaEvalQuestion.expect).where(QaEvalQuestion.question.in_(texts))
        )
    }
    synonyms = {}
    for word, cr in await session.execute(
        select(QaSynonymLink.word, QaSynonymLink.cr_code)
        .where(QaSynonymLink.word.in_(texts))
        .order_by(QaSynonymLink.id)
    ):
        synonyms.setdefault(word, cr)  # 保持原by_word取最早记录的规则。
    counts = {
        cr: n
        for cr, n in await session.execute(
            select(QaEvalQuestion.cr_code, func.count())
            .where(QaEvalQuestion.cr_code.in_({f.resolved_by for f in rows if f.resolved_by}))
            .group_by(QaEvalQuestion.cr_code)
        )
    }
    statuses = await change_request_statuses(session, [cr for cr in synonyms.values() if cr])
    result = []
    for f in rows:
        fields = feedback_fields(f, user_codes.get(f.user_id))
        source = sources.get(f.turn_id)
        if source is not None and user is not None:
            try:
                await authorize_turn(session, user, source)
            except AppError as error:
                if error.status_code not in (403, 409, 422):
                    raise
                fields["answer"] = REASON
        elif protected or f.turn_id is not None:
            fields["answer"] = REASON
        existing = certs.get(f.fix_text)
        plan = (
            existing.sem_plan
            if existing
            else (freqs[f.fix_text] or None)
            if f.fix_text in freqs
            else evals.get(f.fix_text)
        )
        block = (
            ""
            if existing or plan
            else (
                "本体里还没有对应指标，需先在指标口径中新建"
                if f.fix_target and "新建" in f.fix_target
                else "还没有可用的语义计划，请先在评测题库里补一道题"
            )
        )
        cr = synonyms.get(f.fix_text)
        result.append(
            FeedbackDetailOut(
                **fields,
                cert_block=block,
                existing_cert=existing.code if existing else None,
                covered_by=cr,
                related_eval_count=counts.get(f.resolved_by, 0),
                existing_cert_question=existing.question if existing else None,
                existing_cert_status=existing.status.value if existing else None,
                plan=plan,
                plan_text=catalog.plan_text(plan, metrics) if plan else None,
                covered_cr_status=statuses.get(cr),
            )
        )
    return result


async def feedback_detail(
    session: AsyncSession, f: QaFeedback, user_code: str | None, metrics: catalog.Metrics | None = None,
    *, user: CurrentUser | None = None,
) -> FeedbackDetailOut:
    return (await feedback_details(session, [f], {f.user_id: user_code}, metrics, user=user))[0]


def freq_out(x: QaFreqQuestion, rank: int, metrics: catalog.Metrics) -> FreqOut:
    return FreqOut(
        id=x.code,
        rank=rank,
        question=x.question,
        hits7=x.hits7,
        hits30=x.hits30,
        users=x.users,
        plan=x.sem_plan,
        plan_text=catalog.plan_text(x.sem_plan, metrics),
        consistency=float(x.consistency),
        last_asked=fmt_min(x.last_asked),
        cert_id=x.cert.code if x.cert else None,
        cert_status=x.cert.status.value if x.cert else None,
    )


# ---------------------------------------------------------------- 工作台结果表（W10 / W11）


def turn_result(t: QaTurn) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]] | None:
    """只读已持久化的 answer.table；旧卡片未存结果时不可导出，不补演示行。"""
    ans = (t.snapshot or {}).get("answer") or {}
    tbl = ans.get("table") if isinstance(ans, dict) else None
    if not isinstance(tbl, dict):
        return None
    cols, rows = tbl.get("columns"), tbl.get("items")
    if not isinstance(cols, list) or not cols or not isinstance(rows, list):
        return None
    if any(
        not isinstance(c, dict) or not isinstance(c.get("key"), str) or not isinstance(c.get("title"), str)
        for c in cols
    ):
        return None
    if any(not isinstance(row, dict) for row in rows):
        return None
    return safe_values((cols, rows, {"text": tbl.get("summary") or ""}))


async def has_metric_references(session: AsyncSession, code: str) -> bool:
    """静态回滚用：是否存在QA指标软引用（含停用/历史记录，不检查自然语言或SQL文本）。"""
    from app.modules.qa.models import QaPageCard, QaQueryLog, QaTemplateCard

    ontology_id = require_ontology_id(session)
    canonical = catalog.legacy_metric_codes(ontology_id).get(code, code)
    keys = {canonical, catalog.metric_key(canonical, ontology_id)}
    checks = []
    for model, plan_field in (
        (QaTurn, "sem_plan"),
        (QaPageCard, "sem_plan"),
        (QaTemplateCard, "sem_plan"),
        (QaCert, "sem_plan"),
        (QaQueryLog, "sem_plan"),
        (QaEvalQuestion, "expect"),
        (QaFreqQuestion, "sem_plan"),
    ):
        clauses = [getattr(model, plan_field)["metric"].as_string().in_(keys)]
        if hasattr(model, "metric_code"):
            clauses.append(model.metric_code.in_(keys))
        checks.append(exists(select(model.id).where(or_(*clauses))))
    return bool(await session.scalar(select(or_(*checks))))


def _cell(v: Any) -> str:
    return "" if v is None else str(v)


def export_csv(columns: list[dict[str, Any]], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c["title"] for c in columns])
    for row in rows:
        w.writerow([_cell(display_time(row.get(c["key"]), c.get("dataType"))) for c in columns])
    return buf.getvalue().encode("utf-8-sig")  # 带 BOM，Excel 直接打开不乱码


def export_xlsx(columns: list[dict[str, Any]], rows: list[dict[str, Any]], sheet: str = "结果") -> bytes:
    """最小 xlsx（标准库 zipfile 拼 OOXML，不引新依赖）：一张表，表头 + 全部行；数字按数字写。"""

    def col(i: int) -> str:
        s = ""
        i += 1
        while i:
            i, m = divmod(i - 1, 26)
            s = chr(65 + m) + s
        return s

    def cell(ref: str, v: Any) -> str:
        if isinstance(v, bool) or not isinstance(v, int | float):
            return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(_cell(v))}</t></is></c>'
        return f'<c r="{ref}"><v>{v}</v></c>'

    lines = [[c["title"] for c in columns],
        *[[display_time(r.get(c["key"]), c.get("dataType")) for c in columns] for r in rows]]
    body = "".join(
        f'<row r="{ri + 1}">' + "".join(cell(f"{col(ci)}{ri + 1}", v) for ci, v in enumerate(line)) + "</row>"
        for ri, line in enumerate(lines)
    )
    hd = '<?xml version="1.0" encoding="UTF-8"?>'
    ox = "http://schemas.openxmlformats.org"
    ns = f'xmlns="{ox}/spreadsheetml/2006/main"'
    rel = f"{ox}/officeDocument/2006/relationships"
    rels = f'<Relationships xmlns="{ox}/package/2006/relationships">'
    ct = "application/vnd.openxmlformats-"
    sm = f"{ct}officedocument.spreadsheetml."
    files = {
        "[Content_Types].xml": f'{hd}<Types xmlns="{ox}/package/2006/content-types">'
        f'<Default Extension="rels" ContentType="{ct}package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{sm}sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        f'ContentType="{sm}worksheet+xml"/></Types>',
        "_rels/.rels": f'{hd}{rels}<Relationship Id="rId1" Type="{rel}/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{hd}<workbook {ns} xmlns:r="{rel}"><sheets>'
        f'<sheet name="{escape(sheet)}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'{hd}{rels}<Relationship Id="rId1" Type="{rel}/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": f"{hd}<worksheet {ns}><sheetData>{body}</sheetData></worksheet>",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in files.items():
            z.writestr(name, xml)
    return buf.getvalue()
