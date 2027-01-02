/**
 * @file Window the collector's local chronology independently of board replay.
 *
 * `application.tsx` renders `EventLog` at the `/log` route. It reads pages from
 * `GET /api/v1/event-log`, which `ishiban/event_log_api.py` serves from the
 * collector's index. It uses neither the board snapshot nor the event stream.
 * Each frame is decoded and checked before its rows are shown.
 */
import {useVirtualizer} from '@tanstack/react-virtual';
import {Schema as S} from 'effect';
import {useEffect, useRef, useState} from 'react';
import {CursorSchema} from '../contracts';
import {readStudio} from '../studio-contracts';
import {PageHeading} from './page-heading';

const pageSize = 80;
const retainedRows = 3 * pageSize;

const Entry = S.Struct({
  id: CursorSchema,
  sessionId: S.NonEmptyString,
  recorded: S.String.check(S.isPattern(/^\d{4}-\d{2}-\d{2}T/)),
  kind: S.Literals(['create', 'archive', 'send', 'steer', 'turn-end', 'error']),
  title: S.String,
  detail: S.String,
  repository: S.String,
  config: S.String
});
export const Page = S.Struct({
  workspaceId: S.NonEmptyString,
  indexedThrough: CursorSchema,
  isIndexing: S.Boolean,
  entries: S.Array(Entry).check(S.isMaxLength(pageSize)),
  next: S.NullOr(CursorSchema),
  repositories: S.optionalKey(S.Array(S.String)),
  configs: S.optionalKey(S.Array(S.String))
});
type Row = typeof Entry.Type;
type Props = {isDemo: boolean; workspace: string | undefined};

