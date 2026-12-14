/** @file Ishiban browser entrypoint and explicit live/demo selection. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {createBoardStore, startLive} from './client';
import type {TaskAnnotation} from './contracts';
import {createDemoSnapshot} from './demo';
import {IssueStudio} from './ui/issue-studio/issue-studio';
import {SessionViewer} from './ui/session-viewer/viewer';
import {Board} from './ui/board';

const store = createBoardStore((notify) => requestAnimationFrame(() => notify()));
const demo = createDemoSnapshot();

/**
 * Render the observatory; for example, demo mode never opens a live stream.
 * @param initialDemo Start with synthetic data.
 * @returns Page navigation and active view.
 */
export function Application({initialDemo = false}: {initialDemo?: boolean}) {
  const [path, setPath] = useState(globalThis.location.pathname);
  const onBoard = !['/studio/issues', '/studio/roadmap', '/studio/sessions'].includes(path);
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

  const [isDemo, setIsDemo] = useState(initialDemo);
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  useEffect(() => {
    if (isDemo || !onBoard) return;
    return startLive(store);
  }, [isDemo, onBoard]);
  const snapshot = isDemo ? demo : state.snapshot;
  return (
    <>
      <nav className="data-mode" aria-label="Pages and data source" data-cursor={snapshot?.cursor}>
        <span className="data-mode-brand">Ishiban</span>
        <div className="data-mode-pages">
          {link('/', 'Observatory')} {link('/studio/issues', 'Issue → Prompt')}{' '}
          {link('/studio/roadmap', 'Roadmap → Prompt')} {link('/studio/sessions', 'Sessions')}
        </div>
        <div className="data-mode-actions">
          <button className="btn btn-xs" type="button" aria-pressed={!isDemo} onClick={() => setIsDemo(false)}>
            Live · leynos
          </button>
          <button className="btn btn-xs" type="button" aria-pressed={isDemo} onClick={() => setIsDemo(true)}>
            Demo data · 120 repositories
          </button>
        </div>
      </nav>
      <Page path={path} isDemo={isDemo} />
    </>
  );
}

/** Remount the data boundary whenever the page or source changes. */
function Page({path, isDemo}: {path: string; isDemo: boolean}) {
  if (path === '/studio/sessions') return <SessionViewer key={String(isDemo)} demo={isDemo ? demo : undefined} />;
  if (path === '/studio/issues' || path === '/studio/roadmap')
    return <IssueStudio key={path} roadmap={path === '/studio/roadmap'} isDemo={isDemo} workspaceSlug="leynos" />;
  return <Observatory isDemo={isDemo} />;
}
/** Keep the board and its annotation callback outside the Studio route. */
function Observatory({isDemo}: {isDemo: boolean}) {
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const snapshot = isDemo ? demo : state.snapshot;
  const connection = isDemo ? 'Demo data — no live connections' : state.connection;
  const onAnnotationSaved = isDemo
    ? undefined
    : (taskId: string, annotation: TaskAnnotation | null, revision?: number) => {
        if (snapshot) store.annotation(snapshot.workspaceId, taskId, annotation, revision);
      };
  return snapshot ? (
    <Board snapshot={snapshot} connection={connection} onAnnotationSaved={onAnnotationSaved} />
  ) : (
    <main className="connection-placeholder">
      <h1>Ishiban</h1>
      <p role="status">{state.connection}</p>
      <p>Start the collector to observe leynos, or explore the labelled demo.</p>
    </main>
  );
}

const root = document.querySelector('#root');
if (root) createRoot(root).render(<Application />);
