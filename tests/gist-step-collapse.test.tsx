/** @file Verify step disclosure without changing roadmap task evidence. */
import type {Data} from '../src/ui/gist/format';
import {afterEach, expect, it, jest, mock, spyOn} from 'bun:test';
import {act, cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {useState} from 'react';
import {saveChoice} from '../src/ui/gist/preferences';
import {Workspace, type PageState} from '../src/ui/gist/workspace';
import {TaskActions} from '../src/ui/gist/task-actions';
import {roadmapDetail, roadmapWithTasks} from './gist-roadmap-fixtures';

afterEach(() => {
  mock.restore();
  cleanup();
  globalThis.localStorage.clear();
});

const otherViews = ['Dependency Graph (DAG)', 'Canonical JSON'] as const;

/** Put a completed task, an open task and a taskless step in separate sections. */
function roadmap() {
  const base = roadmapWithTasks(
    [
      {
        number: '2.1.1',
        title: 'Finished work',
        state: 'done',
        requires: [],
        details: [roadmapDetail('2.1.1.1', 'open')]
      }
    ],
    '2.1'
  );
  const phase = base.phases[0]!;
  const finished = phase.steps[0]!;
  const open = roadmapWithTasks([{number: '2.2.1', title: 'Open work', state: 'open', requires: []}], '2.2').phases[0]!
    .steps[0]!;
  const empty = {
    ...finished,
    number: '2.3',
    title: 'Empty',
    tasks: [],
    trailing: [{key: null, value: 'Notes only', entries: []}]
  };
  return {
    ...base,
    phases: [
      {
        ...phase,
        steps: [
          finished,
          open,
          empty,
          {...empty, number: '2.4', title: 'Heading alone', trailing: []},
          {...empty, number: '2.5', title: 'Question alone', question: 'What next?', trailing: []}
        ]
      }
    ]
  };
}

/** Mount an isolated roadmap, reusing page memory only when requested. */
function mount(anchor?: string, memory?: PageState) {
  const pageMemory = memory ?? {selected: '2.2.1', drafts: new Map(), scroll: 0};
  const scope = anchor
    ? {workspace: 'ws', repository: 'team/project', options: [], isDemo: true, refresh: false, anchor}
    : undefined;
  const view = render(
    <Workspace
      data={roadmap()}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={pageMemory}
      {...(scope ? {scope} : {})}
      renderDraft={() => null}
    />
  );
  return {user: userEvent.setup(), view, memory: pageMemory};
}

it('starts only a nonempty completed step closed, retaining its heading and full progress', async () => {
  const {user, view, memory} = mount();
  const finished = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  const open = screen.getByRole('button', {name: /2.2 Step 0\/1 tasks/});
  const empty = screen.getByRole('button', {name: /2.3 Empty 0\/0 tasks/});
  expect(finished.getAttribute('aria-expanded')).toBe('false');
  expect(open.getAttribute('aria-expanded')).toBe('true');
  expect(empty.getAttribute('aria-expanded')).toBe('true');
  expect(screen.queryByText('Finished work')).toBeNull();
  await user.click(finished);
  expect(finished.getAttribute('aria-expanded')).toBe('true');
  expect(screen.getByText('Finished work')).toBeTruthy();
  await user.click(open);
  expect(open.getAttribute('aria-expanded')).toBe('false');
  expect(screen.queryByText('Open work')).toBeNull();
  view.rerender(
    <Workspace
      data={roadmap()}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={memory}
      renderDraft={() => null}
    />
  );
  expect(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}).getAttribute('aria-expanded')).toBe('true');
  expect(screen.getByRole('button', {name: /2.2 Step 0\/1 tasks/}).getAttribute('aria-expanded')).toBe('false');
});

it('reveals a completed task named by a direct anchor', async () => {
  mount('2.1.1');
  const finished = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  expect(within(finished.closest('section')!).getByText('Finished work')).toBeTruthy();
  expect(finished.getAttribute('aria-expanded')).toBe('true');
});

it('reveals a nested detail named by a direct anchor', () => {
  mount('2.1.1.1');
  const heading = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  expect(heading.getAttribute('aria-expanded')).toBe('true');
  const step = within(heading.closest('section')!);
  expect(step.getByRole('button', {name: /Detail 2\.1\.1\.1/, pressed: true})).toBeTruthy();
});

it('toggles each step with Enter and Space without changing another step', async () => {
  const {user} = mount();
  const finished = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  const open = screen.getByRole('button', {name: /2.2 Step 0\/1 tasks/});
  finished.focus();
  await user.keyboard('{Enter}');
  expect(finished.getAttribute('aria-expanded')).toBe('true');
  await user.keyboard(' ');
  expect(finished.getAttribute('aria-expanded')).toBe('false');
  expect(open.getAttribute('aria-expanded')).toBe('true');
});

