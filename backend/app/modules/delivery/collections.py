"""One authorized collection predicate for browsing, rules and execution targets."""

from sqlalchemy import desc, func, select

from app.common.auth import check_func
from app.core.errors import AppError, NotFound
from app.modules.delivery.models import ObjectCollection
from app.modules.qa.explore_api import ExploreIn, _bind, _governance_access
from app.modules.qa.object_source import check_object_read


async def definition(session, user, code, *, version=None, object_type=None):
    check_func(user, "object-search", "view")
    check_object_read(user)
    row = await session.scalar(select(ObjectCollection).where(
        ObjectCollection.ontology_id == user.ontology_id, ObjectCollection.code == code))
    if row is None:
        raise NotFound("对象集合不存在")
    if version is not None and row.lock_version != version:
        raise AppError("对象集合已修改，请重新选择并保存执行目标", code="COLLECTION_VERSION_CHANGED", status_code=409)
    if object_type is not None and row.object_type != object_type:
        raise AppError("集合的对象类型与执行目标不一致", code="COLLECTION_TARGET_MISMATCH", status_code=422)
    return row


async def query(session, user, row, body=None):
    body = body or ExploreIn()
    _, binding = await _bind(session, row.object_type, None)
    if binding is None:
        raise AppError("集合对象当前不可读取", code="COLLECTION_OBJECT_UNBOUND", status_code=409)
    saved = ExploreIn.model_validate(row.definition["query"])
    for request in (saved, body):
        binding.check(request.filters, "筛选")
        await _governance_access(session, user, binding, request)
    statement = binding.where(await binding.stmt(user), saved)
    statement = binding.where(statement, body)
    if row.definition["mode"] == "fixed":
        statement = statement.where(binding.id_col.in_([binding.id_value(value) for value in row.definition["ids"]]))
    sort = body.sort or saved.sort
    if sort:
        binding.check([sort.removeprefix("-")], "排序")
        column = binding.cols[sort.removeprefix("-")]
        statement = statement.order_by((desc(column) if sort.startswith("-") else column).nulls_last())
    if not getattr(binding.source, "is_elasticsearch", False):
        statement = statement.order_by(binding.id_col)
    return binding, statement


async def target(session, user, config, object_type):
    if not isinstance(config, dict) or set(config) != {"id", "version"} or (
        not isinstance(config.get("id"), str) or not 0 < len(config["id"]) <= 64
        or type(config.get("version")) is not int or config["version"] < 1
    ):
        raise AppError("请选择对象集合及当前定义版本", code="COLLECTION_TARGET_INVALID", status_code=422)
    row = await definition(session, user, config["id"], version=config["version"], object_type=object_type)
    binding, statement = await query(session, user, row)
    return row, binding, statement


async def contains(session, user, config, object_type, object_id):
    if config is None:
        return True
    _, binding, statement = await target(session, user, config, object_type)
    statement = statement.where(binding.id_col == binding.id_value(str(object_id)))
    async with binding.read(session) as reader:
        count = (await reader.execute(select(func.count()).select_from(statement.order_by(None).subquery()))).scalar_one()
    if count > 1:
        raise AppError("集合目标编号不是唯一对象", code="COLLECTION_ID_AMBIGUOUS", status_code=409)
    return count == 1


async def identities(session, user, config, object_type, *, limit=10000):
    row, binding, statement = await target(session, user, config, object_type)
    async with binding.read(session) as reader:
        count = (await reader.execute(select(func.count()).select_from(statement.order_by(None).subquery()))).scalar_one()
        if count > limit:
            raise AppError(f"对象集合超过本次执行上限{limit}条，请缩小集合；本次未执行部分目标",
                           code="COLLECTION_TARGET_LIMIT", status_code=422)
        records = (await reader.execute(statement.limit(limit + 1))).mappings().all()
    if len(records) != count:
        raise AppError("集合读取期间发生变化，请重新预览目标", code="COLLECTION_DATA_CHANGED", status_code=409)
    if any(record.get("__id") is None for record in records):
        raise AppError("集合缺少可读取的对象主键", code="COLLECTION_ID_UNAVAILABLE", status_code=409)
    values = [str(record["__id"]) for record in records]
    if len(set(values)) != len(values):
        raise AppError("集合目标编号不是唯一对象", code="COLLECTION_ID_AMBIGUOUS", status_code=409)
    return row, values
