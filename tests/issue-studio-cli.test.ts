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
