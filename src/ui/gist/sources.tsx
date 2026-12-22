/** @file Keep a workspace-scoped progress index of visited or explicitly checked repositories. */
import {useChoice} from './preferences';
import {categories, type Category} from './navigation';
import {Schema as S} from 'effect';
import {useEffect, useState} from 'react';
import {ExportSchema, type Data} from './format';
import {indexRoadmap, progress} from './model';
import {sampleLinks, samples} from './samples';

const Documents = S.NullOr(S.Array(S.String));
export const Document = S.Struct({
  repository: S.String,
  workspaceId: S.String,
  path: S.Literals(['docs/roadmap.md', 'roadmap.md']),
  export: S.optional(S.Unknown),
  oid: S.String,
  commitOid: S.optionalKey(S.String),
  documents: S.optionalKey(Documents),
  markdown: S.String,
  freshness: S.String
});
export const decodeExport = S.decodeUnknownOption(ExportSchema);
/** Summarize completed tasks across all phases. */
function summary(data: Data) {
  const count = progress(data.phases.flatMap((p) => p.steps.flatMap((s) => s.tasks)));
  return `${count.done}/${count.total} · ${count.percent}%`;
}
/** Samples have no collector rows. Use their bundled session links for the same priority order. */
function sampleCategory(name: string, data: Data): Category | undefined {
  const index = indexRoadmap(data, sampleLinks(name) ?? new Map());
  const statuses = new Set(index.tasks.map(index.status));
  if (statuses.has('ready')) return 'Ready';
  if (statuses.has('in flight')) return 'In flight';
  if (statuses.has('unverified') || statuses.size === 0) return;
  return statuses.has('blocked') ? 'Blocked' : 'Complete';
}
const demoCounts = new Map<string, string>();
const demoStates = new Map<string, Category | undefined>();
for (const [name, sample] of samples) {
  const data = S.decodeUnknownSync(ExportSchema)(sample.data);
  demoCounts.set(name, summary(data));
  demoStates.set(name, sampleCategory(name, data));
}
interface Scope {
  states?: ReadonlyMap<string, Category | undefined>;
  repository: string;
  workspace: string;
  isDemo: boolean;
  options: string[];
  cachedProgress?: ReadonlyMap<string, string>;
  setChoice: (name: string) => void;
}
/** List the visible repositories, and say why the current one is missing. */
function RepositorySelect({
  visible,
  repository,
  counts,
  choose
}: {
  visible: readonly string[];
  repository: string;
  counts: ReadonlyMap<string, string>;
  choose: (name: string) => void;
}) {
  const isSelected = visible.includes(repository);
  return (
    <>
      <label htmlFor="gist-repository" className="eyebrow">
        Repository
      </label>
      <select
        className="field-select"
        id="gist-repository"
        value={isSelected ? repository : ''}
        onChange={(e) => choose(e.target.value)}
      >
        {!isSelected && (
          <option disabled value="">
            {visible.length > 0 ? 'Current project hidden' : 'No matching roadmaps'}
          </option>
        )}
        {visible.map((name) => (
          <option key={name} value={name}>{`${name} · ${counts.get(name) ?? 'Open roadmap'}`}</option>
        ))}
      </select>
    </>
  );
}
/** Hide whole categories of roadmap from the picker. */
function CategoryFilters({hidden, hide}: {hidden: readonly Category[]; hide: (next: Category[]) => void}) {
  return (
    <fieldset className="filter-pills repo-filters">
      <legend className="eyebrow">Hide roadmaps</legend>
      {categories.map((label) => (
        <button
          type="button"
          className="gist-btn gist-btn--sm"
          key={label}
          aria-pressed={hidden.includes(label)}
          onClick={() => hide(hidden.includes(label) ? hidden.filter((item) => item !== label) : [...hidden, label])}
        >
          {label}
        </button>
      ))}
    </fieldset>
  );
}
/** Remember the progress of each roadmap opened on this page. */
function useSeen(repository: string, data: Data | undefined) {
  const [seen, update] = useState(() => new Map<string, string>());
  useEffect(() => {
    if (data) update((old) => new Map(old).set(repository, summary(data)));
  }, [repository, data]);
  return seen;
}
/**
 * Track completed and total tasks for each opened roadmap in this workspace.
 * @param context Workspace and linked repositories.
 * @param data Current verified document, when available.
 * @returns The catalogue controls, including cached progress.
 */
export function usePicker(context: Scope, data: Data | undefined) {
  const {repository, isDemo, setChoice} = context;
  const seen = useSeen(repository, data);
  const counts = isDemo ? demoCounts : new Map([...(context.cachedProgress ?? []), ...seen]);
  const states = isDemo ? demoStates : context.states;
  const [hidden, setHidden] = useChoice(context, 'hidden', S.Array(S.Literals(categories)), []);
  const visible = context.options.filter((name) => {
    const state = states?.get(name);
    return !state || !hidden.includes(state);
  });
  return (
    <>
      <RepositorySelect {...{visible, repository, counts}} choose={setChoice} />
      <CategoryFilters hidden={hidden} hide={setHidden} />
      <details>
        <summary>Repository progress ({counts.size})</summary>
        <div className="repo-progress">
          {[...counts].map(([name, value]) => (
            <button type="button" className="step-link" key={name} onClick={() => setChoice(name)}>
              <span>{name}</span>
              <span>{value}</span>
            </button>
          ))}
        </div>
      </details>
    </>
  );
}
