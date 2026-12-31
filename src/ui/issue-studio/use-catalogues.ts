/** @file Follow one Lody dispatch catalogue refresh until its snapshot is complete. */
import {createContext, useEffect, useState} from 'react';
import {type Catalogue, Catalogues, readStudio} from '../../studio-contracts';
import {catalogueNotice} from '../use-studio-read';

const ROUTE = '/api/v1/studio/lody-catalogues';
const MILLISECONDS = 1000;
export type CatalogueRead = {data: Catalogue | undefined; failed: boolean; isWanted: boolean};
const NOTHING: CatalogueRead = {data: undefined, failed: false, isWanted: false};

/** Dispatch controls call this when the operator reaches one that offers Lody choices. */
export const RequestChoices = createContext<() => void>(() => {
  // A control outside a live Studio page has no choices to request.
});

/** Requests for Lody choices since the page opened, and whether to ask Lody for new ones. */
export interface ChoiceDemand {
  requests: number;
  isRefresh: boolean;
}
/** No control has needed Lody choices yet. */
export const NO_DEMAND: ChoiceDemand = {requests: 0, isRefresh: false};

/** Wait before the next read, or stop when the page leaves. */
function pause(seconds: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    /** Release both the timer and the listener, whichever ends the wait. */
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    };
    const timer = setTimeout(finish, seconds * MILLISECONDS);
    signal.addEventListener('abort', finish);
  });
}

/** Read and show frames until the server reports no unfinished refresh. */
async function follow(isRefresh: boolean, signal: AbortSignal, show: (data: Catalogue) => void) {
  let url = isRefresh ? `${ROUTE}?refresh=1` : ROUTE;
  let isUnfinished = true;
  while (isUnfinished) {
    const data = await readStudio(url, Catalogues, signal);
    signal.throwIfAborted();
    show(data);
    // Repeating `refresh=1` would start five more Lody reads after the first set.
    url = ROUTE;
    isUnfinished = Boolean(data.refresh);
    if (data.refresh) await pause(data.refresh.retryAfterSeconds, signal);
    signal.throwIfAborted();
  }
}

/**
 * Read the dispatch catalogues once a control needs them, showing the last good snapshot meanwhile.
 * @param requests Requests so far. None starts no read, and a later one repeats a failed read.
 * @param isRefresh Whether the operator asked for new data after the choices were in use.
 * @returns The newest frame, and whether the latest read failed.
 */
export function useCatalogues({requests, isRefresh}: ChoiceDemand): CatalogueRead {
  const [read, setRead] = useState(NOTHING);
  useEffect(() => {
    if (requests === 0) return;
    const control = new AbortController();
    follow(isRefresh, control.signal, (data) => setRead({data, failed: false, isWanted: true})).catch(() => {
      if (!control.signal.aborted) setRead((current) => ({...current, failed: true}));
    });
    return () => control.abort();
  }, [requests, isRefresh]);
  return requests > 0 ? {...read, isWanted: true} : NOTHING;
}

/** Separate choices that are on their way from those that nothing asked for. */
function isAwaitingFirstFrame(read: CatalogueRead) {
  return read.isWanted && !read.failed && !read.data;
}

/**
 * Describe unfinished choices as progress, not as a failure.
 * @param read The followed read.
 * @param catalogue Its frame, once checked against the current workspace.
 * @returns Status text, or nothing when the choices are current.
 */
export function dispatchNotice(read: CatalogueRead, catalogue: Catalogue | undefined) {
  if (isAwaitingFirstFrame(read)) return 'Reading Lody choices';
  if (!read.failed && catalogue?.refresh) {
    const {completed, total} = catalogue.refresh;
    return `Reading Lody choices · ${String(completed)} of ${String(total)}`;
  }
  return catalogueNotice(read, catalogue, 'Lody catalogue unavailable');
}
