import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { builtinModules } from 'node:module';
import path from 'node:path';
import { test } from 'node:test';

import ts from 'typescript';

// Remotion bundles src/index.ts with webpack, which cannot load Node built-ins
// ("Reading from "node:crypto" is not handled by plugins"). Unit tests run under
// Node and never see that failure, so walk the bundle's import graph here.
const sourceDirectory = path.join(import.meta.dirname);
const builtins = new Set(builtinModules);

function resolveRelative(fromFile: string, specifier: string) {
  const base = path.resolve(path.dirname(fromFile), specifier);
  for (const candidate of [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    path.join(base, 'index.ts'),
  ]) {
    try {
      readFileSync(candidate, 'utf8');
      return candidate;
    } catch {
      // try the next candidate
    }
  }
  throw new Error(`Cannot resolve ${specifier} from ${fromFile}`);
}

function bundleImports(entry: string) {
  const seen = new Set<string>();
  const external = new Map<string, string>();
  const queue = [entry];
  while (queue.length > 0) {
    const file = queue.pop()!;
    if (seen.has(file)) {
      continue;
    }
    seen.add(file);
    const text = readFileSync(file, 'utf8');
    const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest);
    for (const statement of source.statements) {
      const isTypeOnlyImport =
        ts.isImportDeclaration(statement) &&
        statement.importClause?.isTypeOnly === true;
      const isTypeOnlyExport =
        ts.isExportDeclaration(statement) && statement.isTypeOnly;
      if (isTypeOnlyImport || isTypeOnlyExport) {
        continue; // erased before bundling
      }
      const specifierNode =
        ts.isImportDeclaration(statement) || ts.isExportDeclaration(statement)
          ? statement.moduleSpecifier
          : undefined;
      if (!specifierNode || !ts.isStringLiteral(specifierNode)) {
        continue;
      }
      const specifier = specifierNode.text;
      if (specifier.startsWith('.')) {
        queue.push(resolveRelative(file, specifier));
      } else {
        external.set(specifier, path.relative(sourceDirectory, file));
      }
    }
  }
  return { files: seen, external };
}

test('the Remotion bundle entry reaches no Node built-in module', () => {
  const { files, external } = bundleImports(
    path.join(sourceDirectory, 'index.ts'),
  );
  assert.ok(
    files.has(path.join(sourceDirectory, 'RecordedTour.tsx')),
    'the walk must reach RecordedTour.tsx',
  );
  const nodeImports = [...external].filter(
    ([specifier]) =>
      specifier.startsWith('node:') || builtins.has(specifier.split('/')[0]!),
  );
  assert.deepEqual(
    nodeImports,
    [],
    'a module the render bundle loads imports a Node built-in',
  );
});
