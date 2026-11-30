"""Single entry for interactive and machine QA; legacy snapshots keep their original readers."""

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.qa import discovery_answer
from app.modules.qa.llm import observe_answer


@observe_answer
async def answer(session, conn, llm, user, question, **kwargs):
    if user.ontology_id != require_ontology_id(session):
        raise AppError("问数身份与工作空间不匹配", code="ONTOLOGY_SCOPE_CONFLICT", status_code=403)
    context = kwargs.get("view_context")
    if context and context.read_only:
        raise AppError(
            "新问答使用当前本人授权，历史会话记录仍可查看；业务历史查询请明确历史时点",
            code="RESOURCE_CURRENT_ONLY",
            status_code=422,
        )
    from app.modules.qa.query_context import explicit_reset

    if explicit_reset(question):
        kwargs["query_sources"] = []
        kwargs["conversation_history"] = [
            {k: v for k, v in turn.items() if k != "discoveryReads"}
            for turn in kwargs.get("conversation_history") or []
        ]
        for name in ("previous_query", "previous_action", "pending_clarification", "linked_task_request"):
            kwargs[name] = None
        for name in ("qa_previous_query_plan", "qa_previous_metric", "qa_previous_interface_query"):
            session.info.pop(name, None)
    for name in (
        "qa_query_context",
        "qa_time_provenance",
        "qa_query_execution",
        "qa_metric_execution",
        "qa_interface_query",
        "qa_native_sql_semantics",
        "qa_memory_update",
        "qa_memory_trace",
        "qa_memory_recall",
    ):
        session.info.pop(name, None)
    if kwargs.pop("single_action", False):
        # The interactive action-card path verifies a current definition, target
        # and parameters. Staging is still a separate user operation.
        from app.modules.qa.chain import legacy_answer

        card_args = {k: kwargs[k] for k in (
            "request", "caller", "on_status", "view_context", "session_scope", "caliber_lines",
            "conversation_history", "previous_action", "pending_clarification", "memory_context", "filled_inputs",
        ) if k in kwargs}
        outcome = await legacy_answer(session, conn, llm, user, question, **card_args)
        kind, snapshot, rows, elapsed, sql = outcome
        answer = snapshot.get("answer") or {}
        card = answer.get("action") or {}
        failures = (card.get("dryRun") or {}).get("failed") or []
        if kind == "answer" and failures and all(f.get("fail") == "缺少必填参数" for f in failures):
            # A failed precheck is a pending form only when every failure is a missing input.
            # Retain the user's original target evidence; subsequent proposals still get a fresh dry run.
            from app.modules.qa.chain import clarify_snapshot
            fields = "、".join(f["name"] for f in failures)
            target = (card.get("stage") or {}).get("objId")
            prompt = f"为{target or '当前对象'}准备「{card['name']}」还需要填写{fields}。请提供对应的值。"
            clarified = clarify_snapshot({"term": fields, "question": prompt, "options": []})
            clarified["answer"]["clarify"]["context"] = "action"
            if answer.get("agentTrace"):
                clarified["answer"]["agentTrace"] = answer["agentTrace"]
            return kind, clarified, rows, elapsed, sql
        return outcome
    return await discovery_answer.answer(session, conn, llm, user, question, **kwargs)
