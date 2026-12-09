/**
 * Network calls for the Registry tab.
 *
 * The three list endpoints behind the modules / methods / samples sub-tabs, a
 * method's detail payload and its version export, the registration POST
 * behind the register modal's check and its confirmation, the filesystem
 * browse its method form picks a directory from, the env sub-tab's list and
 * package lookups, the env dialog's builds (plan, start, read, cancel and the
 * log stream), the Colour picker's check and save, and the Drafts
 * group's routes (list, add, Update, check, detail, Remove, the draft run,
 * its zip and Delete outputs).
 *
 * Each component calls these from the place it made the call itself. The URLs,
 * the response checks and the error strings are the components', moved
 * verbatim: where a component threw, the function throws the same `Error`;
 * where a component formatted a message inline without throwing, the function
 * returns that message on a result object so the rendered text is unchanged.
 */
import { rememberModuleColors } from '../shared/moduleColor.svelte.js';
import type { components } from '../types/api.js';
import { isRefusal } from '../shared/refusal.js';
import { failureMessage, readResponse, routeError } from '../shared/fetchJson.js';

// ---------- Response types ----------

/** One source file of a method, as the detail endpoint returns it. */
export type FileEntry = { name: string; language: string; content: string };

/** One input or output slot of a method's contract. */
export type SlotSpec = {
  type?: string;
  required?: boolean;
  multiple?: boolean;
  description?: string;
};

/** A method's declared contract. */
export type Contract = {
  input_slots: Record<string, SlotSpec>;
  output_slots: Record<string, SlotSpec>;
  params_schema: Record<string, any>;
  executor: string;
};

/**
 * One version of a method, as the methods list and the detail endpoint name
 * it. `identity` is the version's content identity, the string a pin holds
 * and the routes take; `label` is its display number. `commit` is the
 * registration commit, `null` for a version this database did not register
 * (it arrived by a pull or a fresh clone); `envFingerprint`, `image` and
 * `codeTree` are what the version records; `runCount` the runs that used it.
 */
export type DetailVersion = {
  label: number;
  identity: string;
  registered_at: string | null;
  env: string;
  newest: boolean;
  runCount: number;
  commit: string | null;
  envFingerprint: string;
  image: string;
  codeTree: string;
};

/**
 * The body of `/api/registry/methods/:module/:method/detail`: one version's
 * files, contract and env, and that version.
 */
export type MethodDetail = {
  files: FileEntry[];
  contract: Contract;
  env?: string;
  version?: DetailVersion;
};

/** One contract row of a module, as the modules list returns it. */
export type ContractRow = {
  type: string;
  name: string;
  value_type: string | null;
  required: boolean;
};

/**
 * One row of the modules sub-tab. `color` is the module's stored colour,
 * `#rrggbb`, as the server sends it; views read it through `moduleColor`.
 */
export type ModuleRow = {
  name: string;
  description: string;
  contracts: ContractRow[];
  methods: number;
  source: string;
  color?: string | null;
};

/**
 * The server's answer on whether a colour can be a module colour
 * (`ColorCheckResult`). A refused colour carries `message`, the plain-words
 * reason to show as given, and `suggested` with its CSS name
 * `suggestedName` (separate lowercase words), the nearest shade that passes.
 */
export type ColorCheck = {
  ok: boolean;
  color: string;
  failedTest?: string | null;
  reserved?: string | null;
  message?: string | null;
  suggested?: string | null;
  suggestedName?: string | null;
};

/** A colour check: the server's answer, or the error a 400 or a failure became. */
export type ColorCheckOutcome =
  | { ok: true; check: ColorCheck }
  | { ok: false; error: string };

/**
 * A module colour change: saved (the module as the server now lists it),
 * refused by the colour check, or failed for another reason.
 */
export type ModuleColorSave =
  | { ok: true; module: ModuleRow }
  | { ok: false; refusal: ColorCheck }
  | { ok: false; error: string };

/** One version of a method in the methods list. */
export type MethodVersionRow = DetailVersion;

/**
 * One row of the methods sub-tab. `source` is the registered copy's
 * `method.yaml`, project-relative, or `null` when the method's record does
 * not lead to a registered copy. `versions` lists every version in label
 * order (the newest last); `env` is the newest version's.
 */
