/** @file Match generated Lody branch prefixes only to current roadmap anchors. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import type {Session} from '../src/contracts';
import {createBoardSnapshot, firstSession} from './board-fixtures';
import {ExportSchema, indexRoadmap, links, type Data} from '../src/ui/gist/model';

const numbers = ['2.2.1', '2.2.10', '2.2.1.10'];
const data: Data = Schema.decodeUnknownSync(ExportSchema)({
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
          number: '2.2',
          title: 'Step',
          question: null,
          requires: [],
          entries: [],
          trailing: [],
          tasks: numbers.map((number) => ({
            number,
            title: `Task ${number}`,
            state: 'open',
            requires: [],
            entries: [],
            details: []
          }))
        }
      ]
    }
  ]
});

/** Provide one selected-repository session without anchor tokens in its title. */
function session(branchName: string, title = 'Unnumbered work'): Session {
  return {
    ...firstSession(createBoardSnapshot()),
    sessionId: 'matching-session',
    repoFullName: 'team/project',
    branchName,
    title,
    pullRequests: [],
    archived: false,
    removed: false
  };
}

it.each([
  {branch: '2-2-1-annotate-mdtablefix', expected: '2.2.1'},
  {branch: '2-2-10-ship', expected: '2.2.10'},
  {branch: '2-2-1-10-ship', expected: '2.2.1.10'},
  {branch: '2-2-1-42-ship', expected: '2.2.1'},
  {branch: '2-2-100-ship', expected: null},
  {branch: 'feature-2-2-1-ship', expected: null}
])('links branch $branch to its longest exact current anchor', ({branch, expected}) => {
  const linked = links([session(branch)], '', data);
  expect([...linked.keys()]).toEqual(expected === null ? [] : [expected]);
  const index = indexRoadmap(data, linked);
  for (const task of index.tasks) {
    expect(index.status(task)).toBe(task.number === expected ? 'in flight' : 'ready');
  }
});

it('retains dotted title and PR anchors within the selected repository', () => {
  const titled = session('unrelated', 'Work for 2.2.1');
  const pullRequest = {
    ...session('unrelated'),
    sessionId: 'matching-pr',
    pullRequests: [{url: 'https://example.invalid/team/project/pull/1', title: 'Plan: (2.2.10)', status: 'open'}]
  } satisfies Session;
  const linked = links([titled, pullRequest], '', data);
  expect([...linked.keys()].toSorted()).toEqual(['2.2.1', '2.2.10']);
  const index = indexRoadmap(data, linked);
  expect(index.tasks.map((task) => index.status(task))).toEqual(['in flight', 'in flight', 'ready']);
});
