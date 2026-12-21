/** @file Share the session mark selection contract, condition cues and pulse rendering. */
import type {GenerationScope} from '../source-health';
import type {ReactElement} from 'react';
import type {Session, TaskAnnotation, TaskStatus} from '../contracts';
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
  readonly currentGeneration: GenerationScope;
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
  readonly hasCodeRabbitReview: boolean;
  readonly codeRabbitLabel: string;
  readonly taskStatus: TaskStatus | null;
  readonly taskStatusText: string;
  readonly hasNote: boolean;
  readonly label: string;
}

interface CodeRabbitCue {
  readonly hasCodeRabbitReview: boolean;
  readonly codeRabbitLabel: string;
}

/** Derive the idle-only CodeRabbit review indicator cue for one family. */
function codeRabbitCue(activity: Activity, context: Session): CodeRabbitCue {
  const hasCodeRabbitReview = activity === 'idle' && context.hasCodeRabbitReview === true;
  return {
    hasCodeRabbitReview,
    codeRabbitLabel: hasCodeRabbitReview ? 'CodeRabbit reviewed latest push' : ''
  };
}

/** Named data-attribute contract shared across table marks and list buttons. */
export interface MarkDataAttributes {
  readonly 'data-blocked': true | undefined;
  readonly 'data-coderabbit-review': true | undefined;
  readonly 'data-family-id': string;
  readonly 'data-has-note': true | undefined;
  readonly 'data-last-turn-failed': true | undefined;
  readonly 'data-non-default-pr-target': true | undefined;
  readonly 'data-session-id': string;
  readonly 'data-stage': Session['stage'];
  readonly 'data-task-status': TaskStatus | undefined;
  readonly 'data-update-revision': number | undefined;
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
  currentGeneration: GenerationScope,
  annotation?: TaskAnnotation
): SessionMarkFacts {
  const condition = conditionOf(family.activity);
  const prTarget = primaryPrTargetOf(family.context);
  const activity = sessionActivityOf(family.activity);
  const activityLabel = ACTIVITY_LABELS[activity];
  const {hasCodeRabbitReview, codeRabbitLabel} = codeRabbitCue(activity, family.context);
  const evidence = evidenceLabel(family.activity, currentGeneration);
  const taskStatus = annotation?.status ?? null;
  const taskStatusText = taskStatus === null ? '' : `status: ${taskStatusLabel(taskStatus)}`;
  const hasNote = (annotation?.note.trim().length ?? 0) > 0;
  const segments = [
    `${repository}: ${family.context.title}`,
    STAGE_LABELS[family.context.stage],
    activityLabel,
    condition.label,
    codeRabbitLabel,
    prTarget.label,
    taskStatusText,
    hasNote ? 'has note' : '',
    evidence
  ].filter((part) => part.length > 0);
  const label = segments.join('; ');
  return {
    activity,
    activityLabel,
    evidence,
    condition,
    prTarget,
    hasCodeRabbitReview,
    codeRabbitLabel,
    taskStatus,
    taskStatusText,
    hasNote,
    label
  };
}

/**
 * Build the shared `data-*` attribute map for table marks and list buttons.
 * @param family Logical session family owning the button.
 * @param facts Derived visual, review, condition, and annotation facts.
 * @param pulseRevision Active update-pulse revision, or undefined when settled.
 * @returns Data attributes shared across table, matrix, list, and exception controls.
 * @example
 * <button {...markDataAttributes(session, facts, pulseRevision)} />
 */
export function markDataAttributes(
  family: SessionFamily,
  facts: SessionMarkFacts,
  pulseRevision: number | undefined
): MarkDataAttributes {
  return {
    'data-blocked': facts.condition.isBlocked || undefined,
    'data-coderabbit-review': facts.hasCodeRabbitReview || undefined,
    'data-family-id': family.rootId,
    'data-has-note': facts.hasNote || undefined,
    'data-last-turn-failed': facts.condition.hasLastTurnFailure || undefined,
    'data-non-default-pr-target': facts.prTarget.isNonDefaultTarget || undefined,
    'data-session-id': family.activity.sessionId,
    'data-stage': family.context.stage,
    'data-task-status': facts.taskStatus ?? undefined,
    'data-update-revision': pulseRevision
  };
}

/**
 * Render the vendored monochrome Noto Emoji 18.0 rabbit outline for CodeRabbit-reviewed idle marks.
 * @param props CSS class name sizing the decorative icon inside its parent control.
 * @returns An aria-hidden image referencing the local monochrome Noto Emoji SVG.
 * @example
 * <CodeRabbitIcon className="session-mark__rabbit" />
 */
export function CodeRabbitIcon(props: {readonly className: string}): ReactElement {
  return (
    <img
      alt=""
      aria-hidden="true"
      className={props.className}
      decoding="async"
      draggable={false}
      src="/coderabbit-rabbit.svg"
    />
  );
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
