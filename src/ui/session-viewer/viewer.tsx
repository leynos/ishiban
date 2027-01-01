/** @file Browse observed Lody sessions without opening a live board subscription. */
import {useMemo, useState} from 'react';
import {SnapshotSchema, type Session, type Snapshot} from '../../contracts';
import {recencyFactsFromSnapshot} from '../../recency-facts';
import {groupSessions, type SessionFamily} from '../../session-families';
import {additionalAnnotationsForFamily, annotationForFamily} from '../task-annotation-model';
import {useRead} from '../use-studio-read';
import {Conversation} from './history';
import {PageHeading} from '../page-heading';

type Select = (id: string) => void;
/** Keep workflow evidence separate from Lody execution state. */
function Evidence({session}: {session: Session}) {
  return (
    <>
      <h2>Session evidence</h2>
      <strong>{session.repoFullName ?? 'Local project'}</strong>
      <small>{session.branchName}</small>
      <dl className="grid grid-cols-[auto_1fr] gap-2">
        <dt>Activity</dt>
        <dd>{session.state}</dd>
        <dt>Stage</dt>
        <dd>{session.stage}</dd>
        <dt>Machine</dt>
        <dd>{session.machineId}</dd>
        <dt>Session</dt>
        <dd>{session.sessionId}</dd>
      </dl>
      <small>{session.stageReason}</small>
      {session.pullRequests.map((pr) => (
        <p key={pr.url}>
          {pr.status} · {pr.title ?? pr.url}
        </p>
      ))}
      {session.latestTurn && (
        <div className="my-2">
          Latest turn <strong>{session.latestTurn.state}</strong>
          {session.latestTurn.error && <pre>{session.latestTurn.error}</pre>}
        </div>
      )}
      {session.hasBackgroundTask && <p>Background task observed</p>}
    </>
  );
}
/** Show every retained family annotation under its original member identity. */
function Related({family, snapshot, select}: {family: SessionFamily; snapshot: Snapshot; select: Select}) {
  const annotations = snapshot.taskAnnotations ?? {};
  const primary = annotationForFamily(family, annotations);
  // The inspector may retain cleared editors; the viewer shows saved annotations only.
  const visibleAnnotations = additionalAnnotationsForFamily(family, annotations, primary.taskId).flatMap(
    ({annotation, ...target}) => (annotation ? [{...target, annotation}] : [])
  );
  if (primary.annotation) {
    const member = family.members.find((item) => item.sessionId === primary.taskId);
    visibleAnnotations.unshift({
      taskId: primary.taskId,
      title: member?.title ?? primary.taskId,
      annotation: primary.annotation
    });
  }
  return (
    <>
      {visibleAnnotations.map(({taskId, title, annotation}) => (
        <section key={taskId} aria-label={`${title} (${taskId})`} className="my-3 bg-base-200 p-2">
          <h4>{title}</h4>
          <small>{taskId}</small>
          <dl>
            <dt>Status</dt>
            <dd>{annotation.status ?? 'None'}</dd>
            <dt>Note</dt>
            <dd>{annotation.note || 'None'}</dd>
          </dl>
        </section>
      ))}
      <h3 className="font-display text-lg">Session family</h3>
      {family.members.map((item) => (
        <button
          key={item.sessionId}
          type="button"
          className="block cursor-pointer py-2 text-left underline"
          onClick={() => select(item.sessionId)}
        >
          {item.title}
        </button>
      ))}
    </>
  );
}
/** Scope the conversation to the selected raw member even when activity rolls up. */
function Selection({
  session,
  snapshot,
  select,
  isDemo
}: {
  session: Session;
  snapshot: Snapshot;
  select: Select;
  isDemo: boolean;
}) {
  const families = useMemo(
    () =>
      groupSessions(
        snapshot.sessions.filter((member) => !member.removed),
        recencyFactsFromSnapshot(snapshot)
      ),
    [snapshot]
  );
  const family = families.find((f) => f.members.includes(session));
  return (
    <>
      <Conversation key={session.sessionId} session={session} workspaceId={snapshot.workspaceId} isDemo={isDemo} />
      <section>
        <Evidence session={session} />
        {family && <Related {...{family, snapshot, select}} />}
      </section>
    </>
  );
}
/** Search the snapshot locally without triggering any conversation reads. */
function Directory({sessions, id, select}: {sessions: readonly Session[]; id: string; select: Select}) {
  const [query, search] = useState('');
  const [archived, showArchived] = useState(false);
  const visible = sessions.filter(
    (s) =>
      (archived || !s.archived) &&
      [s.repoFullName, s.title, s.branchName, s.sessionId].join(' ').toLowerCase().includes(query.toLowerCase())
  );
  return (
    <section>
      <h2>Sessions</h2>
      <input
        aria-label="Find session"
        type="search"
        placeholder="Repository, branch or title"
        value={query}
        onChange={(e) => search(e.target.value)}
      />
      <label>
        Show{' '}
        <select value={archived ? 'all' : 'current'} onChange={(e) => showArchived(e.target.value === 'all')}>
          <option value="current">Current sessions</option>
          <option value="all">Include archived</option>
        </select>
      </label>
      <output className="studio-status">
        {visible.length === 1 ? '1 matching session' : `${visible.length} matching sessions`}
      </output>
      <div className="ledger-list">
        {visible.slice(0, 200).map((item) => (
          <div key={item.sessionId} className="ledger-row">
            <button type="button" aria-pressed={item.sessionId === id} onClick={() => select(item.sessionId)}>
              <small>
                {item.repoFullName} · {item.state}
              </small>
              {item.title}
            </button>
          </div>
        ))}
        {visible.length > 200 && <p>Showing 200 results. Narrow the search to find more.</p>}
      </div>
    </section>
  );
}
/** Only explicit selection enables the history resource. */
function Browser({snapshot, isDemo}: {snapshot: Snapshot; isDemo: boolean}) {
  const [id, select] = useState('');
  const sessions = useMemo(
    () => snapshot.sessions.filter((s) => !s.removed).toSorted((a, b) => b.lastEventId - a.lastEventId),
    [snapshot]
  );
  const session = sessions.find((s) => s.sessionId === id);
  return (
    <>
      <p className="studio-status">
        {isDemo ? 'Demo · illustrative conversations' : snapshot.workspaceId} · Snapshot {snapshot.cursor}
      </p>
      <div className="studio-grid">
        <Directory {...{sessions, id, select}} />
        {session ? (
          <Selection {...{session, snapshot, select, isDemo}} />
        ) : (
          <section>
            <h2>Visible history</h2>Select a session to read its messages.
          </section>
        )}
      </div>
    </>
  );
}
/** Read the current snapshot once and discard all selections on refresh. */
function SessionList({demo}: {demo: Snapshot | undefined}) {
  const board = useRead(demo ? '' : '/api/v1/snapshot', SnapshotSchema);
  const snapshot = demo ?? board?.data;
  if (snapshot) return <Browser snapshot={snapshot} isDemo={!!demo} />;
  return <p role="status">{board ? 'Sessions unavailable' : 'Loading sessions…'}</p>;
}
/**
 * Display session history independently of the observer and issue drafts.
 * @param demo Synthetic snapshot when Demo is active.
 * @returns The directory and an initially empty selection.
 */
export function SessionViewer({demo}: {demo: Snapshot | undefined}) {
  const [revision, refresh] = useState(0);
  return (
    <main className="issue-studio">
      <PageHeading
        eyebrow="Capability 03 / Transcript inspection"
        title="Lody Session Viewer."
        description="Read one session's visible history on demand, beside its observed workflow evidence and family notes."
        edition={{
          access: 'READ',
          source: 'lody session history --json',
          boundary: 'History stays outside the observation journal'
        }}
      >
        <button type="button" className="btn btn-sm" disabled={!!demo} onClick={() => refresh((n) => n + 1)}>
          Refresh sessions
        </button>
      </PageHeading>
      <SessionList key={revision} demo={demo} />
    </main>
  );
}
