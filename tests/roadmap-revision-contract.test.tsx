/** @file Drive the revision picker against the real Studio route, served by the Python contract test. */
import {expect, it, spyOn} from 'bun:test';
import {cleanup, configure, fireEvent, getConfig, render, screen} from '@testing-library/react';
import {Workspace} from '../src/ui/gist/workspace';
import {writeCapturedText} from './capture-writer';
import {roadmapWithTasks, withExternalRequires} from './gist-roadmap-fixtures';

const {ISHIBAN_REVISION_CAPTURE: capturePath, ISHIBAN_REVISION_SERVER: server} = Bun.env;
const tasks = [
  {number: '2.1.1', title: 'Publish', state: 'open' as const, requires: []},
  {number: '2.1.2', title: 'Announce', state: 'open' as const, requires: []}
];
const data = withExternalRequires(roadmapWithTasks(tasks, '2.1'), ({number}) => [
  {project: number === '2.1.1' ? 'OrthoConfig' : 'Tools', start: '2.1.9', end: null}
]);

/** Show the roadmap for one workspace. The browser still lists team/tools, which the server no longer links. */
function page(workspace: string) {
  const options = ['team/weaver', 'team/ortho-config', 'team/tools'];
  return (
    <Workspace
      data={data}
      scope={{workspace, repository: 'team/weaver', options, isDemo: false, refresh: false}}
      source={null}
      sessions={new Map()}
      path="docs/roadmap.md"
      memory={{selected: '2.1.1', drafts: new Map(), scroll: 0}}
      renderDraft={() => null}
    />
  );
}

it.skipIf(!capturePath)(
  'applies real roadmap responses to the ledger and the graph',
  async () => {
    if (!capturePath || !server) throw new Error('The Python contract must supply its server and capture path.');
    const requests: string[] = [];
    // Real responses take real time, and completion settles one update after the commit link.
    const {asyncUtilTimeout} = getConfig();
    configure({asyncUtilTimeout: 10_000});
    const toServer = async (input: RequestInfo | URL) => {
      const url = new URL(String(input), server);
      requests.push(`${url.pathname}${url.search}`);
      return Bun.fetch(url);
    };
    const fetchSpy = spyOn(globalThis, 'fetch').mockImplementation(Object.assign(toServer, {preconnect: () => null}));
    try {
      const {rerender} = render(page('ws-1'));
      const main = await screen.findByText(/team\/ortho-config · main/);
      expect(main.textContent).toContain('bbbbbbbb');
      await screen.findByText('Roadmap unavailable');
      await screen.findByRole('button', {name: 'OrthoConfig 2.1.9 · 1 open'});
      await screen.findByRole('button', {name: 'Tools 2.1.9 · unverified'});

      fireEvent.change(screen.getByLabelText('OrthoConfig revision'), {target: {value: 'release'}});
      const release = await screen.findByText(/team\/ortho-config · v1\.0/);
      expect(release.textContent).toContain('cccccccc');
      await screen.findByRole('button', {name: 'OrthoConfig 2.1.9 · met'});

      fireEvent.click(screen.getByText('Dependency Graph (DAG)'));
      await screen.findByRole('link', {name: /Publish, ready/});
      await screen.findByRole('link', {name: /Announce, unverified/});

      // The server still answers for its own workspace, so neither response may count here.
      rerender(page('ws-2'));
      expect(await screen.findAllByText('Roadmap unavailable')).toHaveLength(2);
      await screen.findByRole('link', {name: /Publish, unverified/});
    } finally {
      cleanup();
      fetchSpy.mockRestore();
      configure({asyncUtilTimeout});
    }
    writeCapturedText(capturePath, JSON.stringify(requests));
  },
  18_000
);
