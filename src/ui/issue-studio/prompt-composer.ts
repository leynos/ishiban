/** @file Compile editable issue recipes independently of browser state. */
export interface StudioIssueInput {
  repository: string;
  issueNumber: number;
  title: string;
  url: string;
  labels: readonly string[];
  bodyMarkdown: string;
  promptMarkdown?: string | undefined;
  coderabbitPromptMarkdown: string | null;
  roadmapAnchors: readonly string[];
}
export const ISSUE_CONTEXT_SKILL_OPTIONS = [
  {label: 'python', values: ['python-router']},
  {label: 'rust', values: ['rust-router']},
  {label: 'hexagonal', values: ['hexagonal-architecture']},
  {label: 'ansible', values: ['ansible-testing']},
  {label: 'ODW', values: ['odw-authoring', 'odw-testing']},
  {label: 'TypeScript', values: ['typescript-router']},
  {label: 'OpenTofu', values: ['opentofu-router']}
];
export const STUDIO_RECIPES = [
  {
    id: 'execplan',
    name: 'ExecPlan + Implement',
    task: 'Write an ExecPlan with observable milestones. Follow it through implementation and record validation evidence.'
  },
  {
    id: 'tdd',
    name: 'TDD Bug Fix',
    task: 'Reproduce the failure with a failing regression test. Make the smallest fix, then refactor with the tests green.'
  },
  {
    id: 'stacked',
    name: 'Stacked PR',
    task: 'Order the changes by dependency. Prepare a focused pull request for each step, based on its predecessor.'
  },
  {
    id: 'spike',
    name: 'Design Spike',
    task: 'Investigate the requirements, compare feasible designs and report risks, evidence and a recommendation. Leave production code unchanged.'
  },
  {
    id: 'codex',
    name: 'Codex / Issue-to-Prompt',
    task: 'Implement the issue requirements in this checkout. Follow AGENTS.md and verify the acceptance criteria.'
  }
];
/**
 * Convert a title such as “Fix UI” to a branch suffix such as fix-ui.
 * @param title Issue title.
 * @returns Branch-safe title suffix.
 */
export function slugifyIssueTitle(title: string) {
  return (
    title
      .toLowerCase()
      .replaceAll(/[^a-z0-9]+/g, '-')
      .slice(0, 70)
      .replaceAll(/^-|-$/g, '') || 'task'
  );
}
/**
 * Name the work branch, for example issue-42-fix-ui.
 * @param issue Primary issue.
 * @returns Suggested branch name.
 */
export function issueBranch(issue: StudioIssueInput) {
  return `issue-${issue.issueNumber}-${slugifyIssueTitle(issue.title)}`;
}
/**
 * Include codegraph even when all optional skills are off.
 * @param skills Enabled skill names.
 * @returns Opening skill sentence.
 */
export function buildSkillInstructions(skills: readonly string[]) {
  const names = [...new Set(['codegraph-mcp', ...skills])];
  return `Please load the ${new Intl.ListFormat('en-GB').format(names)} ${names.length === 1 ? 'skill' : 'skills'}.`;
}
/**
 * Replace only the generated prefix, preserving even a hand-edited first paragraph.
 * @param prompt Editable operator text.
 * @param skills Enabled skill names.
 * @returns Edited prefix and untouched remainder.
 */
export function updatePromptSkillInstructions(prompt: string, skills: readonly string[]) {
  const sentence = buildSkillInstructions(skills);
  const prefix = /^Please load the codegraph-mcp[\w, -]* skills?\./;
  return prefix.test(prompt) ? prompt.replace(prefix, () => sentence) : `${sentence}\n\n${prompt}`;
}
interface RecipeOptions {
  issues: readonly StudioIssueInput[];
  recipeId: string;
  selectedSkills: readonly string[];
  branch?: string;
  includeCoderabbitPrompt: boolean;
  includePostInstructions: boolean;
  includeRoadmapAnchors: boolean;
}
/**
 * Report whether a draft's generated `Branch:` line differs from the command branch.
 * @param prompt Editable operator text.
 * @param branch Command branch selected in the dispatch builder.
 * @returns True when the draft contains a `Branch:` instruction that does not match.
 */
export function promptBranchMismatch(prompt: string, branch: string) {
  const match = /^Branch:[ \t]*(.*)$/m.exec(prompt);
  const expected = branch.trim();
  if (!match || !expected) return false;
  return match[1]?.trim() !== expected;
}
/** Prefer server-side Markdown cleanup. Offline examples can supply a plan separately. */
function withPlan(issue: StudioIssueInput) {
  if (issue.promptMarkdown !== undefined) return issue.promptMarkdown;
  if (!issue.coderabbitPromptMarkdown) return issue.bodyMarkdown;
  const brief = issue.bodyMarkdown.split(/^\*\*💡 User Tips\*\*/m)[0]?.trim();
  return `${brief}\n\n### Detailed process\n\n${issue.coderabbitPromptMarkdown}`;
}
/** Format the optional evidence for one issue, including roadmap anchors when selected. */
function issueSections(issue: StudioIssueInput, options: RecipeOptions) {
  const body = options.includeCoderabbitPrompt ? withPlan(issue) : issue.bodyMarkdown;
  const sections = [`## #${issue.issueNumber} ${issue.title}\n${issue.url}\n\n${body}`];
  if (options.includeRoadmapAnchors && issue.roadmapAnchors.length > 0)
    sections.push(`Roadmap: ${issue.roadmapAnchors.join(', ')}`);
  return sections;
}
/**
 * Compile a single task or a same-repository bundle with one closing reference per issue.
 * @param options Issue bundle and recipe switches.
 * @returns Markdown for the selected issues.
 */
export function buildStudioPrompt(options: RecipeOptions) {
  const {issues, recipeId, selectedSkills} = options;
  const first = issues[0];
  const recipe = STUDIO_RECIPES.find((item) => item.id === recipeId);
  if (!first || !recipe) return '';
  const branch = options.branch?.trim() || issueBranch(first);
  const sections = [
    buildSkillInstructions(selectedSkills),
    recipe.task,
    `Repository: ${first.repository}\nBranch: ${branch}`
  ];
  for (const issue of issues) sections.push(...issueSections(issue, options));
  if (options.includePostInstructions && recipeId !== 'spike')
    sections.push(
      'Update relevant documentation, run repository checks and report the results. Include these references in the PR description:\n' +
        issues.map((issue) => `Closes #${issue.issueNumber}`).join(', ')
    );
  return sections.join('\n\n');
}
/**
 * Estimate roughly one token per four characters for preview only.
 * @param prompt Editable operator text.
 * @returns Character count and approximate tokens.
 */
export function estimatePromptMetrics(prompt: string) {
  return {characters: prompt.length, estimatedTokens: Math.ceil(prompt.length / 4)};
}
