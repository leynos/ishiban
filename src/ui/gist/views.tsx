/** @file Switch between the hierarchical ledger, dependency diagram and canonical source. */
import {Ledger, type Controls} from './ledger';
import {filters, type Data, type Filter, type Index, type Status, type Task} from './model';

const modes = ['Structured Ledger', 'Dependency Graph (DAG)', 'Canonical JSON (v2)'] as const;
export type Mode = (typeof modes)[number];
interface Input {
  mode: Mode;
  choose: (mode: Mode) => void;
  data: Data;
  controls: Controls;
  query: string;
  filter: Filter;
}
const colours = {'in flight': '#173f35', done: '#dce5da', blocked: '#f0dfbb', ready: '#d9e3e7'};
const stroke = {'in flight': '#173f35', done: '#71816f', blocked: '#8a302f', ready: '#304c5b'};
const BOX_WIDTH = 196;
const BOX_HEIGHT = 62;
const COLUMN_WIDTH = 236;
const ROW_HEIGHT = 84;
const SELF_LOOP_OUTSET = 20;
type Point = {x: number; y: number};

/** Index only prerequisites present in this graph; unknown anchors cannot block a task. */
function dependencyIndex(tasks: readonly Task[]) {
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
  tasks: readonly Task[],
  remaining: ReadonlyMap<string, number>,
  depths: Map<string, number>
): void {
  for (const task of tasks) {
    if ((remaining.get(task.number) ?? 0) > 0) depths.set(task.number, 0);
  }
}

/** Assign longest-path layers in linear time, leaving cycles in the first layer. */
function graphDepths(tasks: readonly Task[]): Map<string, number> {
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
function graphPositions(tasks: readonly Task[]): Map<string, Point> {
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

/** Keep the entire coloured box as a keyboard-accessible selection target. */
function GraphNode({task, point, status, controls}: {task: Task; point: Point; status: Status; controls: Controls}) {
  const isSelected = controls.selected === task.number;
  return (
    <a
      className="dag-node"
      href={`#anchor-${task.number}`}
      aria-label={`${task.number} ${task.title}, ${status}`}
      aria-current={isSelected ? 'true' : undefined}
      onClick={(event) => {
        event.preventDefault();
        controls.jump(task.number);
      }}
    >
      <rect
        x={point.x}
        y={point.y}
        width={BOX_WIDTH}
        height={BOX_HEIGHT}
        fill={colours[status]}
        stroke={isSelected ? '#8a302f' : stroke[status]}
        strokeWidth={isSelected ? 2.5 : 1.25}
        strokeDasharray={status === 'blocked' ? '4 2' : undefined}
      />
      <text
        x={point.x + 10}
        y={point.y + 21}
        fontSize="11"
        fontWeight="bold"
        fill={status === 'in flight' ? 'white' : '#17201c'}
      >
        {task.number} · {status.toUpperCase()}
      </text>
      <text x={point.x + 10} y={point.y + 42} fontSize="11" fill={status === 'in flight' ? 'white' : '#17201c'}>
        {task.title.slice(0, 26)}
      </text>
      <title>{task.title}</title>
    </a>
  );
}

/** Lay out dependency layers while keeping unknown references out of the graph. */
function Graph({controls}: {controls: Controls}) {
  const {index} = controls;
  const positions = graphPositions(index.tasks);
  let width = 300;
  let height = 120;
  for (const point of positions.values()) {
    width = Math.max(width, point.x + BOX_WIDTH + 24);
    height = Math.max(height, point.y + BOX_HEIGHT + 24);
  }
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
        <svg width={width} height={height}>
          <defs>
            {(['done', 'open', 'active'] as const).map((kind) => (
              <marker
                key={kind}
                id={`dep-arrow-${kind}`}
                markerWidth="7"
                markerHeight="7"
                refX="6"
                refY="3"
                orient="auto"
              >
                <path d="M0,0 L6,3 L0,6Z" fill={kind === 'done' ? '#173f35' : '#8a302f'} />
              </marker>
            ))}
          </defs>
          {index.tasks.flatMap((task) =>
            task.requires.flatMap((required) => {
              const from = positions.get(required);
              const to = positions.get(task.number);
              if (from === undefined) return [];
              if (to === undefined) return [];
              return [
                <Edge
                  key={`${required}-${task.number}`}
                  from={from}
                  to={to}
                  isSelf={required === task.number}
                  isDone={index.complete(required)}
                  isRelated={controls.selected === required || controls.selected === task.number}
                />
              ];
            })
          )}
          {index.tasks.map((task) => {
            const point = positions.get(task.number);
            return (
              point && (
                <GraphNode
                  key={task.number}
                  task={task}
                  point={point}
                  status={index.status(task)}
                  controls={controls}
                />
              )
            );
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
      </div>
      <div className="pane-scroll">
        {mode === 'Structured Ledger' && <Ledger data={data} controls={controls} filters={input} />}
        {mode === 'Dependency Graph (DAG)' && <Graph controls={controls} />}
        {mode === 'Canonical JSON (v2)' && (
          <div className="json-wrap">
            <pre className="json-pre">{JSON.stringify(data, null, 2)}</pre>
          </div>
        )}
      </div>
    </section>
  );
}
