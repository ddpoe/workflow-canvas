/**
 * Every load is one Ctrl+Z away, and a load over a running pipeline is
 * allowed (wfc-mcp catalog cases 23 and 26).
 *
 * Each load path replaces a pipeline put on the canvas by Import, and one
 * Ctrl+Z brings that pipeline back: its nodes and its name, and, read back
 * through Export, its variables. Tidy lays the nodes out and one Ctrl+Z puts
 * them back where they were. A load over a pipeline that is still running
 * goes ahead and says so; the notice's Watch in Canvas puts the running
 * pipeline back on the canvas, and Ctrl+Z brings back the canvas the load
 * replaced.
 *
 * What an undo restores of the bindings is covered by Vitest
 * (`builder/__tests__/undoStack.test.ts`): a binding reaches the page only
 * through a parameter row the Inspector has opened.
 *
 * Every route the page calls is served here, as in
 * `history-pipelines.spec.ts`.
 */
import { expect, test, type Page } from '@playwright/test';
import * as fs from 'node:fs';
import { setupRouteReplay } from '../../src/lib/__fixtures__/route-replay';
import { nodeState, type Timeline, type WorkflowStatusResponse } from '../../src/lib/__fixtures__/timelines';

/** A run as `/api/wfc/runs` lists it, with only what the Pipelines view reads set. */
function mkRun(id: string, pipelineId: string, status: string, timestamp: number) {
  return {
    id, module: 'mod_a', method: 'method_a', version: 1, timestamp, duration: 1.5, status,
    inputs: {}, outputs: {}, outputAvailability: {}, metrics: {}, dataSource: 'sample_a',
    parentRunIds: [], parents: [], versionIdentity: null, codeFingerprint: null, envName: null,
    envFingerprint: null, gitCommit: null, wfcVersion: null, pipelineDocHash: null,
    keyedUnderEarlierRule: false, experimentId: 'exp1', runName: `${pipelineId}/foo`, nid: 'v1',
    user: 'tester', favorite: false, pipelineId, pipelineName: pipelineId, scriptPath: null,
  };
}

const RUNS = [
  mkRun('r1', 'pipe_running', 'running', 1_700_003_000_000),
  mkRun('r3', 'pipe_done', 'success', 1_700_002_000_000),
];

const SUMMARIES = [
  { pipelineId: 'pipe_running', status: 'running', expected: 1, nodeOrder: ['n_foo'] },
  { pipelineId: 'pipe_done', status: 'succeeded', expected: 1, nodeOrder: null },
];

/** The pipeline Import puts on the canvas first: two placed nodes and a variable. */
const FIRST = {
  name: 'first',
  nodes: [
    { id: 'a_1', type: 'method', method: 'method_a', module: 'mod_a', params: {}, position: { x: 600, y: 400 } },
    { id: 'a_2', type: 'method', method: 'method_a', module: 'mod_a', params: {}, position: { x: 0, y: 0 } },
  ],
  links: [{ source: 'a_1', target: 'a_2', source_slot: 'output', target_slot: 'data' }],
  samples: ['sample_a'],
  variables: { threshold: { type: 'int', value: 150 } },
};

/** A one-node document named `name`, its node `id`. */
function oneNode(name: string, id: string) {
  return {
    name,
    nodes: [{ id, type: 'method', method: 'method_a', module: 'mod_a', params: {} }],
    links: [],
    samples: ['sample_a'],
  };
}

/** The status route reports pipe_running's one node running for as long as it is polled. */
const RUNNING: Timeline = [{
  delayMs: 0,
  payload: {
    job_id: 'pipe_running',
    overall_status: 'running',
    node_states: {
      n_foo: nodeState({ status: 'running', run_ids: ['r1'], tally: { running: 1, completed: 0, failed: 0 } }),
    },
    thread_alive: true,
    log: '',
    error: null,
  },
}];

