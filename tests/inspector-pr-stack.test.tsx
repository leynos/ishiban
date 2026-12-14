/** @file Verify the inspector heading against the axinite stacked PR family. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import type {Session} from '../src/contracts';
import {SessionInspector} from '../src/ui/session-inspector';
import {createBoardSnapshot, firstSession} from './board-fixtures';
import {AXINITE_DEPENDENT, AXINITE_PREREQUISITE} from './pr-stack-fixtures';

afterEach(cleanup);

/** Build the inspector element under the shared test contract. */
function inspectorElement(session: Session) {
  return <SessionInspector session={session} workspaceId="workspace-1" currentGeneration={1} onClose={() => {}} />;
}

/** Render the inspector for one session. */
function renderInspector(session: Session) {
  return render(inspectorElement(session));
}

it.each([false, true])('keeps the dependent PR as heading across catalogue order %s', (reverse) => {
  const original = firstSession(createBoardSnapshot());
  const pullRequests = reverse ? [AXINITE_DEPENDENT, AXINITE_PREREQUISITE] : [AXINITE_PREREQUISITE, AXINITE_DEPENDENT];
  const {rerender} = renderInspector({
    ...original,
    pullRequests: pullRequests.map((pr) => (pr.url === AXINITE_PREREQUISITE.url ? {...pr, title: null} : pr))
  });
  const heading = screen.getByRole('heading', {name: `${AXINITE_DEPENDENT.title} #364`, level: 3});
  expect(within(heading).getByRole('link', {name: AXINITE_DEPENDENT.title}).getAttribute('href')).toBe(
    AXINITE_DEPENDENT.url
  );
  expect(screen.getByText(original.title).className).toBe('session-inspector__subtitle');
  rerender(inspectorElement({...original, pullRequests}));
  const rerenderedHeading = screen.getByRole('heading', {name: `${AXINITE_DEPENDENT.title} #364`, level: 3});
  expect(within(rerenderedHeading).getByRole('link', {name: AXINITE_DEPENDENT.title}).getAttribute('href')).toBe(
    AXINITE_DEPENDENT.url
  );
});

it('does not substitute a prerequisite title when the top PR title is unavailable', () => {
  const original = firstSession(createBoardSnapshot());
  renderInspector({
    ...original,
    pullRequests: [AXINITE_PREREQUISITE, {...AXINITE_DEPENDENT, title: null}]
  });
  const heading = screen.getByRole('heading', {name: original.title, level: 3});
  expect(within(heading).queryByRole('link')).toBeNull();
  expect(heading.querySelector('.session-pr-number')).toBeNull();
  expect(screen.queryByRole('heading', {name: `${AXINITE_PREREQUISITE.title} #740`, level: 3})).toBeNull();
});

it('uses the persisted primary identity for the heading without stack facts', () => {
  const original = firstSession(createBoardSnapshot());
  renderInspector({
    ...original,
    pullRequests: [AXINITE_PREREQUISITE, AXINITE_DEPENDENT],
    primaryPrUrl: AXINITE_PREREQUISITE.url
  });
  const heading = screen.getByRole('heading', {name: `${AXINITE_PREREQUISITE.title} #740`, level: 3});
  expect(within(heading).getByRole('link', {name: AXINITE_PREREQUISITE.title}).getAttribute('href')).toBe(
    AXINITE_PREREQUISITE.url
  );
});
