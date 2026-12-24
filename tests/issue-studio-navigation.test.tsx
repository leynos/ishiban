/** @file Verify that leaving the Studio page keeps the operator's edits. */
import {expect, it} from 'bun:test';
import {render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Application} from '../src/ui/application';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

/** Leave the board without a snapshot, and give it nothing to dispose. */
const idle = () => () => null;

it('restores a draft and branch after a visit to the board', async () => {
  installStudioFetchMock();
  const user = userEvent.setup();
  render(<Application feeds={{live: idle, demo: idle}} initialMode="live" />);
  await user.click(screen.getByRole('link', {name: 'Issue → Prompt'}));
  await screen.findByText('CodeRabbit combined prompt');
  await user.type(screen.getByLabelText('Composed prompt'), ' My note.');
  await user.clear(screen.getByLabelText('Branch'));
  await user.type(screen.getByLabelText('Branch'), 'my-branch');

  await user.click(screen.getByRole('link', {name: 'Observatory'}));
  expect(screen.queryByLabelText('Composed prompt')).toBeNull();
  await user.click(screen.getByRole('link', {name: 'Issue → Prompt'}));

  await waitFor(() =>
    expect(screen.getByLabelText<HTMLTextAreaElement>('Composed prompt').value).toContain(' My note.')
  );
  expect(screen.getByLabelText<HTMLInputElement>('Branch').value).toBe('my-branch');
  await user.click(screen.getByRole('link', {name: 'Observatory'}));
});
