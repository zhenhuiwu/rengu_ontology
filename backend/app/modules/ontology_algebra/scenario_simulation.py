"""Compare a read snapshot against ordered, transaction-local Scenario changes."""

from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from itertools import count
from time import monotonic
from types import SimpleNamespace
from typing import NamedTuple

from sqlalchemy import cast, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError

from app.common.auth import check_func
from app.common.context import ViewContext
from app.common.object_identity import property_column
from app.common.ontology import require_ontology_id, set_ontology_scope
from app.core import clock
from app.core.errors import AppError, Forbidden
from app.db.session import get_sessionmaker
from app.modules.action.checker import DatabaseSubmissionChecker, definition
from app.modules.dynamic.rules_models import Rule, RuleOutput, RuleStatus
from app.modules.governance.catalog import filter_catalog
from app.modules.governance.policy import enforce
from app.modules.integration import action_edits
from app.modules.ontology_algebra.bitemporal import json_scalar
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access
from app.modules.qa.object_source import primary_property
from app.modules.qa.resource_catalog import digest
from app.modules.semantics.models import BusinessCondition, ConditionObservation
from app.modules.static.lineage import identity
from app.modules.static.models import Metric, MetricStatus
from app.modules.versioning.repo import ReleaseRepo


class Footprint(NamedTuple):
    actions: dict[str, dict | AppError]
    kinds: set[str]
    subjects: set[tuple[str, str]]
    relations: set[tuple[str, str, str, str, str]]
    linked_subjects: set[tuple[str, str]]


@asynccontextmanager
async def snapshot(session, user):
    """Give both variants the same workspace, viewer, purpose and PostgreSQL snapshot."""
    if session.info.get("scenario_snapshot_at") is not None:
        yield session
        return
    from app.modules.governance.query_guard import request_session
    from app.modules.qa.readonly import shared_local_reads

    async with get_sessionmaker()() as tx:
        tx.info.update(ontology_id=require_ontology_id(session), governance_user=user,
                       data_purpose=session.info.get("data_purpose"), scenario_snapshot_at=clock.now())
        await tx.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        await set_ontology_scope(tx, user.ontology_id)
        from app.core.config import get_settings
        await tx.execute(text("SELECT set_config('lock_timeout', :timeout, true)"),
                         {"timeout": f"{get_settings().qa_statement_timeout_ms}ms"})
        context = {"session": tx, "active": True}
        token = request_session.set(context)
        try:
            async with shared_local_reads(tx):
                tx.info["es_read_snapshots"] = {}
                yield tx
        finally:
            context["active"] = False
            request_session.reset(token)


@asynccontextmanager
async def scratch(session):
    before = dict(session.info)
    savepoint = await session.begin_nested()
    try:
        session.info["scenario_capture"] = lambda *args: None
        session.info["scenario_row_id"] = count(-1, -1).__next__
        session.info["plan_preview_budget"] = {"calls": 0, "deadline": monotonic() + 15}
        yield
    finally:
        try:
            await savepoint.rollback()
        finally:
            session.info.clear()
            session.info.update(before)


async def authorized_fields(session, user, kind, properties):
    visible = await filter_catalog(session, user, {"objects": [{"id": kind, "properties": properties}]})
    return {p["api"]: p for obj in visible["objects"] for p in obj["properties"]
            if p.get("governanceMask", "none") == "none"}


async def read_subject(session, user, kind, code):
    obj, bound = await _bind(session, kind, allow_dm=True)
    if bound is None:
        raise AppError("对象缺少当前可读来源", code="SCENARIO_SOURCE_UNAVAILABLE", status_code=409)
    columns = await authorized_fields(session, user, kind, [{"api": api} for api in bound.out])
    pk = primary_property(obj)
    if pk is None or pk.api_name not in columns:
        raise Forbidden("对象主键需要明文读取权限")
    await _governance_access(session, user, bound, ExploreIn(with_facets=False), property_keys=columns)
    query = (await bound.stmt(user)).where(bound.id_col == bound.id_value(code)).limit(2)
    async with bound.read(session) as reader:
        rows = (await reader.execute(query)).mappings().all()
    if len(rows) > 1:
        raise AppError("对象编号指向多条记录", code="SCENARIO_ID_AMBIGUOUS", status_code=409)
    return {key: json_scalar(rows[0][key]) for key in columns} if rows else None


def relation_capture(link, source, target, operation):
    return {"relationId": link.code, "name": link.display_name, "fromType": link.from_code, "toType": link.to_code,
            "fromObjectId": str(source), "toObjectId": str(target), "operation": "link" if operation == "关联" else "unlink"}


