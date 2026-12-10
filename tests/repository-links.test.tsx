/** @file Verify GitHub issues and pull-request link derivation and rendering across the board. */
import {afterEach, describe, expect, it} from 'bun:test';
import {cleanup, render, screen, within} from '@testing-library/react';
import {createDemoSnapshot} from '../src/demo';
import type {Session, Snapshot} from '../src/contracts';
import {Board} from '../src/ui/board';
import {REPOSITORY_UNAVAILABLE} from '../src/ui/board-model';
import {resolveGitHubRepositoryLinks} from '../src/ui/repository-links';
import {SessionInspector} from '../src/ui/session-inspector';
import {createBoardSnapshot, firstSession} from './board-fixtures';

afterEach(cleanup);

/** Build a small live snapshot spanning table rows, exceptions, and an unavailable repository. */
function makeLiveSnapshot(): Snapshot {
  const base = firstSession(createBoardSnapshot());
  const tableSession: Session = {
    ...base,
    sessionId: 'live-table-1',
    repoFullName: 'leynos/ishiban',
    source: 'persisted',
    stage: 'building'
  };
  const exceptionSession: Session = {
    ...base,
    sessionId: 'live-exception-1',
    repoFullName: 'leynos/netsuke',
    source: 'metadata',
    stage: 'unclassified'
  };
  const missingRepoSession: Session = {
    ...base,
    sessionId: 'live-missing-1',
    repoFullName: null,
    source: 'metadata',
    stage: 'planning'
  };
  return {
    ...createBoardSnapshot(),
    sessions: [tableSession, exceptionSession, missingRepoSession]
  };
}

describe('resolveGitHubRepositoryLinks', () => {
  it('builds canonical issues and pull-request URLs for valid owner/repo names', () => {
    expect(resolveGitHubRepositoryLinks('leynos/ishiban')).toEqual({
      repository: 'leynos/ishiban',
      issuesUrl: 'https://github.com/leynos/ishiban/issues',
      pullsUrl: 'https://github.com/leynos/ishiban/pulls'
    });
    expect(resolveGitHubRepositoryLinks('  my-org/repo.name_2  ')).toEqual({
      repository: 'my-org/repo.name_2',
      issuesUrl: 'https://github.com/my-org/repo.name_2/issues',
      pullsUrl: 'https://github.com/my-org/repo.name_2/pulls'
    });
    expect(resolveGitHubRepositoryLinks('a/b')).toEqual({
      repository: 'a/b',
      issuesUrl: 'https://github.com/a/b/issues',
      pullsUrl: 'https://github.com/a/b/pulls'
    });
  });

  it('rejects synthetic demo data, placeholders, dot segments, and malformed identifiers', () => {
    expect(resolveGitHubRepositoryLinks('leynos/ishiban', true)).toBeNull();
    const invalidInputs: readonly (string | null | undefined)[] = [
      null,
      undefined,
      '',
      '   ',
      REPOSITORY_UNAVAILABLE,
      'ishiban',
      'leynos/ishiban/extra',
      '-leynos/ishiban',
      'leynos-/ishiban',
      'leynos/.',
      'leynos/..',
      'leynos/ishiban?foo=bar',
      'leynos/ishiban#section',
      'leynos/bad name'
    ];
    for (const candidate of invalidInputs) {
      expect(resolveGitHubRepositoryLinks(candidate)).toBeNull();
    }
  });
});

/** Assert that a link points to the expected HTTPS destination in a new safe browsing context. */
function expectExternalLink(link: HTMLElement, href: string): void {
  expect({
    href: link.getAttribute('href'),
    rel: link.getAttribute('rel'),
    target: link.getAttribute('target')
  }).toEqual({href, rel: 'noreferrer', target: '_blank'});
}

describe('RepositoryLinks board rendering', () => {
  it('renders GitHub issues and pull-request links in repository table rows and exception headings', () => {
    const {container} = render(<Board connection="Test snapshot" snapshot={makeLiveSnapshot()} />);

    const rowHeader = container.querySelector<HTMLTableCellElement>(
      'tr[data-repository-row="leynos/ishiban"] th.repository-name'
    );
    expect(rowHeader).not.toBeNull();
    if (rowHeader === null) {
      throw new Error('Expected repository row header for leynos/ishiban');
    }
    expectExternalLink(
      within(rowHeader).getByRole('link', {name: 'GitHub issues for leynos/ishiban'}),
      'https://github.com/leynos/ishiban/issues'
    );
    expectExternalLink(
      within(rowHeader).getByRole('link', {name: 'GitHub pull requests for leynos/ishiban'}),
      'https://github.com/leynos/ishiban/pulls'
    );

    const missingRow = container.querySelector<HTMLTableRowElement>(
      `tr[data-repository-row="${REPOSITORY_UNAVAILABLE}"]`
    );
    expect(missingRow?.querySelectorAll('th.repository-name a')).toHaveLength(0);

    const unclassifiedSection = container.querySelector<HTMLElement>('section[data-exception-stage="unclassified"]');
    expect(unclassifiedSection).not.toBeNull();
    if (unclassifiedSection === null) {
      throw new Error('Expected unclassified workflow exception group');
    }
    expectExternalLink(
      within(unclassifiedSection).getByRole('link', {name: 'GitHub issues for leynos/netsuke'}),
      'https://github.com/leynos/netsuke/issues'
    );
    expectExternalLink(
      within(unclassifiedSection).getByRole('link', {name: 'GitHub pull requests for leynos/netsuke'}),
      'https://github.com/leynos/netsuke/pulls'
    );
  });

  it('omits GitHub project links for synthetic demo repositories', () => {
    const {container} = render(<Board connection="Demo data" snapshot={createDemoSnapshot()} />);
    expect(container.querySelectorAll('.repository-link')).toHaveLength(0);
  });
});

describe('RepositoryLinks inspector rendering', () => {
  it('renders GitHub repository links in the docked inspector for live sessions only', () => {
    const liveSession: Session = {
      ...firstSession(createBoardSnapshot()),
      repoFullName: 'leynos/ishiban',
      source: 'persisted'
    };
    const {rerender} = render(
      <SessionInspector
        currentGeneration={1}
        onClose={() => {}}
        session={liveSession}
        workspaceId="workspace-1"
        workspaceSlug="leynos"
      />
    );
    expectExternalLink(
      screen.getByRole('link', {name: 'GitHub issues for leynos/ishiban'}),
      'https://github.com/leynos/ishiban/issues'
    );
    expectExternalLink(
      screen.getByRole('link', {name: 'GitHub pull requests for leynos/ishiban'}),
      'https://github.com/leynos/ishiban/pulls'
    );

    rerender(
      <SessionInspector
        currentGeneration={1}
        onClose={() => {}}
        session={{...liveSession, source: 'demo'}}
        workspaceId="workspace-1"
        workspaceSlug="leynos"
      />
    );
    expect(screen.queryByRole('link', {name: 'GitHub issues for leynos/ishiban'})).toBeNull();
    expect(screen.queryByRole('link', {name: 'GitHub pull requests for leynos/ishiban'})).toBeNull();
  });
});
