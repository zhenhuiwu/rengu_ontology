"""WP-FM6: Lightweight AIP Evals for Functions (Golden Cases + Multi-Model k-LLM Benchmark)."""

from __future__ import annotations

import contextlib
import json
import math
import re
import time
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Query
from pydantic import ConfigDict, Field
from sqlalchemy import or_, select

from app.common.auth import CurrentUserDep, check_func, require_func
from app.common.ontology import require_ontology_id
from app.core import clock
from app.core.errors import NotFound
from app.core.schema import ApiModel
from app.core.schema_probe import relation_exists
from app.db.session import SessionDep
from app.modules.admin.api_keys import require_api_scope
from app.modules.models.models import FnEvalCase, FnEvalRun

router = APIRouter(tags=["function-evals"], dependencies=[Depends(require_func("functions", "view"))])
Manage = Depends(require_func("functions", "manage"))


class EvalCaseIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str = Field(min_length=1, max_length=128)
    input: dict[str, Any] = Field(default_factory=dict)
    expected: Any = None
    assertion_rule: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list, max_length=16)


class FromInvocationIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str | None = Field(default=None, max_length=128)
    input: dict[str, Any] | None = None
    expected: Any = None
    assertion_rule: dict[str, Any] | None = None
    tags: list[str] = Field(default_factory=list, max_length=16)


class EvalRunIn(ApiModel):
    model_config = ConfigDict(populate_by_name=True)
    case_ids: list[int] | None = None
    model_keys: list[str] = Field(default_factory=list, max_length=4)


def _extract_token_count(usage: Any) -> int:
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if total is None:
        total = usage.get("totalTokens")
    if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
        return int(total)
    prompt = usage.get("prompt_tokens")
    if prompt is None:
        prompt = usage.get("promptTokens")
    if prompt is None:
        prompt = usage.get("input_tokens")
    completion = usage.get("completion_tokens")
    if completion is None:
        completion = usage.get("completionTokens")
    if completion is None:
        completion = usage.get("output_tokens")
    pt = int(prompt) if isinstance(prompt, (int, float)) and not isinstance(prompt, bool) else 0
    ct = int(completion) if isinstance(completion, (int, float)) and not isinstance(completion, bool) else 0
    return max(0, pt + ct)


def _is_llm_judge_rule(rule: dict[str, Any] | None) -> bool:
    if not isinstance(rule, dict):
        return False
    return (
        str(rule.get("mode") or "").strip().lower() == "llm_judge"
        or str(rule.get("kind") or "").strip().lower() == "llm_judge"
    )


