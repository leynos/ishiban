/** @file Read Markdown details that decide which tasks and prerequisites are real. */
import {expect, it} from 'bun:test';
import {outline} from '../src/ui/issue-studio/roadmap';

/** Read the only task's prerequisites from the lines under it. */
function requirements(...details: string[]) {
  return outline(['- [ ] 1.1.1 Ship', ...details].join('\n'))[0]?.requires;
}

it.each([
  ['no fence from indented code', ['    ~~~', '']],
  ['no fence from code after a heading', ['## Build', '    ```', '']],
  ['no fence from code in a list item', ['- Notes', '', '      ~~~', '']],
  ['a fence in a list item', ['- Notes', '  ~~~', '  - [ ] 9.9.9 Example', '  ~~~']],
  ['a fence in a nested item', ['- Notes', '  - More', '', '    ~~~', '    - [ ] 9.9.9 Example', '    ~~~']]
])('opens %s', (_place, example) => {
  expect(outline([...example, '- [ ] 1.1.1 Ship'].join('\n')).map((t) => t.anchor)).toEqual(['1.1.1']);
});

it('keeps indented code as source, but not as a prerequisite', () => {
  const code = ['', '      Requires 9.9.9', '      Requires 9.9.8', ''];
  const task = outline(['- [ ] 1.1.1 Ship', ...code, '  - Requires 1.1.0'].join('\n'))[0];
  expect(task?.requires).toEqual(['1.1.0']);
  expect(task?.lines).toContain('      Requires 9.9.9');
});

it('reads a prerequisite that wraps onto a deeply indented line', () => {
  expect(requirements('  - Requires 1.1.0 and', '            1.2.0.')).toEqual(['1.1.0', '1.2.0']);
});

it('finds the prerequisites of a task inside nested bullets', () => {
  const source = ['- Phase', '  - Step', '    - [ ] 1.1.1 Ship', '      - Requires 1.1.0'];
  expect(outline(source.join('\n'))[0]?.requires).toEqual(['1.1.0']);
});

it.each([
  ['a longer delimiter', 'Requires 1.1.0 and ``example `9.9.9` text``.', ['1.1.0']],
  ['single backticks', 'Requires `9.9.9` 1.1.0 and `9.9.8`.', ['1.1.0']],
  ['no closing run', 'Requires 1.1.0 and `` 1.2.0 `.', ['1.1.0', '1.2.0']],
  ['parentheses in a link', 'Requires [1.1.0](https://example.test/a(b)/9.9.9).', ['1.1.0']],
  ['nested parentheses', 'Requires [1.1.0](a(b(c)d)/9.9.9) and 1.2.0.', ['1.1.0', '1.2.0']],
  ['an escaped parenthesis', String.raw`Requires [1.1.0](a\)/9.9.9).`, ['1.1.0']],
  ['an angled link', 'Requires [1.1.0](<a)/9.9.9>).', ['1.1.0']],
  ['an unclosed link', 'Requires [1.1.0](1.2.0', ['1.1.0', '1.2.0']]
])('reads only the visible anchors with %s', (_case, clause, expected) => {
  expect(requirements(`  - ${clause}`)).toEqual(expected);
});

it.each([
  ['a bare clause', ['  Requires 5.'], ['1', '5']],
  ['text before the clause', ['  2. It also requires 5.'], ['1', '2', '5']],
  ['a clause that wraps', ['  Requires 5 and', '  6.'], ['1', '5', '6']],
  ['only a wrapped anchor', ['  3.4.5.'], ['1', '3.4.5']]
])('keeps an inline clause and %s', (_case, details, expected) => {
  const source = ['- [ ] 1.1.1 Ship Requires 1.', ...details].join('\n');
  expect(outline(source)[0]?.requires).toEqual(expected);
});

it.each(['', ' ', '   '])('reads headings behind %j', (indent) => {
  const lines = ['## 1. Foundation', 'Phase notes.', '### 1.1. Baseline', 'Step notes.'];
  const source = [...lines.map((line) => `${indent}${line}`), '- [ ] 1.1.1 Ship'].join('\n');
  const task = outline(source)[0];
  expect(task?.section).toBe('1. Foundation / 1.1. Baseline');
  expect(task?.sections?.map(({heading, intro}) => [heading, intro])).toEqual([
    ['## 1. Foundation', 'Phase notes.'],
    ['### 1.1. Baseline', 'Step notes.']
  ]);
});

it.each([
  ['in indented code', ['Notes.', '', '    ## 9. Example']],
  ['in a list item', ['- Notes', '  ## 9. Example', '']]
])('ignores a heading %s', (_place, example) => {
  const source = ['## 1. Foundation', ...example, '- [ ] 1.1.1 Ship'].join('\n');
  expect(outline(source)[0]?.section).toBe('1. Foundation');
});

it.each(['    ## Notes', '\t## Notes'])('ends a task paragraph at the item heading %j', (heading) => {
  const lines = ['- [ ] 1.1.1 Ship', heading, '      Requires 9.9.9', '  - Requires 1.1.0'];
  const [task] = outline(lines.join('\n'));
  expect(task?.requires).toEqual(['1.1.0']);
  expect(task?.lines).toEqual(lines);
});

it.each([
  ['at the root', ['~~~', '    ~~~', '- [ ] 9.9.9 Example', '~~~'], ['1.1.1']],
  [
    'in an item',
    ['- Notes', '  ~~~', '      ~~~', '  - [ ] 9.9.9 Example', '     ~~~', '  - [ ] 1.1.0 Prep'],
    ['1.1.0', '1.1.1']
  ]
])('measures closing fence indentation %s', (_where, lines, expected) => {
  const tasks = outline([...lines, '- [ ] 1.1.1 Ship'].join('\n'));
  expect(tasks.map((task) => task.anchor)).toEqual(expected);
});

it.each([
  ['an item', ['- Notes', '  ~~~', '  Example text', '']],
  ['a nested item', ['- Notes', '  - More', '    ~~~', '', '    - [ ] 9.9.9 Example']]
])('ends an unclosed fence at the next sibling after %s', (_where, example) => {
  expect(outline([...example, '- [ ] 1.1.1 Ship'].join('\n')).map((task) => task.anchor)).toEqual(['1.1.1']);
});

it('keeps a wrapped checkbox in the paragraph that owns its prerequisite', () => {
  expect(requirements('      - [ ] illustrative text', '        Requires 1.1.0')).toEqual(['1.1.0']);
});

it('retains lazy continuation until a heading or sibling interrupts the paragraph', () => {
  const lines = ['- [ ] 1.1.1 Ship', 'Requires 1.1.0'];
  const tasks = outline([...lines, '## Next', '- [ ] 1.1.2 Build', '- [ ] 1.1.3 Release'].join('\n'));
  expect(tasks[0]?.lines).toEqual(lines);
  expect(tasks[0]?.requires).toEqual(['1.1.0']);
  expect(tasks.map((task) => task.anchor)).toEqual(['1.1.1', '1.1.2', '1.1.3']);
});

it('keeps a lazy continuation of a nested checkbox out of parent prerequisites', () => {
  expect(requirements('  - [ ] nested', 'Requires 9.9.9', '  - Requires 1.1.0')).toEqual(['1.1.0']);
});

it('starts a new section at an indented root heading after a task', () => {
  const first = '- [ ] 1.1.1 Ship';
  const tasks = outline(['## 1. Build', first, ' ## 2. Delivery', '- [ ] 2.1.1 Deploy'].join('\n'));
  expect(tasks[0]?.lines).toEqual([first]);
  expect(tasks[1]?.section).toBe('2. Delivery');
});
