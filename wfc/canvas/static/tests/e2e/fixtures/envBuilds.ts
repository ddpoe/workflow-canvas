/**
 * A stand-in for the env-build routes under `/api/registry/envs`, shared by
 * `env-dialog.spec.ts` and `scripts/docs-screenshots.ts`, so the spec and the
 * docs shots drive the Envs dialog through one mock.
 *
 * It answers as the server does: the plan (its checks, and a token), the
 * build (refused 409 `build_running` while a build of the name runs, in the
 * server's words), a build's state and current step, cancel, and the log
 * stream. Nothing is built and nothing is written, here or on disk. The
 * caller moves a build along by its env name: `log`, `step`, `end`; and
 * `startElsewhere` stands for a build another process runs
 * (`wfc register-env` in a terminal).
 *
 * The log stream: a route cannot hold a stream open (`route.fulfill` sends
 * the whole body, then the response ends), and a real EventSource reconnects
 * after each end and the dialog says "Reconnecting…". So `install` also gives
 * the page an EventSource for the env builds' `stream-logs` URL only, which
 * reads the route again with the last frame id it got as `Last-Event-ID`
 * until the build's terminal frame: the lines a held stream would deliver,
 * resumed as the server resumes a reconnect. Every other EventSource is the
 * browser's own.
 */
import type { Page, Route } from '@playwright/test';
import type { EnvBuild, EnvBuildPlan, EnvBuildRequest } from '../../../src/lib/registry/api';

type LogLine = { kind: 'stdout' | 'stderr'; line: string };

/** The plan's checks, in the order the server makes them. */
const CHECKS = ['name', 'arguments', 'existing env', 'running build', 'docker'];

/** A build's source as the server names it (`RegisterEnvRequest.describe_source`). */
function describeSource(req: EnvBuildRequest): string {
  if (req.spec) return req.spec;
  if (req.from_path) return `--from ${req.from_path} --backend ${req.backend}`;
  if (req.image) return `--image ${req.image}`;
  return `--backend ${req.backend}`;
}

/** The page's EventSource for the env builds' log stream (see the module docstring). */
const STREAM_SCRIPT = `
(() => {
  const STREAM = /\\/api\\/registry\\/envs\\/builds\\/[^/]+\\/stream-logs/;
  const Real = window.EventSource;
  class HeldStream {
    constructor(url) {
      this.url = url;
      this.withCredentials = false;
      this.readyState = 0;
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this._last = null;
      this._closed = false;
      this._timer = null;
      void this._read();
    }
    async _read() {
      if (this._closed) return;
      let text = null;
      try {
        const resp = await fetch(this.url, { headers: this._last ? { 'Last-Event-ID': this._last } : {} });
        text = resp.ok ? await resp.text() : null;
      } catch { text = null; }
      if (this._closed) return;
      if (text === null) {
        this.readyState = 0;
        if (this.onerror) this.onerror(new Event('error'));
      } else {
        if (this.readyState !== 1) {
          this.readyState = 1;
          if (this.onopen) this.onopen(new Event('open'));
        }
        let ended = false;
        for (const frame of text.split('\\n\\n')) {
          let id = null;
          const data = [];
          for (const line of frame.split('\\n')) {
            if (line.startsWith('id:')) id = line.slice(3).trim();
            else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
          }
          if (id !== null) this._last = id;
          if (data.length === 0) continue;
          const payload = data.join('\\n');
          try { if (JSON.parse(payload).type === 'terminal') ended = true; } catch {}
          if (this.onmessage) this.onmessage(new MessageEvent('message', { data: payload, lastEventId: this._last || '' }));
          if (this._closed) return;
        }
        if (ended) return;
      }
      this._timer = setTimeout(() => void this._read(), 150);
    }
    close() {
      this._closed = true;
      this.readyState = 2;
      clearTimeout(this._timer);
    }
    addEventListener() {}
    removeEventListener() {}
    dispatchEvent() { return true; }
  }
  window.EventSource = new Proxy(Real, {
    construct(target, args) {
      const url = String(args[0]);
      return STREAM.test(url) ? new HeldStream(url) : Reflect.construct(target, args);
    },
  });
})();
`;

/** The env-build routes' stand-in: what it was asked, and the builds it holds. */
export class FakeEnvBuilds {
  /** Every plan request, in order. */
  plans: EnvBuildRequest[] = [];
  /** Every build request (with its token), in order. */
  starts: (EnvBuildRequest & { token?: string })[] = [];
  /** The ids of the builds cancelled, in order. */
  cancels: string[] = [];
  /** Every build, oldest first. */
  builds: EnvBuild[] = [];
  private logs = new Map<string, LogLine[]>();
  private tokens = 0;
  private installedOn: Page | null = null;

  /** The newest build of `name`. */
  build(name: string): EnvBuild {
    const b = [...this.builds].reverse().find(x => x.name === name);
    if (!b) throw new Error(`no build of ${name}`);
    return b;
  }

  /** The build of `name` that runs, if one does. */
  private running(name: string): EnvBuild | null {
    return this.builds.find(b => b.name === name && (b.state === 'running' || b.state === 'starting')) ?? null;
  }

  /**
   * The refusal of a second build of a name, in the server's words (`jobs.BuildRunning`):
   * it names the build by when, who and source; its id is only in `running`.
   */
  private runningMessage(b: EnvBuild): string {
    return `ERROR: env '${b.name}' is already being built: the build started ${b.started} `
      + `by ${b.startedBy}, from ${b.source}. Wait for it to end, or cancel it where it was started; `
      + 'one env name builds once at a time.';
  }

