/** @file Verify the three-pane Issue-to-Prompt Studio component, Effect v4 fetch, and Demo isolation. */
import {describe, expect, it, mock} from 'bun:test';
import {render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {detailFrame, expectReadOnly, installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';
import {StudioPage} from './studio-page';

resetStudioAfterEach();

/** Render a live Studio over the scripted API. */
function renderLive(options?: Parameters<typeof installStudioFetchMock>[0]) {
  const fetchSpy = installStudioFetchMock(options);
  const view = render(<StudioPage isDemo={false} />);
  return {fetchSpy, user: userEvent.setup(), view};
}
/** Read what the operator would copy from one text control. */
function textOf(label: 'Composed prompt' | 'Branch') {
  return screen.getByLabelText<HTMLInputElement | HTMLTextAreaElement>(label).value;
}
/** Edit the first issue's prompt and branch in a live Studio. */
async function editFirstIssue() {
  const {user, view} = renderLive();
  await screen.findByText('Combined coding plan');
  await user.type(screen.getByLabelText('Composed prompt'), ' My note.');
  await user.clear(screen.getByLabelText('Branch'));
  await user.type(screen.getByLabelText('Branch'), 'my-branch');
  return {user, view};
}
/** Wait for the first issue, then expect its edits. */
async function expectEdits() {
  await waitFor(() => expect(textOf('Composed prompt')).toContain(' My note.'));
  expect(textOf('Branch')).toBe('my-branch');
}

describe('IssueStudio', () => {
  it('never issues network fetches in Demo mode and preserves manual edits when toggling skills', async () => {
    const fetchSpy = mock(() => Promise.reject(new Error('Demo mode must not fetch')));
    globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
    const user = userEvent.setup();
    render(<StudioPage isDemo={true} />);

    expect(screen.getByRole('heading', {name: /Issue → Prompt Studio/i})).toBeTruthy();
    expect(screen.getByText(/Read-only preview/i)).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(screen.getByRole('option', {name: 'Studio desk · online · quota unknown'})).toBeTruthy();

    const editor = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt');
    await user.type(editor, '\n\nCustom operator note');
    const pythonCheckbox = screen.getByLabelText<HTMLInputElement>('python');
    await user.click(pythonCheckbox);

    expect(editor.value).toContain('python-router');
    expect(editor.value).toContain('Custom operator note');
  });

  it('shows each quota window without treating an exhausted provider as a machine ban', async () => {
    const {user} = renderLive();
    await user.click(await screen.findByLabelText('Machine'));
    const machine = await screen.findByRole('option', {
      name: 'workstation-01 · online · codex exhausted · anthropic 12.5% used'
    });
    await user.selectOptions(screen.getByLabelText('Machine'), machine);
    expect(screen.getByText(/^lody session create/).textContent).toContain("--machine 'm1'");
    expect(screen.getByText(/codex-default .*2026-12-12T01:00:00Z/)).toBeTruthy();
  });

  it('keeps the chosen repository on refresh and rejects a foreign issue list', async () => {
    const {fetchSpy, user} = renderLive();
    await screen.findByText(/Surface GIST roadmap/);
    await user.selectOptions(screen.getByLabelText('Repository'), 'leynos/other');
    await screen.findByText(/Issues unavailable/);
    expect(screen.queryByLabelText('Composed prompt')).toBeNull();
    await user.click(screen.getByRole('button', {name: 'Refresh data'}));
    await screen.findByRole('option', {name: /leynos\/other/});
    expect(screen.getByLabelText<HTMLSelectElement>('Repository').value).toBe('leynos/other');
    expectReadOnly(fetchSpy);
  });
  it('keeps the refresh flag on the detail request it completes', async () => {
    const {fetchSpy, user} = renderLive();
    await screen.findByText(/Combined coding plan/i);
    fetchSpy.mockClear();
    await user.click(screen.getByRole('button', {name: 'Refresh data'}));
    await screen.findByText(/Combined coding plan/i);
    const details = fetchSpy.mock.calls.filter(([input]) => String(input).startsWith('/api/v1/studio/issue?'));
    const completed = details.filter(([, init]) => !init?.signal?.aborted);
    expect(completed.map(([input]) => String(input))).toEqual([expect.stringContaining('refresh=1')]);
  });
  it('loads live Studio data through Effect v4 decoders, surfaces CodeRabbit badge and stale notice, and never POSTs', async () => {
    const {fetchSpy, user} = renderLive({staleIssues: true});

    await waitFor(() => {
      expect(screen.getByText(/Surface GIST roadmap/i)).toBeTruthy();
    });
    await waitFor(() => {
      expect(screen.getByText(/Combined coding plan/i)).toBeTruthy();
    });
    expect(screen.getByRole('status').textContent).toContain('rate_limited');
    expect(screen.getByText(/Read-only preview/i)).toBeTruthy();

    await user.click(screen.getByLabelText('Agent role'));
    await screen.findByRole('option', {name: 'python-architect'});
    await user.selectOptions(screen.getByLabelText('Agent role'), 'r1');
    const bundleBox = screen.getByLabelText('Select issue #108 for bundle');
    await user.click(bundleBox);
    expect(screen.getByText(/Bundling 2 issues/i)).toBeTruthy();
    expect(screen.getByLabelText<HTMLSelectElement>('Agent role').value).toBe('r1');
    expect(fetchSpy).toHaveBeenCalled();
    expectReadOnly(fetchSpy);
  });
});

describe('IssueStudio details and filters', () => {
  it('composes each bundled issue from its own detail', async () => {
    const user = renderLive().user;
    await screen.findByText('Combined coding plan');
    await user.click(screen.getByLabelText('Select issue #108 for bundle'));
    await waitFor(() => expect(textOf('Composed prompt')).toContain('Detail only: dock the command preview.'));
    const text = textOf('Composed prompt');
    expect(text).toContain('Server-cleaned milestone 4.2.1.');
    expect(text).not.toContain('User Tips');
    expect(text).toContain('CodeRabbit combined step 1.');
    expect(text).not.toContain('Build the three-pane studio.');
  });

  it('keeps the summary when the detail describes another issue', async () => {
    const user = renderLive({detail: () => detailFrame(104)}).user;
    await screen.findByText('Combined coding plan');
    await user.click(screen.getByRole('button', {name: /Add Issue-to-Prompt Studio/}));
    await screen.findByText(/Issue detail unavailable/);
    const text = textOf('Composed prompt');
    expect(text).toContain('Build the three-pane studio.');
    expect(text).not.toContain('CodeRabbit combined step 1.');
  });

  it('says that a listed issue has closed and uses its current text', async () => {
    const user = renderLive({detail: (number) => detailFrame(number, 'closed')}).user;
    await user.click(await screen.findByRole('button', {name: /Add Issue-to-Prompt Studio/}));
    await screen.findByText(/Issue #108 is closed/);
    expect(screen.getByText(/Issue brief · closed/)).toBeTruthy();
    expect(textOf('Composed prompt')).toContain('Detail only: dock the command preview.');
  });

  it.each([
    ['Search issues', 'three-pane'],
    ['Search issues', '#108'],
    ['Filter by label', 'studio']
  ])('filters the ledger with %s = %s and keeps the bundle', async (control, value) => {
    const user = renderLive().user;
    await screen.findByText('Combined coding plan');
    const field = screen.getByLabelText(control);
    await (field instanceof HTMLSelectElement ? user.selectOptions(field, value) : user.type(field, value));
    expect(screen.queryByLabelText('Select issue #104 for bundle')).toBeNull();
    expect(screen.getByLabelText('Select issue #108 for bundle')).toBeTruthy();
    expect(textOf('Composed prompt')).toContain('Server-cleaned milestone 4.2.1.');
  });

  it('says when no issue matches the search', async () => {
    const user = renderLive().user;
    await screen.findByText('Combined coding plan');
    await user.type(screen.getByLabelText('Search issues'), 'absent');
    expect(screen.getByText('No matching issues')).toBeTruthy();
  });
});

describe('IssueStudio manual edits', () => {
  it('restores edits after another issue was chosen', async () => {
    const {user} = await editFirstIssue();
    await user.click(screen.getByRole('button', {name: /Add Issue-to-Prompt Studio/}));
    expect(textOf('Composed prompt')).not.toContain('My note.');
    expect(textOf('Branch')).not.toBe('my-branch');
    await user.click(screen.getByRole('button', {name: /Surface GIST roadmap/}));
    await expectEdits();
  });

  it('restores edits after another repository was chosen', async () => {
    const {user} = await editFirstIssue();
    await user.selectOptions(screen.getByLabelText('Repository'), 'leynos/other');
    await screen.findByText(/Issues unavailable/);
    await user.selectOptions(screen.getByLabelText('Repository'), 'leynos/ishiban');
    await expectEdits();
  });

  it('keeps edits and skills through a refresh', async () => {
    const {user} = await editFirstIssue();
    await user.click(screen.getByLabelText('python'));
    await user.click(screen.getByRole('button', {name: 'Refresh data'}));
    await screen.findByText('Combined coding plan');
    await expectEdits();
    expect(screen.getByLabelText<HTMLInputElement>('python').checked).toBe(true);
    expect(textOf('Composed prompt')).toContain('python-router');
  });

  it('keeps live edits out of Demo and returns them afterwards', async () => {
    const {view} = await editFirstIssue();
    view.rerender(<StudioPage isDemo={true} />);
    expect(textOf('Composed prompt')).not.toContain('My note.');
    expect(textOf('Branch')).not.toBe('my-branch');
    view.rerender(<StudioPage isDemo={false} />);
    await screen.findByText('Combined coding plan');
    await expectEdits();
  });

  it('forgets an edit only when the template is reset', async () => {
    const {user} = await editFirstIssue();
    await user.click(screen.getByRole('button', {name: 'Reset template'}));
    expect(textOf('Composed prompt')).not.toContain('My note.');
    expect(textOf('Branch')).toBe('my-branch');
  });
});
