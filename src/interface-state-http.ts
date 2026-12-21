/** @file Compose a live preference queue with the cookie endpoint and browser diagnostics. */
import type {InterfaceState} from './contracts';
import {InterfaceStateWrites, SAVE_FAILED, type InterfaceStateSaveStatus} from './interface-state-writes';
import {reportPreference, type PreferenceDiagnostic} from './preference-diagnostics';

/** Send one complete preference pair, allowing later edits to recover after a failed write. */
async function savePreferences(
  state: InterfaceState,
  report: (category: PreferenceDiagnostic) => void
): Promise<InterfaceStateSaveStatus> {
  try {
    const response = await fetch('/api/v1/interface-state', {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify(state),
      keepalive: true
    });
    if (response.ok) return '';
    report(`http_${response.status}`);
  } catch {
    report('network');
  }
  return SAVE_FAILED;
}

/**
 * Own one live queue for the application, including temporary board unmounts.
 * @returns A queue that submits only explicit edits to the cookie endpoint.
 * @example const [writes] = useState(createLiveWrites);
 */
export function createLiveWrites(): InterfaceStateWrites {
  return new InterfaceStateWrites((state) => savePreferences(state, reportPreference), reportPreference);
}
