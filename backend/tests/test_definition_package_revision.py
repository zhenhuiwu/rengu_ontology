"""Original-install mapping repair definitions. No live database, worker or model requests."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError
from app.modules.delivery import service


@pytest.fixture
def revision(monkeypatch):
    first, second = 'metric/a', 'metric/b'
    original = {'formula': '1'}
    row = SimpleNamespace(code='PKG-original', name='原迁移', state='failed', lock_version=4,
        created_by='user', error={'code': 'PACKAGE_TARGET_CHANGED'},
        manifest={'digest': 'source', 'nodes': {
            first: {'target': 'metric', 'id': 'a', 'draft': original},
            second: {'target': 'metric', 'id': 'b', 'draft': {'formula': "METRIC('a', 'v1') + 1"}},
        }}, mapping={first: {'targetId': 'target_a'}, second: {'targetId': 'target_b'}},
        receipts={first: {'targetId': 'target_a', 'definitionVersion': 'v1', 'definitionDigest': service.digest(original)}})
    current = {'definitionVersion': 'v1', 'draft': dict(original)}
    saved = {}
    writes = []

    async def read(session, user, key):
        return current if key == 'metric/target_a' else {'definitionVersion': 'v1', 'draft': dict(saved)}

    async def preflight(session, user, manifest, mapping):
        return {'rows': [{'key': key, 'current': current if key == first else None,
                          'bindingDigest': None, 'mode': mapping.get(key, {}).get('mode', 'new')}
                         for key in (first, second)], 'mapping': mapping, 'blocked': False, 'manifestDigest': manifest['digest']}

    async def apply(session, user, target, target_id, draft, fields):
        writes.append((target, target_id))
        saved.update(draft)
        return {'targetId': 'target_b'}

    @asynccontextmanager
    async def nested():
        yield

    session = SimpleNamespace(begin_nested=nested, flush=AsyncMock())
    monkeypatch.setattr(service, 'access', lambda *args: None)
    monkeypatch.setattr(service, 'write_locks', AsyncMock())
    monkeypatch.setattr(service, 'read_node', read)
    monkeypatch.setattr(service, 'preflight', preflight)
    monkeypatch.setattr(service, 'validate_manifest', lambda manifest: [first, second])
    monkeypatch.setattr(service, 'package_binding', AsyncMock(return_value=({}, {}, None)))
    monkeypatch.setattr(service, 'apply_definition_draft', apply)
    return SimpleNamespace(row=row, current=current, session=session, user=SimpleNamespace(id='user', ontology_id=6),
                           writes=writes, saved=saved, first=first, second=second)


async def test_original_install_reapproval_keeps_manifest_receipts_and_only_advances_remaining_step(revision):
    case = revision
    manifest, receipts = case.row.manifest, deepcopy(case.row.receipts)
    mapping = {case.second: {'targetId': 'target_b'}}
    preview = await service.install_revision_preview(case.session, case.user, case.row, mapping)
    assert preview['rows'][0]['completed'] and not preview['rows'][1]['completed']
    await service.revise_install_mapping(case.session, case.user, case.row, mapping, preview['reviewDigest'])
    assert case.row.code == 'PKG-original' and case.row.state == 'pending' and case.row.error is None
    assert case.row.manifest is manifest and case.row.receipts == receipts
    result = await service.advance_install(case.session, case.user, case.row)
    assert result['state'] == 'complete' and case.writes == [('metric', None)]
    assert case.row.receipts[case.first] == receipts[case.first]
    assert case.row.receipts[case.second]['definitionDigest'] == service.digest(case.saved)
    assert "'target_a'" in case.saved['formula']


async def test_completed_mapping_and_target_changes_are_explicit_conflicts(revision):
    case = revision
    with pytest.raises(AppError) as locked:
        await service.install_revision_preview(case.session, case.user, case.row,
            {case.first: {'mode': 'update', 'targetId': 'other'}})
    assert locked.value.code == 'PACKAGE_COMPLETED_MAPPING_LOCKED'
    case.current['definitionVersion'] = 'v2'
    with pytest.raises(AppError) as changed:
        await service.install_revision_preview(case.session, case.user, case.row, {})
    assert changed.value.code == 'PACKAGE_COMPLETED_TARGET_CHANGED'


async def test_stale_review_cannot_replace_original_mapping(revision):
    case = revision
    mapping = {case.second: {'targetId': 'target_b'}}
    preview = await service.install_revision_preview(case.session, case.user, case.row, mapping)
    before = deepcopy(case.row.mapping)
    with pytest.raises(AppError) as error:
        await service.revise_install_mapping(case.session, case.user, case.row,
            {case.second: {'targetId': 'another'}}, preview['reviewDigest'])
    assert error.value.code == 'PACKAGE_PREFLIGHT_REQUIRED' and case.row.mapping == before


async def test_legacy_working_release_recovers_the_actual_original_baseline(monkeypatch, revision):
    from app.modules.auto_ontology import definition_edit
    from app.modules.versioning.repo import ReleaseRepo

    case = revision
    case.row.manifest['nodes'][case.first]['target'] = 'object'
    case.row.receipts[case.first] = {'targetId': 'target_a', 'ver': 'work-7'}
    case.current['definitionVersion'] = None
    monkeypatch.setattr(ReleaseRepo, 'by_ver', AsyncMock(return_value=SimpleNamespace(ontology_id=6)))
    historical = AsyncMock(return_value={'formula': '1'})
    monkeypatch.setattr(definition_edit, 'read_definition', historical)
    monkeypatch.setattr(service, 'read_node', AsyncMock(return_value=case.current))
    assert await service.verify_install_receipts(case.session, case.user, case.row) == []
    assert historical.await_args.kwargs['ctx'].ver == 'work-7'
    case.current['draft'] = {'formula': 'changed'}
    with pytest.raises(AppError) as error:
        await service.verify_install_receipts(case.session, case.user, case.row)
    assert error.value.code == 'PACKAGE_COMPLETED_TARGET_CHANGED'


async def test_unproven_legacy_receipt_has_an_explicit_review_and_resume_path(revision):
    case = revision
    original_receipt = {'targetId': 'target_a'}
    case.row.receipts[case.first] = dict(original_receipt)
    with pytest.raises(AppError) as error:
        await service.verify_install_receipts(case.session, case.user, case.row)
    assert error.value.code == 'PACKAGE_RECEIPT_UNVERIFIABLE'
    preview = await service.install_revision_preview(case.session, case.user, case.row, {})
    assert preview['unverifiedReceipts'][0]['current'] == case.current['draft']
    with pytest.raises(AppError) as review:
        await service.revise_install_mapping(case.session, case.user, case.row, {}, preview['reviewDigest'])
    assert review.value.code == 'PACKAGE_COMPLETED_BASELINE_REVIEW_REQUIRED'
    await service.revise_install_mapping(case.session, case.user, case.row, {}, preview['reviewDigest'], [case.first])
    assert case.row.receipts[case.first] == original_receipt
    assert case.row.mapping[case.first]['dependencyBaselineDigest'] == service.digest(case.current['draft'])
    assert await service.verify_install_receipts(case.session, case.user, case.row) == []
    result = await service.advance_install(case.session, case.user, case.row)
    assert result['state'] == 'complete' and case.writes == [('metric', None)]


async def test_legacy_current_baseline_change_invalidates_the_review_digest(revision):
    case = revision
    case.row.receipts[case.first] = {'targetId': 'target_a'}
    preview = await service.install_revision_preview(case.session, case.user, case.row, {})
    before = deepcopy(case.row.mapping)
    case.current['draft'] = {'formula': 'changed-after-review'}
    with pytest.raises(AppError) as error:
        await service.revise_install_mapping(case.session, case.user, case.row, {}, preview['reviewDigest'], [case.first])
    assert error.value.code == 'PACKAGE_PREFLIGHT_REQUIRED'
    assert case.row.mapping == before


async def test_revision_detail_keeps_internal_approval_fields_server_owned(revision):
    case = revision
    case.row.mapping[case.second].update(baseDigest='internal', bindingDigest='internal')
    detail = service.install_revision_public(case.row)
    assert detail['mapping'][case.first] == {'mode': 'reuse', 'targetId': 'target_a'}
    assert detail['mapping'][case.second] == {'targetId': 'target_b'}


async def test_revision_routes_require_the_original_creator(monkeypatch, revision):
    from app.modules.delivery import router

    case = revision
    monkeypatch.setattr(service, 'get_row', AsyncMock(return_value=case.row))
    with pytest.raises(AppError) as error:
        await router.revision_install(case.row.code, case.session, SimpleNamespace(id='other'), lock=True)
    assert error.value.status_code == 403
