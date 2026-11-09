/**
 * 动作类型 / 事件类型页面用到的抽屉解析（规则、动作执行（kind = action，ACT- 编号）、事件）。
 * 由 objectRegistry.ts 的 RESOLVERS 展开引入；这里只新增 kind，不改已有 kind。
 * 动作执行（kind = action）：dynamic 开关开着时读 GET /api/ontology/v1/action-runs/{id}（dynamic 的接口），按编号缓存；
 * 事件：action 开关开着时读 GET /api/ontology/v1/events/{id}，仅后台不可达时回退；加载 / 业务错误显示状态。规则仍读 mock。
 */
import { reactive } from 'vue';
import { formatDateTime } from '@/utils/dateTime';
import { eventOutcomeText } from '@/utils/eventOutcome';
import type { ObjView } from './objectRegistry';
import { actionApi, dynamicApi, getEvent, eventTypes, type EventRecord } from '@/api/action';
import { currentApiContext } from '@/api/http';
import { backend, fallBackIfDown } from '@/api/fallback';
import type { ActionRun } from '@/mock/actionEvent';
import { RULES, ALERTS } from '@/mock/dynamic';
import { runById, actionTypeById, eventById, eventTypeById, ACTION_TYPES, RULE_ACTION, ruleConfirmer, extSystemOf, UNKNOWN_FOLLOWUP, type RunStatus } from '@/mock/actionEvent';

const runColor = (s: RunStatus): NonNullable<ObjView['status']>['color'] =>
  s === '失败' ? 'error' : s === '结果未知' || s === '待确认' ? 'warning' : 'default';
const runText = (s: RunStatus) => (s === '结果未知' ? '结果未知 · 待对账' : s);
const evColor = (o: EventRecord['outcome']): NonNullable<ObjView['status']>['color'] =>
  o === '投递失败' ? 'error' : o === '待投递' ? 'warning' : 'default';
const addSec = (t: string, s: number) => {
  const d = new Date(t.replace(' ', 'T') + '+08:00');
  d.setSeconds(d.getSeconds() + s);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};

/* inflight 不做成响应式，避免在 computed 里写响应式状态 */
type RealRun = ActionRun & { action?: string; typeVersion?: string; system?: string; log?: ObjView['timeline'] };
const RUN_KEYS = ['id', 'typeId', 'action', 'typeVersion', 'system', 'log', 'at', 'initiator', 'confirmer', 'approver', 'source', 'objKind', 'objId', 'objLabel', 'summary', 'status', 'ms', 'code', 'retries', 'idemKey', 'ruleId', 'alertId', 'extRef', 'reconcile'];
const realRuns = reactive<Record<string, RealRun | { error: string }>>({});
const inflight = new Set<string>();
function toRun(r: Record<string, unknown>): RealRun {
  const o = Object.fromEntries(RUN_KEYS.filter((k) => r[k] !== null && r[k] !== undefined).map((k) => [k, r[k]])) as Record<string, unknown>;
  // 动作中心记录的 source 是对象 {type, …}，动作类型页执行记录是原文字符串
  if (o.source && typeof o.source === 'object') o.source = (o.source as { type?: string }).type ?? '';
  o.ms ??= 0; o.retries ??= 0; o.code ??= ''; o.confirmer ??= ''; o.summary ??= r.params ?? '';
  return o as unknown as ActionRun;
}
function runOf(id: string): RealRun | { error: string } | undefined {
  if (!dynamicApi.isReal() || backend.down) return runById(id);
  const { ontologyId, demoAs, previewAs, ver } = currentApiContext();
  const key = JSON.stringify([ontologyId, demoAs, previewAs, ver, id]);
  if (key in realRuns) return realRuns[key];
  if (!inflight.has(key)) {
    inflight.add(key);
    dynamicApi.get<Record<string, unknown>>(`/action-runs/${encodeURIComponent(id)}`, { readonlyParams: false, query: { ver, previewAs }, headers: { 'X-Demo-As': demoAs ?? '', 'X-Ontology-Id': ontologyId ?? '' } }).then(
      (r) => { realRuns[key] = toRun(r); },
      (e) => { if (!fallBackIfDown(e)) realRuns[key] = { error: e instanceof Error ? e.message : '读取动作执行失败' }; },
    ).finally(() => inflight.delete(key));
  }
  return undefined;
}

