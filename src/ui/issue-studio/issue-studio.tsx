/** @file Workspace-scoped, read-only Issue Studio with isolated demonstration data. */
import {useEffect, useRef, useState} from 'react';
import {useRead} from '../use-studio-read';
import {SnapshotSchema} from '../../contracts';
import {Catalogues, Detail, Issues, Repositories, readStudio, type Issue} from '../../studio-contracts';
import {commandParents} from './command-parents';
import type {ComposerMemory} from './composer-memory';
import {demoCatalogue, demoRepo, demoIssues} from './issue-studio-demo';
import {IssueComposer} from './issue-composer';
import {samples} from '../gist/model';
import type {PageState} from '../gist/workspace';
import {Roadmap, type FallbackMemory} from './roadmap-page';
interface Props {
  roadmap?: boolean;
  isDemo: boolean;
  workspaceSlug: string;
  memory: ComposerMemory;
}
interface IssueScope {
  repository: string;
  refresh: boolean;
  isDemo: boolean;
}
interface DetailScope {
  repository: string;
  refresh: boolean;
  signal: AbortSignal;
}
/** A response for another issue cannot contribute text to the current draft. */
async function loadDetails(
  {repository, numbers, refresh, signal}: DetailScope & {numbers: number[]},
  accept: (issue: Issue) => void,
  warn: (warning: string) => void
) {
  for (const number of numbers) {
    const result = await readDetail({repository, number, refresh, signal});
    if (signal.aborted) return;
    if (result) accept(result.issue);
    warn(result ? detailWarning(result) : 'Issue detail unavailable · using issue summaries');
  }
}
/** Say when a draft rests on a failed refresh or on an issue closed since the list was read. */
function detailWarning({issue, errorCategory}: typeof Detail.Type) {
  const closed = issue.state === 'closed' && `Issue #${String(issue.issueNumber)} is closed`;
  return [errorCategory, closed].filter(Boolean).join(' · ');
}
/** Read one issue and reject mismatched identities. */
async function readDetail({repository, number, refresh, signal}: DetailScope & {number: number}) {
  const query = new URLSearchParams({repo: repository, number: String(number)});
  if (refresh) query.set('refresh', '1');
  try {
    const frame = await readStudio(`/api/v1/studio/issue?${query.toString()}`, Detail, signal);
    if (frame.issue.repository === repository && frame.issue.issueNumber === number) return frame;
  } catch {
    return;
  }
  return;
}
/** Fetch details serially for checked issues only, retaining summaries on partial failure. */
function useDetails({repository, numbers, refresh}: {repository: string; numbers: number[]; refresh: boolean}) {
  const [details, setDetails] = useState(new Map<number, Issue>());
  const [warning, setWarning] = useState('');
  const needsRefresh = useRef(refresh);
  useEffect(() => {
    if (!repository) return;
    const control = new AbortController();
    setWarning('');
    void loadDetails(
      {repository, numbers, refresh: needsRefresh.current, signal: control.signal},
      (issue) => {
        setDetails((current) => new Map(current).set(issue.issueNumber, issue));
      },
      (message) => {
        if (message) setWarning(message);
      }
    ).then(() => {
      // An aborted read has not refreshed anything, so its successor keeps the flag.
      if (!control.signal.aborted && numbers.length > 0) needsRefresh.current = false;
    });
    return () => control.abort();
  }, [repository, numbers]);
  return {details, warning};
}
type IssueScope = Pick<LedgerProps, 'repository' | 'refresh' | 'isDemo'>;
interface LedgerProps extends Props {
  repository: string;
  refresh: boolean;
  catalogue: typeof Catalogues.Type | undefined;
  snapshot: typeof SnapshotSchema.Type | undefined;
  notice: string;
}
/** Validate each summary before presenting a repository. */
function issueRows(frame: typeof Issues.Type | undefined, scope: IssueScope) {
  if (scope.isDemo) return demoIssues;
  if (frame?.repository !== scope.repository) return;
  if (!frame.issues.every((item) => item.repository === scope.repository)) return;
  return frame.issues.map((item) => ({...item, coderabbitPromptMarkdown: null}));
}
/** Encode the repository as one query parameter. */
function issueListUrl(scope: IssueScope) {
  return `/api/v1/studio/issues?repo=${encodeURIComponent(scope.repository)}${scope.refresh ? '&refresh=1' : ''}`;
}
/** Make a foreign list visibly unavailable. */
function issueStatus(frame: typeof Issues.Type | undefined, failed: boolean | undefined, rows: Issue[] | undefined) {
  if (failed) return 'Issues unavailable';
  if (frame && !rows) return 'Issues unavailable';
  return frame?.errorCategory ?? frame?.freshness;
}
/** Load summaries only for a live, accessible repository. */
function useIssues(scope: IssueScope) {
  const url = issueListUrl(scope);
  const enabled = !scope.isDemo && !!scope.repository;
  const list = useRead(enabled ? url : '', Issues);
  const frame = list?.data;
  const results = issueRows(frame, scope);
  const rows = results ?? [];
  const status = issueStatus(frame, list?.failed, results);
  return {rows, status, loading: enabled && !list};
}
/** Exclude archived sessions from repository activity and the parent selector. */
function matchingSessions(snapshot: LedgerProps['snapshot'], repository: string) {
  return snapshot?.sessions.filter((item) => !item.archived && !item.removed && item.repoFullName === repository) ?? [];
}
/** Offer no parents until a snapshot proves their upstream identities. */
function parentChoices(snapshot: LedgerProps['snapshot'], repository: string) {
  return snapshot ? commandParents(matchingSessions(snapshot, repository), snapshot) : [];
}
/** Gather searchable issue fields once for consistent case-insensitive matching. */
function issueSearchText(item: Issue): string {
  return [item.title, `#${item.issueNumber}`, item.bodyMarkdown, ...item.labels].join(' ').toLowerCase();
}
/** Apply label and text filters without altering the selected bundle. */
function visibleIssues(rows: Issue[], filter: {query: string; label: string}) {
  return rows.filter(
    (item) =>
      (!filter.label || item.labels.includes(filter.label)) &&
      issueSearchText(item).includes(filter.query.toLowerCase())
  );
}
/** Preserve checked issue order while using available detail over a summary. */
function selectedBundle(rows: Issue[], details: Map<number, Issue>, numbers: number[]) {
  const summaries = new Map(rows.map((item) => [item.issueNumber, item]));
  const selected: Issue[] = [];
  for (const number of numbers) {
    const summary = summaries.get(number);
    if (summary) selected.push(details.get(number) ?? summary);
  }
  return selected;
}
/** Default to the first issue, which remains stable while the operator filters the ledger. */
function useSelection(first: number | undefined) {
  const [selected, setSelected] = useState<number[] | null>(null);
  const [initial, setInitial] = useState<number[]>([]);
  useEffect(() => {
    if (first !== undefined) setInitial([first]);
  }, [first]);
  return {numbers: selected ?? initial, setSelected};
}
/** Keep filters independent of the selection so searching never silently drops a bundled issue. */
function Ledger({repository, isDemo, refresh, catalogue, snapshot, workspaceSlug, notice, memory}: LedgerProps) {
  const [query, setQuery] = useState('');
  const [label, setLabel] = useState('');
  const {rows, status, loading} = useIssues({repository, refresh, isDemo});
  const {numbers, setSelected} = useSelection(rows[0]?.issueNumber);
  const {details, warning} = useDetails({repository: isDemo ? '' : repository, numbers, refresh});
  const bundle = selectedBundle(rows, details, numbers);
  const visible = visibleIssues(rows, {query, label});
  return (
    <>
      <p className="studio-status" role="status">
        {[notice, status, warning].filter(Boolean).join(' · ')}
      </p>
      <div className="studio-grid">
        <section>
          <h2>01 / Open issues</h2>
          <input
            type="search"
            aria-label="Search issues"
            placeholder="Search title, number, text…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select aria-label="Filter by label" value={label} onChange={(e) => setLabel(e.target.value)}>
            <option value="">All labels</option>
            {[...new Set(rows.flatMap((item) => item.labels))].toSorted().map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
          <div className="ledger-list">
            {visible.map((item) => (
              <div className="ledger-row" key={item.issueNumber}>
                <input
                  type="checkbox"
                  aria-label={`Select issue #${item.issueNumber} for bundle`}
                  checked={numbers.includes(item.issueNumber)}
                  onChange={(e) =>
                    setSelected(
                      e.target.checked
                        ? [...numbers, item.issueNumber]
                        : numbers.filter((id) => id !== item.issueNumber)
                    )
                  }
                />
                <button
                  type="button"
                  aria-pressed={numbers.includes(item.issueNumber)}
                  onClick={() => setSelected([item.issueNumber])}
                >
                  <small>
                    #{item.issueNumber} · {item.labels.join(' / ')}
                  </small>
                  {item.title}
                </button>
              </div>
            ))}
            {visible.length === 0 && <p>{loading ? 'Reading issues…' : 'No matching issues'}</p>}
          </div>
        </section>
        <IssueComposer
          key={numbers[0]}
          issues={bundle}
          workspace={catalogue?.workspaceId ?? workspaceSlug}
          catalogue={catalogue}
          parents={parentChoices(snapshot, repository)}
          scope={workspaceSlug}
          memory={memory}
        />
      </div>
    </>
  );
}
/** Fetch independent projections in parallel. */
function useWorkspace({isDemo, refresh}: {isDemo: boolean; refresh: boolean}) {
  const suffix = refresh ? '?refresh=1' : '';
  const repos = useRead(isDemo ? '' : `/api/v1/studio/repositories${suffix}`, Repositories);
  const configs = useRead(isDemo ? '' : `/api/v1/studio/lody-catalogues${suffix}`, Catalogues);
  const board = useRead(isDemo ? '' : '/api/v1/snapshot', SnapshotSchema);
  return joinWorkspace({isDemo, repos, configs, board});
}
type Frame<T> = {data?: T; failed: boolean} | undefined;
/** Join catalogue and snapshot data only within the selected workspace. */
function joinWorkspace({
  isDemo,
  repos,
  configs,
  board
}: {
  isDemo: boolean;
  repos: Frame<typeof Repositories.Type>;
  configs: Frame<typeof Catalogues.Type>;
  board: Frame<typeof SnapshotSchema.Type>;
}) {
  const id = repos?.data?.workspaceId;
  const snapshot = inWorkspace(board?.data, id);
  const catalogue = isDemo ? demoCatalogue : inWorkspace(configs?.data, id);
  return {repos, configs, snapshot, catalogue, id};
}
/** Reject frames from a different workspace after a server restart. */
function inWorkspace<T extends {workspaceId: string}>(value: T | undefined, id: string | undefined) {
  return value?.workspaceId === id ? value : undefined;
}
/** Hide the quota until GitHub supplies it. */
function quotaText(remaining: number | null | undefined) {
  return remaining == null ? '' : `${String(remaining)} GraphQL points left`;
}
/** Keep catalogue errors independent of GitHub issue results. */
function catalogueNotice(configs: Frame<typeof Catalogues.Type>, catalogue: LedgerProps['catalogue']) {
  if (configs?.failed) return 'Lody catalogue unavailable';
  if (configs?.data && !catalogue) return 'Lody catalogue unavailable';
  return catalogue?.errorCategory;
}
/** Combine independent access and catalogue notices. */
function workspaceNotice({
  isDemo,
  data,
  current
}: {
  isDemo: boolean;
  data: ReturnType<typeof useWorkspace>;
  current: {accessStatus: string; graphqlRemaining: number | null} | undefined;
}) {
  const {repos, configs, catalogue} = data;
  if (isDemo) return 'Demo · illustrative data';
  return [
    repos?.failed ? 'Repositories unavailable' : repos?.data?.errorCategory,
    catalogueNotice(configs, catalogue),
    current?.accessStatus,
    quotaText(current?.graphqlRemaining)
  ]
    .filter(Boolean)
    .join(' · ');
}
/** Default to a linked repository with confirmed access. */
function repositoryOptions({
  isDemo,
  repos,
  choice
}: {
  isDemo: boolean;
  repos: typeof Repositories.Type | undefined;
  choice: string;
}) {
  const options = isDemo
    ? [{repository: demoRepo, accessStatus: 'accessible', graphqlRemaining: null}]
    : (repos?.repositories ?? []);
  const current =
    options.find((item) => item.repository === choice) ??
    options.find((item) => item.accessStatus === 'accessible') ??
    options[0];
  const repository = current?.accessStatus === 'accessible' ? current.repository : '';
  return {options, current, repository};
}
/** Select accessible sources only. */
function roadmapOptions(isDemo: boolean, repos: ReturnType<typeof useWorkspace>['repos'], choice: string) {
  const options = isDemo
    ? [...samples.keys()]
    : (repos?.data?.repositories.filter((r) => r.accessStatus === 'accessible').map((r) => r.repository) ?? []);
  const repository = options.includes(choice) ? choice : (options[0] ?? '');
  return {options, repository};
}
/** Load one workspace catalogue, for example on a direct visit to /studio/issues. */
function Workspace({
  roadmap,
  isDemo,
  workspaceSlug,
  refresh,
  choice,
  setChoice,
  memory,
  pages,
  fallbackPages
}: Props &
  Pick<LedgerProps, 'refresh'> & {
    choice: string;
    setChoice: (value: string) => void;
    pages: Map<string, PageState>;
    fallbackPages: Map<string, FallbackMemory>;
  }) {
  const data = useWorkspace({isDemo, refresh});
  const {repos, snapshot, catalogue, id} = data;
  if (roadmap) {
    const {options, repository} = roadmapOptions(isDemo, repos, choice);
    return (
      <Roadmap
        key={id ?? 'demo'}
        {...{repository, isDemo, refresh, catalogue, options, setChoice, pages, fallbackPages}}
        notice={workspaceNotice({isDemo, data, current: undefined})}
        workspace={id ?? workspaceSlug}
        parents={matchingSessions(snapshot, repository)}
        commandParents={parentChoices(snapshot, repository)}
      />
    );
  }
  const {options, current, repository} = repositoryOptions({isDemo, repos: repos?.data, choice});
  const notice = workspaceNotice({isDemo, data, current});
  return (
    <>
      <select
        className="max-w-lg"
        aria-label="Repository"
        value={current?.repository ?? ''}
        onChange={(e) => setChoice(e.target.value)}
      >
        {options.map((item) => (
          <option key={item.repository} value={item.repository}>
            {item.repository} · {item.accessStatus}
          </option>
        ))}
      </select>
      <Ledger
        key={repository}
        {...{repository, isDemo, refresh, catalogue, snapshot, workspaceSlug: id ?? workspaceSlug, notice, memory}}
      />
    </>
  );
}
/**
 * A mode switch or refresh remounts the data boundary and cancels its reads. Edits stay with their mode.
 * @param props Workspace selector, data mode and the edits that the application keeps between pages.
 * @returns Studio workspace and refresh controls.
 */
export function IssueStudio(props: Props) {
  const [choice, setChoice] = useState('');
  const [revision, setRevision] = useState(0);
  const [pagesByMode] = useState(() => new Map<boolean, Map<string, PageState>>());
  const [fallbackByMode] = useState(() => new Map<boolean, Map<string, FallbackMemory>>());
  const pages = pagesByMode.get(props.isDemo) ?? new Map<string, PageState>();
  const fallbackPages = fallbackByMode.get(props.isDemo) ?? new Map<string, FallbackMemory>();
  if (!pagesByMode.has(props.isDemo)) pagesByMode.set(props.isDemo, pages);
  if (!fallbackByMode.has(props.isDemo)) fallbackByMode.set(props.isDemo, fallbackPages);
  return (
    <main className={props.roadmap ? 'gist' : 'issue-studio'}>
      <header className={props.roadmap ? 'obs-heading' : 'flex flex-wrap justify-between items-center'}>
        {props.roadmap ? (
          <div>
            <span className="eyebrow eyebrow--oxide">Capability 02 / GIST roadmap intelligence</span>
            <h1>GIST Roadmap Viewer.</h1>
            <p>
              Explore phases, steps and tasks. Trace prerequisites, check Lody sessions and draft a prompt from any
              task.
            </p>
          </div>
        ) : (
          <h1>Issue → Prompt Studio</h1>
        )}
        {props.roadmap && (
          <div className="obs-edition">
            PARSER · <strong>mapsplice export --format json</strong>
            <br />◆ Checkboxes reflect roadmap progress · read-only
          </div>
        )}
        <button
          className="btn btn-sm"
          type="button"
          disabled={props.isDemo}
          onClick={() => setRevision((value) => value + 1)}
        >
          Refresh data
        </button>
      </header>
      <Workspace
        choice={choice}
        setChoice={setChoice}
        pages={pages}
        fallbackPages={fallbackPages}
        key={String(props.isDemo) + revision}
        {...props}
        refresh={revision > 0}
      />
    </main>
  );
}
