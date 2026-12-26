/** @file Render the nested phase, step, task and detail ledger. */
import {mark, type Heatmap} from './use-heatmap';
import {TaskMenu, TaskMenuButton} from './task-actions';
import {PhrasingTable, SemanticTable} from './entry-table';
import type {Anchor, Data, Detail, Entry, Phase, Step, Task} from './format';
import type {Filter, Index, Link, Status} from './model';
import {detailText, entryText, phaseText, showsText, stepText} from './search-text';

export interface Controls {
  heatmap?: Heatmap;
  index: Index;
  selected: string;
  jump: (anchor: string) => void;
  /** Record the selection in history before a native link replaces it. */
  leave?: () => void;
}
interface Filters {
  query: string;
  filter: Filter;
}
const tags = {
  done: ['', 'Done'],
  ready: ['tag--blue', 'Ready'],
  unverified: ['tag--oxide', 'Unverified'],
  blocked: ['tag--oxide', 'Blocked by Requires'],
  'in flight': ['tag--running', 'In flight · Lody']
};
/**
 * Render a consistent task state in the ledger and inspector.
 * @param status Current readiness from the roadmap and session evidence.
 * @returns A text badge independent of colour.
 */
export function Badge({status}: {status: Status}) {
  const [colour, label] = tags[status];
  return <span className={`tag uppercase ${colour}`}>{label}</span>;
}
/**
 * Keep nested structured notes with their parent hypothesis or success criterion.
 * @param entries Labelled notes, prose and tables from Mapsplice.
 * @param isBlock Whether the list sits outside a button and may use block elements.
 * @returns A nested note list.
 */
