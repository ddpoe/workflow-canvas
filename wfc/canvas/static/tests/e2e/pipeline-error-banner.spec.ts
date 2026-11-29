/**
 * The pipeline-error banner keeps to its own part of the page.
 *
 * An engine failure's message carries the engine's whole output, hundreds of
 * lines. The banner shows it in a box about a third of the window tall: its
 * first line is in view, the rest scrolls inside the box, the close button
 * stays reachable, and a node on the canvas beside the box still takes a
 * click.
 *
 * The status answer is mocked; the run is started with the toolbar's Run.
 * Every assertion runs on every run; the PNG is written only when the gallery
 * is asked for (`CAPTURE_GALLERY`, see playwright.config.ts), to
 * `tests/e2e/gallery/pipeline-error-banner/` or to the folder `PW_GALLERY_OUT`
 * names when it is set.
 */
import { expect, test } from '@playwright/test';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CAPTURE_GALLERY } from '../../playwright.config';
import { seedAndRun } from './_helpers';
import {
  cancelledByUpstreamFailureTimeline,
  nodeState,
  type Timeline,
} from '../../src/lib/__fixtures__/timelines';

const OUT = process.env.PW_GALLERY_OUT
  ? path.resolve(process.env.PW_GALLERY_OUT)
  : path.join(path.dirname(fileURLToPath(import.meta.url)), 'gallery', 'pipeline-error-banner');

const FIRST_LINE =
  'Snakemake could not lock the project directory: another run is working on the same files. '
  + 'Wait for it to end or stop it, then run again.';

/** The engine's output as the server sends it: the first line, then several hundred more. */
const ENGINE_OUTPUT = [
  FIRST_LINE,
  ...Array.from({ length: 400 }, (_, i) => `engine output line ${i + 1}: rule run_step, jobid ${i + 1}`),
].join('\n');

/** Both nodes pending, then the engine fails before any step starts. */
const ENGINE_FAILED: Timeline = [
  cancelledByUpstreamFailureTimeline[0],
  {
    delayMs: 120,
    payload: {
      ...cancelledByUpstreamFailureTimeline[0].payload,
      overall_status: 'failed',
      thread_alive: false,
      error: ENGINE_OUTPUT,
      node_states: {
        method_a: nodeState({ status: 'cancelled', cancel_reason: 'engine_failed' }),
        method_b: nodeState({ status: 'cancelled', cancel_reason: 'engine_failed' }),
      },
    },
  },
];

test('a long engine error stays in a box a third of the window tall, scrolls inside it, and leaves the canvas clickable', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedAndRun(page, 'two-methods', ENGINE_FAILED);

  const banner = page.getByTestId('pipeline-error-banner');
  await expect(banner).toBeVisible({ timeout: 10_000 });
  await expect(banner.locator('.pe-message')).toHaveText(ENGINE_OUTPUT);

  // The box: inside the window, about a third of it tall.
  const viewport = page.viewportSize()!;
  const box = (await banner.boundingBox())!;
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
  expect(box.height).toBeLessThanOrEqual(viewport.height * 0.36);
  expect(box.height).toBeGreaterThan(viewport.height * 0.2);

  // The message scrolls inside the box, and opens on its first line.
  const scroller = banner.locator('.pe-body');
  const scroll = await scroller.evaluate(el => ({
    top: el.scrollTop, shown: el.clientHeight, whole: el.scrollHeight,
  }));
  expect(scroll.top).toBe(0);
  expect(scroll.whole).toBeGreaterThan(scroll.shown * 5);
  const firstLine = await banner.locator('.pe-message').evaluate((el, chars) => {
    const range = document.createRange();
    range.setStart(el.firstChild!, 0);
    range.setEnd(el.firstChild!, chars);
    const r = range.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom };
  }, FIRST_LINE.length);
  expect(firstLine.top).toBeGreaterThanOrEqual(box.y);
  expect(firstLine.bottom).toBeLessThanOrEqual(box.y + box.height);
  await scroller.evaluate(el => { el.scrollTop = el.scrollHeight; });
  expect(await scroller.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
  await expect(banner.getByText('engine output line 400', { exact: false })).toBeInViewport();

  // The close button stays inside the box while the message is scrolled.
  const close = (await banner.getByRole('button', { name: 'Dismiss error' }).boundingBox())!;
  expect(close.y).toBeGreaterThanOrEqual(box.y);
  expect(close.y + close.height).toBeLessThanOrEqual(box.y + box.height);

  // With the Runs Preview closed the canvas has the window's height: a node
  // below the box takes a click and opens in the Inspector.
  await page.locator('.close-btn[title="Close"]').click();
  await page.locator('.svelte-flow__controls-fitview').click();
  const node = page.locator('.svelte-flow__node[data-id="method_b"]');
  await expect.poll(async () => (await node.boundingBox())!.y).toBeGreaterThan(box.y + box.height);
  await node.click({ timeout: 3_000 });
  await expect(page.locator('.causality-banner')).toHaveText('Not run: the engine failed');

  // The picture shows the banner as it opens, on its first line.
  await scroller.evaluate(el => { el.scrollTop = 0; });
  if (CAPTURE_GALLERY) await page.screenshot({ path: path.join(OUT, 'error-banner-bounded.png') });

  // Closed, the banner is gone.
  await banner.getByRole('button', { name: 'Dismiss error' }).click();
  await expect(banner).toHaveCount(0);
});
