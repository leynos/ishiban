/** @file Check the ledger's filters, its navigation rail and focus after a jump from another view. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, render, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Workspace, type PageState} from '../src/ui/gist/workspace';
import {roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

afterEach(cleanup);

/** Build one done, one ready and one blocked task. */
function threeTasks() {
  return roadmapWithTasks([
    {number: '2.1', title: 'Finished foundation', state: 'done', requires: []},
    {number: '2.2', title: 'Ready integration', state: 'open', requires: ['2.1']},
    {number: '2.3', title: 'Blocked rollout', state: 'open', requires: ['2.2']}
  ]);
}
/** Show a roadmap with no linked repositories or sessions. */
function mount(data = threeTasks()) {
  const memory: PageState = {selected: '2.1', drafts: new Map(), scroll: 0};
  render(
    <Workspace
      data={data}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={memory}
      renderDraft={() => null}
    />
  );
  return userEvent.setup();
}
/** List the tasks that the ledger shows. */
function visibleTasks() {
  return screen.queryAllByRole('checkbox', {name: /^Task .* complete$/}).map((box) => box.getAttribute('aria-label'));
}
/** Read the toolbar's count for each status. */
function statusTotals() {
  return within(screen.getByRole('region', {name: 'Roadmap views'}))
    .getAllByRole('status')
    .map((total) => total.textContent);
}
/** Find one readiness filter in the rail. */
function pill(name: string) {
  return within(screen.getByRole('complementary', {name: 'Roadmap catalogue'})).getByRole('button', {name});
}

it.each([
  ['ready', ['Task 2.2 complete']],
  ['blocked', ['Task 2.3 complete']],
  ['done', ['Task 2.1 complete']]
])('shows only %s tasks and keeps the source totals', async (filter, expected) => {
  const user = mount();
  await user.click(pill(filter));
  expect(pill(filter).getAttribute('aria-pressed')).toBe('true');
  expect(pill('all').getAttribute('aria-pressed')).toBe('false');
  expect(visibleTasks()).toEqual(expected);
  expect(screen.getAllByText('1/3 · 33%').length).toBeGreaterThan(0);
  expect(screen.getByText('1/3 tasks')).toBeTruthy();
  expect(statusTotals()).toEqual(['1 done', '0 in flight', '1 blocked', '1 ready', '0 unverified']);
});

it('draws the same completed share for the roadmap and its phase', () => {
  mount();
  const rail = screen.getByRole('complementary', {name: 'Roadmap catalogue'});
  const bars = [...rail.querySelectorAll<HTMLElement>('.progress-fill')];
  expect(bars.map((bar) => bar.style.width)).toEqual(['33%', '33%']);
  expect(within(rail).getByText('1/3')).toBeTruthy();
});

it('counts an unresolved external prerequisite as unverified without changing progress', () => {
  const selector = {project: 'Tools', start: '2.1', end: null};
  mount(withExternalRequires(threeTasks(), (task) => (task.number === '2.2' ? [selector] : [])));
  expect(statusTotals()).toEqual(['1 done', '0 in flight', '1 blocked', '0 ready', '1 unverified']);
  const row = screen.getByRole('checkbox', {name: 'Task 2.2 complete'}).closest<HTMLElement>('.task-row');
  if (!row) throw new Error('The ledger must show task 2.2 in a row');
  expect(within(row).getByText('Unverified')).toBeTruthy();
  expect(screen.getAllByText('1/3 · 33%').length).toBeGreaterThan(0);
  expect(screen.getByText('1/3 tasks')).toBeTruthy();
});

it('combines a query with a filter and explains an empty ledger', async () => {
  const user = mount();
  const field = screen.getByRole('searchbox', {name: 'Filter roadmap items'});
  await user.type(field, 'rollout');
  expect(visibleTasks()).toEqual(['Task 2.3 complete']);
  await user.click(pill('ready'));
  expect(visibleTasks()).toEqual([]);
  // The stylesheet shows this notice only when no phase precedes it.
  expect(screen.getByText('No tasks match these filters.').previousElementSibling).toBeNull();
});

/** Build an unlabelled note for the phase and step fixtures. */
const entry = (value: string) => ({key: null, value, entries: []});

it('renders and searches trailing phase and step entries', async () => {
  const data = roadmapWithTasks([{number: '2.1', title: 'Tracked task', state: 'open', requires: []}]);
  const phase = data.phases[0];
  if (!phase) throw new Error('The roadmap fixture must contain a phase');
  const withTrailingEntries = {
    ...data,
    phases: [
      {
        ...phase,
        trailing: [entry('phase trailing marker')],
        steps: phase.steps.map((step) => ({
          ...step,
          trailing: [entry('step trailing marker')],
          tasks: step.tasks.map((task) => ({
            ...task,
            details: ['2.1.1', null].map((number) => ({
              number,
              title: 'Check evidence',
              state: 'open' as const,
              requires: [],
              entries: [entry(number ? 'Numbered note' : 'Unnumbered note')],
              details: []
            }))
          }))
        }))
      }
    ]
  };
  render(
    <Workspace
      data={withTrailingEntries}
      sessions={new Map()}
      source={null}
      path="roadmap.md"
      memory={{selected: '2.1', drafts: new Map(), scroll: 0}}
      renderDraft={() => null}
    />
  );
  const user = userEvent.setup();

  const ledger = screen.getByText('phase trailing marker').closest('.ledger-body');
  expect(ledger?.textContent).toMatch(/Tracked task.*step trailing marker.*phase trailing marker/s);
  expect(Array.from(ledger?.querySelectorAll('.detail-item .entry-line') ?? [], (note) => note.textContent)).toEqual([
    'Numbered note',
    'Unnumbered note'
  ]);

  const field = screen.getByRole('searchbox', {name: 'Filter roadmap items'});
  await user.type(field, 'phase trailing marker');
  expect(visibleTasks()).toEqual(['Task 2.1 complete']);
  await user.clear(field);
  await user.type(field, 'step trailing marker');
  expect(visibleTasks()).toEqual(['Task 2.1 complete']);
});

it('moves focus to the ledger when the graph node that led there has gone', async () => {
  const user = mount();
  await user.click(screen.getByRole('button', {name: 'Dependency Graph (DAG)'}));
  const node = screen.getAllByRole('link').find((link) => link.textContent.includes('2.3 ·'));
  if (!node) throw new Error('The graph must show task 2.3');
  await user.click(node);
  await waitFor(() => expect(document.activeElement?.textContent).toBe('2.3 Blocked rollout'));
});

it('leaves focus on a catalogue entry that is still present', async () => {
  const user = mount();
  await user.click(screen.getByRole('button', {name: 'Dependency Graph (DAG)'}));
  const entry = screen.getByRole('button', {name: '2.0 Step 1/3'});
  await user.click(entry);
  await screen.findByRole('checkbox', {name: 'Task 2.3 complete'});
  await new Promise((resolve) => requestAnimationFrame(resolve));
  expect(document.activeElement).toBe(entry);
});
