/** @file Fill missing inspector PR titles lazily without changing workflow evidence. */
import {createContext, useContext, useEffect, useState} from 'react';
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

type DisplaySession = Session & {readonly inspectorStack?: Readonly<Record<string, PrStackFacts>>};

/** Expose only the board's selected inspector projection to its own descendants. */
export const InspectorDetails = createContext<DisplaySession | undefined>(undefined);

/**
 * Share validated PR details only with the selected root and revision.
 * @param session Root session displayed by the inspector or a task mark.
 * @returns The source session for unselected marks, or its enriched view.
 * @example
 * const displayed = useDisplayedSession(family.context);
 */
export function useDisplayedSession(session: Session): DisplaySession {
  const selected = useContext(InspectorDetails);
  if (selected?.sessionId !== session.sessionId) return session;
  return selected.lastEventId === session.lastEventId ? selected : session;
}

/** Exclude demo data and complete single-PR headings from the inspector lookup. */
function lookupCandidate(session: Session | undefined): Session | undefined {
  if (!session || session.source === 'demo') return undefined;
  if (session.pullRequests.length > 1) return session;
  return session.pullRequests.some((pr) => !pr.title?.trim()) ? session : undefined;
}

/**
 * Fill missing PR names and stack facts while an inspector is open.
 * @param session Selected immutable source projection, absent after closing.
 * @param workspaceId Workspace identity used to reject mismatched responses.
 * @returns The selected view with available names, preserving all source facts.
 * @example
 * const displayed = usePullRequestTitles(session, snapshot.workspaceId);
 */
export function usePullRequestTitles(session: Session, workspaceId: string): DisplaySession;
export function usePullRequestTitles(session: Session | undefined, workspaceId: string): DisplaySession | undefined;
/**
 * Cancel the previous lookup when the inspector closes or its selection changes.
 * @param session Current root, or undefined when the inspector closes.
 * @param workspaceId Board workspace for response validation.
 * @returns A display projection scoped to the current selection.
 */
export function usePullRequestTitles(session: Session | undefined, workspaceId: string): DisplaySession | undefined {
  const candidate = lookupCandidate(session);
  const {sessionId, lastEventId: revision} = candidate ?? {};
  const scope = JSON.stringify([workspaceId, sessionId, revision, candidate?.pullRequests.map((pr) => pr.url)]);
  const [cached, setCached] = useState<Titles>();
  useEffect(() => {
    if (sessionId === undefined || revision === undefined) {
      setCached(undefined);
      return;
    }
    return startTitleLookup({workspaceId, sessionId, revision}, ({titles, stack, refresh}) =>
      setCached({scope, values: titles, stack, refresh})
    );
  }, [workspaceId, sessionId, revision, scope]);
  if (!candidate || cached?.scope !== scope) return session;
  return applyInspectorDetails(candidate, cached);
}
