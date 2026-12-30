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
import {stepExcerpt} from './step-excerpt';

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
  markdown?: string;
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
const CopyStepAction = createContext<(number: string, text: string) => void>(() => {});
interface CopyNotice {
  id: number;
  message: string;
  manual?: string;
}

/** Keep feedback mounted after Radix dismisses the selected menu item. */
function useCopyTask() {
  const sequence = useRef(0);
  const [notices, setNotices] = useState<CopyNotice[]>([]);
  function dismiss(id: number) {
    setNotices((current) => current.filter((item) => item.id !== id));
  }
  async function copyText(text: string, label: string) {
    const id = ++sequence.current;
    let message: string;
    let manual: string | undefined;
    try {
      await navigator.clipboard.writeText(text);
      message = `${label} copied`;
    } catch {
      message = `Could not copy ${label.toLowerCase()}. Check clipboard permissions.`;
      manual = text;
    }
    const notice: CopyNotice = {id, message};
    if (manual) notice.manual = manual;
    // Retain one failed excerpt for manual copying without accumulating documents.
    setNotices((current) => [...current.filter((item) => !manual || !item.manual), notice]);
  }
  return {
    copy: (number: string, task: Task) => copyText(excerpt(task), `Task ${number}`),
    copyStep: (number: string, text: string) => copyText(text, `Step ${number}`),
    notices,
    dismiss
  };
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
  const {copy, copyStep, notices, dismiss} = useCopyTask();
  if (source.scope.isDemo) return children;
  return (
    <Toast.Provider>
      <Actions.Provider value={source}>
        <CopyAction.Provider value={copy}>
          <CopyStepAction.Provider value={copyStep}>{children}</CopyStepAction.Provider>
        </CopyAction.Provider>
      </Actions.Provider>
      {notices.map((notice) => (
        <Toast.Root
          key={notice.id}
          duration={notice.manual ? Infinity : 5000}
          onOpenChange={(open) => {
            if (!open) dismiss(notice.id);
          }}
          className="alert bg-base-100 shadow-lg"
        >
          <Toast.Title>{notice.message}</Toast.Title>
          {notice.manual && (
            <label className="block text-sm">
              Copy manually
              <textarea className="textarea mt-1 max-h-[40vh] w-full" readOnly value={notice.manual} />
            </label>
          )}
          <Toast.Close aria-label="Dismiss notification" className="btn btn-sm btn-ghost">
            ×
          </Toast.Close>
        </Toast.Root>
      ))}
      <Toast.Viewport className="fixed bottom-4 right-4 z-50 flex max-h-[calc(100dvh-2rem)] w-fit flex-col gap-2 overflow-y-auto max-w-[calc(100vw-2rem)]" />
    </Toast.Provider>
  );
}

/** Scope the step menu to source Markdown from the displayed roadmap revision.
 * @param children Heading and visible actions button.
 * @param phaseNumber Parent phase from the validated export.
 * @param stepNumber Selected step from the same export.
 * @param onPrepare Select the step's prompt composer.
 * @returns A live context menu, or plain children in demo mode.
 */
export function StepMenu({
  children,
  phaseNumber,
  stepNumber,
  onPrepare
}: {
  children: ReactElement;
  phaseNumber: string;
  stepNumber: string;
  onPrepare?: () => void;
}) {
  const source = useContext(Actions);
  if (!source) return children;
  return (
    <ActionMenu trigger={children} label={`Step ${stepNumber}`}>
      {onPrepare && (
        <Menu.Item className="task-context-menu__item" onSelect={onPrepare}>
          Prepare step prompt
        </Menu.Item>
      )}
      <StepCopyItem markdown={source.markdown ?? ''} phaseNumber={phaseNumber} stepNumber={stepNumber} />
    </ActionMenu>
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
    <ActionMenu trigger={children} label={`Task ${target.number}`}>
      <Items source={source} target={target} />
    </ActionMenu>
  );
}

/** Offer a visible way to open the row's context menu.
 * @param number Task anchor.
 * @param kind Source section type, task by default.
 * @returns A menu button on live roadmaps.
 */
export function TaskMenuButton({number, kind = 'task'}: {number: string; kind?: 'task' | 'step'}) {
  if (!useContext(Actions)) return null;
  return (
    <button
      className="gist-btn gist-btn--sm"
      type="button"
      aria-haspopup="menu"
      aria-label={`Actions for ${kind} ${number}`}
      onClick={(event) => openContextMenu(event.currentTarget)}
    >
      •••
    </button>
  );
}

/** Share keyboard handling and portal layout across task and step actions. */
function ActionMenu({trigger, label, children}: {trigger: ReactElement; label: string; children: ReactNode}) {
  return (
    <Menu.Root>
      <TaskMenuTrigger>{trigger}</TaskMenuTrigger>
      <Menu.Portal>
        <Menu.Content className="task-context-menu" aria-label={`${label} actions`} collisionPadding={8}>
          <Menu.Label className="task-context-menu__title">{label}</Menu.Label>
          {children}
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}

/** Parse the document only for the step whose menu is mounted. */
function StepCopyItem(props: Parameters<typeof stepExcerpt>[0]) {
  const {stepNumber} = props;
  const copy = useContext(CopyStepAction);
  const text = stepExcerpt(props);
  return text ? (
    <Menu.Item className="task-context-menu__item" onSelect={() => void copy(stepNumber, text)}>
      Copy full step with context
    </Menu.Item>
  ) : (
    <Menu.Label role="status" className="task-context-menu__status bg-warning text-warning-content">
      Step source unavailable
    </Menu.Label>
  );
}
