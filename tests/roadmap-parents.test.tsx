/** @file Keep repository activity separate from permission to parent a roadmap session. */
import {expect, it} from 'bun:test';
import {render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session} from '../src/contracts';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';
import {boardWith, owned, expectOriginalParent, parentSelect, peer, preview, scope} from './command-parent-support';
import {roadmapWithTasks} from './gist-roadmap-fixtures';
import {expectReadOnly, installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

const identity = {workspaceId: scope.workspaceId, repository: 'leynos/ishiban'};
const roadmap = {
  ...identity,
  path: 'docs/roadmap.md',
  oid: 'a1',
  markdown: '- [ ] 2.1.1 Target',
  freshness: 'cached',
  export: roadmapWithTasks([{number: '2.1.1', title: 'Target', state: 'open', requires: []}], '2.1')
};
const bank = {
  ...identity,
  revision: '1',
  templates: {Implement: 'Template'},
  builtins: ['Implement'],
  template: 'Implement',
  options: '',
  references: []
};

/** Open the live roadmap against one board snapshot. */
function openRoadmap(sessions: readonly Session[]) {
  const spy = installStudioFetchMock({
    snapshot: boardWith(sessions),
    routes: {
      '/api/v1/studio/roadmap': () => Response.json(roadmap),
      '/api/v1/roadmap-prompts': (method) =>
        Response.json(method === 'POST' ? {...identity, prompt: 'Ship it', branch: '2-1-1-target'} : bank)
    }
  });
  render(<IssueStudio roadmap isDemo={false} workspaceSlug="leynos" />);
  return spy;
}

it('copies the upstream identity of a proven parent into the roadmap command', async () => {
  const spy = openRoadmap([peer, owned({sessionId: 'public', title: 'Original'})]);
  await expectOriginalParent();
  expectReadOnly(spy);
});

it('shows task activity from a provider that cannot supply a parent', async () => {
  openRoadmap([{...peer, title: 'Peer work on 2.1.1'}]);
  const activity = await screen.findAllByText(/Peer work on 2\.1\.1/);
  expect(activity.length).toBeGreaterThan(0);
  await screen.findByLabelText('Parent session');
  expect(parentSelect().options).toHaveLength(1);
});

it('matches a session whose provider spells the repository with capitals', async () => {
  openRoadmap([owned({sessionId: 'public', title: 'Original 2.1.1', repoFullName: 'Leynos/Ishiban'})]);
  await screen.findByRole('option', {name: 'Original 2.1.1'});
  const mentions = screen.getAllByText(/Original 2\.1\.1/);
  expect(mentions.length).toBeGreaterThan(1);
});

it('puts the branch generated after mounting into the command', async () => {
  openRoadmap([]);
  const branch = await screen.findByLabelText<HTMLInputElement>('Branch');
  await waitFor(() => expect(branch.value).toBe('2-1-1-target'));
  expect(preview()).toContain('2-1-1-target');
  const user = userEvent.setup();
  await user.clear(branch);
  await user.type(branch, 'mine');
  expect(preview()).toContain('mine');
});
