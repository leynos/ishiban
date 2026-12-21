/** @file Present workspace transport and per-provider observer health. */
import type {ReactElement} from 'react';
import type {Snapshot} from '../contracts';

/**
 * Present collector and transport health as separate, visible facts.
 * @param snapshot Board projection with optional per-provider lifecycle data.
 * @param connection Connection status of the browser's update stream.
 * @returns The health region, including offline providers during recovery.
 * @example <SourceHealth snapshot={snapshot} connection="connected" />
 */
export function SourceHealth({
  snapshot,
  connection
}: {
  readonly snapshot: Snapshot;
  readonly connection: string;
}): ReactElement {
  const receivedAt = snapshot.collector.lastReceivedAt ?? 'No event received';
  return (
    <section aria-label="Source health" className="source-health" role="status">
      <span>
        <b>Connection</b> {connection.trim() || 'unknown'}
      </span>
      <span>
        <b>Source health</b> {snapshot.collector.state}
      </span>
      <span>
        <b>Generation</b> {snapshot.collector.generation}
      </span>
      <span>
        <b>Last received</b> {receivedAt}
      </span>
      {snapshot.collector.sources?.map((source) => (
        <span key={source.providerInstance}>
          <b>{source.providerInstance}</b> {source.state} · generation {source.generation}
          {source.lastError ? ` · ${source.lastError}` : null}
        </span>
      ))}
      {snapshot.collector.lastError === null ? null : (
        <span className="source-health__error">
          <b>Latest source error</b> {snapshot.collector.lastError}
        </span>
      )}
    </section>
  );
}
