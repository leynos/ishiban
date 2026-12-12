/** @file Mount live and synthetic repository link scenarios for board tests. */
import {render} from '@testing-library/react';
import type {Session, Snapshot} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';
import {Board} from '../src/ui/board';
import {SessionInspector} from '../src/ui/session-inspector';
import {createBoardSnapshot, firstSession} from './board-fixtures';

/** Build a small live snapshot spanning table rows, exceptions, and an unavailable repository. */
function makeLiveSnapshot(): Snapshot {
  const base = firstSession(createBoardSnapshot());
  const tableSession: Session = {
    ...base,
    sessionId: 'live-table-1',
    repoFullName: 'leynos/ishiban',
    source: 'persisted',
    stage: 'building'
  };
  const exceptionSession: Session = {
    ...base,
    sessionId: 'live-exception-1',
    repoFullName: 'leynos/netsuke',
    source: 'metadata',
    stage: 'unclassified'
  };
  const missingRepoSession: Session = {
    ...base,
    sessionId: 'live-missing-1',
    repoFullName: null,
    source: 'metadata',
    stage: 'planning'
  };
  return {
    ...createBoardSnapshot(),
    sessions: [tableSession, exceptionSession, missingRepoSession]
  };
}

/**
 * Mount a full board so the links can be checked in their real containers.
 * @param source Select live repository names or the synthetic workspace.
 * @returns The rendered board container.
 * @example
 * repositoryBoard('demo').querySelector('.repository-link'); // null
 */
export function repositoryBoard(source: 'live' | 'demo'): HTMLElement {
  const snapshot = source === 'live' ? makeLiveSnapshot() : createDemoSnapshot();
  const connection = source === 'live' ? 'Test snapshot' : 'Demo data';
  return render(<Board connection={connection} snapshot={snapshot} />).container;
}

/**
 * Keep the inspected session fixed while switching its source.
 * @param source Evidence origin that controls repository link visibility.
 * @returns An inspector for the same repository in either case.
 * @example
 * render(repositoryInspector('persisted')).rerender(repositoryInspector('demo'));
 */
export function repositoryInspector(source: 'persisted' | 'demo') {
  const session = {...firstSession(createBoardSnapshot()), repoFullName: 'leynos/ishiban', source};
  return (
    <SessionInspector
      currentGeneration={1}
      onClose={() => {}}
      session={session}
      workspaceId="workspace-1"
      workspaceSlug="leynos"
    />
  );
}
