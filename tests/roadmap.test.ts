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
