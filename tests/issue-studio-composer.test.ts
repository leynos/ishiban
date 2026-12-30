/** @file Verify Issue-to-Prompt Studio recipes, bundling, and non-destructive skill toggles. */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import {
  buildSkillInstructions,
  buildStudioPrompt,
  estimatePromptMetrics,
  ISSUE_CONTEXT_SKILL_OPTIONS,
  issueBranch,
  promptBranchMismatch,
  STUDIO_RECIPES,
  type StudioIssueInput,
  updatePromptSkillInstructions
} from '../src/ui/issue-studio/prompt-composer';

const optionalSkills = ISSUE_CONTEXT_SKILL_OPTIONS.flatMap((option) => option.values);
const SAMPLE_ISSUE: StudioIssueInput = {
  repository: 'leynos/ishiban',
  issueNumber: 104,
  title: 'Surface `GIST` roadmap (4.2.1)',
  url: 'https://github.com/leynos/ishiban/issues/104',
  labels: ['roadmap', 'enhancement'],
  bodyMarkdown: 'Implement milestone 4.2.1 cleanly.\n\n**💡 User Tips**\nBoilerplate.',
  coderabbitPromptMarkdown: 'Step 1: Add schema.\nStep 2: Add tests.',
  roadmapAnchors: ['4.2.1']
};

describe('prompt composer', () => {
  it('always includes codegraph-mcp in skill instructions', () => {
    expect(buildSkillInstructions([])).toBe('Please load the codegraph-mcp skill.');
    expect(buildSkillInstructions(['rust-router', 'hexagonal-architecture'])).toBe(
      'Please load the codegraph-mcp, rust-router and hexagonal-architecture skills.'
    );
  });

  it('updates only the leading skill sentence without overwriting manual user edits', () => {
    fc.assert(
      fc.property(
        fc.string({minLength: 1, maxLength: 80}).filter((value) => !value.includes('\r')),
        fc.subarray(optionalSkills),
        (customBody, skills) => {
          const initial = `Please load the codegraph-mcp skill.\n\nCustom note: ${customBody}`;
          const updated = updatePromptSkillInstructions(initial, skills);
          expect(updated).toContain(buildSkillInstructions(skills));
          expect(updated.endsWith(`\n\nCustom note: ${customBody}`)).toBe(true);
        }
      )
    );
  });

  it('generates distinct prompts across all five recipes and includes CodeRabbit combined prompts', () => {
    const outputs = STUDIO_RECIPES.map((recipe) =>
      buildStudioPrompt({
        issues: [SAMPLE_ISSUE],
        recipeId: recipe.id,
        selectedSkills: ['typescript-router'],
        includeCoderabbitPrompt: true,
        includePostInstructions: true,
        includeRoadmapAnchors: true
      })
    );
    expect(new Set(outputs).size).toBe(STUDIO_RECIPES.length);
    expect(outputs[0]).toContain('Step 1: Add schema.');
    expect(outputs[0]).not.toContain('User Tips');
    expect(outputs[0]).toContain('issue-104-surface-gist-roadmap-4-2-1');
  });

  it('bundles multiple checked issues into one cohesive prompt', () => {
    const second: StudioIssueInput = {
      ...SAMPLE_ISSUE,
      issueNumber: 105,
      title: 'Add second issue',
      url: 'https://github.com/leynos/ishiban/issues/105',
      coderabbitPromptMarkdown: null
    };
    const prompt = buildStudioPrompt({
      issues: [SAMPLE_ISSUE, second],
      recipeId: 'tdd',
      selectedSkills: ['python-router'],
      includeCoderabbitPrompt: true,
      includePostInstructions: true,
      includeRoadmapAnchors: false
    });
    expect(prompt).toContain('#104');
    expect(prompt).toContain('#105');
    expect(prompt).toContain('Closes #104, Closes #105');
  });

  it.each([
    ['Fix `bug` & Clean / Path!', 'issue-104-fix-bug-clean-path'],
    ['修正', 'issue-104-issue'],
    [`${'x'.repeat(69)} y`, `issue-104-${'x'.repeat(69)}`],
    ['x'.repeat(256), `issue-104-${'x'.repeat(70)}`]
  ])('names a branch for %s', (title, branch) => {
    expect(issueBranch({...SAMPLE_ISSUE, title})).toBe(branch);
  });

  it('estimates positive char and token counts', () => {
    const metrics = estimatePromptMetrics('Hello world from Ishiban Studio.');
    expect(metrics.characters).toBe(32);
    expect(metrics.estimatedTokens).toBeGreaterThan(0);
  });
});

describe('prompt branches', () => {
  it('uses an explicit branch override and reports draft branch mismatches', () => {
    const prompt = buildStudioPrompt({
      issues: [SAMPLE_ISSUE],
      recipeId: 'execplan',
      selectedSkills: [],
      branch: 'custom-branch',
      includeCoderabbitPrompt: false,
      includePostInstructions: false,
      includeRoadmapAnchors: false
    });
    expect(prompt).toContain('Branch: custom-branch');
    expect(promptBranchMismatch(prompt, 'custom-branch')).toBe(false);
    expect(promptBranchMismatch(prompt, 'other-branch')).toBe(true);
    expect(promptBranchMismatch('Manual text without a branch header.', 'other-branch')).toBe(false);
  });

  it('names no branch when a parent session supplies it', () => {
    const prompt = buildStudioPrompt({
      issues: [SAMPLE_ISSUE],
      recipeId: 'execplan',
      selectedSkills: [],
      branch: null,
      includeCoderabbitPrompt: false,
      includePostInstructions: false,
      includeRoadmapAnchors: false
    });
    expect(prompt).toContain('Repository: leynos/ishiban');
    expect(prompt).not.toContain('Branch:');
    expect(promptBranchMismatch(prompt, null)).toBe(false);
    expect(promptBranchMismatch('Branch: own-branch', null)).toBe(true);
  });
});
