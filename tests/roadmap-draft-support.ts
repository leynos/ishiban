/** @file Share task and template bank fixtures between roadmap draft tests. */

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

/** Serve a bank containing the single full-step template under test.
 * @param repository Project bound to the test workspace.
 * @param source Template text returned by the bank.
 * @returns A fresh response for the bank read.
 */
export function stepBankResponse(repository: string, source: string) {
  return Response.json({
    ...emptyBank,
    repository,
    revision: 'bank',
    templates: {'Step overview': source},
    builtins: ['Step overview'],
    template: 'Step overview',
    documents: {withFiles: 'project', withoutFiles: 'project'},
    references: null
  });
}
