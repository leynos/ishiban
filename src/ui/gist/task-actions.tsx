/** @file Open task-specific destinations only for the current source and workspace. */
import {Schema as S} from 'effect';
import {createContext, useContext, useState, useRef, type ReactElement, type ReactNode} from 'react';
import type {Session} from '../../contracts';
import {resolveSessionDestination} from '../session-destination';
import {useRead} from '../use-studio-read';
import * as Menu from '@radix-ui/react-context-menu';
import {TaskMenuTrigger, openContextMenu} from '../context-menu-trigger';
import * as Toast from '@radix-ui/react-toast';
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
}
interface Source {
  scope: Scope;
  path: string;
  revision: string;
  tasks: ReadonlyMap<string, Task>;
}
const Actions = createContext<Source | null>(null);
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
  if (!frame)
    return (
      <Menu.Label role="status" className="task-context-menu__status text-neutral">
        Checking for ExecPlan…
      </Menu.Label>
    );
  const matches = doc?.workspaceId === workspace && doc.repository === repository && doc.number === number;
  if (!matches)
    return (
      <Menu.Label role="status" className="task-context-menu__status bg-warning text-warning-content">
        ExecPlan lookup unavailable
      </Menu.Label>
    );
  if (!doc.plan) return null;
  const {commitOid, filename, branch} = doc.plan;
  return (
    <MenuLink
      href={`https://github.com/${repository}/blob/${commitOid}/docs/execplans/${encodeURIComponent(filename)}`}
    >
      View ExecPlan on GitHub · {branch}
    </MenuLink>
  );
}

/** Keep external destinations native links within Radix keyboard navigation. */
function MenuLink({href, children}: {href: string; children: ReactNode}) {
  return (
    <Menu.Item asChild className="task-context-menu__item">
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    </Menu.Item>
  );
}

/** Use the same parent and child tab routing as the board. */
function sessionUrl(scope: Scope, id: string | undefined) {
  const activitySession = scope.parents.find((s) => s.sessionId === id);
  if (!activitySession) return;
  const session = scope.parents.find((s) => s.sessionId === activitySession.parentSessionId) ?? activitySession;
  const link = resolveSessionDestination({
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

const CopyAction = createContext<(number: string, task: Task) => void>(() => {});

/** Keep feedback mounted after Radix dismisses the selected menu item. */
function useCopyTask() {
  const sequence = useRef(0);
  const [notices, setNotices] = useState<{id: number; message: string}[]>([]);
  function dismiss(id: number) {
    setNotices((current) => current.filter((item) => item.id !== id));
  }
  async function copy(number: string, task: Task) {
    const id = ++sequence.current;
    let message: string;
    try {
      await navigator.clipboard.writeText(excerpt(task));
      message = `Task ${number} copied`;
    } catch {
      message = `Could not copy task ${number}. Check clipboard permissions.`;
    }
    setNotices((current) => [...current, {id, message}]);
  }
  return {copy, notices, dismiss};
}

/** Mount the plan lookup only while the menu is open. */
function Items({source, target}: {source: Source; target: Target}) {
  const {scope, tasks, revision, path} = source;
  const copy = useContext(CopyAction);
  const task = tasks.get(target.number);
  const session = sessionUrl(scope, target.sessionId);
  const href = `https://github.com/${scope.repository}/blob/${revision}/${path}?plain=1#L${task?.sourceLine}`;
  return (
    <>
      <Menu.Label className="task-context-menu__title">Task {target.number}</Menu.Label>
      {task?.sourceLine && <MenuLink href={href}>View roadmap entry on GitHub</MenuLink>}
      {task && (
        <Menu.Item className="task-context-menu__item" onSelect={() => void copy(target.number, task)}>
          Copy entry with context
        </Menu.Item>
      )}
      {session && <MenuLink href={session}>Open session in Lody</MenuLink>}
      <PlanLink scope={scope} number={target.number} />
    </>
  );
}

/** Scope actions to a loaded live roadmap, excluding synthetic samples.
 * @param source Verified roadmap document.
 * @param children Structured workspace.
 * @returns Scoped menu and toast providers.
 */
export function TaskActions({source, children}: {source: Source; children: ReactNode}) {
  const {copy, notices, dismiss} = useCopyTask();
  if (source.scope.isDemo) return children;
  return (
    <Toast.Provider>
      <Actions.Provider value={source}>
        <CopyAction.Provider value={copy}>{children}</CopyAction.Provider>
      </Actions.Provider>
      {notices.map((notice) => (
        <Toast.Root
          key={notice.id}
          onOpenChange={(open) => {
            if (!open) dismiss(notice.id);
          }}
          className="alert bg-base-100 shadow-lg"
        >
          <Toast.Title>{notice.message}</Toast.Title>
          <Toast.Close aria-label="Dismiss notification" className="btn btn-sm btn-ghost">
            ×
          </Toast.Close>
        </Toast.Root>
      ))}
      <Toast.Viewport className="fixed bottom-4 right-4 z-50 flex max-h-[calc(100dvh-2rem)] w-fit flex-col gap-2 overflow-y-auto max-w-[calc(100vw-2rem)]" />
    </Toast.Provider>
  );
}

/** Wrap a ledger row or graph task without adding a layout element.
 * @param children Ledger row or SVG task link.
 * @param target Task number and optional session.
 * @returns A row with a menu for live documents.
 */
export function TaskMenu({children, ...target}: Target & {children: ReactElement}) {
  const source = useContext(Actions);
  if (!source) return children;
  return (
    <Menu.Root>
      <TaskMenuTrigger>{children}</TaskMenuTrigger>
      <Menu.Portal>
        <Menu.Content className="task-context-menu" aria-label={`Task ${target.number} actions`} collisionPadding={8}>
          <Items source={source} target={target} />
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}

/** Offer a visible way to open the row's context menu.
 * @param number Task anchor.
 * @returns A menu button on live roadmaps.
 */
export function TaskMenuButton({number}: {number: string}) {
  if (!useContext(Actions)) return null;
  return (
    <button
      className="gist-btn gist-btn--sm"
      type="button"
      aria-haspopup="menu"
      aria-label={`Actions for task ${number}`}
      onClick={(event) => openContextMenu(event.currentTarget)}
    >
      •••
    </button>
  );
}
