/**
 * Capture the screenshots and the three short videos of the Builder walk on
 * the user guide's "A Tour of the Demo" page (docs/consumer/tutorials/wfc-demo,
 * section "Find Your Way Around the Builder").  Drives the real app (no route
 * mocking) on a FRESH demo project, because the walk shows a first run (every
 * step executes), a second run (every step cached) and a third after one
 * parameter change (only the changed step and the steps after it run).  The
 * last stage, `changes`, makes the two parameter changes of the page's
 * section "Change the Parameters and See What Moves" and captures each
 * result in History.
 *
 *   npx tsx scripts/docs-builder-tour.ts [dir] [port]
 *     Scaffold a fresh demo project in `dir` (default: a new folder under the
 *     OS temp dir; it must be outside this repo and must not have been used
 *     before, because leftover cache entries fake cache hits), serve it on
 *     `port` (default 8502), capture everything, stop the server.  About five
 *     minutes once the demo image is built.  Run `npm run build` first: the
 *     canvas dist is untracked and goes stale.
 *
 *   npx tsx scripts/docs-builder-tour.ts --base <url> [--only a,b,...]
 *     Capture from a demo canvas that is already running.  `--only` limits
 *     the capture to some stages, for working on one of them:
 *     stills, closeups, drag, threshold, run, rerun, changes.  `run` needs a
 *     demo that has never run; `rerun` needs one that has run exactly once
 *     with the demo's defaults (so run `run` before it); `changes` needs one
 *     that has run with the defaults and has never run with `threshold` 200
 *     or with `plot` drawing `area` (so run it once, after `run`).
 *
 * Screenshots go to userdocs/guide/_images/, videos to
 * userdocs/_sphinx/extra/videos/ (Sphinx copies that folder to the site
 * root, so a page under tutorials/ plays them from ../videos/).
 *
 * Every capture below has a comment saying what it is meant to show and which
 * block of the page uses it.  When the UI changes, read the comment, look at
 * the new capture and check it still shows that.
 *
 * Labels on the screenshots are elements this script adds to the page before
 * the capture (see `fourPartLabels` and `closeUp`); nothing is drawn on a PNG
 * afterwards.  The videos are Playwright screencasts: the script collects the
 * frames and encodes them with the ffmpeg that Playwright installs, so a clip
 * can start after the page has loaded and a long wait can be shown sped up
 * (a "sped up" chip is on screen while it is).  Headless Chromium draws no
 * mouse pointer, so the video pages get a drawn one (`CURSOR_SCRIPT`).
 */
import { chromium, type Browser, type Locator, type Page } from '@playwright/test';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import * as path from 'node:path';
import * as fs from 'node:fs';
import * as os from 'node:os';
import { fileURLToPath } from 'node:url';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(scriptDir, '../../../..');
const IMAGES = path.join(REPO_ROOT, 'userdocs', 'guide', '_images');
const VIDEOS = path.join(REPO_ROOT, 'userdocs', '_sphinx', 'extra', 'videos');

const VIEWPORT = { width: 1440, height: 900 };
// The video pages are smaller than the screenshot pages so the text is still
// readable when the clip is shown at the width of a guide page.  Narrower
// than this and the toolbar wraps onto a second row.
const VIDEO_VIEWPORT = { width: 1280, height: 720 };
const VIDEO_FPS = 25;

const STAGES = ['stills', 'closeups', 'drag', 'threshold', 'run', 'rerun', 'changes'] as const;
type Stage = (typeof STAGES)[number];

// ---------------------------------------------------------------------
// Page helpers
// ---------------------------------------------------------------------
async function settle(page: Page, ms = 600): Promise<void> {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.waitForTimeout(ms);
}

/** Open the Builder with the demo pipeline loaded. */
async function openDemo(page: Page, base: string): Promise<void> {
  await page.goto(`${base}/?pipeline=demo`);
  await page.waitForFunction(
    () => document.querySelectorAll('.svelte-flow__node').length >= 6,
    undefined,
    { timeout: 20_000 },
  );
  await settle(page);
}

/** Close the Runs Preview (it opens over the canvas's lower half) and fit the pipeline. */
async function closePreviewAndFit(page: Page): Promise<void> {
  const close = page.locator('.runs-preview-panel .close-btn');
  if (await close.isVisible().catch(() => false)) await close.click();
  await page.locator('.svelte-flow__controls-fitview').click();
  await settle(page, 500);
}

/** A demo node by its step name; the canvas shows `__demo__<step>`. */
function demoNode(page: Page, step: string): Locator {
  return page.locator('.svelte-flow__node').filter({
    has: page.locator('.node-title', { hasText: new RegExp(`^__demo__${step}$`) }),
  });
}

function inputSelector(page: Page): Locator {
  return page.locator('.svelte-flow__node').filter({ has: page.locator('.system-node') }).first();
}

async function shot(target: Page | Locator, name: string, clip?: Box): Promise<void> {
  const file = path.join(IMAGES, name);
  if (clip) await (target as Page).screenshot({ path: file, clip });
  else await target.screenshot({ path: file });
  console.log(`  ✓ ${name}`);
}

type Box = { x: number; y: number; width: number; height: number };

async function box(target: Locator): Promise<Box> {
  const b = await target.first().boundingBox();
  if (!b) throw new Error(`Nothing on screen for ${target}`);
  return b;
}

async function clearLabels(page: Page): Promise<void> {
  await page.evaluate(() => document.querySelectorAll('[data-tour-label]').forEach(e => e.remove()));
}

// ---------------------------------------------------------------------
// Labels drawn in the page
// ---------------------------------------------------------------------
/**
 * Outline regions of the page and name each with a numbered tag.  `at` puts
 * the tag on the region's top or bottom edge, where it covers least.
 */
