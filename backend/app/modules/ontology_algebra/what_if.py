"""Preview one published action through the Scenario engine and project the original What-if API."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from pydantic import ConfigDict, Field
from sqlalchemy import String, cast, select

from app.common.auth import check_func, row_filter
from app.common.context import ViewContext
from app.common.row_filter import is_deny_all
from app.core.errors import AppError
from app.core.schema import ApiModel
from app.modules.action.checker import (
    definition as load_action_definition,
    literal_enum_choices,
)
from app.modules.governance.policy import enforce
from app.modules.integration.action_edits import (
    external_webhook,
    is_create_only_action,
)
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access
from app.modules.qa.readonly import shared_local_reads
from app.modules.static.lineage import identity as resource_identity


class WhatIfSimulateIn(ApiModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    action_id: str = Field(min_length=1, max_length=64)
    object_id: str | None = Field(default=None, max_length=512)
    action_version: str | None = Field(default=None, min_length=1, max_length=64)
    outcome: str | None = Field(default=None, min_length=1, max_length=80)
    params: dict[str, Any] = Field(default_factory=dict)


def _coerce_param_value(param_type: str, val: Any) -> Any:
    if val is None or val == "":
        return val
    if param_type == "整数" and isinstance(val, str):
        try:
            return int(val.strip())
        except ValueError:
            return val
    if param_type in ("金额", "百分比", "小数", "数值") and isinstance(val, str):
        try:
            return float(val.strip())
        except ValueError:
            return val
    if param_type == "布尔" and isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "是"):
            return True
        if low in ("false", "0", "否"):
            return False
    return val


def _normalize_params(action_def: dict[str, Any], raw_params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    declared = action_def.get("params") or []
    alias_to_param: dict[str, dict[str, Any]] = {}
    for p in declared:
        alias_to_param[p["api"]] = p
        alias_to_param[p["name"]] = p
    for k, v in (raw_params or {}).items():
        matched = alias_to_param.get(k)
        if matched is not None:
            out[matched["api"]] = _coerce_param_value(str(matched.get("type") or ""), v)
        else:
            out[k] = v
    return out


async def get_action_simulation_schema(session, user, action_id: str, *, include_samples=True) -> dict[str, Any]:
    """Return UI-ready parameter metadata and sample target instances for What-If simulation."""
    check_func(user, "object-search", "view")
    await enforce(session, user, [resource_identity("action", action_id)], "read")
    act = await load_action_definition(session, action_id, ViewContext(), "published", None)

    target_kind = act.get("targetKind") or None
    target_name = act.get("target") or target_kind or ""
    sample_instances: list[dict[str, str]] = []

    if include_samples and target_kind and not is_deny_all(await row_filter(user, target_kind)):
        _, bound = await _bind(session, target_kind)
        if bound is not None and not getattr(bound.source, "is_elasticsearch", False):
            await _governance_access(session, user, bound, ExploreIn(with_facets=False), operation="read")
            title_api = bound.title if bound.title in bound.out else None
            cols = [cast(bound.id_col, String).label("__pk")]
            if title_api and title_api in bound.cols:
                cols.append(cast(bound.cols[title_api], String).label("__title"))
            q = (await bound.stmt(user)).with_only_columns(*cols, maintain_column_froms=True).order_by(bound.id_col).limit(30)
            async with shared_local_reads(session), bound.read(session) as reader:
                for r in (await reader.execute(q)).mappings().all():
                    pk_s = str(r["__pk"])
                    t_s = str(r.get("__title") or "").strip()
                    lbl = f"{pk_s} · {t_s}" if t_s and t_s != pk_s else pk_s
                    sample_instances.append({"value": pk_s, "label": lbl})

    params_out = []
    for p in act.get("params") or []:
        choices = literal_enum_choices(p.get("rule"))
        params_out.append(
            {
                "api": p["api"],
                "name": p["name"],
                "type": p.get("type") or "文本",
                "required": bool(p.get("required")),
                "defaultValue": p.get("def") or "",
                "options": choices or [],
                "ruleHint": p.get("rule") or "",
            }
        )

    from app.modules.qa.workshop_config import workshop_action_params

    enums = await workshop_action_params(session, user, act, [
        {"api": p["api"], "type": p["type"], **({"enum": p["options"]} if p["options"] else {})}
        for p in params_out
    ])
    for param, options in zip(params_out, enums, strict=True):
        param["options"] = options.get("enum", [])

    is_ext = await external_webhook(session, act)
    return {
        "actionId": act["id"],
        "actionName": act["name"],
        "scenarioPreviewVersion": 1,
        "description": act.get("desc") or "",
        "version": act.get("version"),
        "targetObjectType": target_kind,
        "targetObjectName": target_name,
        "isExternalWebhook": is_ext,
        "createOnly": is_create_only_action(act),
        "simulationOutcomes": [{"name": item["name"], "result": item["result"]}
                               for item in (act.get("simulation") or {}).get("outcomes", [])],
        "params": params_out,
        "sampleInstances": sample_instances,
    }


async def preview_action(session, user, body):
    from app.modules.ontology_algebra.scenario_simulation import calculate, snapshot

    check_func(user, "object-search", "view")
    async with snapshot(session, user) as tx:
        await enforce(tx, user, [resource_identity("action", body.action_id)], "read")
        action = await load_action_definition(tx, body.action_id, ViewContext(), "published", None)
        target = (body.object_id or "").strip() or None
        if action.get("targetKind") and not target and not is_create_only_action(action):
            raise AppError("请选择该动作的目标实例", code="VALIDATION_FAILED", status_code=422)
        step = {"id": "instance", "actionId": body.action_id, "actionVersion": body.action_version or action["version"],
                "objectId": target, "params": _normalize_params(action, body.params)}
        if body.outcome:
            step["outcome"] = body.outcome
        scenario = await calculate(tx, user, [step], include_unchanged=True, require_release=False)
        return action, step, jsonable_encoder(scenario, custom_encoder={Decimal: str})


async def simulate_action_what_if(session, user, payload: dict[str, Any] | WhatIfSimulateIn) -> dict[str, Any]:
    started = time.monotonic()
    body = payload if isinstance(payload, WhatIfSimulateIn) else WhatIfSimulateIn.model_validate(payload)
    action, input_step, scenario = await preview_action(session, user, body)
    step = scenario["steps"][0]
    passed = step["status"] == "simulated"
    checks = step.get("preconditionChecks") or {
        "passed": False, "checkedCount": 0, "humanChecks": [],
        "failedItems": [{"name": "动作推演", "reason": step.get("message") or "推演未完成"}],
    }
    operations = {"create": "新建实例", "modify": "属性修改", "delete": "删除实例"}
    diffs = [{"objectName": c["objectName"], "objectPk": c["objectId"], "opLabel": operations[c["operation"]],
              "changes": [{"propertyName": f["name"], "before": f["before"], "after": f["after"]} for f in c["fields"]]}
             for c in scenario["changes"]]
    # The legacy beforeMatched/afterMatched fields are booleans. Four-valued results live in scenario.
    impacts = []
    for key, kind, label in (("rules", "rule", "监控规则"), ("conditions", "condition", "业务条件")):
        for item in scenario[key] if passed else ():
            if item["before"] not in ("true", "false") or item["after"] not in ("true", "false"):
                continue
            before, after = item["before"] == "true", item["after"] == "true"
            change, description = { (False, True): ("triggered", "预计新触发"), (True, False): ("resolved", "预计解除"),
                                    (True, True): ("kept_true", "保持满足"), (False, False): ("kept_false", "保持未触发")
                                  }[before, after]
            impacts.append({"kind": kind, "kindLabel": label, "name": item["name"], "beforeMatched": before,
                            "afterMatched": after, "impactKind": change, "impactLabel": description})
    impacts.sort(key=lambda item: item["impactKind"].startswith("kept"))
    evidence = step.get("evidenceKind")
    mode = "动作推演未通过" if not passed else "外部合同预测" if evidence == "contract_predicted" else "本地状态实算"
    return {"actionId": body.action_id, "actionName": action["name"], "targetObjectType": action.get("targetKind"),
            "targetObjectName": action.get("target") or action.get("targetKind"), "targetObjectId": input_step["objectId"],
            "hypothetical": True, "zeroSideEffect": True, "passed": passed, "modeLabel": mode,
            "executionMs": int((time.monotonic() - started) * 1000), "preconditionChecks": checks,
            "entityDiffs": diffs, "downstreamImpacts": impacts, "declaredExternalEffects": step.get("declaredEffects", []),
            "inputStep": input_step, "scenario": scenario}
