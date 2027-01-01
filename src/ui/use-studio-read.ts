/** @file Cancellable Studio reads scoped to the current URL. */
import {useEffect, useState} from 'react';
import type {Schema} from 'effect';
import {readStudio} from '../studio-contracts';
/** Discard old frames synchronously on URL changes, even before effect cleanup.
 * @param url Resource URL, or an empty string to skip the read.
 * @param schema Effect decoder for this projection.
 * @returns Current response or undefined while loading.
 */
export function useRead<T>(url: string, schema: Schema.Decoder<T>) {
  const [frame, setFrame] = useState<{url: string; data?: T; failed: boolean}>();
  useEffect(() => {
    if (!url) return;
    const control = new AbortController();
    readStudio(url, schema, control.signal)
      .then((data) => {
        if (!control.signal.aborted) setFrame({url, data, failed: false});
      })
      .catch(() => {
        if (!control.signal.aborted) setFrame({url, failed: true});
      });
    return () => control.abort();
  }, [url, schema]);
  return frame?.url === url ? frame : undefined;
}

/**
 * Report failed or out-of-scope Studio catalogues without leaking their contents.
 * @param read The pending or completed provider read.
 * @param frame Data that passed the caller's workspace or repository checks.
 * @param unavailable Provider-specific message for a refused or mismatched read.
 * @returns The verified error category or an unavailable notice, if applicable.
 */
export function catalogueNotice(
  read: {failed: boolean; data?: unknown} | undefined,
  frame: {errorCategory: string | null} | undefined,
  unavailable: string
) {
  if (read?.failed) return unavailable;
  if (read?.data && !frame) return unavailable;
  return frame?.errorCategory;
}
