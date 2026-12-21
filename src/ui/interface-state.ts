/** @file Bind preference controls to the current board's writer. */
import {useCallback, useLayoutEffect, useRef, useState} from 'react';
import type {InterfaceState} from '../contracts';
import type {InterfaceStateSaveStatus, InterfaceStateWriter} from '../interface-state-writes';
import type {Density, Presentation} from './board-model';

export interface InterfaceStateControls {
  readonly density: Density;
  readonly presentation: Presentation;
  readonly onDensityChange: (density: Density) => void;
  readonly onPresentationChange: (presentation: Presentation) => void;
  readonly saveStatus: InterfaceStateSaveStatus;
}

/**
 * Restore board preferences and persist only explicit user changes.
 *
 * Example
 * -------
 * const preferences = useInterfaceState(snapshot.interfaceState, writes);
 *
 * With no saved state, the hook starts at overview/panorama and makes no
 * request until a density or presentation control changes.
 *
 * @param initial Validated preferences from the first workspace snapshot, if available.
 * @param writes A live queue or the stateless demo writer.
 * @returns Current preference values, change handlers, and asynchronous save status.
 */
export function useInterfaceState(
  initial: InterfaceState | undefined,
  writes: InterfaceStateWriter
): InterfaceStateControls {
  const [state, setState] = useState<InterfaceState>(() => writes.restore(initial));
  const [saveStatus, setSaveStatus] = useState<InterfaceStateSaveStatus>('');
  const latestState = useRef(state);
  useLayoutEffect(() => writes.attach(setSaveStatus), [writes]);

  const commitPreference = useCallback(
    <Key extends keyof InterfaceState>(key: Key, value: InterfaceState[Key]) => {
      const nextState: InterfaceState = {...latestState.current, [key]: value};
      latestState.current = nextState;
      setState(nextState);
      writes.enqueue(nextState);
    },
    [writes]
  );

  const onDensityChange = useCallback((density: Density) => commitPreference('density', density), [commitPreference]);

  const onPresentationChange = useCallback(
    (presentation: Presentation) => commitPreference('presentation', presentation),
    [commitPreference]
  );

  return {
    density: state.density,
    presentation: state.presentation,
    onDensityChange,
    onPresentationChange,
    saveStatus
  };
}
