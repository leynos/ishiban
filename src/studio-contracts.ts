/** @file Validate the Studio projections used by the browser before rendering. */
import {Schema as S} from 'effect';
const quota = S.NullOr(S.Number);
const nullable = S.NullOr(S.String);
const readyNumbers = S.optionalKey(S.Array(S.String));
const unverified = S.optionalKey(S.Boolean);
const cachedProgress = S.optionalKey(nullable);
const number = S.String.check(S.isPattern(/^\d+(?:\.\d+)*$/));
const range = S.Struct({project: S.String, start: number, end: S.NullOr(number)});
const graphTask = S.Struct({
  number,
  state: S.Literals(['open', 'done']),
  requires: S.Array(number),
  external_requires: S.Array(range)
});
export const RoadmapGraph = S.Struct({
  groups: S.Record(number, S.Array(number)),
  tasks: S.Array(graphTask)
});
const graph = S.optionalKey(RoadmapGraph);
const meta = {
  freshness: S.Literals(['cached', 'stale', 'refreshed', 'revalidated']),
  errorCategory: nullable,
  syncedAt: nullable
};
export const Repositories = S.Struct({
  ...meta,
  workspaceId: S.String,
  repositories: S.Array(
    S.Struct({
      repository: S.String,
      accessStatus: S.String,
      roadmapProgress: cachedProgress,
      roadmapReady: readyNumbers,
      roadmapGraph: graph,
      roadmapUnverified: unverified,
      isPrivate: S.Boolean,
      openIssueCount: S.Number,
      graphqlRemaining: quota
    })
  )
});
const machineQuota = S.Struct({
  provider: S.String,
  agentConfigId: S.optional(nullable),
  label: S.optional(nullable),
  usedPercent: S.Finite.check(S.isGreaterThanOrEqualTo(0)),
  exhausted: S.optional(S.Boolean),
  resetsAt: S.optional(nullable)
});
const machineQuotas = S.Array(machineQuota);
const refresh = S.Struct({
  completed: S.Number,
  total: S.Number,
  retryAfterSeconds: S.Number.check(S.isGreaterThan(0))
});
export const Catalogues = S.Struct({
  ...meta,
  refresh: S.optionalKey(S.NullOr(refresh)),
  workspaceId: S.String,
  machines: S.Array(
    S.Struct({
      machineId: S.String,
      name: S.String,
      onlineStatus: S.String,
      canUse: S.Boolean,
      quota: machineQuotas
    })
  ),
  agentConfigs: S.Array(S.Struct({agentConfigId: S.String, name: S.String, machineId: nullable})),
  agentRoles: S.Array(S.Struct({roleId: S.String, name: S.String, machineId: nullable})),
  projects: S.Array(
    S.Struct({
      projectId: S.String,
      name: S.String,
      kind: S.String,
      repoFullName: nullable,
      localPath: nullable,
      machineId: nullable
    })
  ),
  mcpServers: S.Array(S.Struct({serverId: S.String, name: S.String}))
});
const fields = {
  repository: S.String,
  issueNumber: S.Number.check(S.isInt(), S.isGreaterThan(0)),
  title: S.String,
  url: S.String,
  labels: S.Array(S.String),
  bodyMarkdown: S.String,
  roadmapAnchors: S.Array(S.String),
  isBodyTruncated: S.Boolean,
  state: S.Literals(['open', 'closed']),
  updatedAt: S.String
};
const summary = S.Struct({...fields, state: S.Literal('open'), hasCoderabbitPrompt: S.Boolean});
export const Issues = S.Struct({
  ...meta,
  repository: S.String,
  issues: S.Array(summary)
});
const pullRequestNumber = S.Number.check(S.isInt(), S.isGreaterThan(0));
const pullRequestRow = S.Struct({
  repository: S.String,
  number: pullRequestNumber,
  title: S.String,
  headRef: S.String,
  state: S.Literal('open'),
  isDraft: S.Boolean
});
export const OpenPullRequests = S.Struct({
  ...meta,
  repository: S.String,
  isTruncated: S.Boolean,
  pullRequests: S.Array(pullRequestRow)
});
export const Detail = S.Struct({
  ...meta,
  issue: S.Struct({...fields, promptMarkdown: S.optional(S.String), coderabbitPromptMarkdown: nullable})
});
export type Issue = typeof Detail.Type.issue;
export type Catalogue = typeof Catalogues.Type;
/**
 * Read one validated frame. For example, reject an HTML fallback on a missing route.
 * @param url Read-only route.
 * @param schema Effect response decoder.
 * @param signal Cancellation owned by the page.
 * @returns Validated response.
 * @throws When the request fails or the response is invalid.
 */
export async function readStudio<T>(url: string, schema: S.Decoder<T>, signal: AbortSignal) {
  const response = await fetch(url, {signal, cache: 'no-store'});
  if (!response.ok) throw new Error('Studio read unavailable');
  return S.decodeUnknownSync(schema)(await response.json());
}
