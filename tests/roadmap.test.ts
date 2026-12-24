/** @file Exercise the Markdown subset independently of remote access. */
import {expect, it} from 'bun:test';
import fc from 'fast-check';
import {outline} from '../src/ui/issue-studio/roadmap';

it('keeps ordered tasks and details, ignoring fenced examples', () => {
  const tasks = outline(
    [
      '## Build',
      '~~~',
      '- [ ] 9.9.9 Example',
      '~~~',
      '- [x] 1.1.1. Prepare',
      '- [ ] 1.1.2 Ship',
      '  - Requires: 1.1.1',
      '  - Success: released'
    ].join('\r\n')
  );
  expect(tasks.map((t) => [t.anchor, t.done])).toEqual([
    ['1.1.1', true],
    ['1.1.2', false]
  ]);
  expect(tasks[1]?.requires).toEqual(['1.1.1']);
  expect(tasks[1]?.section).toBe('Build');
  expect(tasks[1]?.lines.at(-1)).toContain('released');
});

it('keeps only the selected task, its wrapped title and both numbered introductions', () => {
  const source = [
    '# Roadmap',
    '## 2. Runtime',
    '',
    'Phase notes.',
    '### 2.2. Baseline',
    'Step notes.',
    '- [ ] 2.2.1. Annotate the conventions-only',
    '  baseline.',
    '  - Requires 2.1.3.',
    '    - [ ] 2.2.1.1. Nested check',
    '- [ ] 2.2.2. Sibling'
  ].join('\n');
  const tasks = outline(source);
  expect(tasks).toHaveLength(2);
  expect(tasks[0]?.title).toBe('Annotate the conventions-only baseline.');
  expect(tasks[0]?.sections?.map((s) => s.intro)).toEqual(['Phase notes.', 'Step notes.']);
  expect(tasks[0]?.lines.at(-1)).toContain('Nested check');
  expect(tasks[0]?.requires).toEqual(['2.1.3']);
});

it.each([
  'Requires 2.1.3.',
  'Requires: 2.1.3.',
  'Depends on: 2.1.3',
  'Prerequisites: 2.1.3'
])('ends a wrapped title before "%s"', (clause) => {
  const [task] = outline(`- [ ] 2.2.1. Annotate the\n  baseline.\n  ${clause}`);
  expect(task?.title).toBe('Annotate the baseline.');
});

it.each(['```', '~~~', '~~~~ts'])('ends a wrapped title before the fence "%s"', (fence) => {
  const [task] = outline(`- [ ] 2.2.1. Annotate the\n  baseline.\n  ${fence}\n  code\n  ${fence.slice(0, 4)}`);
  expect(task?.title).toBe('Annotate the baseline.');
});

it('keeps a wrapped title line that starts with struck-out text', () => {
  const [task] = outline('- [ ] 2.2.1. Annotate the\n  ~~old~~ baseline.');
  expect(task?.title).toBe('Annotate the ~~old~~ baseline.');
});

it.each(['Requires 2.1.3.', 'Requires: 2.1.3.'])('records the prerequisite from a bare "%s" line', (clause) => {
  const [task] = outline(`- [ ] 2.2.1. Annotate the\n  baseline.\n  ${clause}`);
  expect(task?.requires).toEqual(['2.1.3']);
});

it('owns inline and wrapped phase prerequisites without inheriting a nested detail', () => {
  const tasks = outline(
    [
      '# 1. Foundation',
      '## 1.1. Baseline',
      '- [ ] 1.1.1 Ship Requires 1 and 1.1.',
      '  - Requires 2.3.4 and',
      '    3.4.5.',
      '  - [ ] 1.1.1.1 Nested detail',
      '    - Requires 9.8.7.'
    ].join('\n')
  );
  expect(tasks).toHaveLength(1);
  expect(tasks[0]?.requires).toEqual(['1', '1.1', '2.3.4', '3.4.5']);
  expect(tasks[0]?.lines.join('\n')).toContain('Requires 9.8.7.');
});

it('deduplicates owned prerequisites and ignores inline and fenced code', () => {
  const tasks = outline(
    [
      '- [ ] 1.1.2 Task',
      '  - Requires 1.1.1, 1.1.1 and `9.9.9`.',
      '  ~~~',
      '  - Requires 8.8.8',
      '  ~~~',
      '  - Requires [1.1.1](https://example.test/7.7.7) and 1.1.1.'
    ].join('\n')
  );
  expect(tasks[0]?.requires).toEqual(['1.1.1']);
});

it('keeps grandchild prerequisites out of the parent after nested indentation returns', () => {
  const tasks = outline(
    [
      '- [ ] 1.1.1 Parent',
      '  - [ ] 1.1.1.1 Child',
      '    - [ ] 1.1.1.1.1 Grandchild',
      '      - Requires 3.1',
      '    - Requires 2.1',
      '  - Requires 1'
    ].join('\n')
  );
  expect(tasks[0]?.requires).toEqual(['1']);
  expect(tasks[0]?.lines.at(-1)).toBe('  - Requires 1');
});

it('preserves generated task order, state and source blocks across the outline', () => {
  const taskStates = fc.array(fc.boolean(), {minLength: 1, maxLength: 24});
  fc.assert(
    fc.property(taskStates, (states) => {
      const source = states.map((done, index) => `- [${done ? 'x' : ' '}] 1.1.${index + 1} Task ${index + 1}`);
      const tasks = outline(['# 1. Goal', '## 1.1. Step', '~~~', '- [ ] 9.9.9 Example', '~~~', ...source].join('\n'));
      expect(tasks.map(({anchor}) => anchor)).toEqual(states.map((_, index) => `1.1.${index + 1}`));
      expect(tasks.map(({done}) => done)).toEqual(states);
      expect(tasks.map(({lines}) => lines[0])).toEqual(source);
    }),
    {numRuns: 40}
  );
});
