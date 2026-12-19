/** @file Own restored interface preferences and serialize cookie writes. */
import {useCallback, useLayoutEffect, useRef, useState} from 'react';
import type {InterfaceState} from '../contracts';
import type {Density, Presentation} from './board-model';

const DEFAULT_INTERFACE_STATE: InterfaceState = {
  density: 'overview',
  presentation: 'panorama'
};
const SAVING = 'Saving interface state…';
const SAVE_FAILED = 'Could not save interface state.';

export type InterfaceStateSaveStatus = '' | typeof SAVING | typeof SAVE_FAILED;

export interface InterfaceStateControls {
  readonly density: Density;
  readonly presentation: Presentation;
  readonly onDensityChange: (density: Density) => void;
  readonly onPresentationChange: (presentation: Presentation) => void;
  readonly saveStatus: InterfaceStateSaveStatus;
}

type PreferenceDiagnostic = 'network' | `http_${number}` | 'paused' | 'resumed';

/** A diagnostic sink failure must never strand a cookie write or change its visible result. */
function reportPreference(category: PreferenceDiagnostic): void {
  try {
    if (category === 'paused' || category === 'resumed') {
      console.debug('interface_state.queue', category);
    } else {
      console.warn('interface_state.save_failed', category);
    }
  } catch {
    // The footer remains the authoritative save status even when the console is unavailable.
  }
}

/** Send one complete preference pair, allowing later edits to recover after a failed write. */
async function savePreferences(state: InterfaceState): Promise<InterfaceStateSaveStatus> {
  try {
    const response = await fetch('/api/v1/interface-state', {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify(state),
      keepalive: true
    });
    if (response.ok) return '';
    reportPreference(`http_${response.status}`);
  } catch {
    reportPreference('network');
  }
  return SAVE_FAILED;
}

/** Serialize one application's live cookie writes across board lifetimes. */
export class InterfaceStateWrites {
  private readonly pending: InterfaceState[] = [];
  private running = false;
  private notify: ((status: InterfaceStateSaveStatus) => void) | undefined;
  private status: InterfaceStateSaveStatus = '';
  private latest: InterfaceState | undefined;

  /**
   * Trust a new live snapshot only for writes already saved when its request starts.
   * @example writes.beginSnapshot(); // A pending edit still wins if its save finishes first.
   */
  beginSnapshot(): void {
    if (this.status === '') this.latest = undefined;
  }

  /**
   * Prefer a local edit over a snapshot fetched before its cookie was saved.
   * @param initial Preferences restored from the snapshot.
   * @returns The latest complete preference pair.
   * @example writes.restore(undefined).density === 'overview'
   */
  restore(initial?: InterfaceState): InterfaceState {
    return this.latest ?? initial ?? DEFAULT_INTERFACE_STATE;
  }

  /**
   * Resume queued writes only while the live board is mounted.
   * @param notify Save-status listener for the current board.
   * @returns A cleanup that lets an in-flight request settle while pausing its successors.
   * @example const detach = writes.attach(setStatus); detach();
   */
  attach(notify: (status: InterfaceStateSaveStatus) => void): () => void {
    if (this.pending.length > 0) reportPreference('resumed');
    this.notify = notify;
    notify(this.status);
    void this.flush();
    return () => {
      this.notify = undefined;
      if (this.pending.length > 0) reportPreference('paused');
    };
  }

  /**
   * Enqueue an explicit live edit in the order it was made.
   * @param state Complete density and presentation pair.
   * @example writes.enqueue({density: 'balanced', presentation: 'matrix'});
   */
  enqueue(state: InterfaceState): void {
    this.latest = state;
    this.pending.push(state);
    this.publish(SAVING);
    void this.flush();
  }

  /** Retain the result for a live board that remounts after a response. */
  private publish(status: InterfaceStateSaveStatus): void {
    this.status = status;
    this.notify?.(status);
  }

  /** Wait for each response before the next request can overwrite its cookie. */
  private async flush(): Promise<void> {
    if (this.running) return;
    this.running = true;
    try {
      while (this.notify) {
        const state = this.pending.shift();
        if (!state) break;
        const result = await savePreferences(state);
        if (this.pending.length === 0) this.publish(result);
      }
    } finally {
      this.running = false;
    }
  }
}

/**
 * Restore board preferences and persist only explicit user changes.
 *
 * Example
 * -------
 * const preferences = useInterfaceState(snapshot.interfaceState);
 *
 * With no saved state, the hook starts at overview/panorama and makes no
 * request until a density or presentation control changes.
 *
 * @param initial Validated preferences from the first workspace snapshot, if available.
 * @param persist Disable cookie writes for an isolated demo.
 * @param owner Optional live write queue shared across board mounts.
 * @returns Current preference values, change handlers, and asynchronous save status.
 */
export function useInterfaceState(
  initial?: InterfaceState,
  persist = true,
  owner?: InterfaceStateWrites
): InterfaceStateControls {
  const [writes] = useState(() => owner ?? new InterfaceStateWrites());
  const [state, setState] = useState<InterfaceState>(() => writes.restore(initial));
  const [saveStatus, setSaveStatus] = useState<InterfaceStateSaveStatus>('');
  const latestState = useRef(state);
  useLayoutEffect(() => (persist ? writes.attach(setSaveStatus) : undefined), [persist, writes]);

  const commitPreference = useCallback(
    <Key extends keyof InterfaceState>(key: Key, value: InterfaceState[Key]) => {
      const nextState: InterfaceState = {...latestState.current, [key]: value};
      latestState.current = nextState;
      setState(nextState);
      if (persist) writes.enqueue(nextState);
    },
    [persist, writes]
  );

  const onDensityChange = useCallback((density: Density) => commitPreference('density', density), [commitPreference]);

  const onPresentationChange = useCallback(
    (presentation: Presentation) => commitPreference('presentation', presentation),
    [commitPreference]
  );

  return {
    density: state.density,
    presentation: state.presentation,
    onDensityChange,
    onPresentationChange,
    saveStatus
  };
}