async function fourPartLabels(
  page: Page,
  parts: Array<{ target: Locator; text: string; at: 'top' | 'bottom' }>,
): Promise<void> {
  const items = [];
  for (const [i, p] of parts.entries()) items.push({ box: await box(p.target), text: `${i + 1}  ${p.text}`, at: p.at });
  await page.evaluate(list => {
    for (const it of list) {
      const frame = document.createElement('div');
      frame.dataset.tourLabel = '1';
      frame.style.cssText = `position:fixed;z-index:99990;pointer-events:none;box-sizing:border-box;` +
        `left:${it.box.x + 3}px;top:${it.box.y + 3}px;width:${it.box.width - 6}px;height:${it.box.height - 6}px;` +
        `border:2px solid #fff;border-radius:8px;`;
      const tag = document.createElement('div');
      tag.textContent = it.text;
      tag.style.cssText = `position:absolute;left:50%;transform:translateX(-50%);${it.at}:10px;` +
        `background:#fff;color:#111;font:700 15px 'Segoe UI',sans-serif;white-space:pre;` +
        `padding:5px 14px;border-radius:14px;box-shadow:0 2px 10px rgba(0,0,0,.6);`;
      frame.appendChild(tag);
      document.body.appendChild(frame);
    }
  }, items);
}

type Callout = { target: Locator; text: string; side: 'left' | 'right' };

/**
 * Crop one canvas node with a label beside each of its parts.
 *
 * Hides the other nodes and the connections so the labels have clear space,
 * draws each label in the margin on its side with a line to the part it
 * names, and crops to the node plus the labels.  Sizes follow the canvas
 * zoom, so the labels stay in proportion to the node at any zoom.
 */
async function closeUp(page: Page, node: Locator, callouts: Callout[], name: string): Promise<void> {
  const nodeId = await node.first().getAttribute('data-id');
  // Pan the canvas so the node sits in the middle of it: the labels need
  // clear canvas on both sides, and a node at the edge has a panel beside it.
  const area = await box(page.locator('.canvas-area'));
  const at = await box(node);
  const grab = { x: area.x + area.width - 40, y: area.y + 40 };  // empty canvas, top right
  await page.mouse.move(grab.x, grab.y);
  await page.mouse.down();
  await page.mouse.move(
    grab.x + (area.x + area.width / 2) - (at.x + at.width / 2),
    grab.y + (area.y + area.height / 2) - (at.y + at.height / 2),
    { steps: 8 },
  );
  await page.mouse.up();
  await page.waitForTimeout(300);
  const nodeBox = await box(node);
  const items = [];
  for (const c of callouts) items.push({ box: await box(c.target), text: c.text, side: c.side });
  const clip = await page.evaluate(({ nodeId, nodeBox, items }) => {
    const vp = document.querySelector('.svelte-flow__viewport') as HTMLElement;
    const u = new DOMMatrix(getComputedStyle(vp).transform).a;  // the canvas zoom
    const style = document.createElement('style');
    style.dataset.tourLabel = '1';
    style.textContent =
      `.svelte-flow__node:not([data-id="${nodeId}"]), .svelte-flow__edges, .svelte-flow__edge,` +
      `.svelte-flow__controls, .svelte-flow__attribution, .delete-btn { visibility: hidden !important; }`;
    document.head.appendChild(style);
    let left = 0;
    let right = 0;
    for (const it of items) {
      const cy = it.box.y + it.box.height / 2;
      const label = document.createElement('div');
      label.dataset.tourLabel = '1';
      label.textContent = it.text;
      label.style.cssText = `position:fixed;z-index:99990;pointer-events:none;white-space:nowrap;color:#fff;` +
        `font:600 ${8.5 * u}px 'Segoe UI',sans-serif;line-height:${12 * u}px;top:${cy - 6 * u}px;`;
      const line = document.createElement('div');
      line.dataset.tourLabel = '1';
      const from = it.side === 'left' ? nodeBox.x - 12 * u : it.box.x + it.box.width + 2 * u;
      const to = it.side === 'left' ? it.box.x - 2 * u : nodeBox.x + nodeBox.width + 12 * u;
      line.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;` +
        `left:${from}px;width:${to - from}px;top:${cy - 0.5 * u}px;height:${Math.max(1, u)}px;`;
      const dot = document.createElement('div');
      dot.dataset.tourLabel = '1';
      const dotX = it.side === 'left' ? to : from;
      dot.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;border-radius:50%;` +
        `left:${dotX - 2 * u}px;top:${cy - 2 * u}px;width:${4 * u}px;height:${4 * u}px;`;
      document.body.append(line, dot, label);
      const w = label.getBoundingClientRect().width;
      if (it.side === 'left') {
        label.style.left = `${nodeBox.x - 16 * u - w}px`;
        left = Math.max(left, w);
      } else {
        label.style.left = `${nodeBox.x + nodeBox.width + 16 * u}px`;
        right = Math.max(right, w);
      }
    }
    // The same margin on both sides keeps the node centred in the figure.
    const margin = Math.max(left, right) + 26 * u;
    return {
      x: nodeBox.x - margin,
      y: nodeBox.y - 16 * u,
      width: nodeBox.width + 2 * margin,
      height: nodeBox.height + 32 * u,
    };
  }, { nodeId, nodeBox, items });
  await page.waitForTimeout(200);
  await shot(page, name, clip);
  await clearLabels(page);
}

// ---------------------------------------------------------------------
// Video: a drawn pointer, paced mouse moves, and the recorder
// ---------------------------------------------------------------------
/**
 * Runs in every video page before the app: draws a pointer that follows the
 * mouse (and the drag, which sends no mouse moves), a ring on each press, and
 * a chip under the pointer naming the palette item being dragged, in place
 * of the drag image a headless browser does not draw.
 */
