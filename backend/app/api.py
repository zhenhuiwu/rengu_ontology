"""路由挂载。前缀按分组：/api/<group>/v1（PDE api-index v0.2）。代码目录按模块，挂载按分组。

| 模块目录          | 分组前缀            | 负责人            |
|-------------------|---------------------|-------------------|
| versioning/static | /api/ontology/v1    | 本体小白 / 静态   |
| dynamic/action/event | /api/ontology/v1 | 动态 / Palantir   |
| qa                | /api/qa/v1          | 问数调研员        |
| data              | /api/data/v1        | 待定（数据连接）  |
| integration       | /api/data/v1（/ext-systems、/writeback-calls；不在 ontology 下开路由） | Palantir专家 |
| biz               | /api/biz/v1         | 待定（演示业务数据：门店/商品/订单） |

每个分组路由都挂全局只读守卫（app.common.context.readonly_guard）：带 ?ver / ?previewAs 的写请求 403。
| admin             | /api/admin/v1       | PDE（用户、角色、API Key、配置、审计） |
"""

from fastapi import APIRouter, FastAPI

from app.common.auth import ApiKeyGuardDep, OntologyGuardDep
from app.common.context import ReadonlyGuardDep
from app.core.config import api_prefix
from app.modules.action.router import router as action_router
from app.modules.automation.router import router as automation_router
from app.modules.agent.router import router as agent_router
from app.modules.admin.api_keys import router as api_keys_router
from app.modules.admin.login import router as login_router
from app.modules.admin.operations import router as operations_router
from app.modules.admin.router import router as admin_router
from app.modules.auto_ontology.assistant import router as assistant_router
from app.modules.biz.router import router as biz_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.data.router import router as data_router
from app.modules.delivery.router import router as delivery_router
from app.modules.data.governed_router import router as governed_router
from app.modules.data import external_mirror as _external_mirror  # noqa: F401 -- register mirror routes
from app.modules.data import mirror_history as _mirror_history  # noqa: F401
from app.modules.data import mirror_scheduler as _mirror_scheduler  # noqa: F401 -- register scheduler status
from app.modules.data import cdc_router as _cdc_router  # noqa: F401 -- register CDC control routes
from app.modules.data import binding_health as _binding_health  # noqa: F401 -- register sync diagnostics
from app.modules.dynamic.router import router as dynamic_router
from app.modules.event.ingress import router as internal_event_router
from app.modules.event.router import router as event_router
from app.modules.functions.evals import router as function_evals_router
from app.modules.functions.router import router as functions_router
from app.modules.integration.protocol_transports import router as connectors_router
from app.modules.integration.router import router as integration_router
from app.modules.data.iotdb_source import router as iotdb_router
from app.modules.data.dynamic_pointer import router as dynamic_pointer_router
from app.modules.models.router import router as models_router
from app.modules.static.metric_systems import ontology_router as metric_systems_ontology_router
from app.modules.static.metric_systems import qa_router as metric_systems_qa_router
from app.modules.interfaces.router import router as interfaces_router
from app.modules.interfaces.rules import router as interface_rules_router
from app.modules.machine.router import router as machine_router
from app.modules.notifications.router import router as notifications_router
from app.modules.notifications.router import settings_router as notification_settings_router
from app.modules.ontology_algebra.instance_graph import router as qa_instance_graph_router
from app.modules.ontology_algebra.instance_graph_actions import router as qa_instance_graph_actions_router
from app.modules.ontology_algebra.router import ontology_ir_router, qa_algebra_router
from app.modules.ontology_algebra.scenarios_api import router as qa_scenarios_router
from app.modules.ontology.router import router as workspace_router
from app.modules.qa.router import router as qa_router
from app.modules.qa.task_router import router as qa_task_router
from app.modules.qa.workbench_router import router as qa_workbench_router
from app.modules.qa.workshop_actions import router as qa_workshop_actions_router
from app.modules.qa.metric_drill_actions import router as qa_metric_drill_actions_router
from app.modules.qa.workshop_origin import router as qa_workshop_origin_router
from app.modules.qa.workshop_reads import router as qa_workshop_reads_router
from app.modules.qa.message_queue import router as assistant_queue_router
from app.modules.qa.eval.router import router as qa_eval_router
from app.modules.static.router import router as static_router
from app.modules.semantics.router import router as semantics_router
from app.modules.static.metric_execution_api import router as metric_execution_router
from app.modules.static.definition_delete import data_router as data_delete_router
from app.modules.static.definition_delete import router as definition_delete_router
from app.modules.versioning.router import router as versioning_router

MOUNTS: list[tuple[str, APIRouter]] = [
    ("ontology", workspace_router),
    ("ontology", assistant_router),
    ("ontology", delivery_router),
    ("ontology", notifications_router),
    ("ontology", versioning_router),
    ("ontology", static_router),
    ("ontology", ontology_ir_router),
    ("ontology", semantics_router),
    ("ontology", interfaces_router),
    ("ontology", interface_rules_router),
    ("ontology", dynamic_router),
    ("ontology", action_router),
    ("ontology", automation_router),
    ("ontology", event_router),
    ("ontology", functions_router),
    ("ontology", function_evals_router),
    ("ontology", models_router),
    ("ontology", metric_systems_ontology_router),
    ("ontology", machine_router),
    ("qa", qa_router),
    ("qa", metric_systems_qa_router),
    ("qa", qa_algebra_router),
    ("qa", qa_instance_graph_router),
    ("qa", qa_instance_graph_actions_router),
    ("qa", qa_scenarios_router),
    ("qa", qa_task_router),
    ("qa", qa_workbench_router),
    ("qa", qa_workshop_origin_router),
    ("qa", qa_workshop_reads_router),
    ("qa", qa_workshop_actions_router),
    ("qa", qa_metric_drill_actions_router),
    ("qa", assistant_queue_router),
    ("qa", qa_eval_router),
    ("qa", metric_execution_router),
    ("data", data_router),
    ("data", governed_router),
    # Colon & sub-path connector routes (e.g. /ext-systems/{sys_code}:discover-mcp-tools, :import-mcp-tools)
    # must precede integration_router's catch-all POST /ext-systems/{sys_id}.
    ("data", connectors_router),
    ("data", integration_router),  # integration 只挂 data（action-event-api.md:140、:168）
    ("data", iotdb_router),
    ("data", dynamic_pointer_router),
    ("biz", biz_router),
    ("biz", dashboard_router),  # 首页看板 /dashboard/kpis、/stores/ranking（PDE）
    ("admin", admin_router),
    ("admin", operations_router),
    ("admin", api_keys_router),
    ("admin", notification_settings_router),
]


def include_routers(app: FastAPI) -> None:
    app.include_router(login_router, prefix=api_prefix("auth"))
    app.include_router(agent_router, prefix=api_prefix("agent"))
    # Colon routes must precede existing /{id} readers.
    for group, deletion in (("ontology", definition_delete_router), ("data", data_delete_router)):
        app.include_router(deletion, prefix=api_prefix(group), dependencies=[ReadonlyGuardDep, ApiKeyGuardDep, OntologyGuardDep])
    for module, router in MOUNTS:
        app.include_router(
            router,
            prefix=api_prefix(module),
            dependencies=[ReadonlyGuardDep, ApiKeyGuardDep, OntologyGuardDep],
        )
    app.include_router(internal_event_router, prefix="/internal/v1", dependencies=[ReadonlyGuardDep])
