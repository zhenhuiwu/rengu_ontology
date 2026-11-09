type Run = { status: string; reconcile?: string | null; localEffectsState?: string | null; localEffectsError?: string | null; dispatchPhase?: 'queued' | 'claimed' | null; can?: { reconcile?: boolean } };

export function actionDispatching(run: Run): boolean {
  return run.status === '执行中' || run.dispatchPhase === 'queued' || run.dispatchPhase === 'claimed';
}
export function canQueryReceipt(run: Run): boolean {
  return run.status === '结果未知' && !actionDispatching(run) && run.can?.reconcile === true;
}
export function actionPhaseText(run: Run): string {
  return run.dispatchPhase === 'queued' ? '待执行' : run.dispatchPhase === 'claimed' ? '调用中' : run.status;
}

export function localEffectsPending(run: Run): boolean {
  return run.status === '已对账' && run.reconcile === '外部已成功'
    && (run.localEffectsState === 'pending' || run.localEffectsState === 'failed');
}
export function localEffectsText(run: Run): string {
  if (localEffectsPending(run)) return `外部已成功 · 本体后续处理待核${run.localEffectsError ? `（${run.localEffectsError}）` : ''}，请核对字段、事件等配置`;
  return run.localEffectsState === 'applied' ? '本体后续处理已完成' : '';
}