const realEvents = reactive<Record<string, EventRecord | { error: string }>>({});
const eventInflight = new Map<string, symbol>();
const eventKey = (id: string) => {
  const { ontologyId, demoAs, previewAs, ver } = currentApiContext();
  return JSON.stringify([ontologyId, demoAs, previewAs, ver, id]);
};
/** Re-read the authoritative event DTO; delivery pages cannot determine the whole event outcome. */
export async function refreshEventObject(id: string, selected: () => boolean = () => true) {
  if (!actionApi.isReal() || backend.down) return;
  const key = eventKey(id), token = Symbol(); eventInflight.set(key, token);
  const current = () => selected() && key === eventKey(id) && eventInflight.get(key) === token;
  try { const ev = await getEvent(id); if (current()) realEvents[key] = ev; }
  catch (e) { if (current() && !fallBackIfDown(e)) realEvents[key] = { error: e instanceof Error ? e.message : '读取事件失败' }; }
  finally { if (eventInflight.get(key) === token) eventInflight.delete(key); }
}
function eventOf(id: string): EventRecord | { error: string } | undefined {
  if (!actionApi.isReal() || backend.down) return eventById(id);
  const key = eventKey(id);
  if (key in realEvents) return realEvents[key];
  if (!eventInflight.has(key)) void refreshEventObject(id);
  return undefined;
}

