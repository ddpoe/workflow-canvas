/**
 * The env dialog's form, and what it sends: `wfc register-env`'s arguments.
 *
 * Each source the command takes is its own choice: capture a conda or pixi
 * env (`conda:<env>`, `pixi:<project>:<env>`), a uv project
 * (`uv:<folder>` with its groups and extras), `--from` a lock file or list
 * with its backend, or bring your own image (`--backend byo --image`). The
 * form holds every choice's fields so switching back keeps what was typed;
 * only the chosen source's fields are sent. Nothing here checks the
 * arguments: the server's plan does, and the dialog shows what it says.
 */
import type { EnvBuild, EnvBuildRequest } from './api.js';

/** Where the env comes from. */
export type EnvSource = 'capture' | 'uv' | 'from' | 'byo';

/** The source choices, in the order the dialog offers them. */
export const ENV_SOURCES: { id: EnvSource; label: string; hint: string }[] = [
  { id: 'capture', label: 'Capture a conda or pixi env',
    hint: 'Capture an env that exists on this machine.' },
  { id: 'uv', label: 'uv project',
    hint: 'Build from a uv project folder, with the groups and extras you name.' },
  { id: 'from', label: 'From a lock file or list',
    hint: 'Build from a pixi.lock, a conda explicit list, or a uv.lock.' },
  { id: 'byo', label: 'Your own image',
    hint: 'Use a Docker image you built yourself.' },
];

/** Everything the dialog's form holds. */
export interface EnvForm {
  name: string;
  source: EnvSource;
  /** Capture: which tool's env. */
  captureKind: 'conda' | 'pixi';
  /** Capture: the conda env's name, or the pixi `<project>:<env>` (or `<name>`). */
  captureEnv: string;
  /** uv project: its folder. */
  uvFolder: string;
  /** uv project: dependency groups and extras, separated by commas or spaces. */
  groups: string;
  extras: string;
  /** `--from`: the file, and the backend that reads it. */
  fromPath: string;
  fromBackend: 'pixi' | 'conda' | 'uv';
  /** Your own image: its reference. */
  image: string;
  /** Advanced: `--base-image`, `--interpreter`, `--python`. */
  baseImage: string;
  interpreter: string;
  python: string;
  /** Replace an env of this name (`--force`). */
  replace: boolean;
  /** Keep the image on this machine (`--no-push`). */
  keepLocal: boolean;
}

/**
 * A blank form.
 *
 * Returns:
 *     The form the dialog opens with: capture a conda env, nothing typed.
 */
export function emptyEnvForm(): EnvForm {
  return {
    name: '', source: 'capture', captureKind: 'conda', captureEnv: '', uvFolder: '',
    groups: '', extras: '', fromPath: '', fromBackend: 'pixi', image: '',
    baseImage: '', interpreter: '', python: '', replace: false, keepLocal: false,
  };
}

/** A typed value, or null when nothing (or only spaces) was typed. */
function given(value: string): string | null {
  const v = value.trim();
  return v === '' ? null : v;
}

/** A list typed with commas or spaces between its items. */
function listOf(value: string): string[] {
  return value.split(/[\s,]+/).filter(Boolean);
}

/**
 * The request the form describes: the chosen source's arguments, the
 * Advanced ones typed, Replace and keep on this machine.
 *
 * Args:
 *     form: The dialog's form.
 *
 * Returns:
 *     The body the plan and build routes take.
 */
export function envBuildRequest(form: EnvForm): EnvBuildRequest {
  const req: EnvBuildRequest = {
    name: form.name.trim(), spec: null, backend: null, from_path: null, image: null,
    base_image: given(form.baseImage), force: form.replace,
    interpreter_path: given(form.interpreter), python_path: given(form.python),
    groups: [], extras: [], no_push: form.keepLocal,
  };
  if (form.source === 'capture') {
    req.spec = `${form.captureKind}:${form.captureEnv.trim()}`;
  } else if (form.source === 'uv') {
    req.spec = `uv:${form.uvFolder.trim()}`;
    req.groups = listOf(form.groups);
    req.extras = listOf(form.extras);
  } else if (form.source === 'from') {
    req.from_path = given(form.fromPath);
    req.backend = form.fromBackend;
  } else {
    req.backend = 'byo';
    req.image = given(form.image);
  }
  return req;
}

/** A shell word, quoted when it holds a space. */
function word(value: string): string {
  return /\s/.test(value) ? `"${value}"` : value;
}

/**
 * The `wfc register-env` command the request stands for, for the dialog's
 * CLI line.
 *
 * Args:
 *     req: The request.
 *
 * Returns:
 *     The command, with a placeholder for a name not typed yet.
 */
export function envBuildCommand(req: EnvBuildRequest): string {
  const parts = ['wfc register-env', req.name ? word(req.name) : '<name>'];
  if (req.spec) parts.push(word(req.spec));
  if (req.from_path) parts.push('--from', word(req.from_path));
  if (req.backend) parts.push('--backend', req.backend);
  if (req.image) parts.push('--image', word(req.image));
  for (const g of req.groups ?? []) parts.push('--group', g);
  for (const e of req.extras ?? []) parts.push('--extra', e);
  if (req.base_image) parts.push('--base-image', word(req.base_image));
  if (req.interpreter_path) parts.push('--interpreter', word(req.interpreter_path));
  if (req.python_path) parts.push('--python', word(req.python_path));
  if (req.force) parts.push('--force');
  if (req.no_push) parts.push('--no-push');
  return parts.join(' ');
}

/** How a build's state reads: its glyph, its words, and its tone. */
export type BuildStateView = { glyph: string; label: string; tone: 'active' | 'ok' | 'failed' | 'cancelled' };

/**
 * How the dialog shows a build's state.
 *
 * Args:
 *     build: The build as the server reports it.
 *
 * Returns:
 *     The glyph, the words and the status tone: running (with its current
 *     step), registered, failed, cancelled or interrupted.
 */
export function buildStateView(build: EnvBuild): BuildStateView {
  switch (build.state) {
    case 'done': return { glyph: '✓', label: 'Registered', tone: 'ok' };
    case 'failed': return { glyph: '✗', label: 'Failed', tone: 'failed' };
    case 'cancelled': return { glyph: '■', label: 'Cancelled: nothing recorded', tone: 'cancelled' };
    case 'interrupted': return { glyph: '■', label: 'Interrupted: nothing recorded', tone: 'cancelled' };
    default:
      return { glyph: '⟳', label: build.step ? `Building · ${build.step}` : 'Building…', tone: 'active' };
  }
}

/**
 * What each of the plan's checks is, in words, by the name the server gives
 * it (`plan_register_env`'s checks): the dialog shows labels, never ids.
 */
export const CHECK_LABEL: Record<string, string> = {
  'name': 'The env name',
  'arguments': 'The source and its options',
  'existing env': 'No env of this name, or Replace is on',
  'registry name': 'The image name is one the registry accepts',
  'running build': 'No build of this name is running',
  'docker': 'Docker is ready',
};

/** Whether a build is still going. */
export function buildIsLive(build: EnvBuild): boolean {
  return build.state === 'running' || build.state === 'starting';
}

/**
 * A server message as the dialog shows it: the CLI's `ERROR: ` prefix,
 * which the routes keep so the command and the canvas say the same thing,
 * is left off.
 *
 * Args:
 *     message: The message.
 *
 * Returns:
 *     The message without its leading `ERROR: `.
 */
export function shownMessage(message: string): string {
  return message.replace(/^ERROR:\s*/, '');
}
