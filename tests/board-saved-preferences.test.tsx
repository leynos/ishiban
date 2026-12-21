/** @file Verify saved snapshot preferences initialize the rendered board. */
import {afterEach, expect, it} from 'bun:test';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import type {InterfaceState} from '../src/contracts';
import {InterfaceStateWrites} from '../src/interface-state-writes';
import {Board} from '../src/ui/board';
import {createBoardSnapshot, followingSnapshot} from './board-fixtures';

afterEach(cleanup);

it('opens with both saved controls and the saved presentation', () => {
  const snapshot = {
    ...followingSnapshot(createBoardSnapshot().sessions),
    interfaceState: {density: 'roomy' as const, presentation: 'matrix' as const}
  };
  const requests: InterfaceState[] = [];
  const writes = new InterfaceStateWrites(
    async (state) => {
      requests.push(state);
      return '';
    },
    () => null
  );
  const {container} = render(<Board connection="Connected" snapshot={snapshot} preferenceWrites={writes} />);
  expect(screen.getByRole('option', {name: 'Roomy', selected: true})).toBeTruthy();
  expect(screen.getByRole('button', {name: 'Matrix'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('button', {name: 'Panorama'}).getAttribute('aria-pressed')).toBe('false');
  expect(container.querySelector('.ishiban-board')?.getAttribute('data-density')).toBe('roomy');
  expect(container.querySelector('.ishiban-board')?.getAttribute('data-presentation')).toBe('matrix');
  expect(screen.getByRole('table', {name: 'Repository sessions by workflow stage'})).toBeTruthy();
  expect(requests).toEqual([]);
  fireEvent.change(screen.getByRole('combobox', {name: 'Mark density'}), {target: {value: 'compact'}});
  expect(requests).toEqual([{density: 'compact', presentation: 'matrix'}]);
});

it('keeps a standalone board local until a writer is supplied', () => {
  const snapshot = followingSnapshot([]);
  const {container} = render(<Board connection="Connected" snapshot={snapshot} />);
  fireEvent.change(screen.getByRole('combobox', {name: 'Mark density'}), {target: {value: 'roomy'}});
  expect(container.querySelector('.ishiban-board')?.getAttribute('data-density')).toBe('roomy');
  expect(screen.queryByText('Saving interface state…')).toBeNull();
});
