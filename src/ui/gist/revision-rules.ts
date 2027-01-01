/** @file Decide which repository and response a project's roadmap choice may use, without effects. */

/** Linked repositories of one workspace, as far as name matching needs them. */
export interface Linked {
  repository: string;
  options: readonly string[];
  isDemo: boolean;
}
/** The workspace, repository and revision that a response was requested for. */
export interface Selection {
  workspace: string;
  repository: string;
  revision: string;
}
/** The fields of a response that identify what it answers. */
export interface FrameIdentity {
  workspaceId: string;
  repository: string;
  revision: string;
  refName: string;
}

/** Ignore case and common repository name separators. */
const normalize = (name: string) => name.toLowerCase().replaceAll(/[-_.]/g, '');

/**
 * Accept OrthoConfig for ortho-config only when the linked name is unique.
 * @param project Name in the roadmap.
 * @param scope Linked repositories for this workspace.
 * @returns Unique repository other than the current one, or an empty string.
 */
export function binding(project: string, scope?: Linked) {
  if (!scope || scope.isDemo) return '';
  const matches = scope.options.filter(
    (name) => name !== scope.repository && normalize(name.split('/')[1] ?? '') === normalize(project)
  );
  return matches.length === 1 ? (matches[0] ?? '') : '';
}

/**
 * Reject responses from a previous selection before computing completion.
 * @param doc Identity of a decoded response, if one has arrived.
 * @param selection Workspace, repository and revision that the picker currently asks for.
 * @returns Whether the response answers that selection. `main` must come from the `main` branch.
 */
export function matchesFrame(doc: FrameIdentity | undefined, selection: Selection) {
  return (
    doc?.workspaceId === selection.workspace &&
    doc.repository === selection.repository &&
    doc.revision === selection.revision &&
    (selection.revision === 'release' || doc.refName === 'main')
  );
}
