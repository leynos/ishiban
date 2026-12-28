/** @file Synthetic data with no dependency on live workspace state. */
import type {Catalogue, Issue} from '../../studio-contracts';
export const demoRepo = 'paper/observatory';
export const demoIssues: Issue[] = [
  [
    'Keep the inspector open during refresh',
    'Preserve the active task and keyboard focus across board updates.',
    'bug'
  ],
  ['Add a repository activity filter', 'Show repositories with recently active sessions.', 'feature'],
  ['Document board shortcuts', 'Add an example for keyboard navigation.', 'docs']
].map(([title, body, label], index) => ({
  title: title ?? '',
  bodyMarkdown: body ?? '',
  labels: [label ?? ''],
  repository: demoRepo,
  issueNumber: 42 - index,
  url: `https://github.com/${demoRepo}/issues/${42 - index}`,
  roadmapAnchors: [`2.1.${index + 1}`],
  state: 'open',
  isBodyTruncated: false,
  updatedAt: 'illustrative',
  coderabbitPromptMarkdown:
    index === 0 ? 'Reproduce the focus loss in a browser test. Restore focus after the update.' : null
}));
export const demoCatalogue: Catalogue = {
  workspaceId: 'demo',
  freshness: 'cached',
  errorCategory: null,
  syncedAt: 'illustrative',
  machines: [{machineId: 'desk', name: 'Studio desk', onlineStatus: 'online', canUse: true, quota: []}],
  agentConfigs: [{agentConfigId: 'codex', name: 'Codex', machineId: 'desk'}],
  agentRoles: [{roleId: 'reviewer', name: 'Reviewer', machineId: 'desk'}],
  projects: [
    {
      projectId: 'paper',
      name: 'Observatory',
      kind: 'local',
      machineId: 'desk',
      localPath: '/projects/paper',
      repoFullName: demoRepo
    }
  ],
  mcpServers: [{serverId: 'docs', name: 'Documentation'}]
};