it('uses unfiltered completion when a status filter hides the finished step', async () => {
  const {user} = mount();
  const rail = screen.getByRole('complementary', {name: 'Roadmap catalogue'});
  await user.click(within(rail).getByRole('button', {name: 'ready'}));
  expect(screen.queryByRole('button', {name: /2.1 Step 1\/1 tasks/})).toBeNull();
  await user.click(within(rail).getByRole('button', {name: 'all'}));
  const finished = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  expect(finished.getAttribute('aria-expanded')).toBe('false');
});

it('keeps disclosure choices inside the page memory for one project', async () => {
  const {user, view, memory} = mount();
  await user.click(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}));
  view.unmount();
  const same = mount(undefined, memory);
  expect(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}).getAttribute('aria-expanded')).toBe('true');
  same.view.unmount();
  mount();
  expect(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}).getAttribute('aria-expanded')).toBe('false');
});

it.each(otherViews)('keeps a heading closed across a context menu and a round trip through %s', async (mode) => {
  const memory: PageState = {selected: '2.2.1', drafts: new Map(), scroll: 0};
  function Navigating() {
    const [anchor, setAnchor] = useState('');
    return (
      <Workspace
        data={roadmap()}
        sessions={new Map()}
        source={null}
        path="roadmap.md"
        memory={memory}
        scope={{
          workspace: 'ws',
          repository: 'team/project',
          options: [],
          isDemo: true,
          refresh: false,
          anchor,
          visit: (number) => setAnchor(number)
        }}
        renderDraft={() => null}
      />
    );
  }
  const user = userEvent.setup();
  render(<Navigating />);
  const finished = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  const open = screen.getByRole('button', {name: /2.2 Step 0\/1 tasks/});
  fireEvent.contextMenu(finished);
  expect(finished.getAttribute('aria-expanded')).toBe('false');
  await user.click(finished);
  await user.click(open);
  await user.click(finished);
  expect(finished.getAttribute('aria-expanded')).toBe('false');
  await user.click(screen.getByRole('button', {name: mode}));
  await user.click(screen.getByRole('button', {name: 'Structured Ledger'}));
  const returned = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  expect(returned.getAttribute('aria-expanded')).toBe('false');
  const rail = screen.getByRole('complementary', {name: 'Roadmap catalogue'});
  await user.click(within(rail).getByRole('button', {name: /2.1 Step/}));
  expect(returned.getAttribute('aria-expanded')).toBe('true');
});

it('keeps taskless steps visible without introductory or trailing notes', () => {
  mount();
  for (const name of [/2.4 Heading alone 0\/0 tasks/, /2.5 Question alone 0\/0 tasks/]) {
    expect(screen.getByRole('button', {name}).getAttribute('aria-expanded')).toBe('true');
  }
});

it('shows only matching taskless headings during search', () => {
  mount();
  const search = screen.getByPlaceholderText('Filter anchor, title, hypothesis…');
  fireEvent.change(search, {target: {value: 'Heading alone'}});
  expect(screen.getByRole('button', {name: /2.4 Heading alone 0\/0 tasks/})).toBeTruthy();
  expect(screen.queryByRole('button', {name: /2.5 Question alone 0\/0 tasks/})).toBeNull();
  fireEvent.change(search, {target: {value: 'Question alone'}});
  expect(screen.queryByRole('button', {name: /2.4 Heading alone 0\/0 tasks/})).toBeNull();
  expect(screen.getByRole('button', {name: /2.5 Question alone 0\/0 tasks/})).toBeTruthy();
});

it.each(otherViews)('reveals a linked task when returning from %s', async (mode) => {
  const {view, user, memory} = mount();
  await user.click(screen.getByRole('button', {name: mode}));
  view.rerender(
    <Workspace
      data={roadmap()}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={memory}
      scope={{workspace: 'ws', repository: 'team/project', options: [], isDemo: true, refresh: false, anchor: '2.1.1'}}
      renderDraft={() => null}
    />
  );
  await user.click(screen.getByRole('button', {name: 'Structured Ledger'}));
  expect(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}).getAttribute('aria-expanded')).toBe('true');
});

it.each(otherViews)('reveals a directly linked detail without graph edges after starting in saved %s', async (mode) => {
  const scope = {workspace: 'saved-view', repository: 'team/project', options: [], isDemo: false, refresh: false};
  saveChoice(scope, 'view', mode);
  const user = userEvent.setup();
  render(
    <Workspace
      data={roadmap()}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={{selected: '2.2.1', drafts: new Map(), scroll: 0}}
      scope={{...scope, anchor: '2.1.1.1'}}
      renderDraft={() => null}
    />
  );
  expect(screen.getByRole('button', {name: mode, pressed: true})).toBeTruthy();
  await user.click(screen.getByRole('button', {name: 'Structured Ledger'}));
  expect(screen.getByRole('button', {name: /Detail 2\.1\.1\.1/, pressed: true})).toBeTruthy();
});

