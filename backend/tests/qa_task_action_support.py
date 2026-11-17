"""Committed local M3 fixture. This initializer refuses every non-test database."""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.ontology import RUNTIME_ROLE, set_ontology_scope
from app.contracts.actions import EVENT_ACTION_EXECUTED, EVENT_ACTION_OUTCOME_UNKNOWN
from app.core import clock
from app.modules.action.models import (
    ActionParam,
    ActionType,
    ActionTypeVersion,
    EditOp,
    OntologyEditRule,
    TypeStatus,
)
from app.modules.action.sections import action_def
from app.modules.admin.models import SysRole
from app.modules.data.models import GovernedBinding
from app.modules.event.models import EventPayloadField, EventSource, EventType
from app.modules.static.models import ConflictStrategy, Lifecycle, ObjectStatus, ObjectType, Property
from tests.qa_task_check_support import bootstrap_task_checks

OBJECT = "QaGoalDevice"
ACTION = "qa_goal_set_enabled"
TABLE = "qa_goal_device"
OBJECT_ID = "goal-device"


async def bootstrap_task_actions(engine, admin_password=None):
    assert engine.url.database.startswith("rengu_test") and engine.url.host in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    result = await bootstrap_task_checks(engine, admin_password)
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
        await connection.execute(
            text(f"""CREATE TABLE IF NOT EXISTS public.{TABLE} (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, ontology_id bigint NOT NULL,
            object_key text NOT NULL, enabled boolean NOT NULL DEFAULT false,
            lock_version integer NOT NULL DEFAULT 1, updated_at timestamptz NOT NULL DEFAULT now())""")
        )
        await connection.execute(text(f"ALTER TABLE public.{TABLE} ENABLE ROW LEVEL SECURITY"))
        await connection.execute(text(f"ALTER TABLE public.{TABLE} FORCE ROW LEVEL SECURITY"))
        exists = await connection.scalar(
            text("SELECT EXISTS(SELECT 1 FROM pg_policies WHERE schemaname='public' AND tablename=:table)"),
            {"table": TABLE},
        )
        if not exists:
            await connection.execute(
                text(f"""CREATE POLICY ontology_scope ON public.{TABLE}
                USING (ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)
                WITH CHECK (ontology_id = NULLIF(current_setting('rengu.ontology_id',true),'')::bigint)""")
            )
        await connection.execute(text(f"GRANT SELECT ON public.{TABLE} TO {RUNTIME_ROLE}"))
        await connection.execute(
            text(f"GRANT UPDATE(enabled,lock_version,updated_at) ON public.{TABLE} TO {RUNTIME_ROLE}")
        )
        if not await connection.scalar(text(f"SELECT count(*) FROM public.{TABLE}")):
            await connection.execute(
                text(f"INSERT INTO public.{TABLE}(ontology_id,object_key) VALUES(1,:id)"), {"id": OBJECT_ID}
            )
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        await set_ontology_scope(session, 1, load_data_bindings=False)
        obj = await session.scalar(select(ObjectType).where(ObjectType.code == OBJECT))
        if obj is None:
            obj = ObjectType(
                code=OBJECT,
                api_name=OBJECT,
                display_name="合成目标设备",
                obj_group="M3隔离验收",
                status=ObjectStatus.published,
                conflict_strategy=ConflictStrategy.user_edit_wins,
                lifecycle=Lifecycle.active,
                pk_property="object_key",
                datasource_name="DS-QA-TASK-CHECK",
                source_table=TABLE,
            )
            obj.properties = [
                Property(
                    api_name=name,
                    display_name=label,
                    data_type=kind,
                    prop_group="合成字段",
                    source_column=name,
                    backing_column=name,
                    is_pk=name == "object_key",
                    is_title=name == "object_key",
                    filterable=True,
                    sortable=True,
                )
                for name, label, kind in (
                    ("object_key", "设备编号", "string"),
                    ("enabled", "已启用", "boolean"),
                )
            ]
            session.add(obj)
            session.add(
                GovernedBinding(
                    object_code=OBJECT,
                    table_name=TABLE,
                    read_columns=["object_key", "enabled"],
                    write_columns=["enabled"],
                )
            )
        action = await session.scalar(select(ActionType).where(ActionType.code == ACTION))
        if action is None:
            action = ActionType(
                code=ACTION,
                api="QaGoalSetEnabled",
                name="设置合成设备启用状态",
                grp="M3隔离验收",
                status=TypeStatus.published,
                version="v1",
                target="合成目标设备",
                target_api=OBJECT,
                target_kind=OBJECT,
                approval="免审",
                owner="隔离测试",
                desc_tpl="仅更新隔离合成设备的已启用字段",
            )
            action.params = [ActionParam(seq=0, name="已启用", api="enabled", type="布尔", required=True)]
            action.conds, action.effects, action.rules = [], [], []
            action.edits = [
                OntologyEditRule(
                    seq=0, op=EditOp.modify, obj=OBJECT, field='{"values":{"enabled":{"param":"enabled"}}}'
                )
            ]
            session.add(action)
            await session.flush()
            definition = action_def(action)
            definition["policy"] = {"mode": "confirm", "callers": ["AI", "人"]}
            session.add(
                ActionTypeVersion(
                    action_type_id=action.id,
                    ver="v1",
                    release_ver=result["releaseVersion"],
                    at=clock.now(),
                    by_name="隔离测试",
                    change_note="M3合成固定定义",
                    definition=definition,
                )
            )
        role = await session.scalar(select(SysRole).where(SysRole.code == "R-01"))
        role.objs = [
            *[
                {**value, "actions": list(dict.fromkeys([*value.get("actions", []), ACTION]))}
                if value.get("api") == OBJECT
                else value
                for value in role.objs
            ],
            *(
                []
                if any(value.get("api") == OBJECT for value in role.objs)
                else [
                    {
                        "api": OBJECT,
                        "objType": "合成目标设备",
                        "view": True,
                        "export": False,
                        "actions": [ACTION],
                    }
                ]
            ),
        ]
        for code, label in (
            (EVENT_ACTION_EXECUTED, "动作完成"),
            (EVENT_ACTION_OUTCOME_UNKNOWN, "动作结果未知"),
        ):
            if not await session.scalar(select(EventType.id).where(EventType.code == code)):
                event = EventType(
                    code=code,
                    api=code,
                    name=label,
                    source=EventSource.action,
                    status=TypeStatus.published,
                    version="v1",
                    retention_days=30,
                    object_api="ActionRun",
                    dedup_key_rule="执行记录 ID",
                    dedup_window="24 小时",
                )
                event.payload = [
                    EventPayloadField(seq=0, api="runId", name="执行记录", type="字符串", required=True)
                ]
                session.add(event)
    return {
        **result,
        "actionType": ACTION,
        "objectType": OBJECT,
        "objectId": OBJECT_ID,
        "expectedTypeVersion": "v1",
        "verification": {
            "objectType": OBJECT,
            "objectId": OBJECT_ID,
            "conditions": [{"field": "enabled", "equals": True}],
        },
    }
