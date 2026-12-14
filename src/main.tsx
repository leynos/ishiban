/** @file Ishiban browser entrypoint and explicit live/demo selection. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {createBoardStore, startLive} from './client';
import type {TaskAnnotation} from './contracts';
import {createDemoSnapshot} from './demo';
import {IssueStudio} from './ui/issue-studio/issue-studio';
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
  const roadmap = path === '/studio/roadmap';
  const studio = roadmap || path === '/studio/issues';
  useEffect(() => {
    const sync = () => setPath(globalThis.location.pathname);
    globalThis.addEventListener('popstate', sync);
    return () => globalThis.removeEventListener('popstate', sync);
  }, []);
  function link(href: string, label: string) {
    return (
      <a
        className="px-2 py-1 aria-[current=page]:underline"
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
    if (isDemo || studio) return;
    return startLive(store);
  }, [isDemo, studio]);
  const snapshot = isDemo ? demo : state.snapshot;
  return (
    <>
      <nav className="data-mode" aria-label="Data source" data-cursor={snapshot?.cursor}>
        <div>
          ISHIBAN / {link('/', 'Observatory')} {link('/studio/issues', 'Issue → Prompt')}{' '}
          {link('/studio/roadmap', 'Roadmap → Prompt')}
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
      {studio ? (
        <IssueStudio key={path} roadmap={roadmap} isDemo={isDemo} workspaceSlug="leynos" />
      ) : (
        <Observatory isDemo={isDemo} />
      )}
    </>
  );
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
