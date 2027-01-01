/**
 * @file Present passive, formatted task facts in a portalled Radix tooltip.
 *
 * Exposes a provider-scoped handoff controller (`TooltipHandoffScope`) so
 * non-touch horizontal sweeps between adjacent task marks switch immediately
 * without waiting on Radix's grace hull, while suppressing tooltips whenever a
 * mark's context menu owns focus (`TaskMenuOpenContext`) and cleaning up active
 * references on unmount.
 */
import * as Tooltip from '@radix-ui/react-tooltip';
import {
  createContext,
  Fragment,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type PointerEvent,
  type ReactElement,
  type ReactNode
} from 'react';
import {NO_CONDITIONS_LABEL} from './board-model';
import {NO_PULL_REQUEST, type TaskTooltipFacts} from './task-tooltip-facts';

/**
 * Shared pointer-hover delay before a task tooltip opens.
 * Keyboard focus opens immediately, sweeping directly from one task mark to
 * another hands off immediately, and a tooltip opened within
 * {@link TASK_TOOLTIP_SKIP_DELAY_MS} of another closing skips this wait.
 */
export const TASK_TOOLTIP_DELAY_MS = 150;

/** Shared window after a close during which the next tooltip opens without delay. */
export const TASK_TOOLTIP_SKIP_DELAY_MS = 300;

/** Pointer offset keeping the tooltip clear of the mark it describes. */
const CONTENT_SIDE_OFFSET_PX = 6;

/** Viewport inset used by collision avoidance so content never touches an edge. */
const CONTENT_COLLISION_PADDING_PX = 8;

/** One mark's context menu suppresses its tooltip while Radix owns keyboard focus. */
export const TaskMenuOpenContext = createContext(false);

/** Fixed, non-interactive hint explaining where detailed errors and links live. */
export const TASK_TOOLTIP_INSPECTOR_HINT = 'Select this task to open the inspector for detailed errors and links.';

/** Coordinate immediate pointer handoff when sweeping directly between task marks. */
interface TooltipHandoffContextValue {
  readonly noteOpenChange: (id: string, isOpen: boolean, close: () => void) => void;
  readonly handoffIfActive: (id: string, openImmediately: () => void, close: () => void) => void;
  readonly clear: (id: string) => void;
}

const TooltipHandoffContext = createContext<TooltipHandoffContextValue | null>(null);

interface ActiveTooltip {
  readonly id: string;
  readonly close: () => void;
}

/**
 * Build the pointer-handoff controller backed by one provider-local active ref.
 * @param activeRef Mutable holder tracking the currently open tooltip instance.
 * @returns Controller coordinating open transitions, immediate handoff, and cleanup.
 * @example
 * const controller = createTooltipHandoff({current: null});
 */
export function createTooltipHandoff(activeRef: {current: ActiveTooltip | null}): TooltipHandoffContextValue {
  const clear = (id: string): void => {
    if (activeRef.current?.id === id) {
      activeRef.current = null;
    }
  };
  const closeOther = (id: string): void => {
    const current = activeRef.current;
    if (current !== null && current.id !== id) {
      current.close();
    }
  };
  return {
    noteOpenChange(id, isOpen, close) {
      if (!isOpen) {
        clear(id);
        return;
      }
      closeOther(id);
      activeRef.current = {id, close};
    },
    handoffIfActive(id, openImmediately, close) {
      const current = activeRef.current;
      if (current === null || current.id === id) return;
      current.close();
      activeRef.current = {id, close};
      openImmediately();
    },
    clear
  };
}

/** Track the currently open task tooltip so adjacent horizontal marks switch without waiting on Radix's grace hull. */
function TooltipHandoffScope({children}: {readonly children: ReactNode}): ReactElement {
  const activeRef = useRef<ActiveTooltip | null>(null);
  const value = useMemo<TooltipHandoffContextValue>(() => createTooltipHandoff(activeRef), []);
  return <TooltipHandoffContext.Provider value={value}>{children}</TooltipHandoffContext.Provider>;
}

/** One labelled detail row; the label is also the tooltip body's visible caption. */
interface DetailRow {
  readonly label: string;
  readonly value: string;
}

/** Return every labelled detail in canonical order, adding only Condition's fallback. */
function detailRows(facts: TaskTooltipFacts): readonly DetailRow[] {
  const condition = facts.condition.length === 0 ? NO_CONDITIONS_LABEL : facts.condition;
  return [
    {label: 'Repository', value: facts.repository},
    {label: 'Branch', value: facts.branch},
    {label: 'Pull request', value: facts.pullRequest},
    {label: 'Workflow stage', value: facts.stage},
    {label: 'Current tab activity', value: facts.activity},
    {label: 'Condition', value: condition},
    {label: 'Evidence', value: facts.evidence}
  ];
}

/** Describe what the mark's own session-based label omits: the PR, its branch and the hint. */
function describedBy(facts: TaskTooltipFacts): string {
  const notice = facts.provisionalNotice === null ? '' : `${facts.provisionalNotice} `;
  const prTitle = facts.isPullRequestTitle ? `: ${facts.title}` : '';
  const pr = facts.pullRequest === NO_PULL_REQUEST ? NO_PULL_REQUEST : `Pull request ${facts.pullRequest}${prTitle}`;
  return `${notice}${pr}; branch ${facts.branch}. ${TASK_TOOLTIP_INSPECTOR_HINT}`;
}

