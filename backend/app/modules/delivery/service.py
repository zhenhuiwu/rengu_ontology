"""Delivery always applies validated definition writers, never restores raw ORM snapshots."""

from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from uuid import uuid4

from sqlalchemy import select

from app.common.auth import check_func
from app.core.errors import AppError, NotFound, VersionConflict
from app.db.dialects import get_adapter
from app.modules.auto_ontology.assistant_contracts import PAGES, clean_draft, clean_json
from app.modules.auto_ontology.definition_edit import apply_definition_draft, load_definition_draft
from app.modules.delivery.contracts import dependency_pins, digest, manifest_digest, merge_fields, ordered, portable, references, remap, rename_function_source
from app.modules.delivery.models import DefinitionBranch, PackageInstall
from app.modules.delivery import application_assets as apps


def package_page(target):
    return apps.PAGES[target] if target in apps.ADAPTERS else PAGES[target]


def mapped_target_id(node, option, application):
    if option.get("targetId"):
        return option["targetId"]
    if application and option.get("mode", "new") == "new" and node["draft"].get("api"):
        return node["draft"]["api"]
    return node["id"]


async def package_catalog(session, user):
    return [*await inventory(session, user), *await apps.inventory(session, user)]


async def package_node(session, user, key):
    target, _, code = key.partition("/")
    if target in apps.ADAPTERS:
        check_func(user, package_page(target), "manage")
        return await apps.ADAPTERS[target].read(session, user, target, code)
    return await read_node(session, user, key)


def access(user, write=False):
    from app.common.auth import can_author_ontology

    check_func(user, "releases", "manage" if write else "view")
    if write and not can_author_ontology(user):
        raise AppError("需要当前本体的编辑权限", code="FORBIDDEN", status_code=403)


async def write_locks(session, targets=()):
    from app.modules.static.cr_write import CR_CODE_LOCK
    from app.modules.static.publish import PUBLISH_LOCK

    adapter = get_adapter(session)
    # Page pin/refresh takes the card and edit locks before the shared publication lock.
    for code in sorted({code for target, code in targets if target == "workshop"}):
        await adapter.xact_lock(session, f"qa.page.cards.{code}")
        await adapter.xact_lock(session, f"qa.page.edit.{code}")
    await adapter.xact_lock(session, "functions.definition")
    await adapter.xact_lock(session, "dynamic.rule.code")
    await adapter.xact_lock(session, CR_CODE_LOCK)
    for target, code in sorted(targets):
        kind = {"relation": "link", "dictionary": "dimension"}.get(target, target)
        await adapter.xact_lock(session, f"static.cr.target.{kind}:{code}")
    await adapter.xact_lock(session, PUBLISH_LOCK)


async def inventory(session, user):
    from app.modules.action.models import ActionType
    from app.modules.dynamic.rules_models import Rule
    from app.modules.event.models import EventType
    from app.modules.functions.models import Function
    from app.modules.static.models import DefStatus, Dimension, Knowledge, LinkType, Metric, MetricStatus, ObjectStatus, ObjectType

    specs = {"object": ObjectType, "relation": LinkType, "metric": Metric, "dimension": Dimension,
             "knowledge": Knowledge, "action": ActionType, "event": EventType, "function": Function, "rule": Rule}
    result = []
    for target, model in specs.items():
        if user.func.get(PAGES[target]) not in {"view", "manage"}:
            continue
        label = model.display_name if hasattr(model, "display_name") else model.name
        api = model.api_name if hasattr(model, "api_name") else model.api if target in {"action", "event"} else model.name if target == "function" else model.code
        statement = select(model.code, label, api).where(model.ontology_id == user.ontology_id)
        if target in {"object", "relation", "metric", "dimension"}:
            status = ObjectStatus.published if target == "object" else MetricStatus.published if target == "metric" else DefStatus.published
            statement = statement.where(model.status == status)
        elif target == "function":
            statement = statement.where(model.status == "published")
        elif target == "rule":
            statement = statement.where(model.version.is_not(None))
        elif target in {"action", "event"}:
            statement = statement.where(model.retired_release_id.is_(None))
        rows = (await session.execute(statement.order_by(model.code).limit(1001))).all()
        if len(rows) > 1000:
            raise AppError("单模块超过1000项，请先缩小交付范围", code="DELIVERY_CATALOG_LIMIT", status_code=422)
        result.extend({"key": f"{target}/{code}", "target": target, "id": code, "name": name, "api": value} for code, name, value in rows)
    return result


async def read_node(session, user, key):
    target, separator, code = key.partition("/")
    if not separator or target not in PAGES or not code or len(code) > 64:
        raise AppError("定义标识无效", code="DELIVERY_DEFINITION_INVALID", status_code=422)
    check_func(user, PAGES[target], "manage")
    value = await load_definition_draft(session, user, target, code)
    definition_version = value["edit"].get("version") if target == "function" else None
    if target in {"metric", "event", "action"}:
        from app.modules.action.models import ActionType
        from app.modules.event.models import EventType
        from app.modules.static.models import Metric

        model = {"metric": Metric, "event": EventType, "action": ActionType}[target]
        definition_version = await session.scalar(select(model.version).where(model.ontology_id == user.ontology_id, model.code == code))
    return {"target": target, "id": code, "definitionVersion": str(definition_version) if definition_version is not None else None, **value}


async def get_row(session, user, model, code, lock=False):
    statement = select(model).where(model.ontology_id == user.ontology_id, model.code == code)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(statement)
    if row is None:
        raise NotFound("记录不存在")
    return row


