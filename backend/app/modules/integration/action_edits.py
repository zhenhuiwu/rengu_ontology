"""Bounded business-property assignments; ontology definitions still go through CRs."""

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    Integer,
    Numeric,
    String,
    delete,
    insert,
    literal,
    select,
    update,
)
from sqlalchemy.sql.visitors import replacement_traverse

from app.common.auth import check_func, row_filter
from app.common.object_identity import identity_rows, row_identity_column, row_source, source_columns
from app.common.ontology import require_ontology_id
from app.common.row_filter import is_deny_all, to_sql
from app.common.sql_guard import governed_tables
from app.core import clock
from app.core.errors import AppError, Forbidden
from app.modules.action.checker import structured_params
from app.modules.action.models import ActionType, TypeStatus
from app.modules.action.sections import action_def
from app.modules.functions.invocations import action_invocations
from app.modules.static.repo import StaticRepo

def unavailable(message):
    return AppError(message, code="ACTION_EDITS_UNAVAILABLE", status_code=503)


def is_user_editable_mirror(obj, governed) -> bool:
    from app.modules.data.mirror_overlay import is_editable_mirror_object

    return bool(governed.storage_kind == "mirror" and is_editable_mirror_object(obj))


def writable_columns(obj, governed, *, allow_user_edit_mirror: bool = False):
    if governed.write_columns is not None:
        return governed.write_columns
    if allow_user_edit_mirror and is_user_editable_mirror(obj, governed):
        from app.modules.data.mirror_overlay import mirror_writable_columns

        return mirror_writable_columns(obj)
    if governed.source_sql or governed.storage_kind != "local":
        return frozenset()
    protected = {"id", "code", "ontology_id", "created_by", "created_at", "updated_at", "lock_version"}
    mapped = {column.name for column in governed.columns.values() if getattr(column, "name", None)} - protected
    return frozenset(
        prop.backing_column or prop.source_column
        for prop in obj.properties
        if not (prop.is_pk or prop.api_name == obj.pk_property or prop.is_sensitive or prop.transform)
        and prop.visibility != "hidden"
        and (prop.backing_column or prop.source_column) in mapped
    )


async def execution_definition(session, run):
    action = await session.scalar(
        select(ActionType)
        .where(ActionType.code == run.action_type_code)
        .with_for_update(of=ActionType)
        .execution_options(populate_existing=True)
    )
    if action is not None and run.type_version and action.version != run.type_version:
        raise AppError(
            f"执行记录绑定动作版本 {run.type_version}，当前已发布版本为 {action.version}；请按当前版本重新暂存并确认，旧记录不能替换定义执行",
            code="ACTION_DEFINITION_VERSION_MISMATCH", status_code=409,
            details={"actionId": run.action_type_code, "expectedVersion": run.type_version, "currentVersion": action.version, "field": "typeVersion"},
        )
    if (
        action is None
        or action.retired_release_id is not None
        or action.status not in (TypeStatus.published, TypeStatus.changing)
        or not run.type_version
        or action.version != run.type_version
    ):
        raise AppError(
            "执行时的已发布动作定义版本不可用，不能替换为当前定义",
            code="ACTION_DEFINITION_VERSION_UNAVAILABLE",
            status_code=503,
        )
    value = action_def(action)
    for row, param in zip(value["params"], action.params, strict=True):
        row["_ast"] = param.rule_expr
    for row, cond in zip(value["conds"], action.conds, strict=True):
        row["_ast"] = cond.expr_ast
    if value.get("sysId") != run.sys_code:
        raise unavailable("动作系统绑定已改变，不能执行旧记录")
    if not run.sys_code and not value["writeback"]["edits"] and not value["writeback"]["effects"]:
        raise unavailable("动作没有可执行的业务属性编辑或事件定义")
    return value


def column_value(column, value):
    """Validate a JSON scalar against the actual column, without coercing booleans/numbers."""
    if value is None:
        if not column.nullable:
            raise unavailable("属性不允许空值")
        return None
    type_ = column.type
    if isinstance(type_, Enum):
        members = list(type_.enum_class)
        matches = [m for m in members if value in (m.name, m.value)]
        if len(matches) == 1:
            return matches[0]
    elif isinstance(type_, Boolean):
        if type(value) is bool:
            return value
    elif isinstance(type_, Integer):
        if type(value) is int and -(2**31) <= value < 2**31:
            return value
    elif isinstance(type_, Numeric):
        if type(value) in (int, float):
            try:
                number = Decimal(str(value))
                if (
                    number.is_finite()
                    and number == number.quantize(Decimal(1).scaleb(-type_.scale))
                    and abs(number) < Decimal(10) ** (type_.precision - type_.scale)
                ):
                    return number
            except InvalidOperation:
                pass
    elif isinstance(type_, DateTime):
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
                if not type_.timezone or parsed.tzinfo is not None:
                    return parsed
            except ValueError:
                pass
    elif isinstance(type_, Date):
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
    elif isinstance(type_, String) and isinstance(value, str):
        if (not type_.length or len(value) <= type_.length) and not any(ord(c) < 32 for c in value):
            return value
    raise unavailable("属性值不符合实际数据库列的类型、枚举或长度")


def mapping_json(value):
    try:
        if not isinstance(value, str) or len(value.encode("utf-8")) > 65_536:
            raise ValueError
        result = json.loads(value)
        from app.modules.functions.runtime import json_value

        json_value(result)
        if not isinstance(result, dict) or not 1 <= len(result) <= 32:
            raise ValueError
        return result
    except (TypeError, ValueError, RecursionError):
        raise unavailable("执行映射须为有界 JSON 对象，自然语言不能执行") from None


# 外部 Webhook 执行通道：自然语言编辑/副作用是“声明效果”，由外部系统承担，本地不执行、不报错。
WEBHOOK_CATEGORY = "Webhook"
DECLARED = "external/declared"


def declared_text(value):
    """Distinguish a natural-language declaration from a valid structured mapping."""
    try:
        if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 65_536:
            raise ValueError
    except (UnicodeError, ValueError):
        raise unavailable("声明须为有效的非空文本") from None
    try:
        json.loads(value)
    except RecursionError:
        raise unavailable("结构化映射嵌套过深") from None
    except ValueError:
        if value.lstrip().startswith(("{", "[", '"')) or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise unavailable("结构化映射不是有效 JSON") from None
        return True
    mapping_json(value)
    return False


async def external_webhook(session, definition):
    """The action executes through a registered external system whose category is Webhook."""
    code = definition.get("sysId")
    if not isinstance(code, str) or not code:
        return False
    from app.modules.integration.models import ExtSystem, ExtSystemStatus

    system = await session.scalar(
        select(ExtSystem)
        .where(ExtSystem.code == code, ExtSystem.ontology_id == require_ontology_id(session))
        .execution_options(populate_existing=True)
    )
    return bool(system and system.category == WEBHOOK_CATEGORY and system.status != ExtSystemStatus.disabled)


