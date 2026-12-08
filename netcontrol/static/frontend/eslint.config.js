import js from '@eslint/js';
import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';
import reactRefresh from 'eslint-plugin-react-refresh';
import tseslint from 'typescript-eslint';

export default tseslint.config(
  { ignores: ['dist', 'node_modules'] },
  {
    files: ['src/**/*.{ts,tsx}'],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: 'module',
      globals: globals.browser,
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      'react-refresh/only-export-components': [
        'warn',
        { allowConstantExport: true },
      ],
      // Match the codebase: named exports, no `_`-prefixed unused for now,
      // some `as Error` casts at error-rendering boundaries.
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_' },
      ],
      // Repo rules (CLAUDE.md / AGENTS.md "Security Rules",
      // agent-index/conventions.md) enforced here so a break fails `npm run lint`.
      'no-restricted-syntax': [
        'error',
        {
          selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']",
          message:
            'Security rule: no dangerouslySetInnerHTML with user or API data (AGENTS.md "Security Rules"). ' +
            'Render text through React; only server-sanitized HTML may use it, with a disable comment saying why.',
        },
      ],
      'no-console': 'error',
      // Requests go through src/api (apiRequest adds CSRF, session expiry and
      // error parsing); pages and components call an api/ function instead.
      'no-restricted-globals': [
        'error',
        {
          name: 'fetch',
          message: 'Call the server through src/api (apiRequest in src/api/client.ts), not raw fetch().',
        },
      ],
    },
  },
  {
    // The api layer owns fetch; tests stub fetch and may log.
    files: ['src/api/**/*.{ts,tsx}', 'src/**/*.test.{ts,tsx}'],
    rules: {
      'no-restricted-globals': 'off',
    },
  },
  {
    files: ['src/**/*.test.{ts,tsx}'],
    rules: {
      'no-console': 'off',
    },
  },
);