/** Render variable-height events without keeping offscreen nodes mounted. */
function Timeline({rows}: {rows: readonly Row[]}) {
  const viewport = useRef<HTMLDivElement>(null);
  const windowed = useVirtualizer({
    count: rows.length,
    getScrollElement: () => viewport.current,
    getItemKey: (index) => rows[index]?.id ?? index,
    estimateSize: () => 104,
    initialRect: {width: 900, height: 520},
    overscan: 5
  });
  return (
    <div className="h-[58vh] overflow-auto bg-base-100" ref={viewport}>
      <ol aria-label="Session events" className="relative" style={{height: windowed.getTotalSize()}}>
        {windowed.getVirtualItems().map((item) => {
          const row = rows[item.index];
          if (!row) return null;
          return (
            <li
              key={item.key}
              data-index={item.index}
              ref={windowed.measureElement}
              className="absolute top-0 left-0 grid w-full gap-2 border-b border-base-300 p-3 [overflow-wrap:anywhere] md:grid-cols-[12rem_1fr_30%]"
              style={{transform: `translateY(${item.start}px)`}}
            >
              <div>
                <strong className={row.kind === 'error' ? 'text-error' : 'text-primary'}>{row.kind}</strong>
                <time className="block text-xs" dateTime={row.recorded}>
                  {new Date(row.recorded).toLocaleString()}
                </time>
              </div>
              <div>
                <strong>{row.title || row.sessionId}</strong>
                <p className="whitespace-pre-wrap">{row.detail}</p>
                <small>{row.sessionId}</small>
              </div>
              <div>
                {row.repository || 'No repository'}
                <p className="font-mono text-xs">{row.config || 'Unknown configuration'}</p>
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** Reject crossed pages, unstable cursors and foreign workspace responses.
 * @param page Decoded frame.
 * @param workspace Expected workspace, once known.
 * @param before Cursor that the request asked to read below.
 * @throws {Error} When the frame belongs elsewhere or breaks the ordering.
 */
export function validate(page: typeof Page.Type, workspace: string | undefined, before: number | null) {
  if (workspace && workspace !== page.workspaceId) throw new Error('Foreign workspace');
  validateOrder(page.entries, before ?? Number.POSITIVE_INFINITY);
  if (page.next !== null && page.next !== page.entries.at(-1)?.id) throw new Error('Invalid continuation');
}

/** Require strictly descending keys even at page boundaries. */
function validateOrder(entries: readonly Row[], before: number) {
  let upper = before;
  for (const entry of entries) {
    if (entry.id >= upper || !Number.isFinite(Date.parse(entry.recorded))) throw new Error('Invalid chronology');
    upper = entry.id;
  }
}

/** Describe only what the committed checkpoint proves about this workspace. */
function emptyNotice(page: typeof Page.Type, params: string) {
  if (page.isIndexing) return `No ${params ? 'matching ' : ''}events indexed yet for ${page.workspaceId}.`;
  if (page.indexedThrough === 0) return `No events recorded for ${page.workspaceId}.`;
  const scope = `for ${page.workspaceId} through journal entry ${page.indexedThrough}.`;
  return params
    ? `No matching events ${scope} Clear filters to see all recorded events.`
    : `No events recorded ${scope}`;
}

/** Announce read outcomes without exposing request details. */
function message(status: 'ready' | 'loading' | 'failed', count: number, empty: string) {
  const notices = {failed: 'Log unavailable. Check the collector and try again.', loading: 'Loading events…'};
  if (status !== 'ready') return notices[status];
  if (count === 0) return empty;
  return `${count} events loaded · newest first`;
}

/** Allow exact IDs even when the bounded suggestions omit a value. */
function Filter({
  field,
  label,
  values
}: {
  field: 'repository' | 'config';
  label: string;
  values: readonly string[] | undefined;
}) {
  const list = `log-${field}`;
  return (
    <>
      <label className="grid gap-1">
        {label}
        <input className="input" name={field} list={list} placeholder="All" maxLength={256} />
      </label>
      <datalist id={list}>
        {values?.map((value) => (
          <option key={value} value={value} />
        ))}
      </datalist>
    </>
  );
}

/** Explain why recent events are missing while the index catches up. */
function IndexingNotice({through}: {through: number | null | undefined}) {
  if (through == null) return null;
  return (
    <p className="alert alert-warning mb-2">
      {`Still indexing the journal, oldest events first. It has reached entry ${through}, so recent events are ` +
        'missing. Keep the collector running and choose Refresh log to check again.'}
    </p>
  );
}

/** Keep what only a first page says about the whole log. */
function overview(page: typeof Page.Type, params: string) {
  return {
    choices: {repositories: page.repositories ?? [], configs: page.configs ?? []},
    empty: emptyNotice(page, params),
    indexing: page.isIndexing ? page.indexedThrough : null
  };
}

type Request = {params: string; before: number | null};

/** Address one page of the log. */
function pageUrl({params, before}: Request) {
  const query = new URLSearchParams(params);
  if (before !== null) query.set('before', String(before));
  return `/api/v1/event-log?${query}`;
}

/** Read a single page per explicit request and cancel obsolete filter reads. */
function useLog(workspace: string | undefined) {
  const scope = useRef(workspace);
  const [request, setRequest] = useState<Request>({params: '', before: null});
  const [first, setFirst] = useState<ReturnType<typeof overview>>();
  const [rows, setRows] = useState<readonly Row[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [status, setStatus] = useState<'loading' | 'failed' | 'ready'>('loading');
  useEffect(() => {
    const controller = new AbortController();
    /** Append a page only after checking it against the rows above it. */
    function accept(page: typeof Page.Type) {
      if (controller.signal.aborted) return;
      validate(page, scope.current, request.before);
      scope.current = page.workspaceId;
      if (request.before === null) setFirst(overview(page, request.params));
      setRows((previous) => [...previous, ...page.entries].slice(-retainedRows));
      setNext(page.next);
      setStatus('ready');
    }
    readStudio(pageUrl(request), Page, controller.signal)
      .then(accept)
      .catch(() => {
        if (!controller.signal.aborted) setStatus('failed');
      });
    return () => controller.abort();
  }, [request]);
  /** Start again from the newest event that matches the filters. */
  function search(params: string) {
    setRows([]);
    setNext(null);
    setStatus('loading');
    setRequest({params, before: null});
  }
  /** Continue below the last loaded event with the same filters. */
  function loadOlder() {
    setStatus('loading');
    setRequest({...request, before: next});
  }
  return {first, rows, next, status, search, loadOlder};
}

/** Send only the filters that hold text. */
function filterParams(form: HTMLFormElement) {
  const filled = [...new FormData(form)].flatMap(([key, value]) => {
    const text = String(value).trim();
    return text ? [[key, text]] : [];
  });
  return new URLSearchParams(filled).toString();
}

/** Search on submit, so typing never starts a read. */
function LogFilters({
  choices,
  search
}: Pick<ReturnType<typeof useLog>, 'search'> & {choices: ReturnType<typeof overview>['choices'] | undefined}) {
  return (
    <form
      id="event-log-filters"
      className="mb-3 flex flex-wrap items-end gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        search(filterParams(event.currentTarget));
      }}
    >
      <label className="grid grow gap-1">
        Search events
        <input
          type="search"
          name="q"
          maxLength={256}
          placeholder="Title, session, event or error"
          className="input w-full"
        />
      </label>
      <Filter field="repository" label="Repository" values={choices?.repositories} />
      <Filter field="config" label="Agent provider config" values={choices?.configs} />
      <button className="btn btn-primary" type="submit">
        Apply filters
      </button>
      <button
        className="btn"
        type="reset"
        onClick={(event) => {
          event.preventDefault();
          const form = event.currentTarget.form;
          form?.reset();
          form?.requestSubmit();
        }}
      >
        Clear
      </button>
    </form>
  );
}

/** Show the loaded events, their status and the next page. */
function LiveLog({workspace}: Pick<Props, 'workspace'>) {
  const {first, rows, next, status, search, loadOlder} = useLog(workspace);
  return (
    <>
      <LogFilters choices={first?.choices} search={search} />
      <IndexingNotice through={first?.indexing} />
      <p role="status" className="mb-2">
        {message(status, rows.length, first?.empty ?? '')}
      </p>
      {rows.length > 0 && <Timeline rows={rows} />}
      {next !== null && (
        <button type="button" disabled={status === 'loading'} className="btn mt-2" onClick={loadOlder}>
          Load older events
        </button>
      )}
    </>
  );
}

/** Show the local event pane, keeping synthetic sessions outside live reads.
 * @param isDemo Disable local reads for synthetic sessions.
 * @param workspace Expected workspace when entering from the board.
 * @returns The event log and its independent controls.
 */
export function EventLog({isDemo, workspace}: Props) {
  return (
    <main className="issue-studio">
      <PageHeading
        eyebrow="Capability 04 / Session activity"
        title="Event log."
        description="Browse observations in the order Ishiban recorded them. Send and steer are inferred from turn and input changes."
        edition={{access: 'READ', source: 'Local journal', boundary: 'No transcript reads'}}
      >
        <button type="submit" form="event-log-filters" className="btn btn-sm" disabled={isDemo}>
          Refresh log
        </button>
      </PageHeading>
      {isDemo ? <p>Demo sessions have no recorded events.</p> : <LiveLog workspace={workspace} />}
    </main>
  );
}
