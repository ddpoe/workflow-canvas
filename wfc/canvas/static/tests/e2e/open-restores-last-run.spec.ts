/**
 * Open in Canvas on a pipeline that has ended shows how it last ran.
 *
 * History's Open puts the pipeline's document on the canvas and reads its
 * status once: every node shows how it ended, and nothing runs. A step the
 * user stopped mid-run says why on the node and in the Inspector, and its
 * Output tab replays the log it wrote before it stopped. A failed step shows
 * its error. A draft-mode step whose draft's results were cleared since says
 * so, on the node and in its Output tab. The toolbar offers Run, not Stop.
 * When the status cannot be read, the document loads bare and the flash
 * says the last run could not be read.
 *
 * Every status answer is typed as the generated `WorkflowStatusResponse`,
 * so a shape the server does not send fails `npm run check`. The server
 * side of each shape is proven by the pytest cases.
 *
 * With `WFC_SHOTS_DIR` set, the tests keep a screenshot of each state for
 * review. Every route the page reads is served here, as in
 * `load-undo.spec.ts`.
 */
import { expect, test, type Page } from '@playwright/test';
import {
  nodeState,
  type WorkflowStatusResponse,
} from '../../src/lib/__fixtures__/timelines';

const PIPELINE_ID = 'pipe_restore';
const PIPELINE_NAME = 'segment-and-qc';
const SAMPLES = ['s1'];
const V1 = '1'.repeat(40);

/** An Input Selector feeding `load`, and three steps after it; `label` runs its draft. */
const DOC = {
  name: PIPELINE_NAME,
  nodes: [
    { id: 'n_in', type: 'input_selector', method: '', module: '', params: {}, samples: SAMPLES, source: 'registered', fan_mode: 'out', keep_going: true, position: { x: 0, y: 200 } },
    { id: 'n_load', type: 'method', method: 'load', module: 'demo', params: {}, position: { x: 260, y: 200 } },
    { id: 'n_seg', type: 'method', method: 'segment', module: 'demo', params: {}, position: { x: 560, y: 0 } },
    { id: 'n_qc', type: 'method', method: 'qc', module: 'demo', params: {}, position: { x: 560, y: 200 } },
    { id: 'n_label', type: 'method', method: 'label', module: 'demo', version: 'draft', folder: 'methods/label', params: {}, position: { x: 560, y: 400 } },
  ],
  links: [
    { source: 'n_in', target: 'n_load', source_slot: 'output', target_slot: 'data' },
    { source: 'n_load', target: 'n_seg', source_slot: 'out', target_slot: 'data' },
    { source: 'n_load', target: 'n_qc', source_slot: 'out', target_slot: 'data' },
    { source: 'n_load', target: 'n_label', source_slot: 'out', target_slot: 'data' },
  ],
  samples: SAMPLES,
};

const CONTRACT = {
  inputs: { data: { type: 'csv', required: true } },
  outputs: { out: { type: 'csv' } },
  params_schema: {},
  executor: 'python',
};

function registered() {
  return {
    ...CONTRACT, env: 'demo',
    versions: [{ label: 1, identity: V1, registered_at: '2026-10-01T09:00:00Z', env: 'demo', newest: true, ...CONTRACT }],
  };
}

const MODULES = {
  demo: {
    description: 'Demo module',
    methods: { load: registered(), segment: registered(), qc: registered(), label: registered() },
    drafts: { label: { kind: 'version', folder: 'methods/label', valid: true, reasons: [], env: 'demo', ...CONTRACT } },
  },
};

const QC_ERROR = 'ValueError: no cells above the 0.8 confidence threshold';
const CLEARED_REASON = 'replaced by the draft run of 14:31';

/**
 * The status of the ended pipeline, as the server answers it: the user
 * stopped it while `segment` ran, `qc` had failed, `load` completed, and
 * `label`'s draft results were replaced by a later draft run.
 */
