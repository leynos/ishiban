/** @file Verify lody 0.118.1 CLI command building and GAP-004 precedence rules. */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import {buildLodyCreateCommand, shellSingleQuote} from '../src/ui/issue-studio/cli-builder';

describe('shellSingleQuote', () => {
  it('keeps shell metacharacters literal inside single quotes', () => {
    expect(shellSingleQuote('$(rm -rf /) `id` "$HOME"')).toBe('\'$(rm -rf /) `id` "$HOME"\'');
    expect(shellSingleQuote("it's ready")).toBe(String.raw`'it'\''s ready'`);
  });

  it('never leaves an unescaped single quote across arbitrary strings', () => {
    fc.assert(
      fc.property(fc.string(), (raw) => {
        const quoted = shellSingleQuote(raw);
        expect(quoted.startsWith("'")).toBe(true);
        expect(quoted.endsWith("'")).toBe(true);
        const unwrapped = quoted.slice(1, -1).replaceAll(String.raw`'\''`, "'");
        expect(unwrapped).toBe(raw);
      })
    );
  });
});

describe('buildLodyCreateCommand (lody 0.118.1 GAP-004)', () => {
  it('omits --machine, --agent-config, and --model when --agent-role is selected', () => {
    const cmd = buildLodyCreateCommand({
      workspaceSlug: 'leynos',
      repository: 'leynos/ishiban',
      agentRole: 'rust-reviewer',
      machine: 'workstation-01',
      agentConfig: 'codex-default',
      model: 'gpt-5',
      project: {
        projectId: 'p1',
        name: 'ishiban',
        kind: 'local',
        repoFullName: 'leynos/ishiban',
        localPath: '/srv/ishiban'
      },
      useWorktree: true,
      branch: 'issue-104-studio',
      title: 'Implement Studio (#104)',
      prompt: 'Ship it.'
    });
    expect(cmd).toContain("--agent-role 'rust-reviewer'");
    expect(cmd).not.toContain('--machine');
    expect(cmd).not.toContain('--agent-config');
    expect(cmd).not.toContain('--model');
    expect(cmd).toContain("--local-project 'p1'");
    expect(cmd).toContain('--worktree');
    expect(cmd).toContain("--branch 'issue-104-studio'");
    expect(cmd).toContain('--prompt-file -');
  });

  it('never emits --worktree for github-only or missing local projects', () => {
    fc.assert(
      fc.property(
        fc.constantFrom<'github' | 'none'>('github', 'none'),
        fc.boolean(),
        fc.string({minLength: 1, maxLength: 30}),
        (kind, useWorktree, repoTail) => {
          const repo = `leynos/${repoTail.replaceAll(/\s+/g, '-')}`;
          const cmd = buildLodyCreateCommand({
            workspaceSlug: 'leynos',
            repository: repo,
            machine: 'workstation-01',
            agentConfig: 'codex-default',
            project:
              kind === 'github'
                ? {projectId: 'p-gh', name: 'ishiban', kind: 'github', repoFullName: repo, localPath: null}
                : null,
            useWorktree,
            prompt: 'Check GAP-004.'
          });
          expect(cmd).not.toContain('--worktree');
          expect(cmd).not.toContain('--local-project');
          expect(cmd).toContain(`--repo ${shellSingleQuote(repo)}`);
        }
      )
    );
  });

  it('picks a collision-free heredoc delimiter when prompt text mentions ISHIBAN_PROMPT', () => {
    const prompt = 'Line 1\nISHIBAN_PROMPT\nLine 2';
    const cmd = buildLodyCreateCommand({
      workspaceSlug: 'leynos',
      repository: 'leynos/ishiban',
      prompt
    });
    expect(cmd).toContain("<<'ISHIBAN_PROMPT_1'");
    expect(cmd.endsWith('\nISHIBAN_PROMPT_1')).toBe(true);
  });
});

/** Match one shell word: quoted text, an escaped character, or a bare run without separators. */
const SHELL_WORD = String.raw`(?:'[^']*'|\\.|[^\s'\\<])+`;