const CURSOR_SCRIPT = `(() => {
  const start = () => {
    if (document.getElementById('tour-cursor')) return;
    const style = document.createElement('style');
    style.textContent =
      '#tour-cursor{position:fixed;left:0;top:0;z-index:2147483647;pointer-events:none;transform:translate(-99px,-99px);}' +
      '.tour-ring{position:fixed;z-index:2147483646;pointer-events:none;width:34px;height:34px;margin:-17px 0 0 -17px;' +
      'border-radius:50%;border:3px solid #fff;animation:tour-ring .55s ease-out forwards;}' +
      '@keyframes tour-ring{from{transform:scale(.25);opacity:1}to{transform:scale(1);opacity:0}}' +
      '#tour-ghost{position:fixed;z-index:2147483645;pointer-events:none;background:#3b3b3b;color:#fff;opacity:.9;' +
      'border:1px solid #888;border-radius:4px;padding:6px 10px;font:13px \\'Segoe UI\\',sans-serif;}' +
      '.tour-chip{position:fixed;z-index:2147483644;pointer-events:none;background:rgba(0,0,0,.82);color:#fff;' +
      'border:1px solid #777;border-radius:6px;padding:6px 12px;font:600 14px \\'Segoe UI\\',sans-serif;}';
    document.head.appendChild(style);
    const cursor = document.createElement('div');
    cursor.id = 'tour-cursor';
    cursor.innerHTML = '<svg width="22" height="22" viewBox="0 0 24 24"><path d="M4 2 L4 20 L9 15.5 L12.5 22.5 ' +
      'L15.5 21 L12 14.2 L19 14.2 Z" fill="#fff" stroke="#000" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.documentElement.appendChild(cursor);
    let ghost = null;
    const move = e => {
      cursor.style.transform = 'translate(' + (e.clientX - 4) + 'px,' + (e.clientY - 2) + 'px)';
      if (ghost) { ghost.style.left = (e.clientX + 14) + 'px'; ghost.style.top = (e.clientY + 12) + 'px'; }
    };
    for (const type of ['mousemove', 'dragover', 'drag']) window.addEventListener(type, move, true);
    window.addEventListener('mousedown', e => {
      const ring = document.createElement('div');
      ring.className = 'tour-ring';
      ring.style.left = e.clientX + 'px';
      ring.style.top = e.clientY + 'px';
      document.documentElement.appendChild(ring);
      setTimeout(() => ring.remove(), 600);
    }, true);
    window.addEventListener('dragstart', e => {
      const item = e.target && e.target.closest ? e.target.closest('.method-item, .system-item') : null;
      if (!item) return;
      const nameEl = item.querySelector('.method-name-text') || item;
      ghost = document.createElement('div');
      ghost.id = 'tour-ghost';
      ghost.textContent = nameEl.textContent.trim();
      document.documentElement.appendChild(ghost);
      move(e);
    }, true);
    for (const type of ['dragend', 'drop']) {
      window.addEventListener(type, () => { if (ghost) { ghost.remove(); ghost = null; } }, true);
    }
  };
  if (document.documentElement) start();
  document.addEventListener('DOMContentLoaded', start);
})();`;

/** Show a chip in the video page (a key press, "sped up"); returns its remover. */
async function chip(page: Page, text: string, where: 'bottom' | 'bottom-left'): Promise<() => Promise<void>> {
  const id = `tour-chip-${Date.now()}`;
  await page.evaluate(({ id, text, where }) => {
    const el = document.createElement('div');
    el.id = id;
    el.className = 'tour-chip';
    el.textContent = text;
    el.style.bottom = '18px';
    if (where === 'bottom') { el.style.left = '50%'; el.style.transform = 'translateX(-50%)'; }
    else el.style.left = '240px';  // over the canvas, clear of the palette
    document.documentElement.appendChild(el);
  }, { id, text, where });
  return async () => { await page.evaluate(i => document.getElementById(i)?.remove(), id); };
}

/** The mouse of a video page, moved at a speed a viewer can follow. */
class Pointer {
  private x = VIDEO_VIEWPORT.width / 2;
  private y = VIDEO_VIEWPORT.height / 2;
  constructor(private page: Page) {}

  async park(): Promise<void> {
    await this.page.mouse.move(this.x, this.y);
  }

  async glide(x: number, y: number, ms = 900): Promise<void> {
    const steps = Math.max(10, Math.round(ms / 20));
    const x0 = this.x;
    const y0 = this.y;
    for (let i = 1; i <= steps; i++) {
      const t = i / steps;
      const e = t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2;  // ease in and out
      await this.page.mouse.move(x0 + (x - x0) * e, y0 + (y - y0) * e);
      await this.page.waitForTimeout(ms / steps);
    }
    this.x = x;
    this.y = y;
  }

  /** Glide to the middle of an element (or an offset from its top-left corner). */
  async glideTo(target: Locator, ms = 900, at?: { dx: number; dy: number }): Promise<void> {
    const b = await box(target);
    await this.glide(b.x + (at ? at.dx : b.width / 2), b.y + (at ? at.dy : b.height / 2), ms);
  }

  async click(): Promise<void> {
    await this.page.mouse.down();
    await this.page.waitForTimeout(90);
    await this.page.mouse.up();
  }
}

/** The ffmpeg Playwright installs beside its browsers (vp8/webm only). */
async function ffmpegPath(): Promise<string> {
  const server = await import('playwright-core/lib/server') as unknown as {
    registry: { findExecutable(name: string): { executablePath(): string | undefined } | undefined };
  };
  const exe = server.registry.findExecutable('ffmpeg')?.executablePath();
  if (!exe || !fs.existsSync(exe)) throw new Error('Playwright’s ffmpeg is not installed: run `npx playwright install ffmpeg`');
  return exe;
}

/**
 * Records a page to a .webm.  Collects the screencast's frames with the time
 * each arrived, then writes them at a steady frame rate.  While `speed` is
 * above 1 the clip runs that much faster than the page did.
 */
class Recorder {
  private frames: Array<{ data: Buffer; t: number }> = [];
  private clock = 0;       // seconds of video so far
  private last = 0;        // wall time of the last clock update
  speed = 1;

  constructor(private page: Page) {}

  private tick(): void {
    const now = Date.now();
    this.clock += ((now - this.last) / 1000) / this.speed;
    this.last = now;
  }

  async start(): Promise<void> {
    this.last = Date.now();
    await this.page.screencast.start({
      size: VIDEO_VIEWPORT,
      quality: 90,
      onFrame: ({ data }) => { this.tick(); this.frames.push({ data, t: this.clock }); },
    });
  }

  setSpeed(speed: number): void {
    this.tick();
    this.speed = speed;
  }

