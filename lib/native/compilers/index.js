'use strict';
/**
 * CompilerBackend registry (Dependency Inversion seam, issue #1256).
 *
 * Decouples the generation store, target manifest, and CLI builder from any
 * specific AOT compiler so compiler upgrades or alternate backends register
 * without touching builder/store/dispatch code.
 */

const { createScriptcCompiler } = require('./scriptc');

const REGISTRY = new Map([
  ['scriptc', createScriptcCompiler],
]);

function registerCompiler(name, factory) {
  if (typeof name !== 'string' || !name) {
    throw new Error('compiler name must be a non-empty string');
  }
  if (typeof factory !== 'function') {
    throw new Error(`compiler factory for '${name}' must be a function`);
  }
  REGISTRY.set(name, factory);
}

function createCompiler(compilerConfig) {
  const name = compilerConfig && compilerConfig.name;
  const factory = REGISTRY.get(name);
  if (!factory) {
    throw new Error(`unknown native compiler '${name}' (registered: ${[...REGISTRY.keys()].join(', ')})`);
  }
  return factory(compilerConfig);
}

function listCompilers() {
  return [...REGISTRY.keys()];
}

module.exports = {
  registerCompiler,
  createCompiler,
  listCompilers,
};
