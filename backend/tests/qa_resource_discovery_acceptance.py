"""Opt-in synthetic discovery through the real planner, without business execution."""

import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.config import get_settings
from app.modules.qa import resource_discovery as discovery
from app.modules.qa import task_agent
from app.modules.qa.llm import DEFAULT_BASE_URL
from tests.test_qa_goal_agent import evidence, task


async def main(output):
    settings = get_settings()
    if not settings.llm_api_key or not settings.llm_api_key.get_secret_value():
        raise RuntimeError("Authorized model configuration required")
    runtime = SimpleNamespace(
        api_key=settings.llm_api_key,
        value=SimpleNamespace(
            enabled=True,
            auth_mode="key",
            model=settings.qa_llm_model,
            base_url=settings.qa_llm_base_url or DEFAULT_BASE_URL,
            timeout_sec=60,
        ),
    )
    catalog = {
        "schemaVersion": 3,
        "fingerprint": "synthetic",
        "relations": [],
        "actions": [],
        "objects": [
            {
                "id": f"O{i:04}",
                "name": f"设备类型{i}",
                "properties": [
                    {"api": "id", "type": "string", "pk": True},
                    {"api": "state", "type": "string"},
                ],
            }
            for i in range(1000)
        ],
    }
    row = task(contract=catalog, goal="核对设备类型999中编号demo-1的state是否为active，只读取。")
    records, decisions = [], []
    reserve = AsyncMock()
    with patch.object(task_agent, "load_model_runtime", AsyncMock(return_value=runtime)):
        for index in range(6):
            decision = await task_agent.plan(None, row, records, reserve)
            decisions.append(decision)
            kind = decision["kind"]
            if kind == "search_resources":
                result = discovery.search(
                    catalog, decision["query"], section=decision.get("section"), offset=decision["offset"]
                )
            elif kind == "read_definition":
                result = discovery.read(
                    catalog,
                    decision["section"],
                    decision["resourceId"],
                    path=decision["path"],
                    offset=decision["offset"],
                )
            else:
                break
            item = evidence(code=f"r1s{index:03}", operation=kind)
            item.params, item.result = decision, result
            records.append(item)
    passed = (
        decisions[-1]["kind"] == "read_objects"
        and decisions[-1]["objectType"] == "O0999"
        and "state" in decisions[-1]["fields"]
        and decisions[-1]["objectIds"] == ["demo-1"]
    )
    await asyncio.to_thread(
        Path(output).write_text,
        json.dumps(
            {
                "scope": "synthetic metadata only; proposed business read was NOT executed",
                "passed": passed,
                "decisions": decisions,
                "modelCalls": reserve.await_count,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    assert passed, decisions
    print("Real planner found the final object through bounded discovery; no business read executed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-model", action="store_true", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    asyncio.run(main(args.output))
