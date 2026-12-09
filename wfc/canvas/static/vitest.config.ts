import { defineConfig } from 'vitest/config';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { svelteTesting } from '@testing-library/svelte/vite';

// During test runs the Svelte compiler's accessibility and unused-CSS
// warnings are noise: they say nothing about the tests and repeat on every
// run. `npm run check` (svelte-check) still reports them. Every other
// compiler warning goes through.
const isTestRun = !!process.env.VITEST;
const quietWarning = (code: string): boolean =>
  code.startsWith('a11y_') || code === 'css_unused_selector';

export default defineConfig({
  // svelteTesting() switches the svelte plugin to the browser/client
  // build under jsdom so @testing-library/svelte's `render(...)` can
  // mount Svelte 5 components (the SSR build throws
  // `mount(...) is not available on the server`).
  plugins: [
    svelte({
      hot: !isTestRun,
      onwarn: (warning, defaultHandler) => {
        if (isTestRun && quietWarning(warning.code)) return;
        defaultHandler(warning);
      },
    }),
    svelteTesting(),
  ],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./test-setup.ts'],
    include: ['src/**/*.{test,spec}.{ts,js}'],
    // A test's console output is printed only when the test fails.
    silent: 'passed-only',
    // The dev-only XState inspector announces itself on every machine
    // start; it is never news in a test run.
    onConsoleLog: (log) =>
      log.includes('Stately Inspector wired') ? false : undefined,
  },
});
