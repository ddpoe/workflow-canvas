/**
 * The Envs dialog's CLI line is a command `wfc register-env` takes.
 *
 * The server's plan carries no command line, so the dialog builds it
 * (`envBuildCommand`). This test holds that builder to the CLI's parser pin
 * (`tests/fixtures/cli_parser_surface.json`, regenerated whenever a flag
 * changes): every flag the line can carry is one register-env lists, a
 * backend it names is one of the flag's choices, and no more positionals
 * than the parser takes. A renamed or removed flag fails here, not in a
 * user's terminal.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { envBuildCommand } from '../envBuildForm';
import type { EnvBuildRequest } from '../api';

type PinnedArg = { dest: string; option_strings: string[]; choices: string[] | null };

const here = dirname(fileURLToPath(import.meta.url));
const pin: Record<string, PinnedArg[]> = JSON.parse(
  readFileSync(resolve(here, '../../../../../../../tests/fixtures/cli_parser_surface.json'), 'utf-8'),
);
const registerEnv = pin['wfc register-env'];

/** Every field the dialog can set, each set, so every flag the builder writes shows. */
function everyField(backend: string): EnvBuildRequest {
  return {
    name: 'analysis', spec: 'uv:tools/aligner', from_path: 'envs/explicit.txt', backend,
    image: 'docker://ghcr.io/lab/aligner:1.0', groups: ['plots'], extras: ['cuda'],
    base_image: 'ubuntu:24.04', interpreter_path: '/opt/conda/bin/python', python_path: '/usr/bin/python3',
    force: true, no_push: true,
  } as EnvBuildRequest;
}

describe('envBuildCommand against the CLI parser pin', () => {
  it('writes only flags `wfc register-env` takes, and no more positionals than it takes', () => {
    expect(registerEnv).toBeDefined();
    const known = new Set(registerEnv.flatMap(a => a.option_strings));
    const positionals = registerEnv.filter(a => a.option_strings.length === 0).length;

    const words = envBuildCommand(everyField('byo')).replace(/^wfc register-env /, '').split(' ');
    const flags = words.filter(w => w.startsWith('--'));
    // --from --backend --image --group --extra --base-image --interpreter --python --force --no-push
    expect(flags).toHaveLength(10);
    expect(flags.filter(f => !known.has(f))).toEqual([]);
    const firstFlag = words.findIndex(w => w.startsWith('--'));
    expect(firstFlag).toBeLessThanOrEqual(positionals);
  });

  it('names only backends the --backend flag offers', () => {
    const choices = registerEnv.find(a => a.option_strings.includes('--backend'))?.choices ?? [];
    for (const backend of ['byo', 'conda', 'pixi']) {
      const words = envBuildCommand(everyField(backend)).split(' ');
      expect(choices).toContain(words[words.indexOf('--backend') + 1]);
    }
  });
});
