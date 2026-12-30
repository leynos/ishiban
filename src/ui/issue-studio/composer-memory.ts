/** @file Keep composer choices and manual edits while pages, selections and data revisions change. */
import {useState} from 'react';
import type {CommandParent, ParentChoice} from './command-parents';

/** Drafts and branches are keyed by workspace, repository and bundle; other choices apply to them all. */
export interface ComposerState {
  recipeId: string;
  verb: 'design' | 'implement';
  execPlan: boolean;
  shouldContinue: boolean;
  skills: string[];
  context: {includeCoderabbitPrompt: boolean; includePostInstructions: boolean; includeRoadmapAnchors: boolean};
  drafts: ReadonlyMap<string, string>;
  branches: ReadonlyMap<string, string>;
  basePrNumbers: ReadonlyMap<string, number>;
}
/** State for one data mode, with a setter that merges a partial change. */
export interface ComposerMemory {
  state: ComposerState;
  update: (change: Partial<ComposerState>) => void;
}
const INITIAL: ComposerState = {
  recipeId: 'codex',
  verb: 'implement',
  execPlan: false,
  shouldContinue: false,
  skills: ['rust-router', 'hexagonal-architecture'],
  context: {includeCoderabbitPrompt: true, includePostInstructions: true, includeRoadmapAnchors: true},
  drafts: new Map(),
  branches: new Map(),
  basePrNumbers: new Map()
};
/**
 * Hold live and demo edits apart, for example when the operator switches to Demo and back.
 * @param isDemo Data mode whose edits to use.
 * @returns Edits that last as long as the calling component.
 */
export function useComposerMemory(isDemo: boolean): ComposerMemory {
  const [memory, setMemory] = useState({live: INITIAL, demo: INITIAL});
  const mode = isDemo ? 'demo' : 'live';
  return {
    state: memory[mode],
    update: (change) => setMemory((current) => ({...current, [mode]: {...current[mode], ...change}}))
  };
}
/**
 * Name one bundle's edits. Selection order matters, because the first issue names the branch.
 * @param workspace Workspace that owns the repository.
 * @param issues Selected issues in bundle order.
 * @returns Key such as `ws-1 leynos/ishiban 104,108`.
 */
export function bundleKey(workspace: string, issues: readonly {repository: string; issueNumber: number}[]) {
  return [workspace, issues[0]?.repository ?? '', issues.map((item) => item.issueNumber).join(',')].join(' ');
}
/**
 * Resolve the choice on every render, forgetting a parent that left the catalogue.
 * @param parents Sessions that a command may name now.
 * @returns The chosen parent, or blank identities, with its setter.
 */
export function useParent(parents: readonly CommandParent[]) {
  const [id, setParent] = useState('');
  const parent: ParentChoice = parents.find((item) => item.sessionId === id) ?? {sessionId: '', externalId: ''};
  // Its return needs a fresh choice, because the identity may have changed.
  if (id !== parent.sessionId) setParent('');
  return {parent, setParent};
}
