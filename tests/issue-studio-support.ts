/** @file Share linked-repository and issue frames between Studio component tests. */
import {afterEach, expect, mock} from 'bun:test';
import {cleanup} from '@testing-library/react';
import type {Snapshot} from '../src/contracts';
import type {Catalogue} from '../src/studio-contracts';

/** Return a linked repository with confirmed access. */
function repositoryFrame() {
  return Response.json({
    workspaceId: 'ws-1',
    freshness: 'cached',
    errorCategory: null,
    syncedAt: '2026-12-11T22:00:00Z',
    repositories: [
      {
        repository: 'leynos/ishiban',
        accessStatus: 'accessible',
        isPrivate: false,
        defaultBranch: 'main',
        openIssueCount: 2,
        graphqlRemaining: 4990,
        graphqlResetAt: '2026-12-11T23:00:00Z'
      },
      {
        repository: 'leynos/other',
        accessStatus: 'accessible',
        isPrivate: false,
        openIssueCount: 0,
        graphqlRemaining: null
      }
    ]
  });
}
/**
 * Offer one compatible machine, role and project.
 * @param changes Fields to replace, for example an unfinished refresh.
 * @returns Catalogue response.
 */
export function catalogueFrame(changes: Partial<Catalogue> = {}) {
  return Response.json({
    workspaceId: 'ws-1',
    freshness: 'cached',
    errorCategory: null,
    syncedAt: '2026-12-11T22:00:00Z',
    machines: [
      {
        machineId: 'm1',
        name: 'workstation-01',
        onlineStatus: 'online',
        canUse: true,
        availability: {},
        capabilities: {},
        quota: [
          {provider: 'codex', agentConfigId: 'c1', usedPercent: 100, exhausted: true, resetsAt: '2026-12-12T01:00:00Z'},
          {provider: 'anthropic', usedPercent: 12.5}
        ]
      }
    ],
    agentConfigs: [
      {
        agentConfigId: 'c1',
        name: 'codex-default',
        machineId: 'm1',
        cliType: 'codex',
        agentType: 'acp',
        runConfig: {},
        availability: {},
        capabilityStatus: 'ready'
      }
    ],
    agentRoles: [
      {
        roleId: 'r1',
        name: 'python-architect',
        description: 'Python architect role',
        machineId: 'm1',
        machineCount: 1,
        agentConfigId: 'c1',
        visibility: 'workspace',
        revision: 1,
        runConfig: {},
        availability: {}
      }
    ],
    projects: [
      {
        projectId: 'p1',
        name: 'ishiban',
        kind: 'local',
        repoFullName: 'leynos/ishiban',
        machineId: 'm1',
        localPath: '/srv/ishiban'
      }
    ],
    mcpServers: [],
    refresh: null,
    ...changes
  });
}
/** Simulate fresh or rate-limited issue summaries. */
function issuesFrame(options?: {staleIssues?: boolean}) {
  return Response.json({
    repository: 'leynos/ishiban',
    freshness: options?.staleIssues ? 'stale' : 'cached',
    errorCategory: options?.staleIssues ? 'rate_limited' : null,
    syncedAt: '2026-12-11T22:00:00Z',
    issues: [
      {
        repository: 'leynos/ishiban',
        issueNumber: 104,
        title: 'Surface GIST roadmap (4.2.1)',
        state: 'open',
        url: 'https://github.com/leynos/ishiban/issues/104',
        authorLogin: 'leynos',
        milestoneTitle: 'Phase 4',
        labels: ['roadmap'],
        commentCount: 1,
        hasCoderabbitPrompt: true,
        roadmapAnchors: ['4.2.1'],
        createdAt: '2026-12-10T10:00:00Z',
        updatedAt: '2026-12-11T21:00:00Z',
        isBodyTruncated: false,
        bodyMarkdown: 'Implement roadmap milestone 4.2.1.'
      },
      {
        repository: 'leynos/ishiban',
        issueNumber: 108,
        title: 'Add Issue-to-Prompt Studio',
        state: 'open',
        url: 'https://github.com/leynos/ishiban/issues/108',
        authorLogin: 'leynos',
        milestoneTitle: null,
        labels: ['studio'],
        commentCount: 0,
        hasCoderabbitPrompt: false,
        roadmapAnchors: [],
        createdAt: '2026-12-11T10:00:00Z',
        updatedAt: '2026-12-11T20:00:00Z',
        isBodyTruncated: false,
        bodyMarkdown: 'Build the three-pane studio.'
      }
    ]
  });
}
/** Detail fields that differ between the two fixture issues. */
const detailFacts = new Map([
  [
    104,
    {
      title: 'Surface GIST roadmap (4.2.1)',
      labels: ['roadmap'],
      bodyMarkdown: 'Implement roadmap milestone 4.2.1. **💡 User Tips** Noise.',
      promptMarkdown: 'Server-cleaned milestone 4.2.1.\n\n### Detailed process\n\nCodeRabbit combined step 1.',
      coderabbitPromptMarkdown: 'CodeRabbit combined step 1.',
      roadmapAnchors: ['4.2.1']
    }
  ],
  [
    108,
    {
      title: 'Add Issue-to-Prompt Studio',
      labels: ['studio'],
      bodyMarkdown: 'Detail only: dock the command preview.',
      coderabbitPromptMarkdown: null,
      roadmapAnchors: []
    }
  ]
]);
/**
 * Supply the detail of one fixture issue.
 * @param number Issue to describe.
 * @param state Issue state that GitHub reports now.
 * @returns Detail response, or 404 for an issue outside the fixture.
 */
