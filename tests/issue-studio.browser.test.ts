/** @file Exercise the built Issue and Roadmap Studios in Chromium. */
import {expect, it} from 'bun:test';
import {Schema} from 'effect';
import {createBrowserSession, openBrowserAtBoardViewport} from './browser-session';
import {builtAssetResponse} from './fixture-boundaries';
import tables from './fixtures/mapsplice-export-v3.json';
import {isBrowserEnabled} from './native-browser-environment';

const promptField = 'textarea[aria-label="Composed prompt"]';
const issue = 'input[aria-label="Select issue #41 for bundle"] + button';
const draft = 'Check the filter against a quiet repository.';

/** Serve the two live reads needed for a structured roadmap without external services. */
function studioResponse(request: Request): Response {
  const {pathname} = new URL(request.url);
  const repository = 'team/tables';
  const meta = {workspaceId: 'ws', freshness: 'cached'};
  if (pathname === '/api/v1/studio/repositories') {
    const project = {
      repository,
      accessStatus: 'accessible',
      isPrivate: false,
      openIssueCount: 0,
      graphqlRemaining: null
    };
    return Response.json({...meta, syncedAt: null, errorCategory: null, repositories: [project]});
  }
  if (pathname === '/api/v1/studio/roadmap') {
    return Response.json({
      ...meta,
      repository,
      path: 'docs/roadmap.md',
      oid: 'a1',
      markdown: '# Tables',
      export: tables
    });
  }
  return builtAssetResponse(pathname === '/studio/roadmap' ? '/' : pathname);
}

/** Give each probe an isolated Chromium session and close the server even if the browser fails. */
async function visitStudio(
  path: string,
  probe: (session: ReturnType<typeof createBrowserSession>, url: URL) => Promise<void>
) {
  const session = createBrowserSession(`ishiban-studio-${process.pid}`);
  const server = Bun.serve({
    hostname: '127.0.0.1',
    port: 0,
    fetch(request) {
      if (path === '/studio/roadmap') return studioResponse(request);
      const {pathname} = new URL(request.url);
      return builtAssetResponse(pathname === '/studio/issues' ? '/' : pathname);
    }
  });
  try {
    await openBrowserAtBoardViewport(session.browser, new URL(path, server.url).href);
    await probe(session, server.url);
  } finally {
    try {
      await session.browser('close');
    } finally {
      await server.stop(true);
    }
  }
}

it.skipIf(!isBrowserEnabled)(
  'keeps the edited issue command across a visit to the Observatory',
  () =>
    visitStudio('/studio/issues?demo=1', async ({browser, browserJson}, url) => {
      await browser('click', issue);
      await browser('fill', promptField, draft);
      const command = await browserJson("document.querySelector('.issue-studio pre').textContent", Schema.String);
      expect(command).toStartWith("lody session create --workspace 'demo' --repo 'paper/observatory'");
      expect(command).toContain("--branch 'issue-41-add-a-repository-activity-filter'");
      expect(command).toContain("--title '#41 Add a repository activity filter'");
      expect(command).toEndWith(`--prompt-file - --json <<'ISHIBAN_PROMPT'\n${draft}\nISHIBAN_PROMPT`);

      await browser('click', 'nav a[href="/"]');
      expect(await browser('get', 'url')).toBe(url.href);
      expect(await browser('get', 'attr', 'nav a[aria-current=page]', 'href')).toBe('/');
      await browser('click', 'nav a[href="/studio/issues"]');
      await browser('click', 'input[aria-label="Select issue #42 for bundle"] + button');
      expect(await browser('get', 'value', promptField)).not.toBe(draft);
      await browser('click', issue);
      expect(await browser('get', 'value', promptField)).toBe(draft);
      expect(await browserJson("document.querySelector('.issue-studio pre').textContent", Schema.String)).toBe(command);
    }),
  180_000
);

it.skipIf(!isBrowserEnabled)(
  'shows the same phase table as a ledger grid and an inspector table in Chromium',
  () =>
    visitStudio('/studio/roadmap', async ({browser, browserJson}) => {
      const phase = '#anchor-1 .phase-card__head';
      const grid = `${phase} span.entry-table`;
      const table = '.studio-inspector table.entry-table';
      await browser('wait', grid);
      const cells = await browserJson(
        `Array.from(document.querySelector("${grid}").children, cell => cell.textContent)`,
        Schema.Array(Schema.String)
      );
      expect(cells).toEqual(['Step', 'Goal', '1.1', 'Read `tables`']);
      expect(await browser('get', 'count', `${phase} table`)).toBe('0');
      await browser('click', phase);
      await browser('wait', table);
      const rows = await browserJson(
        `Array.from(document.querySelectorAll("${table} th[scope=col], ${table} td"), cell => cell.textContent)`,
        Schema.Array(Schema.String)
      );
      expect(rows).toEqual(cells);
    }),
  180_000
);