/** The status route's answer for pipe_done: it has ended, its one node completed. */
const DONE: WorkflowStatusResponse = {
  job_id: 'pipe_done',
  overall_status: 'completed',
  node_states: {
    d_1: nodeState({ status: 'completed', run_ids: ['r3'], tally: { running: 0, completed: 1, failed: 0 } }),
  },
  thread_alive: false,
  log: '',
  error: null,
};

async function json(page: Page, url: string, body: unknown): Promise<void> {
  await page.route(url, route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }));
}

/** Serve every route the Builder and History call, with `mod_a.method_a` registered. */
async function setupRoutes(page: Page): Promise<void> {
  const methodA = {
    inputs: { data: { type: 'csv', required: true } },
    outputs: { output: { type: 'csv' } },
    params_schema: {},
    executor: 'python',
  };
  await json(page, '**/api/modules', { mod_a: { description: 'A', methods: { method_a: {
    ...methodA,
    env: 'container:base',
    versions: [{ label: 1, identity: '1'.repeat(40), registered_at: '2026-10-01T09:00:00Z', env: 'container:base', newest: true, ...methodA }],
  } } } });
  await json(page, '**/api/wfc/pipelines', SUMMARIES);
  await json(page, '**/api/wfc/runs', RUNS);
  await page.route('**/api/wfc/run/*', async (route) => {
    const m = route.request().url().match(/\/api\/wfc\/run\/([^/?]+)(?:\?.*)?$/);
    if (!m) { await route.fallback(); return; }
    const run = RUNS.find(r => r.id === decodeURIComponent(m[1]));
    if (!run) { await route.fulfill({ status: 404, body: 'not found' }); return; }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(run) });
  });
  await json(page, '**/api/wfc/run/*/cancelled-descendants', []);
  await json(page, '**/api/wfc/run/*/artifacts', []);
  await json(page, '**/api/wfc/modules', ['mod_a']);
  await json(page, '**/api/wfc/methods', [{ name: 'method_a', module: 'mod_a', script_path: null, env: 'x' }]);
  await json(page, '**/api/wfc/status', { loaded: true, path: '/x', modules: 1, runs: RUNS.length });
  await json(page, '**/api/dev/status', { dev: false });
  await json(page, '**/api/samples', []);
  await json(page, '**/api/workflow/pipe_done/editable', oneNode('pipe_done', 'd_1'));
  // Registered after any replayed status timeline, so pipe_done's own answer wins.
  await json(page, '**/api/workflow/status/pipe_done', DONE);
  await json(page, '**/api/workflow/pipe_running/editable', oneNode('pipe_running', 'n_foo'));
  await json(page, '**/api/runs/r3/lineage-pipeline', oneNode('lineage of r3', 'l_1'));
}

async function openBuilder(page: Page): Promise<void> {
  await page.locator('button.tab', { hasText: 'Builder' }).click();
}

async function openPipelinesView(page: Page): Promise<void> {
  await page.locator('button.tab', { hasText: 'History' }).click();
  await page.locator('.view-switcher .seg', { hasText: 'Pipelines' }).click();
}

/** Import `doc` through the Toolbar's file picker, discarding the canvas when asked. */
async function importDocument(page: Page, doc: unknown, asksFirst: boolean): Promise<void> {
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Import' }).click();
  await (await chooser).setFiles({
    name: 'pipeline.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(doc)),
  });
  if (asksFirst) await page.getByRole('button', { name: 'Discard and load' }).click();
}

/** The ids of the nodes on the canvas, in order. */
function canvasNodeIds(page: Page): Promise<(string | null)[]> {
  return page.locator('.svelte-flow__node').evaluateAll(
    nodes => nodes.map(node => node.getAttribute('data-id')));
}

/** Each node's position on the canvas, as its transform draws it. */
function positions(page: Page): Promise<Record<string, string>> {
  return page.locator('.svelte-flow__node').evaluateAll(nodes => Object.fromEntries(
    nodes.map(node => [node.getAttribute('data-id'), (node as HTMLElement).style.transform])));
}

