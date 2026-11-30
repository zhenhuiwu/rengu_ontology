"""Port a baseline definition and its assertions; observations belong to the destination."""
import json
from copy import deepcopy

from sqlalchemy import func, select, text

from app.common.auth import check_func
from app.core.errors import AppError
from app.db.dialects import get_adapter
from app.modules.auto_ontology.assistant_contracts import clean_json
from app.modules.delivery.workshop_assets import _expressions
from app.modules.interfaces.models import ObjectInterface
from app.modules.qa.eval.baseline_contracts import BaselineIn
from app.modules.qa.eval.baseline_models import BaselineRevision
from app.modules.qa.eval.contracts import digest
from app.modules.qa.models import QaEvalQuestion
from app.modules.versioning.models import OntologyRelease

PAGES = {"businessBaseline": "qa-tuning"}
KINDS = frozenset(PAGES)


def invalid(message):
    return AppError(message, code="PACKAGE_BASELINE_INVALID", status_code=422)


def clean(target, draft):
    if not isinstance(draft, dict) or set(draft) != {"api", "name", "cases"}:
        raise invalid("验收基线仅接受稳定编号、名称和用例定义")
    clean_json(draft, max_chars=512*1024, max_depth=30)
    spec = BaselineIn(code=draft["api"], name=draft["name"], expected_version=0, cases=draft["cases"])
    return {"api": spec.code, "name": spec.name, "cases": [
        case.model_dump(mode="json", by_alias=True, exclude_unset=True) for case in spec.cases]}


async def inventory(session, user):
    if user.func.get("qa-tuning") not in ("view", "manage"):
        return []
    if not await schema_ready(session):
        return []
    latest = select(BaselineRevision.code, BaselineRevision.definition["name"].as_string()).where(
        BaselineRevision.ontology_id == user.ontology_id).distinct(BaselineRevision.code).order_by(
        BaselineRevision.code, BaselineRevision.version.desc())
    return [{"key": f"businessBaseline/{code}", "id": code, "name": name, "api": code, "target": "businessBaseline"}
            for code, name in await session.execute(latest)]


async def schema_ready(session):
    return bool(await session.scalar(text("SELECT to_regclass('public.qa_baseline_revision') IS NOT NULL")))


async def preflight_problem(session, user, node, option, current):
    if not await schema_ready(session):
        return "目标平台需安装 qa_0109_business_baselines 迁移后保存业务基线"
    code = option.get("targetId") or node["draft"]["api"]
    if not code.strip() or len(code) > 64 or "/" in code:
        return "请填写不超过 64 字且不含斜杠的目标基线编号"
    if option.get("mode") == "reuse" and current and current["draft"].get("reviewIssue"):
        return "目标基线固定的评测题已变化，请核对题目并修订基线，或显式更新目标"
    return None


async def lock(session, user, target, code):
    await get_adapter(session).xact_lock(session, f"qa.business-baseline.{user.ontology_id}.{code}")


async def read(session, user, target, code):
    from app.modules.qa.eval.baselines import revision
    check_func(user, "qa-tuning", "view")
    row = await revision(session, code)
    draft = clean(target, {"api": code, "name": row.definition["name"], "cases": row.definition["cases"]})
    pins = row.definition.get("questionPins", {})
    if pins:
        current = {q.code: digest({"question": q.question, "expect": q.expect}) for q in await session.scalars(
            select(QaEvalQuestion).where(QaEvalQuestion.ontology_id == user.ontology_id, QaEvalQuestion.code.in_(pins)))}
        if current != pins:
            draft["reviewIssue"] = "固定评测题已变化，请在来源空间核对题目并保存新的基线版本"
    return {"target": target, "id": code, "definitionVersion": str(row.version), "draft": draft, "edit": {}}


def object_queries(case):
    if case["kind"] == "crossSource":
        return [case["aggregateQuery"], case["pageQuery"]]
    return [case["query"]] if case["kind"] == "objectSet" else []


def visit(target, draft, identity, version):
    value = clean(target, draft)
    for case in value["cases"]:
        for key, kind in (("objectType", "object"), ("actionId", "action"), ("automationId", "automation"),
                          ("questionId", "evalQuestion"), ("metricId", "metric")):
            if code := case.get(key):
                case[key] = identity(kind, code, True)
                if kind == "metric" and (pinned := case["query"].get("metricVersion")):
                    case["query"]["metricVersion"] = version("metric", code, pinned)
        for query in object_queries(case):
            for _, node in _expressions(query["expression"]):
                if node["kind"] == "base":
                    node["objectType"] = identity("object", node["objectType"], True)
                elif node["kind"] == "traverse":
                    node["relationId"] = identity("relation", node["relationId"], True)
    return value


