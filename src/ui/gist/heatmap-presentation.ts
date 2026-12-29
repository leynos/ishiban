/** @file Share unlock score labels and colour bands across roadmap views. */
import type {unlocks} from './unlocks';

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

/** Return the same numeric label and fill for a task in the ledger and DAG.
 * @param heatmap Current overlay result.
 * @param number Local task anchor.
 * @returns A heat mark for a positive score, otherwise undefined.
 */
export function mark(heatmap: {result: ReturnType<typeof unlocks> | undefined} | undefined, number: string) {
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
