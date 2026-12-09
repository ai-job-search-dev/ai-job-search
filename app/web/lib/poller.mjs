// Visibility-aware polling: 10s while the tab is visible and recently
// changed, backing off to 60s after 5 minutes without a change, and paused
// entirely while the tab is hidden. Timers, clock, and document are all
// injectable so the whole state machine is testable with plain Node.

/**
 * Create a poller.
 *
 * `onPoll` may return `true` or `{ changed: true }` to signal new data; that
 * resets the idle clock and keeps the base (10s) interval. After
 * `idleBackoffMs` (default 5 minutes) with no change, the delay switches to
 * `backoffIntervalMs` (default 60s) until the next change.
 */
export function createPoller({
  onPoll,
  baseIntervalMs = 10000,
  backoffIntervalMs = 60000,
  idleBackoffMs = 300000,
  doc = globalThis.document,
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
  nowFn = Date.now,
} = {}) {
  if (typeof onPoll !== "function") {
    throw new TypeError("createPoller requires an onPoll function.");
  }

  let started = false;
  let timerId = null;
  let scheduledDelay = null;
  let inFlight = null;
  let generation = 0;
  let lastError = null;
  let lastChangeAt = nowFn();
  let lastResult = null;

  const isVisible = () => !doc || doc.visibilityState !== "hidden";

  function computeDelay() {
    return nowFn() - lastChangeAt >= idleBackoffMs ? backoffIntervalMs : baseIntervalMs;
  }

  function clearTimer() {
    if (timerId !== null) {
      clearTimeoutFn(timerId);
      timerId = null;
    }
    scheduledDelay = null;
  }

  function schedule() {
    clearTimer();
    if (!started || !isVisible()) return;
    const gen = generation;
    scheduledDelay = computeDelay();
    timerId = setTimeoutFn(() => {
      timerId = null;
      scheduledDelay = null;
      void runPoll(gen);
    }, scheduledDelay);
  }

  async function runPoll(gen) {
    if (inFlight) return inFlight;
    const myGeneration = gen === undefined ? generation : gen;
    const promise = (async () => {
      let result;
      try {
        result = await onPoll();
      } catch (error) {
        lastError = error;
        result = undefined;
      }
      lastResult = result ?? null;
      const changed =
        result === true ||
        (result !== null && typeof result === "object" && result.changed === true);
      if (changed) lastChangeAt = nowFn();
      // Reschedule only if nothing cancelled us (stop/hide) meanwhile.
      if (started && isVisible() && generation === myGeneration) {
        schedule();
      }
      return result;
    })();
    inFlight = promise;
    try {
      return await promise;
    } finally {
      if (inFlight === promise) inFlight = null;
    }
  }

  function onVisibilityChange() {
    if (!started) return;
    if (!isVisible()) {
      generation += 1;
      clearTimer();
      return;
    }
    // Became visible again: poll right away, then resume scheduling.
    generation += 1;
    clearTimer();
    void runPoll(generation);
  }

  function start() {
    if (started) return api;
    started = true;
    if (doc && typeof doc.addEventListener === "function") {
      doc.addEventListener("visibilitychange", onVisibilityChange);
    }
    if (isVisible()) schedule();
    return api;
  }

  function stop() {
    started = false;
    generation += 1;
    clearTimer();
    if (doc && typeof doc.removeEventListener === "function") {
      doc.removeEventListener("visibilitychange", onVisibilityChange);
    }
  }

  async function triggerNow() {
    clearTimer();
    const gen = generation;
    const result = await runPoll(gen);
    // runPoll already reschedules when started+visible; if it was triggered
    // before start(), remember the change time but stay unscheduled.
    return result;
  }

  function getState() {
    return {
      started,
      visible: isVisible(),
      lastChangeAt,
      delayMs: scheduledDelay !== null ? scheduledDelay : computeDelay(),
      scheduledDelay,
      timerActive: timerId !== null,
      polling: inFlight !== null,
      lastError,
      lastResult,
    };
  }

  const api = { start, stop, triggerNow, getState };
  return api;
}
