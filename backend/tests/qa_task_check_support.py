"""Committed synthetic task-check fixtures, only for explicitly named local test databases."""

from datetime import date

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import RUNTIME_ROLE, set_ontology_scope
from app.core import clock
from app.modules.admin.models import AuthCredential, SysRole, SysRoleMember, SysUser
from app.modules.data.models import Datasource, DsStatus, DsSyncMode, DsType, GovernedBinding
from app.modules.ontology.models import OntologyMember, OntologyRoleBinding
from app.modules.static import shapes
from app.modules.static.models import (
    Cardinality,
    ConflictStrategy,
    DefStatus,
    Lifecycle,
    LinkType,
    ObjectStatus,
    ObjectType,
    Property,
)
from app.modules.static.sections import object_def
from app.modules.versioning.models import OntologyRelease, ReleaseKind
from app.modules.versioning.service import next_ver
from app.seeds.loader import run_seeds

SOURCE = "QaTaskCheckSource"
TARGET = "QaTaskCheckTarget"
RELATION = "L-QA-TASK-CHECK"
SOURCE_TABLE = "qa_task_check_source"
TARGET_TABLE = "qa_task_check_target"


async def bootstrap_task_checks(engine, admin_password=None):
    """Create a real read-only binding and formal contract; never use this as a source sync helper."""
    url = engine.url
    assert url.database.startswith("rengu_test") and url.host in {"127.0.0.1", "localhost", "::1"}
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
        for table in (SOURCE_TABLE, TARGET_TABLE):
            await connection.execute(
                text(f"""CREATE TABLE IF NOT EXISTS public.{table} (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, ontology_id bigint NOT NULL,
                object_key text, relation_key text, unused_note text DEFAULT 'not-needed-for-check')""")
            )
            await connection.execute(text(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY"))
            await connection.execute(text(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY"))
            exists = await connection.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM pg_policies WHERE schemaname='public' AND tablename=:table)"
                ),
                {"table": table},
            )
            if not exists:
                await connection.execute(
                    text(f"""CREATE POLICY ontology_scope ON public.{table}
                    USING (ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)
                    WITH CHECK (
                        ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
                )
            await connection.execute(text(f"GRANT SELECT ON public.{table} TO {RUNTIME_ROLE}"))
        for table, rows in (
            (
                SOURCE_TABLE,
                [("platform-1", "equipment-1"), ("platform-orphan", "not-captured"), ("platform-null", None)],
            ),
            (TARGET_TABLE, [("equipment-1", "equipment-1"), ("equipment-2", "equipment-2")]),
        ):
            if not await connection.scalar(text(f"SELECT count(*) FROM public.{table}")):
                await connection.execute(
                    text(
                        f"INSERT INTO public.{table}(ontology_id,object_key,relation_key) VALUES(1,:id,:key)"
                    ),
                    [{"id": identity, "key": key} for identity, key in rows],
                )
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        await set_ontology_scope(session, 1, load_data_bindings=False)
        user = await session.scalar(select(SysUser).where(SysUser.code == "U010001"))
        if user is None:
            await run_seeds(session, ["admin"])
            user = await session.scalar(select(SysUser).where(SysUser.code == "U010001"))
        role = await session.scalar(select(SysRole).where(SysRole.code == "R-01"))
        if not await session.scalar(
            select(SysRoleMember.id).where(SysRoleMember.user_id == user.id, SysRoleMember.role_id == role.id)
        ):
            session.add(SysRoleMember(user_id=user.id, role_id=role.id, seq=-1))
        membership = await session.scalar(
            select(OntologyMember).where(OntologyMember.ontology_id == 1, OntologyMember.user_id == user.id)
        )
        if membership is None:
            session.add(OntologyMember(ontology_id=1, user_id=user.id, role="owner"))
        else:
            membership.role = "owner"
        if not await session.scalar(
            select(OntologyRoleBinding.id).where(
                OntologyRoleBinding.ontology_id == 1, OntologyRoleBinding.role_id == role.id
            )
        ):
            session.add(OntologyRoleBinding(ontology_id=1, role_id=role.id))
        if admin_password is not None and await session.get(AuthCredential, user.id) is None:
            from app.modules.admin.login import hash_password

            session.add(AuthCredential(user_id=user.id, password_hash=hash_password(admin_password)))
        source = await session.scalar(select(Datasource).where(Datasource.code == "DS-QA-TASK-CHECK"))
        if source is None:
            source = Datasource(
                code="DS-QA-TASK-CHECK",
                name="任务检查合成只读源",
                type=DsType.postgresql,
                host=url.host,
                port=url.port or 5432,
                database=url.database,
                username=url.username,
                ssl=False,
                status=DsStatus.ok,
                sync_mode=DsSyncMode.manual,
                owner="隔离测试",
                created_on=date(2026, 11, 10),
            )
            session.add(source)
        objects = []
        for code, table in ((SOURCE, SOURCE_TABLE), (TARGET, TARGET_TABLE)):
            obj = await session.scalar(select(ObjectType).where(ObjectType.code == code))
            if obj is None:
                obj = ObjectType(
                    code=code,
                    api_name=code,
                    display_name=code,
                    obj_group="隔离测试",
                    status=ObjectStatus.published,
                    conflict_strategy=ConflictStrategy.user_edit_wins,
                    lifecycle=Lifecycle.active,
                    pk_property="object_key",
                    datasource_name=source.code,
                    source_table=table,
                )
                obj.properties = [
                    Property(
                        api_name=name,
                        display_name=name,
                        data_type="string",
                        prop_group="检查键",
                        source_column=name,
                        backing_column=name,
                        is_pk=name == "object_key",
                        is_title=name == "object_key",
                        filterable=True,
                        sortable=True,
                    )
                    for name in ("object_key", "relation_key", "unused_note")
                ]
                session.add(obj)
                session.add(
                    GovernedBinding(
                        object_code=code,
                        table_name=table,
                        read_columns=["object_key", "relation_key", "unused_note"],
                        write_columns=[],
                    )
                )
            objects.append(obj)
        role.objs = [
            *role.objs,
            *[
                {"api": code, "objType": code, "view": True, "export": False, "actions": []}
                for code in (SOURCE, TARGET)
                if not any(item.get("api") == code for item in role.objs)
            ],
        ]
        await session.flush()
        link = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
        if link is None:
            link = LinkType(
                code=RELATION,
                api_name="QaTaskCheckRelation",
                display_name="合成关系完整性检查",
                from_code=SOURCE,
                to_code=TARGET,
                from_object_id=objects[0].id,
                to_object_id=objects[1].id,
                cardinality=Cardinality.many_to_one,
                key_expr="relation_key=relation_key",
                from_prop="relation_key",
                to_prop="relation_key",
                join_sql=f"{SOURCE}.relation_key = {TARGET}.relation_key",
                reverse_name="关联来源",
                nullable=False,
                status=DefStatus.published,
                owner="隔离测试",
            )
            session.add(link)
            await session.flush()
            latest = await session.scalar(
                select(OntologyRelease).order_by(OntologyRelease.id.desc()).limit(1)
            )
            snapshot = {
                "objectTypes": {obj.code: object_def(obj) for obj in objects},
                "properties": {
                    obj.code: {p.api_name: shapes.prop(p) for p in obj.properties} for obj in objects
                },
                "links": {link.code: shapes.link(link, with_runtime=False)},
            }
            from app.modules.qa.task_checks import _digest

            version = next_ver(latest.ver if latest else None, clock.now())
            session.add(
                OntologyRelease(
                    ver=version,
                    scope="formal",
                    kind=ReleaseKind.publish,
                    snapshot=snapshot,
                    snapshot_sha256=_digest(snapshot),
                    published_by_id=user.id,
                    published_at=clock.now(),
                    change_order_ids=[],
                    note="隔离测试合成正式合同",
                )
            )
        else:
            version = await session.scalar(
                select(OntologyRelease.ver)
                .where(OntologyRelease.scope == "formal")
                .order_by(OntologyRelease.id.desc())
                .limit(1)
            )
    return {
        "ontologyId": 1,
        "relationId": RELATION,
        "sourceObject": SOURCE,
        "targetObject": TARGET,
        "sourceTable": SOURCE_TABLE,
        "targetTable": TARGET_TABLE,
        "releaseVersion": version,
    }
