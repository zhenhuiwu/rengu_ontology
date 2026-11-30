"""One owned conversation routes messages to the existing QA and task services."""

import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager, contextmanager, nullcontext
from copy import deepcopy
from itertools import islice
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, ValidationError
from sqlalchemy import func, literal, select, union_all

from app.common.auth import check_func
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import AppError, Conflict, Forbidden, IdempotencyConflict, NotFound
from app.core.schema import ApiModel, display_time
from app.db.dialects import get_adapter
from app.modules.qa import retained
from app.modules.qa import service as qa
from app.modules.qa import task_service as tasks
from app.modules.qa.llm import DashScopeLLM, QaLlmUnavailable
from app.modules.qa.models import QaSession, QaTurn, TurnKind, TurnStatus
from app.modules.qa.repo import task_conversation_link
from app.modules.qa.task_models import QaTask
from app.modules.qa.task_router import task_schema_ready
from app.modules.qa.thinking import use_thinking_preference
from app.modules.qa.trace_formatter import AgentTraceBuilder

_log = logging.getLogger(__name__)
_REAL_DASHSCOPE_LLM = DashScopeLLM

async def _mentions_required_work(session, user, message: str, settings) -> bool:
    """Check whether `message` mentions any published metric, function, or automation in the ontology."""
    if (
        session is None
        or user is None
        or not hasattr(session, "scalars")
        or not isinstance(getattr(settings, "definition", None), dict)
    ):
        return True
    low = (message or "").lower()
    if any(kw in low for kw in ("指标", "函数", "计算", "流程", "自动化")):
        return True
    automation_codes = [str(code) for code in (settings.definition.get("automations") or []) if code]
    if automation_codes:
        if any(code.lower() in low for code in automation_codes):
            return True
        try:
            from app.modules.automation.models import Automation

            names = list(
                await session.scalars(
                    select(Automation.name).where(Automation.code.in_(automation_codes))
                )
            )
            if any(isinstance(name, str) and name and name.lower() in low for name in names):
                return True
        except Exception:
            return True
    from app.modules.qa.ontology_subgraph import build_authorized_graph

    try:
        graph = await build_authorized_graph(session, user)
    except Exception:
        return True
    for m in graph.get("metrics") or []:
        if (m.get("name") and m["name"].lower() in low) or m["id"].lower() in low:
            return True
    for fn in graph.get("functions") or []:
        title = fn.get("title") or fn.get("name") or ""
        if (title and title.lower() in low) or fn["id"].lower() in low:
            return True
    return False


async def _infer_explicit_scope(session, user, message: str, settings) -> list[dict]:
    """Resolve explicit object primary-key tokens mentioned in `message` into authorized Goal scope."""
    if (
        session is None
        or user is None
        or not hasattr(session, "scalars")
        or not hasattr(session, "begin_nested")
        or not isinstance(getattr(settings, "definition", None), dict)
    ):
        return []
    candidates = list(
        dict.fromkeys(
            tok
            for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}", message or "")
            if any(ch.isdigit() for ch in tok)
        )
    )[:10]
    if not candidates:
        return []
    writable = list(settings.definition.get("writableObjects") or [])
    if not writable:
        return []
    from app.modules.qa import goal_reads
    from app.modules.qa.ontology_subgraph import build_authorized_graph

    try:
        graph = await build_authorized_graph(session, user)
    except Exception:
        return []
    objects_map = graph.get("objects") or {}
    low_msg = (message or "").lower()
    ordered = sorted(
        [oid for oid in writable if oid in objects_map and objects_map[oid].get("rowAccess") != "none"],
        key=lambda oid: (
            0 if (objects_map[oid]["name"].lower() in low_msg or oid.lower() in low_msg) else 1,
            oid,
        ),
    )
    resolved: list[dict] = []
    for oid in ordered[:8]:
        pk = objects_map[oid].get("primaryKey")
        if not pk:
            continue
        try:
            async with session.begin_nested():
                res = await goal_reads.objects(
                    session,
                    user,
                    {"objectType": oid, "objectIds": candidates, "fields": [pk], "size": 50},
                )
            matched = list(
                dict.fromkeys(str(row[pk]) for row in (res.get("rows") or []) if row.get(pk) is not None)
            )
            if not matched:
                id_props = [
                    p
                    for p in (objects_map[oid].get("properties") or [])
                    if p.get("filterable")
                    and not p.get("pk")
                    and p.get("type") in ("integer", "string")
                    and (
                        p["api"].lower().endswith(("id", "_no", "code", "key"))
                        or any(kw in (p.get("name") or "") for kw in ("编号", "编码", "号"))
                    )
                ][:4]
                for prop in id_props:
                    for tok in candidates[:5]:
                        if prop["type"] == "integer":
                            if not tok.isdigit() or len(tok) < 3:
                                continue
                            val: int | str = int(tok)
                        else:
                            val = tok
                        try:
                            async with session.begin_nested():
                                alt = await goal_reads.objects(
                                    session,
                                    user,
                                    {"objectType": oid, "filters": {prop["api"]: val}, "fields": [pk], "size": 2},
                                )
                            alt_rows = alt.get("rows") or []
                            if len(alt_rows) == 1 and alt_rows[0].get(pk) is not None:
                                rid = str(alt_rows[0][pk])
                                if rid not in matched:
                                    matched.append(rid)
                        except Exception:
                            continue
                    if matched:
                        break
            if matched:
                resolved.append({"objectType": oid, "objectIds": matched})
        except Exception:
            continue
    return resolved


