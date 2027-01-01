/** @file Guard local prompt drafts while the Markdown roadmap fallback is selected. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {useState} from 'react';
import type {PageState} from '../src/ui/gist/workspace';
import {Roadmap} from '../src/ui/issue-studio/roadmap-page';
import tables from './fixtures/mapsplice-export-v3.json';
import {roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

const originalFetch = globalThis.fetch;
const structuredSource = [
  '# 1. Prerequisite phase',
  '## 2. Delivery phase',
  '### 2.1 Step',
  '- [ ] 2.1.1 Target',
  '  - Requires 1.1.1.',
  '  - [ ] 2.1.1.1 Nested detail',
  '    - Requires 3.2.1.'
].join('\n');
const markdown = new Map([
  ['team/a', '- [ ] 1.1.1 First task\n- [ ] 1.1.2 Second task'],
  ['team/b', '- [ ] 1.1.1 Other repository task'],
  ['team/duplicate', '- [ ] 1.1.1 First duplicate\n- [ ] 1.1.1 Second duplicate'],
  ['team/mixed', '## Build\n- [x] 1.1.1 Prepare\n- [ ] 1.1.2 Ship\n## Launch\n- [ ] 2.1.1 Announce'],
  ['team/empty', 'No numbered tasks in this roadmap.'],
  ['team/tables', '- [ ] 1.1.1 Decode the table field.'],
  ['team/structured', structuredSource]
]);
let sourceOid = 'a1';
let workspaceId = 'ws';
let exportVersion = 3;
const previewBlocks: string[] = [];

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
  sourceOid = 'a1';
  workspaceId = 'ws';
  exportVersion = 3;
  previewBlocks.length = 0;
});

/** Use a canonical phase prerequisite that intentionally disagrees with source text. */
function structuredExport() {
  const data = roadmapWithTasks([{number: '2.1.1', title: 'Target', state: 'open', requires: ['1']}], '2.1');
  return {
    ...data,
    format_version: exportVersion,
    phases: [
      {number: '1', title: 'Prerequisite phase', requires: [], entries: [], trailing: [], steps: []},
      ...data.phases
    ]
  };
}

/** Attach one upstream prerequisite to the structured production page. */
function upstreamExport() {
  return withExternalRequires(
    roadmapWithTasks([{number: '2.1.1', title: 'Target', state: 'open', requires: []}], '2.1'),
    (task) => (task.number === '2.1.1' ? [{project: 'OrthoConfig', start: '1.1.1', end: '1.1.1'}] : [])
  );
}

/** Supply the source blob but no compatible Mapsplice export. */
function sourceFrame(repository: string): Response {
  const frame = {
    repository,
    workspaceId,
    path: 'docs/roadmap.md',
    oid: repository === 'team/a' ? sourceOid : `${repository}-1`,
    markdown: markdown.get(repository) ?? '',
    documents: [`docs/${repository.split('/')[1]}.json`],
    freshness: 'cached'
  };
  if (repository === 'team/tables') return Response.json({...frame, export: tables});
  if (repository === 'team/structured') return Response.json({...frame, export: structuredExport()});
  if (repository === 'team/weaver') return Response.json({...frame, export: upstreamExport()});
  if (repository === 'team/ortho-config')
    return Response.json({
      workspaceId,
      repository,
      revision: 'main',
      refName: 'main',
      commitOid: 'b'.repeat(40),
      path: 'docs/roadmap.md',
      export: roadmapWithTasks([{number: '1.1.1', title: 'Upstream task', state: 'open', requires: []}], '1.1')
    });
  return Response.json(frame);
}

/** Supply one project template so each selected task can render a preview. */
function bankFrame(repository: string): Response {
  return Response.json({
    workspaceId,
    repository,
    revision: '1',
    templates: {Implement: 'Template'},
    builtins: ['Implement'],
    template: 'Implement',
    options: '',
    documents: {withFiles: 'discovered', withoutFiles: 'project'},
    references: []
  });
}

/** Return a distinct prompt for each task without storing any changes. */
function previewFrame(repository: string, body: string): Response {
  const input = JSON.parse(body);
  expect(input.references).toEqual([`docs/${repository.split('/')[1]}.json`]);
  previewBlocks.push(String(input.task.block));
  const branch = input.branch || 'suggested';
  const prompt = `Generated ${input.task.text} on ${branch}`;
  return Response.json({workspaceId, repository, prompt, branch});
}