export type MethodRow = {
  name: string;
  module: string;
  env: string;
  runCount: number;
  source: string | null;
  versions?: MethodVersionRow[];
};

/** One row of the samples sub-tab. */
export type SampleRow = {
  name: string;
  source: string;
  size: number | null;
  hash: string | null;
  pushed: boolean;
  runCount: number;
  registered_at: string | null;
  file_type: string;
};

/** What the register modal can register. One endpoint per kind. */
export type RegisterKind = 'module' | 'method' | 'sample';

/** One entry of a `/api/fs/browse` listing. */
export type FsEntry = { name: string; kind: 'dir' | 'file'; size?: number };

/** Where an env's current image is: the Registry chip's states. */
export type RegistryState = 'pushed' | 'not_pushed' | 'none' | 'cannot_push' | 'missing' | 'unknown';

/**
 * Where an env's images are, read from the captures folders and the local
 * Docker daemon (never the registry).
 */
export type EnvRegistry = {
  state: RegistryState;
  /** The project's registry base, or null when none is set. */
  base: string | null;
  /** Older images method versions record that are not pushed. */
  older_not_pushed: number;
  /** Method versions whose older image is neither here nor in the registry. */
  older_missing: number;
  /** The command that recreates the env's image. */
  recreate: string;
  /** A byo image pulled from its own registry: that ref; otherwise null. */
  own_registry: string | null;
  /** For `cannot_push`: why the env's name cannot be pushed, and the fixes; otherwise null. */
  reason: string | null;
};

/** One row of the envs sub-tab. */
export type EnvRow = {
  spec: string;
  methods: string[];
  backend: string | null;
  has_packages: boolean;
  /** Null for an env with no record. */
  registry: EnvRegistry | null;
  last_run_at: string | null;
  run_count: number;
};

/** Where a captured package came from. */
export type PackageSource = 'conda' | 'pixi' | 'pip' | 'uv';

/** One captured package of an env. */
export type Package = { name: string; version: string; source: PackageSource };

/** The body of `/api/registry/envs/:spec/packages`. */
export type PackagesResponse = {
  spec: string;
  backend: string | null;
  captured: boolean;
  packages: Package[];
};

/**
 * A method detail lookup: the payload, or the message the row renders in its
 * place. The caller writes the message into its per-row error map, so it is
 * returned rather than thrown.
 */
export type MethodDetailResult =
  | { ok: true; detail: MethodDetail }
  | { ok: false; error: string };

/**
 * A filesystem listing: the resolved path and its entries, or the message the
 * browse modal renders in their place.
 */
export type BrowseResult =
  | { ok: true; path: string; entries: FsEntry[] }
  | { ok: false; error: string };

/**
 * A registration POST. The endpoint answers with a body on success *and* on
 * failure — `detail` and `preChecks` on a rejection, `ok` and `preChecks` on
 * acceptance — so the status travels beside the parsed body instead of the
 * body standing in for it.
 */
export type RegisterResult = { ok: boolean; status: number; body: any };

/**
 * What an accepted method registration adds to its body: the source files the
 * registered copy left out, the advice naming them (`''` when none were left
 * out), and the message of the outcome it applied.
 */
export type MethodRegistered = { notCopied: string[]; advice: string; message?: string };

/** One slot or param a registration adds, removes or changes. */
export type PlanEntry = {
  name: string;
  /** Slots only. */
  kind?: 'input' | 'output';
  change: 'added' | 'removed' | 'changed';
  /** The whole declaration before (null when added) and after (null when removed). */
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
};

/**
 * What registering changes against the newest version, as Registration
 * states it. A new method has every slot and param added. `code` is null
 * when the newest version's files are no longer in git; `slots`, `params`
 * and `run` are then empty because nothing was compared. `run` holds each
 * other top-level key that changed (`script`, `executor`, `gpus`) as
 * `[before, after]`.
 */
export type PlanChanges = {
  code: { changed: string[]; added: string[]; removed: string[] } | null;
  slots: PlanEntry[];
  params: PlanEntry[];
  run: Record<string, [unknown, unknown]>;
  env: { before: string | null; after: string; rebuilt: boolean };
};

