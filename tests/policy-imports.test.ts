/** @file Guard direct family policy dependencies without rendering a board. */
import {expect, it} from 'bun:test';
import ts from 'typescript';
import {createDemoSnapshot} from '../src/demo';
import {groupSessions} from '../src/session-families';

/** Identify explicit type imports, which Bun erases before execution. */
function importsTypes(node: ts.Node): boolean {
  if (!ts.isImportDeclaration(node)) return false;
  return node.importClause?.phaseModifier === ts.SyntaxKind.TypeKeyword;
}

/** Disallow dynamic, inline type and assignment imports in policy modules. */
function isIndirectImport(node: ts.Node): boolean {
  if (ts.isCallExpression(node)) {
    if (ts.isIdentifier(node.expression)) return node.expression.text === 'require';
    return node.expression.kind === ts.SyntaxKind.ImportKeyword;
  }
  return ts.isImportEqualsDeclaration(node) || ts.isImportTypeNode(node);
}

interface Dependency {
  readonly path: string;
  readonly names: readonly string[];
}

/** One module's permitted value imports and the modules it may name in types only. */
interface Rule {
  readonly dependencies?: readonly Dependency[];
  readonly types?: readonly string[];
}

/** Check the source name so aliases cannot impersonate an allowed symbol. */
function originalName(item: ts.ImportSpecifier | ts.ExportSpecifier): string {
  return (item.propertyName ?? item.name).text;
}

/** Allow only explicit named imports, even when two policies depend on the same file. */
function namedImports(node: ts.Node, names: readonly string[]): boolean {
  if (!ts.isImportDeclaration(node) || node.importClause?.name) return false;
  const bindings = node.importClause?.namedBindings;
  if (!bindings || !ts.isNamedImports(bindings)) return false;
  if (bindings.elements.length === 0) return false;
  return bindings.elements.every((item) => names.includes(originalName(item)));
}

/** Session families expose the fact type to callers without another runtime dependency. */
function recencyExport(node: ts.ExportDeclaration, path: string): boolean {
  if (path !== './recency-facts' || !node.isTypeOnly) return false;
  const clause = node.exportClause;
  if (!clause || !ts.isNamedExports(clause)) return false;
  return clause.elements.every((item) => originalName(item) === 'RecencyFact');
}

/** Permit only the named policy dependencies alongside erased contract types. */
function allowed(node: ts.Node, specifier: ts.Expression, {dependencies = [], types = ['./contracts']}: Rule): boolean {
  if (!ts.isStringLiteral(specifier)) return false;
  if (types.includes(specifier.text)) return importsTypes(node);
  const dependency = dependencies.find(({path}) => path === specifier.text);
  if (!dependency) return false;
  if (ts.isExportDeclaration(node)) return recencyExport(node, dependency.path);
  return namedImports(node, dependency.names);
}

/** Return the offending syntax for a diagnostic, including the original specifier. */
function forbiddenNode(node: ts.Node, rule: Rule): ts.Node | undefined {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    const specifier = node.moduleSpecifier;
    if (!specifier || allowed(node, specifier, rule)) return undefined;
    return specifier;
  }
  return isIndirectImport(node) ? node : undefined;
}

/** Report imports outside the pure policy modules, including re-exports and lazy loading. */
function forbiddenImports(source: string, rule: Rule): string[] {
  const file = ts.createSourceFile('policy.ts', source, ts.ScriptTarget.Latest);
  const violations: string[] = [];

  /** Inspect nested syntax so a function cannot hide an adapter import. */
  function inspect(node: ts.Node): void {
    const violation = forbiddenNode(node, rule);
    if (violation) violations.push(violation.getText(file));
    ts.forEachChild(node, inspect);
  }

  inspect(file);
  return violations;
}

const ambient = new Set([
  'EventSource',
  'WebSocket',
  'XMLHttpRequest',
  'document',
  'fetch',
  'globalThis',
  'history',
  'indexedDB',
  'localStorage',
  'location',
  'navigator',
  'sessionStorage',
  'self',
  'window'
]);