async def declared_writeback(session, definition):
    """Natural-language edits/effects of an external-Webhook action, as declared (never executed locally)."""
    if not await external_webhook(session, definition):
        return []
    from app.modules.integration.action_effects import STANDARD

    writeback = definition.get("writeback") or {}
    out = [
        {"kind": "编辑", "op": e.get("op"), "obj": e.get("obj"), "field": e.get("field"), "status": DECLARED}
        for e in writeback.get("edits", [])
        if declared_text(e.get("field"))
    ]
    out += [
        {
            "kind": f.get("kind"),
            "target": f.get("target"),
            "when": f.get("when"),
            "note": f.get("note"),
            "status": DECLARED,
        }
        for f in writeback.get("effects", [])
        if not (f.get("kind") == "事件" and str(f.get("target") or "").split(" ", 1)[0] in STANDARD)
        and declared_text(f.get("note"))
    ]
    return out


def explicit_target_params(definition):
    """Only structured execution targets may intentionally differ from the run context."""
    keys = set()
    for edit in definition.get("writeback", {}).get("edits", []):
        try:
            spec = mapping_json(edit.get("field"))
        except AppError:
            continue
        for field in ("target", "from", "to"):
            source = spec.get(field)
            if isinstance(source, dict) and set(source) == {"param"} and isinstance(source["param"], str):
                keys.add(source["param"])
    return keys


async def value_source(session, user, source, params, *, depth=0):
    if depth > 4 or not isinstance(source, dict):
        raise unavailable("值映射无效或嵌套过深")
    if set(source) == {"param"}:
        key = source["param"]
        if not isinstance(key, str) or key not in params:
            raise unavailable("引用的实际参数不存在")
        return params[key]
    if set(source) == {"value"}:
        return source["value"]
    if set(source) == {"function", "version", "inputs"} and isinstance(source["inputs"], dict):
        if len(source["inputs"]) > 32:
            raise unavailable("函数最多32个输入")
        from app.contracts.functions import invoke_version

        inputs = {
            key: await value_source(session, user, value, params, depth=depth + 1)
            for key, value in source["inputs"].items()
        }
        return await invoke_version(session, user, source["function"], source["version"], inputs)
    raise unavailable("值只能来自已声明参数、JSON字面量或固定版本函数")


@action_invocations
async def resolved_params(session, user, definition, params):
    values = dict(params)
    for param in definition.get("params", []):
        raw = param.get("def", "")
        if not isinstance(raw, str) or not raw.lstrip().startswith("{"):
            continue
        spec = mapping_json(raw)
        if "function" not in spec:
            continue
        supplied = values.pop(param["api"], None)
        result = await value_source(session, user, spec, values)
        if supplied is not None and supplied != result:
            raise unavailable("函数计算参数不能被手工值覆盖")
        values[param["api"]] = result
    return structured_params(values)


async def validate_source_definition(session, source):
    """Validate publish-time bindings without needing business parameters or executing code."""
    if not isinstance(source, dict):
        raise unavailable("值映射须为明确的参数、固定值或函数绑定")
    if set(source) == {"value"}:
        return
    if set(source) == {"param"} and isinstance(source["param"], str) and source["param"]:
        return
    if (
        set(source) != {"function", "version", "inputs"}
        or not isinstance(source["inputs"], dict)
        or len(source["inputs"]) > 32
        or not isinstance(source["function"], str)
        or not isinstance(source["version"], str)
        or not source["version"]
        or source["version"] == "current"
    ):
        raise unavailable("函数映射须指定编号、固定发布版本和输入")
    from app.modules.functions.executor import definition_signature
    from app.modules.functions.models import FnVersion, Function

    record = (
        await session.execute(
            select(Function, FnVersion)
            .join(FnVersion, FnVersion.function_id == Function.id)
            .where(
                Function.code == source["function"],
                Function.status == "published",
                FnVersion.ver == source["version"],
            )
        )
    ).one_or_none()
    if record is None:
        raise unavailable("函数绑定版本未发布或不可用")
    snapshot = record[1].snapshot
    if isinstance(snapshot, dict) and snapshot.get("runtimeMode") == "remote_job":
        raise unavailable("异步函数不能用于立即值映射，请先在自动化函数步骤取得结果")
    if not isinstance(snapshot, dict):
        raise unavailable("函数绑定版本缺少有效快照")
    mode = snapshot.get("runtimeMode", "local")
    if mode == "local" and (not isinstance(snapshot.get("code"), str) or not isinstance(snapshot.get("name"), str)):
        raise unavailable("函数绑定版本缺少有效源码")
    inputs, _ = definition_signature(snapshot)
    if set(source["inputs"]) != {p["name"] for p in inputs}:
        raise unavailable("函数输入映射与绑定版本不一致")
    for value in source["inputs"].values():
        await validate_source_definition(session, value)


async def object_binding(session, identity):
    if not isinstance(identity, str) or not identity or len(identity) > 128:
        raise unavailable("对象映射标识无效")
    from app.modules.static.models import ObjectStatus, ObjectType

    matches = list(
        await session.scalars(
            select(ObjectType)
            .where(
                (ObjectType.code == identity)
                | (ObjectType.api_name == identity)
                | (ObjectType.display_name == identity)
            )
            .with_for_update(read=True)
        )
    )
    if len(matches) != 1 or matches[0].status != ObjectStatus.published:
        raise unavailable("编辑对象没有唯一的已发布定义")
    obj = await StaticRepo(session).object_type(matches[0].code, refresh=True)
    from app.common.sql_guard import ensure_governed_tables

    await ensure_governed_tables(session)
    candidates = [
        g
        for g in governed_tables(require_ontology_id(session), session).values()
        if g.object_type == obj.code and not g.inherit
    ]
    # source_table names the upstream system; local rows use the registered explorer binding.
    if len(candidates) != 1:
        if not candidates and obj.code in session.info.get("supplementary_invalid", set()):
            raise unavailable("该对象的补充来源未就绪，请在数据连接的同步诊断中核对来源与授权")
        raise unavailable("对象没有唯一的受控业务表映射")
    return obj, candidates[0]


async def object_operation(session, user, obj, definition):
    from app.modules.governance.policy import enforce
    from app.modules.static.lineage import identity
    await enforce(session, user, [identity("object", obj.code)], "execute", unmasked=True)
    from app.modules.admin.models import SysRole, SysRoleMember, SysUser
    from app.modules.ontology.models import OntologyRoleBinding

    if getattr(user, "is_service_account", False):
        # 服务账号不是 sys_user：按其绑定角色（密钥鉴权时已解析为 user.roles）取对象授权。
        stmt = select(SysRole.objs).where(SysRole.code.in_(user.roles))
    else:
        stmt = (
            select(SysRole.objs)
            .join(SysRoleMember, SysRoleMember.role_id == SysRole.id)
            .join(SysUser, SysUser.id == SysRoleMember.user_id)
            .where(SysUser.code == user.id)
        )
    permissions = await session.scalars(
        stmt.join(OntologyRoleBinding, OntologyRoleBinding.role_id == SysRole.id).where(
            OntologyRoleBinding.ontology_id == require_ontology_id(session)
        )
    )
    names = {definition["id"], definition["api"], definition["name"]}
    explicit = False
    for entries in permissions:
        if not isinstance(entries, list):
            continue
        matches = [entry for entry in entries if isinstance(entry, dict) and entry.get("api") == obj.api_name]
        explicit = explicit or bool(matches)
        if (
            len(matches) == 1
            and matches[0].get("view") is True
            and isinstance(matches[0].get("actions"), list)
            and names.intersection(a for a in matches[0]["actions"] if isinstance(a, str))
        ):
            return
    from app.core.config import get_settings

    if not explicit and not get_settings().effective_row_level_default_deny:
        scopes_ok = user.api_scopes is None or bool({"actions:execute", "actions:dry-run"} & set(user.api_scopes))
        if (
            user.ontology_role in ("owner", "editor", "service")
            and scopes_ok
            and obj.status.value == "已发布"
            and not is_deny_all(await row_filter(user, obj.code))
        ):
            return
    if (
        not explicit and user.ontology_role == "owner" and user.ontology_ids is None
        and not user.is_service_account and obj.created_by == user.id
        and definition.get("targetKind") == obj.code and obj.status.value == "已发布"
    ):
        from app.common.sql_guard import ensure_governed_tables

        await ensure_governed_tables(session)
        approved = any(g.object_type == obj.code and g.projection is not None for g in governed_tables(user.ontology_id, session).values())
        action = await session.scalar(select(ActionType).where(
            ActionType.code == definition["id"], ActionType.created_by == user.id,
            ActionType.status == TypeStatus.published, ActionType.target_kind == obj.code,
            ActionType.retired_release_id.is_(None),
        ))
        if approved and action is not None and not is_deny_all(await row_filter(user, obj.code)):
            return
    raise Forbidden(f"没有对象「{obj.display_name}」的此动作操作授权")


