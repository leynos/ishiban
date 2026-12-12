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
/** Choose a heredoc marker absent from the literal prompt lines. */
function promptDelimiter(prompt: string) {
  const lines = new Set(prompt.split(/\r?\n/));
  let delimiter = 'ISHIBAN_PROMPT';
  for (let i = 1; lines.has(delimiter); i++) delimiter = `ISHIBAN_PROMPT_${i}`;
  return delimiter;
}
/**
 * A role overrides machine and model. A local project alone permits a worktree.
 * @param input Session options and prompt.
 * @returns Copyable command with quoted standard input.
 */
export function buildLodyCreateCommand(input: Command) {
  const parts = ['lody session create'];
  function flag(name: string, value: string | undefined) {
    if (value) parts.push(`--${name}`, shellSingleQuote(value));
  }
  flag('workspace', input.workspaceSlug);
  if (input.agentRole) flag('agent-role', input.agentRole);
  else {
    flag('machine', input.machine);
    flag('agent-config', input.agentConfig);
    flag('model', input.model);
  }
  if (input.project?.kind === 'local') {
    flag('local-project', input.project.projectId);
    if (input.useWorktree) parts.push('--worktree');
  } else flag('repo', input.repository);
  flag('branch', input.branch);
  flag('title', input.title);
  flag('parent', input.parent);
  if (input.mcpServers?.length) flag('mcp-server-ids', JSON.stringify(input.mcpServers));
  const delimiter = promptDelimiter(input.prompt);
  return `${parts.join(' ')} --prompt-file - <<'${delimiter}'\n${input.prompt}\n${delimiter}`;
}
