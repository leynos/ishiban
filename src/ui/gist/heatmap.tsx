/** @file Shared heat scale, ranking controls and portfolio evidence for both roadmap views. */
import {createContext, useContext} from 'react';
import {pinSelection} from './navigation';
import {Schema as S} from 'effect';
import {useChoice} from './preferences';
import type {Index} from './model';
import type {Scope} from './revisions';
import {outlooks, unlocks, type Portfolio} from './unlocks';

const explanation = {
  Immediate: 'Counts tasks that become ready after this one completion.',
  Ambitious: 'Adds later work if each newly available task is completed in turn.',
  Ikarean: 'Adds shared work at half credit per outside blocker. Later tasks inherit the lowest incoming credit.'
};
const scale = [
  {min: 5, label: '5+', fill: '#ed8966'},
  {min: 2, label: '2+', fill: '#f7b966'},
  {min: 1, label: '1+', fill: '#f8dc90'},
  {min: 0, label: '>0', fill: '#fff1cd'}
];
const format = new Intl.NumberFormat('en', {maximumFractionDigits: 2});
/** Avoid rounding a positive score to zero. */
function points(score: number) {
  if (score > 0 && score < 0.01) return '<0.01';
  return format.format(score);
}

/** Persist the overlay separately from the selected view, for example while opening the DAG.
 * @param scope Current project and workspace.
 * @param index Verified local and upstream evidence.
 * @param releases Immutable upstream selections.
 * @returns Toggle, outlook and optional portfolio calculation.
 */
export function useHeatmap(
  scope: (Scope & {portfolio?: Portfolio}) | undefined,
  index: Index,
  releases: readonly string[]
) {
  const [enabled, toggle] = useChoice(scope, 'heatmap', S.Boolean, false);
  const [outlook, choose] = useChoice(scope, 'outlook', S.Literals(outlooks), 'Immediate');
  const active = enabled ? scope : undefined;
  const result = active ? unlocks(active, index, outlook, releases) : undefined;
  return {enabled, toggle, outlook, choose, result};
}
export type Heatmap = ReturnType<typeof useHeatmap>;

/** Return the same numeric label and fill for a task in the ledger and DAG.
 * @param heatmap Current overlay.
 * @param number Local task anchor.
 * @returns A heat mark for a positive score, otherwise undefined.
 */
export function mark(heatmap: Heatmap | undefined, number: string) {
  const result = heatmap?.result;
  const impact = result?.scores.get(`${result.repository}/${number}`);
  if (!impact?.score) return;
  const fill = scale.find((band) => impact.score >= band.min)?.fill;
  const value = points(impact.score);
  return {
    fill,
    value,
    label: `Unlock potential ${value} · ${impact.immediate.length} immediate · ${impact.later.length} later`
  };
}

/** Offer one shared overlay in both interactive modes.
 * @param heatmap Controls and active ranking.
 * @returns Toggle, ranking choice and colour key.
 */
export function HeatControls({heatmap}: {heatmap: Heatmap}) {
  const {enabled, toggle, choose, result, outlook} = heatmap;
  return (
    <div className="unlock-controls">
      <button className="gist-btn gist-btn--sm" type="button" aria-pressed={enabled} onClick={() => toggle(!enabled)}>
        Unlock potential
      </button>
      {result && (
        <>
          <select
            aria-label="Unlock outlook"
            value={outlook}
            onChange={(e) => choose(outlooks[e.target.selectedIndex] ?? 'Immediate')}
          >
            {outlooks.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
          <span className="unlock-scale">
            {scale.toReversed().map((band) => (
              <span key={band.min} style={{background: band.fill}}>
                {band.label}
              </span>
            ))}
          </span>
          <span className="unlock-coverage">{`Roadmaps · ${result.coverage}`}</span>
        </>
      )}
    </div>
  );
}

const RememberOrigin = createContext<() => void>(() => {});

/** Reuse the roadmap's qualified links in both the shortlist and the inspector. */
function Destination({id, score}: {id: string; score?: number | undefined}) {
  const remember = useContext(RememberOrigin);
  return (
    <a href={`#${id}`} onClick={remember}>
      {id}
      {score !== undefined && <b>{points(score)}</b>}
    </a>
  );
}

/** Keep long dependency lists collapsed until the operator requests them. */
function Targets({label, ids}: {label: string; ids: readonly {id: string; credit?: number}[]}) {
  if (ids.length === 0) return null;
  return (
    <details>
      <summary>{`${label} · ${ids.length}`}</summary>
      {ids.map((entry) => (
        <Destination key={entry.id} id={entry.id} score={entry.credit} />
      ))}
    </details>
  );
}

/** Explain each score and offer links to the highest-impact work across projects.
 * @param result Portfolio results for the chosen outlook.
 * @param selected Current task or structural anchor.
 * @returns Direct, conditional and shared dependencies, followed by the shortlist.
 */
export function HeatInspector({result, selected}: {result: ReturnType<typeof unlocks> | undefined; selected: string}) {
  if (!result) return null;
  const impact = result.scores.get(`${result.repository}/${selected}`);
  return (
    <RememberOrigin.Provider value={() => pinSelection(result.repository, selected)}>
      <section className="insp-section unlock-inspector">
        <h3 className="eyebrow">Unlock potential · {result.outlook}</h3>
        {impact && (
          <strong>
            {points(impact.score)} points · {impact.immediate.length} immediate · {impact.later.length} later
          </strong>
        )}
        <p>{explanation[result.outlook]}</p>
        {impact && (
          <>
            <Targets label="Immediately ready" ids={impact.immediate.map((id) => ({id}))} />
            <Targets label="Later in the chain" ids={impact.later.map((id) => ({id}))} />
            <Targets label="Tasks with other blockers" ids={impact.shared} />
          </>
        )}
        <h3 className="eyebrow">Portfolio leaders</h3>
        <p>
          Ready and in-flight tasks only. Other roadmaps use cached default branches. Unverified requirements are
          excluded.
        </p>
        {result.leaders.map(([id, item]) => (
          <Destination key={id} id={id} score={item.score} />
        ))}
        {result.leaders.length === 0 && <p>No verified unlocks for this outlook.</p>}
      </section>
    </RememberOrigin.Provider>
  );
}