def _parse_judge_json(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
    return None


async def _evaluate_with_llm_judge(
    session: Any,
    oid: int,
    actual: Any,
    expected: Any,
    rule: dict[str, Any],
    *,
    case_input: dict[str, Any] | None = None,
) -> tuple[bool, float, str, int]:
    """Score actual output using a configured Model Hub / QA LLM against a rubric (returns ok, score, reason, tokens)."""
    rubric = str(
        rule.get("rubric")
        or rule.get("criteria")
        or "请根据预期输出与评分标准，客观评估实际输出的准确性、完整性与格式符合度。"
    ).strip()
    try:
        threshold = max(0.0, min(1.0, float(rule.get("passThreshold") if rule.get("passThreshold") is not None else rule.get("threshold", 0.7))))
    except (TypeError, ValueError):
        threshold = 0.7
    judge_model_key = str(rule.get("judgeModelKey") or rule.get("modelKey") or "").strip() or None

    sys_prompt = (
        "你是客观严谨的函数评测裁判（LLM-as-a-Judge）。"
        "请严格按照给定评分准则（rubric）评估实际输出，且仅输出合法 JSON 对象："
        '{"score": 0.0到1.0之间的浮点数, "passed": true或false, "reason": "简洁中文评语"}'
    )
    user_prompt = json.dumps(
        {
            "rubric": rubric,
            "passThreshold": threshold,
            "input": case_input or {},
            "expected": expected,
            "actual": actual,
        },
        ensure_ascii=False,
        default=str,
    )

    raw_reply: Any = None
    judge_tokens = 0

    # 1. Explicit test/session judge override
    judge_override = session.info.get("eval_judge_llm") if isinstance(getattr(session, "info", None), dict) else None
    if judge_override is not None:
        raw_reply = await judge_override(sys_prompt, user_prompt)
    else:
        # 2. Prefer Model Hub endpoint (explicit judgeModelKey or `slot:qa`)
        hub_tried = False
        try:
            from app.modules.models.adapters import resolve_model_chain
            from app.modules.models.router import invoke_registered_model

            target_key = judge_model_key or "slot:qa"
            chain = await resolve_model_chain(session, oid, target_key)
            if chain:
                hub_tried = True
                res = await invoke_registered_model(
                    session,
                    oid,
                    target_key,
                    {
                        "systemPrompt": sys_prompt,
                        "prompt": user_prompt,
                        "jsonMode": True,
                        "temperature": 0.0,
                    },
                    timeout_s=30.0,
                )
                raw_reply = res.get("output")
                judge_tokens = _extract_token_count(res.get("usage"))
        except Exception as err:
            if judge_model_key:
                return False, 0.0, f"LLM Judge 模型调用失败：{str(err)[:180]}", 0

        # 3. Fallback to configured QA LLM runtime (`load_model_runtime(session, "qa")`)
        if not hub_tried and raw_reply is None:
            try:
                from app.modules.admin.model_settings import load_model_runtime
                from app.modules.qa.llm import DashScopeLLM

                runtime_cfg = await load_model_runtime(session, "qa")
                if not runtime_cfg.value.enabled or (
                    runtime_cfg.value.auth_mode == "key" and not runtime_cfg.api_key.get_secret_value()
                ):
                    return False, 0.0, "未配置可用的 LLM Judge 裁判模型，请在模型中心配置默认问答模型或指定 judgeModelKey", 0
                llm_client = DashScopeLLM(
                    runtime_cfg.api_key.get_secret_value(),
                    runtime_cfg.value.model,
                    runtime_cfg.value.base_url,
                    min(float(runtime_cfg.value.timeout_sec), 30.0),
                    temperature=0.0,
                )
                raw_reply = await llm_client.complete(
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    json_mode=True,
                    thinking="off",
                )
            except Exception as err:
                return False, 0.0, f"LLM Judge 裁判调用失败：{str(err)[:180]}", 0

    parsed = _parse_judge_json(raw_reply)
    if parsed is None:
        return False, 0.0, "LLM Judge 未返回合法 JSON 评分结果", judge_tokens
    try:
        score = float(parsed.get("score", 0.0))
        if not math.isfinite(score):
            score = 0.0
        score = max(0.0, min(1.0, score))
    except (TypeError, ValueError):
        score = 0.0
    if isinstance(parsed.get("passed"), bool):
        ok = parsed["passed"] and score >= threshold
    else:
        ok = score >= threshold
    reason = str(parsed.get("reason") or f"LLM Judge 评分 {score:.2f}（阈值 {threshold:.2f}）")[:300]
    return ok, score, reason, judge_tokens


def _evaluate_output(actual: Any, expected: Any, rule: dict[str, Any]) -> tuple[bool, float, str]:
    """Deterministic assertion evaluator supporting exact, subset, numeric tolerance, and required keys."""
    kind = str((rule or {}).get("kind") or ("exact" if expected is not None else "non_null")).lower()
    if kind == "non_null":
        ok = actual is not None
        return ok, 1.0 if ok else 0.0, "输出非空" if ok else "输出为空"
    if kind == "exact":
        ok = actual == expected
        return ok, 1.0 if ok else 0.0, "精确匹配" if ok else f"期望 {expected!r}，实际 {actual!r}"
    if kind == "numeric_tolerance":
        tol = float(rule.get("tolerance") or 0.05)
        field_name = rule.get("field")
        a_val = actual.get(field_name) if isinstance(actual, dict) and field_name else actual
        e_val = expected.get(field_name) if isinstance(expected, dict) and field_name else expected
        try:
            diff = abs(float(a_val) - float(e_val))
            ok = math.isfinite(diff) and diff <= tol
            return ok, 1.0 if ok else max(0.0, 1.0 - diff / max(tol * 10, 1e-6)), f"误差 {diff:.4f}（容限 {tol}）"
        except (TypeError, ValueError):
            return False, 0.0, "返回值不可转为数值"
    if kind == "subset" and isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False, 0.0, "实际输出不是 JSON 对象"
        matched = sum(1 for k, v in expected.items() if actual.get(k) == v)
        total = max(1, len(expected))
        ok = matched == len(expected)
        return ok, matched / total, f"匹配 {matched}/{len(expected)} 项预期字段"
    if kind == "required_keys":
        keys = list(rule.get("keys") or [])
        if not isinstance(actual, dict):
            return False, 0.0, "实际输出不是 JSON 对象"
        missing = [k for k in keys if k not in actual or actual[k] is None]
        ok = not missing
        return ok, (len(keys) - len(missing)) / max(1, len(keys)), "全部必填键齐全" if ok else f"缺少字段: {', '.join(missing)}"
    ok = actual == expected if expected is not None else actual is not None
    return ok, 1.0 if ok else 0.0, "校验通过" if ok else "校验未通过"


def _p95(values: list[int]) -> int:
    if not values:
        return 0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(0.95 * len(s))) - 1))
    return int(s[idx])


