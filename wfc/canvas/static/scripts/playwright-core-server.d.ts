/**
 * The part of Playwright's server entry the recording scripts use. The
 * package ships `lib/server` without types.
 */
declare module 'playwright-core/lib/server' {
  /** Playwright's own record of the executables it installs. */
  export const registry: {
    findExecutable(name: string): { executablePath(): string | undefined } | undefined;
  };
}
