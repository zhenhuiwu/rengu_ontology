from app.modules.qa.discovery_answer import Reply, answer_table_record, table


def test_grouped_table_uses_the_single_cited_result_and_declared_numeric_measure():
    record = {
        "tool": "query_objects",
        "arguments": {"groupBy": ["region_id"], "aggregates": [{"op": "sum", "field": "amount", "name": "sales"}]},
        "result": {"rows": [{"region_id": "001", "sales": "2.50"}], "total": 8},
    }
    question = "请按区域汇总销售额并解释差异"
    reply = Reply(kind="answer", basis="data", text="按区域汇总结果如下。", evidence=[1])
    assert answer_table_record(question, reply, [record]) is record
    assert answer_table_record("只用文字回答", reply.model_copy(update={"table_from": 1}), [record]) is None
    two_sources = reply.model_copy(update={"evidence": [1, 2]})
    assert answer_table_record(question, two_sources, [record, {**record, "tool": "query_object_set"}]) is None
    assert answer_table_record(question, reply, [{**record, "error": {"code": "UNAVAILABLE"}}]) is None
    assert answer_table_record(question, reply, [{**record, "result": {"rows": [{"other": "001", "sales": 2}]}}]) is None
    output = table(record["result"], question, record)
    assert output["items"] == [{"region_id": "001", "sales": "2.50"}]
    assert output["columns"] == [
        {"key": "region_id", "title": "region_id"},
        {"key": "sales", "title": "sales", "align": "right", "dataType": "number"},
    ]
    assert output["summary"] == "本页1行 / 共8行"


def test_scalar_discovery_metric_is_clickable_without_explicit_table_request():
    query = {"metricVersion": "v2", "snapshot": True, "period": "none", "groupBy": [], "filters": {}}
    record = {"tool": "query_metric", "result": {
        "id": "metric-id", "metricName": "未完成占比", "exactMetricQuery": query,
        "rows": [{"date": "当前", "value": "0.20"}], "total": 1,
    }}
    question = "当前未完成占比是多少？"
    reply = Reply(kind="answer", basis="data", text="当前未完成占比为 20%。", evidence=[1])
    assert answer_table_record(question, reply, [record]) is record
    assert answer_table_record("只用文字回答", reply, [record]) is None
    output = table(record["result"], question, record)
    assert output["columns"] == [{"key": "value", "title": "未完成占比", "align": "right", "dataType": "number"}]
    assert output["items"] == [{"value": "0.20", "metricDrillKey": {"date": "当前", "dimensions": {}}}]
    assert output["metricDrill"]["value"] == {"metricId": "metric-id", "query": query, "dimensions": {}}


def test_grouped_discovery_metric_keeps_exact_query_and_row_identity():
    query = {"metricVersion": "v5", "releaseVersion": "release-ver", "snapshot": False,
             "period": "month", "days": 30, "at": "2026-11-20T23:59:59+08:00",
             "groupBy": ["bucket"], "filters": {"status": ["open"]}}
    result = {
        "id": "metric-id", "metricName": "未完成占比", "exactMetricQuery": query, "total": 1,
        "dimensions": [{"id": "bucket", "type": "decimal", "label": "区间"}],
        "rows": [{"date": "2026-11-01", "value": "0.20", "dimensions": {"bucket": "0.000000000000123456789"}}],
    }
    output = table(result, "按区间查走势", {"tool": "query_metric", "result": result})
    assert output["metricDrill"]["value"] == {"metricId": "metric-id", "query": query, "dimensions": {"bucket": "dimension.bucket"}}
    assert output["items"][0]["metricDrillKey"] == {
        "date": "2026-11-01", "dimensions": {"bucket": "0.000000000000123456789"},
    }
