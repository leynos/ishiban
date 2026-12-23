/** @file Check that late or mismatched Studio responses never replace current data. */
import {expect, it, mock} from 'bun:test';
import {act, render, renderHook, screen} from '@testing-library/react';
import {Schema} from 'effect';
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';
import {useRead} from '../src/ui/use-studio-read';
import {installStudioFetchMock, resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

/** Answer the detail request with a different issue. */
function foreignDetail(identity: {repository: string; issueNumber: number}) {
  return Response.json({
    freshness: 'refreshed',
    errorCategory: null,
    syncedAt: '2026-12-11T22:00:00Z',
    issue: {
      ...identity,
      title: 'Foreign issue',
      state: 'open',
      url: 'https://github.com/leynos/other/issues/1',
      authorLogin: 'leynos',
      milestoneTitle: null,
      labels: [],
      bodyMarkdown: 'Foreign body.',
      isBodyTruncated: false,
      commentCount: 0,
      commentsSyncedAt: null,
      coderabbitPromptMarkdown: null,
      roadmapAnchors: [],
      createdAt: '2026-12-10T10:00:00Z',
      updatedAt: '2026-12-11T21:00:00Z',
      comments: []
    }
  });
}

it.each([
  {repository: 'leynos/other', issueNumber: 104},
  {repository: 'leynos/ishiban', issueNumber: 108}
])('keeps the summary when the detail names $repository#$issueNumber', async (identity) => {
  installStudioFetchMock({routes: {'/api/v1/studio/issue': () => foreignDetail(identity)}});
  render(<IssueStudio isDemo={false} workspaceSlug="leynos" />);
  await screen.findByText(/Issue detail unavailable · using issue summaries/);
  const prompt = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt').value;
  expect(prompt).toContain('Implement roadmap milestone 4.2.1.');
  expect(prompt).not.toContain('Foreign');
});

const Frame = Schema.Struct({name: Schema.String});

it('ignores a response for a URL that is no longer current', async () => {
  const replies = new Map<string, (response: Response) => void>();
  const fetchSpy = mock(
    (input: RequestInfo | URL) =>
      new Promise<Response>((resolve) => {
        replies.set(String(input), resolve);
      })
  );
  globalThis.fetch = Object.assign(fetchSpy, {preconnect: () => null});
  const view = renderHook(({url}) => useRead(url, Frame), {initialProps: {url: '/first'}});
  view.rerender({url: '/second'});
  /** Deliver one body and let its promise chain settle. */
  const reply = (url: string, name: string) =>
    act(async () => {
      replies.get(url)?.(Response.json({name}));
      await Bun.sleep(0);
    });
  await reply('/second', 'second');
  expect(view.result.current?.data).toEqual({name: 'second'});
  await reply('/first', 'first');
  expect(view.result.current?.data).toEqual({name: 'second'});
  // The old frame must disappear in the same render that changes the URL.
  view.rerender({url: '/third'});
  expect(view.result.current).toBeUndefined();
});
