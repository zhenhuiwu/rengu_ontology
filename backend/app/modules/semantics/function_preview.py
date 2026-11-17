"""Use the production bounded interpreter, without invoking local/remote execution services."""
import ast
import asyncio
from time import monotonic
from app.contracts.functions import typed, version_snapshot
from app.modules.functions.runtime import run


async def source_value(session, user, source, params, versions, depth=0, budget=None):
    if budget is None:
        budget = session.info.get("plan_preview_budget") if session is not None else None
        budget = budget if budget is not None else {"calls": 0, "deadline": monotonic() + 10}
    if depth > 4 or not isinstance(source, dict):
        raise ValueError("推演取值映射嵌套过深或无效")
    if set(source) == {"value"}:
        return source["value"]
    if set(source) == {"param"}:
        if not isinstance(source["param"], str) or source["param"] not in params:
            raise ValueError("推演缺少映射引用的参数")
        return params[source["param"]]
    keys = set(source)
    if not {"function", "version", "inputs"} <= keys <= {"function", "version", "inputs", "evidence"} or not isinstance(source["inputs"], dict):
        raise ValueError("推演仅使用固定值、参数或固定版本纯函数")
    if len(source["inputs"]) > 32:
        raise ValueError("函数推演最多32个输入")
    if not isinstance(source["function"], str) or not isinstance(source["version"], str):
        raise ValueError("函数推演需要明确编号及版本")
    budget["calls"] += 1
    if budget["calls"] > 128 or monotonic() > budget["deadline"]:
        raise ValueError("纯函数预演超过128次调用或10秒计算预算")
    snapshot = await version_snapshot(session, user, source["function"], source["version"])
    version = {"kind": "functions", "id": source["function"], "version": source["version"]}
    if snapshot.get("runtimeMode", "local") != "local":
        if "evidence" not in source:
            raise ValueError("远程、异步或 AI 语义函数需要已取得的结果证据，不能在纯推演中发起调用")
        from app.modules.functions.remote_schema import validate_value

        contract = snapshot["llm"] if snapshot.get("runtimeMode") == "llm" else snapshot["remote"]
        validate_value(source["evidence"], contract["outputSchema"], "evidence")
        if version not in versions:
            versions.append(version)
        return source["evidence"]
    inputs = {key: await source_value(session, user, value, params, versions, depth + 1, budget)
              for key, value in source["inputs"].items()}
    value = await asyncio.to_thread(run, snapshot["code"], snapshot["name"], inputs, 1, strict_types=True)
    from app.modules.functions.runtime import definition
    fn = definition(snapshot["code"], snapshot["name"])
    typed(value, ast.unparse(fn.returns) if fn.returns else "Any")
    if version not in versions:
        versions.append(version)
    return value


async def parameters(session, user, action, supplied, versions):
    from app.modules.integration.action_edits import mapping_json
    values = dict(supplied)
    for parameter in action.get("params", []):
        raw = parameter.get("def")
        if isinstance(raw, str) and raw.lstrip().startswith("{"):
            source = mapping_json(raw)
            if "function" in source:
                supplied_value = values.pop(parameter["api"], None)
                value = await source_value(session, user, source, values, versions)
                if supplied_value is not None and supplied_value != value:
                    raise ValueError("函数计算参数与提交参数冲突")
                values[parameter["api"]] = value
    return values


async def arguments(session, task, value, results, depth=0):
    from copy import deepcopy
    from app.modules.qa.goal_runtime import resolve_arguments
    if depth > 12:
        raise ValueError("预演参数嵌套过深")
    if isinstance(value, dict):
        if set(value) == {"$plan"}:
            reference = value["$plan"]
            if not isinstance(reference, dict) or not isinstance(reference.get("stepId"), str) or set(reference) - {"stepId", "path"} or not isinstance(reference.get("path", []), list) or len(reference.get("path", [])) > 12:
                raise ValueError("方案结果引用格式无效")
            if reference.get("stepId") not in results:
                return await resolve_arguments(session, task, value)
            output = results[reference["stepId"]]
            try:
                for part in reference.get("path", []):
                    output = output[int(part)] if isinstance(output, list) and str(part).isdigit() else output[part]
            except (KeyError, IndexError, TypeError):
                raise ValueError("前序预演缺少所引用的输出路径") from None
            return deepcopy(output)
        if set(value) in ({"$scope"}, {"$evidence"}):
            return await resolve_arguments(session, task, value)
        return {key: await arguments(session, task, child, results, depth + 1) for key, child in value.items()}
    if isinstance(value, list):
        return [await arguments(session, task, child, results, depth + 1) for child in value]
    return value


def has_plan_reference(value):
    if isinstance(value, dict):
        return set(value) == {"$plan"} or any(has_plan_reference(child) for child in value.values())
    return isinstance(value, list) and any(has_plan_reference(child) for child in value)


async def review_arguments(session, task, entry, validation):
    from copy import deepcopy
    from app.modules.qa.goal_runtime import resolve_arguments
    if not has_plan_reference(entry["arguments"]):
        return await resolve_arguments(session, task, entry["arguments"])
    preview = (validation or {}).get("argumentPreview", {}).get(entry["id"])
    if preview is None:
        from app.core.errors import AppError
        raise AppError("前序计算输出尚未得到可核对的预演，请先取得实际计算证据", code="GOAL_TOOL_ARGUMENTS", status_code=422)
    return deepcopy(preview)
