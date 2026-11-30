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
        elif kind == "trigger":
            trig = evidence.get("trigger") or {}
            tname = trig.get("name") or labels.get(path, "持续监测触发器")
            if node.get("actual") is True:
                lines.append(f"持续监测触发器「{tname}」已启用并生效。")
            elif evidence.get("retired"):
                lines.append(f"持续监测触发器「{tname}」已停用并归档。")
            else:
                lines.append(f"持续监测触发器「{tname}」状态已核验，符合要求。")
        elif kind in ("metric", "object", "connector", "function"):
            name = labels.get(path, "本次检查")
            actual_text = value(node.get("actual"))
            if kind == "metric":
                name = name.split("（", 1)[0]
                lines.append(f"{name}，实际为{actual_text}，已达到要求。")
            elif node.get("operator") == "eq" and " 等于 " in name:
                subject = name.split(" 等于 ", 1)[0].strip()
                lines.append(f"{subject}为「{actual_text}」，已达到要求。")
            else:
                lines.append(f"{name}，实际为{actual_text}，已达到要求。")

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


def _match_filter_condition(item_val, cond):
    if isinstance(cond, dict) and "op" in cond:
        op = cond["op"]
        target = cond.get("value")
        if op == "isNull":
            return item_val is None
        if op == "notNull":
            return item_val is not None
        if op in ("in", "notIn"):
            if not isinstance(target, list):
                return False
            hit = False
            for tv in target:
                if type(item_val) in (int, float, Decimal) and type(tv) in (int, float, Decimal):
                    if Decimal(str(item_val)) == Decimal(str(tv)):
                        hit = True
                        break
                elif item_val == tv or (
                    item_val is not None and tv is not None
                    and type(item_val) is not bool and type(tv) is not bool
                    and str(item_val) == str(tv)
                ):
                    hit = True
                    break
            return hit if op == "in" else not hit
        numeric = type(item_val) in (int, float, Decimal) and not isinstance(item_val, bool)
        try:
            return compare(item_val, op, target, numeric=numeric)
        except (TypeError, ValueError, InvalidOperation):
            return False
    if type(item_val) in (int, float, Decimal) and type(cond) in (int, float, Decimal):
        return Decimal(str(item_val)) == Decimal(str(cond))
    if item_val is None or cond is None or type(item_val) is bool or type(cond) is bool:
        return type(item_val) is type(cond) and item_val == cond
    return item_val == cond or str(item_val) == str(cond)


def _walk_connector_path(root, path):
    cur = root
    for seg in path:
        if isinstance(seg, str):
            if not isinstance(cur, dict) or seg not in cur:
                raise ValueError(f"外部连接器返回数据缺少字段 {seg}")
            cur = cur[seg]
        elif type(seg) is int:
            if not isinstance(cur, list) or not 0 <= seg < len(cur):
                raise ValueError(f"外部连接器返回列表下标 {seg} 超出范围")
            cur = cur[seg]
        elif isinstance(seg, dict) and set(seg) == {"filter"}:
            if not isinstance(cur, list):
                raise ValueError("外部连接器列表筛选器只能作用于列表字段")
            flt = seg["filter"]
            cur = [
                item
                for item in cur
                if isinstance(item, dict)
                and all(_match_filter_condition(item.get(k), cond) for k, cond in flt.items())
            ]
        elif isinstance(seg, dict) and set(seg) == {"where"}:
            if not isinstance(cur, list):
                raise ValueError("外部连接器路径匹配器只能作用于列表字段")
            pred = seg["where"]

            def _exact_match(item):
                if not isinstance(item, dict):
                    return False
                for k, v in pred.items():
                    if k not in item:
                        return False
                    iv = item[k]
                    if type(iv) in (int, float, Decimal) and type(v) in (int, float, Decimal):
                        if Decimal(str(iv)) != Decimal(str(v)):
                            return False
                    elif type(iv) is not type(v) or iv != v:
                        return False
                return True

            def _coerced_match(item):
                if not isinstance(item, dict):
                    return False
                for k, v in pred.items():
                    if k not in item:
                        return False
                    iv = item[k]
                    if iv is None or v is None or type(iv) is bool or type(v) is bool:
                        if type(iv) is not type(v) or iv != v:
                            return False
                    elif str(iv) != str(v):
                        return False
                return True

            matches = [item for item in cur if _exact_match(item)]
            if not matches:
                matches = [item for item in cur if _coerced_match(item)]
            if len(matches) == 0:
                raise ValueError("外部连接器返回数据中未匹配到目标记录")
            if len(matches) > 1:
                raise ValueError("外部连接器返回数据中匹配到多条记录，无法唯一核验")
            cur = matches[0]
        else:
            raise ValueError("外部连接器验收路径段无效")
    return cur


