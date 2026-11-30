"""QA evaluation definitions use reviewed assertions and the target workspace's gate identity."""

import json
from copy import deepcopy

import sqlglot
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlglot import exp

from app.common.audit import audit
from app.common.auth import check_func
from app.core.errors import AppError, NotFound
from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.integration.action_edits import CREATE_PLACEHOLDER_ID
from app.modules.qa import catalog
from app.modules.qa.eval.contracts import CreateExpectationIn, ExpectedPlan, digest
from app.modules.qa.eval.quality import GateConfig, gate_row
from app.modules.qa.models import EVAL_GROUPS, EvalKind, QaEvalQuestion
from app.modules.static.models import DefStatus, Dimension, DimLevel

PAGES = {"evalQuestion": "qa-tuning", "evalGate": "qa-tuning"}
KINDS = frozenset(PAGES)
GATE_ID = "core"
_GATE_FIELDS = {"enabled", "questionIds", "minPassRate", "maxAgeHours"}
_PLAN_FIELDS = {field.alias or name for name, field in ExpectedPlan.model_fields.items()}


def _invalid(message):
    return AppError(message, code="PACKAGE_EVALUATION_INVALID", status_code=422)


def _turns(draft):
    yield draft
    yield from draft["expectedPlan"].get("scenario", [])


def _plan_json(plan):
    """Keep explicit unbounded time/empty filters, both required by the scoring contract."""
    value = plan.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    if plan.refuse or plan.allow_clarify:
        value = {key: value[key] for key in ("refuse", "allowClarify") if value.get(key)}
    value["schemaVersion"] = 2
    value.pop("metricApi", None)  # validate_plan obtains it from target capabilities on save
    if plan.metric:
        value["timeRange"] = plan.time_range.model_dump(by_alias=True, exclude_none=True) if plan.time_range else None
        value["filters"] = [f.model_dump(mode="json", by_alias=True) for f in plan.filters]
    if plan.expected_sql:
        try:
            statements = sqlglot.parse(plan.expected_sql, read="postgres")
        except (sqlglot.errors.SqlglotError, RecursionError):
            statements = []
        if len(statements) != 1 or not isinstance(statements[0], exp.Select) or plan.result is None:
            raise _invalid("SQL 评测请在题库中声明单条 SELECT 和完整类型化结果期望")
    if plan.scenario:
        if any(isinstance(turn, str) for turn in plan.scenario):
            raise _invalid("多轮评测请在题库中补齐每轮的独立评分期望")
        value["scenario"] = [
            {"question": turn.question, "expectedPlan": _plan_json(turn.expected_plan)} for turn in plan.scenario
        ]
    return value


def clean(target, draft):
    if not isinstance(draft, dict):
        raise _invalid("评测资产须为 JSON 对象")
    clean_json(draft)
    if target == "evalGate":
        if set(draft) != _GATE_FIELDS:
            raise _invalid("门槛须声明启用状态、固定题集、通过率和有效期")
        config = GateConfig.model_validate(draft)
        ids = config.question_ids
        if not ids or len(ids) != len(set(ids)) or any(not code.strip() or len(code) > 64 for code in ids):
            raise _invalid("门槛须包含可运行且不重复的固定评测题")
        return {"enabled": config.enabled, "questionIds": sorted(ids),
                "minPassRate": config.min_pass_rate, "maxAgeHours": config.max_age_hours}
    if target != "evalQuestion" or set(draft) - {"question", "group", "expectedPlan", "dimensionRefs"}:
        raise _invalid("评测题仅接受题干、分类与评分期望")
    body = CreateExpectationIn.model_validate(draft)
    if body.group is not None and body.group not in EVAL_GROUPS:
        raise _invalid("评测题分类不在工作台题库中")
    value = {"question": body.question, "group": body.group, "expectedPlan": _plan_json(body.expected_plan)}
    refs = draft.get("dimensionRefs", {})
    names = {name for turn in _turns(value) for name in turn["expectedPlan"].get("dims", [])}
    if not isinstance(refs, dict) or set(refs) - names:
        raise _invalid("维度引用须对应评分期望中的分组名称")
    for ref in refs.values():
        if (not isinstance(ref, dict) or set(ref) != {"id", "level"} or not isinstance(ref["id"], str)
                or not 1 <= len(ref["id"]) <= 64
                or ref["level"] is not None and (type(ref["level"]) is not int or ref["level"] < 1)):
            raise _invalid("分组维度引用须指定目录编号及层级")
    if refs:
        value["dimensionRefs"] = deepcopy(refs)
    return value


