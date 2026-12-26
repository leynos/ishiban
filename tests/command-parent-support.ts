/** @file Publish sessions from two providers that share a repository and upstream ID. */
import {expect} from 'bun:test';
import {screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type {Session, Snapshot} from '../src/contracts';
import {createDemoSnapshot} from '../src/demo';

const demo = createDemoSnapshot();
/** Board workspace addressed by every generated command. */
export const scope = {workspaceId: 'ws-1', workspaceSlug: 'leynos'};
/**
 * Build a session as the board publishes it for the original provider.
 * @param overrides Identity or route under test.
 * @returns Active session in the shared repository.
 * @throws When the demo board has no session to copy.
 */
export function owned(overrides: Partial<Session>): Session {
  const [sample] = demo.sessions;
  if (!sample) throw new Error('The demo board needs a session');
  return {
    ...sample,
    source: 'metadata',
    archived: false,
    removed: false,
    repoFullName: 'leynos/ishiban',
    providerInstance: 'lody-default',
    isPrimarySource: true,
    supportedActions: ['open'],
    navigation: {kind: 'lody-web', workspace: 'leynos', externalId: 'shared'},
    ...overrides
  };
}
/** Session whose public and upstream IDs agree. */
export const original = owned({sessionId: 'shared', title: 'Original'});
/** Second provider's session with the same repository and upstream ID. */
export const peer = owned({
  sessionId: 'opaque-peer',
  title: 'Peer',
  providerInstance: `source:${'a'.repeat(64)}`,
  isPrimarySource: false
});

/**
 * Publish one board frame for the command workspace.
 * @param sessions Sessions visible to both composers.
 * @returns Snapshot carrying the workspace's identity and selector.
 */
export function boardWith(sessions: readonly Session[]): Snapshot {
  return {...demo, ...scope, sessions: [...sessions]};
}
/**
 * Read the preview text exactly as the operator would copy it.
 * @returns Shell command.
 */
export function preview() {
  return screen.getByText(/^lody session create/).textContent;
}
/**
 * Find the control that owns the parent choice.
 * @returns Parent select element.
 */
export function parentSelect() {
  return screen.getByLabelText<HTMLSelectElement>('Parent session');
}
/** Choose the proven parent published as `public`, then require its upstream ID in the command. */
export async function expectOriginalParent() {
  await screen.findByRole('option', {name: 'Original'});
  expect(screen.queryByRole('option', {name: 'Peer'})).toBeNull();
  await userEvent.setup().selectOptions(parentSelect(), 'public');
  const command = preview();
  expect(command).toContain("--parent 'shared'");
  expect(command).not.toContain('opaque-peer');
}
