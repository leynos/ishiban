/** @file Hold the overlay's saved choices and give every view the same labels and fills. */
import {Schema as S} from 'effect';
import {useChoice} from './preferences';
import type {Index} from './model';
import type {Scope} from './revisions';
import {outlooks} from '../../unlock-policy';
import {unlocks, type Portfolio} from './unlocks';

export const scale = [
  {min: 5, label: '5+', fill: '#ed8966'},
  {min: 2, label: '2+', fill: '#f7b966'},
  {min: 1, label: '1+', fill: '#f8dc90'},
  {min: 0, label: '>0', fill: '#fff1cd'}
];
const format = new Intl.NumberFormat('en', {maximumFractionDigits: 2});
/** Avoid rounding a positive score to zero.
 * @param score Any credit, for example 0.001.
 * @returns A short label, for example <0.01.
 */
export function points(score: number) {
  if (score > 0 && score < 0.01) return '<0.01';
  return format.format(score);
}

/** Persist the overlay separately from the selected view, for example while opening the DAG.
 * @param scope Current project and workspace.
 * @param index Verified local and upstream evidence.
 * @param releases Immutable upstream selections.
 * @returns Toggle, outlook and optional portfolio calculation.
 */
export function useHeatmap(
  scope: (Scope & {portfolio?: Portfolio}) | undefined,
  index: Index,
  releases: readonly string[]
) {
  const [enabled, toggle] = useChoice(scope, 'heatmap', S.Boolean, false);
  const [outlook, choose] = useChoice(scope, 'outlook', S.Literals(outlooks), 'Immediate');
  const active = enabled ? scope : undefined;
  const result = active ? unlocks(active, index, outlook, releases) : undefined;
  return {enabled, toggle, outlook, choose, result};
}
export type Heatmap = ReturnType<typeof useHeatmap>;

/** Return the same numeric label and fill for a task in the ledger and DAG.
 * @param heatmap Current overlay.
 * @param number Local task anchor.
 * @returns A heat mark for a positive score, otherwise undefined.
 */
export function mark(heatmap: Heatmap | undefined, number: string) {
  const result = heatmap?.result;
  const impact = result?.scores.get(`${result.repository}/${number}`);
  if (!impact?.score) return;
  const fill = scale.find((band) => impact.score >= band.min)?.fill;
  const value = points(impact.score);
  return {
    fill,
    value,
    label: `Unlock potential ${value} · ${impact.immediate.length} immediate · ${impact.later.length} later`
  };
}
