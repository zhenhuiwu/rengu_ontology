import type { AutomationPlan } from '@/api/automations';

export const entryId = '__saga_entry__';
export const endId = '__end__';
export type SagaConnection = 'next' | 'otherwise';

export function forwardLinks(steps: AutomationPlan['steps']) {
  const positions = new Map(steps.map((step, index) => [step.id, index]));
  const links: { from: string; to: string; port?: SagaConnection; label?: string }[] = [];
  if (steps[0]) links.push({ from: entryId, to: steps[0].id });
  for (const [index, step] of steps.entries()) {
    const attach = (port: SagaConnection, to: string, label?: string) => {
      if (to === endId || (positions.get(to) ?? -1) > index) links.push({ from: step.id, to, port, label });
    };
    attach('next', step.next || steps[index + 1]?.id || endId, step.kind === 'branch' ? '满足' : undefined);
    if (step.kind === 'branch') attach('otherwise', step.otherwise || endId, '不满足');
  }
  return links;
}