async def existing_row(session, user, obj, governed, code, *, lock=True):
    if not isinstance(code, str) or not code or len(code) > 64 or "\x00" in code:
        raise unavailable("对象引用须为真实对象编号")
    if obj.code in session.info.get("object_compositions", {}):
        from app.modules.data.object_composition import enforce_sources, scope_compositions
        session.info["composition_viewer"] = user
        await scope_compositions(session, user)
        governed = next(g for g in governed_tables(user.ontology_id, session).values() if g.object_type == obj.code and not g.inherit)
        await enforce_sources(session, user, [obj.code])
    # Count before row filtering: duplicate historical business codes are never silently selected.
    if reserve := session.info.get("task_reserve_read"):
        await reserve()
    identities = identity_rows(governed).subquery()
    ids = list(
        await session.scalars(select(identities.c.row_id).where(identities.c.identity == code).limit(2))
    )
    if len(ids) != 1:
        raise Forbidden("引用对象不存在、不唯一或超出当前用户行权限")
    expr = await row_filter(user, obj.code)
    if is_deny_all(expr):
        raise Forbidden("没有引用对象的行权限")
    # 外部镜像没有 public.<对象名>，按已限定的同步结果取行；子查询不能 FOR UPDATE。
    source = row_source(governed)
    if lock and source is not governed.table and governed.storage_kind == "local" and (governed.source_metadata or {}).get("kind") == "composition":
        locked = await session.scalar(select(governed.table.c.id).where(
            governed.table.c.id == ids[0], governed.table.c.ontology_id == user.ontology_id,
        ).with_for_update())
        if locked is None:
            raise Forbidden("引用对象已变化或超出当前本体")
    query = select(source).where(row_identity_column(governed, source) == ids[0])
    if governed.projection is not None:
        query = query.where(source.c[governed.scope_column] == user.ontology_id)
    if expr is not None:
        query = query.where(to_sql(expr, source_columns(governed, source), user.attrs, governed.links))
    if lock and source is governed.table:
        query = query.with_for_update()
    row = (await session.execute(query)).mappings().one_or_none()
    if row is None:
        raise Forbidden("引用对象不存在、不唯一或超出当前用户行权限")
    from app.common.source_read import record
    from app.core.schema import _fmt_dt_seconds
    from app.core import clock

    # Record the observed configured sources without claiming a historical read snapshot.
    record(session, [{"sourceType": governed.storage_kind, **(getattr(governed, "source_metadata", None) or {}),
                      "objectType": obj.code, "mode": "current-object",
                      "readAt": _fmt_dt_seconds(clock.now())}])
    return row


async def result_scope(session, user, obj, governed, row_id, values):
    expr = await row_filter(user, obj.code)
    if is_deny_all(expr):
        raise Forbidden("没有编辑后对象的行权限")
    if expr is None or is_user_editable_mirror(obj, governed):
        return
    predicate = to_sql(expr, governed.columns, user.attrs, governed.links)

    def projected(node):
        if getattr(node, "table", None) is governed.table:
            if getattr(node, "name", None) in values:
                return literal(values[node.name], type_=node.type)
            if row_id is None and getattr(node, "name", None) == "ontology_id":
                return literal(user.ontology_id, type_=node.type)
        return None

    predicate = replacement_traverse(predicate, {}, projected)
    if row_id is None:
        query = select(literal(1)).where(predicate)
    else:
        query = select(governed.table.c.id).where(governed.table.c.id == row_id, predicate)
        if governed.projection is not None:
            query = query.where(governed.table.c.ontology_id == user.ontology_id)
    if not await session.scalar(query):
        raise Forbidden("编辑后的对象超出当前用户行权限")


def mapped_target(edit, spec, run, definition, obj, params):
    source = spec.get("target", {"context": "id"})
    if (
        edit.get("_fromFunction") is True
        and isinstance(source, dict)
        and set(source) == {"literalTarget"}
        and isinstance(source["literalTarget"], str)
    ):
        return source["literalTarget"]
    if source == {"context": "id"}:
        if obj.code != run.obj_kind or run.obj_kind != definition.get("targetKind"):
            raise unavailable("上下文对象类型与编辑对象不一致")
        return run.obj_id
    if isinstance(source, dict) and set(source) == {"param"}:
        key = source["param"]
        declared = [
            p
            for p in definition["params"]
            if p.get("api") == key
            and p.get("type") in {f"对象引用 · {x}" for x in (obj.code, obj.api_name, obj.display_name)}
        ]
        if len(declared) == 1 and isinstance(params.get(key), str):
            return params[key]
    raise unavailable("目标必须来自上下文对象或对应类型的已声明对象引用参数")


def _compatible_fk_types(fk_col, ref_col) -> bool:
    for kind in (Integer, String):
        if isinstance(fk_col.type, kind) and isinstance(ref_col.type, kind):
            return True
    return type(fk_col.type) is type(ref_col.type)


