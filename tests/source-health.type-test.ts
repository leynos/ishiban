/** @file Compile-only checks for provider-aware board evidence. */
import type {Collector, Session} from '../src/contracts';
import type {SessionFamily} from '../src/session-families';
import {evidenceLabel} from '../src/ui/board-model';
import {taskTooltipFacts} from '../src/ui/task-tooltip-facts';
import {markFacts} from '../src/ui/session-mark';

/**
 * Keep numeric single-source views and full multi-source views type-safe.
 * @param collector Workspace lifecycle, including provider phases.
 * @param session Session whose evidence appears on the board.
 * @param family Family containing the displayed session.
 * @returns Nothing. Only tsc checks these calls.
 */
export function generationScopeContract(collector: Collector, session: Session, family: SessionFamily): void {
  evidenceLabel(session, 7);
  evidenceLabel(session, collector);
  taskTooltipFacts(family, 'repository', 7);
  taskTooltipFacts(family, 'repository', collector);
  markFacts('repository', family, 7);
  markFacts('repository', family, collector);

  // @ts-expect-error A collector cannot stand in for session evidence.
  evidenceLabel(collector, 7);
  // @ts-expect-error Text is not a generation.
  evidenceLabel(session, '7');
  // @ts-expect-error Tooltips require a validated generation.
  taskTooltipFacts(family, 'repository', '7');
  // @ts-expect-error Marks require a validated generation.
  markFacts('repository', family, '7');

  const {generation: _generation, ...incomplete} = collector;
  // @ts-expect-error A collector without a generation cannot establish freshness.
  evidenceLabel(session, incomplete);
  // @ts-expect-error A collector without a generation cannot scope a tooltip.
  taskTooltipFacts(family, 'repository', incomplete);
  // @ts-expect-error A collector without a generation cannot scope a mark.
  markFacts('repository', family, incomplete);
}
