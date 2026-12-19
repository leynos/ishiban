/** @file Verify canonical Lody link construction over generated identities. */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import type {Session} from '../src/contracts';
import {groupSessions} from '../src/session-families';
import {type SessionDestination, familyDestination, resolveSessionDestination} from '../src/ui/session-destination';
import {createBoardSnapshot, firstSession} from './board-fixtures';

const TEMPLATE = firstSession(createBoardSnapshot());
const SLUG_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/u;
const DOT_SEGMENTS = new Set(['.', '..']);
const WEB_SLUG = fc.stringMatching(SLUG_PATTERN);
const NATIVE_ID = fc.stringMatching(/^[A-Za-z0-9_-]+$/u);
const UNICODE = fc.string({unit: 'binary'});

/** Build a real session record around one generated identity. */
function realSession(sessionId: string, overrides: Partial<Session> = {}): Session {
  return {...TEMPLATE, sessionId, source: 'metadata', freshness: 'synced', ...overrides};
}

/** Assert a native link names the displayed session and workspace. */
function expectNativeLink(target: SessionDestination, childId: string, workspaceId: string): void {
  expect(target.kind).toBe('link');
  if (target.kind !== 'link') return;
  const url = new URL(target.href);
  expect(decodeURIComponent(url.pathname.replace(/^\//u, ''))).toBe(childId);
  expect(url.searchParams.get('workspace')).toBe(workspaceId);
}

/** Build one root and running child family for the supplied identities. */
function childFamily(rootId: string, childId: string) {
  const root = realSession(rootId, {state: 'idle'});
  const child = realSession(childId, {parentSessionId: rootId, state: 'running'});
  const [family] = groupSessions([root, child], new Map());
  if (family === undefined) throw new Error('The generated root and child must form one family.');
  return family;
}

describe('web Lody destinations', () => {
  it('round-trips arbitrary root and child identities through a web link', () => {
    fc.assert(
      fc.property(UNICODE, UNICODE, WEB_SLUG, (rootId, childId, workspaceSlug) => {
        fc.pre(!DOT_SEGMENTS.has(rootId) && workspaceSlug !== 'workspace-id');
        const target = resolveSessionDestination({
          session: realSession(rootId),
          activitySession: realSession(childId),
          workspaceId: 'workspace-id',
          workspaceSlug
        });
        expect(target.kind).toBe('link');
        if (target.kind !== 'link') return;
        const url = new URL(target.href);
        expect(decodeURIComponent(url.pathname.split('/')[3] ?? '')).toBe(rootId);
        const expectedTab = rootId === childId ? null : `session:${childId}`;
        expect(url.searchParams.get('tab')).toBe(expectedTab);
      })
    );
  });

  it('uses the native route when the slug equals the workspace ID', () => {
    const target = resolveSessionDestination({
      session: realSession('root'),
      activitySession: realSession('child'),
      workspaceId: 'workspace-id',
      workspaceSlug: 'workspace-id'
    });
    expectNativeLink(target, 'child', 'workspace-id');
  });

  it('emits a web link only for a valid slug that differs from the workspace ID', () => {
    fc.assert(
      fc.property(UNICODE, NATIVE_ID, (workspaceSlug, workspaceId) => {
        const target = resolveSessionDestination({
          session: realSession('root'),
          activitySession: realSession('child'),
          workspaceId,
          workspaceSlug
        });
        const isWeb = workspaceSlug !== workspaceId && SLUG_PATTERN.test(workspaceSlug);
        expect(target.kind).toBe('link');
        if (target.kind !== 'link') return;
        expect(target.href.startsWith(isWeb ? 'https://lody.ai/' : 'lody://session/')).toBe(true);
      })
    );
  });

  it('refuses dot-segment identities on both routes', () => {
    for (const id of DOT_SEGMENTS) {
      const root = realSession('root');
      expect(resolveSessionDestination({session: realSession(id), workspaceId: 'w'}).kind).toBe('unavailable');
      expect(
        resolveSessionDestination({session: realSession(id), workspaceId: 'w', workspaceSlug: 'leynos'}).kind
      ).toBe('unavailable');
      expect(resolveSessionDestination({session: root, activitySession: realSession(id), workspaceId: 'w'}).kind).toBe(
        'unavailable'
      );
    }
  });
});

describe('native and family Lody destinations', () => {
  it('round-trips the displayed session and workspace through a native link', () => {
    fc.assert(
      fc.property(UNICODE, NATIVE_ID, NATIVE_ID, (rootId, childId, workspaceId) => {
        const target = resolveSessionDestination({
          session: realSession(rootId),
          activitySession: realSession(childId),
          workspaceId
        });
        expectNativeLink(target, childId, workspaceId);
      })
    );
  });

  it('reports a demo activity as synthetic', () => {
    fc.assert(
      fc.property(UNICODE, (sessionId) => {
        const target = resolveSessionDestination({
          session: realSession(sessionId),
          activitySession: realSession(sessionId, {source: 'demo'}),
          workspaceId: 'w',
          workspaceSlug: 'leynos'
        });
        expect(target.kind).toBe('synthetic');
      })
    );
  });

  it('resolves a family through its displayed child', () => {
    fc.assert(
      fc.property(UNICODE, NATIVE_ID, NATIVE_ID, (rootId, childId, workspaceId) => {
        fc.pre(rootId !== childId);
        const family = childFamily(rootId, childId);
        expect(family.activity.sessionId).toBe(childId);
        const target = familyDestination(family, workspaceId);
        expectNativeLink(target, childId, workspaceId);
      })
    );
  });
});

it('never encodes unsupported native identities or overlong routes', () => {
  fc.assert(
    fc.property(UNICODE, NATIVE_ID, (id, workspaceId) => {
      fc.pre(!/^[A-Za-z0-9_-]+$/u.test(id));
      expect(resolveSessionDestination({session: realSession(id), workspaceId})).toEqual({kind: 'unavailable'});
      expect(resolveSessionDestination({session: realSession('s1'), workspaceId: id})).toEqual({kind: 'unavailable'});
    })
  );
  const session = realSession('s1');
  const workspaceId = 'w'.repeat(8192 - 'lody://session/s1?workspace='.length);
  expectNativeLink(resolveSessionDestination({session, workspaceId}), 's1', workspaceId);
  expect(resolveSessionDestination({session, workspaceId: `${workspaceId}w`})).toEqual({kind: 'unavailable'});
});
