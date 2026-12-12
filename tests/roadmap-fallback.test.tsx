/** @file Guard local prompt drafts while the Markdown roadmap fallback is selected. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {useState} from 'react';
import {Roadmap} from '../src/ui/issue-studio/roadmap-page';

const originalFetch = globalThis.fetch;
const markdown = new Map([
  ['team/a', '- [ ] 1.1.1 First task\n- [ ] 1.1.2 Second task'],
  ['team/b', '- [ ] 1.1.1 Other repository task'],
  ['team/duplicate', '- [ ] 1.1.1 First duplicate\n- [ ] 1.1.1 Second duplicate'],
  ['team/empty', 'No numbered tasks in this roadmap.']
]);
let sourceOid = 'a1';

afterEach(() => {
  cleanup();
  globalThis.fetch = originalFetch;
  sourceOid = 'a1';
});

/** Supply the source blob but no compatible Mapsplice export. */
function sourceFrame(repository: string): Response {
  return Response.json({
    repository,
    workspaceId: 'ws',
    path: 'docs/roadmap.md',
    oid: repository === 'team/a' ? sourceOid : `${repository}-1`,
    markdown: markdown.get(repository) ?? '',
    freshness: 'cached'
  });
}

/** Supply one project template so each selected task can render a preview. */
function bankFrame(repository: string): Response {
  return Response.json({
    workspaceId: 'ws',
    repository,
    revision: '1',
    templates: {Implement: 'Template'},
    builtins: ['Implement'],
    template: 'Implement',
    options: '',
    references: []
  });
}

/** Return a distinct prompt for each task without storing any changes. */
function previewFrame(repository: string, body: string): Response {
  const input = JSON.parse(body);
  return Response.json({workspaceId: 'ws', repository, prompt: `Generated ${input.task.text}`, branch: 'task'});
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
}

/** Keep the Roadmap component mounted while repository choices change. */
function FallbackHarness({initial = 'team/a'}: {initial?: string}) {
  const [repository, setChoice] = useState(initial);
  return (
    <Roadmap
      repository={repository}
      workspace="ws"
      isDemo={false}
      refresh={false}
      notice="Read-only roadmap"
      catalogue={undefined}
      parents={[]}
      options={[...markdown.keys()]}
      setChoice={setChoice}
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
  await editPrompt(user, 'Edited second duplicate');
  await user.click(screen.getByRole('button', {name: /First duplicate/}));
  expect(await promptValue()).toBe('Edited first duplicate');
  await user.selectOptions(screen.getByLabelText('Repository'), 'team/empty');
  expect(await screen.findByText('No matching numbered tasks. Check the source below.')).toBeTruthy();
  expect(screen.queryByLabelText('Roadmap prompt')).toBeNull();
});
