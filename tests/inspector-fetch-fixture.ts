/** @file Share the inspector's explicit refresh and subsequent read protocol. */
import {spyOn} from 'bun:test';

/** Build the explicit refresh response for one detail response's identity.
 * @param detail Read response to clone without consuming its body.
 * @returns A successful refresh carrying the same identifiers.
 */
export async function refreshResponse(detail: Response): Promise<Response> {
  // SAFETY: the fixture body is JSON; the identity fields stay unknown.
  const body = (await detail.clone().json()) as {
    workspaceId?: unknown;
    sessionId?: unknown;
    lastEventId?: unknown;
  };
  return Response.json({
    workspaceId: body.workspaceId,
    sessionId: body.sessionId,
    lastEventId: body.lastEventId,
    refresh: {isPartial: false, failure: null, defaults: 'ok'}
  });
}

/** Install method-aware responses for the explicit refresh and read-only query.
 * @param makeResponse Supply cached details for the requested resource.
 * @returns A fetch spy for assertions and restoration after the test.
 */
export function mockDetailResponse(makeResponse: (input: RequestInfo | URL) => Response) {
  const fetchFixture = Object.assign(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const detail = makeResponse(input);
      return init?.method === 'POST' ? refreshResponse(detail) : detail;
    },
    {preconnect: () => null}
  );
  return spyOn(globalThis, 'fetch').mockImplementation(fetchFixture);
}
