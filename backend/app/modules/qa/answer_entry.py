"""Single entry for interactive and machine QA; legacy snapshots keep their original readers."""

from app.common.ontology import require_ontology_id
from app.core.errors import AppError
from app.modules.qa import discovery_answer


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
        kwargs["conversation_history"] = [
            {k: v for k, v in turn.items() if k != "discoveryReads"}
            for turn in kwargs.get("conversation_history") or []
        ]
        for name in ("previous_query", "previous_action", "pending_clarification"):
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
    return await discovery_answer.answer(session, conn, llm, user, question, **kwargs)
