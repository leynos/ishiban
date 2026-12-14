/** @file Build small, schema-checked GIST roadmaps for browser unit tests. */
import {Schema} from 'effect';
import {ExportSchema, type Data, type Task} from '../src/ui/gist/model';

/**
 * Decode task fixtures through the same boundary used by the viewer.
 * @param tasks Numbered tasks to place in one step.
 * @param stepNumber Anchor of the containing step.
 * @returns A schema-checked single-phase roadmap.
 * @example
 * roadmapWithTasks([{number: '2.1', title: 'Ship', state: 'open', requires: []}]);
 */
export function roadmapWithTasks(
  tasks: readonly Pick<Task, 'number' | 'title' | 'state' | 'requires'>[],
  stepNumber = '2.0'
): Data {
  return Schema.decodeUnknownSync(ExportSchema)({
    format_version: 2,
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
