"""Rule execution suggestions must not cite unrelated recent alerts."""

from app.modules.qa.chain import _with_context


def test_rule_card_keeps_only_alerts_for_the_requested_rule():
    alerts = [{"id": "AL-1", "rule": "R-OTHER"}, {"id": "AL-2", "rule": "R-DQ"}]
    snapshot = {"answer": {"card": "rule", "rule": {"id": "R-DQ"}}}
    assert _with_context(snapshot, alerts)["answer"]["alerts"] == [alerts[1]]
    empty = {"answer": {"card": "rule", "rule": {"id": "R-EMPTY"}}}
    assert "alerts" not in _with_context(empty, alerts)["answer"]
    assert _with_context({"answer": {"card": "table"}}, alerts)["answer"]["alerts"] == alerts
