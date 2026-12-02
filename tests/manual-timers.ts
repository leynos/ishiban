/** @file Provide a scoped manual clock for deterministic timer assertions. */

/** One scheduled callback and its due time on the manual clock. */
interface ManualTimer {
  readonly id: number;
  readonly at: number;
  readonly run: () => void;
}

/** A timer callback as React and Radix schedule it. */
type TimerCallback = (...args: unknown[]) => void;

/**
 * Replace the global timers with a manual clock until restored.
 * The callers in these component tests schedule function handlers on window
 * timers, so this clock accepts callbacks rather than string handlers.
 * @returns Advance, inspect and restore controls for the manual clock.
 * @example
 * const clock = installManualTimers();
 * clock.advance(300);
 * clock.restore();
 */
export function installManualTimers() {
  const originalSet = globalThis.setTimeout;
  const originalClear = globalThis.clearTimeout;
  let now = 0;
  let nextId = 1;
  const timers: ManualTimer[] = [];
  const manualSet = (callback: TimerCallback, delay = 0, ...args: unknown[]): number => {
    const id = nextId++;
    timers.push({id, at: now + Number(delay), run: () => callback(...args)});
    return id;
  };
  const manualClear = (id?: number): void => {
    const index = timers.findIndex((timer) => timer.id === Number(id));
    if (index !== -1) timers.splice(index, 1);
  };
  Object.defineProperty(globalThis, 'setTimeout', {configurable: true, writable: true, value: manualSet});
  Object.defineProperty(globalThis, 'clearTimeout', {configurable: true, writable: true, value: manualClear});
  return {
    /**
     * Advance the manual clock, running every timer that becomes due.
     * @param ms Milliseconds to advance.
     */
    advance(ms: number): void {
      now += ms;
      for (const timer of timers.filter((entry) => entry.at <= now).toSorted((a, b) => a.at - b.at)) {
        const index = timers.findIndex((entry) => entry.id === timer.id);
        if (index !== -1) {
          timers.splice(index, 1);
          timer.run();
        }
      }
    },
    /** Return the due times still scheduled on the manual clock. */
    scheduledDelays(): readonly number[] {
      return timers.map((timer) => timer.at);
    },
    /** Restore the real global timers. */
    restore(): void {
      Object.defineProperty(globalThis, 'setTimeout', {configurable: true, writable: true, value: originalSet});
      Object.defineProperty(globalThis, 'clearTimeout', {configurable: true, writable: true, value: originalClear});
    }
  };
}