async def inventory(session, user):
    if user.func.get("qa-tuning") not in {"view", "manage"}:
        return []
    items = []
    for code, question in await session.execute(select(QaEvalQuestion.code, QaEvalQuestion.question)
            .where(QaEvalQuestion.ontology_id == user.ontology_id, QaEvalQuestion.kind == EvalKind.semplan)
            .order_by(QaEvalQuestion.code)):
        try:
            clean_json(question)
            label = question
        except ValueError:
            label = code
        items.append({"key": f"evalQuestion/{code}", "target": "evalQuestion", "id": code,
                      "api": None, "name": label})
    if await gate_row(session) is not None:
        items.append({"key": f"evalGate/{GATE_ID}", "target": "evalGate", "id": GATE_ID,
                      "api": None, "name": "核心评测门槛"})
    return items


def _stored_plan(raw, metrics):
    if not isinstance(raw, dict):
        raise _invalid("请先在问答调优题库配置结构化评分期望")
    if raw.get("schemaVersion") != 2:
        # The scorer also recognizes these two exact response contracts in older samples.
        rubric = {key: raw[key] for key in ("refuse", "allowClarify") if raw.get(key)}
        if len(rubric) == 1 and not raw.get("scenario"):
            return rubric
        raise _invalid("旧题缺少可复跑的结构化断言，请在问答调优题库配置期望后重新导出")
    if raw.get("sort") and not raw.get("result") and not raw.get("expectedSql"):
        raise _invalid("请在题库将旧排序要求补充为结果行和排序断言")
    plan = {key: deepcopy(value) for key, value in raw.items() if key in _PLAN_FIELDS}
    if plan.get("metric"):
        metric = catalog.metric_of(metrics, plan["metric"])
        if metric is not None:
            plan["metric"] = metric["code"]
    for turn in plan.get("scenario") or []:
        if isinstance(turn, dict):
            turn["expectedPlan"] = _stored_plan(turn.get("expectedPlan"), metrics)
    return plan


def _dimension_query(user):
    return select(Dimension.code, Dimension.display_name, DimLevel.level_no, DimLevel.name).outerjoin(
        DimLevel, DimLevel.dimension_id == Dimension.id).where(
        Dimension.ontology_id == user.ontology_id, Dimension.status == DefStatus.published,
        Dimension.object_id.is_not(None))


async def _dimension_refs(session, user, draft):
    names = {name for turn in _turns(draft) for name in turn["expectedPlan"].get("dims", [])}
    matches = {}
    if names:
        rows = await session.execute(_dimension_query(user).where(
            Dimension.display_name.in_(names) | DimLevel.name.in_(names)))
        for code, name, ordinal, level in rows:
            if name in names:
                matches.setdefault(name, set()).add((code, None))
            if level in names and level != name:
                matches.setdefault(level, set()).add((code, ordinal))
    # Labels shared across dimensions do not establish an identity. Preserve such a literal.
    return {name: {"id": code, "level": level} for name, items in matches.items() if len(items) == 1
            for code, level in items}