/** What a version holds: its main script, its helpers and the files left out. */
export type PlanHolds = { script: string; helpers: string[]; ignored: string[] };

/**
 * What a method registration's check plans, before anything is written: a
 * new method (registers v1), a new version (adds vN, naming what changed), or
 * the same content as the newest version (adds nothing). `message` is the
 * text `wfc register-method` prints for the same registration, rendered from
 * `changes`. `label` is the version it adds (or the newest it matches) and
 * `newestLabel` the newest before registering. `token` names what the plan
 * would write; the confirming POST sends it back as `plan_token`, and the
 * server refuses (409) when a fresh plan differs.
 */
export type RegistrationPlan = {
  outcome: 'new' | 'changed' | 'same';
  message: string;
  label: number;
  newestLabel: number | null;
  changes: PlanChanges;
  holds: PlanHolds;
  token: string;
};

// ---------- Lists ----------

/**
 * Fetch the rows of the modules sub-tab.
 *
 * The response is not status-checked: a non-2xx body has no `modules` key and
 * lands on the empty list, and a wire failure rejects into the caller's catch.
 *
 * Returns:
 *     The module rows, empty when the body carries none.
 */
export async function fetchRegistryModules(): Promise<ModuleRow[]> {
  const body = await fetch('/api/registry/modules').then(r => r.json());
  const rows: ModuleRow[] = body.modules ?? [];
  rememberModuleColors(rows);
  return rows;
}

/**
 * Fetch the rows of the methods sub-tab.
 *
 * Returns:
 *     The method rows, empty when the body carries none.
 */
export async function fetchRegistryMethods(): Promise<MethodRow[]> {
  const body = await fetch('/api/registry/methods').then(r => r.json());
  return body.methods ?? [];
}

/**
 * Fetch the rows of the samples sub-tab.
 *
 * Returns:
 *     The sample rows, empty when the body carries none.
 */
export async function fetchRegistrySamples(): Promise<SampleRow[]> {
  const body = await fetch('/api/registry/samples').then(r => r.json());
  return body.samples ?? [];
}

// ---------- Module colours ----------

/** A failed response's message (`shared/fetchJson.ts`): the refusal's, or `HTTP <status>: <text>`. */
async function errorDetail(resp: Response): Promise<string> {
  return (await routeError(resp)).message;
}

/**
 * Ask the server whether a colour can be a module colour. Nothing is
 * written; the canvas runs none of the tests itself.
 *
 * Args:
 *     color: The colour as typed, e.g. ``#E06C75``.
 *
 * Returns:
 *     The check, or the reason the server gave for a value that is not a
 *     colour (its 400 refusal's message).
 */
export async function checkModuleColor(color: string): Promise<ColorCheckOutcome> {
  const resp = await fetch('/api/registry/modules/color-check', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ color }),
  });
  if (!resp.ok) return { ok: false, error: await errorDetail(resp) };
  return { ok: true, check: await resp.json() };
}

/**
 * Store a module's colour for everyone who opens the project, or reset it
 * to its default. A saved colour is remembered at once, so every view that
 * calls `moduleColor` shows it without a reload.
 *
 * Args:
 *     name: The module's name.
 *     color: The new ``#rrggbb`` colour, or null for the module's default.
 *
 * Returns:
 *     The module as the server now lists it; the check's result when the
 *     server refused the colour (a 400 refusal carrying the `check`); or the
 *     error text of any other failure.
 */
