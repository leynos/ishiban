/** @file Configure and copy a Lody command without executing it. */
import {useContext, useState} from 'react';
import type {Catalogue} from '../../studio-contracts';
import {buildLodyCreateCommand} from './cli-builder';
import type {CommandParent, ParentChoice} from './command-parents';
import {StudioCheckbox} from './common-controls';
import {RequestChoices} from './use-catalogues';
import {WorkContextSettings} from './work-context';

/**
 * Report clipboard refusal inline so the operator can copy manually.
 * @param text Plain text to copy.
 * @param label Accessible action name.
 * @returns Button with inline clipboard feedback.
 */
export function CopyButton({text, label}: {text: string; label: string}) {
  const [notice, setNotice] = useState({text: '', message: ''});
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setNotice({text, message: 'Copied'});
    } catch {
      setNotice({text, message: 'Select and copy manually'});
    }
  }
  return (
    <>
      <button type="button" className="btn btn-primary btn-sm" disabled={!text.trim()} onClick={copy}>
        {label}
      </button>
      <span aria-live="polite">{notice.text === text && notice.message}</span>
    </>
  );
}
interface Props {
  repository: string;
  initialTitle: string;
  prompt: string;
  workspace: string;
  catalogue: Catalogue | undefined;
  parents: readonly CommandParent[];
  parent: ParentChoice;
  setParent: (sessionId: string) => void;
  startingRef?: string | undefined;
  canCopyCommand?: boolean;
}
interface BranchControl {
  initialBranch?: string;
  branch?: string;
  setBranch?: (value: string) => void;
}
/** An empty selection leaves the agent's MCP defaults intact. */
function serverCount(servers: string[]) {
  return servers.length > 0 ? servers.length : 'default';
}
/** Match the machine when known, and always require the same repository. */
function matchingProjects(projects: Catalogue['projects'], repository: string, target: string | null | undefined) {
  return projects.filter(
    (item) =>
      item.kind === 'local' && item.repoFullName?.toLowerCase() === repository && (!target || target === item.machineId)
  );
}
interface AgentSettingsProps {
  resources: Pick<Catalogue, 'machines' | 'agentConfigs'>;
  role: string;
  machine: string;
  config: string;
  model: string;
  setMachine: (value: string) => void;
  setConfig: (value: string) => void;
  setModel: (value: string) => void;
}
type MachineQuota = Catalogue['machines'][number]['quota'][number];

/** Show usage per window because a single provider can have several limits. */
function quotaSummary(entry: MachineQuota) {
  const isExhausted = entry.exhausted || entry.usedPercent >= 100;
  const status = isExhausted ? 'exhausted' : `${entry.usedPercent}% used`;
  return [entry.provider, entry.label, status].filter(Boolean).join(' ');
}

/** Identify each selected machine's limits by configuration and reset time when known. */
function quotaDetail(entry: MachineQuota, configs: Catalogue['agentConfigs']) {
  const config = configs.find((item) => item.agentConfigId === entry.agentConfigId);
  const reset = entry.resetsAt ? `resets ${entry.resetsAt}` : '';
  return [quotaSummary(entry), config?.name ?? entry.agentConfigId, reset].filter(Boolean).join(' · ');
}

