/** @file Verify what Studio reports when a read or the clipboard refuses. */
import {expect, it, mock, spyOn} from 'bun:test';
import {render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Repositories, readStudio} from '../src/studio-contracts';
import {CopyButton} from '../src/ui/issue-studio/dispatch-builder';
import {resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

/** Answer every request with one response. */
function answerWith(response: Response) {
  globalThis.fetch = Object.assign(
    mock(async () => response),
    {preconnect: () => null}
  );
}

/** Read the repository list with a live signal. */
function readRepositories() {
  return readStudio('/api/v1/studio/repositories', Repositories, new AbortController().signal);
}

it.each([404, 503])('rejects HTTP %d even when its body is a valid frame', async (status) => {
  const frame = {workspaceId: 'ws-1', freshness: 'stale', errorCategory: 'cli', syncedAt: null, repositories: []};
  answerWith(Response.json(frame, {status}));
  await expect(readRepositories()).rejects.toThrow('Studio read unavailable');
  answerWith(Response.json(frame));
  const accepted = await readRepositories();
  expect(accepted.repositories).toEqual([]);
});

it('rejects an HTML page served in place of a frame', async () => {
  answerWith(new Response('<title>Ishiban</title>', {headers: {'Content-Type': 'text/html'}}));
  await expect(readRepositories()).rejects.toThrow();
});

it('asks for a manual copy when the clipboard refuses', async () => {
  const user = userEvent.setup();
  const write = spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
  render(<CopyButton text="lody session create" label="Copy CLI command" />);
  await user.click(screen.getByRole('button', {name: 'Copy CLI command'}));
  expect(await screen.findByText('Select and copy manually')).toBeTruthy();
  expect(screen.queryByText('Copied')).toBeNull();
  write.mockRestore();
});