  async stop(name: string): Promise<void> {
    this.tick();
    await this.page.screencast.stop();
    const total = this.clock;
    const out = path.join(VIDEOS, name);
    const ffmpeg = spawn(await ffmpegPath(), [
      '-loglevel', 'error', '-y',
      '-f', 'image2pipe', '-c:v', 'mjpeg', '-framerate', String(VIDEO_FPS), '-i', 'pipe:0',
      // Mostly still screens: a low bitrate keeps each clip well under 1 MB.
      '-c:v', 'vp8', '-b:v', '650k', '-qmin', '4', '-qmax', '36', '-g', '125',
      '-deadline', 'good', '-cpu-used', '1', '-pix_fmt', 'yuv420p', '-an', out,
    ], { stdio: ['pipe', 'inherit', 'inherit'] });
    const done = new Promise<void>((resolve, reject) => {
      ffmpeg.on('exit', code => (code === 0 ? resolve() : reject(new Error(`ffmpeg exited ${code}`))));
    });
    let i = 0;
    for (let n = 0; n / VIDEO_FPS <= total; n++) {
      while (i + 1 < this.frames.length && this.frames[i + 1].t <= n / VIDEO_FPS) i++;
      if (!ffmpeg.stdin.write(this.frames[i].data)) await new Promise(r => ffmpeg.stdin.once('drain', r));
    }
    ffmpeg.stdin.end();
    await done;
    console.log(`  ✓ ${name}  ${total.toFixed(1)} s, ${(fs.statSync(out).size / 1024).toFixed(0)} KB`);
  }
}

async function videoPage(browser: Browser, base: string): Promise<{ page: Page; pointer: Pointer }> {
  const context = await browser.newContext({ viewport: VIDEO_VIEWPORT, deviceScaleFactor: 1 });
  await context.addInitScript(CURSOR_SCRIPT);
  const page = await context.newPage();
  await openDemo(page, base);
  await closePreviewAndFit(page);
  const pointer = new Pointer(page);
  await pointer.park();
  return { page, pointer };
}

// ---------------------------------------------------------------------
// Running the pipeline
// ---------------------------------------------------------------------
/** The five method nodes' footer texts, by step. */
async function footers(page: Page): Promise<Record<string, string>> {
  return page.evaluate(() => {
    const out: Record<string, string> = {};
    for (const n of Array.from(document.querySelectorAll('.svelte-flow__node'))) {
      const title = n.querySelector('.node-title')?.textContent ?? '';
      if (!title.startsWith('__demo__')) continue;
      const foot = n.querySelector('.node-footer .status-label, .node-footer .param-count');
      out[title.replace('__demo__', '')] = (foot?.textContent ?? '').replace(/\s+/g, ' ').trim();
    }
    return out;
  });
}

/** Wait until the run has ended and every step shows how it ended. */
async function waitForRunEnd(page: Page): Promise<Record<string, string>> {
  const deadline = Date.now() + 10 * 60_000;
  for (;;) {
    await page.waitForTimeout(500);
    const f = await footers(page);
    const texts = Object.values(f);
    const stopShown = await page.locator('button', { hasText: 'Stop' }).first().isVisible().catch(() => false);
    if (!stopShown && texts.length === 5 && texts.every(t => t.includes('completed'))) return f;
    if (texts.some(t => /failed|cancelled|refused/.test(t))) throw new Error(`The run did not complete: ${JSON.stringify(f)}`);
    if (Date.now() > deadline) throw new Error(`Timed out waiting for the run: ${JSON.stringify(f)}`);
  }
}

/** Press Run; when rows are still unlocked, confirm the summary it opens. */
async function pressRun(page: Page): Promise<void> {
  await page.locator('.btn-run').click();
  const summary = page.getByTestId('lock-summary');
  await summary.waitFor({ state: 'visible', timeout: 3_000 }).catch(() => {});
  if (await summary.isVisible().catch(() => false)) await summary.getByTestId('lock-summary-confirm').click();
  await page.locator('button', { hasText: 'Stop' }).first().waitFor({ state: 'visible', timeout: 30_000 });
}

// ---------------------------------------------------------------------
// Stages
// ---------------------------------------------------------------------
async function captureStills(browser: Browser, base: string): Promise<void> {
  console.log('Stills…');
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });
  await openDemo(page, base);
  await page.locator('.svelte-flow__controls-fitview').click();
  await demoNode(page, 'label').click();
  await settle(page, 500);

  // builder-four-parts.png — block "The four parts of the Builder".
  // Shows the whole Builder as `wfc demo` opens it, with the four parts the
  // page names outlined and numbered: palette (left), canvas (middle),
  // Inspector (right, open on `label`), Runs Preview (bottom).
  await fourPartLabels(page, [
    { target: page.locator('.sidebar'), text: 'Method list', at: 'bottom' },
    { target: page.locator('.canvas-area'), text: 'Canvas', at: 'top' },
    { target: page.locator('.inspector'), text: 'Inspector', at: 'bottom' },
    { target: page.locator('.runs-preview-panel'), text: 'Runs Preview', at: 'bottom' },
  ]);
  await shot(page, 'builder-four-parts.png');
  await clearLabels(page);

  // builder-inspector-version.png — block "The version on a node".
  // Shows the Inspector's header for `label`: the version picker reading
  // "v1 latest" with its green dot, beside Open in Registry.
  await shot(page.locator('.inspector-header'), 'builder-inspector-version.png');

  // builder-column-picker.png — block "Pick a column".
  // Shows `summarize`'s `group_by` with its list open: the column names the
  // `label` step upstream offers (id, intensity, area, quality, and `label`,
  // built from label's `label_column`), with the current value ticked.
  await demoNode(page, 'summarize').click();
  await settle(page, 400);
  const groupBy = page.locator('.inspector .param-block[data-param="group_by"]');
  await groupBy.getByTestId('options-chevron').click();
  const list = groupBy.getByTestId('options-list');
  await list.waitFor({ timeout: 15_000 });
  await settle(page, 400);
  const inspector = await box(page.locator('.inspector'));
  const listBox = await box(list);
  await shot(page, 'builder-column-picker.png', {
    x: inspector.x, y: inspector.y, width: inspector.width,
    height: listBox.y + listBox.height + 16 - inspector.y,
  });
  await page.close();
}

