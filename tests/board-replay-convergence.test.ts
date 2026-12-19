/**
 * @file Compare the replayed board with a fresh /api/v1/snapshot response.
 * Run only when ISHIBAN_BOARD_REPLAY and ISHIBAN_BOARD_RESULT are set.
 * Read the Falcon capture from tests/test_board_replay_convergence.py and
 * return the converged cursor so the Python test can verify replay progress.
 */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {type Snapshot, SnapshotSchema} from '../src/contracts';
import {generationFor} from '../src/source-health';
import {requireSnapshot} from './board-fixtures';
import {withBoardReplay} from './board-replay-fixture';
import {writeCapturedText} from './capture-writer';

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
  await withBoardReplay(capture.initial, ({source, store, requests}) => {
    for (const frame of capture.events) {
      source.dispatchEvent(new MessageEvent(frame.name, {data: frame.data, lastEventId: frame.lastEventId}));
      expect(requireSnapshot(store).cursor).toBe(Number(frame.lastEventId));
    }
    const replayed = requireSnapshot(store);
    expect(replayed).toEqual(capture.final);
    checkScalarGeneration(replayed);
    expect(requests).toEqual(['/api/v1/snapshot']);
    writeCapturedText(resultPath, String(replayed.cursor));
  });
});
