/** @file Verify the background work text shared by inspector and board. */
import {expect, it} from 'bun:test';
import {backgroundWorkDescription} from '../src/ui/board-model';
import {createBoardSnapshot, firstSession} from './board-fixtures';

it('describes background evidence only while work is active', () => {
  const session = {
    ...firstSession(createBoardSnapshot()),
    state: 'idle' as const,
    hasBackgroundTask: false,
    backgroundTaskSources: ['native_background', 'schedule'] as const
  };
  expect(backgroundWorkDescription(session)).toBeNull();
  expect(backgroundWorkDescription({...session, hasBackgroundTask: true})).toBe('native background, schedule');
  expect(backgroundWorkDescription({...session, hasBackgroundTask: true, backgroundTaskSources: []})).toBe(
    'Active background task'
  );
  expect(backgroundWorkDescription({...session, state: 'awaiting_background', backgroundTaskSources: []})).toBe(
    'Active background task'
  );
});
