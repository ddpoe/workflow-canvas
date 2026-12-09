<script lang="ts">
  /**
   * "+ Register env": register an env from the canvas, as `wfc register-env`
   * does.
   *
   * Each source the command takes is its own choice (capture a conda or pixi
   * env, a uv project, `--from` a lock file or list, your own image), with
   * `--base-image`, `--interpreter` and `--python` under Advanced, Replace
   * (`--force`) and Keep on this machine (`--no-push`). Check asks the server
   * for the plan: its checks, and a token. Nothing is written. Build sends
   * the token with the request the plan was made for; any change to the form
   * asks for a new plan. The build runs on the server: the dialog follows its
   * state and current step, streams its log, and can cancel it. Closing the
   * dialog leaves the build running. A done build lists the methods to
   * register again; a failed one shows its message above its log.
   *
   * The dialog holds no rule of its own: every check and refusal (one build
   * per env name among them) is the server's, shown in its words, with
   * labels and never ids.
   */
  import ErrorBox from '../shared/ErrorBox.svelte';
  import LogPane from '../shared/LogPane.svelte';
  import {
    cancelEnvBuild,
    fetchEnvBuild,
    openEnvBuildLogStream,
    planEnvBuild,
    startEnvBuild,
  } from './api.js';
  import type { EnvBuild, EnvBuildPlan, EnvBuildRefusal } from './api.js';
  import {
    CHECK_LABEL,
    ENV_SOURCES,
    buildIsLive,
    buildStateView,
    emptyEnvForm,
    envBuildCommand,
    envBuildRequest,
    shownMessage,
  } from './envBuildForm.js';

  let {
    onClose,
    onRegistered = undefined,
    pollMs = 1000,
  }: {
    onClose: () => void;
    /** A build finished and registered its env (the Envs list reloads). */
    onRegistered?: () => void;
    /** How often a running build's state is read. */
    pollMs?: number;
  } = $props();

  type LogLine = { kind: 'stdout' | 'stderr'; line: string };

  let form = $state(emptyEnvForm());
  const request = $derived(envBuildRequest(form));
  const requestKey = $derived(JSON.stringify(request));

  let plan = $state<EnvBuildPlan | null>(null);
  // The request the plan answers for: Build needs the plan of this form.
  let plannedFor = $state('');
  let planning = $state(false);
  let starting = $state(false);
  // A refused plan, build or cancel, shown as the server words it.
  let refusal = $state<EnvBuildRefusal | null>(null);

  let build = $state<EnvBuild | null>(null);
  let followedId = $state<string | null>(null);
  let lines = $state<LogLine[]>([]);
  let streamNote = $state<string | null>(null);
  let cancelling = $state(false);

  const planCurrent = $derived(plan !== null && plannedFor === requestKey);
  const canBuild = $derived(planCurrent && !!plan?.ok && !starting);
  const live = $derived(build !== null && buildIsLive(build));
  const stateView = $derived(build ? buildStateView(build) : null);
  // A running build of this name the plan or the build route named.
  const runningElsewhere = $derived(refusal?.running ?? (planCurrent ? plan?.running ?? null : null));

  async function check(): Promise<void> {
    refusal = null;
    planning = true;
    const key = requestKey;
    const res = await planEnvBuild(request);
    planning = false;
    if (key !== requestKey) return;
    if (!res.ok) {
      plan = null;
      refusal = res.refusal;
      return;
    }
    plan = res.value;
    plannedFor = key;
  }

  async function startBuild(): Promise<void> {
    if (!plan || !canBuild) return;
    starting = true;
    refusal = null;
    const res = await startEnvBuild(request, plan.token);
    starting = false;
    if (!res.ok) {
      refusal = res.refusal;
      // The request or the env changed since the plan: Check again.
      if (res.refusal.kind === 'token_stale') plan = null;
      return;
    }
    follow(res.value);
  }

  /** Follow a build: its state, current step and log. */
  function follow(b: EnvBuild): void {
    refusal = null;
    build = b;
    lines = [];
    followedId = b.buildId;
  }

  async function refreshBuild(id: string): Promise<void> {
    const res = await fetchEnvBuild(id);
    if (res.ok && followedId === id) build = res.value;
  }

  // The log: every line the build logs, then its end.
  $effect(() => {
    const id = followedId;
    if (!id) return;
    streamNote = 'Connecting…';
    const es = openEnvBuildLogStream(id);
    es.onmessage = (ev) => {
      let p: { type?: string; data?: string };
      try {
        p = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (p.type === 'stdout' || p.type === 'stderr') {
        lines = [...lines, { kind: p.type, line: p.data ?? '' }];
        streamNote = null;
      } else if (p.type === 'terminal') {
        streamNote = null;
        es.close();
        void refreshBuild(id);
      }
    };
    // A dropped stream reconnects by itself and resumes after its last line.
    es.onerror = () => {
      streamNote = es.readyState === EventSource.CLOSED ? 'Connection lost' : 'Reconnecting…';
    };
    return () => es.close();
  });

  // The state and current step, read while the build runs.
  $effect(() => {
    const id = followedId;
    if (!id || !live) return;
    const timer = setInterval(() => void refreshBuild(id), pollMs);
    return () => clearInterval(timer);
  });

  let announced = '';
  $effect(() => {
    if (build?.state === 'done' && announced !== build.buildId) {
      announced = build.buildId;
      onRegistered?.();
    }
  });

  async function cancel(): Promise<void> {
    if (!build) return;
    cancelling = true;
    refusal = null;
    const res = await cancelEnvBuild(build.buildId);
    cancelling = false;
    if (!res.ok) refusal = res.refusal;
    else build = res.value;
  }

  /** Back to the form, as it was, to change it and build again. */
  function editAgain(): void {
    build = null;
    followedId = null;
    lines = [];
    plan = null;
    refusal = null;
  }
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="backdrop" onclick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
  <div class="dialog" role="dialog" aria-modal="true" aria-labelledby="env-dialog-title" tabindex="-1"
       data-testid="env-dialog"
       onkeydown={(e) => { if (e.key === 'Escape') onClose(); }}>
    <h3 id="env-dialog-title">Register an env</h3>

    {#if build === null}
      <label class="lbl" for="env-name">NAME</label>
      <input id="env-name" class="field" data-testid="env-name" type="text" placeholder="e.g. analysis"
             bind:value={form.name} />

      <div class="lbl">SOURCE</div>
      <div class="sources" role="radiogroup" aria-label="Source">
        {#each ENV_SOURCES as s (s.id)}
          <button type="button" class="source" class:on={form.source === s.id} role="radio"
                  aria-checked={form.source === s.id} data-testid="env-source-{s.id}"
                  onclick={() => (form.source = s.id)}>{s.label}</button>
        {/each}
      </div>
      <div class="hint">{ENV_SOURCES.find(s => s.id === form.source)?.hint}</div>

      <div class="source-fields" data-testid="env-source-fields">
        {#if form.source === 'capture'}
          <div class="row">
            <select aria-label="Tool" data-testid="env-capture-kind" bind:value={form.captureKind}>
              <option value="conda">conda</option>
              <option value="pixi">pixi</option>
            </select>
            <input class="field mono" aria-label="Env" data-testid="env-capture-env" type="text"
                   placeholder={form.captureKind === 'conda' ? "the conda env's name" : '<project folder>:<env>, or an env name'}
                   bind:value={form.captureEnv} />
          </div>
        {:else if form.source === 'uv'}
          <input class="field mono" aria-label="Project folder" data-testid="env-uv-folder" type="text"
                 placeholder="the uv project folder, e.g. tools/aligner" bind:value={form.uvFolder} />
          <div class="row">
            <input class="field mono" aria-label="Groups" data-testid="env-uv-groups" type="text"
                   placeholder="groups (optional), e.g. plots, gpu" bind:value={form.groups} />
            <input class="field mono" aria-label="Extras" data-testid="env-uv-extras" type="text"
                   placeholder="extras (optional)" bind:value={form.extras} />
          </div>
        {:else if form.source === 'from'}
          <div class="row">
            <input class="field mono" aria-label="File" data-testid="env-from-path" type="text"
                   placeholder="the lock file or list, e.g. envs/pixi.lock" bind:value={form.fromPath} />
            <select aria-label="Read as" data-testid="env-from-backend" bind:value={form.fromBackend}>
              <option value="pixi">pixi.lock</option>
              <option value="conda">conda explicit list</option>
              <option value="uv">uv.lock</option>
            </select>
          </div>
        {:else}
          <input class="field mono" aria-label="Image" data-testid="env-byo-image" type="text"
                 placeholder="docker://registry/image:tag" bind:value={form.image} />
        {/if}
      </div>

      <details class="advanced" data-testid="env-advanced">
        <summary>Advanced</summary>
        <label class="lbl" for="env-base-image">BASE IMAGE</label>
        <input id="env-base-image" class="field mono" data-testid="env-base-image" type="text"
               placeholder="the image the env is built on (optional)" bind:value={form.baseImage} />
        <div class="row">
          <div class="col">
            <label class="lbl" for="env-interpreter">INTERPRETER</label>
            <input id="env-interpreter" class="field mono" data-testid="env-interpreter" type="text"
                   placeholder="the Python inside the image" bind:value={form.interpreter} />
          </div>
          <div class="col">
            <label class="lbl" for="env-python">PYTHON</label>
            <input id="env-python" class="field mono" data-testid="env-python" type="text"
                   placeholder="same as Interpreter" bind:value={form.python} />
          </div>
        </div>
      </details>

      <label class="tick">
        <input type="checkbox" data-testid="env-replace" bind:checked={form.replace} />
        Replace the env of this name
      </label>
      {#if form.replace}
        <div class="aside" data-testid="env-replace-note">The methods to register again are listed when the build finishes.</div>
      {/if}
      <label class="tick">
        <input type="checkbox" data-testid="env-keep-local" bind:checked={form.keepLocal} />
        Keep on this machine
        <span class="aside-inline">(don't push the image to the project's registry)</span>
      </label>

      {#if planCurrent && plan}
        <div class="plan" data-testid="env-plan">
          <div class="plan-head">{plan.ok ? 'Every check passed. Nothing is written until Build.' : 'The build would be refused:'}</div>
          <ul>
            {#each plan.checks as c (c.name)}
              <li class:ok={c.ok} class:bad={!c.ok} data-testid="env-plan-check">
                <span class="mark" aria-hidden="true">{c.ok ? '✓' : '✗'}</span>
                {CHECK_LABEL[c.name] ?? c.name}
                {#if c.message}<div class="why">{shownMessage(c.message)}</div>{/if}
              </li>
            {/each}
          </ul>
        </div>
      {:else if planning}
        <div class="plan dim">Checking…</div>
      {/if}
    {:else}
      <div class="progress" data-testid="env-progress">
        <div class="what"><span class="mono">{build.name}</span>{#if build.source}<span class="dim">{' from '}</span><span class="mono">{build.source}</span>{/if}</div>
        {#if stateView}
          <div class="state tone-{stateView.tone}" data-testid="env-state">
            <span class="mark" class:pulse={live} aria-hidden="true">{stateView.glyph}</span> {stateView.label}
          </div>
        {/if}
        {#if build.state === 'done'}
          {#if build.container}<div class="note">Image <span class="mono">{build.container}</span></div>{/if}
          {#each build.warnings as w}<div class="warn" data-testid="env-warning">{w}</div>{/each}
          {#if build.dependants.length > 0}
            <div class="dependants" data-testid="env-dependants">
              {build.dependants.length} method(s) run env '{build.name}' in their newest version, which
              records the env's image from before this build:
              <ul>{#each build.dependants as d}<li class="mono">{d}</li>{/each}</ul>
              They keep running that image until registered again. Register them again to run the rebuilt env.
            </div>
          {/if}
        {:else if build.state === 'failed' && build.message}
          <ErrorBox testid="env-failed" title="The build failed" message={shownMessage(build.message)} />
        {/if}
        {#if live && !build.thisServer}
          <div class="note">This build runs in another process (wfc register-env, or another canvas); cancel it there.</div>
        {/if}
        <LogPane {lines} {live} note={streamNote} noteTone={streamNote === 'Connection lost' ? 'failed' : 'muted'} />
      </div>
    {/if}

    {#if refusal}
      <div class="refusal" data-testid="env-refusal">{shownMessage(refusal.message)}</div>
    {/if}
    {#if build === null && runningElsewhere}
      <button type="button" class="btn link" data-testid="env-follow" onclick={() => runningElsewhere && follow(runningElsewhere)}>
        Show the running build
      </button>
    {/if}

    <div class="foot">
      {#if build === null}
        <button type="button" class="btn" onclick={onClose}>Close</button>
        <button type="button" class="btn" data-testid="env-check" disabled={planning}
                onclick={() => void check()}>Check</button>
        <button type="button" class="btn pri" data-testid="env-build" disabled={!canBuild}
                onclick={() => void startBuild()}>{starting ? 'Starting…' : 'Build'}</button>
      {:else}
        {#if live}
          <span class="foot-note">Closing leaves the build running.</span>
          {#if build.thisServer}
            <button type="button" class="btn danger" data-testid="env-cancel" disabled={cancelling}
                    onclick={() => void cancel()}>{cancelling ? 'Cancelling…' : 'Cancel build'}</button>
          {/if}
        {:else if build.state !== 'done'}
          <button type="button" class="btn" data-testid="env-edit" onclick={editAgain}>Change and build again</button>
        {/if}
        <button type="button" class="btn" class:pri={!live} onclick={onClose}>Close</button>
      {/if}
    </div>
    {#if build === null}
      <div class="cli" data-testid="env-cli-line">CLI: {envBuildCommand(request)}</div>
    {/if}
  </div>
</div>

<style>
  .backdrop {
    position: fixed; inset: 0; z-index: 50; display: flex; align-items: flex-start; justify-content: center;
    padding-top: 8vh; background: rgba(0, 0, 0, 0.55);
  }
  .dialog {
    width: 620px; max-width: calc(100vw - 32px); max-height: 84vh; overflow-y: auto;
    background: #242424; border: 1px solid #444; border-radius: 8px; padding: 16px 18px;
    font-size: 13px; outline: none; box-shadow: 0 10px 30px rgba(0, 0, 0, 0.8);
  }
  h3 { margin: 0 0 12px; font-size: 16px; font-weight: 600; color: #eee; }
  .lbl { display: block; font-size: 10.5px; letter-spacing: 0.08em; color: var(--text-secondary); margin: 8px 0 4px; }
  .field, select {
    background: #1d1d1d; border: 1px solid #3a3a3a; color: var(--text-primary); border-radius: 4px;
    padding: 6px 10px; font-size: 12.5px; box-sizing: border-box;
  }
  .field { width: 100%; }
  .mono { font-family: "JetBrains Mono", Consolas, monospace; font-size: 11.5px; }
  .row { display: flex; gap: 8px; align-items: center; }
  .row .field { flex: 1; }
  .col { flex: 1; }
  .source-fields { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }

  /* The source choices are controls: the chosen one in the controls blue. */
  .sources { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }
  .source {
    background: transparent; border: 1px solid var(--border); border-radius: 4px; color: var(--text-primary);
    font-size: 12px; padding: 7px 6px; cursor: pointer; text-align: center; line-height: 1.3;
  }
  .source:hover { background: var(--bg-header); }
  .source.on {
    border-color: var(--accent); color: #fff;
    background: color-mix(in srgb, var(--accent) 22%, transparent);
  }
  .hint, .aside, .aside-inline, .dim { color: var(--text-secondary); }
  .hint { font-size: 12px; margin-top: 6px; }
  .aside { font-size: 12px; margin: 2px 0 6px 22px; }
  /* A note in the progress view, flush with the rest of it. */
  .note { font-size: 12px; color: var(--text-secondary); }
  .aside-inline { font-size: 12px; }

  .advanced { margin-top: 12px; }
  .advanced summary { cursor: pointer; color: var(--text-secondary); font-size: 12px; }
  .advanced[open] summary { margin-bottom: 2px; }

  .tick { display: flex; align-items: center; gap: 6px; margin-top: 10px; color: var(--text-primary); font-size: 12.5px; }

  .plan {
    margin-top: 12px; background: var(--bg-panel); border: 1px solid var(--border); border-radius: 5px;
    padding: 8px 10px; font-size: 12.5px;
  }
  .plan-head { color: var(--text-primary); margin-bottom: 4px; }
  .plan ul { list-style: none; margin: 0; padding: 0; }
  .plan li { padding: 2px 0; color: var(--text-primary); }
  /* A passed check is ok green, a failed one failed red: their glyphs say it too. */
  .plan li.ok .mark { color: var(--status-ok); }
  .plan li.bad .mark { color: var(--status-failed-ink); }
  .mark { display: inline-block; width: 14px; font-weight: 700; }
  .why { margin: 2px 0 0 18px; color: var(--status-failed-ink); white-space: pre-wrap; }

  .progress { display: flex; flex-direction: column; gap: 8px; }
  .what { font-size: 12.5px; }
  .state { font-size: 13px; font-weight: 600; }
  .tone-active .mark { color: var(--status-active); }
  .tone-ok .mark { color: var(--status-ok); }
  .tone-failed .mark { color: var(--status-failed-ink); }
  .tone-cancelled .mark { color: var(--status-cancelled-ink); }
  .pulse { animation: spin 1.6s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .warn { font-size: 12px; color: var(--text-primary); }
  .dependants { font-size: 12px; color: var(--text-primary); line-height: 1.5; }
  .dependants ul { margin: 4px 0; padding-left: 18px; }

  .refusal { margin-top: 10px; color: var(--status-failed-ink); font-size: 12.5px; white-space: pre-wrap; }

  .foot { display: flex; justify-content: flex-end; align-items: center; gap: 8px; margin-top: 14px; }
  .foot-note { margin-right: auto; color: var(--text-secondary); font-size: 12px; }
  .btn {
    background: transparent; border: 1px solid var(--border); color: var(--text-primary); font-size: 12.5px;
    padding: 5px 12px; border-radius: 4px; cursor: pointer;
  }
  .btn.pri { background: var(--accent); border-color: var(--accent); color: white; }
  /* Cancel ends the build: a destructive button's failed outline and text. */
  .btn.danger { border-color: var(--status-failed); color: var(--status-failed-ink); }
  .btn.link { border: none; padding: 4px 0; color: var(--accent); }
  .btn:disabled { opacity: 0.5; cursor: default; }
  .cli { margin-top: 10px; font-size: 11.5px; color: var(--text-secondary); font-family: Consolas, monospace; overflow-wrap: anywhere; }
</style>
