/** @file Bind feeds from the composition root src/main.tsx to mode-local stores and preference writers. */
import {useEffect, useMemo, useState, useSyncExternalStore} from 'react';
import {createBoardStore, type BoardFeed} from '../board-feed';
import type {TaskAnnotation} from '../contracts';
import {createDemoSnapshot} from '../demo';
import {Board} from './board';
import {type ComposerMemory, useComposerMemory} from './issue-studio/composer-memory';
import {EventLog} from './event-log';
import {IssueStudio} from './issue-studio/issue-studio';
import {SessionViewer} from './session-viewer/viewer';
import {createLiveWrites} from '../interface-state-http';
import {demoWrites} from '../interface-state-writes';

type Mode = 'live' | 'demo';

/**
 * Select an opt-in demo before opening any live connection.
 * @param search Browser query string.
 * @returns The data source to mount.
 * @example initialBoardMode('?demo=1') // 'demo'
 */
export function initialBoardMode(search: string): Mode {
  return new URLSearchParams(search).get('demo') === '1' ? 'demo' : 'live';
}

/** Select a page that does not depend on the live board snapshot. */
function DetachedPage({
  path,
  isDemo,
  memory,
  workspace
}: {
  path: string;
  isDemo: boolean;
  memory: ComposerMemory;
  workspace: string | undefined;
}) {
  if (path === '/log')
    return <EventLog key={String(isDemo)} isDemo={isDemo} workspace={isDemo ? undefined : workspace} />;
  if (path === '/studio/sessions')
    return <SessionViewer key={String(isDemo)} demo={isDemo ? createDemoSnapshot() : undefined} />;
  return (
    <IssueStudio
      key={path}
      roadmap={path === '/studio/roadmap'}
      isDemo={isDemo}
      memory={memory}
      workspaceSlug="leynos"
    />
  );
}

interface ApplicationProps {
  readonly initialMode: Mode;
  readonly feeds: Readonly<Record<Mode, BoardFeed>>;
}

/**
 * Select an isolated board and dispose the previous subscription on each switch.
 * @param feeds The configured live and demo sources.
 * @param initialMode Explicit startup choice, before any subscription is opened.
 * @returns Mode controls and the selected board or its connection status.
 * @example <Application feeds={feeds} initialMode="demo" />
 */
export function Application({feeds, initialMode}: ApplicationProps) {
  const [path, setPath] = useState(globalThis.location.pathname);
  const onBoard = !['/studio/issues', '/studio/roadmap', '/studio/sessions', '/log'].includes(path);
  useEffect(() => {
    const sync = () => setPath(globalThis.location.pathname);
    globalThis.addEventListener('popstate', sync);
    return () => globalThis.removeEventListener('popstate', sync);
  }, []);
  function link(href: string, label: string) {
    return (
      <a
        href={href}
        aria-current={path === href ? 'page' : undefined}
        onClick={(event) => {
          if ([event.button, event.metaKey, event.ctrlKey, event.shiftKey, event.altKey].some(Boolean)) return;
          event.preventDefault();
          if (href !== path) {
            globalThis.history.pushState({}, '', href);
            setPath(href);
          }
        }}
      >
        {label}
      </a>
    );
  }
  const [mode, setMode] = useState(initialMode);
  const [liveWrites] = useState(createLiveWrites);
  const store = useMemo(() => createBoardStore((notify) => requestAnimationFrame(() => notify())), [mode]);
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const feed = feeds[mode];
  useEffect(() => {
    if (!onBoard) return;
    if (mode === 'demo') return feed(store);
    return feed({...store, beginSnapshot: () => liveWrites.beginSnapshot()});
  }, [feed, liveWrites, mode, onBoard, store]);
  const snapshot = state.snapshot;
  const isDemo = mode === 'demo';
  // The application outlives each page, so an edit survives a visit to the board.
  const memory = useComposerMemory(isDemo);
  const preferenceWrites = isDemo ? demoWrites : liveWrites;
  const connection = isDemo ? 'Demo data — no live connections' : state.connection;
  const onAnnotationSaved = isDemo
    ? undefined
    : (taskId: string, annotation: TaskAnnotation | null, revision?: number) => {
        if (snapshot) store.annotation(snapshot.workspaceId, taskId, annotation, revision);
      };
  /** Select a detached page, the loaded board, or its connection status. */
  function page() {
    if (!onBoard)
      return <DetachedPage path={path} isDemo={isDemo} memory={memory} workspace={snapshot?.workspaceId} />;
    if (snapshot)
      return (
        <Board
          key={mode}
          snapshot={snapshot}
          connection={connection}
          onAnnotationSaved={onAnnotationSaved}
          preferenceWrites={preferenceWrites}
        />
      );
    return (
      <main className="connection-placeholder">
        <h1>Ishiban</h1>
        <p role="status">{state.connection}</p>
        <p>Start the collector to observe leynos, or explore the labelled demo.</p>
      </main>
    );
  }
  return (
    <>
      <nav className="data-mode" aria-label="Pages and data source" data-cursor={snapshot?.cursor}>
        <span className="data-mode-brand">Ishiban</span>
        <div className="data-mode-pages">
          {link('/', 'Observatory')} {link('/studio/issues', 'Issue → Prompt')}{' '}
          {link('/studio/roadmap', 'Roadmap → Prompt')} {link('/studio/sessions', 'Sessions')}{' '}
          {link('/log', 'Event log')}
        </div>
        <div className="data-mode-actions">
          <button className="btn btn-xs" type="button" aria-pressed={!isDemo} onClick={() => setMode('live')}>
            Live · leynos
          </button>
          <button className="btn btn-xs" type="button" aria-pressed={isDemo} onClick={() => setMode('demo')}>
            Demo data · 120 repositories
          </button>
        </div>
      </nav>
      {page()}
    </>
  );
}
