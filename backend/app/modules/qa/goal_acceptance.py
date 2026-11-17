"""Deterministic acceptance over fresh service reads, with durable sampled-window evidence."""

from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from app.common.condition_values import compare as compare, number as number
from app.core.errors import AppError
from app.modules.qa.goal_contracts import Acceptance


def success_summary(result, labels=None):
    """Describe saved, successful observations without another model or business read."""
    if result.get("status") != "satisfied":
        return ""
    labels = labels or {}
    lines = []
    statuses = {"open": "待指派", "assigned": "已指派", "in_progress": "维修中",
                "awaiting_acceptance": "待验收", "closed": "已关闭", "cancelled": "已取消"}
    priorities = {"low": "低", "normal": "普通", "high": "高"}

    def value(text):
        if text is True:
            return "是"
        if text is False:
            return "否"
        if text is None:
            return "空"
        return str(text) if isinstance(text, (str, int, float, Decimal)) else ""

    def visit(node, path):
        if node.get("status") != "satisfied":
            return
        if node.get("children"):
            for index, child in enumerate(node["children"]):
                visit(child, f"{path}.{index}")
            if node.get("kind") == "sustained" and node.get("requiredSeconds"):
                lines.append(f"已按采样记录连续达标 {node['requiredSeconds']} 秒。")
            return
        evidence = node.get("evidence") or {}
        kind = node.get("kind")
        if kind == "office_ticket":
            names = {asset["id"]: asset["name"] for asset in evidence.get("assets", [])}
            for asset, ticket in evidence.get("tickets", {}).items():
                if not ticket:
                    continue
                state = statuses.get(ticket.get("status"), "状态已核对")
                text = f"{names.get(asset, '所选设备')}的维修工单{state}"
                assignee = evidence.get("assigneeNames", {}).get(ticket.get("assignee"))
                if assignee:
                    text += f"，维修人为{assignee}"
                priority = priorities.get(ticket.get("priority"))
                if priority:
                    text += f"，优先级为{priority}"
                lines.append(text + "。")
        elif kind == "condition":
            name = evidence.get("conditionName", "本次检查")
            if node.get("actual") is True:
                lines.append(f"已确认{name}。")
            else:
                lines.append(f"“{name}”的核验结果为{value(node.get('actual'))}，符合要求。")
            facts = evidence.get("facts", {})
            if len(facts) == 1:
                fact = next(iter(facts.values()))
                if fact.get("label") and fact.get("status") == "observed":
                    lines.append(f"{fact['label']}为{value(fact.get('value'))}。")
        elif kind == "collection":
            total, matched = evidence.get("total"), evidence.get("matched")
            lines.append(f"已核对{total}条记录，其中{matched}条符合要求，已达到本次要求。")
        elif kind in ("metric", "object"):
            name = labels.get(path, "本次检查")
            if kind == "metric":
                name = name.split("（", 1)[0]
            lines.append(f"{name}，实际为{value(node.get('actual'))}，已达到要求。")

    visit(result, "root")
    unique = list(dict.fromkeys(lines))
    text = "\n".join(unique[:6]) or "本次处理已完成，核验结果符合要求。"
    if len(unique) > 6:
        text += f"\n其余{len(unique) - 6}项结果也已核验通过。"
    if result.get("observedAt"):
        try:
            from app.core.schema import display_time
            text += f"\n核验时间为{display_time(datetime.fromisoformat(result['observedAt']))}。"
        except (TypeError, ValueError):
            pass
    return text


