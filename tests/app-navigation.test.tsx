/** @file Verify client-side navigation between Observatory (/) and Issue Studio (/studio/issues). */
import {afterEach, describe, expect, it} from 'bun:test';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {createDemoSnapshot} from '../src/demo';
import {memoryFeed} from '../src/memory-feed';
import {Application} from '../src/ui/application';

// Page changes do not depend on board size, and mounting all 120 repositories takes over a second each time.
const demo = createDemoSnapshot();
const smallBoard = memoryFeed({...demo, sessions: demo.sessions.slice(0, 12)});
const demoFeeds = {live: smallBoard, demo: smallBoard};

afterEach(() => {
  cleanup();
  globalThis.history.replaceState({}, '', '/');
});

describe('Application navigation', () => {
  it('switches cleanly between Observatory and Issue Studio in Demo mode via History API', async () => {
    const user = userEvent.setup();
    render(<Application feeds={demoFeeds} initialMode="demo" />);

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