def version(row, expected):
    if row.lock_version != expected:
        raise VersionConflict(details={"lockVersion": row.lock_version})


def branch_public(row):
    return {"id": row.code, "name": row.name, "state": row.state, "lockVersion": row.lock_version,
            "base": row.base, "changes": row.changes, "receipt": row.receipt}


async def create_branch(session, user, name, keys):
    access(user, True)
    base = {key: await read_node(session, user, key) for key in keys}
    row = DefinitionBranch(code=f"BR-{uuid4().hex}", name=name, base=base, changes={},
                           ontology_id=user.ontology_id, created_by=user.id)
    session.add(row)
    await session.flush()
    return branch_public(row)


async def branch_preview(session, user, row, choices):
    access(user, True)
    changes, conflicts = {}, []
    for key, ours in row.changes.items():
        base = row.base[key]
        current = await read_node(session, user, key)
        merged, clash = merge_fields(base["draft"], ours, current["draft"], choices.get(key))
        conflicts.extend({"key": key, **item} for item in clash)
        fields = [field for field in merged if merged[field] != current["draft"].get(field)]
        changes[key] = {"current": current, "draft": merged, "fields": fields}
    data = {"changes": changes, "conflicts": conflicts, "lockVersion": row.lock_version}
    return {**data, "reviewDigest": digest(data)}


async def merge_branch(session, user, row, choices, review_digest):
    if row.state == "merged":
        return branch_public(row)
    from app.modules.qa.eval.quality import check_release_quality, definition_snapshot
    from app.modules.versioning.impact import scan_release_impact
    from app.modules.versioning.precheck import enforce_impact, enforce_quality

    preview, candidate = await checked_branch(session, user, row, choices, review_digest)
    if any(change["fields"] for change in preview["changes"].values()):
        from app.modules.versioning import business_gate
        business = await business_gate.status(session, user, candidate)
        business_gate.enforce(business)
        enforce_quality(await check_release_quality(session, candidate=candidate, required=True))
        before = await definition_snapshot(session)
        receipts = await apply_branch(session, user, preview)
        enforce_impact(await scan_release_impact(session, before, await definition_snapshot(session)))
        if business["enabled"]:
            from app.common.audit import audit
            await audit(session, user, action="release.business-gate.merge", target=row.code,
                        detail={"runId": business["runId"], "reviewDigest": review_digest})
    else:
        receipts = {}
    row.state, row.receipt = "merged", receipts
    await session.flush()
    return branch_public(row)


async def checked_branch(session, user, row, choices, review_digest):
    from app.modules.versioning.repo import ReleaseRepo

    access(user, True)
    if row.state != "open":
        raise AppError("分支已合并，请刷新列表", code="BRANCH_NOT_EDITABLE", status_code=409)
    for key in row.base:
        check_func(user, PAGES[key.partition('/')[0]], "manage")
    await write_locks(session, [(node["target"], node["id"]) for node in row.base.values()])
    preview = await branch_preview(session, user, row, choices)
    if preview["reviewDigest"] != review_digest:
        raise AppError("主线或分支已变化，请重新比较", code="DELIVERY_REVIEW_STALE", status_code=409)
    if preview["conflicts"]:
        raise AppError("请逐项解决冲突", code="BRANCH_CONFLICT", status_code=409, details={"conflicts": preview["conflicts"]})
    head = await ReleaseRepo(session).latest()
    return preview, {"branchId": row.code, "reviewDigest": review_digest, "lockVersion": row.lock_version,
                     "choices": choices, "headId": head.id if head else 0}


async def apply_branch(session, user, preview):
    from app.modules.auto_ontology.definition_edit import replacement_patch

    receipts = {}
    for key, change in preview["changes"].items():
        if not change["fields"]:
            continue
        # Every preceding writer advances the shared release token. Re-read under the publication lock.
        current = await read_node(session, user, key)
        patch = replacement_patch(current["target"], current["draft"], change["draft"])
        receipts[key] = await apply_definition_draft(session, user, current["target"], current["id"], patch, list(patch), current["edit"])
    return receipts


@asynccontextmanager
async def staged_branch(session, user, preview, *, at=None):
    from app.core import clock

    savepoint = await session.begin_nested()
    try:
        with clock.frozen(at) if at is not None else nullcontext():
            await apply_branch(session, user, preview)
        yield
    finally:
        if savepoint.is_active:
            await savepoint.rollback()


