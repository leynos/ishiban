/** @file Compose saved overlay choices with explicitly supplied roadmap evidence. */
import type {Index} from './model';
import {calculateHeatmap, type HeatmapScope} from './heatmap-computation';
import {useHeatmapPreferences} from './use-heatmap-preferences';

export {mark, points, scale} from './heatmap-presentation';

/** Persist the overlay separately from the selected view, for example while opening the DAG.
 * @param scope Current project and workspace.
 * @param index Verified local and upstream evidence.
 * @param releases Immutable upstream selections.
 * @returns Toggle, outlook and optional portfolio calculation.
 */
export function useHeatmap(scope: HeatmapScope, index: Index, releases: readonly string[]) {
  const choices = useHeatmapPreferences(scope);
  const result = calculateHeatmap({scope, index, releases, ...choices});
  return {...choices, result};
}
export type Heatmap = ReturnType<typeof useHeatmap>;
