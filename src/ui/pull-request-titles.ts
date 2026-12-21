/** @file Fill missing inspector PR titles lazily without changing workflow evidence. */
import {useEffect, useState} from 'react';
import {Schema} from 'effect';
import {CursorSchema, type Session} from '../contracts';
import type {PrStackFacts} from './pr-stack-order';

const StackFactsSchema = Schema.Struct({
  baseRefName: Schema.NullOr(Schema.String),
  headRefName: Schema.NullOr(Schema.String),
  isCrossRepository: Schema.NullOr(Schema.Boolean),
  mergedAt: Schema.NullOr(Schema.String)
});

const ResultSchema = Schema.Struct({
  workspaceId: Schema.String,
  sessionId: Schema.String,
  lastEventId: CursorSchema,
  titles: Schema.Record(Schema.String, Schema.String),
  stack: Schema.Record(Schema.String, StackFactsSchema)
});

const RefreshSchema = Schema.Struct({
  workspaceId: Schema.String,
  sessionId: Schema.String,
  lastEventId: CursorSchema,
  refresh: Schema.Struct({
    isPartial: Schema.Boolean,
    failure: Schema.NullOr(Schema.String),
    defaults: Schema.Literals(['ok', 'storage'])
  })
});
interface Titles {
  readonly scope: string;
  readonly values: Readonly<Record<string, string>>;
  readonly stack: Readonly<Record<string, PrStackFacts>>;
}

interface TitleScope {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly revision: number;
}

interface TitleRequest extends TitleScope {
  readonly signal: AbortSignal;
}

interface ScopedResult {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly lastEventId: number;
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

/** Fetch one session's details or explicitly refresh its memo. */
async function requestTitles(request: TitleRequest, method: 'GET' | 'POST'): Promise<Response> {
  const response = await fetch(`/api/v1/session-pull-requests?${new URLSearchParams({sessionId: request.sessionId})}`, {
    method,
    signal: request.signal,
    cache: 'no-store'
  });
  if (!response.ok) {
    throw new Error(method === 'POST' ? 'Pull request title refresh unavailable' : 'Pull request titles unavailable');
  }
  return response;
}

/** Reject a result from another workspace, session, or catalogue revision. */
function verifyTitleScope(result: ScopedResult, request: TitleRequest, operation: 'refresh' | 'details'): void {
  if (result.workspaceId !== request.workspaceId) throw new Error(`Foreign workspace ${operation}`);
  if (result.sessionId !== request.sessionId || result.lastEventId !== request.revision) {
    throw new Error(`Stale session pull request ${operation}`);
  }
}

/** Request the explicit memo refresh; for example, reject a stale workspace response. */
async function refreshTitles(request: TitleRequest) {
  const response = await requestTitles(request, 'POST');
  const result = Schema.decodeUnknownSync(RefreshSchema)(await response.json());
  verifyTitleScope(result, request, 'refresh');
}

/** Read only the selected session's titles; for example, reject a stale workspace response. */
async function readTitles(request: TitleRequest) {
  const response = await requestTitles(request, 'GET');
  const result = Schema.decodeUnknownSync(ResultSchema)(await response.json());
  verifyTitleScope(result, request, 'details');
  return result;
}

/** Refresh the memo, then read cached details; a failed refresh keeps cached facts. */
async function loadTitles(request: TitleRequest, refreshSignal: AbortSignal) {
  try {
    await refreshTitles({...request, signal: refreshSignal});
  } catch {
    /* The read-only query still returns whatever the inspector already cached. */
  }
  // A refresh timeout permits cached details, but closing the inspector cancels both.
  request.signal.throwIfAborted();
  return readTitles(request);
}

/** Own timeout and cancellation; for example, the returned stop() aborts an unfinished lookup. */
function startTitleLookup(
  scope: TitleScope,
  onTitles: (details: {titles: Readonly<Record<string, string>>; stack: Readonly<Record<string, PrStackFacts>>}) => void
): () => void {
  const controller = new AbortController();
  const refreshController = new AbortController();
  let isCurrent = true;
  const timeout = setTimeout(() => {
    controller.abort();
    refreshController.abort();
  }, 45_000);
  const refreshTimeout = setTimeout(() => refreshController.abort(), 20_000);
  void loadTitles({...scope, signal: controller.signal}, refreshController.signal)
    .then(
      (details) => {
        if (isCurrent) onTitles(details);
      },
      () => {
        /* Keep explicit unavailable labels when title enrichment fails. */
      }
    )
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
      ({titles, stack}) => setCached({scope, values: titles, stack})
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
