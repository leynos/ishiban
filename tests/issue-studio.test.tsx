/** @file Verify the three-pane Issue-to-Prompt Studio component, Effect v4 fetch, and Demo isolation. */
import {afterEach, describe, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';

const originalFetch = globalThis.fetch;

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
});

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
/** Route Studio reads through the browser fixtures. */
function installStudioFetchMock(options?: {staleIssues?: boolean}): ReturnType<typeof mock> {
  const fetchSpy = mock(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    expect([undefined, 'GET']).toContain(init?.method);
    if (url.startsWith('/api/v1/studio/repositories')) return repositoryFrame();
    if (url.startsWith('/api/v1/studio/lody-catalogues')) return catalogueFrame();
    if (url.startsWith('/api/v1/studio/issues')) return issuesFrame(options);
    if (url.startsWith('/api/v1/studio/issue')) return detailFrame();
    return new Response('Not Found', {status: 404});
  });
  globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
  return fetchSpy;
}

describe('IssueStudio', () => {
  it('never issues network fetches in Demo mode and preserves manual edits when toggling skills', async () => {
    const fetchSpy = mock(() => Promise.reject(new Error('Demo mode must not fetch')));
    globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
    const user = userEvent.setup();
    render(<IssueStudio isDemo={true} workspaceSlug="leynos" />);

    expect(screen.getByRole('heading', {name: /Issue → Prompt Studio/i})).toBeTruthy();
    expect(screen.getByText(/Read-only preview/i)).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();

    const editor = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt');
    await user.type(editor, '\n\nCustom operator note');
    const pythonCheckbox = screen.getByLabelText<HTMLInputElement>('python');
    await user.click(pythonCheckbox);

    expect(editor.value).toContain('python-router');
    expect(editor.value).toContain('Custom operator note');
  });

  it('keeps the chosen repository on refresh and rejects a foreign issue list', async () => {
    installStudioFetchMock();
    const user = userEvent.setup();
    render(<IssueStudio isDemo={false} workspaceSlug="leynos" />);
    await screen.findByText(/Surface GIST roadmap/);
    await user.selectOptions(screen.getByLabelText('Repository'), 'leynos/other');
    await screen.findByText(/Issues unavailable/);
    expect(screen.queryByLabelText('Composed prompt')).toBeNull();
    await user.click(screen.getByRole('button', {name: 'Refresh data'}));
    await screen.findByRole('option', {name: /leynos\/other/});
    expect(screen.getByLabelText<HTMLSelectElement>('Repository').value).toBe('leynos/other');
  });
  it('loads live Studio data through Effect v4 decoders, surfaces CodeRabbit badge and stale notice, and never POSTs', async () => {
    const fetchSpy = installStudioFetchMock({staleIssues: true});
    const user = userEvent.setup();
    render(<IssueStudio isDemo={false} workspaceSlug="leynos" />);

    await waitFor(() => {
      expect(screen.getByText(/Surface GIST roadmap/i)).toBeTruthy();
    });
    await waitFor(() => {
      expect(screen.getByText(/CodeRabbit combined prompt/i)).toBeTruthy();
    });
    expect(screen.getByRole('status').textContent).toContain('rate_limited');
    expect(screen.getByText(/Read-only preview/i)).toBeTruthy();

    await user.selectOptions(screen.getByLabelText('Agent role'), 'r1');
    const bundleBox = screen.getByLabelText('Select issue #108 for bundle');
    await user.click(bundleBox);
    expect(screen.getByText(/Bundling 2 issues/i)).toBeTruthy();
    expect(screen.getByLabelText<HTMLSelectElement>('Agent role').value).toBe('r1');
    expect(fetchSpy).toHaveBeenCalled();
  });
});
