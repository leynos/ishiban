/**
 * @file Resolve canonical Lody destinations for the board and inspector.
 * Mirror the server export's family grouping in ishiban/dashboard_families.py
 * and destination encoding in ishiban/dashboard_destinations.py. Use
 * openSessionDestination to open the selected thread in an isolated context.
 */
import {pairedRoutes} from '../board-navigation';
import type {Session} from '../contracts';
import type {SessionFamily} from '../session-families';

// URL parsers normalize dot-segment paths, even when IDs are percent-encoded.
const URL_NORMALIZED_PATH_SEGMENTS = new Set(['.', '..']);

const NATIVE_ID = /^[A-Za-z0-9_-]+$/u;
const NATIVE_LINK_LIMIT = 8192;

/** The inspector's outcome for one session's external Lody destination. */
export type SessionDestination =
  | {readonly kind: 'synthetic'}
  | {readonly kind: 'unavailable'}
  | {readonly kind: 'link'; readonly href: string};

/** Identities and workspace routing metadata that locate one Lody thread. */
export interface DestinationInput {
  readonly session: Session;
  readonly activitySession?: Session | undefined;
  readonly workspaceId: string;
  readonly workspaceSlug?: string | undefined;
}

/** Keep child identity in the query; for example, root/child uses /sessions/root?tab=session%3Achild. */
function webSessionLinkTarget({
  context,
  activity,
  slug
}: {
  context: string;
  activity: string;
  slug: string;
}): SessionDestination {
  if (URL_NORMALIZED_PATH_SEGMENTS.has(context)) return {kind: 'unavailable'};
  const tabQuery = activity === context ? '' : `?${new URLSearchParams({tab: `session:${activity}`})}`;
  return {
    kind: 'link',
    href: `https://lody.ai/${encodeURIComponent(slug)}/sessions/${encodeURIComponent(context)}${tabQuery}`
  };
}

/** Accept only the fixed Lody routes published for a single owner and workspace. */
function publishedTarget(context: Session, activity: Session, workspaceId: string): SessionDestination {
  const pair = pairedRoutes(context, activity);
  if (!pair) return {kind: 'unavailable'};
  // URL encoders cannot preserve unpaired surrogates in either route.
  const invalid = /[\uD800-\uDFFF]/u;
  if (invalid.test(pair.root.externalId) || invalid.test(pair.tab.externalId)) return {kind: 'unavailable'};
  return publishedRoute(pair.root, pair.tab, workspaceId);
}

/** Only projections predating all provider fields may use the legacy route. */
function isLegacyProjection(session: Session): boolean {
  return (
    session.providerInstance === undefined && session.navigation === undefined && session.supportedActions === undefined
  );
}

/** Keep arbitrary schemes and hosts outside the destination contract. */
type Route = NonNullable<Session['navigation']>;
/** Construct the selected tab route only within the same workspace. */
function publishedRoute(root: Route, tab: Route, workspaceId: string): SessionDestination {
  const child = tab.externalId;
  if (root.kind === 'lody-web' && /^[a-z0-9]+(?:-[a-z0-9]+)*$/u.test(root.workspace)) {
    return webSessionLinkTarget({context: root.externalId, activity: child, slug: root.workspace});
  }
  if (root.kind === 'lody-native' && root.workspace === workspaceId) return nativeTarget({id: child, workspaceId});
  return {kind: 'unavailable'};
}

/** Route a native link to the selected tab within its public workspace. */
function nativeTarget({id, workspaceId}: {id: string; workspaceId: string}): SessionDestination {
  if (!NATIVE_ID.test(id) || !NATIVE_ID.test(workspaceId)) return {kind: 'unavailable'};
  const href = `lody://session/${id}?workspace=${workspaceId}`;
  return href.length <= NATIVE_LINK_LIMIT ? {kind: 'link', href} : {kind: 'unavailable'};
}

/**
 * Resolve a safe Lody destination for one selected session and its displayed tab.
 * @param session Root context supplying the canonical web session path.
 * @param activitySession Displayed tab whose identity is retained in the web query or native route.
 * @param workspaceId Opaque workspace identity used by the native fallback.
 * @param workspaceSlug Optional web-facing workspace selector.
 * @returns A synthetic marker, an unavailable marker, or the canonical external link.
 * @example
 * resolveSessionDestination({session: root, activitySession: child, workspaceId: 'w1', workspaceSlug: 'leynos'});
 * // {kind: 'link', href: 'https://lody.ai/leynos/sessions/root?tab=session%3Achild'}
 */
export function resolveSessionDestination({
  session,
  activitySession = session,
  workspaceId,
  workspaceSlug
}: DestinationInput): SessionDestination {
  if (activitySession.source === 'demo') return {kind: 'synthetic'};
  if (!isLegacyProjection(session) || !isLegacyProjection(activitySession)) {
    return publishedTarget(session, activitySession, workspaceId);
  }
  return legacyTarget({session, activitySession, workspaceId, workspaceSlug});
}

/** Keep native fallback and dot-segment rejection for legacy projections. */
function legacyTarget({
  session,
  activitySession = session,
  workspaceId,
  workspaceSlug
}: DestinationInput): SessionDestination {
  const hasSlug = workspaceSlug !== undefined && workspaceSlug !== workspaceId;
  const hasWebRoute = hasSlug && /^[a-z0-9]+(?:-[a-z0-9]+)*$/u.test(workspaceSlug);
  if (hasWebRoute)
    return webSessionLinkTarget({context: session.sessionId, activity: activitySession.sessionId, slug: workspaceSlug});
  return nativeTarget({id: activitySession.sessionId, workspaceId});
}

/**
 * Resolve the destination for a family's displayed tab, using its root context route.
 * @param family Grouped session family shown on the board.
 * @param workspaceId Opaque workspace identity used by the native fallback.
 * @param workspaceSlug Optional web-facing workspace selector.
 * @returns The canonical destination for the displayed member.
 * @example
 * const [family] = groupSessions(snapshot.sessions, new Map());
 * familyDestination(family, 'family-workspace', 'leynos');
 */
export function familyDestination(
  family: SessionFamily,
  workspaceId: string,
  workspaceSlug?: string | undefined
): SessionDestination {
  return resolveSessionDestination({
    session: family.context,
    activitySession: family.activity,
    workspaceId,
    workspaceSlug
  });
}

/**
 * Open a family's displayed Lody thread in a new, opener-isolated browsing context.
 * @param family Grouped session family whose displayed tab should open.
 * @param workspaceId Opaque workspace identity used by the native fallback.
 * @param workspaceSlug Optional web-facing workspace selector.
 * @returns Whether the family supplied an openable destination.
 * @example
 * openSessionDestination(realFamily, 'w1', 'leynos'); // true, after window.open resolves the link
 */
export function openSessionDestination(
  family: SessionFamily,
  workspaceId: string,
  workspaceSlug?: string | undefined
): boolean {
  const target = familyDestination(family, workspaceId, workspaceSlug);
  if (target.kind !== 'link') return false;
  window.open(target.href, '_blank', 'noopener,noreferrer');
  return true;
}