async def read(session, user, target, code):
    from app.modules.qa.eval.router import question

    check_func(user, PAGES[target], "view")
    if target == "evalGate":
        row = await gate_row(session)
        if code != GATE_ID or row is None:
            raise NotFound("本体尚未配置核心评测门槛")
        config = row.config or {}
        draft = {"enabled": row.enabled, "questionIds": sorted(config.get("questionIds", [])),
                 "minPassRate": config.get("minPassRate", 1), "maxAgeHours": config.get("maxAgeHours", 24)}
        ids = set(draft["questionIds"])
        if ids:
            runnable = set(await session.scalars(select(QaEvalQuestion.code).where(
                QaEvalQuestion.ontology_id == user.ontology_id, QaEvalQuestion.kind == EvalKind.semplan,
                QaEvalQuestion.code.in_(ids))))
            missing = sorted(ids - runnable)
            if missing:
                draft["reviewIssue"] = "核心题集含缺失题目或仅供离线运行的 SQL 题，请在问答调优中替换 " + "、".join(missing)
        # Rebinding authority changes the revision, without disclosing the bound user/tenant/purpose.
        revision = str(row.lock_version)
    else:
        row = await question(session, code)
        try:
            clean_json(row.question)
        except ValueError:
            raise _invalid(f"请先在来源题库移除 {code} 题干中的凭据或无效字符") from None
        metrics, _ = await catalog.directory(session, include_dims=False)
        draft = {"question": row.question, "group": row.group_name}
        try:
            draft["expectedPlan"] = _stored_plan(row.expect, metrics)
            draft = clean(target, draft)
            if refs := await _dimension_refs(session, user, draft):
                draft["dimensionRefs"] = refs
        except (AppError, ValueError) as exc:
            # Still allow an explicitly selected target with a legacy rubric to receive an update.
            # Expose its digest and actionable reason, never its run history or untyped JSON.
            draft.update(expectedPlan=None, reviewIssue=f"{code} · " + getattr(exc, "message", "请在题库补齐结构化评分期望"),
                         expectedDigest=digest(row.expect))
        revision = digest(row.expect)  # no last_result/meta or run IDs in the definition revision
    return {"target": target, "id": code, "draft": draft, "edit": {}, "definitionVersion": revision}


async def lock(session, user, target, code):
    from app.db.dialects import get_adapter

    if target == "evalGate":
        await get_adapter(session).xact_lock(session, "qa.eval.gate")
        await gate_row(session, locked=True)
    else:
        await session.scalar(select(QaEvalQuestion.id).where(
            QaEvalQuestion.ontology_id == user.ontology_id, QaEvalQuestion.code == code).with_for_update())


def visit(target, draft, identity, version):
    value = clean(target, draft)
    if target == "evalGate":
        value["questionIds"] = sorted(identity("evalQuestion", code, True) for code in value["questionIds"])
        return value

    for ref in value.get("dimensionRefs", {}).values():
        ref["id"] = identity("dimension", ref["id"], True)

    def field(name):
        # MetricFlow exposes <object code>__<property API>. Program dimension IDs and SQL
        # aliases are local to their metric/query and must keep their declared spelling.
        model, separator, prop = name.partition("__")
        if separator and model and prop:
            return identity("object", model, False) + separator + prop
        return name

    for turn in _turns(value):
        plan = turn["expectedPlan"]
        if plan.get("metric"):
            plan["metric"] = identity("metric", plan["metric"], True)
        if plan.get("action"):
            plan["action"] = identity("action", plan["action"], True)
            plan["target"]["objKind"] = identity("object", plan["target"]["objKind"], True)
        if plan.get("dims"):
            plan["dims"] = [name if name in value.get("dimensionRefs", {}) else field(name) for name in plan["dims"]]
        for predicate in plan.get("filters", []):
            predicate["field"] = field(predicate["field"])
        window = plan.get("timeRange") or {}
        if window.get("field"):
            window["field"] = field(window["field"])
    return value


