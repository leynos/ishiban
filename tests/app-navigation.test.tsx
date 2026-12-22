/** @file Verify client-side navigation between Observatory (/) and Issue Studio (/studio/issues). */
import {afterEach, describe, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createDemoSnapshot} from '../src/demo';
import {memoryFeed} from '../src/memory-feed';
import {Application} from '../src/ui/application';

// Page changes do not depend on board size, and mounting all 120 repositories takes over a second each time.
const demo = createDemoSnapshot();
const smallBoard = memoryFeed({...demo, sessions: demo.sessions.slice(0, 12)});
const demoFeeds = {live: smallBoard, demo: smallBoard};

afterEach(() => {
  cleanup();
  globalThis.history.replaceState({}, '', '/');
});

describe('Application navigation', () => {
  it('switches cleanly between Observatory and Issue Studio in Demo mode via History API', async () => {
    const user = userEvent.setup();
    render(<Application feeds={demoFeeds} initialMode="demo" />);

    expect(screen.getByRole('link', {name: 'Observatory'}).getAttribute('aria-current')).toBe('page');
    await user.click(screen.getByRole('link', {name: 'Issue → Prompt'}));

    expect(globalThis.location.pathname).toBe('/studio/issues');
    expect(screen.getByRole('link', {name: 'Issue → Prompt'}).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('heading', {name: /Issue → Prompt Studio/i})).toBeTruthy();

    await user.click(screen.getByRole('link', {name: 'Observatory'}));
    expect(globalThis.location.pathname).toBe('/');
    expect(screen.getByRole('link', {name: 'Observatory'}).getAttribute('aria-current')).toBe('page');
  });

  it.each([
    ['/', 'Observatory', 'The programme, at a glance.'],
    ['/studio/issues', 'Issue → Prompt', 'GitHub Issue → Prompt Studio.'],
    ['/studio/roadmap', 'Roadmap → Prompt', 'GIST Roadmap Viewer.'],
    ['/studio/sessions', 'Sessions', 'Lody Session Viewer.'],
    ['/log', 'Event log', 'Event log.']
  ])('shows the shared header and one capability heading on %s', async (path, tab, title) => {
    globalThis.history.replaceState({}, '', path);
    render(<Application feeds={demoFeeds} initialMode="demo" />);
    const header = screen.getByRole('navigation', {name: 'Pages and data source'});
    expect(within(header).getByText('Ishiban')).toBeTruthy();
    expect(screen.getByRole('link', {name: tab}).getAttribute('aria-current')).toBe('page');
    expect(screen.getAllByRole('link', {current: 'page'})).toHaveLength(1);
    expect(screen.getByRole('button', {name: 'Demo data · 120 repositories'})).toBeTruthy();
    const heading = await screen.findByRole('heading', {level: 1, name: title});
    expect(heading.textContent).toBe(title);
    expect(screen.getAllByRole('heading', {level: 1})).toHaveLength(1);
  });
});

it('turns a selected roadmap task into a copyable command in Demo', async () => {
  const user = userEvent.setup();
  render(<Application feeds={demoFeeds} initialMode="demo" />);
  await user.click(screen.getByRole('link', {name: 'Roadmap → Prompt'}));
  await user.click(screen.getByRole('button', {name: /5\.2\.1 Emit/}));
  const prompt = screen.getByRole('textbox', {name: 'Roadmap prompt'});
  if (!(prompt instanceof HTMLTextAreaElement)) throw new TypeError('Expected an editable prompt');
  expect(prompt.value).toContain('5.2.1');
  await user.clear(prompt);
  await user.type(prompt, 'New brief');
  expect(screen.getByText(/lody session create/).textContent).toContain('New brief');
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  expect(prompt.value).toContain('5.2.1');
});

it('keeps task completion read-only when selecting a task by keyboard', async () => {
  const user = userEvent.setup();
  globalThis.history.replaceState({}, '', '/studio/roadmap');
  render(<Application feeds={demoFeeds} initialMode="demo" />);
  const header = screen.getByRole('heading', {name: 'GIST Roadmap Viewer.'}).closest('header');
  expect(header).not.toBeNull();
  expect(header?.textContent).toContain('Checkboxes reflect roadmap progress · read-only');
  expect(header?.textContent).not.toContain('Checkboxes simulate progress locally');
  const check = screen.getByRole('checkbox', {name: 'Task 6.1.2 complete', checked: false});
  expect(check.hasAttribute('disabled')).toBe(true);
  expect(screen.getByRole('checkbox', {name: 'Task 6.1.1 complete', checked: true})).toBeTruthy();
  const task = screen.getByRole('button', {name: /^6\.1\.2 /});
  task.focus();
  await user.keyboard('{Enter}');
  expect(task.getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('checkbox', {name: 'Task 6.1.2 complete', checked: false})).toBe(check);
  expect(screen.queryByRole('button', {name: /Simulate/})).toBeNull();
  await user.click(screen.getByRole('button', {name: 'Dependency Graph (DAG)'}));
  expect(screen.getByRole('figure', {name: 'Task dependencies'})).toBeTruthy();
  await user.click(screen.getByRole('button', {name: 'Canonical JSON'}));
  expect(screen.getByText(/"format_version": 3/).textContent).toContain('"state": "open"');
});

it('keeps a draft and the source progress when switching between projects', async () => {
  const user = userEvent.setup();
  globalThis.history.replaceState({}, '', '/studio/roadmap');
  render(<Application feeds={demoFeeds} initialMode="demo" />);
  const picker = screen.getByRole('combobox', {name: 'Repository'});
  expect(screen.getByRole('option', {name: /netsuke · 3\/7 · 43%/})).toBeTruthy();
  const prompt = screen.getByRole('textbox', {name: 'Roadmap prompt'});
  await user.clear(prompt);
  await user.type(prompt, 'Review cache recovery');
  await user.selectOptions(picker, 'leynos/mapsplice');
  expect(screen.queryByDisplayValue('Review cache recovery')).toBeNull();
  await user.selectOptions(screen.getByRole('combobox', {name: 'Repository'}), 'leynos/netsuke');
  expect(screen.getByDisplayValue('Review cache recovery')).toBeTruthy();
});

it('requires a selection and searches visible session text in Demo', async () => {
  const user = userEvent.setup();
  render(<Application feeds={demoFeeds} initialMode="demo" />);
  await user.click(screen.getByRole('link', {name: 'Sessions'}));
  expect(screen.queryAllByRole('article')).toHaveLength(0);
  const [, second] = screen.getAllByRole('button', {name: /^demo\/repository-\d+ · /});
  const selected = demo.sessions.find((item) => second?.textContent.endsWith(item.title));
  if (!second || !selected) throw new TypeError('Expected a second session');
  expect(second.textContent).toContain(selected.title);
  await user.click(second);
  expect(screen.getAllByRole('article')[0]?.textContent).toContain(`“${selected.title}” on ${selected.branchName}`);
  expect(screen.getAllByRole('article')).toHaveLength(2);
  await user.type(screen.getByRole('searchbox', {name: 'Search messages'}), 'verification');
  expect(screen.getAllByRole('article')).toHaveLength(1);
});
