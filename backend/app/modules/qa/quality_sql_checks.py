"""Complete relation quality counts in PostgreSQL; only bounded examples leave the database."""

from sqlalchemy import Text, and_, cast, exists, func, not_, select

from app.common import source_read
from app.modules.qa import task_checks as checks
from app.modules.qa.readonly import shared_local_reads

# Match Python str.isspace(), used by the original checker; nonblank keys are never trimmed.
WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def blank(column):
    return and_(column.is_not(None), func.btrim(cast(column, Text), WHITESPACE) == "")


def present(column):
    return and_(column.is_not(None), not_(blank(column)))


def same_key(column, data_type):
    return column if data_type in ("int", "integer") else cast(column, Text).collate("C")


async def projection(bound, user, spec, alias):
    statement = await bound.stmt(user)
    return (
        statement.with_only_columns(
            bound.cols[spec["primaryKey"]].label("pk"),
            bound.cols[spec["relationKey"]].label("key"),
            maintain_column_froms=True,
        )
        .order_by(None)
        .subquery(alias)
    )


async def statistics(reader, table, bound, spec):
    expressions = [func.count().label("rows")]
    for name, field in (("pk", "primaryKey"), ("key", "relationKey")):
        column = table.c[name]
        data_type = bound.props[spec[field]].data_type
        allowed = (
            ("smallint", "integer", "bigint")
            if data_type in ("int", "integer")
            else (
                "text",
                "character varying",
                "character",
                "name",
            )
        )
        expressions.extend(
            [
                func.count().filter(column.is_(None)).label(name + "Nulls"),
                func.count().filter(blank(column)).label(name + "Blanks"),
                func.count()
                .filter(and_(present(column), not_(cast(func.pg_typeof(column), Text).in_(allowed))))
                .label(name + "Invalid"),
            ]
        )
    row = (await reader.execute(select(*expressions).select_from(table))).mappings().one()
    if row["pkInvalid"] or row["keyInvalid"]:
        raise checks.unavailable("实际键值不符合已发布的文本或整数类型", "QA_TASK_KEY_TYPE_INVALID", 422)
    return dict(row)


def duplicate_keys(table, field, data_type):
    column = table.c[field]
    key = same_key(column, data_type)
    return (
        select(key.label("value"), func.count().label("rows"))
        .where(present(column))
        .group_by(key)
        .having(func.count() > 1)
        .subquery()
    )


async def duplicate_count(reader, duplicates):
    return int((await reader.execute(select(func.coalesce(func.sum(duplicates.c.rows), 0)))).scalar_one())


async def samples(reader, table, predicate):
    identity = cast(table.c.pk, Text).collate("C")
    result = await reader.execute(
        select(identity.label("identity"))
        .where(
            predicate,
            present(table.c.pk),
        )
        .distinct()
        .order_by(identity)
        .limit(checks.SAMPLE_LIMIT)
    )
    return list(result.scalars())


def metadata(bound):
    return (
        getattr(bound.source, "source_metadata", None) or getattr(bound.source, "mirror_metadata", None) or {}
    )