async def branch_precheck(session, user, row, body, *, start=False):
    from app.modules.qa.eval.quality import candidates, check_release_quality, definition_snapshot, gate_row, pending_quality, start_gate_run
    from app.modules.qa.models import RunStatus
    from app.modules.versioning.impact import scan_release_impact
    from app.modules.versioning.precheck import precheck_out

    for key in row.base:
        check_func(user, PAGES[key.partition('/')[0]], "manage")
    version(row, body.lock_version)
    # Poll the queued receipt without waiting on the candidate transaction's publishing lock.
    if row.state == "open" and body.review_digest:
        gate = await gate_row(session)
        if gate and gate.enabled:
            active = await candidates(session, candidate={"branchId": row.code, "reviewDigest": body.review_digest},
                                      status=(RunStatus.queued, RunStatus.running), user_id=gate.config.get("userId"))
            for run in active:
                context = run.execution_context or {}
                candidate = context.get("releaseCandidate") or {}
                if (context.get("userId") == gate.config.get("userId") and candidate.get("choices") == body.choices
                        and candidate.get("lockVersion") == body.lock_version and not context.get("selectedOnly")):
                    return precheck_out([], pending_quality(run))
    row = await get_row(session, user, DefinitionBranch, row.code, True)
    version(row, body.lock_version)
    preview, candidate = await checked_branch(session, user, row, body.choices, body.review_digest)
    if not any(change["fields"] for change in preview["changes"].values()):
        return precheck_out([], {"enabled": False, "passed": True, "code": "NO_DEFINITION_CHANGES", "message": "没有定义变更"})
    before = await definition_snapshot(session)
    async with staged_branch(session, user, preview):
        impact = await scan_release_impact(session, before, await definition_snapshot(session))
    quality = await check_release_quality(session, candidate=candidate, required=True)
    if start and not impact and quality["enabled"] and quality.get("status") not in ("queued", "running"):
        quality = pending_quality(await start_gate_run(session, user, candidate=candidate))
    from app.modules.versioning.business_gate import status
    return precheck_out(impact, quality, await status(session, user, candidate))


async def export_package(session, user, name, roots):
    access(user)
    catalog = await package_catalog(session, user)
    by_key = {item["key"]: item for item in catalog}
    aliases = {}
    for item in catalog:
        for alias in {item["id"], item["api"], item["name"]}:
            if alias:
                aliases.setdefault((item["target"], alias), set()).add(item["key"])
    pending, nodes = list(roots), {}
    while pending:
        key = pending.pop(0)
        if key in nodes:
            continue
        if key not in by_key:
            raise NotFound("交付定义不存在或不可见")
        raw = await package_node(session, user, key)
        adapter = apps.ADAPTERS.get(raw["target"])
        draft, requirements = (adapter.portable if adapter else portable)(raw["target"], raw["draft"])
        deps = references(raw["target"], draft, aliases, application=True) - {key}
        nodes[key] = {"target": raw["target"], "id": raw["id"], "draft": draft,
                      "version": raw["definitionVersion"], "dependsOn": sorted(deps), "requirements": requirements}
        pending.extend(sorted(deps - nodes.keys()))
        if len(nodes) + len(set(pending)) > 100:
            raise AppError("单个依赖包最多100个定义，请拆分交付", code="PACKAGE_TOO_LARGE", status_code=422)
    application = any(node["target"] in apps.ADAPTERS for node in nodes.values())
    if application:
        from app.modules.delivery.object_bindings import source_requirement
        for node in nodes.values():
            if node["target"] not in apps.ADAPTERS:
                node["draft"].pop("owner", None)
            if node["target"] == "object":
                node["requirements"] = [await source_requirement(session, user, node)]
            elif node["target"] == "rule":
                for part in ("automation", "aiGoal"):
                    nested = (node["draft"].get("trigger") or {}).get(part)
                    if isinstance(nested, dict) and "enabled" in nested:
                        nested["enabled"] = False
    manifest = {"format": apps.FORMAT if application else "rengu.definition-package.v1", "name": name, "roots": roots, "nodes": nodes}
    for node in nodes.values():
        for pin in dependency_pins(node["target"], node["draft"], application=application):
            candidates = aliases.get((pin["target"], pin["id"]), set())
            if len(candidates) != 1:
                raise AppError("固定版本依赖不存在或有歧义", code="PACKAGE_PIN_UNAVAILABLE", status_code=422, details=pin)
            dependency = nodes.get(next(iter(candidates)))
            if dependency is None or str(dependency["version"]).removeprefix("v") != str(pin["version"]).removeprefix("v"):
                raise AppError("引用了历史固定版本，请先单独迁移该版本后再导出当前定义", code="PACKAGE_PIN_UNAVAILABLE", status_code=422, details=pin)
    ordered(nodes)
    clean_json(manifest, max_chars=8*1024*1024, max_depth=32)
    result = {**manifest, "digest": manifest_digest(manifest) if application else digest(manifest)}
    if application:
        validate_manifest(result)
    return result


