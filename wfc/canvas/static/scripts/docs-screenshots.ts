/**
 * Capture userdocs screenshots from a live canvas serving the wfc demo
 * project.  Drives the real app and writes PNGs into
 * userdocs/guide/_images/ for the Canvas how-to page.  The one exception is
 * the Envs dialog: its build routes are the e2e spec's stand-in
 * (`tests/e2e/fixtures/envBuilds.ts`), so no env is built for the shots.
 *
 * Two modes:
 *
 *   npx tsx scripts/docs-screenshots.ts [baseURL]
 *     Capture the main shot set from an already-running demo canvas
 *     (default http://localhost:8500).  Assumes the demo pipeline has
 *     been run so History has content.
 *
 *   npx tsx scripts/docs-screenshots.ts --cache-sequence [dir] [port]
 *     Scaffold a FRESH demo project (default: a new directory under the
 *     OS temp dir, on port 8501; the dir must be outside this repo), run
 *     the demo pipeline twice, and capture the still-running notice a load
 *     over the first run shows, and
 *     the Lineages view after each run: first run (everything executes,
 *     no CACHED pills) and second run (its upstream steps cache-hit; the
 *     plot step executes again).  Then open and crop the run detail's
 *     Cache-key inputs card for the plot run the second run re-executed
 *     (the newest non-cached plot run, slots and params tables open) and
 *     for a preprocess run it reused (slots table open).
 *     Leaves any canvas on other ports untouched.
 *
 * Overview shots are full-viewport; detail shots (inspector, variables
 * panel, run detail panel on its Artifacts tab with one image preview open,
 * and on its Overview tab) are element crops so they stay readable at
 * doc-page width; the artifact viewer on that image is full-viewport.
 * Everything is captured at 2x device scale.
 */
import { chromium, type Locator, type Page } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import * as path from 'node:path';
import * as fs from 'node:fs';
import * as os from 'node:os';
import { fileURLToPath } from 'node:url';
import { box, clearLabels, drawCallouts, sideLabels, textBox, type Box, type CalloutBox } from './docs-labels.js';
import { FakeEnvBuilds } from '../tests/e2e/fixtures/envBuilds.js';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(scriptDir, '../../../..');
const OUT = path.join(REPO_ROOT, 'userdocs', 'guide', '_images');

const VIEWPORT = { width: 1440, height: 900 };

async function settle(page: Page, ms = 600): Promise<void> {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.waitForTimeout(ms);
}

async function shot(target: Page | Locator, name: string, clip?: Box): Promise<void> {
  const file = path.join(OUT, name);
  if (clip) await (target as Page).screenshot({ path: file, clip });
  else await target.screenshot({ path: file });
  console.log(`  ✓ ${name}`);
}

/** Press History's Descendants card zoom (in or out) until it reads `percent`. */
async function setDescendantsZoom(page: Page, percent: number): Promise<void> {
  const level = page.getByTestId('descendants-zoom-level');
  for (let i = 0; i < 30; i++) {
    const now = parseInt((await level.innerText()).replace('%', ''), 10);
    if (now === percent) return;
    const dir = now < percent ? 'Zoom in' : 'Zoom out';
    await page.locator(`[data-testid="descendants-zoom"] button[aria-label="${dir}"]`).click();
    await page.waitForTimeout(80);
  }
  throw new Error(`The Descendants zoom never read ${percent}%`);
}

async function openHistoryLineages(page: Page): Promise<void> {
  await page.locator('.tabs button.tab', { hasText: 'History' }).click();
  await page.waitForSelector('.view-switcher', { timeout: 20_000 });
  await page.locator('.view-switcher .seg', { hasText: 'Lineages' }).click();
  await page.waitForSelector('.path-node', { timeout: 20_000 });
  await settle(page);
}

/** Read a status-summary bucket count, e.g. summaryCount(page, 'success'). */
async function summaryCount(page: Page, bucket: string): Promise<number> {
  const text = await page
    .locator(`.status-summary .summary-${bucket}`)
    .innerText()
    .catch(() => '0');
  const m = text.match(/(\d+)/);
  return m ? parseInt(m[1], 10) : 0;
}

/**
 * Shoot the agent bar, then its overwrite warning, from two real draws.
 *
 * The draws go through the canvas's own draw route into this page's tab,
 * as an agent's would: the Builder's demo pipeline under another name, sent
 * with the stamp read first. The second draw follows a rename in the
 * Builder, so the bar warns. Both are dismissed and the name put back. The
 * bar shows only while the user's settings ask, so the two asking settings
 * are turned off for the shots and put back after. A draw the check refuses
 * never reaches the canvas, so there is no canvas shot of one.
 */
