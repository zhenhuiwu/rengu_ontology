"""汇总所有 ORM 模型，供 Alembic autogenerate 和测试建表使用。新模块的 models 在这里 import。"""

from app.common import outbox as _outbox  # noqa: F401
from app.db.base import Base
from app.modules.action import models as _action  # noqa: F401
from app.modules.auto_ontology import models as _build_plan  # noqa: F401
from app.modules.delivery import models as _delivery  # noqa: F401
from app.modules.automation import models as _automation  # noqa: F401
from app.modules.admin import models as _admin  # noqa: F401
from app.modules.admin import operations_models as _operations  # noqa: F401
from app.modules.biz import models as _biz  # noqa: F401
from app.modules.data import models as _data  # noqa: F401
from app.modules.data import quality_models as _quality  # noqa: F401
from app.modules.dynamic import models as _dynamic  # noqa: F401
from app.modules.dynamic import rules_models as _dynamic_rules  # noqa: F401
from app.modules.event import models as _event  # noqa: F401
from app.modules.functions import models as _functions  # noqa: F401
from app.modules.governance import models as _governance  # noqa: F401
from app.modules.integration import models as _integration  # noqa: F401
from app.modules.interfaces import models as _interfaces  # noqa: F401
from app.modules.notifications import models as _notifications  # noqa: F401
from app.modules.ontology import models as _ontology  # noqa: F401
from app.modules.ontology_algebra import overlay_models as _overlay_models  # noqa: F401
from app.modules.ontology_algebra import scenario_models as _scenario_models  # noqa: F401
from app.modules.office import models as _office  # noqa: F401
from app.modules.qa import models as _qa  # noqa: F401
from app.modules.qa import task_models as _qa_tasks  # noqa: F401
from app.modules.qa import quality_trigger_models as _qa_quality_triggers  # noqa: F401
from app.modules.qa import resource_models as _qa_resources  # noqa: F401
from app.modules.qa import goal_models as _qa_goals  # noqa: F401
from app.modules.semantics import models as _semantics  # noqa: F401
from app.modules.static import models as _static  # noqa: F401
from app.modules.static import metric_execution_models as _metric_inputs  # noqa: F401
from app.modules.versioning import models as _versioning  # noqa: F401

from app.modules.qa import queue_models as _assistant_queue  # noqa: F401
from app.modules.models import models as _ml_models  # noqa: F401
from app.modules.integration import protocol_transports as _protocol_transports  # noqa: F401
from app.modules.static import metric_systems as _metric_systems  # noqa: F401

__all__ = ["Base"]
from app.modules.qa import workshop_batch as _workshop_batch  # noqa: F401