async function captureCloseUps(browser: Browser, base: string): Promise<void> {
  console.log('Close-ups…');
  // A high device scale: a node is small on screen, and the crop must stay
  // sharp at the width of a guide page.
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 5 });
  await openDemo(page, base);
  await closePreviewAndFit(page);

  // builder-input-selector.png — block "The Input Selector".
  // Shows the demo's Input Selector node alone: its name and type, the
  // FAN-OUT tag (one run per sample), its one output (3 samples, csv) and
  // the list of the three demo samples it feeds into the pipeline.
  const selector = inputSelector(page);
  await closeUp(page, selector, [
    { target: selector.locator('.node-header'), text: 'What kind of node it is', side: 'left' },
    { target: selector.locator('.sample-table'), text: 'The samples it feeds in', side: 'left' },
    { target: selector.locator('.fan-tag'), text: 'One run per sample', side: 'right' },
    { target: selector.locator('.slot-row .sample-cell'), text: 'Its output: connect it to a step', side: 'right' },
  ], 'builder-input-selector.png');

  // builder-node-parts.png — block "What is on a node".
  // Shows the `label` node alone, before any run, with each part named:
  // method name, module, env, version, the input slot (left) and the output
  // slot (right) with their file types, and the status line at the bottom
  // (the parameter count until the step has run).
  const label = demoNode(page, 'label');
  await closeUp(page, label, [
    { target: label.locator('.node-title'), text: 'Method name', side: 'left' },
    { target: label.locator('.node-env'), text: 'Environment it runs in', side: 'left' },
    { target: label.locator('.slots-col-left .slot-stack'), text: 'Input and its file type', side: 'left' },
    { target: label.locator('.node-footer .param-count'), text: 'Status line', side: 'left' },
    { target: label.locator('.meta-chip').first(), text: 'Module', side: 'right' },
    { target: label.locator('.node-version'), text: 'Version it runs', side: 'right' },
    { target: label.locator('.slots-col-right .slot-stack'), text: 'Output and its file type', side: 'right' },
  ], 'builder-node-parts.png');

  // builder-node-version.png — block "The version on a node".
  // Shows the header of the `label` node, close enough to read the version
  // badge: "VERSION v1" with the green dot that marks the newest version.
  const header = await box(label.locator('.node-header'));
  await shot(page, 'builder-node-version.png', {
    x: header.x - 6, y: header.y - 6, width: header.width + 12, height: header.height + 12,
  });
  await page.close();
}

async function captureDragVideo(browser: Browser, base: string): Promise<void> {
  console.log('Video: drag a method onto the canvas…');
  const { page, pointer } = await videoPage(browser, base);
  const item = page.locator('.sidebar .method-item').filter({ hasText: '__demo__plot' }).first();
  await item.scrollIntoViewIfNeeded();
  const area = await box(page.locator('.canvas-area'));
  const before = await page.locator('.svelte-flow__node').count();
  const rec = new Recorder(page);

  // builder-drag-method.webm — block "Where your scripts are".
  // Shows the pointer picking `plot` up from the palette, carrying it over
  // the canvas and dropping it on empty space, where a second `plot` node
  // appears (unconnected).  About 10 s.
  await rec.start();
  await page.waitForTimeout(1200);
  await pointer.glideTo(item, 1400, { dx: 70, dy: 16 });
  await page.waitForTimeout(700);
  await page.mouse.down();
  await page.waitForTimeout(300);
  // Empty canvas above the pipeline, clear of every node.
  await pointer.glide(area.x + area.width * 0.42, area.y + area.height * 0.2, 2200);
  await page.waitForTimeout(600);
  await page.mouse.up();
  await page.waitForTimeout(2600);
  await rec.stop('builder-drag-method.webm');

  if ((await page.locator('.svelte-flow__node').count()) !== before + 1) {
    throw new Error('The drag added no node: the video does not show what the page says');
  }
  await page.context().close();
}

async function captureThresholdVideo(browser: Browser, base: string): Promise<void> {
  console.log('Video: edit a parameter…');
  const { page, pointer } = await videoPage(browser, base);
  const rec = new Recorder(page);
  const row = page.locator('.inspector .param-block[data-param="threshold"]');

  // builder-edit-parameter.webm — block "Click a node to see its parameters".
  // Shows a click on the `label` node opening it in the Inspector, then
  // `threshold` changed from 150 to 120 and Enter pressed: the row's padlock
  // closes and the pencil (unlock) replaces the tick.  About 12 s.
  await rec.start();
  await page.waitForTimeout(1200);
  await pointer.glideTo(demoNode(page, 'label').locator('.node-title'), 1400);
  await page.waitForTimeout(400);
  await pointer.click();
  await row.locator('input').waitFor({ timeout: 10_000 });
  await page.waitForTimeout(1600);
  await pointer.glideTo(row.locator('input'), 1300);
  await page.waitForTimeout(400);
  await page.mouse.click(...(await centre(row.locator('input'))), { clickCount: 3 });
  await page.waitForTimeout(800);
  await page.keyboard.type('120', { delay: 320 });
  await page.waitForTimeout(900);
  const hideKey = await chip(page, 'Enter ⏎', 'bottom');
  await page.waitForTimeout(500);
  await page.keyboard.press('Enter');
  await page.waitForTimeout(1300);
  await hideKey();
  await page.waitForTimeout(1500);
  await rec.stop('builder-edit-parameter.webm');

  if ((await row.locator('.gutter').innerText()).trim() !== '🔒' || (await row.locator('input').inputValue()) !== '120') {
    throw new Error('threshold did not lock at 120: the video does not show what the page says');
  }
  await page.context().close();
}

async function centre(target: Locator): Promise<[number, number]> {
  const b = await box(target);
  return [b.x + b.width / 2, b.y + b.height / 2];
}