export function detailFrame(number: number, state: 'open' | 'closed' = 'open') {
  const facts = detailFacts.get(number);
  if (!facts) return notFound();
  return Response.json({
    freshness: 'refreshed',
    errorCategory: null,
    syncedAt: '2026-12-11T22:00:00Z',
    issue: {
      ...facts,
      repository: 'leynos/ishiban',
      issueNumber: number,
      state,
      url: `https://github.com/leynos/ishiban/issues/${number}`,
      authorLogin: 'leynos',
      milestoneTitle: null,
      isBodyTruncated: false,
      commentCount: 1,
      commentsSyncedAt: '2026-12-11T22:00:00Z',
      createdAt: '2026-12-10T10:00:00Z',
      updatedAt: '2026-12-11T21:00:00Z',
      comments: []
    }
  });
}
/** Unmount pages and restore the network client after every test in the calling file. */
export function resetStudioAfterEach() {
  const originalFetch = globalThis.fetch;
  afterEach(() => {
    cleanup();
    globalThis.fetch = originalFetch;
  });
}
/** Answer any route outside the fixture. */
function notFound() {
  return new Response('Not Found', {status: 404});
}
/**
 * Name the Lody choice reads among a page's requests.
 * @param fetchSpy Spy returned by installStudioFetchMock.
 * @returns Requested URLs in order.
 */
export function choiceReads(fetchSpy: ReturnType<typeof installStudioFetchMock>) {
  return fetchSpy.mock.calls.map(([input]) => String(input)).filter((url) => url.includes('lody-catalogues'));
}
/** Choose a stale issue list, a board snapshot or other issue details for one test. */
interface StudioFixture {
  /** Extra responses by path, for example the roadmap document. */
  routes?: Readonly<Record<string, (method: string) => Response>>;
  staleIssues?: boolean;
  snapshot?: Snapshot;
  detail?: (number: number) => Response;
}
/**
 * Route Studio reads through the browser fixtures. Check methods afterwards with expectReadOnly.
 * @param options Optional stale issues, board snapshot or issue details.
 * @returns Spy recording each requested URL. Call resetStudioAfterEach to restore the client.
 */
export function installStudioFetchMock(options?: StudioFixture) {
  const routes = new Map<string, (method: string) => Response>([
    ['/api/v1/studio/repositories', repositoryFrame],
    ['/api/v1/studio/lody-catalogues', () => catalogueFrame()],
    ['/api/v1/studio/issues', () => issuesFrame(options)],
    ['/api/v1/snapshot', () => (options?.snapshot ? Response.json(options.snapshot) : notFound())],
    ...Object.entries(options?.routes ?? {})
  ]);
  const fetchSpy = mock(async (input: RequestInfo | URL, init?: RequestInit) => {
    const [path = '', query] = String(input).split('?');
    if (path === '/api/v1/studio/issue') {
      const number = Number(new URLSearchParams(query).get('number'));
      return (options?.detail ?? detailFrame)(number);
    }
    return (routes.get(path) ?? notFound)(init?.method ?? 'GET');
  });
  globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
  return fetchSpy;
}
/**
 * Fail the test itself on a mutation, because components catch rejected requests.
 * The prompt bank's POST only renders a preview, so it is the one exception.
 * @param fetchSpy Spy returned by installStudioFetchMock.
 */
export function expectReadOnly(fetchSpy: ReturnType<typeof installStudioFetchMock>) {
  for (const [input, init] of fetchSpy.mock.calls) {
    const [path = ''] = String(input).split('?');
    expect(path === '/api/v1/roadmap-prompts' ? ['GET', 'POST'] : ['GET']).toContain(init?.method ?? 'GET');
  }
}
