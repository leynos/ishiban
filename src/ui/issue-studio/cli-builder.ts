/** @file Render a copy-only POSIX shell command for Lody 0.118.1. */
interface Command {
  workspaceSlug: string;
  repository: string;
  prompt: string;
  agentRole?: string;
  machine?: string;
  agentConfig?: string;
  model?: string;
  project?: {
    projectId: string;
    name: string;
    kind: string;
    repoFullName: string | null;
    localPath: string | null;
  } | null;
  useWorktree?: boolean;
  branch?: string;
  title?: string;
  parent?: string;
  mcpServers?: readonly string[];
}
/**
 * Quote one literal argument, including embedded apostrophes such as O'Neil.
 * @param value Literal shell argument.
 * @returns Single-quoted shell word.
 */
export function shellSingleQuote(value: string) {
  return `'${value.replaceAll("'", String.raw`'\''`)}'`;
}
/** Append one option with a quoted value, leaving out an empty value. */
function pushFlag(parts: string[], name: string, value: string | undefined) {
  if (value) parts.push(`--${name}`, shellSingleQuote(value));
}
/** Append the repository, project, worktree and branch that a new session starts from. */
function pushWorkContext(parts: string[], input: Command) {
  if (input.project?.kind === 'local') {
    pushFlag(parts, 'local-project', input.project.projectId);
    if (input.useWorktree) parts.push('--worktree');
  } else pushFlag(parts, 'repo', input.repository);
  pushFlag(parts, 'branch', input.branch);
}
/** Choose a heredoc marker absent from the literal prompt lines. */
function promptDelimiter(prompt: string) {
  const lines = new Set(prompt.split(/\r?\n/));
  let delimiter = 'ISHIBAN_PROMPT';
  for (let i = 1; lines.has(delimiter); i++) delimiter = `ISHIBAN_PROMPT_${i}`;
  return delimiter;
}
/**
 * A role overrides machine and model. A local project alone permits a worktree.
 * A parent replaces the work context: Lody rejects `--parent` with `--repo`,
 * `--local-project`, `--worktree` or `--branch`, because the child reuses its
 * parent's repository, project and branch.
 * @param input Session options and prompt.
 * @returns Copyable command with quoted standard input.
 * @example
 * buildLodyCreateCommand({workspaceSlug: 'leynos', repository: 'o/r', parent: 'p1', prompt: 'Go.'});
 * // lody session create --workspace 'leynos' --parent 'p1' --prompt-file - --json <<'ISHIBAN_PROMPT' ...
 */
export function buildLodyCreateCommand(input: Command) {
  const parts = ['lody session create'];
  pushFlag(parts, 'workspace', input.workspaceSlug);
  if (input.agentRole) pushFlag(parts, 'agent-role', input.agentRole);
  else {
    pushFlag(parts, 'machine', input.machine);
    pushFlag(parts, 'agent-config', input.agentConfig);
    pushFlag(parts, 'model', input.model);
  }
  if (!input.parent) pushWorkContext(parts, input);
  pushFlag(parts, 'title', input.title);
  pushFlag(parts, 'parent', input.parent);
  if (input.mcpServers?.length) pushFlag(parts, 'mcp-server-ids', JSON.stringify(input.mcpServers));
  const delimiter = promptDelimiter(input.prompt);
  return `${parts.join(' ')} --prompt-file - --json <<'${delimiter}'\n${input.prompt}\n${delimiter}`;
}
