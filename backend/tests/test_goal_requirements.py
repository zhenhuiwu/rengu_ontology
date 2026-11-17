"""Original successful results, not catalog reads or submitted jobs, discharge required work."""

from types import SimpleNamespace

from app.modules.qa.goal_requirements import constrained, evidence_status


def requirement(tool="submit_function"):
    return {
        "id": "compute",
        "requestText": "计算",
        "name": "计算",
        "tool": tool,
        "resourceId": "FN",
        "version": "v1",
        "inputConstraints": {"iterations": 1},
    }


def step(kind, operation="goal_tool", result=None, **params):
    return SimpleNamespace(
        kind=kind, operation=operation, state="completed", result=result or {}, params=params
    )


def test_only_success_of_the_original_job_satisfies_a_required_computation():
    args = {"id": "FN", "version": "v1", "input": {"iterations": 1, "values": [2]}}
    original = step(
        "submit",
        tool="submit_function",
        arguments=args,
        result={"resource": {"kind": "function", "id": "FJ-1"}},
    )
    assert evidence_status([requirement()], [original])[0]["status"] == "waiting"

    def wait(state, job):
        return step(
            "wait",
            "goal_wait",
            sourceStep="submit",
            result={
                "status": state,
                "resources": [
                    {"status": state, "resource": {"kind": "function", "id": job}, "receipt": {"result": 4}}
                ],
            },
        )

    for state, job in [("unknown", "FJ-1"), ("failed", "FJ-1"), ("succeeded", "FJ-other")]:
        assert evidence_status([requirement()], [original, wait(state, job)])[0]["status"] != "satisfied"
    assert (
        evidence_status([requirement()], [original, wait("succeeded", "FJ-1")])[0]["evidenceStepId"] == "wait"
    )


def test_definitions_wrong_versions_wrong_inputs_and_failed_functions_do_not_count():
    args = {"id": "FN", "version": "v1", "input": {"iterations": 1}}
    result = {"ok": True, "output": 4, "invocationId": "FI-1"}
    for tool, arguments, value in [
        ("read_definition", args, result),
        ("invoke_function", {**args, "version": "v2"}, result),
        ("invoke_function", {**args, "input": {"iterations": 2}}, result),
        ("invoke_function", args, {**result, "ok": False}),
    ]:
        assert (
            evidence_status(
                [requirement("invoke_function")], [step("r1", tool=tool, arguments=arguments, result=value)]
            )[0]["status"]
            == "pending"
        )
    assert (
        evidence_status(
            [requirement("invoke_function")],
            [step("r1", tool="invoke_function", arguments=args, result=result)],
        )[0]["status"]
        == "satisfied"
    )
    assert not constrained({"n": True}, {"n": 1})
    assert not constrained({"n": "1"}, {"n": 1})
    assert constrained({"n": 1, "extra": 2}, {"n": 1.0})
