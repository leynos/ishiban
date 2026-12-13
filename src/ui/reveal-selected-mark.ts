/**
 * @file Compute and apply horizontal board scroll adjustments to reveal selected task marks
 * obscured by the docked inspector or sticky repository column.
 */

import {useLayoutEffect, useRef, type RefObject} from 'react';

export const REVEAL_RIGHT_MARGIN_PX = 32;
export const REVEAL_LEFT_MARGIN_PX = 12;

/** Scope smooth-reveal cancellation to one caller, even on a shared pane. */
export interface PendingRevealState {
  has(container: HTMLElement): boolean;
  set(container: HTMLElement): void;
  clear(container: HTMLElement): void;
}

/**
 * Own pending smooth reveals for one hook or an explicitly scoped caller.
 * @returns Independent state with weak references to scroll containers.
 */
export function createPendingRevealState(): PendingRevealState {
  const pending = new WeakSet<HTMLElement>();
  return {
    has: (container) => pending.has(container),
    set: (container) => {
      pending.add(container);
    },
    clear: (container) => {
      pending.delete(container);
    }
  };
}

export interface RevealScrollGeometry {
  readonly scrollLeft: number;
  readonly scrollWidth: number;
  readonly clientWidth: number;
  readonly containerLeft: number;
  readonly containerRight: number;
  readonly markLeft: number;
  readonly markRight: number;
  readonly stickyLeft?: number;
  readonly stickyRight: number;
  readonly rightMarginPx?: number;
  readonly leftMarginPx?: number;
}

/** Clamp a scroll offset into the container's valid horizontal bounds. */
function clampScrollLeft(value: number, maxScrollLeft: number): number {
  return Math.min(maxScrollLeft, Math.max(0, value));
}

/** Return the next horizontal scroll offset only when it meaningfully moves the pane. */
function nextScrollTarget(current: number, desired: number, maxScrollLeft: number): number | null {
  const clamped = Math.round(clampScrollLeft(desired, maxScrollLeft));
  return Math.abs(clamped - current) < 1 ? null : clamped;
}

/** Keep a right-edge reveal clear of a travelling repository cell after it pins. */
function rightRevealDelta(geometry: RevealScrollGeometry, visibleLeft: number): number {
  const neededRight = geometry.markRight - geometry.containerRight + (geometry.rightMarginPx ?? REVEAL_RIGHT_MARGIN_PX);
  const stickyWidth = geometry.stickyRight - (geometry.stickyLeft ?? geometry.containerLeft);
  const pinnedRight = geometry.containerLeft + Math.max(0, stickyWidth);
  const safeLeft = Math.max(visibleLeft, pinnedRight);
  const availableLeft = Math.max(0, geometry.markLeft - safeLeft - (geometry.leftMarginPx ?? REVEAL_LEFT_MARGIN_PX));
  const stickyClearance = Math.max(0, geometry.markLeft - safeLeft);
  const minimumToReveal = geometry.markRight - geometry.containerRight;
  // A narrow pane may spend the left margin to expose the mark, but not cross the pinned label.
  return Math.min(neededRight, stickyClearance, Math.max(minimumToReveal, availableLeft));
}

/**
 * Compute a target horizontal ``scrollLeft`` that reveals an obscured mark.
 * @param geometry Current container, sticky-column, and mark horizontal bounds.
 * @returns Target ``scrollLeft`` in CSS pixels, or ``null`` when already visible.
 * @example
 * computeRevealScrollLeft({
 *   scrollLeft: 0, scrollWidth: 1400, clientWidth: 800,
 *   containerLeft: 0, containerRight: 800,
 *   markLeft: 820, markRight: 840, stickyRight: 192
 * }); // 72
 */
export function computeRevealScrollLeft(geometry: RevealScrollGeometry): number | null {
  const maxScrollLeft = Math.max(0, geometry.scrollWidth - geometry.clientWidth);
  if (maxScrollLeft <= 0) return null;
  const leftMargin = geometry.leftMarginPx ?? REVEAL_LEFT_MARGIN_PX;
  // A later bank's sticky cell travels with that bank until it reaches the pane edge.
  const isStickyPinned = geometry.stickyLeft === undefined || geometry.stickyLeft <= geometry.containerLeft + 1;
  const visibleLeft = isStickyPinned ? Math.max(geometry.containerLeft, geometry.stickyRight) : geometry.containerLeft;
  const visibleRight = geometry.containerRight;

  if (geometry.markRight > visibleRight) {
    const safeDelta = rightRevealDelta(geometry, visibleLeft);
    return nextScrollTarget(geometry.scrollLeft, geometry.scrollLeft + safeDelta, maxScrollLeft);
  }
  if (geometry.markLeft < visibleLeft) {
    const neededLeft = visibleLeft - geometry.markLeft + leftMargin;
    const availableRight = Math.max(0, visibleRight - geometry.markRight);
    const safeDelta = Math.min(neededLeft, availableRight);
    return nextScrollTarget(geometry.scrollLeft, geometry.scrollLeft - safeDelta, maxScrollLeft);
  }
  return null;
}

