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
