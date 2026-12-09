/** @file Compose the board's health, controls, panorama, and inspector. */
import {useMemo, type FocusEvent, type ReactElement, type RefObject} from 'react';
import type {Snapshot} from '../contracts';
import type {SessionFamily} from '../session-families';
import {BoardControls} from './board-controls';
import {BoardBanks} from './board-table';
import {SessionList} from './session-list';
import type {SessionSelectionProps} from './session-mark';
import {
  ACTIVITIES,
  ACTIVITY_KEY_LABELS,
  activityClassName,
  activitySymbol,
  groupByRepository,
  type ActivityFilter,
  type Density,
  type Presentation,
  WORKFLOW_STAGES
} from './board-model';
import {SessionInspector} from './session-inspector';
import {TaskTooltipProvider} from './task-tooltip';
import {WorkflowExceptions} from './workflow-exceptions';

/** Controlled board values shared by the layout and its parent. */
export interface BoardViewState {
  readonly query: string;
  readonly activityFilter: ActivityFilter;
  readonly includeArchived: boolean;
  readonly density: Density;
  readonly presentation: Presentation;
  readonly selectedSessionId: string | null;
  readonly saveStatus: string;
  readonly onQueryChange: (value: string) => void;
  readonly onActivityChange: (value: ActivityFilter) => void;
  readonly onArchivedChange: (value: boolean) => void;
  readonly onDensityChange: (density: Density) => void;
  readonly onPresentationChange: (value: Presentation) => void;
  readonly onReset: () => void;
  readonly onSelect: (sessionId: string) => void;
  readonly onClose: () => void;
}

/** Present collector and transport health as separate, visible facts. */
function SourceHealth({
  snapshot,
  connection
}: {
  readonly snapshot: Snapshot;
  readonly connection: string;
}): ReactElement {
  const receivedAt = snapshot.collector.lastReceivedAt ?? 'No event received';
  return (
    <section aria-label="Source health" className="source-health" role="status">
      <span>
        <b>Connection</b> {connection.trim() || 'unknown'}
      </span>
      <span>
        <b>Source health</b> {snapshot.collector.state}
      </span>
      <span>
        <b>Generation</b> {snapshot.collector.generation}
      </span>
      <span>
        <b>Last received</b> {receivedAt}
      </span>
      {snapshot.collector.lastError === null ? null : (
        <span className="source-health__error">
          <b>Latest source error</b> {snapshot.collector.lastError}
        </span>
      )}
    </section>
  );
}

/** Render the activity legend with inert compact-scale tile swatches. */
function ActivityKey(): ReactElement {
  return (
    <span className="board-summary__key">
      <span>Activity:</span>
      {ACTIVITIES.map((activity) => (
        <span className="activity-key__item" key={activity}>
          <span
            aria-hidden="true"
            className={`session-mark session-mark--key ${activityClassName(activity)}`}
            data-blocked={activity === 'waiting' || undefined}
          >
            <span>{activitySymbol(activity)}</span>
          </span>
          {ACTIVITY_KEY_LABELS[activity]}
        </span>
      ))}
    </span>
  );
}

interface BoardDisplayProps extends SessionSelectionProps {
  readonly presentation: Presentation;
  readonly visibleSessions: readonly SessionFamily[];
}

/** Render the selected table, list, or empty state inside one tooltip provider. */
function BoardDisplay(props: BoardDisplayProps): ReactElement {
  return (
    <TaskTooltipProvider>
      <BoardDisplayContent {...props} />
    </TaskTooltipProvider>
  );
}

/** Render the selected presentation; each real task mark owns its tooltip trigger. */
function BoardDisplayContent({
  canOpenThread,
  currentGeneration,
  onMarkNode,
  onOpenThread,
  onSelect,
  pulseRevisions,
  presentation,
  selectedSessionId,
  visibleSessions
}: BoardDisplayProps): ReactElement {
  if (visibleSessions.length === 0) {
    return <p className="empty-result">No sessions match these filters.</p>;
  }
  if (presentation === 'list') {
    return (
      <SessionList
        canOpenThread={canOpenThread}
        currentGeneration={currentGeneration}
        onMarkNode={onMarkNode}
        onOpenThread={onOpenThread}
        onSelect={onSelect}
        pulseRevisions={pulseRevisions}
        selectedSessionId={selectedSessionId}
        sessions={visibleSessions}
      />
    );
  }
  const workflowSessions = visibleSessions.filter((session) => WORKFLOW_STAGES.includes(session.context.stage));
  const workflowRepositories = groupByRepository(workflowSessions);
  return (
    <>
      {workflowSessions.length === 0 ? (
        <p className="empty-result">No sessions have a classified workflow stage.</p>
      ) : (
        <BoardBanks
          canOpenThread={canOpenThread}
          currentGeneration={currentGeneration}
          onMarkNode={onMarkNode}
          onOpenThread={onOpenThread}
          onSelect={onSelect}
          pulseRevisions={pulseRevisions}
          presentation={presentation}
          repositories={workflowRepositories}
          selectedSessionId={selectedSessionId}
        />
      )}
      <WorkflowExceptions
        canOpenThread={canOpenThread}
        currentGeneration={currentGeneration}
        onMarkNode={onMarkNode}
        onOpenThread={onOpenThread}
        onSelect={onSelect}
        pulseRevisions={pulseRevisions}
        selectedSessionId={selectedSessionId}
        sessions={visibleSessions}
      />
    </>
  );
}

