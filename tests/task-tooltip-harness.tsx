/** @file Render small sets of real task tooltips and read the one that is open. */
import {expect} from 'bun:test';
import {act, fireEvent} from '@testing-library/react';
import type {ReactElement} from 'react';
import type {TaskTooltipFacts} from '../src/ui/task-tooltip-facts';
import {TASK_TOOLTIP_DELAY_MS, TaskMenuOpenContext, TaskTooltip, TaskTooltipProvider} from '../src/ui/task-tooltip';
import type {installManualTimers} from './manual-timers';

/**
 * Return the portalled tooltip element while one is mounted.
 * @returns The open tooltip's element, or null when none is open.
 * @example
 * expect(tooltipElement()).toBeNull();
 */
export function tooltipElement(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.task-tooltip');
}

/**
 * Return the mounted tooltip's title.
 * @returns The open tooltip's title, or null when none is open.
 * @example
 * expect(tooltipTitle()).toBe('Alpha');
 */
export function tooltipTitle(): string | null {
  return tooltipElement()?.querySelector('.task-tooltip__title')?.textContent ?? null;
}

/**
 * Open one mark's tooltip after the shared pointer delay.
 * @param mark Mark to hover with a mouse.
 * @param clock Manual clock already installed by the test.
 * @example
 * await openAfterDelay(mark, clock);
 */
export async function openAfterDelay(mark: HTMLElement, clock: ReturnType<typeof installManualTimers>): Promise<void> {
  fireEvent.pointerMove(mark, {pointerType: 'mouse'});
  expect(tooltipElement()).toBeNull();
  act(() => clock.advance(TASK_TOOLTIP_DELAY_MS));
  expect(tooltipElement()).not.toBeNull();
}

/** Build otherwise identical facts for one named task. */
function factsFor(title: string): TaskTooltipFacts {
  return {
    title,
    isPullRequestTitle: false,
    repository: 'leynos/ishiban',
    branch: '',
    pullRequest: '',
    stage: 'Building',
    activity: 'running',
    condition: '',
    evidence: 'Observed',
    provisionalNotice: null
  };
}

/** One task's facts and any outer trigger handlers. */
interface TooltipMarkProps {
  readonly facts: TaskTooltipFacts;
  readonly onPointerEnter?: () => void;
  readonly onPointerMove?: () => void;
}

/**
 * Render one tooltip-wrapped button named by its task title.
 * @param props Task facts and outer pointer handlers.
 * @returns The wrapped button, for use inside `TaskTooltipProvider`.
 * @example
 * <TaskTooltipProvider><TooltipMark facts={facts} /></TaskTooltipProvider>
 */
export function TooltipMark(props: TooltipMarkProps): ReactElement {
  const {facts, ...handlers} = props;
  return (
    <TaskTooltip facts={facts} {...handlers}>
      <button type="button">{facts.title}</button>
    </TaskTooltip>
  );
}

/** Name the mounted marks, the mark whose menu is open, and outer trigger handlers. */
interface TooltipMarksProps extends Omit<TooltipMarkProps, 'facts'> {
  readonly titles: readonly string[];
  readonly menuTitle?: string | null;
}

/**
 * Render one button per title inside the shared provider.
 * Each mark has its own menu state, as on the board. Omit a title on rerender
 * to unmount its mark.
 * @param props Mounted titles, the mark with an open menu and outer pointer handlers.
 * @returns The provider with one tooltip-wrapped button per title.
 * @example
 * render(<TooltipMarks menuTitle="Beta" titles={['Alpha', 'Beta']} />);
 */
export function TooltipMarks(props: TooltipMarksProps): ReactElement {
  const {titles, menuTitle = null, ...handlers} = props;
  return (
    <TaskTooltipProvider>
      {titles.map((title) => (
        <TaskMenuOpenContext.Provider key={title} value={title === menuTitle}>
          <TooltipMark facts={factsFor(title)} {...handlers} />
        </TaskMenuOpenContext.Provider>
      ))}
    </TaskTooltipProvider>
  );
}
