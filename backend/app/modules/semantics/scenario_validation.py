"""Enumerate declared external outcomes and validate bounded temporal envelopes."""
from copy import deepcopy
from datetime import datetime, timezone
from itertools import product
from math import prod


def stamp(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        raise ValueError("推演时间需要明确时区")
    return parsed.timestamp()


def timeline(steps, models, goal):
    origin = stamp(goal.get("planningStart") or datetime.now(timezone.utc))
    lower, upper, schedule, risks = {}, {}, [], []
    temporal = bool(goal.get("holdSeconds") or any(
        any((m.get("simulation") or {}).get(key) for key in ("minDurationSeconds", "maxDurationSeconds", "notBefore", "deadline")) for m in models.values()))
    if not temporal:
        return {"valid": True, "temporal": False, "schedule": [], "holdSeconds": 0, "deadlineRisks": []}
    unbounded = False
    for step in steps:
        spec = models.get(step["id"], {}).get("simulation")
        spec = spec or {}
        if not spec.get("maxDurationSeconds"):
            risks.append({"stepId": step["id"], "message": "该步骤没有声明最长耗时，完成时间仍无法确定"})
            unbounded = True
        release = max(0, stamp(spec["notBefore"]) - origin) if spec.get("notBefore") else 0
        depends = step.get("dependsOn") or []
        earliest = max([release, *[lower[d] for d in depends]])
        latest = max([release, *[upper[d] for d in depends]])
        low_end = earliest + spec.get("minDurationSeconds", 0)
        high_end = latest + spec.get("maxDurationSeconds", 0)
        lower[step["id"]], upper[step["id"]] = low_end, high_end
        if spec.get("deadline"):
            deadline = stamp(spec["deadline"]) - origin
            if low_end > deadline:
                return {"valid": False, "reason": "步骤即使按最短耗时也无法满足截止时间", "stepId": step["id"]}
            if not unbounded and high_end > deadline:
                risks.append({"stepId": step["id"], "message": "按最长耗时可能超过步骤截止时间"})
        schedule.append({"id": step["id"], "earliestStartSeconds": earliest,
            "latestStartSeconds": None if unbounded else latest, "earliestFinishSeconds": low_end, "latestFinishSeconds": None if unbounded else high_end})
    hold = goal.get("holdSeconds", 0)
    earliest_end, latest_end = max(lower.values(), default=0) + hold, max(upper.values(), default=0) + hold
    if temporal and goal.get("deadline"):
        deadline = stamp(goal["deadline"]) - origin
        if earliest_end > deadline:
            return {"valid": False, "reason": "最短执行时间与持续窗口超过目标截止时间"}
        if not unbounded and latest_end > deadline:
            risks.append({"message": "最长执行时间与持续窗口可能超过目标截止时间"})
    return {"valid": True, "temporal": temporal, "schedule": schedule, "holdSeconds": hold, "deadlineRisks": risks,
            "earliestFinishSeconds": earliest_end, "latestFinishSeconds": None if unbounded else latest_end}


def validate_scenarios(steps, models, observations, goal, validate):
    choices = [(step["id"], models.get(step["id"], {}).get("outcomes", [])) for step in steps]
    choices = [(key, outcomes) for key, outcomes in choices if outcomes]
    if prod(len(outcomes) for _, outcomes in choices) > 32:
        return {"status": "unverifiable", "issues": [{"code": "PLAN_SCENARIO_LIMIT", "message": "情景组合超过32项，请拆分明确的方案"}], "steps": []}
    try:
        timing = timeline(steps, models, goal)
    except ValueError as error:
        return {"status": "unverifiable", "issues": [{"code": "PLAN_TIME_UNKNOWN", "message": str(error)}], "steps": []}
    if not timing["valid"]:
        return {"status": "invalid", "issues": [{"code": "PLAN_TIME_INFEASIBLE", "message": timing["reason"], "stepId": timing.get("stepId")}], "steps": [], "timeline": timing}
    results, seen = [], set()
    for outcomes in product(*(outcomes for _, outcomes in choices)):
        projected = deepcopy(models)
        labels, blocked, skipped = [], set(), set()
        for (step_id, _), outcome in zip(choices, outcomes, strict=True):
            labels.append({"stepId": step_id, "name": outcome["name"], "result": outcome["result"]})
            model = projected[step_id]
            # Local ontology edits only commit after the synchronous external operation succeeds.
            if outcome["result"] != "success" and model.get("externalWrite"):
                model["possibleCreations"] = list(model.get("creations", []))
                model["effects"], model["creations"], model["lifecycle"] = [], [], []
                blocked.add(step_id)
            for effect in outcome["effects"]:
                existing = next((e for e in model["effects"] if (e["objectType"], e["objectId"], e["field"]) ==
                                 (effect["objectType"], effect["objectId"], effect["field"])), None)
                if existing:
                    if effect.get("unknown") or existing.get("value") != effect.get("value"):
                        model["unmodelled"].append({"reason": "同一字段的本体编辑与外部情景存在不同效果，需要明确先后关系"})
                else:
                    model["effects"].append(effect)
            if not model["effects"] and not model.get("creations"):
                model["coverage"] = "scenario_no_change"
        halted = False
        for step in steps:
            if halted or any(dependency in blocked for dependency in step["dependsOn"]):
                blocked.add(step["id"])
                skipped.add(step["id"])
                model = projected.get(step["id"])
                if model:
                    model["possibleCreations"] = list(model.get("creations", []))
                    model.update(effects=[], creations=[], lifecycle=[], preconditions=[], writeSet=[], coverage="scenario_blocked")
            if step["id"] in blocked:
                halted = True
        for label in labels:
            label["reachable"] = label["stepId"] not in skipped
        signature = tuple((label["stepId"], label["name"]) for label in labels if label["reachable"])
        if signature in seen:
            continue
        seen.add(signature)
        result = validate(steps, projected, observations, goal, scenarios=False)
        results.append({"outcomes": labels, "blockedSteps": sorted(skipped), **result})
    valid = [r for r in results if r["status"] == "valid"]
    conditional = bool(choices or goal.get("holdSeconds") or any(m.get("simulation") for m in models.values()))
    status = "conditional" if valid and conditional else "valid" if valid else "invalid" if all(r["status"] == "invalid" for r in results) else "unverifiable"
    assumptions = []
    if choices:
        assumptions.append("外部结果按已发布情景合同推演，实际结果须由原运行回执和业务读取核验")
    if goal.get("holdSeconds"):
        assumptions.append("持续窗口从方案结束后开始，假设窗口内没有其他未建模变化；实际达标须使用原采样验收")
    if timing["temporal"]:
        assumptions.append("时间范围来自已发布耗时合同，执行时仍受调度及外部系统影响")
    output = {"status": status, "issues": [], "steps": valid[0]["steps"] if valid else results[0].get("steps", []),
        "scenarios": results, "timeline": timing, "assumptions": assumptions,
        "goalGuaranteedWithinModel": len(valid) == len(results) and not timing["deadlineRisks"]}
    if output["goalGuaranteedWithinModel"]:
        output["predictedGoal"] = True
    elif not valid:
        output["issues"] = results[0].get("issues", [])
    return output
