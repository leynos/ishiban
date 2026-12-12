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
  await user.click(screen.getByRole('button', {name: /1\.1\.2/}));
  const prompt = screen.getByRole('textbox', {name: 'Roadmap prompt'});
  if (!(prompt instanceof HTMLTextAreaElement)) throw new TypeError('Expected an editable prompt');
  expect(prompt.value).toContain('1.1.2');
  await user.clear(prompt);
  await user.type(prompt, 'New brief');
  expect(screen.getByText(/lody session create/).textContent).toContain('New brief');
  await user.click(screen.getByRole('button', {name: 'Reset template'}));
  expect(prompt.value).toContain('1.1.2');
});