const ENDED: WorkflowStatusResponse = {
  job_id: PIPELINE_ID,
  overall_status: 'cancelled',
  thread_alive: false,
  log: '',
  error: null,
  node_states: {
    n_load: nodeState({ status: 'completed', run_ids: ['r-load'], newest_started_run_id: 'r-load', tally: { running: 0, completed: 1, failed: 0 } }),
    n_seg: nodeState({ status: 'cancelled', cancel_reason: 'user', run_ids: ['r-seg'], newest_started_run_id: 'r-seg' }),
    n_qc: nodeState({ status: 'failed', run_ids: ['r-qc'], newest_started_run_id: 'r-qc', error: QC_ERROR, error_run_id: 'r-qc', error_sample: 's1', tally: { running: 0, completed: 0, failed: 1 } }),
    n_label: nodeState({ status: 'cleared', cleared_reason: CLEARED_REASON }),
  },
};

/** One frame of a run's recorded log, as `/api/wfc/run/<id>/stream-logs?full=1` sends it. */
type LogFrame = { type: 'stdout' | 'stderr'; data: string } | { type: 'terminal'; status: string; error_message?: string };

/** The log `segment` wrote before the user stopped it. */
const SEG_LOG: LogFrame[] = [
  { type: 'stdout', data: 'segmenting s1: tile 1/8' },
  { type: 'stdout', data: 'segmenting s1: tile 2/8' },
  { type: 'stdout', data: 'segmenting s1: tile 3/8' },
  { type: 'terminal', status: 'cancelled', error_message: 'Cancelled by user' },
];

/** A run as `/api/wfc/runs` lists it, with only what the Pipelines view reads set. */
function mkRun(id: string, nodeId: string, method: string, status: string, timestamp: number, extra: Record<string, unknown> = {}) {
  return {
    id, module: 'demo', method, version: 1, timestamp, duration: 1.5, status,
    inputs: {}, outputs: {}, outputAvailability: {}, metrics: {}, dataSource: 's1',
    parentRunIds: [], parents: [], versionIdentity: null, codeFingerprint: null, envName: null,
    envFingerprint: null, gitCommit: null, wfcVersion: null, pipelineDocHash: null,
    keyedUnderEarlierRule: false, experimentId: 'exp1', runName: `${PIPELINE_ID}/${method}`, nid: 'v1',
    user: 'tester', favorite: false, pipelineId: PIPELINE_ID, pipelineName: PIPELINE_NAME, scriptPath: null,
    nodeId, ...extra,
  };
}

const RUNS = [
  mkRun('r-load', 'n_load', 'load', 'success', 1_700_002_000_000),
  mkRun('r-seg', 'n_seg', 'segment', 'cancelled', 1_700_002_100_000, { cancelReason: 'user' }),
  mkRun('r-qc', 'n_qc', 'qc', 'failed', 1_700_002_200_000),
];

const SUMMARIES = [
  { pipelineId: PIPELINE_ID, status: 'cancelled', expected: 4, nodeOrder: ['n_load', 'n_seg', 'n_qc', 'n_label'] },
];

/**
 * Replay each run's recorded log to the Output tab: the page's EventSource
 * for a run's `stream-logs` URL sends that run's frames, in order. Any
 * other EventSource is the browser's own.
 */