interface BoardLayoutProps {
  readonly snapshot: Snapshot;
  readonly totalFamilies: number;
  readonly connection: string;
  readonly viewState: BoardViewState;
  readonly visibleSessions: readonly SessionFamily[];
  readonly inspectorSession: SessionFamily | null;
  readonly pulseRevisions: ReadonlyMap<string, number>;
  readonly onMarkNode: (sessionId: string, node: HTMLButtonElement | null) => void;
  readonly onFocusCapture: (event: FocusEvent<HTMLDivElement>) => void;
  readonly onClose: () => void;
  readonly boardFallbackRef: RefObject<HTMLElement | null>;
  readonly boardScrollRef: RefObject<HTMLElement | null>;
  readonly onSelect: (sessionId: string, trigger?: HTMLButtonElement) => void;
  readonly canOpenThread: (family: SessionFamily) => boolean;
  readonly onOpenThread: (family: SessionFamily) => boolean;
}

/** Keep the board's visible counts and cue legend together. */
function BoardSummary({
  visibleCount,
  repositoryCount
}: {
  readonly visibleCount: number;
  readonly repositoryCount: number;
}) {
  return (
    <div aria-live="polite" className="board-summary">
      <span>
        <b>{visibleCount}</b> visible sessions
      </span>
      <span>
        <b>{repositoryCount}</b> repositories
      </span>
      <span>Each stage has five marks across; rows expand with the work.</span>
      <ActivityKey />
      <span>Outcome: oxide failed last turn · oxide and amber stripes blocked waiting</span>
      <span>Target: cut top-right corner PR targets non-default branch</span>
      <span>Evidence: M metadata only · ↶ carried forward · ● durable · ○ none recorded</span>
    </div>
  );
}

/**
 * Render the board controls, panorama, health, and currently selected inspector.
 * @param props Snapshot data and local board interaction state.
 * @returns The complete nonmodal board layout.
 * @example
 * <BoardLayout {...boardLayoutProps} />
 */
export function BoardLayout(props: BoardLayoutProps): ReactElement {
  const {
    snapshot,
    connection,
    viewState,
    visibleSessions,
    inspectorSession,
    pulseRevisions,
    onMarkNode,
    onFocusCapture,
    onClose,
    boardFallbackRef,
    boardScrollRef,
    onSelect,
    canOpenThread,
    onOpenThread
  } = props;
  const repositories = useMemo(() => groupByRepository(visibleSessions), [visibleSessions]);
  const isDemo = snapshot.collector.state === 'demo';
  return (
    <div
      className="ishiban-board"
      data-density={viewState.density}
      data-inspector-open={inspectorSession !== null}
      data-presentation={viewState.presentation}
      onFocusCapture={onFocusCapture}
      onKeyDown={(event) => {
        if (event.key !== 'Escape') {
          return;
        }
        // Radix's tooltip dismissable layer listens on the document capture
        // phase and calls preventDefault when it consumes Escape, so a consumed
        // event closes only the tooltip and leaves the inspector open.
        if (event.defaultPrevented) {
          return;
        }
        if (inspectorSession === null) {
          return;
        }
        event.preventDefault();
        onClose();
      }}
    >
      <a className="skip-link" href="#programme-board">
        Skip to the programme board
      </a>
      <header className="board-topbar">
        <a aria-label="Ishiban programme board" className="board-brand" href="#programme-board">
          Ishiban <small>Engineering observatory</small>
        </a>
        <p className="board-workspace">Workspace / {snapshot.workspaceId}</p>
      </header>
      <main className="board-main" id="programme-board" ref={boardFallbackRef} tabIndex={-1}>
        <header className="board-heading">
          <div>
            <p className="eyebrow">Programme / session observation</p>
            <h1>The programme, at a glance.</h1>
            <p>{props.totalFamilies} sessions · workflow stages are supplied by the collector.</p>
          </div>
          {isDemo ? <span className="demo-label">Demo data · synthetic records</span> : null}
        </header>
        <SourceHealth connection={connection} snapshot={snapshot} />
        <BoardControls
          activityFilter={viewState.activityFilter}
          density={viewState.density}
          includeArchived={viewState.includeArchived}
          onActivityChange={viewState.onActivityChange}
          onArchivedChange={viewState.onArchivedChange}
          onDensityChange={viewState.onDensityChange}
          onPresentationChange={viewState.onPresentationChange}
          onQueryChange={viewState.onQueryChange}
          onReset={viewState.onReset}
          presentation={viewState.presentation}
          query={viewState.query}
        />
        <BoardSummary repositoryCount={repositories.length} visibleCount={visibleSessions.length} />
        <section aria-label="Session panorama" className="board-scroll" ref={boardScrollRef}>
          <BoardDisplay
            canOpenThread={canOpenThread}
            currentGeneration={snapshot.collector.generation}
            onMarkNode={onMarkNode}
            onOpenThread={onOpenThread}
            onSelect={onSelect}
            pulseRevisions={pulseRevisions}
            presentation={viewState.presentation}
            selectedSessionId={viewState.selectedSessionId}
            visibleSessions={visibleSessions}
          />
        </section>
        <footer className="board-footer">
          <span>
            {isDemo ? 'Demo data' : 'Read-only observation'} · {visibleSessions.length} / {props.totalFamilies} sessions
          </span>
          <span>Select a mark to inspect its source evidence.</span>
          <span>A cookie saves interface state: density and presentation.</span>
          <span role="status">{viewState.saveStatus}</span>
        </footer>
      </main>
      {inspectorSession === null ? null : (
        <SessionInspector
          workspaceId={snapshot.workspaceId}
          workspaceSlug={snapshot.workspaceSlug}
          currentGeneration={snapshot.collector.generation}
          onClose={onClose}
          session={inspectorSession.context}
          activitySession={inspectorSession.activity}
          recencyIncomplete={inspectorSession.recencyIncomplete}
          recencyBudgetLimited={inspectorSession.recencyBudgetLimited}
        />
      )}
    </div>
  );
}
