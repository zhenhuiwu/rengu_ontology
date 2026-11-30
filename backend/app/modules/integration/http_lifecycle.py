"""Fixed HTTP lifecycle contracts and receipts; the receiver owns its atomic transaction."""

import hashlib
import json
import re

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.dynamic.lifecycle_contract import contract, evaluate_lifecycle, guard_fields, guard_passed, same_value, scalar

REQUEST_FIELD = "renguLifecycle"
RECEIPT_FIELD = "renguLifecycleReceipt"
ETAG = re.compile(r'"[\x21\x23-\x7e]{1,126}"')
ENVELOPE_KEYS = frozenset({
    "v", "ontologyId", "runId", "idempotencyKey", "actionType", "actionVersion", "objectType", "objectId",
    "lifecycleVersion", "field", "transitionId", "expectedState", "to", "effects", "guard",
})


def invalid(message="HTTP 生命周期合同无效", code="LIFECYCLE_HTTP_CONTRACT_INVALID"):
    return AppError(message, code=code, status_code=409)


def validate_config(value, params):
    from app.modules.integration.http_mapping import KEY

    if (not isinstance(value, dict) or set(value) != {"v", "objectType", "lifecycleVersion", "to", "concurrency"}
        or type(value["v"]) is not int or value["v"] != 1
        or not isinstance(value["objectType"], str) or not 0 < len(value["objectType"]) <= 64
        or any(c.isspace() or ord(c) < 32 for c in value["objectType"])
        or type(value["lifecycleVersion"]) is not int or value["lifecycleVersion"] < 1):
        raise invalid()
    target, concurrency = value["to"], value["concurrency"]
    if not isinstance(target, dict):
        raise invalid()
    if set(target) == {"value"}:
        if (not isinstance(target["value"], str) or not 0 < len(target["value"]) <= 64
            or any(ord(c) < 32 or ord(c) == 127 for c in target["value"])):
            raise invalid()
    elif set(target) != {"param"} or not isinstance(target["param"], str) or target["param"] not in params:
        raise invalid("HTTP 生命周期目标须引用已声明的实际动作参数")
    if not isinstance(concurrency, dict):
        raise invalid()
    if concurrency == {"mode": "state"}:
        return
    if (set(concurrency) != {"mode", "versionProperty"} or concurrency["mode"] != "etag"
        or not isinstance(concurrency["versionProperty"], str) or not KEY.fullmatch(concurrency["versionProperty"])):
        raise invalid("HTTP 生命周期并发合同须为期望状态或公开强ETag属性")


