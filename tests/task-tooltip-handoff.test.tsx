/**
 * @file Verify when task tooltips hand off, stay closed, and forget a mark.
 *
 * Renders the real `TaskTooltip` so touch exclusion, context-menu suppression
 * and unmount cleanup are proved through its own event handlers and effects. A
 * property then compares the open tooltip with a model over generated events.
 */
import {afterEach, beforeEach, describe, expect, it} from 'bun:test';
import {act, cleanup, fireEvent, render, screen} from '@testing-library/react';
import fc from 'fast-check';
import {TASK_TOOLTIP_DELAY_MS} from '../src/ui/task-tooltip';
import {installManualTimers} from './manual-timers';
import {openAfterDelay, TooltipMarks, tooltipTitle} from './task-tooltip-harness';

const TITLES = ['Alpha', 'Beta', 'Gamma'] as const;
type Title = (typeof TITLES)[number];
let clock: ReturnType<typeof installManualTimers>;

beforeEach(() => {
  clock = installManualTimers();
});

afterEach(() => {
  cleanup();
  clock.restore();
});

/** Return the mounted button for one task title. */
function mark(title: string): HTMLElement {
  return screen.getByRole('button', {name: title});
}

/** Let the shared hover delay pass and return whichever tooltip title is then open. */
function titleAfterDelay(): string | null {
  act(() => clock.advance(TASK_TOOLTIP_DELAY_MS));
  return tooltipTitle();
}

/** Render every mark, open Alpha's tooltip by hover, and return the rerender function. */
async function renderWithAlphaOpen() {
  const {rerender} = render(<TooltipMarks titles={TITLES} />);
  await openAfterDelay(mark('Alpha'), clock);
  return rerender;
}

describe('task tooltip handoff guards', () => {
  it('hands off to a mouse but not to a touch pointer', async () => {
    const seen: string[] = [];
    render(
      <TooltipMarks onPointerEnter={() => seen.push('enter')} onPointerMove={() => seen.push('move')} titles={TITLES} />
    );
    await openAfterDelay(mark('Alpha'), clock);
    seen.length = 0;

    fireEvent.pointerEnter(mark('Beta'), {pointerType: 'touch'});
    fireEvent.pointerMove(mark('Beta'), {pointerType: 'touch'});
    expect(tooltipTitle()).toBe('Alpha');
    expect(seen).toEqual(['enter', 'move']);

    fireEvent.pointerEnter(mark('Beta'), {pointerType: 'mouse'});
    expect(tooltipTitle()).toBe('Beta');
    expect(seen).toEqual(['enter', 'move', 'enter']);
  });

  it('keeps an open tooltip closed after its menu closes until a fresh hover', async () => {
    const rerender = await renderWithAlphaOpen();

    rerender(<TooltipMarks menuTitle="Alpha" titles={TITLES} />);
    expect(tooltipTitle()).toBeNull();
    rerender(<TooltipMarks titles={TITLES} />);
    expect(titleAfterDelay()).toBeNull();

    fireEvent.pointerLeave(mark('Alpha'), {pointerType: 'mouse'});
    fireEvent.pointerMove(mark('Alpha'), {pointerType: 'mouse'});
    expect(titleAfterDelay()).toBe('Alpha');
  });

  it('does not carry a hover made during the menu past its close', () => {
    const {rerender} = render(<TooltipMarks menuTitle="Alpha" titles={TITLES} />);
    fireEvent.pointerMove(mark('Alpha'), {pointerType: 'mouse'});
    rerender(<TooltipMarks titles={TITLES} />);
    expect(titleAfterDelay()).toBeNull();

    fireEvent.pointerMove(mark('Alpha'), {pointerType: 'mouse'});
    expect(titleAfterDelay()).toBe('Alpha');
  });

  it('leaves another tooltip open when the pointer enters a mark with an open menu', async () => {
    const rerender = await renderWithAlphaOpen();
    rerender(<TooltipMarks menuTitle="Beta" titles={TITLES} />);

    fireEvent.pointerEnter(mark('Beta'), {pointerType: 'mouse'});
    expect(tooltipTitle()).toBe('Alpha');
  });

  it('forgets an open mark when it unmounts', async () => {
    const rerender = await renderWithAlphaOpen();
    rerender(<TooltipMarks titles={['Beta']} />);

    // Entering a mark opens it at once only when another tooltip is active.
    fireEvent.pointerEnter(mark('Beta'), {pointerType: 'mouse'});
    expect(tooltipTitle()).toBeNull();
    fireEvent.pointerMove(mark('Beta'), {pointerType: 'mouse'});
    expect(titleAfterDelay()).toBe('Beta');
  });
});

