/**
 * @file Present browser connectivity and per-provider observer health in SourceHealth.
 * ProviderFilter builds the selector from session provider labels and retains
 * the current selection while its provider has no visible sessions.
 */
import type {ReactElement} from 'react';
import type {Snapshot} from '../contracts';
import {providerLabel} from '../source-health';

/** Keep the lifecycle label alone when older snapshots omit connectivity. */
function sourceStatus(source: Pick<Snapshot['collector'], 'state' | 'connectivity'>): string {
  return source.connectivity ? `${source.state} · ${source.connectivity}` : source.state;
}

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
        <b>Source health</b> {sourceStatus(snapshot.collector)}
        {snapshot.collector.providerInstance
          ? ` · ${snapshot.collector.providerInstance} · ${snapshot.collector.sourceFreshness ?? 'unknown'}`
          : null}
      </span>
      <span>
        <b>Generation</b> {snapshot.collector.generation}
      </span>
      <span>
        <b>Last received</b> {receivedAt}
      </span>
      {snapshot.collector.aggregateState ? (
        <span>
          <b>Overall</b> · {snapshot.collector.aggregateState}
        </span>
      ) : null}
      {snapshot.collector.sources?.map((source) => (
        <span key={source.providerInstance}>
          <b>{source.providerInstance}</b> {sourceStatus(source)} · generation {source.generation}
          {source.sourceFreshness ? ` · ${source.sourceFreshness}` : null}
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

interface ProviderFilterProps {
  readonly snapshot: Snapshot;
  readonly value: string;
  readonly onSelect: (provider: string) => void;
}

/**
 * Keep disconnected owners selectable as long as their sessions remain visible.
 * @param snapshot Current board projection.
 * @param value Transient provider selection.
 * @param onSelect Update the provider filter.
 * @returns A labelled selector when multiple providers are available.
 * @example <ProviderFilter snapshot={snapshot} value="" onSelect={setProvider} />
 */
export function ProviderFilter({snapshot, value, onSelect}: ProviderFilterProps): ReactElement | null {
  const providers = new Set(snapshot.sessions.map(providerLabel));
  if (value) providers.add(value);
  if (!value && providers.size < 2) return null;
  return (
    <label className="label">
      Provider
      <select className="select select-sm" value={value} onChange={(event) => onSelect(event.currentTarget.value)}>
        <option value="">All providers</option>
        {[...providers].toSorted().map((provider) => (
          <option key={provider} value={provider}>
            {provider}
          </option>
        ))}
      </select>
    </label>
  );
}
