/** @file Compile-only contracts for selected revisions and navigation. */
import type {Session} from '../src/contracts';
import type {BoardFilters} from '../src/ui/board-model';
import type {InspectorQueries} from '../src/ui/inspector-queries';
import type {DestinationInput, SessionDestination} from '../src/ui/session-destination';

/**
 * Check each query independently so widening one cannot hide behind the other.
 * @param queries Inspector read operations under test.
 * @param signal Cancellation signal for this selection.
 * @returns Nothing. Only the compiler checks these calls.
 */
export function queryScope(queries: InspectorQueries, signal: AbortSignal): void {
  const request = {workspaceId: 'w', sessionId: 's', revision: 3, signal};
  void queries.agent(request);
  void queries.titles(request);
  // @ts-expect-error agent requires workspaceId.
  void queries.agent({sessionId: 's', revision: 3, signal});
  // @ts-expect-error agent requires sessionId.
  void queries.agent({workspaceId: 'w', revision: 3, signal});
  // @ts-expect-error agent requires revision.
  void queries.agent({workspaceId: 'w', sessionId: 's', signal});
  // @ts-expect-error agent requires signal.
  void queries.agent({workspaceId: 'w', sessionId: 's', revision: 3});
  // @ts-expect-error titles requires workspaceId.
  void queries.titles({sessionId: 's', revision: 3, signal});
  // @ts-expect-error titles requires sessionId.
  void queries.titles({workspaceId: 'w', revision: 3, signal});
  // @ts-expect-error titles requires revision.
  void queries.titles({workspaceId: 'w', sessionId: 's', signal});
  // @ts-expect-error titles requires signal.
  void queries.titles({workspaceId: 'w', sessionId: 's', revision: 3});
}

/**
 * Require both identities and a URL for a navigable session.
 * @param session Selected board session.
 * @param input Accepts a complete navigation request.
 * @param result Accepts a supported destination.
 * @param filter Accepts a provider selection.
 * @returns Nothing. Only the compiler checks these calls.
 */
export function navigationScope(
  session: Session,
  input: (value: DestinationInput) => void,
  result: (value: SessionDestination) => void,
  filter: (value: BoardFilters['provider']) => void
): void {
  input({session, workspaceId: 'w'});
  // @ts-expect-error Navigation requires a workspace.
  input({session});
  // @ts-expect-error Navigation requires a selected session.
  input({workspaceId: 'w'});
  result({kind: 'link', href: 'https://example.org'});
  for (const kind of ['synthetic', 'unavailable'] as const) result({kind});
  // @ts-expect-error A link requires a URL.
  result({kind: 'link'});
  const unknownDestination = {kind: 'unknown'} as const;
  // @ts-expect-error Unknown outcomes cannot be rendered.
  result(unknownDestination);
  filter('local');
  // @ts-expect-error Provider identifiers are strings.
  filter(1);
}
