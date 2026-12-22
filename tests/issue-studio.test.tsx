/** @file Verify the three-pane Issue-to-Prompt Studio component, Effect v4 fetch, and Demo isolation. */
import {describe, expect, it, mock} from 'bun:test';
import {render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';
import {expectReadOnly, installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

/** Render a live Studio over the scripted API. */
function renderLive(options?: Parameters<typeof installStudioFetchMock>[0]) {
  const fetchSpy = installStudioFetchMock(options);
  render(<IssueStudio isDemo={false} workspaceSlug="leynos" />);
  return {fetchSpy, user: userEvent.setup()};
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
    await screen.findByText(/CodeRabbit combined prompt/i);
    fetchSpy.mockClear();
    await user.click(screen.getByRole('button', {name: 'Refresh data'}));
    await screen.findByText(/CodeRabbit combined prompt/i);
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
    expectReadOnly(fetchSpy);
  });
});
