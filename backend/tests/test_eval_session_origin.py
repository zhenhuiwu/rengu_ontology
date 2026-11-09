"""Definitions only; live API verification is recorded in the deployment guide."""

from app.modules.qa.models import QaSession
from app.modules.qa.repo import SessionRepo


def test_interactive_history_has_explicit_origin_filter():
    statement = SessionRepo(None).list_query(17, None, None)
    assert QaSession.origin.default.arg == "user"
    compiled = statement.compile()
    assert "qa_session.origin =" in str(compiled)
    assert "user" in compiled.params.values()
