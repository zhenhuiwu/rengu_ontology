"""审计（EXTENSION POINT (PDE)）。

业务模块在“写操作成功”或“被拒绝”时调用：

    await audit(session, user, action="ontology.release.publish", target="v2026.10.4", result="成功")

签名定死，PDE 实现时写入只追加的 sys_audit_log（与业务写入同一事务），并支持 cursor 分页查询。
现在的桩实现只打日志。
"""

import logging
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.auth import CurrentUser

AuditResult = Literal["成功", "失败", "拒绝"]
_log = logging.getLogger("app.audit")


_ACTION_LABELS: dict[str, str] = {
    "qa.page.create": "新建页面",
    "qa.page.workshop": "更新操作页",
    "qa.page.rename": "重命名页面",
    "qa.page.delete": "删除页面",
    "qa.page.pin": "固定问数卡片",
    "qa.page.pin_viz": "固定图表卡片",
    "qa.page.pin_metric": "固定指标卡片",
    "qa.page.cards": "更新页面卡片",
    "qa.page.subscription.dispatch": "派发页面订阅",
    "qa.page.subscription.due": "触发页面订阅",
    "qa.objects.export": "导出对象数据",
    "qa.turn.export": "导出问数结果",
    "qa.scenario.create": "新建推演方案",
    "qa.scenario.edit": "编辑推演方案",
    "qa.scenario.clone": "复制推演方案",
    "qa.scenario.submit": "提交推演批次",
    "qa.scenario.import": "导入推演方案",
    "qa.cert.create": "新建认证问答",
    "qa.cert.certify": "认证问答",
    "qa.cert.toggle": "启停认证问答",
    "qa.cert.variants": "更新问答变体",
    "qa.freq.certify": "高频问转为认证",
    "qa.feedback.ignore": "忽略问数反馈",
    "qa.feedback.reopen": "重开问数反馈",
    "qa.eval.gate.run": "运行核心评测",
    "qa.eval.gate.save": "保存评测门槛",
    "qa.eval.expectation.save": "保存评测基线",
    "qa.eval.question.create": "新增评测题目",
    "qa.eval.cancel": "取消评测运行",
    "qa.eval.resume": "恢复评测运行",
}


async def audit(
    session: AsyncSession,
    user: CurrentUser | None,
    *,
    action: str,
    target: str,
    result: AuditResult = "成功",
    detail: dict[str, Any] | None = None,
) -> None:
    _log.info("audit actor=%s action=%s target=%s result=%s", user and user.name, action, target, result)
    if not isinstance(session, AsyncSession):
        return
    from app.core.request_id import get_client_ip
    from app.modules.admin.repo import insert_audit

    actor = f"{user.name}（{user.id}）" if user else "系统"
    ip = str(session.info.get("client_ip") or get_client_ip() or "")[:64]
    label = _ACTION_LABELS.get(str(action), str(action))
    await insert_audit(
        session,
        actor=actor[:256],
        action=label[:64],
        target=str(target)[:512],
        ip=ip,
        result=result,
        created_by=user.id if user else None,
    )
