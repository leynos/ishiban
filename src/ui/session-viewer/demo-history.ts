/** @file Supply illustrative messages for Demo sessions without a request. */
import type {HistoryFrame, HistorySelection} from './history-frame';

/**
 * Build synthetic text after the operator chooses a Demo session.
 * @param session Session that the text refers to.
 * @param workspaceId Synthetic workspace of the Demo board.
 * @returns Two illustrative messages that no provider sent.
 */
export function demoHistory({session, workspaceId}: HistorySelection): HistoryFrame {
  return {
    workspaceId,
    sessionId: session.sessionId,
    revision: session.lastEventId,
    total: 2,
    hasMore: false,
    turnEvidence: {},
    undecoratedTurnIds: [],
    entries: [
      {
        index: 0,
        id: 'request',
        role: 'user',
        text: `Please inspect “${session.title}” on ${session.branchName ?? 'the default branch'}.`,
        timestamp: null,
        author: null
      },
      {
        index: 1,
        id: 'reply',
        role: 'assistant',
        text: 'I have prepared a verification checklist. The next step is to run the focused tests.',
        timestamp: null,
        author: null
      }
    ]
  };
}
