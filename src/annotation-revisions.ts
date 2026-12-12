/** @file Keep ordered annotation stream progress separate from pending local saves. */
import type {TaskAnnotation} from './contracts';

/** Track only local responses awaiting confirmation from the ordered stream. */
export class AnnotationRevisions {
  private streamRevision = 0;
  private readonly pending = new Map<string, number>();

  /** Reset after a full snapshot replaces the workspace. */
  reset(revision: number): void {
    this.streamRevision = revision;
    this.pending.clear();
  }

  /** Accept a response or ordered stream event only while it adds evidence. */
  accept(taskId: string, revision: number, source: 'response' | 'stream'): boolean {
    if (revision <= this.streamRevision) return false;
    if (source === 'response') {
      if (revision <= (this.pending.get(taskId) ?? 0)) return false;
      this.pending.set(taskId, revision);
      return true;
    }
    this.streamRevision = revision;
    this.prune();
    return revision >= (this.pending.get(taskId) ?? 0);
  }

  /** Merge an authoritative baseline while retaining newer local responses. */
  baseline(
    annotations: Readonly<Record<string, TaskAnnotation>>,
    current: Readonly<Record<string, TaskAnnotation>> | undefined,
    revision: number
  ): Record<string, TaskAnnotation> | undefined {
    if (revision < this.streamRevision) return undefined;
    const merged = {...annotations};
    for (const [taskId, pendingRevision] of this.pending) {
      if (pendingRevision <= revision) continue;
      const retained = current?.[taskId];
      if (retained) merged[taskId] = retained;
      else delete merged[taskId];
    }
    this.streamRevision = revision;
    this.prune();
    return merged;
  }

  private prune(): void {
    for (const [taskId, revision] of this.pending) {
      if (revision <= this.streamRevision) this.pending.delete(taskId);
    }
  }
}
