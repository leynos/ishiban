/** @file Keep the default issue prompt's independent controls and literal shell text stable. */
import {expect, it} from 'bun:test';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {
  buildStudioPrompt,
  issueBranch,
  type RecipeOptions,
  type StudioIssueInput
} from '../src/ui/issue-studio/prompt-composer';

const issue: StudioIssueInput = {
  repository: 'leynos/ishiban',
  issueNumber: 42,
  title: "Design O'Neil's cache",
  url: 'https://github.com/leynos/ishiban/issues/42',
  labels: [],
  bodyMarkdown: '# Old heading\n\nKeep **this** table.\n\n| A | B |\n|---|---|\n| x | y |',
  coderabbitPromptMarkdown: null,
  roadmapAnchors: []
};

/** Build one script-default issue brief with optional independent controls. */
function prompt(overrides: Partial<Parameters<typeof buildStudioPrompt>[0]> = {}): string {
  return buildStudioPrompt({
    issues: [issue],
    recipeId: 'codex',
    selectedSkills: ['rust-router', 'hexagonal-architecture'],
    includeCoderabbitPrompt: true,
    includePostInstructions: true,
    includeRoadmapAnchors: false,
    ...overrides
  });
}

it('uses the Issue-to-Codex implementation defaults and safely quotes title text', () => {
  const text = prompt();
  expect(text).toStartWith('Please load the codegraph-mcp, rust-router and hexagonal-architecture skills.');
  expect(text).toContain('Use firecrawl-mcp to fill any gaps in your knowledge about open source tooling.');
  expect(text).toContain("Please implement Design O'Neil's cache (#42).");
  expect(text).toContain(`Rename this branch to \`${issueBranch(issue)}\`, tracking \`origin/${issueBranch(issue)}\``);
  expect(text).toContain(String.raw`lody session rename --title 'Design O'\''Neil'\''s cache (#42)'`);
  expect(text).toContain('Issue: https://github.com/leynos/ishiban/issues/42');
  expect(text).toContain('Closes #42');
  expect(text).toContain('$pr-babysitting merge the PR once it reaches equilibrium.');
  expect(text).not.toContain('# Old heading');
  expect(text).toContain('| x | y |');
});

it('keeps design, ExecPlan, continuation and base PR independent', () => {
  const text = prompt({
    verb: 'design',
    execPlan: true,
    shouldContinue: true,
    branch: 'existing-work',
    basePr: {repository: 'leynos/ishiban', number: 42, title: 'Cache base', headRef: 'feature/cache', state: 'open'}
  });
  expect(text).toContain("Please continue designing Design O'Neil's cache (#42).");
  expect(text).toContain('Resume the existing ExecPlan where available');
  expect(text).toContain('Use $github-stacks to stack this work directly on #42 (head `feature/cache`)');
  expect(text).toContain('Work branch: existing-work');
  expect(text).toContain('Starting ref: feature/cache');
  expect(text).not.toContain('Rename this branch');
  expect(text).not.toContain('Implement the issue requirements');
  expect(text).not.toContain('Following implementation');
});

it('normalizes branch slugs and rejects invalid issue or PR choices', () => {
  expect(issueBranch({...issue, title: 'Crème brûlée'})).toBe('issue-42-creme-brulee');
  expect(issueBranch({...issue, title: '修正'})).toBe('issue-42-issue');
  expect(() => prompt({issues: [{...issue, title: ''}]})).toThrow();
  expect(() =>
    prompt({basePr: {repository: 'other/repo', number: 42, title: 'Other', headRef: 'x', state: 'open'}})
  ).toThrow();
  expect(() =>
    prompt({basePr: {repository: 'leynos/ishiban', number: 42, title: 'Closed', headRef: 'x', state: 'closed'}})
  ).toThrow();
});

it('matches reviewed default and combined-control prompt fixtures', () => {
  const root = path.join(import.meta.dir, 'fixtures');
  // SAFETY: The checked-in fixture is controlled by this test and each case is exercised below.
  const cases = JSON.parse(readFileSync(path.join(root, 'issue-codex-cases.json'), 'utf8')) as Array<{
    name: string;
    options: RecipeOptions;
    expectedFile: string;
  }>;
  for (const item of cases) {
    expect(buildStudioPrompt(item.options)).toBe(readFileSync(path.join(root, item.expectedFile), 'utf8'));
  }
});
