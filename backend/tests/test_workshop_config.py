import pytest
from pydantic import ValidationError
from unittest.mock import AsyncMock

from app.core.errors import AppError
from app.modules.qa.pages_api import PageCreateIn
from app.modules.qa.schemas import WorkshopConfig
from app.modules.qa.workshop_config import validate_config
from app.common.sql_guard import assert_single_select
from app.modules.qa.workshop_query_source import _flat_table, _selection
from app.modules.ontology_algebra.bitemporal import _ledger_fields


def test_report_default_and_workshop_template_source_are_distinct():
    assert PageCreateIn(name="报告").workshop is None
    assert PageCreateIn(name="从模板创建", template={"id": "T1"}).template.id == "T1"
    with pytest.raises(ValidationError):
        PageCreateIn(name="冲突", pageType="workshop", workshop={"objectType": "item"}, template={"id": "T1"})


def test_layout_update_only_accepts_valid_widgets_and_version():
    from app.modules.qa.pages_api import WorkshopLayoutUpdate

    assert WorkshopLayoutUpdate(lockVersion=1, widgets=["report_cards"]).widgets == ["report_cards"]
    for widgets in (["report_cards", "report_cards"], ["linked_detail"], []):
        with pytest.raises(ValidationError):
            WorkshopLayoutUpdate(lockVersion=1, widgets=widgets)
    with pytest.raises(ValidationError):
        WorkshopLayoutUpdate(lockVersion=1, widgets=["report_cards"], filters={})


def test_saved_workshop_keeps_filter_scope_and_order():
    objects = [{"id": key, "properties": [{"api": "qty", "type": "integer", "filterable": True}]}
               for key in ("item", "detail")]
    catalog = {"objects": objects, "relations": [{"id": "details", "from": "item", "to": "detail"}],
               "collections": [], "actions": [{"id": "adjust", "object": "detail"}]}
    config = WorkshopConfig.model_validate({
        "objectType": "detail", "actionIds": ["adjust"], "relationIds": ["details"],
        "widgets": ["action_bar", "object_table", "report_cards", "linked_detail"],
        "filters": {"qty": {"op": "gte", "value": 0}},
        "expression": {"kind": "traverse", "relationId": "details", "source": {
            "kind": "filter", "filters": {"qty": {"op": "gt", "value": 3}},
            "source": {"kind": "base", "objectType": "item"},
        }},
    })
    restored = WorkshopConfig.model_validate(config.model_dump(by_alias=True, mode="json"))
    validate_config(restored, catalog)
    assert restored == config
    for patch in ({"object_type": "item"}, {"action_ids": ["unknown"]}, {"filters": {"secret": "x"}},
                  {"filters": {"qty": {"propertyId": "another", "op": "eq", "value": 1}}}):
        with pytest.raises(AppError):
            validate_config(config.model_copy(update=patch), catalog)


def test_declared_object_reference_filter_is_a_string_identity():
    from app.modules.qa.workshop_config import check_filters

    obj = {"properties": [{"api": "parent", "type": "对象引用 · Item", "filterable": True}]}
    check_filters({"parent": {"op": "eq", "value": "item-1"}}, obj)
    with pytest.raises(AppError):
        check_filters({"parent": {"op": "eq", "value": 1}}, obj)


@pytest.mark.asyncio
async def test_workshop_action_options_use_published_lifecycle_targets(monkeypatch):
    from app.modules.qa import workshop_config

    spec = AsyncMock(return_value=("state", {("open", "closed"), ("new", "closed"), ("new", "open")}))
    monkeypatch.setattr(workshop_config.DatabaseSubmissionChecker, "lifecycle_parameter_spec", spec)
    definition = {"params": [{"api": "target", "rule": "必须是生命周期 v2 中的合法迁移"}]}
    params = [{"api": "target", "type": "枚举"}, {"api": "kind", "type": "枚举", "enum": ["explicit"]}]

    result = await workshop_config.workshop_action_params(None, None, definition, params)

    assert result == [{**params[0], "enum": ["closed", "open"]}, params[1]]
    spec.assert_awaited_once_with(definition, 2)


def test_guarded_sql_selection_keeps_all_predicates_and_never_widens_top_n():
    tree = assert_single_select("SELECT id FROM inventory WHERE qty > 0 AND (qty < 5 OR qty = 9)")
    assert _flat_table(tree).name == "inventory"
    result = _selection(tree.args["where"].this, {"kind": "base", "objectType": "stock"}, lambda c: c.name)
    assert result["kind"] == "intersect"
    assert result["left"]["filters"] == {"qty": {"op": "gt", "value": 0}}
    assert result["right"]["kind"] == "union"
    assert result["right"]["right"]["filters"] == {"qty": {"op": "eq", "value": 9}}
    assert _flat_table(assert_single_select("SELECT id FROM inventory ORDER BY qty LIMIT 10")) is None


