/** @file Verify the pure tooltip facts across evidence, stage and condition branches. */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import type {Session} from '../src/contracts';
import type {SessionFamily} from '../src/session-families';
import {
  activityOf,
  conditionOf,
  PROVISIONAL_BUDGET_NOTICE,
  PROVISIONAL_RECENCY_NOTICE,
  provisionalSelectionNotice,
  STAGES,
  STAGE_LABELS,
  type Activity
} from '../src/ui/board-model';
import {
  BRANCH_UNAVAILABLE,
  NO_PULL_REQUEST,
  taskTooltipFacts,
  type TaskTooltipFacts
} from '../src/ui/task-tooltip-facts';
import {createBoardSnapshot, familyOf, firstSession} from './board-fixtures';

/** One evidence-branch case with its expected tooltip provenance text. */
interface EvidenceCase {
  readonly name: string;
  readonly changes: Partial<Session>;
  readonly expected: string;
}

const evidenceCases: readonly EvidenceCase[] = [
  {name: 'lazy read', changes: {activitySource: 'lazy'}, expected: 'Read on demand; not journalled'},
  {name: 'synthetic demo', changes: {source: 'demo'}, expected: 'Synthetic demo record'},
  {
    name: 'metadata with earlier evidence',
    changes: {source: 'metadata', lastEvidenceGeneration: 3},
    expected: 'Carried forward from generation 3; metadata refresh'
  },
  {name: 'metadata only', changes: {source: 'metadata', lastEvidenceGeneration: null}, expected: 'Metadata only'},
  {
    name: 'no durable evidence',
    changes: {source: 'persisted', lastEvidenceGeneration: null},
    expected: 'No durable evidence recorded'
  },
  {
    name: 'carried forward',
    changes: {source: 'persisted', lastEvidenceGeneration: 2},
    expected: 'Carried forward from generation 2'
  },
  {
    name: 'durable current generation',
    changes: {source: 'persisted', lastEvidenceGeneration: 5, freshness: 'synced'},
    expected: 'Durable evidence in generation 5; synced'
  }
];

/** Independent inputs that select each generated tooltip fact. */
interface TooltipSeed {
  readonly title: string;
  readonly stage: Session['stage'];
  readonly activityState: Session['state'];
  readonly turnState: string | null;
  readonly source: Session['source'];
  readonly isLazy: boolean;
  readonly lastEvidenceGeneration: number | null;
  readonly freshness: Session['freshness'];
  readonly currentGeneration: number;
  readonly recencyIncomplete: boolean;
  readonly recencyBudgetLimited: boolean;
}

/** Generate failed and non-failed last-turn states, including arbitrary strings. */
const turnStateArbitrary = fc.oneof(
  fc.constant('failed'),
  fc.constantFrom('completed', 'running', 'FAILED', ''),
  fc.string({maxLength: 12})
);

/** Generate every independent tooltip input, including unknown turn states. */
const tooltipSeed: fc.Arbitrary<TooltipSeed> = fc.record({
  title: fc.string({maxLength: 24}),
  stage: fc.constantFrom(...STAGES),
  activityState: fc.constantFrom('idle', 'pending', 'running', 'waiting', 'unknown'),
  turnState: fc.option(turnStateArbitrary, {nil: null}),
  source: fc.constantFrom('metadata', 'persisted', 'demo'),
  isLazy: fc.boolean(),
  lastEvidenceGeneration: fc.option(fc.nat(), {nil: null}),
  freshness: fc.constantFrom('synced', 'unavailable', 'illustrative'),
  currentGeneration: fc.nat(),
  recencyIncomplete: fc.boolean(),
  recencyBudgetLimited: fc.boolean()
});

/** Copy the fixture session and apply one seed without inheriting lazy provenance. */
function seededSession(base: Session, seed: TooltipSeed, sessionId: string): Session {
  const session: Session = {
    ...base,
    sessionId,
    title: seed.title,
    stage: seed.stage,
    state: seed.activityState,
    latestTurn: seed.turnState === null ? null : {userTurnId: 'turn-1', state: seed.turnState},
    source: seed.source,
    lastEvidenceGeneration: seed.lastEvidenceGeneration,
    freshness: seed.freshness
  };
  return seed.isLazy ? {...session, activitySource: 'lazy'} : session;
}

