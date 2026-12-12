/** @file Exercise the Markdown subset independently of remote access. */
import {expect, it} from 'bun:test';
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
