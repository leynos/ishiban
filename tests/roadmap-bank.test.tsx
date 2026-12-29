/** @file Check project-specific template selection and stored document edits. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {PromptBank} from '../src/ui/issue-studio/prompt-bank';
import {Document} from '../src/ui/gist/sources';
import {Schema} from 'effect';
import {scope, task} from './roadmap-draft-support';

const original = globalThis.fetch;
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
/** Mount a fresh editor for the same source revision. */
function mount(...args: [] | [readonly string[] | null | undefined]) {
  const suggestions = args.length === 0 ? ['docs/discovered.md'] : args[0];
  return render(
    <PromptBank
      suggestions={suggestions}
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
    documents: {withFiles: 'project', withoutFiles: 'project'},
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

/** Serve one bank whose preview echoes the references that the editor sent. */
function serveBank(settings: {
  references: readonly string[] | null;
  documents: {withFiles: string; withoutFiles: string};
}) {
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
}
/** Find the document list and the choice to inherit the template's documents. */
function documentControls() {
  return {
    field: screen.getByLabelText<HTMLTextAreaElement>('Reference documents'),
    inheritance: screen.getByLabelText<HTMLInputElement>('Use template documents')
  };
}
const inheriting = {withFiles: 'template', withoutFiles: 'template'};
const undecided = {withFiles: 'discovered', withoutFiles: 'template'};
const saidNone = {withFiles: 'discovered', withoutFiles: 'project'};

it.each([
  {references: null, documents: undecided},
  {references: [], documents: saidNone},
  {references: null, documents: inheriting}
])('seeds editable paths while respecting inheritance %o', async (settings) => {
  const user = userEvent.setup();
  serveBank(settings);
  mount();
  await user.click(await screen.findByText('Project defaults and documents'));
  const {field, inheritance} = documentControls();
  const isInheriting = settings.documents.withFiles === 'template';
  expect(field.value).toBe('docs/discovered.md');
  expect(field.disabled).toBe(isInheriting);
  const expected = isInheriting ? 'null' : '["docs/discovered.md"]';
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe(expected));
  if (isInheriting) await user.click(inheritance);
  await user.clear(field);
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe('[]'));
  expect(field.value).toBe('');
});

it.each([
  {suggestions: null, documents: undecided, isInheriting: true, status: true},
  {suggestions: undefined, documents: undecided, isInheriting: true, status: false},
  {suggestions: null, documents: saidNone, isInheriting: false, status: true},
  {suggestions: null, documents: inheriting, isInheriting: true, status: false},
  {suggestions: [], documents: undecided, isInheriting: true, status: false},
  {suggestions: [], documents: saidNone, isInheriting: false, status: false}
])('uses the choice for no files when discovery offers none %o', async ({
  suggestions,
  documents,
  isInheriting,
  status
}) => {
  serveBank({references: documents === saidNone ? [] : null, documents});
  mount(suggestions);
  await userEvent.setup().click(await screen.findByText('Project defaults and documents'));
  const {field, inheritance} = documentControls();
  expect(inheritance.checked).toBe(isInheriting);
  expect(field.disabled).toBe(isInheriting);
  expect(field.value).toBe('');
  expect(!!screen.queryByText(/Document discovery unavailable/)).toBe(status);
  await waitFor(() => expect(document.querySelector('output')?.textContent).toBe(isInheriting ? 'null' : '[]'));
});

it('keeps an unattempted source listing distinct from a failed HEAD listing', () => {
  const frame = {
    repository: scope.repository,
    workspaceId: 'ws',
    path: 'docs/roadmap.md',
    oid: 'commit',
    markdown: '# Roadmap',
    freshness: 'cached'
  };
  const unattempted = Schema.decodeUnknownSync(Document)(frame);
  const failed = Schema.decodeUnknownSync(Document)({...frame, documents: null});
  expect(unattempted.documents).toBeUndefined();
  expect(failed.documents).toBeNull();
});
