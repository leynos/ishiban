/** @file Compile editable issue recipes independently of browser state. */
import {shellSingleQuote} from './cli-builder';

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
/** A verified open pull request offered as a prerequisite for new work. */
export interface BasePullRequest {
  repository: string;
  number: number;
  title: string;
  headRef: string;
  state: 'open' | 'closed';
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
 * Name the work branch, for example issue-42-fix-ui for “Fix UI”.
 * @param issue Primary issue.
 * @returns Suggested branch name.
 */
export function issueBranch(issue: StudioIssueInput) {
  const slug = issue.title
    .normalize('NFKD')
    .replaceAll(/[\u0300-\u036F]/gu, '')
    .toLowerCase()
    .trim()
    .replaceAll(/[^a-z0-9]+/gu, '-')
    .replaceAll(/^-+|-+$/gu, '')
    .slice(0, 70)
    .replace(/-$/u, '');
  return `issue-${issue.issueNumber}-${slug || 'issue'}`;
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
export interface RecipeOptions {
  issues: readonly StudioIssueInput[];
  recipeId: string;
  selectedSkills: readonly string[];
  /** Null when a parent session supplies the branch, so the prompt must not name one. */
  branch?: string | null;
  hasExplicitBranch?: boolean;
  includeCoderabbitPrompt: boolean;
  includePostInstructions: boolean;
  includeRoadmapAnchors: boolean;
  verb?: 'design' | 'implement';
  execPlan?: boolean;
  shouldContinue?: boolean;
  basePr?: BasePullRequest | null;
}
/**
 * Report whether a draft's generated `Branch:` line differs from the session's branch.
 * @param prompt Editable operator text.
 * @param branch Command branch selected in the dispatch builder, or null when a parent supplies it.
 * @returns True when the draft contains a `Branch:` instruction that does not match.
 */
export function promptBranchMismatch(prompt: string, branch: string | null) {
  const match = /^(?:Work branch|Branch):[ \t]*(.*)$/m.exec(prompt);
  if (!match) return false;
  const expected = branch?.trim() ?? '';
  return match[1]?.trim() !== expected;
}
/** Keep only branch names that remain literal in both Markdown and commands. */
function validBranch(value: string): boolean {
  return /^[a-zA-Z0-9_./-]+$/u.test(value) && !value.includes('..') && !value.includes('//') && !value.startsWith('-');
}

/** Remove only a repeated first heading; leave Markdown and fenced text intact. */
function briefOf(issue: StudioIssueInput, options: RecipeOptions): string {
  const body = options.includeCoderabbitPrompt ? withPlan(issue) : issue.bodyMarkdown;
  return body.replace(/^#+ [^\n]+\n(?:\n)?/u, '').trim();
}

/** Validate branch and prerequisite facts before they enter copyable instructions. */
function validateCodexIssues(options: RecipeOptions, issue: StudioIssueInput): void {
  if (!Number.isInteger(issue.issueNumber) || issue.issueNumber < 1) {
    throw new Error('A saved issue number and title are required.');
  }
  if (!issue.title.trim()) {
    throw new Error('A saved issue number and title are required.');
  }
  if (options.issues.some((item) => item.repository !== issue.repository)) {
    throw new Error('All bundled issues must belong to one repository.');
  }
}

/** Resolve the selected work branch separately from its prerequisite. */
function selectedWorkBranch(options: RecipeOptions, issue: StudioIssueInput): string | null {
  const hasExplicitBranch = options.hasExplicitBranch ?? options.branch !== undefined;
  if (options.shouldContinue && !hasExplicitBranch) return null;
  let branch = options.branch;
  if (branch === undefined) branch = issueBranch(issue);
  if (branch !== null) branch = branch.trim();
  if (branch && !validBranch(branch)) throw new Error('Work branch is invalid.');
  return branch;
}

/** Reject a closed, foreign or self-targeted prerequisite. */
function validateBase(options: RecipeOptions, issue: StudioIssueInput, branch: string | null): void {
  const base = options.basePr;
  if (base && !validBasePr(base, issue.repository)) {
    throw new Error('Base PR must be an open pull request in the selected repository with a valid head branch.');
  }
  if (!base) return;
  validateBaseWorkContext(base, options, branch);
}

/** A prerequisite never supplies a new work branch or a Lody parent. */
function validateBaseWorkContext(base: BasePullRequest, options: RecipeOptions, branch: string | null) {
  if (options.branch === null) throw new Error('Base PR conflicts with a parent session that owns the branch.');
  if (branch === base.headRef && !options.shouldContinue) {
    throw new Error('The new work branch must differ from the base PR head.');
  }
}

/** Accept one exact open PR in the selected repository. */
function validBasePr(base: BasePullRequest, repository: string): boolean {
  return (
    base.repository === repository &&
    base.state === 'open' &&
    Number.isInteger(base.number) &&
    base.number > 0 &&
    validBranch(base.headRef)
  );
}

/** Choose the requested action without coupling design to implementation. */
function codexAction(verb: 'design' | 'implement', isContinuing: boolean): string {
  if (verb === 'design') return isContinuing ? 'continue designing' : 'design';
  return isContinuing ? 'continue implementing' : 'implement';
}

/** Keep continuation independent of the ExecPlan switch. */
function codexPlan(options: RecipeOptions): string[] {
  if (!options.execPlan) return [];
  return [
    options.shouldContinue
      ? 'Resume the existing ExecPlan where available; otherwise write one with observable milestones and validation evidence.'
      : 'Write an ExecPlan with observable milestones and validation evidence for the chosen work.'
  ];
}

/** Name both the work branch and the distinct prerequisite starting ref. */
function codexWorkContext(options: RecipeOptions, issue: StudioIssueInput, branch: string | null): string[] {
  const base = options.basePr;
  const context = `Repository: ${issue.repository}${branch ? `\nWork branch: ${branch}` : ''}${base ? `\nStarting ref: ${base.headRef}` : ''}`;
  const sections = [context];
  if (!options.shouldContinue && branch)
    sections.push(`Rename this branch to \`${branch}\`, tracking \`origin/${branch}\`.`);
  if (base)
    sections.push(
      `Use $github-stacks to stack this work directly on #${base.number} (head \`${base.headRef}\`). Target \`${base.headRef}\` with the dependent PR and preserve the existing stack.`
    );
  if (options.shouldContinue) sections.push('Reuse the existing work branch, work and any existing PR.');
  return sections;
}

/** Keep each issue source and identity together after removing one repeated heading. */
function codexIssues(options: RecipeOptions): string[] {
  return options.issues.flatMap((item) => {
    const sections = options.issues.length > 1 ? [`## #${item.issueNumber} ${item.title}`] : [];
    sections.push(briefOf(item, options));
    if (options.includeRoadmapAnchors && item.roadmapAnchors.length > 0)
      sections.push(`Roadmap: ${item.roadmapAnchors.join(', ')}`);
    return [sections.filter(Boolean).join('\n\n'), `Issue: ${item.url}`];
  });
}

/** Name the primary issue in the title and close every issue in the bundle. */
function prReferences(primary: number, issues: readonly StudioIssueInput[]): string {
  const closing = issues.map((item) => `Closes #${item.issueNumber}`).join(', ');
  return `Include (#${primary}) in the PR title and ${closing} in the summary. End the description with a ## References section linking the Lody session from \`echo \${LODY_SESSION_ID}\`.`;
}

/** Preserve script delivery defaults only for implementation work. */
function codexDelivery(options: RecipeOptions, primary: number): string {
  if (options.verb === 'design') {
    return 'Deliver the design and its validation evidence without implementing the proposed changes.';
  }
  if (!options.includePostInstructions) return '';
  return [
    'Following implementation, please push and create a draft PR.',
    prReferences(primary, options.issues),
    'Run all applicable deterministic quality and correctness gates before each `coderabbit review --agent` milestone review. Clear its concerns before proceeding. On a review rate limit, foreground `vsleep` for `$(shuf -i 45-90 -n 1)` minutes, respecting any longer service minimum. There is no wall-clock deadline; the wakeup tool is unavailable.',
    'Commit changes frequently so the work history is reviewable.',
    '$pr-babysitting merge the PR once it reaches equilibrium. Do not end your turn until the PR is merged or you have reached an intractable impasse.'
  ].join('\n\n');
}

/** Compose the script-default request while keeping plan, continuation and base independent. */
function buildCodexPrompt(options: RecipeOptions, issue: StudioIssueInput): string {
  validateCodexIssues(options, issue);
  const branch = selectedWorkBranch(options, issue);
  validateBase(options, issue, branch);
  const title = `${issue.title.replaceAll('`', '').replaceAll(/\s+/gu, ' ').trim()} (#${issue.issueNumber})`;
  const preamble = [
    buildSkillInstructions(options.selectedSkills),
    'Use firecrawl-mcp to fill any gaps in your knowledge about open source tooling.',
    `Please ${codexAction(options.verb ?? 'implement', options.shouldContinue === true)} ${title}.`,
    ...codexPlan(options),
    ...codexWorkContext(options, issue, branch),
    `Use \`lody session rename --title ${shellSingleQuote(title)}\` to set the Lody session title.`,
    `Run \`echo \${LODY_SESSION_ID}\` and add a link to the Lody session (\`https://lody.ai/leynos/sessions/\${LODY_SESSION_ID}\`) in a comment on the issue.`
  ];
  const delivery = codexDelivery(options, issue.issueNumber);
  return [preamble.join('\n\n'), ...codexIssues(options), delivery].filter(Boolean).join('\n\n---\n\n');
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
/** Only an untouched branch field inherits the suggestion. */
function workContext(repository: string, branch: string | null | undefined, suggestion: string) {
  const selected = branch === undefined ? suggestion : branch?.trim();
  return selected ? `Repository: ${repository}\nBranch: ${selected}` : `Repository: ${repository}`;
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
  if (recipeId === 'codex') return buildCodexPrompt(options, first);
  const sections = [
    buildSkillInstructions(selectedSkills),
    recipe.task,
    workContext(first.repository, options.branch, issueBranch(first))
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