def validate_manifest(manifest):
    try:
        clean_json(manifest, max_chars=8*1024*1024, max_depth=32)
    except (ValueError, TypeError, RecursionError) as exc:
        raise AppError("依赖包内容无效、含凭据或超过容量限制", code="PACKAGE_INVALID", status_code=422) from exc
    body = {key: value for key, value in manifest.items() if key != "digest"}
    application = body.get("format") == apps.FORMAT
    valid_digest = manifest.get("digest") == digest(body) or (application and manifest.get("digest") == manifest_digest(body))
    if body.get("format") not in {"rengu.definition-package.v1", apps.FORMAT} or not valid_digest:
        raise AppError("依赖包格式或摘要不匹配", code="PACKAGE_INVALID", status_code=422)
    nodes = body.get("nodes")
    if not isinstance(nodes, dict) or not 1 <= len(nodes) <= 100:
        raise AppError("依赖包须包含1至100个定义", code="PACKAGE_INVALID", status_code=422)
    if not isinstance(body.get("name"), str) or not 1 <= len(body["name"].strip()) <= 120:
        raise AppError("依赖包名称无效", code="PACKAGE_INVALID", status_code=422)
    roots = body.get("roots")
    if application and (not isinstance(roots, list) or not roots or any(not isinstance(key, str) or key not in nodes for key in roots)):
        raise AppError("所选导出项不在依赖包内", code="PACKAGE_INVALID", status_code=422)
    allowed_targets = PAGES.keys() | apps.ADAPTERS.keys() if application else PAGES.keys()
    for key, node in nodes.items():
        target, _, code = key.partition("/")
        if (not isinstance(node, dict) or target not in allowed_targets or not code or len(code) > 64 or "/" in code
                or node.get("target") != target or node.get("id") != code):
            raise AppError("依赖包定义标识无效", code="PACKAGE_INVALID", status_code=422)
        if not isinstance(node.get("dependsOn"), list) or any(not isinstance(dep, str) for dep in node["dependsOn"]) or not isinstance(node.get("requirements"), list) or any(not isinstance(r, dict) for r in node["requirements"]):
            raise AppError("依赖包依赖声明无效", code="PACKAGE_INVALID", status_code=422)
        try:
            adapter = apps.ADAPTERS.get(node["target"])
            (adapter.clean if adapter else clean_draft)(node["target"], node.get("draft"))
        except (ValueError, TypeError) as error:
            from pydantic import ValidationError
            if isinstance(error, ValidationError):
                first = error.errors(include_input=False, include_url=False)[0]
                reason = ".".join(map(str, first["loc"])) + " " + first["msg"]
            else:
                reason = str(error)
            raise AppError(f"{key} 的定义字段无效：{reason}", code="PACKAGE_INVALID", status_code=422) from None
    aliases = {}
    for key, node in nodes.items():
        for alias in (node["id"], node["draft"].get("api"), node["draft"].get("name")):
            if alias:
                aliases.setdefault((node["target"], alias), set()).add(key)
    for key, node in nodes.items():
        if references(node["target"], node["draft"], aliases, application=application) - {key} - set(node["dependsOn"]):
            raise AppError("依赖包缺少定义依赖", code="PACKAGE_DEPENDENCY_MISSING", status_code=422)
        for pin in dependency_pins(node["target"], node["draft"], application=application):
            candidates = aliases.get((pin["target"], pin["id"]), set())
            if len(candidates) != 1 or str(nodes[next(iter(candidates))].get("version")).removeprefix("v") != str(pin["version"]).removeprefix("v"):
                raise AppError("依赖包缺少引用的固定版本", code="PACKAGE_PIN_UNAVAILABLE", status_code=422, details=pin)
    return ordered(nodes)


async def package_binding(session, user, node, option, target_id):
    """Resolve only approved target bindings; never accept definition fields as bindings."""
    from app.common.auth import check_func
    from app.modules.integration.action_effects import external_binding
    from app.modules.integration.models import ExtSystem
    from app.modules.integration.service import is_writeback_target

    binding = option.get("binding") or {}
    if set(binding) - {"config", "remote"}:
        raise AppError("绑定仅允许选择动作接口或远程函数", code="PACKAGE_MAPPING_INVALID", status_code=422)
    result, evidence = {}, {}
    requirements = node.get("requirements") or []
    effects = {effect.get("target") for effect in node["draft"].get("effects", [])
               if effect.get("kind") in {"通知", "Webhook"} and effect.get("target")}
    if effects != {r["effectTarget"] for r in requirements if r.get("effectTarget")}:
        raise AppError("依赖包外部副作用声明不完整", code="PACKAGE_INVALID", status_code=422)
    effect_targets = option.get("effectTargets") or {}
    if set(effect_targets) != effects or any(not isinstance(v, str) for v in effect_targets.values()):
        raise AppError("请为每个外部副作用选择目标系统及通道", code="PACKAGE_MAPPING_INVALID", status_code=422)
    if effects:
        check_func(user, "external-systems", "view")
        for effect in node["draft"].get("effects", []):
            if effect.get("kind") not in {"通知", "Webhook"}:
                continue
            if not effect.get("target"):
                raise AppError("外部副作用缺少源目标", code="PACKAGE_INVALID", status_code=422)
            system, adapter, _ = await external_binding(session, {"id": target_id}, effect_targets[effect["target"]])
            if effect["kind"] == "Webhook" and system.category != "Webhook":
                raise AppError("Webhook 副作用必须选择 Webhook 类别系统", code="PACKAGE_MAPPING_INVALID", status_code=422)
            channel = effect_targets[effect["target"]].split(":", 1)[1]
            evidence[effect["target"]] = {"systemVersion": system.lock_version, "path": adapter.config.effect_paths[channel], "origin": adapter.config.origin}
    config_required = any(r.get("kind") == "externalSystem" and not r.get("effectTarget") for r in requirements)
    remote_required = any(r.get("kind") == "remoteFunction" for r in requirements)
    if set(binding) != ({"config"} if config_required else set()) | ({"remote"} if remote_required else set()):
        raise AppError("请按要求选择目标绑定", code="PACKAGE_MAPPING_INVALID", status_code=422)
    if config_required:
        check_func(user, "external-systems", "view")
        config = binding["config"]
        if not isinstance(config, dict) or set(config) != {"sysId", "httpEndpointId"} or not all(isinstance(v, str) and v for v in config.values()):
            raise AppError("请选择外部系统及动作接口", code="PACKAGE_MAPPING_INVALID", status_code=422)
        system = await session.scalar(select(ExtSystem).where(ExtSystem.ontology_id == user.ontology_id, ExtSystem.code == config["sysId"]))
        matches = [e for e in (system.http_endpoints or []) if e.get("id") == config["httpEndpointId"] and e.get("purpose") == "action"] if system and is_writeback_target(system) else []
        if len(matches) != 1:
            raise AppError("目标系统或动作接口不可用", code="PACKAGE_MAPPING_INVALID", status_code=422)
        endpoint = matches[0]
        evidence["config"] = {"systemVersion": system.lock_version, "endpoint": endpoint}
        result["config"] = {**config, "endpoint": f'{endpoint["method"]} {endpoint["path"]}', "httpMapping": endpoint.get("httpMapping"), "idemKey": ""}
        from app.modules.integration.http_endpoints import require_selected_endpoint

        require_selected_endpoint(system, config["httpEndpointId"], result["config"]["endpoint"], result["config"]["httpMapping"],
                                  {p["api"] for p in node["draft"].get("params", []) if p.get("api")})
    if remote_required:
        from app.modules.functions.remote import resolve

        remote = binding["remote"]
        if not isinstance(remote, dict) or set(remote) != {"targetKey", "revision"} or not all(isinstance(v, str) and v for v in remote.values()):
            raise AppError("请选择远程计算目标和修订", code="PACKAGE_MAPPING_INVALID", status_code=422)
        target = resolve(user.ontology_id, remote)
        requirement = next(r for r in requirements if r.get("kind") == "remoteFunction")
        if target.mode != requirement.get("runtimeMode") or target.input_schema != requirement.get("inputSchema") or target.output_schema != requirement.get("outputSchema"):
            raise AppError("目标计算模式或输入输出合同不一致", code="PACKAGE_MAPPING_INVALID", status_code=422)
        evidence["remote"] = target.binding_digest()
        result["remote"] = remote
    return result, effect_targets, digest(evidence)