async def relation_binding_plan(session, identity) -> dict:
    if not isinstance(identity, str) or not identity or len(identity) > 128:
        raise unavailable("关系映射标识无效")
    from app.modules.qa.object_source import primary_property
    from app.modules.static.models import DefStatus, LinkType

    rows = list(
        await session.scalars(
            select(LinkType)
            .where((LinkType.code == identity) | (LinkType.api_name == identity))
            .with_for_update(read=True)
        )
    )
    if len(rows) != 1 or rows[0].status != DefStatus.published:
        raise unavailable("关系没有唯一的已发布映射")
    link = rows[0]
    src, sg = await object_binding(session, link.from_code)
    dst, dg = await object_binding(session, link.to_code)
    if sg.source_sql or dg.source_sql:
        raise unavailable("外部镜像暂不支持本地关系外键写回")

    if link.via:
        via_obj, vg = await object_binding(session, link.via)
        if vg.source_sql:
            raise unavailable("多对多关系的中间表须为本地受控业务表")
        src_pk = primary_property(src)
        dst_pk = primary_property(dst)
        if src_pk is None or dst_pk is None:
            raise unavailable("关联两端对象须配置主键属性")
        src_ref = sg.table.c.get(src_pk.backing_column or src_pk.source_column)
        dst_ref = dg.table.c.get(dst_pk.backing_column or dst_pk.source_column)
        via_writable = writable_columns(via_obj, vg)
        from_candidates = [link.from_prop, src_pk.api_name, src_pk.backing_column, src_pk.source_column, f"{src.code}_id"]
        to_candidates = [link.to_prop, dst_pk.api_name, dst_pk.backing_column, dst_pk.source_column, f"{dst.code}_id"]
        via_props = {p.api_name: (p.backing_column or p.source_column) for p in via_obj.properties}
        via_from_col = next(
            (
                vg.table.c[col]
                for cand in from_candidates
                if cand and (col := via_props.get(cand, cand)) in vg.table.c and col in via_writable
            ),
            None,
        )
        via_to_col = next(
            (
                vg.table.c[col]
                for cand in to_candidates
                if cand
                and (col := via_props.get(cand, cand)) in vg.table.c
                and col in via_writable
                and (via_from_col is None or col != via_from_col.name)
            ),
            None,
        )
        if via_from_col is None or via_to_col is None or src_ref is None or dst_ref is None:
            raise unavailable("多对多中间对象缺少两端外键的可写字段映射")
        return {
            "link": link,
            "src": src,
            "sg": sg,
            "dst": dst,
            "dg": dg,
            "fk_side": "via",
            "fk_col": via_from_col,
            "ref_col": src_ref,
            "via": {
                "obj": via_obj,
                "governed": vg,
                "from_col": via_from_col,
                "to_col": via_to_col,
                "src_ref": src_ref,
                "dst_ref": dst_ref,
            },
        }

    left = sg.columns.get(link.from_prop)
    if left is None:
        left = sg.table.c.get(link.from_prop)
    right = dg.columns.get(link.to_prop)
    if right is None:
        right = dg.table.c.get(link.to_prop)
    if left is None or right is None:
        raise unavailable("已发布关系与受控属性映射不一致")
    left_col = sg.table.c.get(left.name)
    right_col = dg.table.c.get(right.name)
    if left_col is None or right_col is None or not _compatible_fk_types(left_col, right_col):
        raise unavailable("关系两端字段不存在或类型不兼容")
    src_writable = writable_columns(src, sg)
    dst_writable = writable_columns(dst, dg)
    if left_col.name in src_writable:
        return {
            "link": link,
            "src": src,
            "sg": sg,
            "dst": dst,
            "dg": dg,
            "fk_side": "src",
            "fk_col": left_col,
            "ref_col": right_col,
            "via": None,
        }
    if right_col.name in dst_writable:
        return {
            "link": link,
            "src": src,
            "sg": sg,
            "dst": dst,
            "dg": dg,
            "fk_side": "dst",
            "fk_col": right_col,
            "ref_col": left_col,
            "via": None,
        }
    raise unavailable("关系两端外键属性均不在可写白名单中")


async def relation_binding(session, identity):
    plan = await relation_binding_plan(session, identity)
    return plan["link"], plan["src"], plan["sg"], plan["dst"], plan["dg"], plan["fk_col"]


CREATE_PLACEHOLDER_ID = "__new__"


def is_create_only_action(definition: dict | None) -> bool:
    """Return True when all declared writeback edits create new objects without targeting an existing row."""
    if not isinstance(definition, dict):
        return False
    edits = (definition.get("writeback") or {}).get("edits") or []
    if not edits:
        return False
    for edit in edits:
        if not isinstance(edit, dict) or edit.get("op") != "新建":
            return False
        try:
            spec = mapping_json(edit.get("field"))
        except AppError:
            return False
        target = spec.get("target") if isinstance(spec, dict) and "values" in spec else None
        if target and target != {"mode": "blank"}:
            return False
    return True


async def recheck_local_effects(session, user, run, definition):
    """Lock local write targets before checking the original run against current facts."""
    await business_edits(session, user, run, definition)
    if definition.get("targetKind"):
        if run.obj_kind != definition["targetKind"]:
            raise unavailable("动作目标与已发布定义不匹配")
        obj, governed = await object_binding(session, definition["targetKind"])
        await object_operation(session, user, obj, definition)
        if not (is_create_only_action(definition) and (not run.obj_id or run.obj_id == CREATE_PLACEHOLDER_ID)):
            await existing_row(session, user, obj, governed, run.obj_id)
    from app.modules.action.checker import DatabaseSubmissionChecker
    from app.modules.integration.execution import criteria_user

    checker_options = {"completed_http_run": run} if "lifecycle" in (definition.get("httpMapping") or {}) else {}
    result = await DatabaseSubmissionChecker(session, await criteria_user(session, user, run)).run(
        definition, {"objKind": run.obj_kind, "objId": run.obj_id,
                     "params": structured_params(run.params if run.params is not None else run.params_text),
                     "actionRunId": run.code},
        **checker_options,
    )
    if result["failed"]:
        raise AppError("本体效果执行前的条件已不满足", code="SUBMISSION_CRITERIA_FAILED",
                       status_code=422, details={"failed": result["failed"]})


def creation_values(obj, governed, row, identity, explicit_values=None):
    from app.modules.qa.object_source import primary_property

    explicit = explicit_values or {}
    required: dict = {}
    if "ontology_id" in governed.table.c:
        required["ontology_id"] = explicit.get("ontology_id")
    if "code" in governed.table.c and "code" not in explicit:
        required["code"] = identity
    primary = primary_property(obj)
    pk_col = (primary.backing_column or primary.source_column) if primary else None
    if pk_col and pk_col in governed.table.c and pk_col not in explicit:
        required[pk_col] = column_value(governed.table.c[pk_col], identity)
    protected = {
        p.backing_column for p in obj.properties if p.is_sensitive or p.visibility == "hidden"
    }
    for column in governed.table.c:
        if (
            column.name in {"id", "code", "ontology_id", "created_by", "created_at", "updated_at", "lock_version"}
            or column.name in explicit
            or column.name in required
            or column.nullable
            or column.default is not None
            or column.server_default is not None
        ):
            continue
        if column.name in protected:
            raise unavailable(f"新建对象必填敏感属性「{column.name}」缺少安全受控映射")
        if column.unique and isinstance(column.type, String):
            required[column.name] = column_value(column, identity)
        elif row is not None and column.name in row:
            original = row[column.name]
            if isinstance(original, date | datetime):
                original = original.isoformat()
            if hasattr(original, "value"):
                original = original.value
            required[column.name] = column_value(column, original)
        else:
            raise unavailable(f"新建对象缺少必填属性「{column.name}」的取值映射")
    return required


def scenario_surrogate_id(session, table, values):
    allocate = session.info.get("scenario_row_id")
    column = table.c.get("id")
    if allocate is not None and column is not None and isinstance(column.type, Integer) and "id" not in values:
        values["id"] = allocate()


def generated_object_identity(ontology_id, run_code, object_type, sequence):
    suffix = f":{sequence}" if sequence else ""
    key = f"{ontology_id}:{run_code}:{object_type}{suffix}"
    return "NEW-" + hashlib.sha256(key.encode()).hexdigest()[:24]