async function shotAgentBar(page: Page, base: string): Promise<void> {
  const headers = { 'Content-Type': 'application/json' };
  const api = (route: string, init?: RequestInit) => fetch(new URL(route, base), init);
  const setSettings = (change: Record<string, boolean>) =>
    api('/api/canvas/settings', { method: 'PATCH', headers, body: JSON.stringify(change) });
  const tab = await page.evaluate(() => sessionStorage.getItem('wfc.canvas.tabId'));
  if (!tab) throw new Error('The canvas page has no tab id');
  const before = await (await api('/api/canvas/settings')).json();
  await setSettings({ load_without_asking: false, always_allow: false });
  try {
    // Let the page send its Builder, then read it as an agent's `builder` does.
    await settle(page, 800);
    const read = await (await api(`/api/canvas/builder?tab=${tab}`)).json();
    const document = { ...read.pipeline, name: `${read.pipeline.name} (drawn by an agent)` };
    const draw = () => api('/api/canvas/draw', {
      method: 'POST', headers, body: JSON.stringify({ document, stamp: read.stamp, tab, wait_seconds: 0 }),
    });
    const bar = page.getByTestId('agent-draw-bar');

    await draw();
    await bar.waitFor({ timeout: 10_000 });
    await settle(page, 300);
    await shot(bar, 'builder-agent-bar.png');
    await bar.getByRole('button', { name: 'Dismiss' }).click();

    const name = page.locator('input.pipeline-name');
    await name.fill(`${read.pipeline.name} (my edits)`);
    await name.press('Tab');
    await draw();
    await page.getByTestId('agent-draw-overwrite').waitFor({ timeout: 10_000 });
    await settle(page, 300);
    await shot(bar, 'builder-agent-overwrite.png');
    await bar.getByRole('button', { name: 'Dismiss' }).click();
    await name.fill(read.pipeline.name);
    await name.press('Tab');
  } finally {
    await setSettings({ load_without_asking: before.load_without_asking, always_allow: before.always_allow });
  }
}

/**
 * Shoot the Envs dialog (crops): each source, the plan, a build's progress
 * with its streamed log, a failed build with its log, and a cancelled build.
 *
 * The env-build routes are the e2e spec's stand-in (`FakeEnvBuilds`), so no
 * env is built and nothing is written to the project or `~/.wfc`; the
 * Registry and its Envs list are the live canvas's. The page's log-stream
 * EventSource is installed before the first load (`captureMain`).
 */
async function shotEnvDialog(page: Page): Promise<void> {
  const fake = new FakeEnvBuilds();
  await fake.route(page);
  try {
    await page.locator('.sub-tab', { hasText: 'Envs' }).click();
    const open = async () => {
      await page.getByRole('button', { name: '+ Register env' }).click();
      const d = page.getByTestId('env-dialog');
      await d.waitFor({ timeout: 10_000 });
      return d;
    };
    let dialog = await open();
    await dialog.getByTestId('env-name').fill('analysis');
    await dialog.getByTestId('env-capture-env').fill('analysis');
    await shot(dialog, 'registry-env-source-capture.png');
    await dialog.getByTestId('env-source-uv').click();
    await dialog.getByTestId('env-uv-folder').fill('tools/aligner');
    await dialog.getByTestId('env-uv-groups').fill('plots, gpu');
    await shot(dialog, 'registry-env-source-uv.png');
    await dialog.getByTestId('env-source-from').click();
    await dialog.getByTestId('env-from-path').fill('envs/pixi.lock');
    await shot(dialog, 'registry-env-source-from.png');
    await dialog.getByTestId('env-source-byo').click();
    await dialog.getByTestId('env-byo-image').fill('docker://ghcr.io/lab/aligner:1.0');
    await shot(dialog, 'registry-env-source-byo.png');

    // The plan, then the build it allows, then the build failing.
    await dialog.getByTestId('env-source-capture').click();
    await dialog.getByTestId('env-check').click();
    await dialog.getByTestId('env-plan').waitFor({ timeout: 10_000 });
    await shot(dialog, 'registry-env-plan.png');
    await dialog.getByTestId('env-build').click();
    fake.log('analysis', '#5 [2/3] RUN micromamba install -y -n base -f /tmp/env.yaml', 'Transaction: 112 packages');
    fake.step('analysis', 'step 2/3: RUN micromamba install -y -n base -f /tmp/env.yaml');
    await page.waitForFunction(
      () => document.querySelector('[data-testid="env-state"]')?.textContent?.includes('step 2/3'),
      undefined, { timeout: 10_000 });
    await settle(page, 300);
    await shot(dialog, 'registry-env-progress.png');
    fake.log('analysis', 'error    libmamba Could not solve for environment specs',
             '    └─ python 9.9** does not exist (perhaps a typo or a missing channel).');
    fake.end('analysis', 'failed', {
      message: 'ERROR: docker build failed (exit 1). Log: .wfc/logs/register-env/analysis.log' });
    await dialog.getByTestId('env-failed').waitFor({ timeout: 10_000 });
    await settle(page, 300);
    await shot(dialog, 'registry-env-failed.png');

    // Change and build again, then cancel it.
    await dialog.getByTestId('env-edit').click();
    await dialog.getByTestId('env-check').click();
    await dialog.getByTestId('env-plan').waitFor({ timeout: 10_000 });
    await dialog.getByTestId('env-build').click();
    await dialog.getByTestId('env-cancel').click();
    await page.waitForFunction(
      () => document.querySelector('[data-testid="env-state"]')?.textContent?.includes('Cancelled'),
      undefined, { timeout: 10_000 });
    await settle(page, 300);
    await shot(dialog, 'registry-env-cancelled.png');
    await dialog.getByRole('button', { name: 'Close' }).click();
    dialog = page.getByTestId('env-dialog');
    await dialog.waitFor({ state: 'detached', timeout: 10_000 });
  } finally {
    await fake.unroute();
  }
}

