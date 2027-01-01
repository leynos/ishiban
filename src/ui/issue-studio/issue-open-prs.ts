/** @file Read bounded open-PR evidence for Issue-to-Prompt base selection. */
import {useState} from 'react';
import {OpenPullRequests} from '../../studio-contracts';
import {catalogueNotice, useRead} from '../use-studio-read';

/** Keep repository-scoped PR evidence independent of the issue selection. */
function openPrUrl(repository: string, isDemo: boolean, refresh: boolean, generation: number) {
  if (isDemo || !repository) return '';
  const query = new URLSearchParams({repo: repository});
  if (refresh || generation) {
    query.set('refresh', '1');
    query.set('generation', String(generation));
  }
  return `/api/v1/studio/pull-requests?${query.toString()}`;
}
/** A response for another repository cannot offer a base head. */
function currentPrFrame(frame: typeof OpenPullRequests.Type | undefined, repository: string) {
  if (frame?.repository !== repository) return;
  if (!frame.pullRequests.every((pr) => pr.repository === repository)) return;
  return frame;
}
/**
 * Read one validated PR list and allow an explicit revalidation click.
 * @param repository Linked GitHub repository.
 * @param isDemo Whether network reads are forbidden.
 * @param refresh Whether the operator requested fresh Studio data.
 * @returns Eligible heads, freshness, status and a refresh callback.
 */
export function useOpenPrs(repository: string, isDemo: boolean, refresh: boolean) {
  const [generation, setGeneration] = useState(0);
  const url = openPrUrl(repository, isDemo, refresh, generation);
  const read = useRead(url, OpenPullRequests);
  const frame = currentPrFrame(read?.data, repository);
  return {
    openPrs: frame?.pullRequests ?? [],
    arePrsCurrent: isDemo || (!!frame && frame.freshness !== 'stale'),
    arePrsTruncated: frame?.isTruncated ?? false,
    prStatus: catalogueNotice(read, frame, 'Base PRs unavailable'),
    refreshPrs: () => setGeneration((current) => current + 1)
  };
}
