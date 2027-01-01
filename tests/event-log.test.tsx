/** @file Verify local chronology paging, data-source isolation and search. */
import {afterEach, beforeEach, expect, it, mock} from 'bun:test';
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import fc from 'fast-check';
import {EventLog, type Page, validate} from '../src/ui/event-log';

const original = globalThis.fetch;
// Happy DOM has no layout. Give elements a height so the window can hold rows.
const sizes = ['clientHeight', 'offsetHeight'] as const;
const layout = sizes.map((name) => [name, Object.getOwnPropertyDescriptor(HTMLElement.prototype, name)] as const);
beforeEach(() => {
  for (const name of sizes) Object.defineProperty(HTMLElement.prototype, name, {configurable: true, get: () => 104});
});
afterEach(() => {
  cleanup();
  for (const [name, descriptor] of layout) {
    if (descriptor) Object.defineProperty(HTMLElement.prototype, name, descriptor);
    else Reflect.deleteProperty(HTMLElement.prototype, name);
  }
  globalThis.fetch = original;
});
const page = {
  workspaceId: 'one',
  indexedThrough: 90,
  isIndexing: false,
  repositories: ['a/b'],
  configs: ['agent'],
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
  expect(screen.getByText('Demo sessions have no recorded events.')).toBeTruthy();
  expect(screen.getByRole<HTMLButtonElement>('button', {name: 'Refresh log'}).disabled).toBe(true);
  expect(spy).not.toHaveBeenCalled();
  view.rerender(<EventLog isDemo={false} workspace="one" />);
  const older = await screen.findByRole('button', {name: 'Load older events'});
  await screen.findByText('Session 0');
  expect(spy).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryAllByRole('listitem').length).toBeGreaterThan(0));
  expect(screen.queryAllByRole('listitem').length).toBeLessThan(80);
  for (const [id, value] of [
    ['repository', 'a/b'],
    ['config', 'agent']
  ] as const) {
    const choices = view.container.querySelectorAll<HTMLOptionElement>(`#log-${id} option`);
    expect(Array.from(choices, (option) => option.value)).toEqual([value]);
  }
  fireEvent.click(older);
  await waitFor(() => expect(spy.mock.calls[1]?.[0]).toBe('/api/v1/event-log?before=41'));
  fireEvent.change(screen.getByLabelText('Repository'), {target: {value: 'a/b'}});
  fireEvent.change(screen.getByLabelText('Agent provider config'), {target: {value: 'agent'}});
  fireEvent.change(screen.getByLabelText('Search events'), {target: {value: 'c++'}});
  fireEvent.click(screen.getByText('Apply filters'));
  await waitFor(() => expect(spy.mock.calls[2]?.[0]).toBe('/api/v1/event-log?q=c%2B%2B&repository=a%2Fb&config=agent'));
  fireEvent.click(screen.getByRole('button', {name: 'Clear'}));
  for (const label of ['Repository', 'Agent provider config', 'Search events']) {
    expect(screen.getByLabelText<HTMLInputElement>(label).value).toBe('');
  }
  await waitFor(() => expect(spy.mock.calls[3]?.[0]).toBe('/api/v1/event-log?'));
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

it('aborts a superseded read and never renders its late rows', async () => {
  const pending: {resolve: (response: Response) => void; signal: AbortSignal | null | undefined}[] = [];
  const held = (_url: RequestInfo | URL, init?: RequestInit) =>
    new Promise<Response>((resolve) => pending.push({resolve, signal: init?.signal}));
  globalThis.fetch = Object.assign(mock(held), {preconnect: () => null});
  render(<EventLog isDemo={false} workspace="one" />);
  await waitFor(() => expect(pending).toHaveLength(1));
  fireEvent.change(screen.getByLabelText('Search events'), {target: {value: 'new'}});
  fireEvent.click(screen.getByText('Apply filters'));
  await waitFor(() => expect(pending).toHaveLength(2));
  expect(pending[0]?.signal?.aborted).toBe(true);
  const only = (title: string) => Response.json({...page, next: null, entries: [{...page.entries[0], id: 7, title}]});
  await act(async () => pending[1]?.resolve(only('Current row')));
  await screen.findByText('Current row');
  await act(async () => pending[0]?.resolve(only('Stale row')));
  await act(() => Bun.sleep(0));
  expect(screen.queryByText('Stale row')).toBeNull();
  expect(screen.getByRole('status').textContent).toContain('1 events loaded');
});

/** Strictly descending entry keys below the cursor ceiling. */
const ids = fc
  .uniqueArray(fc.integer({min: 1, max: 10_000}), {minLength: 2, maxLength: 20})
  .map((values) => values.toSorted((left, right) => right - left));

