// Likely mistakes in the page scripts and their tests. Prettier sets the layout.
import js from '@eslint/js';
import globals from 'globals';

const rules = {
  ...js.configs.recommended.rules,
  eqeqeq: ['error', 'always', { null: 'ignore' }],
  'no-var': 'error',
  'prefer-const': 'error',
  'no-unused-vars': ['error', { ignoreRestSiblings: true }],
  'no-implicit-globals': 'error',
  'max-lines': ['error', { max: 800 }],
  'max-lines-per-function': ['error', { max: 80, skipBlankLines: true, skipComments: true, IIFEs: false }],
};
export default [
  // the recorded pages are frozen, and downloaded folders are not ours
  { ignores: ['demo/app.js', 'demo/recovery.js', 'node_modules/', '.venv/', 'runs/', 'build/', '.nasiko/'] },
  {
    files: ['demo/**/*.js', 'web/static/**/*.js'],
    languageOptions: { sourceType: 'module', globals: globals.browser },
    rules,
  },
  {
    files: ['scripts/**/*.js'],
    languageOptions: { sourceType: 'commonjs', globals: { ...globals.node, ...globals.browser } },
    rules: { ...js.configs.recommended.rules, 'no-unused-vars': ['error', { ignoreRestSiblings: true }] },
  },
  {
    files: ['**/*.mjs'],
    languageOptions: { sourceType: 'module', globals: { ...globals.node, ...globals.browser } },
    rules: { ...rules, 'max-lines-per-function': 'off' },
  },
];