/** Press Ctrl+Z with no text field focused. */
async function undoOnce(page: Page): Promise<void> {
  await page.locator('.toolbar .title').click();
  await page.keyboard.press('Control+z');
}

/** The canvas holds FIRST again: its nodes, name and variables. */
async function expectFirstBack(page: Page): Promise<void> {
  await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
  await expect(page.locator('input.pipeline-name')).toHaveValue('first');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export' }).click();
  const exported = JSON.parse(fs.readFileSync(await (await download).path(), 'utf-8'));
  expect(exported.name).toBe('first');
  expect(exported.variables).toEqual({ threshold: { type: 'int', value: 150 } });
}

/** Open the app on the Builder with FIRST imported. */
async function startWithFirst(page: Page): Promise<void> {
  await page.goto('/?fixture=history-pipelines');
  await page.waitForSelector('.view-switcher', { timeout: 10_000 });
  await openBuilder(page);
  await importDocument(page, FIRST, false);
  await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
}

test.describe('every load is one undo step (case 23)', () => {
  test('Import over a pipeline, then Ctrl+Z, gives back the pipeline with its name and variables', async ({ page }) => {
    await setupRoutes(page);
    await startWithFirst(page);

    await importDocument(page, oneNode('second', 'b_1'), true);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['b_1']);
    await expect(page.locator('input.pipeline-name')).toHaveValue('second');

    await undoOnce(page);
    await expectFirstBack(page);
  });

  test('Open in Canvas, then Ctrl+Z, gives back the pipeline it replaced', async ({ page }) => {
    await setupRoutes(page);
    await startWithFirst(page);

    await openPipelinesView(page);
    await page.locator('.pipeline-row', { hasText: 'pipe_done' }).locator('.open-btn').click();
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await expect(page.locator('.flash-toast')).toHaveText('Loaded pipe_done into canvas with its last run');
    await openBuilder(page);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['d_1']);
    await expect(page.locator('[data-id="d_1"] .status-label')).toContainText('completed');

    await undoOnce(page);
    await expectFirstBack(page);
  });

  test('Open lineage in Canvas, then Ctrl+Z, gives back the pipeline it replaced', async ({ page }) => {
    await setupRoutes(page);
    await startWithFirst(page);

    await openPipelinesView(page);
    const doneRow = page.locator('.pipeline-row', { hasText: 'pipe_done' });
    await doneRow.locator('.row-head').click();
    await doneRow.locator('.child-row[data-run-id="r3"]').click();
    await page.locator('.detail-panel').getByRole('button', { name: 'Open lineage in Canvas' }).click();
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await expect(page.locator('.flash-toast')).toHaveText('Loaded lineage for run r3 into canvas');
    await openBuilder(page);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['l_1']);

    await undoOnce(page);
    await expectFirstBack(page);
  });

  test('Watch in Canvas, then Ctrl+Z, gives back the pipeline it replaced and stops watching', async ({ page }) => {
    await setupRouteReplay(page, RUNNING, { jobId: 'pipe_running' });
    await setupRoutes(page);
    await startWithFirst(page);

    await openPipelinesView(page);
    await page.locator('.pipeline-row', { hasText: 'pipe_running' }).getByTestId('pipeline-watch').click();
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await expect(page.locator('.flash-toast')).toHaveText('Watching pipe_running in canvas');
    await openBuilder(page);
    await expect(page.locator('[data-id="n_foo"]')).toContainText(/running/i, { timeout: 8_000 });
    await expect(page.locator('.btn-stop')).toBeVisible();

    await undoOnce(page);
    await expectFirstBack(page);
    // The restored canvas is not the watched pipeline: Run is back.
    await expect(page.locator('.btn-run')).toBeVisible();
  });

  test('the demo load, then Ctrl+Z, gives back the empty canvas', async ({ page }) => {
    await setupRoutes(page);
    await json(page, '**/api/pipelines/demo', oneNode('demo', 'demo_1'));
    await page.goto('/?pipeline=demo');
    await expect.poll(() => canvasNodeIds(page), { timeout: 15_000 }).toEqual(['demo_1']);
    await expect(page.locator('input.pipeline-name')).toHaveValue('demo');

    await undoOnce(page);
    await expect(page.locator('.svelte-flow__node')).toHaveCount(0);
    await expect(page.locator('input.pipeline-name')).not.toHaveValue('demo');
  });

  test('Tidy lays the nodes out by depth, and Ctrl+Z puts them back where they were', async ({ page }) => {
    await setupRoutes(page);
    await page.goto('/?fixture=history-pipelines');
    await page.waitForSelector('.view-switcher', { timeout: 10_000 });
    await openBuilder(page);
    const tidy = page.getByRole('button', { name: 'Tidy' });
    // Nothing to lay out on an empty canvas.
    await expect(tidy).toBeDisabled();

    await importDocument(page, FIRST, false);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
    // The load kept the document's positions: a_1 sits right of and below a_2.
    const placed = await positions(page);
    expect(placed.a_1).toBe('translate(600px, 400px)');
    expect(placed.a_2).toBe('translate(0px, 0px)');

    await tidy.click();
    // Laid out by depth: a_1 feeds a_2, so a_2 is now right of a_1, level with it.
    await expect.poll(async () => {
      const p = await positions(page);
      const [x1, y1] = p.a_1.match(/-?[\d.]+/g)!.map(Number);
      const [x2, y2] = p.a_2.match(/-?[\d.]+/g)!.map(Number);
      return x2 > x1 && y2 === y1;
    }).toBe(true);

    await undoOnce(page);
    await expect.poll(() => positions(page)).toEqual(placed);
    // Tidy was one step: the load is the next one back.
    await undoOnce(page);
    await expect(page.locator('.svelte-flow__node')).toHaveCount(0);
  });
});

