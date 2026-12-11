/** @file Verify the shared skip window between successive task tooltips. */
import {afterEach, describe, expect, it} from 'bun:test';
import {act, cleanup, fireEvent, render} from '@testing-library/react';
import {Board} from '../src/ui/board';
import {TASK_TOOLTIP_DELAY_MS, TASK_TOOLTIP_SKIP_DELAY_MS, TaskTooltipProvider} from '../src/ui/task-tooltip';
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
    // The documented contract is a 300 ms skip window; pin it independently
    // so changing the constant is not silently followed by the boundary cases.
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
