/** @file Verify the selected PR across the board mark and docked inspector. */
import {afterEach, expect, it} from 'bun:test';
import {act, cleanup, fireEvent, render, screen} from '@testing-library/react';
import {Board} from '../src/ui/board';
import {TASK_TOOLTIP_INSPECTOR_HINT} from '../src/ui/task-tooltip';
import {createBoardSnapshot, firstSession, markByTitle} from './board-fixtures';
import {AXINITE_DEPENDENT_FACTS, AXINITE_PREREQUISITE_FACTS} from './pr-stack-fixtures';
import {mockDetailResponse} from './inspector-fetch-fixture';
import {tooltipElement, tooltipTitle} from './task-tooltip-harness';

afterEach(cleanup);

const base = {url: 'https://github.com/leynos/axinite/pull/1', title: 'Foundation', status: 'open'};
const tip = {url: 'https://github.com/leynos/axinite/pull/2', title: 'Rollout', status: 'open'};
const snapshot = createBoardSnapshot();
const session = {
  ...firstSession(snapshot),
  repoFullName: 'leynos/axinite',
  branchName: 'rollout',
  pullRequests: [base, tip]
};

/** Compare the visible heading and details with the announcement on the same trigger. */
async function expectTip(mark: HTMLElement) {
  await act(async () => mark.focus());
  expect(tooltipTitle()).toBe(tip.title);
  const rows = [...(tooltipElement()?.querySelectorAll('dt') ?? [])];
  const value = (label: string) => rows.find((row) => row.textContent === label)?.nextElementSibling?.textContent;
  expect(value('Pull request')).toBe('#2 (+1 more)');
  expect(value('Branch')).toBe('rollout');
  const description = document.querySelector(`#${CSS.escape(mark.getAttribute('aria-describedby') ?? '')}`);
  expect(description?.textContent).toBe(
    `Pull request #2 (+1 more): Rollout; branch rollout. ${TASK_TOOLTIP_INSPECTOR_HINT}`
  );
}

it('announces the primary PR when its URL sorts after the prerequisite', async () => {
  render(<Board connection="demo" snapshot={{...snapshot, sessions: [{...session, primaryPrUrl: tip.url}]}} />);
  await expectTip(markByTitle(session.title));
});

it('says when the primary PR was inferred from a branch', async () => {
  const inferred = {...base, inferredFrom: 'leynos/axinite:rollout'};
  render(<Board connection="demo" snapshot={{...snapshot, sessions: [{...session, pullRequests: [inferred]}]}} />);
  await act(async () => markByTitle(session.title).focus());
  expect(tooltipElement()?.textContent).toContain('#1 (inferred from branch)');
});

it('shares the proven stack tip with the inspector without a persisted primary URL', async () => {
  const identity = {workspaceId: snapshot.workspaceId, sessionId: session.sessionId, lastEventId: session.lastEventId};
  const stack = {[base.url]: {...AXINITE_PREREQUISITE_FACTS, mergedAt: null}, [tip.url]: AXINITE_DEPENDENT_FACTS};
  const fetchSpy = mockDetailResponse((url) =>
    String(url).includes('session-agent')
      ? Response.json({...identity, agent: null})
      : Response.json({...identity, titles: {}, stack})
  );
  try {
    render(
      <Board
        connection="demo"
        snapshot={{...snapshot, sessions: [{...session, source: 'persisted', primaryPrUrl: null}]}}
      />
    );
    const mark = markByTitle(session.title);
    fireEvent.click(mark);
    const heading = await screen.findByRole('heading', {name: 'Rollout #2'});
    expect(heading.querySelector('a')?.getAttribute('href')).toBe(tip.url);
    const requests = fetchSpy.mock.calls.length;
    await expectTip(mark);
    expect(fetchSpy).toHaveBeenCalledTimes(requests);
  } finally {
    fetchSpy.mockRestore();
  }
});
