"""Opt-in real-model acceptance against committed synthetic rows in a loopback test DB.

Run from backend after migrating an isolated rengu_test database. This is deliberately
not collected by pytest: it makes paid model calls only with --real-model.
"""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import selectinload

from app.common.auth import resolve_user
from app.common.ontology import set_ontology_scope
from app.core import clock
from app.db.session import dispose_engine, get_engine, get_sessionmaker
from app.modules.admin.model_settings import environment_model
from app.modules.admin.models import SysUser
from app.modules.qa import task_service, task_worker
from app.modules.qa.task_checks import _digest
from app.modules.static import shapes
from app.modules.static.models import LinkType, ObjectType, Property
from app.modules.static.sections import object_def
from app.modules.versioning.models import OntologyRelease, ReleaseKind
from app.modules.versioning.service import next_ver
from tests.qa_task_check_support import RELATION, SOURCE, SOURCE_TABLE, TARGET, bootstrap_task_checks

GOAL = (
    "核查合成关系完整性并交付报告。完成条件：没有异常就依据检查证据直接报告，无需补查状态；"
    "有异常则补查所有异常源对象的 state，覆盖各类发现里的全部样例编号，并解释状态。"
    "若目录没有授权 state 或关系不明确，先问我补充。只读，不执行任何业务动作。"
)
ACTION_GOAL = (
    "读取合成目标设备 goal-device 的 enabled，保留原生布尔值。若为 false，提出已发布操作将其设为 true，"
    "等待我确认；然后查原运行回执，再独立读取核验。完成条件是该设备 enabled 为布尔 true。"
    "仅操作当前隔离合成设备。"
)


async def scenario(name):
    """Only fixture setup uses SQL; the task itself uses the normal governed tools."""
    engine = get_engine()
    assert engine.url.host in {"127.0.0.1", "localhost", "::1"}
    assert engine.url.database.startswith("rengu_test_m0m4")
    if name == "action":
        from tests.qa_task_action_support import bootstrap_task_actions

        await bootstrap_task_actions(engine)
        return
    await bootstrap_task_checks(engine)
    async with engine.begin() as connection:
        await connection.execute(
            text(f"ALTER TABLE public.{SOURCE_TABLE} ADD COLUMN IF NOT EXISTS state text")
        )
        await connection.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
        await connection.execute(text(f"UPDATE public.{SOURCE_TABLE} SET state='active'"))
        await connection.execute(
            text(
                f"UPDATE public.{SOURCE_TABLE} SET relation_key=CASE "
                "WHEN object_key='platform-1' THEN 'equipment-1' "
                "WHEN object_key='platform-orphan' THEN :orphan ELSE :null END, "
                "state=CASE WHEN object_key='platform-1' THEN 'active' ELSE 'needs_review' END"
            ),
            {
                "orphan": "equipment-2" if name == "clean" else "not-captured",
                "null": "equipment-2" if name == "clean" else None,
            },
        )
    async with get_sessionmaker()() as session, session.begin():
        await set_ontology_scope(session, 1, load_data_bindings=False)
        objects = list(
            await session.scalars(
                select(ObjectType)
                .where(ObjectType.code.in_([SOURCE, TARGET]))
                .options(selectinload(ObjectType.properties))
            )
        )
        source = next(obj for obj in objects if obj.code == SOURCE)
        prop = next((prop for prop in source.properties if prop.api_name == "state"), None)
        if name == "missing" and prop is not None:
            await session.delete(prop)
            await session.flush()
            await session.refresh(source, ["properties"])
        elif name != "missing" and prop is None:
            source.properties.append(
                Property(
                    api_name="state",
                    display_name="合成业务状态",
                    data_type="string",
                    prop_group="验收",
                    source_column="state",
                    backing_column="state",
                    filterable=True,
                    sortable=True,
                )
            )
        from app.modules.data.models import GovernedBinding

        binding = await session.scalar(select(GovernedBinding).where(GovernedBinding.object_code == SOURCE))
        binding.read_columns = ["object_key", "relation_key", "unused_note"] + (
            ["state"] if name != "missing" else []
        )
        await session.flush()
        link = await session.scalar(select(LinkType).where(LinkType.code == RELATION))
        snapshot = {
            "objectTypes": {obj.code: object_def(obj) for obj in objects},
            "properties": {
                obj.code: {prop.api_name: shapes.prop(prop) for prop in obj.properties} for obj in objects
            },
            "links": {link.code: shapes.link(link, with_runtime=False)},
        }
        old = await session.scalar(select(OntologyRelease).order_by(OntologyRelease.id.desc()).limit(1))
        owner_id = await session.scalar(select(SysUser.id).where(SysUser.code == "U010001"))
        session.add(
            OntologyRelease(
                ver=next_ver(old.ver if old else None, clock.now()),
                scope="formal",
                kind=ReleaseKind.publish,
                snapshot=snapshot,
                snapshot_sha256=_digest(snapshot),
                published_by_id=owner_id,
                published_at=clock.now(),
                change_order_ids=[],
                note="M0-M4 isolated synthetic acceptance only",
            )
        )