// ---------------------------------------------------------------------
// Main shot set (running server, history already populated)
// ---------------------------------------------------------------------
async function captureMain(base: string): Promise<void> {
  const browser = await chromium.launch();
  const page = await browser.newPage({
    viewport: VIEWPORT,
    deviceScaleFactor: 2,
  });
  // History's Descendants cards open at 100%, not Fit, so the shot shows
  // more than one sample's tree (the zoom box still shows in its corner).
  // The Registry's contract column opens at 50% of the panel, not 30%, so
  // the parameters' descriptions are not cut with "…".
  await page.addInitScript(() => {
    localStorage.setItem('wfc.history.descendantsZoom', '100');
    localStorage.setItem('wfc.registry.contractWidth', '50');
  });
  // The Envs dialog's shots answer its build routes with the e2e stand-in;
  // its log-stream EventSource has to be in the page from the first load.
  await FakeEnvBuilds.streamScript(page);

  // ---- Builder with the demo pipeline loaded --------------------
  console.log('Builder…');
  await page.goto(`${base}/?pipeline=demo`);
  await page.waitForSelector('.svelte-flow__node', { timeout: 15_000 });
  await page.waitForFunction(
    () => document.querySelectorAll('.svelte-flow__node').length >= 6,
    undefined,
    { timeout: 15_000 },
  );
  await settle(page);
  // The Runs Preview panel opens across the canvas's lower half; close it
  // so the pipeline fills the shot, then fit the view to the nodes.
  const previewClose = page.locator('.runs-preview-panel .close-btn');
  if (await previewClose.isVisible().catch(() => false)) {
    await previewClose.click();
    await page.locator('.svelte-flow__controls-fitview').click().catch(() => {});
    await settle(page);
  }
  await shot(page, 'builder-demo-pipeline.png');

  // ---- The Toolbar's actions, Tidy among them (crop) ------------
  // Tidy lays every node out in pipeline order; Ctrl+Z undoes it.
  await shot(page.locator('.toolbar .actions'), 'builder-tidy-button.png');

  // ---- The agent bar and its overwrite warning (crops) ----------
  console.log('Agent bar…');
  await shotAgentBar(page, base);

  // ---- Inspector with a method node selected (panel crop) -------
  const labelNode = page.locator('.svelte-flow__node', { hasText: 'label' }).first();
  await labelNode.click();
  await settle(page, 400);
  await shot(page.locator('.inspector'), 'builder-inspector.png');

  // ---- Options picker: summarize's group_by, the list open (crop) --
  // group_by takes its options from `data`, wired to label's `labeled`
  // output: the four sample columns and `label`, built from label_column.
  console.log('Options picker…');
  const summarizeNode = page.locator('.svelte-flow__node', { hasText: 'summarize' }).first();
  await summarizeNode.click();
  await settle(page, 400);
  const groupBy = page.locator('.inspector .param-block')
    .filter({ has: page.locator('.pname', { hasText: 'group_by' }) });
  await groupBy.getByTestId('options-chevron').click();
  await groupBy.getByTestId('options-list').waitFor({ timeout: 15_000 });
  await settle(page, 400);
  await shot(page.locator('.inspector'), 'builder-options-picker.png');
  await page.keyboard.press('Escape');

  // ---- Pipeline Variables panel (crop) + bound param row (crop) -
  console.log('Pipeline variables…');
  const pvBody = page.locator('.pv-body');
  if (!(await pvBody.isVisible().catch(() => false))) {
    await page.getByTestId('pv-toggle-collapse').click();
  }
  await page.getByTestId('pv-add-variable').click();
  // Short name: the panel's name column truncates longer identifiers.
  await page.getByTestId('pv-new-name').fill('val_col');
  await page.getByTestId('pv-new-value').fill('intensity');
  await page.getByTestId('pv-confirm-add').click();
  await page.waitForSelector('[data-testid="pv-row"]');
  await shot(page.locator('.pv-panel'), 'builder-variables-panel.png');

  // Widen the inspector (drag its left edge) so the bound param's
  // `→ val_col` chip stays on one line in the crop.
  const inspectorEdge = page.locator('.resize-handle').nth(1);
  const edge = await inspectorEdge.boundingBox();
  if (edge) {
    const x = edge.x + edge.width / 2;
    const y = edge.y + edge.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x - 100, y, { steps: 5 });
    await page.mouse.up();
  }

  const plotNode = page.locator('.svelte-flow__node', { hasText: 'plot' }).first();
  await plotNode.click();
  await settle(page, 400);
  const bindBtn = page.getByTestId('open-bind-picker').first();
  if (await bindBtn.isVisible().catch(() => false)) {
    await bindBtn.click();
    await page.getByTestId('bind-picker-item').first().click();
    await settle(page, 400);
    // Just the bound param block — the full inspector is too tall here.
    await shot(
      page.locator('.param-block', { hasText: 'value_column' }).first(),
      'builder-bound-param.png',
    );
  } else {
    console.warn('  ! bind button not visible — skipping builder-bound-param.png');
  }

  // ---- Registry: methods with an open method, its contract tables ---
  // Also the one Registry picture on "A Tour of the Demo" (tutorials/wfc-demo,
  // section "The Registry"): it must stay a demo capture, with a demo method
  // open beside its script.
  console.log('Registry…');
  await page.locator('.tabs button.tab', { hasText: 'Registry' }).click();
  await page.locator('.sub-tab', { hasText: 'Methods' }).click();
  await page.waitForSelector('[data-testid="method-row"]', { timeout: 15_000 });
  // preprocess, with both its params opened to their details (description,
  // required); inputs and outputs stay closed.
  await page.locator('[data-testid="method-row"][data-method-key$="::__demo__preprocess"]').click();
  await page.getByTestId('contract-tables').waitFor({ timeout: 15_000 });
  const paramTable = page.locator('[data-testid="contract-table"][data-kind="param"]');
  const paramToggles = paramTable.getByTestId('row-toggle');
  const paramCount = await paramToggles.count();
  for (let i = 0; i < paramCount; i++) {
    const toggle = paramToggles.nth(i);
    if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click();
  }
  await page.waitForFunction(
    n => document.querySelectorAll(
      '[data-testid="contract-table"][data-kind="param"] [data-testid="contract-details"]').length === n,
    paramCount,
    { timeout: 15_000 },
  );
  await settle(page, 300);
  // A description is a disabled button unless its text is cut; a cut one is
  // opened, so the shot still shows its whole text.
  const descriptions = paramTable.getByTestId('contract-description');
  for (let i = 0; i < await descriptions.count(); i++) {
    const d = descriptions.nth(i);
    if (await d.isEnabled()) {
      console.warn(`  ! a param description is cut ("${(await d.innerText()).trim()}"): opening it`);
      await d.click();
    }
  }
  await settle(page);
  await shot(page, 'registry-methods.png');

  // ---- Registry: the Envs dialog (crops, build routes mocked) ---
  console.log('Envs dialog…');
  await shotEnvDialog(page);

  // ---- History: Descendants and Pipelines -----------------------
  // history-descendants.png is also the first History picture on "A Tour of
  // the Demo" (tutorials/wfc-demo, section "History"), whose text says it
  // shows a tree of five run cards for each sample after the first run.  It
  // is labelled: the first sample's heading, its first run, the run that
  // used that run's output, and the next sample's tree.
  console.log('History…');
  await page.locator('.tabs button.tab', { hasText: 'History' }).click();
  await page.waitForSelector('.tree-card', { timeout: 20_000 });
  await settle(page);
  const success = await summaryCount(page, 'success');
  const cached = await summaryCount(page, 'cached');
  if (await page.locator('.status-summary .summary-success').count() === 0) {
    console.warn('  ! History shows no status summary: the run counts could not be checked');
  } else if (success !== 15 || cached !== 0) {
    console.warn(`  ! History shows ${success} success / ${cached} cached, not 15 / 0: ` +
      `the History shots will not match the tour (run the demo exactly once with its defaults)`);
  }
  const sections = page.locator('.descendants-view .section');
  const first = sections.nth(0);
  const firstCards = await first.locator('.tree-card').evaluateAll(
    els => els.map(e => e.getBoundingClientRect().right),
  );
  const column = Math.max(...firstCards) + 80;
  await sideLabels(page, [
    { box: await textBox(first.locator('.section-label')), text: 'Sample: the runs below started from it' },
    { box: await box(first.locator('.tree-row').nth(0).locator('.tree-card')), text: 'Run: one step on this sample' },
    { box: await box(first.locator('.tree-row').nth(1).locator('.tree-card')), text: 'Run that used the output of the run above it' },
    { box: await textBox(sections.nth(1).locator('.section-label')), text: 'The next sample’s tree' },
  ], column);
  await page.waitForTimeout(200);
  await shot(page, 'history-descendants.png');
  await clearLabels(page);

  // ---- One Descendants card with its parts named (crop) ---------
  // history-card-parts.png: ctrl_01's label run at 200% card zoom, alone on
  // the view's background, with a label beside each part of the card.  No
  // card has been clicked yet, so none carries the selection glow.
  console.log('Card parts…');
  await setDescendantsZoom(page, 200);
  await settle(page, 300);
  const card = page.locator('.descendants-view .section')
    .filter({ has: page.locator('.section-label', { hasText: 'ctrl_01' }) })
    .locator('.tree-card', { hasText: '__demo__label' }).first();
  await card.evaluate(el => {
    el.closest('.tree-row')?.setAttribute('data-tour-keep', '');
    const style = document.createElement('style');
    style.dataset.tourLabel = '1';
    // Hide the rest of the view and move the row clear of the left edge, so
    // the left labels have room (the row's zoom doubles its margin on screen).
    style.textContent =
      '.descendants-view .section:not(:has([data-tour-keep])),' +
      '.descendants-view .section-label,' +
      '.descendants-view .tree-row:not([data-tour-keep]),' +
      '.tree-row[data-tour-keep] > .caret,' +
      '.tree-row[data-tour-keep] > .caret-spacer,' +
      '.tree-row[data-tour-keep] > .connector,' +
      '.descendants-view .zoom-box { display: none !important; }' +
      '.tree-row[data-tour-keep] { padding-left: 0 !important; margin: 40px 0 0 110px !important; }';
    document.head.appendChild(style);
  });
  await page.waitForTimeout(300);
  const u = 2;  // the card zoom
  const cardBox = await box(card);
  const line2 = await textBox(card.locator('.card-line2'));
  const parts: CalloutBox[] = [
    { box: await box(card.locator('.status-dot')), text: 'Status', side: 'left' },
    { box: await box(card.locator('.kv').filter({ has: page.locator('.card-nid') })), text: 'Run name', side: 'left' },
    { box: { x: cardBox.x, y: line2.y, width: 4 * u, height: line2.height }, text: 'Module colour', side: 'left' },
    { box: await box(card.locator('.card-method')), text: 'Method', side: 'right' },
    { box: await box(card.locator('.kv').filter({ has: page.locator('.card-version') })), text: 'Method version', side: 'right' },
    { box: line2, text: 'Started, and how long it took', side: 'right' },
  ];
  const clip = await drawCallouts(page, cardBox, parts, u);
  await page.waitForTimeout(200);
  await shot(page, 'history-card-parts.png', clip);
  await clearLabels(page);
  await page.evaluate(() => document.querySelectorAll('[data-tour-keep]').forEach(e => e.removeAttribute('data-tour-keep')));
  await setDescendantsZoom(page, 100);
  await settle(page, 300);

  await page.locator('.view-switcher .seg', { hasText: 'Pipelines' }).click();
  await page.waitForSelector('.pipeline-row', { timeout: 15_000 });
  await page.locator('.pipeline-row .row-head').first().click();
  await settle(page);
  await shot(page, 'history-pipelines.png');

  // ---- Run detail panel with a PNG artifact (panel crop) --------
  console.log('Detail panel…');
  await page.locator('.view-switcher .seg', { hasText: 'Descendants' }).click();
  await page.waitForSelector('.tree-card', { timeout: 15_000 });
  // The plot method emits the PNG artifact. treat_02's figure shows both
  // sides of the threshold, so its plot run is the one opened.
  await page.locator('.descendants-view .section')
    .filter({ has: page.locator('.section-label', { hasText: 'treat_02' }) })
    .locator('.tree-card', { hasText: 'plot' }).first().click();
  await settle(page, 400);
  await page.locator('.detail-panel button', { hasText: 'Artifacts' }).first().click();
  // Previews start closed: open the first image's, so the shot shows one.
  const imageRow = page.getByTestId('artifact-row').filter({ has: page.getByTestId('preview-toggle') }).first();
  await imageRow.getByTestId('preview-toggle').click();
  await page.waitForFunction(() => {
    const imgs = Array.from(document.querySelectorAll('.detail-panel img'));
    return imgs.some(i => (i as HTMLImageElement).complete && (i as HTMLImageElement).naturalWidth > 0);
  }, undefined, { timeout: 15_000 }).catch(() => console.warn('  ! no artifact preview detected'));
  await settle(page);
  await shot(page.locator('.detail-panel'), 'run-detail-panel.png');

  // ---- The viewer on that image (full viewport) -----------------
  console.log('Viewer…');
  await imageRow.locator('.name-btn').click();
  await page.getByTestId('viewer-image').waitFor({ timeout: 15_000 });
  await page.getByTestId('viewer-making-preview').waitFor({ state: 'detached', timeout: 15_000 })
    .catch(() => console.warn('  ! the viewer is still making its preview'));
  await settle(page);
  await shot(page, 'run-detail-viewer.png');
  await page.keyboard.press('Escape');

  // ---- Run detail overview of a sample-reading run (panel crop) -
  // preprocess reads its sample directly, so its overview lists the read
  // under the parent-chip row.
  console.log('Detail overview…');
  await page.locator('.tree-card', { hasText: 'preprocess' }).first().click();
  await settle(page, 400);
  await page.locator('.detail-panel button', { hasText: 'Overview' }).first().click();
  await page.getByTestId('sample-read').first().waitFor({ timeout: 15_000 })
    .catch(() => console.warn('  ! no sample-read line detected'));
  await settle(page);
  await shot(page.locator('.detail-panel'), 'run-detail-overview.png');

  await browser.close();
}

