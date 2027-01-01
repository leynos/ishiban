/** @file Switch between the hierarchical ledger, dependency diagram and canonical source. */
import {HeatControls} from './heatmap';
import {mark} from './use-heatmap';
import {TaskMenu} from './task-actions';
import {describeFact} from './external';
import {Ledger, type Controls, type LedgerControls} from './ledger';
import type {Anchor, Data} from './format';
import {filters, type Filter, type Index, type Status} from './model';

export const modes = ['Structured Ledger', 'Dependency Graph (DAG)', 'Canonical JSON'] as const;
export type Mode = (typeof modes)[number];
interface Input {
  pickers?: React.ReactNode;
  mode: Mode;
  choose: (mode: Mode) => void;
  data: Data;
  controls: LedgerControls;
  query: string;
  filter: Filter;
}
const colours = {unverified: '#eee7f5', 'in flight': '#173f35', done: '#dce5da', blocked: '#f0dfbb', ready: '#d9e3e7'};
const stroke = {unverified: '#644979', 'in flight': '#173f35', done: '#71816f', blocked: '#8a302f', ready: '#304c5b'};
const BOX_WIDTH = 196;
const BOX_HEIGHT = 62;
const COLUMN_WIDTH = 236;
const ROW_HEIGHT = 84;
const SELF_LOOP_OUTSET = 20;
type Point = {x: number; y: number};

/** Include all tasks and structural anchors that participate in dependency edges. */
function graphAnchors(index: Index) {
  const tasks = new Set(index.tasks.map((task) => task.number));
  const referenced = new Set([...index.nodes.values()].flatMap((node) => node.requires));
  const nodes = [...index.nodes.values()].filter(
    (node) => tasks.has(node.number) || referenced.has(node.number) || node.requires.length > 0
  );
  return {tasks, nodes};
}

/** Index only prerequisites present in this graph; unknown anchors have no edge. */
function dependencyIndex(tasks: readonly Anchor[]) {
  const known = new Set(tasks.map((task) => task.number));
  const remaining = new Map(
    tasks.map((task) => [task.number, task.requires.filter((required) => known.has(required)).length])
  );
  const dependents = new Map<string, string[]>();
  for (const task of tasks) {
    for (const required of task.requires) {
      if (!known.has(required)) continue;
      const children = dependents.get(required) ?? [];
      children.push(task.number);
      dependents.set(required, children);
    }
  }
  return {remaining, dependents};
}

type GraphTraversal = {
  dependents: ReadonlyMap<string, readonly string[]>;
  remaining: Map<string, number>;
  depths: Map<string, number>;
  ready: string[];
};

/** Release direct dependents when their final known prerequisite is visited. */
function advanceDependents(source: string, {dependents, remaining, depths, ready}: GraphTraversal): void {
  for (const child of dependents.get(source) ?? []) {
    depths.set(child, Math.max(depths.get(child) ?? 0, (depths.get(source) ?? 0) + 1));
    const count = (remaining.get(child) ?? 0) - 1;
    remaining.set(child, count);
    if (count === 0) ready.push(child);
  }
}

/** Keep unresolved cycles in the first column after acyclic layers settle. */
function resetUnresolvedDepths(
  tasks: readonly Anchor[],
  remaining: ReadonlyMap<string, number>,
  depths: Map<string, number>
): void {
  for (const task of tasks) {
    if ((remaining.get(task.number) ?? 0) > 0) depths.set(task.number, 0);
  }
}

/** Assign longest-path layers in linear time, leaving cycles in the first layer. */
function graphDepths(tasks: readonly Anchor[]): Map<string, number> {
  const {remaining, dependents} = dependencyIndex(tasks);
  const depths = new Map(tasks.map((task) => [task.number, 0]));
  const ready = tasks.flatMap((task) => (remaining.get(task.number) === 0 ? [task.number] : []));
  const traversal = {dependents, remaining, depths, ready};
  for (let cursor = 0; cursor < ready.length; cursor += 1) {
    const source = ready[cursor];
    if (source !== undefined) advanceDependents(source, traversal);
  }
  resetUnresolvedDepths(tasks, remaining, depths);
  return depths;
}

/** Keep original task order within each layer for a stable, bounded layout. */
function graphPositions(tasks: readonly Anchor[]): Map<string, Point> {
  const depths = graphDepths(tasks);
  const rows = new Map<number, number>();
  return new Map(
    tasks.map((task) => {
      const depth = depths.get(task.number) ?? 0;
      const row = rows.get(depth) ?? 0;
      rows.set(depth, row + 1);
      return [task.number, {x: 24 + depth * COLUMN_WIDTH, y: 24 + row * ROW_HEIGHT}];
    })
  );
}