def _case_out(row: FnEvalCase) -> dict[str, Any]:
    return {
        "id": row.id,
        "functionCode": row.function_code,
        "name": row.name,
        "input": row.input_json,
        "expected": row.expected_json,
        "assertionRule": row.assertion_rule_json,
        "tags": row.tags_json or [],
        "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
    }


def _run_out(row: FnEvalRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "code": row.code,
        "functionCode": row.function_code,
        "functionVersion": row.function_version,
        "modelKey": row.model_key,
        "totalCases": row.total_cases,
        "passedCases": row.passed_cases,
        "passRate": float(row.pass_rate),
        "avgScore": float(row.avg_score),
        "p95Ms": row.p95_ms,
        "totalTokens": row.total_tokens,
        "results": row.results_json or [],
        "createdBy": row.created_by,
        "createdAt": row.created_at.isoformat() if row.created_at else None,
    }


@router.get(
    "/functions/{fn_code}/evals/cases",
    summary="读取函数 Golden 评测用例",
    dependencies=[Depends(require_api_scope("functions:invoke", function_type="{fn_code}"))],
)
async def list_eval_cases(fn_code: str, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "functions", "view")
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.fn_eval_case"):
        return {"items": [], "total": 0}
    rows = list(
        await session.scalars(
            select(FnEvalCase)
            .where(FnEvalCase.ontology_id == oid, FnEvalCase.function_code == fn_code)
            .order_by(FnEvalCase.id.asc())
        )
    )
    return {"items": [_case_out(r) for r in rows], "total": len(rows)}


