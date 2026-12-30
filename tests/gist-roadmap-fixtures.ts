/** @file Build small, schema-checked GIST roadmaps for browser unit tests. */
import {mock} from 'bun:test';
import {Schema} from 'effect';
import {ExportSchema, type Data, type Step, type Task} from '../src/ui/gist/format';
import {indexRoadmap} from '../src/ui/gist/model';

/**
 * Decode task fixtures through the same boundary used by the viewer.
 * @param tasks Numbered tasks to place in one step, with any details.
 * @param stepNumber Anchor of the containing step.
 * @returns A schema-checked single-phase roadmap.
 * @example
 * roadmapWithTasks([{number: '2.1', title: 'Ship', state: 'open', requires: []}]);
 */
export function roadmapWithTasks(
  tasks: readonly (Pick<Task, 'number' | 'title' | 'state' | 'requires' | 'external_requires'> & {
    details?: Task['details'];
  })[],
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
            tasks: tasks.map((task) => ({
              ...task,
              requires: [...task.requires],
              entries: [],
              details: task.details ?? []
            }))
          }
        ]
      }
    ]
  });
}

/**
 * Build three tasks in a chain: a done one, one it releases and one still waiting.
 * @param middle Title of the second task.
 * @param requiresLast Prerequisites of the third task.
 * @returns A schema-checked roadmap with tasks 2.1 to 2.3.
 * @example
 * chainedRoadmap('Ready integration');
 */
export function chainedRoadmap(middle: string, requiresLast: readonly string[] = ['2.2']): Data {
  return roadmapWithTasks([
    {number: '2.1', title: 'Finished foundation', state: 'done', requires: []},
    {number: '2.2', title: middle, state: 'open', requires: ['2.1']},
    {number: '2.3', title: 'Blocked rollout', state: 'open', requires: [...requiresLast]}
  ]);
}

/**
 * Build one numbered detail for a task fixture.
 * @param number Anchor of the detail.
 * @param state Completion of the detail's own checkbox.
 * @param details Nested details.
 * @returns A detail with no entries or prerequisites.
 * @example
 * roadmapDetail('2.1.9.1', 'done');
 */
export function roadmapDetail(number: string, state: 'open' | 'done', details: Task['details'] = []) {
  return {number, state, details, title: `Detail ${number}`, requires: [], entries: []};
}

/**
 * Turn a fixture into a version 4 export with project-qualified prerequisites.
 * @param data Roadmap without external prerequisites.
 * @param selectors Prerequisites of one task.
 * @returns A schema-checked version 4 roadmap.
 * @example
 * withExternalRequires(roadmapWithTasks([]), () => []);
 */
export function withExternalRequires(
  data: Data,
  selectors: (task: Task) => NonNullable<Task['external_requires']>
): Data {
  const phases = data.phases.map((phase) => ({
    ...phase,
    steps: phase.steps.map((step) => ({
      ...step,
      tasks: step.tasks.map((task) => ({...task, external_requires: selectors(task)}))
    }))
  }));
  return Schema.decodeUnknownSync(ExportSchema)({format_version: 4, phases});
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
  return {
    index: indexRoadmap(data, new Map()),
    selected,
    jump: mock((_anchor: string) => {}),
    expandedSteps: new Map<string, boolean>(),
    toggleStep: mock((_step: Step) => {})
  };
}
