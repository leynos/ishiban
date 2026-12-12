/** @file Switch between the hierarchical ledger, dependency diagram and canonical source. */
import {Ledger, type Controls} from './ledger';
import {filters, type Data, type Filter, type Index} from './model';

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
/** Lay out each task once, leaving a channel for prerequisite arrows. */
function Graph({controls}: {controls: Controls}) {
  const {index, jump} = controls;
  const position = new Map(index.tasks.map((task, i) => [task.number, i * 58 + 30]));
  return (
    <div className="dag-wrap">
      <p>Arrows point from a prerequisite to the task it unlocks.</p>
      <div className="dag-canvas">
        <svg width="690" height={index.tasks.length * 58 + 10} role="img" aria-label="Task dependencies">
          <defs>
            <marker id="dep-arrow" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto">
              <path d="M0,0 L6,3 L0,6Z" fill="#59635b" />
            </marker>
          </defs>
          {index.tasks.map((task, i) => {
            const y = i * 58 + 30;
            const status = index.status(task);
            return (
              <g key={task.number}>
                {task.requires.map((n) => (
                  <Edge key={n} from={position.get(n)} to={y} />
                ))}
                <a
                  href={`#anchor-${task.number}`}
                  onClick={(event) => {
                    event.preventDefault();
                    jump(task.number);
                  }}
                >
                  <rect x="135" y={y - 22} width="540" height="44" fill={colours[status]} stroke="#59635b" />
                  <text x="146" y={y + 4} fontSize="12" fill={status === 'in flight' ? 'white' : '#17201c'}>
                    {task.number} · {task.title.slice(0, 61)} · {status}
                  </text>
                  <title>{task.title}</title>
                </a>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
/** Unknown and section references remain inspectable in the ledger. */
function Edge({from, to}: {from: number | undefined; to: number}) {
  if (from === undefined) return null;
  const bend = Math.max(8, 116 - Math.abs(from - to) / 6);
  return (
    <path d={`M135 ${from - 5} H${bend} V${to + 5} H135`} stroke="#59635b" markerEnd="url(#dep-arrow)" fill="none" />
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
