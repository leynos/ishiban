/**
 * @file Verify task tooltip delay, skip window, horizontal sweep handoff, and guard behaviour.
 *
 * Covers the shared 150 ms hover delay and 300 ms skip window, immediate
 * non-touch handoff across adjacent task marks, pass-through pointer handlers,
 * touch pointer exclusion, and context-menu suppression.
 */
import {afterEach, describe, expect, it} from 'bun:test';
import {act, cleanup, fireEvent, render} from '@testing-library/react';
import {Board} from '../src/ui/board';
import type {TaskTooltipFacts} from '../src/ui/board-model';
import {
  TASK_TOOLTIP_DELAY_MS,
  TASK_TOOLTIP_SKIP_DELAY_MS,
  TaskMenuOpenContext,
  TaskTooltip,
  TaskTooltipProvider
} from '../src/ui/task-tooltip';
import {createBoardSnapshot, markByTitle} from './board-fixtures';
import {installManualTimers} from './manual-timers';

afterEach(() => cleanup());

/** Return the portalled tooltip element while one is mounted. */
function tooltipElement(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.task-tooltip');
}

/** Return the mounted tooltip's title, or null when it is closed. */
function tooltipTitle(): string | null {
  return tooltipElement()?.querySelector('.task-tooltip__title')?.textContent ?? null;
}

/** Open one mark's tooltip after the shared pointer delay. */
async function openAfterDelay(mark: HTMLElement, clock: ReturnType<typeof installManualTimers>): Promise<void> {
  fireEvent.pointerMove(mark, {pointerType: 'mouse'});
  expect(tooltipElement()).toBeNull();
  act(() => clock.advance(TASK_TOOLTIP_DELAY_MS));
  expect(tooltipElement()).not.toBeNull();
}

describe('task tooltip skip delay', () => {
  it('passes the shared durations to the tooltip provider', () => {
    // The documented contract is a 150 ms hover delay and 300 ms skip window;
    // pin both independently so changing either constant fails explicitly.
    expect(TASK_TOOLTIP_DELAY_MS).toBe(150);
    expect(TASK_TOOLTIP_SKIP_DELAY_MS).toBe(300);
    const provider = TaskTooltipProvider({children: null});
    expect(provider.props).toMatchObject({
      delayDuration: TASK_TOOLTIP_DELAY_MS,
      skipDelayDuration: TASK_TOOLTIP_SKIP_DELAY_MS
    });
  });

  it('opens the next tooltip immediately inside the skip window', async () => {
    render(<Board connection="demo" snapshot={createBoardSnapshot()} />);
    const first = markByTitle('Synthetic planning task 01');
    const second = markByTitle('Synthetic planning task 02');
    const clock = installManualTimers();
    try {
      await openAfterDelay(first, clock);
      expect(tooltipTitle()).toContain('Synthetic planning task 01');

      fireEvent.keyDown(document, {key: 'Escape'});
      expect(tooltipElement()).toBeNull();

      act(() => clock.advance(299));
      fireEvent.pointerMove(second, {pointerType: 'mouse'});
      expect(tooltipElement()).not.toBeNull();
      expect(tooltipTitle()).toContain('Synthetic planning task 02');
    } finally {
      clock.restore();
    }
  });

  it('restores the shared delay after the skip window expires', async () => {
    render(<Board connection="demo" snapshot={createBoardSnapshot()} />);
    const first = markByTitle('Synthetic planning task 01');
    const second = markByTitle('Synthetic planning task 02');
    const clock = installManualTimers();
    try {
      await openAfterDelay(first, clock);
      fireEvent.keyDown(document, {key: 'Escape'});
      expect(tooltipElement()).toBeNull();

      act(() => clock.advance(300));
      fireEvent.pointerMove(second, {pointerType: 'mouse'});
      expect(tooltipElement()).toBeNull();

      act(() => clock.advance(TASK_TOOLTIP_DELAY_MS - 1));
      expect(tooltipElement()).toBeNull();

      act(() => clock.advance(1));
      expect(tooltipElement()).not.toBeNull();
      expect(tooltipTitle()).toContain('Synthetic planning task 02');
    } finally {
      clock.restore();
    }
  });
});

