/** @file Offer a Lody destination from the task menu only for a proven provider route. */
import {expect, it} from 'bun:test';
import {fireEvent, render, screen} from '@testing-library/react';
import type {Session} from '../src/contracts';
import {TaskActions, TaskMenu} from '../src/ui/gist/task-actions';
import {original, owned, peer, scope} from './command-parent-support';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

const repository = 'leynos/ishiban';
const child = owned({
  sessionId: 'child',
  parentSessionId: original.sessionId,
  navigation: {kind: 'lody-web', workspace: 'leynos', externalId: 'child-tab'}
});

/** Open one task's menu and wait for its asynchronous plan lookup to settle. */
async function openMenu(parents: readonly Session[], sessionId: string) {
  installStudioFetchMock({
    routes: {
      '/api/v1/studio/roadmap': () =>
        Response.json({workspaceId: scope.workspaceId, repository, number: '1.1.1', plan: null})
    }
  });
  const source = {
    scope: {repository, workspace: scope.workspaceId, workspaceSlug: 'leynos', parents, isDemo: false},
    path: 'docs/roadmap.md',
    revision: 'a'.repeat(40),
    tasks: new Map()
  };
  render(
    <TaskActions source={source}>
      <TaskMenu number="1.1.1" sessionId={sessionId}>
        <button type="button">Task</button>
      </TaskMenu>
    </TaskActions>
  );
  fireEvent.contextMenu(screen.getByRole('button', {name: 'Task'}));
  await screen.findByRole('menu');
}

it('opens a permitted child in its own tab beneath the original parent', async () => {
  await openMenu([original, child], 'child');
  const link = screen.getByRole('menuitem', {name: 'Open session in Lody'});
  expect(link.getAttribute('href')).toBe('https://lody.ai/leynos/sessions/shared?tab=session%3Achild-tab');
});

const refused: readonly [string, readonly Session[]][] = [
  ['a parent and child from different providers', [{...peer, sessionId: 'shared'}, child]],
  ['a child without permission to open', [original, {...child, supportedActions: []}]],
  ['a parent without permission to open', [{...original, supportedActions: []}, child]],
  ['a child without a published route', [original, {...child, navigation: undefined}]],
  ['a synthetic child', [original, {...child, source: 'demo'}]],
  ['a session missing from the board', [original]]
];
it.each(refused)('omits the Lody action for %s', async (_reason, parents) => {
  await openMenu(parents, 'child');
  expect(screen.queryByRole('menuitem', {name: 'Open session in Lody'})).toBeNull();
});