export async function setModuleColor(name: string, color: string | null): Promise<ModuleColorSave> {
  const resp = await fetch(`/api/registry/modules/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ color }),
  });
  if (resp.ok) {
    const module: ModuleRow = await resp.json();
    rememberModuleColors([module]);
    return { ok: true, module };
  }
  const { text, body } = await readResponse(resp);
  const check = (body as { check?: unknown } | null)?.check;
  if (resp.status === 400 && check && typeof check === 'object') {
    return { ok: false, refusal: check as ColorCheck };
  }
  return { ok: false, error: failureMessage(resp.status, text, body) };
}

// ---------- Method detail and export ----------

/**
 * Fetch one version of a method's files, contract and env, for an expanded
 * method row.
 *
 * Args:
 *     mod: The owning module's name.
 *     meth: The method's name.
 *     version: The version's content identity; omitted, the newest version.
 *
 * Returns:
 *     The detail payload, or the failure's message the row renders
 *     instead (`errorDetail`).
 */
export async function fetchMethodDetail(
  mod: string,
  meth: string,
  version?: string
): Promise<MethodDetailResult> {
  const query = version ? `?version=${encodeURIComponent(version)}` : '';
  const resp = await fetch(
    `/api/registry/methods/${encodeURIComponent(mod)}/${encodeURIComponent(meth)}/detail${query}`
  );
  if (!resp.ok) return { ok: false, error: await errorDetail(resp) };
  return { ok: true, detail: await resp.json() };
}

/**
 * The URL that downloads one version of a method as `<method>_v<N>.zip`:
 * every file of its registered copy, to unzip, edit and register again.
 *
 * Args:
 *     mod: The owning module's name.
 *     meth: The method's name.
 *     version: The version's content identity.
 *
 * Returns:
 *     The export route's URL for that version.
 */
export function methodExportUrl(mod: string, meth: string, version: string): string {
  return `/api/registry/methods/${encodeURIComponent(mod)}/${encodeURIComponent(meth)}`
    + `/export?version=${encodeURIComponent(version)}`;
}

// ---------- Registration ----------

/** The endpoint that registers one kind of record. */
function endpointFor(k: RegisterKind): string {
  if (k === 'module') return '/api/registry/modules';
  if (k === 'method') return '/api/registry/methods';
  return '/api/registry/samples';
}

/**
 * Register a record, or dry-run the registration.
 *
 * A dry run posts the same body to the same endpoint with `?dryRun=true`; the
 * server answers with the pre-checks and writes nothing. A method's dry run
 * also carries the registration's `plan` (a `RegistrationPlan`); the method
 * POST without it sends the plan's `token` as `plan_token`, applies that plan
 * and returns its `message`, or answers 409 when the plan changed since.
 *
 * Args:
 *     kind: Which endpoint to post to.
 *     body: The form's payload for that kind.
 *     dryRun: Whether to ask for pre-checks only.
 *
 * Returns:
 *     Whether the endpoint accepted, its status, and the parsed body — which
 *     is `{}` when the response carries no JSON.
 */
export async function registerRecord(
  kind: RegisterKind,
  body: any,
  dryRun: boolean
): Promise<RegisterResult> {
  const url = endpointFor(kind) + (dryRun ? '?dryRun=true' : '');
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return { ok: resp.ok, status: resp.status, body: await resp.json().catch(() => ({})) };
}

/**
 * List one directory of the server's filesystem, for the method form's
 * directory picker.
 *
 * Args:
 *     path: The directory to list, relative to the server's browse root. The
 *         empty string lists that root.
 *
 * Returns:
 *     The resolved path and its entries, or the failure's message the
 *     browse modal renders instead (`errorDetail`).
 */
export async function browseFilesystem(path: string): Promise<BrowseResult> {
  const resp = await fetch(`/api/fs/browse?path=${encodeURIComponent(path)}`);
  if (!resp.ok) return { ok: false, error: await errorDetail(resp) };
  const body = await resp.json();
  return { ok: true, path: body.path, entries: body.entries };
}

// ---------- Envs ----------

/**
 * Fetch the rows of the envs sub-tab.
 *
 * Returns:
 *     The env rows, empty when the body carries none.
 *
 * Raises:
 *     RouteError: On a non-2xx response (`shared/fetchJson.ts`).
 */
export async function fetchEnvs(): Promise<EnvRow[]> {
  const resp = await fetch('/api/registry/envs');
  if (!resp.ok) throw await routeError(resp);
  const body = await resp.json();
  return body.envs ?? [];
}

/**
 * Fetch the packages captured for one env spec.
 *
 * Args:
 *     spec: The env spec whose packages to list.
 *
 * Returns:
 *     The package payload for that spec.
 *
 * Raises:
 *     RouteError: On a non-2xx response (`shared/fetchJson.ts`), e.g. the
 *         409 refusal for a captures folder changed outside wfc (a package
 *         list that no longer matches the env's record, or an unreadable
 *         image.json), whose message names the remedy: register the env
 *         again under a new name.
 */
export async function fetchEnvPackages(spec: string): Promise<PackagesResponse> {
  const resp = await fetch(`/api/registry/envs/${encodeURIComponent(spec)}/packages`);
  if (!resp.ok) throw await routeError(resp);
  return resp.json();
}

// ---------- Env builds ----------

/** What to register: `wfc register-env`'s arguments, by their CLI names. */
export type EnvBuildRequest = components['schemas']['EnvBuildRequestBody'];
/** An env build as the routes report it (its state, step, log path, dependants). */
export type EnvBuild = components['schemas']['EnvBuildOut'];
/** A build's plan: its checks, and the token the build carries. */
export type EnvBuildPlan = components['schemas']['EnvBuildPlanOut'];

/**
 * Why an env-build route refused: the refusal's `kind` and `message`, and for
 * `build_running` the build of the name that runs. A failure that is not a
 * refusal (a wire error, a body that is not one) has the kind `http`.
 */
export type EnvBuildRefusal = {
  status: number;
  kind: string;
  message: string;
  running?: EnvBuild | null;
};

/** An env-build call's answer, or its refusal. */
export type EnvBuildResult<T> = { ok: true; value: T } | { ok: false; refusal: EnvBuildRefusal };

/** A response as an `EnvBuildResult`: its body, or the refusal it carries. */
async function envBuildResult<T>(resp: Response): Promise<EnvBuildResult<T>> {
  const { text, body } = await readResponse(resp);
  if (resp.ok) return { ok: true, value: body as T };
  if (isRefusal(body)) {
    const running = (body as { running?: EnvBuild | null }).running ?? null;
    return { ok: false, refusal: { status: resp.status, kind: body.kind, message: body.message, running } };
  }
  return { ok: false, refusal: { status: resp.status, kind: 'http', message: failureMessage(resp.status, text, body) } };
}

/** A wire failure (the server did not answer) as a refusal. */
function wireRefusal(err: unknown): { ok: false; refusal: EnvBuildRefusal } {
  return { ok: false, refusal: { status: 0, kind: 'http', message: err instanceof Error ? err.message : String(err) } };
}

/** POST a JSON body to an env-build route. */
async function postEnvBuild<T>(url: string, body?: unknown): Promise<EnvBuildResult<T>> {
  try {
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return await envBuildResult<T>(resp);
  } catch (err) {
    return wireRefusal(err);
  }
}

/**
 * Plan an env build: Environments' checks (the name, the arguments, an
 * existing env, the registry name, a running build of the name, Docker;
 * `envBuildForm.ts`'s `CHECK_LABEL` words each one) and the token the
 * build carries. Nothing is written. A failing check is in the plan
 * (`ok: false`, its `message`), not refused.
 *
 * Args:
 *     request: What to register.
 *
 * Returns:
 *     The plan, or the refusal of a request the route could not read.
 */
export function planEnvBuild(request: EnvBuildRequest): Promise<EnvBuildResult<EnvBuildPlan>> {
  return postEnvBuild<EnvBuildPlan>('/api/registry/envs/plan', request);
}

/**
 * Start an env build with its plan's token. The server answers once the
 * build is claimed; it runs on the server whether or not the dialog stays
 * open.
 *
 * Args:
 *     request: What to register: the request the plan was made for.
 *     token: The plan's token.
 *
 * Returns:
 *     The build, or the refusal (`token_stale` when the request or the env
 *     changed since the plan, `build_running` naming the running build, and
 *     the others the route lists).
 */
export function startEnvBuild(request: EnvBuildRequest, token: string): Promise<EnvBuildResult<EnvBuild>> {
  return postEnvBuild<EnvBuild>('/api/registry/envs/build', { ...request, token });
}

/**
 * Read one env build: its state (`interrupted` for one whose process is
 * gone) and its current step.
 *
 * Args:
 *     buildId: The build's id.
 *
 * Returns:
 *     The build, or the refusal (404 for an unknown id).
 */
export async function fetchEnvBuild(buildId: string): Promise<EnvBuildResult<EnvBuild>> {
  try {
    return await envBuildResult<EnvBuild>(await fetch(`/api/registry/envs/builds/${encodeURIComponent(buildId)}`));
  } catch (err) {
    return wireRefusal(err);
  }
}

/**
 * Cancel an env build this server runs; nothing is recorded. The server
 * answers once the build ended, or with it still `running` past its wait.
 *
 * Args:
 *     buildId: The build's id.
 *
 * Returns:
 *     The build (`noop` when it had already ended), or the refusal (409
 *     `build_not_here` for a build another process runs).
 */
export function cancelEnvBuild(buildId: string): Promise<EnvBuildResult<EnvBuild>> {
  return postEnvBuild<EnvBuild>(`/api/registry/envs/builds/${encodeURIComponent(buildId)}/cancel`);
}

/**
 * Open the stream of a build's log: `stdout` events, one per line, then a
 * `terminal` event with the build's state. A dropped stream reconnects by
 * itself and resumes after the last line it had. The caller attaches its
 * own handlers and closes it.
 *
 * Args:
 *     buildId: The build's id.
 *
 * Returns:
 *     The open EventSource.
 */
export function openEnvBuildLogStream(buildId: string): EventSource {
  return new EventSource(`/api/registry/envs/builds/${encodeURIComponent(buildId)}/stream-logs?full=1`);
}

// ---------- Drafts ----------

/** One draft as the Methods tab's Drafts group lists it. */
export type DraftEntry = components['schemas']['DraftEntry'];
/** A draft's Registration check: every line ✓ or ✗; nothing is written. */
export type DraftCheck = components['schemas']['DraftCheck'];
/** The dry run (or the result) of adding a folder as a draft. */
export type DraftAddResponse = components['schemas']['DraftAddResponse'];
/** Update's answer: the draft as re-read, and whether its contract changed. */
export type DraftUpdateResponse = components['schemas']['DraftUpdateResponse'];
/** A draft's files and contract for its open row. */
export type DraftDetail = components['schemas']['DraftDetail'];
/** The latest draft run of a draft (the Draft run tab). */
export type DraftRunDetail = components['schemas']['DraftRunDetail'];
/** One node line of the Draft run tab. */
export type DraftRunNode = components['schemas']['DraftRunNode'];

/** An outcome that is either a value or the reason the server gave. */
export type DraftResult<T> = { ok: true; value: T } | { ok: false; error: string };

/** The `/api/registry/drafts/<module>/<method>` prefix of one draft's routes. */
function draftUrl(module: string, method: string): string {
  return `/api/registry/drafts/${encodeURIComponent(module)}/${encodeURIComponent(method)}`;
}

/** A response's JSON as a `DraftResult`: the body, or its `detail` text. */
async function draftResult<T>(resp: Response): Promise<DraftResult<T>> {
  if (!resp.ok) return { ok: false, error: await errorDetail(resp) };
  return { ok: true, value: await resp.json() as T };
}

/**
 * Fetch every draft, each with its Registration check and latest draft run.
 *
 * A failed request lists no drafts, so the Methods tab still shows its
 * registered methods and the Drafts group's "+ Draft from folder…".
 *
 * Returns:
 *     The drafts, empty when the server lists none or the request fails.
 */
export async function fetchDrafts(): Promise<DraftEntry[]> {
  try {
    const resp = await fetch('/api/registry/drafts');
    if (!resp.ok) return [];
    const body = await resp.json();
    return body?.drafts ?? [];
  } catch {
    return [];
  }
}

/**
 * Ask what adding a folder as a draft of a module would do, or add it.
 *
 * The dry run writes nothing and answers with the kind (a DRAFT version of
 * the module's method of the folder's name, or a DRAFT method) and the
 * dialog's sentence.
 *
 * Args:
 *     module: The module the draft belongs to.
 *     folder: The method folder, absolute or relative to the project root.
 *     dryRun: Whether to only ask.
 *
 * Returns:
 *     The server's answer, or the reason it refused (e.g. the method
 *     already has a draft from another folder).
 */
export async function addDraft(
  module: string, folder: string, dryRun: boolean,
): Promise<DraftResult<DraftAddResponse>> {
  const resp = await fetch(`/api/registry/drafts${dryRun ? '?dryRun=true' : ''}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ module, folder }),
  });
  return draftResult<DraftAddResponse>(resp);
}

