/** @file Render the nested phase, step, task and detail ledger with local simulation. */
import type {Anchor, Data, Filter, Index, Phase, Status, Step, Task} from './model';

export interface Controls {
  index: Index;
  selected: string;
  jump: (anchor: string) => void;
  toggle: (anchor: string) => void;
}
interface Filters {
  query: string;
  filter: Filter;
}
const tags = {
  done: ['', 'Done'],
  ready: ['tag--blue', 'Ready'],
  blocked: ['tag--oxide', 'Blocked by Requires'],
  'in flight': ['tag--running', 'In flight · Lody']
};
/**
 * Render a consistent task state in the ledger and inspector.
 * @param status Current readiness after local overrides.
 * @returns A text badge independent of colour.
 */
export function Badge({status}: {status: Status}) {
  const [colour, label] = tags[status];
  return <span className={`tag uppercase ${colour}`}>{label}</span>;
}
/**
 * Keep nested structured notes with their parent hypothesis or success criterion.
 * @param entries Labelled notes and prose from Mapsplice.
 * @returns A nested note list.
 */
export function Entries({entries}: {entries: Anchor['entries']}) {
  return (
    <span className="entry-grid">
      {entries.map((entry, i) => (
        <span className="entry-line" key={`${i}-${entry.value}`}>
          {entry.key && <strong>{entry.key}</strong>}
          {entry.value}
          {entry.entries.length > 0 && <Entries entries={entry.entries} />}
        </span>
      ))}
    </span>
  );
}
/** Preserve numbered and unnumbered details without creating new top-level counts. */
function Details({items}: {items: Task['details']}) {
  if (items.length === 0) return null;
  return (
    <ul className="detail-list">
      {items.map((item, i) => (
        <li
          className={item.state === 'done' ? 'detail-item is-done' : 'detail-item'}
          key={item.number ?? `${i}-${item.title}`}
        >
          <span className="mono">
            {item.state === 'done' ? '[x]' : '[ ]'} {item.number}
          </span>{' '}
          {item.title}
          <Details items={item.details} />
        </li>
      ))}
    </ul>
  );
}
/** Jump to the prerequisite without toggling the dependent task. */
function Requirements({task, controls}: {task: Task; controls: Controls}) {
  return task.requires.map((n) => {
    const met = controls.index.complete(n);
    return (
      <button
        type="button"
        key={n}
        disabled={!controls.index.nodes.has(n)}
        className={met ? 'req-chip is-met' : 'req-chip'}
        onClick={() => controls.jump(n)}
      >
        {met ? '✓' : '✕'} Requires {n}
      </button>
    );
  });
}
/** Keep simulation controls independent of selection for keyboard users. */
function Row({task, controls}: {task: Task; controls: Controls}) {
  const {index, selected, jump, toggle} = controls;
  const n = task.number;
  const link = index.sessions.get(n);
  const done = index.complete(n);
  return (
    <div id={`anchor-${n}`} className={`task-row ${done ? 'is-done' : ''} ${selected === n ? 'is-selected' : ''}`}>
      <input
        type="checkbox"
        className="task-check"
        aria-label={`Simulate toggling task ${n}`}
        checked={done}
        onChange={() => toggle(n)}
      />
      <div className="task-main">
        <button type="button" className="task-title-line" aria-pressed={selected === n} onClick={() => jump(n)}>
          <span className="anchor-code">{n}</span> <span className="task-title">{task.title}</span>
        </button>
        <div className="task-meta">
          <Badge status={index.status(task)} />
          <Requirements task={task} controls={controls} />
          {link && (
            <button type="button" className="session-chip" onClick={() => jump(n)}>
              {link.coderabbit && <img src="/coderabbit-rabbit.svg" width="14" height="14" alt="CodeRabbit" />}
              {link.pr} · {link.stage}
            </button>
          )}
        </div>
        <Details items={task.details} />
      </div>
    </div>
  );
}
/** Include the parent headings in search so a section match retains its tasks. */
function matches(task: Task, {step, phase}: {step: Step; phase: Phase}, index: Index, {filter, query}: Filters) {
  if (filter !== 'all' && filter !== index.status(task)) return false;
  if (!query) return true;
  const source = [
    phase.title,
    step.title,
    step.question,
    task.number,
    task.title,
    ...phase.entries,
    ...step.entries,
    ...task.entries,
    ...task.details
  ];
  return JSON.stringify(source).toLowerCase().includes(query.toLowerCase());
}
/** Render all visible tasks with their original step total. */
function StepBlock({step, tasks, controls}: {step: Step; tasks: readonly Task[]; controls: Controls}) {
  const {done, total} = controls.index.counts(step.number);
  return (
    <section className="step-block" id={`anchor-${step.number}`}>
      <button
        type="button"
        className="step-head"
        aria-pressed={controls.selected === step.number}
        onClick={() => controls.jump(step.number)}
      >
        <span className="step-head__row">
          <span className="step-head__title">
            <span className="anchor-code">{step.number}</span> {step.title}
          </span>
          <span className="mono">
            {done}/{total} tasks
          </span>
        </span>
        {step.question && <em className="step-question">Question: {step.question}</em>}
        {step.entries.length > 0 && <Entries entries={step.entries} />}
      </button>
      {tasks.map((task) => (
        <Row key={task.number} {...{task, controls}} />
      ))}
    </section>
  );
}
/** Keep phase-level evidence above the matching step groups. */
function PhaseBlock({phase, controls, filters}: {phase: Phase; controls: Controls; filters: Filters}) {
  const {done, total} = controls.index.counts(phase.number);
  const steps = phase.steps
    .map((step) => ({step, tasks: step.tasks.filter((t) => matches(t, {step, phase}, controls.index, filters))}))
    .filter((s) => s.tasks.length);
  if (steps.length === 0) return null;
  return (
    <section className="phase-card" id={`anchor-${phase.number}`}>
      <button
        type="button"
        className="phase-card__head"
        aria-pressed={controls.selected === phase.number}
        onClick={() => controls.jump(phase.number)}
      >
        <span>
          <b className="eyebrow eyebrow--pine">Phase {phase.number}</b>
          <span className="phase-card__title">{phase.title}</span>
          <Entries entries={phase.entries} />
        </span>
        <span className="mono whitespace-nowrap">
          {done}/{total} complete
          {phase.requires.length > 0 && <code className="block">{`Requires ${phase.requires.join(', ')}`}</code>}
        </span>
      </button>
      {steps.map(({step, tasks}) => (
        <StepBlock key={step.number} {...{step, tasks, controls}} />
      ))}
    </section>
  );
}
/**
 * Present all matching phases in canonical order.
 * @param data Verified document.
 * @param controls Selection and local completion actions.
 * @param filters Search and readiness predicates.
 * @returns The navigable roadmap.
 */
export function Ledger({data, controls, filters}: {data: Data; controls: Controls; filters: Filters}) {
  return (
    <div className="ledger-body">
      {data.phases.map((phase) => (
        <PhaseBlock key={phase.number} {...{phase, controls, filters}} />
      ))}
      <div className="empty-state only:block hidden">No tasks match these filters.</div>
    </div>
  );
}
