/** @file Check the dependency graph against the roadmap mockup's edge and node contracts. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {indexRoadmap, type Data, type Link} from '../src/ui/gist/model';
import {Views} from '../src/ui/gist/views';
import {roadmapWithTasks} from './gist-roadmap-fixtures';

afterEach(cleanup);

/** Read the horizontal origin of a rendered task box. */
function nodeX(link: HTMLElement): number {
  return Number(link.querySelector('rect')?.getAttribute('x'));
}

/** Build a small valid roadmap with mixed prerequisite outcomes. */
function roadmap(requiresLast: readonly string[] = ['2.2']): Data {
  const tasks: Parameters<typeof roadmapWithTasks>[0] = [
    {number: '2.1', title: 'Finished foundation', state: 'done', requires: []},
    {number: '2.2', title: 'Active integration', state: 'open', requires: ['2.1']},
    {number: '2.3', title: 'Blocked rollout', state: 'open', requires: [...requiresLast]}
  ];
  return roadmapWithTasks(tasks);
}

/** Render the graph without switching to the ledger when a node is selected. */
function graph(data: Data, selected = '2.1') {
  const linked = new Map<string, Link>([
    ['2.2', {title: 'Live', stage: 'Unclassified', id: 's1', pr: 'Lody', coderabbit: false}]
  ]);
  const jump = mock((_anchor: string) => {});
  const view = render(
    <Views
      data={data}
      controls={{index: indexRoadmap(data, linked), selected, jump}}
      mode="Dependency Graph (DAG)"
      choose={() => {}}
      query=""
      filter="all"
    />
  );
  return {jump, view, svg: screen.getByRole('figure', {name: /Task dependencies/})};
}

it('shows solid satisfied edges, dashed unmet edges, a legend and selected emphasis', () => {
  const {svg} = graph(roadmap(), 'unselected');
  const paths = [...svg.querySelectorAll('path[stroke]')];
  expect(paths).toHaveLength(2);
  expect(paths[0]?.getAttribute('stroke-dasharray')).toBeNull();
  expect(paths[1]?.getAttribute('stroke-dasharray')).toBeTruthy();
  expect(paths[0]?.getAttribute('stroke')).not.toBe(paths[1]?.getAttribute('stroke'));
  expect(screen.getByText(/Solid line = satisfied prerequisite/)).toBeTruthy();
  expect(screen.getByText(/Dashed line = unmet prerequisite/)).toBeTruthy();
  cleanup();
  const selectedPaths = [...graph(roadmap()).svg.querySelectorAll('path[stroke]')];
  expect(Number(selectedPaths[0]?.getAttribute('stroke-width'))).toBeGreaterThan(
    Number(selectedPaths[1]?.getAttribute('stroke-width'))
  );
});

it('lays dependent tasks in later columns with status styling and selection', async () => {
  const user = userEvent.setup();
  const {jump} = graph(roadmap(), '2.2');
  const links = screen.getAllByRole('link');
  const node = (anchor: string) => {
    const link = links.find((candidate) => candidate.textContent.includes(`${anchor} ·`));
    if (!link) throw new Error(`Graph link ${anchor} is missing`);
    return link;
  };
  const foundation = node('2.1');
  const integration = node('2.2');
  const rollout = node('2.3');
  expect(nodeX(integration)).toBeGreaterThan(nodeX(foundation));
  expect(nodeX(rollout)).toBeGreaterThan(nodeX(integration));
  expect(integration.textContent).toMatch(/IN FLIGHT/i);
  expect(rollout.textContent).toMatch(/BLOCKED/i);
  expect(rollout.querySelector('rect')?.getAttribute('stroke-dasharray')).toBeTruthy();
  expect(integration.getAttribute('aria-current')).toBe('true');
  await user.click(rollout);
  expect(jump).toHaveBeenCalledWith('2.3');
});

it('uses bounded deterministic positions for cyclic and unknown prerequisites', () => {
  const data = roadmap(['2.3', '99.99']);
  const {svg} = graph(data);
  const positions = [...svg.querySelectorAll('a rect')].map((rect) => Number(rect.getAttribute('x')));
  expect(positions).toHaveLength(3);
  expect(positions.every((position) => Number.isFinite(position))).toBe(true);
});
