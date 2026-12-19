/** @file Check the repository identifiers accepted for outbound GitHub links. */
import {describe, expect, it} from 'bun:test';
import {REPOSITORY_UNAVAILABLE} from '../src/ui/board-model';
import {resolveGitHubRepositoryLinks} from '../src/ui/repository-links';

describe('resolveGitHubRepositoryLinks', () => {
  it('links a public repository owned by a legacy underscored GitHub account', () => {
    expect(resolveGitHubRepositoryLinks('up_the_irons/altered_beast')).toEqual({
      repository: 'up_the_irons/altered_beast',
      issuesUrl: 'https://github.com/up_the_irons/altered_beast/issues',
      pullsUrl: 'https://github.com/up_the_irons/altered_beast/pulls'
    });
  });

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
    expect(resolveGitHubRepositoryLinks('mona-cat_octo/repo')).toEqual({
      repository: 'mona-cat_octo/repo',
      issuesUrl: 'https://github.com/mona-cat_octo/repo/issues',
      pullsUrl: 'https://github.com/mona-cat_octo/repo/pulls'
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
      'my--org/repo',
      'torvalds/linux.git',
      'torvalds/linux.GIT',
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

  it('enforces the 39-character GitHub owner length limit', () => {
    const maxOwner = 'a'.repeat(39);
    const overMaxOwner = 'a'.repeat(40);
    expect(resolveGitHubRepositoryLinks(`${maxOwner}/repo`)).toEqual({
      repository: `${maxOwner}/repo`,
      issuesUrl: `https://github.com/${maxOwner}/repo/issues`,
      pullsUrl: `https://github.com/${maxOwner}/repo/pulls`
    });
    expect(resolveGitHubRepositoryLinks(`${overMaxOwner}/repo`)).toBeNull();
  });
});