def local_fields(case):
    """Yield data-dependent values; definition identifiers stay under package remapping."""
    for key in ("expectedTotal", "expectedFields", "reconciliationOwner"):
        if key in case:
            yield key, case, key
    for key in ("expected", "aggregateExpected", "pageExpected"):
        if key in case:
            yield f"{key}.rows", case[key], "rows"
    queries = object_queries(case)
    query = queries[0] if queries else case.get("query", {})
    for key in ("asOf", "at", "filters"):
        if query.get(key) is not None:
            yield f"query.{key}", query, key
    for path, node in _expressions(query.get("expression")):
        for key in ("filters", "kw", "objectIds"):
            if node.get(key):
                yield ".".join(("expression", *path, key)), node, key


def destination_slots(case, index):
    query = case.get("query") or {}
    if query.get("releaseVersion"):
        yield f"{index}.release", query, "releaseVersion", "releases"
    queries = object_queries(case)
    if queries:
        for path, node in _expressions(queries[0]["expression"]):
            if node["kind"] == "interface":
                yield ".".join((str(index), *path, "interface")), node, "interfaceId", "baselineInterfaces"


def portable(target, draft):
    if draft.get("reviewIssue"):
        raise invalid(draft["reviewIssue"])
    value = clean(target, draft)
    slots = []
    for index, case in enumerate(value["cases"]):
        local = {path: holder[key] for path, holder, key in local_fields(case)}
        if local:
            slots.append({"kind": "assetBinding", "key": f"{index}.fixture", "input": "json",
                          "label": case["name"] + " · 目标样例（留空沿用原值）", "source": json.dumps(local, ensure_ascii=False)})
        for slot, holder, key, catalog in destination_slots(case, index):
            label = "目标发布版本" if catalog == "releases" else "目标共享接口"
            slots.append({"kind": "assetBinding", "key": slot, "choicesFrom": catalog, "source": holder[key],
                          "label": f"{case['name']} · {label}（{holder[key]}）"})
    return value, slots


async def binding_choices(session, user):
    if user.func.get("object-types") not in ("view", "manage"):
        return {"baselineInterfaces": []}
    rows = await session.execute(select(ObjectInterface.code, ObjectInterface.name).where(
        ObjectInterface.ontology_id == user.ontology_id).order_by(ObjectInterface.code))
    return {"baselineInterfaces": [{"value": code, "label": name} for code, name in rows]}


async def bind(session, user, node, option, draft):
    target = node["target"]
    value = clean(target, draft)
    _, slots = portable(target, node["draft"])
    choices = option.get("assetBindings") or {}
    if slots != node["requirements"] or set(choices) - {slot["key"] for slot in slots}:
        raise invalid("目标绑定与来源基线声明不一致")
    evidence = deepcopy(choices)
    for index, case in enumerate(value["cases"]):
        slot = f"{index}.fixture"
        if slot in choices:
            fields = {path: (holder, key) for path, holder, key in local_fields(case)}
            overrides = choices[slot]
            if not isinstance(overrides, dict) or set(overrides) != fields.keys():
                raise invalid(f"请保留“{case['name']}”样例中列出的每个字段")
            for path, val in overrides.items():
                holder, key = fields[path]
                holder[key] = val
        for slot, holder, key, catalog in destination_slots(case, index):
            chosen = choices.get(slot)
            if not isinstance(chosen, str) or not chosen:
                raise invalid(f"请为“{case['name']}”选择目标环境的发布版本或共享接口")
            if catalog == "releases":
                check_func(user, "releases", "view")
                marker = await session.scalar(select(OntologyRelease.id).where(
                    OntologyRelease.ontology_id == user.ontology_id, OntologyRelease.ver == chosen))
            else:
                check_func(user, "object-types", "view")
                marker = await session.scalar(select(ObjectInterface.lock_version).where(
                    ObjectInterface.ontology_id == user.ontology_id, ObjectInterface.code == chosen))
            if marker is None:
                raise invalid(f"“{case['name']}”选定的本地资源不存在")
            evidence[slot] = [chosen, marker]
            holder[key] = chosen
        if case["kind"] == "crossSource":
            case["pageQuery"]["expression"] = deepcopy(case["aggregateQuery"]["expression"])
            if "asOf" in case["aggregateQuery"]:
                case["pageQuery"]["asOf"] = case["aggregateQuery"]["asOf"]
    return clean(target, value), evidence


async def install(session, user, target, draft, *, target_id=None):
    from app.modules.qa.eval.baselines import persist_baseline
    check_func(user, "qa-tuning", "manage")
    current = 0
    if target_id is not None:
        current = await session.scalar(select(func.max(BaselineRevision.version)).where(
            BaselineRevision.ontology_id == user.ontology_id, BaselineRevision.code == target_id)) or 0
    body = BaselineIn(code=target_id or draft["api"], expected_version=current, name=draft["name"], cases=draft["cases"])
    return (await persist_baseline(session, user, body))["code"]
