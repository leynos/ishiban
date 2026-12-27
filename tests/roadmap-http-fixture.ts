/** @file Serve one portfolio to the roadmap scenarios and Chromium. */
import {roadmapWithTasks} from './gist-roadmap-fixtures';
import {createDemoSnapshot} from '../src/demo';

export const lines = [
  '## 2. Delivery',
  'Phase introduction',
  '### 2.0. Shipping',
  'Step introduction',
  '- [ ] 2.0.1. First task',
  '- [ ] 2.0.2. Ship changes',
  '  - Success: changes ship.'
];
export const revision = 'a'.repeat(40);
const rows = [
  ['plain', 'Markdown only', []],
  ['done', '4/4 · 100%', []],
  ['busy', '0/2 · 0%', ['2.0.1', '2.0.2']],
  ['blocked', '1/2 · 50%', []],
  ['next', '1/2 · 50%', ['2.0.2']],
  ['missing', 'Unavailable', []]
] as const;

/** A downstream chain and a second path that also needs the other upstream task. */
const consumerGraph = {
  groups: {},
  tasks: [
    {number: '1.1.1', state: 'open', requires: [], external_requires: [{project: 'busy', start: '2.0.2', end: null}]},
    {number: '1.1.2', state: 'open', requires: ['1.1.1'], external_requires: []},
    {number: '1.1.3', state: 'open', requires: [], external_requires: [{project: 'busy', start: '2.0', end: null}]}
  ]
};

/**
 * Simulate two actionable tasks and a matching Lody observation.
 * @param url Requested Studio or board API URL.
 * @param reads Repository names requested by the roadmap page.
 * @param workspaceId Workspace owning the repository list and responses.
 * @returns A local response, or 503 for an unexpected route.
 * @example
 * appResponse(new URL('http://localhost/api/v1/studio/repositories'), []);
 */
export function appResponse(url: URL, reads: string[], workspaceId = 'ws') {
  const metadata = {workspaceId, freshness: 'cached', syncedAt: null, errorCategory: null};
  if (url.pathname.endsWith('/repositories'))
    return Response.json({
      ...metadata,
      repositories: rows.map(([name, roadmapProgress, roadmapReady]) => ({
        repository: `org/${name}`,
        roadmapProgress,
        roadmapReady,
        roadmapGraph: name === 'next' ? consumerGraph : undefined,
        accessStatus: 'accessible',
        isPrivate: false,
        openIssueCount: 0,
        graphqlRemaining: null
      }))
    });
  if (url.pathname.endsWith('/snapshot')) {
    const snapshot = createDemoSnapshot();
    const session = {
      ...snapshot.sessions[0],
      sessionId: 'live',
      title: 'Shipping',
      source: 'metadata',
      archived: false,
      removed: false,
      repoFullName: 'org/busy',
      branchName: '2-0-2-ship',
      pullRequests: [],
      state: 'running'
    };
    return Response.json({
      ...snapshot,
      workspaceId,
      workspaceSlug: 'owner',
      sessions: [session, {...session, sessionId: 'other', repoFullName: 'Org/Next'}]
    });
  }
  if (!url.pathname.endsWith('/roadmap')) return new Response(null, {status: 503});
  const repository = url.searchParams.get('repo');
  const number = url.searchParams.get('plan');
  if (number)
    return Response.json({
      ...metadata,
      repository,
      number,
      plan: {filename: '2-0-2-ship.md', branch: 'main', commitOid: revision}
    });
  reads.push(String(repository));
  const data = roadmapWithTasks(
    ['First task', 'Ship changes'].map((title, i) => ({number: `2.0.${i + 1}`, title, state: 'open', requires: []}))
  );
  return Response.json({
    ...metadata,
    repository,
    oid: 'file',
    commitOid: revision,
    path: 'docs/roadmap.md',
    markdown: lines.join('\n'),
    export: data
  });
}