async def prepared_draft(session, user, node, option, target_id, draft, application):
    """Resolve environment bindings identically at review and at the transactional write."""
    adapter = apps.ADAPTERS.get(node["target"])
    if adapter:
        bound, evidence = await adapter.bind(session, user, node, option, deepcopy(draft))
        return bound, digest(evidence), None
    value = deepcopy(draft)
    bound, effects, binding_digest = await package_binding(session, user, node, option, target_id)
    if not bound and not effects:
        binding_digest = None
    value.update(bound)
    for effect in value.get("effects", []):
        if effect.get("kind") in {"通知", "Webhook"} and effect.get("target") in effects:
            effect["target"] = effects[effect["target"]]
    source_binding = None
    if application and node["target"] == "object":
        from app.modules.delivery.object_bindings import review_binding
        source_binding, evidence = await review_binding(session, user, node, option)
        binding_digest = digest(evidence)
        for prop in value.get("properties", []):
            if prop["api"] in source_binding.get("columns", {}):
                prop["source"] = source_binding["columns"][prop["api"]]
    return value, binding_digest, source_binding


async def preflight(session, user, manifest, mapping):
    access(user, True)
    order = validate_manifest(manifest)
    try:
        clean_json(mapping, max_chars=2*1024*1024, max_depth=24)
    except (ValueError, TypeError):
        raise AppError("依赖包映射格式无效", code="PACKAGE_MAPPING_INVALID", status_code=422) from None
    if set(mapping) - set(order) or any(
        not isinstance(option, dict)
        or set(option) - {"mode", "targetId", "newName", "binding", "effectTargets", "assetBindings", "objectBinding"}
        or any(field in option and option[field] is not None and not isinstance(option[field], str) for field in ("mode", "targetId", "newName"))
        or ("binding" in option and not isinstance(option["binding"], dict))
        or ("effectTargets" in option and not isinstance(option["effectTargets"], dict))
        or any(field in option and not isinstance(option[field], dict) for field in ("assetBindings", "objectBinding"))
        for option in mapping.values()
    ):
        raise AppError("依赖包映射格式无效", code="PACKAGE_MAPPING_INVALID", status_code=422)
    application = manifest.get("format") == apps.FORMAT
    available = {item["key"]: item for item in await (package_catalog(session, user) if application else inventory(session, user))}
    rows, blocked, seen_ids, seen_names = [], False, {}, set()
    for key in order:
        node, option = manifest["nodes"][key], mapping.get(key, {})
        check_func(user, package_page(node["target"]), "manage")
        mode = option.get("mode", "new")
        if mode not in {"new", "reuse", "update"}:
            raise AppError("请选择新建、复用或更新", code="PACKAGE_MAPPING_INVALID", status_code=422)
        target_id = mapped_target_id(node, option, application)
        target_key = f"{node['target']}/{target_id}"
        generated = mode == "new" and application and (
            node["target"] in {"workshop", "collection", "condition", "evalQuestion", "function", "rule", "knowledge"}
        )
        current = await package_node(session, user, target_key) if not generated and target_key in available else None
        problem = None
        if mode == "new" and current:
            problem = "目标编号已存在，请显式复用或更新"
        elif (application and mode == "new" and not generated and
              any(item["target"] == node["target"] and item["api"] == target_id for item in available.values())):
            problem = "目标 API 名已存在，请显式复用或更新"
        elif mode != "new" and current is None:
            problem = "映射的目标定义不存在"
        if node["target"] == "function" and mode == "new":
            function_name = option.get("newName") or node["draft"].get("name")
            if any(item["target"] == "function" and item["api"] == function_name for item in available.values()):
                problem = "目标函数名已存在，请重命名或选择复用"
            if function_name in seen_names:
                problem = "包内函数名重复，请分别命名"
            seen_names.add(function_name)
        if target_key in seen_ids and (mode != "reuse" or seen_ids[target_key] != "reuse"):
            problem = "包内目标编号重复写入或与复用冲突，请分别映射"
        seen_ids[target_key] = mode
        if node["target"] == "object" and mode != "reuse":
            from app.modules.static.release_readiness import object_structure

            properties = {prop["api"]: prop for prop in node["draft"].get("properties", []) if isinstance(prop, dict) and "api" in prop}
            severity, note = object_structure(node["draft"], properties)
            if severity == "阻断":
                problem = problem or note
        binding_digest = None
        adapter = apps.ADAPTERS.get(node["target"])
        if adapter and hasattr(adapter, "preflight_problem"):
            problem = problem or await adapter.preflight_problem(session, user, node, option, current)
        try:
            if application and mode == "reuse" and node["target"] == "object" and current:
                from app.modules.delivery.object_bindings import review_reuse, stamp
                problem = problem or await review_reuse(session, user, node, target_id)
                binding_digest = await stamp(session, user, target_id)
            elif mode != "reuse":
                _, binding_digest, _ = await prepared_draft(session, user, node, option, target_id, node["draft"], application)
        except (AppError, ValueError, TypeError) as error:
            problem = problem or getattr(error, "message", str(error))
        blocked = blocked or bool(problem)
        rows.append({"key": key, "mode": mode, "targetId": target_id, "current": current,
                     "incoming": node["draft"], "requirements": node.get("requirements", []), "problem": problem,
                     "bindingDigest": binding_digest})
    data = {"rows": rows, "blocked": blocked, "manifestDigest": manifest["digest"], "mapping": mapping}
    return {**data, "reviewDigest": digest(data)}


