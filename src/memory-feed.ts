/** @file Implement BoardFeed for finite demo and test sequences without a network or clock. */
import type {BoardFeed} from './board-feed';
import type {JournalChange} from './board-transitions';
import type {Snapshot} from './contracts';

/**
 * Play one finite sequence into each subscriber, stopping on invalid input.
 * @param initial Authoritative initial projection.
 * @param changes Ordered journal facts for deterministic replay.
 * @returns A feed with no outstanding work after synchronous delivery.
 * @example memoryFeed(snapshot, changes)(store)
 */
export function memoryFeed(initial: Snapshot, changes: readonly JournalChange[] = []): BoardFeed {
  return (receiver) => {
    receiver.beginSnapshot?.();
    receiver.replace(initial);
    for (const change of changes) {
      const result = receiver.journal(change);
      if (!result.ok) {
        receiver.status(`Replay interrupted (${result.reason})`);
        break;
      }
    }
    return () => {
      // The finite replay owns no timers, listeners or other resources.
    };
  };
}
