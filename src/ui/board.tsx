/** @file Own local interaction state for the Ishiban session board. */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FocusEvent,
  type ReactElement,
  type RefObject
} from 'react';
import type {Snapshot, TaskAnnotation, TaskStatus} from '../contracts';
import {recencyFactsFromSnapshot} from '../recency-facts';
import {groupSessions, type SessionFamily} from '../session-families';
import {BoardLayout, type BoardAnnotationProps, type BoardViewState} from './board-layout';
import {filterSessions, type ActivityFilter, type Presentation} from './board-model';
import {useInterfaceState} from './interface-state';
import {demoWrites, type InterfaceStateWriter} from '../interface-state-writes';
import {openSessionDestination, familyDestination} from './session-destination';
import {prefersReducedMotion, useRevealSelectedMark} from './reveal-selected-mark';
import {useSessionUpdates} from './session-updates';
import {annotationForFamily} from './task-annotation-model';
import {useTaskAnnotations} from './use-task-annotations';

interface BoardProps {
  readonly preferenceWrites?: InterfaceStateWriter;
  readonly snapshot: Snapshot;
  readonly connection: string;
  readonly onAnnotationSaved?:
    | ((taskId: string, annotation: TaskAnnotation | null, revision?: number) => void)
    | undefined;
}

interface BoardFocusRestorationProps {
  readonly inspectorSession: SessionFamily | null;
  readonly snapshotSessions: Snapshot['sessions'];
  readonly selectedSessionId: string | null;
  readonly presentation: Presentation;
  readonly visibleSessions: readonly SessionFamily[];
  readonly onClose: () => void;
  readonly initiatingTriggerRef: RefObject<HTMLButtonElement | null>;
  readonly boardFallbackRef: RefObject<HTMLElement | null>;
  readonly markNodesRef: RefObject<Map<string, HTMLButtonElement>>;
  readonly focusedSessionIdRef: RefObject<string | null>;
}

/** Keep filters, density, mode, and selection local to the board view. */
function useBoardViewState({snapshot, preferenceWrites}: BoardProps): BoardViewState {
  const [provider, setProvider] = useState('');
  const [query, setQuery] = useState('');
  const [activityFilter, setActivityFilter] = useState<ActivityFilter>('all');
  const [includeArchived, setIncludeArchived] = useState(false);
  const writer = snapshot.collector.state === 'demo' ? demoWrites : (preferenceWrites ?? demoWrites);
  const preferences = useInterfaceState(snapshot.interfaceState, writer);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const onClose = useCallback((): void => setSelectedSessionId(null), []);
  return {
    query,
    provider,
    onProviderChange: setProvider,
    activityFilter,
    includeArchived,
    density: preferences.density,
    presentation: preferences.presentation,
    saveStatus: preferences.saveStatus,
    selectedSessionId,
    onQueryChange: setQuery,
    onActivityChange: setActivityFilter,
    onArchivedChange: setIncludeArchived,
    onDensityChange: preferences.onDensityChange,
    onPresentationChange: preferences.onPresentationChange,
    onReset: () => {
      setQuery('');
      setProvider('');
      setActivityFilter('all');
      setIncludeArchived(false);
    },
    onSelect: setSelectedSessionId,
    onClose
  };
}

/** Restore session focus after moves and focus the board when a selected session vanishes. */
function useBoardFocusRestoration(props: BoardFocusRestorationProps): void {
  const {
    inspectorSession,
    snapshotSessions,
    selectedSessionId,
    presentation,
    visibleSessions,
    onClose,
    initiatingTriggerRef,
    boardFallbackRef,
    markNodesRef,
    focusedSessionIdRef
  } = props;
  useEffect(() => {
    if (selectedSessionId !== null && inspectorSession === null) {
      initiatingTriggerRef.current = null;
      focusedSessionIdRef.current = null;
      onClose();
      boardFallbackRef.current?.focus();
      return;
    }
    const focusedSessionId = focusedSessionIdRef.current;
    if (focusedSessionId === null || document.activeElement !== document.body) {
      return;
    }
    const movedMark = markForSelectedFamily(visibleSessions, focusedSessionId, markNodesRef.current);
    if (movedMark?.isConnected === true) {
      movedMark.focus();
      return;
    }
    focusedSessionIdRef.current = null;
  }, [
    boardFallbackRef,
    focusedSessionIdRef,
    initiatingTriggerRef,
    inspectorSession,
    markNodesRef,
    onClose,
    presentation,
    selectedSessionId,
    snapshotSessions,
    visibleSessions
  ]);
}

