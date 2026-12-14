/** @file Verify formatted task tooltip content, delivery, dismissal and isolation. */
import {afterEach, describe, expect, it} from 'bun:test';
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session, Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {PROVISIONAL_BUDGET_NOTICE, taskTooltipFacts} from '../src/ui/board-model';
import {
  TASK_TOOLTIP_DELAY_MS,
  TASK_TOOLTIP_INSPECTOR_HINT,
  TaskTooltip,
  TaskTooltipProvider
} from '../src/ui/task-tooltip';
import {installManualTimers} from './manual-timers';
import {
  createBoardSnapshot,
  familyOf,
  firstSession,
  markByTitle,
  unknownRuntime,
  updateFirstSession
} from './board-fixtures';

afterEach(() => cleanup());

/** Render the board with the demo connection and return the interaction drivers. */
function renderTooltipBoard(snapshot: Snapshot = createBoardSnapshot(), user = userEvent.setup()) {
  const result = render(<Board connection="demo" snapshot={snapshot} />);
  return {user, rerender: result.rerender};
}

/** Deliver focus as a keyboard user would; Radix opens instantly and no timer runs. */
async function focusMark(mark: HTMLElement): Promise<void> {
  await act(async () => {
    mark.focus();
  });
}

/** Open one tooltip through the real pointer path and the shared hover delay. */
async function hoverOpen(user: ReturnType<typeof userEvent.setup>, mark: HTMLElement): Promise<void> {
  await user.hover(mark);
  await waitFor(() => expect(tooltipElement()).not.toBeNull(), {timeout: TASK_TOOLTIP_DELAY_MS + 2000});
}

/** Return the portalled tooltip element while one is mounted. */
function tooltipElement(): HTMLElement | null {
  return document.querySelector<HTMLElement>('.task-tooltip');
}

/** Return the open tooltip's value for one labelled row, independent of row order. */
function detailValue(label: string): string | undefined {
  const rows = [...(tooltipElement()?.querySelectorAll('dt') ?? [])];
  return rows.find((term) => term.textContent === label)?.nextElementSibling?.textContent;
}

/** Render one session alone so its mark and inspector text are unambiguous. */
function renderSingleSession(session: Session) {
  const snapshot = createBoardSnapshot();
  return renderTooltipBoard({...snapshot, sessions: [session]});
}

describe('task tooltip delivery', () => {
  it('opens on pointer hover only after the shared delay', async () => {
    renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    const clock = installManualTimers();
    try {
      fireEvent.pointerMove(mark, {pointerType: 'mouse'});
      expect(tooltipElement()).toBeNull();
      expect(mark.getAttribute('data-state')).toBe('closed');
      expect(clock.scheduledDelays()).toContain(TASK_TOOLTIP_DELAY_MS);

      await act(() => clock.advance(TASK_TOOLTIP_DELAY_MS - 1));
      expect(tooltipElement()).toBeNull();

      await act(() => clock.advance(1));
      expect(tooltipElement()).not.toBeNull();
      expect(mark.getAttribute('data-state')).toBe('delayed-open');
    } finally {
      clock.restore();
    }
  });
});

describe('task tooltip keyboard focus', () => {
  it('opens on a real Tab press from the control before the marks', async () => {
    const {user} = renderTooltipBoard();
    const reset = screen.getByRole('button', {name: 'Reset filters'});
    reset.focus();
    expect(document.activeElement === reset).toBe(true);

    await user.tab();

    const mark = markByTitle('Synthetic planning task 01');
    expect(document.activeElement === mark).toBe(true);
    expect(tooltipElement()).not.toBeNull();
    expect(mark.getAttribute('data-state')).toBe('instant-open');
  });

  it('opens immediately when keyboard focus arrives and portals outside the board', async () => {
    renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    const accessibleName = mark.getAttribute('aria-label');
    expect(mark.hasAttribute('title')).toBe(false);

    await focusMark(mark);

    const content = tooltipElement();
    expect(document.activeElement === mark).toBe(true);
    expect(mark.getAttribute('data-state')).toBe('instant-open');
    expect(content).not.toBeNull();
    if (content === null) throw new Error('The focused mark must render a tooltip.');
    expect(document.body.contains(content)).toBe(true);
    expect(content.closest('.board-scroll')).toBeNull();
    expect(mark.getAttribute('aria-label')).toBe(accessibleName);
    expect(mark.getAttribute('aria-describedby')).toBe(content.querySelector('[role="tooltip"]')?.id ?? null);
  });

  it('describes the PR, branch and inspector hint and hides the visual body from assistive technology', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    const {branchName} = firstSession(createBoardSnapshot());
    await focusMark(mark);

    const content = tooltipElement();
    if (content === null) throw new Error('The focused mark must render a tooltip.');
    const described = document.querySelector(`#${CSS.escape(mark.getAttribute('aria-describedby') ?? '')}`);
    expect(described?.textContent).toBe(`No pull request; branch ${branchName ?? ''}. ${TASK_TOOLTIP_INSPECTOR_HINT}`);
    expect(content.querySelector('[aria-hidden="true"] .task-tooltip__title')).not.toBeNull();
    await user.keyboard('{Escape}');
  });

  it('keeps aria-describedby only while the tooltip is open', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    expect(mark.hasAttribute('aria-describedby')).toBe(false);

    await focusMark(mark);
    await waitFor(() => expect(mark.hasAttribute('aria-describedby')).toBe(true));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(mark.hasAttribute('aria-describedby')).toBe(false));
    expect(tooltipElement()).toBeNull();
  });
});