async def prepare(session, user, steps):
    actions, types, subjects, relations = {}, set(), set(), set()
    linked_subjects = set()
    for step in steps:
        if not step.get("enabled", True):
            continue
        code = step["actionId"]
        if code not in actions:
            try:
                async with session.begin_nested():
                    await enforce(session, user, [identity("action", code)], "execute")
                    actions[code] = await definition(session, code, ViewContext(), "published", None)
            except AppError as error:
                actions[code] = error
        action = actions[code]
        if isinstance(action, AppError):
            continue
        kind = action.get("targetKind")
        target = step.get("objectId")
        params = step.get("params", {})
        if kind:
            types.add(kind)
            if target and target != action_edits.CREATE_PLACEHOLDER_ID:
                subjects.add((kind, target))
        for param in action["params"]:
            if not param.get("type", "").startswith(("对象引用 · ", "对象引用列表 · ")):
                continue
            label = param["type"].split(" · ", 1)[1]
            try:
                async with session.begin_nested():
                    obj, _ = await action_edits.object_binding(session, label)
            except AppError:
                continue
            types.add(obj.code)
            value = params.get(param["api"])
            refs = value if isinstance(value, list) else [value]
            subjects.update((obj.code, ref) for ref in refs if isinstance(ref, str) and 0 < len(ref) <= 256)
        run = SimpleNamespace(obj_kind=kind, obj_id=target)
        for edit in action["writeback"]["edits"]:
            try:
                async with session.begin_nested():
                    if edit["op"] in ("关联", "解绑"):
                        plan = await action_edits.relation_binding_plan(session, edit["obj"])
                        types.update((plan["src"].code, plan["dst"].code))
                        if plan["via"]:
                            types.add(plan["via"]["obj"].code)
                        mapping = action_edits.mapping_json(edit["field"])
                        source = action_edits.mapped_target(edit, {"target": mapping.get("from")}, run, action, plan["src"], params)
                        destination = action_edits.mapped_target(edit, {"target": mapping.get("to")}, run, action, plan["dst"], params)
                        if source and destination:
                            relations.add((plan["link"].code, plan["src"].code, str(source), plan["dst"].code, str(destination)))
                            linked_subjects.update(((plan["src"].code, str(source)), (plan["dst"].code, str(destination))))
                        continue
                    if edit["op"] == "函数" and edit.get("obj") in ("*", None, ""):
                        continue
                    obj, _ = await action_edits.object_binding(session, edit["obj"])
                    types.add(obj.code)
                    if action.get("sysId") and action_edits.declared_text(edit["field"]):
                        continue
                    mapping = action_edits.mapping_json(edit["field"])
                    if edit["op"] == "新建":
                        pk = primary_property(obj)
                        values = mapping.get("values", mapping)
                        source = values.get(pk.api_name) if pk and isinstance(values, dict) else None
                        if not isinstance(source, dict):
                            continue
                        destination = source.get("value") if set(source) == {"value"} else params.get(source.get("param"))
                    else:
                        destination = action_edits.mapped_target(edit, mapping, run, action, obj, params)
                    if destination is not None and destination != action_edits.CREATE_PLACEHOLDER_ID:
                        subjects.add((obj.code, str(destination)))
            except AppError:
                continue
    return Footprint(actions, types, subjects, relations, linked_subjects)


async def relation_probes(session, user, relations):
    from app.modules.ontology_algebra.compiler import evaluate_object_set

    probes = []
    for relation, kind, source, target_kind, target in sorted(relations):
        root = {"kind": "filter", "source": {"kind": "base", "objectType": kind}, "objectIds": [source]}
        path = {"kind": "traverse", "source": root, "relationId": relation, "direction": "forward"}
        try:
            async with session.begin_nested():
                result = await evaluate_object_set(session, user, {
                    "expression": {"kind": "filter", "source": path, "objectIds": [target]}, "size": 1,
                }, projection_fields=[])
                probes.append((relation, kind, source, target_kind, target, result.get("total")))
        except (AppError, DataError):
            continue
    return probes


def contract_objects(contract):
    return {obj["id"] for obj in contract.get("objects", [])} | {
        obj for child in contract.get("dependencies", []) for obj in contract_objects(child["executionContract"])
    }


async def relevant_metrics(session, user, kinds):
    from app.modules.static.metric_execution_contract import capture_execution_contract, resolve_metric_revision

    if not kinds or user.func.get("metrics") not in ("view", "manage"):
        return []
    current = await session.execute(select(Metric.code, Metric.display_name, Metric.unit)
                                    .where(Metric.status == MetricStatus.published).order_by(Metric.code))
    found = []
    for code, name, unit in current:
        try:
            async with session.begin_nested():
                resolved = await resolve_metric_revision(session, user, code)
                contract = resolved.get("executionContract") or await capture_execution_contract(session, user, resolved)
                objects = contract_objects(contract)
                if objects & kinds:
                    found.append(({"id": code, "name": name, "unit": unit, "version": resolved.get("version")}, resolved, objects))
        except AppError:
            continue
    return found


