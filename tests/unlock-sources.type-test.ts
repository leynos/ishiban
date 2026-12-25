/** @file Compile-only checks of the evidence and outlook types that unlock scoring accepts. */
import type {RoadmapGraph} from '../src/studio-contracts';
import {type Item, openRange, resolve, type Snapshot} from '../src/ui/gist/external';
import {type Portfolio, unlocks} from '../src/ui/gist/unlocks';
import {type Outlook, rankUnlocks} from '../src/unlock-policy';

type Equal<A, B> = (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;

type Task = (typeof RoadmapGraph.Type)['tasks'][number];
type Judged<T extends Item | Task> = ReturnType<typeof openRange<T>>;

/** Each entry must be `true`, so a mismatched type is a type error. */
export const proofs: [
  Equal<Snapshot, Snapshot<Item>>,
  Equal<Judged<Item>, Item[] | undefined>,
  Equal<Judged<Task>, Task[] | undefined>,
  Equal<Outlook, 'Immediate' | 'Ambitious' | 'Ikarean'>,
  Equal<Portfolio, ReadonlyMap<string, typeof RoadmapGraph.Type>>
] = [true, true, true, true, true];

// @ts-expect-error A member without a state cannot be judged.
export type Stateless = Snapshot<{number: string}>;

/**
 * Never called. The compiler makes every check, so nothing runs at import time.
 * @param index The current document, which `unlocks` requires.
 * @param tasks Portfolio evidence, whose tasks have no title.
 * @returns Nothing.
 */
export function unlockSourceProbe(index: Parameters<typeof unlocks>[1], tasks: Snapshot<Task>): void {
  openRange(tasks, '1', '2');
  // @ts-expect-error Graph tasks have no title, so they cannot describe a blocker.
  resolve({project: 'Weaver', start: '1', end: null}, tasks);
  // @ts-expect-error A member without a number cannot be placed.
  openRange({items: [{state: 'open'}], groups: new Map()}, '1', '1');
  // @ts-expect-error Only the three named outlooks have a ranking rule.
  rankUnlocks([], 'Reckless');
  // @ts-expect-error The portfolio view takes the same three outlooks.
  unlocks({repository: 'a/b', options: []}, index, 'Reckless');
}
