/** @file Search one repository's issues and bundle the checked ones for a prompt. */
import {useEffect, useRef, useState} from 'react';
import type {SnapshotSchema} from '../../contracts';
import {type Catalogues, Detail, Issues, readStudio, type Issue} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import {commandParents} from './command-parents';
import type {ComposerMemory} from './composer-memory';
import {IssueComposer} from './issue-composer';
import {demoIssues} from './issue-studio-demo';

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
export interface LedgerProps {
  isDemo: boolean;
  workspaceSlug: string;
  repository: string;
  refresh: boolean;
  catalogue: typeof Catalogues.Type | undefined;
  snapshot: typeof SnapshotSchema.Type | undefined;
  notice: string;
  memory: ComposerMemory;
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
/**
 * Keep filters independent of the selection so searching never silently drops a bundled issue.
 * @param repository Accessible repository, or blank while none is confirmed.
 * @param isDemo Whether to use synthetic issues without any read.
 * @param refresh Whether to ask GitHub for new issue data.
 * @param catalogue Validated Lody resources when available.
 * @param snapshot Board frame that proves parent identities.
 * @param workspaceSlug Selector used in the generated command.
 * @param notice Combined access and catalogue notice.
 * @param memory Composer edits that outlive this ledger.
 * @returns Searchable issue list beside the prompt composer.
 */
export function Ledger({repository, isDemo, refresh, catalogue, snapshot, workspaceSlug, notice, memory}: LedgerProps) {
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
