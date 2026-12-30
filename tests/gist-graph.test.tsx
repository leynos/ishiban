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

/** Locate the self-edge and its box without admitting an unknown-reference edge. */
function selfLoopElements(svg: HTMLElement) {
  const edges = [...svg.querySelectorAll<SVGPathElement>('svg > path[stroke]')];
  expect(edges).toHaveLength(2);
  const loop = edges[1];
  const box = svg.querySelector<SVGRectElement>('a[href="#anchor-2.3"] rect');
  const canvas = svg.querySelector<SVGSVGElement>('svg');
  if (!loop) throw new Error('Self-dependency edge is missing');
  if (!box) throw new Error('Self-dependent task box is missing');
  if (!canvas) throw new Error('Dependency SVG is missing');
  return {loop, box, canvas};
}

/** Require the eight numeric points of one cubic SVG path. */
function cubicCoordinates(pathData: string): (index: number) => number {
  const coordinates = [...pathData.matchAll(/-?\d+(?:\.\d+)?/g)].map((match) => Number(match[0]));
  if (coordinates.length !== 8) throw new Error('Dependency edge is not one cubic path');
  return (index: number): number => {
    const value = coordinates[index];
    if (value === undefined) throw new Error(`Missing path coordinate ${index}`);
    return value;
  };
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

it('points from each prerequisite to the task it unlocks, including both rollout dependencies', () => {
  const {svg} = graph(roadmap(['2.1', '2.2']));
  const ports = (number: string) => {
    const box = svg.querySelector(`a[href="#anchor-${number}"] rect`);
    if (!box) throw new Error(`Missing task ${number}`);
    const left = Number(box.getAttribute('x'));
    const middle = Number(box.getAttribute('y')) + Number(box.getAttribute('height')) / 2;
    return {entry: [left, middle], exit: [left + Number(box.getAttribute('width')), middle]};
  };
  const foundation = ports('2.1');
  const integration = ports('2.2');
  const rollout = ports('2.3');
  const edges = [...svg.querySelectorAll('svg > path[stroke]')].map((path) => {
    expect(path.getAttribute('marker-end')).toMatch(/^url\(#dep-arrow-/);
    const at = cubicCoordinates(path.getAttribute('d') ?? '');
    return [
      [at(0), at(1)],
      [at(6), at(7)]
    ];
  });
  expect(edges).toHaveLength(3);
  expect(edges).toContainEqual([foundation.exit, integration.entry]);
  expect(edges).toContainEqual([foundation.exit, rollout.entry]);
  expect(edges).toContainEqual([integration.exit, rollout.entry]);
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

it('routes a self-dependency outside its task box and inside the SVG gutter', () => {
  const {svg} = graph(roadmap(['2.3', '99.99']));
  const {loop, box, canvas} = selfLoopElements(svg);

  const pathData = loop.getAttribute('d') ?? '';
  expect(pathData).toMatch(/^M.* C.*$/);
  const at = cubicCoordinates(pathData);

  const top = Number(box.getAttribute('y'));
  const bottom = top + Number(box.getAttribute('height'));
  const right = Number(box.getAttribute('x')) + Number(box.getAttribute('width'));
  const width = Number(canvas.getAttribute('width'));
  const height = Number(canvas.getAttribute('height'));
  expect(at(0)).toBe(right);
  expect(at(6)).toBe(right);
  expect(at(1)).toBeGreaterThan(top);
  expect(at(7)).toBeLessThan(bottom);
  expect(at(1)).not.toBe(at(7));
  // A cubic stays within its control-point hull, so its body remains outside the box.
  expect(at(2)).toBeGreaterThan(right);
  expect(at(4)).toBeGreaterThan(right);
  expect(at(2)).toBeLessThanOrEqual(right + 24);
  expect(at(4)).toBeLessThanOrEqual(right + 24);
  expect(width - right).toBeGreaterThanOrEqual(24);
  expect(Math.max(at(2), at(4))).toBeLessThan(width);
  expect([at(1), at(3), at(5), at(7)].every((y) => y >= 0 && y <= height)).toBe(true);
  expect(loop.getAttribute('marker-end')).toMatch(/^url\(#dep-arrow-/);
});
