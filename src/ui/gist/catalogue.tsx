/** @file Show source progress per repository, then phase and step completion. */
import type {ReactNode} from 'react';
import {filters, type Filter, type Phase, type Index, type progress} from './model';

type Count = ReturnType<typeof progress>;
/** Keep the numerical fraction accessible alongside each progress bar. */
function Meter({count}: {count: Count}) {
  return (
    <span className="progress-track">
      <span className="progress-fill block" style={{width: `${count.percent}%`}} />
    </span>
  );
}
interface Props {
  index: Index;
  phases: readonly Phase[];
  select: (n: string) => void;
  query: string;
  search: (text: string) => void;
  filter: Filter;
  setFilter: (f: Filter) => void;
  source: ReactNode;
  reset: () => void;
  simulated: boolean;
}
/** Display every phase even if the current filter hides some tasks. */
function PhaseNav({phase, index, select}: {phase: Phase; index: Index; select: (n: string) => void}) {
  const count = index.counts(phase.number);
  return (
    <>
      <button type="button" className="phase-nav-item" onClick={() => select(phase.number)}>
        <span className="phase-nav-item__top">
          <b>PHASE {phase.number}</b>
          <output>{fraction(count)}</output>
        </span>
        <span className="phase-nav-item__title">{phase.title}</span>
        <Meter count={count} />
      </button>
      {phase.steps.map((step) => {
        const {done, total} = index.counts(step.number);
        return (
          <button type="button" key={step.number} className="step-link" onClick={() => select(step.number)}>
            <span>{`${step.number} ${step.title}`}</span>
            <span className="mono">
              {done}/{total}
            </span>
          </button>
        );
      })}
    </>
  );
}
/**
 * Present progress and local controls independently of the task list.
 * @param props Repository picker, phase totals and view controls.
 * @returns The left navigation rail.
 */
export function Catalogue(props: Props) {
  const count = props.index.overall;
  return (
    <aside className="studio-rail" aria-label="Roadmap catalogue">
      <div className="pane-bar">
        <span>{props.simulated ? 'Simulation' : 'Roadmap catalogue'}</span>
        <output>{fraction(count)}</output>
      </div>
      <div className="rail-controls">
        <Meter count={count} />
        {props.simulated && (
          <button className="gist-btn" type="button" onClick={props.reset}>
            Reset simulation
          </button>
        )}
        {props.source}
        <input
          className="field-input"
          placeholder="Filter anchor, title, hypothesis…"
          aria-label="Filter roadmap items"
          type="search"
          value={props.query}
          onChange={(e) => props.search(e.target.value)}
        />
        <div className="filter-pills">
          {filters.map((f) => (
            <button
              key={f}
              type="button"
              aria-pressed={props.filter === f}
              onClick={() => props.setFilter(f)}
              className="gist-btn gist-btn--sm capitalize"
            >
              {f}
            </button>
          ))}
        </div>
      </div>
      <div className="pane-scroll">
        {props.phases.map((phase) => (
          <PhaseNav key={phase.number} phase={phase} index={props.index} select={props.select} />
        ))}
      </div>
    </aside>
  );
}

/** Use the same source denominator at each scale. */
function fraction(count: Count) {
  return `${count.done}/${count.total} · ${count.percent}%`;
}