async def metric_values(session, user, metrics):
    from app.modules.static.metric_trial import evaluate_metric

    values = {}
    for metric, definition_value, _ in metrics:
        try:
            async with session.begin_nested():
                result = await evaluate_metric(session, user, metric["id"], snapshot=True, period="none",
                                               group_by=[], _definition=definition_value)
                rows = result.get("rows", [])
                values[metric["id"]] = {"value": rows[0]["value"] if len(rows) == 1 else None,
                                        "status": "available" if len(rows) == 1 else "unknown"}
        except (AppError, DataError) as error:
            values[metric["id"]] = {"value": None, "status": "unknown", "reason": getattr(error, "message", "指标数据无法转换")}
    return values


async def downstream(session, user, subjects):
    from app.modules.dynamic.rule_runtime import evaluate_target
    from app.modules.dynamic.sections import rule_def
    from app.modules.semantics.service import evaluate as evaluate_condition
    from app.modules.action.condition_expr import Unavailable

    if not subjects or user.func.get("rules") not in ("view", "manage"):
        return {}, {}
    kinds = {kind for kind, _ in subjects}
    rules = defaultdict(list)
    for rule in await session.scalars(select(Rule).where(Rule.obj_kind.in_(kinds), Rule.status != RuleStatus.disabled,
            Rule.version.is_not(None)).order_by(Rule.code)):
        rules[rule.obj_kind].append(rule_def(rule, None))
    conditions = defaultdict(list)
    for row in await session.scalars(select(BusinessCondition).where(BusinessCondition.object_code.in_(kinds),
            BusinessCondition.enabled.is_(True), BusinessCondition.retired.is_(False),
            BusinessCondition.published_version.is_not(None)).order_by(BusinessCondition.code)):
        conditions[row.object_code].append((row.code, row.name, row.published_version))
    rule_values, condition_values = {}, {}
    for (kind, pk), present in sorted(subjects.items()):
        for rule in rules[kind]:
            key = (rule["id"], kind, pk)
            reason = None
            try:
                async with session.begin_nested():
                    await enforce(session, user, [identity("rule", rule["id"])], "read")
                    if (rule.get("trigger") or {}).get("kind") == "事件":
                        result, reason = "unknown", "此规则需要事件载荷，本次推演仅提供对象状态。"
                    else:
                        result = "true" if present and await evaluate_target(session, user, rule, pk, at=session.info["scenario_snapshot_at"]) else "false"
            except Forbidden:
                continue
            except (AppError, ValueError, Unavailable, DataError):
                result, reason = "unknown", "当前数据不足以核验该规则。"
            rule_values[key] = {"name": rule["name"], "value": result, "version": rule["version"], "output": rule["output"]}
            if reason:
                rule_values[key]["message"] = reason
        for code, name, version in conditions[kind]:
            observation = None
            try:
                async with session.begin_nested():
                    await enforce(session, user, [identity("condition", code)], "read")
                    if present:
                        observation = await evaluate_condition(session, user, code, version, pk,
                                                               retain=False, shared_dependencies=True)
                    result = observation["truth"] if observation is not None else "false"
            except Forbidden:
                continue
            except (AppError, ValueError, DataError):
                result = "unknown"
            condition_values[(code, kind, pk)] = {"name": name, "value": result, "version": version,
                "dependencies": (observation or {}).get("globalDependencyObjectTypes", [])}
    return rule_values, condition_values


async def project_outcome(session, user, action, run, step):
    from app.modules.dynamic.lifecycle_runtime import retain_action_change
    from app.modules.semantics.function_preview import source_value
    from app.modules.semantics.simulation_contract import Simulation

    raw = action.get("simulation")
    if not raw:
        return None
    contract = Simulation.model_validate(raw)
    if not contract.outcomes:
        return None
    outcome_name = step.get("outcome")
    outcome = next((option for option in contract.outcomes if option.name == outcome_name), None) if outcome_name else next(
        option for option in contract.outcomes if option.result == "success")
    if outcome is None:
        raise AppError("所选情景未在当前发布的动作合同中定义", code="SCENARIO_OUTCOME_INVALID", status_code=422)
    if outcome.effects:
        obj, governed = await action_edits.object_binding(session, run.obj_kind)
        row = await action_edits.existing_row(session, user, obj, governed, run.obj_id)
        fields = {p.api_name: p for p in obj.properties if not p.is_sensitive and p.visibility != "hidden" and not p.transform}
        updates = {}
        for effect in outcome.effects:
            prop = fields.get(effect.field)
            column = property_column(prop, governed) if prop else None
            if column is None or prop.is_pk or prop.api_name == obj.pk_property:
                raise AppError("情景属性缺少可投影的非主键映射", code="SCENARIO_EFFECT_INVALID", status_code=409)
            await enforce(session, user, [identity("property", obj.code, prop.api_name)], "execute", unmasked=True)
            value = await source_value(session, user, effect.source, run.params, [])
            if governed.storage_kind == "mirror":
                updates[prop.source_column] = value
            else:
                updates[column.name] = action_edits.column_value(column, value)
        if governed.storage_kind == "mirror":
            await action_edits._apply_mirror_edit(session, user, obj, "修改", run.obj_id, updates, run_code=run.code)
        elif governed.storage_kind == "local" and (not governed.source_sql or
                (governed.source_metadata or {}).get("kind") == "composition"):
            await retain_action_change(session, user, run, obj, governed, run.obj_id, row, updates, apply=False)
            await action_edits.result_scope(session, user, obj, governed, row.get("id"), updates)
            await session.execute(update(governed.table).where(governed.table.c.id == row["id"],
                governed.table.c.ontology_id == user.ontology_id).values(**updates))
            from app.modules.ontology_algebra.bitemporal import _extract_public_api_values

            session.info["scenario_capture"](obj, run.obj_id, "modify", _extract_public_api_values(obj, governed, row),
                _extract_public_api_values(obj, governed, {**dict(row), **updates}))
        else:
            raise AppError("当前来源未接入可保存反事实的本地映射", code="SCENARIO_EFFECT_SOURCE_UNAVAILABLE", status_code=409)
    return {"name": outcome.name, "result": outcome.result, "unchanged": outcome.unchanged,
            "unknownFields": outcome.unknown_fields}