/** Build a family whose context stage and selected activity are independently seeded. */
function seededFamily(contextSeed: TooltipSeed, activitySeed: TooltipSeed): SessionFamily {
  const base = firstSession(createBoardSnapshot());
  const context = seededSession(base, contextSeed, 'seeded-root');
  const activity = seededSession(base, activitySeed, 'seeded-activity');
  return {
    rootId: context.sessionId,
    context,
    activity,
    members: [context, activity],
    recencyIncomplete: activitySeed.recencyIncomplete,
    recencyBudgetLimited: activitySeed.recencyBudgetLimited
  };
}

/** A stable baseline for the explicit ownership case. */
const baseSeed: TooltipSeed = {
  title: 'Baseline task',
  stage: 'planning',
  activityState: 'idle',
  turnState: null,
  source: 'persisted',
  isLazy: false,
  lastEvidenceGeneration: null,
  freshness: 'unavailable',
  currentGeneration: 5,
  recencyIncomplete: false,
  recencyBudgetLimited: false
};

/** Override the baseline seed with explicit ownership values. */
function seedWith(overrides: Partial<TooltipSeed>): TooltipSeed {
  return {...baseSeed, ...overrides};
}

/** Return the glyph the failed-turn-first priority must select for one seed. */
function expectedGlyphOf(seed: TooltipSeed): string | null {
  if (seed.turnState === 'failed') return '!';
  if (seed.activityState === 'waiting') return '⌛';
  return null;
}

/** One seeded family paired with its projected tooltip facts. */
interface FamilyFacts {
  readonly family: SessionFamily;
  readonly facts: TaskTooltipFacts;
}

/** Build the family and facts shared by the single-seed property assertions. */
function familyFactsOf(seed: TooltipSeed): FamilyFacts {
  const family = seededFamily(seed, seed);
  return {family, facts: taskTooltipFacts(family, 'demo/repository-001', seed.currentGeneration)};
}

/** Assert one generated-family property over a fresh seed per run. */
function assertForEachSeed(assertion: (caseFacts: FamilyFacts) => void): void {
  fc.assert(fc.property(tooltipSeed, (seed) => assertion(familyFactsOf(seed))));
}

/** Project one context seed with an optional activity seed under the shared provenance. */
function factsOf(seed: TooltipSeed, activitySeed: TooltipSeed = seed): TaskTooltipFacts {
  return taskTooltipFacts(seededFamily(seed, activitySeed), 'demo/repository-001', seed.currentGeneration);
}

/** Build one open GitHub PR association with a numbered URL. */
function pr(number: number, title: string | null): Session['pullRequests'][number] {
  return {url: `https://github.com/a/b/pull/${number}`, title, status: 'open'};
}

const provisionalCases = [
  {incomplete: false, budgetLimited: false, expected: null},
  {incomplete: false, budgetLimited: true, expected: null},
  {incomplete: true, budgetLimited: false, expected: PROVISIONAL_RECENCY_NOTICE},
  {incomplete: true, budgetLimited: true, expected: PROVISIONAL_BUDGET_NOTICE}
] as const;

describe('task tooltip facts', () => {
  for (const {name, changes, expected} of evidenceCases) {
    it(`reports ${name} evidence without inferring activity`, () => {
      const session: Session = {...firstSession(createBoardSnapshot()), ...changes};
      const facts = taskTooltipFacts(familyOf(session), 'demo/repository-001', 5);

      expect(facts.evidence).toBe(expected);
      expect(facts.activity).toBe('idle');
      expect(facts.stage).toBe('Planning');
    });
  }

  it('keeps an unclassified stage and unknown activity explicit', () => {
    const session: Session = {
      ...firstSession(createBoardSnapshot()),
      stage: 'unclassified',
      state: 'unknown',
      latestTurn: null
    };
    const facts = taskTooltipFacts(familyOf(session), 'demo/repository-001', 5);

    expect(facts.stage).toBe('Unclassified');
    expect(facts.activity).toBe('unknown');
    expect(facts.condition).toBe('');
  });

  it('separates blocked activity from a failed last turn', () => {
    const session: Session = {
      ...firstSession(createBoardSnapshot()),
      state: 'waiting',
      latestTurn: {userTurnId: 'turn-1', state: 'failed'}
    };

    expect(taskTooltipFacts(familyOf(session), 'demo/repository-001', 5).condition).toBe(
      'blocked; last known turn failed'
    );
  });

  for (const {incomplete, budgetLimited, expected} of provisionalCases) {
    it(`selects ${expected ?? 'no notice'} when incomplete=${incomplete} and budgetLimited=${budgetLimited}`, () => {
      expect(provisionalSelectionNotice({recencyIncomplete: incomplete, recencyBudgetLimited: budgetLimited})).toBe(
        expected
      );
    });
  }
});

