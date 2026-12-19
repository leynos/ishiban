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

/** Disallow dynamic, inline type and assignment imports in these two modules. */
function isIndirectImport(node: ts.Node): boolean {
  if (ts.isCallExpression(node)) {
    if (ts.isIdentifier(node.expression)) return node.expression.text === 'require';
    return node.expression.kind === ts.SyntaxKind.ImportKeyword;
  }
  return ts.isImportEqualsDeclaration(node) || ts.isImportTypeNode(node);
}

/** Allow the family algorithm to call recency policy and both modules to read public types. */
function allowed(node: ts.Node, specifier: ts.Expression, allowRecency: boolean): boolean {
  if (!ts.isStringLiteral(specifier)) return false;
  if (specifier.text === './recency-facts') return allowRecency;
  return specifier.text === './contracts' && importsContractTypes(node);
}

/** Return the offending syntax for a diagnostic, including the original specifier. */
function forbiddenNode(node: ts.Node, allowRecency: boolean): ts.Node | undefined {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    const specifier = node.moduleSpecifier;
    if (!specifier || allowed(node, specifier, allowRecency)) return undefined;
    return specifier;
  }
  return isIndirectImport(node) ? node : undefined;
}

/** Report imports outside the family model, including re-exports and lazy loading. */
function forbiddenImports(source: string, allowRecency: boolean): string[] {
  const file = ts.createSourceFile('policy.ts', source, ts.ScriptTarget.Latest);
  const violations: string[] = [];

  /** Inspect nested syntax so a function cannot hide an adapter import. */
  function inspect(node: ts.Node): void {
    const violation = forbiddenNode(node, allowRecency);
    if (violation) violations.push(violation.getText(file));
    ts.forEachChild(node, inspect);
  }

  inspect(file);
  return violations;
}

for (const moduleName of ['session-families', 'recency-facts']) {
  it(`keeps ${moduleName} independent of UI and transport code`, async () => {
    const source = await Bun.file(new URL(`../src/${moduleName}.ts`, import.meta.url)).text();
    expect(forbiddenImports(source, moduleName === 'session-families')).toEqual([]);
  });
}

for (const source of [
  "import type {ReactNode} from 'react'",
  "import {Schema} from './contracts'",
  "const client = require('./client')",
  "export * from './client'",
  "async function read() { return import('./client'); }"
]) {
  it(`rejects ${source}`, () => {
    expect(forbiddenImports(source, true)).toHaveLength(1);
  });
}

it('groups sessions without a browser fixture', () => {
  const sessions = createDemoSnapshot().sessions.slice(0, 1);
  expect(groupSessions(sessions, new Map()).map((family) => family.context)).toEqual(sessions);
});