async def inspect_relation(session, user, contract, reserve_read):
    current = await checks.inspection_contract(session, user, contract["relation"]["id"])
    if current["fingerprint"] != contract["fingerprint"]:
        raise checks.unavailable("发布、权限或来源合同已变化", "QA_TASK_CONTRACT_CHANGED")
    bounds = {role: await checks._bound(session, user, current[role]) for role in ("source", "target")}
    if any(
        getattr(bound.source, "storage_kind", "local") not in ("local", "mirror") for bound in bounds.values()
    ):
        return await checks.inspect_relation(session, user, contract, "relation", reserve_read)
    for bound in bounds.values():
        proof = metadata(bound)
        if getattr(bound.source, "storage_kind", None) == "mirror" and not list(
            checks.mirror_sources([proof])
        ):
            raise checks.unavailable("镜像缺少完整发布证明", "QA_TASK_SOURCE_INCOMPLETE")
        checks._complete([proof])

    summary, findings = {}, []
    with source_read.capture(session):
        async with shared_local_reads(session):
            await reserve_read()
            async with bounds["source"].read(session) as source_reader:
                await reserve_read()
                async with bounds["target"].read(session) as target_reader:
                    if source_reader.connection is not target_reader.connection:
                        raise checks.unavailable("关系汇总需要同一平台只读快照", "QA_TASK_SOURCE_INCOMPLETE")
                    tables = {
                        role: await projection(bounds[role], user, current[role], role + "_quality")
                        for role in bounds
                    }
                    readers = {"source": source_reader, "target": target_reader}
                    stats = {}
                    for role, table in tables.items():
                        reader, bound, spec = readers[role], bounds[role], current[role]
                        stats[role] = await statistics(reader, table, bound, spec)
                        duplicates = duplicate_keys(table, "pk", bound.props[spec["primaryKey"]].data_type)
                        repeated = await duplicate_count(reader, duplicates)
                        summary.update(
                            {
                                role + "Rows": stats[role]["rows"],
                                role + "PrimaryKeyNulls": stats[role]["pkNulls"],
                                role + "PrimaryKeyBlanks": stats[role]["pkBlanks"],
                                role + "PrimaryKeyDuplicateRows": repeated,
                            }
                        )
                        for suffix, code, message in (
                            ("Nulls", "PRIMARY_KEY_NULL", f"{role}对象主键存在空值"),
                            ("Blanks", "PRIMARY_KEY_BLANK", f"{role}对象主键存在空白文本，不作为有效身份"),
                        ):
                            if count := stats[role]["pk" + suffix]:
                                findings.append(checks._finding(code, count, [], message))
                        if repeated:
                            predicate = same_key(table.c.pk, bound.props[spec["primaryKey"]].data_type).in_(
                                select(duplicates.c.value)
                            )
                            findings.append(
                                checks._finding(
                                    "PRIMARY_KEY_DUPLICATE",
                                    repeated,
                                    await samples(reader, table, predicate),
                                    f"{role}对象主键存在重复",
                                )
                            )

                    source, target = tables["source"], tables["target"]
                    key_type = current["source"]["keyType"]
                    source_key, target_key = (
                        same_key(source.c.key, key_type),
                        same_key(target.c.key, key_type),
                    )
                    target_duplicates = duplicate_keys(target, "key", key_type)
                    repeated = await duplicate_count(target_reader, target_duplicates)
                    summary.update(
                        targetKeyDuplicateRows=repeated,
                        targetKeyNulls=stats["target"]["keyNulls"],
                        targetKeyBlanks=stats["target"]["keyBlanks"],
                    )
                    for suffix, code in (("Nulls", "TARGET_KEY_NULL"), ("Blanks", "TARGET_KEY_BLANK")):
                        if count := stats["target"]["key" + suffix]:
                            findings.append(
                                checks._finding(
                                    code,
                                    count,
                                    [],
                                    "目标空关联键不参与匹配；不推断目标业务必填约束",
                                    severity="info",
                                )
                            )
                    if repeated:
                        findings.append(
                            checks._finding(
                                "TARGET_KEY_DUPLICATE",
                                repeated,
                                await samples(
                                    target_reader, target, target_key.in_(select(target_duplicates.c.value))
                                ),
                                "目标关联键出现重复",
                                severity="error"
                                if current["relation"]["cardinality"] in {"N : 1", "1 : 1"}
                                else "info",
                            )
                        )

                    orphan = and_(
                        present(source.c.key),
                        ~exists(
                            select(1)
                            .select_from(target)
                            .where(
                                present(target.c.key),
                                source_key == target_key,
                            )
                        ),
                    )
                    orphan_count = (
                        await source_reader.execute(select(func.count()).select_from(source).where(orphan))
                    ).scalar_one()
                    summary.update(
                        checkedRows=stats["source"]["rows"] + stats["target"]["rows"],
                        foreignKeyNulls=stats["source"]["keyNulls"],
                        foreignKeyBlanks=stats["source"]["keyBlanks"],
                        orphans=orphan_count,
                    )
                    for code, count, predicate, message, severity in (
                        (
                            "FOREIGN_KEY_NULL",
                            stats["source"]["keyNulls"],
                            source.c.key.is_(None),
                            "源关联字段存在空值",
                            "info" if current["relation"]["nullable"] else "error",
                        ),
                        (
                            "FOREIGN_KEY_BLANK",
                            stats["source"]["keyBlanks"],
                            blank(source.c.key),
                            "源关联字段为空白文本，不作为有效匹配键",
                            "info" if current["relation"]["nullable"] else "error",
                        ),
                        (
                            "RELATION_ORPHAN",
                            orphan_count,
                            orphan,
                            "当前完整捕获数据中存在无目标匹配的源对象",
                            "error",
                        ),
                    ):
                        if count:
                            findings.append(
                                checks._finding(
                                    code,
                                    count,
                                    await samples(source_reader, source, predicate),
                                    message,
                                    severity=severity,
                                )
                            )
                    if current["relation"]["cardinality"] in {"1 : N", "1 : 1"}:
                        duplicates = duplicate_keys(source, "key", key_type)
                        if repeated := await duplicate_count(source_reader, duplicates):
                            findings.append(
                                checks._finding(
                                    "SOURCE_KEY_CARDINALITY",
                                    repeated,
                                    await samples(
                                        source_reader, source, source_key.in_(select(duplicates.c.value))
                                    ),
                                    "源关联键重复，与已发布关系基数不符",
                                )
                            )
            evidence = source_read.snapshot(session)
    for bound in bounds.values():
        checks._complete([metadata(bound)])
    result = await checks.verified_result(
        session, user, current, "relation", summary, findings, evidence, ("source", "target")
    )
    return {
        **result,
        "executionMode": "database_aggregate",
        "complete": True,
        "sampleLimit": checks.SAMPLE_LIMIT,
    }
