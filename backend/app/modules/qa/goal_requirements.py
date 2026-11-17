"""Pin required computations and workflows once, then prove them with original execution evidence."""

from copy import deepcopy

from sqlalchemy import select

from app.core.errors import AppError, Conflict
from app.modules.qa.goal_contracts import RequiredWork
from app.modules.qa.task_models import QaTaskStep


async def bind(session, user, goal, items):
    try:
        return await _bind(session, user, goal, items)
    except (ValueError, TypeError):
        raise AppError(
            "必需工作的固定输入或版本不符合已发布合同，请读取定义后修正",
            code="GOAL_REQUIREMENT_INVALID",
            status_code=422,
        ) from None


async def _bind(session, user, goal, items):
    from app.contracts.functions import version_snapshot
    from app.modules.qa.goal_tools import MetricCall, resource

    output, seen = [], set()
    for raw in items:
        item = RequiredWork.model_validate(raw).model_dump(mode="json", by_alias=True)
        if item["id"] in seen or item["requestText"] not in goal:
            raise AppError(
                "必需工作编号须唯一，并引用原目标中的原文", code="GOAL_REQUIREMENT_INVALID", status_code=422
            )
        seen.add(item["id"])
        definition = await resource(session, user, item["kind"], item["resourceId"], item["version"])
        if item["kind"] == "functions":
            snapshot = await version_snapshot(session, user, item["resourceId"], item["version"])
            tool = "submit_function" if snapshot.get("runtimeMode") == "remote_job" else "invoke_function"
            if snapshot.get("runtimeMode", "local") == "local":
                import ast
                from app.contracts.functions import typed
                from app.modules.functions.runtime import definition as function_definition

                args = {
                    arg.arg: arg for arg in function_definition(snapshot["code"], snapshot["name"]).args.args
                }
                if set(item["inputConstraints"]) - args.keys():
                    raise Conflict("必需函数输入约束包含未声明参数", code="GOAL_REQUIREMENT_INVALID")
                for key, value in item["inputConstraints"].items():
                    typed(value, ast.unparse(args[key].annotation) if args[key].annotation else "Any")
            else:
                from app.modules.functions.remote_schema import validate_value

                schema = deepcopy(snapshot["remote"]["inputSchema"])
                pending = [schema]
                while pending:
                    node = pending.pop()
                    if node["type"] == "object":
                        node["required"] = []
                        pending.extend(node["properties"].values())
                    elif node["type"] == "array":
                        pending.append(node["items"])
                validate_value(item["inputConstraints"], schema, "inputConstraints")
        elif item["kind"] == "metrics":
            from app.modules.static.metric_trial import metric_readiness

            MetricCall.model_validate(
                {"id": item["resourceId"], "version": item["version"], "input": item["inputConstraints"]}
            )
            if not (
                await metric_readiness(session, user, item["resourceId"], metric_version=item["version"])
            ).get("ready"):
                raise Conflict("必需指标的固定口径尚不可读取", code="GOAL_REQUIREMENT_INVALID")
            tool = "query_metric"
        else:
            if type(item["version"]) is not int or item["version"] < 1:
                raise Conflict("必需流程须选择已发布的整数版本", code="GOAL_REQUIREMENT_INVALID")
            tool = "start_automation"
            from app.modules.automation.plan import Plan, validate_inputs

            plan = Plan.model_validate(definition["definition"])
            allowed = {field.api for field in plan.inputs}
            unknown = set(item["inputConstraints"]) - allowed
            if unknown:
                raise AppError("必需流程输入约束含未声明字段：" + "、".join(sorted(unknown))
                    + "；已发布输入为：" + "、".join(sorted(allowed))
                    + "。目标对象范围由scope固定，不要将其另造为流程输入。",
                    code="GOAL_REQUIREMENT_INVALID", status_code=422)
            partial = plan.model_copy(
                update={"inputs": [field.model_copy(update={"required": False}) for field in plan.inputs]}
            )
            validate_inputs(partial, item["inputConstraints"])
        output.append(
            {
                **item,
                "tool": tool,
                "name": definition.get("title") or definition.get("name") or item["resourceId"],
                "resourceVersion": definition["resourceVersion"],
            }
        )
    return output


