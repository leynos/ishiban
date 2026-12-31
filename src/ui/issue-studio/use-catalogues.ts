/** @file Follow one Lody dispatch catalogue refresh until its snapshot is complete. */
import {useEffect, useState} from 'react';
import {type Catalogue, Catalogues, readStudio} from '../../studio-contracts';
import {catalogueNotice} from '../use-studio-read';

const ROUTE = '/api/v1/studio/lody-catalogues';
const MILLISECONDS = 1000;
export type CatalogueRead = {data: Catalogue | undefined; failed: boolean};
const NOTHING: CatalogueRead = {data: undefined, failed: false};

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
async function follow(url: string, signal: AbortSignal, show: (data: Catalogue) => void): Promise<void> {
  const data = await readStudio(url, Catalogues, signal);
  signal.throwIfAborted();
  show(data);
  if (!data.refresh) return;
  await pause(data.refresh.retryAfterSeconds, signal);
  signal.throwIfAborted();
  // Repeating `refresh=1` would start five more Lody reads after the first set.
  return follow(ROUTE, signal, show);
}

/**
 * Read the dispatch catalogues, showing the last good snapshot while a new one forms.
 * @param isEnabled Whether anything needs the catalogues. Demo mode never does.
 * @param isRefresh Whether the operator asked for new data.
 * @returns The newest frame, and whether the latest read failed.
 */
export function useCatalogues(isEnabled: boolean, isRefresh: boolean): CatalogueRead {
  const [read, setRead] = useState(NOTHING);
  useEffect(() => {
    if (!isEnabled) return;
    const control = new AbortController();
    follow(isRefresh ? `${ROUTE}?refresh=1` : ROUTE, control.signal, (data) => setRead({data, failed: false})).catch(
      () => {
        if (!control.signal.aborted) setRead((current) => ({...current, failed: true}));
      }
    );
    return () => control.abort();
  }, [isEnabled, isRefresh]);
  return isEnabled ? read : NOTHING;
}

/**
 * Describe unfinished choices as progress, not as a failure.
 * @param read The followed read.
 * @param catalogue Its frame, once checked against the current workspace.
 * @returns Status text, or nothing when the choices are current.
 */
export function dispatchNotice(read: CatalogueRead, catalogue: Catalogue | undefined) {
  if (!read.failed && catalogue?.refresh) {
    const {completed, total} = catalogue.refresh;
    return `Reading Lody choices · ${String(completed)} of ${String(total)}`;
  }
  return catalogueNotice(read, catalogue, 'Lody catalogue unavailable');
}