def digest(envelope):
    return hashlib.sha256(json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_columns(props, columns, governed, reads, writes):
    from app.common.object_identity import property_binding

    for api in reads | writes:
        prop, column = props.get(api), columns.get(api)
        if (prop is None or column is None or prop.is_sensitive or prop.visibility == "hidden" or prop.transform
            or (api in writes and prop.is_pk)):
            raise invalid("HTTP 生命周期引用了非公开或不可执行的属性")
        if any(property_binding(other, governed) == column.name
               and (other.is_sensitive or other.visibility == "hidden" or other.transform)
               for other in props.values()):
            raise invalid("HTTP 生命周期属性与受保护列映射冲突")


async def prepare(session, user, run, definition, *, pending_overlay=None):
    mapping = definition.get("httpMapping")
    if not isinstance(mapping, dict) or "lifecycle" not in mapping:
        return None
    config = mapping["lifecycle"]
    validate_config(config, {p["api"] for p in definition.get("params", [])})
    if (not definition.get("sysId") or definition.get("targetKind") != config["objectType"]
        or run.obj_kind != config["objectType"] or not run.obj_id):
        raise invalid("HTTP 生命周期合同与动作目标或外部系统不一致")
    from app.common.object_identity import property_column
    from app.modules.dynamic.lifecycle_runtime import lifecycle_plan, plain
    from app.modules.governance.policy import enforce
    from app.modules.integration.action_edits import capture_pending_fields, column_value, existing_row, object_binding, object_operation
    from app.modules.qa.object_source import check_object_read
    from app.modules.static.lineage import identity

    check_object_read(user)
    obj, governed = await object_binding(session, run.obj_kind)
    await object_operation(session, user, obj, definition)
    plan = await lifecycle_plan(session, obj)
    if plan is None or plan["version"] != config["lifecycleVersion"]:
        raise invalid("HTTP 生命周期固定版本已变化，须重新选择合同并发布", "LIFECYCLE_HTTP_VERSION_MISMATCH")
    params = run.params or {}
    source = config["to"]
    target = params.get(source["param"]) if "param" in source else source["value"]
    if (not isinstance(target, str) or not 0 < len(target) <= 64
        or any(ord(c) < 32 or ord(c) == 127 for c in target)):
        raise invalid("HTTP 生命周期缺少有效目标状态", "LIFECYCLE_STATE_UNAVAILABLE")
    props = {p.api_name: p for p in obj.properties}
    columns = {api: property_column(prop, governed) for api, prop in props.items()}
    field = plan["field"]
    validate_columns(props, columns, governed, {field}, set())
    await enforce(session, user, [identity("property", obj.code, field)], "read", unmasked=True)
    row = await existing_row(session, user, obj, governed, run.obj_id, lock=False)
    if columns[field].name not in row:
        raise invalid("HTTP 生命周期缺少受控状态字段", "LIFECYCLE_HTTP_FACT_UNAVAILABLE")
    old = plain(row[columns[field].name])
    if not isinstance(old, str) or not 0 < len(old) <= 64:
        raise invalid("HTTP 生命周期缺少有效当前状态", "LIFECYCLE_STATE_UNAVAILABLE")
    candidates = [t for t in plan["transitions"] if t["from"] == old and t["to"] == target
                  and t["trigger"] == "动作" and t.get("actionId") == run.action_type_code]
    if len(candidates) != 1:
        raise invalid("当前状态变化没有唯一的已授权迁移",
                      "LIFECYCLE_TRANSITION_AMBIGUOUS" if candidates else "LIFECYCLE_TRANSITION_DENIED")
    selected = candidates[0]
    guards = contract(selected.get("guard"), "guard")
    original_condition = None
    if isinstance(guards, dict):
        from app.modules.semantics.contracts import resolve
        from app.modules.semantics.engine import resources

        reference = guards["condition"]
        expression = await resolve(session, reference["id"], reference["version"], obj.code, user=user)
        if resources(expression):
            raise invalid("HTTP生命周期条件需要可由接收端原子核验的对象属性", "LIFECYCLE_HTTP_CONTRACT_UNSUPPORTED")
        plan = {**plan, "conditionDefinitions": {
            **plan.get("conditionDefinitions", {}),
            f"{reference['id']}:{reference['version']}": expression,
        }}
        original_condition = {"reference": reference, "expression": expression}
    condition_fields = guard_fields(guards, plan.get("conditionDefinitions"))
    reads = {field} | condition_fields
    writes = {field} | contract(selected.get("effect"), "effect").keys()
    concurrency = config["concurrency"]
    if concurrency["mode"] == "etag":
        reads.add(concurrency["versionProperty"])
    validate_columns(props, columns, governed, reads, writes)
    from app.modules.data.object_composition import composed_readonly_columns
    readonly = await composed_readonly_columns(session, obj)
    metadata = getattr(governed, "source_metadata", None) or {}
    derived = metadata.get("fields", {}) if metadata.get("kind") == "composition" else {}
    if writes.intersection(derived) or any(props[api].source_column in readonly for api in writes):
        raise invalid("HTTP 生命周期不能写入组合补充来源的派生属性")
    await enforce(session, user, [identity("property", obj.code, api) for api in reads], "read", unmasked=True)
    await enforce(session, user, [identity("property", obj.code, api) for api in writes], "execute", unmasked=True)
    await enforce(session, user, [identity("property", obj.code, api) for api in reads | writes], "external", unmasked=True)
    if any(columns[api].name not in row for api in reads):
        raise invalid("HTTP 生命周期缺少受控状态或条件字段", "LIFECYCLE_HTTP_FACT_UNAVAILABLE")
    before = {api: plain(row[columns[api].name]) for api in reads}
    transition, effects = evaluate_lifecycle(plan, before, {plan["field"]: target},
                                           params=params, action_code=run.action_type_code)
    if transition is None:
        raise invalid("HTTP 生命周期合同必须执行真实状态迁移", "LIFECYCLE_TRANSITION_DENIED")
    projected = {columns[api].name: column_value(columns[api], value)
                 for api, value in {plan["field"]: target, **effects}.items()}
    if pending_overlay is not None:
        capture_pending_fields(pending_overlay, obj, governed, run.obj_id, row, projected)
    receiver_guard = contract(transition.get("guard"), "guard")
    if original_condition is not None:
        receiver_guard = [{"field": api, "op": "eq", "value": before[api]} for api in sorted(condition_fields)]
        if not all(scalar(item["value"]) for item in receiver_guard):
            raise invalid("HTTP生命周期条件事实无法无损表示为JSON标量", "LIFECYCLE_HTTP_FACT_UNAVAILABLE")
        # The v1 receiver atomically certifies the unchanged tuple that satisfied the v2 predicate.
        try:
            contract(json.dumps({"v": 1, "all": receiver_guard}, ensure_ascii=False, allow_nan=False), "guard")
        except (AppError, ValueError, TypeError) as error:
            raise invalid("业务条件的事实证书超过HTTP v1接收合同范围", "LIFECYCLE_HTTP_CONTRACT_UNSUPPORTED") from error
    envelope = {
        "v": 1, "ontologyId": require_ontology_id(session), "runId": run.code,
        "idempotencyKey": getattr(run, "idem_key", "DRY-RUN"), "actionType": run.action_type_code,
        "actionVersion": run.type_version, "objectType": obj.code, "objectId": run.obj_id,
        "lifecycleVersion": plan["version"], "field": plan["field"], "transitionId": transition["id"],
        "expectedState": before[plan["field"]], "to": target, "effects": effects,
        "guard": receiver_guard,
    }
    if concurrency["mode"] == "etag":
        etag = before[concurrency["versionProperty"]]
        if type(etag) is int and 0 <= etag <= 2**53 - 1:
            etag = f'"{etag}"'
        if not isinstance(etag, str) or ETAG.fullmatch(etag) is None:
            raise invalid("HTTP 生命周期版本须为安全非负整数或带双引号的强ETag", "LIFECYCLE_HTTP_ETAG_UNAVAILABLE")
        envelope["expectedETag"] = etag
    envelope["contractDigest"] = digest(envelope)
    if original_condition is not None:
        review = dict(getattr(run, "review_snapshot", None) or {})
        review["httpLifecycleCondition"] = {
            "v": 2, **original_condition,
            "observedBefore": {api: before[api] for api in sorted(condition_fields)},
            "contractDigest": envelope["contractDigest"],
        }
        run.review_snapshot = review
    return envelope


def saved_envelope(saved):
    if not isinstance(saved, dict):
        raise ValueError("missing retained HTTP lifecycle contract")
    envelope = {key: saved[key] for key in ENVELOPE_KEYS if key in saved}
    if "expectedETag" in saved:
        envelope["expectedETag"] = saved["expectedETag"]
    if (set(envelope) - {"expectedETag"} != ENVELOPE_KEYS
        or type(envelope["v"]) is not int or envelope["v"] != 1
        or digest(envelope) != saved.get("contractDigest")):
        raise ValueError("invalid retained HTTP lifecycle contract")
    return {**envelope, "contractDigest": saved["contractDigest"]}


def validate_receipt(saved, body, outcome):
    """Validate external evidence against the original claimed contract, never current metadata."""
    envelope = saved_envelope(saved)
    receipt = body.get(RECEIPT_FIELD) if isinstance(body, dict) else None
    required = {"v", "runId", "idempotencyKey", "contractDigest", "lifecycleVersion", "outcome", "before", "after"}
    if "expectedETag" in envelope:
        required.add("expectedETag")
    if not isinstance(receipt, dict) or set(receipt) != required:
        raise ValueError("missing or invalid HTTP lifecycle receipt")
    for key in required - {"outcome", "before", "after"}:
        if type(receipt[key]) is not type(envelope[key]) or receipt[key] != envelope[key]:
            raise ValueError("HTTP lifecycle receipt belongs to a different contract")
    if receipt["outcome"] != outcome:
        raise ValueError("HTTP lifecycle receipt contradicts result")
    before, after = receipt["before"], receipt["after"]
    if outcome == "NOT_EXECUTED":
        if before is not None or after is not None:
            raise ValueError("HTTP lifecycle non-execution receipt must attest no writes")
        return receipt
    if outcome != "SUCCESS":
        raise ValueError("unsupported HTTP lifecycle outcome")
    field, effects, guards = envelope["field"], envelope["effects"], envelope["guard"]
    reads = {field} | {item["field"] for item in guards}
    if (not isinstance(before, dict) or set(before) != reads
        or not isinstance(after, dict) or set(after) != {field} | effects.keys()
        or not all(scalar(value) for value in [*before.values(), *after.values()])
        or not same_value(before[field], envelope["expectedState"])
        or not same_value(after[field], envelope["to"])
        or any(not same_value(after[api], value) for api, value in effects.items())):
        raise ValueError("HTTP lifecycle receipt does not prove expected state and effects")
    try:
        passed = guard_passed(guards, before)
    except AppError as exc:
        raise ValueError("HTTP lifecycle receipt guard is unavailable") from exc
    if not passed:
        raise ValueError("HTTP lifecycle receipt does not prove guards")
    return receipt


def retained_contract(run):
    saved = (run.review_snapshot or {}).get("httpLifecycle")
    if saved is None:
        return None
    envelope = saved_envelope(saved)
    if any(envelope[key] != value for key, value in {
        "runId": run.code, "idempotencyKey": run.idem_key, "ontologyId": run.ontology_id,
        "actionType": run.action_type_code, "actionVersion": run.type_version,
        "objectType": run.obj_kind, "objectId": run.obj_id,
    }.items()):
        raise ValueError("retained HTTP lifecycle contract belongs to another run")
    return saved


def verified_completion(run, definition, context, params):
    from app.modules.dynamic.models import ActionStatus, ReconcileResult

    try:
        saved = retained_contract(run)
        config = (definition.get("httpMapping") or {}).get("lifecycle")
        if (saved is None or not isinstance(config, dict)
            or run.status != ActionStatus.reconciled or run.reconcile_result != ReconcileResult.succeeded
            or not run.ext_ref or saved.get("receiptId") != run.ext_ref
            or definition.get("id") != run.action_type_code or definition.get("version") != run.type_version
            or definition.get("sysId") != run.sys_code or definition.get("targetKind") != run.obj_kind
            or context.get("actionRunId") != run.code or context.get("objKind") != run.obj_kind
            or context.get("objId") != run.obj_id or digest(params) != digest(run.params)
            or config.get("objectType") != saved["objectType"]
            or config.get("lifecycleVersion") != saved["lifecycleVersion"]):
            raise ValueError("HTTP lifecycle callback does not match the confirmed run")
        validate_config(config, {p["api"] for p in definition.get("params", [])})
        source = config["to"]
        target = params.get(source["param"]) if "param" in source else source["value"]
        if (not same_value(target, saved["to"])
            or (config["concurrency"]["mode"] == "etag") != ("expectedETag" in saved)):
            raise ValueError("HTTP lifecycle callback target differs from original receipt")
        validate_receipt(saved, {RECEIPT_FIELD: saved.get("receipt")}, "SUCCESS")
        return saved_envelope(saved)
    except (ValueError, TypeError, KeyError) as exc:
        raise invalid("HTTP 生命周期后处理缺少原动作的已验证成功回执",
                      "LIFECYCLE_HTTP_SUCCESS_EVIDENCE_REQUIRED") from exc


def response_receipt(saved, body, http_status, result):
    from app.contracts.actions import SubmitStatus

    if not 200 <= http_status < 300 and (http_status not in (409, 412) or result.status != SubmitStatus.FAILED):
        raise ValueError("HTTP lifecycle conflict does not prove non-execution")
    if result.status == SubmitStatus.UNKNOWN:
        return None
    if not (result.receipt_id and result.receipt_id.strip()):
        raise ValueError("HTTP lifecycle result needs a durable receipt identifier")
    return validate_receipt(saved, body, "SUCCESS" if result.status == SubmitStatus.SUCCESS else "NOT_EXECUTED")


def retain_receipt(run, receipt, receipt_id):
    review = dict(run.review_snapshot or {})
    review["httpLifecycle"] = {**review["httpLifecycle"], "receipt": receipt, "receiptId": receipt_id}
    run.review_snapshot = review