async def simulate_step(session, user, action, step, capture, relations):
    if isinstance(action, AppError):
        raise action
    kind, code = action.get("targetKind"), step.get("objectId")
    version = action.get("version")
    if step.get("actionVersion") and step["actionVersion"] != version:
        raise AppError("动作已发布新版本，请更新沙盘步骤", code="SCENARIO_ACTION_CHANGED", status_code=409)
    if action_edits.is_create_only_action(action) and code is None:
        code = action_edits.CREATE_PLACEHOLDER_ID
    run = SimpleNamespace(code="SCN-" + digest(step)[:36], ontology_id=user.ontology_id, obj_kind=kind, obj_id=code,
        params=step.get("params", {}), params_text=None, type_version=version,
        action_type_code=action["id"], sys_code=action.get("sysId"))
    run.params = await action_edits.resolved_params(session, user, action, run.params)
    await action_edits.target_access(session, user, run, action)
    result = await DatabaseSubmissionChecker(session, user).run(action, {"actionRunId": run.code, "objKind": kind,
                                                                          "objId": code, "params": run.params})
    checks = {"passed": bool(result.get("passed")), "checkedCount": int(result.get("checked") or 0),
              "failedItems": [{"name": item.get("name") or "提交条件", "reason": item.get("fail") or "未通过"}
                              for item in result.get("failed", [])], "humanChecks": result.get("humanChecks") or []}
    if not result.get("passed"):
        raise AppError("；".join(item.get("fail", "校验未通过") for item in result.get("failed", [])) or "当前状态不满足动作提交条件",
                       code="SCENARIO_ACTION_REJECTED", status_code=409, details={"preconditionChecks": checks})
    session.info["scenario_capture"] = capture
    session.info["scenario_relation"] = lambda link, source, target, op: relations.append(relation_capture(link, source, target, op))
    external = bool(action.get("sysId") or (action.get("simulation") or {}).get("outcomes"))
    modeled = action.get("simulation") and simulation_choice(action["simulation"], step.get("outcome"))
    if step.get("outcome") and not modeled:
        raise AppError("所选情景未在当前发布的动作合同中定义", code="SCENARIO_OUTCOME_INVALID", status_code=422)
    if action["writeback"]["edits"] and (not modeled or modeled == "success"):
        await action_edits.business_edits(session, user, run, action, apply=True)
    outcome = await project_outcome(session, user, action, run, step) if external else None
    await session.flush()
    return {"objectType": kind, "objectId": code, "actionVersion": version, "status": "simulated",
            "evidenceKind": "contract_predicted" if external else "state_verified", "outcome": outcome,
            "humanChecks": checks["humanChecks"], "preconditionChecks": checks,
            "declaredEffects": await action_edits.declared_writeback(session, action) if external else []}


def simulation_choice(contract, name):
    if name:
        return next((item["result"] for item in contract.get("outcomes", []) if item["name"] == name), None)
    return "success" if contract.get("outcomes") else None


async def show_changes(session, user, entries, evidence):
    changes = []
    for obj, pk, operation, before, after in entries:
        obj_code = obj.code
        available = await authorized_fields(session, user, obj_code, [{"api": prop.api_name, "name": prop.display_name}
            for prop in obj.properties if not prop.is_sensitive and prop.visibility != "hidden" and not prop.transform])
        pk_property = primary_property(obj)
        if pk_property is None or pk_property.api_name not in available:
            continue
        if after is not None and await read_subject(session, user, obj_code, pk) is None:
            raise Forbidden("推演结果对象超出当前行级权限")
        fields = [{"field": key, "name": prop["name"], "before": (before or {}).get(key), "after": (after or {}).get(key)}
                  for key, prop in available.items() if changed_value((before or {}).get(key), (after or {}).get(key))]
        if fields or operation in ("create", "delete"):
            changes.append({"objectType": obj_code, "objectName": obj.display_name, "objectId": pk,
                "operation": operation, "fields": fields, "evidenceKind": evidence})
    return changes


def changed_value(before, after):
    return before != after or type(before) is not type(after)


