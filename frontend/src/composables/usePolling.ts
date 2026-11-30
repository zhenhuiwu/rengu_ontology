import { onScopeDispose, readonly, shallowRef, toValue, watch, type MaybeRefOrGetter } from 'vue';

export interface UsePollingOptions {
  /** 基础轮询间隔（毫秒），默认 5000ms。 */
  intervalMs?: MaybeRefOrGetter<number>;
  /** 是否开启轮询，默认 true。 */
  enabled?: MaybeRefOrGetter<boolean>;
  /** 启动或重新开启时是否立即执行一次，默认 false。 */
  immediate?: boolean;
  /** 页面切后台（document.hidden）时是否暂停，默认 true。 */
  pauseWhenHidden?: boolean;
  /** 页面切回前台时是否立即触发一次，默认 true。 */
  resumeOnVisible?: boolean;
  /** 连续出错时的最大指数退避间隔（毫秒），默认 max(intervalMs * 8, 60000)。 */
  maxBackoffMs?: number;
  /** 外部上下文重置键（如 workspaceEpoch / selectedId）；变化时取消在途轮询并重置退避。 */
  resetKey?: MaybeRefOrGetter<unknown>;
  /** 出错回调（AbortError 静默忽略）。 */
  onError?: (error: unknown, consecutiveFailures: number) => void;
}

/**
 * 可见性感知的串行轮询器：
 * - 串行 setTimeout（绝不并发重入）
 * - document.hidden 自动暂停，切回前台立即恢复
 * - 瞬时错误自动指数退避，成功后立即恢复基础间隔
 * - 作用域卸载或 resetKey 变化时自动 Abort 清理
 */
export function usePolling(
  task: (signal: AbortSignal) => Promise<void> | void,
  options: UsePollingOptions = {},
) {
  const {
    intervalMs = 5000,
    enabled = true,
    immediate = false,
    pauseWhenHidden = true,
    resumeOnVisible = true,
    maxBackoffMs,
    resetKey,
    onError,
  } = options;

  const active = shallowRef(false);
  const running = shallowRef(false);
  const failures = shallowRef(0);
  const pausedManually = shallowRef(false);

  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let disposed = false;
  let runSeq = 0;

  const isEnabled = () => !disposed && !pausedManually.value && Boolean(toValue(enabled));
  const isHidden = () => pauseWhenHidden && typeof document !== 'undefined' && document.hidden;

  function clearTimer() {
    if (timer !== undefined) {
      clearTimeout(timer);
      timer = undefined;
    }
  }

  function abortInFlight() {
    if (controller) {
      controller.abort();
      controller = undefined;
    }
  }

  function nextDelay(): number {
    const base = Math.max(250, Number(toValue(intervalMs)) || 5000);
    if (failures.value <= 0) return base;
    const cap = maxBackoffMs ?? Math.max(base * 8, 60_000);
    return Math.min(base * Math.pow(2, failures.value), cap);
  }

  function scheduleNext() {
    clearTimer();
    if (!isEnabled() || isHidden()) {
      active.value = false;
      return;
    }
    active.value = true;
    timer = setTimeout(() => {
      timer = undefined;
      void executeTick();
    }, nextDelay());
  }

  async function executeTick() {
    if (!isEnabled() || isHidden()) {
      active.value = false;
      return;
    }
    clearTimer();
    abortInFlight();
    const mySeq = ++runSeq;
    const currentController = new AbortController();
    controller = currentController;
    running.value = true;
    active.value = true;
    try {
      await task(currentController.signal);
      if (mySeq === runSeq && !currentController.signal.aborted) {
        failures.value = 0;
      }
    } catch (error) {
      if ((error as { name?: string })?.name !== 'AbortError' && mySeq === runSeq && !disposed) {
        failures.value += 1;
        onError?.(error, failures.value);
      }
    } finally {
      if (controller === currentController) controller = undefined;
      if (mySeq === runSeq) {
        running.value = false;
        scheduleNext();
      }
    }
  }

  function restart(runImmediately = immediate) {
    clearTimer();
    abortInFlight();
    runSeq += 1;
    running.value = false;
    failures.value = 0;
    if (!isEnabled() || isHidden()) {
      active.value = false;
      return;
    }
    if (runImmediately) void executeTick();
    else scheduleNext();
  }

  function pause() {
    pausedManually.value = true;
    clearTimer();
    abortInFlight();
    runSeq += 1;
    running.value = false;
    active.value = false;
  }

  function resume(runImmediately = true) {
    pausedManually.value = false;
    restart(runImmediately);
  }

  function triggerNow() {
    if (!isEnabled()) return;
    void executeTick();
  }

  const onVisibilityChange = () => {
    if (disposed || !isEnabled()) return;
    if (isHidden()) {
      clearTimer();
      active.value = false;
    } else if (resumeOnVisible) {
      void executeTick();
    } else {
      scheduleNext();
    }
  };

  if (typeof document !== 'undefined' && pauseWhenHidden) {
    document.addEventListener('visibilitychange', onVisibilityChange);
  }

  watch(
    () => [Boolean(toValue(enabled)), Number(toValue(intervalMs)), resetKey ? toValue(resetKey) : null] as const,
    ([nextEnabled]) => {
      if (!nextEnabled) {
        clearTimer();
        abortInFlight();
        runSeq += 1;
        running.value = false;
        active.value = false;
        failures.value = 0;
        return;
      }
      restart(immediate);
    },
    { immediate: true },
  );

  onScopeDispose(() => {
    disposed = true;
    clearTimer();
    abortInFlight();
    if (typeof document !== 'undefined' && pauseWhenHidden) {
      document.removeEventListener('visibilitychange', onVisibilityChange);
    }
  });

  return {
    active: readonly(active),
    running: readonly(running),
    failures: readonly(failures),
    pause,
    resume,
    triggerNow,
  };
}
