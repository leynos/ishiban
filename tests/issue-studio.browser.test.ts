/** @file Exercise the built Issue Studio and its page navigation in Chromium. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {builtAssetResponse} from './fixture-boundaries';
import {isBrowserEnabled} from './native-browser-environment';

const promptField = 'textarea[aria-label="Composed prompt"]';
const issue = 'input[aria-label="Select issue #41 for bundle"] + button';
const draft = 'Check the filter against a quiet repository.';

it.skipIf(!isBrowserEnabled)(
  'keeps the edited issue command across a visit to the Observatory',
  async () => {
    const {browser, browserJson} = createBrowserSession(`ishiban-studio-${process.pid}`);
    const server = Bun.serve({
      hostname: '127.0.0.1',
      port: 0,
      fetch(request) {
        const {pathname} = new URL(request.url);
        return builtAssetResponse(pathname === '/studio/issues' ? '/' : pathname);
      }
    });
    try {
      await openBrowserAtBoardViewport(browser, new URL('/studio/issues?demo=1', server.url).href);
      await browser('click', issue);
      await browser('fill', promptField, draft);
      const command = await browserJson("document.querySelector('.issue-studio pre').textContent", Schema.String);
      expect(command).toStartWith("lody session create --workspace 'demo' --repo 'paper/observatory'");
      expect(command).toContain("--branch 'issue-41-add-a-repository-activity-filter'");
      expect(command).toContain("--title '#41 Add a repository activity filter'");
      expect(command).toEndWith(`--prompt-file - --json <<'ISHIBAN_PROMPT'\n${draft}\nISHIBAN_PROMPT`);

      await browser('click', 'nav a[href="/"]');
      expect(await browser('get', 'url')).toBe(server.url.href);
      expect(await browser('get', 'attr', 'nav a[aria-current=page]', 'href')).toBe('/');
      await browser('click', 'nav a[href="/studio/issues"]');
      await browser('click', 'input[aria-label="Select issue #42 for bundle"] + button');
      expect(await browser('get', 'value', promptField)).not.toBe(draft);
      await browser('click', issue);
      expect(await browser('get', 'value', promptField)).toBe(draft);
      expect(await browserJson("document.querySelector('.issue-studio pre').textContent", Schema.String)).toBe(command);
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