/**
 * Update: read the draft's `method.yaml` again. Nothing is registered.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *
 * Returns:
 *     The draft as re-read and whether its contract changed, or the reason.
 */
export async function updateDraft(
  module: string, method: string,
): Promise<DraftResult<DraftUpdateResponse>> {
  const resp = await fetch(`${draftUrl(module, method)}/update`, { method: 'POST' });
  return draftResult<DraftUpdateResponse>(resp);
}

/** What Remove draft or Delete outputs deletes, planned before anything is. */
export type DraftDeletePlan = components['schemas']['DraftDeletePlan'];

/**
 * Plan Remove draft or Delete outputs: the server's dry run says what would
 * be deleted and gives the token the real request sends back. Nothing is
 * deleted.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *     outputsOnly: Delete outputs (the draft run only) rather than Remove draft.
 *
 * Returns:
 *     The plan, or the reason the server refused to plan.
 */
export async function planDraftDelete(
  module: string, method: string, outputsOnly: boolean,
): Promise<DraftResult<DraftDeletePlan>> {
  const base = outputsOnly ? `${draftUrl(module, method)}/draft-run` : draftUrl(module, method);
  const resp = await fetch(`${base}?dryRun=true`, { method: 'DELETE' });
  const res = await draftResult<components['schemas']['DraftActionResponse']>(resp);
  if (!res.ok) return res;
  if (!res.value.plan) return { ok: false, error: res.value.message };
  return { ok: true, value: res.value.plan };
}