def merge_changes(changes):
    merged = {}
    for change in changes:
        key = change["objectType"], change["objectId"]
        if key not in merged:
            merged[key] = {**change, "fields": {field["field"]: dict(field) for field in change["fields"]},
                           "created": change["operation"] == "create"}
            continue
        current = merged[key]
        if change["evidenceKind"] == "contract_predicted":
            current["evidenceKind"] = "contract_predicted"
        current["operation"] = "delete" if change["operation"] == "delete" else "create" if current["created"] else "modify"
        for field in change["fields"]:
            old = current["fields"].setdefault(field["field"], dict(field))
            old["after"] = field["after"]
    result = []
    for current in merged.values():
        if current.pop("created") and current["operation"] == "delete":
            continue
        current["fields"] = [field for field in current["fields"].values() if changed_value(field["before"], field["after"])]
        if current["fields"] or current["operation"] in ("create", "delete"):
            result.append(current)
    return result


def merge_relations(changes):
    merged = {}
    for change in changes:
        key = (change["relationId"], change["fromObjectId"], change["toObjectId"])
        prior = merged.get(key)
        if prior and prior["operation"] != change["operation"]:
            del merged[key]
        else:
            merged[key] = {**change, "evidenceKind": (
                "contract_predicted" if (prior or {}).get("evidenceKind") == "contract_predicted"
                else change["evidenceKind"])}
    return list(merged.values())


def compare_truth(before, after, predicted_subjects, *, include_unchanged=False):
    result = []
    predicted_types = {kind for kind, _ in predicted_subjects}
    for code, kind, pk in sorted(before.keys() | after.keys()):
        key = code, kind, pk
        observed = after.get(key) or before[key]
        base = before.get(key, {}).get("value", "unknown")
        value = after.get(key, {}).get("value", "unknown")
        dependencies = set(before.get(key, {}).get("dependencies", ())) | set(observed.get("dependencies", ()))
        predicted = (kind, pk) in predicted_subjects or bool(dependencies & predicted_types)
        impact = ("unknown" if base not in ("false", "true") or value not in ("false", "true")
                  else "triggered" if (base, value) == ("false", "true")
                  else "resolved" if (base, value) == ("true", "false") else "unchanged")
        if include_unchanged or impact != "unchanged" or value in ("unknown", "conflict"):
            result.append({"id": code, "name": observed["name"], "objectType": kind, "objectId": pk,
                           "before": base, "after": value, "impactKind": impact,
                           **({"message": observed["message"]} if observed.get("message") else {}),
                           **({"output": observed["output"]} if "output" in observed else {}),
                           "evidenceKind": "contract_predicted" if predicted else "state_verified"})
    return result


def numeric_delta(before, after):
    try:
        if before is None or after is None:
            return None
        value = Decimal(after) - Decimal(before)
        return str(value) if value.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


async def calculate(session, user, steps, *, baseline_only=False, include_unchanged=False, require_release=True):
    check_func(user, "object-search", "view")
    async with snapshot(session, user) as tx:
        result, _ = await _calculate(tx, user, steps, baseline_only=baseline_only, include_unchanged=include_unchanged,
                                     require_release=require_release)
        return result


class Baseline(NamedTuple):
    objects: dict
    metric_definitions: list
    metrics: dict
    rules: dict
    conditions: dict
    relations: list
    coverage_issues: list[str]


async def observed_dependents(session, user, kinds):
    if not kinds or user.func.get("rules") not in ("view", "manage"):
        return set(), []
    # shortcut: use actor-visible observed dependency roots; enumerate authored scopes when they exist.
    limit = 64
    roots = (await session.execute(select(ConditionObservation.object_code, ConditionObservation.object_id)
             .where(ConditionObservation.actor == user.id,
                    ConditionObservation.purpose == session.info.get("data_purpose"),
                    ConditionObservation.invalidated_at.is_(None),
                    cast(ConditionObservation.result.op("->")(literal_column("'globalDependencyObjectTypes'")), JSONB)
                    .has_any(array(sorted(kinds))))
             .distinct().order_by(ConditionObservation.object_code, ConditionObservation.object_id)
             .limit(limit + 1))).all()
    issues = ["超过本次可复验的已知依赖对象范围，影响仅覆盖已核验对象"] if len(roots) > limit else []
    return {tuple(row) for row in roots[:limit]}, issues


async def collect_baseline(session, user, coverage, *, include_dependents=True):
    dependent, issues = (await observed_dependents(session, user, coverage.kinds)
                         if include_dependents else (set(), []))
    objects = {}
    for key in sorted(coverage.subjects | coverage.linked_subjects | dependent):
        try:
            async with session.begin_nested():
                value = await read_subject(session, user, *key)
            if key in coverage.subjects or value is not None:
                objects[key] = value
        except Forbidden:
            continue
        except (AppError, ValueError, DataError):
            if "部分对象的基线未能读取，相关影响未核验。" not in issues:
                issues.append("部分对象的基线未能读取，相关影响未核验。")
            continue
    metric_defs = await relevant_metrics(session, user, coverage.kinds)
    metrics = await metric_values(session, user, metric_defs)
    rules, conditions = await downstream(session, user, {key: value is not None for key, value in objects.items()})
    relations = await relation_probes(session, user, coverage.relations)
    return Baseline(objects, metric_defs, metrics, rules, conditions, relations, issues)