async def create_install(session, user, manifest, mapping, review_digest):
    preview = await preflight(session, user, manifest, mapping)
    if preview["reviewDigest"] != review_digest or preview["blocked"]:
        raise AppError("预检未通过或目标已变化", code="PACKAGE_PREFLIGHT_REQUIRED", status_code=409, details=preview)
    approved = deepcopy(mapping)
    for item in preview["rows"]:
        if item["bindingDigest"]:
            approved.setdefault(item["key"], {})["bindingDigest"] = item["bindingDigest"]
        if item["current"]:
            approved.setdefault(item["key"], {})["baseDigest"] = digest(item["current"]["draft"])
            if item["current"].get("definitionVersion") is not None:
                approved[item["key"]]["baseVersion"] = item["current"]["definitionVersion"]
    row = PackageInstall(code=f"PKG-{uuid4().hex}", ontology_id=user.ontology_id, created_by=user.id,
                         name=manifest["name"], manifest=manifest, mapping=approved, receipts={})
    session.add(row)
    await session.flush()
    return install_public(row)


def install_public(row):
    return {"id": row.code, "name": row.name, "state": row.state, "lockVersion": row.lock_version,
            "receipts": row.receipts, "error": row.error}


def install_revision_public(row):
    mapping = {key: {field: value for field, value in option.items()
                    if field in {"mode", "targetId", "newName", "binding", "effectTargets", "assetBindings", "objectBinding"}}
               for key, option in row.mapping.items()}
    for key, receipt in row.receipts.items():
        mapping[key] = {"mode": "reuse", "targetId": receipt["targetId"]}
    return {**install_public(row), "manifest": row.manifest, "mapping": mapping}


async def verify_install_receipts(session, user, row, *, allow_unverified=False):
    unverified = []
    for key, receipt in row.receipts.items():
        target_id = receipt.get("targetId")
        if not target_id or key not in row.manifest["nodes"]:
            raise AppError("已保存步骤缺少完整目标回执", code="PACKAGE_RECEIPT_UNVERIFIABLE", status_code=409)
        node = row.manifest["nodes"][key]
        try:
            current = await package_node(session, user, f"{node['target']}/{target_id}")
        except NotFound:
            raise AppError("已保存目标已不存在，请先核对原成果", code="PACKAGE_COMPLETED_TARGET_CHANGED", status_code=409,
                           details={"key": key, "targetId": target_id}) from None
        version = receipt.get("definitionVersion") or row.mapping.get(key, {}).get("dependencyBaselineVersion")
        baseline = receipt.get("definitionDigest") or row.mapping.get(key, {}).get("dependencyBaselineDigest")
        if baseline is None and version is None and receipt.get("ver") and node["target"] in {
            "object", "relation", "dimension", "dictionary", "knowledge", "rule"
        }:
            from app.common.context import ViewContext
            from app.modules.auto_ontology.definition_edit import read_definition
            from app.modules.versioning.repo import ReleaseRepo

            release = await ReleaseRepo(session).by_ver(receipt["ver"])
            if release and release.ontology_id == user.ontology_id:
                try:
                    historical = await read_definition(session, user, node["target"], target_id, ctx=ViewContext(ver=receipt["ver"]))
                    baseline = digest(historical)
                except NotFound:
                    pass
        if baseline is None and version is None:
            if allow_unverified:
                unverified.append({"key": key, "targetId": target_id, "receipt": deepcopy(receipt),
                                   "current": current["draft"], "currentVersion": current["definitionVersion"],
                                   "currentDigest": digest(current["draft"])})
                continue
            raise AppError("旧已保存步骤缺少版本及摘要证明，请在修订映射中核对并确认后续依赖基线",
                           code="PACKAGE_RECEIPT_UNVERIFIABLE", status_code=409, details={"key": key, "targetId": target_id})
        if ((version is not None and current["definitionVersion"] != version)
                or (baseline is not None and digest(current["draft"]) != baseline)):
            raise AppError("已保存目标已变化，不能作为原依赖继续使用，请先核对原成果",
                           code="PACKAGE_COMPLETED_TARGET_CHANGED", status_code=409, details={"key": key, "targetId": target_id})
        if receipt.get("dataBindingDigest"):
            from app.modules.delivery.object_bindings import stamp
            if await stamp(session, user, target_id) != receipt["dataBindingDigest"]:
                raise AppError("已保存对象的目标读取绑定发生变化，请核对后续依赖", code="PACKAGE_COMPLETED_TARGET_CHANGED",
                               status_code=409, details={"key": key, "targetId": target_id})
    return unverified