async def _apply_mirror_edit(
    session,
    user,
    obj,
    op: str,
    pk_value,
    values: dict,
    *,
    run_code: str | None = None,
) -> None:
    from sqlalchemy import text
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from app.modules.data.external_mirror import scalar as mirror_scalar
    from app.modules.data.mirror_overlay import (
        MAX_MIRROR_PAYLOAD_BYTES,
        USER_CREATED_KEY,
        USER_DELETED_KEY,
        USER_EDIT_KEY,
        USER_EDIT_META_KEY,
        mirror_writable_columns,
    )
    from app.modules.data.models import ExternalMirrorRow, ExternalMirrorState
    from app.modules.qa.object_source import primary_property

    state = await session.scalar(
        select(ExternalMirrorState)
        .where(
            ExternalMirrorState.ontology_id == user.ontology_id,
            ExternalMirrorState.object_code == obj.code,
        )
        .with_for_update()
    )
    if state is None:
        raise unavailable("镜像对象尚未完成首次同步，暂无法在本地覆盖编辑")
    primary = primary_property(obj)
    pk_src = primary.source_column if primary else None
    if (
        primary is not None
        and primary.data_type in ("int", "integer")
        and isinstance(pk_value, str)
    ):
        try:
            pk_value = int(pk_value)
        except ValueError:
            pass
    pk_scalar = mirror_scalar(pk_value)
    source_key = json.dumps(pk_scalar, ensure_ascii=False)
    existing = await session.scalar(
        select(ExternalMirrorRow)
        .where(
            ExternalMirrorRow.ontology_id == user.ontology_id,
            ExternalMirrorRow.object_code == obj.code,
            ExternalMirrorRow.source_key == source_key,
        )
        .with_for_update()
    )
    edited_now = clock.now()
    edited_at = edited_now.isoformat()
    writable_cols = mirror_writable_columns(obj)
    norm_values = {k: mirror_scalar(v) for k, v in values.items()}
    before_mirror_payload = dict(existing.payload or {}) if existing is not None else None
    after_mirror_payload: dict | None = None

    if op == "删除":
        if existing is not None:
            payload = dict(existing.payload or {})
            payload[USER_DELETED_KEY] = True
            existing.payload = payload
            existing.is_current = False
            existing.last_seen_scan = None
    elif op == "新建":
        if existing is not None and existing.is_current:
            raise AppError("新建对象身份已存在", code="IDEMPOTENCY_CONFLICT", status_code=409)
        base_payload = {pk_src: pk_scalar} if pk_src else {}
        overlay = {k: v for k, v in norm_values.items() if k in writable_cols}
        meta = {
            k: {
                "editedAt": edited_at,
                **({"runId": run_code} if run_code else {}),
                "baseSourceValue": None,
            }
            for k in overlay
        }
        merged = {**base_payload, **norm_values, USER_CREATED_KEY: True}
        merged.pop(USER_DELETED_KEY, None)
        if overlay:
            merged[USER_EDIT_KEY] = overlay
        if meta:
            merged[USER_EDIT_META_KEY] = meta
        if len(json.dumps(merged, ensure_ascii=False).encode()) > MAX_MIRROR_PAYLOAD_BYTES:
            raise unavailable("编辑后的镜像对象超过大小限制")
        after_mirror_payload = dict(merged)
        scan_id = (state.cursor_value or {}).get("scanId")
        values = {"ontology_id": user.ontology_id, "object_code": obj.code, "source_key": source_key,
                  "binding_signature": state.binding_signature, "payload": merged,
                  "last_seen_scan": scan_id if isinstance(scan_id, int) else None, "is_current": True}
        scenario_surrogate_id(session, ExternalMirrorRow.__table__, values)
        stmt = pg_insert(ExternalMirrorRow).values(**values)
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["ontology_id", "object_code", "source_key"],
                set_={
                    "payload": stmt.excluded.payload,
                    "binding_signature": stmt.excluded.binding_signature,
                    "last_seen_scan": stmt.excluded.last_seen_scan,
                    "is_current": True,
                },
            )
        )
    else:
        if existing is None or not existing.is_current:
            raise Forbidden("引用镜像对象不存在或不可编辑")
        old_payload = dict(existing.payload or {})
        old_overlay = (
            {k: v for k, v in old_payload[USER_EDIT_KEY].items() if k in writable_cols}
            if isinstance(old_payload.get(USER_EDIT_KEY), dict)
            else {}
        )
        old_meta = (
            {k: dict(v) for k, v in old_payload[USER_EDIT_META_KEY].items() if isinstance(v, dict)}
            if isinstance(old_payload.get(USER_EDIT_META_KEY), dict)
            else {}
        )
        added_overlay = {k: v for k, v in norm_values.items() if k in writable_cols}
        new_overlay = {**old_overlay, **added_overlay}
        new_meta = {k: v for k, v in old_meta.items() if k in new_overlay}
        is_local_created = old_payload.get(USER_CREATED_KEY) is True
        for col in added_overlay:
            prev_col_meta = old_meta.get(col) or {}
            if "lastSourceValue" in prev_col_meta:
                base_src = prev_col_meta["lastSourceValue"]
            elif "baseSourceValue" in prev_col_meta:
                base_src = prev_col_meta["baseSourceValue"]
            elif col in old_overlay or is_local_created:
                base_src = None
            else:
                base_src = old_payload.get(col)
            new_meta[col] = {
                "editedAt": edited_at,
                **({"runId": run_code} if run_code else {}),
                "baseSourceValue": base_src,
            }
        updated_payload = {
            k: v
            for k, v in old_payload.items()
            if k not in {USER_EDIT_KEY, USER_EDIT_META_KEY, USER_DELETED_KEY}
        }
        updated_payload.update(norm_values)
        if new_overlay:
            updated_payload[USER_EDIT_KEY] = new_overlay
        if new_meta:
            updated_payload[USER_EDIT_META_KEY] = new_meta
        if len(json.dumps(updated_payload, ensure_ascii=False).encode()) > MAX_MIRROR_PAYLOAD_BYTES:
            raise unavailable("编辑后的镜像对象超过大小限制")
        existing.payload = updated_payload
        after_mirror_payload = dict(updated_payload)

    state.cursor_value = {**(state.cursor_value or {}), "dataUpdatedAt": edited_at}
    state.updated_at = edited_now
    if isinstance(getattr(session, "info", None), dict):
        from app.modules.ontology_algebra.bitemporal import record_mirror_writeback
        from app.modules.semantics.service import invalidate

        await record_mirror_writeback(
            session,
            user,
            obj,
            op_cn=op,
            object_pk=str(pk_scalar),
            before_payload=before_mirror_payload,
            after_payload=after_mirror_payload,
            action_run_code=run_code,
            edited_now=edited_now,
        )
        if session.info.get("scenario_capture") is not None:
            return
        await invalidate(session, obj.code, pk_scalar)
        if state.complete and (state.cursor_value or {}).get("deletionsAligned"):
            if await session.scalar(text("SELECT to_regclass('public.mirror_history_snapshot') IS NOT NULL")):
                from app.modules.data.mirror_history import capture

                await capture(session, state, keys={source_key})