def baseline_digest(release_id, plan, baseline):
    subjects = plan.subjects | plan.linked_subjects
    return digest([release_id,
        {code: action.get("version") if isinstance(action, dict) else action.code for code, action in plan.actions.items()},
        [[*key, values] for key, values in sorted(baseline.objects.items())
         if key in subjects and (values is not None or key in plan.subjects)],
        [(code, src, source, target, total) for code, src, source, dst, target, total in baseline.relations
         if (code, src, source, dst, target) in plan.relations],
        [[*key, value["value"], value["version"]] for facts in (baseline.rules, baseline.conditions)
         for key, value in sorted(facts.items()) if key[1:] in plan.subjects
         and value.get("output", RuleOutput.alert.value) == RuleOutput.alert.value],
        {metric["id"]: (baseline.metrics[metric["id"]]["status"], baseline.metrics[metric["id"]]["value"])
         for metric, _, objects in baseline.metric_definitions if objects & plan.kinds}])


def comparison_truth(left, right):
    def key(row):
        return row["id"], row["objectType"], row["objectId"]

    for category in ("rules", "conditions"):
        meaningful = {key(row) for side in (left, right) for row in side[category]
                      if row["impactKind"] != "unchanged" or row["after"] in ("unknown", "conflict")}
        for side in (left, right):
            side[category] = [row for row in side[category] if key(row) in meaningful]


async def comparison_state(session, user, common, targets, final_subjects, uncertain, predicted):
    objects = {}
    for key in sorted((targets & common.objects.keys()) - uncertain):
        try:
            async with session.begin_nested():
                value = await read_subject(session, user, *key)
        except (AppError, ValueError, DataError):
            continue
        if value is not None or common.objects[key] is None or final_subjects.get(key) is False:
            objects[key] = (value, "contract_predicted" if key in predicted else "state_verified")
    pairs = {(code, src, source, dst, target) for code, src, source, dst, target, count in common.relations
             if type(count) is int and all(common.objects.get(key) is not None and objects.get(key, (None,))[0] is not None
                                           for key in ((src, source), (dst, target)))}
    relations = {(code, src, source, dst, target): (bool(count), "contract_predicted"
                 if (src, source) in predicted or (dst, target) in predicted else "state_verified")
                 for code, src, source, dst, target, count in await relation_probes(session, user, pairs)
                 if type(count) is int}
    return objects, relations


def add_comparison_evidence(left, right):
    object_fields = defaultdict(set)
    created = set()
    relation_keys = set()
    for result in (left, right):
        for item in result["changes"]:
            key = (item["objectType"], item["objectId"])
            object_fields[key].update(field["field"] for field in item["fields"])
            if item["operation"] == "create":
                created.add(key)
        relation_keys.update((item["relationId"], item["fromType"], item["fromObjectId"], item["toType"], item["toObjectId"])
                             for item in result["relations"])
    for result in (left, right):
        objects, relations = result.pop("_comparisonState")
        absent = created | {(item["objectType"], item["objectId"]) for item in result["changes"]
                            if item["operation"] == "delete"}
        result["comparisonEvidence"] = {
            "objects": [{"objectType": kind, "objectId": pk, "exists": value is not None,
                         "values": {field: value[field] for field in sorted(object_fields[kind, pk]) if value is not None and field in value},
                         "evidenceKind": evidence}
                        for (kind, pk), (value, evidence) in objects.items()
                        if (kind, pk) in object_fields and (value is not None or (kind, pk) in absent)],
            "relations": [{"relationId": code, "fromType": src, "fromObjectId": source, "toType": dst,
                           "toObjectId": target, "exists": value, "evidenceKind": evidence}
                          for (code, src, source, dst, target), (value, evidence) in relations.items()
                          if (code, src, source, dst, target) in relation_keys],
        }


