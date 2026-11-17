"""Opt-in model-only rule routing check; synthetic requests, no DB or business tools."""

import argparse
import asyncio
import json
from pathlib import Path

from app.core.config import get_settings
from app.modules.qa.llm import DEFAULT_BASE_URL, DashScopeLLM
from app.modules.qa.workbench_service import GUIDE, parse


async def main(output):
    settings = get_settings()
    if not settings.llm_api_key or not settings.llm_api_key.get_secret_value():
        raise RuntimeError("Authorized model configuration required")
    llm = DashScopeLLM(
        settings.llm_api_key.get_secret_value(),
        settings.qa_llm_model,
        settings.qa_llm_base_url or DEFAULT_BASE_URL,
        60,
    )
    cases = []
    try:
        for question, expected in [
            ("现在运行数据质量：设备编码缺失（R-DQ），按当前数据检查并生成相应告警。", "answer"),
            ("解释规则R-DQ的条件和用途，先别运行。", "answer"),
            ("检查设备和类型字典之间有没有关联错误，必要时补查。", "start_task"),
        ]:
            for repeat in range(3):
                raw = await llm.generate_json(
                    [
                        {"role": "system", "content": GUIDE},
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "message": question,
                                    "activeTask": None,
                                    "pendingClarification": None,
                                    "taskAvailability": {"ready": True},
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ]
                )
                decision = parse(raw, question, None, None)
                cases.append(
                    {
                        "question": question,
                        "repeat": repeat + 1,
                        "expected": expected,
                        "actual": decision.kind,
                        "passed": decision.kind == expected,
                    }
                )
    finally:
        await llm._client.close()
    await asyncio.to_thread(
        Path(output).write_text,
        json.dumps({"scope": "synthetic model-only routing", "cases": cases}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    assert all(case["passed"] for case in cases), cases
    print(f"{len(cases)}/{len(cases)} model-only routing cases passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-model", action="store_true", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    asyncio.run(main(args.output))
