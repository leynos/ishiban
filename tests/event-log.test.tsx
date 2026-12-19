/** @file Verify local chronology paging, data-source isolation and search. */
import {afterEach, expect, it, mock} from 'bun:test';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {EventLog} from '../src/ui/event-log';

const original = globalThis.fetch;
afterEach(() => {
  cleanup();
  globalThis.fetch = original;
});
const page = {
  workspaceId: 'one',
  indexedThrough: 90,
  next: 41,
  entries: Array.from({length: 80}, (_, index) => ({
    id: 120 - index,
    sessionId: 's1',
    recorded: '2026-12-19T12:00:00Z',
    kind: 'send',
    title: `Session ${index}`,
    detail: 'Turn started',
    repository: 'a/b',
    config: 'agent'
  }))
};

it('reads only requested pages, limits mounted rows and encodes filters', async () => {
  const spy = mock((url: RequestInfo | URL) =>
    Promise.resolve(Response.json(String(url).includes('before=') ? {...page, next: null, entries: []} : page))
  );
  globalThis.fetch = Object.assign(spy, {preconnect: () => null});
  const view = render(<EventLog isDemo workspace={undefined} />);
  expect(spy).not.toHaveBeenCalled();
  view.rerender(<EventLog isDemo={false} workspace="one" />);
  const older = await screen.findByRole('button', {name: 'Load older events'});
  expect(spy).toHaveBeenCalledTimes(1);
  expect(screen.queryAllByRole('listitem').length).toBeLessThan(80);
  fireEvent.click(older);
  await waitFor(() => expect(spy.mock.calls[1]?.[0]).toBe('/api/v1/event-log?before=41'));
  fireEvent.change(screen.getByLabelText('Repository'), {target: {value: 'a/b'}});
  fireEvent.change(screen.getByLabelText('Agent provider config'), {target: {value: 'agent'}});
  fireEvent.change(screen.getByLabelText('Search events'), {target: {value: 'c++'}});
  fireEvent.click(screen.getByText('Apply filters'));
  await waitFor(() => expect(spy.mock.calls[2]?.[0]).toBe('/api/v1/event-log?q=c%2B%2B&repository=a%2Fb&config=agent'));
});

it.each([
  {workspaceId: 'other'},
  {next: 42},
  {entries: [page.entries[0], page.entries[0]], next: null}
])('rejects inconsistent log frames %j', async (patch) => {
  globalThis.fetch = Object.assign(
    mock(() => Promise.resolve(Response.json({...page, ...patch}))),
    {preconnect: () => null}
  );
  render(<EventLog isDemo={false} workspace="one" />);
  expect(await screen.findByText(/Log unavailable/)).toBeTruthy();
});