def constrained(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            k in actual and constrained(actual[k], v) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(constrained(a, b) for a, b in zip(actual, expected))
        )
    if type(actual) in (int, float) and type(expected) in (int, float):
        return actual == expected
    return type(actual) is type(expected) and actual == expected


def matches(requirement, tool, arguments):
    return (
        tool == requirement["tool"]
        and arguments.get("id") == requirement["resourceId"]
        and str(arguments.get("version")) == str(requirement["version"])
        and constrained(arguments.get("input", {}), requirement.get("inputConstraints", {}))
    )


def evidence_status(requirements, records):
    result = []
    waits = {}
    for record in records:
        if record.operation == "goal_wait" and record.state == "completed":
            waits.setdefault((record.params or {}).get("sourceStep"), []).append(record)
    for required in requirements:
        proof, resource, status = None, None, "pending"
        for record in records:
            params, value = record.params or {}, record.result or {}
            if record.operation != "goal_tool" or not matches(
                required, params.get("tool"), params.get("arguments", {})
            ):
                continue
            if record.state != "completed":
                if record.state in ("failed", "blocked", "cancelled"):
                    status = "failed"
                continue
            if required["tool"] == "query_metric" and value.get("complete") is True and "rows" in value:
                proof = record.kind
            elif (
                required["tool"] == "invoke_function"
                and value.get("ok") is True
                and value.get("invocationId")
                and "output" in value
            ):
                proof = record.kind
            elif required["tool"] in ("submit_function", "start_automation"):
                ref = value.get("resource")
                if not ref:
                    continue
                resource, status = ref, "waiting"
                for wait in waits.get(record.kind, []):
                    receipt = wait.result or {}
                    if receipt.get("status") in ("failed", "cancelled", "unknown", "blocked"):
                        status = receipt["status"]
                    for item in receipt.get("resources", []):
                        if item.get("resource", {}).get("id") != ref["id"]:
                            continue
                        if (
                            receipt.get("status") == "succeeded"
                            and item.get("status") == "succeeded"
                            and not (item.get("receipt") or {}).get("resultUnavailable")
                            and not (item.get("receipt") or {}).get("valuesUnavailable")
                        ):
                            proof = wait.kind
            if proof:
                break
        result.append(
            {
                "id": required["id"],
                "name": required["name"],
                "requestText": required["requestText"],
                "status": "satisfied" if proof else status,
                "evidenceStepId": proof,
                "resource": resource,
            }
        )
    return result


async def evaluate(session, task, config):
    if not config.get("requirementContractVersion"):
        return []
    if not config.get("requirementsLocked"):
        raise Conflict("须先明确并固定目标中的必需工作", code="GOAL_REQUIREMENTS_UNLOCKED")
    tools = {item["tool"] for item in config.get("requiredWork", [])}
    if not tools:
        return []
    records = list(
        await session.scalars(
            select(QaTaskStep)
            .where(
                QaTaskStep.task_id == task.id,
                QaTaskStep.goal_revision == task.goal_revision,
                ((QaTaskStep.operation == "goal_tool") & QaTaskStep.params["tool"].as_string().in_(tools))
                | (
                    (QaTaskStep.operation == "goal_wait")
                    & QaTaskStep.result["status"]
                    .as_string()
                    .in_(("succeeded", "failed", "cancelled", "unknown", "blocked"))
                ),
            )
            .order_by(QaTaskStep.id)
        )
    )
    return evidence_status(config.get("requiredWork", []), records)


async def require_complete(session, task, config):
    state = await evaluate(session, task, config)
    missing = [item["name"] for item in state if item["status"] != "satisfied"]
    if missing:
        raise Conflict("必需工作缺少成功结果证据：" + "、".join(missing), code="GOAL_REQUIRED_WORK_PENDING")
    return state


def input_contract(items):
    return [
        {
            key: deepcopy(item[key])
            for key in ("id", "requestText", "kind", "resourceId", "version", "inputConstraints")
        }
        for item in items
    ]