/** Route source and prompt-bank reads through one deterministic fixture. */
function installFallbackFetch() {
  const read = mock(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    const repository = url.searchParams.get('repo') ?? '';
    if (url.pathname === '/api/v1/studio/roadmap') return sourceFrame(repository);
    if (url.pathname !== '/api/v1/roadmap-prompts') return new Response('Unexpected request', {status: 404});
    return init?.method === 'POST' ? previewFrame(repository, String(init.body)) : bankFrame(repository);
  });
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  return read;
}

/** Keep the Roadmap component mounted while repository choices change. */
function FallbackHarness({
  initial = 'team/a',
  link,
  workspace = 'ws',
  options = [...markdown.keys()]
}: {
  initial?: string;
  link?: {repository: string; anchor: string};
  workspace?: string;
  options?: string[];
}) {
  const [pages] = useState(() => new Map<string, PageState>());
  const [repository, setChoice] = useState(initial);
  const [anchor, visit] = useState<string>();
  return (
    <Roadmap
      {...(anchor ? {anchor} : {})}
      visit={visit}
      repository={repository}
      {...link}
      workspace={workspace}
      pages={pages}
      isDemo={false}
      refresh={false}
      notice="Read-only roadmap"
      catalogue={undefined}
      parents={[]}
      commandParents={[]}
      options={options}
      setChoice={(name) => {
        visit('');
        setChoice(name);
      }}
    />
  );
}

/** Wait for the selected task's preview, then replace its prompt. */
async function editPrompt(user: ReturnType<typeof userEvent.setup>, text: string) {
  const prompt = await screen.findByLabelText<HTMLTextAreaElement>('Roadmap prompt');
  await user.clear(prompt);
  await user.type(prompt, text);
}

/** Read the current prompt only after the selected preview has appeared. */
async function promptValue(): Promise<string> {
  const prompt = await screen.findByLabelText<HTMLTextAreaElement>('Roadmap prompt');
  return prompt.value;
}

it('restores separate Markdown drafts after switching tasks and repositories', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  render(<FallbackHarness />);
  await editPrompt(user, 'Edited first task');
  await user.click(screen.getByRole('button', {name: /1\.1\.2 Second task/}));
  await editPrompt(user, 'Edited second task');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/b');
  await editPrompt(user, 'Edited other repository');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/a');
  await user.click(await screen.findByRole('button', {name: /1\.1\.1 First task/}));
  expect(await promptValue()).toBe('Edited first task');
  await user.click(screen.getByRole('button', {name: /1\.1\.2 Second task/}));
  expect(await promptValue()).toBe('Edited second task');
});

it('invalidates a Markdown draft when the source blob changes', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  render(<FallbackHarness />);
  await editPrompt(user, 'Edited old source');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/b');
  sourceOid = 'a2';
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/a');
  expect(await promptValue()).not.toBe('Edited old source');
});

it('keeps duplicate anchors distinct and an anchorless source empty', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  render(<FallbackHarness initial="team/duplicate" />);
  await editPrompt(user, 'Edited first duplicate');
  await user.click(screen.getByRole('button', {name: /Second duplicate/}));
  expect(screen.getByRole('button', {name: /Second duplicate/, pressed: true})).toBeTruthy();
  await editPrompt(user, 'Edited second duplicate');
  await user.click(screen.getByRole('button', {name: /First duplicate/}));
  expect(await promptValue()).toBe('Edited first duplicate');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/empty');
  expect(await screen.findByText('No matching numbered tasks. Check the source below.')).toBeTruthy();
  expect(screen.queryByLabelText('Roadmap prompt')).toBeNull();
});

it('opens a shared number at its first row on a new visit without losing the second draft', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  const view = render(<FallbackHarness initial="team/duplicate" />);
  await user.click(await screen.findByRole('button', {name: /Second duplicate/}));
  await editPrompt(user, 'Saved second draft');
  const pick = (name: string) => user.selectOptions(screen.getByLabelText('Repository'), name);
  await pick('team/b');
  await screen.findByRole('button', {name: /Other repository task/});
  await pick('team/duplicate');
  expect(await promptValue()).toBe('Saved second draft');
  await pick('team/b');
  await screen.findByRole('button', {name: /Other repository task/});
  view.rerender(<FallbackHarness link={{repository: 'team/duplicate', anchor: '1.1.1'}} />);
  await screen.findByRole('button', {name: /First duplicate/});
  expect(screen.getByRole('button', {name: /First duplicate/, pressed: true})).toBeTruthy();
  await user.click(screen.getByRole('button', {name: /Second duplicate/}));
  expect(await promptValue()).toBe('Saved second draft');
});

