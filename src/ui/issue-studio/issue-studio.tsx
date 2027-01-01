/** @file Workspace-scoped, read-only Issue Studio with isolated demonstration data. */
import {useState} from 'react';
import type {Schema} from 'effect';
import {useRead} from '../use-studio-read';
import {SnapshotSchema} from '../../contracts';
import {Repositories} from '../../studio-contracts';
import {matchingSessions, repositoryParents} from './command-parents';
import type {ComposerMemory} from './composer-memory';
import {Ledger, type LedgerProps} from './issue-ledger';
import {demoCatalogue, demoRepo} from './issue-studio-demo';
import {useNavigation} from '../gist/navigation';
import type {PageState} from '../gist/workspace';
import type {FallbackMemory} from './roadmap-outline';
import {Roadmap} from './roadmap-page';
import {
  type CatalogueRead,
  type ChoiceDemand,
  dispatchNotice,
  NO_DEMAND,
  RequestChoices,
  useCatalogues
} from './use-catalogues';
import {PageHeading} from '../page-heading';
import {ISSUE_HEADING, ROADMAP_HEADING} from './studio-headings';
interface Props {
  roadmap?: boolean;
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
/** Fetch independent projections in parallel. Dispatch choices wait until a control needs them. */
function useWorkspace({isDemo, refresh, demand}: {isDemo: boolean; refresh: boolean; demand: ChoiceDemand}) {
  const suffix = refresh ? '?refresh=1' : '';
  const repos = useProjection(`/api/v1/studio/repositories${suffix}`, Repositories, isDemo);
  const configs = useCatalogues(isDemo ? NO_DEMAND : demand);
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
  configs: CatalogueRead;
  board: Projection<typeof SnapshotSchema.Type>;
}) {
  const id = repos.data?.workspaceId;
  const snapshot = inWorkspace(board.data, id);
  const catalogue = isDemo ? demoCatalogue : inWorkspace(configs.data, id);
  return {repos, configs, snapshot, catalogue, id, sessions: snapshot?.sessions ?? []};
}
/** Reject frames from a different workspace after a server restart. */
function inWorkspace<T extends {workspaceId: string}>(value: T | undefined, id: string | undefined) {
  return value?.workspaceId === id ? value : undefined;
}
/** Hide the quota until GitHub supplies it. */
function quotaText(remaining: number | null | undefined) {
  return remaining == null ? '' : `${String(remaining)} GraphQL points left`;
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
    dispatchNotice(configs, catalogue),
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
/** Read once for any number of controls, and again only after a failure. */
function requestChoices(
  configs: CatalogueRead,
  seen: ChoiceDemand,
  setDemand: (change: (current: ChoiceDemand) => ChoiceDemand) => void
) {
  if (configs.isWanted && !configs.failed) return;
  // One click can report both focus and activation before the page renders again.
  setDemand((current) => (current.requests > seen.requests ? current : {...current, requests: seen.requests + 1}));
}
/** Resolve the selected workspace before rendering either Studio page. */
function Workspace({
  roadmap,
  isDemo,
  workspaceSlug,
  refresh,
  choice,
  setChoice,
  memory,
  pages,
  fallbackPages,
  demand,
  setDemand
}: Props &
  Pick<LedgerProps, 'refresh'> & {
    demand: ChoiceDemand;
    setDemand: (change: (current: ChoiceDemand) => ChoiceDemand) => void;
    choice: string;
    setChoice: (value: string) => void;
    pages: Map<string, PageState>;
    fallbackPages: Map<string, FallbackMemory>;
  }) {
  const data = useWorkspace({isDemo, refresh, demand});
  const {repos, snapshot, catalogue, id} = data;
  const request = () => isDemo || requestChoices(data.configs, demand, setDemand);
  if (roadmap)
    return (
      <RequestChoices value={request}>
        <RoadmapWorkspace {...{isDemo, workspaceSlug, data, refresh, pages, fallbackPages}} />
      </RequestChoices>
    );
  const {options, current, repository} = repositoryOptions({isDemo, repos: repos.data, choice});
  const notice = workspaceNotice({isDemo, data, current});
  return (
    <RequestChoices value={request}>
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
    </RequestChoices>
  );
}
/** Keep live drafts apart from synthetic ones across remounts of the data boundary. */
function useModeMemory<T>(isDemo: boolean): Map<string, T> {
  const [memory] = useState(() => ({live: new Map<string, T>(), demo: new Map<string, T>()}));
  return isDemo ? memory.demo : memory.live;
}
/**
 * A mode switch or refresh remounts the data boundary and cancels its reads. Edits stay with their mode.
 * @param props Workspace selector, data mode and the edits that the application keeps between pages.
 * @returns Studio workspace and refresh controls.
 */
export function IssueStudio(props: Props) {
  const [choice, setChoice] = useState('');
  const [revision, setRevision] = useState(0);
  const [demand, setDemand] = useState(NO_DEMAND);
  const pages = useModeMemory<PageState>(props.isDemo);
  const fallbackPages = useModeMemory<FallbackMemory>(props.isDemo);
  return (
    <main className={props.roadmap ? 'gist' : 'issue-studio'}>
      <PageHeading {...(props.roadmap ? ROADMAP_HEADING : ISSUE_HEADING)}>
        <button
          className="btn btn-sm"
          type="button"
          disabled={props.isDemo}
          onClick={() => {
            setRevision((value) => value + 1);
            // Choices that nothing used yet need no new Lody reads.
            setDemand((current) => ({...current, isRefresh: current.requests > 0}));
          }}
        >
          Refresh data
        </button>
      </PageHeading>
      <Workspace
        choice={choice}
        setChoice={setChoice}
        pages={pages}
        fallbackPages={fallbackPages}
        demand={demand}
        setDemand={setDemand}
        key={String(props.isDemo) + revision}
        {...props}
        refresh={revision > 0}
      />
    </main>
  );
}

/** Keep fragment handling local to the roadmap route. */
function RoadmapWorkspace({
  isDemo,
  workspaceSlug,
  data,
  refresh,
  pages,
  fallbackPages
}: Omit<Props, 'memory'> & {
  data: ReturnType<typeof useWorkspace>;
  refresh: boolean;
  pages: Map<string, PageState>;
  fallbackPages: Map<string, FallbackMemory>;
}) {
  const {repos, snapshot, catalogue, id} = data;
  const workspace = id ?? workspaceSlug;
  const navigation = useNavigation({
    history: globalThis.history,
    isDemo,
    rows: repos.data?.repositories ?? [],
    sessions: data.sessions,
    workspace
  });
  return (
    <Roadmap
      key={id ?? 'demo'}
      {...navigation}
      {...{isDemo, refresh, catalogue, pages, fallbackPages, workspaceSlug: snapshot?.workspaceSlug ?? workspaceSlug}}
      notice={workspaceNotice({isDemo, data, current: undefined})}
      workspace={workspace}
      parents={matchingSessions(snapshot, navigation.repository)}
      commandParents={repositoryParents(snapshot, navigation.repository)}
    />
  );
}