def _compile_function_edits(raw_result, fallback_obj):
    if isinstance(raw_result, dict) and "edits" in raw_result and set(raw_result) == {"edits"}:
        items = raw_result["edits"]
    elif isinstance(raw_result, list):
        items = raw_result
    elif isinstance(raw_result, dict) and "op" in raw_result:
        items = [raw_result]
    else:
        raise unavailable("函数动作必须返回 ont.edit 编辑项或 {\"edits\": [...]} 编辑批")
    if not isinstance(items, list) or len(items) > 32:
        raise unavailable("函数单次最多返回 32 条本体编辑操作")
    compiled = []
    for item in items:
        if not isinstance(item, dict):
            raise unavailable("函数返回的编辑项须为 JSON 对象")
        item_op = item.get("op")
        item_obj = item.get("obj") or (fallback_obj if fallback_obj and fallback_obj != "*" else None)
        if item_op not in ("新建", "修改", "删除", "关联", "解绑") or not isinstance(item_obj, str) or not item_obj.strip():
            raise unavailable("函数返回的编辑项缺少有效操作类型 op 或目标对象/关系 obj")
        dyn_edit = {"op": item_op, "obj": item_obj.strip(), "_fromFunction": True}
        if item_op in ("关联", "解绑"):
            from_id, to_id = item.get("from"), item.get("to")
            if from_id is None or to_id is None:
                raise unavailable(f"函数返回的{item_op}编辑须包含 from 与 to 对象编号")
            compiled.append((dyn_edit, {"from": {"literalTarget": str(from_id)}, "to": {"literalTarget": str(to_id)}}))
        elif item_op == "删除":
            tid = item.get("target")
            if tid is None or not str(tid).strip():
                raise unavailable("函数返回的删除编辑须包含 target 对象编号")
            del_spec = {"target": {"literalTarget": str(tid).strip()}}
            if item.get("lockVersion") is not None:
                del_spec["lockVersion"] = {"value": item["lockVersion"]}
            compiled.append((dyn_edit, del_spec))
        else:
            vals = item.get("values")
            if not isinstance(vals, dict) or not 1 <= len(vals) <= 20:
                raise unavailable(f"函数返回的{item_op}编辑须包含 1–20 项属性 values")
            wrapped_vals = {str(k): {"value": v} for k, v in vals.items()}
            if item_op == "新建":
                tid = item.get("target")
                target_spec = {"literalTarget": str(tid).strip()} if tid is not None and str(tid).strip() else {"mode": "blank"}
                compiled.append((dyn_edit, {"target": target_spec, "values": wrapped_vals}))
            else:
                tid = item.get("target")
                if tid is None or not str(tid).strip():
                    raise unavailable("函数返回的修改编辑须包含 target 对象编号")
                mod_spec = {"target": {"literalTarget": str(tid).strip()}, "values": wrapped_vals}
                if item.get("lockVersion") is not None:
                    mod_spec["lockVersion"] = {"value": item["lockVersion"]}
                compiled.append((dyn_edit, mod_spec))
    return compiled


def capture_pending_fields(targets, obj, governed, code, row, values):
    from app.common.object_identity import property_column
    from app.modules.ontology_algebra.bitemporal import json_scalar

    for prop in obj.properties:
        if prop.is_pk or prop.api_name == obj.pk_property:
            continue
        column = property_column(prop, governed)
        if column is None or column.name not in values or column.name not in row:
            continue
        before, after = json_scalar(row[column.name]), json_scalar(values[column.name])
        if before == after:
            continue
        entry = targets.setdefault((obj.code, str(code)), {
            "objectType": obj.code, "objectId": str(code), "fields": {}, "baseFields": {},
        })
        entry["baseFields"].setdefault(prop.api_name, before)
        entry["fields"][prop.api_name] = after


