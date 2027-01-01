/** @file Exercise the step composer from a live, fixture-backed roadmap. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {StudioPage} from './studio-page';
import {appResponse, lines} from './roadmap-http-fixture';
import {stepBankResponse} from './roadmap-draft-support';

const original = globalThis.fetch;
const address = globalThis.location.href;
interface PreviewBody {
  step: {number: string; markdown: string; tasks: {number: string; block: string}[]};
}
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
  globalThis.history.replaceState(null, '', address);
});

it('opens the whole-step template from its menu with source tasks in order', async () => {
  globalThis.history.replaceState(null, '', '#org/busy/2.0.2');
  const previews: PreviewBody[] = [];
  globalThis.fetch = Object.assign(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'http://localhost');
      if (url.pathname === '/api/v1/roadmap-prompts') {
        if (init?.method === 'POST') {
          // SAFETY: The fixture captures exactly the body emitted by this browser component.
          const body = JSON.parse(String(init.body)) as PreviewBody;
          previews.push(body);
          return Response.json({
            repository: 'org/busy',
            workspaceId: 'ws',
            prompt: `Step ${body.step.number} preview`,
            branch: '2-0-step'
          });
        }
        return stepBankResponse('org/busy', '{{ step.number }}');
      }
      return appResponse(url, []);
    },
    {preconnect: () => null}
  );
  render(<StudioPage isDemo={false} workspaceSlug="owner" roadmap />);
  fireEvent.click(await screen.findByRole('button', {name: 'Actions for step 2.0'}));
  fireEvent.click(await screen.findByRole('menuitem', {name: 'Prepare step prompt'}));
  expect(await screen.findByRole('heading', {name: 'Step 2.0: Step'})).toBeTruthy();
  await waitFor(() => expect(previews).toHaveLength(1));
  const step = previews[0]?.step;
  expect(step).toBeDefined();
  expect(step?.tasks.map((task) => task.number)).toEqual(['2.0.1', '2.0.2']);
  expect(step?.tasks[1]?.block).toContain('Success: changes ship.');
  expect(step?.markdown).toBe(`${lines.slice(0, 2).join('\n')}\n\n${lines.slice(2).join('\n')}`);
  const editor = await screen.findByRole<HTMLTextAreaElement>('textbox', {name: 'Step prompt'});
  expect(editor.value).toBe('Step 2.0 preview');
});
