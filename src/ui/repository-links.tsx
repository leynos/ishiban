/** @file Derive and render safe GitHub issues and pull-request links for repositories. */
import type {ReactElement} from 'react';
import type {SessionFamily} from '../session-families';
import {REPOSITORY_UNAVAILABLE} from './board-model';

const GITHUB_OWNER_PATTERN = /^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:_[A-Za-z0-9]+)?$/u;
const MAX_GITHUB_OWNER_LENGTH = 39;
const GITHUB_REPO_PATTERN = /^[A-Za-z0-9._-]{1,100}$/u;
const RESERVED_REPO_SEGMENTS = new Set(['.', '..']);

export interface GitHubRepositoryLinks {
  readonly repository: string;
  readonly issuesUrl: string;
  readonly pullsUrl: string;
}

interface RepositoryLinksProps {
  readonly repositoryName: string | null | undefined;
  readonly isDemo?: boolean;
  readonly compact?: boolean;
}

/** Validate a GitHub repository name segment, rejecting dot-traversal placeholders. */
function isValidRepoSegment(repo: string): boolean {
  return !RESERVED_REPO_SEGMENTS.has(repo) && !repo.toLowerCase().endsWith('.git') && GITHUB_REPO_PATTERN.test(repo);
}

/** Admit ordinary owners and one managed-user shortcode without malformed hyphens. */
function isValidOwnerSegment(owner: string): boolean {
  return owner.length <= MAX_GITHUB_OWNER_LENGTH && !owner.includes('--') && GITHUB_OWNER_PATTERN.test(owner);
}

/** Split and validate a supplied owner/repository identifier for GitHub web URLs. */
function parseOwnerAndRepo(repositoryName: string): readonly [string, string] | null {
  const trimmed = repositoryName.trim();
  if (trimmed === '' || trimmed === REPOSITORY_UNAVAILABLE) {
    return null;
  }
  const parts = trimmed.split('/');
  if (parts.length !== 2) {
    return null;
  }
  const [owner = '', repo = ''] = parts;
  if (!isValidOwnerSegment(owner)) {
    return null;
  }
  return isValidRepoSegment(repo) ? [owner, repo] : null;
}

/**
 * Determine whether every session in a repository group originates from synthetic demo data.
 * @param sessions Session families grouped under one repository row.
 * @returns True when the group is non-empty and contains only demo sessions.
 * @example
 * isDemoRepository(demoGroup.sessions); // true
 */
export function isDemoRepository(sessions: readonly SessionFamily[]): boolean {
  return sessions.length > 0 && sessions.every((session) => session.context.source === 'demo');
}

/**
 * Build read-only GitHub issues and pull-request URLs for a validated owner/repo identifier.
 * Returns null for synthetic demo data, unavailable placeholders, or invalid repository names.
 * @param repositoryName Repository identifier in `owner/repo` form.
 * @param isDemo Whether the repository belongs to synthetic demo data.
 * @returns Validated GitHub issues and pulls URLs, or null when no safe link applies.
 * @example
 * resolveGitHubRepositoryLinks('leynos/ishiban');
 * // {repository: 'leynos/ishiban', issuesUrl: 'https://github.com/leynos/ishiban/issues', pullsUrl: 'https://github.com/leynos/ishiban/pulls'}
 */
export function resolveGitHubRepositoryLinks(
  repositoryName: string | null | undefined,
  isDemo = false
): GitHubRepositoryLinks | null {
  if (isDemo || repositoryName == null) {
    return null;
  }
  const parsed = parseOwnerAndRepo(repositoryName);
  if (parsed === null) {
    return null;
  }
  const [owner, repo] = parsed;
  const repository = `${owner}/${repo}`;
  const baseUrl = `https://github.com/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}`;
  return {
    repository,
    issuesUrl: `${baseUrl}/issues`,
    pullsUrl: `${baseUrl}/pulls`
  };
}

/**
 * Render external GitHub Issues and Pull Requests links for a validated repository.
 * @param props Repository identifier, demo isolation flag, and compact-label toggle.
 * @returns An inline pair of accessible external links, or null when unavailable.
 * @example
 * <RepositoryLinks repositoryName="leynos/ishiban" compact />
 */
export function RepositoryLinks(props: RepositoryLinksProps): ReactElement | null {
  const {repositoryName, isDemo = false, compact = false} = props;
  const links = resolveGitHubRepositoryLinks(repositoryName, isDemo);
  if (links === null) {
    return null;
  }
  const className = compact ? 'repository-links repository-links--compact' : 'repository-links';
  return (
    <span className={className}>
      <a
        aria-label={`GitHub issues for ${links.repository}`}
        className="repository-link"
        href={links.issuesUrl}
        rel="noreferrer"
        target="_blank"
        title={`Open GitHub issues for ${links.repository}`}
      >
        Issues
      </a>
      <a
        aria-label={`GitHub pull requests for ${links.repository}`}
        className="repository-link"
        href={links.pullsUrl}
        rel="noreferrer"
        target="_blank"
        title={`Open GitHub pull requests for ${links.repository}`}
      >
        {compact ? 'PRs' : 'Pull requests'}
      </a>
    </span>
  );
}