describe('task tooltip dismissal', () => {
  it('dismisses on Escape while focus stays on the trigger', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    await focusMark(mark);
    expect(tooltipElement()).not.toBeNull();

    await user.keyboard('{Escape}');

    await waitFor(() => expect(tooltipElement()).toBeNull());
    expect(document.activeElement === mark).toBe(true);
    expect(screen.queryByRole('complementary', {name: 'Session inspector'})).toBeNull();
  });

  it('closes only the tooltip on the first Escape and the inspector on the second', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    const otherMark = markByTitle('Synthetic planning task 02');
    await user.click(mark);
    const closeButton = screen.getByRole('button', {name: 'Close session inspector'});
    expect(screen.getByRole('complementary', {name: 'Session inspector'})).toBeTruthy();

    // Move focus into the dock, then open another mark's tooltip with the pointer.
    await act(async () => {
      closeButton.focus();
    });
    await hoverOpen(user, otherMark);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(tooltipElement()).toBeNull());
    expect(screen.getByRole('complementary', {name: 'Session inspector'})).toBeTruthy();

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('complementary', {name: 'Session inspector'})).toBeNull());
    expect(document.activeElement === mark).toBe(true);

    // Restored focus reopens the tooltip, and a further Escape closes only that.
    await waitFor(() => expect(tooltipElement()).not.toBeNull());
    await user.keyboard('{Escape}');
    await waitFor(() => expect(tooltipElement()).toBeNull());
    expect(screen.queryByRole('complementary', {name: 'Session inspector'})).toBeNull();
  });
});

describe('task tooltip activation and pointer travel', () => {
  it('leaves no tooltip after pointer activation opens the inspector', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    await hoverOpen(user, mark);

    await user.click(mark);

    expect(screen.getByRole('complementary', {name: 'Session inspector'})).toBeTruthy();
    await waitFor(() => expect(tooltipElement()).toBeNull());
    expect(mark.getAttribute('aria-pressed')).toBe('true');
  });

  it('keeps its content readable when the pointer moves into the tooltip', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    await hoverOpen(user, mark);
    const content = tooltipElement();
    if (content === null) throw new Error('The hovered mark must render a tooltip.');

    await user.hover(content);

    expect(tooltipElement()).not.toBeNull();
    expect(mark.getAttribute('data-state')).not.toBe('closed');
  });

  it('offers no focusable control inside the tooltip', async () => {
    renderTooltipBoard();
    await focusMark(markByTitle('Synthetic planning task 01'));

    const content = tooltipElement();
    if (content === null) throw new Error('The focused mark must render a tooltip.');
    expect(content.querySelectorAll('a, button, input, select, textarea, [tabindex]')).toHaveLength(0);
  });

  it('activates the inspector from the keyboard', async () => {
    const {user} = renderTooltipBoard();
    const mark = markByTitle('Synthetic planning task 01');
    await focusMark(mark);
    expect(document.activeElement === mark).toBe(true);

    await user.keyboard('{Enter}');

    expect(screen.getByRole('complementary', {name: 'Session inspector'}).textContent).toContain(
      'Synthetic planning task 01'
    );
  });
});

