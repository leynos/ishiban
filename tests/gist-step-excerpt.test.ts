/** @file Keep copied step context scoped to its source section. */
import {expect, it} from 'bun:test';
import {stepExcerpt} from '../src/ui/gist/step-excerpt';

const markdown = [
  '# Roadmap',
  '## 2. Delivery',
  'Phase introduction.',
  '',
  '### 2.1. First step',
  'First introduction.',
  '- [x] 2.1.1 Done',
  '  - [ ] Nested detail',
  '### 2.2. Target step',
  'What matters?',
  '- [ ] 2.2.1 Ship',
  '  - Requires 2.1.1',
  '- [x] 2.2.2 Verify',
  '',
  '#### Deferred scope',
  'Retain this note.',
  '```md',
  '### 9.9. Not a step',
  '```other',
  '### 9.8. Still fenced',
  '```',
  '### 2.3. Next step',
  '- [ ] 2.3.1 Later'
].join('\n');

it('copies phase introduction and only the complete selected source step', () => {
  expect(stepExcerpt({markdown, phaseNumber: '2', stepNumber: '2.2'})).toBe(
    [
      '## 2. Delivery',
      'Phase introduction.',
      '',
      '### 2.2. Target step',
      'What matters?',
      '- [ ] 2.2.1 Ship',
      '  - Requires 2.1.1',
      '- [x] 2.2.2 Verify',
      '',
      '#### Deferred scope',
      'Retain this note.',
      '```md',
      '### 9.9. Not a step',
      '```other',
      '### 9.8. Still fenced',
      '```'
    ].join('\n')
  );
});

it('fails closed for a missing step, phase or misleading fenced heading', () => {
  expect(stepExcerpt({markdown, phaseNumber: '2', stepNumber: '2.4'})).toBeNull();
  expect(stepExcerpt({markdown, phaseNumber: '3', stepNumber: '2.2'})).toBeNull();
  expect(stepExcerpt({markdown, phaseNumber: '2', stepNumber: '9.9'})).toBeNull();
  expect(stepExcerpt({markdown, phaseNumber: '2', stepNumber: '9.8'})).toBeNull();
  expect(stepExcerpt({markdown: `${markdown}\n### 2.2. Duplicate`, phaseNumber: '2', stepNumber: '2.2'})).toBeNull();
});

it.each([
  '<!--\n### 2.2. Comment\n-->',
  '<!-- disabled\n~~~\n### 2.2. Example\n-->',
  '- [ ] 2.1.1 Build\n  ### Details\n  ### 2.2. Nested',
  '- [ ] 2.1.1 Build\nlazy continuation\n  ### 2.2. Nested',
  '- [ ] 2.1.1 Build\n\n  ### Details\n  Extra context',
  '1. Notes\n\n   ### 2.2. Nested',
  '~~~\n<!--\n~~~\n<!-- closed -->'
])('preserves non-structural headings and subsequent tasks in %s', (body) => {
  const phase = '## 2. Delivery';
  const first = `### 2.1. Build\n${body}\n- [ ] 2.1.2 Verify`;
  const second = '### 2.2. Ship';
  const source = {markdown: [phase, first, second].join('\n'), phaseNumber: '2'};
  expect(stepExcerpt({...source, stepNumber: '2.1'})).toBe(`${phase}\n\n${first}`);
  expect(stepExcerpt({...source, stepNumber: '2.2'})).toBe(`${phase}\n\n${second}`);
});
