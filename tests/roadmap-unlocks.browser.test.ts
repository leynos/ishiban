/** @file Follow a ranked portfolio task in the built roadmap UI in Chromium. */
import {expect, it} from 'bun:test';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {builtAssetResponse} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';
import {appResponse} from './roadmap-http-fixture';

const toggle = '.unlock-controls button';
const outlook = 'select[aria-label="Unlock outlook"]';
const leader = '.unlock-inspector > a[href="#org/busy/2.0.2"]';

it.skipIf(!isBrowserEnabled)(
  'reranks the portfolio and follows its leader in Chromium',
  async () => {
    const {browser} = createBrowserSession(`ishiban-unlocks-${process.pid}`);
    const reads: string[] = [];
    const server = Bun.serve({
      hostname: '127.0.0.1',
      port: 0,
      fetch(request) {
        const url = new URL(request.url);
        if (url.pathname.startsWith('/api/')) return appResponse(url, reads);
        return builtAssetResponse(url.pathname === '/studio/roadmap' ? '/' : url.pathname);
      }
    });
    try {
      const page = new URL('/studio/roadmap#org/busy', server.url);
      await openBrowserAtBoardViewport(browser, page.href);
      await browser('wait', '[id="anchor-2.0.1"] .task-title-line[aria-pressed=true]');
      expect(await browser('get', 'attr', toggle, 'aria-pressed')).toBe('false');
      await browser('click', toggle);
      expect(await browser('get', 'value', outlook)).toBe('Immediate');
      expect(await browser('get', 'text', `${leader} b`)).toBe('1');
      await browser('select', outlook, 'Ambitious');
      expect(await browser('get', 'text', `${leader} b`)).toBe('2');
      await browser('select', outlook, 'Ikarean');
      expect(await browser('get', 'text', `${leader} b`)).toBe('2.5');
      await browser('click', leader);
      await browser('wait', '[id="anchor-2.0.2"] .task-title-line[aria-pressed=true]');
      expect(await browser('get', 'url')).toBe(`${page.href}/2.0.2`);
      await browser('click', toggle);
      expect(await browser('get', 'attr', toggle, 'aria-pressed')).toBe('false');
      expect(reads).toEqual(['org/busy']);
    } finally {
      try {
        await browser('close');
      } finally {
        await server.stop(true);
      }
    }
  },
  180_000
);
