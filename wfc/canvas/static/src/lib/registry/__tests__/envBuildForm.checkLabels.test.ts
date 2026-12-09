/**
 * Every check the env-build plan can send has a label in the Envs dialog.
 *
 * The server names its checks (`wfc/environments/register_env.py`'s
 * `plan_register_env`, each one a `PlanCheck("<name>", ...)` or a
 * `refused("<name>", ...)`); the dialog words each name (`CHECK_LABEL`) so it
 * shows labels, never ids. This test reads the names from the server's own
 * source, so a check added there with no label fails here.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { CHECK_LABEL } from '../envBuildForm';

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(
  resolve(here, '../../../../../../../wfc/environments/register_env.py'), 'utf-8',
);

/** The check names `plan_register_env` can put in a plan. */
function serverCheckNames(): string[] {
  const start = source.indexOf('def plan_register_env(');
  const end = source.indexOf('\ndef ', start + 1);
  const body = source.slice(start, end < 0 ? undefined : end);
  const names = [...body.matchAll(/(?:PlanCheck|refused)\(\s*"([^"]+)"/g)].map(m => m[1]);
  return [...new Set(names)];
}

describe('the plan check labels', () => {
  it('label every check the server can send', () => {
    const names = serverCheckNames();
    // name, arguments, existing env, registry name, running build, docker: the read found them.
    expect(names.length).toBeGreaterThanOrEqual(6);
    expect(names.filter(n => !CHECK_LABEL[n])).toEqual([]);
  });
});
