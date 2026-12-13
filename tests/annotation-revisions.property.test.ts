/** @file Exercise annotation revision ordering across generated response and stream histories. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {AnnotationRevisions} from '../src/annotation-revisions';
import type {TaskAnnotation} from '../src/contracts';

type Operation =
  | {kind: 'reset'; revision: number}
  | {kind: 'baseline'; revision: number}
  | {kind: 'response' | 'stream'; taskId: string; revision: number};

const revision = fc.integer({min: 0, max: 8});
const operation = fc.oneof(
  revision.map((value): Operation => ({kind: 'reset', revision: value})),
  revision.map((value): Operation => ({kind: 'baseline', revision: value})),
  fc.record({
    kind: fc.constantFrom<'response' | 'stream'>('response', 'stream'),
    taskId: fc.constantFrom('one', 'two'),
    revision
  })
);

/** Give model rows a stable status and timestamp while their notes vary. */
function annotation(note: string): TaskAnnotation {
  return {status: 'blocked', note, updatedAt: '2026-12-09T20:40:00Z'};
}

/** Keep the expected visible rows separate from the production revision tracker. */
class ReferenceHistory {
  streamRevision = 0;
  outstanding = new Map<string, number>();
  visible: Record<string, TaskAnnotation> = {};

  reset(revision: number): void {
    this.streamRevision = revision;
    this.outstanding.clear();
    this.visible = {};
  }

  baseline(revision: number): Record<string, TaskAnnotation> | undefined {
    if (revision < this.streamRevision) return undefined;
    const merged = new Map<string, TaskAnnotation>([['one', annotation('baseline')]]);
    for (const [taskId, pending] of this.outstanding) {
      if (pending <= revision) continue;
      const retained = this.visible[taskId];
      if (retained) merged.set(taskId, retained);
      else merged.delete(taskId);
    }
    this.streamRevision = revision;
    this.prune();
    const rows = Object.fromEntries(merged);
    this.visible = rows;
    return rows;
  }

  accept(step: Extract<Operation, {taskId: string}>): boolean {
    if (step.revision <= this.streamRevision) return false;
    return step.kind === 'response' ? this.acceptResponse(step) : this.acceptStream(step);
  }

  private acceptResponse(step: Extract<Operation, {taskId: string}>): boolean {
    const pending = this.outstanding.get(step.taskId) ?? 0;
    if (step.revision <= pending) return false;
    this.outstanding.set(step.taskId, step.revision);
    this.visible[step.taskId] = annotation(String(step.revision));
    return true;
  }

  private acceptStream(step: Extract<Operation, {taskId: string}>): boolean {
    const pending = this.outstanding.get(step.taskId) ?? 0;
    this.streamRevision = step.revision;
    this.prune();
    const visible = step.revision >= pending;
    if (visible) this.visible[step.taskId] = annotation(String(step.revision));
    return visible;
  }

  private prune(): void {
    for (const [taskId, revision] of this.outstanding) {
      if (revision <= this.streamRevision) this.outstanding.delete(taskId);
    }
  }
}

/** Compare each generated transition with the independent visible-row model. */
function verifyHistory(operations: readonly Operation[]): void {
  const tracker = new AnnotationRevisions();
  const reference = new ReferenceHistory();
  for (const step of operations) {
    if (step.kind === 'reset') {
      tracker.reset(step.revision);
      reference.reset(step.revision);
    } else if (step.kind === 'baseline') {
      const before = reference.visible;
      const expected = reference.baseline(step.revision);
      expect(tracker.baseline({one: annotation('baseline')}, before, step.revision)).toEqual(expected);
    } else {
      expect(tracker.accept(step.taskId, step.revision, step.kind)).toBe(reference.accept(step));
    }
  }
}

it('preserves monotonic stream evidence and pending local responses across generated histories', () => {
  fc.assert(fc.property(fc.array(operation, {minLength: 1, maxLength: 30}), verifyHistory), {numRuns: 100});
});