/** Build a decoded frame whose entries carry these keys. */
function frame(keys: readonly number[]): typeof Page.Type {
  const template = page.entries[0];
  return {
    workspaceId: 'one',
    indexedThrough: 90,
    isIndexing: false,
    next: keys.at(-1) ?? null,
    entries: keys.map((id) => ({
      id,
      sessionId: 's1',
      recorded: template?.recorded ?? '',
      kind: 'send',
      title: '',
      detail: '',
      repository: '',
      config: ''
    }))
  };
}

it('accepts only its own workspace, ordered entries and a matching continuation', () => {
  fc.assert(
    fc.property(ids, fc.nat(), (keys, pick) => {
      const good = frame(keys);
      const first = keys[0] ?? 0;
      const index = 1 + (pick % (keys.length - 1));
      const repeated = keys.with(index, keys[index - 1] ?? 0);
      const swapped = keys.with(index, keys[index - 1] ?? 0).with(index - 1, keys[index] ?? 0);
      expect(() => validate(good, 'one', null)).not.toThrow();
      expect(() => validate(good, undefined, first + 1)).not.toThrow();
      expect(() => validate(good, 'other', null)).toThrow('Foreign workspace');
      expect(() => validate(good, 'one', first)).toThrow('Invalid chronology');
      expect(() => validate(frame(repeated), 'one', null)).toThrow('Invalid chronology');
      expect(() => validate(frame(swapped), 'one', null)).toThrow('Invalid chronology');
      expect(() => validate({...good, next: first}, 'one', null)).toThrow('Invalid continuation');
    })
  );
});

it('keeps three pages while continuing into older history', async () => {
  const read = (url: RequestInfo | URL) => {
    const before = Number(new URL(String(url), 'http://localhost').searchParams.get('before') ?? 401);
    const entries = page.entries.map((row, index) => ({
      ...row,
      id: before - index - 1,
      title: `Event ${before - index - 1}`
    }));
    return Promise.resolve(Response.json({...page, entries, next: before === 81 ? null : before - 80}));
  };
  globalThis.fetch = Object.assign(mock(read), {preconnect: () => null});
  render(<EventLog isDemo={false} workspace="one" />);
  for (const count of [80, 160, 240, 240]) {
    await screen.findByText(new RegExp(`^${count} events loaded`));
    fireEvent.click(screen.getByText('Load older events'));
  }
  await waitFor(() => expect(screen.queryByText('Load older events') === null).toBe(true));
  expect(screen.getByRole('status').textContent).toContain('240 events loaded');
  expect(await screen.findByText('Event 240')).toBeTruthy();
  fireEvent.click(screen.getByText('Apply filters'));
  expect(await screen.findByText('Event 400')).toBeTruthy();
});

it('distinguishes an empty journal from one that is still being indexed', async () => {
  const current = {...page, entries: page.entries.slice(0, 1), next: null};
  const empty = {...current, indexedThrough: 0, entries: []};
  const unread = {...empty, isIndexing: true};
  const pages = [empty, unread, {...current, indexedThrough: 7, isIndexing: true}, current];
  globalThis.fetch = Object.assign(
    mock(() => Promise.resolve(Response.json(pages.shift()))),
    {preconnect: () => null}
  );
  render(<EventLog isDemo={false} workspace="one" />);
  await screen.findByText('No events recorded for one.');
  expect(screen.queryByText(/Still indexing/)).toBeNull();
  fireEvent.click(screen.getByText('Apply filters'));
  await screen.findByText('No events indexed yet for one.');
  expect(screen.getByText(/It has reached entry 0/)).toBeTruthy();
  fireEvent.click(screen.getByText('Apply filters'));
  await screen.findByText(/Still indexing the journal, oldest events first. It has reached entry 7/);
  expect(screen.getByText('Session 0')).toBeTruthy();
  fireEvent.click(screen.getByText('Apply filters'));
  await waitFor(() => expect(screen.queryByText(/Still indexing/) === null).toBe(true));
});

it('names the workspace and checkpoint on an empty page and a filter miss, then restores rows', async () => {
  const empty = {...page, indexedThrough: 42, entries: [], next: null};
  const pages = [empty, {...empty, indexedThrough: 43}];
  const read = mock(() => Promise.resolve(Response.json(pages.shift() ?? page)));
  globalThis.fetch = Object.assign(read, {preconnect: () => null});
  render(<EventLog isDemo={false} workspace="one" />);
  await screen.findByText(/No events recorded for one through journal entry 42/);
  fireEvent.change(screen.getByLabelText('Search events'), {target: {value: 'missing'}});
  fireEvent.click(screen.getByText('Apply filters'));
  await screen.findByText(
    'No matching events for one through journal entry 43. Clear filters to see all recorded events.'
  );
  fireEvent.click(screen.getByText('Clear'));
  expect(await screen.findByText('Session 0')).toBeTruthy();
  expect(read).toHaveBeenCalledTimes(3);
});