  private newBuild(name: string, source: string, startedBy: string, thisServer: boolean): EnvBuild {
    const n = this.builds.length + 1;
    const b: EnvBuild = {
      buildId: `envbuild-0b6a1f7e-3c2d-4e5f-8a9b-${String(n).padStart(12, '0')}`,
      name, state: 'running', source, started: '2026-12-02T10:00:00+00:00', startedBy,
      step: 'step 1/3: FROM mambaorg/micromamba:1.5', dependants: [], warnings: [], thisServer,
      existing: false, noop: false, container: null, message: null, log: null, ended: null,
    };
    this.builds.push(b);
    this.logs.set(b.buildId, [
      { kind: 'stdout', line: '#1 [internal] load build definition from Dockerfile' },
      { kind: 'stdout', line: '#2 [1/3] FROM docker.io/mambaorg/micromamba:1.5' },
    ]);
    return b;
  }

  /** A build of `name` another process runs, as `wfc register-env` in a terminal starts it. */
  startElsewhere(name: string, source: string): EnvBuild {
    return this.newBuild(name, source, 'wfc register-env', false);
  }

  /** Lines the build of `name` logs. */
  log(name: string, ...lines: string[]): void {
    const b = this.build(name);
    this.logs.get(b.buildId)!.push(...lines.map(line => ({ kind: 'stdout' as const, line })));
  }

  /** The step the build of `name` is at. */
  step(name: string, step: string): void {
    this.build(name).step = step;
  }

  /** The build of `name` ends: `failed` with its message, or `done`. */
  end(name: string, state: 'failed' | 'done', extra: Partial<EnvBuild> = {}): void {
    Object.assign(this.build(name), { state, step: null, ended: '2026-12-02T10:02:10+00:00', ...extra });
  }

  private plan(req: EnvBuildRequest): EnvBuildPlan {
    const running = this.running(req.name);
    const checks = CHECKS.map(name => ({
      name,
      ok: !(name === 'running build' && running),
      message: name === 'running build' && running ? this.runningMessage(running) : null,
    }));
    return {
      ok: !running, token: `plan-token-${++this.tokens}`, checks,
      refusal: running ? 'build_running' : null,
      message: running ? this.runningMessage(running) : null,
      running,
    };
  }

  private stream(id: string, lastEventId: string | undefined): string {
    const lines = this.logs.get(id) ?? [];
    const from = lastEventId ? Number(lastEventId.split('-')[0]) : 0;
    const frames = lines.slice(from).map((l, i) =>
      `id: ${from + i + 1}-0\ndata: ${JSON.stringify({ type: l.kind, data: l.line })}\n\n`);
    const b = this.builds.find(x => x.buildId === id);
    if (b && b.state !== 'running' && b.state !== 'starting') {
      frames.push(`data: ${JSON.stringify({ type: 'terminal', status: b.state, error_message: b.message })}\n\n`);
    }
    return `retry: 10000\n\n${frames.join('')}`;
  }

  private async answer(route: Route): Promise<void> {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (req.method() === 'POST' && path === '/api/registry/envs/plan') {
      const body = req.postDataJSON() as EnvBuildRequest;
      this.plans.push(body);
      return json(this.plan(body));
    }
    if (req.method() === 'POST' && path === '/api/registry/envs/build') {
      const body = req.postDataJSON() as EnvBuildRequest & { token?: string };
      this.starts.push(body);
      const running = this.running(body.name);
      if (running) {
        return json({ kind: 'build_running', message: this.runningMessage(running), reasons: [],
                      hint: 'Wait for that build to end, or cancel it, then build again.', running }, 409);
      }
      return json(this.newBuild(body.name, describeSource(body), 'the canvas', true));
    }
    const m = path.match(/^\/api\/registry\/envs\/builds\/([^/]+)(\/cancel|\/stream-logs)?$/);
    const b = m ? this.builds.find(x => x.buildId === decodeURIComponent(m[1])) : undefined;
    if (!m || !b) return json({ kind: 'build_not_found', message: 'ERROR: no such build', reasons: [], hint: null }, 404);
    if (m[2] === '/stream-logs') {
      return route.fulfill({ status: 200, contentType: 'text/event-stream',
                             body: this.stream(b.buildId, req.headers()['last-event-id']) });
    }
    if (m[2] === '/cancel' && req.method() === 'POST') {
      this.cancels.push(b.buildId);
      Object.assign(b, { state: 'cancelled', step: null, ended: '2026-12-02T10:01:05+00:00' });
    }
    return json(b);
  }

  private readonly handler = (route: Route) => this.answer(route);

  /**
   * Serve the env-build routes on `page` (they win over any route the page
   * had before), and the page's log-stream EventSource. Install it before
   * the page loads (the EventSource is an init script).
   */
  async install(page: Page): Promise<void> {
    await page.addInitScript(STREAM_SCRIPT);
    await this.route(page);
  }

  /** Serve the env-build routes on a page that already has the log-stream EventSource. */
  async route(page: Page): Promise<void> {
    this.installedOn = page;
    await page.route('**/api/registry/envs/plan', this.handler);
    await page.route('**/api/registry/envs/build', this.handler);
    await page.route('**/api/registry/envs/builds/**', this.handler);
  }

  /** Stop serving the env-build routes (the page's EventSource stays). */
  async unroute(): Promise<void> {
    const page = this.installedOn;
    if (!page) return;
    await page.unroute('**/api/registry/envs/plan', this.handler);
    await page.unroute('**/api/registry/envs/build', this.handler);
    await page.unroute('**/api/registry/envs/builds/**', this.handler);
    this.installedOn = null;
  }

  /** The page's log-stream EventSource alone, for a page that routes later (`route`). */
  static async streamScript(page: Page): Promise<void> {
    await page.addInitScript(STREAM_SCRIPT);
  }
}
