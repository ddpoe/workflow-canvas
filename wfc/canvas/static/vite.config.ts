import { createLogger, defineConfig, type Logger } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import basicSsl from '@vitejs/plugin-basic-ssl';

// Fallback matches the canvas server's default port. `dev.py --with-vite`
// exports WFC_CANVAS_API_URL so the proxy follows whatever --port the
// backend was launched with.
const apiTarget = process.env.WFC_CANVAS_API_URL ?? 'http://localhost:8500';

/**
 * A logger that drops the proxy's "connection refused" errors.
 *
 * Playwright runs this dev server with no backend behind the proxy: the
 * tests answer the API in the page, but a few background calls still reach
 * the proxy, and Vite logs each refused one with its stack.  Vite adds its
 * own logging listener after the proxy's `configure` hook, so the log line
 * can only be dropped here.  The request is still answered as before (a
 * 500), and every other error, a failed compile or another proxy error,
 * logs as usual.
 */
function quietRefusedProxyLogger(): Logger {
  const logger = createLogger();
  const logError = logger.error;
  logger.error = (msg, options) => {
    const code = (options?.error as { code?: string } | null | undefined)?.code;
    if (msg.includes('http proxy error') && code === 'ECONNREFUSED') return;
    logError(msg, options);
  };
  return logger;
}

export default defineConfig({
  plugins: [svelte(), basicSsl()],
  // Set only by playwright.config.ts's webServer; `npm run dev` keeps
  // Vite's own logger.
  customLogger: process.env.WFC_E2E_DEV_SERVER === '1' ? quietRefusedProxyLogger() : undefined,
  server: {
    https: {},
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
});
