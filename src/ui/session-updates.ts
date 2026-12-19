/** @file Schedule expiry of the board's transient visual cues. */
import {useEffect, useMemo, useState} from 'react';
import type {Snapshot} from '../contracts';
import {cuesForSnapshot, unexpiredCues, type PulseCue} from '../session-cues';

interface CommittedSnapshot {
  readonly workspaceId: string;
  readonly isDemo: boolean;
  readonly snapshot: Snapshot;
  readonly cues: ReadonlyMap<string, PulseCue>;
}

/**
 * Return active revisions for meaningful session changes, excluding initial and restart replay.
 * @param snapshot The latest immutable snapshot received from the client.
 * @returns Session IDs mapped to 900 ms cues for meaningful new revisions.
 */
export function useSessionUpdates(snapshot: Snapshot): ReadonlyMap<string, number> {
  const [committed, setCommitted] = useState<CommittedSnapshot>(() => ({
    workspaceId: snapshot.workspaceId,
    isDemo: snapshot.collector.state === 'demo',
    snapshot,
    cues: new Map()
  }));

  if (committed.snapshot !== snapshot) {
    const isDemo = snapshot.collector.state === 'demo';
    const isSameScope = committed.workspaceId === snapshot.workspaceId && committed.isDemo === isDemo;
    const cues = isSameScope
      ? cuesForSnapshot(committed.snapshot, snapshot, committed.cues, Date.now())
      : new Map<string, PulseCue>();
    setCommitted({workspaceId: snapshot.workspaceId, isDemo, snapshot, cues});
  }

  const cues = committed.snapshot === snapshot ? committed.cues : new Map<string, PulseCue>();
  useEffect(() => {
    if (cues.size === 0) {
      return;
    }
    const expiresAt = Math.min(...[...cues.values()].map((cue) => cue.expiresAt));
    const timeout = globalThis.setTimeout(
      () => {
        setCommitted((current) => ({
          ...current,
          cues: unexpiredCues(current.cues, Date.now())
        }));
      },
      Math.max(0, expiresAt - Date.now())
    );
    return () => globalThis.clearTimeout(timeout);
  }, [cues]);

  return useMemo(() => new Map([...cues].map(([sessionId, cue]) => [sessionId, cue.revision])), [cues]);
}