/** Disable manual agent settings while a role supplies them. */
function AgentSettings({resources, role, machine, config, model, setMachine, setConfig, setModel}: AgentSettingsProps) {
  const requestChoices = useContext(RequestChoices);
  const quotas = resources.machines.find((item) => item.machineId === machine)?.quota;
  return (
    <fieldset disabled={!!role}>
      <label>
        Machine
        <select
          value={machine}
          onFocus={requestChoices}
          onChange={(e) => {
            setMachine(e.target.value);
            setConfig('');
          }}
        >
          <option value="">Default machine</option>
          {resources.machines.map((item) => (
            <option key={item.machineId} disabled={!item.canUse} value={item.machineId}>
              {item.name} · {item.onlineStatus} · {item.quota.map(quotaSummary).join(' · ') || 'quota unknown'}
            </option>
          ))}
        </select>
      </label>
      {quotas?.length ? <p>{quotas.map((entry) => quotaDetail(entry, resources.agentConfigs)).join(' / ')}</p> : null}
      <label>
        Agent config
        <select value={config} onFocus={requestChoices} onChange={(e) => setConfig(e.target.value)}>
          <option value="">Default configuration</option>
          {resources.agentConfigs
            .filter((item) => !machine || !item.machineId || item.machineId === machine)
            .map((item) => (
              <option key={item.agentConfigId} value={item.agentConfigId}>
                {item.name}
              </option>
            ))}
        </select>
      </label>
      <label>
        Model
        <input placeholder="Agent default" value={model} onChange={(e) => setModel(e.target.value)} />
      </label>
    </fieldset>
  );
}
/** Keep optional MCP selection separate from the main session controls. */
function McpServerSettings({
  servers,
  available,
  setServers
}: {
  servers: string[];
  available: Catalogue['mcpServers'];
  setServers: (value: string[]) => void;
}) {
  const requestChoices = useContext(RequestChoices);
  return (
    <details>
      <summary onFocus={requestChoices} onClick={requestChoices}>
        MCP servers · {serverCount(servers)}
      </summary>
      {available.map((item) => (
        <StudioCheckbox
          key={item.serverId}
          label={item.name}
          checked={servers.includes(item.serverId)}
          onChange={(checked) =>
            setServers(checked ? [...servers, item.serverId] : servers.filter((id) => id !== item.serverId))
          }
        />
      ))}
    </details>
  );
}
/** Follow a late suggestion until the operator types a branch, unless the caller owns the value. */
function useBranch({initialBranch = '', branch, setBranch}: BranchControl) {
  const [typed, setTyped] = useState<string | null>(null);
  return {branch: branch ?? typed ?? initialBranch, setBranch: setBranch ?? setTyped};
}
/** Use a verified prerequisite head for Lody while keeping the work branch separate. */
function commandStartingRef({startingRef, branch}: {startingRef: string | undefined; branch: string}) {
  return (startingRef ?? branch).trim();
}
/** Show the reason a command lacks an identified starting ref. */
function CommandRefStatus({startingRef, canCopyCommand}: {startingRef: string | undefined; canCopyCommand: boolean}) {
  return (
    <>
      {startingRef && (
        <p role="status">Lody starts from base PR head {startingRef}; the work branch is named in the prompt.</p>
      )}
      {!canCopyCommand && <p role="status">Set Branch to the existing starting ref before copying the command.</p>}
    </>
  );
}
/** Hide the copy action's content until prompt and starting ref are both usable. */
function copyableCommand({
  command,
  prompt,
  canCopyCommand
}: {
  command: string;
  prompt: string;
  canCopyCommand: boolean;
}) {
  if (!canCopyCommand) return '';
  return prompt.trim() ? command : '';
}
/**
 * Filter local projects by repository and selected machine, including a role's machine.
 * @param repository Linked GitHub repository.
 * @param initialTitle Suggested session title.
 * @param prompt Editable operator text.
 * @param workspace Lody workspace selector.
 * @param catalogue Validated Lody resources when available.
 * @param parents Sessions whose upstream identity is proven for this workspace.
 * @param parent Chosen parent, or blank identities for none.
 * @param setParent Updates the choice shared with the prompt composer.
 * @param startingRef Verified base PR head to start Lody from, if selected.
 * @param canCopyCommand Whether its starting ref is sufficiently identified.
 * @param control Suggested branch, or the value and setter shared with the prompt composer.
 * @returns Session controls and command text.
 */
export function DispatchBuilder({
  repository,
  initialTitle,
  prompt,
  workspace,
  catalogue,
  parents,
  parent,
  setParent,
  startingRef,
  canCopyCommand = true,
  ...control
}: Props & BranchControl) {
  const requestChoices = useContext(RequestChoices);
  const [role, setRole] = useState('');
  const [machine, setMachine] = useState('');
  const [config, setConfig] = useState('');
  const [model, setModel] = useState('');
  const hasParent = Boolean(parent.externalId);
  const [projectId, setProject] = useState('');
  const [worktree, setWorktree] = useState(true);
  const {branch, setBranch} = useBranch(control);
  const [title, setTitle] = useState(initialTitle);
  const [servers, setServers] = useState<string[]>([]);
  const resources = catalogue ?? {agentRoles: [], agentConfigs: [], machines: [], projects: [], mcpServers: []};
  const projects = matchingProjects(
    resources.projects,
    repository,
    role ? resources.agentRoles.find((item) => item.roleId === role)?.machineId : machine
  );
  const project = projects.find((item) => item.projectId === projectId) ?? null;
  const command = buildLodyCreateCommand({
    workspaceSlug: workspace,
    repository,
    prompt,
    agentRole: role,
    machine,
    agentConfig: config,
    model,
    parent: parent.externalId,
    project,
    useWorktree: worktree,
    branch: commandStartingRef({startingRef, branch}),
    title,
    mcpServers: servers
  });
  return (
    <section>
      <h2>03 / Lody command</h2>
      <p className="bg-warning p-2 text-warning-content">
        Read-only preview · Review before running manually (GAP-005).
      </p>
      <label>
        Agent role
        <select value={role} onFocus={requestChoices} onChange={(e) => setRole(e.target.value)}>
          <option value="">Manual configuration</option>
          {resources.agentRoles.map((item) => (
            <option key={item.roleId} value={item.roleId}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      <AgentSettings
        resources={resources}
        role={role}
        machine={machine}
        config={config}
        model={model}
        setMachine={setMachine}
        setConfig={setConfig}
        setModel={setModel}
      />
      <WorkContextSettings
        hasParent={hasParent}
        repository={repository}
        projects={projects}
        project={project}
        setProject={setProject}
        worktree={worktree}
        setWorktree={setWorktree}
        branch={branch}
        setBranch={setBranch}
      />
      <CommandRefStatus startingRef={startingRef} canCopyCommand={canCopyCommand} />
      <label>
        Session title
        <input value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Parent session
        <select value={parent.sessionId} onChange={(e) => setParent(e.target.value)}>
          <option value="">No parent</option>
          {parents.map((item) => (
            <option key={item.sessionId} value={item.sessionId}>
              {item.title}
            </option>
          ))}
        </select>
      </label>
      <McpServerSettings servers={servers} available={resources.mcpServers} setServers={setServers} />
      <pre>{command}</pre>
      <CopyButton text={copyableCommand({command, prompt, canCopyCommand})} label="Copy CLI command" />
    </section>
  );
}
