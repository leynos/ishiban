/** @file Open task-specific destinations only for the current source and workspace. */
import {Schema as S} from 'effect';
import {createContext, useContext, useEffect, useRef, useState, type ReactNode} from 'react';
import type {Session} from '../../contracts';
import {resolveLodyLinkTarget} from '../lody-link';
import {useRead} from '../use-studio-read';
import {CopyButton} from '../issue-studio/dispatch-builder';
import type {Task} from '../issue-studio/roadmap';

interface Scope {
  repository: string;
  workspace: string;
  workspaceSlug?: string;
  parents: readonly Session[];
  isDemo: boolean;
}
interface Target {
  number: string;
  sessionId: string | undefined;
  x: number;
  y: number;
}
interface Source {
  scope: Scope;
  path: string;
  revision: string;
  tasks: ReadonlyMap<string, Task>;
}
const Actions = createContext<((target: Target) => void) | null>(null);
const LocationSchema = S.Struct({
  commitOid: S.String.check(S.isPattern(/^[a-f0-9]{40}$/)),
  filename: S.String.check(S.isPattern(/^[^/\\]+\.md$/)),
  branch: S.String
});
const Plan = S.Struct({workspaceId: S.String, repository: S.String, number: S.String, plan: S.NullOr(LocationSchema)});

/** Link only to a response for this exact menu. */
function PlanLink({scope, number}: {scope: Scope; number: string}) {
  const {workspace, repository} = scope;
  const frame = useRead(`/api/v1/studio/roadmap?${new URLSearchParams({repo: repository, plan: number})}`, Plan);
  const doc = frame?.data;
  if (!frame) return <span role="status">Checking for ExecPlan…</span>;
  if (doc?.workspaceId !== workspace) return <span>ExecPlan lookup unavailable</span>;
  if (doc.repository !== repository || doc.number !== number) return <span>ExecPlan lookup unavailable</span>;
  if (!doc.plan) return <span>No matching ExecPlan</span>;
  const {commitOid, filename, branch} = doc.plan;
  return (
    <a
      target="_blank"
      rel="noopener noreferrer"
      href={`https://github.com/${repository}/blob/${commitOid}/docs/execplans/${encodeURIComponent(filename)}`}
    >
      View ExecPlan on GitHub · {branch}
    </a>
  );
}

/** Use the same parent and child tab routing as the board. */
function sessionUrl(scope: Scope, id: string | undefined) {
  const activitySession = scope.parents.find((s) => s.sessionId === id);
  if (!activitySession) return;
  const session = scope.parents.find((s) => s.sessionId === activitySession.parentSessionId) ?? activitySession;
  const link = resolveLodyLinkTarget({
    session,
    activitySession,
    workspaceId: scope.workspace,
    workspaceSlug: scope.workspaceSlug
  });
  return link.kind === 'link' ? link.href : undefined;
}

/** Preserve the original checkbox, nested criteria and section introductions. */
function excerpt(task: Task) {
  const headers =
    task.sections?.filter((s) => s.level === 2 || s.level === 3).flatMap((s) => [s.heading, s.intro]) ?? [];
  return [...headers, task.lines.join('\n')].filter(Boolean).join('\n\n');
}

/** Keep actions within the viewport and restore focus through the native dialog. */
function Popup({source, target, dismiss}: {source: Source; target: Target; dismiss: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const {scope, tasks, revision, path} = source;
  const task = tasks.get(target.number);
  const session = sessionUrl(scope, target.sessionId);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  const href = `https://github.com/${scope.repository}/blob/${revision}/${path}?plain=1#L${task?.sourceLine}`;
  return (
    <dialog
      ref={dialog}
      className="task-actions"
      aria-label={`Task ${target.number} actions`}
      onClose={dismiss}
      style={{left: `clamp(0px,${target.x}px,100vw - 19rem)`, top: `clamp(0px,${target.y}px,100dvh - 18rem)`}}
      onClick={(event) => {
        if (event.target === event.currentTarget) dialog.current?.close();
      }}
    >
      <div>
        <strong>Task {target.number}</strong>
        {task?.sourceLine && (
          <a href={href} target="_blank" rel="noopener noreferrer">
            View roadmap entry on GitHub
          </a>
        )}
        {task && <CopyButton label="Copy entry with context" text={excerpt(task)} />}
        {session && (
          <a href={session} target="_blank" rel="noopener noreferrer">
            Open session in Lody
          </a>
        )}
        <PlanLink scope={scope} number={target.number} />
        <button type="button" className="gist-btn" onClick={() => dialog.current?.close()}>
          Close
        </button>
      </div>
    </dialog>
  );
}

/** Scope menu lifetime to one loaded roadmap.
 * @param source Verified source.
 * @param children Ledger contents.
 * @returns Provider for the current task rows.
 */
export function TaskActions({source, children}: {source: Source; children: ReactNode}) {
  const [target, open] = useState<Target | null>(null);
  if (source.scope.isDemo) return children;
  return (
    <Actions.Provider value={open}>
      {children}
      {target && <Popup key={target.number} source={source} target={target} dismiss={() => open(null)} />}
    </Actions.Provider>
  );
}

/** Offer the same actions via a secondary click or a keyboard-operable button.
 * @param number Source anchor.
 * @param sessionId Current in-flight session, when present.
 * @returns Row handlers and trigger.
 */
export function useTaskActions(number: string, sessionId?: string) {
  const show = useContext(Actions);
  const open = (x: number, y: number) => show?.({number, sessionId, x, y});
  const onContextMenu = (event: React.MouseEvent) => {
    if (!show) return;
    if (event.cancelable) event.preventDefault();
    open(event.clientX, event.clientY);
  };
  const trigger = show && (
    <button
      className="gist-btn gist-btn--sm"
      type="button"
      aria-haspopup="dialog"
      aria-label={`Actions for task ${number}`}
      onClick={(e) => {
        const rect = e.currentTarget.getBoundingClientRect();
        open(rect.left, rect.bottom);
      }}
    >
      •••
    </button>
  );
  return {onContextMenu, trigger};
}