type PointerOrFocus = {readonly kind: 'focus' | 'mouse' | 'touch'; readonly id: Title};
type MarkEvent =
  | PointerOrFocus
  | {readonly kind: 'unmount'; readonly id: Title}
  | {readonly kind: 'escape'}
  | {readonly kind: 'menu'; readonly id: Title | null};

const markEventArb: fc.Arbitrary<MarkEvent> = fc.oneof(
  fc.record({
    kind: fc.constantFrom('focus' as const, 'mouse' as const, 'touch' as const),
    id: fc.constantFrom(...TITLES)
  }),
  fc.record({kind: fc.constant('unmount' as const), id: fc.constantFrom(...TITLES)}),
  fc.record({kind: fc.constant('escape' as const)}),
  fc.record({kind: fc.constant('menu' as const), id: fc.constantFrom(...TITLES, null)})
);

/** The marks still mounted, the mark whose menu is open, and the expected open tooltip. */
interface BoardModel {
  readonly mounted: readonly Title[];
  readonly menu: Title | null;
  readonly open: Title | null;
}

/** Predict which tooltip is open after a focus or pointer event. */
function openAfter(model: BoardModel, event: PointerOrFocus): Title | null {
  const isSuppressed = model.menu === event.id;
  if (!model.mounted.includes(event.id)) return model.open;
  // Focus always closes other tooltips; Radix announces it to every open one.
  if (event.kind === 'focus') return isSuppressed ? null : event.id;
  if (event.kind === 'touch' || isSuppressed) return model.open;
  // Entering a mark only takes over a tooltip that is already open.
  return model.open === null ? null : event.id;
}

/** Predict the board after one event, from the documented handoff rules. */
function nextModel(model: BoardModel, event: MarkEvent): BoardModel {
  if (event.kind === 'escape') return {...model, open: null};
  if (event.kind !== 'menu' && event.kind !== 'unmount') return {...model, open: openAfter(model, event)};
  const open = model.open === event.id ? null : model.open;
  if (event.kind === 'menu') return {...model, menu: event.id, open};
  return {...model, mounted: model.mounted.filter((id) => id !== event.id), open};
}

/** Send one user event to a rendered mark, when it is still mounted. */
function fireMarkEvent(event: MarkEvent): void {
  if (event.kind === 'escape') {
    fireEvent.keyDown(document, {key: 'Escape'});
    return;
  }
  if (event.kind === 'menu' || event.kind === 'unmount') return;
  const mark = screen.queryByRole('button', {name: event.id});
  if (mark === null) return;
  if (event.kind === 'focus') {
    fireEvent.focus(mark);
  } else {
    fireEvent.pointerEnter(mark, {pointerType: event.kind});
  }
}

/** Replay events on real tooltips and compare the open title after every step. */
function replayMarkEvents(events: readonly MarkEvent[]): void {
  let model: BoardModel = {mounted: TITLES, menu: null, open: null};
  const {rerender, unmount} = render(<TooltipMarks titles={model.mounted} />);
  try {
    for (const event of events) {
      fireMarkEvent(event);
      model = nextModel(model, event);
      rerender(<TooltipMarks menuTitle={model.menu} titles={model.mounted} />);
      expect(tooltipTitle()).toBe(model.open);
      expect(document.querySelectorAll('.task-tooltip').length).toBe(model.open === null ? 0 : 1);
    }
  } finally {
    unmount();
  }
}

describe('rendered task tooltip properties', () => {
  it('opens only the mark the rendered board should show', () => {
    fc.assert(fc.property(fc.array(markEventArb, {maxLength: 20}), replayMarkEvents), {numRuns: 200});
  });
});
