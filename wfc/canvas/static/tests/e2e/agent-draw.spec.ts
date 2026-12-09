/**
 * An agent draws into the open canvas, only with the user's say-so
 * (wfc-mcp catalog cases 20, 21, 24, 26, 27).
 *
 * A draw by pipeline id runs History's Open in Canvas, or Watch in Canvas
 * for a pipeline still running, and asks nothing past the bar: no
 * replace-the-canvas question and no switch-watch question. A draw over a
 * pipeline still running says so in the bar, and the load leaves it running.
 *
 * The canvas routes are served here by a small stand-in for the server: it
 * records each tab's pushes (the active tab is the one that pushed last),
 * the draws' answers and the settings file. The event stream is a route
 * answering `text/event-stream`: each request sends `connected`, then every
 * draw queued for that tab, then ends with `retry: 150`, so the browser's
 * EventSource reconnects at once and picks up the next draw. A reconnect
 * is also how the real stream behaves after a drop, and each one makes the
 * tab push its Builder again.
 */
import { expect, test, type Page } from '@playwright/test';
import { setupRouteReplay } from '../../src/lib/__fixtures__/route-replay';
import { nodeState, type WorkflowStatusResponse } from '../../src/lib/__fixtures__/timelines';

interface Push { tabId: string; pipeline: { name: string; nodes: unknown[] }; selection: string[]; stamp: string }

/** The stand-in server's state, shared by every page of a test. */
class FakeCanvasServer {
  pushes: Push[] = [];
  answers: Record<string, unknown>[] = [];
  patches: Record<string, unknown>[] = [];
  settings = { load_without_asking: false, always_allow: false, tidy_after_draw: true, path: '~/.wfc/settings.toml' };
  queued: Record<string, unknown>[] = [];
  private draws = 0;

  /** The last stamp `tabId` pushed: what an agent's `builder` read returns. */
  lastStamp(tabId: string): string {
    return [...this.pushes].reverse().find(p => p.tabId === tabId)!.stamp;
  }

  /** Queue a draw of `document` for `tabId`, with the stamp the agent read. */
  draw(tabId: string, document: unknown, stamp: string | null): string {
    const drawId = `d${++this.draws}`;
    this.queued.push({ type: 'draw', drawId, tabId, stamp, source: 'document', document });
    return drawId;
  }

  /** Queue a draw of the pipeline `pipelineId` for `tabId`, saying whether it is running. */
  drawPipeline(tabId: string, pipelineId: string, running: boolean, stamp: string | null): string {
    const drawId = `d${++this.draws}`;
    this.queued.push({ type: 'draw', drawId, tabId, stamp, source: 'pipeline', pipelineId, running });
    return drawId;
  }

  async install(page: Page): Promise<void> {
    await page.route('**/api/canvas/events*', async route => {
      const tab = new URL(route.request().url()).searchParams.get('tab')!;
      const mine = this.queued.filter(d => d.tabId === tab);
      this.queued = this.queued.filter(d => d.tabId !== tab);
      const frames = [{ type: 'connected', tabId: tab }, ...mine].map(e => `data: ${JSON.stringify(e)}\n\n`);
      await route.fulfill({ status: 200, contentType: 'text/event-stream', body: `retry: 150\n\n${frames.join('')}` });
    });
    await page.route('**/api/canvas/tabs/*', async route => {
      const tabId = decodeURIComponent(route.request().url().split('/').pop()!);
      this.pushes.push({ tabId, ...route.request().postDataJSON() });
      const tabCount = new Set(this.pushes.map(p => p.tabId)).size;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ tabId, active: true, tabCount }) });
    });
    await page.route('**/api/canvas/draws/*/answer', async route => {
      this.answers.push(route.request().postDataJSON());
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"late":false}' });
    });
    await page.route('**/api/canvas/settings', async route => {
      if (route.request().method() === 'PATCH') {
        const change = route.request().postDataJSON();
        this.patches.push(change);
        this.settings = { ...this.settings, ...change };
      }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(this.settings) });
    });
  }
}

async function json(page: Page, url: string, body: unknown): Promise<void> {
  await page.route(url, route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }));
}