async def compare(session, user, left_steps, right_steps=None):
    if right_steps is None:
        return await calculate(session, user, left_steps), None
    check_func(user, "object-search", "view")
    async with snapshot(session, user) as tx:
        async with scratch(tx):
            left_plan = await prepare(tx, user, left_steps)
            right_plan = await prepare(tx, user, right_steps)
            coverage = Footprint({**left_plan.actions, **right_plan.actions}, left_plan.kinds | right_plan.kinds,
                                 left_plan.subjects | right_plan.subjects, left_plan.relations | right_plan.relations,
                                 left_plan.linked_subjects | right_plan.linked_subjects)
            common = await collect_baseline(tx, user, coverage)

        targets = coverage.subjects | coverage.linked_subjects
        left, left_subjects = await _calculate(tx, user, left_steps, baseline_only=False, plan=left_plan, common=common, comparison_targets=targets)
        right, right_subjects = await _calculate(tx, user, right_steps, baseline_only=False, plan=right_plan, common=common, comparison_targets=targets)
        discovered = (left_subjects | right_subjects) - common.objects.keys()
        discovered_relations = {(item["relationId"], item["fromType"], item["fromObjectId"], item["toType"], item["toObjectId"])
                                for result in (left, right) for item in result["relations"]} - coverage.relations
        if discovered or discovered_relations:
            # Function-derived effects can add authorized targets absent from the draft arguments.
            coverage = coverage._replace(subjects=coverage.subjects | discovered,
                                         kinds=coverage.kinds | {kind for kind, _ in discovered},
                                         relations=coverage.relations | discovered_relations)
            async with scratch(tx):
                common = await collect_baseline(tx, user, coverage)
            targets |= discovered
            left, _ = await _calculate(tx, user, left_steps, baseline_only=False, plan=left_plan, common=common, comparison_targets=targets)
            right, _ = await _calculate(tx, user, right_steps, baseline_only=False, plan=right_plan, common=common, comparison_targets=targets)
        comparison_truth(left, right)
        add_comparison_evidence(left, right)
        return left, right


