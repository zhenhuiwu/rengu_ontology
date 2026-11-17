"""Committed synthetic conversations fixture; never initialize a real platform database."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.common.ontology import set_ontology_scope
from app.core import clock
from app.modules.admin.models import SysUser
from app.modules.ontology.models import OntologyWorkspace
from app.modules.qa.task_checks import _digest
from app.modules.static import shapes
from app.modules.static.models import Cardinality, DefStatus, LinkType, ObjectType
from app.modules.static.sections import object_def
from app.modules.versioning.models import OntologyRelease, ReleaseKind
from app.modules.versioning.service import next_ver
from tests.qa_task_action_support import bootstrap_task_actions
from tests.qa_task_check_support import RELATION, SOURCE, TARGET

ALTERNATE_RELATION = "L-QA-UNIFIED-CARRIED"


async def bootstrap_unified(engine, *, admin_password=None, ambiguous=False):
    assert engine.url.host in {"localhost", "127.0.0.1", "::1"} and engine.url.port == 55440
    assert engine.url.database.startswith("rengu_test_unified_")
    result = await bootstrap_task_actions(engine, admin_password)
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        await set_ontology_scope(session, 1, load_data_bindings=False)
        workspace = await session.get(OntologyWorkspace, 1)
        workspace.name = "统一对话隔离验收"
        objects = list(await session.scalars(select(ObjectType).options(selectinload(ObjectType.properties))))
        for obj in objects:
            if obj.code in (SOURCE, TARGET):
                obj.display_name = "合成平台" if obj.code == SOURCE else "合成装备"
                for prop in obj.properties:
                    prop.display_name = {
                        "object_key": "平台编号" if obj.code == SOURCE else "装备编号",
                        "relation_key": "所属装备编号" if obj.code == SOURCE else "装备关联键",
                        "unused_note": "业务备注",
                    }[prop.api_name]
        relation = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
        relation.display_name = "平台所属装备"
        other = await session.scalar(select(LinkType).where(LinkType.code == ALTERNATE_RELATION))
        if ambiguous and other is None:
            other = LinkType(
                code=ALTERNATE_RELATION,
                api_name="QaUnifiedCarried",
                display_name="平台搭载装备",
                from_code=SOURCE,
                to_code=TARGET,
                from_object_id=relation.from_object_id,
                to_object_id=relation.to_object_id,
                cardinality=Cardinality.many_to_one,
                key_expr="relation_key=relation_key",
                from_prop="relation_key",
                to_prop="relation_key",
                join_sql=f"{SOURCE}.relation_key = {TARGET}.relation_key",
                nullable=False,
                reverse_name="搭载平台",
                status=DefStatus.published,
                owner="隔离测试",
            )
            session.add(other)
        elif other is not None:
            other.status = DefStatus.published if ambiguous else DefStatus.draft
        await session.flush()
        links = list(await session.scalars(select(LinkType).where(LinkType.status == DefStatus.published)))
        snapshot = {
            "objectTypes": {obj.code: object_def(obj) for obj in objects},
            "properties": {
                obj.code: {prop.api_name: shapes.prop(prop) for prop in obj.properties} for obj in objects
            },
            "links": {link.code: shapes.link(link, with_runtime=False) for link in links},
        }
        previous = await session.scalar(select(OntologyRelease).order_by(OntologyRelease.id.desc()).limit(1))
        owner_id = await session.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
        version = next_ver(previous.ver if previous else None, clock.now())
        session.add(
            OntologyRelease(
                ver=version,
                scope="formal",
                kind=ReleaseKind.publish,
                snapshot=snapshot,
                snapshot_sha256=_digest(snapshot),
                published_by_id=owner_id,
                published_at=clock.now(),
                change_order_ids=[],
                note="统一对话合成验收；仅本地测试库",
            )
        )
    return {
        **result,
        "releaseVersion": version,
        "ambiguous": ambiguous,
        "alternateRelationId": ALTERNATE_RELATION if ambiguous else None,
    }
