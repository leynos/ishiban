/** @file Share the session mark selection contract, condition cues and pulse rendering. */
import type {ReactElement} from 'react';
import type {TaskAnnotation, TaskStatus} from '../contracts';
import type {SessionFamily} from '../session-families';
import {
  ACTIVITY_LABELS,
  conditionOf,
  evidenceLabel,
  sessionActivityOf,
  STAGE_LABELS,
  type Activity,
  type SessionCondition
} from './board-model';
import {type PrimaryPrTargetCue, primaryPrTargetOf} from './pr-target';
import {taskStatusLabel} from './task-annotation-model';

/** Shared persistent task-annotation lookups and context-menu handlers. */
export interface TaskAnnotationActions {
  readonly annotations: Readonly<Record<string, TaskAnnotation>>;
  readonly onEditNote: (family: SessionFamily) => void;
  readonly onSetStatus: (family: SessionFamily, status: TaskStatus | null) => void;
}

/** Shared selection contract for table, list, and workflow-exception marks. */
export interface SessionSelectionProps {
  readonly currentGeneration: number;
  readonly selectedSessionId: string | null;
  readonly pulseRevisions: ReadonlyMap<string, number>;
  readonly onSelect: (sessionId: string, trigger?: HTMLButtonElement) => void;
  readonly onMarkNode: (sessionId: string, node: HTMLButtonElement | null) => void;
  readonly canOpenThread: (family: SessionFamily) => boolean;
  readonly onOpenThread: (family: SessionFamily) => boolean;
  readonly taskAnnotations: TaskAnnotationActions;
}

/** Presentation facts shared by table and list marks. */
export interface SessionMarkFacts {
  readonly activity: Activity;
  readonly activityLabel: string;
  readonly evidence: string;
  readonly condition: SessionCondition;
  readonly prTarget: PrimaryPrTargetCue;
  readonly taskStatus: TaskStatus | null;
  readonly taskStatusText: string;
  readonly hasNote: boolean;
  readonly label: string;
}

/**
 * Derive the accessible name and visible cues for one displayed family.
 * @param repository Repository name shown before the task title.
 * @param family Grouped family whose displayed activity supplies the mark.
 * @param currentGeneration Collector generation used to label evidence freshness.
 * @param annotation Optional persistent task status and note for this family.
 * @returns Activity, evidence, condition, PR target cue, annotation cues, and accessible label.
 */
export function markFacts(
  repository: string,
  family: SessionFamily,
  currentGeneration: number,
  annotation?: TaskAnnotation
): SessionMarkFacts {
  const condition = conditionOf(family.activity);
  const prTarget = primaryPrTargetOf(family.context);
  const activity = sessionActivityOf(family.activity);
  const activityLabel = ACTIVITY_LABELS[activity];
  const evidence = evidenceLabel(family.activity, currentGeneration);
  const taskStatus = annotation?.status ?? null;
  const taskStatusText = taskStatus === null ? '' : `status: ${taskStatusLabel(taskStatus)}`;
  const hasNote = (annotation?.note.trim().length ?? 0) > 0;
  const segments = [
    `${repository}: ${family.context.title}`,
    STAGE_LABELS[family.context.stage],
    activityLabel,
    condition.label,
    prTarget.label,
    taskStatusText,
    hasNote ? 'has note' : '',
    evidence
  ].filter((part) => part.length > 0);
  const label = segments.join('; ');
  return {activity, activityLabel, evidence, condition, prTarget, taskStatus, taskStatusText, hasNote, label};
}

/**
 * Render one keyed, aria-hidden pulse overlay only for a recent event.
 * @param revision Event revision that owns the pulse, or undefined when settled.
 * @returns The pulse overlay, or null when the mark has no current cue.
 */
export function UpdatePulse({revision}: {readonly revision: number | undefined}): ReactElement | null {
  return revision === undefined ? null : (
    <span
      aria-hidden="true"
      className="session-update-pulse"
      data-session-update-pulse={revision}
      key={revision}
      role="presentation"
    />
  );
}
