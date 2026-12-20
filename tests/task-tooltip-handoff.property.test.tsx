/**
 * @file Property-based verification of the task tooltip pointer-handoff controller.
 *
 * Drives `createTooltipHandoff` with bounded arbitrary sequences of open,
 * close, mouse handoff, touch-ignored, menu-suppressed, and unmount events
 * across three marks and asserts single-active and cleanup invariants after
 * every step.
 */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import {createTooltipHandoff} from '../src/ui/task-tooltip';

const MARK_IDS = ['mark-a', 'mark-b', 'mark-c'] as const;
type MarkId = (typeof MARK_IDS)[number];

type HandoffAction =
  | {readonly kind: 'open'; readonly id: MarkId}
  | {readonly kind: 'close'; readonly id: MarkId}
  | {readonly kind: 'handoff'; readonly id: MarkId; readonly pointerType: 'mouse' | 'touch'}
  | {readonly kind: 'menu'; readonly open: boolean}
  | {readonly kind: 'unmount'; readonly id: MarkId};

interface ActiveTooltipSlot {
  current: {readonly id: string; readonly close: () => void} | null;
}

interface HarnessState {
  readonly activeRef: ActiveTooltipSlot;
  readonly controller: ReturnType<typeof createTooltipHandoff>;
  readonly open: Set<string>;
  isMenuOpen: boolean;
}

const actionArb: fc.Arbitrary<HandoffAction> = fc.oneof(
  fc.record({kind: fc.constant('open' as const), id: fc.constantFrom(...MARK_IDS)}),
  fc.record({kind: fc.constant('close' as const), id: fc.constantFrom(...MARK_IDS)}),
  fc.record({
    kind: fc.constant('handoff' as const),
    id: fc.constantFrom(...MARK_IDS),
    pointerType: fc.constantFrom('mouse' as const, 'touch' as const)
  }),
  fc.record({kind: fc.constant('menu' as const), open: fc.boolean()}),
  fc.record({kind: fc.constant('unmount' as const), id: fc.constantFrom(...MARK_IDS)})
);

/** Update one mark's open state in both the model set and the controller. */
function toggleMark(state: HarnessState, id: string, isOpen: boolean): void {
  if (isOpen) {
    state.open.add(id);
  } else {
    state.open.delete(id);
  }
  state.controller.noteOpenChange(id, isOpen, () => state.open.delete(id));
}

/** Update menu-open state and close any open tooltip when a menu takes focus. */
function setMenuState(state: HarnessState, open: boolean): void {
  state.isMenuOpen = open;
  if (open) {
    state.open.forEach((id) => {
      toggleMark(state, id, false);
    });
  }
}

/** Apply a pointer handoff event while ignoring touch pointers and open menus. */
function applyHandoff(state: HarnessState, action: Extract<HandoffAction, {kind: 'handoff'}>): void {
  if (state.isMenuOpen || action.pointerType === 'touch') return;
  const previous = state.activeRef.current?.id ?? null;
  state.controller.handoffIfActive(
    action.id,
    () => state.open.add(action.id),
    () => state.open.delete(action.id)
  );
  if (previous !== null && previous !== action.id) {
    expect(state.open.has(previous)).toBe(false);
    expect(state.open.has(action.id)).toBe(true);
  }
}

/** Apply one generated handoff action to the model and controller. */
function applyAction(state: HarnessState, action: HandoffAction): void {
  if (action.kind === 'menu') {
    setMenuState(state, action.open);
    return;
  }
  if (action.kind === 'open' || action.kind === 'close') {
    const shouldOpen = action.kind === 'open';
    if (shouldOpen && state.isMenuOpen) return;
    toggleMark(state, action.id, shouldOpen);
    return;
  }
  if (action.kind === 'handoff') {
    applyHandoff(state, action);
    return;
  }
  state.open.delete(action.id);
  state.controller.clear(action.id);
  expect(state.activeRef.current?.id).not.toBe(action.id);
}

/** Assert single-active, menu-suppression, and active-registration invariants. */
function assertInvariants(state: HarnessState): void {
  expect(state.open.size).toBeLessThanOrEqual(1);
  if (state.isMenuOpen) {
    expect(state.open.size).toBe(0);
    expect(state.activeRef.current).toBeNull();
  }
  if (state.activeRef.current !== null) {
    expect(state.open.has(state.activeRef.current.id)).toBe(true);
  }
}

describe('tooltip handoff state machine properties', () => {
  it('maintains single-active, menu-suppression, touch-ignore, and unmount-cleanup invariants', () => {
    fc.assert(
      fc.property(fc.array(actionArb, {maxLength: 40}), (actions) => {
        const activeRef: ActiveTooltipSlot = {current: null};
        const state: HarnessState = {
          activeRef,
          controller: createTooltipHandoff(activeRef),
          open: new Set<string>(),
          isMenuOpen: false
        };
        for (const action of actions) {
          applyAction(state, action);
          assertInvariants(state);
        }
      }),
      {numRuns: 100}
    );
  });
});
