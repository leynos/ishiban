/** @file Select a cached roadmap and interpret optional repository and task fragments. */
import {useEffect, useState} from 'react';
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

/** Prefer structured publications unless the operator picked a specific project.
 * @param input Accessible rows and active workspace snapshot.
 * @returns Scoped selection, summaries and fragment target.
 */
export function useNavigation(input: {
  isDemo: boolean;
  rows: readonly Row[];
  sessions: readonly Session[];
  choice: string;
  setChoice: (value: string) => void;
}) {
  const {isDemo, rows, sessions, choice, setChoice} = input;
  const [target, setTarget] = useState(fragment);
  useEffect(() => {
    const sync = () => {
      const next = fragment();
      setTarget(next);
      if (next.repository) setChoice(next.repository);
    };
    globalThis.addEventListener('hashchange', sync);
    return () => globalThis.removeEventListener('hashchange', sync);
  }, [setChoice]);
  const available = rows.filter((row) => row.accessStatus === 'accessible');
  const options = isDemo ? [...samples.keys()] : available.map((r) => r.repository);
  const preferred = preferredRepository(available);
  const requested = choice || target.repository;
  const repository = options.includes(requested) ? requested : (preferred ?? options[0] ?? '');
  const cachedProgress = new Map(
    available.flatMap((r) => (r.roadmapProgress ? [[r.repository, r.roadmapProgress] as const] : []))
  );
  const groups = grouped(sessions);
  const states = new Map(available.map((r) => [r.repository, classify(r, groups.get(r.repository) ?? [])]));
  function pick(name: string) {
    setChoice(name);
    setTarget({repository: name, anchor: ''});
    globalThis.history.replaceState(null, '', `#${name}`);
  }
  const anchor = fragmentAnchor(target, repository);
  return {options, repository, cachedProgress, states, anchor, setChoice: pick};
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
