/** @file Read cached agent metadata on inspector demand and copy the public session identity. */
import {useEffect, useState, type ReactElement} from 'react';
import {supportsAgentDetails} from '../source-health';
import type {Session} from '../contracts';
import {inspectorQueries, type AgentMetadata} from './inspector-queries';

interface AgentDetailsProps {
  readonly workspaceId: string;
  readonly sessionId: string;
  readonly isDemo: boolean;
  readonly revision: number;
  readonly supported?: boolean | undefined;
}

/** Load only the selected identity; for example, discard a late response after closing. */
function useAgentDetails({workspaceId, sessionId, isDemo, revision, supported = true}: AgentDetailsProps) {
  const [agent, setAgent] = useState<AgentMetadata | null>(null);
  const [status, setStatus] = useState(isDemo ? 'Demo metadata' : 'Loading agent details…');
  useEffect(() => {
    if (isDemo || !supported) return;
    const controller = new AbortController();
    let isCurrent = true;
    const timeout = setTimeout(() => controller.abort(), 60_000);
    void inspectorQueries
      .agent({workspaceId, sessionId, revision, signal: controller.signal})
      .then(
        (details) => {
          if (!isCurrent || controller.signal.aborted) return;
          setAgent(details);
          setStatus(details ? '' : 'Agent details unavailable.');
        },
        () => {
          if (isCurrent) setStatus('Agent details unavailable.');
        }
      )
      .finally(() => clearTimeout(timeout));
    return () => {
      isCurrent = false;
      clearTimeout(timeout);
      controller.abort();
    };
  }, [workspaceId, sessionId, isDemo, revision, supported]);
  return {agent, status};
}

/**
 * Present lazily collected agent metadata and the public session ID.
 * @param props The selected public identity.
 * @returns Agent facts and accessible clipboard feedback.
 * @example
 * <AgentDetails workspaceId="workspace-1" sessionId="session-1" revision={1} isDemo={false} />;
 */
export function AgentDetails(props: AgentDetailsProps): ReactElement {
  const details = useAgentDetails(props);
  const unsupported = props.supported === false && !props.isDemo;
  const {agent, status} = unsupported ? {agent: null, status: 'Agent details unsupported.'} : details;
  const [copyStatus, setCopyStatus] = useState('');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(props.sessionId);
      setCopyStatus('Session ID copied.');
    } catch {
      setCopyStatus('Could not copy. Select the session ID and copy it manually.');
    }
  };
  return (
    <section className="inspector-section" aria-labelledby="agent-details-heading">
      <h3 id="agent-details-heading">Agent details</h3>
      <dl className="inspector-facts">
        <dt>Session ID</dt>
        <dd>
          <code>{props.sessionId}</code>{' '}
          <button
            className="btn btn-ghost btn-xs"
            type="button"
            disabled={props.isDemo}
            aria-label="Copy session ID"
            onClick={() => {
              void copy();
            }}
          >
            Copy
          </button>
        </dd>
        <dt>Agent type</dt>
        <dd>{agent?.agentType ?? 'Not supplied'}</dd>
        <dt>Agent configuration</dt>
        <dd>{agent?.configurationName ?? 'Name unavailable'}</dd>
      </dl>
      <p role="status">{copyStatus || status}</p>
    </section>
  );
}

/**
 * Remount each lookup when the selected revision or its permissions change.
 * @param workspaceId Current workspace.
 * @param activitySession Selected family member.
 * @returns The inspector metadata panel for this revision only.
 * @example <SelectedAgent workspaceId="w1" activitySession={child} />
 */
export function SelectedAgent({
  workspaceId,
  activitySession
}: {
  readonly workspaceId: string;
  readonly activitySession: Session;
}): ReactElement {
  return (
    <AgentDetails
      key={JSON.stringify([
        workspaceId,
        activitySession.sessionId,
        activitySession.lastEventId,
        activitySession.supportedActions
      ])}
      revision={activitySession.lastEventId}
      supported={supportsAgentDetails(activitySession)}
      workspaceId={workspaceId}
      sessionId={activitySession.sessionId}
      isDemo={activitySession.source === 'demo'}
    />
  );
}