/** Read the focused session identity without treating controls as marks. */
function focusedSessionId(target: EventTarget): string | null {
  if (!(target instanceof HTMLButtonElement)) {
    return null;
  }
  return target.getAttribute('data-family-id');
}

/** Map meaningful raw updates to their stable family selection identity. */
function familyPulseRevisions(
  families: readonly SessionFamily[],
  rawRevisions: ReadonlyMap<string, number>
): ReadonlyMap<string, number> {
  const cues = new Map<string, number>();
  for (const family of families) {
    let revision = 0;
    for (const member of family.members) {
      revision = Math.max(revision, rawRevisions.get(member.sessionId) ?? 0);
    }
    if (revision > 0) cues.set(family.rootId, revision);
  }
  return cues;
}

/** Preserve selection during discovery; for example, a selected child now resolves to its parent family. */
function selectedFamily(families: readonly SessionFamily[], selectedId: string | null): SessionFamily | null {
  if (selectedId === null) return null;
  return (
    families.find(
      (family) => family.rootId === selectedId || family.members.some((member) => member.sessionId === selectedId)
    ) ?? null
  );
}

/** Follow changed containment; for example, an old child ID locates the new root mark. */
function markForSelectedFamily(
  families: readonly SessionFamily[],
  selectedId: string,
  markNodes: ReadonlyMap<string, HTMLButtonElement>
): HTMLButtonElement | undefined {
  const rootId = selectedFamily(families, selectedId)?.rootId ?? selectedId;
  return markNodes.get(rootId);
}

/** Bind the canonical thread destination and openability to one workspace snapshot. */
function useThreadNavigation(snapshot: Snapshot) {
  const canOpenThread = useCallback(
    (family: SessionFamily): boolean =>
      familyDestination(family, snapshot.workspaceId, snapshot.workspaceSlug).kind === 'link',
    [snapshot.workspaceId, snapshot.workspaceSlug]
  );
  const onOpenThread = useCallback(
    (family: SessionFamily): boolean => openSessionDestination(family, snapshot.workspaceId, snapshot.workspaceSlug),
    [snapshot.workspaceId, snapshot.workspaceSlug]
  );
  return {canOpenThread, onOpenThread};
}

/** Keep focus on the task; for example, replace a detached child trigger with its current root mark. */
function focusAfterInspectorClose(
  initiatingTrigger: HTMLButtonElement | null,
  selectedFamilyId: string | null,
  markNodes: ReadonlyMap<string, HTMLButtonElement>,
  boardFallback: HTMLElement | null
): void {
  const currentMark = selectedFamilyId === null ? undefined : markNodes.get(selectedFamilyId);
  if (initiatingTrigger?.isConnected === true) {
    initiatingTrigger.focus();
    return;
  }
  if (currentMark?.isConnected === true) {
    currentMark.focus();
    return;
  }
  boardFallback?.focus();
}

/** Group live or demo sessions into task families and derive their update pulse revisions. */
function useBoardFamilies(snapshot: Snapshot) {
  const pulseRevisions = useSessionUpdates(snapshot);
  const families = useMemo(() => groupSessions(snapshot.sessions, recencyFactsFromSnapshot(snapshot)), [snapshot]);
  const familyPulses = useMemo(() => familyPulseRevisions(families, pulseRevisions), [families, pulseRevisions]);
  return {families, familyPulses};
}

/** Own task note dialog selection and status/note persistence callbacks for the board. */
function useBoardAnnotations(
  snapshot: Snapshot,
  families: readonly SessionFamily[],
  onAnnotationSaved?: (taskId: string, annotation: TaskAnnotation | null, revision?: number) => void
): BoardAnnotationProps {
  const controller = useTaskAnnotations(snapshot, onAnnotationSaved);
  const nextDialogIdRef = useRef(0);
  const [noteDialogTarget, setNoteDialogTarget] = useState<{
    family: SessionFamily;
    taskId: string;
    dialogId: number;
  } | null>(null);
  const noteDialogFamily =
    noteDialogTarget === null
      ? null
      : (selectedFamily(families, noteDialogTarget.family.rootId) ?? noteDialogTarget.family);
  const onEditNote = useCallback(
    (family: SessionFamily) => {
      controller.clearSaveError();
      nextDialogIdRef.current += 1;
      setNoteDialogTarget({
        family,
        taskId: annotationForFamily(family, controller.annotations).taskId,
        dialogId: nextDialogIdRef.current
      });
    },
    [controller.annotations, controller.clearSaveError]
  );
  const onSetStatus = useCallback(
    (family: SessionFamily, status: TaskStatus | null) => {
      const target = annotationForFamily(family, controller.annotations);
      void controller.saveAnnotation(target.taskId, status, target.annotation?.note ?? '', 'status').catch(() => null);
    },
    [controller.annotations, controller.saveAnnotation]
  );
  const onCloseNoteDialog = useCallback((dialogId?: number) => {
    setNoteDialogTarget((currentTarget) => {
      if (dialogId !== undefined && currentTarget?.dialogId !== dialogId) return currentTarget;
      return null;
    });
  }, []);
  const actions = useMemo(
    () => ({annotations: controller.annotations, onEditNote, onSetStatus}),
    [controller.annotations, onEditNote, onSetStatus]
  );
  return {
    actions,
    noteDialogFamily,
    noteDialogId: noteDialogTarget?.dialogId ?? null,
    noteDialogTaskId: noteDialogTarget?.taskId ?? null,
    saveError: controller.saveError,
    onCloseNoteDialog,
    onSaveAnnotation: controller.saveAnnotation
  };
}