/** Bind an interactive step menu to a specific project and Markdown document. */
function copyView(markdown: string, memory: PageState, repository = 'team/project', data: Data = roadmap()) {
  return (
    <TaskActions
      source={{
        scope: {workspace: 'ws', repository: repository, parents: [], isDemo: false},
        path: 'roadmap.md',
        revision: 'a'.repeat(40),
        tasks: new Map(),
        markdown
      }}
    >
      <Workspace
        data={data}
        sessions={new Map()}
        source={null}
        path="roadmap.md"
        memory={memory}
        renderDraft={() => null}
      />
    </TaskActions>
  );
}

it('restores focus on Escape and copies filtered work from the current project', async () => {
  const user = userEvent.setup();
  const memory = {selected: '2.2.1', drafts: new Map(), scroll: 0};
  const data = roadmapWithTasks(
    [
      {number: '2.1.1', title: 'Primary', state: 'open', requires: []},
      {number: '2.1.2', title: 'Secondary', state: 'done', requires: []}
    ],
    '2.1'
  );
  const view = render(copyView('## 2. Old\n### 2.1. Old step', memory));
  const actions = screen.getByRole('button', {name: 'Actions for step 2.1'});
  await user.click(actions);
  await screen.findByRole('menuitem', {name: 'Copy full step with context'});
  await user.keyboard('{Escape}');
  await waitFor(() => expect(document.activeElement === actions).toBe(true));
  expect(screen.queryByRole('menu')).toBeNull();
  const source = '## 2. New\n\n### 2.1. Step\n- [ ] 2.1.1 Primary\n- [x] 2.1.2 Secondary';
  view.rerender(copyView(source, {...memory, selected: '2.1.1'}, 'team/next', data));
  fireEvent.change(screen.getByLabelText('Filter roadmap items'), {target: {value: 'Primary'}});
  expect(screen.queryByText('Secondary')).toBeNull();
  await user.click(screen.getByRole('button', {name: 'Actions for step 2.1'}));
  await user.click(await screen.findByRole('menuitem', {name: 'Copy full step with context'}));
  await screen.findByText('Step 2.1 copied');
  expect(await navigator.clipboard.readText()).toBe(source);
});

it('copies the selected source step from a collapsed heading without changing disclosure', async () => {
  const markdown = [
    '## 2. Delivery',
    'Phase introduction.',
    '### 2.1. Finished',
    '- [x] 2.1.1 Finished work',
    '  - [ ] Nested criterion',
    '### 2.2. Open',
    '- [ ] 2.2.1 Open work'
  ].join('\n');
  const memory: PageState = {selected: '2.2.1', drafts: new Map(), scroll: 0};
  render(copyView(markdown, memory));
  const heading = screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/});
  expect(heading.getAttribute('aria-expanded')).toBe('false');
  fireEvent.contextMenu(heading);
  fireEvent.click(await screen.findByRole('menuitem', {name: 'Copy full step with context'}));
  await screen.findByText('Step 2.1 copied');
  expect(await navigator.clipboard.readText()).toBe(
    [
      '## 2. Delivery',
      'Phase introduction.',
      '',
      '### 2.1. Finished',
      '- [x] 2.1.1 Finished work',
      '  - [ ] Nested criterion'
    ].join('\n')
  );
  expect(heading.getAttribute('aria-expanded')).toBe('false');
  expect(memory.selected).toBe('2.2.1');
});

it('offers manual step text after clipboard refusal through the keyboard menu', async () => {
  const markdown = '## 2. Delivery\nIntro\n### 2.1. Finished\n- [x] 2.1.1 Finished work';
  render(copyView(markdown, {selected: '2.2.1', drafts: new Map(), scroll: 0}));
  spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('Denied'));
  fireEvent.keyDown(screen.getByRole('button', {name: /2.1 Step 1\/1 tasks/}), {key: 'F10', shiftKey: true});
  const item = await screen.findByRole('menuitem', {name: 'Copy full step with context'});
  jest.useFakeTimers();
  try {
    await act(async () => {
      fireEvent.click(item);
      await Promise.resolve();
    });
    expect(screen.getByLabelText('Copy manually')).toBeTruthy();
    act(() => {
      jest.advanceTimersByTime(6000);
    });
    expect(screen.getByLabelText('Copy manually')).toBeTruthy();
  } finally {
    jest.useRealTimers();
  }
  await screen.findByText('Could not copy step 2.1. Check clipboard permissions.');
  const manual = screen.getByRole<HTMLTextAreaElement>('textbox', {name: 'Copy manually'});
  expect(manual.readOnly).toBe(true);
  expect(manual.value).toBe('## 2. Delivery\nIntro\n\n### 2.1. Finished\n- [x] 2.1.1 Finished work');
  fireEvent.click(screen.getByRole('button', {name: 'Dismiss notification'}));
  await waitFor(() => expect(manual.isConnected).toBe(false));
});