/** Keep a self-reference visible beside its box, within the graph's right margin. */
function selfLoopPath(point: Point): string {
  const right = point.x + BOX_WIDTH;
  const upper = point.y + BOX_HEIGHT / 3;
  const lower = point.y + (2 * BOX_HEIGHT) / 3;
  const outside = right + SELF_LOOP_OUTSET;
  return `M${right} ${upper} C${outside} ${upper},${outside} ${lower},${right} ${lower}`;
}

/** Draw a prerequisite edge with its completion and selection state. */
function Edge({
  from,
  to,
  isDone,
  isRelated,
  isSelf
}: {
  from: Point;
  to: Point;
  isDone: boolean;
  isRelated: boolean;
  isSelf: boolean;
}) {
  const startX = from.x + BOX_WIDTH;
  const endX = to.x;
  const middle = (startX + endX) / 2;
  const path = isSelf
    ? selfLoopPath(from)
    : `M${startX} ${from.y + BOX_HEIGHT / 2} C${middle} ${from.y + BOX_HEIGHT / 2},${middle} ${to.y + BOX_HEIGHT / 2},${endX} ${to.y + BOX_HEIGHT / 2}`;
  let markerKind = 'done';
  if (!isDone) markerKind = 'open';
  if (isRelated) markerKind = 'active';
  return (
    <path
      d={path}
      stroke={markerKind === 'done' ? '#173f35' : '#8a302f'}
      strokeWidth={isRelated ? 2.2 : 1.25}
      strokeDasharray={isDone ? undefined : '4 3'}
      markerEnd={`url(#dep-arrow-${markerKind})`}
      fill="none"
    />
  );
}

/** Retain selection and status outlines while colouring the interior by potential. */
const graphPaint = (selected: boolean, status: Status, heat: ReturnType<typeof mark>) => ({
  fill: heat?.fill ?? colours[status],
  stroke: selected ? '#8a302f' : stroke[status],
  strokeWidth: selected ? 2.5 : 1.25,
  strokeDasharray: status === 'blocked' ? '4 2' : undefined
});
/** Warm fills need dark type even when the ordinary status fill is pine. */
function graphInk(heat: ReturnType<typeof mark>, status: Status) {
  if (heat) return '#17201c';
  return status === 'in flight' ? 'white' : '#17201c';
}

/** Preserve the node title and status while showing a numeric alternative to colour. */
function GraphScore({heat, point, ink}: {heat: ReturnType<typeof mark>; point: Point; ink: string}) {
  return (
    heat && (
      <text x={point.x + BOX_WIDTH - 8} y={point.y + 21} fontSize="11" fontWeight="bold" textAnchor="end" fill={ink}>
        +{heat.value}
      </text>
    )
  );
}
/** Keep the entire coloured box as a keyboard-accessible selection target. */
function graphLink(node: Anchor, point: Point, status: Status, controls: Controls) {
  const heat = mark(controls.heatmap, node.number);
  const ink = graphInk(heat, status);
  const facts = controls.index.facts(node);
  const summary = facts.map((fact) => describeFact(fact)).join('; ');
  const extra = heat ? [summary, heat.label].filter(Boolean).join(', ') : summary;
  const isSelected = controls.selected === node.number;
  const paint = graphPaint(isSelected, status, heat);
  return (
    <a
      key={node.number}
      className="dag-node"
      href={`#anchor-${node.number}`}
      aria-label={[`${node.number} ${node.title}`, status, extra].filter(Boolean).join(', ')}
      aria-current={isSelected ? 'true' : undefined}
      onClick={(event) => {
        event.preventDefault();
        controls.jump(node.number);
      }}
    >
      <rect x={point.x} y={point.y} width={BOX_WIDTH} height={BOX_HEIGHT} {...paint} />
      <text x={point.x + 10} y={point.y + 21} fontSize="11" fontWeight="bold" fill={ink}>
        {node.number} · {status.toUpperCase()}
      </text>
      <text x={point.x + 10} y={point.y + 42} fontSize="11" fill={ink}>
        {node.title.slice(0, 26)}
      </text>
      <GraphScore heat={heat} point={point} ink={ink} />
      {summary && (
        <text x={point.x + 10} y={point.y + 56} fontSize="10" fill={ink}>
          {summary.slice(0, 29)}
        </text>
      )}
      <title>
        {node.title} {extra}
      </title>
    </a>
  );
}

