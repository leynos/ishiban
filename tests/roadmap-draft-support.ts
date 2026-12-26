/** @file Share one task and an empty template bank between roadmap draft tests. */

export const scope = {repository: 'team/project', workspaceId: 'ws'};
export const task = {
  anchor: '2.2.1',
  title: 'Ship',
  done: false,
  lines: ['- [ ] 2.2.1 Ship'],
  requires: [],
  section: 'Phase'
};
/** Bank fields that every read returns; each test names its own templates. */
export const emptyBank = {
  ...scope,
  revision: '1',
  options: '',
  documents: {withFiles: 'discovered', withoutFiles: 'project'},
  references: []
};
