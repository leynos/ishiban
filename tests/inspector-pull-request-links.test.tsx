/** @file Prove that pull-request links open web addresses only. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import {createDemoSnapshot} from '../src/demo';
import {InspectorTitle, PullRequestDetails} from '../src/ui/inspector-pull-requests';

afterEach(cleanup);

const sample = createDemoSnapshot().sessions.find((session) => session.pullRequests.length > 0);
const [pullRequest] = sample?.pullRequests ?? [];
if (!sample || !pullRequest) throw new Error('Expected a session with a pull request');
const base = {...sample};
const link = {...pullRequest};

/** Show the heading and list for one PR with a supplied address and title. */
function openPullRequest(url: string, title: string): void {
  const session = {...base, pullRequests: [{...link, url, title}]};
  render(
    <>
      <InspectorTitle session={session} stack={{}} />
      <PullRequestDetails session={session} />
    </>
  );
}

it.each([
  'javascript:alert(1)',
  'ftp://example.com/pull/1',
  'data:text/html,x',
  'not a url'
])('never links %s', (url) => {
  openPullRequest(url, '');
  expect(screen.queryAllByRole('link')).toHaveLength(0);
  expect(screen.getByText('Pull request URL unavailable')).toBeTruthy();
  cleanup();
  openPullRequest(url, 'Titled change');
  expect(screen.getAllByText('Titled change')).toHaveLength(2);
  expect(screen.queryAllByRole('link')).toHaveLength(0);
});

it('links a web address from the heading and the list', () => {
  const url = 'https://github.com/leynos/ishiban/pull/7';
  openPullRequest(url, 'Titled change');
  const links = screen.getAllByRole('link', {name: 'Titled change'});
  expect(links.map((link) => link.getAttribute('href'))).toEqual([url, url]);
});
