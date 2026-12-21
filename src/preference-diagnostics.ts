/** @file Report fixed browser preference categories without exposing payloads. */
export type PreferenceDiagnostic = 'network' | `http_${number}` | 'paused' | 'resumed';

/**
 * Keep diagnostic failures from interrupting preference persistence.
 * @param category A queue transition or sanitized save failure.
 * @returns No result. The footer remains authoritative.
 * @example reportPreference('network');
 */
export function reportPreference(category: PreferenceDiagnostic): void {
  try {
    if (category === 'paused' || category === 'resumed') {
      console.debug('interface_state.queue', category);
    } else {
      console.warn('interface_state.save_failed', category);
    }
  } catch {
    // The footer remains the authoritative save status even when the console is unavailable.
  }
}
