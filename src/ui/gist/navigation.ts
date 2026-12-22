/** @file Select a cached roadmap and interpret optional repository and task fragments. */
import {Schema as S} from 'effect';
import {readChoice, saveChoice} from './preferences';
import {useEffect, useMemo, useState} from 'react';
import type {Session} from '../../contracts';
import type {Repositories} from '../../studio-contracts';
import {sessionAnchors} from './model';
import {samples} from './samples';

type Row = (typeof Repositories.Type)['repositories'][number];
type AddressHistory = Pick<History, 'state' | 'replaceState' | 'pushState'>;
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

/** Normalize a repository name so that letter case never decides which repository it is. */
function repositoryKey(name: string) {
  // GitHub names ignore case, but sessions and fragments keep whichever spelling their source used.
  return name.toLowerCase();
}

/** Group only current workspace sessions once for the repository picker. */
function grouped(sessions: readonly Session[]) {
  const result = new Map<string, Session[]>();
  for (const session of sessions) {
    if (session.archived || session.removed) continue;
    if (!session.repoFullName) continue;
    const name = repositoryKey(session.repoFullName);
    const group = result.get(name) ?? [];
    group.push(session);
    result.set(name, group);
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

/** Follow the address bar. A bare task fragment stays with the current project. */
function useFragment() {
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
  return [target, setTarget] as const;
}

/** Index the collector's progress and category by repository. */
function summaries(available: readonly Row[], sessions: readonly Session[]) {
  const groups = grouped(sessions);
  return {
    ...publications(available),
    states: new Map(available.map((r) => [r.repository, classify(r, groups.get(repositoryKey(r.repository)) ?? [])]))
  };
}

/** Keep a requested project only while it is selectable, returning the spelling the source offers. */
function selectRepository(requested: string, available: readonly Row[], isDemo: boolean) {
  const options = isDemo ? [...samples.keys()] : available.map((r) => r.repository);
  const fallback = preferredRepository(available) ?? options[0] ?? '';
  const match = options.find((option) => repositoryKey(option) === repositoryKey(requested));
  return {options, repository: match ?? fallback};
}

/** Prefer structured publications unless the operator picked a specific project.
 * @param input Accessible rows and active workspace snapshot.
 * @returns Scoped selection, summaries and fragment target.
 */
export function useNavigation(input: {
  history: AddressHistory;
  isDemo: boolean;
  rows: readonly Row[];
  sessions: readonly Session[];
  workspace: string;
}) {
  const {isDemo, rows, sessions, workspace, history} = input;
  const saved = useMemo(() => readChoice({isDemo, workspace}, 'project', S.String, ''), [workspace, isDemo]);
  const [target, setTarget] = useFragment();
  const available = rows.filter((row) => row.accessStatus === 'accessible');
  const {options, repository} = selectRepository(target.repository || saved, available, isDemo);
  useEffect(() => {
    if (repository) saveChoice({isDemo, workspace}, 'project', repository);
  }, [repository, isDemo, workspace]);
  const anchor = fragmentAnchor(target, repository);
  function navigate(name: string, number: string, previous = '') {
    const next = address(name, number);
    replaceSelection(history, repository, previous);
    // A fragment that differs only in the case of its repository names the same place, so it adds no history entry.
    if (repositoryKey(globalThis.location.hash) !== repositoryKey(next)) history.pushState(null, '', next);

    setTarget({repository: name, anchor: number});
  }
  function pick(name: string) {
    if (repositoryKey(name) !== repositoryKey(repository)) navigate(name, '');
  }
  function visit(number: string, previous: string) {
    navigate(repository, number, previous);
  }
  /** Let a native link leave without losing the task on screen. */
  function replaceAddressForLeave(previous: string) {
    replaceSelection(history, repository, previous);
  }
  return {
    options,
    repository,
    ...summaries(available, sessions),
    anchor,
    visit,
    replaceAddressForLeave,
    setChoice: pick
  };
}

/** Replace an address that does not name the task on screen, such as a link to another project. */
function replaceSelection(history: AddressHistory, repository: string, previous: string) {
  const target = fragment();
  const anchor = fragmentAnchor(target, repository);
  if (!target.repository || !anchor) {
    history.replaceState(history.state, '', address(repository, anchor || previous));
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
  if (target.repository && repositoryKey(target.repository) !== repositoryKey(repository)) return '';
  return target.anchor;
}
