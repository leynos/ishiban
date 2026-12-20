/** @file Preserve Mapsplice v2 structural prerequisite identities in every roadmap view. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Schema} from 'effect';
import {Inspector} from '../src/ui/gist/inspector';
import {Ledger} from '../src/ui/gist/ledger';
import {ExportSchema, indexRoadmap, type Data} from '../src/ui/gist/model';
import {Views} from '../src/ui/gist/views';

afterEach(cleanup);

/** Construct one numbered checkbox with the fields required by Mapsplice v2. */
function checkbox(number: string, title: string, state: 'open' | 'done', requires: string[] = []) {
  return {number, title, state, requires, entries: [], details: []};
}

/** Supply the common Mapsplice v2 fields used by phase and step fixtures. */
function section(number: string, title: string) {
  return {number, title, requires: [], entries: [], trailing: []};
}

/** Put completed and open structural details between upstream and downstream tasks. */
function structuralRoadmap(): Data {
  const foundation = checkbox('1.1.1', 'Foundation task', 'done');
  const composite = {
    ...checkbox('2.1.1', 'Composite task', 'open'),
    details: [
      checkbox('2.1.1.1', 'Finished structural detail', 'done', ['1.1.1']),
      checkbox('2.1.1.2', 'Open structural detail', 'open', ['1.1.1'])
    ]
  };
  const step = (number: string, title: string, tasks: unknown[]) => ({
    ...section(number, title),
    question: null,
    tasks
  });
  const foundationStep = step('1.1', 'Foundation step', [foundation]);
  const deliveryTasks = [
    composite,
    checkbox('2.1.2', 'Needs finished detail', 'open', ['2.1.1.1']),
    checkbox('2.1.3', 'Needs open detail', 'open', ['2.1.1.2']),
    checkbox('2.1.4', 'Needs phase and step', 'open', ['1', '1.1'])
  ];
  const deliveryStep = step('2.1', 'Delivery step', deliveryTasks);
  return Schema.decodeUnknownSync(ExportSchema)({
    format_version: 2,
    phases: [
      {...section('1', 'Foundation phase'), steps: [foundationStep]},
      {...section('2', 'Delivery phase'), steps: [deliveryStep]}
    ]
  });
}

/** Keep each view on the same source-derived index and selection. */
function controls(data: Data, selected: string) {
  return {index: indexRoadmap(data, new Map()), selected, jump: mock((_anchor: string) => {})};
}

it('indexes numbered details and follows direct and transitive nested prerequisites', () => {
  const data = structuralRoadmap();
  const index = indexRoadmap(data, new Map());
  const tasks = new Map(index.tasks.map((task) => [task.number, task]));
  const status = (number: string) => {
    const task = tasks.get(number);
    if (!task) throw new Error(`Expected task ${number}`);
    return index.status(task);
  };
  expect(index.nodes.get('2.1.1.1')?.title).toBe('Finished structural detail');
  expect(index.nodes.get('2.1.1.2')?.title).toBe('Open structural detail');
  expect(index.complete('2.1.1.1')).toBe(true);
  expect(index.complete('2.1.1.2')).toBe(false);
  expect(index.overall).toEqual({done: 1, total: 5, percent: 20});
  expect(status('2.1.2')).toBe('ready');
  expect(status('2.1.3')).toBe('blocked');
  expect(status('2.1.4')).toBe('ready');
  expect(index.children.get('1.1.1')?.map((node) => node.number)).toEqual(['2.1.1.1', '2.1.1.2']);
  expect(index.children.get('2.1.1.1')?.map((node) => node.number)).toEqual(['2.1.2']);
});

it('inspects completed details and resolves phase and step prerequisite controls', async () => {
  const data = structuralRoadmap();
  const detailControls = controls(data, '2.1.1.1');
  render(<Inspector controls={detailControls} path="docs/roadmap.md" />);
  expect(screen.getByText('Finished structural detail')).toBeTruthy();
  const foundation = screen.getByRole<HTMLButtonElement>('button', {name: /1\.1\.1 Foundation task/u});
  expect(foundation.disabled).toBe(false);
  expect(foundation.textContent).toContain('MET');
  expect(screen.getByRole('button', {name: /2\.1\.2 Needs finished detail/u})).toBeTruthy();
  await userEvent.setup().click(foundation);
  expect(detailControls.jump).toHaveBeenCalledWith('1.1.1');

  cleanup();
  const sectionControls = controls(data, '2.1.4');
  render(<Inspector controls={sectionControls} path="docs/roadmap.md" />);
  expect(screen.getByRole<HTMLButtonElement>('button', {name: /1 Foundation phase/u}).disabled).toBe(false);
  expect(screen.getByRole<HTMLButtonElement>('button', {name: /1\.1 Foundation step/u}).disabled).toBe(false);
  expect(screen.queryByText('Unresolved')).toBeNull();
});

it('shows structural, phase and step prerequisite edges with navigable anchors', () => {
  const data = structuralRoadmap();
  const selected = controls(data, '2.1.2');
  render(
    <Views data={data} controls={selected} mode="Dependency Graph (DAG)" choose={() => {}} query="" filter="all" />
  );
  const figure = screen.getByRole('figure', {name: 'Task dependencies'});
  const hrefs = within(figure)
    .getAllByRole('link')
    .map((link) => link.getAttribute('href'));
  expect(hrefs).toContain('#anchor-1');
  expect(hrefs).toContain('#anchor-1.1');
  expect(hrefs).toContain('#anchor-2.1.1.1');
  expect(hrefs).toContain('#anchor-2.1.1.2');
  expect(figure.querySelectorAll('svg > path[stroke]')).toHaveLength(6);

  cleanup();
  render(<Ledger data={data} controls={selected} filters={{query: '', filter: 'all'}} />);
  expect(document.querySelector('[id="anchor-2.1.1.1"]')).not.toBeNull();
  expect(document.querySelector('[id="anchor-2.1.1.2"]')).not.toBeNull();
});
