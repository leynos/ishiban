/** @file Workspace-scoped, read-only Issue Studio with isolated demonstration data. */
import {useState} from 'react';
import type {Schema} from 'effect';
import {SnapshotSchema} from '../../contracts';
import {Catalogues, Repositories} from '../../studio-contracts';
import {useRead} from '../use-studio-read';
import type {ComposerMemory} from './composer-memory';
import {Ledger, type LedgerProps} from './issue-ledger';
import {demoCatalogue, demoRepo} from './issue-studio-demo';

interface Props {
  isDemo: boolean;
  workspaceSlug: string;
  memory: ComposerMemory;
}
type Projection<T> = {data: T | undefined; failed: boolean};
/** Read one projection. A pending read and the demonstration both have no data and no failure. */
function useProjection<T>(path: string, schema: Schema.Decoder<T>, isDemo: boolean): Projection<T> {
  const frame = useRead(isDemo ? '' : path, schema);
  return {data: frame?.data, failed: frame?.failed ?? false};
}
/** Fetch independent projections in parallel. */
function useWorkspace({isDemo, refresh}: {isDemo: boolean; refresh: boolean}) {
  const suffix = refresh ? '?refresh=1' : '';
  const repos = useProjection(`/api/v1/studio/repositories${suffix}`, Repositories, isDemo);
  const configs = useProjection(`/api/v1/studio/lody-catalogues${suffix}`, Catalogues, isDemo);
  const board = useProjection('/api/v1/snapshot', SnapshotSchema, isDemo);
  return joinWorkspace({isDemo, repos, configs, board});
}
/** Join catalogue and snapshot data only within the selected workspace. */
function joinWorkspace({
  isDemo,
  repos,
  configs,
  board
}: {
  isDemo: boolean;
  repos: Projection<typeof Repositories.Type>;
  configs: Projection<typeof Catalogues.Type>;
  board: Projection<typeof SnapshotSchema.Type>;
}) {
  const id = repos.data?.workspaceId;
  const snapshot = inWorkspace(board.data, id);
  const catalogue = isDemo ? demoCatalogue : inWorkspace(configs.data, id);
  return {repos, configs, snapshot, catalogue, id};
}
/** Reject frames from a different workspace after a server restart. */
function inWorkspace<T extends {workspaceId: string}>(value: T | undefined, id: string | undefined) {
  return value?.workspaceId === id ? value : undefined;
}
/** Hide the quota until GitHub supplies it. */
function quotaText(remaining: number | null | undefined) {
  return remaining == null ? '' : `${String(remaining)} GraphQL points left`;
}
/** Keep catalogue errors independent of GitHub issue results. */
function catalogueNotice(configs: Projection<typeof Catalogues.Type>, catalogue: LedgerProps['catalogue']) {
  if (configs.failed) return 'Lody catalogue unavailable';
  if (configs.data && !catalogue) return 'Lody catalogue unavailable';
  return catalogue?.errorCategory;
}
/** Combine independent access and catalogue notices. */
function workspaceNotice({
  isDemo,
  data,
  current
}: {
  isDemo: boolean;
  data: ReturnType<typeof useWorkspace>;
  current: {accessStatus: string; graphqlRemaining: number | null} | undefined;
}) {
  const {repos, configs, catalogue} = data;
  if (isDemo) return 'Demo · illustrative data';
  return [
    repos.failed ? 'Repositories unavailable' : repos.data?.errorCategory,
    catalogueNotice(configs, catalogue),
    current?.accessStatus,
    quotaText(current?.graphqlRemaining)
  ]
    .filter(Boolean)
    .join(' · ');
}
/** Default to a linked repository with confirmed access. */
function repositoryOptions({
  isDemo,
  repos,
  choice
}: {
  isDemo: boolean;
  repos: typeof Repositories.Type | undefined;
  choice: string;
}) {
  const options = isDemo
    ? [{repository: demoRepo, accessStatus: 'accessible', graphqlRemaining: null}]
    : (repos?.repositories ?? []);
  const current =
    options.find((item) => item.repository === choice) ??
    options.find((item) => item.accessStatus === 'accessible') ??
    options[0];
  const repository = current?.accessStatus === 'accessible' ? current.repository : '';
  return {options, current, repository};
}
/** Load one workspace catalogue, for example on a direct visit to /studio/issues. */
function Workspace({
  isDemo,
  workspaceSlug,
  refresh,
  choice,
  setChoice,
  memory
}: Props & Pick<LedgerProps, 'refresh'> & {choice: string; setChoice: (value: string) => void}) {
  const data = useWorkspace({isDemo, refresh});
  const {repos, snapshot, catalogue, id} = data;
  const {options, current, repository} = repositoryOptions({isDemo, repos: repos.data, choice});
  const notice = workspaceNotice({isDemo, data, current});
  return (
    <>
      <select
        className="max-w-lg"
        aria-label="Repository"
        value={current?.repository ?? ''}
        onChange={(e) => setChoice(e.target.value)}
      >
        {options.map((item) => (
          <option key={item.repository} value={item.repository}>
            {item.repository} · {item.accessStatus}
          </option>
        ))}
      </select>
      <Ledger
        key={repository}
        {...{repository, isDemo, refresh, catalogue, snapshot, workspaceSlug: id ?? workspaceSlug, notice, memory}}
      />
    </>
  );
}
/**
 * A mode switch or refresh remounts the data boundary and cancels its reads. Edits stay with their mode.
 * @param props Workspace selector, data mode and the edits that the application keeps between pages.
 * @returns Studio workspace and refresh controls.
 */
export function IssueStudio(props: Props) {
  const [choice, setChoice] = useState('');
  const [revision, setRevision] = useState(0);
  return (
    <main className="issue-studio">
      <header className="flex flex-wrap justify-between items-center">
        <h1>Issue → Prompt Studio</h1>
        <button
          className="btn btn-sm"
          type="button"
          disabled={props.isDemo}
          onClick={() => setRevision((value) => value + 1)}
        >
          Refresh data
        </button>
      </header>
      <Workspace
        choice={choice}
        setChoice={setChoice}
        key={String(props.isDemo) + revision}
        {...props}
        refresh={revision > 0}
      />
    </main>
  );
}
