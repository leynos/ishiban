/** @file Decide which turn a message belongs to and when history is not offered. */
import type {Session} from '../../contracts';
import {supportsRead} from '../../source-health';
import type {HistoryFrame} from './history-frame';

/** One stored turn, from the board or from the history reply. */
export type TurnEvidence = NonNullable<Session['latestTurn']>;
/** Everything that can say how a message's turn ended. */
export interface TurnSources {
  session: Session;
  /** Older turns from the history reply, keyed by the ID that was requested. */
  retained: HistoryFrame['turnEvidence'];
  /** IDs that the worker could not resolve to exactly one turn. */
  undecoratedIds: ReadonlySet<string>;
}

/** Compare an explicit author ID with either stored turn identity. */
function matchesTurnId(turn: TurnEvidence, turnId: string): boolean {
  if (turn.userTurnId === turnId) return true;
  return turn.assistantTurnId === turnId;
}
/** Prefer the board's own turns, because they are the newest evidence. */
function currentTurn({latestTurn, activeTurns}: Session, turnId: string): TurnEvidence | undefined {
  if (latestTurn && matchesTurnId(latestTurn, turnId)) return latestTurn;
  return activeTurns.find((turn) => matchesTurnId(turn, turnId));
}
/** Accept a retained row only when it names the requested turn itself. */
function retainedTurn(retained: TurnSources['retained'], turnId: string): TurnEvidence | undefined {
  const turn = retained[turnId];
  if (!turn) return undefined;
  return matchesTurnId(turn, turnId) ? turn : undefined;
}
/**
 * Choose a display source for an explicit author ID. The server's
 * history_facts.attribute_turns decides which IDs must stay undecorated.
 * @param sources Session, retained turns and the IDs that stay undecorated.
 * @param turnId Turn ID of the message's author, if the provider sent one.
 * @returns The exact turn, or nothing rather than a guess.
 * @example
 * matchingTurn({session, retained: {}, undecoratedIds: new Set(['a1'])}, 'a1') returns undefined.
 */
export function matchingTurn(sources: TurnSources, turnId: string | null | undefined): TurnEvidence | undefined {
  if (!turnId || sources.undecoratedIds.has(turnId)) return undefined;
  return currentTurn(sources.session, turnId) ?? retainedTurn(sources.retained, turnId);
}
/**
 * Explain why no request is made, keeping a missing owner apart from an owner without history.
 * @param session Selected session with its owner and supported actions.
 * @returns A sentence for the operator, or nothing when history can be read.
 * @example
 * historyNotice({...session, providerInstance: 'unbound:', supportedActions: []}) says that no source is registered.
 */
export function historyNotice(session: Session): string | undefined {
  if (supportsRead(session, 'history')) return undefined;
  if (session.providerInstance === 'unbound:')
    return 'No source is registered for this session, so its history is unknown.';
  return 'This session’s source does not offer message history.';
}
