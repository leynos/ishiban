/** @file Check upstream ranges, version rules and repository matching over generated inputs. */
import {expect, it} from 'bun:test';
import {Option, Schema} from 'effect';
import fc from 'fast-check';
import {resolve} from '../src/ui/gist/external';
import {ExportSchema, FORMAT_VERSIONS, indexRoadmap} from '../src/ui/gist/model';
import {binding} from '../src/ui/gist/revision-rules';
import {roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

const state = fc.constantFrom('open' as const, 'done' as const);
const serial = fc.integer({min: 1, max: 12});
/** Name one generated task. Source order is the array's order, not the numbers'. */
const anchorOf = (number: number) => `2.1.${number}`;
const taskList = fc.uniqueArray(fc.record({number: serial, state}), {
  minLength: 1,
  maxLength: 8,
  selector: (task) => task.number
});

/** Build a schema-checked roadmap from generated tasks. */
function roadmap(tasks: readonly {number: number; state: 'open' | 'done'}[]) {
  return roadmapWithTasks(
    tasks.map((task) => ({number: anchorOf(task.number), title: 'Task', state: task.state, requires: []})),
    '2.1'
  );
}

it('judges exactly the tasks between two endpoints, and nothing when an end is missing or reversed', () => {
  fc.assert(
    fc.property(taskList, serial, serial, (tasks, start, end) => {
      const upstream = indexRoadmap(roadmap(tasks), new Map());
      const fact = resolve({project: 'Tools', start: anchorOf(start), end: anchorOf(end)}, upstream);
      const left = tasks.findIndex((task) => task.number === start);
      const right = tasks.findIndex((task) => task.number === end);
      const isKnown = left !== -1 && right >= left;
      const span = isKnown ? tasks.slice(left, right + 1) : [];
      const open = span.flatMap((task) => (task.state === 'open' ? [anchorOf(task.number)] : []));
      const settled = open.length > 0 ? 'blocked' : 'met';
      expect(fact.state).toBe(isKnown ? settled : 'unverified');
      expect(fact.open.map((task) => task.number)).toEqual(open);
    }),
    {numRuns: 300}
  );
});

it('decodes external_requires only in version 4, which requires it on every task', () => {
  const versions = fc.constantFrom(...FORMAT_VERSIONS);
  const presence = fc.array(fc.boolean(), {minLength: 1, maxLength: 5});
  const base = roadmapWithTasks([{number: '2.1.1', title: 'Task', state: 'open', requires: []}], '2.1');
  const selector = {project: 'Tools', start: '2.1', end: null};
  const [external] = withExternalRequires(base, () => [selector]).phases;
  fc.assert(
    fc.property(versions, presence, (version, hasSelectors) => {
      const phases = hasSelectors.map((has) => (has ? external : base.phases[0]));
      const decoded = Schema.decodeUnknownOption(ExportSchema)({format_version: version, phases});
      const isValid = hasSelectors.every((has) => has === (version === 4));
      expect(Option.isSome(decoded)).toBe(isValid);
    })
  );
});

// A tiny alphabet makes names that differ only in case or separators common.
const name = fc.string({unit: fc.constantFrom('a', 'A', 'b', '-', '_', '.'), minLength: 1, maxLength: 4});
const repository = fc.tuple(fc.constantFrom('team', 'other'), name).map((parts) => parts.join('/'));

/** Reduce a name the way the rule is specified, independently of its implementation. */
const plain = (text: string) =>
  Array.from(text.toLowerCase())
    .filter((letter) => !'-_.'.includes(letter))
    .join('');

it('binds only when exactly one other repository has the project name', () => {
  fc.assert(
    fc.property(name, repository, fc.array(repository, {maxLength: 6}), (project, current, options) => {
      const others = options.filter((option) => option !== current);
      const matches = others.filter((option) => plain(option.split('/')[1] ?? '') === plain(project));
      const bound = binding(project, {repository: current, options, isDemo: false});
      expect(bound).toBe(matches.length === 1 ? (matches[0] ?? '') : '');
    }),
    {numRuns: 300}
  );
});