/** Fit the drawing around its boxes, with a margin for self-references. */
function canvasSize(positions: ReadonlyMap<string, Point>) {
  const points = [...positions.values()];
  return {
    width: Math.max(300, ...points.map((point) => point.x + BOX_WIDTH + 24)),
    height: Math.max(120, ...points.map((point) => point.y + BOX_HEIGHT + 24))
  };
}

/** Define one arrowhead for each edge state. */
function Arrowheads() {
  return (
    <defs>
      {(['done', 'open', 'active'] as const).map((kind) => (
        <marker key={kind} id={`dep-arrow-${kind}`} markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">
          <path d="M0,0 L6,3 L0,6Z" fill={kind === 'done' ? '#173f35' : '#8a302f'} />
        </marker>
      ))}
    </defs>
  );
}

/** Draw the edges into one box. An unknown prerequisite has no position and no edge. */
function incomingEdges(node: Anchor, positions: ReadonlyMap<string, Point>, {index, selected}: Controls) {
  const to = positions.get(node.number);
  if (!to) return [];
  return node.requires.flatMap((required) => {
    const from = positions.get(required);
    if (!from) return [];
    return [
      <Edge
        key={`${required}-${node.number}`}
        from={from}
        to={to}
        isSelf={required === node.number}
        isDone={index.complete(required)}
        isRelated={selected === required || selected === node.number}
      />
    ];
  });
}

/** Offer the task menu on tasks only. A phase or step box is a plain link. */
function graphBox(node: Anchor, point: Point, isTask: boolean, controls: Controls) {
  const {index} = controls;
  const status = index.status(node);
  const link = graphLink(node, point, status, controls);
  if (!isTask) return link;
  const sessionId = status === 'in flight' ? index.sessions.get(node.number)?.id : undefined;
  return (
    <TaskMenu key={node.number} number={node.number} sessionId={sessionId}>
      {link}
    </TaskMenu>
  );
}

/** Lay out dependency layers while keeping unknown references out of the graph. */
function Graph({controls}: {controls: Controls}) {
  const {tasks, nodes} = graphAnchors(controls.index);
  const positions = graphPositions(nodes);
  return (
    <div className="dag-wrap">
      <p>Arrows point from a prerequisite to the task it unlocks.</p>
      <div className="dag-legend">
        <span className="tag">Done</span>
        <span className="tag tag--blue">Ready</span>
        <span className="tag tag--running">In flight (Lody)</span>
        <span className="tag tag--blocked-halo">Blocked by Requires</span>
        <span>Solid line = satisfied prerequisite · Dashed line = unmet prerequisite</span>
      </div>
      <figure className="dag-canvas" aria-label="Task dependencies">
        <svg {...canvasSize(positions)}>
          <Arrowheads />
          {nodes.flatMap((node) => incomingEdges(node, positions, controls))}
          {nodes.map((node) => {
            const point = positions.get(node.number);
            return point && graphBox(node, point, tasks.has(node.number), controls);
          })}
        </svg>
      </figure>
    </div>
  );
}
/** Report the entire document even when a filter narrows the visible rows. */
function Totals({index}: {index: Index}) {
  return (
    <div className="kpi-strip">
      {filters
        .slice(1)
        .toReversed()
        .map((status) => (
          <output key={status} className="kpi-pill">
            {index.tasks.filter((t) => index.status(t) === status).length} {status}
          </output>
        ))}
    </div>
  );
}
/**
 * Switch between the ledger, dependencies and source document.
 * @param input Current filters, selection and unmodified export.
 * @returns View controls and the centre pane.
 */
export function Views(input: Input) {
  const {data, controls, mode, choose} = input;
  return (
    <section className="studio-main" aria-label="Roadmap views">
      <div className="view-toolbar">
        <div className="seg-group">
          {modes.map((name) => (
            <button
              className="gist-btn gist-btn--sm"
              type="button"
              key={name}
              aria-pressed={mode === name}
              onClick={() => choose(name)}
            >
              {name}
            </button>
          ))}
        </div>
        <Totals index={controls.index} />
        {mode !== 'Canonical JSON' && controls.heatmap && <HeatControls heatmap={controls.heatmap} />}
        <div hidden={mode === 'Canonical JSON' || !input.pickers}>{input.pickers}</div>
      </div>
      <div className="pane-scroll">
        {mode === 'Structured Ledger' && <Ledger data={data} controls={controls} filters={input} />}
        {mode === 'Dependency Graph (DAG)' && <Graph controls={controls} />}
        {mode === 'Canonical JSON' && (
          <div className="json-wrap">
            <pre className="json-pre">{JSON.stringify(data, null, 2)}</pre>
          </div>
        )}
      </div>
    </section>
  );
}
