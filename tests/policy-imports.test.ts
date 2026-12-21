/** @file Guard direct family policy dependencies without rendering a board. */
import {expect, it} from 'bun:test';
import ts from 'typescript';
import {createDemoSnapshot} from '../src/demo';
import {groupSessions} from '../src/session-families';

/** Identify explicit imports of public types, which Bun erases before execution. */
function importsContractTypes(node: ts.Node): boolean {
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

/** Permit only the named policy dependency alongside erased contract types. */
function allowed(node: ts.Node, specifier: ts.Expression, dependency: Dependency | undefined): boolean {
  if (!ts.isStringLiteral(specifier)) return false;
  if (specifier.text === './contracts') return importsContractTypes(node);
  if (specifier.text !== dependency?.path) return false;
  if (ts.isExportDeclaration(node)) return recencyExport(node, dependency.path);
  return namedImports(node, dependency.names);
}

/** Return the offending syntax for a diagnostic, including the original specifier. */
function forbiddenNode(node: ts.Node, dependency: Dependency | undefined): ts.Node | undefined {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    const specifier = node.moduleSpecifier;
    if (!specifier || allowed(node, specifier, dependency)) return undefined;
    return specifier;
  }
  return isIndirectImport(node) ? node : undefined;
}

/** Report imports outside the pure policy modules, including re-exports and lazy loading. */
function forbiddenImports(source: string, dependency: Dependency | undefined): string[] {
  const file = ts.createSourceFile('policy.ts', source, ts.ScriptTarget.Latest);
  const violations: string[] = [];

  /** Inspect nested syntax so a function cannot hide an adapter import. */
  function inspect(node: ts.Node): void {
    const violation = forbiddenNode(node, dependency);
    if (violation) violations.push(violation.getText(file));
    ts.forEachChild(node, inspect);
  }

  inspect(file);
  return violations;
}

const policyDependencies = {
  'session-families': {path: './recency-facts', names: ['historyTimestamp', 'RecencyFact']},
  'recency-facts': undefined,
  'session-cues': {path: './source-health', names: ['sourceFor']},
  // Replay must update the same owner as the session cues without copying source selection.
  'board-transitions': {path: './source-health', names: ['withReceipt']},
  'source-health': undefined,
  'board-navigation': undefined
};
for (const [moduleName, dependency] of Object.entries(policyDependencies)) {
  it(`keeps ${moduleName} independent of UI and transport code`, async () => {
    const source = await Bun.file(new URL(`../src/${moduleName}.ts`, import.meta.url)).text();
    expect(forbiddenImports(source, dependency)).toEqual([]);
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
  "async function read() { return import('./client'); }"
]) {
  it(`rejects ${source}`, () => {
    for (const dependency of Object.values(policyDependencies)) {
      expect(forbiddenImports(source, dependency)).toHaveLength(1);
    }
  });
}

it('groups sessions without a browser fixture', () => {
  const sessions = createDemoSnapshot().sessions.slice(0, 1);
  expect(groupSessions(sessions, new Map()).map((family) => family.context)).toEqual(sessions);
});