@action_invocations
async def business_edits(session, user, run, definition, *, apply=False, pending_overlay=None):
    edits = definition["writeback"]["edits"]
    if not edits:
        return
    if apply:
        await recheck_local_effects(session, user, run, definition)
    check_func(user, "action-center", "manage")
    params = structured_params(run.params if run.params is not None else run.params_text)
    touched = set()
    create_seq = 0
    pending_created: dict[tuple[str, str], dict] = {}
    declared = await external_webhook(session, definition)
    work_items = []
    for raw_edit in edits:
        if declared and declared_text(raw_edit["field"]):
            continue  # 声明效果：由外部 Webhook 系统承担，见 declared_writeback
        raw_spec = mapping_json(raw_edit["field"])
        if raw_edit.get("op") == "函数":
            if set(raw_spec) != {"function", "version", "inputs"}:
                raise unavailable("函数编辑须指定已发布函数编号、固定版本与输入映射")
            fn_result = await value_source(session, user, raw_spec, params)
            work_items.extend(_compile_function_edits(fn_result, raw_edit.get("obj")))
        else:
            work_items.append((raw_edit, raw_spec))
    for edit, spec in work_items:
        op = edit.get("op")
        if op in ("关联", "解绑"):
            if set(spec) != {"from", "to"}:
                raise unavailable(f"{op}映射须显式指定from/to对象参数")
            plan = await relation_binding_plan(session, edit["obj"])
            obj, governed, dst, dg = plan["src"], plan["sg"], plan["dst"], plan["dg"]
            await object_operation(session, user, obj, definition)
            await object_operation(session, user, dst, definition)
            source_code = mapped_target(edit, {"target": spec["from"]}, run, definition, obj, params)
            target_code = mapped_target(edit, {"target": spec["to"]}, run, definition, dst, params)
            row = (None if apply else pending_created.get((obj.code, source_code))) or await existing_row(session, user, obj, governed, source_code)
            target = (None if apply else pending_created.get((dst.code, target_code))) or await existing_row(session, user, dst, dg, target_code)

            if plan["fk_side"] == "via":
                via = plan["via"]
                await object_operation(session, user, via["obj"], definition)
                vg = via["governed"]
                from_val = row.get(via["src_ref"].name)
                to_val = target.get(via["dst_ref"].name)
                touch_key = (via["obj"].code, f"{source_code}:{target_code}", f"{via['from_col'].name}:{via['to_col'].name}")
                if touch_key in touched:
                    raise unavailable("同一多对多关联对不能在同一动作中重复操作")
                touched.add(touch_key)
                if apply:
                    if from_val is None or to_val is None:
                        raise unavailable("多对多关联两端缺少有效键值")
                    existing_query = select(vg.table.c.id).where(
                        vg.table.c.ontology_id == user.ontology_id,
                        via["from_col"] == from_val,
                        via["to_col"] == to_val,
                    )
                    if session.info.get("scenario_capture") is not None:
                        from app.common.row_filter import apply_row_filter

                        existing_query = await apply_row_filter(existing_query, user, via["obj"].code, vg.columns, vg.links)
                    existing_join = await session.scalar(existing_query)
                    if op == "关联":
                        if existing_join is None:
                            join_identity = "LNK-" + hashlib.sha256(
                                f"{run.ontology_id}:{run.code}:{via['obj'].code}:{from_val}:{to_val}".encode()
                            ).hexdigest()[:24]
                            join_vals = {
                                via["from_col"].name: from_val,
                                via["to_col"].name: to_val,
                                "ontology_id": user.ontology_id,
                            }
                            req = creation_values(via["obj"], vg, None, join_identity, explicit_values=join_vals)
                            full_join = {**req, **join_vals}
                            if session.info.get("scenario_capture") is not None:
                                await result_scope(session, user, via["obj"], vg, None, full_join)
                            scenario_surrogate_id(session, vg.table, full_join)
                            if "created_by" in vg.table.c:
                                full_join["created_by"] = user.id
                            await session.execute(insert(vg.table).values(**full_join))
                    else:
                        if existing_join is not None:
                            await session.execute(
                                delete(vg.table).where(
                                    vg.table.c.id == existing_join,
                                    vg.table.c.ontology_id == user.ontology_id,
                                )
                            )
                    if (op == "关联") == (existing_join is None) and (capture_relation := session.info.get("scenario_relation")):
                        capture_relation(plan["link"], source_code, target_code, op)
                continue

            mut_obj = obj if plan["fk_side"] == "src" else dst
            mut_gov = governed if plan["fk_side"] == "src" else dg
            mut_code = source_code if plan["fk_side"] == "src" else target_code
            mut_row = row if plan["fk_side"] == "src" else target
            other_row = target if plan["fk_side"] == "src" else row
            fk_col = plan["fk_col"]
            ref_col = plan["ref_col"]
            if op == "解绑" and not fk_col.nullable:
                raise unavailable("该外键字段不允许为空，无法执行解绑")
            if (mut_obj.code, mut_code, fk_col.name) in touched:
                raise unavailable("同一关系属性不能重复赋值")
            touched.add((mut_obj.code, mut_code, fk_col.name))
            new_fk_val = None if op == "解绑" else other_row.get(ref_col.name)
            values = {fk_col.name: new_fk_val}
            from app.modules.dynamic.lifecycle_runtime import retain_action_change

            original_columns = set(values)
            await retain_action_change(session, user, run, mut_obj, mut_gov, mut_code, mut_row, values, apply=apply)
            for changed_column in values.keys() - original_columns:
                if (mut_obj.code, mut_code, changed_column) in touched:
                    raise unavailable("生命周期结果与其他编辑重复赋值")
                touched.add((mut_obj.code, mut_code, changed_column))
            await result_scope(session, user, mut_obj, mut_gov, mut_row.get("id"), values)
            if apply:
                if op == "解绑":
                    current_fk = mut_row[fk_col.name]
                    if current_fk != other_row[ref_col.name]:
                        continue
                from app.modules.ontology_algebra.bitemporal import (
                    ensure_governed_baseline_in_tx,
                    record_governed_writeback,
                )

                await ensure_governed_baseline_in_tx(session, mut_obj, mut_gov, before_time=clock.now())
                update_vals = dict(values)
                if "updated_at" in mut_gov.table.c:
                    update_vals["updated_at"] = clock.now()
                if "lock_version" in mut_gov.table.c and "lock_version" in mut_row:
                    update_vals["lock_version"] = mut_row["lock_version"] + 1
                await session.execute(
                    update(mut_gov.table)
                    .where(mut_gov.table.c.id == mut_row["id"], mut_gov.table.c.ontology_id == user.ontology_id)
                    .values(**update_vals)
                )
                updated_mut = await existing_row(session, user, mut_obj, mut_gov, mut_code)
                await record_governed_writeback(
                    session,
                    user,
                    mut_obj,
                    mut_gov,
                    op="link" if op == "关联" else "unlink",
                    object_pk=str(mut_code),
                    before_row=dict(mut_row),
                    after_row=dict(updated_mut),
                    action_type_code=getattr(run, "action_type_code", None),
                    action_run_code=getattr(run, "code", None),
                )
                if new_fk_val != mut_row[fk_col.name] and (capture_relation := session.info.get("scenario_relation")):
                    capture_relation(plan["link"], source_code, target_code, op)
            continue

        obj, governed = await object_binding(session, edit.get("obj"))
        await object_operation(session, user, obj, definition)
        user_mirror = is_user_editable_mirror(obj, governed)
        if governed.source_sql and not user_mirror and (governed.storage_kind == "mirror" or (governed.source_metadata or {}).get("kind") != "composition"):
            raise unavailable("外部镜像当前为源系统优先只读模式；如需本地覆盖编辑，请将对象冲突策略设为「用户编辑优先」")

        if op == "删除":
            if set(spec) - {"target", "lockVersion"}:
                raise unavailable("删除映射含未支持的字段")
            code = mapped_target(edit, spec, run, definition, obj, params)
            row = (None if apply else pending_created.pop((obj.code, code), None)) or await existing_row(session, user, obj, governed, code)
            if "lockVersion" in spec and not user_mirror and "lock_version" in row:
                expected = await value_source(session, user, spec["lockVersion"], params)
                if type(expected) is not int or expected != row["lock_version"]:
                    raise AppError("编辑对象已变化，请重新确认", code="VERSION_CONFLICT", status_code=409)
            if (obj.code, code, "__delete__") in touched:
                raise unavailable("同一对象不能在同一动作中重复删除")
            touched.add((obj.code, code, "__delete__"))
            if apply:
                if user_mirror:
                    await _apply_mirror_edit(session, user, obj, "删除", code, {}, run_code=run.code)
                else:
                    from app.modules.ontology_algebra.bitemporal import (
                        ensure_governed_baseline_in_tx,
                        record_governed_writeback,
                    )

                    await ensure_governed_baseline_in_tx(session, obj, governed, before_time=clock.now())
                    await session.execute(
                        delete(governed.table).where(
                            governed.table.c.id == row["id"],
                            governed.table.c.ontology_id == user.ontology_id,
                        )
                    )
                    await record_governed_writeback(
                        session,
                        user,
                        obj,
                        governed,
                        op="delete",
                        object_pk=str(code),
                        before_row=dict(row),
                        after_row=None,
                        action_type_code=getattr(run, "action_type_code", None),
                        action_run_code=getattr(run, "code", None),
                    )
            continue

        writable = writable_columns(obj, governed, allow_user_edit_mirror=True)
        if not writable and op != "新建":
            raise unavailable("此对象尚无可写白名单")
        modern = "values" in spec
        if modern and set(spec) - {"target", "values", "lockVersion"}:
            raise unavailable("编辑映射含未支持的字段")
        assignments = spec.get("values") if modern else spec
        if not isinstance(assignments, dict) or not 1 <= len(assignments) <= 20:
            raise unavailable("属性编辑必须是非空有界映射")

        row = None
        code = None
        if op == "新建":
            if modern and spec.get("target") and spec.get("target") != {"mode": "blank"}:
                code = mapped_target(edit, spec, run, definition, obj, params)
                row = await existing_row(session, user, obj, governed, code)
        else:
            code = mapped_target(edit, spec if modern else {}, run, definition, obj, params)
            row = (None if apply else pending_created.get((obj.code, code))) or await existing_row(session, user, obj, governed, code)
            if "lockVersion" in spec and not user_mirror and "lock_version" in row:
                expected = await value_source(session, user, spec["lockVersion"], params)
                if type(expected) is not int or expected != row["lock_version"]:
                    raise AppError("编辑对象已变化，请重新确认", code="VERSION_CONFLICT", status_code=409)

        values = {}
        explicit_pk_value = None
        seq_suffix = f":{create_seq}" if op == "新建" and create_seq > 0 else ""
        if op == "新建":
            create_seq += 1
        assignment_target = f"new:{run.code}:{obj.code}{seq_suffix}" if op == "新建" else code
        declared = {getattr(c, "name", None) for c in governed.columns.values()}
        for api, source in assignments.items():
            from app.modules.governance.policy import enforce
            from app.modules.static.lineage import identity as resource_identity
            await enforce(session, user, [resource_identity("property", obj.code, api)], "execute", unmasked=True)
            props = [p for p in obj.properties if p.api_name == api]
            if len(props) != 1:
                raise unavailable("编辑属性没有唯一的已发布映射")
            prop = props[0]
            column = prop.source_column if user_mirror else (prop.backing_column or prop.source_column)
            is_pk = bool(prop.is_pk or prop.api_name == obj.pk_property)
            if (
                prop.is_sensitive
                or prop.visibility == "hidden"
                or prop.transform
                or (is_pk and op != "新建")
                or (not is_pk and (column not in writable or (not user_mirror and column not in declared)))
                or (obj.code, assignment_target, column) in touched
                or column in values
            ):
                raise unavailable("属性不在可写白名单或存在重复赋值")
            resolved_val = await value_source(session, user, source, params)
            if user_mirror:
                values[column] = resolved_val
            else:
                values[column] = column_value(governed.table.c[column], resolved_val)
            if is_pk:
                explicit_pk_value = values[column]
            touched.add((obj.code, assignment_target, column))

        if op == "新建":
            identity = (
                str(explicit_pk_value)
                if explicit_pk_value is not None
                else generated_object_identity(run.ontology_id, run.code, obj.code, create_seq - 1)
            )
            capture_identity = session.info.get("scenario_identity") if explicit_pk_value is None else None
            if user_mirror:
                if apply:
                    await _apply_mirror_edit(
                        session,
                        user,
                        obj,
                        "新建",
                        explicit_pk_value if explicit_pk_value is not None else identity,
                        values,
                        run_code=run.code,
                    )
                    if capture_identity:
                        capture_identity(obj.code, identity, create_seq - 1)
                continue
            from app.modules.qa.object_source import primary_property
            primary = primary_property(obj)
            pk_col = (primary.backing_column or primary.source_column) if primary else "code"
            if pk_col in governed.table.c:
                dup_check = select(governed.table.c.id).where(
                    governed.table.c[pk_col] == (explicit_pk_value if explicit_pk_value is not None else identity)
                )
                if "ontology_id" in governed.table.c:
                    dup_check = dup_check.where(governed.table.c.ontology_id == user.ontology_id)
                if await session.scalar(dup_check):
                    raise AppError("新建对象身份已存在", code="IDEMPOTENCY_CONFLICT", status_code=409)
            base_vals = dict(values)
            if "ontology_id" in governed.table.c:
                base_vals["ontology_id"] = user.ontology_id
            required = creation_values(obj, governed, row, identity, explicit_values=base_vals)
            from app.modules.dynamic.lifecycle_runtime import retain_action_change

            complete = {**required, **base_vals}
            await retain_action_change(session, user, run, obj, governed, identity, row, complete, apply=apply, create=True)
            await result_scope(session, user, obj, governed, row.get("id") if row is not None else None, complete)
            if not apply:
                pending_created[(obj.code, identity)] = dict(complete)
            if apply:
                from app.modules.ontology_algebra.bitemporal import (
                    ensure_governed_baseline_in_tx,
                    record_governed_writeback,
                )

                await ensure_governed_baseline_in_tx(session, obj, governed, before_time=clock.now())
                insert_vals = dict(complete)
                if "created_by" in governed.table.c:
                    insert_vals["created_by"] = user.id
                scenario_surrogate_id(session, governed.table, insert_vals)
                await session.execute(insert(governed.table).values(**insert_vals))
                created_row = await existing_row(session, user, obj, governed, identity)
                if getattr(run, "obj_id", None) == CREATE_PLACEHOLDER_ID:
                    run.obj_id = str(identity)
                    run.obj_label = str(identity)
                await record_governed_writeback(
                    session,
                    user,
                    obj,
                    governed,
                    op="create",
                    object_pk=str(identity),
                    before_row=None,
                    after_row=dict(created_row),
                    action_type_code=getattr(run, "action_type_code", None),
                    action_run_code=getattr(run, "code", None),
                )
                if capture_identity:
                    capture_identity(obj.code, identity, create_seq - 1)
        elif op == "修改":
            from app.modules.dynamic.lifecycle_runtime import retain_action_change

            if user_mirror:
                if apply:
                    await _apply_mirror_edit(session, user, obj, "修改", code, values, run_code=run.code)
                elif pending_overlay is not None:
                    capture_pending_fields(pending_overlay, obj, governed, code, row, values)
                continue
            original_columns = set(values)
            await retain_action_change(session, user, run, obj, governed, code, row, values, apply=apply)
            for column in values.keys() - original_columns:
                if (obj.code, code, column) in touched:
                    raise unavailable("生命周期结果与其他编辑重复赋值")
                touched.add((obj.code, code, column))
            await result_scope(session, user, obj, governed, row.get("id"), values)
            if not apply and pending_overlay is not None:
                capture_pending_fields(pending_overlay, obj, governed, code, row, values)
            if apply:
                from app.modules.ontology_algebra.bitemporal import (
                    ensure_governed_baseline_in_tx,
                    record_governed_writeback,
                )

                await ensure_governed_baseline_in_tx(session, obj, governed, before_time=clock.now())
                update_vals = dict(values)
                if "updated_at" in governed.table.c:
                    update_vals["updated_at"] = clock.now()
                if "lock_version" in governed.table.c and "lock_version" in row:
                    update_vals["lock_version"] = row["lock_version"] + 1
                await session.execute(
                    update(governed.table)
                    .where(governed.table.c.id == row["id"], governed.table.c.ontology_id == user.ontology_id)
                    .values(**update_vals)
                )
                await record_governed_writeback(
                    session,
                    user,
                    obj,
                    governed,
                    op="modify",
                    object_pk=str(code),
                    before_row=dict(row),
                    after_row={**dict(row), **update_vals},
                    action_type_code=getattr(run, "action_type_code", None),
                    action_run_code=getattr(run, "code", None),
                )
        else:
            raise unavailable("不支持此业务操作")


async def target_access(session, user, run, definition):
    kind = definition.get("targetKind")
    if not kind:
        if run.obj_kind:
            raise unavailable("无关联对象的动作不能附加目标对象")
        return
    create_only = is_create_only_action(definition)
    if run.obj_kind != kind or (not run.obj_id and not create_only):
        raise unavailable("动作目标与已发布定义不匹配")
    obj, governed = await object_binding(session, kind)
    await object_operation(session, user, obj, definition)
    if create_only and (not run.obj_id or run.obj_id == CREATE_PLACEHOLDER_ID):
        return
    # Preflight only proves the target is visible and uniquely resolvable. Local
    # edits lock the row again in business_edits; external actions never write the
    # governed table, so a FOR UPDATE here only demands an unnecessary grant.
    return obj, governed, await existing_row(session, user, obj, governed, run.obj_id, lock=False)
