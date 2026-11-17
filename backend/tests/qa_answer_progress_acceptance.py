"""Opt-in model-only acceptance with synthetic observations; no DB or business tools."""

import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.config import get_settings
from app.modules.qa import chain, definition_answers, task_agent
from app.modules.qa.llm import DEFAULT_BASE_URL, DashScopeLLM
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
    results = []
    definitions = {
        "link:R1": (
            "关系「平台归属装备」：平台的装备编号引用装备的唯一编号，不可为空；多个平台可引用同一个装备。"
        )
    }
    for index in range(3):
        llm = DashScopeLLM(
            runtime.api_key.get_secret_value(), runtime.value.model, runtime.value.base_url, 60
        )
        try:
            question = "只解释平台与装备关联完整性检查的含义，不读取业务数据，不执行操作。"
            with patch.object(definition_answers, "evidence", AsyncMock(return_value=definitions)):
                answer = await chain.unbound_definition_answer(
                    SimpleNamespace(info={}), None, None, llm, question
                )
            text = answer["answer"]["text"]
            results.append(
                {
                    "scenario": "explanation",
                    "repeat": index + 1,
                    "passed": text != definition_answers.snapshot(["link:R1"], definitions)["answer"]["text"],
                    "text": text,
                }
            )
        except Exception as exc:
            results.append(
                {
                    "scenario": "explanation",
                    "repeat": index + 1,
                    "passed": False,
                    "errorType": type(exc).__name__,
                }
            )
        finally:
            await llm._client.close()

        row = task(goal="检查平台归属装备关系；已有异常时补查全部异常平台的state，然后报告发现和限制。只读。")
        row.contract["relations"] = [{"id": "R1", "name": "平台归属装备", "from": "O1", "to": "O2"}]
        row.contract["objects"][0]["name"] = "平台"
        checked = evidence(
            "checked",
            "inspect_relation",
            relationId="R1",
            summary={"status": "findings"},
            findings=[
                {
                    "code": "orphan",
                    "sampleIdentity": {"objectType": "O1", "property": "id"},
                    "sampleIds": ["synthetic-p1"],
                }
            ],
        )
        checked.params = {"kind": "inspect_relation", "relationId": "R1", "purpose": "关系核查"}
        reserve = AsyncMock()
        try:
            with (
                patch.object(task_agent, "load_model_runtime", AsyncMock(return_value=runtime)),
                patch.object(task_agent, "authorize_observations", AsyncMock()),
            ):
                decision = await task_agent.plan(None, row, [checked], reserve)
                read_ok = (
                    decision["kind"] == "read_objects"
                    and decision.get("objectType") == "O1"
                    and "state" in decision.get("fields", [])
                )
                records = [checked]
                if read_ok:
                    observed = evidence(
                        "state-read",
                        "read_objects",
                        objectType="O1",
                        primaryKey="id",
                        fields=["id", "state"],
                        rows=[{"id": "synthetic-p1", "state": "offline"}],
                    )
                    observed.params = decision
                    records.append(observed)
                    final = await task_agent.plan(None, row, records, reserve)
                else:
                    final = {}
                results.append(
                    {
                        "scenario": "anomaly_followup",
                        "repeat": index + 1,
                        "passed": read_ok and final.get("kind") == "finish",
                        "next": decision,
                        "final": final,
                        "modelRequests": reserve.await_count,
                    }
                )
        except Exception as exc:
            results.append(
                {
                    "scenario": "anomaly_followup",
                    "repeat": index + 1,
                    "passed": False,
                    "errorType": type(exc).__name__,
                    "modelRequests": reserve.await_count,
                }
            )
        await asyncio.to_thread(
            Path(output).write_text,
            json.dumps(
                {"scope": "synthetic model-only, tool results supplied by test", "cases": results},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print(f"{sum(case['passed'] for case in results)}/{len(results)} model-only cases passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-model", action="store_true", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    asyncio.run(main(args.output))
