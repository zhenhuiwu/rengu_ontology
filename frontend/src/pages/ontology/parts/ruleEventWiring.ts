interface Rule { id: string; objKind: string; trigger: { eventId?: string; enabled?: boolean } }
interface Event { id: string; objKind: string; subscriptions?: { name: string; kind: string; ruleId: string | null; status: string }[] }
export function ruleEventWiring(rule: Rule, event?: Event, historical = false) {
  if (historical) return null;
  if (!rule.trigger.eventId) return { title: '尚未选择事件', type: 'warning' as const };
  if (!event) return { title: '无法确认事件接线', type: 'warning' as const };
  if (event.objKind !== rule.objKind) return { title: '事件与规则对象不一致', type: 'warning' as const };
  if (!event.subscriptions) return { title: '订阅信息尚未取得', type: 'info' as const };
  const matches = event.subscriptions.filter(sub => sub.kind === '规则' && sub.ruleId === rule.id);
  const enabled = matches.filter(sub => sub.status === '启用');
  if (!enabled.length) return { title: matches.length ? '对应规则订阅未启用' : '缺少规则订阅接线', type: 'warning' as const };
  if (enabled.length > 1) return { title: '存在多条规则订阅', type: 'warning' as const };
  if (rule.trigger.enabled === false) return { title: '规则触发未启用', type: 'info' as const };
  return null;
}
