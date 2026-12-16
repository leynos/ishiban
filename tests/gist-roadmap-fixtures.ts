/** @file Build small, schema-checked GIST roadmaps for browser unit tests. */
import {mock} from 'bun:test';
import {Schema} from 'effect';
import {ExportSchema, indexRoadmap, type Data, type Task} from '../src/ui/gist/model';

/**
 * Decode task fixtures through the same boundary used by the viewer.
 * @param tasks Numbered tasks to place in one step.
 * @param stepNumber Anchor of the containing step.
 * @returns A schema-checked single-phase roadmap.
 * @example
 * roadmapWithTasks([{number: '2.1', title: 'Ship', state: 'open', requires: []}]);
 */
export function roadmapWithTasks(
  tasks: readonly Pick<Task, 'number' | 'title' | 'state' | 'requires' | 'external_requires'>[],
  stepNumber = '2.0'
): Data {
  return Schema.decodeUnknownSync(ExportSchema)({
    format_version: tasks.some((task) => task.external_requires !== undefined) ? 4 : 3,
    phases: [
      {
        number: '2',
        title: 'Phase',
        requires: [],
        entries: [],
        trailing: [],
        steps: [
          {
            number: stepNumber,
            title: 'Step',
            question: null,
            requires: [],
            entries: [],
            trailing: [],
            tasks: tasks.map((task) => ({...task, requires: [...task.requires], entries: [], details: []}))
          }
        ]
      }
    ]
  });
}

/**
 * Select one anchor over the same index the roadmap page builds.
 * @param data Schema-checked roadmap.
 * @param selected Anchor the views treat as selected.
 * @returns Ledger and inspector controls with a recorded jump action.
 * @example
 * gistControls(roadmapWithTasks([]), '2.0');
 */
export function gistControls(data: Data, selected: string) {
  return {index: indexRoadmap(data, new Map()), selected, jump: mock((_anchor: string) => {})};
}