/** Serve the Builder's own routes, with `mod_a.method_a` registered. */
async function setupRoutes(page: Page, server: FakeCanvasServer): Promise<void> {
  const methodA = { inputs: { data: { type: 'csv', required: true } }, outputs: { output: { type: 'csv' } }, params_schema: {}, executor: 'python' };
  await json(page, '**/api/modules', { mod_a: { description: 'A', methods: { method_a: {
    ...methodA, env: 'container:base',
    versions: [{ label: 1, identity: '1'.repeat(40), registered_at: '2026-10-01T09:00:00Z', env: 'container:base', newest: true, ...methodA }],
  } } } });
  await json(page, '**/api/wfc/pipelines', []);
  await json(page, '**/api/wfc/runs', []);
  await json(page, '**/api/wfc/samples', []);
  await json(page, '**/api/dev/status', { dev: false });
  await server.install(page);
}

const FIRST = {
  name: 'first',
  nodes: [
    { id: 'a_1', type: 'method', method: 'method_a', module: 'mod_a', params: {}, position: { x: 100, y: 100 } },
    { id: 'a_2', type: 'method', method: 'method_a', module: 'mod_a', params: {}, position: { x: 500, y: 100 } },
  ],
  links: [{ source: 'a_1', target: 'a_2', source_slot: 'output', target_slot: 'data' }],
  samples: [],
};

const DRAWN = {
  name: 'drawn by the agent',
  nodes: [
    { id: 'a_1', type: 'method', method: 'method_a', module: 'mod_a', params: {}, position: { x: 100, y: 100 } },
    { id: 'n_3', type: 'method', method: 'method_a', module: 'mod_a', params: {} },
  ],
  links: [{ source: 'a_1', target: 'n_3', source_slot: 'output', target_slot: 'data' }],
  samples: [],
};

function canvasNodeIds(page: Page): Promise<(string | null)[]> {
  return page.locator('.svelte-flow__node').evaluateAll(ns => ns.map(n => n.getAttribute('data-id')));
}

/** Open the Builder with FIRST imported, and wait until the tab has pushed it. */
async function startWithFirst(page: Page, server: FakeCanvasServer): Promise<string> {
  await page.goto('/');
  await page.waitForSelector('.svelte-flow', { timeout: 10_000 });
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Import' }).click();
  await (await chooser).setFiles({ name: 'p.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(FIRST)) });
  await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
  const tabId = await page.evaluate(() => sessionStorage.getItem('wfc.canvas.tabId'));
  await expect.poll(() => server.pushes.some(p => p.tabId === tabId && p.pipeline?.name === 'first')).toBe(true);
  return tabId!;
}

async function undoOnce(page: Page): Promise<void> {
  await page.locator('.toolbar .title').click();
  await page.keyboard.press('Control+z');
}

/** Edit the Builder: rename the pipeline. */
async function rename(page: Page, name: string): Promise<void> {
  await page.locator('input.pipeline-name').fill(name);
  await page.locator('input.pipeline-name').press('Tab');
}

const bar = (page: Page) => page.getByTestId('agent-draw-bar');
const overwrite = (page: Page) => page.getByTestId('agent-draw-overwrite');
const runningLine = (page: Page) => page.getByTestId('agent-draw-running');
/** The replace-the-canvas and switch-watch questions: a draw never asks them. */
const question = (page: Page) => page.locator('.confirm-overlay');

/** A one-node pipeline document named `name`, its node `id`. */
function oneNode(name: string, id: string) {
  return { name, nodes: [{ id, type: 'method', method: 'method_a', module: 'mod_a', params: {} }], links: [], samples: [] };
}

/** The node each running pipeline runs, as the status route reports it while it is polled. */
const RUNNING_NODE: Record<string, string> = { pipe_running: 'n_foo', pipe_other: 'n_bar' };

/**
 * Serve the Builder's routes, plus what opening and watching a pipeline by
 * id reads: the documents of `pipe_done` (ended), `pipe_running` and
 * `pipe_other` (both running), and the status route for each.
 */
async function setupPipelineRoutes(page: Page, server: FakeCanvasServer): Promise<void> {
  await setupRouteReplay(page, []);
  await setupRoutes(page, server);
  await json(page, '**/api/workflow/pipe_done/editable', oneNode('pipe_done', 'd_1'));
  await json(page, '**/api/workflow/pipe_running/editable', oneNode('pipe_running', 'n_foo'));
  await json(page, '**/api/workflow/pipe_other/editable', oneNode('pipe_other', 'n_bar'));
  await page.route('**/api/workflow/status/*', async route => {
    const jobId = decodeURIComponent(new URL(route.request().url()).pathname.split('/').pop()!);
    const node = RUNNING_NODE[jobId];
    const answer: WorkflowStatusResponse = node
      ? {
        job_id: jobId, overall_status: 'running', thread_alive: true, log: '', error: null,
        node_states: { [node]: nodeState({ status: 'running', run_ids: [`r_${node}`], tally: { running: 1, completed: 0, failed: 0 } }) },
      }
      // pipe_done has ended: its one node completed.
      : {
        job_id: jobId, overall_status: 'completed', thread_alive: false, log: '', error: null,
        node_states: { d_1: nodeState({ status: 'completed', run_ids: ['r_d_1'], tally: { running: 0, completed: 1, failed: 0 } }) },
      };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(answer) });
  });
}