async function captureRunVideo(browser: Browser, base: string): Promise<void> {
  console.log('Video: run the pipeline (the first run; about two minutes)…');
  const { page, pointer } = await videoPage(browser, base);
  const rec = new Recorder(page);

  // builder-run.webm — block "Run it and watch".
  // Shows the first run of the demo: the pointer presses Run, Run becomes
  // Stop, every step reads "queued…", then each in turn goes "running…"
  // (yellow border) and "completed" (green border) until all five are done.
  // The wait is shown sped up, with a chip saying so.  About 20 s.
  // The demo's steps print nothing, so the Inspector's Output tab has no log
  // to show and the clip stays on the canvas.
  await rec.start();
  await page.waitForTimeout(1200);
  await pointer.glideTo(page.locator('.btn-run'), 1500);
  await page.waitForTimeout(500);
  await pointer.click();
  const summary = page.getByTestId('lock-summary');
  await summary.waitFor({ state: 'visible', timeout: 2_000 }).catch(() => {});
  if (await summary.isVisible().catch(() => false)) {
    throw new Error('Run opened the lock summary on an untouched demo: the video and the page need changing');
  }
  await page.locator('button', { hasText: 'Stop' }).first().waitFor({ state: 'visible', timeout: 30_000 });
  // Move the pointer off the toolbar so it does not sit on the Stop button.
  await pointer.glide(VIDEO_VIEWPORT.width * 0.55, VIDEO_VIEWPORT.height * 0.82, 1200);
  await page.waitForTimeout(1500);
  const hideSpeed = await chip(page, 'sped up 6×', 'bottom-left');
  rec.setSpeed(6);
  const ended = await waitForRunEnd(page);
  rec.setSpeed(1);
  await hideSpeed();
  await page.waitForTimeout(2500);
  await rec.stop('builder-run.webm');

  if (Object.values(ended).some(t => t.includes('cached'))) {
    throw new Error(`The first run hit the cache (${JSON.stringify(ended)}): the demo project was not fresh`);
  }
  await page.context().close();
}

async function captureReruns(browser: Browser, base: string): Promise<void> {
  console.log('Second and third runs (about two minutes)…');
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });
  await openDemo(page, base);
  await closePreviewAndFit(page);

  // builder-rerun-cached.png — block "Run it again".
  // Shows the Builder after a second run with nothing changed: all five
  // steps read "completed" with the CACHED pill, and the Inspector's Output
  // tab for `label` says the output was reused and from which run.
  await pressRun(page);
  const second = await waitForRunEnd(page);
  if (!Object.values(second).every(t => t.includes('cached'))) {
    throw new Error(`The unchanged second run was not all cached: ${JSON.stringify(second)}`);
  }
  await demoNode(page, 'label').click();
  await page.locator('.inspector .tab', { hasText: 'Output' }).click();
  await page.getByTestId('cache-hit-banner').waitFor({ timeout: 15_000 });
  await settle(page, 500);
  await shot(page, 'builder-rerun-cached.png');

  // builder-rerun-changed.png — block "Run it again".
  // Shows the canvas after `threshold` went from 150 to 120 and the pipeline
  // ran a third time: preprocess and filter_cells still carry the CACHED
  // pill, while label, summarize and plot read "completed" without it,
  // because they ran again.
  await page.locator('.inspector .tab', { hasText: 'Config' }).click();
  const row = page.locator('.inspector .param-block[data-param="threshold"]');
  const unlock = row.locator('.act.edit');
  if (await unlock.isVisible().catch(() => false)) await unlock.click();
  await row.locator('input').click({ clickCount: 3 });
  await page.keyboard.type('120');
  await page.keyboard.press('Enter');
  await settle(page, 400);
  await pressRun(page);
  const third = await waitForRunEnd(page);
  const cachedSteps = Object.keys(third).filter(k => third[k].includes('cached')).sort().join(',');
  if (cachedSteps !== 'filter_cells,preprocess') {
    throw new Error(`After changing threshold the cached steps were "${cachedSteps}", not preprocess and filter_cells`);
  }
  await page.locator('.svelte-flow__pane').click({ position: { x: 30, y: 30 } });  // deselect: no glow on label
  await settle(page, 500);
  // Crop to the pipeline: the canvas around it is empty.
  const boxes = await page.locator('.svelte-flow__node').evaluateAll(
    els => els.map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }),
  );
  const pad = 36;
  const x0 = Math.min(...boxes.map(b => b[0])) - pad;
  const y0 = Math.min(...boxes.map(b => b[1])) - pad;
  await shot(page, 'builder-rerun-changed.png', {
    x: x0, y: y0,
    width: Math.max(...boxes.map(b => b[2])) + pad - x0,
    height: Math.max(...boxes.map(b => b[3])) + pad - y0,
  });
  await page.close();
}

type RunRecord = {
  id: string; method: string; dataSource: string; timestamp: number;
  cacheSourceRunId?: string | null; inputs: Record<string, unknown>; outputs: Record<string, string>;
};

/**
 * The run of a demo step on a demo sample that executed (was not reused)
 * after `since`.  The canvas lists a pipeline's runs a moment after the
 * pipeline ends, so this asks it to reload them until the run is there.
 */
async function executedSince(base: string, step: string, sample: string, since: number): Promise<RunRecord> {
  const deadline = Date.now() + 60_000;
  for (;;) {
    await fetch(`${base}/api/wfc/refresh`, { method: 'POST' }).catch(() => {});
    const runs: RunRecord[] = await (await fetch(`${base}/api/wfc/runs`)).json();
    const run = runs
      .filter(r => r.method === `__demo__${step}` && r.dataSource === `__demo__${sample}`
        && !r.cacheSourceRunId && r.timestamp >= since)
      .sort((x, y) => y.timestamp - x.timestamp)[0];
    if (run) return run;
    if (Date.now() > deadline) throw new Error(`No ${step} run for ${sample} executed in the last pipeline run`);
    await new Promise(r => setTimeout(r, 1_000));
  }
}

/** Open History and, in its Descendants view, the card of one run; leaves the detail panel on Artifacts. */
async function openRunInHistory(page: Page, run: RunRecord, step: string, sample: string): Promise<void> {
  await page.locator('.tabs button.tab', { hasText: 'History' }).click();
  await page.waitForSelector('.tree-card', { timeout: 20_000 });
  await page.locator('.refresh-btn').click();
  await settle(page, 800);
  const cards = page.locator('.descendants-view .section')
    .filter({ has: page.locator('.section-label', { hasText: sample }) })
    .locator('.tree-card', { hasText: `__demo__${step}` });
  const count = await cards.count();
  for (let i = 0; i < count; i++) {
    await cards.nth(i).click();
    await page.waitForSelector('.detail-panel .facts-grid', { timeout: 15_000 });
    await settle(page, 300);
    const shown = (await page.locator('.detail-panel .facts-grid .fact-mono').first().innerText()).trim();
    if (shown === run.id) {
      await page.locator('.detail-panel button', { hasText: 'Artifacts' }).first().click();
      await settle(page, 300);
      return;
    }
  }
  throw new Error(`No ${step} card under ${sample} opens run ${run.id}`);
}