/**
 * Render the filtered live or demonstration session board.
 * @param props Validated snapshot and client connection state.
 * @returns An accessible repository panorama and its nonmodal session inspector.
 * @example
 * <Board snapshot={createDemoSnapshot()} connection="demo" />
 */
export function Board(props: BoardProps): ReactElement {
  const {snapshot, connection, onAnnotationSaved} = props;
  const viewState = useBoardViewState(props);
  const {query, provider, activityFilter, includeArchived} = viewState;
  const {families, familyPulses} = useBoardFamilies(snapshot);
  const annotationState = useBoardAnnotations(snapshot, families, onAnnotationSaved);
  const initiatingTriggerRef = useRef<HTMLButtonElement | null>(null);
  const boardFallbackRef = useRef<HTMLElement | null>(null);
  const boardScrollRef = useRef<HTMLElement | null>(null);
  const markNodesRef = useRef(new Map<string, HTMLButtonElement>());
  const focusedSessionIdRef = useRef<string | null>(null);
  const visibleSessions = useMemo(
    () => filterSessions(families, {query, provider, activityFilter, includeArchived}),
    [families, query, provider, activityFilter, includeArchived]
  );
  const inspectorSession = selectedFamily(families, viewState.selectedSessionId);
  const selectedFamilyId = inspectorSession?.rootId ?? viewState.selectedSessionId;
  const revealRefs = {boardScrollRef, markNodesRef};
  useRevealSelectedMark(revealRefs, selectedFamilyId, inspectorSession !== null, prefersReducedMotion);

  const onSelect = (sessionId: string, trigger?: HTMLButtonElement): void => {
    if (trigger instanceof HTMLButtonElement) {
      initiatingTriggerRef.current = trigger;
    }
    viewState.onSelect(sessionId);
  };
  const {canOpenThread, onOpenThread} = useThreadNavigation(snapshot);
  const onClose = (): void => {
    viewState.onClose();
    const initiatingTrigger = initiatingTriggerRef.current;
    initiatingTriggerRef.current = null;
    focusAfterInspectorClose(initiatingTrigger, selectedFamilyId, markNodesRef.current, boardFallbackRef.current);
  };
  const onMarkNode = useCallback((sessionId: string, node: HTMLButtonElement | null): void => {
    if (node === null) {
      markNodesRef.current.delete(sessionId);
      return;
    }
    markNodesRef.current.set(sessionId, node);
  }, []);
  const onFocusCapture = useCallback((event: FocusEvent<HTMLDivElement>): void => {
    focusedSessionIdRef.current = focusedSessionId(event.target);
  }, []);

  useBoardFocusRestoration({
    boardFallbackRef,
    focusedSessionIdRef,
    initiatingTriggerRef,
    inspectorSession,
    markNodesRef,
    onClose: viewState.onClose,
    presentation: viewState.presentation,
    selectedSessionId: selectedFamilyId,
    snapshotSessions: snapshot.sessions,
    visibleSessions
  });

  return (
    <BoardLayout
      annotationState={annotationState}
      boardFallbackRef={boardFallbackRef}
      boardScrollRef={boardScrollRef}
      canOpenThread={canOpenThread}
      connection={connection}
      inspectorSession={inspectorSession}
      onClose={onClose}
      onFocusCapture={onFocusCapture}
      onMarkNode={onMarkNode}
      onOpenThread={onOpenThread}
      onSelect={onSelect}
      originalSelectedSessionId={viewState.selectedSessionId}
      pulseRevisions={familyPulses}
      snapshot={snapshot}
      totalFamilies={families.length}
      viewState={{...viewState, selectedSessionId: selectedFamilyId}}
      visibleSessions={visibleSessions}
    />
  );
}
