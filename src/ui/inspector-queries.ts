/**
 * @file Scope the inspector HTTP adapters to the selected workspace and revision.
 * AgentDetails uses InspectorQueries for metadata. The pull-request-titles hook
 * requests a refresh through InspectorCommands before querying cached details.
 */
import {Schema} from 'effect';
import {CursorSchema} from '../contracts';

const AgentSchema = Schema.Struct({
  agentType: Schema.NullOr(Schema.String),
  configurationId: Schema.NullOr(Schema.String),
  configurationName: Schema.NullOr(Schema.String)
});
const DetailsSchema = Schema.Struct({
  workspaceId: Schema.String,
  sessionId: Schema.String,
  lastEventId: CursorSchema,
  outcome: Schema.optional(
    Schema.Literals(['available', 'empty', 'missing', 'unsupported', 'unavailable', 'stale', 'partial'])
  ),
  agent: Schema.NullOr(AgentSchema)
});
export type AgentMetadata = typeof AgentSchema.Type;

export interface InspectorScope {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly revision: number;
}

interface InspectorRequest extends InspectorScope {
  readonly signal: AbortSignal;
}

/** Bind each lookup to the selection before the server starts provider work. */
function selectionQuery({sessionId, workspaceId, revision}: InspectorScope): URLSearchParams {
  return new URLSearchParams({sessionId, workspaceId, lastEventId: String(revision)});
}

/** Read a matching identity only; for example, reject another session's cached response. */
async function readAgentDetails(request: InspectorRequest) {
  request.signal.throwIfAborted();
  const response = await fetch(`/api/v1/session-agent?${selectionQuery(request)}`, {
    signal: request.signal,
    cache: 'no-store'
  });
  if (!response.ok) throw new Error('Agent metadata unavailable');
  const details = Schema.decodeUnknownSync(DetailsSchema)(await response.json());
  request.signal.throwIfAborted();
  verifyAgentScope(details, request);
  const {outcome = 'available'} = details;
  if (outcome === 'available' || outcome === 'partial') return details.agent;
  return null;
}

/** Require the selected revision even on boards without provider labels. */
function verifyAgentScope(
  details: typeof DetailsSchema.Type,
  {workspaceId, sessionId, revision}: InspectorRequest
): void {
  if (details.workspaceId !== workspaceId) throw new Error('Foreign workspace metadata');
  if (details.sessionId !== sessionId) throw new Error('Foreign session metadata');
  if (details.lastEventId !== revision) throw new Error('Stale agent metadata');
}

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
interface ScopedResult {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly lastEventId: number;
}

/** Fetch one session's details or explicitly refresh its memo. */
async function requestTitles(request: InspectorRequest, method: 'GET' | 'POST'): Promise<Response> {
  request.signal.throwIfAborted();
  const response = await fetch(`/api/v1/session-pull-requests?${selectionQuery(request)}`, {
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
function verifyTitleScope<T extends ScopedResult>(
  result: T,
  request: InspectorRequest,
  operation: 'refresh' | 'details'
): T {
  request.signal.throwIfAborted();
  if (result.workspaceId !== request.workspaceId) throw new Error(`Foreign workspace ${operation}`);
  if (result.sessionId !== request.sessionId || result.lastEventId !== request.revision) {
    throw new Error(`Stale session pull request ${operation}`);
  }
  return result;
}

/** A failed refresh still permits a separate read of cached facts. */
export type RefreshOutcome =
  | {readonly kind: 'refreshed'}
  | {readonly kind: 'failed'; readonly reason: 'cancelled' | 'unavailable' | 'partial'};

/** Refresh the selected memo without returning any cached titles. */
async function refreshTitles(request: InspectorRequest): Promise<RefreshOutcome> {
  try {
    const response = await requestTitles(request, 'POST');
    const result = Schema.decodeUnknownSync(RefreshSchema)(await response.json());
    const {isPartial, failure, defaults} = verifyTitleScope(result, request, 'refresh').refresh;
    const hasFailure = failure !== null || defaults === 'storage';
    if (isPartial || hasFailure) return {kind: 'failed', reason: 'partial'};
    return {kind: 'refreshed'};
  } catch {
    return {kind: 'failed', reason: request.signal.aborted ? 'cancelled' : 'unavailable'};
  }
}

/** Read only the selected session's titles; for example, reject a stale workspace response. */
async function readTitles(request: InspectorRequest) {
  const response = await requestTitles(request, 'GET');
  const result = Schema.decodeUnknownSync(ResultSchema)(await response.json());
  return verifyTitleScope(result, request, 'details');
}

/** Read the selected revision without starting an upstream refresh. */
export interface InspectorQueries {
  readonly agent: typeof readAgentDetails;
  readonly titles: typeof readTitles;
}

/** The memo refresh is the only inspector operation that sends a POST. */
export interface InspectorCommands {
  readonly refreshTitles: typeof refreshTitles;
}

export const inspectorQueries: InspectorQueries = {agent: readAgentDetails, titles: readTitles};
export const inspectorCommands: InspectorCommands = {refreshTitles};
