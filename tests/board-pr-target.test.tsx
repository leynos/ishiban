/** @file Verify non-default primary PR target indicators across board, inspector, and updates. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import {SessionSchema, type Session, type Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, createFamilySnapshot, firstSession} from './board-fixtures';

afterEach(cleanup);

/** Build a board snapshot with explicit PR target facts on one or more sessions. */
function targetSnapshot(sessions: readonly Session[]): Snapshot {
  const baseline = createBoardSnapshot();
  return {
    ...baseline,
    collector: {...baseline.collector, state: 'following'},
    sessions: [...sessions]
  };
}

/** Build the shared synthetic board session base. */
function sessionBase(): Session {
  return {...firstSession(createBoardSnapshot()), latestTurn: null};
}

/** Build a session whose stacked PR targets a non-default branch. */
function stackedSession(): Session {
  return {
    ...sessionBase(),
    sessionId: 'stacked-pr-session',
    title: 'Stacked feature work',
    source: 'persisted',
    stage: 'building',
    state: 'running',
    pullRequests: [
      {
        url: 'https://github.com/leynos/ishiban/pull/12',
        title: 'Stacked feature work',
        status: 'draft',
        baseRefName: 'feat/prerequisite',
        defaultBranchName: 'main'
      }
    ],
    primaryPrBaseRef: 'feat/prerequisite',
    primaryPrDefaultBranch: 'main',
    hasNonDefaultPrTarget: true
  };
}

/** Build a session whose primary PR targets the repository default. */
function defaultTargetSession(): Session {
  return {
    ...sessionBase(),
    sessionId: 'default-pr-session',
    title: 'Mainline feature work',
    source: 'persisted',
    stage: 'refine',
    state: 'idle',
    pullRequests: [
      {
        url: 'https://github.com/leynos/ishiban/pull/13',
        title: 'Mainline feature work',
        status: 'open',
        baseRefName: 'master',
        defaultBranchName: 'master'
      }
    ],
    primaryPrBaseRef: 'master',
    primaryPrDefaultBranch: 'master',
    hasNonDefaultPrTarget: false
  };
}

/** Build a non-default session with no repository default reported. */
function assumedDefaultSession(): Session {
  return {
    ...sessionBase(),
    sessionId: 'assumed-default-session',
    title: 'Assumed default work',
    source: 'persisted',
    stage: 'building',
    state: 'running',
    pullRequests: [
      {
        url: 'https://github.com/leynos/ishiban/pull/14',
        title: 'Assumed default work',
        status: 'draft',
        baseRefName: 'feat/assumed',
        defaultBranchName: null
      }
    ],
    primaryPrBaseRef: 'feat/assumed',
    hasNonDefaultPrTarget: true
  };
}

it('marks only tasks whose primary PR targets a non-default branch and exposes accessible labels', async () => {
  const user = userEvent.setup();
  const nonDefault = stackedSession();
  const defaultTarget = defaultTargetSession();
  const assumedDefault = assumedDefaultSession();
  const legacySession: Session = {
    ...sessionBase(),
    sessionId: 'legacy-session',
    title: 'Legacy projection',
    source: 'persisted',
    stage: 'planning',
    state: 'idle',
    pullRequests: []
  };

  render(
    <Board
      connection="Connected"
      snapshot={targetSnapshot([nonDefault, defaultTarget, assumedDefault, legacySession])}
    />
  );

  const stackedMark = screen.getByRole('button', {
    name: /Stacked feature work; Building; running; PR targets feat\/prerequisite instead of main/u
  });
  const defaultMark = screen.getByRole('button', {name: /Mainline feature work; Refine; idle/u});
  const assumedMark = screen.getByRole('button', {
    name: /Assumed default work; Building; running; PR targets feat\/assumed instead of main \(repository default unavailable; assumed\)/u
  });
  const legacyMark = screen.getByRole('button', {name: /Legacy projection; Planning; idle/u});

  expect(stackedMark.getAttribute('data-non-default-pr-target')).toBe('true');
  expect(defaultMark.getAttribute('data-non-default-pr-target')).toBeNull();
  expect(defaultMark.getAttribute('aria-label')).toContain('PR targets master (default)');
  expect(assumedMark.getAttribute('aria-label')).toContain('repository default unavailable; assumed');
  expect(legacyMark.getAttribute('data-non-default-pr-target')).toBeNull();
  expect(document.querySelector('.session-mark--empty')?.getAttribute('data-non-default-pr-target')).toBeNull();

  await user.click(stackedMark);
  const inspector = screen.getByRole('complementary', {name: 'Session inspector'});
  expect(within(inspector).getByText('PR target')).toBeTruthy();
  expect(within(inspector).getByText('feat/prerequisite (non-default; default: main)')).toBeTruthy();

  await user.click(assumedMark);
  expect(within(inspector).getByText('feat/assumed (non-default; default: main; assumed)')).toBeTruthy();

  await user.click(screen.getByRole('button', {name: 'List'}));
  const listMark = screen.getByRole('button', {
    name: /Stacked feature work; Building; running; PR targets feat\/prerequisite instead of main/u
  });
  expect(listMark.getAttribute('data-non-default-pr-target')).toBe('true');
  expect(listMark.textContent).toContain('PR targets feat/prerequisite instead of main');
});

