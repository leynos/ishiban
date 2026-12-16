/** @file Exercise the browser boundary for non-sensitive roadmap preferences. */
import {afterEach, expect, it, spyOn} from 'bun:test';
import {Schema} from 'effect';
import {readChoice, saveChoice} from '../src/ui/gist/preferences';

const scope = {workspace: 'one', isDemo: false};
const views = Schema.Literals(['ledger', 'graph']);
afterEach(() => globalThis.localStorage.clear());

it('isolates live workspaces and rejects unsupported saved choices', () => {
  saveChoice(scope, 'view', 'graph');
  expect(readChoice(scope, 'view', views, 'ledger')).toBe('graph');
  expect(readChoice({...scope, workspace: 'two'}, 'view', views, 'ledger')).toBe('ledger');
  expect(readChoice({...scope, isDemo: true}, 'view', views, 'ledger')).toBe('ledger');
  saveChoice(scope, 'view', 'obsolete');
  expect(readChoice(scope, 'view', views, 'ledger')).toBe('ledger');
});

it('keeps navigation available when browser storage refuses writes', () => {
  const write = spyOn(globalThis.localStorage, 'setItem').mockImplementation(() => {
    throw new Error('Storage unavailable');
  });
  try {
    expect(() => saveChoice(scope, 'project', 'org/repo')).not.toThrow();
  } finally {
    write.mockRestore();
  }
});