/**
 * Open one run in History and wait for a file on its Artifacts tab.  Just
 * after a pipeline ends the tab can still be empty, so this reopens the run
 * until the file is listed.
 */
async function openRunArtifact(page: Page, run: RunRecord, step: string, sample: string, row: Locator): Promise<void> {
  for (let attempt = 0; attempt < 12; attempt++) {
    await openRunInHistory(page, run, step, sample);
    if (await row.first().waitFor({ state: 'visible', timeout: 5_000 }).then(() => true, () => false)) return;
    await page.locator('.tabs button.tab', { hasText: 'Builder' }).click();
  }
  throw new Error(`Run ${run.id} (${step} on ${sample}) never listed the file on its Artifacts tab`);
}

/** Set one parameter of a demo step in the Inspector and lock it in. */
async function setParam(page: Page, step: string, param: string, value: string): Promise<void> {
  await demoNode(page, step).click();
  await page.locator('.inspector .tab', { hasText: 'Config' }).click();
  const row = page.locator(`.inspector .param-block[data-param="${param}"]`);
  const unlock = row.locator('.act.edit');
  if (await unlock.isVisible().catch(() => false)) await unlock.click();
  await row.locator('input').first().click({ clickCount: 3 });
  await page.keyboard.type(value);
  await page.keyboard.press('Enter');
  await settle(page, 400);
  if ((await row.locator('.gutter').getAttribute('title')) !== 'locked in') throw new Error(`${step}.${param} did not lock at ${value}`);
}

function cachedSteps(footers: Record<string, string>): string {
  return Object.keys(footers).filter(k => footers[k].includes('cached')).sort().join(',');
}

/** The column `plot` is switched to in the `changes` stage. */
const PLOT_COLUMN = 'area';

/**
 * The page's section "Change the Parameters and See What Moves": two
 * parameter changes, each followed by a run, with the result shown in the
 * run detail panel.  Prints the numbers the page quotes.
 */
async function captureChanges(browser: Browser, base: string): Promise<void> {
  console.log('Parameter changes (two runs, about two minutes)…');
  const page = await browser.newPage({ viewport: VIEWPORT, deviceScaleFactor: 2 });
  // History's Descendants cards at 100%, not Fit, so a card is easy to hit.
  await page.addInitScript(() => localStorage.setItem('wfc.history.descendantsZoom', '100'));
  await openDemo(page, base);
  await closePreviewAndFit(page);

  // ---- Change a number: label's threshold, 150 -> 200 ----------------
  await setParam(page, 'label', 'threshold', '200');
  const thresholdRunAt = Date.now() - 2_000;
  await pressRun(page);
  const afterThreshold = await waitForRunEnd(page);
  console.log(`  threshold 200: reused ${cachedSteps(afterThreshold)}`);
  if (cachedSteps(afterThreshold) !== 'filter_cells,preprocess') {
    throw new Error(`After threshold 200 the reused steps were "${cachedSteps(afterThreshold)}", not preprocess and filter_cells`);
  }
  // The numbers the page quotes: each sample's summary.csv at threshold 200,
  // read from the viewer's table and printed.  ctrl_01 last: its viewer is
  // the one captured.
  for (const sample of ['treat_01', 'treat_02', 'ctrl_01']) {
    const run = await executedSince(base, 'summarize', sample, thresholdRunAt);
    const csvRow = page.getByTestId('artifact-row').filter({ hasText: 'summary.csv' });
    await openRunArtifact(page, run, 'summarize', sample, csvRow);
    await csvRow.locator('.name-btn').click();
    await page.getByTestId('viewer-table').waitFor({ timeout: 15_000 });
    await settle(page, 500);
    const rows = await page.getByTestId('viewer-table').locator('tr').evaluateAll(
      trs => trs.map(tr => Array.from(tr.querySelectorAll('th, td')).slice(1).map(c => c.textContent).join(',')).join(' | '),
    );
    console.log(`  summary.csv ${sample} (run ${run.id}): ${rows}`);
    if (sample !== 'ctrl_01') {
      await page.keyboard.press('Escape');
      continue;
    }

    // demo-threshold-200-summary.png — step "Change a number".
    // Shows ctrl_01's summarize run after `threshold` was raised to 200, with
    // its summary.csv open in the viewer as a table: one row, `below`,
    // because no control cell reaches 200.
    if (rows.includes('above')) throw new Error(`ctrl_01 still has cells above 200: ${rows}`);
    // Crop to the top of the viewer: a one-row table leaves the rest empty.
    const viewer = await box(page.getByTestId('artifact-viewer-overlay').locator('.viewer'));
    const table = await box(page.getByTestId('viewer-table'));
    await shot(page, 'demo-threshold-200-summary.png', {
      x: viewer.x, y: viewer.y, width: viewer.width, height: table.y + table.height + 48 - viewer.y,
    });
    await page.keyboard.press('Escape');
  }

  // ---- Pick a different column: plot's value_column ------------------
  await page.locator('.tabs button.tab', { hasText: 'Builder' }).click();
  await demoNode(page, 'plot').click();
  await page.locator('.inspector .tab', { hasText: 'Config' }).click();
  await settle(page, 400);
  const valueColumn = page.locator('.inspector .param-block[data-param="value_column"]');
  await valueColumn.getByTestId('options-chevron').click();
  const list = valueColumn.getByTestId('options-list');
  await list.waitFor({ timeout: 15_000 });
  await settle(page, 400);

  // demo-plot-column-picker.png — step "Pick a different column".
  // Shows the Inspector on `plot` with the `value_column` list open: the
  // names the `label` step upstream declares for its table (id, intensity,
  // area, quality, and `label`), with `intensity`, the current value, ticked.
  const inspector = await box(page.locator('.inspector'));
  const listBox = await box(list);
  await shot(page, 'demo-plot-column-picker.png', {
    x: inspector.x, y: inspector.y, width: inspector.width,
    height: listBox.y + listBox.height + 16 - inspector.y,
  });
  await list.getByText(PLOT_COLUMN, { exact: true }).click();
  await valueColumn.locator('input').first().press('Enter');
  await settle(page, 400);
  if ((await valueColumn.locator('.gutter').getAttribute('title')) !== 'locked in') throw new Error('value_column did not lock');
  const columnRunAt = Date.now() - 2_000;
  await pressRun(page);
  const afterColumn = await waitForRunEnd(page);
  console.log(`  value_column ${PLOT_COLUMN}: reused ${cachedSteps(afterColumn)}`);
  if (cachedSteps(afterColumn) !== 'filter_cells,label,preprocess,summarize') {
    throw new Error(`After changing value_column the reused steps were "${cachedSteps(afterColumn)}", not every step but plot`);
  }

  // demo-plot-area-panel.png — step "Pick a different column".
  // Shows treat_02's plot run after `value_column` was set to `area`: its
  // detail panel on Artifacts with the figure's preview open, the x axis now
  // `area`.  treat_02 because the page's earlier figure (run-detail-panel.png)
  // is treat_02's intensity figure, so the two can be compared.
  const plot = await executedSince(base, 'plot', 'treat_02', columnRunAt);
  if (plot.inputs.value_column !== PLOT_COLUMN) throw new Error(`The newest plot run drew ${plot.inputs.value_column}`);
  const imageRow = page.getByTestId('artifact-row').filter({ has: page.getByTestId('preview-toggle') }).first();
  await openRunArtifact(page, plot, 'plot', 'treat_02', imageRow);
  await imageRow.getByTestId('preview-toggle').click();
  await page.waitForFunction(() => {
    const imgs = Array.from(document.querySelectorAll('.detail-panel img'));
    return imgs.some(i => (i as HTMLImageElement).complete && (i as HTMLImageElement).naturalWidth > 0);
  }, undefined, { timeout: 15_000 });
  await settle(page);
  await shot(page.locator('.detail-panel'), 'demo-plot-area-panel.png');
  await page.close();
}

