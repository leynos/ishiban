/** @file Exercise the live Studio boundary with a deterministic HTTP fixture. */
import {afterAll, expect} from 'bun:test';
import {withState} from './cucumber.js';
import {cleanup, render, screen} from '@testing-library/react';
import {createElement} from 'react';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';

const original = globalThis.fetch;
const {Given, When, Then} = withState<{reads: string[]}>();
afterAll(() => {
  cleanup();
  globalThis.fetch = original;
});

Given('the workspace links three repositories with cached progress for the second', () => {
  const reads: string[] = [];
  const metadata = {workspaceId: 'ws', freshness: 'cached', syncedAt: null, errorCategory: null};
  const fetchPage = async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname === '/api/v1/studio/repositories') {
      return Response.json({
        ...metadata,
        repositories: ['team/a', 'team/b', 'team/c'].map((repository) => ({
          repository,
          accessStatus: 'accessible',
          isPrivate: false,
          openIssueCount: 0,
          graphqlRemaining: null,
          roadmapProgress: repository === 'team/b' ? '3/7 · 43%' : null
        }))
      });
    }
    if (url.pathname !== '/api/v1/studio/roadmap') return new Response(null, {status: 503});
    const repository = url.searchParams.get('repo') ?? '';
    reads.push(repository);
    return Response.json({...metadata, repository, path: 'roadmap.md', oid: 'abc', markdown: 'No numbered tasks.'});
  };
  globalThis.fetch = Object.assign(fetchPage, {preconnect: () => null});
  return {reads};
});
When('the operator opens the roadmap page', async (state) => {
  render(createElement(IssueStudio, {isDemo: false, workspaceSlug: 'ws', roadmap: true}));
  await screen.findByText('No numbered tasks.');
  return state;
});
Then('only the selected roadmap is requested', (state) => {
  expect(state.reads).toEqual(['team/a']);
  return state;
});
Then('the picker shows cached progress without scanning the other projects', (state) => {
  expect(screen.getByRole('option', {name: 'team/b · 3/7 · 43%'})).toBeTruthy();
  expect(screen.getByRole('option', {name: 'team/c · Open roadmap'})).toBeTruthy();
  expect(screen.queryByText(/Checking \d+ of/)).toBeNull();
  return state;
});