/** Render labelled detail rows, an optional provisional row and the non-interactive hint. */
function TooltipBody({facts}: {readonly facts: TaskTooltipFacts}): ReactElement {
  return (
    <>
      <p className="task-tooltip__title">{facts.title}</p>
      <dl className="task-tooltip__facts">
        {detailRows(facts).map((row) => (
          <Fragment key={row.label}>
            <dt>{row.label}</dt>
            <dd>{row.value}</dd>
          </Fragment>
        ))}
      </dl>
      {facts.provisionalNotice === null ? null : <p className="task-tooltip__provisional">{facts.provisionalNotice}</p>}
      <p className="task-tooltip__hint">{TASK_TOOLTIP_INSPECTOR_HINT}</p>
    </>
  );
}

/**
 * Wrap the board's real task marks in one shared tooltip provider.
 * @param children Board output rendered inside the one shared provider.
 * @returns The provider applying shared delay behaviour to every task tooltip.
 * @example
 * <TaskTooltipProvider><BoardBanks {...props} /></TaskTooltipProvider>
 */
export function TaskTooltipProvider({children}: {readonly children: ReactNode}): ReactElement {
  return (
    <Tooltip.Provider delayDuration={TASK_TOOLTIP_DELAY_MS} skipDelayDuration={TASK_TOOLTIP_SKIP_DELAY_MS}>
      <TooltipHandoffScope>{children}</TooltipHandoffScope>
    </Tooltip.Provider>
  );
}

type TooltipTriggerPassThrough = Omit<ComponentProps<typeof Tooltip.Trigger>, 'asChild' | 'children'> & {
  readonly 'data-state'?: string;
};

type TaskTooltipProps = {
  readonly facts: TaskTooltipFacts;
  readonly children: ReactElement;
} & TooltipTriggerPassThrough;

/** Own one tooltip's open state and release it while its context menu is active. */
function useTooltipOpenState() {
  const id = useId();
  const handoff = useContext(TooltipHandoffContext);
  const isMenuOpen = useContext(TaskMenuOpenContext);
  const [open, setOpen] = useState(false);
  const closeSelf = useCallback(() => setOpen(false), []);
  const openSelf = useCallback(() => setOpen(true), []);
  const onOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (nextOpen && isMenuOpen) return;
      setOpen(nextOpen);
      handoff?.noteOpenChange(id, nextOpen, closeSelf);
    },
    [closeSelf, handoff, id, isMenuOpen]
  );

  useEffect(() => {
    if (isMenuOpen) onOpenChange(false);
  }, [isMenuOpen, onOpenChange]);
  useEffect(() => () => handoff?.clear(id), [handoff, id]);
  return {id, handoff, isMenuOpen, open: !isMenuOpen && open, closeSelf, openSelf, onOpenChange};
}

/** Compose immediate pointer handoff with handlers owned by the native trigger. */
function useTooltipPointerHandlers(
  state: ReturnType<typeof useTooltipOpenState>,
  onPointerEnter: TaskTooltipProps['onPointerEnter'],
  onPointerMove: TaskTooltipProps['onPointerMove']
) {
  const {handoff, id, isMenuOpen, openSelf, closeSelf} = state;
  const handlePointerHandoff = useCallback(
    (event: PointerEvent<HTMLButtonElement>) => {
      if (isMenuOpen || event.pointerType === 'touch') return;
      handoff?.handoffIfActive(id, openSelf, closeSelf);
    },
    [closeSelf, handoff, id, isMenuOpen, openSelf]
  );
  const handlePointerEnter = useCallback(
    (event: PointerEvent<HTMLButtonElement>) => {
      handlePointerHandoff(event);
      onPointerEnter?.(event);
    },
    [handlePointerHandoff, onPointerEnter]
  );
  const handlePointerMove = useCallback(
    (event: PointerEvent<HTMLButtonElement>) => {
      handlePointerHandoff(event);
      onPointerMove?.(event);
      // Stop Radix arming its delay now; the timer could fire after the menu closes.
      if (isMenuOpen) event.preventDefault();
    },
    [handlePointerHandoff, isMenuOpen, onPointerMove]
  );
  return {handlePointerEnter, handlePointerMove};
}

/**
 * Attach formatted task facts to one real task mark without changing the mark.
 * The trigger is the existing native button, so its accessible name, focus
 * behaviour, data attributes and click handler stay with their owner. Content
 * is portalled to the document body, clear of the scrolling table.
 * @param props Formatted task facts, native task button child, and outer trigger handlers.
 * @returns The mark wrapped in a tooltip root with portalled content.
 * @example
 * <TaskTooltip facts={taskTooltipFacts(family, 'leynos/ishiban', 5)}>
 *   <button className="session-mark" type="button" />
 * </TaskTooltip>
 */
export function TaskTooltip(props: TaskTooltipProps): ReactElement {
  const {facts, children, 'data-state': _outerState, onPointerEnter, onPointerMove, ...triggerProps} = props;
  const state = useTooltipOpenState();
  const {handlePointerEnter, handlePointerMove} = useTooltipPointerHandlers(state, onPointerEnter, onPointerMove);

  return (
    <Tooltip.Root onOpenChange={state.onOpenChange} open={state.open}>
      <Tooltip.Trigger asChild {...triggerProps} onPointerEnter={handlePointerEnter} onPointerMove={handlePointerMove}>
        {children}
      </Tooltip.Trigger>
      {state.isMenuOpen ? null : (
        <Tooltip.Portal>
          <Tooltip.Content
            aria-label={describedBy(facts)}
            className="task-tooltip"
            collisionPadding={CONTENT_COLLISION_PADDING_PX}
            side="top"
            sideOffset={CONTENT_SIDE_OFFSET_PX}
          >
            <div aria-hidden="true">
              <TooltipBody facts={facts} />
            </div>
          </Tooltip.Content>
        </Tooltip.Portal>
      )}
    </Tooltip.Root>
  );
}
