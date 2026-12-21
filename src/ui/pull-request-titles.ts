/** @file Fill missing inspector PR titles lazily without changing workflow evidence. */
import {useEffect, useState} from 'react';
import type {Session} from '../contracts';
import type {PrStackFacts} from './pr-stack-order';
import {inspectorCommands, inspectorQueries, type InspectorScope, type RefreshOutcome} from './inspector-queries';

interface Titles {
  readonly scope: string;
  readonly refresh?: RefreshOutcome;
  readonly values: Readonly<Record<string, string>>;
  readonly stack: Readonly<Record<string, PrStackFacts>>;
}

/** Overlay validated inspector facts without replacing catalogue titles. */
function applyInspectorDetails(
  session: Session,
  cached: Titles
): Session & {readonly inspectorStack: Readonly<Record<string, PrStackFacts>>} {
  return {
    ...session,
    inspectorStack: cached.stack,
    pullRequests: session.pullRequests.map((pr) => ({...pr, title: pr.title?.trim() || cached.values[pr.url] || null}))
  };
}

/** Own timeout and cancellation; for example, the returned stop() aborts an unfinished lookup. */
function startTitleLookup(
  scope: InspectorScope,
  onTitles: (details: {
    refresh: RefreshOutcome;
    titles: Readonly<Record<string, string>>;
    stack: Readonly<Record<string, PrStackFacts>>;
  }) => void
): () => void {
  const controller = new AbortController();
  const refreshController = new AbortController();
  let isCurrent = true;
  const timeout = setTimeout(() => {
    controller.abort();
    refreshController.abort();
  }, 45_000);
  const refreshTimeout = setTimeout(() => refreshController.abort(), 20_000);
  const request = {...scope, signal: controller.signal};
  void inspectorCommands
    .refreshTitles({...scope, signal: refreshController.signal})
    .then(async (refresh) => {
      clearTimeout(refreshTimeout);
      // A refresh timeout permits a cached read. Closing the inspector cancels both.
      request.signal.throwIfAborted();
      const details = await inspectorQueries.titles(request);
      if (isCurrent && !request.signal.aborted) onTitles({...details, refresh});
    })
    .catch(() => {
      // Keep the existing unavailable labels if the cached read also fails.
    })
    .finally(() => {
      clearTimeout(timeout);
      clearTimeout(refreshTimeout);
    });
  return () => {
    isCurrent = false;
    clearTimeout(timeout);
    clearTimeout(refreshTimeout);
    controller.abort();
    refreshController.abort();
  };
}

/**
 * Fill missing PR names and stack facts; for example, merged PRs may lack names.
 * @param session Selected immutable source projection.
 * @param workspaceId Workspace identity used to reject mismatched responses.
 * @returns An inspector-local view with available names, preserving all source facts.
 * @example
 * const displayed = usePullRequestTitles(session, snapshot.workspaceId);
 */
export function usePullRequestTitles(
  session: Session,
  workspaceId: string
): Session & {readonly inspectorStack?: Readonly<Record<string, PrStackFacts>>} {
  const scope = JSON.stringify([
    workspaceId,
    session.sessionId,
    session.lastEventId,
    session.pullRequests.map((pr) => pr.url)
  ]);
  const [cached, setCached] = useState<Titles>({scope: '', values: {}, stack: {}});
  const hasMissing = session.pullRequests.some((pr) => !pr.title?.trim());
  useEffect(() => {
    if (session.source === 'demo') return;
    if (!hasMissing && session.pullRequests.length < 2) return;
    return startTitleLookup(
      {workspaceId, sessionId: session.sessionId, revision: session.lastEventId},
      ({titles, stack, refresh}) => setCached({scope, values: titles, stack, refresh})
    );
  }, [
    workspaceId,
    session.sessionId,
    session.lastEventId,
    session.source,
    hasMissing,
    scope,
    session.pullRequests.length
  ]);
  if (cached.scope !== scope) return session;
  return applyInspectorDetails(session, cached);
}