/**
 * Read the browser motion preference at the board composition edge.
 * @returns Whether reduced motion is currently requested.
 * @example
 * prefersReducedMotion(); // true when the active media query matches
 */
export function prefersReducedMotion(): boolean {
  return globalThis.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Apply a computed target or cancel this caller's obsolete smooth reveal.
 * @param container Horizontal scroll container.
 * @param targetLeft Pure policy result, or null when the mark is visible.
 * @param isReducedMotion Whether to use automatic scrolling.
 * @param pending State owned by the caller of this scroll effect.
 * @returns Whether the pane received a new reveal target.
 */
export function applyRevealScroll(
  container: HTMLElement,
  targetLeft: number | null,
  isReducedMotion: boolean,
  pending: PendingRevealState
): boolean {
  if (targetLeft === null) {
    if (pending.has(container)) {
      container.scrollTo({left: container.scrollLeft, behavior: 'auto'});
      pending.clear(container);
    }
    return false;
  }
  const scrollBehaviour: ScrollBehavior = isReducedMotion ? 'auto' : 'smooth';
  container.scrollTo({left: targetLeft, behavior: scrollBehaviour});
  if (isReducedMotion) pending.clear(container);
  else pending.set(container);
  return true;
}

/**
 * Measure the selected mark against its scrollport and sticky repository cell.
 * @param container Horizontal scroll container (``.board-scroll``).
 * @param mark Selected task button element inside ``container``.
 * @returns Geometry for the pure horizontal reveal policy.
 */
export function measureRevealScrollGeometry(container: HTMLElement, mark: HTMLElement): RevealScrollGeometry {
  const containerRect = container.getBoundingClientRect();
  const markRect = mark.getBoundingClientRect();
  const stickyCell = mark.closest('tr')?.querySelector<HTMLElement>('.repository-name') ?? null;
  const stickyRect = stickyCell?.getBoundingClientRect();
  return {
    scrollLeft: container.scrollLeft,
    scrollWidth: container.scrollWidth,
    clientWidth: container.clientWidth,
    containerLeft: containerRect.left,
    containerRight: containerRect.left + container.clientLeft + container.clientWidth,
    markLeft: markRect.left,
    markRight: markRect.right,
    stickyLeft: stickyRect?.left ?? containerRect.left,
    stickyRight: stickyRect?.right ?? containerRect.left
  };
}

/**
 * Reveal the selected task mark horizontally whenever the inspector opens or selection changes.
 * @param refs Board scroll and mounted mark references.
 * @param selectedFamilyId Currently selected family root ID, or ``null`` when unselected.
 * @param isInspectorOpen Whether the docked session inspector is currently open.
 * @param readReducedMotion The composition edge's current motion preference reader.
 */
export function useRevealSelectedMark(
  refs: {
    boardScrollRef: RefObject<HTMLElement | null>;
    markNodesRef: RefObject<Map<string, HTMLButtonElement>>;
  },
  selectedFamilyId: string | null,
  isInspectorOpen: boolean,
  readReducedMotion: () => boolean
): void {
  const {boardScrollRef, markNodesRef} = refs;
  const pending = useRef<PendingRevealState>(createPendingRevealState());
  useLayoutEffect(() => {
    if (!isInspectorOpen || selectedFamilyId === null) return;
    const container = boardScrollRef.current;
    const mark = markNodesRef.current.get(selectedFamilyId);
    if (container === null || mark === undefined) return;
    const target = computeRevealScrollLeft(measureRevealScrollGeometry(container, mark));
    applyRevealScroll(container, target, readReducedMotion(), pending.current);
  }, [boardScrollRef, isInspectorOpen, markNodesRef, readReducedMotion, selectedFamilyId]);
}
