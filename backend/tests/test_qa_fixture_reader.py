"""Fixture reader guards; real readonly isolation stays in separate source tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.engine import make_url

from app.modules.data import external_mirror
from app.modules.qa import readonly
from tests.helpers.workspace import TEST_DB
from tests.qa_access_support import use_transaction_local_reader


def fixture_session(database=TEST_DB, host="127.0.0.1"):
    url = make_url(f"postgresql+asyncpg://fixture@{host}/{database}")
    return SimpleNamespace(
        get_bind=lambda: SimpleNamespace(engine=SimpleNamespace(url=url)),
        info={"ontology_id": 1},
        connection=AsyncMock(return_value=object()),
    )


@pytest.mark.parametrize("patch", [{"database": "business"}, {"host": "192.0.2.1"}])
def test_fixture_reader_cannot_be_installed_for_business_or_remote_database(monkeypatch, patch):
    with pytest.raises(AssertionError):
        use_transaction_local_reader(monkeypatch, fixture_session(**patch))


async def test_fixture_reader_keeps_real_snapshot_loading_and_rejects_another_session(monkeypatch):
    session = fixture_session()
    states = {"Device": object()}
    loader = AsyncMock(return_value=states)
    monkeypatch.setattr(external_mirror, "load_read_snapshot", loader)
    use_transaction_local_reader(monkeypatch, session)
    async with readonly.local_read(session) as connection:
        assert session.info["local_mirror_snapshot"] == (1, states)
        async with readonly.local_read(session) as nested:
            assert nested is connection
    loader.assert_awaited_once_with(connection, 1)
    assert session.info == {"ontology_id": 1}
    with pytest.raises(AssertionError, match="another session"):
        async with readonly.local_read(fixture_session()):
            pytest.fail("Fixture transaction must not serve another request session")
