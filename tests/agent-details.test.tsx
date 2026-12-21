/** @file Inspect lazy agent metadata and copy the public Ishiban session ID. */
import {afterEach, beforeEach, expect, it, spyOn} from 'bun:test';
import {act, cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {AgentDetails, SelectedAgent} from '../src/ui/agent-details';
import {inspectorQueries} from '../src/ui/inspector-queries';
import {createBoardSnapshot, firstSession} from './board-fixtures';
import {deferred} from './deferred';

const metadataFetch = Object.assign(
  async () =>
    Response.json({
      workspaceId: 'workspace-1',
      sessionId: 'lody-session-1',
      lastEventId: 1,
      agent: {
        agentType: 'codex',
        configurationId: 'config-1',
        configurationName: 'My Codex configuration',
        acpSessionId: 'provider-conversation-id'
      }
    }),
  {preconnect: () => null}
);
let fetchSpy: ReturnType<typeof spyOn<typeof globalThis, 'fetch'>>;

beforeEach(() => {
  fetchSpy = spyOn(globalThis, 'fetch').mockImplementation(metadataFetch);
});
afterEach(() => {
  cleanup();
  fetchSpy.mockRestore();
});

it('collects agent type and configuration name when the inspector mounts', async () => {
  render(<AgentDetails workspaceId="workspace-1" sessionId="lody-session-1" revision={1} isDemo={false} />);
  expect(await screen.findByText('My Codex configuration')).toBeTruthy();
  expect(screen.getByText('codex')).toBeTruthy();
  expect(fetchSpy.mock.calls[0]?.[0]).toBe(
    '/api/v1/session-agent?sessionId=lody-session-1&workspaceId=workspace-1&lastEventId=1'
  );
});

it.each([true, false])('copies the public ID with agent lookup supported = %s', async (supported) => {
  const sessionId = supported ? 'lody-session-1' : 'public-42';
  const user = userEvent.setup();
  const write = spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
  try {
    render(
      <AgentDetails workspaceId="workspace-1" sessionId={sessionId} supported={supported} revision={1} isDemo={false} />
    );
    await user.click(screen.getByRole('button', {name: 'Copy session ID'}));
    expect(write).toHaveBeenCalledWith(sessionId);
    expect(screen.getByRole('status').textContent).toBe('Session ID copied.');
  } finally {
    write.mockRestore();
  }
});

it('shows clipboard failures without falsely reporting a successful copy', async () => {
  const user = userEvent.setup();
  const write = spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
  try {
    render(<AgentDetails workspaceId="workspace-1" sessionId="lody-session-1" revision={1} isDemo={false} />);
    await user.click(screen.getByRole('button', {name: 'Copy session ID'}));
    expect(screen.getByRole('status').textContent).toContain('Could not copy.');
  } finally {
    write.mockRestore();
  }
});

it('does not query metadata or enable copying for synthetic demo records', () => {
  render(<AgentDetails workspaceId="workspace-1" sessionId="demo-1" revision={1} isDemo />);
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(screen.getByRole('button', {name: 'Copy session ID'}).hasAttribute('disabled')).toBe(true);
});

it('keeps the agent type and configuration ID when the configuration name is unavailable', async () => {
  const scope = {workspaceId: 'workspace-1', sessionId: 'shared'};
  const agent = {agentType: 'codex', configurationId: 'config-1', configurationName: null};
  const partial = {...scope, lastEventId: 3, outcome: 'partial', agent};
  fetchSpy.mockResolvedValueOnce(Response.json(partial)).mockResolvedValueOnce(Response.json(partial));
  const details = await inspectorQueries.agent({...scope, revision: 3, signal: new AbortController().signal});
  expect(details).toEqual(agent);
  render(<AgentDetails {...scope} revision={3} isDemo={false} />);
  expect(await screen.findByText('codex')).toBeTruthy();
  expect(screen.getByText('Name unavailable')).toBeTruthy();
  expect(screen.queryByText('Agent details unavailable.')).toBeNull();
});

it.each(['stale', 'unavailable', 'unsupported'])('discards supplied agent fields for %s', async (outcome) => {
  const scope = {workspaceId: 'workspace-1', sessionId: 'shared'};
  const agent = {agentType: 'codex', configurationId: 'config-1', configurationName: 'Hidden name'};
  const response = {...scope, lastEventId: 3, outcome, agent};
  fetchSpy.mockResolvedValueOnce(Response.json(response)).mockResolvedValueOnce(Response.json(response));
  expect(await inspectorQueries.agent({...scope, revision: 3, signal: new AbortController().signal})).toBeNull();
  render(<AgentDetails {...scope} revision={3} isDemo={false} />);
  expect(await screen.findByText('Agent details unavailable.')).toBeTruthy();
  expect(screen.queryByText(agent.agentType)).toBeNull();
  expect(screen.queryByText(agent.configurationName)).toBeNull();
  expect(screen.queryByText(agent.configurationId)).toBeNull();
});

it.each(['available', 'partial'])('rejects a %s response for an older provider session revision', async (outcome) => {
  fetchSpy.mockResolvedValueOnce(
    Response.json({
      workspaceId: 'workspace-1',
      sessionId: 'shared',
      lastEventId: 2,
      outcome,
      agent: {agentType: 'stale', configurationId: null, configurationName: null}
    })
  );
  render(<AgentDetails workspaceId="workspace-1" sessionId="shared" isDemo={false} revision={3} />);
  expect(await screen.findByText('Agent details unavailable.')).toBeTruthy();
  expect(screen.queryByText('stale')).toBeNull();
});

it('does not issue an agent query for a provider without the capability', () => {
  render(<AgentDetails workspaceId="workspace-1" sessionId="shared" revision={1} isDemo={false} supported={false} />);
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(screen.getByText('Agent details unsupported.')).toBeTruthy();
});

it('rejects a stale response even when a snapshot predates provider labels', async () => {
  const activitySession = {
    ...firstSession(createBoardSnapshot()),
    sessionId: 'lody-session-1',
    source: 'persisted' as const,
    lastEventId: 2
  };
  render(<SelectedAgent workspaceId="workspace-1" activitySession={activitySession} />);
  expect(await screen.findByText('Agent details unavailable.')).toBeTruthy();
  expect(screen.queryByText('My Codex configuration')).toBeNull();
});

it('ignores a delayed answer after selecting a different session', async () => {
  const first = deferred<Response>();
  fetchSpy.mockImplementationOnce(Object.assign(() => first.promise, {preconnect: () => null}));
  const current = {
    ...firstSession(createBoardSnapshot()),
    sessionId: 'lody-session-1',
    source: 'persisted' as const,
    lastEventId: 1
  };
  const previous = {...current, sessionId: 'other'};
  const view = render(<SelectedAgent workspaceId="workspace-1" activitySession={previous} />);
  view.rerender(<SelectedAgent workspaceId="workspace-1" activitySession={current} />);
  expect(await screen.findByText('My Codex configuration')).toBeTruthy();
  await act(async () => {
    first.resolve(
      Response.json({
        workspaceId: 'workspace-1',
        sessionId: 'other',
        lastEventId: 1,
        agent: {agentType: 'late', configurationName: 'Previous configuration', configurationId: null}
      })
    );
    await first.promise;
  });
  expect(screen.queryByText('Previous configuration')).toBeNull();
  expect(screen.getByText('My Codex configuration')).toBeTruthy();
});

it.each([
  {field: 'workspace', workspaceId: 'other-workspace', sessionId: 'lody-session-1'},
  {field: 'session', workspaceId: 'workspace-1', sessionId: 'other-session'}
])('rejects metadata from a foreign $field even at the selected revision', async ({workspaceId, sessionId}) => {
  render(<AgentDetails workspaceId={workspaceId} sessionId={sessionId} revision={1} isDemo={false} />);
  expect(await screen.findByText('Agent details unavailable.')).toBeTruthy();
  expect(screen.queryByText('My Codex configuration')).toBeNull();
  expect(screen.queryByText('codex')).toBeNull();
});