// ---------------------------------------------------------------------
// Cache sequence (fresh demo project, run twice)
// ---------------------------------------------------------------------
async function runPipelineAndWait(
  page: Page,
  base: string,
  expect: { success: number; cached: number },
  prepare?: (page: Page) => Promise<void>,
  whileRunning?: (page: Page) => Promise<void>,
): Promise<void> {
  await page.goto(`${base}/?pipeline=demo`);
  await page.waitForFunction(
    () => document.querySelectorAll('.svelte-flow__node').length >= 6,
    undefined,
    { timeout: 15_000 },
  );
  await settle(page);
  if (prepare) await prepare(page);
  // Run. With parameter rows still unlocked (opening the inspector leaves
  // rows editing) Run opens the lock summary, and the run starts only when
  // it is confirmed. Verify the run actually started (Stop button appears);
  // retry once.
  for (let attempt = 0; ; attempt++) {
    const submitted = page
      .waitForResponse(
        r => r.url().endsWith('/api/workflow/run') && r.request().method() === 'POST',
        { timeout: 30_000 },
      )
      .catch(() => null);
    await page.locator('.btn-run').click();
    const summary = page.getByTestId('lock-summary');
    await summary.waitFor({ state: 'visible', timeout: 3_000 }).catch(() => {});
    if (await summary.isVisible().catch(() => false)) {
      await summary.getByTestId('lock-summary-confirm').click();
    }
    // A refused submission (e.g. the clean-tree gate's 409) must fail
    // loudly, not leave the poll below waiting 15 minutes for runs.
    const res = await submitted;
    if (res && !res.ok()) {
      await page.screenshot({ path: path.join(OUT, '_debug-run-refused.png') });
      throw new Error(`Run refused: HTTP ${res.status()} ${await res.text()}`);
    }
    const started = await page
      .locator('button', { hasText: 'Stop' })
      .first()
      .waitFor({ state: 'visible', timeout: 20_000 })
      .then(() => true)
      .catch(() => false);
    if (started) break;
    if (attempt >= 1) {
      await page.screenshot({ path: path.join(OUT, '_debug-run-not-started.png') });
      throw new Error('Run never started (see _debug-run-not-started.png)');
    }
    console.warn('  ! run did not start — retrying submit');
  }
  if (whileRunning) await whileRunning(page);

  // Poll the History status summary until the expected counts land.
  const deadline = Date.now() + 15 * 60_000;
  for (;;) {
    await page.waitForTimeout(10_000);
    await page.locator('.tabs button.tab', { hasText: 'History' }).click();
    await page.waitForSelector('.status-summary', { timeout: 20_000 }).catch(() => {});
    await page.locator('.refresh-btn').click().catch(() => {});
    await settle(page, 1_000);
    const success = await summaryCount(page, 'success');
    const cached = await summaryCount(page, 'cached');
    const running = await summaryCount(page, 'running');
    console.log(`  … ${success} success / ${cached} cached / ${running} running`);
    if (success >= expect.success && cached >= expect.cached && running === 0) return;
    if (Date.now() > deadline) throw new Error('Timed out waiting for the demo run to finish');
    await page.locator('.tabs button.tab', { hasText: 'Builder' }).click();
  }
}