it('uses export prerequisites in a structured draft and keeps source excerpt verbatim', async () => {
  installFallbackFetch();
  render(<FallbackHarness initial="team/structured" />);
  await screen.findByLabelText('Roadmap prompt');
  expect(screen.getByText('1', {selector: 'code'})).toBeTruthy();
  expect(screen.queryByText('1.1.1', {selector: 'code'})).toBeNull();
  expect(screen.queryByText('3.2.1', {selector: 'code'})).toBeNull();
  expect(previewBlocks.at(-1)).toBe(structuredSource.split('\n').slice(3).join('\n'));
});

it('passes linked repositories into the production roadmap revision picker', async () => {
  const read = installFallbackFetch();
  render(<FallbackHarness initial="team/weaver" options={['team/weaver', 'team/ortho-config']} />);

  await screen.findByLabelText('OrthoConfig revision');
  await waitFor(() =>
    expect(read.mock.calls.map(([input]) => String(input))).toContain(
      '/api/v1/studio/roadmap?repo=team%2Fortho-config&revision=main'
    )
  );
});

it('keeps a structured draft out of another workspace with the same source', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  const view = render(<FallbackHarness key="ws" initial="team/structured" />);
  await editPrompt(user, 'Edited in the first workspace');
  workspaceId = 'other';
  view.rerender(<FallbackHarness key="ws" initial="team/structured" workspace="other" />);
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/b');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/structured');
  expect(await promptValue()).toBe('Generated Target on suggested');
  workspaceId = 'ws';
  view.rerender(<FallbackHarness key="ws" initial="team/structured" />);
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/b');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/structured');
  expect(await promptValue()).toBe('Edited in the first workspace');
});

/** List the anchors of the tasks that the fallback shows. */
function shown() {
  return screen.getAllByRole('button').flatMap((row) => /\d\.\d\.\d(?= )/.exec(row.textContent) ?? []);
}

it('finds fallback tasks by title or section and shows done tasks on request', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  render(<FallbackHarness initial="team/mixed" />);
  await screen.findByLabelText('Roadmap prompt');
  expect(shown()).toEqual(['1.1.2', '2.1.1']);
  await user.click(screen.getByRole('checkbox', {name: 'Open only'}));
  expect(shown()).toEqual(['1.1.1', '1.1.2', '2.1.1']);
  const search = screen.getByRole('searchbox', {name: 'Find task'});
  await user.type(search, 'announce');
  expect(shown()).toEqual(['2.1.1']);
  await user.clear(search);
  await user.type(search, 'build');
  expect(shown()).toEqual(['1.1.1', '1.1.2']);
  await user.type(search, ' nothing');
  expect(screen.getByText('No matching numbered tasks. Check the source below.')).toBeTruthy();
});

it.each([2, 3])('names Mapsplice export version %i in the sync card and footer', async (version) => {
  exportVersion = version;
  installFallbackFetch();
  render(<FallbackHarness initial="team/structured" />);
  await screen.findByLabelText('Roadmap prompt');
  expect(screen.getByText(/· format_version \d/).textContent).toEndWith(`format_version ${version}`);
  expect(screen.getByText(/^Source · Mapsplice/).textContent).toBe(`Source · Mapsplice v${version} + Ishiban`);
});

it('opens a version 3 phase table from the roadmap ledger in the inspector', async () => {
  installFallbackFetch();
  const user = userEvent.setup();
  render(<FallbackHarness initial="team/tables" />);
  const phase = await screen.findByRole('button', {name: /Phase 1.*Tables/});
  expect(within(phase).getByText('Read `tables`')).toBeTruthy();
  expect(within(phase).queryByRole('table')).toBeNull();
  await user.click(phase);
  const header = await screen.findByRole('columnheader', {name: 'Goal'});
  const table = header.closest('table');
  if (!table) throw new Error('Expected the inspector to render a semantic table');
  expect(within(table).getByRole('cell', {name: 'Read `tables`'})).toBeTruthy();
});