/** A member or key named after a global does not read that global. */
function isPropertyName(node: ts.Identifier): boolean {
  const {parent} = node;
  if (ts.isPropertyAccessExpression(parent)) return parent.name === node;
  return ts.isPropertyAssignment(parent) && parent.name === node;
}

/** Match an ambient name used as a value or type. */
function readsAmbient(node: ts.Identifier): boolean {
  return ambient.has(node.text) && !isPropertyName(node);
}

/** Find transport, storage and page globals, which need no import to reach. */
function browserGlobals(source: string): string[] {
  const file = ts.createSourceFile('policy.ts', source, ts.ScriptTarget.Latest, true);
  const found: string[] = [];

  /** Inspect every identifier that could resolve to a global. */
  function inspect(node: ts.Node): void {
    if (ts.isIdentifier(node) && readsAmbient(node)) found.push(node.text);
    ts.forEachChild(node, inspect);
  }

  inspect(file);
  return found;
}

const policyRules = {
  'session-families': {dependencies: [{path: './recency-facts', names: ['historyTimestamp', 'RecencyFact']}]},
  'recency-facts': {},
  'session-cues': {dependencies: [{path: './source-health', names: ['sourceFor']}]},
  // Replay must update the same owner as the session cues without copying source selection.
  'board-transitions': {dependencies: [{path: './source-health', names: ['withReceipt']}]},
  'source-health': {},
  'board-navigation': {},
  'unlock-policy': {types: []},
  // Roadmap calculations name validated values, but never decode, fetch or store them.
  'ui/gist/external': {types: ['./format']},
  'ui/gist/model': {
    dependencies: [{path: './external', names: ['Item', 'resolve', 'Snapshot']}],
    types: ['../../contracts', './format']
  },
  'ui/gist/revision-rules': {types: []},
  'ui/gist/unlocks': {
    dependencies: [
      {path: './external', names: ['openRange', 'Snapshot']},
      {path: './revision-rules', names: ['binding']},
      {path: '../../unlock-policy', names: ['OpenTask', 'Outlook', 'rankUnlocks']}
    ],
    types: ['../../studio-contracts', './model']
  }
} satisfies Record<string, Rule>;
for (const [moduleName, rule] of Object.entries(policyRules)) {
  it(`keeps ${moduleName} independent of UI and transport code`, async () => {
    const source = await Bun.file(new URL(`../src/${moduleName}.ts`, import.meta.url)).text();
    expect(forbiddenImports(source, rule)).toEqual([]);
    expect(browserGlobals(source)).toEqual([]);
  });
}

for (const source of [
  "import {isNumber} from 'effect/Predicate'",
  "import {generationFor as withReceipt} from './source-health'",
  "import * as health from './source-health'",
  "export {withReceipt} from './source-health'",
  "import type {ReactNode} from 'react'",
  "import {Schema} from './contracts'",
  "const client = require('./client')",
  "export * from './client'",
  "async function read() { return import('./client'); }",
  "import {ExportSchema} from './format'",
  "import {samples} from './samples'",
  "import examples from './examples.json'",
  "import {readChoice} from './preferences'",
  "import {useState} from 'react'",
  "import {Repositories} from '../../studio-contracts'"
]) {
  it(`rejects ${source}`, () => {
    for (const rule of Object.values(policyRules)) {
      expect(forbiddenImports(source, rule)).toHaveLength(1);
    }
  });
}

it.each([
  ["fetch('/api/v1/studio/roadmap')", 'fetch'],
  ["self.fetch('/api/v1/studio/roadmap')", 'self'],
  ["globalThis.localStorage.getItem('project')", 'globalThis'],
  ["const saved = sessionStorage.getItem('project')", 'sessionStorage'],
  ["new EventSource('/events')", 'EventSource'],
  ['const title = document.title', 'document']
])('detects the browser global in %s', (source, name) => {
  expect(browserGlobals(source)).toEqual([name]);
});

it('ignores properties that share a browser global name', () => {
  expect(browserGlobals('const value = {document: item.location, fetch: item.fetch}')).toEqual([]);
});

it('groups sessions without a browser fixture', () => {
  const sessions = createDemoSnapshot().sessions.slice(0, 1);
  expect(groupSessions(sessions, new Map()).map((family) => family.context)).toEqual(sessions);
});
