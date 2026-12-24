/** @file Compile-only checks that useChoice takes its value type from the schema alone. */
import {Schema as S} from 'effect';
import {useChoice} from '../src/ui/gist/preferences';

type Equal<A, B> = (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;

/** Compile-time assertion: the argument must be `true`, so a mismatched type is a type error. */
function assertType<T extends true>(_proof: T): void {}

const views = S.Literals(['ledger', 'graph']);
type View = S.Schema.Type<typeof views>;

/**
 * Never called. The hook is only type-checked here, so nothing runs at import time,
 * and the component-style name keeps the call legal under rules-of-hooks.
 * @returns Nothing; the checks are made by the compiler.
 */
export function ViewPreferenceProbe(): void {
  const [view, chooseView] = useChoice(undefined, 'view', views, 'ledger');
  assertType<Equal<typeof view, View>>(true);
  chooseView('graph');
  // @ts-expect-error 'obsolete' is outside the schema, so the setter must not accept it.
  chooseView('obsolete');
  // @ts-expect-error A fallback outside the schema must fail; NoInfer keeps it from widening T.
  useChoice(undefined, 'view', views, 'obsolete');
}