export const ACTION_EVENT_RESOLVERS: Record<string, (id: string) => ObjView | null> = {
  // 规则（R-xxx / SM-ORD）
  rule(id) {
    const r = RULES[id];
    if (!r) return null;
    const act = RULE_ACTION[id] ? actionTypeById(RULE_ACTION[id]) : undefined;
    const actText = act ? `生成“${act.name}”，待 ${ruleConfirmer(id)} 确认后提交` : '仅生成告警（不绑定动作）';
    const manual = ACTION_TYPES.filter((a) => a.usedBy.includes(id) && a.id !== act?.id).map((a) => a.name);
    const alerts = ALERTS.filter((a) => a.ruleId === id);
    return {
      kind: 'rule', kindLabel: '规则', id: r.id, title: r.name, code: r.id,
      status: { text: '运行中', color: 'default' },
      brief: [{ label: '触发', value: r.trigger }, { label: '条件', value: r.condition }, { label: '执行', value: r.schedule }, { label: '命中后', value: act ? `生成“${act.name}”（待确认）` : '仅生成告警' }],
      fields: [
        { label: '规则编号', value: r.id }, { label: '触发方式', value: r.trigger },
        { label: '执行计划', value: r.schedule }, { label: '条件', value: r.condition }, { label: '去重', value: r.dedupe },
        { label: '命中后动作', value: actText },
        { label: '处理告警时可用', value: manual.join('、') || '—' },
        { label: '近期告警', value: `${alerts.length} 条（待处理 ${alerts.filter((a) => a.status === '待处理').length}）` },
      ],
      timeline: alerts.slice(0, 24).map((a) => ({
        time: a.triggeredAt, text: `命中 ${a.objLabel}`, desc: `${a.value}（阈值 ${a.threshold}）· ${a.status}`,
        status: a.status === '待处理' ? 'warn' : 'done',
      })),
      related: r.metric ? [{ kind: 'metric', id: r.metric, label: r.metric === 'gmv' ? '销售额（不含税）' : '毛利率', note: '规则使用的指标' }] : undefined,
    };
  },
  // 动作执行（ACT-YYYYMMDD-NNNN，与动作中心编号一致）
  action(id) {
    const run = runOf(id);
    if (!run || 'error' in run) {
      if (!dynamicApi.isReal() || backend.down) return null;
      const text = run ? run.error : '正在加载动作执行详情';
      return { kind: 'action', kindLabel: '动作执行', id, title: run ? '动作执行加载失败' : '动作执行加载中', code: id,
        status: { text: run ? '加载失败' : '加载中', color: run ? 'error' : 'processing' },
        brief: [{ label: '状态', value: text }], fields: [{ label: '状态', value: text }] };
    }
    if (dynamicApi.isReal()) {
      const related: NonNullable<ObjView['related']> = [];
      if (run.objKind && run.objId) related.push({ kind: run.objKind, id: run.objId, label: run.objLabel, note: '动作目标' });
      if (run.ruleId) related.push({ kind: 'rule', id: run.ruleId, label: run.ruleId, note: '发起规则' });
      return {
        kind: 'action', kindLabel: '动作执行', id: run.id, title: run.action ?? run.typeId, code: run.id,
        status: { text: runText(run.status), color: runColor(run.status) },
        brief: [{ label: '动作', value: run.action ?? run.typeId }, { label: '发起人', value: run.initiator }, { label: '结果', value: runText(run.status) }],
        fields: [
          { label: '动作类型', value: run.typeId },
          { label: '发起人', value: run.initiator }, { label: '确认人', value: run.confirmer || '—' },
          { label: '来源', value: run.source },
          { label: '目标对象', value: run.objLabel }, { label: '参数摘要', value: run.summary },
          { label: '外部系统', value: run.system ?? '—' }, { label: '幂等键', value: run.idemKey ?? '—' },
          { label: '返回', value: run.code || '—' }, { label: '自动重试', value: String(run.retries) },
          { label: '时间', value: formatDateTime(run.at) }, { label: '关联告警', value: run.alertId ?? '—' },
        ],
        timeline: run.log ?? [], related,
      };
    }
    const a = actionTypeById(run.typeId);
    if (!a) return null;
    const sys = extSystemOf(a);
    const st = run.status;
    const tl: ObjView['timeline'] = [];
    if (run.ruleId) tl.push({ time: run.at, text: `规则 ${run.ruleId} 命中，生成动作`, desc: run.summary, status: 'done' });
    else tl.push({ time: run.at, text: `${run.initiator} 发起（${run.source}）`, desc: run.summary, status: 'done' });
    if (run.ruleId) {
      if (st === '待确认') { tl.push({ time: addSec(run.at, 0), text: `待确认（确认人 ${run.confirmer}）`, desc: '规则生成的动作不会直接执行，需确认人确认后才提交', status: 'warn' }); }
      else if (st === '已撤回') { tl.push({ time: addSec(run.at, 300), text: `${run.confirmer} 撤回`, desc: '未提交，未写回外部系统', status: 'done' }); }
      else tl.push({ time: addSec(run.at, 120), text: `${run.confirmer} 确认提交`, status: 'done' });
    }
    const base = run.ruleId ? 120 : 0;
    const condFail = st === '失败' && !sys;
    if (st !== '待确认' && st !== '已撤回') {
      tl.push({ time: addSec(run.at, base), text: condFail ? `提交条件未通过：${run.code}` : '提交条件校验通过', status: condFail ? 'error' : 'done' });
      if (run.approver) tl.push({ time: addSec(run.at, base + 1), text: st === '审批中' ? `审批中（${run.approver}）` : `${run.approver} 审批通过`, desc: a.approval, status: 'done' });
      if (st !== '审批中' && !condFail) {
        if (sys) {
          const t0 = base + 2;
          tl.push({ time: addSec(run.at, t0), text: `调用 ${sys.name}（${sys.id}）`, desc: `${a.endpoint} · 幂等键 ${run.idemKey}`, status: 'done' });
          if (st === '失败') {
            tl.push({ time: addSec(run.at, t0 + 1), text: `外部明确返回失败：${run.code}`, status: 'error' });
            if (run.retries) tl.push({ time: addSec(run.at, t0 + 8), text: `按同一幂等键自动重试 ${run.retries} 次，仍失败`, desc: sys.retry, status: 'error' });
            else tl.push({ time: addSec(run.at, t0 + 1), text: '未自动重试', desc: sys.retry, status: 'error' });
          }
          if (st === '成功' && run.retries) tl.push({ time: addSec(run.at, t0 + 1), text: '首次 HTTP 503 明确失败，按同一幂等键自动重试', desc: sys.retry, status: 'done' });
          if (st === '结果未知' || st === '已对账') {
            const t1 = t0 + Math.round(run.ms / 1000);
            tl.push({ time: addSec(run.at, t1), text: `超时 ${sys.timeoutMs / 1000} 秒未响应：记为结果未知，不重试`, desc: '对方可能已处理，重试可能造成重复写回', status: 'unknown' });
            tl.push({ time: addSec(run.at, t1 + 1), text: UNKNOWN_FOLLOWUP, desc: `幂等键 ${run.idemKey}`, status: st === '结果未知' ? 'unknown' : 'done' });
            if (st === '已对账') tl.push({ time: addSec(run.at, t1 + 1800), text: '已对账', desc: run.reconcile, status: 'done' });
          }
        }
        if (st === '成功' || st === '已对账') tl.push({ time: addSec(run.at, base + 4), text: '本体编辑已提交，产生事件 ActionExecuted', desc: run.extRef ? `外部单号 ${run.extRef}` : undefined, status: 'done' });
      }
    }
    const related: NonNullable<ObjView['related']> = [];
    if (run.objKind) related.push({ kind: run.objKind, id: run.objId, label: run.objLabel, note: `动作目标（${a.target}）` });
    if (run.ruleId) related.push({ kind: 'rule', id: run.ruleId, label: `${run.ruleId} ${RULES[run.ruleId]?.name ?? ''}`.trim(), note: '发起规则' });
    return {
      kind: 'action', kindLabel: '动作执行', id: run.id, title: `${a.name} · ${run.objLabel}`, code: run.id,
      status: { text: runText(st), color: runColor(st) },
      brief: [{ label: '动作', value: a.name }, { label: '发起人', value: run.initiator }, { label: '确认人', value: run.confirmer }, { label: '结果', value: runText(st) }],
      fields: [
        { label: '动作类型', value: `${a.name}（${a.api}）` },
        { label: '发起人', value: run.initiator }, { label: '确认人', value: run.confirmer },
        { label: '来源', value: run.source },
        { label: '目标对象', value: `${a.target} · ${run.objLabel}` }, { label: '参数摘要', value: run.summary },
        { label: '外部系统', value: sys ? `${sys.name}（${sys.id}）` : a.system }, { label: '幂等键', value: run.idemKey },
        { label: '返回', value: run.code }, { label: '自动重试', value: run.retries ? `${run.retries} 次（外部明确失败）` : '0 次' },
        { label: '时间', value: formatDateTime(run.at) }, { label: '关联告警', value: run.alertId ?? '—' },
      ],
      timeline: tl,
      related: related.length ? related : undefined,
    };
  },
  // 事件（EV-xxx）
  event(id) {
    const ev = eventOf(id);
    if (!ev || 'error' in ev) {
      if (!actionApi.isReal() || backend.down) return null;
      const text = ev ? ev.error : '正在加载事件详情';
      return { kind: 'event', kindLabel: '事件', id, title: ev ? '事件详情加载失败' : '事件详情加载中', code: id,
        status: { text: ev ? '加载失败' : '加载中', color: ev ? 'error' : 'processing' },
        brief: [{ label: '状态', value: text }], fields: [{ label: '状态', value: text }] };
    }
    if (actionApi.isReal()) {
      const type = eventTypes().find((t) => t.id === ev.typeId);
      const outcomeText = eventOutcomeText(ev);
      const fields = [
        { label: '事件类型', value: type?.name ?? ev.typeId }, { label: '发生时间', value: formatDateTime(ev.at) },
        { label: '对象', value: ev.objLabel }, { label: '载荷摘要', value: ev.summary },
        { label: '去重键', value: ev.dedupKey }, { label: '投递结果', value: outcomeText },
        { label: '处理延迟', value: ev.latencyMs == null ? '未知（尚无处理记录）' : `${ev.latencyMs} 毫秒` },
        ...(ev.ingestedAt ? [{ label: '接收时间', value: formatDateTime(ev.ingestedAt) }, { label: '生产来源', value: ev.source ?? '未知' }, { label: '本体版本', value: ev.ontologyVersion ?? '未知' }, { label: '追踪编号', value: ev.traceId ?? '—' }] : []),
      ];
      return {
        kind: 'event', kindLabel: '事件', id: ev.id, title: type?.name ?? ev.typeId, code: ev.id,
        status: { text: outcomeText, color: evColor(ev.outcome) }, brief: fields.slice(0, 4), fields,
        timeline: [{ time: ev.at, text: '事件记录', desc: outcomeText, status: ev.outcome === '投递失败' ? 'error' : ev.outcome === '待投递' ? 'warn' : 'done' }],
        related: ev.objKind && ev.objId ? [{ kind: ev.objKind, id: ev.objId, label: ev.objLabel, note: '事件对象' }] : [],
      };
    }
    const t = eventTypeById(ev.typeId);
    if (!t) return null;
    const tl: ObjView['timeline'] = [
      { time: ev.at, text: `接收（${t.sourceRef}）`, status: 'done' },
      { time: addSec(ev.at, 0), text: ev.outcome === '已去重' ? `去重命中，丢弃（${t.dedupKey}，${t.dedupWindow}）` : '去重检查通过', status: 'done' },
    ];
    if (ev.outcome !== '已去重') tl.push({ time: addSec(ev.at, 1), text: ev.outcome === '投递失败' ? '投递失败，3 次重试后进入死信队列' : ev.outcome === '部分投递' ? `投递 ${ev.subscribers} 个订阅方，1 个超时待重试` : `投递 ${ev.subscribers} 个订阅方`,
      status: ev.outcome === '投递失败' ? 'error' : 'done' });
    const related: NonNullable<ObjView['related']> = [];
    if (ev.objKind) related.push({ kind: ev.objKind, id: ev.objId, label: ev.objLabel, note: `事件对象（${t.object}）` });
    if (t.ruleId) related.push({ kind: 'rule', id: t.ruleId, label: `${t.ruleId} ${RULES[t.ruleId].name}`, note: '产生该事件的规则' });
    return {
      kind: 'event', kindLabel: '事件', id: ev.id, title: t.name, code: ev.id,
      status: { text: ev.outcome, color: evColor(ev.outcome) },
      brief: [{ label: '事件类型', value: t.name }, { label: '时间', value: formatDateTime(ev.at) }, { label: '对象', value: ev.objLabel }, { label: '结果', value: ev.outcome }],
      fields: [
        { label: '事件类型', value: `${t.name}（${t.api}）` }, { label: '来源', value: `${t.source} · ${t.sourceRef}` },
        { label: '发生时间', value: formatDateTime(ev.at) }, { label: '处理延迟', value: `${ev.latencyMs} 毫秒` },
        { label: '对象', value: `${t.object} · ${ev.objLabel}` }, { label: '载荷摘要', value: ev.summary },
        { label: '去重键', value: ev.dedupKey }, { label: '投递结果', value: ev.outcome },
      ],
      timeline: tl,
      related: related.length ? related : undefined,
    };
  },
};