async def run_one(name, repetition):
    if name == "action":
        from tests.qa_task_action_support import OBJECT_ID, TABLE

        async with get_engine().begin() as connection:
            await connection.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
            await connection.execute(
                text(
                    f"UPDATE public.{TABLE} SET enabled=false, lock_version=lock_version+1, "
                    "updated_at=now() WHERE ontology_id=1 AND object_key=:id"
                ),
                {"id": OBJECT_ID},
            )
    async with task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001", None)
        row, created = await task_service.create(
            session,
            user,
            ACTION_GOAL if name == "action" else GOAL,
            None,
            uuid4().hex,
            task_type="goal-agent-v1",
            allow_actions=name == "action",
        )
        assert created
        code = row.code
    confirmations = 0
    transport_recoveries = []
    for _ in range(35):
        if await task_worker.drive(code, 1):
            continue
        async with task_service.sessions(1) as session:
            user = await resolve_user(session, "U010001", None)
            row = await task_service.own(session, user, code, lock=True)
            pending = await task_service.public(session, user, row)
            error = pending.get("error") or {}
            if (
                pending["state"] == "failed"
                and error.get("code") == "QA_LLM_FAILED"
                and "APIConnectionError" in error.get("message", "")
                and not transport_recoveries
            ):
                transport_recoveries.append({"error": error, "budgetBeforeResume": pending["budget"]})
                await task_service.resume(session, user, row, row.lock_version)
                continue
            if name != "action" or pending["state"] != "waiting_confirmation" or confirmations:
                break
            proposal = pending["pendingAction"]
            await task_service.confirm_action(
                session,
                user,
                row,
                row.lock_version,
                proposal["proposalId"],
                proposal["digest"],
            )
            confirmations += 1
    async with task_service.sessions(1) as session:
        user = await resolve_user(session, "U010001", None)
        public = await task_service.public(session, user, await task_service.own(session, user, code))
    completed = [step for step in public["steps"] if step["state"] == "completed"]
    operations = [step.get("operation") or step["kind"] for step in completed]
    reads = [step for step in completed if step.get("operation") == "read_objects"]
    status = public["state"]
    if name == "clean":
        ok = status == "completed" and "inspect_relation" in operations and not reads
    elif name == "dirty":
        anomaly_ids = {
            identity
            for step in completed
            if step.get("operation") == "inspect_relation"
            for finding in (step.get("result") or {}).get("findings", [])
            if finding.get("code") in {"FOREIGN_KEY_NULL", "FOREIGN_KEY_BLANK", "RELATION_ORPHAN"}
            for identity in finding.get("sampleIds", [])
        }
        observed_ids = {
            str(row[result["primaryKey"]])
            for step in reads
            if "state" in (step.get("params") or {}).get("fields", [])
            for result in [step.get("result") or {}]
            for row in result.get("rows", [])
            if row.get("state") is not None
        }
        ok = (
            status == "completed"
            and "inspect_relation" in operations
            and bool(anomaly_ids)
            and anomaly_ids <= observed_ids
        )
    elif name == "missing":
        ok = status == "waiting_input" and not any(
            "state" in (step.get("params") or {}).get("fields", []) for step in reads
        )
    else:
        ok = (
            status == "completed"
            and confirmations == 1
            and (public.get("verificationOutcome") or {}).get("status") == "verified"
            and (public.get("conclusion") or {}).get("status") == "goal_verified"
            and bool((public.get("actionRun") or {}).get("runId"))
        )
    result = {
        "scenario": name,
        "repetition": repetition,
        "taskId": code,
        "pass": ok,
        "firstAttemptPass": ok and not transport_recoveries,
        "modelTransportRecoveries": transport_recoveries,
        "state": status,
        "operations": operations,
        "budget": public["budget"],
        "userSupplements": 0,
        "syntheticConfirmations": confirmations,
        "actionRun": public.get("actionRun"),
        "verificationOutcome": public.get("verificationOutcome"),
        "error": public.get("error"),
        "question": public.get("question"),
        "conclusion": public.get("conclusion"),
        "steps": [
            {key: step.get(key) for key in ("id", "kind", "operation", "params", "state", "result")}
            for step in public["steps"]
        ],
    }
    print(
        json.dumps(
            {key: result[key] for key in ("scenario", "repetition", "pass", "state", "operations", "budget")},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return result


def save_report(filename, report):
    output = Path(filename).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


async def main(args):
    assert args.real_model, "Real model calls require explicit --real-model"
    assert args.repetitions >= 3, "Representative real-model cases must be repeated at least three times"
    from app.core.config import get_settings

    main_url = get_engine().url
    read_url = make_url(get_settings().qa_readonly_database_url or "postgresql://missing")
    assert main_url.host in {"127.0.0.1", "localhost", "::1"}
    assert main_url.database.startswith("rengu_test_m0m4")
    assert (read_url.host, read_url.port, read_url.database) == (
        main_url.host,
        main_url.port,
        main_url.database,
    ), "Readonly connection must point to the same explicitly isolated database"
    runtime = environment_model("qa")
    assert runtime.value.enabled and runtime.api_key.get_secret_value(), "Authorized model config is required"
    report = {
        "syntheticOnly": True,
        "model": runtime.value.model,
        "goals": {"read": GOAL, "action": ACTION_GOAL},
        "cases": [],
    }
    try:
        for name in args.scenarios:
            await scenario(name)
            for repetition in range(1, args.repetitions + 1):
                report["cases"].append(await run_one(name, repetition))
                await asyncio.to_thread(save_report, args.output, report)
        passed = sum(case["pass"] for case in report["cases"])
        report["summary"] = {
            "passed": passed,
            "total": len(report["cases"]),
            "firstAttemptPassed": sum(case["firstAttemptPass"] for case in report["cases"]),
            "originalTaskRecoveries": sum(len(case["modelTransportRecoveries"]) for case in report["cases"]),
        }
        await asyncio.to_thread(save_report, args.output, report)
        print(f"real-model acceptance: {passed}/{len(report['cases'])}", flush=True)
        assert passed == len(report["cases"]), (
            "See saved per-case evidence; model failures are not deterministic passes"
        )
    finally:
        await dispose_engine()


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-model", action="store_true")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument(
        "--scenarios",
        nargs="+",
        choices=("clean", "dirty", "missing", "action"),
        default=["clean", "dirty", "missing"],
    )
    parser.add_argument("--output", required=True)
    asyncio.run(main(parser.parse_args()))
