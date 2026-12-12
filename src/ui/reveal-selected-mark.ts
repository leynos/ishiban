/**
 * @file Compute and apply horizontal board scroll adjustments to reveal selected task marks
 * obscured by the docked inspector or sticky repository column.
 */

import {useLayoutEffect, type RefObject} from 'react';

export const REVEAL_RIGHT_MARGIN_PX = 32;
export const REVEAL_LEFT_MARGIN_PX = 12;

const pendingSmoothReveals = new WeakSet<HTMLElement>();

export interface RevealScrollGeometry {
  readonly scrollLeft: number;
  readonly scrollWidth: number;
  readonly clientWidth: number;
  readonly containerLeft: number;
  readonly containerRight: number;
  readonly markLeft: number;
  readonly markRight: number;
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
  const rightMargin = geometry.rightMarginPx ?? REVEAL_RIGHT_MARGIN_PX;
  const leftMargin = geometry.leftMarginPx ?? REVEAL_LEFT_MARGIN_PX;
  const visibleLeft = Math.max(geometry.containerLeft, geometry.stickyRight);
  const visibleRight = geometry.containerRight;

  if (geometry.markRight > visibleRight) {
    const neededRight = geometry.markRight - visibleRight + rightMargin;
    const availableLeft = Math.max(0, geometry.markLeft - visibleLeft - leftMargin);
    const minimumToReveal = geometry.markRight - visibleRight;
    const safeDelta = Math.min(neededRight, Math.max(minimumToReveal, availableLeft));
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

/** Check whether the user prefers reduced motion in the active window. */
function prefersReducedMotion(): boolean {
  return globalThis.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** Apply a computed target or cancel an obsolete smooth reveal at the current position. */
function applyRevealScroll(container: HTMLElement, targetLeft: number | null, isReducedMotion: boolean): boolean {
  if (targetLeft === null) {
    if (pendingSmoothReveals.has(container)) {
      container.scrollTo({left: container.scrollLeft, behavior: 'auto'});
      pendingSmoothReveals.delete(container);
    }
    return false;
  }
  const scrollBehaviour: ScrollBehavior = isReducedMotion ? 'auto' : 'smooth';
  container.scrollTo({left: targetLeft, behavior: scrollBehaviour});
  if (isReducedMotion) pendingSmoothReveals.delete(container);
  else pendingSmoothReveals.add(container);
  return true;
}

/**
 * Smoothly scroll the horizontal board pane when the selected mark is obscured.
 * @param container Horizontal scroll container (``.board-scroll``).
 * @param mark Selected task button element inside ``container``.
 * @param isReducedMotion Whether to suppress smooth scrolling for reduced-motion preferences.
 * @returns ``true`` when a horizontal scroll adjustment was issued.
 */
export function revealMarkInScrollContainer(
  container: HTMLElement,
  mark: HTMLElement,
  isReducedMotion: boolean = prefersReducedMotion()
): boolean {
  const containerRect = container.getBoundingClientRect();
  const markRect = mark.getBoundingClientRect();
  const stickyCell = mark.closest('tr')?.querySelector<HTMLElement>('.repository-name') ?? null;
  const stickyRight = stickyCell === null ? containerRect.left : stickyCell.getBoundingClientRect().right;
  const targetLeft = computeRevealScrollLeft({
    scrollLeft: container.scrollLeft,
    scrollWidth: container.scrollWidth,
    clientWidth: container.clientWidth,
    containerLeft: containerRect.left,
    containerRight: containerRect.left + container.clientLeft + container.clientWidth,
    markLeft: markRect.left,
    markRight: markRect.right,
    stickyRight
  });
  return applyRevealScroll(container, targetLeft, isReducedMotion);
}

/**
 * Reveal the selected task mark horizontally whenever the inspector opens or selection changes.
 * @param boardScrollRef Ref to the horizontal board scroll container.
 * @param markNodesRef Ref to mounted task mark buttons keyed by root session ID.
 * @param selectedFamilyId Currently selected family root ID, or ``null`` when unselected.
 * @param isInspectorOpen Whether the docked session inspector is currently open.
 */
export function useRevealSelectedMark(
  boardScrollRef: RefObject<HTMLElement | null>,
  markNodesRef: RefObject<Map<string, HTMLButtonElement>>,
  selectedFamilyId: string | null,
  isInspectorOpen: boolean
): void {
  useLayoutEffect(() => {
    if (!isInspectorOpen || selectedFamilyId === null) return;
    const container = boardScrollRef.current;
    const mark = markNodesRef.current.get(selectedFamilyId);
    if (container === null || mark === undefined) return;
    revealMarkInScrollContainer(container, mark);
  }, [boardScrollRef, isInspectorOpen, markNodesRef, selectedFamilyId]);
}
