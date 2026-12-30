/** @file Keep roadmap step disclosure independent of filtered task rows. */
import type {Data, Step} from './format';
import {stepForAnchor, type Index} from './model';

type Choices = ReadonlyMap<string, boolean>;
type Reveal = {anchor: string; isLedger: boolean; shouldExpand: boolean};

/** Use full source progress unless this page has an explicit choice.
 * @param index Full roadmap index.
 * @param choices Choices scoped by the caller to one document.
 * @param step Source step.
 * @returns Whether the step's contents are visible.
 * @example isStepExpanded(index, new Map(), completedStep) // false
 */
export function isStepExpanded(index: Index, choices: Choices, step: Step): boolean {
  return choices.get(step.number) ?? !index.complete(step.number);
}

/** Reverse only the named step's disclosure choice.
 * @param index Full roadmap index.
 * @param choices Previous page choices.
 * @param step Step whose heading was activated.
 * @returns New choices for the page memory.
 * @example toggleStep(index, new Map(), completedStep) // opens it
 */
export function toggleStep(index: Index, choices: Choices, step: Step): Map<string, boolean> {
  return new Map(choices).set(step.number, !isStepExpanded(index, choices, step));
}

/** Open the owning step for a task or detail reached by navigation.
 * @param data Full roadmap document.
 * @param index Its ownership and progress index.
 * @param choices Previous page choices.
 * @param reveal Navigation intent; heading clicks set shouldExpand false.
 * @returns Original choices when already visible, otherwise new choices.
 * @example openAnchorStep(data, index, new Map(), {anchor: '2.1.1', isLedger: true, shouldExpand: true})
 */
export function openAnchorStep(
  data: Data,
  index: Index,
  choices: Map<string, boolean>,
  reveal: Reveal
): Map<string, boolean> {
  if (!reveal.isLedger || !reveal.shouldExpand) return choices;
  const step = stepForAnchor(data, index, reveal.anchor);
  if (!step || isStepExpanded(index, choices, step)) return choices;
  return new Map(choices).set(step.number, true);
}
