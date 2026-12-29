/** @file Keep the unlock overlay's two saved choices in the workspace preference boundary. */
import {Schema as S} from 'effect';
import {outlooks} from '../../unlock-policy';
import type {Scope} from './revisions';
import {useChoice} from './preferences';

/** Bind the overlay controls to their independently persisted workspace choices.
 * @param scope Workspace whose choices to restore.
 * @returns Overlay visibility, outlook and their update handlers.
 */
export function useHeatmapPreferences(scope: Scope | undefined) {
  const [enabled, toggle] = useChoice(scope, 'heatmap', S.Boolean, false);
  const [outlook, choose] = useChoice(scope, 'outlook', S.Literals(outlooks), 'Immediate');
  return {enabled, toggle, outlook, choose};
}