async function capture(base: string, stages: Set<Stage>): Promise<void> {
  const browser = await chromium.launch();
  try {
    if (stages.has('stills')) await captureStills(browser, base);
    if (stages.has('closeups')) await captureCloseUps(browser, base);
    if (stages.has('drag')) await captureDragVideo(browser, base);
    if (stages.has('threshold')) await captureThresholdVideo(browser, base);
    if (stages.has('run')) await captureRunVideo(browser, base);
    if (stages.has('rerun')) await captureReruns(browser, base);
    if (stages.has('changes')) await captureChanges(browser, base);
  } finally {
    await browser.close();
  }
}

// ---------------------------------------------------------------------
// A fresh demo project, served for the capture
// ---------------------------------------------------------------------
function run(cmd: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { cwd: REPO_ROOT, shell: true, stdio: 'inherit' });
    child.on('exit', code => (code === 0 ? resolve() : reject(new Error(`${cmd} ${args.join(' ')} exited ${code}`))));
  });
}

async function withFreshDemo(dir: string, port: number, body: (base: string) => Promise<void>): Promise<void> {
  const base = `http://127.0.0.1:${port}`;
  if (fs.existsSync(path.join(dir, '.wfc'))) throw new Error(`${dir} already holds a wfc project: give a new folder`);
  console.log(`Scaffolding a fresh demo in ${dir} (port ${port})…`);
  // The archive sits beside the project: wfc init refuses one inside it.
  await run('poetry', ['run', 'wfc', 'init', '--dir', dir, '--archive', `${dir}-archive`, '--yes']);
  const server: ChildProcess = spawn(
    'poetry',
    ['run', 'wfc', 'demo', '--dir', dir, '--port', String(port), '--no-open', '--force'],
    { cwd: REPO_ROOT, shell: true, stdio: 'inherit' },
  );
  try {
    const deadline = Date.now() + 15 * 60_000;  // the first image build takes a few minutes
    for (;;) {
      try {
        if ((await fetch(base)).ok) break;
      } catch { /* not up yet */ }
      if (Date.now() > deadline) throw new Error(`The canvas never came up on ${base}`);
      await new Promise(r => setTimeout(r, 2_000));
    }
    await body(base);
  } finally {
    if (server.pid) {
      // Stop the whole tree (poetry → wfc → uvicorn).
      if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(server.pid), '/T', '/F'], { shell: true });  // wait: a failed capture exits straight after
      else server.kill('SIGINT');
    }
  }
}

async function main(): Promise<void> {
  fs.mkdirSync(IMAGES, { recursive: true });
  fs.mkdirSync(VIDEOS, { recursive: true });
  const args = process.argv.slice(2);
  const flag = (name: string): string | undefined => {
    const i = args.indexOf(name);
    return i >= 0 ? args.splice(i, 2)[1] : undefined;
  };
  const base = flag('--base');
  const only = flag('--only');
  const stages = new Set<Stage>(only ? (only.split(',') as Stage[]) : STAGES);
  for (const s of stages) if (!STAGES.includes(s)) throw new Error(`Unknown stage "${s}": one of ${STAGES.join(', ')}`);

  if (base) {
    await capture(base.replace(/\/$/, ''), stages);
  } else {
    // Outside this repo: inside it, `wfc init` and registering the methods
    // would commit onto the repo's branch.
    const dir = path.resolve(args[0] ?? path.join(os.tmpdir(), `wfc-docs-builder-tour-${Date.now()}`));
    const rel = path.relative(REPO_ROOT, dir);
    if (!rel.startsWith('..') && !path.isAbsolute(rel)) {
      throw new Error(`The demo folder must be outside the repo (${REPO_ROOT}): ${dir}`);
    }
    const port = args[1] ? parseInt(args[1], 10) : 8502;
    await withFreshDemo(dir, port, b => capture(b, stages));
  }
  console.log(`\nDone → ${IMAGES}\n       ${VIDEOS}`);
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
