/** @file Name the inspector's heading PR and list every associated PR with safe links. */
import type {ReactElement} from 'react';
import type {Session} from '../contracts';
import {primaryPullRequest, pullRequestNumber, type PrStackFacts} from './pr-stack-order';

const WEB_PROTOCOLS = new Set(['http:', 'https:']);

/** Allow pull-request links only when they use HTTP or HTTPS. */
function isWebUrl(value: string): boolean {
  try {
    return WEB_PROTOCOLS.has(new URL(value).protocol);
  } catch {
    return false;
  }
}

/** Link a heading only when its text is the actual PR title. */
function canLinkPrTitle(title: string | undefined, href: string | undefined): boolean {
  return Boolean(title) && href !== undefined && isWebUrl(href);
}

/** Follow a PR-titled heading with its grey number; session-titled headings carry none. */
function TitleNumber({url}: {readonly url: string | undefined}): ReactElement | null {
  if (url === undefined) return null;
  return (
    <>
      {' '}
      <PullRequestNumber url={url} />
    </>
  );
}

/**
 * Head the inspector with its primary PR's title and grey number, or the session title.
 * The PR is chosen before titles are checked, so a late title cannot replace its identity.
 * @param props The selected session and the stack facts the inspector has read.
 * @returns The level-three heading and, under a PR title, the session title.
 * @example
 * <InspectorTitle session={session} stack={session.inspectorStack ?? {}} />
 */
export function InspectorTitle(props: {
  readonly session: Session;
  readonly stack: Readonly<Record<string, PrStackFacts>>;
}): ReactElement {
  const {session, stack} = props;
  const primary = primaryPullRequest(session, stack);
  const prTitle = primary?.title?.trim();
  const title = prTitle || session.title;
  const href = primary?.url;
  const canLink = canLinkPrTitle(prTitle, href);
  return (
    <>
      <h3 className="session-inspector__title">
        {canLink ? (
          <a className="link link-hover" href={href} target="_blank" rel="noreferrer">
            {title}
          </a>
        ) : (
          title
        )}
        <TitleNumber url={prTitle ? href : undefined} />
      </h3>
      {prTitle ? <p className="session-inspector__subtitle">{session.title}</p> : null}
    </>
  );
}

/** Show a supplied PR number; for example, /pull/123 becomes #123. */
function PullRequestNumber({url}: {readonly url: string}): ReactElement | null {
  const number = pullRequestNumber(url);
  return number ? <small className="session-pr-number">#{number}</small> : null;
}

/**
 * List every associated PR with its title, status, number and a safe external link.
 * @param props The selected session whose PR associations are listed.
 * @returns The inspector's pull-request section.
 * @example
 * <PullRequestDetails session={session} />
 */
export function PullRequestDetails(props: {readonly session: Session}): ReactElement {
  const {session} = props;
  return (
    <section aria-labelledby="pull-request-heading" className="inspector-section">
      <h3 id="pull-request-heading">Pull requests</h3>
      {session.pullRequests.length === 0 ? (
        <p>None supplied.</p>
      ) : (
        <ul>
          {session.pullRequests.map((pullRequest) => (
            <PullRequestRow key={pullRequest.url} pullRequest={pullRequest} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** Describe the lifecycle and any inference; for example, "open; inferred from leynos/ishiban:fix". */
function pullRequestState({status, inferredFrom}: Session['pullRequests'][number]): string {
  const state = status.replaceAll('-', ' ');
  return inferredFrom ? `${state}; inferred from ${inferredFrom}` : state;
}

/** Render one safe PR link with its status; for example, show a fallback for a blank title. */
function PullRequestRow({pullRequest}: {readonly pullRequest: Session['pullRequests'][number]}): ReactElement {
  const hasWebUrl = isWebUrl(pullRequest.url);
  const fallback = hasWebUrl ? 'Open pull request' : 'Pull request URL unavailable';
  const title = pullRequest.title?.trim() || fallback;
  return (
    <li>
      {hasWebUrl ? (
        <a className="link link-hover" href={pullRequest.url} rel="noreferrer" target="_blank">
          {title}
        </a>
      ) : (
        <span>{title}</span>
      )}
      <PullRequestNumber url={pullRequest.url} />
      <small>{pullRequestState(pullRequest)}</small>
    </li>
  );
}