async def install_revision_preview(session, user, row, mapping):
    if row.state not in {"pending", "failed"}:
        raise AppError("仅未完成迁移可以修订映射", code="PACKAGE_NOT_EDITABLE", status_code=409)
    approved = deepcopy(mapping)
    completed = install_revision_public(row)["mapping"]
    for key in row.receipts:
        if key in approved and approved[key] != completed[key]:
            raise AppError("已保存步骤的目标映射不可修改", code="PACKAGE_COMPLETED_MAPPING_LOCKED", status_code=409,
                           details={"key": key})
        approved[key] = completed[key]
    await write_locks(session, [(row.manifest["nodes"][key]["target"], receipt["targetId"])
                                for key, receipt in row.receipts.items()])
    unverified = await verify_install_receipts(session, user, row, allow_unverified=True)
    preview = await preflight(session, user, row.manifest, approved)
    data = {key: value for key, value in preview.items() if key != "reviewDigest"}
    data.update(installId=row.code, lockVersion=row.lock_version, receiptsDigest=digest(row.receipts), unverifiedReceipts=unverified)
    for item in data["rows"]:
        item["completed"] = item["key"] in row.receipts
    return {**data, "reviewDigest": digest(data)}


async def revise_install_mapping(session, user, row, mapping, review_digest, reviewed_completed_keys=()):
    preview = await install_revision_preview(session, user, row, mapping)
    if preview["blocked"] or preview["reviewDigest"] != review_digest:
        raise AppError("重新预检未通过或目标已变化", code="PACKAGE_PREFLIGHT_REQUIRED", status_code=409, details=preview)
    if set(reviewed_completed_keys) != {item["key"] for item in preview["unverifiedReceipts"]}:
        raise AppError("请审阅并明确确认旧已保存步骤的当前依赖基线", code="PACKAGE_COMPLETED_BASELINE_REVIEW_REQUIRED", status_code=409)
    approved = deepcopy(row.mapping)
    for item in preview["unverifiedReceipts"]:
        approved.setdefault(item["key"], {})["dependencyBaselineDigest"] = item["currentDigest"]
        if item["currentVersion"] is not None:
            approved[item["key"]]["dependencyBaselineVersion"] = item["currentVersion"]
    for item in preview["rows"]:
        key = item["key"]
        if key in row.receipts:
            continue
        option = deepcopy(mapping.get(key, {}))
        if item["bindingDigest"]:
            option["bindingDigest"] = item["bindingDigest"]
        if item["current"]:
            option["baseDigest"] = digest(item["current"]["draft"])
            if item["current"].get("definitionVersion") is not None:
                option["baseVersion"] = item["current"]["definitionVersion"]
        approved[key] = option
    row.mapping, row.state, row.error = approved, "pending", None
    await session.flush()
    return install_public(row)


