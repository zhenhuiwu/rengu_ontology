export function eventOutcomeText(event: { outcome: string; subscribers: number; summary: string }): string {
  return event.outcome === '已投递' && event.subscribers === 0 && event.summary === '无订阅方，无需投递'
    ? '无需投递' : event.outcome;
}
