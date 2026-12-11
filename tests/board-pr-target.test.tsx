/** @file Verify non-default primary PR target indicators across board, inspector, and updates. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import {SessionSchema, type Session, type Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, createFamilySnapshot, firstSession, followingSnapshot} from './board-fixtures';

afterEach(cleanup);

/** Build the shared synthetic board session base. */
function sessionBase(): Session {
  return {...firstSession(createBoardSnapshot()), latestTurn: null};
}

interface TargetSessionOptions {
  readonly sessionId: string;
  readonly title: string;
  readonly url: string;
  readonly stage: Session['stage'];
  readonly state: Session['state'];
  readonly status: string;
  readonly baseRefName: string;
  readonly defaultBranchName?: string | null;
  readonly hasNonDefaultPrTarget: boolean;
}

/** Build a target session, omitting the default branch when it is unknown. */
function targetSession(options: TargetSessionOptions): Session {
  const base: Session = {
    ...sessionBase(),
    sessionId: options.sessionId,
    title: options.title,
    source: 'persisted',
    stage: options.stage,
    state: options.state,
    pullRequests: [
      {
        url: options.url,
        title: options.title,
        status: options.status,
        baseRefName: options.baseRefName,
        defaultBranchName: options.defaultBranchName ?? null
      }
    ],
    primaryPrBaseRef: options.baseRefName,
    hasNonDefaultPrTarget: options.hasNonDefaultPrTarget
  };
  return options.defaultBranchName === undefined ? base : {...base, primaryPrDefaultBranch: options.defaultBranchName};
}

/** Target session fixtures shared by the indicator assertions. */
const targetSessionOptions = {
  stacked: {
    sessionId: 'stacked-pr-session',
    title: 'Stacked feature work',
    url: 'https://github.com/leynos/ishiban/pull/12',
    stage: 'building',
    state: 'running',
    status: 'draft',
    baseRefName: 'feat/prerequisite',
    defaultBranchName: 'main',
    hasNonDefaultPrTarget: true
  },
  defaultTarget: {
    sessionId: 'default-pr-session',
    title: 'Mainline feature work',
    url: 'https://github.com/leynos/ishiban/pull/13',
    stage: 'refine',
    state: 'idle',
    status: 'open',
    baseRefName: 'master',
    defaultBranchName: 'master',
    hasNonDefaultPrTarget: false
  },
  assumedDefault: {
    sessionId: 'assumed-default-session',
    title: 'Assumed default work',
    url: 'https://github.com/leynos/ishiban/pull/14',
    stage: 'building',
    state: 'running',
    status: 'draft',
    baseRefName: 'feat/assumed',
    hasNonDefaultPrTarget: true
  }
} satisfies Record<string, TargetSessionOptions>;

it('marks only tasks whose primary PR targets a non-default branch and exposes accessible labels', async () => {
  const user = userEvent.setup();
  const nonDefault = targetSession(targetSessionOptions.stacked);
  const defaultTarget = targetSession(targetSessionOptions.defaultTarget);
  const assumedDefault = targetSession(targetSessionOptions.assumedDefault);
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
      snapshot={followingSnapshot([nonDefault, defaultTarget, assumedDefault, legacySession])}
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
  const initial = followingSnapshot([initialSession]);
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

it('shows the Noto Emoji rabbit only on idle CodeRabbit-reviewed tasks across board, list, and inspector', async () => {
  const user = userEvent.setup();
  const base: Session = {...firstSession(createBoardSnapshot()), latestTurn: null, source: 'persisted'};
  const idleReviewed: Session = {
    ...base,
    sessionId: 'idle-coderabbit',
    title: 'Resume after CodeRabbit',
    stage: 'refine',
    state: 'idle',
    pullRequests: [
      {
        url: 'https://github.com/leynos/ishiban/pull/201',
        title: 'Resume after CodeRabbit',
        status: 'open',
        hasCodeRabbitReview: true
      }
    ],
    hasCodeRabbitReview: true
  };
  const runningReviewed: Session = {
    ...idleReviewed,
    sessionId: 'running-coderabbit',
    title: 'Active with CodeRabbit',
    state: 'running'
  };

  const decoded = Schema.decodeUnknownSync(SessionSchema)(idleReviewed);
  expect(decoded.hasCodeRabbitReview).toBe(true);
  expect(decoded.pullRequests[0]?.hasCodeRabbitReview).toBe(true);

  const {container} = render(
    <Board connection="Connected" snapshot={followingSnapshot([idleReviewed, runningReviewed])} />
  );

  const idleMark = screen.getByRole('button', {
    name: /Resume after CodeRabbit; Refine; idle; CodeRabbit reviewed latest push/u
  });
  const runningMark = screen.getByRole('button', {name: /Active with CodeRabbit; Refine; running/u});
  expect(idleMark.getAttribute('data-coderabbit-review')).toBe('true');
  expect(idleMark.querySelector<HTMLImageElement>('img.session-mark__rabbit')?.getAttribute('src')).toBe(
    '/coderabbit-rabbit.svg'
  );
  expect(runningMark.getAttribute('data-coderabbit-review')).toBeNull();
  expect(runningMark.querySelector('img.session-mark__rabbit')).toBeNull();
  expect(container.querySelector('.board-summary')?.textContent).toContain('idle PR reviewed by CodeRabbit');

  await user.click(idleMark);
  const inspector = screen.getByRole('complementary', {name: 'Session inspector'});
  expect(within(inspector).getByText('CodeRabbit review')).toBeTruthy();
  expect(within(inspector).getByText('Reviewed latest push (no commits since)')).toBeTruthy();

  await user.click(screen.getByRole('button', {name: 'List'}));
  const listMark = screen.getByRole('button', {
    name: /Resume after CodeRabbit; Refine; idle; CodeRabbit reviewed latest push/u
  });
  expect(listMark.getAttribute('data-coderabbit-review')).toBe('true');
  expect(listMark.querySelector<HTMLImageElement>('img.session-list-item__rabbit')?.getAttribute('src')).toBe(
    '/coderabbit-rabbit.svg'
  );
});