async def advance_install(session, user, row):
    """One atomic step per request; committed receipts make retries and restarts resumable."""
    access(user, True)
    if row.state == "complete":
        return install_public(row)
    order = validate_manifest(row.manifest)
    key = next((key for key in order if key not in row.receipts), None)
    from app.modules.delivery.mirror_wait import mirror_keys, wait_for_mirrors

    receipts = deepcopy(row.receipts)
    try:
        waiting, ready = await wait_for_mirrors(session, user, row, key)
        if waiting:
            row.state, row.error = "pending", None
            await session.flush()
            return {**install_public(row), "waitingFor": waiting}
        if key is None and not ready:
            row.state, row.error = "complete", None
            await session.flush()
            return install_public(row)
        async with session.begin_nested():
            targets = [(row.manifest["nodes"][saved]["target"], receipt["targetId"]) for saved, receipt in receipts.items()]
            if key is not None:
                node, option = row.manifest["nodes"][key], row.mapping.get(key, {})
                targets.append((node["target"], mapped_target_id(node, option, row.manifest.get("format") == apps.FORMAT)))
            await write_locks(session, targets)
            for target, code in sorted(set(targets)):
                adapter = apps.ADAPTERS.get(target)
                if adapter and hasattr(adapter, "lock"):
                    await adapter.lock(session, user, target, code)
            await verify_install_receipts(session, user, row)
            if key is None:
                # A mirror can take several requests. Recheck every saved definition under the same
                # locks used by normal advancement before committing the final readiness evidence.
                for saved, proof in ready.items():
                    receipts[saved]["mirrorReady"] = proof
                row.state, row.receipts, row.error = "complete", receipts, None
                await session.flush()
                return install_public(row)
            substitutions, versions = {}, {}
            for previous, receipt in receipts.items():
                old = row.manifest["nodes"][previous]
                definition_version = receipt.get("definitionVersion") or row.mapping.get(previous, {}).get("dependencyBaselineVersion")
                substitutions[(old["target"], old["id"])] = receipt["targetId"]
                if definition_version:
                    versions[(old["target"], old["id"])] = definition_version
                if old["draft"].get("api"):
                    substitutions[(old["target"], old["draft"]["api"])] = receipt.get("api") or receipt["targetId"]
                    if definition_version:
                        versions[(old["target"], old["draft"]["api"])] = definition_version
                if old["draft"].get("name"):
                    substitutions[(old["target"], old["draft"]["name"])] = receipt["targetId"]
                    if definition_version:
                        versions[(old["target"], old["draft"]["name"])] = definition_version
                if old["target"] == "function":
                    substitutions[("function", old["draft"]["name"])] = receipt.get("name") or old["draft"]["name"]
            application = row.manifest.get("format") == apps.FORMAT
            if node["target"] in apps.ADAPTERS:
                for previous, receipt in receipts.items():
                    old = row.manifest["nodes"][previous]
                    substitutions[(old["target"], old["id"])] = receipt["targetId"]
            draft = remap(node["draft"], substitutions, node["target"], version_mapping=versions, application=application)
            if node["target"] == "action" and not draft.get("owner"):
                draft.pop("owner", None)
            target_id = mapped_target_id(node, option, application)
            mode = option.get("mode", "new")
            source_binding = None
            if mode != "reuse":
                draft, binding_digest, source_binding = await prepared_draft(session, user, node, option, target_id, draft, application)
                if binding_digest is not None and binding_digest != option.get("bindingDigest"):
                    raise AppError("目标绑定已变化，请重新预检", code="PACKAGE_TARGET_CHANGED", status_code=409)
            adapter = apps.ADAPTERS.get(node["target"])
            if node["target"] == "workshop" and option.get("newName") and mode != "reuse":
                draft["name"] = option["newName"].strip()
            if mode in {"reuse", "update"}:
                current = await package_node(session, user, f"{node['target']}/{target_id}")
                expected = option.get("baseDigest")
                if not expected or digest(current["draft"]) != expected or ("baseVersion" in option and option["baseVersion"] != current["definitionVersion"]):
                    raise AppError("复用或更新目标已变化，请重新预检", code="PACKAGE_TARGET_CHANGED", status_code=409)
                if mode == "update":
                    if node["target"] != "function" and "api" in draft:
                        draft["api"] = current["draft"].get("api", draft["api"])
                    if node["target"] == "function":
                        if draft.get("runtimeMode", "local") == "local":
                            draft["code"] = rename_function_source(draft["code"], draft["name"], current["draft"]["name"])
                        draft["name"] = current["draft"]["name"]
                    fields = [field for field in draft if draft[field] != current["draft"].get(field)]
                    from app.modules.auto_ontology.definition_edit import replacement_patch

                    if adapter:
                        if draft != current["draft"]:
                            await adapter.install(session, user, node["target"], draft, target_id=target_id)
                        result = {}
                    else:
                        patch = replacement_patch(node["target"], current["draft"], draft)
                        result = await apply_definition_draft(session, user, node["target"], target_id, patch, list(patch), current["edit"]) if fields else {}
                else:
                    result = {}
                result = {**result, "targetId": target_id, "api": current["draft"].get("api"), "name": current["draft"].get("name")}
            else:
                if "api" in draft:
                    draft["api"] = target_id
                if node["target"] == "function" and option.get("newName"):
                    if draft.get("runtimeMode", "local") == "local":
                        draft["code"] = rename_function_source(draft["code"], draft["name"], option["newName"])
                    draft["name"] = option["newName"]
                if adapter:
                    result = {"targetId": await adapter.install(session, user, node["target"], draft)}
                else:
                    result = await apply_definition_draft(session, user, node["target"], None, draft, list(draft))
                result = {**result, "targetId": result.get("targetId") or result.get("id"), "api": draft.get("api"), "name": draft.get("name")}
                if not result["targetId"]:
                    raise AppError("保存未返回定义标识", code="PACKAGE_RECEIPT_MISSING", status_code=409)
            if source_binding:
                from app.modules.delivery.object_bindings import apply_binding
                result["dataBinding"] = await apply_binding(session, user, result["targetId"], source_binding)
            if application and node["target"] == "object":
                from app.modules.delivery.object_bindings import stamp, reused_binding_status
                result["dataBindingDigest"] = await stamp(session, user, result["targetId"])
                if mode == "reuse" and result["dataBindingDigest"] != option.get("bindingDigest"):
                    raise AppError("目标读取绑定已变化，请重新预检", code="PACKAGE_TARGET_CHANGED", status_code=409)
                if mode == "reuse":
                    result["dataBinding"] = await reused_binding_status(session, user, result["targetId"], start=True)
            saved = await package_node(session, user, f"{node['target']}/{result['targetId']}")
            result["definitionVersion"] = saved["definitionVersion"]
            result["definitionDigest"] = digest(saved["draft"])
            result["name"] = saved["draft"].get("name") or result.get("name")
            receipts[key] = result
    except (AppError, ValueError, TypeError) as error:
        row.state = "failed"
        row.error = {"key": key or (getattr(error, "details", None) or {}).get("key"), "code": getattr(error, "code", "PACKAGE_STEP_INVALID"),
                     "message": getattr(error, "message", "定义未通过字段合同，请修正映射并重新预检"),
                     "details": getattr(error, "details", None)}
        await session.flush()
        return install_public(row)
    row.receipts, row.error = receipts, None
    row.state = "complete" if len(receipts) == len(order) and not mirror_keys(row.manifest, receipts) else "pending"
    await session.flush()
    return install_public(row)