/** Return the raw words of the command head, stopping before the heredoc operator. */
function commandWords(command: string): string[] {
  const head = new RegExp(`^lody session create((?:\\s+${SHELL_WORD})*)`).exec(command)?.[1] ?? '';
  return [...head.matchAll(new RegExp(SHELL_WORD, 'g'))].map((match) => match[0]);
}

/** List option names in order, skipping quoted values that merely spell an option. */
function commandOptions(command: string): string[] {
  // Every value is quoted, so a title of `--branch` is a value, never a flag.
  const words = commandWords(command);
  const names: string[] = [];
  for (let i = 0; i < words.length; i += words[i] === '--worktree' ? 1 : 2) names.push(words[i] ?? '');
  return names;
}

type ParentedInput = Omit<Parameters<typeof buildLodyCreateCommand>[0], 'workspaceSlug'>;
const nullableText = fc.option(fc.string(), {nil: null});
const arbitraryProject = fc.record({
  projectId: fc.string(),
  name: fc.string(),
  kind: fc.constantFrom('local', 'github'),
  repoFullName: nullableText,
  localPath: nullableText
});
/** Arbitrary parented sessions, including values that spell option names. */
const parentedInput: fc.Arbitrary<ParentedInput> = fc.record({
  parent: fc.string({minLength: 1}),
  repository: fc.string(),
  branch: fc.string(),
  title: fc.string(),
  prompt: fc.string(),
  useWorktree: fc.boolean(),
  project: fc.option(arbitraryProject, {nil: null})
});
const WORK_CONTEXT_FLAGS = ['--repo', '--local-project', '--worktree', '--branch'];
/** Assert that a parented command names no work-context option before its prompt. */
function assertNoWorkContext(input: ParentedInput) {
  const names = commandOptions(buildLodyCreateCommand({workspaceSlug: 'leynos', ...input}));
  for (const flag of WORK_CONTEXT_FLAGS) expect(names).not.toContain(flag);
  expect(names).toContain('--parent');
}
const localProject = {
  projectId: 'p1',
  name: 'ishiban',
  kind: 'local',
  repoFullName: 'leynos/ishiban',
  localPath: '/srv/ishiban'
};

describe('buildLodyCreateCommand with a parent session', () => {
  const contexts = {
    'a GitHub repository': {},
    'a local project and worktree': {project: localProject, useWorktree: true}
  };
  for (const [name, context] of Object.entries(contexts)) {
    it(`omits ${name} and the branch`, () => {
      const cmd = buildLodyCreateCommand({
        workspaceSlug: 'leynos',
        repository: 'leynos/ishiban',
        ...context,
        parent: 'upstream-1',
        branch: 'issue-104-studio',
        title: 'Child task',
        prompt: 'Continue.'
      });
      expect(commandOptions(cmd)).toEqual(['--workspace', '--title', '--parent', '--prompt-file']);
      expect(cmd).toContain("--parent 'upstream-1'");
    });
  }

  it('never emits a work-context flag before the prompt when a parent is set', () => {
    fc.assert(fc.property(parentedInput, assertNoWorkContext));
  });
});

describe('buildLodyCreateCommand without a parent session', () => {
  it('keeps the existing flags, byte for byte', () => {
    const cmd = buildLodyCreateCommand({
      workspaceSlug: 'leynos',
      repository: 'leynos/ishiban',
      branch: 'issue-104-studio',
      title: 'Child task',
      prompt: 'Ship it.'
    });
    expect(cmd).toBe(
      "lody session create --workspace 'leynos' --repo 'leynos/ishiban' --branch 'issue-104-studio' " +
        "--title 'Child task' --prompt-file - <<'ISHIBAN_PROMPT'\nShip it.\nISHIBAN_PROMPT"
    );
  });

  it('keeps a local project and worktree', () => {
    const cmd = buildLodyCreateCommand({
      workspaceSlug: 'leynos',
      repository: 'leynos/ishiban',
      project: localProject,
      useWorktree: true,
      prompt: 'Ship it.'
    });
    expect(commandOptions(cmd)).toEqual(['--workspace', '--local-project', '--worktree', '--prompt-file']);
  });
});
