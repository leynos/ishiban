/** @file Compare decoded browser state after Falcon replay with a fresh HTTP snapshot. */
import {expect, it, spyOn} from 'bun:test';
import {waitFor} from '@testing-library/react';
import {Schema} from 'effect';
import {createBoardStore} from '../src/board-feed';
import {liveFeed} from '../src/client';
import {type Snapshot, SnapshotSchema} from '../src/contracts';
import {generationFor} from '../src/source-health';
import {requireSnapshot} from './board-fixtures';
import {writeCapturedText} from './capture-writer';
import {ControlledEventSource, installControlledEventSource} from './controlled-event-source';

const {ISHIBAN_BOARD_REPLAY: replayPath, ISHIBAN_BOARD_RESULT: resultPath} = Bun.env;
const Capture = Schema.Struct({
  initial: SnapshotSchema,
  events: Schema.Array(Schema.Struct({name: Schema.String, data: Schema.String, lastEventId: Schema.String})),
  final: SnapshotSchema
});

/** Compare the numeric API with the primary alias published by Falcon. */
function checkScalarGeneration(snapshot: Snapshot): void {
  const {generation, providerInstance} = snapshot.collector;
  expect(providerInstance).toBeDefined();
  for (const session of snapshot.sessions) {
    const expected = session.providerInstance === providerInstance ? generation : undefined;
    expect(generationFor(generation, session)).toBe(expected);
  }
}

it.skipIf(!replayPath || !resultPath)('converges on a fresh snapshot across a mixed-provider outage', async () => {
  if (!replayPath || !resultPath) throw new Error('Falcon replay capture paths are required.');
  const capture = Schema.decodeUnknownSync(Capture)(await Bun.file(replayPath).json());
  const restore = installControlledEventSource();
  const snapshotFetch = Object.assign(async () => Response.json(capture.initial), {preconnect: () => null});
  const requests = spyOn(globalThis, 'fetch').mockImplementation(snapshotFetch);
  const store = createBoardStore();
  const stop = liveFeed(store);
  try {
    await waitFor(() => expect(ControlledEventSource.instances).toHaveLength(1));
    const source = ControlledEventSource.instances[0];
    if (!source) throw new Error('Expected the initial snapshot to open a stream.');
    expect(source.url).toBe(`/api/v1/events?after=${capture.initial.cursor}`);
    for (const frame of capture.events) {
      source.dispatchEvent(new MessageEvent(frame.name, {data: frame.data, lastEventId: frame.lastEventId}));
      expect(requireSnapshot(store).cursor).toBe(Number(frame.lastEventId));
    }
    const replayed = requireSnapshot(store);
    expect(replayed).toEqual(capture.final);
    checkScalarGeneration(replayed);
    expect(requests).toHaveBeenCalledTimes(1);
    writeCapturedText(resultPath, String(replayed.cursor));
  } finally {
    stop();
    requests.mockRestore();
    restore();
  }
});