test.describe('a load over a running pipeline (case 26)', () => {
  /** Watch pipe_running, then open pipe_done over it. */
  async function loadOverRunning(page: Page): Promise<void> {
    await setupRouteReplay(page, RUNNING, { jobId: 'pipe_running' });
    await setupRoutes(page);
    await page.goto('/?fixture=history-pipelines');
    await page.waitForSelector('.view-switcher', { timeout: 10_000 });
    await page.locator('.view-switcher .seg', { hasText: 'Pipelines' }).click();
    await page.locator('.pipeline-row', { hasText: 'pipe_running' }).getByTestId('pipeline-watch').click();
    await openBuilder(page);
    await expect(page.locator('[data-id="n_foo"]')).toContainText(/running/i, { timeout: 8_000 });

    await openPipelinesView(page);
    await page.locator('.pipeline-row', { hasText: 'pipe_done' }).locator('.open-btn').click();
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await openBuilder(page);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['d_1']);
  }

  test('the load goes ahead and says the pipeline is still running; Watch in Canvas puts it back', async ({ page }) => {
    await loadOverRunning(page);

    const notice = page.getByTestId('still-running-notice');
    await expect(notice).toBeVisible();
    await expect(notice).toContainText('pipe_running is still running');
    await expect(notice).toContainText('Ctrl+Z');

    await notice.getByRole('button', { name: 'Watch in Canvas' }).click();
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await expect(notice).toHaveCount(0);
    await expect(page.locator('[data-id="n_foo"]')).toContainText(/running/i, { timeout: 8_000 });
    await expect(page.locator('.btn-stop')).toBeVisible();
  });

  test('Ctrl+Z after the load brings back the canvas it replaced', async ({ page }) => {
    await loadOverRunning(page);
    await expect(page.getByTestId('still-running-notice')).toBeVisible();

    await undoOnce(page);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['n_foo']);
    await expect(page.locator('input.pipeline-name')).toHaveValue('pipe_running');
  });
});