@router.post("/functions/{fn_code}/evals/cases", summary="新增函数评测用例", status_code=201, dependencies=[Manage])
async def create_eval_case(fn_code: str, body: EvalCaseIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "functions", "manage")
    oid = require_ontology_id(session)
    now = clock.now()
    row = FnEvalCase(
        ontology_id=oid,
        function_code=fn_code,
        name=body.name.strip(),
        input_json=body.input,
        expected_json=body.expected,
        assertion_rule_json=body.assertion_rule,
        tags_json=body.tags,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return _case_out(row)


@router.post(
    "/functions/{fn_code}/evals/cases/from-invocation/{inv_id}",
    summary="从历史函数调用记录一键保存为可复用评测用例",
    status_code=201,
    dependencies=[Manage],
)
async def create_eval_case_from_invocation(
    fn_code: str,
    inv_id: str,
    session: SessionDep,
    user: CurrentUserDep,
    body: FromInvocationIn | None = Body(default=None),
) -> dict[str, Any]:
    from app.modules.functions.models import FnInvocation, Function

    check_func(user, "functions", "manage")
    oid = require_ontology_id(session)
    id_cond = (
        or_(FnInvocation.code == inv_id, FnInvocation.id == int(inv_id))
        if inv_id.isdigit()
        else (FnInvocation.code == inv_id)
    )
    inv = await session.scalar(
        select(FnInvocation).where(
            FnInvocation.ontology_id == oid,
            FnInvocation.function_code == fn_code,
            id_cond,
        )
    )
    if inv is None:
        raise NotFound("历史函数调用记录不存在", details={"invocationId": inv_id})

    fn_row = await session.scalar(
        select(Function).where(Function.ontology_id == oid, Function.code == fn_code)
    )
    payload = body or FromInvocationIn()

    if payload.input is not None:
        case_input = dict(payload.input)
    elif fn_row is not None and isinstance(fn_row.sample_in, dict):
        case_input = dict(fn_row.sample_in)
    else:
        case_input = {}

    if payload.expected is not None:
        case_expected = payload.expected
    elif inv.status == "succeeded" and fn_row is not None and fn_row.sample_out is not None:
        case_expected = fn_row.sample_out
    else:
        case_expected = None

    if payload.assertion_rule is not None:
        assertion_rule = dict(payload.assertion_rule)
    elif case_expected is None:
        assertion_rule = {"kind": "non_null"}
    elif isinstance(case_expected, dict):
        assertion_rule = {"kind": "subset"}
    else:
        assertion_rule = {"kind": "exact"}

    raw_tags = ["from-invocation", f"inv:{inv.code}", f"ver:{inv.version}", *(payload.tags or [])]
    tags = list(dict.fromkeys(str(t).strip() for t in raw_tags if str(t or "").strip()))[:16]
    case_name = (payload.name or "").strip() or f"来自调用 {inv.code}（{inv.version}）"

    now = clock.now()
    row = FnEvalCase(
        ontology_id=oid,
        function_code=fn_code,
        name=case_name[:128],
        input_json=case_input,
        expected_json=case_expected,
        assertion_rule_json=assertion_rule,
        tags_json=tags,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return {**_case_out(row), "sourceInvocationId": inv.code}


@router.delete("/functions/{fn_code}/evals/cases/{case_id}", summary="删除函数评测用例", dependencies=[Manage])
async def delete_eval_case(fn_code: str, case_id: int, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    check_func(user, "functions", "manage")
    oid = require_ontology_id(session)
    row = await session.scalar(
        select(FnEvalCase).where(FnEvalCase.ontology_id == oid, FnEvalCase.function_code == fn_code, FnEvalCase.id == case_id)
    )
    if row is None:
        raise NotFound("评测用例不存在")
    await session.delete(row)
    await session.flush()
    return {"deleted": True, "id": case_id}


@router.get(
    "/functions/{fn_code}/evals/runs",
    summary="读取函数历史评测批次与多模型对比记录",
    dependencies=[Depends(require_api_scope("functions:invoke", function_type="{fn_code}"))],
)
async def list_eval_runs(
    fn_code: str,
    session: SessionDep,
    user: CurrentUserDep,
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    check_func(user, "functions", "view")
    oid = require_ontology_id(session)
    if not await relation_exists(session, "public.fn_eval_run"):
        return {"items": [], "total": 0}
    rows = list(
        await session.scalars(
            select(FnEvalRun)
            .where(FnEvalRun.ontology_id == oid, FnEvalRun.function_code == fn_code)
            .order_by(FnEvalRun.id.desc())
            .limit(limit)
        )
    )
    return {"items": [_run_out(r) for r in rows], "total": len(rows)}


@router.post(
    "/functions/{fn_code}/evals:run",
    summary="运行函数评测（支持勾选多模型横向 A/B 对比）",
    dependencies=[Depends(require_api_scope("functions:invoke", function_type="{fn_code}"))],
)
async def run_eval(fn_code: str, body: EvalRunIn, session: SessionDep, user: CurrentUserDep) -> dict[str, Any]:
    from app.modules.functions import executor, service as fn_service

    check_func(user, "functions", "manage")
    oid = require_ontology_id(session)
    fn_detail = await fn_service.detail(session, fn_code)
    stmt = select(FnEvalCase).where(FnEvalCase.ontology_id == oid, FnEvalCase.function_code == fn_code).order_by(FnEvalCase.id.asc())
    if body.case_ids:
        stmt = stmt.where(FnEvalCase.id.in_(body.case_ids))
    cases = list(await session.scalars(stmt))
    if not cases:
        raise NotFound("该函数尚无评测用例，请先添加测试样本")

    model_targets: list[str | None] = list(body.model_keys) if body.model_keys else [None]
    runs_out: list[dict[str, Any]] = []
    for mk in model_targets:
        case_results = []
        latencies: list[int] = []
        passed_cnt = 0
        score_sum = 0.0
        total_tokens = 0
        for case in cases:
            started = time.monotonic()
            case_tokens = 0
            try:
                session.info.pop("last_llm_usage", None)
                if mk:
                    session.info["fn_eval_override_model_key"] = mk
                savepoint = session.begin_nested() if hasattr(session, "begin_nested") else contextlib.nullcontext()
                async with savepoint:
                    res = await executor.test_function(session, user, fn_code, dict(case.input_json or {}))
                    actual = res.get("output") if isinstance(res, dict) else res
                    usage_obj = (res.get("usage") if isinstance(res, dict) else None) or session.info.get("last_llm_usage")
                    case_tokens = _extract_token_count(usage_obj)
                    total_tokens += case_tokens
                    ms = max(0, int((time.monotonic() - started) * 1000))
                    latencies.append(ms)
                    rule = case.assertion_rule_json or {}
                    if _is_llm_judge_rule(rule):
                        ok, score, reason, judge_tokens = await _evaluate_with_llm_judge(
                            session,
                            oid,
                            actual,
                            case.expected_json,
                            rule,
                            case_input=dict(case.input_json or {}),
                        )
                        total_tokens += judge_tokens
                        case_tokens += judge_tokens
                    else:
                        ok, score, reason = _evaluate_output(actual, case.expected_json, rule)
                if ok:
                    passed_cnt += 1
                score_sum += score
                case_results.append({
                    "caseId": case.id,
                    "caseName": case.name,
                    "passed": ok,
                    "score": round(score, 4),
                    "latencyMs": ms,
                    "tokens": case_tokens,
                    "reason": reason,
                    "actual": actual,
                })
            except Exception as err:
                ms = max(0, int((time.monotonic() - started) * 1000))
                latencies.append(ms)
                case_results.append({
                    "caseId": case.id,
                    "caseName": case.name,
                    "passed": False,
                    "score": 0.0,
                    "latencyMs": ms,
                    "tokens": case_tokens,
                    "reason": str(err)[:240],
                    "actual": None,
                })
            finally:
                session.info.pop("fn_eval_override_model_key", None)
                session.info.pop("last_llm_usage", None)

        total = len(cases)
        run_row = FnEvalRun(
            ontology_id=oid,
            code=f"EVAL-{uuid4().hex[:12].upper()}",
            function_code=fn_code,
            function_version=str(fn_detail.get("version") or "draft"),
            model_key=mk,
            total_cases=total,
            passed_cases=passed_cnt,
            pass_rate=Decimal(f"{passed_cnt / total:.4f}"),
            avg_score=Decimal(f"{score_sum / total:.4f}"),
            p95_ms=_p95(latencies),
            total_tokens=total_tokens,
            results_json=case_results,
            created_by=user.id,
            created_at=clock.now(),
        )
        session.add(run_row)
        await session.flush()
        runs_out.append(_run_out(run_row))

    return {"functionCode": fn_code, "runs": runs_out}
