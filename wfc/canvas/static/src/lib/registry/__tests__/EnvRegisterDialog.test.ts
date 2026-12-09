/**
 * The env dialog (canvas-ui case 28, the component half).
 *
 * The real dialog over a stubbed `fetch` and a stand-in `EventSource`,
 * answering as task 11's env-build routes do. Each source sends
 * `wfc register-env`'s arguments for it; Build carries the plan's token and
 * needs a plan of the form as it is; the build's state, step and streamed
 * log show; a failed build shows its message and log; Cancel cancels; a
 * running build of the name is the server's refusal, which the dialog shows
 * and can follow. The dialog shows labels, never build ids.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent, cleanup, waitFor } from '@testing-library/svelte';
import EnvRegisterDialog from '../EnvRegisterDialog.svelte';

const BUILD_ID = 'envbuild-0b6a1f7e-3c2d-4e5f-8a9b-1c2d3e4f5a6b';

function response(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

function build(state: string, extra: Record<string, unknown> = {}) {
  return { buildId: BUILD_ID, name: 'analysis', state, source: 'conda:analysis', started: '2026-12-02T10:00:00',
           startedBy: 'canvas', step: null, dependants: [], warnings: [], thisServer: true,
           existing: false, noop: false, container: null, message: null, log: null, ...extra };
}

const OK_PLAN = {
  ok: true, token: 'tok-1', refusal: null, message: null, running: null,
  checks: ['name', 'arguments', 'existing env', 'running build', 'docker'].map(name => ({ name, ok: true, message: null })),
};

/** A stand-in EventSource the test drives. */
class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static CLOSED = 2;
  url: string;
  readyState = 1;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  send(payload: unknown) { this.onmessage?.({ data: JSON.stringify(payload) }); }
  close() { this.readyState = 2; }
}

type Call = { method: string; url: string; body: any };
let calls: Call[];
let answers: Record<string, () => Response>;

beforeEach(() => {
  calls = [];
  FakeEventSource.instances = [];
  (globalThis as any).EventSource = FakeEventSource;
  answers = {
    'POST /api/registry/envs/plan': () => response(OK_PLAN),
    'POST /api/registry/envs/build': () => response(build('running')),
    [`GET /api/registry/envs/builds/${BUILD_ID}`]: () => response(build('running', { step: 'step 2/3: downloading packages' })),
    [`POST /api/registry/envs/builds/${BUILD_ID}/cancel`]: () => response(build('cancelled')),
  };
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    const method = init?.method ?? 'GET';
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return (answers[`${method} ${url}`] ?? (() => response({}, 404)))();
  }) as unknown as typeof fetch;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const posted = (path: string) => calls.filter(c => c.method === 'POST' && c.url === path).map(c => c.body);

async function fill(view: { getByTestId: (id: string) => HTMLElement }, testid: string, value: string) {
  await fireEvent.input(view.getByTestId(testid), { target: { value } });
}