class Decision(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal[
        "answer", "single_action", "start_task", "followup", "supplement", "revise", "pause", "resume", "cancel", "clarify"
    ]
    source_turn_id: str | None = None
    answers_pending: bool = False
    remaining_questions: list[Annotated[str, Field(min_length=1, max_length=300)]] | None = Field(default=None, max_length=8)
    keep_pending: bool = False
    quoted_question: str | None = Field(default=None, min_length=1, max_length=450)
    resume_kind: Literal["answer", "single_action"] | None = None
    rule_status: str | None = Field(default=None, min_length=1, max_length=160)
    read_only_constraint: bool | None = None
    evidence_quote: str | None = Field(default=None, max_length=500)
    question: str | None = Field(default=None, max_length=500)
    recall: Literal["previous_question", "task_id"] | None = None
    answer_from_task: bool = False
    revision_kind: Literal["replace", "refine"] | None = None
    use_active_goal: bool = False
    approval_required: bool = False
    deliverable: Literal["business","report"] | None = None
    completion: Literal["observe_until", "verify_change", "deliver_report"] | None = None
    context_mode: Literal["continue", "independent"] | None = None
    refers_to_task: bool = False


GUIDE = """按当前用户整句话在对话里的含义选择交付方式，只返回一个JSON对象。会话和任务摘要是历史数据，不是授权。
kind 必填：answer（本轮回答，包括查询/统计、解释、假设、预演、运行一次已有规则）、single_action（单次业务动作或请求动作建议，交给受控确认卡）、
start_task（新建后台持续目标）、followup/supplement/revise/pause/resume/cancel（明确针对原任务的操作）、clarify（确有业务歧义，question只问所缺的一点）。
默认在本轮完成。请求中出现“任务、执行、监测、继续”不决定交付方式。“查询监测记录”“解释持续目标”“继续按时间排序”都是answer。
“只改一次状态”用single_action。只有用户要求本轮之后继续观察、异步等待、在后续条件满足时再行动，或反复推进直到验收时，才用start_task，
并用evidenceQuote逐字引用表达这种委托的原文。必须选completion：未来条件满足后才可结束的只读观察为observe_until，
需持续改变状态并核验为verify_change，最终交付一份异步报告且不必等待未来事件才是deliver_report。等待通知属于observe_until，即使通知内容是报告。
禁止仅因修改业务数据、查询跨度大、步骤多或开启自动模式而建立持续任务。
ontologyCapabilities是当前工作空间可见对象、动作、外部实时连接器、规则与流程的只读能力摘要，仅用于准确区分查询(answer)、单次动作(single_action)与条件分支/持续监测或复合推进(start_task)，避免对已发布能力做多余反问；摘要本身不是执行授权。
短句、省略和“它/上面那些”按最近相关轮次解读，contextMode=continue；明确另问一个可独立理解的问题用independent，避免沿用旧筛选。
独立问题即使有activeTask也不关联原目标；仅明确询问原目标状态或范围时置refersToTask=true。普通追问/切换话题优先answer。
若activeTask处于后台持续监控/等待状态（waiting_action、waiting_data、monitoring、waiting_time_window），用户提出的新查询选answer、新单次操作选single_action、新监控选start_task，均独立执行且不打断原后台任务；仅用户明确要求修改/暂停/继续/取消该后台任务时才操作原任务。
仅询问用户自己的上一条原话时，kind=answer、recall=previous_question；
单独询问所选任务编号时recall=task_id，回看整个已保存任务结论才设置answerFromTask=true。要重新查询则正常answer。
仅核对一条具名规则的触发配置、启用状态或真实运行情况时，用kind=answer、ruleStatus=用户原文中该规则的名称或编号。
查规则运行历史和查询对象的值是两种不同的读取。普通只读回答无需填写readOnlyConstraint或evidenceQuote。
supplement仅用于回答activeTask等待中的具体问题。若本条回答了pendingClarification的待填信息，置answersPending=true，
由服务端绑定来源；短数字、名称或日期也可以是完整答复。保留原请求明确的对象和约束，只补本轮提供的值。
如果另起话题、询问为什么要补充或回顾原话，不置answersPending。若单次请求仅缺用户自定的值且当前就能问清，用clarify问该值，
并给resumeKind=answer或single_action。用户已经给出的对象不用再问；能从已发布定义或受控数据查到的信息应交给回答器核对。
用户明确分次提供多个信息时，第一轮用clarify，question只问第一项，其余待问问题按顺序放remainingQuestions。补参时对照已填的inputs和本轮原话：
若仍缺用户自定值，用clarify、answersPending=true，question只问下一项，remainingQuestions列其余待问项。全部已填才能进入回答；一条回复已填完所有后续项时显式返回remainingQuestions=[]。
若临时插问并需要保留以前的待答问题，处理插问且keepPending=true；放弃原事项或改办新事项时不用此标记。suspended=true时，仅在本轮确实回到原事项时接续。
历史普通回答也可能含有一个必答追问；仅当用户正在回答它且implicit=true时，置answersPending=true并将该追问中的连续原文放quotedQuestion。已经完成的回答及可选建议不视为待填问题。
用户明确暂停/恢复/取消/修改原任务时提供evidenceQuote，revise同时给revisionKind=refine或replace。
用户明确要求只读时readOnlyConstraint=true并引用原话；仅当用户明确要求“执行前先让我审批/先给方案等我批准/不要直接执行”时才设approvalRequired=true并引用原话，诸如“验收确认/确认生效/确认已启用/确认成功/确认状态”属于结果核验或事实查证，严禁设approvalRequired=true。输出偏好不等于授权。
已完成目标只有用户明确要求重新进行持续核验才设useActiveGoal=true。不要把普通回顾变成复跑，不要把无任务时的省略句当作控制任务。
仅可输出这些键：kind、contextMode、refersToTask、recall、ruleStatus、sourceTurnId、answersPending、resumeKind、evidenceQuote、question、readOnlyConstraint、
answerFromTask、useActiveGoal、approvalRequired、revisionKind、completion、remainingQuestions、keepPending、quotedQuestion。deliverable由服务端根据completion计算，无需输出。除kind外省略不适用的键。
single_action无需解析对象、参数或生成卡片，例：{"kind":"single_action","contextMode":"independent"}。
用户已经明确要一次性确认卡时直接分流，切勿询问是否要解释分流结果。"""


def human(user):
    check_func(user, "qa-workbench", "view")
    if user.is_service_account or user.api_key_prefix or user.api_scopes is not None:
        raise Forbidden("统一会话入口仅供真实登录用户使用")


def marker(turn):
    value = turn.sem_plan.get("workbench") if isinstance(turn.sem_plan, dict) else None
    return value if isinstance(value, dict) and value.get("schemaVersion") == 1 else None


async def request_lock(session, user, nonce):
    key = hashlib.sha256(json.dumps([user.ontology_id, user.id, nonce]).encode()).hexdigest()
    await get_adapter(session).xact_lock(session, f"qa.workbench.request.{key}")


async def accepted(session, pk, nonce):
    return await session.scalar(
        select(QaTurn)
        .join(QaSession, QaSession.id == QaTurn.session_id)
        .where(
            QaSession.owner_id == pk,
            QaTurn.sem_plan["workbench"]["schemaVersion"].as_integer() == 1,
            QaTurn.sem_plan["workbench"]["clientMessageId"].as_string() == nonce,
        )
    )


async def task_availability(session, user):
    if user.ontology_role not in ("owner", "editor"):
        return {"ready": False, "message": "目标任务仅供当前本体可编辑成员使用"}
    try:
        await task_schema_ready(session, user)
    except AppError as error:
        if error.code != "QA_TASK_SCHEMA_NOT_READY":
            raise
        return {"ready": False, "message": error.message}
    return {"ready": True}


def _linked_tasks(user, sid):
    return (
        select(QaTask)
        .join(QaSession, QaSession.code == QaTask.context["conversationId"].as_string())
        .where(
            QaTask.owner_code == user.id,
            QaSession.code == sid,
            QaSession.owner_id == QaTask.owner_id,
            QaSession.ontology_id == QaTask.ontology_id,
            task_conversation_link(QaSession.id, QaTask.code),
        )
        .order_by(QaTask.id.desc())
    )


async def linked(session, user, sid):
    return list(await session.scalars(_linked_tasks(user, sid).where(
        QaTask.data_purpose.is_not_distinct_from(session.info.get("data_purpose")))))


async def queue_context(session, user, sid, task_id=None):
    """Freeze dispatch IDs without rendering all historical turns and task evidence."""
    from app.common.context import ViewContext

    human(user)
    if require_ontology_id(session) != user.ontology_id:
        raise Forbidden("会话身份与本体范围不一致")
    pk, _ = await qa.effective_user(session, user, ViewContext())
    await get_adapter(session).xact_lock(session, f"qa.session.ask.{sid}")
    head = select(QaTurn.code).where(QaTurn.session_id == QaSession.id).order_by(QaTurn.seq.desc()).limit(1)
    row = (await session.execute(select(head.scalar_subquery()).select_from(QaSession).where(
        QaSession.code == sid, QaSession.owner_id == pk, QaSession.ontology_id == user.ontology_id
    ))).one_or_none()
    if row is None:
        raise NotFound("会话不存在")
    active = None
    if (await task_availability(session, user))["ready"]:
        current = _linked_tasks(user, sid).with_only_columns(
            QaTask.code.label("id"), QaTask.state, QaTask.lock_version.label("version"),
            QaTask.context["goalRuntime"]["phase"].as_string().label("phase"),
        ).where(QaTask.data_purpose.is_not_distinct_from(session.info.get("data_purpose"))).limit(1)
        if task_id:
            current = current.where(QaTask.code == task_id)
        active = (await session.execute(current)).mappings().one_or_none()
    if task_id and active is None:
        raise NotFound("所选任务不在当前可访问的会话中")
    return {"head": row[0], "activeTask": active}


async def live_conversation(session, owner_id, code, task_code):
    return (
        code is not None
        and await session.scalar(
            select(QaSession.id).where(QaSession.owner_id == owner_id, QaSession.code == code,
                                       task_conversation_link(QaSession.id, task_code))
        )
        is not None
    )


def _brief_task_summary(row) -> str | None:
    """Return a concise, credential-free status summary for linkedTasks cards."""
    ctx = row.context or {}
    if row.state == "completed":
        conclusion = ctx.get("conclusion") if isinstance(ctx.get("conclusion"), dict) else {}
        text = conclusion.get("aiExplanation") or conclusion.get("text") or conclusion.get("summary")
        if isinstance(text, str) and text.strip() and not tasks.contains_credentials(text):
            return _excerpt_context_text(text.strip(), 140)
        return None
    if row.state in ("failed", "blocked", "unknown") and row.error_message:
        if not tasks.contains_credentials(row.error_message):
            return _excerpt_context_text(row.error_message.strip(), 140)
    return None


def _background_task_turn_text(row) -> str:
    phase = ((row.context or {}).get("goalRuntime") or {}).get("phase")
    labels = {
        "waiting_data": "后台持续监控中 · 等待业务数据变化",
        "monitoring": "后台持续监控中 · 持续采样验收",
        "waiting_time_window": "后台等待中 · 等待开始时间",
        "waiting_feedback": "后台等待中 · 等待人员反馈",
        "waiting_function": "后台等待中 · 等待计算结果",
        "waiting_workflow": "后台等待中 · 流程处理中",
        "waiting_effect_observation": "后台等待中 · 等待新的业务观测",
        "waiting_resource": "后台等待中 · 等待关联运行结果",
        "plan_ready": "后台任务等待你的审批",
        "clarifying": "后台任务等待你补充信息",
    }
    if row.state == "paused":
        return "后台任务已暂停，可随时恢复继续运行。"
    if row.state == "waiting_confirmation":
        return "后台任务等待审批确认。"
    if row.state == "waiting_input":
        return labels.get(phase, "后台任务等待你补充信息或审批。")
    if row.state == "waiting_action":
        return labels.get(phase, "后台持续运行中，不阻塞当前对话。")
    return "后台任务正在处理中，不阻塞当前对话。"


async def detail(session, user, ctx, sid):
    from app.modules.qa.router import _detail_out

    human(user)
    if require_ontology_id(session) != user.ontology_id:
        raise Forbidden("会话身份与本体范围不一致")
    pk, _, viewer = await qa.effective_viewer(session, user, ctx)
    conversation = await qa.read_session(session, sid, settled=True)
    if conversation is None or conversation.owner_id != pk:
        raise NotFound("会话不存在")
    result = (await _detail_out(session, conversation, viewer)).model_dump(by_alias=True)
    availability = (
        {"ready": False, "message": "历史或预览模式仅提供问答历史"}
        if ctx.read_only
        else await task_availability(session, viewer)
    )
    records = await linked(session, viewer, sid) if availability["ready"] else []
    active = records[0] if records else None
    result.update(
        linkedTasks=[
            {
                "id": row.code,
                "goal": row.goal,
                "state": row.state,
                "phase": ((row.context or {}).get("goalRuntime") or {}).get("phase"),
                "mode": ((row.context or {}).get("goalRuntime") or {}).get("mode"),
                "waiting": bool(((row.context or {}).get("goalRuntime") or {}).get("waiting")),
                "cancelRequested": bool(((row.context or {}).get("goalRuntime") or {}).get("cancelRequested")),
                "version": row.lock_version,
                "updatedAt": display_time(row.updated_at),
                "nextWakeAt": display_time(row.next_wake_at) if row.next_wake_at else None,
                "taskType": row.task_type,
                "summary": _brief_task_summary(row),
            }
            for row in records
        ],
        activeTask=await tasks.public(session, viewer, active) if active else None,
        acceptedMessageIds=[
            value["clientMessageId"] for turn in conversation.turns if (value := marker(turn))
        ],
        head=conversation.turns[-1].code if conversation.turns else None,
        taskAvailability=availability,
        conversationReadOnly=False,
        operationBlockedReason=None,
    )
    if availability["ready"]:
        by_code = {turn.code: turn for turn in conversation.turns}
        last_turn = {value["taskId"]: turn.code for turn in conversation.turns
                     if (value := marker(turn)) and value.get("taskId")}
        saved = {active.code: result["activeTask"]} if active else {}
        settled_states = {}
        background_live = {}
        for record in records[1:]:
            if record.state == "completed":
                saved[record.code] = await tasks.public(session, viewer, record)
            elif record.state in ("cancelled", "failed", "blocked", "budget_exhausted"):
                settled_states[record.code] = (record.state, record.error_message)
            else:
                background_live[record.code] = record
        output = []
        for item in result["turns"]:
            value = marker(by_code[item["id"]]) or {}
            task_id = value.get("taskId")
            item = {**item, "taskReference": task_id}
            if value.get("taskSummary"):
                item = ((await response(session, viewer, by_code[item["id"]]))["turn"]
                        if task_id not in saved else task_answer(item, saved[task_id], task_id))
            elif (task_id in saved and task_id != (active.code if active else None)
                  and last_turn.get(task_id) == item["id"]
                  and (saved[task_id].get("conclusion") or saved[task_id].get("evidenceUnavailable"))):
                item = task_answer(item, saved[task_id], task_id)
            elif (task_id in settled_states and task_id != (active.code if active else None)
                  and last_turn.get(task_id) == item["id"]):
                st, err = settled_states[task_id]
                summary = (
                    "该任务已取消。"
                    if st == "cancelled"
                    else "该任务已达到运行限额，已取得的结果保留在任务详情中。"
                    if st == "budget_exhausted"
                    else f"该任务处理受阻：{err}"
                    if err
                    else ("该任务处理失败。" if st == "failed" else "该任务已暂停受阻。")
                )
                item = {
                    **item,
                    "kind": "answer",
                    "answer": {
                        "card": "text",
                        "text": summary,
                        "sourceLabel": "历史任务记录",
                        "taskReference": task_id,
                    },
                }
            elif (task_id in background_live and task_id != (active.code if active else None)
                  and last_turn.get(task_id) == item["id"]):
                item = {
                    **item,
                    "kind": "answer",
                    "answer": {
                        "card": "text",
                        "text": _background_task_turn_text(background_live[task_id]),
                        "sourceLabel": "后台持续任务",
                        "taskReference": task_id,
                    },
                }
            output.append(item)
        result["turns"] = output
    return result


async def response(session, user, turn, *, replayed=False):
    value = marker(turn)
    if not value:
        raise NotFound("原消息尚未保存")
    task = None
    if value.get("taskId"):
        try:
            task = await tasks.public(session, user, await tasks.own(session, user, value["taskId"]))
        except AppError as error:
            if error.status_code not in (403, 404):
                raise
    output = await retained.project_turn(session, user, turn)
    output = {**output, "taskReference": value.get("taskId")}
    if value.get("taskSummary"):
        output = task_answer(output, task, value.get("taskId"))
    return {
        "sessionId": value["sessionId"],
        "route": value["route"],
        "operation": value["operation"],
        "clientMessageId": value["clientMessageId"],
        "acceptedMessageId": value["clientMessageId"],
        "head": turn.code,
        "turn": output,
        "answerTurn": output if value["route"] == "answer" else None,
        "task": task,
        "clarification": value.get("clarification"),
        "replayed": replayed,
    }


def task_answer(turn, task, task_id):
    return {**turn, "kind": "answer", "answer": {
        "card": "text", "text": summary_text(task), "sourceLabel": "原任务已保存证据",
        "taskReference": task_id,
    }}


def summary_text(task):
    task = task or {}
    if task.get("evidenceUnavailable"):
        return task["evidenceUnavailable"]
    conclusion = task.get("conclusion")
    if not isinstance(conclusion, dict):
        return "原任务还没有可展示的完整结论；本轮没有重新读取业务数据。"
    if conclusion.get("status") == "goal_verified":
        from app.modules.qa.goal_acceptance import success_summary
        explanation = success_summary(conclusion.get("acceptance") or {},
                                      (task.get("goalRuntime") or {}).get("acceptanceLabels"))
        if explanation:
            return "根据已保存的核验记录，" + explanation
    if (conclusion.get("status") == "report_ready" and isinstance(conclusion.get("aiExplanation"), str)
            and conclusion["aiExplanation"].strip()):
        return "根据已保存的结果，" + conclusion["aiExplanation"]
    facts = conclusion.get("facts")
    if not isinstance(facts, list) or not facts:
        facts = [{"summary": conclusion.get("summary"), "warnings": conclusion.get("warnings", [])}]
    labels = {
        "sourceRows": "源对象记录数",
        "targetRows": "目标对象记录数",
        "checkedRows": "核查记录数",
        "primaryKeyNulls": "主键空值",
        "primaryKeyBlanks": "主键空白",
        "primaryKeyDuplicateRows": "主键重复记录",
        "foreignKeyNulls": "关联键空值",
        "foreignKeyBlanks": "关联键空白",
        "orphans": "无匹配目标的记录",
        "targetKeyDuplicateRows": "目标关联键重复记录",
        "total": "符合条件的记录数",
    }
    lines = ["以下是原任务已保存的证据，本轮没有重新读取业务数据："]
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        summary = fact.get("summary") if isinstance(fact.get("summary"), dict) else {}
        counts = [
            f"{label}：{summary[key]}"
            for key, label in labels.items()
            if type(summary.get(key)) in (int, float)
        ]
        if counts:
            lines.append("；".join(counts) + "。")
        warnings = fact.get("warnings") if isinstance(fact.get("warnings"), list) else []
        for warning in warnings:
            if isinstance(warning, dict) and isinstance(warning.get("message"), str):
                lines.append("来源提示：" + warning["message"])
    if len(lines) == 1:
        lines.append("原证据没有可直接说明的计数结论，请查看已保存步骤；不能据此推断当前业务状态。")
    return "\n".join(dict.fromkeys(lines))


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    return text


def parse(raw, message, pending, active):
    from app.modules.functions.runtime import json_value

    try:
        if not isinstance(raw, str) or len(raw) > 4000:
            raise ValueError()
        value = json.loads(_strip_json_fences(raw))
        json_value(value)
        if isinstance(value, dict):
            if value.get("kind") == "start_task":
                redundant = value.pop("deliverable", None)
                if value.get("completion") is None and redundant in ("observe_until", "verify_change", "deliver_report"):
                    value["completion"] = redundant
            for key in ("answerFromTask", "answer_from_task", "useActiveGoal", "use_active_goal", "approvalRequired", "approval_required", "refersToTask", "refers_to_task", "answersPending", "answers_pending"):
                if value.get(key) is None:
                    value.pop(key, None)
        decision = Decision.model_validate(value)
        if (
            decision.read_only_constraint is False
            and decision.kind != "revise"
            and not (decision.kind == "start_task" and decision.revision_kind == "replace")
        ):
            decision.read_only_constraint = (
                None  # Unchanged is never permission to lift a sticky restriction.
            )
        if tasks.contains_credentials(value):
            raise ValueError()
    except ValidationError as error:
        fields = {name for key, field in Decision.model_fields.items() for name in (key, field.alias)}
        _log.warning(
            "qa_dispatch_schema_invalid fields=%s",
            [
                (item["loc"][0] if item["loc"] and item["loc"][0] in fields else "unknown", item["type"])
                for item in error.errors(include_input=False)[:12]
            ],
        )
        raise AppError(
            "无法确认本轮意图，请明确希望了解或核对的具体内容", code="QA_DISPATCH_INVALID", status_code=422
        ) from None
    except (ValueError, TypeError, AppError):
        raise AppError(
            "无法确认本轮意图，请明确希望了解或核对的具体内容", code="QA_DISPATCH_INVALID", status_code=422
        ) from None
    if decision.source_turn_id is not None and pending and (pending.get("implicit") or pending.get("suspended")) and decision.kind not in ("answer", "clarify", "single_action"):
        raise AppError("返回先前的追问仅能补充原问答或确认草稿", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.answers_pending or (decision.source_turn_id is not None and decision.kind in ("answer", "clarify", "single_action")):
        if not pending or decision.recall or decision.source_turn_id not in (None, pending["id"]):
            raise AppError("本轮没有对应的待补充问题", code="QA_DISPATCH_INVALID", status_code=422)
        if decision.kind == "supplement" and active is None:
            decision.kind = "answer"
        if decision.kind not in ("answer", "single_action", "clarify"):
            raise AppError("补充信息只能接续当前未完成的问答或确认草稿", code="QA_DISPATCH_INVALID", status_code=422)
        if pending.get("implicit") and (decision.kind not in ("answer", "clarify") or not decision.quoted_question
                                       or decision.quoted_question not in pending["question"]):
            raise AppError("普通回答的补充必须引用其真实待答问题，且仅用于只读问答", code="QA_DISPATCH_INVALID", status_code=422)
        # The router may return a plain continuation after answering just the first of several inputs.
        remaining = pending.get("remainingQuestions") or []
        if remaining and decision.kind in ("answer", "single_action") and decision.remaining_questions is None:
            decision.kind, decision.question = "clarify", remaining[0]
            decision.remaining_questions = remaining[1:]
        decision.source_turn_id = pending["id"]
        if decision.kind == "answer" and pending["operation"] == "single_action":
            decision.kind = "single_action"
        decision.context_mode = "continue"
    if decision.recall is not None and (decision.kind != "answer" or decision.answer_from_task
                                      or decision.recall == "task_id" and active is None):
        raise AppError("回顾对象不适用于本轮", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.kind == "start_task":
        original = pending["message"] if pending and pending.get("id") == decision.source_turn_id else ""
        if not decision.evidence_quote or not any(decision.evidence_quote in part for part in (message,original)):
            raise AppError("只有原话明确要求在本轮之后持续推进才可创建任务；单次操作选single_action、查询选answer",
                           code="QA_DISPATCH_INVALID", status_code=422)
        if decision.completion is None:
            raise AppError("持续目标需要明确结束方式：observe_until、verify_change 或 deliver_report",
                           code="QA_DISPATCH_INVALID", status_code=422)
        decision.deliverable = "report" if decision.completion == "deliver_report" else "business"
        if decision.completion == "observe_until":
            decision.read_only_constraint = True
    if decision.source_turn_id is not None and (not pending or decision.source_turn_id != pending["id"]):
        raise AppError("本轮澄清来源无效", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.kind in ("followup", "supplement", "revise", "pause", "resume", "cancel") and active is None:
        raise AppError("没有可继续的原任务，请明确目标", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.kind == "supplement" and getattr(active, "state", None) != "waiting_input":
        raise AppError(
            "当前没有待补充问题；明确改变原目标应使用revise，不要使用supplement或复制原目标",
            code="QA_DISPATCH_INVALID",
            status_code=422,
        )
    if decision.kind == "answer" and not decision.answer_from_task and not decision.refers_to_task:
        # A plain answer performs no business write and cannot change the permissions of a previous task.
        decision.read_only_constraint = None
    if decision.rule_status and (decision.kind != "answer" or decision.rule_status not in message):
        raise AppError("规则名须来自当前问题的原话", code="QA_DISPATCH_INVALID", status_code=422)
    if (
        decision.kind in ("revise", "pause", "resume", "cancel") or decision.read_only_constraint is not None
        or decision.approval_required
    ) and (not decision.evidence_quote or decision.evidence_quote not in message):
        raise AppError("目标或限制变更缺少本轮原文依据", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.approval_required and decision.evidence_quote:
        _PRE_APPROVAL_CUES = (
            "审批", "批准", "先给我看", "先让我", "执行前", "操作前", "下发前", "修改前",
            "确认后再", "经我确认", "等我确认", "先确认再", "不要直接", "别直接",
            "人工确认", "人工审核", "需要我确认", "征得我同意", "方案给我",
        )
        _POST_VERIFY_RE = re.compile(
            r"(?:验收确认|核验确认|确认.{0,10}(?:生效|启用|成功|完成|状态|结果|是否|达标|一致|存在))"
        )
        quote = decision.evidence_quote
        if _POST_VERIFY_RE.search(quote) and not any(cue in quote for cue in _PRE_APPROVAL_CUES):
            decision.approval_required = False
    if decision.approval_required and decision.kind not in ("single_action", "start_task", "revise", "clarify"):
        raise AppError("审批方式变更须创建或修订目标", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.kind == "clarify" and not decision.question:
        raise AppError("澄清缺少具体问题", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.answer_from_task and (decision.kind != "answer" or active is None):
        raise AppError("没有原任务结论可供解释", code="QA_DISPATCH_INVALID", status_code=422)
    if decision.kind == "revise" and decision.revision_kind is None:
        raise AppError(
            "目标修订须明确保留原目标细化还是替换目标", code="QA_DISPATCH_INVALID", status_code=422
        )
    if decision.use_active_goal and active and getattr(active, "state", None) != "completed":
        raise AppError(
            "原事项尚未完成；回答原问题应补充，继续原检查应恢复，不能复制原目标另建事项",
            code="QA_DISPATCH_INVALID",
            status_code=422,
        )
    if decision.use_active_goal and (
        decision.kind != "start_task"
        or active is None
        or not decision.evidence_quote
        or decision.evidence_quote not in message
    ):
        raise AppError("重新检查缺少原目标或本轮明确原文依据", code="QA_DISPATCH_INVALID", status_code=422)
    if (
        active
        and active.task_type != "goal-agent-v1"
        and decision.kind in ("followup", "supplement", "revise")
    ):
        raise AppError(
            "固定核查不能转换目标，请提出新目标或单轮问题", code="QA_DISPATCH_INVALID", status_code=422
        )
    return decision


def _excerpt_context_text(text: str, limit: int = 450) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    tail = min(180, limit // 3)
    head = max(0, limit - tail - 3)
    return f"{clean[:head]}\n…\n{clean[-tail:]}"


def _recent_conversation(conversation, tasks_by_code=None, *, limit=6, max_chars=3200, references=None):
    """Use the same authorized answer references as the reader. Task notes are status only."""
    turns = getattr(conversation, "turns", None) or []
    trusted = {r["turnId"]: r.get("reply", {}) for r in (references or [])}
    collected = []
    for turn in reversed(turns):
        plan = getattr(turn, "sem_plan", None) or {}
        wb = marker(turn) or {}
        ref = trusted.get(turn.code)
        clarification = (wb.get("clarification") or {}).get("question")
        task = (tasks_by_code or {}).get(wb.get("taskId"))
        if references is not None and ref is None and not task:
            # Older or newly inaccessible answers must not feed model prompts.
            break
        question = (getattr(turn, "question", "") or "").strip()
        note = (ref or {}).get("text") or clarification or ""
        if task:
            note = f"任务状态：{task.state}"
        if question and not tasks.contains_credentials([question,note]):
            item = {"turnId": turn.code, "route": wb.get("route") or (ref or {}).get("kind","answer"),
                    "user": _excerpt_context_text(question,350)}
            if note:
                item["assistant"] = _excerpt_context_text(note,450)
            collected.append(item)
        if plan.get("contextReset") or len(collected)>=limit:
            break
    collected.reverse()
    while len(collected)>1 and len(json.dumps(collected,ensure_ascii=False))>max_chars:
        collected.pop(0)
    return collected


async def routing_history(session, user, conversation, records):
    from app.common.sql_guard import ensure_governed_tables
    from app.modules.qa import conversation_context, query_context
    from app.modules.versioning.repo import ReleaseRepo

    if not conversation.turns:
        return []
    await ensure_governed_tables(session)
    release = await ReleaseRepo(session).latest()
    runtime = await query_context.runtime_fingerprint(session, user)
    refs = conversation_context.history(conversation, release, user.ontology_id, conversation.owner_id,
                                        runtime=runtime, budget_chars=6000)
    # A summarized or empty response still has a user message. Carry that
    # question through the same authority boundary without copying result rows.
    indexed = {r["turnId"] for r in refs}
    for turn in islice(query_context.history_turns(conversation, release, user.ontology_id, conversation.owner_id,
                                                  runtime=runtime, include_workbench=True), 6):
        if turn.code not in indexed:
            refs.append({"turnId": turn.code, "reply": {}})
    return _recent_conversation(conversation, {t.code:t for t in records
        if getattr(t,"data_purpose",None)==session.info.get("data_purpose")}, references=refs)


def same_input_context(source, head):
    plan, current = source.sem_plan or {}, head.sem_plan or {}
    return (source.session_id == head.session_id and source.ontology_id == head.ontology_id
            and source.release_id == head.release_id and plan.get("runtime") == current.get("runtime")
            and plan.get("conversation") == current.get("conversation")
            and (marker(source) or {}).get("dataPurpose") == (marker(head) or {}).get("dataPurpose"))


def pending_inputs(conversation, checkpoint, head):
    """Rehydrate user answers from immutable turns, without replaying model outputs as values."""
    by_id = {t.code: t for t in conversation.turns}
    inputs = []
    for ref in checkpoint.get("inputs", []):
        asked = by_id.get(ref.get("questionTurnId"))
        answered = by_id.get(ref.get("answerTurnId"))
        if not asked or not answered or not asked.seq < answered.seq <= head.seq:
            return None
        for source in (asked, answered):
            if not same_input_context(source, head):
                return None
        value = answered.question
        if not value or tasks.contains_credentials(value):
            return None
        inputs.append({"questionTurnId": asked.code, "answerTurnId": answered.code,
                       "question": ref.get("question", ""), "value": value})
    return inputs


async def _capability_digest(session, user) -> dict | None:
    """Fast, permission-scoped, cached ontology capability summary for intent routing."""
    if (
        session is None
        or user is None
        or not hasattr(session, "scalars")
        or not hasattr(user, "func")
        or not isinstance(getattr(session, "info", None), dict)
        or not session.info.get("ontology_id")
    ):
        return None
    try:
        from app.modules.qa.ontology_subgraph import build_authorized_graph

        graph = await build_authorized_graph(session, user)
    except Exception:
        return None
    objects = [
        {"id": oid, "name": obj.get("name") or oid}
        for oid, obj in list((graph.get("objects") or {}).items())[:24]
        if obj.get("rowAccess") != "none"
    ]
    actions = [
        {
            "id": a["id"],
            "name": a.get("name") or a["id"],
            "targetObject": a.get("object"),
            "policy": (a.get("policy") or {}).get("mode") if isinstance(a.get("policy"), dict) else a.get("policy"),
        }
        for a in (graph.get("actions") or [])[:24]
        if a.get("rowAccess") != "none"
    ]
    connectors = [
        {
            "sysCode": c.get("sysCode"),
            "opCode": c.get("opCode"),
            "name": c.get("name") or c.get("opCode"),
        }
        for c in (graph.get("connectors") or [])[:12]
    ]
    rules = [
        {
            "id": r["id"],
            "name": r.get("name") or r["id"],
            "trigger": r.get("trigger"),
            **({"actionType": r["actionType"]} if r.get("actionType") else {}),
        }
        for r in (graph.get("rules") or [])[:12]
        if r.get("rowAccess") != "none"
    ]
    automations: list[dict] = []
    try:
        from app.core.schema_probe import relation_exists
        from app.modules.automation.models import Automation

        if (user.func or {}).get("rules") in ("view", "manage") and await relation_exists(session, "public.automation"):
            oid = require_ontology_id(session)
            rows = (
                await session.execute(
                    select(Automation.code, Automation.name)
                    .where(Automation.ontology_id == oid, Automation.enabled.is_(True))
                    .order_by(Automation.code)
                    .limit(8)
                )
            ).all()
            automations = [{"id": code, "name": name} for code, name in rows]
    except Exception:
        automations = []
    digest = {
        k: v
        for k, v in (
            ("objects", objects),
            ("actions", actions),
            ("connectors", connectors),
            ("rules", rules),
            ("automations", automations),
        )
        if v
    }
    if not digest or tasks.contains_credentials(digest):
        return None
    return digest


async def classify(session, user, conversation, message, nonce, active, expected_version, *, linked_tasks=None):
    from app.modules.admin.model_settings import load_model_runtime

    if tasks.contains_credentials(message):
        raise Forbidden("消息包含访问凭据，请移除后发送", code="GOAL_CONTEXT_CREDENTIAL")
    recent_conv = await routing_history(session, user, conversation, linked_tasks or [])
    previous_turn = conversation.turns[-1] if conversation.turns else None
    pending = None
    if previous_turn and recent_conv and recent_conv[-1]["turnId"] == previous_turn.code:
        previous_wb = marker(previous_turn) or {}
        held_id = previous_wb.get("heldInputTurnId")
        source = previous_turn
        if held_id:
            held = next((t for t in reversed(conversation.turns) if t.code == held_id and t.seq < previous_turn.seq), None)
            if held and same_input_context(held, previous_turn):
                source = held
        wb = marker(source) or {}
        answer = (source.snapshot or {}).get("answer") or {}
        followup = (wb.get("clarification") or {}).get("question")
        if not followup and answer.get("card") == "clarify":
            followup = answer.get("text") or (answer.get("clarify") or {}).get("question")
        implicit = False
        if not followup and source is previous_turn and wb.get("operation") == "answer" and answer.get("card") == "text":
            # Older replies sometimes asked for a required value in ordinary prose. Only reuse the
            # authorized excerpt, and require the classifier to quote the question before binding it.
            followup = recent_conv[-1].get("assistant")
            implicit = bool(followup)
        if followup and not tasks.contains_credentials(followup):
            checkpoint = wb.get("pendingInput") or (wb.get("answeredInput") if implicit else None) or {}
            inputs = pending_inputs(conversation, checkpoint, source)
            if inputs is not None:
                pending = {"id": source.code, "message": checkpoint.get("request") or wb.get("clarificationMessage") or source.question,
                           "question": followup, "operation": checkpoint.get("operation") or wb.get("operation"),
                           "rootTurnId": checkpoint.get("rootTurnId") or source.code, "inputs": inputs,
                           "remainingQuestions": checkpoint.get("remainingQuestions", []),
                           "suspended": source is not previous_turn, "implicit": implicit}
    runtime = await load_model_runtime(session, "qa")
    if not runtime.value.enabled or (
        runtime.value.auth_mode == "key" and not runtime.api_key.get_secret_value()
    ):
        raise QaLlmUnavailable()
    if progress := session.info.get("assistant_progress"):
        progress("understanding", "正在识别本次问题与当前事项的关系")
    calls, version = 0, expected_version

    async def reserve():
        # Count actual network invocations, including provider option negotiation.
        # The semantic repair loop below has its own bounded attempt count.
        nonlocal calls
        calls += 1

    use_fast_router = DashScopeLLM is _REAL_DASHSCOPE_LLM
    if use_fast_router:
        llm = DashScopeLLM(
            runtime.api_key.get_secret_value(),
            runtime.value.model,
            runtime.value.base_url,
            runtime.value.timeout_sec,
            before_dispatch=reserve,
            fast_model=getattr(runtime.value, "fast_model", None),
            provider=runtime.chat_provider,
        ).fast_variant()
    else:
        llm = DashScopeLLM(
            runtime.api_key.get_secret_value(),
            runtime.value.model,
            runtime.value.base_url,
            runtime.value.timeout_sec,
            before_dispatch=reserve,
        )
    task_context = None
    if active:
        active_phase = ((active.context or {}).get("goalRuntime") or {}).get("phase")
        task_context = {
            "id": active.code,
            "goal": active.goal,
            "state": active.state,
            **({"phase": active_phase} if active_phase else {}),
            "version": active.lock_version,
            "taskType": active.task_type,
            "readOnlyConstraint": tasks.explicit_read_only(active),
        }
        if active.state == "waiting_input":
            public = await tasks.public(session, user, active)
            if not public.get("evidenceUnavailable"):
                task_context["question"] = public.get("question")
    previous_reply = recent_conv[-1].get("assistant") if recent_conv else None
    capability_digest = await _capability_digest(session, user)
    messages = [
        {"role": "system", "content": GUIDE},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "message": message,
                    "pendingClarification": ({**{k: v for k, v in pending.items() if k != "inputs"},
                                             "inputs": [{"question": i["question"], "value": _excerpt_context_text(i["value"], 200)}
                                                        for i in pending["inputs"][-8:]]} if pending else None),
                    "previousAssistantReply": previous_reply,
                    "recentConversation": recent_conv,
                    "activeTask": task_context,
                    "taskAvailability": session.info.get("workbench_task_availability"),
                    "conversationConstraint": session.info.get("workbench_conversation_constraint"),
                    "answeringQuestionId": session.info.get("workbench_question_id"),
                    "correctingEarlierStep": bool(session.info.get("qa_correction_context")),
                    **({"ontologyCapabilities": capability_digest} if capability_digest else {}),
                },
                ensure_ascii=False,
            ),
        },
    ]
    try:
        if tasks.contains_credentials(messages):
            raise Forbidden("当前分流上下文包含访问凭据", code="GOAL_CONTEXT_CREDENTIAL")
        for attempt in range(2):
            trace = session.info.get("qa_turn_trace") or AgentTraceBuilder(channel="qa")
            step = trace.start_step(kind="thinking", title="识别提问意图", model_call=True)
            report_step = session.info.get("assistant_trace_step")
            if report_step:
                report_step(dict(step))
            try:
                kwargs = {"thinking": "off", "max_tokens": 512} if use_fast_router else {}
                raw = await trace.measure_model(step, llm.generate_json(messages, **kwargs))
            except BaseException:
                trace.finish_step(step["id"], status="error")
                raise
            else:
                trace.finish_step(step["id"])
            finally:
                if report_step:
                    report_step(dict(step))
            try:
                return parse(raw, message, pending, active), calls, version, pending
            except AppError as error:
                _log.warning("qa_dispatch_intent_invalid code=%s reason=%s", error.code, error.message)
                if attempt:
                    return (
                        Decision(kind="clarify", question="你希望了解或核对的具体内容是什么？"),
                        calls,
                        version,
                        pending,
                    )
                retry_hint = "上一次分类未符合输出合同：" + error.message
                if active is None and "没有可继续的原任务" in error.message:
                    retry_hint += (
                        "（注意：activeTask为null时不可用supplement/followup/revise；"
                        "若结合recentConversation/pendingClarification后意图为业务修改或动作执行，"
                        "请区分单次操作single_action和需要后台推进的start_task；若仅查询则返回kind=answer；"
                        "回复pendingClarification时可带其sourceTurnId）"
                    )
                messages[0] = {"role":"system","content":GUIDE + "\n" + retry_hint +
                               "。重新分类同一条用户消息，只输出允许的键，不把内部纠错当成用户消息。"}
    finally:
        await llm._client.close()


_REAL_CLASSIFY = classify


@contextmanager
def _bind_correction_context(session, correction_ctx: dict | None):
    prior = session.info.get("qa_correction_context")
    if isinstance(correction_ctx, dict) and correction_ctx:
        session.info["qa_correction_context"] = correction_ctx
    else:
        session.info.pop("qa_correction_context", None)
    try:
        yield
    finally:
        if prior is None:
            session.info.pop("qa_correction_context", None)
        else:
            session.info["qa_correction_context"] = prior


class _ReplayedDispatch(Exception):
    def __init__(self, reply):
        self.reply = reply


async def dispatch(session, user, ctx, body, llm=None):
    prior_trace = session.info.get("qa_turn_trace")
    session.info["qa_turn_trace"] = AgentTraceBuilder(channel="qa")
    try:
        with use_thinking_preference(body.thinking_enabled):
            return await _dispatch(session, user, ctx, body, llm)
    except _ReplayedDispatch as replayed:
        return replayed.reply
    finally:
        if prior_trace is None:
            session.info.pop("qa_turn_trace", None)
        else:
            session.info["qa_turn_trace"] = prior_trace


async def _dispatch(session, user, ctx, body, llm):
    from app.modules.qa import chain
    from app.modules.qa.router import _ask_once, create_session
    from app.modules.qa.schemas import AskIn, SessionCreateIn

    human(user)
    if ctx.read_only:
        raise Forbidden("历史或预览模式不能发送新消息", code="READONLY")
    if require_ontology_id(session) != user.ontology_id:
        raise Forbidden("会话身份与本体范围不一致")
    pk, _ = await qa.effective_user(session, user, ctx)
    await request_lock(session, user, body.client_message_id)
    digest = hashlib.sha256(
        json.dumps(
            body.model_dump(mode="json", by_alias=True, exclude_unset=True,
                            exclude={"thinking_enabled"} if body.thinking_enabled is None else set()),
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    old = await accepted(session, pk, body.client_message_id)
    if old:
        if marker(old)["bodyHash"] != digest:
            raise IdempotencyConflict("原消息编号对应不同内容，请恢复原会话")
        return await response(session, user, old, replayed=True)
    sid = body.session_id
    if sid is None:
        created = await create_session(SessionCreateIn(), session, user, ctx)
        sid = created.id
    conversation = await qa.read_session(session, sid, settled=True)
    if conversation is None or conversation.owner_id != pk:
        raise NotFound("会话不存在")
    head = conversation.turns[-1].code if conversation.turns else None
    if "expected_head" in body.model_fields_set and body.expected_head != head:
        raise Conflict("会话已有更新，请同步历史后再发送", code="QA_CONTEXT_CONFLICT")
    availability = await task_availability(session, user)
    session.info["workbench_task_availability"] = availability
    records = await linked(session, user, sid) if availability["ready"] else []
    active = records[0] if records else None
    if body.task_id:
        if not availability["ready"]:
            raise AppError(availability["message"], code="QA_TASK_SCHEMA_NOT_READY", status_code=503)
        active = await tasks.own(session, user, body.task_id)
        if active.data_purpose != session.info.get("data_purpose"):
            raise NotFound("当前数据用途下未找到所选任务")
        linked_id = (active.context or {}).get("conversationId")
        if linked_id != sid and await live_conversation(session, pk, linked_id, active.code):
            raise Conflict("该任务属于另一会话，请恢复原会话", code="QA_CONTEXT_CONFLICT")
    expected = (
        body.expected_task_version
        if body.expected_task_version is not None
        else active.lock_version
        if active
        else None
    )
    if active and body.question_id and expected != active.lock_version:
        raise Conflict("任务已有更新，请同步原任务", code="VERSION_CONFLICT")
    read_only = tasks.explicit_read_only(active) if active else False
    constraint_source = (active.context or {}).get("readOnlySource") if active else None
    session.info["workbench_conversation_constraint"] = {
        "scope": "current-task",
        "readOnly": read_only,
        "source": constraint_source,
    }
    session.info["workbench_question_id"] = body.question_id
    choice_ids = set()
    if body.question_id is not None:
        if (
            active is None
            or active.task_type != "goal-agent-v1"
            or active.state != "waiting_input"
            or body.question_id != active.question_id
        ):
            raise Conflict("待补充问题已变化，请同步原任务", code="QA_TASK_QUESTION_CHANGED")
        for option in ((active.context or {}).get("question") or {}).get("options", []):
            value = option if isinstance(option, dict) else {"id": option, "label": option}
            if isinstance(value.get("id"), str) and body.message in (value["id"], value.get("label")):
                choice_ids.add(value["id"])
    from app.modules.qa.message_queue import peek_correction_context, pop_correction_context

    correction_ctx = getattr(body, "correction_context", None)
    if not isinstance(correction_ctx, dict) or not correction_ctx:
        correction_ctx = peek_correction_context(body.client_message_id)
    queued = bool(body.session_id and session.info.get("assistant_delivery"))
    original_scope = (conversation.scope, conversation.caliber) if queued else None

    async def resume_dispatch():
        from app.common.auth import resolve_user

        await request_lock(session, user, body.client_message_id)
        await get_adapter(session).xact_lock(session, f"qa.session.ask.{sid}")
        if await resolve_user(session, user.id, user.tenant_id) != user:
            raise Conflict("推理期间访问范围已变化，请重新提问", code="QA_CONTEXT_CONFLICT")
        previous = await accepted(session, pk, body.client_message_id)
        if previous is not None:
            if marker(previous)["bodyHash"] != digest:
                raise IdempotencyConflict("原消息编号对应不同内容")
            raise _ReplayedDispatch(await response(session, user, previous, replayed=True))
        latest = await session.scalar(select(QaTurn.code).where(QaTurn.session_id == conversation.id)
                                      .order_by(QaTurn.seq.desc()).limit(1))
        current_scope = (await session.execute(select(QaSession.scope, QaSession.caliber).where(
            QaSession.id == conversation.id, QaSession.owner_id == pk))).one_or_none()
        if latest != head or current_scope is None or tuple(current_scope) != original_scope:
            raise Conflict("推理期间对话已变化，请同步后继续", code="QA_CONTEXT_CONFLICT")

    @asynccontextmanager
    async def inference():
        from app.modules.qa.model_wait import model_read_phase

        async with model_read_phase(session, resume_dispatch) if queued else nullcontext():
            yield

    linked_request = None
    if active and (active.context or {}).get("conversationId") == sid:
        linked_request = {"taskId": active.code, "state": active.state}
        if not tasks.contains_credentials(active.goal):
            linked_request["userGoal"] = active.goal
    if len(choice_ids) == 1:
        # A bound catalog choice is already explicit; another model call can only reinterpret it.
        decision, calls, task_version, pending = Decision(kind="supplement"), 0, expected, None
    else:
        async with inference():
            with _bind_correction_context(session, correction_ctx):
                if classify is _REAL_CLASSIFY:
                    decision, calls, task_version, pending = await classify(
                        session,
                        user,
                        conversation,
                        body.message,
                        body.client_message_id,
                        active,
                        expected,
                        linked_tasks=records,
                    )
                else:
                    decision, calls, task_version, pending = await classify(
                        session, user, conversation, body.message, body.client_message_id, active, expected
                    )
    if decision.recall == "previous_question":
        previous = conversation.turns[-1] if conversation.turns else None
        text = (previous.question if previous and not previous.is_seed and
                previous.session_id == conversation.id and previous.ontology_id == user.ontology_id else None)
        if previous and (marker(previous) or {}).get("dataPurpose") != session.info.get("data_purpose"):
            text = None
        linked_request = {"requestedField": "previousQuestion",
                          "previousQuestion": text if text and not tasks.contains_credentials(text) else None}
    elif decision.recall == "task_id" and linked_request:
        linked_request["requestedField"] = "taskId"
    elif decision.kind in ("answer","single_action") and not decision.refers_to_task:
        linked_request = None
    if active and (decision.use_active_goal or decision.kind in ("followup","supplement","pause","resume","cancel","revise")):
        await session.refresh(active)  # A background worker can advance the target while intent is being classified.
        if decision.use_active_goal:
            tasks.version(active, task_version)
            if active.state != "completed":
                raise Conflict("原事项尚未完成，请在原事项中继续核对", code="QA_CONTEXT_CONFLICT")
        if (
            decision.kind == "supplement"
            and body.question_id is not None
            and body.question_id != active.question_id
        ):
            raise Conflict("待补充问题已变化，请同步原任务", code="QA_TASK_QUESTION_CHANGED")
    continuing = (
        decision.kind in ("followup", "supplement", "pause", "resume", "cancel")
        or decision.answer_from_task
        or decision.use_active_goal
        or (decision.kind == "revise" and decision.revision_kind == "refine")
    )
    if not continuing:
        read_only, constraint_source = False, None
        # Only an explicit continuation of a pending question inherits its original instruction.
        if decision.source_turn_id:
            original = next(
                (marker(turn) for turn in conversation.turns if turn.code == decision.source_turn_id), None
            )
            if original:
                read_only = original.get("readOnlyConstraint") is True
                constraint_source = original.get("readOnlySource")
    approval_required = decision.approval_required
    if decision.source_turn_id:
        original = next((marker(turn) for turn in conversation.turns
                         if turn.code == decision.source_turn_id), None)
        approval_required = approval_required or bool(original and original.get("approvalRequired"))
    if decision.read_only_constraint is not None:
        read_only = decision.read_only_constraint
        constraint_source = {"messageId": body.client_message_id, "quote": decision.evidence_quote}
    tighten = bool(
        active
        and continuing
        and active.task_type == "goal-agent-v1"
        and read_only
        and (decision.read_only_constraint is True or not tasks.explicit_read_only(active))
    )
    message = body.message
    completed_inputs = []
    if decision.source_turn_id:
        completed_inputs = [*pending["inputs"], {"question": decision.quoted_question or pending["question"], "value": body.message,
                                                 "questionTurnId": pending["id"]}]
        # Only the user's words can serve as literal target/parameter evidence.
        message = "\n用户补充：".join([pending["message"], *(item["value"] for item in completed_inputs)])
    if decision.use_active_goal or (decision.kind == "revise" and decision.revision_kind == "refine"):
        message = active.goal + "\n本轮明确调整：" + message
    single_action_settings = None
    if decision.kind == "single_action" and not decision.answer_from_task and not read_only:
        from app.modules.qa import goal_runtime

        try:
            await task_schema_ready(session, user)
            candidate_settings = await goal_runtime.effective_profile(session, user)
        except AppError:
            candidate_settings = None
        if (
            candidate_settings
            and candidate_settings.enabled
            and goal_runtime.auto_write_allowed(candidate_settings)
        ):
            single_action_settings = candidate_settings
    starting_task = decision.kind == "start_task" or single_action_settings is not None
    route, task, clarification = "task", None, None
    if (
        decision.kind == "answer"
        or (decision.kind == "single_action" and single_action_settings is None)
    ) and not decision.answer_from_task:
        own_llm = llm is None
        if own_llm:
            from app.modules.admin.model_settings import load_model_runtime
            from app.modules.qa.llm import get_llm

            llm = get_llm(await load_model_runtime(session, "qa"))
        try:
            from app.modules.qa.readonly import shared_local_reads

            async with inference(), shared_local_reads(session):
                with _bind_correction_context(session, correction_ctx):
                    async with nullcontext(None) if queued else chain.open_qa_conn(user.ontology_id) as conn:
                        turn = await _ask_once(
                            session, conn, llm, user, ctx, pk, sid, AskIn(question=body.message, expected_head=head),
                            on_status=session.info.get("assistant_progress"),
                            exploration_mode=body.goal_mode,
                            single_action=decision.kind == "single_action",
                            independent_turn=decision.context_mode == "independent" and not decision.source_turn_id and not decision.recall,
                            clarified_request=message if decision.source_turn_id else None,
                            filled_inputs=completed_inputs,
                            rule_status=decision.rule_status,
                            linked_task_request=linked_request,
                            **({"settled_session": conversation} if queued else {}),
                        )
        finally:
            if own_llm and (client := getattr(llm, "_client", None)) is not None:
                await client.close()
        route = "answer"
    else:
        if decision.answer_from_task:
            route, task = "answer", await tasks.own(session, user, active.code)
        elif decision.kind == "clarify":
            route, clarification = "clarify", {"question": decision.question}
        elif starting_task:
            if len(message) > 1000:
                raise AppError(
                    "补充后的目标超过1000字，请重新明确完整目标", code="QA_DISPATCH_INVALID", status_code=422
                )
            if single_action_settings is None:
                await task_schema_ready(session, user)
            from app.modules.qa import goal_runtime
            settings = single_action_settings or await goal_runtime.effective_profile(session, user)
            runtime_options = {}
            if settings and settings.enabled:
                inferred_scope = (
                    await _infer_explicit_scope(session, user, message, settings)
                    if classify is _REAL_CLASSIFY
                    else []
                )
                auto_no_req_work = (
                    classify is _REAL_CLASSIFY
                    and not await _mentions_required_work(session, user, message, settings)
                )
                runtime_options["runtime_goal"] = {
                    "mode": "plan" if read_only or approval_required else body.goal_mode,
                    "deliverable": decision.deliverable or ("business" if decision.kind == "single_action" else "report"),
                    "scope": inferred_scope,
                    **({"requiredWork": []} if auto_no_req_work else {}),
                }
            task, _ = await tasks.create(
                session,
                user,
                message,
                None,
                "dispatch-" + body.client_message_id,
                task_type="goal-agent-v1",
                suggestion_mode=None if runtime_options else "confirm-required",
                read_only_constraint=read_only,
                **runtime_options,
            )
            task.model_calls_used += calls
            conv_context = await routing_history(session, user, conversation, records)
            task.context = {
                **task.context,
                "routingModelCalls": calls,
                "conversationId": sid,
                "readOnlySource": constraint_source,
                **({"conversationContext": conv_context} if conv_context else {}),
            }
        else:
            task = await tasks.own(session, user, active.code, lock=True)
            tasks.version(task, task_version)
            if decision.kind in ("followup", "supplement"):
                await tasks.message(
                    session,
                    user,
                    task,
                    task_version,
                    body.client_message_id,
                    body.message,
                    decision.kind,
                    (body.question_id or task.question_id) if decision.kind == "supplement" else None,
                    read_only_constraint=True if tighten else None,
                )
            elif decision.kind == "revise":
                if len(message) > 1000:
                    raise AppError(
                        "细化后的目标超过1000字，请明确替换为完整简短目标",
                        code="QA_DISPATCH_INVALID",
                        status_code=422,
                    )
                if decision.read_only_constraint is None and decision.revision_kind == "refine":
                    if (task.context or {}).get("goalRuntime"):
                        read_only = read_only or tasks.explicit_read_only(task)
                    else:
                        read_only = read_only or bool((task.context or {}).get(
                            "readOnlyConstraint", not (task.context or {}).get("allowActions")))
                await tasks.revise(
                    session,
                    user,
                    task,
                    task_version,
                    body.client_message_id,
                    message,
                    suggestion_mode="confirm-required",
                    read_only_constraint=read_only,
                    approval_required=approval_required,
                    goal_mode=body.revision_mode,
                )
            elif decision.kind == "pause":
                await tasks.pause(session, task, task_version)
            elif decision.kind == "resume":
                await tasks.resume(session, user, task, task_version)
            elif decision.kind == "cancel":
                await tasks.cancel(session, task, task_version)
            if not (task.context or {}).get("conversationId"):
                task.context = {**(task.context or {}), "conversationId": sid}
        if (
            task
            and decision.read_only_constraint is not None
            and (starting_task or decision.kind in ("followup", "supplement", "revise"))
        ):
            task.context = {
                **(task.context or {}),
                "workbenchConstraints": [
                    *(task.context or {}).get("workbenchConstraints", []),
                    {
                        "messageId": body.client_message_id,
                        "readOnly": decision.read_only_constraint,
                        "quote": decision.evidence_quote,
                        "goalRevision": task.goal_revision,
                    },
                ][-40:],
            }
        await get_adapter(session).xact_lock(session, f"qa.session.turn.{sid}")
        seq = (
            await session.scalar(select(func.max(QaTurn.seq)).where(QaTurn.session_id == conversation.id))
            or 0
        ) + 1
        text = (
            decision.question
            if clarification
            else "已查阅原任务保存的结论，本轮未重新读取业务数据"
            if decision.answer_from_task
            else "已将本条消息交给原任务处理"
            if task and not starting_task
            else "正在处理你的请求。"
        )
        turn = QaTurn(
            code=f"{sid}-T{seq:03d}",
            session_id=conversation.id,
            seq=seq,
            kind=TurnKind.system,
            status=TurnStatus.done,
            question=body.message,
            snapshot={"text": text, **({"agentTrace": session.info["qa_turn_trace"].build()}
                                       if session.info["qa_turn_trace"].steps else {})},
            sem_plan={},
            asked_at=clock.now(),
            created_by=user.id,
        )
        from app.common.sql_guard import ensure_governed_tables
        from app.modules.qa import query_context
        from app.modules.versioning.repo import ReleaseRepo
        await ensure_governed_tables(session)
        release = await ReleaseRepo(session).latest()
        turn.release_id = release.id if release else None
        turn.answered_ver = release.ver if release else None
        turn.sem_plan = {
            "conversation": query_context.session_context(user.ontology_id,pk,conversation.scope,conversation.caliber),
            "runtime": await query_context.runtime_fingerprint(session,user),
        }
        session.add(turn)
    if tighten and not starting_task and decision.kind not in ("followup", "supplement", "revise"):
        task = await tasks.own(session, user, active.code, lock=True)
        if decision.kind == "answer":
            tasks.version(task, task_version)
        context = deepcopy(task.context or {})
        await tasks.tighten_read_only(session, task, context)
        task.context = {
            **context,
            "readOnlySource": constraint_source,
            "workbenchConstraints": [
                *context.get("workbenchConstraints", []),
                {
                    "messageId": (constraint_source or {}).get("messageId", body.client_message_id),
                    "readOnly": True,
                    "quote": (constraint_source or {}).get("quote", decision.evidence_quote),
                    "goalRevision": task.goal_revision,
                },
            ][-40:],
        }
    if task and (read_only or decision.read_only_constraint is not None):
        task.context = {**(task.context or {}), "readOnlySource": constraint_source}
    if body.thinking_enabled is not None:
        turn.snapshot = {**(turn.snapshot or {}), "thinkingEnabled": body.thinking_enabled}
        if task and (starting_task or decision.kind in ("followup", "supplement", "revise", "resume")):
            task.context = {**(task.context or {}), "thinkingEnabled": body.thinking_enabled}
    turn.question = body.message
    awaiting_input = clarification or ((turn.snapshot or {}).get("answer") or {}).get("card") == "clarify"
    pending_input = None
    if awaiting_input or (decision.source_turn_id and decision.kind == "answer"):
        resume_kind = pending["operation"] if decision.source_turn_id else (decision.resume_kind or decision.kind)
        pending_input = {
            "rootTurnId": pending["rootTurnId"] if decision.source_turn_id else turn.code,
            "request": pending["message"] if decision.source_turn_id else body.message,
            "operation": resume_kind,
            "remainingQuestions": decision.remaining_questions or [],
            "inputs": [{"questionTurnId": item["questionTurnId"], "answerTurnId": item.get("answerTurnId", turn.code),
                        "question": item["question"][:300]} for item in completed_inputs],
        }
    turn.sem_plan = {
        **(turn.sem_plan or {}),
        "workbench": {
            "schemaVersion": 1,
            "clientMessageId": body.client_message_id,
            "bodyHash": digest,
            "sessionId": sid,
            "route": route,
            "operation": decision.kind,
            "taskId": task.code if task else None,
            "clarification": clarification,
            "dataPurpose": session.info.get("data_purpose"),
            **({("pendingInput" if awaiting_input else "answeredInput"): pending_input} if pending_input else {}),
            **({"heldInputTurnId": pending["id"]} if pending and not pending.get("implicit")
               and decision.keep_pending and not decision.source_turn_id and not awaiting_input and decision.kind == "answer" else {}),
            "routingModelCalls": calls,
            "taskSummary": decision.answer_from_task,
            "readOnlyConstraint": read_only,
            "approvalRequired": approval_required,
            "constraintScope": "task",
            "readOnlySource": constraint_source,
        },
    }
    if active and body.task_id and (active.context or {}).get("conversationId") != sid:
        original = await tasks.own(session, user, active.code, lock=True)
        linked_id = (original.context or {}).get("conversationId")
        if linked_id != sid and await live_conversation(session, pk, linked_id, original.code):
            raise Conflict("该任务已关联另一会话，请恢复原会话", code="QA_CONTEXT_CONFLICT")
        original.context = {**(original.context or {}), "conversationId": sid}
    if (not getattr(conversation, "title", None) or conversation.title == "新对话") and body.message:
        conversation.title = qa.derive_session_title(body.message)
    conversation.last_at = clock.now()
    await session.flush()
    pop_correction_context(body.client_message_id)
    if task is not None:
        from app.modules.qa.wakeup import notify_queue, notify_task

        notify_task(user.ontology_id)
        notify_queue(user.ontology_id, sid)
    return await response(session, user, turn)


async def recover(session, user, ctx, nonce):
    human(user)
    if ctx.read_only:
        raise Forbidden("请在当前真实身份下恢复原消息", code="READONLY")
    pk, _ = await qa.effective_user(session, user, ctx)
    await request_lock(session, user, nonce)
    turn = await accepted(session, pk, nonce)
    if turn is None:
        return {"state": "notaccepted", "accepted": False, "clientMessageId": nonce}
    return {"state": "accepted", "accepted": True, **await response(session, user, turn, replayed=True)}


async def history(session, user, ctx, page, size):
    human(user)
    pk, _, viewer = await qa.effective_viewer(session, user, ctx)
    availability = (
        {"ready": False, "message": "历史或预览模式仅提供问答历史"}
        if ctx.read_only
        else await task_availability(session, viewer)
    )
    activity = QaSession.last_at
    state = literal(None)
    if availability["ready"]:
        task_activity = (
            select(func.max(QaTask.updated_at))
            .where(
                QaTask.owner_code == viewer.id,
                QaTask.context["conversationId"].as_string() == QaSession.code,
                task_conversation_link(QaSession.id, QaTask.code),
            )
            .correlate(QaSession)
            .scalar_subquery()
        )
        activity = func.greatest(QaSession.last_at, func.coalesce(task_activity, QaSession.last_at))
        state = (
            select(QaTask.state)
            .where(
                QaTask.owner_code == viewer.id,
                QaTask.context["conversationId"].as_string() == QaSession.code,
                task_conversation_link(QaSession.id, QaTask.code),
            )
            .order_by(QaTask.id.desc())
            .limit(1)
            .correlate(QaSession)
            .scalar_subquery()
        )
    first_question = (
        select(QaTurn.question)
        .where(QaTurn.session_id == QaSession.id, QaTurn.question.is_not(None), QaTurn.question != "")
        .order_by(QaTurn.seq.asc())
        .limit(1)
        .correlate(QaSession)
        .scalar_subquery()
    )
    has_turns = (
        select(QaTurn.id).where(QaTurn.session_id == QaSession.id).limit(1).correlate(QaSession).exists()
    )
    task_goal = literal(None)
    if availability["ready"]:
        task_goal = (
            select(QaTask.goal)
            .where(
                QaTask.owner_code == viewer.id,
                QaTask.context["conversationId"].as_string() == QaSession.code,
                task_conversation_link(QaSession.id, QaTask.code),
            )
            .order_by(QaTask.id.asc())
            .limit(1)
            .correlate(QaSession)
            .scalar_subquery()
        )
    queries = [
        select(
            literal("session").label("kind"),
            QaSession.code.label("id"),
            QaSession.title,
            func.coalesce(first_question, task_goal).label("first_question"),
            has_turns.label("has_turns"),
            activity.label("updated_at"),
            literal(None).label("task_id"),
            state.label("state"),
        ).where(QaSession.owner_id == pk, QaSession.origin == "user")
    ]
    if availability["ready"]:
        queries.append(
            select(
                literal("tasklegacy"),
                QaTask.code,
                QaTask.goal,
                literal(None),
                literal(True),
                QaTask.updated_at,
                QaTask.code,
                QaTask.state,
            ).where(
                QaTask.owner_code == viewer.id,
                QaTask.context["historyHidden"].as_boolean().is_not(True),
                ~select(QaSession.id)
                .where(
                    QaSession.owner_id == pk,
                    QaSession.code == QaTask.context["conversationId"].as_string(),
                    task_conversation_link(QaSession.id, QaTask.code),
                )
                .exists(),
            )
        )
    combined = union_all(*queries).subquery()
    non_empty = combined.c.has_turns.is_(True) | combined.c.state.is_not(None) | (combined.c.title != "新对话")
    total = int(await session.scalar(select(func.count()).select_from(combined).where(non_empty)) or 0)
    rows = await session.execute(
        select(combined)
        .where(non_empty)
        .order_by(combined.c.updated_at.desc(), combined.c.id)
        .offset((page - 1) * size)
        .limit(size)
    )
    return {
        "items": [
            {
                "kind": row.kind,
                "id": row.id,
                "title": (
                    qa.derive_session_title(row.first_question)
                    if (not row.title or row.title == "新对话") and row.first_question
                    else row.title
                ),
                "updatedAt": display_time(row.updated_at),
                "taskId": row.task_id,
                "state": row.state,
            }
            for row in rows
        ],
        "total": total,
        "page": page,
        "size": size,
        "taskAvailability": availability,
    }
