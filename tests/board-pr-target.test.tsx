/** @file Verify GitHub project links and PR target indicators across board and inspector. */
import {afterEach, expect, it} from 'bun:test';
import {readFileSync} from 'node:fs';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import {SessionSchema, type Session, type Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {REPOSITORY_UNAVAILABLE} from '../src/ui/board-model';
import {DEFAULT_PR_TARGET_BRANCH} from '../src/ui/pr-target';
import {createBoardSnapshot, createFamilySnapshot, firstSession, followingSnapshot} from './board-fixtures';
import {repositoryBoard, repositoryInspector} from './repository-link-fixtures';

afterEach(cleanup);

it('uses the domain fallback for browser target labels', () => {
  const source = readFileSync('ishiban/primary_pr.py', 'utf8');
  const assigned = /^DEFAULT_BRANCH_FALLBACK = ("[^"\r\n]+")\r?$/mu.exec(source);
  if (!assigned?.[1]) throw new Error('Expected a JSON-compatible domain fallback assignment.');
  expect(DEFAULT_PR_TARGET_BRANCH).toBe(JSON.parse(assigned[1]));
});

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

/** Assert that a link points to the expected HTTPS destination in a new safe browsing context. */
function expectExternalLink(link: HTMLElement, href: string): void {
  expect({
    href: link.getAttribute('href'),
    rel: link.getAttribute('rel'),
    target: link.getAttribute('target')
  }).toEqual({href, rel: 'noreferrer', target: '_blank'});
}

/** Verify both destinations wherever a repository name appears. */
function expectRepositoryLinks(container: HTMLElement, slug: string): void {
  const links = within(container);
  expectExternalLink(links.getByRole('link', {name: `GitHub issues for ${slug}`}), `https://github.com/${slug}/issues`);
  expectExternalLink(
    links.getByRole('link', {name: `GitHub pull requests for ${slug}`}),
    `https://github.com/${slug}/pulls`
  );
}

it('renders GitHub issues and pull-request links in repository table rows and exception headings', () => {
  const container = repositoryBoard('live');

  const rowHeader = container.querySelector<HTMLTableCellElement>(
    'tr[data-repository-row="leynos/ishiban"] th.repository-name'
  );
  expect(rowHeader).not.toBeNull();
  if (rowHeader === null) {
    throw new Error('Expected repository row header for leynos/ishiban');
  }
  expectRepositoryLinks(rowHeader, 'leynos/ishiban');

  const missingRow = container.querySelector<HTMLTableRowElement>(
    `tr[data-repository-row="${REPOSITORY_UNAVAILABLE}"]`
  );
  expect(missingRow?.querySelectorAll('th.repository-name a')).toHaveLength(0);

  const unclassifiedSection = container.querySelector<HTMLElement>('section[data-exception-stage="unclassified"]');
  expect(unclassifiedSection).not.toBeNull();
  if (unclassifiedSection === null) {
    throw new Error('Expected unclassified workflow exception group');
  }
  expectRepositoryLinks(unclassifiedSection, 'leynos/netsuke');
});

it('omits GitHub project links for synthetic demo repositories', () => {
  const container = repositoryBoard('demo');
  expect(container.querySelectorAll('.repository-link')).toHaveLength(0);
});

it('renders GitHub repository links in the docked inspector for live sessions only', () => {
  const {container, rerender} = render(repositoryInspector('persisted'));
  expectRepositoryLinks(container, 'leynos/ishiban');

  rerender(repositoryInspector('demo'));
  expect(screen.queryByRole('link', {name: 'GitHub issues for leynos/ishiban'})).toBeNull();
  expect(screen.queryByRole('link', {name: 'GitHub pull requests for leynos/ishiban'})).toBeNull();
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
