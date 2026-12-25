/** @file Check when the template bank may save, and what it shows after a failure. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Draft, type SavedDraft} from '../src/ui/issue-studio/roadmap-draft';
import {emptyBank, scope, task} from './roadmap-draft-support';

const original = globalThis.fetch;
const bank = {
  ...emptyBank,
  templates: {Plan: 'plan body', Shared: 'shared body', Taken: 'taken body'},
  builtins: ['Plan'],
  template: 'Shared'
};
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
interface Exchange {
  source: string;
  signal: AbortSignal | null | undefined;
}
/** Echo each template as its own preview, or refuse one that asks to fail. */
function serve(read: (url: RequestInfo | URL, init?: RequestInit) => Response = () => Response.json(bank)) {
  const previews: Exchange[] = [];
  const respond = mock((url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== 'POST') return Promise.resolve(read(url, init));
    const {source} = JSON.parse(String(init.body));
    previews.push({source, signal: init.signal});
    if (source === 'broken') return Promise.resolve(Response.json({description: 'Bad template.'}, {status: 400}));
    return Promise.resolve(Response.json({...scope, prompt: source, branch: 'ship'}));
  });
  globalThis.fetch = Object.assign(respond, {preconnect: () => null});
  return previews;
}
/** Open one task's draft with the page's remembered edits. */
function mount(drafts = new Map<string, SavedDraft>()) {
  const context = {
    repository: scope.repository,
    workspace: 'ws',
    isDemo: false,
    catalogue: undefined,
    commandParents: []
  };
  return render(<Draft {...{context, task, drafts}} suggestions={[]} path="docs/roadmap.md" />);
}
/** Read the visible prompt. */
function prompt() {
  return screen.queryByLabelText<HTMLTextAreaElement>('Roadmap prompt')?.value;
}
/** Tell whether a button currently refuses clicks. */
function isDisabled(name: string) {
  return screen.getByRole<HTMLButtonElement>('button', {name}).disabled;
}
/** Replace one template field in a single change. */
function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), {target: {value}});
}

it('saves project defaults only for a saved template that renders', async () => {
  serve();
  mount();
  await screen.findByLabelText('Template');
  expect(isDisabled('Save project defaults')).toBe(true);
  await waitFor(() => expect(prompt()).toBe('shared body'));
  expect(isDisabled('Save project defaults')).toBe(false);
  change('Jinja template', 'edited body');
  await waitFor(() => expect(prompt()).toBe('edited body'));
  expect(isDisabled('Save project defaults')).toBe(true);
  change('Jinja template', 'shared body');
  await waitFor(() => expect(prompt()).toBe('shared body'));
  change('Project defaults (YAML)', 'gates: [make test]');
  expect(isDisabled('Save project defaults')).toBe(true);
});

it('saves a changed template only under a free, shared name', async () => {
  serve();
  mount();
  await screen.findByLabelText('Template');
  expect(isDisabled('Update shared template')).toBe(true);
  change('Jinja template', 'edited body');
  expect(isDisabled('Update shared template')).toBe(false);
  for (const name of ['', '  ', 'Taken', 'Plan']) {
    change('Template name', name);
    expect(isDisabled('Save new template')).toBe(true);
  }
  change('Template name', 'Fresh');
  expect(isDisabled('Save new template')).toBe(false);
});

it.each([
  ['Shared', 'Update shared template'],
  ['Fresh', 'Save new template']
])('writes and selects the saved template %s', async (name, action) => {
  const user = userEvent.setup();
  const writes: unknown[] = [];
  serve((url, init) => {
    if (init?.method !== 'PUT') return Response.json(bank);
    const body = JSON.parse(String(init.body));
    writes.push({url, body});
    return Response.json({...bank, revision: '2', templates: {...bank.templates, [body.name]: body.source}});
  });
  mount();
  const selector = await screen.findByLabelText<HTMLSelectElement>('Template');
  await user.click(screen.getByText('Template bank'));
  change('Jinja template', 'edited body');
  change('Template name', name);
  await user.click(screen.getByRole('button', {name: action}));
  await screen.findByText(/Template saved/);
  expect(writes).toEqual([
    {
      url: '/api/v1/roadmap-prompts?repo=team%2Fproject',
      body: {type: 'template', revision: bank.revision, name, source: 'edited body'}
    }
  ]);
  expect(selector.value).toBe(name);
  await user.selectOptions(selector, 'Taken');
  await user.selectOptions(selector, name);
  expect(screen.getByLabelText<HTMLTextAreaElement>('Jinja template').value).toBe('edited body');
});

it('never offers to update a built-in template', async () => {
  serve(() => Response.json({...bank, template: 'Plan'}));
  mount();
  await screen.findByLabelText('Template');
  change('Jinja template', 'edited body');
  expect(isDisabled('Update shared template')).toBe(true);
});

it('explains a refused preview and withholds the outdated prompt', async () => {
  serve();
  mount();
  await waitFor(() => expect(prompt()).toBe('shared body'));
  change('Jinja template', 'broken');
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toBe('Bad template.');
  expect(prompt()).toBeUndefined();
  expect(isDisabled('Save project defaults')).toBe(true);
  change('Jinja template', 'mended');
  await waitFor(() => expect(prompt()).toBe('mended'));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('sends only the last of several quick edits and aborts it when replaced', async () => {
  const previews = serve();
  mount();
  await waitFor(() => expect(previews).toHaveLength(1));
  for (const source of ['one', 'two', 'three']) change('Jinja template', source);
  expect(previews[0]?.signal?.aborted).toBe(true);
  await waitFor(() => expect(prompt()).toBe('three'));
  expect(previews.map(({source}) => source)).toEqual(['shared body', 'three']);
});

it.each([
  ['an outage', () => Response.json({}, {status: 500})],
  ['another workspace', () => Response.json({...bank, workspaceId: 'other'})]
])('keeps an edited prompt available after %s', async (_cause, read) => {
  serve(read);
  const drafts = new Map([[task.anchor, {prompt: {text: 'My edits', branch: 'mine'}, branch: 'mine'}]]);
  mount(drafts);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('Cannot load project templates.');
  expect(prompt()).toBe('My edits');
  expect(screen.getByRole('button', {name: 'Copy prompt'})).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>('Branch').value).toBe('mine');
  await userEvent.setup().type(screen.getByLabelText('Roadmap prompt'), ' and more');
  expect(drafts.get(task.anchor)?.prompt.text).toBe('My edits and more');
  expect(screen.queryByLabelText('Template')).toBeNull();
});

it('offers no empty prompt when the bank fails before any edit', async () => {
  serve(() => Response.json({}, {status: 500}));
  mount();
  await screen.findByRole('alert');
  expect(prompt()).toBeUndefined();
  expect(screen.queryByLabelText('Branch')).toBeNull();
});
