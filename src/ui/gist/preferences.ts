/** @file Keep roadmap display choices local to a live workspace on this browser. */
import {Schema as S} from 'effect';
import {useState} from 'react';

type Preference = string | boolean | readonly string[];

interface Scope {
  workspace: string;
  isDemo: boolean;
}

/** Use separate keys so a change in one tab cannot overwrite unrelated choices. */
function key(scope: Scope | undefined, name: string) {
  if (!scope?.workspace || scope.isDemo) return null;
  return JSON.stringify(['ishiban.roadmap', scope.workspace, name]);
}

/** Read a validated preference, falling back when storage is blocked or stale.
 * @param scope Live workspace, if available.
 * @param name Choice such as the ledger filter.
 * @param schema Allowed values for that choice.
 * @param fallback Default for a first visit.
 * @returns The decoded preference or its default.
 */
export function readChoice<T>(scope: Scope | undefined, name: string, schema: S.Decoder<T>, fallback: T): T {
  const storageKey = key(scope, name);
  if (storageKey === null) return fallback;
  try {
    const raw = globalThis.localStorage.getItem(storageKey);
    return raw === null ? fallback : S.decodeUnknownSync(schema)(JSON.parse(raw));
  } catch {
    return fallback;
  }
}

/** Persist a user choice without requiring browser storage for navigation.
 * @param scope Current workspace.
 * @param name Preference key within this workspace.
 * @param value Display choice, for example the current view.
 */
export function saveChoice(scope: Scope | undefined, name: string, value: Preference) {
  const storageKey = key(scope, name);
  try {
    if (storageKey !== null) globalThis.localStorage.setItem(storageKey, JSON.stringify(value));
  } catch {
    // Storage restrictions and quota failures leave the mounted controls usable.
  }
}

/** Bind a control mounted under a workspace key to its saved choice.
 * @param scope Current workspace.
 * @param name Preference such as the graph view.
 * @param schema Allowed stored values.
 * @param fallback Initial display choice.
 * @returns Value, user setter and a temporary override for revealing hidden tasks.
 */
export function useChoice<T extends Preference>(
  scope: Scope | undefined,
  name: string,
  schema: S.Decoder<T>,
  fallback: NoInfer<T>
) {
  const [value, setValue] = useState(() => readChoice(scope, name, schema, fallback));
  function choose(next: T) {
    setValue(next);
    saveChoice(scope, name, next);
  }
  return [value, choose, setValue] as const;
}
