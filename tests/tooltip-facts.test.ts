/** @file Verify the pure tooltip facts across evidence, stage and condition branches. */
import {describe, expect, it} from 'bun:test';
import type {Session} from '../src/contracts';
import {
  PROVISIONAL_BUDGET_NOTICE,
  PROVISIONAL_RECENCY_NOTICE,
  provisionalSelectionNotice,
  taskTooltipFacts
} from '../src/ui/board-model';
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

  it('selects the recency and budget provisional notices independently', () => {
    expect(provisionalSelectionNotice(false, false)).toBeNull();
    expect(provisionalSelectionNotice(true, false)).toBe(PROVISIONAL_RECENCY_NOTICE);
    expect(provisionalSelectionNotice(true, true)).toBe(PROVISIONAL_BUDGET_NOTICE);
  });
});