describe('task tooltip fact properties', () => {
  it('projects the generated stage and activity through their canonical mappings', () => {
    assertForEachSeed(({family, facts}) => {
      expect(facts.stage).toBe(STAGE_LABELS[family.context.stage]);
      expect(facts.activity).toBe(activityOf(family.activity.state));
    });
  });

  it('takes the title and stage from the root but runtime facts from the selected tab', () => {
    const contextSeed = seedWith({
      title: 'Root context task',
      stage: 'building',
      source: 'metadata',
      lastEvidenceGeneration: 2,
      freshness: 'unavailable'
    });
    const activitySeed = seedWith({
      title: 'Selected tab task',
      stage: 'merged',
      activityState: 'waiting',
      turnState: 'failed',
      source: 'persisted',
      lastEvidenceGeneration: 7,
      freshness: 'synced'
    });
    const family = seededFamily(contextSeed, activitySeed);
    const facts = taskTooltipFacts(family, 'demo/repository-001', contextSeed.currentGeneration);

    expect(facts.title).toBe('Root context task');
    expect(facts.stage).toBe('Building');
    expect(facts.activity).toBe('waiting');
    expect(facts.condition).toBe('blocked; last known turn failed');
    expect(facts.evidence).toBe('Carried forward from generation 7');
  });

  it('keeps stage and activity independent from the other facts', () => {
    fc.assert(
      fc.property(tooltipSeed, tooltipSeed, (seed, other) => {
        const baseline = factsOf(seed);
        const restaged = factsOf({...seed, stage: other.stage});
        const recast = factsOf(seed, {...seed, activityState: other.activityState, turnState: other.turnState});

        expect(restaged.activity).toBe(baseline.activity);
        expect(restaged.condition).toBe(baseline.condition);
        expect(restaged.evidence).toBe(baseline.evidence);
        expect(recast.stage).toBe(baseline.stage);
        expect(recast.evidence).toBe(baseline.evidence);
      })
    );
  });
});

describe('task tooltip condition properties', () => {
  it('derives blocked and failed-turn conditions only from their own facts', () => {
    assertForEachSeed(({family, facts}) => {
      expect(facts.condition.includes('blocked')).toBe(family.activity.state === 'waiting');
      expect(facts.condition.includes('last known turn failed')).toBe(family.activity.latestTurn?.state === 'failed');
    });
  });

  it('prioritizes the failed-turn glyph over the blocked glyph', () => {
    fc.assert(
      fc.property(tooltipSeed, (seed) => {
        expect(conditionOf(seededFamily(seed, seed).activity).glyph).toBe(expectedGlyphOf(seed));
      })
    );
  });

  it('maps arbitrary upstream activity strings without inventing a known state', () => {
    const knownActivities = new Map<string, Activity>([
      ['idle', 'idle'],
      ['pending', 'pending'],
      ['running', 'running'],
      ['waiting', 'waiting']
    ]);
    fc.assert(
      fc.property(fc.string(), (state) => {
        const expected = knownActivities.get(state.toLowerCase()) ?? 'unknown';

        expect(activityOf(state)).toBe(expected);
      })
    );
  });

  it('titles a task with its primary PR and names the branch and PR number', () => {
    const base: Session = {...firstSession(createBoardSnapshot()), title: 'Session wording', branchName: 'feat/x'};
    const facts = (changes: Partial<Session>) => taskTooltipFacts(familyOf({...base, ...changes}), 'a/b', 5);

    expect(facts({pullRequests: [pr(42, '  Show PR titles ')]})).toMatchObject({
      title: 'Show PR titles',
      branch: 'feat/x',
      pullRequest: '#42'
    });
    expect(facts({pullRequests: [pr(7, 'Lower'), pr(8, 'Upper')], primaryPrUrl: pr(8, null).url})).toMatchObject({
      title: 'Upper',
      pullRequest: '#8 (+1 more)'
    });
    expect(facts({pullRequests: [pr(9, '   ')]}).title).toBe('Session wording');
    expect(facts({pullRequests: [], branchName: null})).toMatchObject({
      title: 'Session wording',
      branch: BRANCH_UNAVAILABLE,
      pullRequest: NO_PULL_REQUEST
    });
    expect(facts({pullRequests: [{...pr(1, 'Odd'), url: 'https://example.invalid/review'}]}).pullRequest).toBe(
      'Number not supplied'
    );
  });
});
