/** @file Verify both saved unlock overlay choices return when their controls remount. */
import {afterEach, expect, it} from 'bun:test';
import {act, cleanup, renderHook} from '@testing-library/react';
import type {Scope} from '../src/ui/gist/revisions';
import {useHeatmapPreferences} from '../src/ui/gist/use-heatmap-preferences';

const scope: Scope = {workspace: 'heatmap-test', repository: 'team/a', options: [], isDemo: false, refresh: false};

afterEach(() => {
  cleanup();
  globalThis.localStorage.clear();
});

it('restores the enabled state and outlook after remounting', () => {
  const initial = renderHook(() => useHeatmapPreferences(scope));
  expect(initial.result.current.enabled).toBe(false);
  expect(initial.result.current.outlook).toBe('Immediate');
  act(() => {
    initial.result.current.toggle(true);
    initial.result.current.choose('Ikarean');
  });
  initial.unmount();
  const {result} = renderHook(() => useHeatmapPreferences(scope));
  expect(result.current.enabled).toBe(true);
  expect(result.current.outlook).toBe('Ikarean');
});
