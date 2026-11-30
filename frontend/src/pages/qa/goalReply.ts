import type { AcceptanceResult } from '@/api/goals';
import type { ReadTask } from '@/api/qaTasks';
import { formatDateTime } from '@/utils/dateTime';

type RecordValue = Record<string, unknown>;

function record(value: unknown): RecordValue {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : {};
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function results(value?: AcceptanceResult): AcceptanceResult[] {
  return value ? [value, ...(value.children || []).flatMap(results)] : [];
}

function observedNames(task: ReadTask): Map<string, string> {
  const names = new Map<string, string>();
  for (const labelMap of [task.goalRuntime?.pendingScopeLabels, task.goalRuntime?.suggestedScopeLabels]) {
    if (!labelMap) continue;
    for (const group of Object.values(labelMap)) {
      for (const [id, name] of Object.entries(group || {})) {
        if (text(id) && text(name)) names.set(text(id), text(name));
      }
    }
  }
  const observations = results(task.goalRuntime?.lastAcceptance).map(item => record(item.evidence));
  observations.push(record(record(task.officeGoal).plannedObservation), record(record(task.officeGoal).planningObservation));
  observations.push(...(task.officeGoal?.memberSearches || []).map(record));
  for (const step of task.steps) {
    if (step.state === 'completed' && (step.goalRevision == null || step.goalRevision === task.goalRevision)) {
      observations.push(record(step.result), record(step.result?.observed));
    }
  }
  for (const observation of observations) {
    for (const key of ['assets', 'items']) {
      const rows = observation[key];
      if (!Array.isArray(rows)) continue;
      for (const raw of rows) {
        const row = record(raw);
        if (text(row.id) && text(row.name)) names.set(text(row.id), text(row.name));
      }
    }
  }
  return names;
}

export function approvalOperations(task: ReadTask): { id: string; title: string; detail: string }[] {
  const names = observedNames(task);
  const writeTools = ['office_operation', 'execute_action', 'run_rule', 'start_automation'];
  const officeLabels: Record<string, string> = {
    open_ticket: '建立维修工单', assign_ticket: '指派维修人', raise_priority: '提高优先级', close_ticket: '验收后关闭工单',
  };
  const oldOffice = !task.goalRuntime ? task.officeGoal : null;
  const steps = task.goalRuntime?.plan?.steps || (oldOffice?.plan?.steps || []).map(step => ({
    id: step.id,
    name: officeLabels[step.operation] || '处理维修工单',
    tool: 'office_operation',
    arguments: { ...step, priority: step.priority || oldOffice?.plan?.priority } as Record<string, unknown>,
  }));
  const writes = steps.filter(step => writeTools.includes(step.tool));
  return (writes.length ? writes : steps).map(step => {
    const args = step.arguments;
    const target = text(args.assetId) || text(args.objectId);
    const assignee = text(args.assignee);
    const priority = { low: '低优先级', normal: '普通优先级', high: '高优先级' }[text(args.priority)];
    const detail = [
      target ? names.get(target) || target : '',
      assignee ? `维修人 ${names.get(assignee) || assignee}` : '',
      oldOffice && text(args.title) ? `工单 ${text(args.title)}` : '',
      step.tool === 'office_operation' && ['open_ticket', 'raise_priority'].includes(text(args.operation)) ? priority : '',
    ].filter(Boolean).join(' · ');
    return { id: step.id, title: step.name, detail };
  });
}

export function goalAnswer(task: ReadTask): string {
  if (task.state !== 'completed' || task.evidenceUnavailable) return '';
  return text(task.conclusion?.aiExplanation) || text(task.conclusion?.text) || text(task.conclusion?.summary);
}

export function goalReadWait(task: ReadTask): string {
  if (task.state !== 'waiting_action' || task.evidenceUnavailable || task.goalRuntime?.cancelRequested) return '';
  const phase = task.goalRuntime?.phase;
  if (phase === 'waiting_effect_observation') {
    return task.nextWakeAt ? `等待新的业务观测，预计 ${formatDateTime(task.nextWakeAt)} 自动核对原动作。` : '等待新的业务观测后自动核对原动作。';
  }
  if (phase !== 'read_rate_limited') return '';
  const operation = { read: '读取', model: '模型调用', tool: '工具调用' }[task.budget?.throttleKind || 'read'];
  const next = task.nextWakeAt || task.budget?.nextAvailableAt;
  return next ? `等待${operation}额度恢复，预计 ${formatDateTime(next)} 自动继续。` : `${operation}额度恢复后将自动继续。`;
}

export function goalReading(task: ReadTask, answer = goalAnswer(task)) {
  const acceptance = record(task.conclusion?.acceptance);
  const structured = task.goalRuntime?.deliverable === 'business' && task.goalRuntime.phase === 'achieved'
    && acceptance.status === 'satisfied';
  const observedAt = structured ? text(acceptance.observedAt) : '';
  const verifiedAt = observedAt ? formatDateTime(observedAt) : '';
  const timeLine = verifiedAt ? `核验时间为${verifiedAt}。` : '';
  const lines = answer.split('\n');
  const timeMoved = !!timeLine && lines[lines.length - 1] === timeLine;
  if (timeMoved) lines.pop();
  const evidence = record(acceptance.evidence), fact = record(evidence.fact);
  const factValue = typeof fact.value === 'string' || typeof fact.value === 'number' ? String(fact.value) : '';
  const generatedMetric = structured && acceptance.kind === 'condition' && acceptance.actual === true
    && acceptance.expected === true && evidence.kind === 'metric' && evidence.operator === 'eq'
    && evidence.complete === true && fact.status === 'observed' && fact.complete === true
    && Object.keys(record(evidence.facts)).length === 1 && factValue === String(evidence.expected)
    && lines.length === 2 && lines[0] === `已确认${text(evidence.conditionName)}。`
    && lines[1] === `${text(fact.label)}为${factValue}。`;
  if (generatedMetric) {
    return {
      lead: `${text(fact.label)}为 ${factValue}${text(fact.unit) ? ` ${text(fact.unit)}` : ''}。`, body: '',
      verifiedAt: timeMoved ? verifiedAt : '', observedAt: timeMoved ? observedAt : '',
    };
  }
  const parseFieldCheck = (line: string): { obj: string; field: string; value: string } | null => {
    const legacy = line.match(/^([^·\n]+?)\s*·\s*([^·\n]+?)\s+等于\s+(.+?)，实际为\s*(.+?)，已达到要求。$/);
    if (legacy && legacy[3].trim() === legacy[4].trim()) {
      return { obj: legacy[1].trim(), field: legacy[2].trim(), value: legacy[4].trim() };
    }
    const clean = line.match(/^([^·\n]+?)\s*·\s*([^·\n]+?)为「(.+?)」，已达到要求。$/);
    if (clean) return { obj: clean[1].trim(), field: clean[2].trim(), value: clean[3].trim() };
    return null;
  };
  if (structured && lines.length > 0) {
    const parsed = lines.map(parseFieldCheck);
    if (parsed.every((item): item is { obj: string; field: string; value: string } => item !== null)) {
      const objects = [...new Set(parsed.map(item => item.obj))];
      if (objects.length === 1) {
        const summary = parsed.map(item => `${item.field}为「${item.value}」`).join('、');
        return {
          lead: `${objects[0]}已核验通过：${summary}。`,
          body: '',
          verifiedAt: timeMoved ? verifiedAt : '',
          observedAt: timeMoved ? observedAt : '',
        };
      }
      const summary = parsed.map(item => `${item.obj}的${item.field}为「${item.value}」`).join('；');
      return {
        lead: `已完成并核验通过：${summary}。`,
        body: '',
        verifiedAt: timeMoved ? verifiedAt : '',
        observedAt: timeMoved ? observedAt : '',
      };
    }
  }
  return {
    lead: structured ? lines.shift() || '' : '',
    body: lines.join(structured ? '\n\n' : '\n'),
    verifiedAt: timeMoved ? verifiedAt : '',
    observedAt: timeMoved ? observedAt : '',
  };
}