/**
 * Remove a draft as planned: its pointer and draft run go; the method folder
 * stays. The server refuses when what would go changed since the plan.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *     planned: The token of the plan the user confirmed.
 *
 * Returns:
 *     What was done, or the reason it was refused.
 */
export async function removeDraft(
  module: string, method: string, planned: string,
): Promise<DraftResult<components['schemas']['DraftActionResponse']>> {
  const resp = await fetch(`${draftUrl(module, method)}?planned=${encodeURIComponent(planned)}`, { method: 'DELETE' });
  return draftResult(resp);
}

/**
 * Fetch a draft's files and contract for its open row.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *
 * Returns:
 *     The detail, or the reason it could not be read.
 */
export async function fetchDraftDetail(
  module: string, method: string,
): Promise<DraftResult<DraftDetail>> {
  const resp = await fetch(`${draftUrl(module, method)}/detail`);
  return draftResult<DraftDetail>(resp);
}

/**
 * Run a draft's Registration check again from its folder; nothing is written.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *
 * Returns:
 *     Every check line, or the reason the check could not run.
 */
export async function fetchDraftCheck(
  module: string, method: string,
): Promise<DraftResult<DraftCheck>> {
  const resp = await fetch(`${draftUrl(module, method)}/check`);
  return draftResult<DraftCheck>(resp);
}

