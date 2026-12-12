/** @file Verify client-side navigation between Observatory (/) and Issue Studio (/studio/issues). */
import {afterEach, describe, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {Application} from '../src/main';

afterEach(() => {
  cleanup();
  globalThis.history.replaceState({}, '', '/');
});

describe('Application navigation', () => {
  it('switches cleanly between Observatory and Issue Studio in Demo mode via History API', async () => {
    const user = userEvent.setup();
    render(<Application initialDemo={true} />);

    expect(screen.getByRole('link', {name: 'Observatory'}).getAttribute('aria-current')).toBe('page');
    await user.click(screen.getByRole('link', {name: /Issue → Prompt/i}));

    expect(globalThis.location.pathname).toBe('/studio/issues');
    expect(screen.getByRole('link', {name: /Issue → Prompt/i}).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('heading', {name: /Issue → Prompt Studio/i})).toBeTruthy();

    await user.click(screen.getByRole('link', {name: 'Observatory'}));
    expect(globalThis.location.pathname).toBe('/');
    expect(screen.getByRole('link', {name: 'Observatory'}).getAttribute('aria-current')).toBe('page');
  });
});

it('turns a selected roadmap task into a copyable command in Demo', async () => {
  const user = userEvent.setup();
  render(<Application initialDemo />);
  await user.click(screen.getByRole('link', {name: 'Roadmap → Prompt'}));
  await user.click(screen.getByRole('button', {name: /5\.2\.1 Emit/}));
  const prompt = screen.getByRole('textbox', {name: 'Roadmap prompt'});
  if (!(prompt instanceof HTMLTextAreaElement)) throw new TypeError('Expected an editable prompt');
  expect(prompt.value).toContain('5.2.1');
  await user.clear(prompt);
  await user.type(prompt, 'New brief');
  expect(screen.getByText(/lody session create/).textContent).toContain('New brief');
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  expect(prompt.value).toContain('5.2.1');
});

it('propagates simulated completion without changing the canonical roadmap', async () => {
  const user = userEvent.setup();
  globalThis.history.replaceState({}, '', '/studio/roadmap');
  render(<Application initialDemo />);
  expect(screen.getByRole('heading', {name: 'GIST Roadmap Viewer.'})).toBeTruthy();
  await user.click(screen.getByRole('checkbox', {name: 'Simulate toggling task 6.1.2'}));
  expect(screen.getByText('1 blocked')).toBeTruthy();
  await user.click(screen.getByRole('button', {name: 'Dependency Graph (DAG)'}));
  expect(screen.getByRole('img', {name: 'Task dependencies'})).toBeTruthy();
  await user.click(screen.getByRole('button', {name: 'Canonical JSON (v2)'}));
  expect(screen.getByText(/"format_version": 2/).textContent).toContain('"state": "open"');
});

it('keeps a draft and the source progress when switching between projects', async () => {
  const user = userEvent.setup();
  globalThis.history.replaceState({}, '', '/studio/roadmap');
  render(<Application initialDemo />);
  const picker = screen.getByRole('combobox', {name: 'Repository'});
  expect(screen.getByRole('option', {name: /netsuke · 3\/7 · 43%/})).toBeTruthy();
  const prompt = screen.getByRole('textbox', {name: 'Roadmap prompt'});
  await user.clear(prompt);
  await user.type(prompt, 'Review cache recovery');
  await user.selectOptions(picker, 'leynos/mapsplice');
  expect(screen.queryByDisplayValue('Review cache recovery')).toBeNull();
  await user.selectOptions(screen.getByRole('combobox', {name: 'Repository'}), 'leynos/netsuke');
  expect(screen.getByDisplayValue('Review cache recovery')).toBeTruthy();
});
