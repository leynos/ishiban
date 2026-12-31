/** @file Check that the browser marks a pull request that Lody did not list. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import {Schema} from 'effect';
import {type Session, SessionSchema} from '../src/contracts';
import {PullRequestDetails} from '../src/ui/inspector-pull-requests';
import {createBoardSnapshot, firstSession} from './board-fixtures';

afterEach(cleanup);

/** Give the first board session one pull request, optionally inferred. */
function withPullRequest(inferredFrom?: string): Session {
  const pullRequest = {url: 'https://github.com/leynos/ishiban/pull/3', title: 'Fix it', status: 'open'};
  const link = inferredFrom === undefined ? pullRequest : {...pullRequest, inferredFrom};
  return Schema.decodeUnknownSync(SessionSchema)({...firstSession(createBoardSnapshot()), pullRequests: [link]});
}

it('names the branch behind an inferred pull request', () => {
  render(<PullRequestDetails session={withPullRequest('leynos/ishiban:fix')} />);
  expect(screen.getByRole('link', {name: 'Fix it'})).toBeTruthy();
  expect(screen.getByText('open; inferred from leynos/ishiban:fix')).toBeTruthy();
});

it('adds nothing to an explicit pull request', () => {
  render(<PullRequestDetails session={withPullRequest()} />);
  expect(screen.queryByText(/inferred/iu)).toBeNull();
});
