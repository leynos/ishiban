/** @file Verify ordered bootstrap frames establish a quiet board baseline. */
import {afterEach, expect, it} from 'bun:test';
import {act, cleanup, render, screen} from '@testing-library/react';
import {useSyncExternalStore} from 'react';
import {createBoardStore, type BoardStore} from '../src/board-feed';
import type {Session, Collector} from '../src/contracts';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, firstSession} from './board-fixtures';

afterEach(cleanup);

/** Report whether a frame reached the rendered board under its current workspace. */
function publish(store: BoardStore, cursor: number, projection: Session | Collector): void {
  const workspaceId = store.getSnapshot().snapshot?.workspaceId;
  if (!workspaceId) throw new Error('Expected an initial board');
  const accepted =
    'sessionId' in projection
      ? store.journal({kind: 'session', workspaceId, cursor, sessionId: projection.sessionId, projection})
      : store.journal({kind: 'collector', workspaceId, cursor, projection});
  expect(accepted.ok).toBe(true);
}

/** Render the actual board subscription while each stored event is applied. */
function LiveBoard({store}: {readonly store: BoardStore}) {
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return state.snapshot ? <Board connection={state.connection} snapshot={state.snapshot} /> : null;
}

it('keeps each bootstrap catalogue frame quiet and pulses a later change', () => {
  const base = createBoardSnapshot();
  const first = firstSession(base);
  const initial = {
    ...base,
    cursor: 100,
    collector: {...base.collector, state: 'catalogue_ready', generation: 2},
    sessions: [{...first, source: 'metadata', state: 'unknown'}]
  } as const;
  const store = createBoardStore((notify) => notify());
  store.replace(initial);
  render(<LiveBoard store={store} />);

  const observed = {...initial.sessions[0], lastEventId: 101, state: 'running', source: 'persisted'} as const;
  act(() => publish(store, 101, observed));
  const liveMark = screen.getByRole('button', {name: /Synthetic planning task 01/u});
  expect(liveMark.className).toContain('activity-running');
  expect(document.querySelectorAll('[data-session-update-pulse]').length).toBe(0);

  const enriched = {
    ...observed,
    lastEventId: 102,
    title: 'Bootstrap association',
    repoFullName: 'demo/enriched',
    stage: 'ready',
    pullRequests: [{url: 'https://github.com/acme/repo/pull/1', title: 'Plan: Bootstrap', status: 'open'}]
  } as const;
  act(() => publish(store, 102, enriched));
  expect(screen.getByRole('button', {name: /Bootstrap association/u})).toBeTruthy();
  expect(document.querySelectorAll('[data-session-update-pulse]').length).toBe(0);

  const catalogueOnly = {...enriched, sessionId: 'catalogue-only', title: 'Catalogue only', lastEventId: 103};
  act(() => publish(store, 103, catalogueOnly));
  expect(screen.getByRole('button', {name: /Catalogue only/u})).toBeTruthy();
  expect(document.querySelectorAll('[data-session-update-pulse]').length).toBe(0);

  act(() => publish(store, 104, {...initial.collector, state: 'following'}));
  expect(document.querySelectorAll('[data-session-update-pulse]').length).toBe(0);

  act(() => publish(store, 105, {...enriched, lastEventId: 105, title: 'Later task change'}));
  const later = screen.getByRole('button', {name: /Later task change/u});
  expect(later.getAttribute('data-update-revision')).toBe('105');
  expect(later.querySelector('[data-session-update-pulse]')).not.toBeNull();
});

it('keeps reconnect quiet for its own sessions while a sibling remains live', () => {
  const base = createBoardSnapshot();
  const first = firstSession(base);
  const local = {...first, sessionId: 'local-1', providerInstance: 'local', title: 'Local task'};
  const source = {...base.collector, generation: 2, state: 'following', providerInstance: 'local'};
  const health = {...base.collector, state: 'following', sources: [source]};
  const store = createBoardStore((notify) => notify());
  store.replace({...base, cursor: 100, collector: health, sessions: [first, local]});
  render(<LiveBoard store={store} />);
  const restart = {...source, generation: 3, state: 'connecting'};
  act(() => publish(store, 101, {...health, sources: [restart]}));
  act(() => publish(store, 102, {...local, lastEventId: 102, title: 'Reconnect baseline'}));
  expect(document.querySelectorAll('[data-session-update-pulse]').length).toBe(0);
  act(() => publish(store, 103, {...first, lastEventId: 103, title: 'Primary progress'}));
  expect(screen.getByRole('button', {name: /Primary progress/u}).getAttribute('data-update-revision')).toBe('103');
  act(() => publish(store, 104, {...health, sources: [{...restart, state: 'following'}]}));
  act(() => publish(store, 105, {...local, lastEventId: 105, title: 'Local progress'}));
  expect(screen.getByRole('button', {name: /Local progress/u}).getAttribute('data-update-revision')).toBe('105');
});
