/** @file Compile-only contracts for the public preference callbacks; this file is never executed. */
import type {InterfaceState} from '../src/contracts';
import type {InterfaceStateControls} from '../src/ui/interface-state';

/**
 * Check every supported density and presentation at the hook boundary.
 *
 * The accepted values are the literals persisted by `InterfaceStateSchema`.
 * Each rejected call carries its own `@ts-expect-error` directive, so widening
 * either callback is reported as an unused directive rather than passing
 * silently.
 *
 * @param controls Public preference callbacks under compile-time verification.
 * @returns No value; this fixture is checked by tsc and is never invoked.
 */
export function preferenceCallbackTypeContract(controls: InterfaceStateControls): void {
  controls.onDensityChange('overview');
  controls.onDensityChange('compact');
  controls.onDensityChange('balanced');
  controls.onDensityChange('roomy');
  controls.onDensityChange('comfortable');
  controls.onPresentationChange('panorama');
  controls.onPresentationChange('matrix');
  controls.onPresentationChange('list');

  // @ts-expect-error A presentation value cannot select a density.
  controls.onDensityChange('panorama');
  // @ts-expect-error A density value cannot select a presentation.
  controls.onPresentationChange('compact');
  // @ts-expect-error Unsupported values cannot become persisted density preferences.
  controls.onDensityChange('extra-large');
  // @ts-expect-error Unsupported values cannot become persisted presentation preferences.
  controls.onPresentationChange('poster');
}

/**
 * Check that arbitrary strings are rejected by both public callbacks.
 *
 * A `string` stands in for untrusted input that has not been narrowed to a
 * supported preference literal.
 *
 * @param controls Public preference callbacks under compile-time verification.
 * @param arbitraryValue Untrusted text that neither callback may accept.
 * @returns No value; this fixture is checked by tsc and is never invoked.
 */
export function unsupportedPreferenceTypeContract(controls: InterfaceStateControls, arbitraryValue: string): void {
  // @ts-expect-error Arbitrary strings cannot become persisted density preferences.
  controls.onDensityChange(arbitraryValue);
  // @ts-expect-error Arbitrary strings cannot become persisted presentation preferences.
  controls.onPresentationChange(arbitraryValue);
}

/**
 * Check that persisted preferences and callback arguments agree in both directions.
 *
 * Passing `InterfaceState` fields to the callbacks checks that every persisted
 * value is accepted. Rebuilding an `InterfaceState` from the callback parameter
 * types checks that neither callback accepts a value the server cannot store.
 * The rebuild receives them as parameters because a narrowed `const` would
 * hide a widened callback type. Keeping `commitPreference` private means this
 * function is the closest compile-time contract at the supported public
 * boundary.
 *
 * @param state Validated preferences from a workspace snapshot.
 * @param controls Public preference callbacks under compile-time verification.
 * @returns A fresh preference state built from the callback parameter types.
 */
export function interfaceStateAgreementContract(
  state: InterfaceState,
  controls: InterfaceStateControls
): InterfaceState {
  controls.onDensityChange(state.density);
  controls.onPresentationChange(state.presentation);
  return rebuildInterfaceState(state.density, state.presentation);
}

/** Build a preference state from the public callback argument types. */
function rebuildInterfaceState(
  density: Parameters<InterfaceStateControls['onDensityChange']>[0],
  presentation: Parameters<InterfaceStateControls['onPresentationChange']>[0]
): InterfaceState {
  return {density, presentation};
}

/**
 * Check that fresh persisted-state literals reject invalid key/value pairs.
 *
 * A presentation stored as a density, a density stored as a presentation, a
 * missing key and an unknown key are each rejected by their own literal, so
 * one invalid field cannot hide another. Note that excess-property checks
 * apply only to fresh object literals; the server rejects unknown fields at
 * runtime, so a widened literal is still a contract violation even when
 * TypeScript cannot see it through an alias.
 *
 * @returns Invalid preference literals retained for compile-time inspection; this fixture is never invoked.
 */
export function persistedPreferenceLiteralContract(): readonly InterfaceState[] {
  // @ts-expect-error A presentation value cannot be persisted as a density.
  const invalidDensity: InterfaceState = {density: 'matrix', presentation: 'matrix'};
  // @ts-expect-error A density value cannot be persisted as a presentation.
  const invalidPresentation: InterfaceState = {density: 'balanced', presentation: 'balanced'};
  // @ts-expect-error Persisted preferences require both a density and a presentation.
  const missingPresentation: InterfaceState = {density: 'balanced'};
  // @ts-expect-error Unknown keys are rejected by the server at runtime.
  const unknownKey: InterfaceState = {density: 'balanced', presentation: 'matrix', theme: 'dark'};
  return [invalidDensity, invalidPresentation, missingPresentation, unknownKey];
}
