/**
 * @file Resolve lifecycle, generation and receipt evidence against each session's owner.
 * providerLabel supplies the board's provider identity for filtering. The inspector
 * uses supportsAgentDetails to check agent support before issuing a request.
 */
import type {Collector, Session} from './contracts';

export type GenerationScope = number | Collector;

/** Namespaced aliases belong to peers or unbound sessions, even on a contradictory frame. */
function isPrimary(session: Session, collectorInstance?: string): boolean {
  if (session.isPrimarySource === false) return false;
  const instance = session.providerInstance;
  if (instance === undefined) return true;
  if (!instance.trim() || instance.includes(':')) return false;
  // A newly named session may precede the first named collector frame after an upgrade.
  return collectorInstance === undefined ? session.isPrimarySource === true : instance === collectorInstance;
}

/**
 * Select the responsible source without falling back when it is offline.
 * @param collector Snapshot containing the primary and additional phases.
 * @param session Public projection carrying an optional provider instance.
 * @returns The primary phase for legacy sessions, or the named source's phase.
 */
export function sourceFor(collector: Collector, session: Session): Collector | undefined {
  const peer = collector.sources?.find((source) => source.providerInstance === session.providerInstance);
  if (isPrimary(session, collector.providerInstance)) return peer ? undefined : collector;
  return session.isPrimarySource ? undefined : peer;
}

/** Only the decoded collector variant carries its own generation field. */
function isCollector(scope: GenerationScope): scope is Collector {
  return Object.getOwnPropertyDescriptor(scope, 'generation') !== undefined;
}

/**
 * Resolve generation evidence for a board or a single-provider view.
 * @param scope Current collector or generation on an isolated view.
 * @param session Public session whose evidence is being displayed.
 * @returns Its own source's generation when known.
 */
export function generationFor(scope: GenerationScope, session: Session): number | undefined {
  if (!isCollector(scope)) return isPrimary(session) ? scope : undefined;
  return sourceFor(scope, session)?.generation;
}

/**
 * Update the receipt for the responsible source without changing a peer.
 * @param collector Current health facts.
 * @param session Public projection naming the owner.
 * @param receivedAt Optional journal receipt timestamp.
 * @returns Updated source facts for the board.
 * @example withReceipt(collector, session, undefined) === collector
 */
export function withReceipt(collector: Collector, session: Session, receivedAt: string | undefined): Collector {
  if (!receivedAt) return collector;
  const refresh = <T extends Collector>(source: T): T => ({
    ...source,
    lastReceivedAt: receivedAt,
    sourceFreshness: source.connectivity === 'online' ? 'current' : 'stale'
  });
  const owner = sourceFor(collector, session);
  if (!owner) return collector;
  if (owner === collector) return refresh(collector);
  const sources = collector.sources?.map((source) => (source === owner ? refresh(source) : source));
  return {...collector, sources};
}

/**
 * Keep older rows without an owner label selectable without naming a provider.
 * @param session Public session being listed or filtered.
 * @returns The published alias or "Unspecified" for legacy rows.
 * @example providerLabel({providerInstance: 'local'}) === 'local'
 */
export function providerLabel(session: Pick<Session, 'providerInstance'>): string {
  return session.providerInstance ?? 'Unspecified';
}

type Capabilities = Pick<Session, 'supportedActions' | 'providerInstance'>;
/**
 * Decide whether a session's own source offers one read.
 * Infer the read only for a legacy session that names neither actions nor a provider.
 * @param session The selected session, including any published action list.
 * @param action The read that the caller would request.
 * @returns Whether the caller may send the request.
 * @example supportsRead({providerInstance: 'unbound:', supportedActions: []}, 'history') === false
 */
export function supportsRead(session: Capabilities, action: 'agent' | 'history'): boolean {
  return session.supportedActions?.includes(action) ?? session.providerInstance === undefined;
}

/**
 * Honour explicit agent capabilities while allowing unnamed legacy sessions.
 * @param session The selected session, including any published action list.
 * @returns Whether the inspector may request agent details.
 * @example supportsAgentDetails({providerInstance: 'peer'}) === false
 */
export function supportsAgentDetails(session: Capabilities): boolean {
  return supportsRead(session, 'agent');
}
