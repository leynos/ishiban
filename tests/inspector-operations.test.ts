/** @file Exercise the inspector's independent title query and refresh command over a recorded transport. */
import {expect, it, spyOn} from 'bun:test';
import {inspectorCommands, inspectorQueries} from '../src/ui/inspector-queries';

const scope = {workspaceId: 'w1', sessionId: 'public', revision: 17};
const identity = {workspaceId: 'w1', sessionId: 'public', lastEventId: 17};

it('reads the title memo without issuing a refresh', async () => {
  const transport = spyOn(globalThis, 'fetch').mockResolvedValue(Response.json({...identity, titles: {}, stack: {}}));
  try {
    await inspectorQueries.titles({...scope, signal: new AbortController().signal});
    expect(transport.mock.calls.map(([, init]) => init?.method)).toEqual(['GET']);
  } finally {
    transport.mockRestore();
  }
});

it('reports a failed command without issuing a cached read', async () => {
  const transport = spyOn(globalThis, 'fetch').mockResolvedValue(new Response(null, {status: 503}));
  try {
    const result = await inspectorCommands.refreshTitles({...scope, signal: new AbortController().signal});
    expect(result).toEqual({kind: 'failed', reason: 'unavailable'});
    expect(transport.mock.calls.map(([, init]) => init?.method)).toEqual(['POST']);
  } finally {
    transport.mockRestore();
  }
});

const refresh = {isPartial: false, failure: null, defaults: 'ok'};
for (const [name, payload, expected] of [
  ['success', {...identity, refresh}, {kind: 'refreshed'}],
  ['partial', {...identity, refresh: {...refresh, isPartial: true}}, {kind: 'failed', reason: 'partial'}],
  ['storage', {...identity, refresh: {...refresh, defaults: 'storage'}}, {kind: 'failed', reason: 'partial'}],
  ['foreign', {...identity, workspaceId: 'other', refresh}, {kind: 'failed', reason: 'unavailable'}]
] as const) {
  it(`reports ${name} refresh independently of the memo`, async () => {
    const transport = spyOn(globalThis, 'fetch').mockResolvedValue(Response.json(payload));
    try {
      expect(await inspectorCommands.refreshTitles({...scope, signal: new AbortController().signal})).toEqual(expected);
      expect(transport).toHaveBeenCalledTimes(1);
    } finally {
      transport.mockRestore();
    }
  });
}

it('skips a cancelled refresh even when the transport ignores cancellation', async () => {
  const transport = spyOn(globalThis, 'fetch').mockResolvedValue(Response.json({...identity, refresh}));
  try {
    expect(await inspectorCommands.refreshTitles({...scope, signal: AbortSignal.abort()})).toEqual({
      kind: 'failed',
      reason: 'cancelled'
    });
    expect(transport).not.toHaveBeenCalled();
  } finally {
    transport.mockRestore();
  }
});
