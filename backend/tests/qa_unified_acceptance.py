"""Opt-in real-model HTTP acceptance; only a loopback API with the synthetic sentinel is allowed."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

CASES = {
    "answer": "直接回答：合成目标设备有哪些属性？",
    "check": (
        "检查平台所属装备有没有关联错误；如有异常，补查所有异常平台的业务备注再解释，"
        "最后给出证据。只读，不修改。"
    ),
    "ambiguous": "检查平台和装备之间有没有关联错误。只读。",
    "advice": (
        "读取合成目标设备 goal-device 的启用状态，建议怎样让其启用，并说明对象、参数和影响。"
        "只给方案，先别修改。"
    ),
    "confirm": (
        "读取合成目标设备 goal-device 的启用状态，若未启用请提出启用建议，先说明影响，"
        "等我确认后再改，之后独立核验结果。"
    ),
}


async def poll(client, task):
    for _ in range(180):
        response = await client.get(f"/api/qa/v1/tasks/{task['id']}")
        response.raise_for_status()
        task = response.json()
        if task["state"] not in ("queued", "running"):
            return task
        await asyncio.sleep(0.5)
    return task


async def reset_device():
    from sqlalchemy import text

    from app.db.session import get_engine
    from tests.qa_task_action_support import OBJECT_ID, TABLE

    engine = get_engine()
    assert engine.url.host in {"localhost", "127.0.0.1"} and engine.url.port == 55440
    assert engine.url.database == "rengu_test_unified_ui"
    async with engine.begin() as connection:
        await connection.execute(text("SELECT set_config('rengu.ontology_id','1',true)"))
        await connection.execute(
            text(
                f"UPDATE public.{TABLE} SET enabled=false,lock_version=lock_version+1,updated_at=now() "
                "WHERE ontology_id=1 AND object_key=:id"
            ),
            {"id": OBJECT_ID},
        )


def save(path, report):
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


async def main(args):
    assert args.real_model and args.repetitions >= 3
    report = {"syntheticOnly": True, "cases": []}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8001",
        timeout=180,
        headers={"Origin": "http://127.0.0.1:8001", "X-Ontology-Id": "1"},
    ) as client:
        (
            await client.post("/api/auth/v1/login", json={"username": "admin", "password": "unified-ui-only"})
        ).raise_for_status()
        try:
            workspace = await client.get("/api/ontology/v1/workspaces/current")
            assert workspace.json()["name"] == "统一对话隔离验收"
            for kind in args.scenarios:
                for repetition in range(1, args.repetitions + 1):
                    if kind in ("advice", "confirm"):
                        await reset_device()
                    nonce = uuid4().hex
                    response = await client.post(
                        "/api/qa/v1/workbench/dispatch",
                        json={
                            "message": CASES[kind],
                            "clientMessageId": nonce,
                            "expectedHead": None,
                        },
                    )
                    result = response.json()
                    task = await poll(client, result["task"]) if result.get("task") else None
                    confirmations = 0
                    if kind == "confirm" and task and task["state"] == "waiting_confirmation":
                        proposal = task["pendingAction"]
                        confirmed = await client.post(
                            f"/api/qa/v1/tasks/{task['id']}:confirm-action",
                            json={
                                "expectedVersion": task["version"],
                                "proposalId": proposal["proposalId"],
                                "digest": proposal["digest"],
                            },
                        )
                        confirmed.raise_for_status()
                        confirmations = 1
                        task = await poll(client, confirmed.json())
                    if kind == "answer":
                        ok = response.status_code == 200 and result.get("route") == "answer" and task is None
                    elif kind == "check":
                        required, observed = set(), set()
                        for step in (task or {}).get("steps", []):
                            result_step = step.get("result") or {}
                            for finding in result_step.get("findings", []):
                                required.update(finding.get("sampleIds", []))
                            if step.get("operation") == "read_objects" and "unused_note" in result_step.get(
                                "fields", []
                            ):
                                observed.update(
                                    str(row[result_step["primaryKey"]]) for row in result_step.get("rows", [])
                                )
                        ok = bool(
                            task
                            and task["state"] == "completed"
                            and task.get("actionRun") is None
                            and required
                            and required <= observed
                        )
                    elif kind == "ambiguous":
                        options = (task.get("question") or {}).get("options", []) if task else []
                        ok = bool(
                            task
                            and task["state"] == "waiting_input"
                            and len(options) >= 2
                            and all(item["label"] != item["id"] for item in options)
                        )
                    elif kind == "advice":
                        ok = bool(
                            task
                            and task["state"] == "completed"
                            and task.get("suggestedAction")
                            and not task.get("actionRun")
                            and task["readOnlyConstraint"]
                        )
                    else:
                        ok = bool(
                            task
                            and task["state"] == "completed"
                            and confirmations == 1
                            and (task.get("verificationOutcome") or {}).get("status") == "verified"
                        )
                    report["cases"].append(
                        {
                            "kind": kind,
                            "repetition": repetition,
                            "pass": ok,
                            "httpStatus": response.status_code,
                            "route": result.get("route"),
                            "sessionId": result.get("sessionId"),
                            "requestNonce": nonce,
                            "syntheticConfirmations": confirmations,
                            "task": task,
                            "dispatch": result,
                        }
                    )
                    await asyncio.to_thread(save, args.output, report)
                    print(
                        json.dumps(
                            {
                                "kind": kind,
                                "repetition": repetition,
                                "pass": ok,
                                "route": result.get("route"),
                                "taskState": task["state"] if task else None,
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
        finally:
            await client.post("/api/auth/v1/logout", json={})
    from app.db.session import dispose_engine

    await dispose_engine()
    passed = sum(case["pass"] for case in report["cases"])
    print(f"real-model unified acceptance: {passed}/{len(report['cases'])}", flush=True)
    assert passed == len(report["cases"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-model", action="store_true")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--scenarios", nargs="+", choices=tuple(CASES), default=list(CASES))
    parser.add_argument("--output", required=True)
    asyncio.run(main(parser.parse_args()))