/** Build a DOMRect fixture for geometry-sensitive pointer travel tests. */
function boxRect(left: number, top: number, width: number, height: number): DOMRect {
  return new DOMRect(left, top, width, height);
}

describe('task tooltip horizontal sweep', () => {
  it('switches immediately when sweeping horizontally across adjacent marks', async () => {
    render(<Board connection="demo" snapshot={createBoardSnapshot()} />);
    const first = markByTitle('Synthetic planning task 01');
    const second = markByTitle('Synthetic planning task 02');
    first.getBoundingClientRect = () => boxRect(100, 200, 20, 20);
    second.getBoundingClientRect = () => boxRect(124, 200, 20, 20);

    const clock = installManualTimers();
    try {
      await openAfterDelay(first, clock);
      const content = tooltipElement();
      if (content === null) throw new Error('The first mark must open a tooltip.');
      content.getBoundingClientRect = () => boxRect(20, 80, 300, 114);

      // Moving right off the first tile enters Radix's horizontal grace hull.
      fireEvent.pointerLeave(first, {pointerType: 'mouse', clientX: 120, clientY: 210});
      fireEvent.pointerEnter(second, {pointerType: 'mouse', clientX: 128, clientY: 210});
      fireEvent.pointerMove(second, {pointerType: 'mouse', clientX: 128, clientY: 210});

      expect(tooltipTitle()).toContain('Synthetic planning task 02');
      expect(second.getAttribute('data-state')).toBe('instant-open');
    } finally {
      clock.restore();
    }
  });
});

describe('task tooltip handoff guards', () => {
  it('ignores touch pointers and suppresses tooltips while a task menu is open', async () => {
    const factsA: TaskTooltipFacts = {
      title: 'Task Alpha',
      repository: 'leynos/ishiban',
      stage: 'Building',
      activity: 'running',
      condition: '',
      evidence: 'Observed',
      provisionalNotice: null
    };
    const factsB = {...factsA, title: 'Task Beta'};
    let enters = 0;
    let moves = 0;

    const {getByRole, rerender} = render(
      <TaskTooltipProvider>
        <TaskMenuOpenContext.Provider value={false}>
          <TaskTooltip facts={factsA}>
            <button type="button">Alpha</button>
          </TaskTooltip>
          <TaskTooltip
            facts={factsB}
            onPointerEnter={() => {
              enters += 1;
            }}
            onPointerMove={() => {
              moves += 1;
            }}
          >
            <button type="button">Beta</button>
          </TaskTooltip>
        </TaskMenuOpenContext.Provider>
      </TaskTooltipProvider>
    );

    const alpha = getByRole('button', {name: 'Alpha'});
    const beta = getByRole('button', {name: 'Beta'});
    const clock = installManualTimers();
    try {
      await openAfterDelay(alpha, clock);
      expect(tooltipTitle()).toContain('Task Alpha');

      // Touch pointers must not trigger immediate handoff away from Alpha.
      fireEvent.pointerEnter(beta, {pointerType: 'touch'});
      fireEvent.pointerMove(beta, {pointerType: 'touch'});
      expect(tooltipTitle()).toContain('Task Alpha');
      expect(enters).toBe(1);
      expect(moves).toBe(1);

      // Mouse handoff switches immediately and still invokes pass-through handlers.
      fireEvent.pointerEnter(beta, {pointerType: 'mouse'});
      expect(tooltipTitle()).toContain('Task Beta');
      expect(enters).toBe(2);

      // Opening a task menu closes the active tooltip and prevents reopening.
      rerender(
        <TaskTooltipProvider>
          <TaskMenuOpenContext.Provider value={true}>
            <TaskTooltip facts={factsA}>
              <button type="button">Alpha</button>
            </TaskTooltip>
            <TaskTooltip facts={factsB}>
              <button type="button">Beta</button>
            </TaskTooltip>
          </TaskMenuOpenContext.Provider>
        </TaskTooltipProvider>
      );
      expect(tooltipElement()).toBeNull();
      fireEvent.pointerEnter(alpha, {pointerType: 'mouse'});
      fireEvent.pointerMove(alpha, {pointerType: 'mouse'});
      act(() => clock.advance(TASK_TOOLTIP_DELAY_MS));
      expect(tooltipElement()).toBeNull();
    } finally {
      clock.restore();
    }
  });
});