describe('EnvRegisterDialog', () => {
  it('sends each source as register-env takes it, with Advanced, Replace and keep on this machine', async () => {
    const view = render(EnvRegisterDialog, { props: { onClose: () => {} } });
    await fill(view, 'env-name', 'analysis');
    await fill(view, 'env-capture-env', 'analysis');
    await fireEvent.click(view.getByTestId('env-check'));
    await view.findByTestId('env-plan');

    await fireEvent.click(view.getByTestId('env-source-uv'));
    await fill(view, 'env-uv-folder', 'tools/aligner');
    await fill(view, 'env-uv-groups', 'plots, gpu');
    await fill(view, 'env-uv-extras', 'cuda');
    await fireEvent.click(view.getByTestId('env-check'));

    await fireEvent.click(view.getByTestId('env-source-from'));
    await fill(view, 'env-from-path', 'envs/explicit.txt');
    await fireEvent.change(view.getByTestId('env-from-backend'), { target: { value: 'conda' } });
    await fireEvent.click(view.getByTestId('env-check'));

    await fireEvent.click(view.getByTestId('env-source-byo'));
    await fill(view, 'env-byo-image', 'docker://ghcr.io/lab/aligner:1.0');
    await fill(view, 'env-interpreter', '/opt/conda/bin/python');
    await fill(view, 'env-base-image', 'ubuntu:24.04');
    await fireEvent.click(view.getByTestId('env-replace'));
    await fireEvent.click(view.getByTestId('env-keep-local'));
    expect(view.getByTestId('env-cli-line')).toHaveTextContent(
      'CLI: wfc register-env analysis --backend byo --image docker://ghcr.io/lab/aligner:1.0 '
      + '--base-image ubuntu:24.04 --interpreter /opt/conda/bin/python --force --no-push');
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(posted('/api/registry/envs/plan')).toHaveLength(4));

    const [capture, uv, from, byo] = posted('/api/registry/envs/plan');
    expect(capture).toMatchObject({ name: 'analysis', spec: 'conda:analysis', backend: null, force: false, no_push: false });
    expect(uv).toMatchObject({ spec: 'uv:tools/aligner', groups: ['plots', 'gpu'], extras: ['cuda'], from_path: null });
    expect(from).toMatchObject({ spec: null, from_path: 'envs/explicit.txt', backend: 'conda', groups: [] });
    expect(byo).toMatchObject({ spec: null, backend: 'byo', image: 'docker://ghcr.io/lab/aligner:1.0',
                                base_image: 'ubuntu:24.04', interpreter_path: '/opt/conda/bin/python',
                                python_path: null, force: true, no_push: true });
    expect(view.getByTestId('env-replace-note')).toHaveTextContent('The methods to register again are listed when the build finishes.');
  });

  it('shows the plan; Build carries its token and needs a plan of the form as it is', async () => {
    answers['POST /api/registry/envs/plan'] = () => response({
      ...OK_PLAN, ok: false, refusal: 'build_refused', message: 'ERROR: env analysis is registered; pass --force',
      checks: [{ name: 'name', ok: true, message: null }, { name: 'arguments', ok: true, message: null },
               { name: 'existing env', ok: false, message: 'ERROR: env analysis is registered; pass --force' }],
    });
    const view = render(EnvRegisterDialog, { props: { onClose: () => {} } });
    await fill(view, 'env-name', 'analysis');
    await fill(view, 'env-capture-env', 'analysis');
    expect(view.getByTestId('env-build')).toBeDisabled();
    await fireEvent.click(view.getByTestId('env-check'));
    const checks = await view.findAllByTestId('env-plan-check');
    expect(checks.map(c => c.textContent?.replace(/\s+/g, ' ').trim())).toEqual([
      '✓ The env name', '✓ The source and its options',
      '✗ No env of this name, or Replace is on env analysis is registered; pass --force']);
    expect(view.getByTestId('env-build')).toBeDisabled();

    answers['POST /api/registry/envs/plan'] = () => response(OK_PLAN);
    await fireEvent.click(view.getByTestId('env-replace'));
    // The plan answered for the form before Replace: it is gone until Check.
    expect(view.queryByTestId('env-plan')).toBeNull();
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(view.getByTestId('env-build')).toBeEnabled());
    await fireEvent.click(view.getByTestId('env-build'));
    await view.findByTestId('env-progress');
    expect(posted('/api/registry/envs/build')).toEqual([expect.objectContaining({ token: 'tok-1', force: true, spec: 'conda:analysis' })]);
  });

  it('follows a build: its step, its streamed log, and the methods to register again', async () => {
    const onRegistered = vi.fn();
    const view = render(EnvRegisterDialog, { props: { onClose: () => {}, onRegistered, pollMs: 20 } });
    await fill(view, 'env-name', 'analysis');
    await fill(view, 'env-capture-env', 'analysis');
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(view.getByTestId('env-build')).toBeEnabled());
    await fireEvent.click(view.getByTestId('env-build'));

    await waitFor(() => expect(view.getByTestId('env-state')).toHaveTextContent('Building · step 2/3: downloading packages'));
    const [es] = FakeEventSource.instances;
    expect(es.url).toBe(`/api/registry/envs/builds/${BUILD_ID}/stream-logs?full=1`);
    es.send({ type: 'stdout', data: '#5 [2/3] RUN micromamba install' });
    es.send({ type: 'stdout', data: '#6 exporting to image' });
    await waitFor(() => expect(view.getByTestId('log-count')).toHaveTextContent('2 lines'));
    expect(view.getByTestId('log-pane')).toHaveTextContent('#6 exporting to image');

    answers[`GET /api/registry/envs/builds/${BUILD_ID}`] = () => response(build('done', {
      container: 'ghcr.io/lab/analysis:abc123', dependants: ['qc/report', 'qc/plot'] }));
    es.send({ type: 'terminal', status: 'done' });
    await waitFor(() => expect(view.getByTestId('env-state')).toHaveTextContent('✓ Registered'));
    expect(es.readyState).toBe(FakeEventSource.CLOSED);
    expect(view.getByTestId('env-dependants')).toHaveTextContent(
      "2 method(s) run env 'analysis' in their newest version");
    expect(view.getByTestId('env-dependants')).toHaveTextContent('qc/report');
    expect(onRegistered).toHaveBeenCalledTimes(1);
    expect(view.container.textContent).not.toContain(BUILD_ID);
  });

  it('shows a failed build with its log, and Cancel cancels a running one', async () => {
    const view = render(EnvRegisterDialog, { props: { onClose: () => {}, pollMs: 20 } });
    await fill(view, 'env-name', 'analysis');
    await fill(view, 'env-capture-env', 'analysis');
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(view.getByTestId('env-build')).toBeEnabled());
    await fireEvent.click(view.getByTestId('env-build'));
    await fireEvent.click(await view.findByTestId('env-cancel'));
    await waitFor(() => expect(view.getByTestId('env-state')).toHaveTextContent('■ Cancelled: nothing recorded'));
    expect(posted(`/api/registry/envs/builds/${BUILD_ID}/cancel`)).toHaveLength(1);
    expect(view.queryByTestId('env-cancel')).toBeNull();

    // Change and build again; this time the build fails.
    await fireEvent.click(view.getByTestId('env-edit'));
    expect((view.getByTestId('env-name') as HTMLInputElement).value).toBe('analysis');
    answers[`GET /api/registry/envs/builds/${BUILD_ID}`] = () => response(build('failed', {
      message: 'ERROR: docker build failed (exit 1). Log: .wfc/logs/register-env/analysis.log' }));
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(view.getByTestId('env-build')).toBeEnabled());
    await fireEvent.click(view.getByTestId('env-build'));
    // The dialog follows the build once the server answered; its log starts then.
    await view.findByTestId('env-progress');
    const es = FakeEventSource.instances.at(-1)!;
    es.send({ type: 'stdout', data: 'error: nothing provides python 9.9' });
    es.send({ type: 'terminal', status: 'failed' });
    const failed = await view.findByTestId('env-failed');
    expect(failed).toHaveTextContent('The build failed');
    expect(failed).toHaveTextContent('docker build failed (exit 1)');
    expect(failed).not.toHaveTextContent('ERROR:');
    expect(view.getByTestId('log-pane')).toHaveTextContent('nothing provides python 9.9');
  });

  it('shows the server refusing a second build of the name, and follows the running one', async () => {
    const running = build('running', { source: 'pixi:lab:analysis', startedBy: 'wfc register-env', thisServer: false });
    answers['POST /api/registry/envs/plan'] = () => response(OK_PLAN);
    answers['POST /api/registry/envs/build'] = () => response({
      kind: 'build_running', reasons: [], hint: null, running,
      message: 'ERROR: env analysis is being built (started 2026-12-02 10:00 from pixi:lab:analysis); wait for it or cancel it',
    }, 409);
    const view = render(EnvRegisterDialog, { props: { onClose: () => {} } });
    await fill(view, 'env-name', 'analysis');
    await fill(view, 'env-capture-env', 'analysis');
    await fireEvent.click(view.getByTestId('env-check'));
    await waitFor(() => expect(view.getByTestId('env-build')).toBeEnabled());
    await fireEvent.click(view.getByTestId('env-build'));
    expect(await view.findByTestId('env-refusal')).toHaveTextContent(
      'env analysis is being built (started 2026-12-02 10:00 from pixi:lab:analysis)');

    await fireEvent.click(view.getByTestId('env-follow'));
    expect(view.getByTestId('env-progress')).toHaveTextContent('pixi:lab:analysis');
    // Another process runs it: no Cancel here, and the dialog says where to cancel.
    expect(view.queryByTestId('env-cancel')).toBeNull();
    expect(view.getByTestId('env-progress')).toHaveTextContent('This build runs in another process');
  });
});
