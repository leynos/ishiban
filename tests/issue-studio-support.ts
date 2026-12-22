/** @file Share linked-repository and issue frames between Studio component tests. */
import {afterEach, expect, mock} from 'bun:test';
import {cleanup} from '@testing-library/react';
import type {Snapshot} from '../src/contracts';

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
/** Offer one compatible machine, role and project. */
function catalogueFrame() {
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
        quota: []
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
    mcpServers: []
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
/** Supply the first issue with an extracted prompt. */
function detailFrame() {
  return Response.json({
    freshness: 'refreshed',
    errorCategory: null,
    syncedAt: '2026-12-11T22:00:00Z',
    issue: {
      repository: 'leynos/ishiban',
      issueNumber: 104,
      title: 'Surface GIST roadmap (4.2.1)',
      state: 'open',
      url: 'https://github.com/leynos/ishiban/issues/104',
      authorLogin: 'leynos',
      milestoneTitle: 'Phase 4',
      labels: ['roadmap'],
      bodyMarkdown: 'Implement roadmap milestone 4.2.1.',
      isBodyTruncated: false,
      commentCount: 1,
      commentsSyncedAt: '2026-12-11T22:00:00Z',
      coderabbitPromptMarkdown: 'CodeRabbit combined step 1.',
      roadmapAnchors: ['4.2.1'],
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
/** Choose a stale issue list or a board snapshot for one test. */
interface StudioFixture {
  staleIssues?: boolean;
  snapshot?: Snapshot;
}
/**
 * Route Studio reads through the browser fixtures. Check methods afterwards with expectReadOnly.
 * @param options Optional stale issues or board snapshot.
 * @returns Spy recording each requested URL. Call resetStudioAfterEach to restore the client.
 */
export function installStudioFetchMock(options?: StudioFixture) {
  const routes = new Map([
    ['/api/v1/studio/repositories', repositoryFrame],
    ['/api/v1/studio/lody-catalogues', catalogueFrame],
    ['/api/v1/studio/issues', () => issuesFrame(options)],
    ['/api/v1/studio/issue', detailFrame],
    ['/api/v1/snapshot', () => (options?.snapshot ? Response.json(options.snapshot) : notFound())]
  ]);
  const fetchSpy = mock(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const [path = ''] = String(input).split('?');
    return (routes.get(path) ?? notFound)();
  });
  globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
  return fetchSpy;
}
/**
 * Fail the test itself on a mutation, because components catch rejected requests.
 * @param fetchSpy Spy returned by installStudioFetchMock.
 */
export function expectReadOnly(fetchSpy: ReturnType<typeof installStudioFetchMock>) {
  for (const [, init] of fetchSpy.mock.calls) expect([undefined, 'GET']).toContain(init?.method);
}
