/** @file Render the roomy session-list presentation with native selection buttons. */
import type {ReactElement} from 'react';
import type {SessionFamily} from '../session-families';
import {REPOSITORY_UNAVAILABLE, STAGE_LABELS} from './board-model';
import {markFacts, type SessionSelectionProps, UpdatePulse} from './session-mark';
import {TaskContextMenu} from './task-context-menu';
import {threadNavigationHandlers} from './thread-navigation';
import {annotationForFamily} from './task-annotation-model';

type SessionListProps = SessionSelectionProps & {readonly sessions: readonly SessionFamily[]};
type SessionListItemProps = SessionSelectionProps & {readonly session: SessionFamily};

/** Format one list item's secondary summary line from shared mark facts. */
function listItemSummary(facts: ReturnType<typeof markFacts>): string {
  return [
    facts.activityLabel,
    facts.condition.label,
    facts.prTarget.label,
    facts.taskStatusText,
    facts.hasNote ? 'has note' : '',
    facts.evidence
  ]
    .filter((part) => part.length > 0)
    .join(' · ');
}

/** Build semantic class names for one list item button from its condition cues. */
function listItemClassName(condition: ReturnType<typeof markFacts>['condition']): string {
  const classes = ['session-list-item'];
  if (condition.hasLastTurnFailure) classes.push('session-list-item--failed');
  if (condition.isBlocked) classes.push('session-list-item--blocked');
  return classes.join(' ');
}

/** Render one session in the larger list presentation. */
function SessionListItem({
  session,
  currentGeneration,
  selectedSessionId,
  pulseRevisions,
  onSelect,
  onMarkNode,
  canOpenThread,
  onOpenThread,
  taskAnnotations
}: SessionListItemProps): ReactElement {
  const repository = session.context.repoFullName ?? REPOSITORY_UNAVAILABLE;
  const {annotation} = annotationForFamily(session, taskAnnotations.annotations);
  const facts = markFacts(repository, session, currentGeneration, annotation);
  const {condition, prTarget, taskStatus, hasNote, label} = facts;
  const pulseRevision = pulseRevisions.get(session.rootId);
  const isSelected = selectedSessionId === session.rootId;
  return (
    <li>
      <TaskContextMenu
        annotation={annotation}
        family={session}
        onEditNote={taskAnnotations.onEditNote}
        onOpenInspector={(sessionId) => onSelect(sessionId)}
        onSetStatus={taskAnnotations.onSetStatus}
      >
        <button
          aria-controls={isSelected ? 'session-inspector' : undefined}
          aria-expanded={isSelected}
          aria-label={label}
          aria-pressed={isSelected}
          className={listItemClassName(condition)}
          data-blocked={condition.isBlocked || undefined}
          data-family-id={session.rootId}
          data-has-note={hasNote || undefined}
          data-last-turn-failed={condition.hasLastTurnFailure || undefined}
          data-non-default-pr-target={prTarget.isNonDefaultTarget || undefined}
          data-session-id={session.activity.sessionId}
          data-stage={session.context.stage}
          data-task-status={taskStatus ?? undefined}
          data-update-revision={pulseRevision}
          {...threadNavigationHandlers(session, canOpenThread, onOpenThread)}
          onClick={(event) => {
            if (event.button !== 0) return;
            onSelect(session.rootId, event.currentTarget);
          }}
          ref={(node) => onMarkNode(session.rootId, node)}
          type="button"
        >
          <span className="session-list-item__title">{session.context.title}</span>
          <span>{`${repository} · ${STAGE_LABELS[session.context.stage]}`}</span>
          <small>{listItemSummary(facts)}</small>
          <UpdatePulse revision={pulseRevision} />
        </button>
      </TaskContextMenu>
    </li>
  );
}

/**
 * Render a roomy list presentation with the same native selection buttons.
 * @param props Filtered sessions and local selection state for the board.
 * @returns A list of keyboard-operable session inspector triggers.
 */
export function SessionList(props: SessionListProps): ReactElement {
  const {sessions, ...selection} = props;
  return (
    <ul className="session-list">
      {sessions.map((session) => (
        <SessionListItem key={session.rootId} {...selection} session={session} />
      ))}
    </ul>
  );
}
