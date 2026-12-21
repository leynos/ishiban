/** @file Serialize complete preference pairs without depending on React or browser APIs. */
import type {InterfaceState} from './contracts';

const DEFAULT_INTERFACE_STATE: InterfaceState = {
  density: 'overview',
  presentation: 'panorama'
};
const SAVING = 'Saving interface state…';
export const SAVE_FAILED = 'Could not save interface state.';

export type InterfaceStateSaveStatus = '' | typeof SAVING | typeof SAVE_FAILED;

type Notify = (status: InterfaceStateSaveStatus) => void;
type Save = (state: InterfaceState) => Promise<InterfaceStateSaveStatus>;
type QueueSink = (transition: 'paused' | 'resumed') => void;

export interface InterfaceStateWriter {
  restore(initial?: InterfaceState): InterfaceState;
  attach(notify: Notify): () => void;
  enqueue(state: InterfaceState): void;
}

/** Demo boards keep edits in React state only, with no shared queue or cookie reads. */
export const demoWrites: InterfaceStateWriter = {
  restore: (initial) => initial ?? DEFAULT_INTERFACE_STATE,
  attach: () => () => null,
  enqueue: () => null
};

/** Serialize one application's live cookie writes across board lifetimes. */
export class InterfaceStateWrites implements InterfaceStateWriter {
  private readonly pending: InterfaceState[] = [];
  private running = false;
  private notify: Notify | undefined;
  private status: InterfaceStateSaveStatus = '';
  private latest: InterfaceState | undefined;

  constructor(
    private readonly save: Save,
    private readonly report: QueueSink
  ) {}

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
  attach(notify: Notify): () => void {
    if (this.pending.length > 0) this.report('resumed');
    this.notify = notify;
    notify(this.status);
    void this.flush();
    return () => {
      this.notify = undefined;
      if (this.pending.length > 0) this.report('paused');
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
        const result = await this.save(state);
        if (this.pending.length === 0) this.publish(result);
      }
    } finally {
      this.running = false;
    }
  }
}