async function serveRunLogs(page: Page, logs: Record<string, LogFrame[]>): Promise<void> {
  await page.addInitScript((recorded: Record<string, LogFrame[]>) => {
    const Real = window.EventSource;
    const STREAM = /\/api\/wfc\/run\/([^/?]+)\/stream-logs/;
    class RecordedLog {
      readyState = 0;
      onopen: ((e: Event) => void) | null = null;
      onmessage: ((e: MessageEvent) => void) | null = null;
      onerror: ((e: Event) => void) | null = null;
      private timers: number[] = [];
      constructor(public url: string) {
        const runId = decodeURIComponent(STREAM.exec(url)![1]);
        const frames = recorded[runId] ?? [{ type: 'terminal', status: 'success' }];
        frames.forEach((frame, i) => {
          this.timers.push(window.setTimeout(() => {
            this.readyState = 1;
            this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) }));
          }, 20 * (i + 1)));
        });
      }
      close() { this.readyState = 2; this.timers.forEach(t => clearTimeout(t)); }
      addEventListener() {}
      removeEventListener() {}
      dispatchEvent() { return true; }
    }
    window.EventSource = new Proxy(Real, {
      construct(target, args) {
        const url = String(args[0]);
        return STREAM.test(url) ? new RecordedLog(url) : Reflect.construct(target, args);
      },
    });
  }, logs);
}

/** Serve every route History and the Builder call; the status route answers `status`. */
async function setupRoutes(page: Page, status: WorkflowStatusResponse | 404): Promise<void> {
  const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/modules', r => r.fulfill(json(MODULES)));
  await page.route('**/api/samples', r => r.fulfill(json(SAMPLES)));
  await page.route('**/api/wfc/samples', r => r.fulfill(json([])));
  await page.route('**/api/dev/status', r => r.fulfill(json({ dev: false })));
  await page.route('**/api/wfc/pipelines', r => r.fulfill(json(SUMMARIES)));
  await page.route('**/api/wfc/runs', r => r.fulfill(json(RUNS)));
  await page.route('**/api/wfc/run/*', async (route) => {
    const m = route.request().url().match(/\/api\/wfc\/run\/([^/?]+)(?:\?.*)?$/);
    const run = m && RUNS.find(r => r.id === decodeURIComponent(m[1]));
    await route.fulfill(run ? json(run) : { status: 404, body: 'not found' });
  });
  await page.route('**/api/wfc/run/*/cancelled-descendants', r => r.fulfill(json([])));
  await page.route('**/api/wfc/run/*/artifacts', r => r.fulfill(json([])));
  await page.route('**/api/wfc/modules', r => r.fulfill(json(['demo'])));
  await page.route('**/api/wfc/methods', r => r.fulfill(json([])));
  await page.route('**/api/wfc/status', r => r.fulfill(json({ loaded: true, path: '/x', modules: 1, runs: RUNS.length })));
  await page.route('**/api/wfc/cache-status', r => r.fulfill(json({ rows: [], blocked_reason: null })));
  await page.route('**/api/workflow/validate', r => r.fulfill(json({ valid: true, errors: [], draftRefusals: [] })));
  await page.route('**/api/registry/drafts/snapshot-check', r => r.fulfill(json({
    drafts: [{ module: 'demo', method: 'label', state: 'current', contractChanged: false, filesUpdated: false, message: null }],
  })));
  await page.route(`**/api/workflow/${PIPELINE_ID}/editable`, r => r.fulfill(json(DOC)));
  await page.route(`**/api/workflow/status/${PIPELINE_ID}`, r => r.fulfill(
    status === 404
      ? { status: 404, contentType: 'application/json', body: JSON.stringify({ detail: 'not found' }) }
      : json(status),
  ));
}

/** Keep a screenshot for review when `WFC_SHOTS_DIR` names a folder. */
async function shot(page: Page, name: string): Promise<void> {
  const dir = process.env.WFC_SHOTS_DIR;
  if (dir) await page.screenshot({ path: `${dir}/${name}.png` });
}

/** Open the pipeline from History's Pipelines view; the canvas is empty, so nothing asks first. */
async function openFromHistory(page: Page): Promise<void> {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/?fixture=history-pipelines');
  await page.waitForSelector('.view-switcher', { timeout: 10_000 });
  await page.locator('.view-switcher .seg', { hasText: 'Pipelines' }).click();
  await page.locator('.pipeline-row', { hasText: PIPELINE_NAME }).locator('.open-btn').click();
}

