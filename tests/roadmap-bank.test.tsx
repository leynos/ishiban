/** @file Check project-specific template selection and stored document edits. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {PromptBank} from '../src/ui/issue-studio/prompt-bank';
import {scope, task} from './roadmap-draft-support';

const original = globalThis.fetch;
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
/** Mount a fresh editor for the same source revision. */
function mount() {
  return render(
    <PromptBank
      suggestions={['docs/discovered.md']}
      repository={scope.repository}
      workspace="ws"
      path="docs/roadmap.md"
      branch=""
      task={task}
      locked={false}
    >
      {(controls, preview) => (
        <>
          {controls}
          <output>{preview?.prompt}</output>
        </>
      )}
    </PromptBank>
  );
}
it('previews and remembers a chosen template and project references', async () => {
  const user = userEvent.setup();
  const bank = {
    ...scope,
    template: 'Plan',
    templates: {Plan: 'plan body', Review: 'review body'},
    builtins: ['Plan'],
    revision: '1',
    options: '',
    references: ['docs/a.md']
  };
  const saves: unknown[] = [];
  const read = mock((_url: RequestInfo | URL, init?: RequestInit) => {
    const input = JSON.parse(String(init?.body ?? '{}'));
    if (init?.method === 'POST')
      return Promise.resolve(Response.json({...scope, prompt: input.source, branch: '2-2-1-ship'}));
    if (init?.method === 'PUT') {
      saves.push(input);
      Object.assign(bank, input);
    }
    return Promise.resolve(Response.json(bank));
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  const first = mount();
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe('plan body'));
  await user.selectOptions(screen.getByLabelText('Template'), 'Review');
  await user.click(screen.getByText('Project defaults and documents'));
  await user.type(screen.getByLabelText('Reference documents'), '{Enter}docs/b.md');
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe('review body'));
  await user.click(screen.getByRole('button', {name: 'Save project defaults'}));
  await waitFor(() => expect(saves).toHaveLength(1));
  expect(saves[0]).toMatchObject({template: 'Review', references: ['docs/a.md', 'docs/b.md']});
  first.unmount();
  mount();
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe('review body'));
});

it.each([
  {references: null, inheritDocuments: false},
  {references: [], inheritDocuments: false},
  {references: null, inheritDocuments: true}
])('seeds editable paths while respecting inheritance %o', async (settings) => {
  const user = userEvent.setup();
  const read = mock((_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      const {references} = JSON.parse(String(init.body));
      return Promise.resolve(Response.json({...scope, prompt: JSON.stringify(references), branch: 'ship'}));
    }
    return Promise.resolve(
      Response.json({
        ...scope,
        ...settings,
        template: 'Plan',
        templates: {Plan: 'body'},
        builtins: [],
        revision: '1',
        options: ''
      })
    );
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  mount();
  await user.click(await screen.findByText('Project defaults and documents'));
  const field = screen.getByLabelText<HTMLTextAreaElement>('Reference documents');
  expect(field.value).toBe('docs/discovered.md');
  expect(field.disabled).toBe(settings.inheritDocuments);
  const expected = settings.inheritDocuments ? 'null' : '["docs/discovered.md"]';
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe(expected));
  if (settings.inheritDocuments) await user.click(screen.getByLabelText('Use template documents'));
  await user.clear(field);
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe('[]'));
  expect(field.value).toBe('');
});
