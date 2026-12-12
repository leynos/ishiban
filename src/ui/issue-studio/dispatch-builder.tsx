/** @file Configure and copy a Lody command without executing it. */
import {useState} from 'react';
import type {Catalogue} from '../../studio-contracts';
import {buildLodyCreateCommand} from './cli-builder';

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
  initialBranch: string;
  prompt: string;
  workspace: string;
  catalogue: Catalogue | undefined;
  parents: readonly {sessionId: string; title: string}[];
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
/** Disable manual agent settings while a role supplies them. */
function AgentSettings({resources, role, machine, config, model, setMachine, setConfig, setModel}: AgentSettingsProps) {
  return (
    <fieldset disabled={!!role}>
      <label>
        Machine
        <select
          value={machine}
          onChange={(e) => {
            setMachine(e.target.value);
            setConfig('');
          }}
        >
          <option value="">Default machine</option>
          {resources.machines.map((item) => (
            <option key={item.machineId} disabled={!item.canUse} value={item.machineId}>
              {item.name} · {item.onlineStatus}
            </option>
          ))}
        </select>
      </label>
      <label>
        Agent config
        <select value={config} onChange={(e) => setConfig(e.target.value)}>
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
  return (
    <details>
      <summary>MCP servers · {serverCount(servers)}</summary>
      {available.map((item) => (
        <label key={item.serverId}>
          <input
            type="checkbox"
            checked={servers.includes(item.serverId)}
            onChange={(e) =>
              setServers(e.target.checked ? [...servers, item.serverId] : servers.filter((id) => id !== item.serverId))
            }
          />{' '}
          {item.name}
        </label>
      ))}
    </details>
  );
}
/**
 * Filter local projects by repository and selected machine, including a role's machine.
 * @param repository Linked GitHub repository.
 * @param initialTitle Suggested session title.
 * @param initialBranch Suggested branch name.
 * @param prompt Editable operator text.
 * @param workspace Lody workspace selector.
 * @param catalogue Validated Lody resources when available.
 * @param parents Eligible sessions in this repository.
 * @returns Session controls and command text.
 */
export function DispatchBuilder({
  repository,
  initialTitle,
  initialBranch,
  prompt,
  workspace,
  catalogue,
  parents
}: Props) {
  const [role, setRole] = useState('');
  const [machine, setMachine] = useState('');
  const [config, setConfig] = useState('');
  const [model, setModel] = useState('');
  const [parent, setParent] = useState('');
  const [projectId, setProject] = useState('');
  const [worktree, setWorktree] = useState(true);
  const [branch, setBranch] = useState(initialBranch);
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
    parent,
    project,
    useWorktree: worktree,
    branch,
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
        <select value={role} onChange={(e) => setRole(e.target.value)}>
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
      <label>
        Project
        <select value={project ? project.projectId : ''} onChange={(e) => setProject(e.target.value)}>
          <option value="">GitHub · {repository}</option>
          {projects.map((item) => (
            <option key={item.projectId} value={item.projectId}>
              {item.name} · {item.localPath}
            </option>
          ))}
        </select>
      </label>
      <label>
        <input
          type="checkbox"
          disabled={!project}
          checked={!!project && worktree}
          onChange={(e) => setWorktree(e.target.checked)}
        />{' '}
        Local worktree
      </label>
      <label>
        Branch
        <input value={branch} onChange={(e) => setBranch(e.target.value)} />
      </label>
      <label>
        Session title
        <input value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Parent session
        <select value={parent} onChange={(e) => setParent(e.target.value)}>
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
      <CopyButton text={prompt.trim() ? command : ''} label="Copy CLI command" />
    </section>
  );
}