const node = (page: Page, id: string) => page.locator(`.svelte-flow__node[data-id="${id}"]`);
const tab = (page: Page, name: string) => page.locator('.inspector .tabs .tab', { hasText: name });

test('Open on an ended pipeline shows how each step ended, with the stopped step\'s log and the cleared draft step', async ({ page }) => {
  await serveRunLogs(page, { 'r-seg': SEG_LOG });
  await setupRoutes(page, ENDED);
  await openFromHistory(page);
  await expect(page.locator('.flash-toast')).toHaveText(`Loaded ${PIPELINE_NAME} into canvas with its last run`);
  await page.locator('button.tab', { hasText: 'Builder' }).click();

  // Each step's mark, as it ended.
  await expect(node(page, 'n_load').locator('.status-label')).toContainText('completed');
  await expect(node(page, 'n_seg').locator('.status-label')).toContainText('■');
  await expect(node(page, 'n_seg').locator('.status-label')).toContainText(/cancelled/i);
  await expect(node(page, 'n_qc').locator('.status-label')).toContainText('✗');
  await expect(node(page, 'n_qc').locator('.status-label')).toContainText(/failed/i);
  const cleared = node(page, 'n_label').getByTestId('node-cleared');
  await expect(cleared).toHaveText('∅ results cleared');
  await expect(cleared).toHaveAttribute('title', `Results cleared: ${CLEARED_REASON}`);

  // Nothing runs: the toolbar offers Run, not Stop.
  await expect(page.locator('.btn-run')).toBeVisible();
  await expect(page.locator('.btn-stop')).toHaveCount(0);

  // The stopped step: why, above the tabs, and the log it wrote before it stopped.
  await node(page, 'n_seg').click();
  await expect(page.locator('.causality-banner')).toHaveText('Stopped by you');
  await tab(page, 'Output').click();
  const log = page.getByTestId('log-pane');
  await expect(log).toContainText('segmenting s1: tile 1/8');
  await expect(log).toContainText('segmenting s1: tile 3/8');
  await expect(page.locator('.output-run-id')).toHaveText('#r-seg');
  await shot(page, 'restored-cancelled-node');

  // The failed step: its error in the Inspector.
  await node(page, 'n_qc').click();
  await tab(page, 'Config').click();
  await expect(page.getByTestId('node-error-box')).toContainText(QC_ERROR);
  await shot(page, 'restored-failed-node');

  // The cleared draft step: the notice in its Output tab, and no log.
  await node(page, 'n_label').click();
  await tab(page, 'Output').click();
  await expect(page.getByTestId('cleared-notice')).toHaveText(`This step's draft results were cleared: ${CLEARED_REASON}.`);
  await expect(page.getByTestId('log-pane')).toHaveCount(0);
  await shot(page, 'cleared-draft-step');

  // Still nothing runs.
  await expect(page.locator('.btn-stop')).toHaveCount(0);
});

test('Open on a pipeline whose status the server has no record of loads the document only, and says so', async ({ page }) => {
  await setupRoutes(page, 404);
  await openFromHistory(page);
  const flash = page.locator('.flash-toast');
  await expect(flash).toHaveText(
    `Loaded ${PIPELINE_NAME} into canvas; its last run could not be read: the server has no record of it`);
  await page.locator('button.tab', { hasText: 'Builder' }).click();
  await expect(page.locator('.svelte-flow__node')).toHaveCount(5);
  await expect(flash).toBeVisible();
  await shot(page, 'document-only-flash');

  // No step shows a run, and Run is offered.
  for (const id of ['n_load', 'n_seg', 'n_qc']) {
    await expect(node(page, id).locator('.status-label')).toHaveCount(0);
  }
  await expect(node(page, 'n_label').getByTestId('node-cleared')).toHaveCount(0);
  await expect(page.locator('.btn-run')).toBeVisible();
  await expect(page.locator('.btn-stop')).toHaveCount(0);
});