def _fixture(turn):
    plan = turn["expectedPlan"]
    fields = {}
    predicates = [p for p in plan.get("filters", []) if p["op"] not in {"is null", "is not null"}]
    if predicates:
        fields["filterValues"] = [p["value"] for p in predicates]
    bounds = {key: value for key, value in (plan.get("timeRange") or {}).items()
              if key in {"start", "end"} and value is not None}
    if bounds:
        fields["timeBounds"] = bounds
    if plan.get("action"):
        fields["params"] = plan["params"]
    if plan.get("expectedSql"):
        fields["expectedSql"] = plan["expectedSql"]
    if plan.get("result") is not None:
        fields["rows"] = plan["result"]["rows"]
    return {"question": turn["question"], **fields} if fields else {}


def portable(target, draft):
    if draft.get("reviewIssue"):
        raise _invalid(draft["reviewIssue"])
    value = clean(target, draft)
    slots = []
    if target == "evalQuestion":
        for index, turn in enumerate(_turns(value), 1):
            plan = turn["expectedPlan"]
            if fixture := _fixture(turn):
                slots.append({"kind": "assetBinding", "key": f"turn{index}", "input": "json",
                              "label": f"第 {index} 轮目标题干与数据样例",
                              "source": json.dumps(fixture, ensure_ascii=False, sort_keys=True, separators=(",", ":"))})
            if plan.get("action") and plan["target"]["objId"] != CREATE_PLACEHOLDER_ID:
                slots.append({"kind": "assetBinding", "key": f"turn{index}.object", "choicesFrom": "objects",
                              "label": f"第 {index} 轮动作目标对象", "source": plan["target"]["objId"],
                              "objectType": plan["target"]["objKind"], "actionId": plan["action"]})
    return value, slots


async def bind(session, user, node, option, draft):
    value = deepcopy(draft)
    bindings = option.get("assetBindings") or {}
    _, slots = portable(node["target"], node["draft"])
    if slots != node.get("requirements", []):
        raise _invalid("评测样例的目标绑定声明与题目评分期望不一致，请从来源工作台重新导出")
    if not isinstance(bindings, dict) or set(bindings) != {s["key"] for s in slots}:
        raise _invalid("请核对每一轮目标数据样例，填写题干及所列的筛选值、时间、动作参数或结果期望")
    if node["target"] == "evalQuestion":
        for index, turn in enumerate(_turns(value), 1):
            key = f"turn{index}"
            if key not in bindings:
                continue
            data = bindings[key]
            if not isinstance(data, dict) or set(data) != set(_fixture(turn)):
                raise _invalid(f"第 {index} 轮数据样例须保留示例中的字段")
            turn["question"] = data["question"]
            plan = turn["expectedPlan"]
            if "filterValues" in data:
                predicates = [p for p in plan["filters"] if p["op"] not in {"is null", "is not null"}]
                values = data["filterValues"]
                if not isinstance(values, list) or len(values) != len(predicates):
                    raise _invalid(f"第 {index} 轮须填齐每个有值过滤条件的目标样例")
                for predicate, value_ in zip(predicates, values, strict=True):
                    predicate["value"] = value_
            if "timeBounds" in data:
                bounds = data["timeBounds"]
                if (not isinstance(bounds, dict) or set(bounds) != set(_fixture(turn)["timeBounds"])
                        or not all(isinstance(v, str) and v for v in bounds.values())):
                    raise _invalid(f"第 {index} 轮须保留原时间窗口的上下界口径")
                plan["timeRange"].update(bounds)
            if plan.get("action"):
                if plan["target"]["objId"] != CREATE_PLACEHOLDER_ID:
                    plan["target"]["objId"] = bindings[f"{key}.object"]
                plan["params"] = data["params"]
            if plan.get("expectedSql"):
                plan["expectedSql"] = data["expectedSql"]
                if not plan["expectedSql"]:
                    raise _invalid(f"请填写第 {index} 轮在目标环境使用的 SQL 评分期望")
            if plan.get("result") is not None:
                plan["result"]["rows"] = data["rows"]
    try:
        return clean(node["target"], value), deepcopy(bindings)
    except ValueError:
        raise _invalid("评测题或目标数据样例不符合评分合同，请核对题干、字段、值类型和排序列") from None