export function Entries({entries, isBlock = false}: {entries: readonly Entry[]; isBlock?: boolean}) {
  const Box = isBlock ? 'div' : 'span';
  const Table = isBlock ? SemanticTable : PhrasingTable;
  return (
    <Box className="entry-grid">
      {entries.map((entry, i) => (
        <Box className="entry-line" key={`${i}-${entry.value}`}>
          {entry.key && <strong>{entry.key}</strong>}
          {entry.value}
          {entry.table && <Table table={entry.table} />}
          {entry.entries.length > 0 && <Entries entries={entry.entries} isBlock={isBlock} />}
        </Box>
      ))}
    </Box>
  );
}
/** Render one immutable source checkbox as its visible text marker. */
function detailCheckText(item: Detail): string {
  return item.state === 'done' ? '[x]' : '[ ]';
}
/** Preserve nested detail completion and selection without changing task totals. */
function Details({items, controls}: {items: readonly Detail[]; controls: Controls}) {
  if (items.length === 0) return null;
  return (
    <ul className="detail-list">
      {items.map((item, i) => {
        const number = item.number;
        return (
          <li
            className={item.state === 'done' ? 'detail-item is-done' : 'detail-item'}
            id={number === null ? undefined : `anchor-${number}`}
            key={number ?? `${i}-${item.title}`}
          >
            {number === null ? (
              `${detailCheckText(item)} ${item.title}`
            ) : (
              <button
                type="button"
                className="detail-title"
                aria-pressed={controls.selected === number}
                onClick={() => controls.jump(number)}
              >
                <span className="mono">
                  {detailCheckText(item)} {number}
                </span>{' '}
                {item.title}
              </button>
            )}
            <Requirements node={item} controls={controls} />
            <Details items={item.details} controls={controls} />
          </li>
        );
      })}
    </ul>
  );
}
/** Jump to the prerequisite without selecting the dependent task. */
function Requirements({node, controls}: {node: Pick<Anchor, 'requires'>; controls: Controls}) {
  return node.requires.map((n) => {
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
/** Only an active task can offer a session destination. */
function linkedSession(status: Status, link?: Link) {
  return status === 'in flight' ? link?.id : undefined;
}
/** The title button covers the row, with separate targets for prerequisites. */
function Row({task, controls}: {task: Task; controls: Controls}) {
  const {index, selected, jump} = controls;
  const n = task.number;
  const link = index.sessions.get(n);
  const done = index.complete(n);
  const status = index.status(task);
  const heat = mark(controls.heatmap, n);
  const tint = heat ? {style: {background: heat.fill}, 'data-heat': heat.value} : {};
  return (
    <TaskMenu number={n} sessionId={linkedSession(status, link)}>
      <div
        {...tint}
        id={`anchor-${n}`}
        className={`task-row ${done ? 'is-done' : ''} ${selected === n ? 'is-selected' : ''}`}
      >
        <input type="checkbox" className="task-check" aria-label={`Task ${n} complete`} checked={done} disabled />
        <div className="task-main">
          <button type="button" className="task-title-line" aria-pressed={selected === n} onClick={() => jump(n)}>
            <span className="anchor-code">{n}</span> <span className="task-title">{task.title}</span>
          </button>
          <div className="task-meta">
            <TaskMenuButton number={n} />
            <Badge status={status} />
            {heat && <span className="unlock-value">{heat.label}</span>}
            {index.facts(task).map((f) => (
              <button
                type="button"
                className="tag"
                key={f.label}
                onClick={() => jump(n)}
                title="Inspect external prerequisites"
              >
                {f.label} · {f.open.length > 0 ? `${f.open.length} open` : f.state}
              </button>
            ))}
            <Requirements node={task} controls={controls} />
            {link && (
              <button type="button" className="session-chip" onClick={() => jump(n)}>
                {link.coderabbit && <img src="/coderabbit-rabbit.svg" width="14" height="14" alt="CodeRabbit" />}
                {link.pr} · {link.stage}
              </button>
            )}
          </div>
          <Details items={task.details} controls={controls} />
        </div>
      </div>
    </TaskMenu>
  );
}
/** Include the parent headings in search so a section match retains its tasks. */
function matches(task: Task, {step, phase}: {step: Step; phase: Phase}, index: Index, {filter, query}: Filters) {
  if (filter !== 'all' && filter !== index.status(task)) return false;
  const own = [task.number, task.title, ...entryText(task.entries), ...detailText(task.details)];
  return showsText([...phaseText(phase), ...stepText(step), ...own], query);
}
/** Keep a section that has notes but no tasks. It has no status, so any status filter hides it. */
function showsNotes(section: Step | Phase, texts: readonly string[], {filter, query}: Filters) {
  const hasNotes = section.entries.length + section.trailing.length > 0;
  return filter === 'all' && hasNotes && showsText(texts, query);
}
/** Select the steps to show, each with its matching tasks. A step without tasks shows only its notes. */
function visibleSteps(phase: Phase, index: Index, filters: Filters) {
  return phase.steps.flatMap((step) => {
    const tasks = step.tasks.filter((task) => matches(task, {step, phase}, index, filters));
    const isShown =
      step.tasks.length > 0 ? tasks.length > 0 : showsNotes(step, [...phaseText(phase), ...stepText(step)], filters);
    return isShown ? [{step, tasks}] : [];
  });
}
/** Show a phase for any step that matches. Without one, show it only if it has notes and no tasks. */
function isPhaseShown(phase: Phase, steps: readonly unknown[], filters: Filters) {
  if (steps.length > 0) return true;
  return phase.steps.every((step) => step.tasks.length === 0) && showsNotes(phase, phaseText(phase), filters);
}
/** Show content written after a step's tasks or a phase's steps, such as deferred scope. */
function Trailing({entries}: {entries: readonly Entry[]}) {
  if (entries.length === 0) return null;
  return (
    <div className="entry-trailing">
      <Entries entries={entries} isBlock />
    </div>
  );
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
      <Trailing entries={step.trailing} />
    </section>
  );
}
/** Keep phase-level evidence above the matching step groups, or alone when the phase has no tasks. */
function PhaseBlock({phase, controls, filters}: {phase: Phase; controls: Controls; filters: Filters}) {
  const {done, total} = controls.index.counts(phase.number);
  const steps = visibleSteps(phase, controls.index, filters);
  if (!isPhaseShown(phase, steps, filters)) return null;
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
      <Trailing entries={phase.trailing} />
    </section>
  );
}
/**
 * Present all matching phases in canonical order.
 * @param data Verified document.
 * @param controls Selection and navigation actions.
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