/** Have the agent draw the running pipeline `pipelineId` by id, Load it, and wait until its node runs. */
async function watchByDraw(page: Page, server: FakeCanvasServer, tab: string, pipelineId: string): Promise<void> {
  const answered = server.answers.length;
  server.drawPipeline(tab, pipelineId, true, server.lastStamp(tab));
  await expect(bar(page)).toContainText(`An agent drew a pipeline: ${pipelineId}`);
  await bar(page).getByRole('button', { name: 'Load' }).click();
  await expect(page.locator(`[data-id="${RUNNING_NODE[pipelineId]}"]`)).toContainText(/running/i, { timeout: 8_000 });
  await expect(page.locator('.btn-stop')).toBeVisible();
  await expect.poll(() => server.answers.length).toBe(answered + 1);
  expect(server.answers[answered]).toMatchObject({ outcome: 'loaded_from_bar' });
  // The tab has sent the server its Builder with the watched pipeline on it.
  await expect.poll(() => server.pushes.some(p => p.tabId === tab && p.pipeline?.name === pipelineId)).toBe(true);
}

test.describe('an agent draws into the open canvas', () => {
  test('the bar asks; Load puts the drawing on, and Ctrl+Z twice brings back the earlier pipeline', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupRoutes(page, server);
    const tab = await startWithFirst(page, server);

    server.draw(tab, DRAWN, server.lastStamp(tab));
    await expect(bar(page)).toContainText('An agent drew a pipeline: drawn by the agent');
    await expect(bar(page)).toContainText('Load agent drawings without asking');
    await expect(overwrite(page)).toHaveCount(0);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
    await bar(page).getByRole('button', { name: 'Load' }).click();
    await expect(bar(page)).toHaveCount(0);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'n_3']);
    await expect.poll(() => server.answers.length).toBe(1);
    expect(server.answers[0]).toMatchObject({ outcome: 'loaded_from_bar', changed: false });
    expect((server.answers[0].document as { name: string }).name).toBe('drawn by the agent');

    // Tidy after the draw is on: the Tidy, then the draw.
    await undoOnce(page);
    await expect(page.locator('input.pipeline-name')).toHaveValue('drawn by the agent');
    await undoOnce(page);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'a_2']);
    await expect(page.locator('input.pipeline-name')).toHaveValue('first');
  });

  test('with Load agent drawings without asking set, the drawing loads with no bar', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupRoutes(page, server);
    const tab = await startWithFirst(page, server);

    server.draw(tab, DRAWN, server.lastStamp(tab));
    await expect(bar(page)).toBeVisible();
    await bar(page).getByLabel('Load agent drawings without asking').check();
    await expect.poll(() => server.patches).toEqual([{ load_without_asking: true }]);
    await bar(page).getByRole('button', { name: 'Dismiss' }).click();
    await expect.poll(() => server.answers.length).toBe(1);
    expect(server.answers[0]).toMatchObject({ outcome: 'dismissed', changed: false });

    server.draw(tab, DRAWN, server.lastStamp(tab));
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'n_3']);
    await expect(bar(page)).toHaveCount(0);
    await expect.poll(() => server.answers.length).toBe(2);
    expect(server.answers[1]).toMatchObject({ outcome: 'loaded_without_asking', changed: false });
  });

  test('a user edit since the read gets the overwrite warning, until Always allow is set', async ({ page }) => {
    const server = new FakeCanvasServer();
    server.settings.load_without_asking = true;
    await setupRoutes(page, server);
    const tab = await startWithFirst(page, server);

    const read = server.lastStamp(tab);
    await rename(page, 'my edits');
    server.draw(tab, DRAWN, read);
    await expect(overwrite(page)).toContainText('You changed the Builder since the agent read it');
    await expect(page.locator('input.pipeline-name')).toHaveValue('my edits');
    await bar(page).getByLabel('Always allow (let the agent overwrite my unsaved changes)').check();
    await expect.poll(() => server.patches).toEqual([{ always_allow: true }]);
    await bar(page).getByRole('button', { name: 'Dismiss' }).click();
    await expect.poll(() => server.answers.length).toBe(1);
    expect(server.answers[0]).toMatchObject({ outcome: 'dismissed', changed: true });
    expect((server.answers[0].document as { name: string }).name).toBe('my edits');

    // Always allow on: the next draw over an edit loads at once.
    await rename(page, 'more edits');
    server.draw(tab, DRAWN, read);
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'n_3']);
    await expect(bar(page)).toHaveCount(0);
    await expect.poll(() => server.answers.length).toBe(2);
    expect(server.answers[1]).toMatchObject({ outcome: 'overwrote_always_allow', changed: true });
  });

  test('moving nodes is not a change: the bar does not warn', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupRoutes(page, server);
    const tab = await startWithFirst(page, server);

    const read = server.lastStamp(tab);
    const node = page.locator('.svelte-flow__node[data-id="a_2"]');
    const box = (await node.boundingBox())!;
    await page.mouse.move(box.x + 20, box.y + 10);
    await page.mouse.down();
    await page.mouse.move(box.x + 140, box.y + 160, { steps: 8 });
    await page.mouse.up();

    server.draw(tab, DRAWN, read);
    await expect(bar(page)).toBeVisible();
    await expect(overwrite(page)).toHaveCount(0);
    await bar(page).getByRole('button', { name: 'Load' }).click();
    await expect.poll(() => server.answers.length).toBe(1);
    expect(server.answers[0]).toMatchObject({ outcome: 'loaded_from_bar', changed: false });
  });

  test('two tabs: each has its own id and sends its own edits, and a draw reaches only its tab', async ({ browser }) => {
    const server = new FakeCanvasServer();
    const context = await browser.newContext({ ignoreHTTPSErrors: true });
    const one = await context.newPage();
    const two = await context.newPage();
    await setupRoutes(one, server);
    await setupRoutes(two, server);
    const tabOne = await startWithFirst(one, server);
    const tabTwo = await startWithFirst(two, server);
    expect(tabOne).not.toBe(tabTwo);

    // Each tab sends its own edit under its own id, so the server's active
    // tab (the last to push) follows the tab the user works in. The stand-in
    // stream reconnects all the time and each reconnect pushes too, so the
    // order is read from the pushes that carry each edit.
    const lastWith = (tabId: string, name: string) =>
      server.pushes.map((p, i) => (p.tabId === tabId && p.pipeline?.name === name ? i : -1))
        .reduce((a, b) => Math.max(a, b), -1);
    await rename(one, 'edited in one');
    await expect.poll(() => lastWith(tabOne, 'edited in one')).toBeGreaterThan(-1);
    await rename(two, 'edited in two');
    await expect.poll(() => lastWith(tabTwo, 'edited in two')).toBeGreaterThan(-1);
    expect(server.pushes.some(p => p.tabId === tabTwo && p.pipeline?.name === 'edited in one')).toBe(false);
    expect(server.pushes.some(p => p.tabId === tabOne && p.pipeline?.name === 'edited in two')).toBe(false);
    const firstEdit = server.pushes.findIndex(p => p.tabId === tabTwo && p.pipeline?.name === 'edited in two');
    expect(firstEdit).toBeGreaterThan(server.pushes.findIndex(p => p.tabId === tabOne && p.pipeline?.name === 'edited in one'));

    server.draw(tabTwo, DRAWN, server.lastStamp(tabTwo));
    await expect(bar(two)).toBeVisible();
    await one.waitForTimeout(600);
    await expect(bar(one)).toHaveCount(0);
    await context.close();
  });
});

