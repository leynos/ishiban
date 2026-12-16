/** @file Select a cached roadmap and interpret optional repository and task fragments. */
import {Schema as S} from 'effect';
import {readChoice, saveChoice} from './preferences';
import {useEffect, useMemo, useState} from 'react';
import type {Session} from '../../contracts';
import type {Repositories} from '../../studio-contracts';
import {samples, sessionAnchors} from './model';

type Row = (typeof Repositories.Type)['repositories'][number];
export const categories = ['Unavailable', 'Blocked', 'Ready', 'In flight', 'Complete'] as const;
export type Category = (typeof categories)[number];

/** Choose one category without inferring a blocker from missing upstream evidence. */
function classify(row: Row, sessions: readonly Session[]): Category | undefined {
  const progress = row.roadmapProgress;
  if (progress === 'Unavailable') return 'Unavailable';
  const totals = progress?.match(/^(\d+)\/(\d+)/);
  if (!totals || totals[2] === '0') return;
  if (totals[1] === totals[2]) return 'Complete';
  if (!row.roadmapReady) return;
  return openCategory(row.roadmapReady, sessions, row.roadmapUnverified);
}
/** Only currently executable tasks can make a roadmap ready or in flight. */
function openCategory(
  numbers: readonly string[],
  sessions: readonly Session[],
  unverified?: boolean
): Category | undefined {
  const ready = new Set(numbers);
  if (ready.size === 0) return unverified ? undefined : 'Blocked';
  const occupied = new Set(sessions.flatMap((session) => sessionAnchors(session, ready)));
  return numbers.some((n) => !occupied.has(n)) ? 'Ready' : 'In flight';
}

/** Group only current workspace sessions once for the repository picker. */
function grouped(sessions: readonly Session[]) {
  const result = new Map<string, Session[]>();
  for (const session of sessions) {
    if (session.archived || session.removed) continue;
    if (!session.repoFullName) continue;
    const group = result.get(session.repoFullName) ?? [];
    group.push(session);
    result.set(session.repoFullName, group);
  }
  return result;
}

/** Accept #owner/repo/1.2.3 and existing #anchor-1.2.3 links. */
function fragment() {
  const hash = globalThis.location.hash.slice(1);
  const match = /^(?:([\w.-]+\/[\w.-]+)(?:\/|$))?(?:anchor-)?(\d+(?:\.\d+)*)?$/.exec(hash);
  return {repository: match?.[1] ?? '', anchor: match?.[2] ?? ''};
}

/** Project accessible rows once, independently of picker visibility filters. */
function publications(available: readonly Row[]) {
  const cachedProgress = new Map<string, string>();
  const portfolio: Map<string, NonNullable<Row['roadmapGraph']>> = new Map();
  for (const row of available) {
    if (row.roadmapProgress) cachedProgress.set(row.repository, row.roadmapProgress);
    if (row.roadmapGraph) portfolio.set(row.repository, row.roadmapGraph);
  }
  return {cachedProgress, portfolio};
}

/** Prefer structured publications unless the operator picked a specific project.
 * @param input Accessible rows and active workspace snapshot.
 * @returns Scoped selection, summaries and fragment target.
 */
export function useNavigation(input: {
  isDemo: boolean;
  rows: readonly Row[];
  sessions: readonly Session[];
  workspace: string;
}) {
  const {isDemo, rows, sessions, workspace} = input;
  const saved = useMemo(() => readChoice({isDemo, workspace}, 'project', S.String, ''), [workspace, isDemo]);
  const [target, setTarget] = useState(fragment);
  useEffect(() => {
    const sync = () => {
      const next = fragment();
      setTarget((prior) => (next.repository ? next : {...next, repository: prior.repository}));
    };
    globalThis.addEventListener('hashchange', sync);
    globalThis.addEventListener('popstate', sync);
    return () => {
      globalThis.removeEventListener('hashchange', sync);
      globalThis.removeEventListener('popstate', sync);
    };
  }, []);
  const available = rows.filter((row) => row.accessStatus === 'accessible');
  const options = isDemo ? [...samples.keys()] : available.map((r) => r.repository);
  const preferred = preferredRepository(available);
  const requested = target.repository || saved;
  const repository = options.includes(requested) ? requested : (preferred ?? options[0] ?? '');
  useEffect(() => {
    if (repository) saveChoice({isDemo, workspace}, 'project', repository);
  }, [repository, isDemo, workspace]);
  const {cachedProgress, portfolio} = publications(available);
  const groups = grouped(sessions);
  const states = new Map(available.map((r) => [r.repository, classify(r, groups.get(r.repository) ?? [])]));
  const anchor = fragmentAnchor(target, repository);
  function navigate(name: string, number: string, previous = '') {
    const next = address(name, number);
    pinSelection(repository, previous);
    if (globalThis.location.hash !== next) globalThis.history.pushState(null, '', next);

    setTarget({repository: name, anchor: number});
  }
  function pick(name: string) {
    if (name !== repository) navigate(name, '');
  }
  function visit(number: string, previous: string) {
    navigate(repository, number, previous);
  }
  return {options, repository, cachedProgress, states, anchor, visit, portfolio, setChoice: pick};
}

/** Pin an implicit selection before a picker change or native portfolio link.
 * @param repository Current project, for example owner/tools.
 * @param previous Task to restore on Back when the URL has no anchor.
 */
export function pinSelection(repository: string, previous: string) {
  const target = fragment();
  if (!target.repository || !target.anchor) {
    globalThis.history.replaceState(globalThis.history.state, '', address(repository, target.anchor || previous));
  }
}

/** Use qualified fragments so the same task number can occur in multiple projects. */
function address(name: string, number: string) {
  return number ? `#${name}/${number}` : `#${name}`;
}

/** Prefer a cached structured source before a Markdown outline. */
function preferredRepository(available: readonly Row[]) {
  return (
    available.find((r) => r.roadmapProgress?.includes('%'))?.repository ??
    available.find((r) => r.roadmapProgress !== 'Unavailable')?.repository
  );
}
/** A foreign task must never select the same anchor in another document. */
function fragmentAnchor(target: ReturnType<typeof fragment>, repository: string) {
  if (target.repository && target.repository !== repository) return '';
  return target.anchor;
}
