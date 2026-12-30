/** @file Verify the base head, work branch and editable draft stay distinct. */
import {expect, it} from 'bun:test';
import {render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {useComposerMemory} from '../src/ui/issue-studio/composer-memory';
import {IssueComposer} from '../src/ui/issue-studio/issue-composer';
import type {BasePullRequest} from '../src/ui/issue-studio/prompt-composer';
import {demoIssues} from '../src/ui/issue-studio/issue-studio-demo';
import {resetStudioAfterEach} from './issue-studio-support';

resetStudioAfterEach();

const base: BasePullRequest & {isDraft: boolean} = {
  repository: 'paper/observatory',
  number: 37,
  title: 'Cache groundwork',
  headRef: 'feature/cache',
  state: 'open',
  isDraft: true
};

/** Keep the memory instance across re-renders while evidence changes. */
function Composer({current = true, prs = [base]}: {current?: boolean; prs?: (typeof base)[]}) {
  const memory = useComposerMemory(true);
  return (
    <IssueComposer
      issues={demoIssues.slice(0, 1)}
      workspace="ws-1"
      catalogue={undefined}
      parents={[]}
      scope="ws-1"
      memory={memory}
      openPrs={prs}
      arePrsCurrent={current}
      arePrsTruncated={false}
      refreshPrs={() => null}
    />
  );
}

/** Read the copyable command without depending on its surrounding controls. */
function command() {
  const code = document.querySelector('section pre');
  return code?.textContent ?? '';
}

it('starts Lody from the selected PR head while naming a distinct work branch', async () => {
  const user = userEvent.setup();
  render(<Composer />);
  await user.selectOptions(screen.getByLabelText('Base PR'), '37');
  const prompt = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt').value;
  expect(prompt).toContain('Work branch: issue-42-keep-the-inspector-open-during-refresh');
  expect(prompt).toContain('Starting ref: feature/cache');
  expect(prompt).toContain('Use $github-stacks to stack this work directly on #37');
  const preview = command();
  expect(preview).toContain("--branch 'feature/cache'");
  expect(preview).not.toContain("--branch 'issue-42-keep-the-inspector-open-during-refresh'");
  expect(screen.getByRole('option', {name: /#37 Cache groundwork/}).textContent).toContain('draft');
});

it('preserves a manual note and scroll while changing independent controls', async () => {
  const user = userEvent.setup();
  render(<Composer />);
  const editor = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt');
  await user.type(editor, ' Personal note.');
  editor.scrollTop = 40;
  await user.selectOptions(screen.getByLabelText('Verb'), 'design');
  await user.click(screen.getByLabelText('ExecPlan'));
  await user.click(screen.getByLabelText('Continue'));
  await user.selectOptions(screen.getByLabelText('Base PR'), '37');
  expect(editor.value).toContain('Please continue designing');
  expect(editor.value).toContain('Resume the existing ExecPlan');
  expect(editor.value).toContain('Starting ref: feature/cache');
  expect(editor.value).not.toContain('Work branch: issue-42');
  expect(editor.value).toContain('Personal note.');
  expect(editor.value).not.toContain('Rename this branch');
  expect(editor.value).not.toContain('Following implementation');
  expect(editor.scrollTop).toBe(40);
});

it('keeps a continuation prompt copyable while a command awaits its starting ref', async () => {
  const user = userEvent.setup();
  render(<Composer />);
  await user.click(screen.getByLabelText('Continue'));
  const prompt = screen.getByLabelText<HTMLTextAreaElement>('Composed prompt').value;
  expect(prompt).toContain('Please continue implementing');
  expect(prompt).not.toContain('Rename this branch');
  expect(prompt).not.toContain('Work branch:');
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Copy prompt'}).disabled).toBe(false);
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Copy CLI command'}).disabled).toBe(true);
  expect(command()).not.toContain('--branch');
});

it('rejects a base that disappears from current evidence without substituting main', async () => {
  const user = userEvent.setup();
  const view = render(<Composer />);
  await user.selectOptions(screen.getByLabelText('Base PR'), '37');
  view.rerender(<Composer prs={[]} />);
  expect(screen.getByRole('alert').textContent).toContain('no longer verified open');
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Copy prompt'}).disabled).toBe(true);
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Copy CLI command'}).disabled).toBe(true);
  expect(command()).not.toContain("--branch 'main'");
});

it('blocks an edited draft that omits a newly selected base', async () => {
  const user = userEvent.setup();
  render(<Composer />);
  await user.clear(screen.getByLabelText('Composed prompt'));
  await user.type(screen.getByLabelText('Composed prompt'), 'My own prompt.');
  await user.selectOptions(screen.getByLabelText('Base PR'), '37');
  expect(screen.getByText(/Manual draft does not name the selected base/)).toBeTruthy();
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Copy prompt'}).disabled).toBe(true);
});
