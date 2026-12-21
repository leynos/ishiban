/**
 * @file Present a destination in session-inspector.tsx.
 * SessionLink delegates routing to resolveSessionDestination and renders the
 * verified link or the reason this session has no destination.
 */
import type {ReactElement} from 'react';
import {resolveSessionDestination, type DestinationInput} from './session-destination';

/**
 * Present only actions permitted by the selected destination.
 * @param props Family context and public workspace.
 * @returns A verified link or an explicit reason for its absence.
 * @example <SessionLink session={session} workspaceId="w1" />
 */
export function SessionLink(props: DestinationInput): ReactElement {
  const target = resolveSessionDestination(props);
  if (target.kind === 'synthetic') return <p>Synthetic demo session</p>;
  if (target.kind === 'unavailable') {
    if (props.session.providerInstance) return <p>Session destination unavailable.</p>;
    return <p>Lody link unavailable for this session identifier.</p>;
  }
  return (
    <p>
      <a className="link link-hover" href={target.href} target="_blank" rel="noreferrer">
        Open in Lody
      </a>
    </p>
  );
}
