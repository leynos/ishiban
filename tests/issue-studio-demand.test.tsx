/** @file Check that Studio reads Lody choices only when a dispatch control needs them. */
import {expect, it} from 'bun:test';
import {act, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {catalogueFrame, choiceReads, installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';
import {StudioPage} from './studio-page';

resetStudioAfterEach();
const ROUTE = '/api/v1/studio/lody-catalogues';

/** Open the live issue page and wait for its dispatch controls. */
async function openIssues() {
  const view = render(<StudioPage isDemo={false} />);
  const machine = await screen.findByLabelText<HTMLSelectElement>('Machine');
  return {view, machine, user: userEvent.setup()};
}

it('reads no choices while the operator browses, edits a draft and refreshes', async () => {
  const spy = installStudioFetchMock();
  const {user} = await openIssues();
  await user.click(await screen.findByRole('checkbox', {name: /108/}));
  await user.type(await screen.findByLabelText('Composed prompt'), ' more');
  await user.click(screen.getByLabelText('Session title'));
  await user.click(screen.getByRole('button', {name: 'Refresh data'}));
  await screen.findByLabelText('Composed prompt');
  await user.selectOptions(screen.getByLabelText('Repository'), 'leynos/other');
  expect(choiceReads(spy)).toEqual([]);
  expect(spy.mock.calls.map(([input]) => String(input))).toContain('/api/v1/studio/repositories?refresh=1');
});

it('reads no choices for a roadmap visit', async () => {
  const spy = installStudioFetchMock();
  render(<StudioPage roadmap isDemo={false} />);
  await waitFor(() => expect(spy.mock.calls.some(([input]) => String(input).includes('/studio/roadmap'))).toBe(true));
  expect(choiceReads(spy)).toEqual([]);
});

for (const label of ['Agent role', 'Machine', 'Agent config', 'Project'] as const) {
  it(`reads the choices once when the keyboard reaches ${label}`, async () => {
    const spy = installStudioFetchMock();
    const {user} = await openIssues();
    const control = screen.getByLabelText(label);
    for (let step = 0; step < 80 && document.activeElement !== control; step += 1) await user.tab();
    expect(document.activeElement).toBe(control);
    await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>('Machine').options).toHaveLength(2));
    await user.tab();
    await user.tab({shift: true});
    expect(choiceReads(spy)).toEqual([ROUTE]);
  });
}

it('reads the choices once for a pointer on the MCP server list', async () => {
  const spy = installStudioFetchMock();
  const {user} = await openIssues();
  await user.click(screen.getByText(/^MCP servers/));
  await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>('Machine').options).toHaveLength(2));
  expect(choiceReads(spy)).toEqual([ROUTE]);
});

it('asks Lody for new choices only when a refresh follows their use', async () => {
  const spy = installStudioFetchMock();
  const {machine, user} = await openIssues();
  await user.click(machine);
  await waitFor(() => expect(machine.options).toHaveLength(2));
  await user.click(screen.getByRole('button', {name: 'Refresh data'}));
  await waitFor(() => expect(choiceReads(spy)).toEqual([ROUTE, `${ROUTE}?refresh=1`]));
});

it('starts with no choices when the page opens again', async () => {
  const spy = installStudioFetchMock();
  const {view, machine, user} = await openIssues();
  await user.click(machine);
  await waitFor(() => expect(machine.options).toHaveLength(2));
  view.unmount();
  await openIssues();
  expect(choiceReads(spy)).toEqual([ROUTE]);
});

it('keeps drafts editable after a failure and tries again on the next use', async () => {
  let isBroken = true;
  const spy = installStudioFetchMock({
    routes: {[ROUTE]: () => (isBroken ? new Response(null, {status: 503}) : catalogueFrame())}
  });
  const {machine, user} = await openIssues();
  await user.click(machine);
  await screen.findByText(/Lody catalogue unavailable/);
  const prompt = await screen.findByLabelText<HTMLTextAreaElement>('Composed prompt');
  await user.type(prompt, ' kept');
  expect(prompt.value).toEndWith(' kept');
  isBroken = false;
  await user.click(machine);
  await waitFor(() => expect(machine.options).toHaveLength(2));
  expect(choiceReads(spy)).toEqual([ROUTE, ROUTE]);
});

it('rejects choices from another workspace', async () => {
  installStudioFetchMock({routes: {[ROUTE]: () => catalogueFrame({workspaceId: 'ws-2'})}});
  const {machine, user} = await openIssues();
  await user.click(machine);
  await screen.findByText(/Lody catalogue unavailable/);
  expect(machine.options).toHaveLength(1);
});

it('keeps demo controls away from live reads', async () => {
  const spy = installStudioFetchMock();
  render(<StudioPage isDemo />);
  await userEvent.setup().click(await screen.findByLabelText('Machine'));
  await act(() => Bun.sleep(10));
  expect(choiceReads(spy)).toEqual([]);
});
