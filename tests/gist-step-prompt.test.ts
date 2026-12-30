/** @file Preserve complete step facts when visible task rows are filtered. */
import {expect, it} from 'bun:test';
import {stepPrompt} from '../src/ui/gist/step-prompt';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

const markdown = [
  '## 2. Delivery',
  'Phase introduction.',
  '### 2.2. Release',
  'Question: Why?',
  '- [x] 2.2.1 Check',
  '  - [ ] Detail',
  '- [ ] 2.2.2 Ship',
  '  - Requires 2.2.1',
  '#### Deferred scope',
  'Trailing note.',
  '### 2.3. Later',
  '- [ ] 2.3.1 Excluded'
].join('\n');
const data = roadmapWithTasks(
  [
    {number: '2.2.1', title: 'Check', state: 'done', requires: []},
    {number: '2.2.2', title: 'Ship', state: 'open', requires: ['2.2.1']}
  ],
  '2.2'
);
const phase = data.phases[0]!;
const step = phase.steps[0]!;

it('keeps every task block and trailing source regardless of view filtering', () => {
  const prompt = stepPrompt({phase, step, markdown, path: 'docs/roadmap.md'});
  expect(prompt?.tasks.map((task) => [task.number, task.checked])).toEqual([
    ['2.2.1', true],
    ['2.2.2', false]
  ]);
  expect(prompt?.tasks[0]?.block).toContain('  - [ ] Detail');
  expect(prompt?.tasks[1]?.block).toContain('Requires 2.2.1');
  expect(prompt?.markdown).toContain('Trailing note.');
  expect(prompt?.markdown).not.toContain('2.3.1 Excluded');
});

it('accepts an empty step and refuses a mismatched source task', () => {
  const emptySource = '## 2. Delivery\n### 2.2. Empty step';
  expect(
    stepPrompt({phase, step: {...step, tasks: []}, markdown: emptySource, path: 'docs/roadmap.md'})?.tasks
  ).toEqual([]);
  expect(
    stepPrompt({phase, step: {...step, tasks: [step.tasks[1]!, step.tasks[0]!]}, markdown, path: 'docs/roadmap.md'})
  ).toBeNull();
});
