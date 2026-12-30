/** @file Verify idle-awaiting-background-task rendering, filtering, inspector, and updates. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import {SessionSchema, type Session, type Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, firstSession, followingSnapshot} from './board-fixtures';

afterEach(cleanup);

/** Build a representative mixed-activity board snapshot for background-task tests. */
function backgroundTaskSessions(): readonly Session[] {
  const base: Session = {...firstSession(createBoardSnapshot()), latestTurn: null, source: 'persisted'};
  return [
    {
      ...base,
      sessionId: 'bg-direct',
      title: 'Awaiting CI automation',
      stage: 'building',
      state: 'awaiting_background',
      hasBackgroundTask: true,
      backgroundTaskSources: ['automation', 'schedule']
    },
    {
      ...base,
      sessionId: 'bg-derived',
      title: 'Awaiting scheduled wakeup',
      stage: 'refine',
      state: 'awaiting_background',
      hasBackgroundTask: true,
      backgroundTaskSources: ['schedule']
    },
    {
      ...base,
      sessionId: 'running-with-bg',
      title: 'Actively running with schedule',
      stage: 'refine',
      state: 'running',
      hasBackgroundTask: true,
      backgroundTaskSources: ['schedule']
    },
    {
      ...base,
      sessionId: 'plain-idle',
      title: 'Plain idle session',
      stage: 'planning',
      state: 'idle',
      hasBackgroundTask: false,
      backgroundTaskSources: []
    }
  ];
}

it('renders awaiting background marks with an automation cue only on the matching source', () => {
  render(<Board connection="Connected" snapshot={followingSnapshot(backgroundTaskSessions())} />);

  const keyTiles = [...document.querySelectorAll('.board-summary__key .session-mark--key')];
  expect(keyTiles).toHaveLength(6);
  expect(keyTiles.every((tile) => tile.tagName === 'SPAN' && tile.getAttribute('aria-hidden') === 'true')).toBe(true);
  expect(keyTiles.map((tile) => tile.querySelector('span')?.textContent)).toEqual(['↗', '○', '!', '◷', '·', '?']);

  const directMark = screen.getByRole('button', {
    name: /Awaiting CI automation; Building; idle \(awaiting background task\)/u
  });
  const derivedMark = screen.getByRole('button', {
    name: /Awaiting scheduled wakeup; Refine; idle \(awaiting background task\)/u
  });
  const runningMark = screen.getByRole('button', {
    name: /Actively running with schedule; Refine; running/u
  });
  const idleMark = screen.getByRole('button', {
    name: /Plain idle session; Planning; idle;/u
  });

  expect(directMark.className).toContain('activity-awaiting-background');
  expect(directMark.querySelector('span')?.textContent).toBe('A');
  expect(directMark.getAttribute('data-idle-automation')).toBe('true');
  expect(derivedMark.className).toContain('activity-awaiting-background');
  expect(derivedMark.querySelector('span')?.textContent).toBe('○');
  expect(derivedMark.hasAttribute('data-idle-automation')).toBe(false);
  expect(runningMark.className).toContain('activity-running');
  expect(runningMark.querySelector('span')?.textContent).toBe('↗');
  expect(idleMark.className).toContain('activity-idle');
  expect(idleMark.querySelector('span')?.textContent).toBe('·');
});

it('shows background-work provenance in the inspector and filters awaiting_background across board and list views', async () => {
  const user = userEvent.setup();
  render(<Board connection="Connected" snapshot={followingSnapshot(backgroundTaskSessions())} />);

  await user.click(
    screen.getByRole('button', {name: /Awaiting CI automation; Building; idle \(awaiting background task\)/u})
  );
  const inspector = screen.getByRole('complementary', {name: 'Session inspector'});
  expect(within(inspector).getByText('idle (awaiting background task)')).toBeTruthy();
  expect(within(inspector).getByText('Background work')).toBeTruthy();
  expect(within(inspector).getByText('automation, schedule')).toBeTruthy();

  await user.selectOptions(screen.getByRole('combobox', {name: 'Filter by activity'}), 'awaiting_background');
  expect(screen.queryByRole('button', {name: /Awaiting CI automation/u})).not.toBeNull();
  expect(screen.queryByRole('button', {name: /Awaiting scheduled wakeup/u})).not.toBeNull();
  expect(screen.queryByRole('button', {name: /Actively running with schedule/u})).toBeNull();
  expect(screen.queryByRole('button', {name: /Plain idle session/u})).toBeNull();

  await user.click(screen.getByRole('button', {name: 'List'}));
  expect(screen.getByRole('button', {name: /Awaiting CI automation/u}).textContent).toContain(
    'idle (awaiting background task)'
  );
});

it('pulses when a live update transitions a session between idle and awaiting_background', () => {
  const base: Session = {
    ...firstSession(createBoardSnapshot()),
    latestTurn: null,
    source: 'persisted',
    sessionId: 'bg-pulse',
    title: 'Background transition',
    state: 'idle',
    hasBackgroundTask: false,
    lastEventId: 20
  };
  const initial = followingSnapshot([base]);
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);

  const updated: Snapshot = {
    ...initial,
    cursor: 21,
    sessions: [
      {
        ...base,
        state: 'awaiting_background',
        hasBackgroundTask: true,
        backgroundTaskSources: ['automation'],
        lastEventId: 21
      }
    ]
  };
  rerender(<Board connection="Connected" snapshot={updated} />);

  const mark = screen.getByRole('button', {
    name: /Background transition; Planning; idle \(awaiting background task\)/u
  });
  expect(mark.getAttribute('data-update-revision')).toBe('21');
});

it('pulses for a journalled background transition despite a retained lazy activity overlay', () => {
  const base: Session = {
    ...firstSession(createBoardSnapshot()),
    latestTurn: null,
    source: 'persisted',
    sessionId: 'bg-lazy-pulse',
    title: 'Lazy background transition',
    state: 'idle',
    activitySource: 'lazy',
    hasBackgroundTask: false,
    lastEventId: 30
  };
  const initial = followingSnapshot([base]);
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);

  rerender(
    <Board
      connection="Connected"
      snapshot={{
        ...initial,
        cursor: 31,
        sessions: [
          {
            ...base,
            state: 'awaiting_background',
            hasBackgroundTask: true,
            backgroundTaskSources: ['schedule'],
            lastEventId: 31
          }
        ]
      }}
    />
  );

  const mark = screen.getByRole('button', {
    name: /Lazy background transition; Planning; idle \(awaiting background task\)/u
  });
  expect(mark.getAttribute('data-update-revision')).toBe('31');
});

it('decodes awaiting_background and optional background-task provenance in SessionSchema', () => {
  const decoded = Schema.decodeUnknownSync(SessionSchema)({
    ...firstSession(createBoardSnapshot()),
    state: 'awaiting_background',
    hasBackgroundTask: true,
    backgroundTaskSources: ['automation', 'schedule', 'native_background']
  });
  expect(decoded.state).toBe('awaiting_background');
  expect(decoded.hasBackgroundTask).toBe(true);
  expect(decoded.backgroundTaskSources).toEqual(['automation', 'schedule', 'native_background']);
});