def extract_connector_value(payload, path):
    """Deterministically resolve a declarative extractPath from a connector payload."""
    try:
        return _walk_connector_path(payload, path)
    except ValueError as primary_error:
        if path and path[0] == "data":
            try:
                return _walk_connector_path({"data": payload}, path)
            except ValueError:
                pass
        raise primary_error


def format_extract_path(path):
    parts = []
    for seg in path or []:
        if isinstance(seg, str):
            parts.append(seg)
        elif type(seg) is int:
            parts.append(f"[{seg}]")
        elif isinstance(seg, dict) and isinstance(seg.get("where"), dict):
            cond = ",".join(f"{k}={v}" for k, v in seg["where"].items())
            parts.append(f"[{cond}]")
        elif isinstance(seg, dict) and isinstance(seg.get("filter"), dict):
            items = []
            for k, v in seg["filter"].items():
                if isinstance(v, dict) and "op" in v:
                    items.append(f"{k} {v['op']} {v.get('value')}")
                else:
                    items.append(f"{k}={v}")
            parts.append(f"[筛选:{','.join(items)}]")
    return ".".join(parts).replace(".[", "[")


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
            elif node.kind == "connector":
                raw_evidence = await read(
                    "connector",
                    {
                        "sysCode": node.sys_code,
                        "opCode": node.op_code,
                        "inputs": node.inputs,
                        "extractPath": node.extract_path,
                    },
                )
                if not raw_evidence.get("ok") or raw_evidence.get("degraded"):
                    raise ValueError(raw_evidence.get("error") or "外部连接器实时查询失败或已降级")
                extracted = extract_connector_value(raw_evidence.get("data"), node.extract_path)
                c_measure = getattr(node, "connector_measure", "value") or "value"
                evidence = {
                    k: v
                    for k, v in raw_evidence.items()
                    if k != "data"
                }
                evidence["extractPath"] = node.extract_path
                if c_measure in ("count", "exists"):
                    if not isinstance(extracted, list):
                        raise ValueError("外部连接器 count/exists 验收路径必须定位到列表字段")
                    matched_count = len(extracted)
                    actual = matched_count if c_measure == "count" else matched_count > 0
                    numeric = c_measure == "count"
                    evidence["connectorMeasure"] = c_measure
                    evidence["matchedCount"] = matched_count
                    evidence["matchedPreview"] = extracted[:5]
                else:
                    actual = extracted
                    if isinstance(actual, (dict, list)) and node.op not in ("isNull", "notNull"):
                        raise ValueError("外部连接器验收路径必须定位到具体标量字段")
                    numeric = type(actual) in (int, float, Decimal)
                    evidence["extractedValue"] = actual
            elif node.kind == "function":
                raw_evidence = await read(
                    "function",
                    {
                        "functionId": node.function_id,
                        "functionVersion": node.function_version,
                        "inputs": node.inputs,
                        "extractPath": node.extract_path,
                    },
                )
                if not raw_evidence.get("ok"):
                    raise ValueError(raw_evidence.get("error") or "纯计算函数实时核验执行失败")
                output = raw_evidence.get("output")
                extracted = extract_connector_value(output, node.extract_path) if node.extract_path else output
                if isinstance(extracted, (dict, list)) and node.op not in ("isNull", "notNull"):
                    raise ValueError("函数验收结果须为具体标量值（若函数返回对象请通过 extractPath 指定字段）")
                actual = extracted
                numeric = type(actual) in (int, float, Decimal)
                evidence = {k: v for k, v in raw_evidence.items() if k != "output"}
                evidence["extractPath"] = node.extract_path
                evidence["extractedValue"] = actual
            elif node.kind == "trigger":
                evidence = await read(
                    "trigger",
                    {
                        "triggerCode": node.trigger_code,
                        "triggerName": node.trigger_name,
                    },
                )
                actual = bool(evidence.get("enabled"))
                numeric = False
            else:
                evidence = await read("office_ticket", node.model_dump(mode="json", by_alias=True))
                actual, numeric = evidence["satisfied"], False
            if not fresh(evidence, node, clock() if clock else now):
                raise ValueError("证据不完整、过期或来源实时新鲜度无法确认")
            expected = (
                True
                if node.kind == "office_ticket"
                or (node.kind == "condition" and node.expected is None)
                or (node.kind == "trigger" and node.expected is None)
                or (node.kind == "collection" and node.measure == "all")
                or (node.kind == "connector" and getattr(node, "connector_measure", "value") == "exists" and node.expected is None)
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
                "QA_GOAL_RATE_LIMITED",
                "QA_GOAL_WINDOW_TOO_LARGE",
            ):
                raise
            return {"kind": node.kind, "status": "unverifiable", "reason": error.message, "code": error.code}
        except (KeyError, TypeError, ValueError, InvalidOperation) as error:
            return {"kind": node.kind, "status": "unverifiable", "reason": str(error)}

    result = await visit(spec, "root")
    return {**result, "state": state, "observedAt": now.isoformat()}