/**
 * Open a Lineages card's run in the detail panel, on its Overview tab.
 *
 * With a run id, clicks the candidates in turn until the panel's Run ID is
 * that run; without one, opens the first candidate.
 */
async function openRunCard(page: Page, cards: Locator, runId: string | null): Promise<void> {
  const count = await cards.count();
  if (count === 0) throw new Error('No matching Lineages card');
  for (let i = 0; i < count; i++) {
    await cards.nth(i).click();
    await page.waitForSelector('.detail-panel .facts-grid', { timeout: 15_000 });
    await settle(page, 400);
    const shown = (await page.locator('.detail-panel .facts-grid .fact-mono').first().innerText()).trim();
    if (runId === null || shown === runId) {
      await page.locator('.detail-panel button.tab', { hasText: 'Overview' }).first().click();
      return;
    }
  }
  throw new Error(`No Lineages card opens run ${runId}`);
}

/**
 * Open the Cache-key inputs card (closed by default) and the tables named,
 * scroll it into view and crop it.
 */
async function shotKeyInputs(
  page: Page, name: string, open: { params?: boolean; slots?: boolean } = {},
): Promise<void> {
  const card = page.getByTestId('cache-key-inputs');
  await card.waitFor({ timeout: 15_000 });
  if ((await card.getAttribute('data-open')) !== 'true') {
    await card.getByTestId('cache-key-toggle').click();
  }
  for (const [table, wanted] of [['params', open.params], ['slots', open.slots]] as const) {
    const toggle = card.getByTestId(`cache-key-${table}-toggle`);
    if (wanted && (await toggle.count()) > 0 && (await toggle.getAttribute('aria-expanded')) !== 'true') {
      await toggle.click();
    }
  }
  // The opened card is taller than the panel's body at the usual height: a
  // tall viewport for the crop keeps the panel's footer off it.
  await page.setViewportSize({ width: VIEWPORT.width, height: 2400 });
  await card.scrollIntoViewIfNeeded();
  await settle(page, 300);
  await shot(card, name);
  await page.setViewportSize(VIEWPORT);
}