def fresh(evidence, spec, now):
    try:
        observed = datetime.fromisoformat(evidence["observedAt"])
        if observed.tzinfo is None or not 0 <= (now - observed).total_seconds() <= spec.freshness_seconds:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    if evidence.get("complete") is False:
        return False
    from zoneinfo import ZoneInfo

    from app.modules.data.external_mirror import mirror_sources

    for source in mirror_sources(evidence.get("sources", [])):
        if source.get("mirrorCompleteness") != "full" or source.get("baselinePending"):
            return False
        if (
            source.get("readMode") == "history"
            or source.get("historyAsOf")
            or evidence.get("readMode") == "historical"
        ):
            continue
        cdc = source.get("cdc") or {}
        if cdc and (
            cdc.get("phase") != "streaming" or cdc.get("restartRequired") or cdc.get("pendingCount", 0)
        ):
            return False
        stamp = (
            (cdc.get("sourcePositionObservedAt") or cdc.get("heartbeatAt") or cdc.get("lastObservedAt"))
            if cdc
            else source.get("dataCheckedAt")
        )
        try:
            checked = datetime.fromisoformat(stamp)
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=ZoneInfo(evidence.get("timeZone", "UTC")))
            if not 0 <= (now - checked).total_seconds() <= spec.freshness_seconds:
                return False
        except (ValueError, TypeError):
            return False
    return not any(
        w.get("code") in ("REALTIME_FRESHNESS_UNKNOWN", "SOURCE_INCOMPLETE", "PARTIAL_VISIBILITY")
        for w in evidence.get("warnings", [])
    )


