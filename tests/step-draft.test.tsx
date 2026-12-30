/** @file Keep full-step prompt edits independent of task and project drafts. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {StepDraft} from '../src/ui/issue-studio/step-draft';
import type {SavedDraft} from '../src/ui/issue-studio/roadmap-draft';
import type {StepPrompt} from '../src/ui/gist/step-prompt';
import {stepBankResponse} from './roadmap-draft-support';

const original = globalThis.fetch;
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});

const step: StepPrompt = {
  number: '2.2',
  title: 'Release',
  question: 'Why?',
  phaseNumber: '2',
  phaseTitle: 'Delivery',
  markdown: '## 2. Delivery\n### 2.2. Release',
  path: 'docs/roadmap.md',
  tasks: []
};

/** Serve one template bank and echo the selected step in preview responses. */
function bank() {
  globalThis.fetch = Object.assign(
    async (_url: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === 'POST') {
        const input = JSON.parse(String(init.body));
        return Response.json({
          repository: 'team/project',
          workspaceId: 'ws',
          prompt: `${input.step.number}: ${input.source}`,
          branch: '2-2-release'
        });
      }
      return stepBankResponse('team/project', 'Step source');
    },
    {preconnect: () => null}
  );
}

it('edits, restores and resets the step prompt without changing task drafts', async () => {
  bank();
  const drafts = new Map<string, SavedDraft>([['2.2.1', {prompt: {text: 'Task draft', branch: 'task'}, branch: null}]]);
  const user = userEvent.setup();
  const props = {repository: 'team/project', workspace: 'ws', step, drafts, suggestions: []};
  const view = render(<StepDraft {...props} />);
  const editor = await screen.findByRole<HTMLTextAreaElement>('textbox', {name: 'Step prompt'});
  await waitFor(() => expect(editor.value).toBe('2.2: Step source'));
  await user.clear(editor);
  await user.type(editor, 'Edited step');
  expect(drafts.get('step:2.2')?.prompt?.text).toBe('Edited step');
  expect(drafts.get('2.2.1')?.prompt?.text).toBe('Task draft');
  view.unmount();
  render(<StepDraft {...props} />);
  const restored = await screen.findByRole<HTMLTextAreaElement>('textbox', {name: 'Step prompt'});
  expect(restored.value).toBe('Edited step');
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  expect(drafts.has('step:2.2')).toBe(false);
  await waitFor(() =>
    expect(screen.getByRole<HTMLTextAreaElement>('textbox', {name: 'Step prompt'}).value).toBe('2.2: Step source')
  );
  await user.click(screen.getByRole('button', {name: 'Copy step prompt'}));
  expect(await navigator.clipboard.readText()).toBe('2.2: Step source');
});