/**
 * While the demo runs, Import the demo document over it and capture the
 * still-running notice the load shows; then the notice's Watch in Canvas
 * puts the running pipeline back on the canvas.
 */
async function shotStillRunning(page: Page): Promise<void> {
  console.log('Still-running notice…');
  const document = await (await fetch(new URL('/api/pipelines/demo', page.url()))).text();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Import' }).click();
  await (await chooser).setFiles({ name: 'demo.json', mimeType: 'application/json', buffer: Buffer.from(document) });
  await page.getByRole('button', { name: 'Discard and load' }).click();
  const notice = page.getByTestId('still-running-notice');
  await notice.waitFor({ timeout: 15_000 });
  await settle(page, 400);
  await shot(page, 'builder-still-running.png');
  await notice.getByRole('button', { name: 'Watch in Canvas' }).click();
  await page.getByRole('button', { name: 'Discard and load' }).click();
  await page.locator('.btn-stop').waitFor({ timeout: 20_000 })
    .catch(() => console.warn('  ! Watch in Canvas did not put the run back on the canvas'));
}

async function captureCacheSequence(dir: string, port: number): Promise<void> {
  const base = `http://localhost:${port}`;
  fs.mkdirSync(dir, { recursive: true });
  console.log(`Scaffolding fresh demo in ${dir} (port ${port})…`);
  // wfc demo requires an initialised project; init non-interactively. The
  // archive sits beside the scratch dir: wfc init refuses one inside the project.
  await new Promise<void>((resolve, reject) => {
    const init = spawn(
      'poetry',
      ['run', 'wfc', 'init', '--dir', dir, '--archive', `${path.resolve(dir)}-archive`, '--yes'],
      { cwd: REPO_ROOT, shell: true, stdio: 'inherit' },
    );
    init.on('exit', code => (code === 0 ? resolve() : reject(new Error(`wfc init exited ${code}`))));
  });
  const server: ChildProcess = spawn(
    'poetry',
    ['run', 'wfc', 'demo', '--dir', dir, '--port', String(port), '--no-open', '--force'],
    { cwd: REPO_ROOT, shell: true, stdio: 'inherit' },
  );
  try {
    // Wait for the canvas to come up.
    const deadline = Date.now() + 5 * 60_000;
    for (;;) {
      try {
        const res = await fetch(base);
        if (res.ok) break;
      } catch { /* not up yet */ }
      if (Date.now() > deadline) throw new Error(`Canvas never came up on ${base}`);
      await new Promise(r => setTimeout(r, 2_000));
    }

    const browser = await chromium.launch();
    const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });

    console.log('First run (everything executes)…');
    await runPipelineAndWait(page, base, { success: 15, cached: 0 }, undefined, shotStillRunning);
    await openHistoryLineages(page);
    await shot(page, 'history-lineages-first-run.png');

    // Second run changes one param on the terminal plot step: the 12
    // unchanged upstream jobs cache-hit and the 3 plot jobs re-execute,
    // so the new chains show CACHED upstream feeding a fresh node.  The
    // unchanged summarize chains re-run entirely from cache, and each one
    // joins the executed row it reused, labelled CACHED.
    console.log('Second run (upstream cache-hits, changed plot re-executes)…');
    await runPipelineAndWait(page, base, { success: 30, cached: 12 }, async p => {
      await p.locator('.svelte-flow__node', { hasText: 'plot' }).first().click();
      await settle(p, 400);
      const bins = p.locator('.inspector input[type="number"]').first();
      await bins.click();
      await bins.fill('30');
      await bins.press('Enter');
      await settle(p, 400);
    });
    await openHistoryLineages(page);
    await shot(page, 'history-lineages-cached.png');

    // The run detail's Cache-key inputs section, for a plot run the second
    // run executed afresh and for a step it reused from cache.
    console.log('Cache-key inputs (fresh plot, cached preprocess)…');
    const runs: Array<{ id: string; method: string; timestamp: number; cacheSourceRunId?: string | null }> =
      await (await fetch(`${base}/api/wfc/runs`)).json();
    const freshPlot = runs
      // The demo's method names carry more than the step label (the cards
      // match on substring too), so match the same way.
      .filter(r => r.method.includes('plot') && !r.cacheSourceRunId)
      .sort((a, b) => b.timestamp - a.timestamp)[0];
    if (!freshPlot) throw new Error('No freshly executed plot run in History');
    await openRunCard(page, page.locator('.path-node:not(.cached)', { hasText: 'plot' }), freshPlot.id);
    await shotKeyInputs(page, 'run-detail-cache-key-inputs.png', { params: true, slots: true });
    await openRunCard(page, page.locator('.path-node.cached', { hasText: 'preprocess' }), null);
    await shotKeyInputs(page, 'run-detail-cache-key-inputs-cached.png', { slots: true });
    if ((await page.getByTestId('cache-key-inputs').locator('[data-testid="slot-row"][data-kind="sample"]').count()) === 0) {
      console.warn('  ! the cached run shows no sample read');
    }

    await browser.close();
  } finally {
    if (server.pid) {
      // Kill the whole tree (poetry → wfc → uvicorn) on Windows.
      spawn('taskkill', ['/pid', String(server.pid), '/T', '/F'], { shell: true });
    }
  }
}

// ---------------------------------------------------------------------
async function main(): Promise<void> {
  fs.mkdirSync(OUT, { recursive: true });
  const args = process.argv.slice(2);
  if (args[0] === '--cache-sequence') {
    // The scratch project must sit OUTSIDE this repo: inside it, `wfc init`
    // and method registration commit onto the repo's branch, and the PNGs
    // this script writes dirty the tracked tree, so the clean-tree gate
    // refuses the second run.
    const dir = path.resolve(
      args[1] ?? path.join(os.tmpdir(), `wfc-docs-cache-seq-${Date.now()}`),
    );
    const rel = path.relative(REPO_ROOT, dir);
    if (!rel.startsWith('..') && !path.isAbsolute(rel)) {
      throw new Error(`--cache-sequence dir must be outside the repo (${REPO_ROOT}): ${dir}`);
    }
    const port = args[2] ? parseInt(args[2], 10) : 8501;
    await captureCacheSequence(dir, port);
  } else {
    await captureMain(args[0] ?? 'http://localhost:8500');
  }
  console.log(`\nDone → ${OUT}`);
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
