/** @file Pair the published root and displayed tab within one navigation scope. */
import type {Session} from './contracts';

type Route = NonNullable<Session['navigation']>;

/** A route without explicit permission or an external key cannot be opened. */
function openRoute(session: Session): Route | undefined {
  if (!session.supportedActions?.includes('open')) return undefined;
  return session.navigation?.externalId ? session.navigation : undefined;
}

/**
 * Recheck the pair after local grouping, which can combine separately decoded frames.
 * @param context Family root supplying the destination context.
 * @param activity Displayed session supplying the selected tab.
 * @returns Routes in the same provider and workspace, or undefined when opening is unavailable.
 * @example pairedRoutes(root, {...child, supportedActions: []}) // undefined
 */
export function pairedRoutes(
  context: Session,
  activity: Session
): {readonly root: Route; readonly tab: Route} | undefined {
  if (!context.providerInstance || context.providerInstance !== activity.providerInstance) return undefined;
  const root = openRoute(context);
  const tab = openRoute(activity);
  if (!root || !tab) return undefined;
  if (root.kind !== tab.kind || root.workspace !== tab.workspace) return undefined;
  return {root, tab};
}