/**
 * Fetch a draft's latest draft run.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *
 * Returns:
 *     The draft run, or the server's reason there is none (its 404 detail).
 */
export async function fetchDraftRun(
  module: string, method: string,
): Promise<DraftResult<DraftRunDetail>> {
  const resp = await fetch(`${draftUrl(module, method)}/draft-run`);
  return draftResult<DraftRunDetail>(resp);
}

/**
 * Delete outputs as planned: remove the draft's draft run and keep the draft.
 * The server refuses when what would go changed since the plan.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *     planned: The token of the plan the user confirmed.
 *
 * Returns:
 *     What was done, or the reason it was refused.
 */
export async function deleteDraftRun(
  module: string, method: string, planned: string,
): Promise<DraftResult<components['schemas']['DraftActionResponse']>> {
  const resp = await fetch(`${draftUrl(module, method)}/draft-run?planned=${encodeURIComponent(planned)}`,
                           { method: 'DELETE' });
  return draftResult(resp);
}

/**
 * The URL that downloads a draft run's outputs as a zip.
 *
 * Args:
 *     module: The draft's module.
 *     method: The draft's method.
 *
 * Returns:
 *     The zip route's URL for the whole draft run.
 */
export function draftRunZipUrl(module: string, method: string): string {
  return `${draftUrl(module, method)}/draft-run/zip`;
}
