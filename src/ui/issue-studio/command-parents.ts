/**
 * @file Decide which observed sessions a Lody command preview may name as a parent.
 * The command runs against the original Lody provider and the board's own
 * workspace. A public session ID means nothing there, so only an identity
 * published for that exact scope can be copied. Permission to open a session
 * is irrelevant: it does not establish a parent for new work.
 */
import type {Session, Snapshot} from '../../contracts';

/** Provider addressed by the generated `lody` command; see LEGACY_PROVIDER in ishiban/session_registry.py. */
const COMMAND_PROVIDER = 'lody-default';

/** One selectable parent, keyed publicly but copied by its upstream identity. */
export interface CommandParent {
  readonly sessionId: string;
  readonly externalId: string;
  readonly title: string;
}
/** The operator's choice. Both identities are blank when no parent is chosen. */
export type ParentChoice = Pick<CommandParent, 'sessionId' | 'externalId'>;
type Scope = Pick<Snapshot, 'workspaceId' | 'workspaceSlug'>;

/** Projections predating every provider field use the upstream ID as their public ID. */
function isLegacy(session: Session): boolean {
  const {providerInstance, navigation, supportedActions} = session;
  const hasProviderField = [providerInstance, navigation, supportedActions].some((field) => field !== undefined);
  return session.isPrimarySource !== false && !hasProviderField;
}

/** Compare a native route with the workspace ID and a web route with the published selector. */
function isLocalRoute(route: NonNullable<Session['navigation']>, scope: Scope): boolean {
  return route.workspace === (route.kind === 'lody-native' ? scope.workspaceId : scope.workspaceSlug);
}

/** Resolve the upstream ID, or undefined when the board cannot prove it for this scope. */
function upstreamId(session: Session, scope: Scope): string | undefined {
  // Lody rejects a child of a child. A present parent link is enough to know it, even
  // when the parent itself is not on this board.
  if (session.parentSessionId) return undefined;
  if (isLegacy(session)) return session.sessionId;
  if (session.isPrimarySource === false) return undefined;
  if (session.providerInstance !== COMMAND_PROVIDER) return undefined;
  const route = session.navigation;
  if (!route) return undefined;
  return isLocalRoute(route, scope) ? route.externalId : undefined;
}

/** Reject blank, padded and option-like values before they reach a command line. */
function isCommandOperand(value: string | undefined): value is string {
  if (!value || value.startsWith('-')) return false;
  return value.trim() === value;
}

/**
 * Narrow a repository's sessions to parents whose upstream identity is proven.
 * @param sessions Active sessions already matched to the selected repository.
 * @param scope Board workspace that the command will address.
 * @returns Parents in board order. Unproven sessions and child sessions are omitted.
 * @example
 * commandParents([peerSession], {workspaceId: 'w1'}); // []
 */
export function commandParents(sessions: readonly Session[], scope: Scope): CommandParent[] {
  return sessions.flatMap((session) => {
    const externalId = upstreamId(session, scope);
    return isCommandOperand(externalId) ? [{sessionId: session.sessionId, externalId, title: session.title}] : [];
  });
}

/**
 * Exclude archived sessions from repository activity and the parent selector.
 * @param snapshot Board frame for this workspace, once available.
 * @param repository Selected GitHub repository.
 * @returns Active sessions of every provider. Being listed grants no permission to name one as a parent.
 */
export function matchingSessions(snapshot: Snapshot | undefined, repository: string): Session[] {
  // GitHub names ignore case. The Studio normalizes them, but a session keeps the provider's spelling.
  const name = repository.toLowerCase();
  const isMatch = ({archived, removed, repoFullName}: Session) =>
    !archived && !removed && repoFullName?.toLowerCase() === name;
  return snapshot?.sessions.filter(isMatch) ?? [];
}

/**
 * Offer no parents until a snapshot proves their upstream identities.
 * @param snapshot Board frame for this workspace, once available.
 * @param repository Selected GitHub repository.
 * @returns Parents that a command for this repository may name.
 */
export function repositoryParents(snapshot: Snapshot | undefined, repository: string): CommandParent[] {
  return snapshot ? commandParents(matchingSessions(snapshot, repository), snapshot) : [];
}
