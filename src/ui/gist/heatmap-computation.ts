/** @file Calculate an enabled unlock overlay from explicit roadmap inputs. */
import type {Outlook} from '../../unlock-policy';
import type {Index} from './model';
import type {Scope} from './revisions';
import {unlocks, type Portfolio} from './unlocks';

export type HeatmapScope = (Scope & {portfolio?: Portfolio}) | undefined;

/** Compute the visible overlay without reading saved choices or browser state.
 * @param scope Workspace and available portfolio.
 * @param index Indexed local roadmap.
 * @param releases Selected release repositories.
 * @param outlook Scoring policy.
 * @param enabled Whether to show the overlay.
 * @returns The ranked portfolio when enabled for a scope, otherwise undefined.
 */
export function calculateHeatmap({
  scope,
  index,
  releases,
  outlook,
  enabled
}: {
  scope: HeatmapScope;
  index: Index;
  releases: readonly string[];
  outlook: Outlook;
  enabled: boolean;
}) {
  if (!enabled || !scope) return;
  return unlocks(scope, index, outlook, releases);
}