@pytest.mark.asyncio
async def test_shared_layout_never_exposes_another_row_scopes_fixed_ids(monkeypatch):
    from app.modules.qa import workshop_config

    catalog = {"objects": [{"id": "item", "rowAccess": "scoped", "properties": [
                   {"api": "id", "type": "string", "pk": True},
                   {"api": "state", "type": "string", "filterable": True},
               ]}],
               "relations": [], "actions": [], "collections": []}
    monkeypatch.setattr(workshop_config, "workshop_catalog", AsyncMock(return_value=catalog))
    state_filter = {"op": "eq", "value": "待核实"}
    source = {
        "objectType": "item", "objectIds": ["row-in-other-dept"], "kw": "采购",
        "filters": {"id": "other-identity", "state": state_filter},
        "expression": {"kind": "filter", "source": {"kind": "base", "objectType": "item"},
                       "objectIds": ["fixed-source-id"], "filters": {"state": state_filter}},
    }
    projected, hidden = await workshop_config.visible_config(None, None, source)
    assert hidden and projected.object_ids == []
    assert projected.kw == "采购" and projected.filters == {"state": state_filter}
    assert projected.expression.object_ids == []
    assert projected.expression.filters == {"state": state_filter}
    assert source["objectIds"] == ["row-in-other-dept"]
    assert source["expression"]["objectIds"] == ["fixed-source-id"]


@pytest.mark.asyncio
async def test_masked_predicate_does_not_remove_layout_or_other_presets(monkeypatch):
    from app.modules.qa import workshop_config

    catalog = {"objects": [{"id": "item", "rowAccess": "all", "properties": [
                   {"api": "state"}, {"api": "score", "governanceMask": "redact"},
               ]}], "relations": [], "actions": [], "collections": []}
    monkeypatch.setattr(workshop_config, "workshop_catalog", AsyncMock(return_value=catalog))
    filters = {"state": ["open"], "score": [1]}
    source = {"objectType": "item", "filters": filters, "widgets": ["object_table", "report_cards"],
              "expression": {"kind": "filter", "source": {"kind": "base", "objectType": "item"},
                             "filters": filters}}

    layout, hidden = await workshop_config.visible_config(None, None, source)

    assert hidden and layout.widgets == source["widgets"]
    assert layout.filters == layout.expression.filters == {"state": ["open"]}
    assert source["filters"] == source["expression"]["filters"] == {"state": ["open"], "score": [1]}


def test_timeline_exposes_only_current_plain_property_names_for_diffs_and_summaries():
    assert _ledger_fields({"objects": [{"properties": [
        {"api": "pk", "name": "编号"}, {"api": "state", "name": "状态", "governanceMask": "none"},
        {"api": "private", "name": "隐藏值", "governanceMask": "redact"},
        {"api": "amount", "name": "金额", "governanceMask": "null"},
    ]}]}) == {"pk": "编号", "state": "状态"}


@pytest.mark.parametrize(
    ("widgets", "expected_count", "reads_on_open"),
    [
        (["object_table", "linked_detail", "action_bar"], 3, True),
        (["object_table", "linked_detail", "action_bar", "report_cards"], 5, True),
        (["report_cards"], 2, False),
        (None, None, None),
    ],
)
def test_page_summary_counts_active_widgets_and_cards(widgets, expected_count, reads_on_open):
    from types import SimpleNamespace

    from app.modules.qa.models import CardViz, PageSourceKind, PageStatus, ShareMode
    from app.modules.qa.service import page_full_out

    cards = [
        SimpleNamespace(
            card_key=f"card{index}", title="报表卡片", viz=CardViz.table,
            metric_name=None, metric_version=None, result_cache=None, pending_cr=None,
        )
        for index in range(2)
    ]
    page = SimpleNamespace(
        code="page", name="页面", workshop={"widgets": widgets} if widgets is not None else None,
        owner=SimpleNamespace(name="用户", code="user", dept=None), scope=None,
        source_ref=None, source_kind=PageSourceKind.manual, cards=cards, subscription=None,
        data_as_of=None, last_refresh=None, updated_at=None, refresh={},
        share_mode=ShareMode.private, members=[], share_link=False, allow_export=False,
        status=PageStatus.ok, status_note=None, views=0,
    )
    result = page_full_out(page, deny_cards=True).model_dump(by_alias=True, exclude_none=True)
    assert len(result["cards"]) == 2
    if widgets is None:
        assert "workshopWidgets" not in result
        assert "workshopComponentCount" not in result
        assert "workshopReadsOnOpen" not in result
    else:
        assert result["workshopWidgets"] == widgets
        assert result["workshopComponentCount"] == expected_count
        assert result["workshopReadsOnOpen"] is reads_on_open
