/** @file Reject history frames that do not match the active board selection. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import {createDemoSnapshot} from '../src/demo';
import {Conversation} from '../src/ui/session-viewer/history';

const fetchBeforeTest = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = fetchBeforeTest;
  cleanup();
});
const entry = {index: 1, id: 'one', role: 'user', author: null, timestamp: null, text: '<mark>literal</mark>'};
const selection = createDemoSnapshot().sessions[0];
if (!selection) throw new Error('Expected one sample session');
const session = {...selection, sessionId: 'one/child', lastEventId: 12};
const expected = {workspaceId: 'w1', sessionId: session.sessionId, revision: 12, total: 1, entries: [entry]};
/** Provide a frame without contacting a real session. */
function open(frame: typeof expected) {
  const spy = mock(() => Promise.resolve(Response.json(frame)));
  globalThis.fetch = Object.assign(spy, {preconnect: () => null});
  render(<Conversation session={session} workspaceId="w1" isDemo={false} />);
  return spy;
}
it.each([
  {workspaceId: 'other'},
  {sessionId: 'other'},
  {revision: 11},
  {total: 0}
])('rejects a foreign or inconsistent history frame %j', async (patch) => {
  open({...expected, ...patch});
  expect(await screen.findByText(/History unavailable/)).toBeTruthy();
  expect(screen.queryByText(entry.text)).toBeNull();
});
it('encodes a raw child ID in a query and renders prose literally', async () => {
  const spy = open(expected);
  expect(await screen.findByText(entry.text)).toBeTruthy();
  expect(document.querySelector('mark')).toBeNull();
  expect(spy).toHaveBeenCalledWith(
    '/api/v1/studio/history?workspaceId=w1&sessionId=one%2Fchild&revision=12',
    expect.objectContaining({cache: 'no-store'})
  );
});
