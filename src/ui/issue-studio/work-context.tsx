/** @file Choose the repository, project and branch that a new session starts from. */
import {useContext, useId} from 'react';
import type {Catalogue} from '../../studio-contracts';
import {RequestChoices} from './use-catalogues';

interface WorkContextProps {
  hasParent: boolean;
  repository: string;
  projects: Catalogue['projects'];
  project: Catalogue['projects'][number] | null;
  setProject: (projectId: string) => void;
  worktree: boolean;
  setWorktree: (value: boolean) => void;
  branch: string;
  setBranch: (value: string) => void;
}
/**
 * Show work-context controls, disabled while a parent takes them over.
 * @param hasParent Whether a chosen parent supplies the work context.
 * @param repository GitHub repository offered instead of a local project.
 * @param projects Local projects of this repository.
 * @param project Chosen local project, or null for GitHub.
 * @param setProject Choose a project by ID, or GitHub by an empty string.
 * @param worktree Whether a local project uses a worktree.
 * @param setWorktree Change the worktree choice.
 * @param branch Branch to start from.
 * @param setBranch Change the branch.
 * @returns Project, worktree and branch controls, which keep their values while disabled.
 */
export function WorkContextSettings({
  hasParent,
  repository,
  projects,
  project,
  setProject,
  worktree,
  setWorktree,
  branch,
  setBranch
}: WorkContextProps) {
  // Disabling without clearing keeps the operator's earlier choices for when the parent goes.
  const requestChoices = useContext(RequestChoices);
  const noteId = useId();
  const describedBy = hasParent ? noteId : undefined;
  return (
    <>
      <label>
        Project
        <select
          value={project ? project.projectId : ''}
          disabled={hasParent}
          aria-describedby={describedBy}
          onFocus={requestChoices}
          onChange={(e) => setProject(e.target.value)}
        >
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
          disabled={!project || hasParent}
          aria-describedby={describedBy}
          checked={!!project && worktree}
          onChange={(e) => setWorktree(e.target.checked)}
        />{' '}
        Local worktree
      </label>
      <label>
        Branch
        <input
          value={branch}
          disabled={hasParent}
          aria-describedby={describedBy}
          onChange={(e) => setBranch(e.target.value)}
        />
      </label>
      {hasParent && (
        <p id={noteId} className="text-xs">
          A child session reuses its parent&apos;s project and branch.
        </p>
      )}
    </>
  );
}