test.describe('a draw by pipeline id, and a draw over a running pipeline (case 26)', () => {
  test('a draw by pipeline id opens it in Canvas over the user\'s pipeline, with no replace question', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupPipelineRoutes(page, server);
    const tab = await startWithFirst(page, server);

    server.drawPipeline(tab, 'pipe_done', false, server.lastStamp(tab));
    await expect(bar(page)).toContainText('An agent drew a pipeline: pipe_done');
    await expect(runningLine(page)).toHaveCount(0);
    await bar(page).getByRole('button', { name: 'Load' }).click();
    await expect.poll(() => canvasNodeIds(page)).toEqual(['d_1']);
    await expect(question(page)).toHaveCount(0);
    await expect(page.locator('input.pipeline-name')).toHaveValue('pipe_done');
    // The ended pipeline shows how it last ran, and nothing runs.
    await expect(page.locator('.flash-toast')).toHaveText('Loaded pipe_done into canvas with its last run');
    await expect(page.locator('[data-id="d_1"] .status-label')).toContainText('completed');
    await expect(page.locator('.btn-stop')).toHaveCount(0);
    await expect.poll(() => server.answers.length).toBe(1);
    expect(server.answers[0]).toMatchObject({ outcome: 'loaded_from_bar', changed: false });
    expect((server.answers[0].document as { name: string }).name).toBe('pipe_done');
  });

  test('a draw by pipeline id of a running pipeline watches it, and over another watched one asks no switch question', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupPipelineRoutes(page, server);
    const tab = await startWithFirst(page, server);

    // Over the user's pipeline: Watch in Canvas, with no replace question.
    await watchByDraw(page, server, tab, 'pipe_running');
    await expect(question(page)).toHaveCount(0);

    // Over a watched pipeline that still runs: the bar names it, and the
    // load switches to the drawn one with no switch-watch question.
    server.drawPipeline(tab, 'pipe_other', true, server.lastStamp(tab));
    await expect(runningLine(page)).toContainText('pipe_running is still running');
    await bar(page).getByRole('button', { name: 'Load' }).click();
    await expect(page.locator('[data-id="n_bar"]')).toContainText(/running/i, { timeout: 8_000 });
    await expect(question(page)).toHaveCount(0);
    await expect(page.locator('input.pipeline-name')).toHaveValue('pipe_other');
    await expect.poll(() => server.answers.length).toBe(2);
    expect(server.answers[1]).toMatchObject({ outcome: 'loaded_from_bar' });
  });

  test('a draw over a running pipeline says it is still running; Load leaves it running, and Watch in Canvas brings it back', async ({ page }) => {
    const server = new FakeCanvasServer();
    await setupPipelineRoutes(page, server);
    const tab = await startWithFirst(page, server);
    await watchByDraw(page, server, tab, 'pipe_running');

    server.draw(tab, DRAWN, server.lastStamp(tab));
    await expect(bar(page)).toContainText('An agent drew a pipeline: drawn by the agent');
    await expect(runningLine(page)).toContainText('pipe_running is still running. Loading leaves it running');
    await bar(page).getByRole('button', { name: 'Load' }).click();
    await expect.poll(() => canvasNodeIds(page)).toEqual(['a_1', 'n_3']);
    await expect.poll(() => server.answers.length).toBe(2);
    expect(server.answers[1]).toMatchObject({ outcome: 'loaded_from_bar' });

    const notice = page.getByTestId('still-running-notice');
    await expect(notice).toContainText('pipe_running is still running');
    await notice.getByRole('button', { name: 'Watch in Canvas' }).click();
    // The user's own load asks before it replaces the drawn pipeline.
    await page.getByRole('button', { name: 'Discard and load' }).click();
    await expect(page.locator('[data-id="n_foo"]')).toContainText(/running/i, { timeout: 8_000 });
    await expect(page.locator('.btn-stop')).toBeVisible();
  });
});