async def evaluate(specification, state, read, now, *, clock=None):
    """read(kind, arguments) returns authorized observations; this function never applies an action."""
    spec = Acceptance.model_validate(specification)
    state = deepcopy(state or {})

    async def visit(node, key):
        if node.kind in ("all", "any"):
            children = [await visit(child, f"{key}.{i}") for i, child in enumerate(node.children)]
            statuses = [child["status"] for child in children]
            if (node.kind == "all" and all(s == "satisfied" for s in statuses)) or (
                node.kind == "any" and "satisfied" in statuses
            ):
                status = "satisfied"
            elif "unverifiable" in statuses:
                status = "unverifiable"
            else:
                status = "pending"
            due = [child["nextCheckAt"] for child in children if child.get("nextCheckAt")]
            pending=[child for child in children if child["status"]!="satisfied"]
            waiting=[resource for child in pending for resource in child.get("waitFor",[])] if pending and all(child.get("waitFor") for child in pending) else []
            return {
                "kind": node.kind,
                "status": status,
                "children": children,
                "nextCheckAt": min(due) if due else None,
                "waitFor":list({(r["kind"],r["id"]):r for r in waiting}.values()),
            }
        if node.kind == "sustained":
            if node.max_gap_seconds <= node.interval_seconds:
                return {"kind": "sustained", "status": "unverifiable",
                        "reason": "最大允许采样间隔没有给读取与调度保留时间；原条件保留，请修订采样容差", "nextCheckAt": None}
            previous = state.get(key, {})
            completed_window = previous.get("result", {}).get("status") == "satisfied"
            if previous.get("nextAt") and now < datetime.fromisoformat(previous["nextAt"]) and not completed_window:
                return {**previous["result"], "nextCheckAt": previous["nextAt"]}
            child = await visit(node.children[0], f"{key}.0")
            sample_at = clock() if clock else now
            started = None
            last = datetime.fromisoformat(previous["lastAt"]) if previous.get("lastAt") else None
            gap = not completed_window and last is not None and (sample_at - last).total_seconds() > node.max_gap_seconds
            if child["status"] == "satisfied":
                started = (
                    datetime.fromisoformat(previous["startedAt"]) if previous.get("startedAt") else sample_at
                )
                if last is None or gap:
                    started = sample_at
            elapsed = max(0, (sample_at - started).total_seconds()) if started else 0
            if completed_window and child["status"] == "satisfied":
                elapsed = previous["result"]["elapsedSeconds"]
            status = (
                "satisfied"
                if started and elapsed >= node.duration_seconds
                else ("unverifiable" if child["status"] == "unverifiable" else "pending")
            )
            next_at = (sample_at + timedelta(seconds=node.interval_seconds)).isoformat()
            result = {
                "kind": "sustained",
                "status": status,
                "elapsedSeconds": elapsed,
                "requiredSeconds": node.duration_seconds,
                "sampleIntervalSeconds": node.interval_seconds,
                "children": [child],
                "nextCheckAt": None if status == "satisfied" else next_at,
                "meaning": "按保存的采样记录判断，未观察的间隔不代表实物状态证明",
                "completedAt": (previous["result"].get("completedAt") or previous.get("lastAt")) if completed_window and status == "satisfied"
                               else sample_at.isoformat() if status == "satisfied" else None,
            }
            if gap:
                result.update(
                    status="unverifiable",
                    reason="采样中断，原连续窗口无法核验；从当前样本重新计时",
                    sampleGapSeconds=(sample_at - last).total_seconds(),
                )
            state[key] = {
                "startedAt": started.isoformat() if started else None,
                "lastAt": sample_at.isoformat(),
                "nextAt": next_at,
                "result": result,
            }
            return result
        try:
            if node.kind == "condition":
                evidence = await read("condition", {"id": node.condition_id, "version": node.condition_version,
                                                    "objectId": node.object_id})
                if evidence["truth"] not in ("true", "false"):
                    return {"kind": "condition", "status": "unverifiable", "evidence": evidence,
                            "reason": "业务条件存在冲突或缺少可验证证据"}
                actual, numeric = evidence["truth"] == "true", False
            elif node.kind == "object":
                evidence = await read(
                    "object",
                    {
                        **node.query,
                        "objectType": node.object_type,
                        "objectIds": [node.object_id],
                        "fields": [node.field],
                    },
                )
                rows = evidence.get("rows", [])
                if len(rows) != 1 or node.field not in rows[0]:
                    raise ValueError("目标对象或字段缺少唯一可读结果")
                actual = rows[0][node.field]
                numeric = evidence.get("fieldTypes", {}).get(node.field) in (
                    "int",
                    "integer",
                    "decimal",
                    "number",
                    "float",
                    "double",
                )
            elif node.kind == "metric":
                evidence = await read(
                    "metric", {"metric": node.metric, "query": {**node.query, "metricVersion": node.version}}
                )
                rows = evidence.get("rows", [])
                if len(rows) != 1 or "value" not in rows[0]:
                    raise ValueError("指标验收需要唯一数值，请明确筛选与时间口径")
                actual, numeric = rows[0]["value"], True
            elif node.kind == "collection":
                evidence = await read(
                    "collection", {"objectType": node.object_type, "query": node.query, "match": node.match}
                )
                total, matched = evidence["total"], evidence["matched"]
                if node.measure in ("ratio", "all") and total == 0:
                    raise ValueError("集合为空，不能证明完成率或全部达标")
                actual = (
                    matched
                    if node.measure == "count"
                    else str(Decimal(matched) / Decimal(total))
                    if node.measure == "ratio"
                    else matched == total
                )
                numeric = node.measure != "all"
            else:
                evidence = await read("office_ticket", node.model_dump(mode="json", by_alias=True))
                actual, numeric = evidence["satisfied"], False
            if not fresh(evidence, node, clock() if clock else now):
                raise ValueError("证据不完整、过期或来源实时新鲜度无法确认")
            expected = (
                True
                if node.kind == "office_ticket" or (node.kind == "condition" and node.expected is None)
                or (node.kind == "collection" and node.measure == "all")
                else node.expected
            )
            satisfied = compare(actual, node.op, expected, numeric=numeric)
            waiting=[]
            if not satisfied and node.kind=="office_ticket" and node.outcome=="closed":
                priorities={"low":0,"normal":1,"high":2}
                pending=[ticket for ticket in evidence["tickets"].values() if not ticket or ticket["status"]!="closed"]
                if pending and all(ticket and ticket["status"] in ("assigned","in_progress","awaiting_acceptance")
                    and ticket.get("assigneeEligible") and (not node.assignee or ticket["assignee"]==node.assignee)
                    and priorities[ticket["priority"]]>=priorities[node.priority] for ticket in pending):
                    waiting=[{"kind":"office_feedback","id":ticket["id"]} for ticket in pending]
            return {
                "kind": node.kind,
                "status": "satisfied" if satisfied else "pending",
                "actual": actual,
                "expected": expected,
                "operator": node.op,
                "evidence": evidence,
                "waitFor":waiting,
            }
        except AppError as error:
            if error.status_code in (401, 403) or error.code in (
                "QA_TASK_BUDGET_EXHAUSTED",
                "QA_TASK_LEASE_LOST",
            ):
                raise
            return {"kind": node.kind, "status": "unverifiable", "reason": error.message, "code": error.code}
        except (KeyError, TypeError, ValueError, InvalidOperation) as error:
            return {"kind": node.kind, "status": "unverifiable", "reason": str(error)}

    result = await visit(spec, "root")
    return {**result, "state": state, "observedAt": now.isoformat()}
