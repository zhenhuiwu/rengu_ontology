"""Published, governed object identities plus unambiguous legacy business codes."""

from sqlalchemy import Integer, String, and_, case, cast, func, or_, select, union

from app.core.errors import AppError
from app.modules.static.models import ObjectStatus, ObjectType, Property


def property_binding(prop, governed):
    if prop is None:
        return None
    derived = (governed.source_metadata or {}).get("fields", {}).get(prop.api_name)
    if derived and (governed.source_metadata or {}).get("kind") == "composition":
        return derived["outputColumn"]
    return prop.source_column if governed.storage_kind in ("mirror", "elasticsearch") else prop.backing_column or prop.source_column


def property_column(prop, governed):
    declared = {"id", "code"} | {getattr(column, "name", None) for column in governed.columns.values()}
    binding = property_binding(prop, governed)
    if (
        prop is None
        or prop.is_sensitive
        or prop.visibility == "hidden"
        or getattr(prop, "transform", "")
        or binding not in declared
        or (governed.projection is not None and binding not in governed.projection)
        or binding not in governed.table.c
    ):
        return None
    return governed.table.c[binding]


def primary_column(obj, governed):
    from app.modules.qa.object_source import primary_property

    column = property_column(primary_property(obj), governed)
    if column is None:
        raise AppError("对象主键没有公开的受控映射", code="OBJECT_IDENTIFIER_UNAVAILABLE", status_code=503)
    if not isinstance(column.type, String | Integer):
        raise AppError("对象主键类型暂不可用于动作", code="OBJECT_IDENTIFIER_UNAVAILABLE", status_code=503)
    return column


def row_source(governed):
    """真实行所在的查询。外部镜像没有 public.<对象名>，改查已经限定本体的同步结果。"""
    table = governed.table
    source_sql = getattr(governed, "source_sql", None)
    if not source_sql:
        return table
    from sqlalchemy import column, text

    return text(source_sql).columns(*(column(col.name, col.type) for col in table.c)).subquery("governed_src")


def source_columns(mapping, source):
    # Physical sources may explicitly authorize expressions as well as real columns.
    if source is mapping.table:
        return dict(mapping.columns)
    return {
        name: source.c[column.name]
        for name, column in mapping.columns.items()
        if getattr(column, "name", None) in source.c
    }


def row_identity_column(governed, source=None):
    """Internal storage identity; never infer it from a public business field."""
    source = governed.table if source is None else source
    column = source.c.get(governed.row_identity)
    if column is None:
        raise AppError("受控数据缺少物理行标识", code="OBJECT_IDENTIFIER_UNAVAILABLE", status_code=503)
    return column


def identity_rows(governed, *, unique_only=True):
    """Identity → physical row; collisions across primary keys and old codes are rejected together."""
    table = governed.table
    source = row_source(governed)
    row_id = row_identity_column(governed, source)
    declared = {"id", "code"} | {getattr(column, "name", None) for column in governed.columns.values()}
    columns = [
        source.c[column.name]
        for column in table.c
        if column.name in declared and isinstance(column.type, String | Integer)
    ]
    explicit = (
        select(Property.id)
        .where(Property.object_type_id == ObjectType.id, Property.api_name == ObjectType.pk_property)
        .correlate(ObjectType)
        .exists()
    )
    flagged = (
        select(func.count())
        .where(Property.object_type_id == ObjectType.id, Property.is_pk.is_(True))
        .correlate(ObjectType)
        .scalar_subquery()
    )
    primary = Property.__table__.alias("identity_primary")
    mirrored = governed.storage_kind in ("mirror", "elasticsearch")
    binding = primary.c.source_column if mirrored else func.coalesce(func.nullif(primary.c.backing_column, ""), primary.c.source_column)
    value = case(*[(binding == column.name, cast(column, String)) for column in columns])
    canonical = (
        select(value.label("identity"), row_id.label("row_id"))
        .select_from(source)
        .join(ObjectType, ObjectType.code == governed.object_type)
        .join(primary, primary.c.object_type_id == ObjectType.id)
        .where(
            ObjectType.status == ObjectStatus.published,
            primary.c.is_sensitive.is_(False),
            primary.c.visibility != "hidden",
            primary.c.transform == "",
            or_(
                primary.c.api_name == ObjectType.pk_property,
                and_(
                    ~explicit,
                    flagged == 1,
                    primary.c.is_pk.is_(True),
                    or_(
                        ObjectType.pk_property.is_(None),
                        ObjectType.pk_property == "",
                        ObjectType.pk_property == primary.c.source_column,
                    ),
                ),
            ),
        )
    )
    aliases = (
        union(canonical, select(cast(source.c.code, String).label("identity"), row_id.label("row_id")))
        if "code" in table.c and governed.projection is None else canonical
    ).subquery()
    if not unique_only:
        return select(aliases.c.identity, aliases.c.row_id).where(aliases.c.identity.is_not(None)).distinct()
    return (
        select(aliases.c.identity, func.min(aliases.c.row_id).label("row_id"))
        .where(aliases.c.identity.is_not(None))
        .group_by(aliases.c.identity)
        .having(func.count() == 1)
    )