async def preflight_problem(session, user, node, option, current):
    mode = option.get("mode", "new")
    if node["target"] == "evalGate":
        if (option.get("targetId") or GATE_ID) != GATE_ID or node["id"] != GATE_ID:
            return "当前本体的核心评测门槛编号为 core"
        if mode != "reuse" and (user.is_service_account or user.ontology_ids is not None):
            return "请使用具备问答调优管理权限的本体成员配置目标门槛"
        if mode == "reuse" and current:
            if current["draft"].get("reviewIssue"):
                return current["draft"]["reviewIssue"]
            if not current["draft"].get("questionIds"):
                return "目标核心题集为空，请选择更新门槛"
        return None
    if mode == "reuse":
        return (current["draft"].get("reviewIssue") if current else None)
    fixture = (option.get("assetBindings") or {}).get("turn1")
    text = fixture.get("question") if isinstance(fixture, dict) else node["draft"]["question"]
    if isinstance(text, str):
        existing = await session.scalar(select(QaEvalQuestion.code).where(
            QaEvalQuestion.ontology_id == user.ontology_id, QaEvalQuestion.question == text.strip()))
        if existing and not (mode == "update" and current and current["id"] == existing):
            return f"目标题库已含相同题干，请选择复用或更新 {existing}"
    return None


async def install(session, user, target, draft, *, target_id=None):
    from app.db.dialects import get_adapter
    from app.modules.qa.eval.router import create_question, question, require_idle, save_gate, validate_plan

    check_func(user, PAGES[target], "manage")
    data = clean(target, draft)
    if target == "evalGate":
        if user.is_service_account or user.ontology_ids is not None:
            raise _invalid("请使用具备问答调优管理权限的本体成员配置目标门槛")
        await get_adapter(session).xact_lock(session, "ontology.publish")
        await get_adapter(session).xact_lock(session, "qa.eval.gate")
        row = await gate_row(session, locked=True)
        if (row is None) != (target_id is None) or target_id not in {GATE_ID, None}:
            raise AppError("目标门槛已变化，请重新预检", code="PACKAGE_TARGET_CHANGED", status_code=409)
        base = digest({"enabled": bool(row and row.enabled), "config": row.config if row else {}})
        await save_gate(GateConfig.model_validate({**data, "baseDigest": base}), session, user)
        return GATE_ID

    refs = data.pop("dimensionRefs", {})
    if refs:
        names = {}
        for code, name, ordinal, level in await session.execute(_dimension_query(user).where(
                Dimension.code.in_({ref["id"] for ref in refs.values()}))):
            names[(code, None)] = name
            if level:
                names[(code, ordinal)] = level
        try:
            labels = {name: names[(ref["id"], ref["level"])] for name, ref in refs.items()}
        except KeyError:
            raise _invalid("目标分组维度或对应层级不存在，请核对维度映射") from None
        for turn in _turns(data):
            plan = turn["expectedPlan"]
            if plan.get("dims"):
                plan["dims"] = [labels.get(name, name) for name in plan["dims"]]
    body = CreateExpectationIn.model_validate(data)
    if target_id is None:
        return (await create_question(body, session, user)).id
    row = await question(session, target_id, locked=True)
    await require_idle(session)
    expected, _ = await validate_plan(session, user, body.expected_plan)
    # The normal expectation editor preserves old presentation fields. Package update replaces
    # the complete sample, including its question/group and any obsolete legacy sort assertion.
    row.question, row.group_name, row.expect = body.question, body.group, expected
    row.last_result = None
    row.meta = {**(row.meta or {}), "evaluation": {"status": "unrun", "expectedDigest": digest(expected)}}
    try:
        await session.flush()
    except IntegrityError:
        raise AppError("目标本体已有同题用例，请重新预检并选择原题", code="QA_EVAL_QUESTION_EXISTS", status_code=409) from None
    await audit(session, user, action="qa.eval.expectation.save", target=target_id)
    return target_id