it('derives the non-default PR target cue from the family root context, not the active child tab', () => {
  const familySnapshot = createFamilySnapshot(1);
  const [root, child] = familySnapshot.sessions;
  if (!root || !child) throw new Error('Expected root and child family sessions.');
  const updatedSnapshot: Snapshot = {
    ...familySnapshot,
    sessions: [
      {
        ...root,
        primaryPrBaseRef: 'release/2.0',
        primaryPrDefaultBranch: 'master',
        hasNonDefaultPrTarget: true
      },
      {
        ...child,
        hasNonDefaultPrTarget: false
      }
    ]
  };

  render(<Board connection="Connected" snapshot={updatedSnapshot} />);
  const mark = screen.getByRole('button', {
    name: /Root planning work; Refine; running; PR targets release\/2\.0 instead of master/u
  });
  expect(mark.getAttribute('data-family-id')).toBe('root-0');
  expect(mark.getAttribute('data-session-id')).toBe('child-0');
  expect(mark.getAttribute('data-non-default-pr-target')).toBe('true');
});

it('retargets a live PR and attaches the update pulse revision', () => {
  const base: Session = {...firstSession(createBoardSnapshot()), latestTurn: null};
  const initialSession: Session = {
    ...base,
    sessionId: 'retarget-session',
    source: 'persisted',
    stage: 'refine',
    primaryPrBaseRef: 'feat/base',
    primaryPrDefaultBranch: 'main',
    hasNonDefaultPrTarget: true,
    lastEventId: 10
  };
  const initial = targetSnapshot([initialSession]);
  const {rerender} = render(<Board connection="Connected" snapshot={initial} />);

  const retargeted: Snapshot = {
    ...initial,
    cursor: 11,
    sessions: [
      {
        ...initialSession,
        primaryPrBaseRef: 'main',
        hasNonDefaultPrTarget: false,
        lastEventId: 11
      }
    ]
  };
  rerender(<Board connection="Connected" snapshot={retargeted} />);

  const mark = screen.getByRole('button', {name: /Synthetic planning task 01/u});
  expect(mark.getAttribute('data-non-default-pr-target')).toBeNull();
  expect(mark.getAttribute('data-update-revision')).toBe('11');
  const pulse = mark.querySelector('.session-update-pulse');
  expect(pulse).not.toBeNull();
  expect(pulse?.getAttribute('data-session-update-pulse')).toBe('11');
});

it('decodes both legacy projections and projections with primary PR target metadata', () => {
  const baseline = firstSession(createBoardSnapshot());
  const legacyDecoded = Schema.decodeUnknownSync(SessionSchema)(baseline);
  expect(legacyDecoded.hasNonDefaultPrTarget).toBeUndefined();

  const enrichedDecoded = Schema.decodeUnknownSync(SessionSchema)({
    ...baseline,
    pullRequests: [
      {
        url: 'https://github.com/leynos/ishiban/pull/99',
        title: 'Stacked',
        status: 'open',
        baseRefName: 'feat/base',
        defaultBranchName: 'main'
      }
    ],
    primaryPrBaseRef: 'feat/base',
    primaryPrDefaultBranch: 'main',
    hasNonDefaultPrTarget: true
  });
  expect(enrichedDecoded.hasNonDefaultPrTarget).toBe(true);
  expect(enrichedDecoded.primaryPrBaseRef).toBe('feat/base');
  expect(enrichedDecoded.primaryPrDefaultBranch).toBe('main');
});