describe('task tooltip content', () => {
  it('shows the title, labelled details, condition fallback and inspector hint', async () => {
    const session: Session = {...firstSession(createBoardSnapshot()), latestTurn: null};
    renderSingleSession(session);
    await focusMark(markByTitle(session.title));

    const content = tooltipElement();
    if (content === null) throw new Error('The focused mark must render a tooltip.');
    expect(content.querySelector('.task-tooltip__title')?.textContent).toBe(session.title);
    expect([...content.querySelectorAll('dt')].map((term) => term.textContent)).toEqual([
      'Repository',
      'Branch',
      'Pull request',
      'Workflow stage',
      'Current tab activity',
      'Condition',
      'Evidence'
    ]);
    expect(detailValue('Repository')).toBe('demo/repository-001');
    expect(detailValue('Branch')).toBe(session.branchName ?? '');
    expect(detailValue('Pull request')).toBe('No pull request');
    expect(detailValue('Workflow stage')).toBe('Planning');
    expect(detailValue('Condition')).toBe('None reported');
    expect(detailValue('Evidence')).toBe('Synthetic demo record');
    expect(content.textContent).toContain(TASK_TOOLTIP_INSPECTOR_HINT);
    expect(content.textContent).not.toContain(session.stageReason);
  });

  it('shows independent workflow, activity, condition and evidence facts', async () => {
    const blocked: Session = {
      ...firstSession(createBoardSnapshot()),
      state: 'waiting',
      latestTurn: {userTurnId: 'turn-9', state: 'failed', error: 'Provider rejected the turn'},
      title: 'Waiting on review'
    };
    renderSingleSession(blocked);
    await focusMark(markByTitle('Waiting on review'));

    expect(detailValue('Workflow stage')).toBe('Planning');
    expect(detailValue('Current tab activity')).toBe('waiting');
    expect(detailValue('Condition')).toBe('blocked; last known turn failed');
    expect(detailValue('Evidence')).toBe('Synthetic demo record');
    expect(tooltipElement()?.textContent).not.toContain('Provider rejected the turn');
  });

  it('reports unknown activity and missing repository without inferring either', async () => {
    const unknown: Session = {
      ...firstSession(createBoardSnapshot()),
      ...unknownRuntime('b'.repeat(64)),
      repoFullName: null
    };
    renderSingleSession(unknown);
    await focusMark(markByTitle('Synthetic planning task 01'));

    expect(detailValue('Repository')).toBe('Repository not supplied');
    expect(detailValue('Current tab activity')).toBe('unknown');
    expect(detailValue('Condition')).toBe('None reported');
  });

  it('renders an upstream title as literal text rather than markup', async () => {
    const hostile: Session = {
      ...firstSession(createBoardSnapshot()),
      title: '<script>window.alert(1)</script> Release note'
    };
    renderSingleSession(hostile);
    await focusMark(markByTitle('Release note'));

    const title = tooltipElement()?.querySelector('.task-tooltip__title');
    expect(title?.textContent).toBe('<script>window.alert(1)</script> Release note');
    expect(title?.querySelector('script')).toBeNull();
  });
});

describe('task tooltip provisional selection', () => {
  it('renders the budget-limited provisional notice and describes it', async () => {
    const session = firstSession(createBoardSnapshot());
    const facts = taskTooltipFacts(
      familyOf(session, {recencyIncomplete: true, recencyBudgetLimited: true}),
      'demo/repository-001',
      5
    );
    render(
      <TaskTooltipProvider>
        <TaskTooltip facts={facts}>
          <button type="button">Task</button>
        </TaskTooltip>
      </TaskTooltipProvider>
    );
    const trigger = screen.getByRole('button', {name: 'Task'});
    await act(async () => {
      trigger.focus();
    });

    expect(screen.getByText(PROVISIONAL_BUDGET_NOTICE)).toBeTruthy();
    expect(screen.getByRole('tooltip').textContent).toContain(PROVISIONAL_BUDGET_NOTICE);
  });
});

describe('task tooltip and family selection', () => {
  it('describes the selected child tab while keeping the root task context', async () => {
    const snapshot = createBoardSnapshot();
    const root = {
      ...firstSession(snapshot),
      sessionId: 'root-family',
      title: 'Root planning work',
      stage: 'refine' as const
    };
    const child = {
      ...root,
      sessionId: 'child-family',
      parentSessionId: 'root-family',
      title: 'Child execution',
      state: 'running' as const
    };
    renderTooltipBoard({...snapshot, sessions: [root, child]});
    await focusMark(markByTitle('Root planning work'));

    expect(tooltipElement()?.querySelector('.task-tooltip__title')?.textContent).toBe('Root planning work');
    expect(detailValue('Workflow stage')).toBe('Refine');
    expect(detailValue('Current tab activity')).toBe('running');
  });
});

describe('task tooltip isolation', () => {
  it('leaves empty cells without tooltips, state or descriptions', () => {
    renderTooltipBoard();

    const emptyCells = [...document.querySelectorAll<HTMLElement>('.session-mark--empty')];
    expect(emptyCells.length).toBeGreaterThan(0);
    for (const cell of emptyCells) {
      expect(cell.hasAttribute('data-state')).toBe(false);
      expect(cell.hasAttribute('aria-describedby')).toBe(false);
      expect(cell.hasAttribute('title')).toBe(false);
      expect(cell.tagName).toBe('SPAN');
    }
  });

  it('renders no portal content during static markup rendering', async () => {
    const {renderToStaticMarkup} = await import('react-dom/server');
    const markup = renderToStaticMarkup(<Board connection="demo" snapshot={createBoardSnapshot()} />);

    expect(markup).toContain('class="session-mark');
    expect(markup).not.toContain('task-tooltip');
    expect(markup).not.toContain('data-radix-popper-content-wrapper');
  });

  it('reflects updated facts without a pulse, cursor or revision change', async () => {
    const initial = createBoardSnapshot();
    const {rerender} = renderTooltipBoard(initial);
    const updated = updateFirstSession(initial, {title: 'Renamed planning task'});

    rerender(<Board connection="demo" snapshot={updated} />);
    const renamed = markByTitle('Renamed planning task');
    await focusMark(renamed);

    expect(tooltipElement()?.querySelector('.task-tooltip__title')?.textContent).toBe('Renamed planning task');
    expect(renamed.getAttribute('data-update-revision')).toBeNull();
    expect(renamed.querySelector('[data-session-update-pulse]')).toBeNull();
    expect(initial.cursor).toBe(updated.cursor);
  });
});
