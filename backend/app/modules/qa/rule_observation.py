"""Answer a named rule's status using the same authorized records as the rules page."""
from sqlalchemy import or_, select

from app.common.auth import check_func
from app.common.pagination import PageParams
from app.modules.dynamic.rules_models import Rule, RuleStatus
from app.modules.dynamic.rules_service import RuleService
from app.modules.qa import resource_catalog


async def observe(session, user, reference):
    check_func(user, "rules", "view")
    ids = list(await session.scalars(select(Rule.code).where(
        Rule.status.in_((RuleStatus.published, RuleStatus.changing)),
        or_(Rule.code == reference, Rule.name == reference)).limit(2)))
    if len(ids) != 1:
        return None
    definition = await resource_catalog.definition(session, user, "rules", ids[0])
    rules = RuleService(session, user)
    runs = await rules.schedule_runs(ids[0], PageParams(page=1, size=1))
    hits = await rules.hits(ids[0], PageParams(page=1, size=1), range_="30d")
    rule = await rules.get(ids[0])
    trigger = rule.trigger or {}
    kind = trigger.get("kind", "未配置")
    enabled = "已启用" if trigger.get("enabled") is True else "未启用"
    detail = f"「{rule.name}」v{rule.version} 的{kind}触发{enabled}。"
    if kind == "定时":
        detail += f"计划表达式为 `{trigger.get('cron')}`，时区 {trigger.get('timezone') or 'Asia/Shanghai'}。"
    detail += f"命中输出为{definition['output']}。"
    states = {
        "pending": "待处理", "running": "执行中", "done": "已完成", "partial": "部分完成",
        "completed": "已完成", "succeeded": "成功", "failed": "失败", "skipped": "已跳过", "cancelled": "已取消",
    }
    if runs.items:
        latest = runs.items[0]
        detail += (f"\n\n最近可见的定时运行编号为 {latest['id']}（v{latest['ruleVersion']}），"
                   f"计划时间 {latest['scheduledAt']}，状态为{states.get(latest['state'], latest['state'])}。")
        if latest.get("finishedAt"):
            detail += f"实际结束时间 {latest['finishedAt']}。"
        result = latest.get("result") or {}
        counts = [f"{label} {result[key]} 条" for key, label in (("alerts", "告警"), ("notifications", "通知"))
                  if type(result.get(key)) is int]
        if counts:
            detail += "本次运行产生" + "、".join(counts) + "。"
    elif kind == "定时":
        detail += "\n\n当前身份下没有可见的定时运行回执。"
    detail += f"\n\n近 30 天当前可见的命中记录共 {hits.total} 条。"
    return {"card":"text","text":detail,"canPin":False,"definition":{"ids":["rules:"+ids[0]]},
            "sourceLabel":"已发布规则、规则运行与命中记录"}