async def _calculate(session, user, steps, *, baseline_only, plan=None, common=None, comparison_targets=None,
                     include_unchanged=False, require_release=True):
    from app.modules.ontology_algebra.scenario_runs import dependencies

    release = await ReleaseRepo(session).latest_metadata()
    if require_release and release is None and any(step.get("enabled", True) for step in steps):
        raise AppError("工作空间未建立已发布的沙盘基线", code="SCENARIO_BASELINE_UNPUBLISHED", status_code=409)
    paired = common is not None
    async with scratch(session):
        if plan is None:
            plan = await prepare(session, user, steps)
        if common is None:
            common = await collect_baseline(session, user, plan, include_dependents=not baseline_only)
        original = {key: value is not None for key, value in common.objects.items()}
        initial_rules, initial_conditions = dict(common.rules), dict(common.conditions)
        baseline = {"releaseVersion": release.ver if release else None,
                    "observedAt": session.info["scenario_snapshot_at"].isoformat(),
                    "fingerprint": baseline_digest(release.id if release else None, plan, common)}
        if baseline_only:
            return {"baseline": baseline}, set()
        records, changes, links = [], [], []
        initial_subjects = set(original)
        required = dependencies(steps)
        finished, uncertain = {}, set()
        predicted_subjects = set()
        for step in steps:
            base = {"id": step["id"], "actionId": step["actionId"], "status": "disabled", "changes": [], "relations": []}
            if not step.get("enabled", True):
                records.append(base)
                continue
            action = plan.actions[step["actionId"]]
            if isinstance(action, dict) and action.get("name"):
                base["actionName"] = action["name"]
            parents = [finished.get(key) for key in required[step["id"]]]
            if any(parent is None or parent["status"] != "simulated"
                   or (parent.get("outcome") or {}).get("result") == "failure" for parent in parents):
                blocked = {**base, "status": "rejected", "message": "依赖步骤未通过推演", "code": "SCENARIO_DEPENDENCY_REJECTED"}
                records.append(blocked)
                finished[step["id"]] = blocked
                continue
            entries, relations, created_identities = [], [], []
            def capture(obj, pk, operation, before, after):
                entries.append((obj, str(pk), operation, before, after))
            session.info["scenario_identity"] = lambda kind, pk, sequence: created_identities.append(
                {"objectType": kind, "objectId": pk, "sequence": sequence})
            session.info["plan_preview_budget"]["deadline"] = monotonic() + 15
            try:
                async with session.begin_nested():
                    target = (action.get("targetKind"), step.get("objectId")) if isinstance(action, dict) else None
                    if target in uncertain or any((parent.get("outcome") or {}).get("result") == "unknown"
                                                  for parent in parents):
                        raise AppError("依赖对象存在未知的合同字段，尚不能推演该步骤", code="SCENARIO_DEPENDENCY_UNKNOWN", status_code=409)
                    outcome = await simulate_step(session, user, action, step, capture, relations)
                    session.info.pop("local_mirror_snapshot", None)
                    session.info.pop("governed_loaded", None)
                    affected = {(obj.code, pk) for obj, pk, *_ in entries}
                    inherited = (target in predicted_subjects or bool(affected & predicted_subjects)
                                 or any(parent.get("evidenceKind") == "contract_predicted" for parent in parents))
                    if inherited:
                        outcome["evidenceKind"] = "contract_predicted"
                    step_changes = await show_changes(session, user, entries, outcome["evidenceKind"])
                    visible_relations = []
                    for relation in relations:
                        try:
                            await enforce(session, user, [identity("relation", relation["relationId"])], "read")
                        except Forbidden:
                            continue
                        visible_relations.append({**relation, "evidenceKind": outcome["evidenceKind"]})
                for change in step_changes:
                    original.setdefault((change["objectType"], change["objectId"]), change["operation"] != "create")
                if outcome["evidenceKind"] == "contract_predicted":
                    predicted_subjects.update(affected)
                    for relation in visible_relations:
                        predicted_subjects.update((relation[endpoint + "Type"], relation[endpoint + "ObjectId"])
                                                  for endpoint in ("from", "to"))
                    if target:
                        predicted_subjects.add(target)
                assumption = outcome.get("outcome") or {}
                undeclared = bool(action.get("sysId") and not affected and not visible_relations and not assumption)
                outcome["effectCoverage"] = "undeclared" if undeclared else "partial" if assumption.get("unknownFields") else "modeled"
                if target and (assumption.get("unknownFields") or undeclared):
                    uncertain.add(target)
                    if target[1] == action_edits.CREATE_PLACEHOLDER_ID:
                        uncertain.update(key for key in affected if key[0] == target[0])
                changes.extend(step_changes)
                links.extend(visible_relations)
                visible_created = {(item["objectType"], item["objectId"]) for item in step_changes if item["operation"] == "create"}
                record = {**base, **outcome, "changes": step_changes, "relations": visible_relations,
                          "generatedIdentities": [item for item in created_identities
                                                  if (item["objectType"], item["objectId"]) in visible_created]}
            except (AppError, ValueError, IntegrityError, DataError) as error:
                message = error.message if isinstance(error, AppError) else str(error) if isinstance(error, ValueError) else "模拟写入违反当前对象数据约束"
                record = {**base, "status": "rejected", "message": message,
                          "code": error.code if isinstance(error, AppError) else "SCENARIO_STEP_INVALID"}
                if isinstance(error, AppError) and isinstance(error.details, dict) and "preconditionChecks" in error.details:
                    record["preconditionChecks"] = error.details["preconditionChecks"]
            except DBAPIError as error:
                if getattr(error.orig, "sqlstate", None) not in {"55P03", "40001", "40P01"}:
                    raise
                record = {**base, "status": "rejected", "code": "SCENARIO_BASELINE_BUSY",
                          "message": "基线数据正由其他事务修改，请按最新基线重新推演。"}
            finally:
                session.info["scenario_capture"] = lambda *args: None
                session.info.pop("scenario_relation", None)
                session.info.pop("scenario_identity", None)
                session.info.pop("local_mirror_snapshot", None)
                session.info.pop("governed_loaded", None)
            finished[step["id"]] = record
            records.append(record)
        final_subjects = dict(original)
        for item in changes:
            final_subjects[(item["objectType"], item["objectId"])] = item["operation"] != "delete"
        for relation in links:
            for endpoint in ("from", "to"):
                pair = (relation[endpoint + "Type"], relation[endpoint + "ObjectId"])
                final_subjects.setdefault(pair, True)
                original.setdefault(pair, True)
        final_rules, final_conditions = await downstream(session, user, final_subjects)
        uncertain_types = {kind for kind, _ in uncertain}
        for observed, initial in ((final_rules, initial_rules), (final_conditions, initial_conditions)):
            for key, value in observed.items():
                dependencies = set(value.get("dependencies", ())) | set(initial.get(key, {}).get("dependencies", ()))
                if key[1:] in uncertain or dependencies & uncertain_types:
                    value["value"] = "unknown"
                    value["message"] = "依赖对象有未确定的合同效果。"
        final_metrics = await metric_values(session, user, common.metric_definitions)
        if paired:
            final_evidence = await comparison_state(session, user, common, comparison_targets,
                                                    final_subjects, uncertain, predicted_subjects)
    async with scratch(session):
        extra_rules, extra_conditions = await downstream(session, user, {key: original[key] for key in original.keys() - initial_subjects})
    initial_rules.update(extra_rules)
    initial_conditions.update(extra_conditions)
    predicted_types = {kind for kind, _ in predicted_subjects}
    metrics = []
    for metric, _, objects in common.metric_definitions:
        before, after = common.metrics[metric["id"]], final_metrics[metric["id"]]
        if objects & uncertain_types:
            after = {"value": None, "status": "unknown", "reason": "指标依赖未确定的合同字段"}
        metrics.append({**metric, "before": before["value"], "after": after["value"],
            "beforeStatus": before["status"], "afterStatus": after["status"],
            "delta": numeric_delta(before["value"], after["value"]),
            "evidenceKind": "contract_predicted" if objects & predicted_types else "state_verified",
            "message": after.get("reason") or before.get("reason")})
    return {"baseline": baseline, "steps": records, "changes": merge_changes(changes), "relations": merge_relations(links),
            "rules": compare_truth(initial_rules, final_rules, predicted_subjects, include_unchanged=paired or include_unchanged),
            "conditions": compare_truth(initial_conditions, final_conditions, predicted_subjects, include_unchanged=paired or include_unchanged),
            "metrics": metrics, **({"coverageIssues": common.coverage_issues} if common.coverage_issues else {}),
            **({"_comparisonState": final_evidence} if paired else {})}, set(original)
